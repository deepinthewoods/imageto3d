"""Back to 3D and approve again (user 2026-12-04): only the units whose inputs changed since their published layer build are built again
(label edits repainted, another LOD, another Mirror choice, code / inputs); an unchanged unit keeps its build and the set's Aligned choices
stay. A repaint is a change the edited shadow's fingerprint cannot see (the shadow is only rewritten by the post-select step of a layer task),
so the post-select record's edits digest is compared with the edits file of now (builds.edits_problem), everywhere current / stale is decided.
Temp roots only.

    python -m unittest test_back_to_3d      (from tools/preview/v2)
"""
import hashlib
import json
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import builds  # noqa: E402
import catalog  # noqa: E402
import orchestrator  # noqa: E402
import taskqueue  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402
from test_v2 import RACES  # noqa: E402

LOD = '0p2'


class BackTo3dCase(Phase3Case):
    def mod(self, race, name='s'):
        return self.root / 'models' / name / 'j1' / race / 'outfit'

    def paint(self, race, faces):
        """Save label edits of a unit at LOD (what POST /api/v2/label_edits writes: non-empty `faces` = active)."""
        path = builds.edits_file(self.mod(race), LOD)
        path.parent.mkdir(parents=True, exist_ok=True)
        time.sleep(0.02)                                                                     # (a new mtime for the stamp caches)
        path.write_text(json.dumps({'schema': 1, 'lod': LOD, 'faces': faces, 'marks': [], 'updated_at': time.time()}))
        catalog.invalidate()

    def post_select_ran(self, race, status='done'):
        """The post-select record a layer task leaves (tools/tripo_pipeline/post_select.py): keyed with the edits file's sha256."""
        mod = self.mod(race)
        edits = builds.edits_file(mod, LOD)
        sha = hashlib.sha256(edits.read_bytes()).hexdigest() if builds.edits_active(mod, LOD) else None
        record = {'version': 'post-select-test', 'lod': LOD, 'status': status,
                  'key': {'version': 'post-select-test', 'source_sha256': self.sha('s', 'j1', race), 'edits_sha256': sha},
                  'edits': {'sha256': sha, 'faces': 1, 'roles': {}} if sha else None, 'warnings': []}
        path = mod / 'post_select' / f'lod_{LOD}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        time.sleep(0.02)
        path.write_text(json.dumps(record))
        catalog.invalidate()

    def publish_unit(self, race):
        """A current build of the unit as the layer task leaves it: from the edited shadow while edits are active (pointer `module` = the
        shadow, fingerprint of the shadow) with its post-select record, else from the module folder."""
        mod = self.mod(race)
        if builds.edits_active(mod, LOD):
            self.post_select_ran(race)
        record = self.publish('s', 'j1', race, 'outfit', lod=LOD, fingerprint=builds.fingerprint_module(mod, LOD))
        record['module'] = builds.module_expect(mod, LOD)['module']
        out = mod / 'layers'
        (out / record['build_id'] / 'build.json').write_text(json.dumps(record))
        (out / f'current_{LOD}.json').write_text(json.dumps(record))
        catalog.invalidate()
        return record

    def open_layers(self):
        return sorted(t['unit'] for t in taskqueue.for_root(self.root).tasks(lane='layers') if t['state'] in taskqueue.OPEN)

    def open_bare(self):
        return sorted(t['unit'] for t in taskqueue.for_root(self.root).tasks(lane='bare') if t['state'] in taskqueue.OPEN)

    def aligned_set(self, painted=('human_male',)):
        """Set s (outfit, both races) approved in 3D with `painted` races carrying label edits, every unit built and published, bare layers
        built, the approval's tasks done: the set is in Aligned with nothing stale."""
        self.sets_ready()
        for race in painted:
            self.paint(race, {'3': 'primary'})
        status, body = self.approve('s', 0)
        self.assertEqual(status, 200, body)
        for race in RACES:
            self.publish_unit(race)
        self.build_bare(*RACES)
        queue = taskqueue.for_root(self.root)
        for task in queue.open_tasks():                                                    # (the approval's tasks: done, as after a real build)
            self.settle(task['id'])
        item = self.item()
        self.assertEqual(item['stage'], 'aligned', item['builds'])
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {f'{r}/outfit': 'published' for r in RACES})
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        return item

    def back_to_3d(self):
        status, body = self.act('set:s', 'unapprove', rev=self.item()['rev'], args={'to': '3d'})
        self.assertEqual((status, body.get('stage')), (200, '3d'), body)


