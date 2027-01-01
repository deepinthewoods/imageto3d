"""Tests of the radial morphs of the armour gloves / boots (tools/layers/limb_morphs.py, user 2026-12-05) on synthetic limbs.

    python tools/layers/test_limb_morphs.py
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / 'checks'))
import geodiv as gd  # noqa: E402
import limb_morphs as M  # noqa: E402
from shell_slots import Mesh, glb_bytes  # noqa: E402


def cylinder(p0, p1, r, n=24, rings=13, caps=True, rfun=None):
    """A tube from p0 to p1 (radius r, or rfun(t) for t in 0..1), n around, `rings` rows; closed with fans when `caps`. Outward winding."""
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    u = (p1 - p0) / np.linalg.norm(p1 - p0)
    a = np.cross(u, [0, 0, 1.] if abs(u[2]) < 0.9 else [1., 0, 0])
    a /= np.linalg.norm(a)
    b = np.cross(u, a)
    V, F = [], []
    for i in range(rings):
        t = i / (rings - 1)
        rr = r if rfun is None else rfun(t)
        for j in range(n):
            ang = 2 * np.pi * j / n
            V.append(p0 + t * (p1 - p0) + rr * (np.cos(ang) * a + np.sin(ang) * b))
    for i in range(rings - 1):
        for j in range(n):
            q0, q1, q2, q3 = i * n + j, i * n + (j + 1) % n, (i + 1) * n + (j + 1) % n, (i + 1) * n + j
            F += [[q0, q1, q2], [q0, q2, q3]]
    if caps:
        c0, c1 = len(V), len(V) + 1
        V += [p0, p1]
        for j in range(n):
            F += [[c0, (j + 1) % n, j], [c1, (rings - 1) * n + j, (rings - 1) * n + (j + 1) % n]]
    return np.array(V), np.array(F, np.int64)


def body_of(V, F):
    return gd.bf.Body(V, F, np.zeros(len(F), np.int64), ['limb'])


ELBOW, WRIST, HAND = np.array([0., 0, 1]), np.array([0.3, 0, 1]), np.array([0.45, 0, 1])
CHAIN = np.array([ELBOW, WRIST, HAND])
AX = np.array([1., 0, 0])


def arm_body():
    return body_of(*cylinder([-0.3, 0, 1], [0.5, 0, 1], 0.04, n=32, rings=33))


def glove(r=0.08, x0=0.02, x1=0.47, n=24, rings=19, rfun=None):
    return cylinder([x0, 0, 1], [x1, 0, 1], r, n=n, rings=rings, caps=False, rfun=rfun)


class ChainTest(unittest.TestCase):
    def test_the_ends_of_the_chain_go_on_as_lines(self):
        P = np.array([[-0.2, 0.05, 1.0], [0.1, 0, 1.07], [0.6, 0.03, 1.0], [0.3, 0.02, 1.0]])
        C = M.chain_closest(P, CHAIN)
        np.testing.assert_allclose(C[:, 0], P[:, 0], atol=1e-12)      # a straight arm: the foot of every point is right under it,
        np.testing.assert_allclose(C[:, 1:], [[0, 1]] * 4, atol=1e-12)   # also before the elbow and past the hand bone's tail
        bent = np.array([[0., 0, 0], [1., 0, 0], [1., 1, 0]])
        C = M.chain_closest(np.array([[0.5, 0.2, 0], [1.3, 2.0, 0], [-1.0, 0.3, 0]]), bent)
        np.testing.assert_allclose(C, [[0.5, 0, 0], [1, 2, 0], [-1, 0, 0]], atol=1e-12)


class GloveSizeTest(unittest.TestCase):
    def setUp(self):
        self.body = arm_body()

    def test_radial_only_never_shorter_never_inside(self):
        V, F = glove()
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN)
        self.assertEqual(notes['status'], 'ok', notes)
        self.assertLess(np.abs(G @ AX).max(), 1e-9)                    # across the bone only
        X = V + G
        self.assertAlmostEqual(float(X[:, 0].min()), float(V[:, 0].min()), places=9)      # the same length
        self.assertAlmostEqual(float(X[:, 0].max()), float(V[:, 0].max()), places=9)
        d = self.body.measure(X)['d'] * 1000
        self.assertGreaterEqual(d.min(), M.GLOVE_CLEAR_MM - 0.1, notes)                   # never nearer than the clearance
        r0, r1 = np.linalg.norm((V - ELBOW)[:, 1:], axis=1), np.linalg.norm((X - ELBOW)[:, 1:], axis=1)
        self.assertTrue((r1 <= r0 + 1e-12).all())                      # towards the bone, never away
        self.assertLess(float(np.median(d)), 12.0, notes)              # as tight as the faces allow: from 40 mm off to about a centimetre
        self.assertGreater(notes['moved'], 0.9 * len(V))
        # every face still clear of the arm (centres and edge midpoints)
        S = np.einsum('sj,fjd->fsd', M._FACE_B, X[F]).reshape(-1, 3)
        self.assertGreaterEqual(self.body.measure(S)['d'].min() * 1000, M.GLOVE_FACE_MM - 0.05)
        self.assertEqual(notes['folds']['left'], 0)
        self.assertEqual(notes['face_guard']['left'], 0)

    def test_half_weight_is_half_way(self):
        V, F = glove()
        G, _ = M.radial_slim(V, F, None, self.body, CHAIN)
        d = self.body.measure(V + 0.5 * G)['d'] * 1000
        self.assertGreater(d.min(), M.GLOVE_CLEAR_MM)

    def test_a_vertex_inside_or_too_near_does_not_move(self):
        rfun = lambda t: 0.08 if t < 0.5 else (0.03 if t < 0.75 else 0.041)   # noqa: E731  (inside the arm, then 1 mm off it)
        V, F = glove(rfun=rfun)
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN)
        r = np.linalg.norm((V - ELBOW)[:, 1:], axis=1)
        mv = np.linalg.norm(G, axis=1)
        self.assertEqual(float(mv[r < 0.045].max()), 0.0)
        self.assertGreater(float(mv[r > 0.07].max()), 0.02)
        self.assertGreaterEqual((self.body.measure((V + G)[r > 0.07])['d'] * 1000).min(), M.GLOVE_CLEAR_MM - 0.1)

    def test_with_the_amount_morph_added_it_stays_out(self):
        V, F = glove(r=0.035)                                          # generated too slim: 5 mm inside the arm
        D = np.zeros_like(V)
        rad = V - np.outer((V - ELBOW) @ AX, AX) - ELBOW
        D = rad / np.linalg.norm(rad, axis=1, keepdims=True) * 0.03    # the Amount moves it 30 mm out (25 mm off the arm)
        G, notes = M.radial_slim(V, F, D, self.body, CHAIN)
        self.assertEqual(float(np.abs(G).max()), 0.0, notes)           # inside at Amount 0: nothing moves, whatever the Amount
        V2, F2 = glove(r=0.06)
        D2 = (V2 - np.outer((V2 - ELBOW) @ AX, AX) - ELBOW)
        D2 = -D2 / np.linalg.norm(D2, axis=1, keepdims=True) * 0.012   # an Amount that moves it 12 mm IN (8 mm off the arm)
        G2, notes2 = M.radial_slim(V2, F2, D2, self.body, CHAIN)
        for a in (0.0, 0.5, 1.0):                                      # size 100 % with any Amount: the sum is still off the arm
            self.assertGreaterEqual((self.body.measure(V2 + a * D2 + G2)['d'] * 1000).min(), M.GLOVE_CLEAR_MM - 0.1, (a, notes2))
        self.assertLess(float(np.linalg.norm(G2, axis=1).max()) * 1000, 8.0 - M.GLOVE_CLEAR_MM + 0.2)   # limited by the Amount 100 place

    def test_the_seam_ring_is_fixed_and_the_move_tapers_to_it(self):
        V, F = glove()
        pinned = V[:, 0] < 0.02 + 1e-9                                 # the first row: the elbow ring
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN, pinned=pinned)
        mv = np.linalg.norm(G, axis=1) * 1000
        self.assertEqual(float(mv[pinned].max()), 0.0)
        near = (V[:, 0] > 0.03) & (V[:, 0] < 0.03 + M.GLOVE_TAPER_MM / 2000)
        far = V[:, 0] > 0.02 + 2.5 * M.GLOVE_TAPER_MM / 1000
        self.assertLess(float(mv[near].max()), 0.6 * float(np.median(mv[far])), notes)
        self.assertGreater(float(np.median(mv[far])), 20.0)
        self.assertGreater(notes['taper_vertices'], 0)
        # without the pin the same rows move in full
        G0, _ = M.radial_slim(V, F, None, self.body, CHAIN)
        self.assertGreater(float((np.linalg.norm(G0, axis=1) * 1000)[near].min()), 20.0)

    def test_the_share_is_smooth(self):
        rng = np.random.default_rng(1)
        V, F = glove(rfun=lambda t: 0.07 + 0.02 * np.sin(9 * t))
        V = V + rng.normal(scale=0.003, size=V.shape) * [0, 1, 1]
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN)
        R = M.chain_closest(V, CHAIN) - V
        share = np.linalg.norm(G, axis=1) / np.linalg.norm(R, axis=1)
        E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
        self.assertLess(float(np.abs(share[E[:, 0]] - share[E[:, 1]]).max()), 0.2, notes)
        self.assertGreaterEqual((self.body.measure(V + G)['d'] * 1000).min(), M.GLOVE_CLEAR_MM - 0.1)

    def test_past_the_end_of_the_hand_takes_the_neighbours_share(self):
        V, F = cylinder([0.05, 0, 1], [0.60, 0, 1], 0.08, n=24, rings=23, caps=False)     # 10 cm longer than the arm (it ends at 0.5)
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN)
        self.assertGreater(notes['free'], 0)
        end = V[:, 0] > 0.58
        self.assertGreater(float(np.linalg.norm(G[end], axis=1).min()) * 1000, 10.0, notes)   # no wide disc left at the end
        self.assertLess(np.abs(G @ AX).max(), 1e-9)
        self.assertAlmostEqual(float((V + G)[:, 0].max()), 0.60, places=9)

    def test_a_low_poly_glove_keeps_its_faces_out_of_the_arm(self):
        V, F = glove(n=5, rings=4)                                     # 5 corners round the arm: a face between them cuts deep
        G, notes = M.radial_slim(V, F, None, self.body, CHAIN)
        X = V + G
        S = np.einsum('sj,fjd->fsd', M._FACE_B, X[F]).reshape(-1, 3)
        self.assertGreaterEqual(self.body.measure(S)['d'].min() * 1000, M.GLOVE_FACE_MM - 0.05, notes)
        self.assertGreater(notes['faces_limiting'], 0)
        self.assertGreater(float(np.linalg.norm(G, axis=1).max()) * 1000, 15.0)            # and still slims


HIP, KNEE = np.array([0., 0, 1.0]), np.array([0., 0, 0.5])
UP = np.array([0., 0, 1])


def leg_body():
    return body_of(*cylinder([0, 0, 0.0], [0, 0, 1.2], 0.07, n=32, rings=37))


class BootTopTest(unittest.TestCase):
    def setUp(self):
        self.body = leg_body()

    def boot(self, r_top=0.062, r_low=0.085, n=24):
        """A boot from the ground to 12 cm above the knee: outside the leg below the knee, `r_top` (8 mm inside the leg) above it."""
        return cylinder([0, 0, 0.05], [0, 0, 0.62], 0, n=n, rings=20, caps=False, rfun=lambda t: r_low if 0.05 + 0.57 * t <= 0.5 else r_top)

    def test_from_the_ring_up_radial_and_clear(self):
        V, F = self.boot()
        G, notes, above = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual(notes['status'], 'ok', notes)
        self.assertLess(np.abs(G @ UP).max(), 1e-9)                    # away from the thigh bone only: never along it
        self.assertEqual(float(np.abs(G[V[:, 2] <= 0.5 - M.BOOT_BELOW_MM / 1000]).max()), 0.0)   # nothing BOOT_BELOW_MM under the ring or lower moves
        np.testing.assert_array_equal(above, V[:, 2] > 0.5)
        r0, r1 = np.linalg.norm(V[:, :2], axis=1), np.linalg.norm((V + G)[:, :2], axis=1)
        self.assertTrue((r1 >= r0 - 1e-12).all())                      # outward
        full = V[:, 2] > 0.5 + 1e-6                                    # everything above the ring: the whole move (no ramp above it any more)
        d = self.body.measure((V + G)[full])['d'] * 1000
        self.assertGreaterEqual(d.min(), M.BOOT_CLEAR_MM - 0.1, notes)  # clear of the thigh everywhere above the ramp
        self.assertLess(d.max(), M.BOOT_CLEAR_MM + 6.0)                 # ... and not flung far out
        S = np.einsum('sj,fjd->fsd', M._FACE_B, (V + G)[F[full[F].all(1)]]).reshape(-1, 3)
        self.assertGreaterEqual(self.body.measure(S)['d'].min() * 1000, M.BOOT_FACE_MM - 0.05, notes)   # the faces too
        self.assertEqual(notes['inside_before'], int((V[:, 2] > 0.5).sum()))
        self.assertEqual(notes['folds'], 0)

    def test_the_move_fades_out_below_the_ring(self):
        """A tube 8 mm inside the leg from 20 cm under the ring to 12 cm above it (rows every 10 mm): the whole move at the ring and above,
        proportionally less down to BOOT_BELOW_MM under it (user 2026-12-05), nothing lower."""
        V, F = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.062, n=24, rings=33, caps=False)
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        mv = np.linalg.norm(G, axis=1) * 1000
        h = np.round((V[:, 2] - 0.5) * 1000, 3)
        rows = sorted(set(h))
        means = {x: float(mv[h == x].mean()) for x in rows}
        whole = 8.0 + M.BOOT_CLEAR_MM
        for x in rows:
            if x >= 0:
                self.assertAlmostEqual(means[x], whole, delta=1.0, msg=(x, means))          # at the ring and everywhere above: all of it
            elif x <= -M.BOOT_BELOW_MM:
                self.assertEqual(means[x], 0.0, (x, means))
            else:                                                      # in between: smoothstep of the height above the lower end
                t = 1 + x / M.BOOT_BELOW_MM
                self.assertAlmostEqual(means[x], whole * t * t * (3 - 2 * t), delta=1.0, msg=(x, means))
        seq = [means[x] for x in rows]
        self.assertTrue(all(b >= a - 0.01 for a, b in zip(seq, seq[1:])), seq)             # a flare: never a step back
        self.assertGreater(notes['moved_below_ring'], 0)
        self.assertEqual((notes['below_mm'], notes['taper_mm']), (M.BOOT_BELOW_MM, M.BOOT_TAPER_MM))

    def test_the_move_fades_to_the_pinned_seam_along_the_layer(self):
        """The same tube with its row AT the ring pinned (a welded seam): 0 there, part of the move within BOOT_TAPER_MM along the layer on both
        sides, all of it further up; a second tube that only overlaps the seam (not connected) moves in full."""
        V, F = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.062, n=24, rings=33, caps=False)
        V2, F2 = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.064, n=24, rings=33, caps=False)
        h = np.round((V[:, 2] - 0.5) * 1000, 3)
        pinned = np.r_[h == 0, np.zeros(len(V2), bool)]
        VV, FF = np.vstack([V, V2]), np.vstack([F, F2 + len(V)])
        G, notes, _ = M.boot_top_flare(VV, FF, None, self.body, HIP, KNEE, KNEE, pinned=pinned)
        mv = np.linalg.norm(G, axis=1) * 1000
        a, b = mv[:len(V)], mv[len(V):]
        whole = 8.0 + M.BOOT_CLEAR_MM
        self.assertEqual(float(a[h == 0].max()), 0.0)
        for x in (10.0, 20.0):                                         # 10 and 20 mm above the seam: on the way (BOOT_TAPER_MM = 30)
            self.assertGreater(float(a[h == x].min()), 0.5, x)
            self.assertLess(float(a[h == x].max()), 0.8 * whole, x)
        self.assertLess(float(a[h == 10.0].max()), float(a[h == 20.0].min()))
        self.assertAlmostEqual(float(a[h >= M.BOOT_TAPER_MM + 10].min()), whole, delta=1.0)
        self.assertLess(float(a[h == -10.0].max()), 0.5 * whole)       # under the seam: the taper and the fade below the ring together
        self.assertAlmostEqual(float(b[h >= 0].min()), whole - 2.0, delta=1.0)             # the loose tube (6 mm inside): all of it at the ring too
        self.assertGreater(notes['taper_vertices'], 0)

    def test_pinned_and_deep_vertices_stay(self):
        V, F = self.boot()
        pinned = np.isclose(V[:, 2], V[V[:, 2] > 0.5, 2].min())        # the first row above the ring: a seam vertex
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE, pinned=pinned)
        self.assertEqual(float(np.abs(G[pinned]).max()), 0.0)
        V2, F2 = self.boot(r_top=0.07 - (M.BOOT_DEEP_MM + 10) / 1000)  # 30 mm inside the thigh: lining, not a boot top
        G2, notes2, _ = M.boot_top_flare(V2, F2, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual((notes2['status'], float(np.abs(G2).max())), ('skipped', 0.0), notes2)
        self.assertGreater(notes2['deep'], 0)

    def test_with_the_amount_morph_added_it_stays_clear(self):
        V, F = self.boot()
        D = np.zeros_like(V)
        top = V[:, 2] > 0.5
        D[top, :2] = -V[top, :2] / np.linalg.norm(V[top, :2], axis=1, keepdims=True) * 0.005   # the Amount takes the top 5 mm further IN
        G, notes, _ = M.boot_top_flare(V, F, D, self.body, HIP, KNEE, KNEE)
        full = V[:, 2] > 0.5 + 1e-6
        for a in (0.0, 1.0):
            self.assertGreaterEqual((self.body.measure((V + a * D + G)[full])['d'] * 1000).min(), M.BOOT_CLEAR_MM - 0.1, (a, notes))

    def test_one_edge_below_the_seam_takes_most_of_the_move(self):
        """User 2026-12-10 ("all points above the knee joint and also ... one level of connectedness below"): a coarse tube whose rows are
        90 mm apart. The row one edge under the whole zone takes at least BOOT_HOP of the move although the ramp alone gives it little; the
        row under that only the ramp's share; without the hop the first row has the ramp's share too."""
        V, F = cylinder([0, 0, 0.14], [0, 0, 0.68], 0.062, n=24, rings=7, caps=False)      # rows at -360 ... -90, 0, 90, 180 mm
        h = np.round((V[:, 2] - 0.5) * 1000, 3)
        whole = 8.0 + M.BOOT_CLEAR_MM
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        mv = np.linalg.norm(G, axis=1) * 1000
        self.assertGreaterEqual(float(mv[h == -90.0].min()), M.BOOT_HOP * whole - 0.5, notes)
        self.assertEqual(notes['hop_vertices'], 24)
        self.assertEqual(float(mv[h <= -180.0].max()), 0.0)             # two edges down and BOOT_BELOW_MM under the seam: nothing
        G0, n0, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE, hop=0)
        t = 1 - 90.0 / M.BOOT_BELOW_MM
        self.assertAlmostEqual(float(np.linalg.norm(G0, axis=1)[h == -90.0].mean()) * 1000, whole * t * t * (3 - 2 * t), delta=1.0)
        self.assertEqual(n0['hop_vertices'], 0)
        V2 = V.copy()
        V2[h <= -90.0, 2] -= 0.15                                       # the row one edge down is further than BOOT_HOP_MAX_MM under the seam
        self.assertEqual(M.boot_top_flare(V2, F, None, self.body, HIP, KNEE, KNEE)[1]['hop_vertices'], 0)

    def test_heights_are_measured_from_the_lowest_vertex_of_the_tilted_ring(self):
        """The knee ring is tilted against the thigh bone (40 mm either way on an orc): with `ring_P` the whole move starts at the ring's own
        plane all the way round, so a vertex on the low side of the ring is in the whole zone, and one as far under the bone's level on the
        high side is not."""
        V, F = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.062, n=24, rings=33, caps=False)
        ang = np.linspace(0, 2 * np.pi, 16, endpoint=False)
        ring = np.stack([0.07 * np.cos(ang), 0.07 * np.sin(ang), 0.5 + 0.03 * np.cos(ang)], 1)     # +x side 30 mm up, -x side 30 mm down
        G, notes, above = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE, ring_P=ring, hop=0)
        mv = np.linalg.norm(G, axis=1) * 1000
        whole = 8.0 + M.BOOT_CLEAR_MM
        plane = (V[:, 2] - 0.5) - (0.03 / 0.07) * V[:, 0]               # the height above the ring's plane, along z
        self.assertLess(abs(notes['seam_low_mm']), 0.5)
        np.testing.assert_array_equal(above[np.abs(plane) > 1e-4], plane[np.abs(plane) > 1e-4] > 0)
        self.assertAlmostEqual(float(mv[plane > 0.002].min()), whole, delta=1.0)             # above the ring's plane: all of it, low side included
        low_side = (V[:, 0] < -0.055) & (np.abs(V[:, 2] - 0.48) < 1e-6)   # 20 mm under the bone's level, but above the ring there
        high_side = (V[:, 0] > 0.055) & (np.abs(V[:, 2] - 0.48) < 1e-6)   # the same level on the high side: 45 mm under the ring
        self.assertAlmostEqual(float(mv[low_side].min()), whole, delta=1.0)
        self.assertLess(float(mv[high_side].max()), 0.8 * whole)
        self.assertLess(np.abs(G @ UP).max(), 1e-9)                    # still straight away from the thigh bone

    def test_the_faces_that_straddle_the_ramp_are_guarded_too(self):
        """Under the seam a face goes at least its share of the way out of the body (BOOT_FACE_RAMP up), and no face is turned over at the
        app's whole range (weight 2)."""
        V, F = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.062, n=6, rings=9, caps=False)        # 6 sides: the face centres are well inside the corners
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        self.assertGreater(notes['face_guard']['faces'], int((V[F][:, :, 2].min(1) > 0.5).sum()))   # more than the faces wholly above the ring
        self.assertEqual(notes['face_guard']['left'], 0, notes)
        fz = V[F][:, :, 2].mean(1)
        T = F[(fz > 0.5 - 0.5 * M.BOOT_BELOW_MM / 1000) & (fz < 0.5)]   # the upper half of the ramp
        S0 = np.einsum('sj,fjd->fsd', M._FACE_B, V[T]).reshape(-1, 3)
        S1 = np.einsum('sj,fjd->fsd', M._FACE_B, (V + G)[T]).reshape(-1, 3)
        d0, d1 = self.body.measure(S0)['d'] * 1000, self.body.measure(S1)['d'] * 1000
        self.assertTrue((d1 >= d0 + 0.5 * (M.BOOT_FACE_MM - d0) - 0.05).all())             # at least half of the way out there
        for w in M.BOOT_FOLD_WEIGHTS:
            self.assertEqual(int(M._turned(V, F, V + w * G).sum()), 0)
        self.assertEqual((notes['folds'], 2.0 in M.BOOT_FOLD_WEIGHTS), (0, True))

    def test_a_face_the_move_would_turn_over_has_its_lagging_corner_lifted(self):
        """One vertex of the top row is out of reach (it would stay while its neighbours go 12 mm: its faces fold at weight 2): it is lifted
        with them instead of the neighbours being held back."""
        V, F = cylinder([0, 0, 0.3], [0, 0, 0.62], 0.062, n=48, rings=33, caps=False)
        top = np.flatnonzero(np.isclose(V[:, 2], 0.56))[0]
        V[top, :2] *= 0.03 / 0.062                                      # 40 mm inside: past BOOT_MAX_MM and BOOT_DEEP_MM
        old = M.BOOT_FOLD_FIX
        try:
            M.BOOT_FOLD_FIX = False
            G0, n0, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        finally:
            M.BOOT_FOLD_FIX = old
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual((notes['deep'], notes['folds']), (1, 0), notes)
        self.assertGreater(float(np.linalg.norm(G[top])), 0.004)        # the deep vertex goes with its neighbours (BOOT_DEEP_FOLLOW)
        ring_nb = np.isclose(V[:, 2], 0.56) & (np.arange(len(V)) != top)
        self.assertGreaterEqual(float(np.linalg.norm(G[ring_nb], axis=1).min()) * 1000, 8.0 + M.BOOT_CLEAR_MM - 1.0)   # nobody was held back
        self.assertGreaterEqual(float(np.linalg.norm(G, axis=1).min() - np.linalg.norm(G0, axis=1).min()), -1e-9)

    def test_a_cap_fan_centre_goes_with_its_rim(self):
        V, F = self.boot()
        n, rows = 24, 20
        c = len(V)
        V2 = np.vstack([V, [[0.004, 0, 0.62]]])                        # the end cap over the top row, its centre a little off the axis
        fan = np.array([[c, (rows - 1) * n + j, (rows - 1) * n + (j + 1) % n] for j in range(n)])
        F2 = np.vstack([F, fan])
        skip = np.arange(len(V2)) == c
        G, notes, _ = M.boot_top_flare(V2, F2, None, self.body, HIP, KNEE, KNEE, skip=skip)
        rim = np.arange((rows - 1) * n, rows * n)
        self.assertGreater(float(np.linalg.norm(G[rim], axis=1).min()), 0.008)
        np.testing.assert_allclose(G[c], G[rim].mean(0), atol=1e-9)    # the mean move of its rim (nothing here: the rim opens evenly)
        G3, _, _ = M.boot_top_flare(V2, F2, None, self.body, HIP, KNEE, KNEE, skip=skip, pinned=np.isin(np.arange(len(V2)), rim[:12]))
        np.testing.assert_allclose(G3[c], G3[rim].mean(0), atol=1e-9)  # half the rim pinned: the centre follows the half that opens
        self.assertGreater(float(np.linalg.norm(G3[c])), 0.002)
        self.assertEqual(float(np.abs(G3[rim[:12]]).max()), 0.0)        # ... and the pinned seam vertices stay

    def test_a_boot_that_ends_below_the_knee_has_no_morph(self):
        V, F = cylinder([0, 0, 0.05], [0, 0, 0.45], 0.085, n=16, rings=8, caps=False)
        G, notes, _ = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual((notes['status'], float(np.abs(G).max())), ('skipped', 0.0))

    def test_the_weight_curve_is_the_apps_inside_metric(self):
        V, F = self.boot()
        G, _, above = M.boot_top_flare(V, F, None, self.body, HIP, KNEE, KNEE)
        c = M.weight_curve(V, G, F[above[F].all(1)], self.body)
        self.assertEqual(sorted(c), ['curve', 'curves', 'depth_mm', 'garment_cm2', 'p90_mm', 'samples'])
        self.assertEqual((len(c['curve']), sorted(c['curves'], key=int)), (M.CURVE_STEPS, [str(d) for d in M.CURVE_DEPTHS_MM]))
        self.assertGreater(c['curves']['2'][0], 0.9)                   # as built: nearly all of it inside the thigh
        self.assertLess(c['curves']['2'][-1], 0.25)                    # weight 1: only the ramp next to the ring is left
        self.assertTrue(all(b <= a + 1e-9 for a, b in zip(c['curves']['2'], c['curves']['2'][1:])))
        self.assertIsNone(M.weight_curve(V, G, F[:0], self.body))


