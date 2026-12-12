"""Tests of tools/layers/layer_mirror.py (Mirror in Aligned, user 2026-12-10): the choice / names / fingerprint, the mirror of a built layer on
synthetic meshes (asymmetric, with the two morph targets of the shoulder split), the reflection of an arm end, the GLB round trip, and one
whole mirror build of a synthetic source build on the real gnome body (temp folders only; skipped without the body cache).

Run: python tools/layers/test_layer_mirror.py        (about 10 s; no GPU)
"""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import layer_mirror as lm  # noqa: E402

COMBOS = ((0., 0.), (.5, .5), (1., 1.), (1., 0.), (0., 1.), (.5, 1.), (1., .5))     # (Amount, Shoulders)


def tube(n=24, rows=9, radius=0.20, z0=0.5, z1=1.3, open_ends=True, phase=0.13, bulge=0.06):
    """An asymmetric tube around the z axis that crosses the plane x = 0: a bulge on x > 0, vertices off the plane (`phase`), the two end
    rows as rings. Faces wound outwards. Returns V, F, row index per vertex."""
    V, row = [], []
    for i in range(rows):
        z = z0 + (z1 - z0) * i / (rows - 1)
        for j in range(n):
            a = 2 * np.pi * (j + phase + 0.2 * np.sin(3 * i)) / n
            r = radius * (1 + 0.15 * np.sin(2 * a + i)) + bulge * max(np.cos(a), 0.) * np.sin(np.pi * i / (rows - 1))
            V.append((r * np.cos(a), r * np.sin(a), z))
            row.append(i)
    F = []
    for i in range(rows - 1):
        for j in range(n):
            a, b, c, d = i * n + j, i * n + (j + 1) % n, (i + 1) * n + j, (i + 1) * n + (j + 1) % n
            F += [(a, b, d), (a, d, c)]
    return np.array(V, float), np.array(F, np.int64), np.array(row)


def moves(V, row, rows=9):
    """An asymmetric outward move (nothing at the two rings) and a shoulder weight rising with z."""
    rad = V.copy()
    rad[:, 2] = 0.
    rad /= np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-12)
    amp = 0.03 + 0.02 * np.sin(5 * V[:, 2] + 2 * np.arctan2(V[:, 1], V[:, 0]))
    D = rad * amp[:, None] + np.c_[0.004 * np.sin(9 * V[:, 2]), np.zeros(len(V)), 0.003 * np.cos(7 * V[:, 0])]
    D[(row == 0) | (row == rows - 1)] = 0.
    t = np.clip((V[:, 2] - 0.8) / 0.3, 0., 1.)
    return D, t * t * (3 - 2 * t)


def positions(r, a, b):
    w = r['w'] if r['w'] is not None else np.zeros(len(r['V']))
    return r['V'] + (a * (1 - w) + b * w)[:, None] * r['D']


def symmetric(P, x0=0., tol=1e-9):
    from scipy.spatial import cKDTree
    R = P.copy()
    R[:, 0] = 2 * x0 - R[:, 0]
    return float(cKDTree(P).query(R)[0].max()) <= tol


