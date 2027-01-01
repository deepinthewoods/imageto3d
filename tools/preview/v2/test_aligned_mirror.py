"""Tests of Mirror in Aligned in the v2 preview backend (user 2026-12-10): the per-race Mirror choice of an outfit unit that is not mirrored
in 3D (pipeline_v2.json `aligned_mirror`, POST /api/v2/aligned_mirror), the app's own mirror lane (mirror_lane: NOT the layer queue), the
mirror build shown in place of the layer build once it is published, the Aligned approval freezing exactly that build (ready.json), Completed
and Mix following, and a rebuilt layer build being mirrored again by the reconcile step.

Run: python -m unittest tools/preview/v2/test_aligned_mirror.py   (temp roots only; the real root is never touched)

The mirror builds are made by a FAKE mirror script (the layout, names, fingerprint and last-line JSON of tools/layers/layer_mirror.py, whose
stdlib part it loads; the slot files are copies of the source build's), run by the REAL lane; the geometry is tested in
tools/layers/test_layer_mirror.py.
"""
import hashlib
import json
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import builds  # noqa: E402
import catalog  # noqa: E402
import decisions  # noqa: E402
import mirror_lane  # noqa: E402
import taskqueue  # noqa: E402
from test_phase3 import ARMOUR, Phase3Case  # noqa: E402

FAKE_MIRROR = '''import importlib.util, json, pathlib, shutil, sys, time
args = sys.argv[1:]
root = pathlib.Path(args[0])
opt = lambda name, default=None: args[args.index(name) + 1] if name in args else default
ctl = pathlib.Path(opt('--ctl'))
cfg = json.loads(ctl.read_text()) if ctl.exists() else {}
spec = importlib.util.spec_from_file_location('layer_mirror', opt('--mirror-py'))
lm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lm)
lod, side, legs, arms, snap, variant = opt('--lod'), opt('--side'), opt('--legs'), opt('--arms'), float(opt('--snap')), opt('--source-variant')
choice = lm.normalise(side, snap, legs=legs, arms=arms)
runs = ctl.parent / 'mirror-runs'
runs.write_text(str(int(runs.read_text()) + 1 if runs.exists() else 1))
time.sleep(float(cfg.get('mirror_sleep', 0)))
if cfg.get('mirror') == 'fail':
    print(json.dumps({'status': 'failed', 'error': 'fake mirror failure'}))
    sys.exit(1)
src = json.loads((root / ('current_' + lm.source_tag(lod, variant) + '.json')).read_text())
fp = lm.fingerprint(src, choice)
build_id = lm.tag(lod, choice, variant) + '-' + fp[:12]
if not (root / build_id).exists():
    shutil.copytree(root / src['build_id'], root / build_id)
slots = {k: v | {'glb': build_id + '/' + k + '.glb', 'json': build_id + '/' + k + '.json'} for k, v in src['slots'].items()}
am = dict(choice) | {'source_build_id': src['build_id'], 'source_fingerprint': src['fingerprint'], 'source_tag': lm.source_tag(lod, variant)}
rec = src | {'build_id': build_id, 'fingerprint': fp, 'slots': slots, 'aligned_mirror': am}
(root / build_id / 'build.json').write_text(json.dumps(rec))
(root / lm.pointer_name(lod, choice, variant)).write_text(json.dumps(rec))
print(json.dumps({'status': 'ok', 'build_id': build_id}))
'''