class ReapproveTests(BackTo3dCase):
    def test_back_to_3d_skips_the_derivation_before_the_lock_but_keeps_its_checks(self):
        """User 2026-12-10: Back to 3D (explicit target) derives the set once (the answer's stage), not before the lock as well; every check
        (rev 409, nothing to clear 400, unknown set 404, trashed 409) is the same."""
        self.aligned_set()
        rev = self.item()['rev']
        self.assertEqual(self.act('set:s', 'unapprove', rev=rev - 1, args={'to': '3d'})[0], 409)       # a stale rev under the lock
        with mock.patch.object(catalog, 'derive_one', wraps=catalog.derive_one) as derive:
            status, body = self.act('set:s', 'unapprove', rev=rev, args={'to': '3d'})
        self.assertEqual((status, body.get('stage'), body['rev']), (200, '3d', rev + 1), body)
        self.assertEqual(derive.call_count, 1)                                                          # (it was two)
        self.assertEqual(self.act('set:s', 'unapprove', rev=rev + 1, args={'to': '3d'})[0], 400)       # nothing left to clear
        self.assertEqual(self.act('set:nope', 'unapprove', rev=0, args={'to': '3d'})[0], 404)
        self.assertEqual(self.act('set:s', 'unapprove', rev=None, args={'to': '3d'})[0], 400)

