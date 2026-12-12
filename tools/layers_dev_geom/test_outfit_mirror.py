"""Tests of tools/layers/outfit_mirror.py (the Mirror control of an outfit unit, user 2026-11-29): the choice and its spec, the model plane, the
split, and the mirrored mesh on synthetic closed meshes (welded seam, no open edges added, parts swapped, centre snap), the hand join of a
choice (Mirrored / Wrist / Elbow, Left only) and the editor's hands rule (`preview_faces`). The hands of the BUILD are the layer code's:
tools/layers/test_build.py (RealCodeTest).

    python tools/layers/test_outfit_mirror.py          (numpy only: no model, game body or GPU)
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import outfit_mirror as om  # noqa: E402

NAMES = ['spine_01.x', 'forearm_stretch.l', 'forearm_stretch.r', 'hand.l', 'hand.r']
HEIGHT = 1.8


def ellipsoid(centre, radii, nu=24, nv=12, turn=0.):
    """A closed lat-long ellipsoid (outward winding): (V, F). `turn` rotates the meridians about the y axis (radians)."""
    V = [[0., 1., 0.]]
    for j in range(1, nv):
        t = np.pi * j / nv
        for i in range(nu):
            p = 2 * np.pi * i / nu + turn
            V.append([np.sin(t) * np.cos(p), np.cos(t), np.sin(t) * np.sin(p)])
    V.append([0., -1., 0.])
    F = []
    ring = lambda j, i: 1 + (j - 1) * nu + i % nu  # noqa: E731
    for i in range(nu):
        F.append([0, ring(1, i + 1), ring(1, i)])
        F.append([len(V) - 1, ring(nv - 1, i), ring(nv - 1, i + 1)])
    for j in range(1, nv - 1):
        for i in range(nu):
            a, b, c, d = ring(j, i), ring(j, i + 1), ring(j + 1, i + 1), ring(j + 1, i)
            F += [[a, b, c], [a, c, d]]
    V = np.asarray(V) * np.asarray(radii) + np.asarray(centre)
    F = np.asarray(F, np.int64)
    vol = np.einsum('ij,ij->', V[F[:, 0]] - V.mean(0), np.cross(V[F[:, 1]] - V.mean(0), V[F[:, 2]] - V.mean(0)))
    return V, (F if vol > 0 else F[:, [0, 2, 1]])


def join(*meshes):
    Vs, Fs, base = [], [], 0
    for V, F in meshes:
        Vs.append(V)
        Fs.append(F + base)
        base += len(V)
    return np.concatenate(Vs), np.concatenate(Fs)


def run(V, F, role, part, side, snap_pct, **kw):
    return om.mirror_arrays(V, V.copy(), F, role, part, np.full(len(F), 'tripo', '<U8'), NAMES, side=side, plane_u=0., x0=0., left_sign=1.,
                            snap_u=snap_pct / 100. * HEIGHT, **kw)


def tri_heights(V, F):
    t = V[F]
    e = np.stack([np.linalg.norm(t[:, i] - t[:, (i + 1) % 3], axis=1) for i in range(3)], 1)
    area = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1) / 2
    return 2 * area / e.max(1)


def reflection_missing(V):
    key = lambda P: set(map(tuple, np.round(P, 9)))  # noqa: E731
    R = V * np.array([-1., 1., 1.])
    return len(key(R) - key(V))


def body_mesh(turn=np.pi / 2 + 0.0002):
    """A torso whose meridian lies 0.1 mm off the plane x = 0: a plain split leaves a row of sliver triangles there."""
    V, F = ellipsoid([0., 0.9, 0.], [0.25, 0.9, 0.15], turn=turn)
    return V, F, np.full(len(F), 'primary', '<U10'), np.zeros(len(F), np.int64)


def figure():
    """Torso + two arms (closed capsules along x; the left is +x). Left: forearm primary, hand skin (the bare anchor). Right: forearm tertiary,
    hand secondary (a glove)."""
    bV, bF = ellipsoid([0., 0.9, 0.], [0.25, 0.9, 0.15], turn=0.1)
    lV, lF = ellipsoid([0.6, 1.3, 0.], [0.26, 0.045, 0.045], nu=12, nv=40)
    rV, rF = ellipsoid([-0.6, 1.3, 0.], [0.25, 0.04, 0.04], nu=12, nv=40)
    # (the arm's long axis must be x: swap the ellipsoid's pole axis y with x)
    for A in (lV, rV):
        c = A.mean(0)
        A[:] = (A - c)[:, [1, 0, 2]] * np.array([1., 1., 1.]) + c
    lV[:, 0] = (lV[:, 0] - 0.6) / 0.045 * 0.26 + 0.6
    lV[:, 1] = (lV[:, 1] - 1.3) / 0.26 * 0.045 + 1.3
    rV[:, 0] = (rV[:, 0] + 0.6) / 0.04 * 0.25 - 0.6
    rV[:, 1] = (rV[:, 1] - 1.3) / 0.25 * 0.04 + 1.3
    lF, rF = lF[:, [0, 2, 1]], rF[:, [0, 2, 1]]                     # (the swap of two axes turned them inside out)
    V, F = join((bV, bF), (lV, lF), (rV, rF))
    cx = V[F].mean(1)[:, 0]
    nb, nl = len(bF), len(lF)
    part = np.zeros(len(F), np.int64)
    role = np.full(len(F), 'primary', '<U10')
    left, right = np.arange(len(F)) >= nb, np.arange(len(F)) >= nb + nl
    left &= ~right
    part[left] = np.where(cx[left] >= 0.7, NAMES.index('hand.l'), NAMES.index('forearm_stretch.l'))
    part[right] = np.where(cx[right] <= -0.7, NAMES.index('hand.r'), NAMES.index('forearm_stretch.r'))
    role[left & (cx >= 0.7)] = 'skin'
    role[right] = 'tertiary'
    role[right & (cx <= -0.7)] = 'secondary'
    return V, F, role, part


class ChoiceTests(unittest.TestCase):
    def test_normalise_spec_parse(self):
        self.assertIsNone(om.normalise(None))
        self.assertIsNone(om.normalise('none'))
        self.assertEqual(om.normalise('left'), {'side': 'left', 'snap': om.SNAP_DEFAULT})
        self.assertEqual(om.normalise('right', 0.449), {'side': 'right', 'snap': 0.4})
        self.assertEqual(om.spec(om.normalise('left', 1)), 'left:1.0')
        self.assertIsNone(om.spec(None))
        for text in ('left:1.0', 'right:0.0', 'left:3.0'):
            self.assertEqual(om.spec(om.parse(text)), text)
        self.assertEqual(om.spec(om.parse('left')), f'left:{om.SNAP_DEFAULT:.1f}')
        self.assertIsNone(om.parse('none'))
        for bad in (('up', None), ('left', -0.1), ('left', om.SNAP_MAX + 0.1), ('left', True), ('left', 'x'), ('left', float('nan'))):
            with self.assertRaises(ValueError):
                om.normalise(*bad)
        with self.assertRaises(ValueError):
            om.parse('left:abc')

    def test_hand_join_choice_and_spec(self):
        """The hand join (user 2026-11-29; Left only): the wrist is the default and has no key / suffix, so every choice made before it existed is
        still valid and keeps its spec; Right has none."""
        self.assertEqual(om.HAND_JOINS, ('mirrored', 'wrist', 'elbow'))
        self.assertEqual(om.normalise('left', 1.0), {'side': 'left', 'snap': 1.0})
        self.assertEqual(om.normalise('left', 1.0, 'wrist'), {'side': 'left', 'snap': 1.0})
        self.assertEqual(om.normalise('left', 1.0, 'elbow'), {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})
        self.assertEqual(om.normalise('left', 0.5, 'mirrored'), {'side': 'left', 'snap': 0.5, 'hand_join': 'mirrored'})
        self.assertEqual(om.normalise('right', 1.0, 'elbow'), {'side': 'right', 'snap': 1.0})          # Right has none
        self.assertEqual([om.spec(om.normalise('left', 1.0, j)) for j in om.HAND_JOINS], ['left:1.0:mirrored', 'left:1.0', 'left:1.0:elbow'])
        self.assertEqual(om.spec(om.normalise('right', 1.0, 'elbow')), 'right:1.0')
        for text, want in (('left:1.0', 'wrist'), ('left', 'wrist'), ('left:1.0:wrist', 'wrist'), ('left:1.0:elbow', 'elbow'), ('left::mirrored', 'mirrored'),
                           ('right:2.0:elbow', None), ('none', None)):
            self.assertEqual(om.hand_join_of(om.parse(text)), want, text)
            self.assertEqual(om.spec(om.parse(om.spec(om.parse(text)))), om.spec(om.parse(text)))      # the spec round-trips
        self.assertEqual(om.spec(om.parse('left:1.0:wrist')), 'left:1.0')
        for bad in ('left:1.0:wrists', 'left:1.0:up'):
            with self.assertRaises(ValueError):
                om.parse(bad)
        with self.assertRaises(ValueError):
            om.normalise('left', 1.0, 'knee')

    def test_read_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod = Path(tmp)
            self.assertIsNone(om.read_choice(mod))
            self.assertIsNone(om.read_choice(mod, strict=True))                # no file = no mirror, also strictly
            (mod / om.CHOICE_FILE).write_text(json.dumps({'mirror': 'right', 'snap': 0.5, 'updated': 'x'}))
            self.assertEqual(om.read_choice(mod), {'side': 'right', 'snap': 0.5})
            (mod / om.CHOICE_FILE).write_text(json.dumps({'mirror': 'left', 'snap': 1.0, 'hand_join': 'elbow', 'updated': 'x'}))
            self.assertEqual(om.read_choice(mod), {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})
            (mod / om.CHOICE_FILE).write_text(json.dumps({'mirror': 'left', 'snap': 1.0, 'hand_join': 'wrist'}))      # explicit default = no key
            self.assertEqual(om.read_choice(mod), {'side': 'left', 'snap': 1.0})
            (mod / om.CHOICE_FILE).write_text(json.dumps({'mirror': 'left', 'snap': 1.0, 'hand_join': 'knee'}))
            with self.assertRaises(ValueError):
                om.read_choice(mod, strict=True)
            (mod / om.CHOICE_FILE).write_text(json.dumps({'mirror': 'right', 'snap': 0.5, 'updated': 'x'}))
            (mod / om.CHOICE_FILE).write_text('{"mirror": "sideways"}')
            self.assertIsNone(om.read_choice(mod))
            with self.assertRaises(ValueError):                                # the build never falls back to "unmirrored" on a bad file
                om.read_choice(mod, strict=True)
            (mod / om.CHOICE_FILE).write_text('not json')
            with self.assertRaises(ValueError):
                om.read_choice(mod, strict=True)

    def test_plane_review(self):
        self.assertEqual(om.plane_review({'mirror': {'enabled': True, 'plane_x_mesh': -0.008}})[0], -0.008)
        self.assertEqual(om.plane_review({'mirror': {'enabled': False, 'plane_x_mesh': 5}, 'parts': {'fit': {'used': 'icp', 'translation': [0.01, 0, 0]}}})[0], 0.01)
        self.assertEqual(om.plane_review({})[0], 0.)
        self.assertEqual(om.left_sign_review({'mirror': {'base_symmetry': {'left_mean_x': -0.3}}}), -1.)
        self.assertEqual(om.left_sign_review({}), 1.)


class SplitTests(unittest.TestCase):
    def test_split_keeps_area_winding_and_shares_the_new_vertices(self):
        V = np.array([[-1., 0, 0], [1, 0, 0], [0, 1, 0], [0, -1, 0], [2, 1, 0], [0, 2, 0]])
        F = np.array([[0, 1, 2], [1, 0, 3], [1, 4, 2], [2, 5, 2]])           # two crossing triangles sharing an edge, one whole, one degenerate
        d = V[:, 0].copy()
        sp = om.split_faces(F, d)
        P = np.concatenate([V, V[sp['pairs'][:, 0]] + sp['t'][:, None] * (V[sp['pairs'][:, 1]] - V[sp['pairs'][:, 0]])])
        self.assertEqual(len(sp['pairs']), 1)                                 # the shared crossing edge 0-1 gets ONE vertex (2 and 3 are on the plane)
        np.testing.assert_allclose(P[len(V):, 0], 0., atol=1e-12)
        area = lambda Fs: 0.5 * np.cross(P[Fs[:, 1]] - P[Fs[:, 0]], P[Fs[:, 2]] - P[Fs[:, 0]])[:, 2]  # noqa: E731  (signed: z normal)
        whole = area(F[:3])
        for side, sign in (('pos', 1), ('neg', -1)):
            faces, parent = sp[side]
            self.assertTrue((sign * P[faces][:, :, 0] >= -1e-12).all())
            for f in range(3):
                got = area(faces[parent == f])
                self.assertTrue((np.sign(got) == np.sign(whole[f])).all())    # the winding of the parent
        total = sum(area(sp[s][0][sp[s][1] == f]).sum() for s in ('pos', 'neg') for f in range(3))
        self.assertAlmostEqual(total, whole.sum())
        self.assertEqual(sp['flat'].tolist(), [3])                            # all its corners on the plane: in neither half


class MirrorTests(unittest.TestCase):
    def test_plain_split_is_closed_symmetric_and_welded(self):
        V, F, role, part = body_mesh()
        self.assertEqual(len(om.open_edges(F)), 0)
        for side in om.SIDES:
            out = run(V, F, role, part, side, 0.)
            n = out['notes']
            self.assertEqual(n['open_edges'], 0)                              # no gap at the seam, nothing opened
            self.assertEqual(reflection_missing(out['V']), 0)
            self.assertEqual(n['centre']['snapped_vertices'], 0)             # snap 0 = a plain split
            self.assertGreater(n['centre']['split_edges'], 0)
            self.assertEqual(n['seam_vertices_shared'], n['centre']['split_edges'] + 2)   # + the two poles, on the plane already
            # every edge is used by exactly two faces with opposite directions (a consistent closed surface)
            d = np.concatenate([out['F'][:, [0, 1]], out['F'][:, [1, 2]], out['F'][:, [2, 0]]])
            self.assertEqual(len(np.unique(d, axis=0)), len(d))
            # the kept half lies on its side, the copy is its reflection with the winding flipped
            keep = 1. if side == 'left' else -1.
            own, copy = out['F'][~out['mirrored']], out['F'][out['mirrored']]
            self.assertTrue((keep * out['V'][own][:, :, 0] >= 0).all())
            np.testing.assert_allclose(out['V'][copy][:, [0, 2, 1]] * np.array([-1., 1., 1.]), out['V'][own], atol=1e-12)
            np.testing.assert_array_equal(out['parent'][~out['mirrored']], out['parent'][out['mirrored']])
            self.assertTrue((out['role'] == 'primary').all())
            self.assertTrue(set(out['prov'][out['mirrored']]) == {'mirror'} and set(out['prov'][~out['mirrored']]) == {'tripo'})

    def test_centre_snap_removes_the_slivers(self):
        V, F, role, part = body_mesh()
        plain = run(V, F, role, part, 'left', 0.)
        self.assertGreater(plain['notes']['seam_faces']['thinner_than_1mm'], 10)          # the row 0.1 mm off the plane
        out = run(V, F, role, part, 'left', om.SNAP_DEFAULT)
        n = out['notes']
        self.assertEqual(n['seam_faces']['thinner_than_1mm'], 0)                          # no face thinner than 1 mm along the seam
        self.assertGreater(n['centre']['snapped_vertices'], 10)
        self.assertEqual(n['centre']['split_edges'], 0)                                    # everything near the plane was moved, nothing cut
        self.assertEqual(n['open_edges'], 0)
        self.assertEqual(reflection_missing(out['V']), 0)
        self.assertLess(n['faces_out'], plain['notes']['faces_out'])
        # nothing moved further than the snap distance
        seam = np.abs(out['V'][:, 0]) < 1e-12
        self.assertEqual(int(seam.sum()), n['seam_vertices_shared'])
        self.assertGreater(tri_heights(out['V'], out['F']).min(), 1e-3)

    def test_snap_only_moves_the_ends_of_crossing_edges(self):
        """A surface that comes within the snap band without crossing the plane (the inside of a thigh) is not welded to its reflection."""
        V, F = join(ellipsoid([0.06, 0.5, 0.], [0.05, 0.4, 0.05]), ellipsoid([-0.06, 0.5, 0.], [0.05, 0.4, 0.05]))   # two legs, 10 mm from the plane
        role, part = np.full(len(F), 'primary', '<U10'), np.zeros(len(F), np.int64)
        out = run(V, F, role, part, 'left', 2.0)                                           # band 36 mm
        n = out['notes']
        self.assertEqual((n['centre']['snapped_vertices'], n['centre']['split_edges'], n['seam_vertices_shared']), (0, 0, 0))
        self.assertEqual((n['open_edges'], n['faces_out']), (0, len(F)))
        self.assertGreater(np.abs(out['V'][:, 0]).min(), 0.009)

    def test_the_plain_half_keeps_its_own_hands(self):
        """mirror_arrays itself is the plain half + reflection for Left and Right alike (the hand join is the layer code's / the editor's): with Left
        the left half's own (bare) hand is kept and reflected, with Right the right half's own (glove). This is what the 'mirrored' join builds,
        and what Right always builds (no hand cut at all)."""
        V, F, role, part = figure()
        self.assertEqual(len(om.open_edges(F)), 0)
        for side, own, other, hand in (('left', 'skin', 'secondary', 'hand.l'), ('right', 'secondary', 'skin', 'hand.r')):
            out = run(V, F, role, part, side, om.SNAP_DEFAULT)
            n = out['notes']
            self.assertNotIn('wrist', n)
            self.assertIn(own, set(out['role']))                                           # the chosen half's own hand, on both sides
            self.assertNotIn(other, set(out['role']))
            self.assertEqual(n['open_edges'], 0)
            self.assertEqual(reflection_missing(out['V']), 0)
            src = set(np.flatnonzero(part == NAMES.index(hand)).tolist())                   # every source face of the chosen hand, whole, no cut
            self.assertEqual(set(out['parent'][out['role'] == own].tolist()), src)
            self.assertEqual(int((out['role'] == own).sum()), 2 * len(src))                 # once in place, once reflected
            cx = out['V'][out['F']].mean(1)[:, 0]
            names = np.array(NAMES)[out['part']]
            for sd, on_side in (('.l', cx > 0), ('.r', cx < 0)):                           # body parts swapped with the side
                self.assertFalse(any(nm.endswith('.r' if sd == '.l' else '.l') for nm in names[on_side]))
        with self.assertRaises(TypeError):                                                 # the old graft's switches are gone
            run(V, F, role, part, 'left', om.SNAP_DEFAULT, tips=False)

    def test_preview_faces_follows_the_hand_join(self):
        """The editor's rule (mirror3d.js). Left + wrist: the hand.l faces are not shown and every hand.r face is; elbow: the forearm_stretch faces
        too; mirrored and Right: the kept half as it is (Right has no join, whatever is asked)."""
        V, F, role, part = figure()
        ids = lambda *names: set(np.flatnonzero(np.isin(part, [NAMES.index(n) for n in names])).tolist())   # noqa: E731
        hand_l, hand_r = ids('hand.l'), ids('hand.r')
        fore_l, fore_r = ids('forearm_stretch.l'), ids('forearm_stretch.r')
        left = run(V, F, role, part, 'left', om.SNAP_DEFAULT)
        kept = set(left['parent'].tolist())
        shown = set(om.preview_faces(left['parent'], part, NAMES, 'left'))                      # (the default join is the wrist)
        self.assertTrue(hand_r <= shown and not (hand_l & shown))
        self.assertEqual(shown - hand_r, kept - hand_l)                                         # nothing else changes
        self.assertTrue(fore_l <= shown and not (fore_r & shown))                               # the forearms stay the kept half's
        wrist = set(om.preview_faces(left['parent'], part, NAMES, 'left', 'wrist'))
        self.assertEqual(wrist, shown)
        elbow = set(om.preview_faces(left['parent'], part, NAMES, 'left', 'elbow'))
        self.assertTrue((hand_r | fore_r) <= elbow and not ((hand_l | fore_l) & elbow))
        self.assertEqual(elbow - hand_r - fore_r, kept - hand_l - fore_l)
        self.assertTrue(fore_r - kept <= elbow)                                                 # the right forearm is taken from the other half
        self.assertEqual(set(om.preview_faces(left['parent'], part, NAMES, 'left', 'mirrored')), kept)
        right = run(V, F, role, part, 'right', om.SNAP_DEFAULT)
        for join in om.HAND_JOINS:
            self.assertEqual(set(om.preview_faces(right['parent'], part, NAMES, 'right', join)), set(right['parent'].tolist()))
        # a model without hand.r labels keeps the chosen side's hand
        no_r = np.where(part == NAMES.index('hand.r'), NAMES.index('forearm_stretch.r'), part)
        self.assertEqual(set(om.preview_faces(left['parent'], no_r, NAMES, 'left')), kept)

    def test_game_plane_differs_from_the_model_plane(self):
        """The cut is made on the model's own plane; in game space the seam lands exactly on x0 and the halves never cross it."""
        V, F, role, part = body_mesh()
        G = V + np.array([0.004, 0., 0.])                                                  # aligned 4 mm off: the model plane is at x = 0.004
        out = om.mirror_arrays(V, G, F, role, part, np.full(len(F), 'tripo', '<U8'), NAMES, side='left', plane_u=0., x0=0., left_sign=1.,
                               snap_u=0.018)
        n = out['notes']
        self.assertAlmostEqual(n['game']['seam_shift_mm_max'], 4.0, places=2)
        self.assertEqual(n['open_edges'], 0)
        self.assertEqual(reflection_missing(out['V']), 0)
        own = out['F'][~out['mirrored']]
        self.assertTrue((out['V'][own][:, :, 0] >= 0).all())
        far = np.abs(out['V'][:, 0]) > 0.2                                                 # beyond the fade nothing moved
        self.assertTrue(np.isin(np.round(np.abs(out['V'][far][:, 0]), 9), np.round(np.abs(G[:, 0]), 9)).all())

    def test_remove_paint_follows_the_kept_half(self):
        """Faces painted `remove` (user 2026-12-05) are deleted and their hole closed in the post-select shadow, BEFORE the mirror
        (tools/tripo_pipeline/mesh_remove.py), per ORIGINAL face: so the half that is kept decides. A patch removed on the anatomical left is
        gone on both sides with Mirror Left and on neither side with Mirror Right; the mirrored mesh stays closed either way."""
        sys.path.insert(0, str(HERE.parents[1] / 'tools' / 'tripo_pipeline'))
        import mesh_remove
        V, F, role, part = body_mesh()
        cen = V[F].mean(1)
        patch = (cen[:, 0] > 0.08) & (cen[:, 2] > 0.02) & (np.abs(cen[:, 1] - 0.9) < 0.25)       # on the left (+x) front, clear of the plane
        self.assertGreater(int(patch.sum()), 6)
        role = role.copy()
        role[patch] = 'accent'                                                                  # what stood there (e.g. a strap)
        res = mesh_remove.remove(V, F, patch, labels=role)
        self.assertEqual((res.info['holes'], res.info['trims']), (1, 0))
        V2, F2, role2, part2 = res.V, res.F, role[res.parent], part[res.parent]
        self.assertNotIn('accent', set(role2))
        self.assertEqual(len(om.open_edges(F2)), 0)
        fill = np.flatnonzero(res.filled)
        for side, both in (('left', True), ('right', False)):
            out = run(V2, F2, role2, part2, side, 1.0)
            self.assertEqual(out['notes']['open_edges'], 0)
            self.assertEqual(reflection_missing(out['V']), 0)
            from_fill = np.isin(out['parent'], fill)
            self.assertEqual(bool(from_fill.any()), both)
            if both:                                                                            # the closed hole, and its reflection
                self.assertEqual(int(from_fill[out['mirrored']].sum()), int(from_fill[~out['mirrored']].sum()))
                self.assertEqual(int(from_fill[~out['mirrored']].sum()), len(fill))
        # for comparison: without the removal Mirror Left carries the patch to both sides
        out = run(V, F, role, part, 'left', 1.0)
        self.assertEqual(int((out['role'] == 'accent').sum()), 2 * int(patch.sum()))

    def test_bad_side(self):
        V, F, role, part = body_mesh()
        with self.assertRaises(ValueError):
            run(V, F, role, part, 'none', 1.0)


if __name__ == '__main__':
    unittest.main()