class ChoiceTest(unittest.TestCase):
    def test_choice_names_and_fingerprint(self):
        self.assertIsNone(lm.normalise(None))
        self.assertIsNone(lm.normalise('none', 2.0))
        self.assertEqual(lm.normalise('left'), {'side': 'left', 'snap': 1.0})
        self.assertEqual(lm.normalise('right', 0.449), {'side': 'right', 'snap': 0.4})
        for bad in (('up', 1.0), ('left', -1), ('left', 3.5), ('left', True), ('left', 'x'), ('left', float('nan'))):
            with self.assertRaises(ValueError):
                lm.normalise(*bad)
        self.assertEqual((lm.tag('0p2', 'left'), lm.tag('0p4c', 'right', 'hand')), ('0p2__mleft', '0p4c__hand__mright'))
        self.assertEqual((lm.pointer_name('0p2', 'left'), lm.pointer_name('0p2', 'right', 'hand')),
                         ('current_0p2__mleft.json', 'current_0p2__hand__mright.json'))
        src = {'status': 'ok', 'kind': 'outfit', 'build_id': '0p2-aaaaaaaaaaaa', 'fingerprint': 'f' * 64}
        fp = lm.fingerprint(src, 'left', 1.0)
        self.assertEqual(fp, lm.fingerprint(dict(src), 'left', 1.04))                       # (the snap as it is stored: steps of 0.1)
        others = [lm.fingerprint(src, 'right', 1.0), lm.fingerprint(src, 'left', 1.5), lm.fingerprint(src | {'build_id': '0p2-bbbbbbbbbbbb'}, 'left', 1.0),
                  lm.fingerprint(src | {'fingerprint': 'e' * 64}, 'left', 1.0)]
        self.assertEqual(len({fp, *others}), 5)
        with self.assertRaises(ValueError):
            lm.fingerprint({'build_id': 'x'}, 'left', 1.0)
        rec = {'fingerprint': fp, 'aligned_mirror': {'side': 'left', 'snap': 1.0, 'source_build_id': src['build_id']}}
        self.assertIsNone(lm.current_problem(rec, src, 'left', 1.0))
        self.assertEqual(lm.current_problem(rec, src, 'left', 2.0), 'another mirror choice')
        self.assertEqual(lm.current_problem(rec, src | {'build_id': '0p2-cccccccccccc'}, 'left', 1.0), 'the source build changed')
        self.assertEqual(lm.current_problem(rec, src | {'fingerprint': 'd' * 64}, 'left', 1.0), 'the mirror code or the source changed')
        self.assertEqual(lm.current_problem({'fingerprint': fp}, src, 'left', 1.0), 'not a mirror build')
        self.assertIsNone(lm.source_problem(src))
        self.assertIn('mirrored in 3D', lm.source_problem(src | {'mirror': 'left:1.0'}))
        self.assertIn('outfit', lm.source_problem(src | {'kind': 'body_armor'}))
        self.assertIn('itself', lm.source_problem(src | {'aligned_mirror': {}}))
        self.assertIsNotNone(lm.source_problem(None))

    def test_not_a_build_dependency(self):
        import build
        self.assertNotIn('tools/layers/layer_mirror.py', build.CODE_DEPS)
        for name in ('layers.py', 'geodiv.py', 'build.py', 'shell_slots.py', 'outfit_mirror.py'):
            self.assertNotIn('layer_mirror', (HERE / name).read_text(encoding='utf-8'), name)


