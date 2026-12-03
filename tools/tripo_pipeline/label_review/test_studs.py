"""Tests of the stud detector (no Blender; the ground-truth regression is skipped when the model files are not there).

    python -m unittest tools/tripo_pipeline/label_review/test_studs.py
"""
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import studs as ST  # noqa: E402


def plate_with_domes(centres, r=.012, size=1.0, n=6):
    """A flat plate (z = 0, normals +z) with one small dome per centre: a base ring on the plate, a ring at 0.6 r (radius 0.7 r) and
    an apex at r. Returns v, f, [faces of each dome], plate faces. The plate around each dome is a ring of large triangles out to
    a big n-gon; plates of several domes simply overlap (the detector only looks at local topology)."""
    V, F, domes, plate = [], [], [], []

    def add(tri, outward):
        p = np.array([V[i] for i in tri])
        nr = np.cross(p[1] - p[0], p[2] - p[0])
        F.append(list(tri) if nr @ outward > 0 else [tri[0], tri[2], tri[1]])
        return len(F) - 1
    for cx, cy in centres:
        b = len(V)
        ang = [2 * math.pi * k / n for k in range(n)]
        V += [(cx + r * math.cos(a), cy + r * math.sin(a), 0.) for a in ang]                    # base ring      b .. b+n-1
        V += [(cx + .7 * r * math.cos(a), cy + .7 * r * math.sin(a), .6 * r) for a in ang]      # upper ring     b+n ..
        V += [(cx, cy, r)]                                                                      # apex           b+2n
        V += [(cx + size * .5 * math.cos(a), cy + size * .5 * math.sin(a), 0.) for a in ang]    # plate outline  b+2n+1 ..
        dome = []
        c = np.array([cx, cy, -r])
        for k in range(n):
            k2 = (k + 1) % n
            for tri in ((b + k, b + k2, b + n + k), (b + k2, b + n + k2, b + n + k), (b + n + k, b + n + k2, b + 2 * n)):
                out = np.mean([V[i] for i in tri], 0) - c
                dome.append(add(tri, out))
            o = b + 2 * n + 1
            for tri in ((b + k, b + k2, o + k), (b + k2, o + k2, o + k)):
                plate.append(add(tri, np.array([0, 0, 1.])))
        domes.append(dome)
    return np.array(V, float), np.array(F, np.int64), domes, plate


class Dome(unittest.TestCase):
    def test_partly_yellow_dome_is_completed(self):
        v, f, domes, plate = plate_with_domes([(0, 0)])
        lab = np.array(['primary'] * len(f), dtype=object)
        lab[domes[0][:12]] = 'tertiary'
        studs = ST.detect(v, f, lab)
        self.assertEqual(len(studs), 1)
        s = studs[0]
        self.assertEqual(s['kind'], 'seeded')
        self.assertEqual(s['proposed'], 'tertiary')
        self.assertEqual(s['faces'], sorted(domes[0]))                       # the whole dome, no plate face
        self.assertEqual(sorted(s['change']), sorted(domes[0][12:]))
        self.assertAlmostEqual(s['radius'], .012, delta=.002)
        new = ST.apply_studs(lab, studs)
        self.assertTrue(all(new[i] == 'tertiary' for i in domes[0]))
        self.assertTrue(all(new[i] == 'primary' for i in plate))

    def test_users_faces_are_kept(self):
        v, f, domes, _ = plate_with_domes([(0, 0)])
        lab = np.array(['primary'] * len(f), dtype=object)
        lab[domes[0][:12]] = 'tertiary'
        keep = frozenset(domes[0][12:14])
        s = ST.detect(v, f, lab, keep=keep)[0]
        self.assertFalse(keep & set(s['change']))
        self.assertEqual(len(s['change']), len(domes[0]) - 14)

    def test_flat_plate_and_plain_bumps_give_nothing(self):
        v, f, domes, _ = plate_with_domes([(0, 0)])
        lab = np.array(['primary'] * len(f), dtype=object)
        self.assertEqual(ST.detect(v, f, lab), [])                           # a bump in the plate's colour, no seeded studs: not touched

    def test_plain_dome_needs_seeded_studs_of_its_size(self):
        centres = [(3 * k, 0) for k in range(4)]
        v, f, domes, _ = plate_with_domes(centres, size=2.0)
        # model size: 4 plates in a row ~ 11 wide, so scale the radius test: use a bigger r_max via the real ratio
        lab = np.array(['secondary'] * len(f), dtype=object)
        for d in domes[:3]:
            lab[d[:12]] = 'accent'                                           # the set's studs are magenta here: the colour is learnt
        h = float(np.ptp(v, axis=0).max())
        kw = dict(edge_max=.03 / h, r_min=.004 / h, r_max=.024 / h)
        studs, info = ST.detect(v, f, lab, return_info=True, **kw)
        self.assertEqual(info['role'], 'accent')
        kinds = sorted(s['kind'] for s in studs)
        self.assertEqual(kinds, ['plain', 'seeded', 'seeded', 'seeded'])
        plain = next(s for s in studs if s['kind'] == 'plain')
        self.assertEqual(plain['faces'], sorted(domes[3]))
        self.assertEqual(set(plain['change'].values()), {'accent'})
        # with only two seeded studs the plain dome is left alone
        lab[domes[2]] = 'secondary'
        self.assertEqual(sorted(s['kind'] for s in ST.detect(v, f, lab, **kw)), ['seeded', 'seeded'])

    def test_centre_sub_case(self):
        # a face whose three edge neighbours are all the stud colour takes it (the old scratchpad stud_fill rule)
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [-1, 1, 0], [1, -1, 0]], float)
        f = np.array([[0, 1, 2], [1, 3, 2], [0, 2, 4], [0, 5, 1]])
        lab = np.array(['primary', 'tertiary', 'tertiary', 'tertiary'], dtype=object)
        studs = ST.detect(v, f, lab, role='tertiary')
        self.assertEqual([(s['kind'], s['change']) for s in studs], [('centre', {0: 'tertiary'})])
        self.assertEqual(ST.detect(v, f, lab, role='tertiary', keep=frozenset({0})), [])
        self.assertEqual(ST.detect(v, f, lab, role='tertiary', centre=False), [])


