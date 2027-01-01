"""Tests of Stitch and Decimate of the limb pieces in the v2 preview backend (user 2026-12-11, DESIGN_PHASE3.md section X): the STITCH PACK
(one more layer build per unit with limb pieces, queued by itself at a lower priority than the normal builds: its own task, pointer
`current_<lod>__stitch.json`, stale mark) and the per-race Stitch method (pipeline_v2.json `stitch`, POST /api/v2/stitch) that shows the
pack's pieces of that method in place of the unit's own limb slots, at once; the per-race Decimate choice (`decimate`, POST
/api/v2/decimate = Bake) with the app's own decimate lane (NOT the layer queue) and the bake shown in place of the limb pieces; the Aligned
approval freezing both (ready.json); Completed and Mix following; the reconcile step baking again when the pieces a bake was made from
changed; and a set with neither choice being exactly what it was.

Run: python -m unittest tools/preview/v2/test_limbs.py   (temp roots only; the real root is never touched)

The layer builds and packs are made by the FAKE builder of test_phase3 (it knows `--stitch-pack`), the bakes by the REAL lane with a fake in
place of the node child process (decimate_lane.RUN: it copies each piece), except `test_the_real_bake_runs_in_node`, which runs
tools/preview/v2/decimate_bake.mjs on a real layer GLB when node and such a file are on this machine. The decimation itself is tested in
tools/preview/v2/test_decimate.mjs.
"""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import time
import types
import unittest
import urllib.parse

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import builds  # noqa: E402
import catalog  # noqa: E402
import decimate_lane  # noqa: E402
import decisions  # noqa: E402
import orchestrator  # noqa: E402
import taskqueue  # noqa: E402
from test_phase3 import ARMOUR, GAUNTLET_SLOTS, Phase3Case  # noqa: E402

HALF = {'ratio': 0.5, 'distance_mm': None, 'skin_only': False}


class LimbCase(Phase3Case):
    KEY = 'human_male/right_gauntlet_boot'
    SET = 'a'
    STITCH_PACKS = True                                    # (Phase3Case switches the packs off for every other test class)

    def setUp(self):
        super().setUp()
        self.bakes = []                                    # every job the fake node child got
        decimate_lane.reset()
        decimate_lane.RUN = self.fake_bake
        self.bake_mode = 'ok'

    def tearDown(self):
        self.wait()
        decimate_lane.RUN = None
        decimate_lane.reset()
        super().tearDown()

    def fake_bake(self, job):
        self.bakes.append(job)
        if self.bake_mode == 'fail':
            return {'status': 'failed', 'error': 'fake bake failure'}
        if self.bake_mode.startswith('sleep:'):
            time.sleep(float(self.bake_mode.split(':')[1]))
        for entry in job['slots']:
            shutil.copyfile(entry['src'], entry['dst'])
        return {'status': 'ok', 'slots': {e['slot']: {'facesBefore': 10, 'facesAfter': 5, 'changed': True} for e in job['slots']}}

    def wait(self, timeout=60.0):
        end = time.time() + timeout
        while not decimate_lane.idle():
            if time.time() > end:
                self.fail('the decimate lane did not finish')
            time.sleep(0.05)
        catalog.invalidate()

    def item(self, name=None):
        return super().item(name or self.SET)

    def armour(self, packs=False):
        """The armour set `a`, approved in 3D, its layer builds published. `packs`: its stitch packs too (the reconcile step queues them)."""
        orch, _ = self.approve_and_build(self.SET, ARMOUR)
        self.assertEqual(self.item()['stage'], 'aligned')
        if packs:
            self.packs(orch)
        return orch

    def packs(self, orch):
        orch.reconcile()
        self.drive(orch, self.settled)
        catalog.invalidate()

    def lose_packs(self):
        """As if no stitch pack had been built or queued yet (the app queues them by itself as soon as the normal builds are published)."""
        for ptr in (self.root / f'models/{self.SET}').glob('*/*/*/layers/current_*__stitch.json'):
            ptr.unlink()
        db = sqlite3.connect(str(taskqueue.for_root(self.root).path), timeout=20, isolation_level=None)
        db.execute('DELETE FROM tasks WHERE instr(key, ?) > 0', ('__stitch',))
        db.close()
        catalog.invalidate()

    def stitch_post(self, **body):
        return self.post('/api/v2/stitch', {'id': f'set:{self.SET}', 'race': 'human_male', 'method': 'strip', 'rev': self.item()['rev']} | body)

    def decimate_post(self, **body):
        return self.post('/api/v2/decimate', {'id': f'set:{self.SET}', 'race': 'human_male', 'rev': self.item()['rev']} | HALF | body)

    def pack_tasks(self, state=None):
        return [t for t in taskqueue.for_root(self.root).tasks(limit=1000)
                if t['lane'] == 'layers' and builds.task_variant(t) == builds.PACK and state in (None, t['state'])]

    def layers_dir(self, key=None):
        race, module = (key or self.KEY).split('/')
        return self.root / f'models/{self.SET}/j1/{race}/{module}/layers'

    def build_of(self, url):
        return url.split('/')[-2]

    def file_of(self, url):
        return urllib.parse.unquote(url.split('/')[-1])


