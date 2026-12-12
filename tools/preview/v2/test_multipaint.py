"""Multi-paint (user request 2026-12-11; tools/preview/web/multipaint.js, DESIGN_PHASE3.md section W): the server side.

    python tools/preview/v2/test_multipaint.py

* paint_labels.regions: the body regions of a LOD (pivot, framing radius and box per region key, the anatomical right from the data), on a
  synthetic body and on real LODs of this checkout (skipped when models/ has none); the two fallbacks for a LOD whose colours npz is not
  its GLB's (a sibling LOD of the unit, then the base's landmarks);
* GET /api/v2/label_edits carries `regions` (None without body parts); the set cards carry `locked` (no Multi-paint button once the LODs
  are approved).
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent, HERE.parents[1] / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import paint_labels  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402
from test_paint_labels import painted_glb  # noqa: E402

REPO = HERE.parents[2]
SIDED = ('upper_arm', 'wrist', 'foot', 'leg')


def box(lo, hi):
    """12 triangles of the axis-aligned box lo .. hi, (12, 3, 3)."""
    import numpy as np
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    c = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float) * (hi - lo) + lo
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return np.array([[c[a], c[b], c[d]] for a, b, d, e in quads] + [[c[a], c[d], c[e]] for a, b, d, e in quads])


def body(right_x: float, legs: bool = True):
    """A T-posed box figure, 2 units high, whose anatomical right is on the `right_x` side (+1 or -1): (tri, order, names)."""
    import numpy as np
    parts = {'root.x': ((-.2, .9, -.1), (.2, 1.2, .1)), 'spine_01.x': ((-.2, 1.2, -.1), (.2, 1.55, .1)),
             'neck.x': ((-.06, 1.55, -.06), (.06, 1.65, .06)), 'head.x': ((-.12, 1.65, -.12), (.12, 2.0, .12))}
    for side, sx in (('r', right_x), ('l', -right_x)):
        def span(a, b, y0, y1, z=.06):
            return (min(a * sx, b * sx), y0, -z), (max(a * sx, b * sx), y1, z)
        parts[f'arm_stretch.{side}'] = span(.2, .5, 1.4, 1.52)
        parts[f'forearm_stretch.{side}'] = span(.5, .8, 1.4, 1.52)
        parts[f'hand.{side}'] = span(.8, .95, 1.4, 1.52)
        if legs:
            parts[f'thigh_stretch.{side}'] = span(.04, .2, .5, .9)
            parts[f'leg_stretch.{side}'] = span(.04, .2, .1, .5)
            parts[f'foot.{side}'] = span(.04, .2, 0, .1, z=.15)
    names = sorted(parts)
    tri = np.concatenate([box(*parts[n]) for n in names])
    order = np.repeat(np.arange(len(names)), 12)
    return tri, order, names


class SyntheticRegionTests(unittest.TestCase):
    def check(self, right_x):
        import numpy as np
        out = paint_labels._regions(*body(right_x))
        self.assertEqual(set(out['keys']), set(paint_labels.REGION_KEYS))
        self.assertEqual(out['right_source'], 'parts')
        np.testing.assert_allclose(out['right'], [right_x, 0, 0], atol=1e-6)        # from the data, whichever world side it is
        k = {name: np.array(v['center']) for name, v in out['keys'].items()}
        for name in SIDED:
            self.assertGreater(k[f'{name}_r'][0] * right_x, 0.03, name)             # right regions on the anatomical right
            self.assertLess(k[f'{name}_l'][0] * right_x, -0.03, name)
        np.testing.assert_allclose(k['wrist_r'], [.8 * right_x, 1.46, 0], atol=1e-6)        # the hand | forearm border
        np.testing.assert_allclose(k['leg_r'], [.12 * right_x, .5, 0], atol=1e-6)           # the knee: the shin | thigh border
        self.assertLess(k['pelvis'][1], k['neck'][1])
        self.assertLess(k['foot_r'][1], k['leg_r'][1])
        self.assertLess(k['wrist_r'][0] * right_x * -1, k['upper_arm_r'][0] * right_x * -1 + 1e-9)   # the wrist is further out than the upper arm
        np.testing.assert_allclose(k['whole'], [0, 1, 0], atol=1e-6)
        radius = {name: v['radius'] for name, v in out['keys'].items()}
        self.assertGreaterEqual(radius['wrist_r'], .15)            # the hand's own length: hand + as much forearm
        self.assertLess(radius['wrist_r'], .4)
        self.assertGreaterEqual(radius['leg_r'], .4)               # the knee down to the ankle
        self.assertLess(radius['leg_r'], .6)
        for name, r in radius.items():
            self.assertLessEqual(r, radius['whole'] + 1e-9, name)
            self.assertGreater(r, 0, name)
        # the box to frame: the pivot is inside it, and it holds the whole region (the hand to its tip, the foot to its toes)
        for name, v in out['keys'].items():
            lo, hi = np.array(v['box'][0]), np.array(v['box'][1])
            self.assertTrue(np.all(lo <= np.array(v['center']) + 1e-9) and np.all(np.array(v['center']) <= hi + 1e-9), name)
        tip = lambda key: max(abs(out['keys'][key]['box'][0][0]), abs(out['keys'][key]['box'][1][0]))  # noqa: E731
        self.assertAlmostEqual(tip('wrist_r'), .95, places=6)                       # the fingertips
        inner = min(abs(out['keys']['wrist_r']['box'][0][0]), abs(out['keys']['wrist_r']['box'][1][0]))
        self.assertLess(inner, .8)                                                  # some forearm,
        self.assertGreater(inner, .6)                                               # not all of it
        foot = out['keys']['foot_r']['box']
        np.testing.assert_allclose([foot[0][1], foot[1][1], foot[0][2], foot[1][2]], [0, .1, -.15, .15], atol=1e-6)
        leg = out['keys']['leg_r']['box']
        self.assertAlmostEqual(leg[0][1], .1, places=6)                             # the ankle
        self.assertGreater(leg[1][1], .8)                                           # past mid-thigh
        self.assertEqual((out['source'], out['keys']['whole']['box']), ('parts', [[-.95, 0, -.15], [.95, 2, .15]]))

    def test_right_is_read_from_the_parts(self):
        self.check(-1.0)
        self.check(1.0)

    def test_missing_parts_are_skipped(self):
        out = paint_labels._regions(*body(-1.0, legs=False))       # a gnome: no legs, no feet
        self.assertEqual(set(out['keys']), {'neck', 'upper_arm_r', 'wrist_r', 'upper_arm_l', 'wrist_l', 'pelvis', 'whole'})

    def test_knee_cop_is_the_leg_pivot(self):
        import numpy as np
        tri, order, names = body(-1.0)
        names = names + ['knee_cop.r']
        tri = np.concatenate([tri, box((-.22, .44, -.08), (-.02, .6, .1))])
        order = np.concatenate([order, np.full(12, len(names) - 1)])
        out = paint_labels._regions(tri, order, names)
        np.testing.assert_allclose(out['keys']['leg_r']['center'], [-.12, .52, .01], atol=1e-6)

    def test_no_sided_parts(self):
        import numpy as np
        out = paint_labels._regions(box((-1, 0, -1), (1, 2, 1)), np.zeros(12, np.int64), ['skirt'])
        self.assertEqual((out['right'], out['right_source'], list(out['keys'])), ([-1.0, 0.0, 0.0], 'default', ['whole']))


def real_lods(race: str, limit: int = 3):
    """Up to `limit` (module dir, lod, faces) of real reduced LODs of `race` in this checkout that have per-face body parts."""
    import numpy as np
    out = []
    models = REPO / 'models'
    if not models.is_dir():
        return out
    for set_dir in sorted(models.iterdir()):
        for npz in sorted(set_dir.glob(f'*/{race}/*/reduced/lod_error_0p4_colors.npz')):
            glb = npz.with_name('lod_error_0p4.glb')
            try:
                if not glb.is_file():
                    continue
                with np.load(npz, allow_pickle=False) as z:
                    if 'body_part_glb_order' not in z.files:
                        continue
                    faces = len(z['body_part_glb_order'])
                if faces != sum(p['faces'] for p in paint_labels.primitives(paint_labels.glb_json(glb))):
                    continue
            except (OSError, ValueError, KeyError):
                continue
            out.append((npz.parents[1], '0p4', faces))
            break
        if len(out) >= limit:
            break
    return out


class RealRegionTests(unittest.TestCase):
    def test_human_lods(self):
        import numpy as np
        lods = real_lods('human_male')
        if not lods:
            self.skipTest('no reduced human_male LOD with body parts under models/')
        for module_dir, lod, faces in lods:
            with self.subTest(module=str(module_dir.relative_to(REPO))):
                out = paint_labels.regions(module_dir, lod, faces)
                self.assertIsNotNone(out)
                self.assertEqual(paint_labels.regions(module_dir, lod, faces), out)
                self.assertIs(paint_labels._lod_regions(module_dir, lod)[0], paint_labels._lod_regions(module_dir, lod)[0])   # cached per file stamp
                self.assertEqual((out['source'], out['source_lod']), ('parts', lod))
                self.assertEqual(set(out['keys']), set(paint_labels.REGION_KEYS))
                right, up = np.array(out['right']), np.array(out['up'])
                self.assertAlmostEqual(float(np.linalg.norm(right)), 1.0, places=5)
                self.assertAlmostEqual(float(right @ up), 0.0, places=5)
                self.assertLess(right[0], -0.9)                    # the reduction's facing (+z): the anatomical right is -x
                k = {name: np.array(v['center']) for name, v in out['keys'].items()}
                height = out['height']
                mid = float(k['whole'] @ right)
                for name in SIDED:
                    self.assertGreater(float(k[f'{name}_r'] @ right), mid, name)
                    self.assertLess(float(k[f'{name}_l'] @ right), mid, name)
                self.assertGreater(float(k['wrist_r'] @ right), float(k['upper_arm_r'] @ right))
                self.assertLess(float(k['wrist_l'] @ right), float(k['upper_arm_l'] @ right))
                self.assertLess(k['pelvis'][1], k['neck'][1])
                self.assertGreater(k['neck'][1], k['whole'][1])
                for side in 'rl':
                    self.assertLess(k[f'foot_{side}'][1], k[f'leg_{side}'][1])
                    self.assertLess(k[f'leg_{side}'][1], k['pelvis'][1])
                    self.assertLess(k[f'foot_{side}'][1], 0.2 * height + out['keys']['whole']['center'][1] - height / 2)
                for name, value in out['keys'].items():
                    self.assertGreaterEqual(value['radius'], 0.04 * height - 1e-6, name)
                    if name != 'whole':
                        self.assertLess(value['radius'], 0.5 * height, name)

    def test_gnome_has_no_legs(self):
        lods = real_lods('gnome_female', limit=4)
        if not lods:
            self.skipTest('no reduced gnome_female LOD with body parts under models/')
        legless = 0
        for module_dir, lod, faces in lods:
            out = paint_labels.regions(module_dir, lod, faces)
            self.assertIsNotNone(out)
            self.assertIn('whole', out['keys'])
            self.assertIn('neck', out['keys'])
            legless += not any(key.startswith(('foot_', 'leg_')) for key in out['keys'])
        if not legless:
            self.skipTest('every gnome LOD found was made on the old base with legs')


def sided_ok(case, out, rel=0.5):
    """The sanity of a regions answer of a model with legs: every key, right / left on their sides, top to bottom in order."""
    import numpy as np
    case.assertEqual(set(out['keys']), set(paint_labels.REGION_KEYS))
    right = np.array(out['right'])
    k = {name: np.array(v['center']) for name, v in out['keys'].items()}
    mid = float(k['whole'] @ right)
    for name in SIDED:
        case.assertGreater(float(k[f'{name}_r'] @ right), mid, name)
        case.assertLess(float(k[f'{name}_l'] @ right), mid, name)
    case.assertGreater(float(k['wrist_r'] @ right), float(k['upper_arm_r'] @ right))
    case.assertLess(k['foot_r'][1], k['leg_r'][1])
    case.assertLess(k['leg_r'][1], k['pelvis'][1])
    case.assertLess(k['pelvis'][1], k['neck'][1])
    for name, v in out['keys'].items():
        lo, hi = np.array(v['box'][0]), np.array(v['box'][1])
        case.assertTrue(np.all(lo <= np.array(v['center']) + 1e-6) and np.all(np.array(v['center']) <= hi + 1e-6), name)
        if name != 'whole':
            case.assertLess(float(np.linalg.norm(hi - lo)), rel * 2 * out['height'], name)


def distances(a, b):
    """{key: distance between the two answers' pivots, as a share of the height} for the keys both have (not `whole`)."""
    import numpy as np
    return {k: float(np.linalg.norm(np.array(a['keys'][k]['center']) - np.array(b['keys'][k]['center']))) / a['height']
            for k in a['keys'] if k in b['keys'] and k != 'whole'}


class FallbackTests(unittest.TestCase):
    """A LOD whose colours npz is not its GLB's (the exporter dropped triangles): a sibling LOD's regions, else the base's landmarks."""

    def copy_unit(self, module_dir, lods, race=None):
        """A project root in a temp folder with this unit's GLB + colours npz of `lods` (and the race's regions.json): (root, module dir)."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        race = race or module_dir.parent.name
        out = root / 'models' / 's' / 'j1' / race / module_dir.name
        (out / 'reduced').mkdir(parents=True)
        for lod in lods:
            for name in (f'lod_error_{lod}.glb', f'lod_error_{lod}_colors.npz'):
                shutil.copyfile(module_dir / 'reduced' / name, out / 'reduced' / name)
        base = REPO / 'base_views' / race / 'regions.json'
        if base.is_file():
            (root / 'base_views' / race).mkdir(parents=True)
            shutil.copyfile(base, root / 'base_views' / race / 'regions.json')
        return root, out

    def break_npz(self, module_dir, lod):
        """Make the colours npz of a LOD two faces longer than its GLB (what a dropped degenerate triangle leaves)."""
        import numpy as np
        path = module_dir / 'reduced' / f'lod_error_{lod}_colors.npz'
        with np.load(path, allow_pickle=False) as z:
            data = {name: z[name] for name in ('body_part_glb_order', 'body_part_names')}
        data['body_part_glb_order'] = np.concatenate([data['body_part_glb_order'], data['body_part_glb_order'][:2]])
        np.savez(path, **data)

    def human_unit(self, lods=('0p4', '0p2')):
        for module_dir, _lod, _faces in real_lods('human_male', limit=8):
            if all(paint_labels._lod_regions(module_dir, lv)[0] for lv in lods):
                return module_dir
        self.skipTest('no human_male unit whose LODs all have usable body parts under models/')

    def test_sibling_order(self):
        self.assertEqual(paint_labels.sibling_lods('0p4'), ['0p2', '0p1', '0p4c', '0p8c', '0p2c', '0p1c'])
        self.assertEqual(paint_labels.sibling_lods('0p2'), ['0p4', '0p1', '0p2c', '0p4c', '0p1c', '0p8c'])
        self.assertEqual(paint_labels.sibling_lods('0p4c')[:3], ['0p4', '0p2', '0p1'])
        self.assertNotIn('0p4c', paint_labels.sibling_lods('0p4c'))

    def test_sibling_lod_stands_in(self):
        import numpy as np
        source = self.human_unit()
        own = paint_labels.regions(source, '0p4')
        root, module_dir = self.copy_unit(source, ('0p4', '0p2'))
        self.break_npz(module_dir, '0p4')
        self.assertIsNone(paint_labels._lod_regions(module_dir, '0p4')[0])
        out = paint_labels.regions(module_dir, '0p4', root=root)
        self.assertEqual((out['source'], out['source_lod']), ('parts', '0p2'))
        sided_ok(self, out)
        self.assertEqual(out['keys']['whole'], own['keys']['whole'])           # the whole model stays this LOD's own box
        self.assertLess(max(distances(own, out).values()), 0.08)                 # the same mesh in the same frame: the same places
        np.testing.assert_allclose(out['right'], own['right'], atol=0.05)

    def test_real_mismatch_uses_a_sibling(self):
        """The case found on 2026-12-11: elf_male body_armor 0p2 of breastplate_07 (npz 1590 faces, GLB 1588)."""
        import numpy as np
        hits = sorted((REPO / 'models' / 'breastplate_07_hand_me_down_cuirass').glob('*/elf_male/body_armor/reduced/lod_error_0p2_colors.npz'))
        hits = [p for p in hits if p.with_name('lod_error_0p2.glb').is_file()]
        if not hits:
            self.skipTest('models/breastplate_07_hand_me_down_cuirass elf_male body_armor 0p2 is not in this checkout')
        module_dir = hits[-1].parents[1]
        faces = sum(p['faces'] for p in paint_labels.primitives(paint_labels.glb_json(module_dir / 'reduced' / 'lod_error_0p2.glb')))
        with np.load(hits[-1], allow_pickle=False) as z:
            rows = len(z['body_part_glb_order'])
        if rows == faces:
            self.skipTest('that LOD was rebuilt: its npz is its GLB\'s now')
        out = paint_labels.regions(module_dir, '0p2', faces, REPO)
        self.assertIsNotNone(out)
        self.assertEqual(out['source'], 'parts')
        self.assertIn(out['source_lod'], paint_labels.sibling_lods('0p2'))
        sided_ok(self, out)
        self.assertLess(out['right'][0], -0.9)

    def test_landmarks_when_no_sibling(self):
        source = self.human_unit(('0p4',))
        own = paint_labels.regions(source, '0p4')
        root, module_dir = self.copy_unit(source, ('0p4',))
        self.break_npz(module_dir, '0p4')
        out = paint_labels.regions(module_dir, '0p4', root=root)
        self.assertEqual((out['source'], out['source_lod'], out['right'], out['right_source']), ('landmarks', None, [-1.0, 0.0, 0.0], 'default'))
        sided_ok(self, out)
        self.assertEqual(out['keys']['whole'], own['keys']['whole'])
        far = distances(own, out)
        self.assertLess(max(far.values()), 0.15, far)                            # an estimate: within 15 % of the height of the real places
        (root / 'base_views' / 'human_male' / 'regions.json').unlink()
        self.assertIsNone(paint_labels.regions(module_dir, '0p4', root=root))    # nothing to go by

    def test_landmarks_of_a_gnome_have_no_legs(self):
        import numpy as np
        path = REPO / 'base_views' / 'gnome_female' / 'regions.json'
        if not path.is_file():
            self.skipTest('no base_views/gnome_female/regions.json')
        landmarks = json.loads(path.read_text(encoding='utf-8'))['landmarks']
        out = paint_labels._landmark_regions(landmarks, np.array([-.5, 0, -.3]), np.array([.5, 1.2, .3]))
        self.assertEqual(set(out['keys']), {'neck', 'upper_arm_r', 'wrist_r', 'upper_arm_l', 'wrist_l', 'pelvis', 'whole'})
        self.assertLess(out['keys']['wrist_r']['center'][0], 0)                  # the right is -x in the reduction's frame
        self.assertGreater(out['keys']['wrist_l']['center'][0], 0)
        human = json.loads((REPO / 'base_views' / 'human_male' / 'regions.json').read_text(encoding='utf-8'))['landmarks']
        self.assertEqual(set(paint_labels._landmark_regions(human, np.array([-.9, 0, -.2]), np.array([.9, 1.9, .2]))['keys']), set(paint_labels.REGION_KEYS))
        self.assertIsNone(paint_labels._landmark_regions({'neck_z': 1.6}, np.zeros(3), np.ones(3)))

    def test_gnome_unit_falls_back_without_legs(self):
        lods = [(m, lod, f) for m, lod, f in real_lods('gnome_female', limit=6)
                if not any(k.startswith(('foot_', 'leg_')) for k in paint_labels.regions(m, lod)['keys'])]
        if not lods:
            self.skipTest('no legless gnome_female LOD under models/')
        root, module_dir = self.copy_unit(lods[0][0], ('0p4',))
        self.break_npz(module_dir, '0p4')
        out = paint_labels.regions(module_dir, '0p4', root=root)
        self.assertEqual(out['source'], 'landmarks')
        self.assertFalse([k for k in out['keys'] if k.startswith(('foot_', 'leg_'))])
        self.assertTrue({'neck', 'wrist_r', 'wrist_l', 'pelvis', 'whole'} <= set(out['keys']))


class EndpointTests(Phase3Case):
    def setUp(self):
        super().setUp()
        self.full_set('s', 'j1')
        self.reduced = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit' / 'reduced'
        self.q = '/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2'

    def test_regions_in_the_answer(self):
        import numpy as np
        (self.reduced / 'lod_error_0p2.glb').write_bytes(painted_glb(counts=(3, 3)))
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary']), palette_garment_hex=np.array(['#19D228']))
        status, data = self.get(self.q)
        self.assertEqual(status, 200, data)
        self.assertIn('regions', data)
        self.assertIsNone(data['regions'])                         # no body parts: the painter works without them
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary']), palette_garment_hex=np.array(['#19D228']),
                 body_part_glb_order=np.array([0, 0, 0, 1, 1, 1]), body_part_names=np.array(['hand.r', 'hand.l']))
        status, data = self.get(self.q)
        self.assertEqual(status, 200, data)
        self.assertEqual(set(data['regions']['keys']), {'wrist_r', 'wrist_l', 'whole'})
        self.assertEqual(len(data['regions']['right']), 3)
        self.assertEqual((data['regions']['source'], data['regions']['source_lod']), ('parts', '0p2'))
        self.assertEqual(set(data['regions']['keys']['wrist_r']), {'center', 'radius', 'box'})
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary']), palette_garment_hex=np.array(['#19D228']),
                 body_part_glb_order=np.array([0, 0, 0]), body_part_names=np.array(['hand.r', 'hand.l']))
        self.assertIsNone(self.get(self.q)[1]['regions'])          # another GLB's face count, no sibling LOD, no landmarks
        (self.root / 'base_views' / 'human_male' / 'regions.json').write_text(json.dumps({'landmarks': {
            'arm_band_z': [1.41, 1.52], 'wrist_x': 0.75, 'elbow_x': 0.49, 'shoulder_x': 0.22, 'neck_z': 1.63, 'crotch_z': 0.77, 'knee_z': 0.45, 'ankle_z': 0.13}}))
        regions = self.get(self.q)[1]['regions']
        self.assertEqual((regions['source'], regions['source_lod']), ('landmarks', None))
        self.assertEqual(set(regions['keys']), set(paint_labels.REGION_KEYS))

    def test_card_says_locked(self):
        card = lambda: next(c for tab in self.get('/api/v2/state')[1]['tabs'].values() for c in tab if c.get('id') == 'set:s')  # noqa: E731
        self.assertIs(card()['locked'], False)
        self.assertEqual(card()['actions'], ['trash'])             # Multi-paint is a client-side verb: never in card.actions
        status, data = self.approve('s')
        self.assertEqual(status, 200, data)
        self.assertIs(card()['locked'], True)


if __name__ == '__main__':
    unittest.main()
