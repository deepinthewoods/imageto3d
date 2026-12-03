"""The v2 app's side of the Mirror control of an outfit unit (user decisions 2026-11-29; tools/layers/outfit_mirror.py):
POST /api/v2/mirror (saved per unit like a LOD pick: rev, displayed job, locked once approved), the item and the editor data
(`mirror` / `mirror_info` of GET /api/v2/label_edits), the build fingerprint following the choice (a changed choice = stale layers,
rebuilt on the next approval), the choice frozen by the 3D approval and recorded in ready.json. Temp roots only.

    python -m unittest test_mirror_v2      (from tools/preview/v2)
"""
import base64
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import builds  # noqa: E402
import catalog  # noqa: E402
import orchestrator  # noqa: E402
import taskqueue  # noqa: E402
from test_paint_labels import painted_glb  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402
from test_v2 import RACES  # noqa: E402


class MirrorCase(Phase3Case):
    def mirror(self, race='human_male', module='outfit', name='s', rev=None, **body):
        item = self.item(name)
        jobs = {f'{u["race"]}/{u["module"]}': u['job'] for u in item['units']}
        payload = {'id': f'set:{name}', 'race': race, 'module': module, 'rev': item['rev'] if rev is None else rev,
                   'job': jobs.get(f'{race}/{module}')} | body
        return self.post('/api/v2/mirror', payload)

    def unit(self, race='human_male', module='outfit', name='s'):
        return next(u for u in self.item(name)['units'] if u['race'] == race and u['module'] == module)

    def choice_file(self, race='human_male', name='s'):
        return self.root / 'models' / name / 'j1' / race / 'outfit' / 'mirror_choice.json'

    def module_dir(self, race='human_male', name='s'):
        return self.root / 'models' / name / 'j1' / race / 'outfit'