class StitchTests(LimbCase):
    def test_names_keys_and_fingerprints_are_separate(self):
        self.armour()
        module = self.layers_dir().parent
        self.assertEqual((builds.PACK, builds.VARIANTS), ('stitch', ('hand', 'stitch')))
        self.assertEqual((builds.variant_arm_align(builds.HAND), builds.variant_arm_align(builds.PACK)), ('hand', None))
        self.assertEqual(builds.pointer_name('0p2', builds.PACK), 'current_0p2__stitch.json')
        plain, pack = builds.fingerprint_module(module, '0p2'), builds.fingerprint_module(module, '0p2', builds.PACK)
        self.assertEqual(pack, builds.pack_fingerprint(plain))                                 # stale exactly when the normal build is
        self.assertEqual(pack, hashlib.sha256(f'{plain}:stitch-pack'.encode()).hexdigest())
        self.assertNotEqual(builds.layer_key('a', self.KEY, '0p2', 'j1', 'ab' * 32), builds.layer_key('a', self.KEY, '0p2', 'j1', 'ab' * 32, variant=builds.PACK))
        self.assertEqual(builds.stale_key('a', self.KEY, builds.PACK), 'a/human_male/right_gauntlet_boot#stitch')
        self.lose_packs()
        self.assertIsNone(builds.pointer_at(module, '0p2', variant=builds.PACK))               # nothing built: the normal pointer is not read for it
        self.assertEqual((builds.task_variant({'args': {'stitch_pack': True}}), builds.task_variant({'args': {'arm_align': 'hand'}}),
                          builds.task_variant({'args': {}})), ('stitch', 'hand', None))
        self.assertEqual(builds.build_tag('0p2__stitch-0123456789ab-r2'), '0p2__stitch')
        self.assertEqual((builds.pack_key('foot.r', 'strip'), builds.pack_key('foot.r', 'garment', under=True)), ('foot.r__strip', 'foot.r__garment_under'))
        self.assertEqual(builds.pack_slot('lower_arm_handfit.l__garment_under', 'right_gauntlet_boot'), ('lower_arm_handfit.l', 'garment', True))
        self.assertEqual([builds.pack_slot(k, 'outfit') for k in ('foot.r__weld', 'torso__strip', 'foot.r', 'lower_arm.r__strip', '../x.r__strip', 7)], [None] * 6)
        self.assertEqual(builds.pack_methods('outfit', ['foot.r__strip', 'lower_leg.l__strip', 'foot.r__garment', 'foot.r__garment_under']),
                         {'strip': ['lower_leg.l', 'foot.r'], 'garment': ['foot.r']})
        self.assertEqual(builds.limb_slots('outfit', ['outfit', 'foot.r', 'lower_leg.l', 'foot.r_under']), ['lower_leg.l', 'foot.r'])
        self.assertEqual(builds.limb_slots('body_armor', ['torso']), [])

    def test_the_pack_is_built_by_itself_after_the_normal_builds_and_the_menu_switches_at_once(self):
        orch = self.armour()
        # (the packs were queued and built behind the normal builds; the test starts again from before that)
        self.assertEqual(sorted(t['state'] for t in self.pack_tasks()), ['done', 'done'])
        self.lose_packs()
        item = self.item()
        state = item['stitch']['human_male']
        self.assertEqual((state['unit'], state['method'], state['available'], state['shown'], state['status'], state['frozen']),
                         (self.KEY, 'strip', ['weld'], False, 'none', None))
        self.assertEqual(state['methods'], ['weld', 'strip', 'socket', 'garment'])
        self.assertNotIn('limbs', item['builds'][self.KEY])                                    # pack not built yet: own pieces stay shown
        normal, own = item['builds'][self.KEY]['build_id'], dict(item['builds'][self.KEY]['slots'])
        # the reconcile step queues one pack per unit with limb pieces (not for the torso), behind every normal layer build
        self.assertTrue(orch._needs_work(catalog.derive_one(self.root, 'a')))
        orch.reconcile()
        tasks = self.pack_tasks()
        self.assertEqual(sorted((t['state'], t['unit'], t['args']['stitch_pack'], t['args']['lod'], t['priority']) for t in tasks),
                         [('queued', 'dwarf_male/right_gauntlet_boot', True, '0p2', builds.PACK_PRIORITY), ('queued', self.KEY, True, '0p2', builds.PACK_PRIORITY)])
        self.assertTrue(all('0p2__stitch' in t['key'] and 'arm_align' not in t['args'] for t in tasks))
        normal_tasks = [t for t in taskqueue.for_root(self.root).tasks(limit=1000) if t['lane'] == 'layers' and not builds.task_variant(t)]
        self.assertTrue(all(t['priority'] < builds.PACK_PRIORITY for t in normal_tasks) and normal_tasks)
        argv = orchestrator.Orchestrator.default_argv(types.SimpleNamespace(root=self.root), tasks[0])
        self.assertIn('--stitch-pack', argv)
        self.assertNotIn('--arm-align', argv)
        orch.reconcile()
        self.assertEqual(len(self.pack_tasks()), 2)                                            # idempotent
        rev = item['rev']
        # refused: a bad method, a race without the unit, a stale rev (nothing written)
        self.assertEqual(self.stitch_post(method='glue')[0], 400)
        self.assertEqual(self.stitch_post(race='elf_male')[0], 400)
        self.assertEqual(self.stitch_post(rev=rev + 5)[0], 409)
        self.assertEqual(self.item()['rev'], rev)
        # dwarf_male explicitly picks weld; human_male stays on default strip (pack queued, Approve waits)
        status, body = self.stitch_post(race='dwarf_male', method='weld')
        self.assertEqual((status, body['stitch'], body['rev']), (200, {'dwarf_male': 'weld'}, rev + 1), body)
        status, body = self.stitch_post()
        self.assertEqual((status, body['stitch']), (200, {'dwarf_male': 'weld'}), body)
        self.assertIn(body['build'], ('waiting', 'running', 'current'))
        self.assertEqual(len(self.pack_tasks()), 2)
        item = self.item()
        state = item['stitch']['human_male']
        self.assertEqual((item['stage'], item['builds'][self.KEY]['slots'], state['method'], state['shown'], state['status']), ('aligned', own, 'strip', False, 'queued'))
        args, arev = self.aligned_args(self.SET)
        status, body = self.act('set:a', 'approve', rev=arev, args=args | {'stitch': {'human_male': 'strip', 'dwarf_male': 'weld'}})
        self.assertEqual((status, body.get('code')), (409, 'changed'), body)
        # built: its own pointer beside the normal one, which is untouched; ONLY the limb slots come from the pack
        self.drive(orch, self.settled)
        self.assertEqual(json.loads((self.layers_dir() / 'current_0p2.json').read_text())['build_id'], normal)
        pack = json.loads((self.layers_dir() / 'current_0p2__stitch.json').read_text())
        pack_id = pack['build_id']
        self.assertTrue(pack_id.startswith('0p2__stitch-') and pack['stitch_pack'] is True, pack_id)
        self.assertEqual(sorted(pack['slots']), sorted(f'{s}__{m}' for s in GAUNTLET_SLOTS for m in builds.STITCH_METHODS))
        self.assertIsNone(builds.pointer_problem(self.layers_dir(), pack, builds.module_expect(self.layers_dir().parent, '0p2', builds.PACK), fresh=True))
        self.assertIsNotNone(builds.pointer_problem(self.layers_dir(), pack, builds.module_expect(self.layers_dir().parent, '0p2')))
        item = self.item()
        rec, state = item['builds'][self.KEY], item['stitch']['human_male']
        self.assertEqual((rec['build_id'], rec['status']), (normal, 'published'))                # the unit's build stays its layer build
        self.assertEqual({s: (self.build_of(rec['slots'][s]), self.file_of(rec['slots'][s])) for s in GAUNTLET_SLOTS},
                         {s: (pack_id, f'{s}__strip.glb') for s in GAUNTLET_SLOTS})
        self.assertEqual(rec['limbs']['stitch'], {'method': 'strip', 'build_id': pack_id})
        self.assertEqual((rec['limbs']['build_id'], sorted(rec['limbs']['slots']), rec['limbs']['decimate']), (pack_id, sorted(GAUNTLET_SLOTS), None))
        self.assertEqual({s: self.build_of(u) for s, u in rec['limbs']['base_slots'].items()}, {s: normal for s in GAUNTLET_SLOTS})
        self.assertEqual((state['shown'], state['status'], state['build_id'], sorted(state['slots']), state['available']),
                         (True, 'published', pack_id, sorted(GAUNTLET_SLOTS), ['weld', 'strip', 'socket', 'garment']))
        self.assertNotIn('limbs', item['builds']['human_male/body_armor'])                     # the torso is not a limb piece
        self.assertNotIn('limbs', item['builds']['dwarf_male/right_gauntlet_boot'])            # dwarf_male explicitly chose weld
        self.assertEqual((item['stitch']['dwarf_male']['method'], item['stitch']['dwarf_male']['status']), ('weld', 'published'))
        self.assertFalse(orch._needs_work(catalog.derive_one(self.root, 'a')))
        # Mix follows: the set's glove / boot rows are the pack's files, with the welded ones as `base_url`
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'a' and r['module'] == 'right_gauntlet_boot'}
        self.assertEqual({self.build_of(r['url']) for r in rows.values()}, {pack_id})
        self.assertEqual({self.build_of(r['base_url']) for r in rows.values()}, {normal})
        self.assertTrue(all('bare_under' not in r for r in rows.values()))
        # the layer builder's own business: the normal build and the pack, whatever is chosen
        info = catalog.derive_one(self.root, 'a')
        self.assertEqual([(v, r['build_id']) for v, r in catalog.build_records(info, self.KEY)], [(None, normal), ('stitch', pack_id)])
        self.assertEqual([v for v, _r in catalog.build_records(info, 'human_male/body_armor')], [None])
        self.assertEqual(catalog.source_record(info, self.KEY)['slots'], own)
        self.assertEqual(self.act('set:a', 'rebuild', rev=item['rev'], args={})[1]['queued'], 0)
        # another method, Current and back: at once, nothing built
        runs = self.runs('human_male/right_gauntlet_boot#stitch', self.layers_dir().parent)
        self.assertEqual(runs, 2)                                                              # (before `lose_packs`, and after it)
        status, body = self.stitch_post(method='socket')
        self.assertEqual((status, body['build'], body['state']['shown']), (200, 'current', True), body)
        self.assertEqual({self.file_of(self.item()['builds'][self.KEY]['slots'][s]) for s in GAUNTLET_SLOTS}, {f'{s}__socket.glb' for s in GAUNTLET_SLOTS})
        status, body = self.stitch_post(method='weld')
        self.assertEqual((status, body['stitch'], body['build'], body['state']['shown']), (200, {'dwarf_male': 'weld', 'human_male': 'weld'}, None, False), body)
        item = self.item()
        self.assertEqual(item['builds'][self.KEY]['slots'], own)
        self.assertNotIn('limbs', item['builds'][self.KEY])
        self.assertEqual(self.stitch_post(method='garment')[1]['state']['shown'], True)
        self.assertTrue(self.settled())
        self.assertEqual((self.runs('human_male/right_gauntlet_boot#stitch', self.layers_dir().parent), len(self.pack_tasks())), (runs, 2))

    def test_refused_where_there_are_no_limb_pieces(self):
        self.sets_ready('n', ARMOUR)                                                           # not approved in 3D yet
        self.assertEqual(self.post('/api/v2/stitch', {'id': 'set:n', 'race': 'human_male', 'method': 'strip', 'rev': 0})[0], 400)
        self.assertEqual(self.post('/api/v2/decimate', {'id': 'set:n', 'race': 'human_male', 'rev': 0} | HALF)[0], 400)
        self.assertEqual(self.item('n')['stitch'], {})
        self.assertEqual(self.post('/api/v2/stitch', {'id': 'set:nope', 'race': 'human_male', 'method': 'strip', 'rev': 0})[0], 404)
        self.assertFalse(catalog.limbs_possible({'module': 'body_armor'}, {'job': 'j1'}))
        self.assertTrue(catalog.limbs_possible({'module': 'outfit'}, {'job': 'j1'}))
        self.assertEqual(self.pack_tasks(), [])

    def test_an_outfit_takes_only_its_shoes_and_a_garment_piece_says_what_goes_under_it(self):
        self.SET, self.KEY = 's', 'human_male/outfit'
        self.control(stitch_no_op=['foot.l__garment'], pack_methods=['strip', 'garment'])
        orch, _ = self.approve_and_build('s')
        self.packs(orch)
        item = self.item()
        normal = item['builds'][self.KEY]['build_id']
        self.assertEqual(item['stitch']['human_male']['available'], ['weld', 'strip', 'garment'])
        # a method the pack has no piece of: saved, nothing shown (the menu says "(none)")
        state = self.stitch_post(method='socket')[1]['state']
        self.assertEqual((state['method'], state['shown'], state['status']), ('socket', False, 'published'))
        self.assertNotIn('limbs', self.item()['builds'][self.KEY])
        self.assertEqual(self.stitch_post(method='garment')[1]['build'], 'current')
        item = self.item()
        rec, state = item['builds'][self.KEY], item['stitch']['human_male']
        pack_id = state['build_id']
        shoes = ['lower_leg.r', 'lower_leg.l', 'foot.r', 'foot.l']
        self.assertEqual(sorted(rec['limbs']['slots']), sorted(shoes))
        self.assertEqual({s: self.build_of(u) for s, u in rec['slots'].items()},
                         {s: (pack_id if s in shoes else normal) for s in rec['slots']})          # the outfit layers stay the normal build's
        self.assertEqual((sorted(state['bare_under']), state['under'], state['no_op']), (sorted(shoes), {}, {'foot.l': 'no skin at the seam (fake)'}))
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's'}
        self.assertEqual(sorted(s for s, r in rows.items() if r.get('bare_under')), sorted(shoes))
        self.assertTrue(all('under_url' not in r for r in rows.values()))                      # no under-limb piece in this pack: the bare limb
        self.assertEqual(self.build_of(rows['foot.r']['base_url']), normal)
        # a pack with the limb under a garment-only piece (`<slot>__garment_under`): served as the piece's `under_url`, as the unit's slot
        # `<slot>_under`, never as a layer of its own; it is frozen with the piece
        folder = self.layers_dir() / pack_id
        data = (folder / 'foot.r__garment.glb').read_bytes()
        (folder / 'foot.r__garment_under.glb').write_bytes(data)
        (folder / 'foot.r__garment_under.json').write_text('{}')
        pack = json.loads((folder / 'build.json').read_text())
        pack['slots']['foot.r__garment_under'] = dict(pack['slots']['foot.r__garment']) | {
            'glb': f'{pack_id}/foot.r__garment_under.glb', 'json': f'{pack_id}/foot.r__garment_under.json'}
        for file in (folder / 'build.json', self.layers_dir() / 'current_0p2__stitch.json'):
            file.write_text(json.dumps(pack))
        catalog.invalidate()
        item = self.item()
        rec, state = item['builds'][self.KEY], item['stitch']['human_male']
        self.assertEqual((state['shown'], state['under']), (True, {'foot.r': 'foot.r_under'}))
        self.assertEqual(self.file_of(rec['slots']['foot.r_under']), 'foot.r__garment_under.glb')
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's'}
        self.assertNotIn('foot.r_under', rows)
        self.assertEqual((self.file_of(rows['foot.r']['under_url']), 'under_url' in rows['foot.l']), ('foot.r__garment_under.glb', False))
        status, body = self.approve_aligned('s')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        human = json.loads((self.root / 'models/s/ready.json').read_text())['races']['human_male']
        self.assertEqual((human['stitch']['method'], human['stitch']['under'], sorted(human['stitch']['bare_under'])), ('garment', {'foot.r': 'foot.r_under'}, sorted(shoes)))
        self.assertTrue(human['units']['outfit']['slots']['foot.r_under']['glb'].endswith(f'{pack_id}/foot.r__garment_under.glb'))
        self.assertEqual(human['units']['outfit']['limbs']['slots'], sorted(shoes + ['foot.r_under']))

    def test_the_pack_is_stale_and_rebuilt_with_the_unit_and_never_built_when_switched_off(self):
        orch = self.armour(packs=True)
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        ptr = self.layers_dir() / 'current_0p2__stitch.json'
        record = json.loads(ptr.read_text())
        # an out-of-date pack pointer (older layer code): reported under its own key, whatever the Stitch methods are; the unit's build is not
        old_id = '0p2__stitch-0ld0ld0ld0ld'
        (self.layers_dir() / record['build_id']).rename(self.layers_dir() / old_id)
        old = json.loads(json.dumps(record | {'fingerprint': '0ld0ld0ld0ld'}).replace(record['build_id'], old_id))
        ptr.write_text(json.dumps(old))
        (self.layers_dir() / old_id / 'build.json').write_text(json.dumps(old))
        catalog.invalidate()
        self.assertEqual(sorted(orchestrator.scan_stale(self.root)['units']), ['a/human_male/right_gauntlet_boot#stitch'])
        item = self.item()
        self.assertEqual((item['builds'][self.KEY]['status'], item['stitch']['human_male']['status']), ('published', 'stale'))
        self.assertEqual(self.stitch_post()[1]['state']['shown'], True)                        # a stale pack's pieces are still shown (like a stale build)
        self.assertEqual(self.approve_aligned(self.SET)[1].get('code'), 'stale')               # ... but not approved
        self.assertEqual(self.post('/api/v2/queue', {'op': 'rebuild_stale'})[1]['queued'], 1)
        self.drive(orch, self.settled)
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        state = self.item()['stitch']['human_male']
        self.assertEqual((state['shown'], state['status'], state['build_id']), (True, 'published', record['build_id']))
        # with the packs switched off nothing of it is read, wanted or queued
        task = self.pack_tasks()[0]
        self.assertTrue(actions.variant_wanted(catalog.derive_one(self.root, 'a')['decisions'], task))
        builds.STITCH_PACKS = False
        catalog.invalidate()
        info = catalog.derive_one(self.root, 'a')
        self.assertFalse(actions.variant_wanted(info['decisions'], task))
        self.assertEqual(([v for v, _r in catalog.build_records(info, self.KEY)], self.item()['stitch']['human_male']['status']), ([None], None))
        self.assertFalse(orch._needs_work(info))