class MirrorLayerTest(unittest.TestCase):
    def layer(self):
        V, F, row = tube()
        D, w = moves(V, row)
        role = np.where(np.isin(row[F].min(1), (0, 7)), 'skin', 'primary')
        prov = np.where(np.arange(len(F)) % 5 == 0, 'endcap', 'tripo')
        return V, F, role, prov, D, w, row

    def rings_only(self, r, z=(0.5, 1.3)):
        """The only open edges are on the two rings (a ring cut by the plane has one more edge per cut); none along the seam, none used thrice."""
        n = r['notes']
        oe = lm.open_edges(r['F'])
        self.assertEqual((len(oe), n['seam_open_edges'], n['nonmanifold_edges']), (n['open_edges'], 0, 0), n)
        zs = r['V'][oe][..., 2]
        self.assertTrue((np.isclose(zs, z[0], atol=2e-3) | np.isclose(zs, z[1], atol=2e-3)).all())
        self.assertTrue((np.isclose(zs[:, 0], zs[:, 1], atol=2e-3)).all())
        self.assertLessEqual(abs(n['open_edges'] - n['open_edges_in']), 4)

    def check(self, r, side, sign=1.):
        n = r['notes']
        self.rings_only(r)
        self.assertEqual(lm.turning(r['V'], r['F'], r['D']).sum(), 0)
        self.assertEqual(n['fold_guard']['left'], 0)
        seam = np.abs(r['V'][:, 0]) <= 1e-12
        self.assertEqual(int(seam.sum()), n['seam_vertices'])
        self.assertGreater(n['seam_vertices'], 10)
        for a, b in COMBOS:
            P = positions(r, a, b)
            self.assertLessEqual(float(np.abs(P[seam, 0]).max()), 1e-12, (a, b))                         # no gap at the plane at any slider mix
            self.assertTrue(symmetric(P), (a, b))
            keep = sign if side == 'left' else -sign
            src = ~r['mirrored']
            self.assertGreaterEqual(float((keep * P[r['F'][src]][..., 0]).min()), -1e-12, (a, b))        # the kept half never crosses
        # every face is there once per half, the reflected ones with the winding flipped and their own provenance
        self.assertEqual(int(r['mirrored'].sum()) * 2, len(r['F']))
        self.assertEqual(set(r['prov'][r['mirrored']].tolist()), {'mirror', 'endcap'})
        self.assertEqual(set(r['prov'][~r['mirrored']].tolist()), {'tripo', 'endcap'})
        c = r['V'][r['F']].mean(1)
        nrm = np.cross(r['V'][r['F'][:, 1]] - r['V'][r['F'][:, 0]], r['V'][r['F'][:, 2]] - r['V'][r['F'][:, 0]])
        self.assertGreater(float(((c[:, :2] * nrm[:, :2]).sum(1) > 0).mean()), 0.99)                     # still wound outwards, both halves

    def test_both_sides_with_the_two_morph_targets(self):
        V, F, role, prov, D, w, _ = self.layer()
        for side in lm.SIDES:
            r = lm.mirror_layer(V, F, role, prov, D, w, side=side, x0=0., left_sign=1., snap_m=0.012)
            self.check(r, side)
            self.assertGreater(r['notes']['snapped_vertices'], 0)
            self.assertEqual(len(r['w']), len(r['V']))
        left = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.012)
        right = lm.mirror_layer(V, F, role, prov, D, w, side='right', x0=0., left_sign=1., snap_m=0.012)
        self.assertNotEqual(left['notes']['kept_faces'], 0)
        self.assertGreater(abs(float(left['V'][:, 0].max()) - float(right['V'][:, 0].max())), 0.01)       # the bulge is only on one side
        flipped = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=-1., snap_m=0.012)
        self.assertAlmostEqual(float(flipped['V'][:, 0].max()), float(right['V'][:, 0].max()), places=9)  # left is where the body says it is

    def test_plane_offset_and_single_target(self):
        V, F, role, prov, D, _w, _ = self.layer()
        V = V + np.array([0.37, 0., 0.])
        r = lm.mirror_layer(V, F, role, prov, D, None, side='right', x0=0.37, left_sign=1., snap_m=0.01)
        self.assertIsNone(r['w'])
        seam = np.abs(r['V'][:, 0] - 0.37) <= 1e-12
        self.assertEqual(int(seam.sum()), r['notes']['seam_vertices'])
        for t in (0., .5, 1.):
            self.assertTrue(symmetric(r['V'] + t * r['D'], 0.37))
        self.rings_only(r)

    def test_snap_zero_is_a_plain_split(self):
        V, F, role, prov, D, w, _ = self.layer()
        plain = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.)
        snapped = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.02)
        self.assertEqual(plain['notes']['snapped_vertices'], 0)
        self.assertGreater(plain['notes']['split_edges'], snapped['notes']['split_edges'])
        self.assertGreaterEqual(snapped['notes']['seam_faces']['thinnest_mm'], plain['notes']['seam_faces']['thinnest_mm'])
        self.check(plain, 'left')

    def test_a_move_across_the_plane_is_stopped_on_it(self):
        V, F, role, prov, D, w, _ = self.layer()
        d = V[:, 0]
        pick = np.flatnonzero((d > 0.03) & (d < 0.06) & (np.linalg.norm(D, axis=1) > 0))[:3]
        D = D.copy()
        D[pick, 0] = -0.2                                              # would end 14 cm beyond the plane
        r = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.012)
        self.assertGreaterEqual(r['notes']['stopped_vertices'], 3)
        for a, b in COMBOS:
            P = positions(r, a, b)
            self.assertGreaterEqual(float(P[r['F'][~r['mirrored']]][..., 0].min()), -1e-12)
        self.assertEqual(r['notes']['fold_guard']['left'], 0)
        self.rings_only(r)

    def test_rings_are_pinned_and_snapped_onto_the_other_side(self):
        V, F, role, prov, D, w, row = self.layer()
        ring = np.flatnonzero((row == 0) | (row == 8))
        game = V[ring].copy()                                          # the "game body": the two rings ...
        mirror = game.copy()
        mirror[:, 0] *= -1
        rng = np.random.default_rng(3)
        mirror += rng.normal(0, 0.0002, mirror.shape)                  # ... whose other side is not exactly the reflection (0.2 mm off)
        game_V = np.concatenate([game, mirror])
        r = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.03, game_V=game_V)
        n = r['notes']
        kept_ring = ring[V[ring, 0] > 5e-4]
        self.assertEqual((n['rings']['ring_vertices'], n['rings']['ring_vertices_matched']), (len(kept_ring), len(kept_ring)))
        self.assertGreater(n['rings']['ring_snap_mm_max'], 0.05)
        from scipy.spatial import cKDTree
        tree = cKDTree(r['V'])
        self.assertEqual(float(tree.query(V[kept_ring])[0].max()), 0.)                 # the kept ring vertices exactly where they were (never snapped to the plane)
        self.assertEqual(float(tree.query(mirror[np.isin(ring, kept_ring)])[0].max()), 0.)   # and their reflections exactly ON the other side's game vertices
        moved = np.linalg.norm(r['D'], axis=1)
        on_ring = tree.query(np.concatenate([V[kept_ring], mirror[np.isin(ring, kept_ring)]]))[1]
        self.assertEqual(float(moved[on_ring].max()), 0.)                             # rings do not move with the slider
        self.rings_only(r)
        # without the game body nothing is pinned by position, but the still skin (the rings) is never snapped either
        free = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.03)
        self.assertEqual(float(cKDTree(free['V']).query(V[kept_ring])[0].max()), 0.)

    def test_a_surface_that_only_touches_the_plane(self):
        # a flat strip on the left whose middle row lies ON the plane without crossing it: mirrored, no edge may carry four faces
        xs = np.array([0.10, 0.0, 0.08, 0.2])
        V = np.array([(x, y * 0.1, 1.0 + 0.05 * i) for i, x in enumerate(xs) for y in range(5)])
        F = []
        for i in range(3):
            for j in range(4):
                a, b, c, e = i * 5 + j, i * 5 + j + 1, (i + 1) * 5 + j, (i + 1) * 5 + j + 1
                F += [(a, b, e), (a, e, c)]
        F = np.array(F)
        D = np.tile([0.0, 0.0, 0.01], (len(V), 1))
        r = lm.mirror_layer(V, F, np.full(len(F), 'primary'), np.full(len(F), 'tripo'), D, None, side='left', x0=0., left_sign=1., snap_m=0.)
        n = r['notes']
        self.assertEqual((n['touching_vertices'], n['nonmanifold_edges'], n['seam_vertices'], len(r['F'])), (5, 0, 0, 2 * len(F)), n)
        self.assertEqual(n['open_edges'], 2 * n['open_edges_in'])

    def test_folds_of_the_source_are_left_alone(self):
        V, F, role, prov, D, w, _ = self.layer()
        far = int(np.argmax(V[:, 0]))                                   # far from the plane: a vertex pushed through its neighbours
        D = D.copy()
        D[far] = [-0.5, 0.3, 0.2]
        self.assertGreater(lm.turning(V, F, D).sum(), 0)
        r = lm.mirror_layer(V, F, role, prov, D, w, side='left', x0=0., left_sign=1., snap_m=0.012)
        self.assertEqual((r['notes']['fold_guard']['left'], r['notes']['fold_guard']['faces_turning']), (0, 0))
        self.assertGreater(r['notes']['faces_turning_in_source'], 0)

    def test_reflect_layer(self):
        V, F, role, prov, D, w, row = self.layer()
        prov = prov.astype('<U8')
        prov[:4] = 'backing'
        game = V[row == 0]
        other = game.copy()
        other[:, 0] *= -1
        other[:, 1] += 0.0003
        r = lm.reflect_layer(V, F, role, prov, D, w, x0=0., game_V=np.concatenate([game, other]))
        self.assertEqual(len(r['F']), len(F))
        self.assertTrue((r['F'] == F[:, [0, 2, 1]]).all())
        self.assertEqual(set(r['prov'].tolist()), {'mirror', 'endcap', 'backing'})
        inner = row != 0
        self.assertTrue(np.allclose(r['V'][inner], V[inner] * [-1, 1, 1]) and np.allclose(r['D'], D * [-1, 1, 1]))
        self.assertTrue(np.allclose(r['V'][row == 0], other, atol=0))                  # the ring: on the other side's game vertices
        self.assertEqual(r['notes']['rings']['ring_vertices_matched'], int((row == 0).sum()))
        self.assertEqual(lm.edge_counts(r['F']), lm.edge_counts(F))