class AlignedMirrorTests(Phase3Case):
    HANDS = {'active': True, 'join': 'wrist', 'reason': 'garment on the forearms (fake)'}
    KEY = 'human_male/outfit'

    def setUp(self):
        super().setUp()
        self.fake_mirror = Path(self.temp.name) / 'fake_mirror.py'
        self.fake_mirror.write_text(FAKE_MIRROR)
        mirror_lane.reset()
        mirror_lane.ARGV = lambda module, lod, variant, choice: (
            [sys.executable, str(self.fake_mirror)] + mirror_lane.default_argv(module, lod, variant, choice)[2:]
            + ['--ctl', str(self.ctl), '--mirror-py', str(builds.LAYER_MIRROR_PY)])

    def tearDown(self):
        self.wait()
        mirror_lane.ARGV = None
        mirror_lane.reset()
        super().tearDown()

    def wait(self, timeout=60.0):
        end = time.time() + timeout
        while not mirror_lane.idle():
            if time.time() > end:
                self.fail('the mirror lane did not finish')
            time.sleep(0.05)
        catalog.invalidate()

    def outfit(self, name='s'):
        self.control(hands={self.KEY: self.HANDS})
        orch, _ = self.approve_and_build(name)
        self.assertEqual(self.item(name)['stage'], 'aligned')
        return orch

    def mirror_post(self, name='s', **body):
        return self.post('/api/v2/aligned_mirror', {'id': f'set:{name}', 'race': 'human_male', 'side': 'left', 'rev': self.item(name)['rev']} | body)

    def mirror_runs(self):
        f = self.ctl.parent / 'mirror-runs'
        return int(f.read_text()) if f.exists() else 0

    def layers_dir(self):
        return self.root / 'models/s/j1/human_male/outfit/layers'

    def test_none_by_default_and_a_side_mirrors_outside_the_layer_queue(self):
        self.outfit()
        item = self.item()
        state = item['aligned_mirror']['human_male']
        self.assertEqual((state['possible'], state['choice'], state['shown'], state['status'], state['frozen']), (True, None, False, None, None))
        self.assertEqual((state['snap_default'], state['snap_max']), (1.0, 3.0))
        normal = item['builds'][self.KEY]['build_id']
        self.assertEqual(state['source_build_id'], normal)
        rev, tasks = item['rev'], len(taskqueue.for_root(self.root).tasks(limit=1000))
        # refused: a bad side / snap / race, a stale rev (nothing written, nothing made)
        self.assertEqual(self.mirror_post(side='up')[0], 400)
        self.assertEqual(self.mirror_post(snap=9)[0], 400)
        self.assertEqual(self.mirror_post(race='elf_male')[0], 400)
        self.assertEqual(self.mirror_post(rev=rev + 5)[0], 409)
        self.assertEqual((self.item()['rev'], self.mirror_runs()), (rev, 0))
        # a side: saved, and the mirror build starts at once in the mirror lane (no task in the layer queue)
        self.control(hands={self.KEY: self.HANDS}, mirror_sleep=0.5)
        status, body = self.mirror_post()
        self.assertEqual((status, body['aligned_mirror'], body['rev']), (200, {'human_male': {'side': 'left', 'snap': 1.0}}, rev + 1), body)
        self.assertIn(body['build'], ('queued', 'building'))
        self.assertEqual(len(taskqueue.for_root(self.root).tasks(limit=1000)), tasks)
        self.assertEqual(json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['aligned_mirror'], {'human_male': {'side': 'left', 'snap': 1.0}})
        # meanwhile: the unmirrored build is shown, and Approve waits
        item = self.item()
        state = item['aligned_mirror']['human_male']
        self.assertEqual((item['stage'], item['builds'][self.KEY]['build_id'], state['shown']), ('aligned', normal, False))
        self.assertIn(state['status'], ('queued', 'building'))
        args, arev = self.aligned_args()
        status, body = self.act('set:s', 'approve', rev=arev, args=args | {'mirror': {'human_male': {'side': 'left', 'snap': 1.0}, 'dwarf_male': None}})
        self.assertEqual((status, body.get('code')), (409, 'changed'), body)
        # made: its own pointer beside the layer build's, which is untouched; every layer of the unit now comes from the mirror build
        self.wait()
        self.assertEqual(json.loads((self.layers_dir() / 'current_0p2.json').read_text())['build_id'], normal)
        mirror_id = json.loads((self.layers_dir() / 'current_0p2__mleft.json').read_text())['build_id']
        self.assertTrue(mirror_id.startswith('0p2__mleft-'), mirror_id)
        item = self.item()
        rec, state = item['builds'][self.KEY], item['aligned_mirror']['human_male']
        self.assertEqual((rec['build_id'], rec['status'], rec['aligned_mirror']), (mirror_id, 'published', {'side': 'left', 'snap': 1.0, 'source_build_id': normal}))
        self.assertTrue(all(url.split('/')[-2] == mirror_id for url in rec['slots'].values()), rec['slots'])
        self.assertEqual((state['shown'], state['status'], state['build_id'], state['source_build_id']), (True, 'published', mirror_id, normal))
        self.assertEqual(item['stage'], 'aligned')
        rows = [r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's']
        self.assertEqual({r['build_id'] for r in rows}, {mirror_id})                           # Mix follows
        self.assertNotIn('aligned_mirror', item['builds']['dwarf_male/outfit'])                # the other race is untouched
        self.assertEqual(item['aligned_mirror']['dwarf_male']['choice'], None)
        # the layer builder's own business still reads the layer build: nothing stale, nothing to rebuild
        info = catalog.derive_one(self.root, 's')
        self.assertEqual([(v, r['build_id']) for v, r in catalog.build_records(info, self.KEY)], [(None, normal)])
        self.assertEqual(self.act('set:s', 'rebuild', rev=item['rev'], args={})[1]['queued'], 0)
        # None: the unmirrored build at once, nothing made; the side again: the mirror build at once, nothing made
        runs = self.mirror_runs()
        status, body = self.mirror_post(side='none')
        self.assertEqual((status, body['aligned_mirror'], body['build']), (200, {}, None), body)
        self.assertEqual(self.item()['builds'][self.KEY]['build_id'], normal)
        self.assertTrue((self.layers_dir() / 'current_0p2__mleft.json').is_file())             # kept
        status, body = self.mirror_post()
        self.assertEqual((status, body['build'], body['state']['shown']), (200, 'current', True), body)
        self.assertEqual(self.item()['builds'][self.KEY]['build_id'], mirror_id)
        self.assertEqual(self.mirror_runs(), runs)
        # the other side and another snap are builds of their own
        self.assertEqual(self.mirror_post(side='right')[0], 200)
        self.wait()
        right = self.item()['builds'][self.KEY]['build_id']
        self.assertTrue(right.startswith('0p2__mright-'), right)
        self.assertEqual(self.mirror_post(side='right', snap=2.0)[0], 200)
        self.wait()
        wider = self.item()['builds'][self.KEY]
        self.assertNotEqual(wider['build_id'], right)
        self.assertEqual(wider['aligned_mirror']['snap'], 2.0)
        self.assertEqual(self.mirror_runs(), runs + 2)

    def test_refused_where_there_is_no_such_choice(self):
        self.full_set('a', 'j1', ARMOUR)
        self.assertEqual(self.approve('a', 0)[0], 200)
        status, body = self.mirror_post('a')
        self.assertEqual(status, 400, body)
        self.assertIn('outfit', body['error'])
        self.assertEqual(self.item('a')['aligned_mirror'], {})
        self.sets_ready('n')                                                                   # not approved in 3D yet
        self.assertEqual(self.mirror_post('n')[0], 400)
        self.assertEqual(self.mirror_runs(), 0)
        # a unit mirrored in 3D has no Mirror in Aligned (its layer build is the mirrored one)
        self.assertFalse(catalog.aligned_mirror_possible({'module': 'outfit'}, {'mirror': {'side': 'left', 'snap': 1.0}}))
        self.assertTrue(catalog.aligned_mirror_possible({'module': 'outfit'}, {'job': 'j1'}))
        self.assertFalse(catalog.aligned_mirror_possible({'module': 'body_armor'}, {'job': 'j1'}))

    def test_a_failed_mirror_build_is_shown_and_retried_by_picking_again(self):
        orch = self.outfit()
        normal = self.item()['builds'][self.KEY]['build_id']
        self.control(hands={self.KEY: self.HANDS}, mirror='fail')
        self.assertEqual(self.mirror_post()[0], 200)
        self.wait()
        item = self.item()
        state = item['aligned_mirror']['human_male']
        self.assertEqual((item['builds'][self.KEY]['build_id'], state['shown'], state['status'], state['error']), (normal, False, 'failed', 'fake mirror failure'))
        runs = self.mirror_runs()
        orch.reconcile()                                                                       # never started again by itself
        self.wait()
        self.assertEqual(self.mirror_runs(), runs)
        self.control(hands={self.KEY: self.HANDS})
        self.assertIn(self.mirror_post()[1]['build'], ('queued', 'building'))                  # the same choice again: a retry
        self.wait()
        self.assertTrue(self.item()['aligned_mirror']['human_male']['shown'])

    def test_a_rebuilt_layer_build_is_mirrored_again_by_the_reconcile_step(self):
        orch = self.outfit()
        self.assertEqual(self.mirror_post()[0], 200)
        self.wait()
        first = self.item()['builds'][self.KEY]
        # the layer build is published again under another id (a rebuild): the old mirror build is not its mirror
        layers = self.layers_dir()
        record = json.loads((layers / 'current_0p2.json').read_text())
        new_id = record['build_id'] + '-r2'
        (layers / record['build_id']).rename(layers / new_id)
        new = json.loads(json.dumps(record).replace(record['build_id'], new_id))
        (layers / new_id / 'build.json').write_text(json.dumps(new))
        (layers / 'current_0p2.json').write_text(json.dumps(new))
        catalog.invalidate()
        item = self.item()
        state = item['aligned_mirror']['human_male']
        self.assertEqual((item['builds'][self.KEY]['build_id'], state['shown'], state['status']), (new_id, False, 'none'))
        orch.reconcile()
        self.wait()
        item = self.item()
        rec = item['builds'][self.KEY]
        self.assertEqual((rec['aligned_mirror']['source_build_id'], item['aligned_mirror']['human_male']['shown']), (new_id, True))
        self.assertNotEqual(rec['build_id'], first['build_id'])
        # a race whose choice is None is never mirrored by the reconcile step
        runs = self.mirror_runs()
        self.assertEqual(self.mirror_post(side='none')[0], 200)
        orch.reconcile()
        self.wait()
        self.assertEqual(self.mirror_runs(), runs)

    def test_the_hand_aligned_variant_is_mirrored_as_its_own_build(self):
        orch = self.outfit()
        self.assertEqual(self.post('/api/v2/hand_align', {'id': 'set:s', 'race': 'human_male', 'on': True, 'rev': self.item()['rev']})[0], 200)
        self.drive(orch, self.settled)
        hand_id = self.item()['builds'][self.KEY]['build_id']
        self.assertTrue(hand_id.startswith('0p2__hand-'), hand_id)
        self.assertEqual(self.mirror_post(side='right')[0], 200)
        self.wait()
        item = self.item()
        rec = item['builds'][self.KEY]
        self.assertTrue(rec['build_id'].startswith('0p2__hand__mright-'), rec['build_id'])
        self.assertEqual((rec['variant'], rec['aligned_mirror']['source_build_id']), ('hand', hand_id))
        self.assertTrue((self.layers_dir() / 'current_0p2__hand__mright.json').is_file())
        self.assertEqual((item['hand_align']['human_male']['shown'], item['aligned_mirror']['human_male']['shown']), (True, True))
        # arms back to normal: the mirror of the NORMAL build is another build, made now
        self.assertEqual(self.post('/api/v2/hand_align', {'id': 'set:s', 'race': 'human_male', 'on': False, 'rev': item['rev']})[0], 200)
        self.assertEqual(self.item()['aligned_mirror']['human_male']['shown'], False)
        orch.reconcile()
        self.wait()
        self.assertTrue(self.item()['builds'][self.KEY]['build_id'].startswith('0p2__mright-'))

    def test_approve_freezes_the_mirror_build_into_ready_json(self):
        self.outfit()
        self.assertEqual(self.mirror_post(snap=1.5)[0], 200)
        self.wait()
        item = self.item()
        mirror_id, normal = item['builds'][self.KEY]['build_id'], item['aligned_mirror']['human_male']['source_build_id']
        args, rev = self.aligned_args()
        self.assertEqual(args['builds'][self.KEY], mirror_id)
        shown = {'human_male': {'side': 'left', 'snap': 1.5}, 'dwarf_male': None}
        self.assertEqual(sorted(item['aligned_mirror']), sorted(shown))
        for bad in ({'human_male': None, 'dwarf_male': None}, {'human_male': {'side': 'right', 'snap': 1.5}, 'dwarf_male': None},
                    {'human_male': {'side': 'left', 'snap': 1.0}, 'dwarf_male': None}, {'human_male': {'side': 'left', 'snap': 1.5}}):
            self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'mirror': bad})[1].get('code'), 'changed', bad)
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'mirror': {'human_male': {'side': 'up'}, 'dwarf_male': None}})[0], 400)
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'builds': args['builds'] | {self.KEY: normal}})[1].get('code'), 'changed')
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'mirror': shown})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        human = ready['races']['human_male']
        unit = human['units']['outfit']
        self.assertEqual(human['mirror'], {'side': 'left', 'snap': 1.5, 'build_id': mirror_id})
        self.assertEqual((unit['build_id'], unit['aligned_mirror']), (mirror_id, {'side': 'left', 'snap': 1.5, 'source_build_id': normal}))
        self.assertNotIn('mirror', unit)                                                       # (that key is the 3D tab's Mirror choice)
        self.assertTrue(all(f'/{mirror_id}/' in f'/{entry["glb"]}' for entry in unit['slots'].values()), unit['slots'])
        for entry in unit['slots'].values():                                                   # the mirror build's own files, with their hashes
            self.assertEqual(hashlib.sha256((self.root / entry['glb']).read_bytes()).hexdigest(), entry['sha256'])
        self.assertNotIn('mirror', ready['races']['dwarf_male'])
        self.assertNotIn('aligned_mirror', ready['races']['dwarf_male']['units']['outfit'])
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['mirror'], {'human_male': {'side': 'left', 'snap': 1.5, 'build_id': mirror_id}})
        self.assertEqual(data['aligned_approval']['units'][self.KEY]['build_id'], mirror_id)
        self.assertEqual(self.item()['aligned_mirror']['human_male']['frozen'], {'side': 'left', 'snap': 1.5, 'build_id': mirror_id})
        # Completed keeps certifying the frozen build, also after the pointer moved on to another snap; the change is flagged
        self.assertEqual(self.mirror_post(snap=2.5)[0], 200)
        self.wait()
        item = self.item()
        self.assertEqual((item['stage'], item['not_completed']), ('completed', []))
        self.assertNotEqual(item['builds'][self.KEY]['build_id'], mirror_id)
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertIn('mirror changed since approval', [b['text'] for b in card['badges']])
        self.assertEqual(self.mirror_post(side='none')[0], 200)
        item = self.item()
        self.assertEqual((item['stage'], item['builds'][self.KEY]['build_id']), ('completed', normal))
        status, body = self.approve_aligned()                                                  # (no args.mirror: the shown values)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertNotIn('mirror', ready['races']['human_male'])
        self.assertEqual(ready['races']['human_male']['units']['outfit']['build_id'], normal)
        self.assertNotIn('mirror', json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['aligned_approval'])
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertNotIn('mirror changed since approval', [b['text'] for b in card['badges']])

    def test_a_damaged_frozen_mirror_build_ends_completed(self):
        self.outfit()
        self.assertEqual(self.mirror_post()[0], 200)
        self.wait()
        self.assertEqual(self.approve_aligned()[1].get('stage'), 'completed')
        mirror_id = self.item()['builds'][self.KEY]['build_id']
        glb = self.layers_dir() / mirror_id / 'outfit.glb'
        glb.write_bytes(glb.read_bytes() + b'x')
        catalog.invalidate()
        item = self.item()
        self.assertNotEqual(item['stage'], 'completed')

    def test_the_decisions_file_validates_aligned_mirror(self):
        self.assertEqual(decisions.defaults('s')['aligned_mirror'], {})
        self.assertIsNone(decisions.validate({'schema': 1, 'aligned_mirror': {'human_male': {'side': 'left', 'snap': 1.0}}}))
        self.assertIsNone(decisions.validate({'schema': 1, 'aligned_approval': {'units': {}, 'mirror': {'human_male': {'side': 'right', 'snap': 0, 'build_id': 'x'}}}}))
        for bad in ({'aligned_mirror': {'human_male': 'left'}}, {'aligned_mirror': ['human_male']}, {'aligned_mirror': {'human_male': {'side': 'up', 'snap': 1.0}}},
                    {'aligned_mirror': {'human_male': {'side': 'left', 'snap': 4}}}, {'aligned_mirror': {'human_male': {'side': 'left', 'snap': 1.0, 'x': 1}}},
                    {'aligned_approval': {'units': {}, 'mirror': {'human_male': {'side': 'left', 'snap': 1.0}}}}):
            self.assertIsNotNone(decisions.validate({'schema': 1} | bad), bad)

    def test_names_come_from_layer_mirror(self):
        lm = builds.lmir()
        self.assertEqual(lm.pointer_name('0p2', 'left'), 'current_0p2__mleft.json')
        self.assertEqual(lm.pointer_name('0p2', 'right', builds.HAND), 'current_0p2__hand__mright.json')
        self.assertEqual(lm.pointer_name('0p2', {'legs': 'right', 'snap': 1.0}), 'current_0p2__mlr.json')
        self.assertEqual(lm.pointer_name('0p2', {'arms': 'left', 'snap': 1.0}), 'current_0p2__mal.json')
        self.assertEqual(lm.pointer_name('0p2', {'legs': 'right', 'arms': 'left', 'snap': 1.0}), 'current_0p2__mlr_mal.json')
        self.assertNotIn('tools/layers/layer_mirror.py', builds.lb().CODE_DEPS)                 # never part of a layer build's fingerprint

    def test_partial_legs_and_arms_symmetry(self):
        self.outfit()
        # Legs-only right
        status, body = self.mirror_post(side='none', legs='right', snap=1.5)
        self.assertEqual(status, 200, body)
        self.wait()
        item = self.item()
        rec = item['builds'][self.KEY]
        self.assertTrue(rec['build_id'].startswith('0p2__mlr-'), rec['build_id'])
        self.assertEqual(item['aligned_mirror']['human_male']['choice'], {'legs': 'right', 'snap': 1.5})
        self.assertTrue(item['aligned_mirror']['human_male']['shown'])
        # Legs right + Arms left
        status, body = self.mirror_post(side='none', legs='right', arms='left', snap=1.0)
        self.assertEqual(status, 200, body)
        self.wait()
        item = self.item()
        rec = item['builds'][self.KEY]
        self.assertTrue(rec['build_id'].startswith('0p2__mlr_mal-'), rec['build_id'])
        self.assertEqual(item['aligned_mirror']['human_male']['choice'], {'legs': 'right', 'arms': 'left', 'snap': 1.0})
        # Approve freezes the partial choice into ready.json
        args, rev = self.aligned_args()
        shown = {'human_male': {'legs': 'right', 'arms': 'left', 'snap': 1.0}, 'dwarf_male': None}
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'mirror': shown})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['mirror'], {'legs': 'right', 'arms': 'left', 'snap': 1.0, 'build_id': rec['build_id']})
        # Validation rejects invalid partial combinations
        self.assertIsNotNone(decisions.validate({'schema': 1, 'aligned_mirror': {'human_male': {'side': 'left', 'legs': 'right', 'snap': 1.0}}}))
        self.assertIsNotNone(decisions.validate({'schema': 1, 'aligned_mirror': {'human_male': {'snap': 1.0}}}))
        self.assertIsNone(decisions.validate({'schema': 1, 'aligned_mirror': {'human_male': {'arms': 'left', 'snap': 1.0}}}))


if __name__ == '__main__':
    unittest.main()