class BootTopFitTest(unittest.TestCase):
    """Localized face-aware above-knee boot clearance morph ('boot_top_fit', user 2026-12-19)."""

    def setUp(self):
        self.body = leg_body()

    def test_only_poking_side_moves_and_clears_at_weight_1(self):
        """A boot above the knee where +x pokes 10 mm inside the thigh and -x is already 15 mm outside:
        only the poking +x side moves (clean -x side stays 0), every face clears >= BOOT_FIT_CLEAR_MM at weight 1, and 0 folds at w=1,2."""
        V, F = cylinder([0, 0, 0.05], [0, 0, 0.65], 0.085, n=24, rings=16, caps=False)
        # Dent only the +x upper cuff 10 mm inside the 70 mm cylinder leg (r = 0.060); -x stays at r = 0.085 (15 mm outside)
        top_pos = (V[:, 2] > 0.50) & (V[:, 0] > 0.03)
        r_xy = np.linalg.norm(V[top_pos, :2], axis=1, keepdims=True)
        V[top_pos, :2] *= 0.060 / np.maximum(r_xy, 1e-12)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, notes = M.boot_top_fit_morph(V, F, role, prov, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual(notes['status'], 'ok', notes)
        self.assertLess(np.abs(G @ UP).max(), 1e-9)                    # purely radial across the thigh bone
        mv = np.linalg.norm(G, axis=1) * 1000
        clean_far = (V[:, 0] < -0.05) & (V[:, 2] > 0.50)               # opposite clean side above the knee
        self.assertEqual(float(mv[clean_far].max()), 0.0, notes)       # clean side stays strictly untouched!
        self.assertEqual(float(mv[V[:, 2] < 0.25].max()), 0.0, notes)  # lower shin stays strictly untouched!
        self.assertEqual(notes['inside_faces_after'], 0, notes)
        self.assertEqual(notes['poking_after'], 0, notes)
        self.assertEqual(notes['folds'], 0, notes)

    def test_low_poly_face_chord_clears_even_when_vertices_are_outside(self):
        """A coarse 6-sided boot where vertices sit just outside the 70 mm thigh (r = 76 mm, d = +6 mm),
        so ONLY the triangle edge midpoints chord inside the curved leg (r_mid = 76*cos(30deg) = 65.8 mm < 70 mm):
        face-level sampling must push the corners out so the chord clears BOOT_FIT_CLEAR_MM at weight 1."""
        V, F = cylinder([0, 0, 0.35], [0, 0, 0.65], 0.076, n=6, rings=7, caps=False)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        # Verify vertices start >= +5 mm outside while edge midpoints start inside!
        d_verts = self.body.measure(V[V[:, 2] > 0.5])['d'] * 1000
        self.assertGreater(float(d_verts.min()), 4.5)
        G, notes = M.boot_top_fit_morph(V, F, role, prov, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual(notes['status'], 'ok', notes)
        self.assertGreater(notes['poking_before'], 0, notes)
        self.assertEqual(notes['inside_faces_after'], 0, notes)
        self.assertEqual(notes['poking_after'], 0, notes)
        self.assertEqual(notes['folds'], 0, notes)

    def test_below_knee_and_pinned_vertices(self):
        V, F = cylinder([0, 0, 0.05], [0, 0, 0.45], 0.062, n=16, rings=8, caps=False)
        role, prov = np.full(len(F), 'primary'), np.full(len(F), 'tripo')
        G, notes = M.boot_top_fit_morph(V, F, role, prov, None, self.body, HIP, KNEE, KNEE)
        self.assertEqual((notes['status'], float(np.abs(G).max())), ('skipped', 0.0))
        V2, F2 = cylinder([0, 0, 0.35], [0, 0, 0.65], 0.062, n=16, rings=7, caps=False)
        r2, p2 = np.full(len(F2), 'primary'), np.full(len(F2), 'tripo')
        pinned = np.isclose(V2[:, 2], V2[V2[:, 2] > 0.5, 2].min())
        G2, notes2 = M.boot_top_fit_morph(V2, F2, r2, p2, None, self.body, HIP, KNEE, KNEE, pinned=pinned)
        self.assertEqual(notes2['status'], 'ok', notes2)
        self.assertEqual(float(np.abs(G2[pinned]).max()), 0.0)


def knee_module(welded=True, with_label=True, n=16):
    """A thigh plate (green, rows 0.50 .. 0.17 above the knee at z = 0) with a knee cop below it (blue, down to -0.12): one surface when
    `welded` (the cop hangs from the plate's bottom row), else two tubes. Returns a load_shell-like Mesh with `knee_cop` = 1 on the faces of
    the base's knee band (|z| < 0.11), and the cop's face mask."""
    rows = [0.50, 0.40, 0.30, 0.17] + ([] if welded else [None]) + [0.15, 0.10, 0.03, -0.04, -0.12]
    V, F, role = [], [], []
    ring = lambda z, r: [[-0.2 + r * np.cos(2 * np.pi * j / n), r * np.sin(2 * np.pi * j / n), z] for j in range(n)]    # noqa: E731
    prev = None
    for z in rows:
        if z is None:
            prev = None
            continue
        base = len(V)
        V += ring(z, 0.09 if z > 0.16 else 0.075)
        if prev is not None:
            for j in range(n):
                q0, q1, q2, q3 = prev + j, prev + (j + 1) % n, base + (j + 1) % n, base + j
                F += [[q0, q2, q1], [q0, q3, q2]]
                role += ['primary' if z > 0.16 else 'secondary'] * 2
        prev = base
    V, F = np.array(V), np.array(F, np.int64)
    m = Mesh(V, F, role, 0, 'tripo')
    cz = V[F].mean(1)[:, 2]
    cop = np.array(role) == 'secondary'
    if with_label:
        m.knee_cop = np.where(np.abs(cz) < 0.11, 1, 0).astype(np.int8)
    return m, cop


KNEE_R = np.array([-0.2, 0., 0.])


class KneeCopTest(unittest.TestCase):
    """The Knee size morph ('knee_cop') on a synthetic thigh plate + knee cop."""

    def scale(self, m, lay=None, D=None, pinned=None):
        cops = M.knee_cop_faces(m, {'r': KNEE_R}, 'skin')
        return M.knee_cop_scale(lay or m, D, M.knee_cop_reference(m, cops, 'skin'), {'r': KNEE_R}, 'skin', pinned), cops

    def test_the_cop_is_the_bands_colour_piece(self):
        m, cop = knee_module()
        cops = M.knee_cop_faces(m, {'r': KNEE_R, 'l': -KNEE_R}, 'skin')
        self.assertEqual(list(cops), ['r'])                            # no label for the left: no cop there
        np.testing.assert_array_equal(cops['r'], cop)                  # the whole blue piece (it runs past the band), none of the green plate
        self.assertGreater(int(cop.sum()), int((m.knee_cop == 1).sum()))
        m2, _ = knee_module(with_label=False)
        self.assertEqual(M.knee_cop_faces(m2, {'r': KNEE_R}, 'skin'), {})                  # a set without knee cops
        m.knee_cop[:] = 0
        self.assertEqual(M.knee_cop_faces(m, {'r': KNEE_R}, 'skin'), {})
        self.assertIsNone(M.knee_cop_reference(m, {}, 'skin'))

    def test_a_welded_cop_fades_in_from_the_thigh_plate_and_nothing_else_moves(self):
        m, cop = knee_module()
        (G, notes), _ = self.scale(m)
        self.assertEqual((notes['status'], notes['others_moved'], notes['sides']['r']['welded']), ('ok', 0, True))
        mv = np.linalg.norm(G, axis=1)
        plate = np.unique(m.F[~cop])
        self.assertEqual(float(mv[plate].max()), 0.)                   # the thigh plate, and the row the cop shares with it, stay
        low = m.V[:, 2] < -0.1                                         # the lower rim: the full scale about the knee joint
        np.testing.assert_allclose((m.V + G)[low] - KNEE_R, M.KNEE_SCALE * (m.V[low] - KNEE_R), atol=1e-9)
        z = m.V[:, 2]                                                  # ... reaching further down and further out
        self.assertAlmostEqual(float((m.V + G)[:, 2].min()), -0.12 * M.KNEE_SCALE, places=6)
        self.assertGreater(float(np.linalg.norm((m.V + G)[low, :2] - KNEE_R[:2], axis=1).min()), 0.075 * M.KNEE_SCALE - 1e-9)
        share = lambda zz: mv[np.abs(z - zz) < 1e-9] / ((M.KNEE_SCALE - 1) * np.linalg.norm(m.V[np.abs(z - zz) < 1e-9] - KNEE_R, axis=1))    # noqa: E731
        self.assertTrue((share(0.15) > 0.02).all() and (share(0.15) < 0.3).all(), share(0.15))      # the rows below the plate: part of the way (the taper)
        self.assertTrue((share(0.10) > share(0.15)).all() and (share(0.10) < 1).all())
        np.testing.assert_allclose(share(-0.04), 1.)
        self.assertGreater(notes['sides']['r']['taper_mm'], M.KNEE_TAPER_MM)       # the plate's edge is far from the joint: a wider fade, no fold
        self.assertEqual(notes['sides']['r']['folds']['first'], 0)
        self.assertEqual(notes['sides']['r']['folds']['left'], 0)
        self.assertFalse(M._turned(m.V, m.F, m.V + G).any())
        self.assertFalse(M._turned(m.V, m.F, m.V + 0.5 * G).any())

    def test_a_separate_cop_is_scaled_whole(self):
        m, cop = knee_module(welded=False)
        (G, notes), _ = self.scale(m)
        self.assertFalse(notes['sides']['r']['welded'])
        cv = np.unique(m.F[cop])
        np.testing.assert_allclose((m.V + G)[cv] - KNEE_R, M.KNEE_SCALE * (m.V[cv] - KNEE_R), atol=1e-9)
        self.assertEqual(float(np.abs(G[np.unique(m.F[~cop])]).max()), 0.)

    def test_the_layers_end_cap_goes_with_the_cop_and_pinned_vertices_stay(self):
        m, cop = knee_module()
        n = 16
        rim = np.arange(len(m.V) - n, len(m.V))                        # the cop's lower rim, closed by an end-cap fan as the layer code does
        V = np.vstack([m.V, [m.V[rim].mean(0)]])
        fan = np.array([[len(m.V), rim[(j + 1) % n], rim[j]] for j in range(n)])
        skin = np.array([[0, 1, len(V)]])                              # a skin face hanging from the plate's top row
        V = np.vstack([V, [[-0.2, 0., 0.6]]])
        lay = Mesh(V, np.vstack([m.F, fan, skin]), np.r_[m.role, ['secondary'] * n, ['skin']], 0, np.r_[m.prov, ['endcap'] * n, ['tripo']])
        (G, notes), _ = self.scale(m, lay)
        self.assertEqual((notes['sides']['r']['end_cap_faces'], notes['others_moved']), (n, 0))
        np.testing.assert_allclose(V[len(m.V)] + G[len(m.V)] - KNEE_R, M.KNEE_SCALE * (V[len(m.V)] - KNEE_R), atol=1e-9)   # the fan centre too
        self.assertEqual(float(np.abs(G[[0, 1, len(V) - 1]]).max()), 0.)
        pinned = np.zeros(len(V), bool)
        pinned[rim] = True                                             # (a seam vertex never moves)
        (G2, _), _ = self.scale(m, lay, pinned=pinned)
        self.assertEqual(float(np.abs(G2[rim]).max()), 0.)

    def test_the_layer_is_matched_by_face_centres_and_a_layer_without_the_cop_has_no_morph(self):
        m, cop = knee_module()
        order = np.random.default_rng(3).permutation(len(m.F))         # the layer's own face order, a vertex moved by a millimetre
        V = m.V.copy()
        V[5] += [0.001, 0., 0.]
        lay = Mesh(V, m.F[order], np.asarray(m.role)[order], 0, 'tripo')
        (G, notes), _ = self.scale(m, lay)
        self.assertEqual(notes['sides']['r']['faces'], int(cop.sum()))
        plate = Mesh(m.V, m.F[~cop], np.asarray(m.role)[~cop], 0, 'tripo')
        (G, notes), _ = self.scale(m, plate)
        self.assertEqual((notes['status'], float(np.abs(G).max())), ('skipped', 0.))

    def test_amount_100_is_checked_for_folds_too_and_the_hooks_never_raise(self):
        m, cop = knee_module()
        D = 0.02 * (m.V - [-0.2, 0, 0]) * [1, 1, 0]                    # the Amount: 2 % wider
        (G, notes), _ = self.scale(m, D=D)
        for P in (m.V, m.V + D):
            self.assertFalse((M._turned(P, m.F, P + G) & ~M._turned(m.V, m.F, P)).any())

        class GD:
            SKIN = 'skin'
        self.assertEqual(M.knee_cop_morph(m, None, GD, [], {'error': 'boom'}), ({}, {'knee_cop': {'status': 'skipped', 'reason': 'boom'}}))
        prep = {'ref': M.knee_cop_reference(m, M.knee_cop_faces(m, {'r': KNEE_R}, 'skin'), 'skin'), 'knees': {'r': KNEE_R}, 'faces': {'r': int(cop.sum())}}
        morphs, nt = M.knee_cop_morph(m, m.V + D, GD, [], prep)
        self.assertEqual((list(morphs), nt['knee_cop']['status'], nt['knee_cop']['module_faces']), (['knee_cop'], 'ok', {'r': int(cop.sum())}))
        self.assertEqual(M.knee_joints({'thigh.l': (HIP, KNEE)}).keys(), {'l'})
        old = M.KNEE_SIZE
        try:
            M.KNEE_SIZE = False
            self.assertIsNone(M.knee_cop_prepare(m, GD, 'human_male'))
        finally:
            M.KNEE_SIZE = old

    def test_the_glb_carries_knee_cop_after_fill(self):
        import build
        import glbread2
        m, cop = knee_module()
        (G, _), _ = self.scale(m)
        d = Path(tempfile.mkdtemp())
        (d / 'torso.glb').write_bytes(glb_bytes(m, m.V * [1, 1.05, 1], extra={'knee_cop': m.V + G}))
        problems, info = build.check_glb(d / 'torso.glb', need_morph=True)
        self.assertEqual((problems, info['targets']), ([], ['fill', 'knee_cop']))
        self.assertGreater(float(np.abs(glbread2.read(d / 'torso.glb', morph='knee_cop')[0] - glbread2.read(d / 'torso.glb')[0]).max()), 0.03)


class ShoeFitTest(unittest.TestCase):
    """shoe_fit_morph (user 2026-12-12): directional local foot fit stretches ONLY the ends/sides that fall short of the game foot."""

    @staticmethod
    def _box(x0, x1, y0, y1, z0, z1, nx=6, ny=10, nz=5):
        """A closed triangulated box (V, F) with outward normals (Z-up, -Y forward toward toes, +Y back toward heel)."""
        xs = np.linspace(x0, x1, nx)
        ys = np.linspace(y0, y1, ny)
        zs = np.linspace(z0, z1, nz)
        verts = []
        idx = {}
        def vid(i, j, k):
            key = (i, j, k)
            if key not in idx:
                idx[key] = len(verts)
                verts.append([xs[i], ys[j], zs[k]])
            return idx[key]
        faces = []
        def quad(a, b, c, d):
            faces.append((a, b, c))
            faces.append((a, c, d))
        for j in range(ny - 1):
            for k in range(nz - 1):
                quad(vid(0, j, k), vid(0, j, k + 1), vid(0, j + 1, k + 1), vid(0, j + 1, k))           # -X
                quad(vid(nx - 1, j, k), vid(nx - 1, j + 1, k), vid(nx - 1, j + 1, k + 1), vid(nx - 1, j, k + 1))  # +X
        for i in range(nx - 1):
            for k in range(nz - 1):
                quad(vid(i, 0, k), vid(i + 1, 0, k), vid(i + 1, 0, k + 1), vid(i, 0, k + 1))           # -Y (toe)
                quad(vid(i, ny - 1, k), vid(i, ny - 1, k + 1), vid(i + 1, ny - 1, k + 1), vid(i + 1, ny - 1, k))  # +Y (heel)
        for i in range(nx - 1):
            for j in range(ny - 1):
                quad(vid(i, j, 0), vid(i, j + 1, 0), vid(i + 1, j + 1, 0), vid(i + 1, j, 0))           # -Z (sole)
                quad(vid(i, j, nz - 1), vid(i + 1, j, nz - 1), vid(i + 1, j + 1, nz - 1), vid(i, j + 1, nz - 1))  # +Z (top)
        return np.array(verts, np.float64), np.array(faces, np.int64)

    def _foot_body(self):
        # Game foot: x in [-0.05, 0.05], y in [-0.18, +0.06] (-Y = toes, +Y = heel), z in [0.0, 0.08]
        # Attach a small leg_stretch stub above z=0.08 so ankle joint sits at (0, 0, 0.08)
        Vf, Ff = self._box(-0.05, 0.05, -0.18, 0.06, 0.0, 0.08, nx=4, ny=6, nz=3)
        body = gd.bf.Body(Vf, Ff, np.zeros(len(Ff), np.int64), ['foot.r'])
        return body

    def test_toe_short_stretches_only_toe_forward(self):
        body = self._foot_body()
        # Shoe toe stops at y = -0.10 (80 mm short of game toe at -0.18); heel already covers (+0.075 > +0.06)
        V, F = self._box(-0.065, 0.065, -0.10, 0.075, -0.01, 0.095)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.shoe_fit_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual(nt['status'], 'ok')
        self.assertGreater(nt['d_toe_mm'], 75.0)
        self.assertEqual(nt['d_heel_mm'], 0.0)
        V1 = V + G
        self.assertLess(V1[:, 1].min(), -0.18)                         # toe now reaches past game toe (-0.18)
        heel_mask = V[:, 1] > 0.05
        self.assertLess(float(np.linalg.norm(G[heel_mask], axis=1).max()) * 1000, 1.0)   # heel stayed put!

    def test_heel_forward_stretches_only_heel_backward(self):
        body = self._foot_body()
        # Shoe heel stops at y = -0.01 (70 mm too far forward of game heel +0.06); toe already covers (-0.20 < -0.18)
        V, F = self._box(-0.065, 0.065, -0.20, -0.01, -0.01, 0.095)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.shoe_fit_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual(nt['status'], 'ok')
        self.assertEqual(nt['d_toe_mm'], 0.0)
        self.assertGreater(nt['d_heel_mm'], 65.0)
        V1 = V + G
        self.assertGreater(V1[:, 1].max(), 0.06)                       # heel now reaches past game heel (+0.06)
        toe_mask = V[:, 1] < -0.16
        self.assertLess(float(np.linalg.norm(G[toe_mask], axis=1).max()) * 1000, 1.0)    # toe stayed put!

    def test_already_clear_shoe_moves_nothing(self):
        body = self._foot_body()
        V, F = self._box(-0.07, 0.07, -0.20, 0.08, -0.02, 0.10)        # 20 mm clear everywhere
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.shoe_fit_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual(nt['status'], 'ok')
        self.assertEqual(nt['moved'], 0)
        self.assertEqual(float(np.abs(G).max()), 0.0)

    def test_laterally_offset_shoe_expands_only_short_side(self):
        body = self._foot_body()
        # Shoe shifted to -X: outer side (-0.08 < -0.058) already clears, medial side (+0.01 < +0.05) falls 40 mm short
        V, F = self._box(-0.08, 0.01, -0.20, 0.08, -0.01, 0.095)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.shoe_fit_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual(nt['status'], 'ok')
        self.assertGreater(nt['d_lat_max_mm'], 40.0)
        V1 = V + G
        self.assertGreater(V1[:, 0].max(), 0.05 + 0.005)               # medial side now clears game foot (+0.05)
        outer = V[:, 0] < -0.075
        self.assertLess(float(np.abs(G[outer, 0]).max()) * 1000, 1.0)  # already-clear outer side stayed put!
        self.assertEqual(nt['folds'], 0)

    def _pointy_foot_body(self):
        # Tapered pointy game foot: wide at heel/mid (x in [-0.05, 0.05]), tapers to a sharp point at y = -0.20 (x = 0)
        Vf, Ff = self._box(-0.05, 0.05, -0.20, 0.06, 0.0, 0.08, nx=5, ny=8, nz=3)
        s = np.clip((0.06 - Vf[:, 1]) / 0.26, 0.0, 1.0)
        taper = np.where(s > 0.4, 1.0 - (s - 0.4) / 0.6, 1.0)
        Vf[:, 0] *= np.maximum(taper, 0.04)
        return gd.bf.Body(Vf, Ff, np.zeros(len(Ff), np.int64), ['foot.r'])

    def test_toe_point_narrows_and_extends_blunt_shoe_on_pointy_foot(self):
        body = self._pointy_foot_body()
        # Blunt rectangular shoe: wide at the front ([-0.06, 0.06]) and 50 mm short of the pointy tip (-0.15 vs -0.20)
        V, F = self._box(-0.06, 0.06, -0.15, 0.07, -0.005, 0.085)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.toe_point_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual(nt['status'], 'ok')
        self.assertGreater(nt['pointiness'], 0.8)
        self.assertEqual(nt['folds'], 0)
        V1 = V + G
        # Front tip extends past -0.20 and narrows dramatically compared to the original 120 mm front width
        front = V[:, 1] < -0.13
        self.assertLess(V1[front, 1].min(), -0.20)
        w_before = float(V[front, 0].max() - V[front, 0].min())
        w_after = float(V1[front, 0].max() - V1[front, 0].min())
        self.assertLess(w_after, 0.55 * w_before)
        # Heel stays untouched
        heel = V[:, 1] > 0.04
        self.assertLess(float(np.linalg.norm(G[heel], axis=1).max()) * 1000, 1.0)

    def test_sole_level_moves_bottom_up_and_down_uniformly_without_folds(self):
        body = self._foot_body()
        V, F = self._box(-0.06, 0.06, -0.18, 0.06, 0.0, 0.085)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.sole_level_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual((nt['status'], nt['folds']), ('ok', 0))
        bot = V[:, 2] < 0.005
        top = V[:, 2] > 0.080
        # +100% raises bottom ~45 mm, -100% lowers bottom ~45 mm, top barely moves
        self.assertGreater(float(G[bot, 2].mean()) * 1000, 35.0)
        self.assertLess(float(np.abs(G[top, 2]).max()) * 1000, 5.0)
        self.assertLess(float((V - G)[bot, 2].mean()) * 1000, -35.0)

    def test_shoe_fit_is_horizontal_only_and_shoe_height_is_vertical_only(self):
        body = self._foot_body()
        # Low-instep, narrow shoe: short in X and short in Z
        V, F = self._box(-0.03, 0.03, -0.15, 0.05, 0.0, 0.055)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        Gf, ntf = M.shoe_fit_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual((ntf['status'], ntf['folds']), ('ok', 0))
        self.assertAlmostEqual(float(np.abs(Gf[:, 2]).max()), 0.0, places=6)       # strictly XY only!
        self.assertGreater(ntf['d_lat_max_mm'], 20.0)
        Gh, nth = M.shoe_height_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual((nth['status'], nth['folds']), ('ok', 0))
        self.assertAlmostEqual(float(np.abs(Gh[:, :2]).max()), 0.0, places=6)     # strictly Z only!
        self.assertGreater(nth['d_up_max_mm'], 25.0)
        bot = V[:, 2] < 0.005
        self.assertLess(float(np.abs(Gh[bot, 2]).max()) * 1000, 1.0)              # sole stays grounded!

    def test_shoe_pitch_lifts_toe_and_lowers_heel_without_folds(self):
        body = self._foot_body()
        V, F = self._box(-0.06, 0.06, -0.18, 0.06, 0.0, 0.085)
        role = np.full(len(F), 'primary')
        prov = np.full(len(F), 'tripo')
        G, nt = M.shoe_pitch_morph(V, F, role, prov, None, body, 'r', gd)
        self.assertEqual((nt['status'], nt['folds']), ('ok', 0))
        toe = V[:, 1] < -0.16
        heel = V[:, 1] > 0.04
        self.assertGreater(float(G[toe, 2].mean()) * 1000, 35.0)       # toe lifts clearly upward
        self.assertLess(float(G[heel, 2].mean()) * 1000, -5.0)         # heel drops slightly downward around ankle pivot


class HookTest(unittest.TestCase):
    def test_which_layers_get_which_morph(self):
        w = M.wants
        shoe_set = ['shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch']
        self.assertEqual([w('right_gauntlet_boot', s) for s in ('lower_arm.r', 'lower_arm.l', 'lower_arm_handfit.r', 'lower_arm_handfit.l')], [['glove_size', 'hand_shape']] * 4)
        self.assertEqual([w('right_gauntlet_boot', s) for s in ('lower_leg.r', 'lower_leg.l', 'lower_leg_footfit.r', 'lower_leg_footfit.l')], [['boot_top', 'boot_top_fit'] + shoe_set] * 4)
        self.assertEqual(w('body_armor', 'torso'), [])                 # body armour is not changed (restamp.py relies on it)
        self.assertEqual([w('bare', s) for s in ('lower_arm.r', 'lower_leg.r', 'torso', 'head')], [[]] * 4)
        self.assertTrue(M.BOOT_TOP_OUTFITS)                            # user 2026-12-05: outfit knee shoes too
        self.assertTrue(M.SHOE_FIT)                                    # user 2026-12-12: directional foot fit
        self.assertEqual([w('outfit', s) for s in ('lower_leg.r', 'lower_leg.l')], [['boot_top', 'boot_top_fit'] + shoe_set] * 2)
        self.assertEqual([w('outfit', s) for s in ('foot.r', 'foot.l')], [shoe_set] * 2)
        self.assertEqual([w('outfit', s) for s in ('outfit', 'outfit_above_knee', 'outfit_above_ankle', 'forearm_gen.r', 'hand_gen.l')], [[]] * 5)
        self.assertFalse(M.BOOT_SIZE)
        old = (M.BOOT_TOP_OUTFITS, M.SHOE_FIT, M.SHOE_HEIGHT, M.TOE_POINT, M.SOLE_LEVEL, M.SHOE_PITCH)
        try:
            M.BOOT_TOP_OUTFITS = M.SHOE_FIT = M.SHOE_HEIGHT = M.TOE_POINT = M.SOLE_LEVEL = M.SHOE_PITCH = False
            self.assertEqual(w('outfit', 'lower_leg.r'), [])
            self.assertEqual(w('outfit', 'foot.r'), [])
        finally:
            M.BOOT_TOP_OUTFITS, M.SHOE_FIT, M.SHOE_HEIGHT, M.TOE_POINT, M.SOLE_LEVEL, M.SHOE_PITCH = old

    def test_bones(self):
        bones = {'forearm.r': (ELBOW, WRIST), 'hand.r': (WRIST, HAND), 'thigh.l': (HIP, KNEE)}
        np.testing.assert_allclose(M.arm_chain(bones, 'r'), CHAIN)
        self.assertIsNone(M.arm_chain(bones, 'l'))
        self.assertIsNone(M.thigh_bone(bones, 'r'))
        np.testing.assert_allclose(M.thigh_bone(bones, 'l'), (HIP, KNEE))

    def test_seam_vertices(self):
        V, F = glove(n=8, rings=4)
        prov = np.array(['tripo'] * len(F), dtype='<U8')
        V2 = np.vstack([V, [[0.02, 0, 1]]])                            # an end-cap fan over the first row
        fan = np.array([[len(V), (j + 1) % 8, j] for j in range(8)])
        lay = Mesh(V2, np.vstack([F, fan]), 'primary', 0, np.r_[prov, ['endcap'] * 8])
        ring = {'P': V[8:16].copy()}                                   # the second row is a seam ring
        pinned, skip = M._seam_vertices(lay, [ring])
        np.testing.assert_array_equal(np.flatnonzero(pinned), np.arange(8, 16))
        np.testing.assert_array_equal(np.flatnonzero(skip), [len(V)])

    def test_the_glb_carries_the_target_after_fill(self):
        import build
        import glbread2
        V, F = glove(n=8, rings=5)
        G, _ = M.radial_slim(V, F, None, arm_body(), CHAIN)
        lay = Mesh(V, F, 'primary', 0, 'tripo')
        U1 = V * [1, 1.1, 1]
        d = Path(tempfile.mkdtemp())
        (d / 'a.glb').write_bytes(glb_bytes(lay, U1, extra={'glove_size': V + G}))
        (d / 'b.glb').write_bytes(glb_bytes(lay, U1))
        problems, info = build.check_glb(d / 'a.glb', need_morph=True)
        self.assertEqual((problems, info['targets']), ([], ['fill', 'glove_size']))
        V0 = glbread2.read(d / 'a.glb')[0]
        Dg = glbread2.read(d / 'a.glb', morph='glove_size')[0] - V0
        np.testing.assert_allclose(Dg, G[F].reshape(-1, 3), atol=1e-6)
        np.testing.assert_allclose(glbread2.read(d / 'a.glb', morph='fill')[0], glbread2.read(d / 'b.glb', morph='fill')[0], atol=0)
        self.assertEqual(build.check_glb(d / 'b.glb', need_morph=True)[1]['targets'], ['fill'])


if __name__ == '__main__':
    unittest.main(verbosity=1)