class ReapproveTests(BackTo3dCase):
    def test_no_change_queues_nothing_and_keeps_builds_and_choices(self):
        before = self.aligned_set()
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'dwarf_male', 'group': 'outfit', 'value': 37, 'rev': before['rev']})[0], 200)
        before = self.item()
        self.back_to_3d()
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['queued'], body['building'], body['kept'], body['stage']), (200, 0, [], 2, 'aligned'), body)
        self.assertEqual((self.open_layers(), self.open_bare()), ([], []))
        after = self.item()
        self.assertEqual({k: (v['status'], v['build_id']) for k, v in after['builds'].items()},
                         {k: ('published', v['build_id']) for k, v in before['builds'].items()})
        self.assertEqual({r: v['build_id'] for r, v in after['bare_builds'].items()}, {r: v['build_id'] for r, v in before['bare_builds'].items()})
        self.assertEqual(after['decisions']['amount'], before['decisions']['amount'])        # the Aligned choices stay
        self.assertEqual(after['decisions']['amount']['dwarf_male']['outfit'], 37)
        status, body = self.approve_aligned()                                               # and the set can be approved in Aligned at once
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)

    def test_a_repaint_rebuilds_exactly_that_unit(self):
        self.aligned_set(painted=('human_male', 'dwarf_male'))
        self.back_to_3d()
        self.paint('human_male', {'3': 'primary', '4': 'secondary'})                        # the user repaints one race in the 3D modal
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['queued'], body['building'], body['kept']), (200, 1, ['human_male/outfit'], 1), body)
        self.assertEqual((self.open_layers(), self.open_bare()), (['human_male/outfit'], []))
        item = self.item()
        rec = item['builds']['human_male/outfit']
        self.assertEqual(rec['status'], 'stale')                                            # the old build: shown, never approved
        self.assertIn('repainted', rec['stale_reason'])
        self.assertEqual(rec['task']['state'], 'queued')
        self.assertEqual((item['builds']['dwarf_male/outfit']['status'], item['builds']['dwarf_male/outfit']['stale_reason']), ('published', None))
        status, body = self.approve_aligned()
        self.assertEqual((status, body['code']), (409, 'stale'), body)
        self.assertIn('human_male/outfit', ' '.join(body['changes']))
        # the layer task runs: post-select applies the new edits (record keyed with them), the build is published -> current, nothing more
        for task in taskqueue.for_root(self.root).open_tasks():
            self.settle(task['id'])
        self.post_select_ran('human_male')
        self.assertIsNone(builds.edits_problem(self.mod('human_male'), LOD))
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'published')
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        self.assertEqual(actions.ensure_set_tasks(self.root, catalog.derive_one(self.root, 's'), rebuild_changed=True), {})

    def test_a_knife_cut_rebuilds_exactly_that_unit(self):
        """Knife cuts (user 2026-12-04) are saved in the unit's edits file: a cut added to the SAME paint changes the file, so the build
        of exactly that unit is stale and is rebuilt; the other painted unit keeps its build."""
        self.aligned_set(painted=('human_male', 'dwarf_male'))
        self.back_to_3d()
        cut = {'a': {'face': 0, 'bary': [0.2, 0.3, 0.5]}, 'b': {'face': 1, 'bary': [0.2, 0.3, 0.5]}, 'normal': [0, 1, 0]}
        path = builds.edits_file(self.mod('human_male'), LOD)
        time.sleep(0.02)
        path.write_text(json.dumps({'schema': 2, 'lod': LOD, 'faces': {'3': 'primary'}, 'marks': [], 'updated_at': time.time(),
                                    'cuts': {'version': 1, 'ops': [cut], 'faces': 9, 'mesh_sha256': 'x'}}))      # the same paint, one cut more
        catalog.invalidate()
        self.assertIn('repainted', builds.edits_problem(self.mod('human_male'), LOD))
        self.assertIsNone(builds.edits_problem(self.mod('dwarf_male'), LOD))
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['queued'], body['building'], body['kept']), (200, 1, ['human_male/outfit'], 1), body)
        self.assertEqual(self.open_layers(), ['human_male/outfit'])
        self.assertEqual(self.item()['units'][0]['label_edits'][LOD].get('cuts') if self.item()['units'][0]['race'] == 'human_male' else 1, 1)
        for task in taskqueue.for_root(self.root).open_tasks():
            self.settle(task['id'])
        self.post_select_ran('human_male')
        self.assertIsNone(builds.edits_problem(self.mod('human_male'), LOD))
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})

    def test_first_paint_of_an_unpainted_unit_rebuilds_it(self):
        """Edits added after the build switch the build source to the shadow: that build is 'not built yet' (never 'damaged') and is queued."""
        self.aligned_set(painted=())
        self.back_to_3d()
        self.paint('dwarf_male', {'1': 'accent'})
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['building']), (200, ['dwarf_male/outfit']), body)
        self.assertEqual(self.open_layers(), ['dwarf_male/outfit'])
        self.assertEqual(self.item()['builds']['dwarf_male/outfit']['status'], 'queued')
        for task in taskqueue.for_root(self.root).open_tasks():                            # (cancelled by hand: shown as not built, not damaged)
            taskqueue.for_root(self.root).cancel(task['id'], 'test')
        catalog.invalidate()
        self.assertEqual(self.item()['builds']['dwarf_male/outfit']['status'], 'none')

    def test_a_lod_change_rebuilds_that_unit(self):
        self.aligned_set()
        self.back_to_3d()
        status, body = self.lod(rev=self.item()['rev'], race='dwarf_male', module='outfit', lod='0p4')
        self.assertEqual(status, 200, body)
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['building']), (200, ['dwarf_male/outfit']), body)
        self.assertEqual((self.open_layers(), self.open_bare()), (['dwarf_male/outfit'], []))
        item = self.item()
        self.assertEqual((item['stage'], item['builds']['human_male/outfit']['status']), ('3d', 'published'))

    def test_a_code_change_rebuilds_the_changed_units(self):
        """Inputs that changed since the build (here: a unit's manifest) count as a change, as the fingerprint always did."""
        self.aligned_set()
        self.back_to_3d()
        manifest = self.mod('dwarf_male') / 'reduced' / 'manifest.json'
        time.sleep(0.02)
        manifest.write_text(manifest.read_text() + ' ')
        status, body = self.approve('s', self.item()['rev'])
        self.assertEqual((status, body['building']), (200, ['dwarf_male/outfit']), body)
        self.assertEqual(self.open_layers(), ['dwarf_male/outfit'])