class DecimateTests(LimbCase):
    def test_bake_saves_the_choice_and_bakes_outside_the_layer_queue(self):
        self.armour()
        self.assertEqual(self.stitch_post(method='weld')[0], 200)                              # switch to weld to test baking from the plain build
        item = self.item()
        state = item['decimate']['human_male']
        normal = item['builds'][self.KEY]['build_id']
        self.assertEqual((state['unit'], state['choice'], state['shown'], state['status'], state['frozen'], state['skin_only_default']),
                         (self.KEY, None, False, None, None, False))
        self.assertEqual((state['source_build_id'], sorted(state['source_slots']), state['min_ratio']), (normal, sorted(GAUNTLET_SLOTS), 0.2))
        rev, tasks = item['rev'], len(taskqueue.for_root(self.root).tasks(limit=1000))
        # refused: bad settings, a stale rev (nothing written, nothing baked)
        for bad in ({'ratio': 0.1}, {'ratio': 'half'}, {'distance_mm': -5}, {'distance_mm': 'far'}, {'skin_only': 'yes'}, {'race': 'elf_male'}):
            self.assertEqual(self.decimate_post(**bad)[0], 400, bad)
        self.assertEqual(self.decimate_post(rev=rev + 5)[0], 409)
        self.assertEqual(self.decimate_post(ratio=1)[1]['bake'], None)                         # off when nothing is saved: nothing written
        self.assertEqual((self.item()['rev'], self.bakes), (rev, []))
        # Bake: saved, and the bake starts at once in the decimate lane (no task in the layer queue)
        self.bake_mode = 'sleep:0.5'
        status, body = self.decimate_post(distance_mm=120.4, skin_only=True)
        choice = {'ratio': 0.5, 'distance_mm': 120, 'skin_only': True}
        self.assertEqual((status, body['decimate'], body['rev']), (200, {'human_male': choice}, rev + 1), body)
        self.assertIn(body['bake'], ('queued', 'building'))
        self.assertEqual(len(taskqueue.for_root(self.root).tasks(limit=1000)), tasks)
        self.assertEqual(json.loads((self.root / 'models/a/pipeline_v2.json').read_text())['decimate'], {'human_male': choice})
        # meanwhile: the un-decimated pieces are shown, and Approve waits
        item = self.item()
        state = item['decimate']['human_male']
        self.assertEqual((item['stage'], state['choice'], state['shown']), ('aligned', choice, False))
        self.assertIn(state['status'], ('queued', 'building'))
        self.assertNotIn('limbs', item['builds'][self.KEY])
        args, arev = self.aligned_args(self.SET)
        status, body = self.act('set:a', 'approve', rev=arev, args=args | {'decimate': {'human_male': choice, 'dwarf_male': None}})
        self.assertEqual((status, body.get('code')), (409, 'changed'), body)
        # baked: a build folder of its own beside the source build, which is untouched; ONLY the limb slots come from it
        self.wait()
        self.bake_mode = 'ok'
        item = self.item()
        rec, state = item['builds'][self.KEY], item['decimate']['human_male']
        bake_id = state['build_id']
        self.assertTrue(bake_id.startswith('0p2__d-'), bake_id)
        self.assertEqual((state['shown'], state['status'], state['source_build_id'], rec['build_id']), (True, 'published', normal, normal))
        self.assertEqual({self.build_of(rec['slots'][s]) for s in GAUNTLET_SLOTS}, {bake_id})
        self.assertEqual({self.build_of(u) for u in state['source_slots'].values()}, {normal})   # what the preview decimates: the pieces before
        self.assertEqual(rec['limbs']['decimate'], choice | {'build_id': bake_id, 'source_build_id': normal})
        self.assertEqual((rec['limbs']['stitch'], rec['limbs']['build_id']), (None, bake_id))
        self.assertEqual(state['stats']['lower_arm.r']['facesAfter'], 5)
        job = self.bakes[-1]
        self.assertEqual((job['ratio'], job['distance_mm'], job['skin_only'], sorted(e['slot'] for e in job['slots'])), (0.5, 120, True, sorted(GAUNTLET_SLOTS)))
        self.assertTrue(all(Path(e['bare']).name == f'{e["slot"]}.glb' and Path(e['bare']).is_file() for e in job['slots']))   # the ring: the race's bare slot
        folder = self.layers_dir() / bake_id
        record = json.loads((folder / 'build.json').read_text())
        self.assertEqual((record['build_id'], record['decimate']['source_build_id'], record['decimate']['bare_build_id'], record['decimate']['method']),
                         (bake_id, normal, item['bare_builds']['human_male']['build_id'], None))
        self.assertEqual(json.loads((self.layers_dir() / 'current_0p2__d.json').read_text())['build_id'], bake_id)
        self.assertEqual(json.loads((self.layers_dir() / 'current_0p2.json').read_text())['build_id'], normal)
        self.assertIsNone(builds.pointer_problem(self.layers_dir(), record, builds.build_expect(record), fresh=True))
        self.assertEqual(json.loads((folder / 'lower_arm.r.json').read_text())['decimate']['source_build_id'], normal)
        self.assertEqual(list(self.layers_dir().glob('.attempt-*')), [])
        self.assertIsNone(item['builds']['dwarf_male/right_gauntlet_boot']['limbs']['decimate'])
        # the layer builder's own business still reads the layer build: nothing stale
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        # off: the pieces as built at once; the same settings again: the bake at once, nothing baked; other settings: a bake of their own
        runs = len(self.bakes)
        status, body = self.decimate_post(ratio=1)
        self.assertEqual((status, body['decimate'], body['bake'], body['state']['shown']), (200, {}, None, False), body)
        self.assertNotIn('limbs', self.item()['builds'][self.KEY])
        status, body = self.decimate_post(distance_mm=120, skin_only=True)
        self.assertEqual((status, body['bake'], body['state']['shown'], body['state']['build_id']), (200, 'current', True, bake_id), body)
        self.assertEqual(len(self.bakes), runs)
        self.assertEqual(self.decimate_post(ratio=0.3)[0], 200)
        self.wait()
        other = self.item()['decimate']['human_male']
        self.assertEqual((other['shown'], len(self.bakes)), (True, runs + 1))
        self.assertNotEqual(other['build_id'], bake_id)

    def test_a_failed_bake_is_shown_and_retried_by_baking_again(self):
        orch = self.armour()
        self.bake_mode = 'fail'
        self.assertEqual(self.decimate_post()[0], 200)
        self.wait()
        state = self.item()['decimate']['human_male']
        self.assertEqual((state['shown'], state['status'], state['error']), (False, 'failed', 'fake bake failure'))
        runs = len(self.bakes)
        orch.reconcile()                                                                       # never started again by itself
        self.wait()
        self.assertEqual(len(self.bakes), runs)
        self.bake_mode = 'ok'
        self.assertIn(self.decimate_post()[1]['bake'], ('queued', 'building'))                 # Bake again: retried
        self.wait()
        self.assertTrue(self.item()['decimate']['human_male']['shown'])

    def test_the_bake_follows_the_stitch_method_and_is_made_again_when_its_source_changes(self):
        orch = self.armour(packs=True)
        self.assertEqual(self.stitch_post(method='weld')[0], 200)                              # start on weld, then switch to strip / socket
        self.assertEqual(self.decimate_post()[0], 200)
        self.wait()
        plain_bake = self.item()['decimate']['human_male']['build_id']
        pack_id = self.item()['stitch']['human_male']['build_id']
        # a Stitch method: the saved Decimate choice is baked from that method's pieces by itself (nobody has to click Bake again)
        self.assertIn(self.stitch_post()[1]['bake'], ('queued', 'building'))
        self.wait()
        item = self.item()
        rec, state = item['builds'][self.KEY], item['decimate']['human_male']
        strip_bake = state['build_id']
        self.assertTrue(strip_bake.startswith('0p2__stitch__d-'), strip_bake)
        self.assertEqual((state['shown'], state['source_build_id']), (True, pack_id))
        self.assertEqual(rec['limbs']['stitch'], {'method': 'strip', 'build_id': pack_id})
        self.assertEqual(rec['limbs']['decimate']['source_build_id'], pack_id)
        self.assertEqual({s: (self.build_of(rec['slots'][s]), self.file_of(rec['slots'][s])) for s in GAUNTLET_SLOTS},
                         {s: (strip_bake, f'{s}__strip.glb') for s in GAUNTLET_SLOTS})
        self.assertEqual({(self.build_of(u), self.file_of(u)) for u in state['source_slots'].values()}, {(pack_id, f'{s}__strip.glb') for s in GAUNTLET_SLOTS})
        job = self.bakes[-1]
        self.assertEqual(sorted(e['slot'] for e in job['slots']), sorted(f'{s}__strip' for s in GAUNTLET_SLOTS))   # only that method's pieces
        self.assertEqual({Path(e['bare']).name for e in job['slots']}, {f'{s}.glb' for s in GAUNTLET_SLOTS})      # ... each on its plain bare ring
        record = json.loads((self.layers_dir() / strip_bake / 'build.json').read_text())
        self.assertEqual((record['stitch_pack'], record['decimate']['method'], sorted(record['slots'])), (True, 'strip', sorted(json.loads(
            (self.layers_dir() / pack_id / 'build.json').read_text())['slots'])))
        self.assertIsNone(builds.pointer_problem(self.layers_dir(), record, builds.build_expect(record), fresh=True))
        # another method is another bake; back to the first: at once
        self.assertIn(self.stitch_post(method='socket')[1]['bake'], ('queued', 'building'))
        self.wait()
        self.assertNotEqual(self.item()['decimate']['human_male']['build_id'], strip_bake)
        runs = len(self.bakes)
        self.assertEqual(self.stitch_post()[1]['bake'], 'current')
        self.assertEqual(self.stitch_post(method='weld')[1]['bake'], 'current')
        self.assertEqual((self.item()['decimate']['human_male']['build_id'], len(self.bakes)), (plain_bake, runs))
        # a bake that is gone (its source was rebuilt: another id) is made again by the reconcile step
        shutil.rmtree(self.layers_dir() / plain_bake)
        catalog.invalidate()
        self.assertEqual(self.item()['decimate']['human_male']['status'], 'none')
        orch.reconcile()                                                                       # (a bake published seconds ago is not asked for again yet)
        self.wait()
        self.assertEqual(len(self.bakes), runs)
        memo, decimate_lane.DONE_MEMO = decimate_lane.DONE_MEMO, 0
        self.addCleanup(setattr, decimate_lane, 'DONE_MEMO', memo)
        orch.reconcile()
        self.wait()
        self.assertEqual((self.item()['decimate']['human_male']['shown'], len(self.bakes)), (True, runs + 1))

    def test_approve_freezes_the_stitch_pieces_and_the_bake_into_ready_json(self):
        self.armour(packs=True)
        self.assertEqual(self.stitch_post(race='dwarf_male', method='weld')[0], 200)           # dwarf_male on weld, human_male on default strip
        self.assertEqual(self.stitch_post()[0], 200)
        self.assertEqual(self.decimate_post()[0], 200)
        self.wait()
        item = self.item()
        normal = item['builds'][self.KEY]['build_id']
        pack_id, bake_id = item['stitch']['human_male']['build_id'], item['decimate']['human_male']['build_id']
        args, rev = self.aligned_args(self.SET)
        stitch, decimate = {'human_male': 'strip', 'dwarf_male': 'weld'}, {'human_male': HALF, 'dwarf_male': None}
        limbs = {'human_male': bake_id, 'dwarf_male': None}
        full = args | {'stitch': stitch, 'decimate': decimate, 'limbs': limbs}
        # what is shown must be what is saved, built and baked
        for bad in ({'stitch': {'human_male': 'socket', 'dwarf_male': 'weld'}}, {'stitch': {'human_male': 'strip'}},
                    {'decimate': {'human_male': HALF | {'ratio': 0.4}, 'dwarf_male': None}},      # sliders moved after the bake: "not baked"
                    {'decimate': {'human_male': None, 'dwarf_male': None}}, {'limbs': {'human_male': pack_id, 'dwarf_male': None}}):
            status, body = self.act('set:a', 'approve', rev=rev, args=full | bad)
            self.assertEqual((status, body.get('code')), (409, 'changed'), (bad, body))
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=full | {'stitch': {'human_male': 'glue', 'dwarf_male': 'weld'}})[0], 400)
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=full | {'decimate': {'human_male': {'ratio': 0.5}, 'dwarf_male': None}})[0], 400)
        status, body = self.act('set:a', 'approve', rev=rev, args=full)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        human = ready['races']['human_male']
        unit = human['units']['right_gauntlet_boot']
        self.assertEqual(unit['build_id'], normal)                                             # the unit is still its layer build ...
        self.assertEqual({unit['slots'][s]['build_id'] for s in GAUNTLET_SLOTS}, {bake_id})     # ... with the limb slots of the bake
        for slot in GAUNTLET_SLOTS:
            entry = unit['slots'][slot]
            self.assertTrue(entry['glb'].endswith(f'/{bake_id}/{slot}__strip.glb'), entry)
            self.assertEqual(hashlib.sha256((self.root / entry['glb']).read_bytes()).hexdigest(), entry['sha256'])
        self.assertEqual(unit['limbs'], {'stitch': {'method': 'strip', 'build_id': pack_id}, 'slots': sorted(GAUNTLET_SLOTS),
                                         'decimate': HALF | {'build_id': bake_id, 'source_build_id': pack_id}})
        self.assertEqual((human['stitch']['method'], human['stitch']['build_id'], human['stitch']['unit']), ('strip', pack_id, 'right_gauntlet_boot'))
        self.assertEqual({k: human['decimate'][k] for k in ('ratio', 'distance_mm', 'skin_only', 'build_id', 'source_build_id')},
                         HALF | {'build_id': bake_id, 'source_build_id': pack_id})
        torso = item['builds']['human_male/body_armor']['build_id']
        self.assertTrue(all('/' + torso + '/' in '/' + e['glb'] and 'build_id' not in e for e in human['units']['body_armor']['slots'].values()))
        dwarf = ready['races']['dwarf_male']
        self.assertTrue('stitch' not in dwarf and 'decimate' not in dwarf and 'limbs' not in dwarf['units']['right_gauntlet_boot'])
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['stitch'], {'human_male': {'method': 'strip', 'build_id': pack_id}})
        self.assertEqual(data['aligned_approval']['decimate'], {'human_male': HALF | {'build_id': bake_id}})
        self.assertIsNone(decisions.validate(data))
        item = self.item()
        self.assertEqual((item['stitch']['human_male']['frozen'], item['decimate']['human_male']['frozen']),
                         ({'method': 'strip', 'build_id': pack_id}, HALF | {'build_id': bake_id}))
        # Completed keeps certifying the frozen builds; a later change is flagged until it is approved again
        self.assertEqual(self.stitch_post(method='weld')[0], 200)
        self.wait()
        item = self.item()
        self.assertEqual(item['stage'], 'completed')
        badges = [b['text'] for b in self.get('/api/v2/state')[1]['tabs']['completed'][0]['badges']]
        self.assertIn('stitch changed since approval', badges)
        self.assertNotIn('decimate changed since approval', badges)
        self.assertEqual(self.decimate_post(ratio=1)[0], 200)
        self.assertIn('decimate changed since approval', [b['text'] for b in self.get('/api/v2/state')[1]['tabs']['completed'][0]['badges']])
        status, body = self.approve_aligned(self.SET)                                          # (no args.stitch / decimate: the saved values)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        human = ready['races']['human_male']
        self.assertTrue('stitch' not in human and 'decimate' not in human and 'limbs' not in human['units']['right_gauntlet_boot'])
        self.assertEqual({e['glb'].split('/')[-2] for e in human['units']['right_gauntlet_boot']['slots'].values()}, {normal})
        self.assertNotIn('stitch', json.loads((self.root / 'models/a/pipeline_v2.json').read_text())['aligned_approval'])
        # a frozen bake that is gone sends the set back to Aligned
        self.assertEqual(self.decimate_post()[0], 200)
        self.wait()
        self.assertEqual(self.approve_aligned(self.SET)[1].get('stage'), 'completed')
        shutil.rmtree(self.layers_dir() / self.item()['decimate']['human_male']['build_id'])
        catalog.invalidate()
        self.assertEqual(self.item()['stage'], 'aligned')

    def test_a_set_without_a_choice_is_what_it_was(self):
        self.armour(packs=True)
        # Default for an unapproved set with limb pieces is now Transition strip ('strip'); explicit 'weld' restores the plain welded pieces
        item = self.item()
        self.assertEqual((item['stitch']['human_male']['method'], item['stitch']['human_male']['shown']), ('strip', True))
        self.assertEqual((item['stitch']['dwarf_male']['method'], item['stitch']['dwarf_male']['shown']), ('strip', True))
        for r in ('human_male', 'dwarf_male'):
            self.assertEqual(self.stitch_post(race=r, method='weld')[0], 200)
        item = self.item()
        self.assertTrue(all('limbs' not in rec for rec in item['builds'].values()))
        info = catalog.derive_one(self.root, 'a')
        self.assertEqual((info['stitch_changed'], info['decimate_changed']), (False, False))
        self.assertTrue(all(part['base'] is info['builds'][key] and not part['decimate'] for key, part in info['limb_parts'].items()))
        rows = [r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'a']
        self.assertTrue(all(not ({'base_url', 'bare_under', 'under_url'} & set(r)) and '__' not in r['url'].split('/')[-1] for r in rows))
        status, body = self.approve_aligned(self.SET)                                          # approve with weld; stays weld & unchanged in Completed
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        for race in ready['races'].values():
            self.assertTrue('stitch' not in race and 'decimate' not in race)
            self.assertTrue(all('limbs' not in unit and all('build_id' not in e for e in unit['slots'].values()) for unit in race['units'].values()))
        approval = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())['aligned_approval']
        self.assertTrue('stitch' not in approval and 'decimate' not in approval)
        # Even an older Completed set with empty `stitch: {}` stays weld without flagging stitch_changed
        dec_path = self.root / 'models/a/pipeline_v2.json'
        dec_raw = json.loads(dec_path.read_text())
        dec_raw['stitch'] = {}
        dec_path.write_text(json.dumps(dec_raw))
        catalog.invalidate()
        self.assertEqual((catalog.derive_one(self.root, 'a')['stitch_changed'], self.item()['stitch']['human_male']['method']), (False, 'weld'))
        self.assertEqual(self.bakes, [])
        # a missing pack never holds a set back that uses none of its pieces
        (self.layers_dir() / 'current_0p2__stitch.json').unlink()
        catalog.invalidate()
        self.assertEqual(self.item()['stage'], 'completed')