class GlbTest(unittest.TestCase):
    def test_round_trip_through_the_builders_glb(self):
        import shell_slots
        V, F, row = tube(n=12, rows=6)
        D, w = moves(V, row, rows=6)
        role = np.where(np.arange(len(F)) % 3 == 0, 'skin', 'primary')
        prov = np.where(np.arange(len(F)) % 4 == 0, 'backing', 'tripo')
        lay = shell_slots.Mesh(V, F, role, 0, prov)
        with tempfile.TemporaryDirectory() as tmp:
            for split in (None, ('fill_shoulders', w)):
                path = Path(tmp) / 'x.glb'
                path.write_bytes(shell_slots.glb_bytes(lay, V + D, split=split))
                L = lm.read_layer(path)
                self.assertEqual((len(L['V']), len(L['F'])), (len(V), len(F)))             # welded back to the same vertices
                self.assertEqual(sorted(L['D']), ['fill', 'fill_shoulders'] if split else ['fill'])
                from scipy.spatial import cKDTree
                idx = cKDTree(V).query(L['V'])[1]
                self.assertEqual(sorted(idx.tolist()), list(range(len(V))))
                Dtot, w2 = lm.split_weights(L['D'])
                self.assertLess(float(np.abs(Dtot - D[idx]).max()), 1e-6)
                if split:
                    w2 = lm.fill_weights(w2, L['F'])
                    moving = np.linalg.norm(D[idx], axis=1) > 1e-4
                    self.assertLess(float(np.abs(w2 - w[idx])[moving].max()), 1e-3)
                else:
                    self.assertIsNone(w2)
                self.assertEqual(sorted(zip(L['role'].tolist(), L['prov'].tolist())), sorted(zip(role.tolist(), prov.tolist())))
        with self.assertRaises(ValueError):
            lm.split_weights({'fill': D, 'glove_size': D})