class StaleTests(BackTo3dCase):
    def test_stale_scan_and_rebuild_stale_see_a_repaint(self):
        self.aligned_set()
        # edits changed behind the approval (by hand: the app refuses paint on an approved set): the build does not carry them
        self.paint('human_male', {'3': 'accent'})
        scan = orchestrator.scan_stale(self.root)['units']
        self.assertEqual(list(scan), ['s/human_male/outfit'])
        self.assertEqual(scan['s/human_male/outfit']['kind'], 'edits')
        item = self.item()
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {'human_male/outfit': 'stale', 'dwarf_male/outfit': 'published'})
        self.assertEqual(item['stage'], 'aligned')
        self.assertEqual(catalog.stale_summary(catalog.derive_all(self.root))['units'], 1)
        self.assertEqual(actions.ensure_set_tasks(self.root, catalog.derive_one(self.root, 's')), {})     # reconcile leaves stale builds alone
        status, body = self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        self.assertEqual((status, body['queued'], body['sets']), (200, 1, ['s']), body)
        self.assertEqual(self.open_layers(), ['human_male/outfit'])
        # applied (post-select record of the new edits): current again, also when the stale.json mark of that build id is still there
        self.post_select_ran('human_male')
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'published')

    def test_rebuild_of_a_race_rebuilds_a_repainted_unit_only(self):
        self.aligned_set(painted=('human_male', 'dwarf_male'))
        self.paint('dwarf_male', {'2': 'secondary'})
        status, body = self.act('set:s', 'rebuild', rev=self.item()['rev'], args={})
        self.assertEqual(status, 200, body)
        self.assertEqual((self.open_layers(), self.open_bare()), (['dwarf_male/outfit'], []))       # the current bare layers are not rebuilt
        self.assertEqual((body['actions']['human_male/outfit'], body['actions']['dwarf_male/outfit']), ('current', 'queued'))
        self.assertEqual({body['actions'][f'bare:{r}'] for r in RACES}, {'current'})

    def test_a_failed_post_select_is_not_current(self):
        self.aligned_set()
        self.post_select_ran('human_male', status='failed')
        self.assertIn('failed', builds.edits_problem(self.mod('human_male'), LOD))
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'stale')
        self.assertIsNone(builds.edits_problem(self.mod('dwarf_male'), LOD))                 # no edits: nothing to carry