class RealBakeTests(unittest.TestCase):
    def test_the_real_bake_runs_in_node(self):
        node = shutil.which('node')
        piece = next(iter(sorted(builds.REPO.glob('models/*/*/human_male/right_gauntlet_boot/layers/0p*-*/lower_leg.r.glb'))), None)
        bare = next(iter(sorted(builds.REPO.glob('tools/preview/cache/layers/human_male/bare-*/lower_leg.r.glb'))), None)
        if not node or not piece or not bare:
            self.skipTest('node or a real layer GLB is not on this machine')
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            dst, job_file = Path(temp) / 'lower_leg.r.glb', Path(temp) / 'job.json'
            job_file.write_text(json.dumps(HALF | {'slots': [{'slot': 'lower_leg.r', 'src': str(piece), 'dst': str(dst), 'bare': str(bare)}]}))
            done = subprocess.run([node, str(builds.DECIMATE_BAKE_MJS), str(job_file)], capture_output=True, text=True, timeout=300)
            result = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertEqual((done.returncode, result['status']), (0, 'ok'), done.stderr)
            stats = result['slots']['lower_leg.r']
            self.assertLess(stats['facesAfter'], stats['facesBefore'])
            problems, info = builds.lb().check_glb(dst, need_morph=True)
            self.assertEqual((problems, info['faces']), ([], stats['facesAfter']))
            # ratio 1: the file byte for byte
            job_file.write_text(json.dumps(HALF | {'ratio': 1, 'slots': [{'slot': 'lower_leg.r', 'src': str(piece), 'dst': str(dst), 'bare': str(bare)}]}))
            subprocess.run([node, str(builds.DECIMATE_BAKE_MJS), str(job_file)], capture_output=True, text=True, timeout=300, check=True)
            self.assertEqual(dst.read_bytes(), piece.read_bytes())


if __name__ == '__main__':
    unittest.main()