class Score(unittest.TestCase):
    def test_confusion(self):
        orig = np.array(['primary', 'tertiary', 'primary', 'secondary'], dtype=object)
        final = np.array(['tertiary', 'tertiary', 'primary', 'tertiary'], dtype=object)
        studs = [{'kind': 'seeded', 'faces': [0, 1, 2], 'change': {0: 'tertiary', 2: 'tertiary'}}]
        sc = ST.score(orig, final, studs)
        self.assertEqual((sc['faces']['tp'], sc['faces']['fp'], sc['faces']['fn']), (2, 1, 1))
        self.assertEqual((sc['changes']['right'], sc['changes']['wrong'], sc['changes']['needed'], sc['changes']['needed_found']), (1, 1, 2, 1))


class Post(unittest.TestCase):
    def test_merge_keeps_the_users_edits_and_is_optimistic(self):
        import apply as AP
        d = {'cur': {'source_sha256': 'abc', 'faces': 4}, 'rec': {'updated_at': 't0', 'marks': [3], 'lips': [{'strength': 100}]},
             'user': {1: 'base'}, 'orig': np.array(['primary'] * 4, dtype=object), 'lod': '0p2',
             'sj': {'race': 'human_male', 'module': 'body_armor', 'job': 'j1'}}
        with mock.patch.object(AP, 'post_edits', side_effect=lambda body, app: body) as post:
            body = ST.post_unit('s', d, {0: 'tertiary', 1: 'tertiary', 2: 'primary'})
            self.assertEqual(body['faces'], {'1': 'base', '0': 'tertiary'})          # the user's face wins; a no-op change is dropped
            self.assertEqual((body['base_updated_at'], body['marks'], body['lips']), ('t0', [3], [{'strength': 100}]))
            self.assertIsNone(ST.post_unit('s', d, {1: 'tertiary'}))                 # nothing left to write: no POST
            self.assertEqual(post.call_count, 1)


class GroundTruth(unittest.TestCase):
    def test_regression_on_the_users_hand_painted_studs(self):
        s, j, r, m, lv = ST.GROUND_TRUTH
        red = ST.ROOT / 'models' / s / j / r / m / 'reduced'
        if not (red / f'lod_error_{lv}.glb').is_file() or not (red / 'label_edits' / f'lod_{lv}.json').is_file():
            self.skipTest('ground-truth unit not on this machine')
        res = ST.ground_truth_score()
        if res['studs']['truth'] != 16:
            self.skipTest('the ground-truth edits changed')
        self.assertEqual(res['role'], 'tertiary')
        self.assertGreaterEqual(res['studs']['matched'], 15)
        self.assertEqual(res['studs']['false'], 0)
        self.assertGreaterEqual(res['changes']['recall'], .93)
        self.assertGreaterEqual(res['changes']['precision'], .78)
        self.assertGreaterEqual(res['faces']['precision'], .93)


if __name__ == '__main__':
    unittest.main()