class MirrorDecisionTests(MirrorCase):
    def test_round_trip_like_a_lod_pick(self):
        self.sets_ready()
        self.assertIsNone(self.unit()['mirror'])                                           # the default: None, nothing mirrored
        status, result = self.mirror(mirror='left')
        self.assertEqual((status, result['rev'], result['mirror'], result['previous']), (200, 1, {'side': 'left', 'snap': 1.0}, None), result)
        saved = json.loads(self.choice_file().read_text())
        self.assertEqual((saved['mirror'], saved['snap']), ('left', 1.0))
        self.assertEqual(self.unit()['mirror'], {'side': 'left', 'snap': 1.0})
        self.assertIsNone(self.unit('dwarf_male')['mirror'])                               # per unit
        record = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual((record['rev'], record['history'][-1]['action'], record['history'][-1]['detail']['unit']), (1, 'mirror', 'human_male/outfit'))
        self.assertEqual(self.mirror(mirror='left', snap=1.0)[1]['rev'], 1)                # the same value writes nothing
        status, result = self.mirror(mirror='right', snap=0.44)                            # the slider: rounded to its step
        self.assertEqual((status, result['rev'], result['mirror'], result['previous']), (200, 2, {'side': 'right', 'snap': 0.4}, {'side': 'left', 'snap': 1.0}))
        status, result = self.mirror(mirror='none')
        self.assertEqual((status, result['rev'], result['mirror']), (200, 3, None))
        self.assertFalse(self.choice_file().exists())
        self.assertIsNone(self.unit()['mirror'])

    def test_hand_join_round_trip(self):
        """The hand join of Left (user 2026-11-29): wrist is the default and has no key in the choice (an old client / file is the same choice),
        elbow / mirrored are stored in mirror_choice.json and the choice, a change bumps the rev, Right has none, a bad one is refused."""
        self.sets_ready()
        status, result = self.mirror(mirror='left')                                        # the default: the wrist, no key
        self.assertEqual((status, result['mirror']), (200, {'side': 'left', 'snap': 1.0}))
        self.assertEqual(json.loads(self.choice_file().read_text())['hand_join'], 'wrist')
        self.assertEqual(self.mirror(mirror='left', hand_join='wrist')[1]['rev'], 1)       # the same value writes nothing
        status, result = self.mirror(mirror='left', hand_join='elbow')
        self.assertEqual((status, result['rev'], result['mirror'], result['previous']),
                         (200, 2, {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'}, {'side': 'left', 'snap': 1.0}))
        self.assertEqual(json.loads(self.choice_file().read_text())['hand_join'], 'elbow')
        self.assertEqual(self.unit()['mirror'], {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})
        status, result = self.mirror(mirror='left', snap=0.5, hand_join='mirrored')
        self.assertEqual((status, result['rev'], result['mirror']), (200, 3, {'side': 'left', 'snap': 0.5, 'hand_join': 'mirrored'}))
        self.assertEqual(self.unit()['mirror'], {'side': 'left', 'snap': 0.5, 'hand_join': 'mirrored'})
        status, result = self.mirror(mirror='right', hand_join='elbow')                    # Right has none: not stored
        self.assertEqual((status, result['mirror']), (200, {'side': 'right', 'snap': 1.0}))
        self.assertNotIn('hand_join', json.loads(self.choice_file().read_text()))
        self.assertEqual(self.mirror(mirror='left', hand_join='knee')[0], 400)
        self.assertEqual(self.unit()['mirror'], {'side': 'right', 'snap': 1.0})

    def test_refusals(self):
        self.full_set('s', 'j1', ('outfit',))
        self.full_set('a', 'j1', ('body_armor',))
        for bad in ({'mirror': 'sideways'}, {'mirror': 'left', 'snap': 9}, {'mirror': 'left', 'snap': -1}, {'mirror': 'left', 'snap': 'x'}):
            self.assertEqual(self.mirror(**bad)[0], 400, bad)
        self.assertEqual(self.mirror(module='body_armor', name='a', mirror='left')[0], 400)   # only outfit units
        self.assertEqual(self.mirror(race='martian', mirror='left')[0], 400)
        self.assertEqual(self.post('/api/v2/mirror', {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'job': 'j1', 'mirror': 'left'})[0], 400)   # rev required
        status, result = self.mirror(mirror='left', job='other')
        self.assertEqual((status, result['code']), (409, 'job'))
        self.assertEqual(self.mirror(mirror='left')[0], 200)
        status, result = self.mirror(mirror='right', rev=0)                                # a stale tab
        self.assertEqual((status, result['code'], result['rev']), (409, 'rev', 1))
        self.assertEqual(self.unit()['mirror']['side'], 'left')
        self.assertFalse(list((self.root / 'models' / 'a').rglob('mirror_choice.json')))

    def test_frozen_by_the_3d_approval(self):
        self.sets_ready()
        self.assertEqual(self.mirror(mirror='left', snap=0.5)[0], 200)
        units, lods = self.shown()
        # the confirmation sends the choice it showed; another one on the server is a 409 `changed`, nothing approved
        wrong = {k: v | {'mirror': None} for k, v in units.items()}
        status, result = self.approve('s', 1, units=wrong, lods=lods)
        self.assertEqual((status, result['code']), (409, 'changed'), result)
        self.assertIn('mirror', ' '.join(result['changes']))
        shown = {k: v | {'mirror': 'left:0.5' if k == 'human_male/outfit' else None} for k, v in units.items()}
        status, result = self.approve('s', 1, units=shown, lods=lods)
        self.assertEqual(status, 200, result)
        approval = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['lod_approval']
        self.assertEqual(approval['units']['human_male/outfit']['mirror'], {'side': 'left', 'snap': 0.5})
        self.assertNotIn('mirror', approval['units']['dwarf_male/outfit'])
        self.assertEqual(self.unit()['mirror'], {'side': 'left', 'snap': 0.5})
        status, result = self.mirror(mirror='right')                                       # view only once approved
        self.assertEqual((status, result['code']), (409, 'locked'))
        self.assertEqual(json.loads(self.choice_file().read_text())['mirror'], 'left')
        self.assertEqual(self.act('set:s', 'unapprove', rev=self.item()['rev'], args={'to': '3d'})[0], 200)
        self.assertEqual(self.mirror(mirror='right')[0], 200)                              # back in 3D: it can change again
        # an approval without the `mirror` field (an older client) still freezes what is saved
        self.assertEqual(self.approve('s', self.item()['rev'])[0], 200)
        approval = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['lod_approval']
        self.assertEqual(approval['units']['human_male/outfit']['mirror']['side'], 'right')

    def test_the_hand_join_is_frozen_with_the_approval(self):
        self.sets_ready()
        self.assertEqual(self.mirror(mirror='left', hand_join='elbow')[0], 200)
        units, lods = self.shown()
        status, result = self.approve('s', 1, units={k: v | {'mirror': 'left:1.0' if k == 'human_male/outfit' else None} for k, v in units.items()}, lods=lods)
        self.assertEqual((status, result['code']), (409, 'changed'), result)               # the dialog showed the wrist, the server has the elbow
        shown = {k: v | {'mirror': 'left:1.0:elbow' if k == 'human_male/outfit' else None} for k, v in units.items()}
        self.assertEqual(self.approve('s', 1, units=shown, lods=lods)[0], 200)
        approval = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['lod_approval']
        self.assertEqual(approval['units']['human_male/outfit']['mirror'], {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})


class MirrorBuildTests(MirrorCase):
    def test_fingerprint_follows_the_choice(self):
        self.sets_ready()
        mod = self.module_dir()
        plain = builds.fingerprint_module(mod, '0p2')
        self.assertEqual(plain, builds.lb().fingerprint_module(mod, '0p2'))                # None: the builder's fingerprint as it always was
        self.assertEqual(self.mirror(mirror='left')[0], 200)
        left = builds.fingerprint_module(mod, '0p2')                                       # (the choice file's stamp invalidates the cache)
        self.assertNotEqual(left, plain)
        self.assertEqual(left, builds.lb().fingerprint_module(mod, '0p2', 'left:1.0'))
        self.assertEqual(builds.mirror_spec(mod), 'left:1.0')
        self.assertEqual(self.mirror(mirror='left', snap=2)[0], 200)
        self.assertNotIn(builds.fingerprint_module(mod, '0p2'), (plain, left))             # the snap distance is part of it
        self.assertEqual(self.mirror(mirror='none')[0], 200)
        self.assertEqual(builds.fingerprint_module(mod, '0p2'), plain)
        self.assertEqual(builds.fingerprint_module(self.module_dir('dwarf_male'), '0p2'),
                         builds.lb().fingerprint_module(self.module_dir('dwarf_male'), '0p2'))

    def test_fingerprint_follows_the_hand_join(self):
        """The hand join is part of the spec / build id only when it is not the default wrist (so a choice made before it existed keeps its build)."""
        self.sets_ready()
        mod = self.module_dir()
        self.assertEqual(self.mirror(mirror='left')[0], 200)
        wrist = builds.fingerprint_module(mod, '0p2')
        self.assertEqual(wrist, builds.lb().fingerprint_module(mod, '0p2', 'left:1.0'))
        self.assertEqual(self.mirror(mirror='left', hand_join='elbow')[0], 200)
        elbow = builds.fingerprint_module(mod, '0p2')
        self.assertEqual((builds.mirror_spec(mod), elbow), ('left:1.0:elbow', builds.lb().fingerprint_module(mod, '0p2', 'left:1.0:elbow')))
        self.assertEqual(self.mirror(mirror='left', hand_join='mirrored')[0], 200)
        mirrored = builds.fingerprint_module(mod, '0p2')
        self.assertEqual(builds.mirror_spec(mod), 'left:1.0:mirrored')
        self.assertEqual(len({wrist, elbow, mirrored}), 3)
        self.assertEqual(builds.lb().mirror_spec({'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'}), 'left:1.0:elbow')
        self.assertEqual(builds.lb().mirror_spec({'side': 'right', 'snap': 1.0, 'hand_join': 'elbow'}), 'right:1.0')
        self.assertEqual(self.mirror(mirror='right')[0], 200)
        self.assertEqual(builds.mirror_spec(mod), 'right:1.0')

    def test_a_changed_choice_makes_the_layers_stale_and_rebuilds(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        for race in RACES:
            self.publish_current('s', 'j1', race, 'outfit')
        self.build_bare(*RACES)
        queue = taskqueue.for_root(self.root)
        for task in queue.open_tasks():                                                    # (the approval's tasks: done, as after a real build)
            self.settle(task['id'])
        self.assertEqual(self.item()['stage'], 'aligned')
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        # the choice changes behind the approval (by hand: the app refuses it while approved): the published layers were built with another
        # choice, so they are not this unit's build any more: not shown as built, never approved, built again by the reconcile step
        args, rev = self.aligned_args()
        self.choice_file().write_text(json.dumps({'mirror': 'left', 'snap': 1.0}))
        catalog.invalidate()
        item = self.item()
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {'human_male/outfit': 'none', 'dwarf_male/outfit': 'published'})
        self.assertEqual(item['stage'], '3d')                                              # (building again)
        self.assertIn(self.act('set:s', 'approve', rev=rev, args=args)[0], (400, 409))     # the Aligned approval is refused
        self.assertEqual(actions.ensure_set_tasks(self.root, catalog.derive_one(self.root, 's')), {'human_male/outfit': 'queued'})
        self.choice_file().unlink()
        catalog.invalidate()
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'published')
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        # the user's way: Back to 3D, choose, approve again -> that unit gets a new layer task, the unchanged one is current
        self.assertEqual(self.act('set:s', 'unapprove', rev=self.item()['rev'], args={'to': '3d'})[0], 200)
        self.assertEqual(self.mirror(mirror='right')[0], 200)
        self.assertEqual(self.approve('s', self.item()['rev'])[0], 200)
        open_units = sorted(t['unit'] for t in queue.tasks(lane='layers') if t['state'] in taskqueue.OPEN)
        self.assertEqual(open_units, ['human_male/outfit'])

    def test_ready_json_records_the_frozen_choice(self):
        self.sets_ready()
        self.assertEqual(self.mirror(mirror='left', snap=1.5)[0], 200)
        self.assertEqual(self.approve('s', 1)[0], 200)
        records = {race: self.publish_current('s', 'j1', race, 'outfit') for race in RACES}
        self.build_bare(*RACES)
        # a published build of the mirrored unit that does not say it was built mirrored is not this unit's build
        self.assertEqual({k: v['status'] for k, v in self.item()['builds'].items()}, {'human_male/outfit': 'queued', 'dwarf_male/outfit': 'published'})
        out = self.module_dir() / 'layers'
        record = records['human_male'] | {'mirror': 'left:1.5'}                             # what build.py records for a mirrored build
        (out / record['build_id'] / 'build.json').write_text(json.dumps(record))
        (out / 'current_0p2.json').write_text(json.dumps(record))
        catalog.invalidate()
        args, rev = self.aligned_args()
        status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['units']['outfit']['mirror'], {'side': 'left', 'snap': 1.5})
        self.assertNotIn('mirror', ready['races']['dwarf_male']['units']['outfit'])


class MirrorEditorTests(MirrorCase):
    def setUp(self):
        super().setUp()
        self.sets_ready()
        reduced = self.module_dir() / 'reduced'
        (reduced / 'lod_error_0p2.glb').write_bytes(painted_glb())                          # 2 + 3 triangles
        import numpy as np
        np.savez(reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary', 'secondary']),
                 palette_garment_hex=np.array(['#19D228', '#1E41EB']), material_palette_source_rgb=np.array([[0.9, 0.1, 0.137], [0, 1, 0], [0, 0, 1]]),
                 body_part_glb_order=np.array([0, 1, 2, 3, 4]), body_part_names=np.array(['hand.r', 'forearm_stretch.r', 'hand.l', 'forearm_stretch.l', 'spine_01.x']))
        manifest = json.loads((reduced / 'manifest.json').read_text())
        manifest |= {'normalization_scale': 1.25, 'normalization_origin_rotated': [0.01, 0.0, 0.0], 'rotation_to_review': [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                     'mirror': {'enabled': True, 'plane_x_mesh': -0.005, 'base_symmetry': {'left_mean_x': 0.3}}}
        (reduced / 'manifest.json').write_text(json.dumps(manifest))
        self.q = 'id=set:s&race=human_male&module=outfit&lod=0p2'

    def test_label_edits_carry_the_mirror_data(self):
        status, data = self.get(f'/api/v2/label_edits?{self.q}')
        self.assertEqual(status, 200, data)
        self.assertIsNone(data['mirror'])
        info = data['mirror_info']
        self.assertEqual(info['normal'], [1.0, 0.0, -0.0])
        self.assertAlmostEqual(info['offset'], 0.01 - 0.005 / 1.25)                         # the plane back in the GLB's own units
        self.assertAlmostEqual(info['per_pct'], 0.02 / 1.25)                                # 1 % of the height (2 review units)
        self.assertEqual((info['left_sign'], info['snap_default'], info['snap_max']), (1.0, 1.0, 3.0))
        self.assertEqual(list(base64.b64decode(info['parts'])), [1, 2, 3, 4, 0])            # hand.r, forearm.r, hand.l, forearm.l, other
        self.assertEqual(self.mirror(mirror='right', snap=0.5)[0], 200)
        self.assertEqual(self.get(f'/api/v2/label_edits?{self.q}')[1]['mirror'], {'side': 'right', 'snap': 0.5})

    def test_edits_stay_per_original_face(self):
        """The mirror never touches the edits file: the same face indices, both halves' paint kept, whichever side is chosen."""
        info = self.get(f'/api/v2/label_edits?{self.q}')[1]
        body = {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'], 'source_sha256': info['source_sha256'],
                'base_updated_at': None, 'faces': {'0': 'primary', '4': 'secondary'}, 'marks': [1]}
        self.assertEqual(self.post('/api/v2/label_edits', body)[0], 200)
        before = (self.module_dir() / 'reduced' / 'label_edits' / 'lod_0p2.json').read_bytes()
        for side in ('left', 'right', 'none'):
            self.assertEqual(self.mirror(mirror=side)[0], 200)
            data = self.get(f'/api/v2/label_edits?{self.q}')[1]
            self.assertEqual((data['edits']['faces'], data['edits']['marks'], data['stale']), ({'0': 'primary', '4': 'secondary'}, [1], False))
        self.assertEqual((self.module_dir() / 'reduced' / 'label_edits' / 'lod_0p2.json').read_bytes(), before)

    def test_no_mirror_data_for_other_kinds_or_without_a_manifest(self):
        import paint_labels
        self.assertIsNone(paint_labels.mirror_info(self.root / 'models/s/j1/human_male/body_armor', '0p2', 5))
        (self.module_dir('dwarf_male') / 'reduced' / 'manifest.json').write_text('{}')
        self.assertIsNone(paint_labels.mirror_info(self.module_dir('dwarf_male'), '0p2', 5))


if __name__ == '__main__':
    unittest.main()