class RebuildStatusTests(BackTo3dCase):
    """The Aligned card tag and the modal's queue state of stale layer builds (user 2026-12-04): `item.builds[k].queue` / `item.bare_builds[r].queue`
    {state, position, of, after_bare} from ONE queue query per derivation (catalog.layer_queue) and `item.rebuild` {total, current, waiting,
    running, position}; the card says `rebuilding: ...` / `rebuild queued: ...` and no longer counts those builds in `stale n`."""

    def stale_both(self, built=False):
        if not built:
            self.aligned_set(painted=('human_male', 'dwarf_male'))
        for race in RACES:
            self.paint(race, {'3': 'accent'})                                      # the builds do not carry these edits: both stale

    def texts(self, item=None):
        return [b['text'] for b in (item or self.item())['card']['badges']]

    def queue_of(self, item=None):
        return {k: v.get('queue') for k, v in (item or self.item())['builds'].items()}

    def test_nothing_queued_has_no_fields_and_no_tag(self):
        item = self.aligned_set(painted=('human_male', 'dwarf_male'))
        self.assertIsNone(item['rebuild'])
        self.assertEqual(self.queue_of(item), {f'{r}/outfit': None for r in RACES})
        self.assertFalse([t for t in self.texts(item) if 'rebuild' in t])
        self.stale_both(built=True)                                                 # stale, but nobody queued a rebuild
        item = self.item()
        self.assertEqual(({v['status'] for v in item['builds'].values()}, item['rebuild']), ({'stale'}, None))
        self.assertIn('stale 2', self.texts(item))
        self.assertFalse([t for t in self.texts(item) if 'rebuild' in t])

    def test_queued_rebuilds_get_their_position_in_the_layer_queue(self):
        self.stale_both()
        queue = taskqueue.for_root(self.root)
        queue.enqueue('layers', 'layers:other:x/outfit:0p2:j:abc', 'other', 'x/outfit', {'race': 'x'})          # earlier in the queue: another set's task
        status, body = self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        self.assertEqual((status, body['queued']), (200, 2), body)
        queue.enqueue('layers', 'layers:other:y/outfit:0p2:j:abc', 'other', 'y/outfit', {'race': 'y'})          # ... and one later: no effect on ours
        catalog.invalidate()
        item = self.item()
        got = self.queue_of(item)
        self.assertEqual({q['state'] for q in got.values()}, {'queued'})
        self.assertEqual(sorted(q['position'] for q in got.values()), [2, 3])                                   # the other set's task is first
        self.assertEqual({q['of'] for q in got.values()}, {4})
        self.assertFalse(any(q['after_bare'] for q in got.values()))
        # the tag: both unit builds are stale and waiting (the current bare layers are not counted); they are not in `stale n` any more
        self.assertEqual(item['rebuild'], {'total': 2, 'current': 0, 'waiting': 2, 'running': 0, 'position': 2})
        texts = self.texts(item)
        self.assertIn('rebuild queued: 0 of 2 current, first at #2', texts)
        self.assertFalse([t for t in texts if t.startswith('stale')])
        self.assertEqual(item['card']['badges'], self.item()['card']['badges'])

    def test_a_running_rebuild_is_running_and_leaves_the_queue_count(self):
        self.stale_both()
        self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        queue = taskqueue.for_root(self.root)
        first = queue.open_tasks()[0]
        self.assertTrue(queue.claim(first['id'], 'tok', None))
        self.assertTrue(queue.mark_running(first['id'], 'tok', None, None))
        catalog.invalidate()
        item = self.item()
        by_state = {k: q for k, q in self.queue_of(item).items()}
        running = [q for q in by_state.values() if q['state'] == 'running']
        queued = [q for q in by_state.values() if q['state'] == 'queued']
        self.assertEqual((len(running), len(queued)), (1, 1))
        self.assertEqual((running[0]['position'], queued[0]['position'], queued[0]['of']), (None, 1, 1))     # the running one is no longer in line
        self.assertEqual(item['rebuild'], {'total': 2, 'current': 0, 'waiting': 1, 'running': 1, 'position': 1})
        self.assertIn('rebuilding: 0 of 2 current, 1 running, 1 queued', self.texts(item))

    def test_mixed_one_stale_queued_one_current_and_a_stale_bare_layer(self):
        self.aligned_set(painted=('human_male', 'dwarf_male'))
        self.paint('human_male', {'3': 'accent'})                                                              # only human_male's build is stale
        self.assertEqual(self.post('/api/v2/queue', {'op': 'rebuild_stale'})[1]['queued'], 1)
        item = self.item()
        self.assertEqual(self.queue_of(item)['dwarf_male/outfit'], None)
        self.assertEqual(self.queue_of(item)['human_male/outfit'], {'state': 'queued', 'position': 1, 'of': 1, 'after_bare': False})
        self.assertEqual(item['rebuild'], {'total': 2, 'current': 1, 'waiting': 1, 'running': 0, 'position': 1})
        # a stale bare layer of a race whose layers task is queued: that task waits for it (after_bare), the bare build has its own place
        queue = taskqueue.for_root(self.root)
        queue.enqueue('bare', 'bare:human_male:body:rebuild', None, 'human_male', {'race': 'human_male'})
        catalog.invalidate()
        item = self.item()
        self.assertEqual(item['bare_builds']['human_male']['queue'], {'state': 'queued', 'position': 2, 'of': 2, 'after_bare': False})
        self.assertEqual(self.queue_of(item)['human_male/outfit'], {'state': 'queued', 'position': 1, 'of': 2, 'after_bare': True})

    def test_one_queue_query_per_derivation(self):
        """The queue is read once for all sets / units of a derivation (cached like the catalog), not once per unit."""
        self.stale_both()
        self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        calls = []
        real, ttl = taskqueue.TaskQueue.open_tasks, catalog.STATE_TTL
        taskqueue.TaskQueue.open_tasks = lambda queue: (calls.append(1), real(queue))[1]
        catalog.STATE_TTL = 30                                                       # (the fixture runs without the cache)
        catalog.invalidate()
        try:
            catalog.derive_all(self.root)
            self.assertEqual(len(calls), 1)                                          # 2 units + 2 bare builds of one set, one read
            catalog.derive_all(self.root)
            catalog.layer_queue(self.root)
            self.assertEqual(len(calls), 1)                                          # inside the TTL window nothing is read again
            catalog.invalidate()                                                     # a task change drops it
            catalog.layer_queue(self.root)
            self.assertEqual(len(calls), 2)
        finally:
            taskqueue.TaskQueue.open_tasks, catalog.STATE_TTL = real, ttl
            catalog.invalidate()


if __name__ == '__main__':
    unittest.main()