class BuildTest(unittest.TestCase):
    """One whole mirror build on the real gnome body (one outfit layer with the shoulder split, both arm ends of one side only)."""
    RACE = 'gnome_female'

    def source(self, root, with_left_forearm=True):
        import build
        import geodiv as gd
        import layers
        import shell_slots
        body = layers.get_body(self.RACE, gd)
        G = body.orig.V if getattr(body, 'orig', None) is not None else body.V
        zc, h = float(G[:, 2].mean()), float(np.ptp(G[:, 2]))
        build_id = '0p2-' + 'a' * 12
        folder = root / build_id
        (folder / 'scenes').mkdir(parents=True)
        slots = {}

        def write(slot, V, F, D, w=None, role='primary'):
            lay = shell_slots.Mesh(V, F, np.where(np.arange(len(F)) % 7 == 0, 'skin', role), 0, 'tripo')
            data = shell_slots.glb_bytes(lay, V + D, split=None if w is None else ('fill_shoulders', w))
            (folder / f'{slot}.glb').write_bytes(data)
            (folder / f'{slot}.json').write_text(json.dumps({'kind': 'outfit', 'notes': {'amount': {}}, 'warnings': []}))
            slots[slot] = {'glb': f'{build_id}/{slot}.glb', 'json': f'{build_id}/{slot}.json', 'faces': int(len(F)), 'size': len(data),
                           'sha256': hashlib.sha256(data).hexdigest()}
        V, F, row = tube(n=20, rows=8, radius=0.22 * h / 1.3, z0=zc - 0.25 * h, z1=zc + 0.2 * h)
        D, w = moves(V, row, rows=8)
        write('outfit', V, F, D, np.clip((V[:, 2] - zc) / (0.2 * h), 0, 1))
        for limb, x in (('forearm_gen', 0.35), ('hand_gen', 0.5)):
            for sd, sign in (('l', 1.), ('r', -1.)):
                if sd == 'l' and limb == 'forearm_gen' and not with_left_forearm:
                    continue
                A, FA, rowa = tube(n=8, rows=4, radius=0.04 + (0.01 if sd == 'l' else 0.), z0=zc, z1=zc + 0.1)
                A = A + np.array([sign * x * h, 0., 0.])
                DA, _ = moves(A - np.array([sign * x * h, 0., 0.]), rowa, rows=4)
                write(f'{limb}.{sd}', A, FA, DA)
        required = build.required_slots('outfit', self.RACE)
        self.assertEqual(required, ['outfit'])
        record = {'build_id': build_id, 'fingerprint': 'b' * 64, 'lod': '0p2', 'status': 'ok', 'time': 'now', 'seconds': 100.0, 'slots': slots,
                  'contract': build.CONTRACT, 'required': required, 'optional': sorted(k for k in slots if k not in required), 'warnings': [],
                  'metrics': {'boundary_edges': {k: 0 for k in slots}, 'inside': {}, 'mirrored_from_right': [],
                              'hands': {'active': True, 'join': 'wrist', 'pieces': {k: 'built' for k in slots if k != 'outfit'}, 'mirrored': {}}},
                  'gpu': False, 'module': 'models/s/j/gnome_female/outfit', 'race': self.RACE, 'set': 's', 'kind': 'outfit'}
        (folder / 'build.json').write_text(json.dumps(record, indent=1))
        (root / 'current_0p2.json').write_text(json.dumps(record, indent=1))
        self.assertEqual(build.validate_build(folder, expect_id=build_id), [])
        return record

    def setUp(self):
        import build
        if not (build.BASE_CACHE / f'{self.RACE}.npz').is_file():
            self.skipTest('no game body cache')

    def test_a_whole_mirror_build(self):
        import build
        with tempfile.TemporaryDirectory() as tmp:
            root, out = Path(tmp) / 'layers', Path(tmp) / 'scratch'
            root.mkdir()
            src = self.source(root, with_left_forearm=False)
            before = {p.name: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            res = lm.mirror_build(root, '0p2', 'right', 1.0, out_root=out)
            self.assertEqual(res['status'], 'ok', res)
            self.assertTrue(res['build_id'].startswith('0p2__mright-'), res)
            self.assertEqual({p.name: p.read_bytes() for p in root.rglob('*') if p.is_file()}, before)       # the source is never written
            rec = json.loads((out / 'current_0p2__mright.json').read_text())
            self.assertEqual(build.validate_build(out / rec['build_id'], fp=rec['fingerprint'], expect_id=rec['build_id'],
                                                  expect={'kind': 'outfit', 'race': self.RACE, 'module': src['module'], 'lod': '0p2'}), [])
            self.assertEqual(build.contract_problems(rec), [])
            self.assertIsNone(lm.current_problem(rec, src, 'right', 1.0))
            self.assertEqual(rec['aligned_mirror'] | {'source_seconds': None}, {'side': 'right', 'snap': 1.0, 'source_build_id': src['build_id'],
                             'source_fingerprint': src['fingerprint'], 'source_tag': '0p2', 'source_seconds': None})
            self.assertNotIn('mirror', rec)
            # right: both arms get the right arm's ends (the left forearm exists now, as the right one's reflection)
            self.assertEqual(sorted(rec['slots']), ['forearm_gen.l', 'forearm_gen.r', 'hand_gen.l', 'hand_gen.r', 'outfit'])
            self.assertEqual(rec['slots']['forearm_gen.r']['sha256'], src['slots']['forearm_gen.r']['sha256'])     # the chosen side: the source's file
            notes = rec['metrics']['layer_mirror']
            self.assertEqual(sorted(notes['arm_ends']), ['forearm_gen.l', 'hand_gen.l'])
            self.assertEqual(rec['metrics']['hands']['pieces']['forearm_gen.l'], 'built')
            self.assertNotIn('mirrored', rec['metrics']['hands'])
            n = notes['slots']['outfit']
            self.assertEqual((n['seam_open_edges'], n['nonmanifold_edges'], n['fold_guard']['left']), (0, 0, 0), n)
            self.assertLessEqual(abs(n['open_edges'] - n['open_edges_in']), 4)
            self.assertIsInstance(rec['metrics']['inside']['outfit'], dict)
            self.assertIsInstance(rec['metrics']['inside_shoulders']['outfit'], dict)
            # the published GLBs: symmetric at every slider mix, both forearms mirror images
            L = lm.read_layer(out / rec['build_id'] / 'outfit.glb')
            self.assertEqual(sorted(L['D']), ['fill', 'fill_shoulders'])
            real = np.unique(L['F'][L['prov'] != 'backing'])
            for a, b in COMBOS:
                self.assertTrue(symmetric((L['V'] + a * L['D']['fill'] + b * L['D']['fill_shoulders'])[real], tol=2e-6), (a, b))
            A, B = lm.read_layer(out / rec['build_id'] / 'forearm_gen.r.glb'), lm.read_layer(out / rec['build_id'] / 'forearm_gen.l.glb')
            for t in (0., 1.):
                P = np.concatenate([A['V'] + t * A['D']['fill'], B['V'] + t * B['D']['fill']])
                self.assertTrue(symmetric(P, tol=2e-6))
            # again: current; another snap: another build, the same pointer; a changed source: out of date
            again = lm.mirror_build(root, '0p2', 'right', 1.0, out_root=out)
            self.assertEqual((again['status'], again['build_id']), ('current', rec['build_id']))
            other = lm.mirror_build(root, '0p2', 'right', 2.0, out_root=out)
            self.assertEqual(other['status'], 'ok', other)
            self.assertNotEqual(other['build_id'], rec['build_id'])
            self.assertTrue((out / rec['build_id'] / 'build.json').is_file())                                  # earlier builds are never deleted
            left = lm.mirror_build(root, '0p2', 'left', 1.0, out_root=out)
            self.assertEqual(left['status'], 'ok', left)
            lrec = json.loads((out / 'current_0p2__mleft.json').read_text())
            self.assertEqual(sorted(lrec['slots']), ['hand_gen.l', 'hand_gen.r', 'outfit'])                    # left has no forearm: neither arm has one
            self.assertEqual(lm.current_problem(rec, src | {'build_id': '0p2-' + 'c' * 12}, 'right', 1.0), 'the source build changed')

    def test_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'layers'
            root.mkdir()
            self.assertEqual(lm.mirror_build(root, '0p2', 'left')['status'], 'failed')                         # no source pointer
            src = self.source(root)
            self.assertIn('side', lm.mirror_build(root, '0p2', None)['error'])
            self.assertEqual(lm.mirror_build(root, '0p2', 'left', 9.0)['status'], 'failed')
            (root / 'current_0p2.json').write_text(json.dumps(src | {'mirror': 'left:1.0'}))
            self.assertIn('mirrored in 3D', lm.mirror_build(root, '0p2', 'left')['error'])
            (root / 'current_0p2.json').write_text(json.dumps(src))
            glb = root / src['build_id'] / 'outfit.glb'
            glb.write_bytes(glb.read_bytes()[:-8])                                                             # damaged source bytes
            res = lm.mirror_build(root, '0p2', 'left')
            self.assertEqual(res['status'], 'failed')
            self.assertIn('not a valid publication', res['error'])
            self.assertEqual([p.name for p in root.iterdir() if p.name.startswith(('current_0p2__', '.attempt'))], [])


if __name__ == '__main__':
    unittest.main()
