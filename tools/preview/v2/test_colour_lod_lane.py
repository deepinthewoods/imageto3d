"""Tests of the opt-in colour-guided LODs (user request 2026-11-29): the app's `colour_lod` task lane (colour_lod_lane.py: the 3D dialog's
Colour LODs button, POST /api/v2/queue {op: "colour_lod"}, the orchestrator's one-at-a-time lane, item.units[].colour_lod) and the colour
levels `0p4c` / `0p2c` / `0p1c` everywhere a LOD is accepted (pick, approval, validation, paint edits, publication). The generator
tools/tripo_pipeline/colour_lod.py is replaced by a FAKE script (no Blender, no real conversion).

Run: python -m unittest tools/preview/v2/test_colour_lod_lane.py   (temp roots only)
"""
import json
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import catalog  # noqa: E402
import colour_lod_lane as lane  # noqa: E402
import decisions  # noqa: E402
import lod_levels  # noqa: E402
import orchestrator  # noqa: E402
import paint_labels  # noqa: E402
import taskqueue  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402

FAKE_GEN = '''import json, pathlib, sys, time
args = sys.argv[1:]
module = pathlib.Path(args[0])
ctl = pathlib.Path(args[args.index('--ctl') + 1])
cfg = json.loads(ctl.read_text()) if ctl.exists() else {}
key = module.parent.name + '/' + module.name
mode = cfg.get(key, cfg.get('default', 'ok'))
runs = module.parent.parent.parent.parent / 'fake_runs.json'
seen = json.loads(runs.read_text()) if runs.exists() else []
seen.append(args)
runs.write_text(json.dumps(seen))
print('[fake] making colour levels', flush=True)
if mode.startswith('sleep:'):
    time.sleep(float(mode.split(':')[1]))
if mode == 'fail' and len(seen) == 1:
    print(json.dumps({'status': 'failed', 'error': 'no colour borders found'}), flush=True)
    sys.exit(1)
red = module / 'reduced'
record = {'levels': {}}
for lv in ('0p4c', '0p2c', '0p1c'):
    (red / f'lod_error_{lv}.glb').write_bytes(b'glb-colour')
    record['levels'][lv] = {'triangles': 500 + len(lv)}
(red / 'colour_lods.json').write_text(json.dumps(record))
print(json.dumps({'status': 'ok', 'levels': list(record['levels'])}), flush=True)
'''


class ColourCase(Phase3Case):
    def setUp(self):
        super().setUp()
        base = Path(self.temp.name)
        self.fake_gen = base / 'fake_gen.py'
        self.fake_gen.write_text(FAKE_GEN)
        self.gen_ctl = base / 'gen_ctl.json'
        self.queue = taskqueue.for_root(self.root)

    def colour_argv(self, task):
        if task['lane'] != lane.LANE:
            return self.fake_argv(task)
        argv = lane.task_argv(self.root, task)
        self.assertEqual(argv[1:4], ['-X', 'utf8', str(lane.COLOUR_LOD_PY)])
        self.assertEqual(argv[5], '--force')
        return [argv[0], str(self.fake_gen), argv[4], *argv[5:], '--ctl', str(self.gen_ctl)]

    def lane_orch(self):
        orch = orchestrator.Orchestrator(self.root, argv_for=self.colour_argv, idle=lambda: self.idle_value, scan_stale=False)
        orch.logs.mkdir(parents=True, exist_ok=True)
        self.started.append(orch)
        return orch

    def queue_colour(self, name='s', units=None, levels=None):
        body = {'op': 'colour_lod', 'set': name}
        if units is not None:
            body['units'] = [{'race': r, 'module': m} for r, m in units]
        if levels is not None:
            body['levels'] = list(levels)
        return self.post('/api/v2/queue', body)

    def unit_of(self, race='human_male', module='outfit', name='s'):
        return next(u for u in self.item(name)['units'] if u['race'] == race and u['module'] == module)

    def lane_tasks(self, **kw):
        return self.queue.tasks(lane=lane.LANE, **kw)

    def runs(self):
        path = self.root / 'models' / 'fake_runs.json'
        return json.loads(path.read_text()) if path.exists() else []

    def add_colour_files(self, race='human_male', module='outfit', set_name='s', job='j1', levels=lod_levels.COLOUR):
        red = self.root / 'models' / set_name / job / race / module / 'reduced'
        record = {'levels': {}}
        for i, lv in enumerate(levels):
            (red / f'lod_error_{lv}.glb').write_bytes(b'glb-colour')
            record['levels'][lv] = {'triangles': 700 + i}
        (red / 'colour_lods.json').write_text(json.dumps(record))


class ColourLevelTests(ColourCase):
    """The colour levels as ordinary LODs: discovery, pick, approval, validation, paint edits."""

    def test_units_without_colour_files_are_unchanged(self):
        self.full_set('s', 'j1', modules=('outfit',))
        unit = self.unit_of()
        self.assertEqual(unit['status'], 'reduced')
        self.assertEqual(list(unit['lods']), ['0p4', '0p2', '0p1'])
        self.assertEqual(unit['lods']['0p2']['faces'], 1001)
        self.assertEqual(unit['colour_lod']['state'], 'none')
        self.assertEqual(unit['colour_lod']['levels'], [])
        self.assertEqual(catalog.LODS, ('0p4', '0p2', '0p1'))              # the "complete" test of a module stays the standard levels
        self.assertEqual(self.item()['colour_lod']['can_queue'], True)

    def test_colour_levels_are_listed_only_where_their_glb_exists(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.add_colour_files(levels=('0p2c',))
        lods = self.unit_of()['lods']
        self.assertEqual(list(lods), ['0p4', '0p2', '0p1', '0p2c'])
        self.assertEqual(lods['0p2c']['faces'], 700)
        self.assertTrue(lods['0p2c']['url'].endswith('/reduced/lod_error_0p2c.glb'))
        self.assertEqual(self.unit_of()['colour_lod'], {'state': 'done', 'levels': ['0p2c'], 'task': None, 'key': None, 'step': None,
                                                         'started': None, 'finished': None, 'error': None})
        other = self.unit_of('dwarf_male')
        self.assertEqual(list(other['lods']), ['0p4', '0p2', '0p1'])
        self.assertEqual(other['status'], 'reduced')

    def test_pick_a_colour_level_and_approve_it(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.add_colour_files()
        status, body = self.lod('s', 0, race='human_male', module='outfit', lod='0p2c')
        self.assertEqual(status, 200, body)
        record = json.loads((self.root / 'models/s/j1/human_male/outfit/chosen_lod.json').read_text())
        self.assertEqual((record['lod'], record['reduced']), ('0p2c', 'reduced/lod_error_0p2c.glb'))
        self.assertEqual(decisions.read_chosen(self.root / 'models/s/j1/human_male/outfit'), '0p2c')
        unit = self.unit_of()
        self.assertEqual((unit['lod'], unit['lod_saved']), ('0p2c', True))
        self.assertEqual(self.item()['error'], None)
        # a level the unit does not have is refused whole
        status, body = self.lod('s', body['rev'], race='dwarf_male', module='outfit', lod='0p2c')
        self.assertEqual(status, 400)
        self.assertIn('no 0p2c model', body['error'])
        self.assertEqual(self.lod('s', 1, race='human_male', module='outfit', lod='0p3')[0], 400)
        # approve with the colour pick: the pin carries the colour LOD and the set stays readable
        races = self.item()['races']
        self.build_bare(*races)
        status, body = self.approve('s', 1)
        self.assertEqual(status, 200, body)
        saved = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(saved['lod_approval']['units']['human_male/outfit']['lod'], '0p2c')
        self.assertIsNone(decisions.validate(saved))
        item = self.item()
        self.assertEqual(item['error'], None)
        unit = self.unit_of()
        self.assertEqual((unit['lod'], unit['frozen']), ('0p2c', True))
        self.assertEqual(sorted(u['lod'] for u in item['units'] if u['status'] == 'reduced')[0], '0p2')

    def test_all_with_a_colour_level_refuses_when_a_unit_lacks_it(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.add_colour_files()
        status, body = self.lod('s', 0, lod='0p4c', all=True)
        self.assertEqual(status, 400)
        self.assertIn('no 0p4c model', body['error'])

    def test_validate_accepts_colour_pins_and_rejects_unknown_levels(self):
        raw = {'schema': 1, 'rev': 1, 'lod_approval': {'time': 't', 'approval_id': 'a', 'required_races': ['human_male'],
                                                      'units': {'human_male/outfit': {'job': 'j1', 'lod': '0p1c', 'glb_sha256': 'a' * 64}}}}
        self.assertIsNone(decisions.validate(raw))
        raw['lod_approval']['units']['human_male/outfit']['lod'] = '0p3c'
        self.assertIn('not a LOD', decisions.validate(raw))

    def test_paint_edits_load_and_summary_include_colour_levels(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.add_colour_files()
        module = self.root / 'models/s/j1/human_male/outfit'
        edits = module / 'reduced' / 'label_edits'
        edits.mkdir(parents=True)
        (edits / 'lod_0p2c.json').write_text(json.dumps({'faces': {'3': 'primary'}, 'marks': [1], 'updated_at': 't', 'source_sha256': 'x'}))
        (edits / 'lod_0p2.json').write_text(json.dumps({'faces': {'1': 'primary'}}))
        summary = paint_labels.summary(module)
        self.assertEqual(sorted(summary), ['0p2', '0p2c'])
        self.assertEqual((summary['0p2c']['faces'], summary['0p2c']['marks']), (1, 1))
        self.assertEqual(self.unit_of()['label_edits']['0p2c']['faces'], 1)
        info, unit, folder, lod = paint_labels._unit(self.root, {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2c'}, True)
        self.assertEqual((lod, unit['module'], folder.name), ('0p2c', 'outfit', 'outfit'))
        with self.assertRaises(ValueError):
            paint_labels._unit(self.root, {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p3c'}, True)

    def test_publication_check_accepts_a_colour_lod(self):
        self.full_set('s', 'j1', modules=('outfit',))
        orch = self.orch()
        task = {'lane': 'layers', 'args': {'module_dir': str(self.root / 'models/s/j1/human_male/outfit'), 'lod': '0p2c'}}
        problem = orch._publication_problem(task, {'build_id': 'b1'})
        self.assertNotIn('names no module / LOD', problem)                       # not rejected as an unknown level
        task['args']['lod'] = '0p3c'
        self.assertIn('names no module / LOD', orch._publication_problem(task, {'build_id': 'b1'}))

    def test_review_levels_accept_colour_levels(self):
        warnings, levels = catalog._entry_warnings({'levels_needing_review': ['0p2', '0p4c', '0p9']})
        self.assertEqual(levels, ['0p4c', '0p2'])


class ColourLaneTests(ColourCase):
    def test_queue_run_and_the_levels_appear(self):
        self.full_set('s', 'j1', modules=('outfit', 'body_armor'))
        status, body = self.queue_colour('s', [('human_male', 'outfit')])
        self.assertEqual(status, 200, body)
        self.assertEqual([(q['race'], q['module']) for q in body['queued']], [('human_male', 'outfit')])
        self.assertTrue(body['queued'][0]['key'].startswith('colour_lod:s:human_male/outfit:'))
        unit = self.unit_of()
        self.assertEqual(unit['colour_lod']['state'], 'queued')
        self.assertEqual(self.unit_of(module='body_armor')['colour_lod']['state'], 'none')
        summary = self.item()['colour_lod']
        self.assertEqual((summary['queued'], summary['running'], summary['can_queue']), (1, 0, True))
        self.assertNotIn('units', summary)
        status, again = self.queue_colour('s', [('human_male', 'outfit')])              # at most one open task per unit
        self.assertEqual(status, 400)
        self.assertIn('already queued', again['error'])
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        task = self.lane_tasks()[0]
        self.assertEqual((task['state'], task['max_attempts'], task['set_name'], task['unit']), ('done', 1, 's', 'human_male/outfit'))
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.runs()[0][1], '--force')
        unit = self.unit_of()
        self.assertEqual(list(unit['lods']), ['0p4', '0p2', '0p1', '0p4c', '0p2c', '0p1c'])
        self.assertEqual((unit['colour_lod']['state'], unit['colour_lod']['levels']), ('done', ['0p4c', '0p2c', '0p1c']))
        self.assertEqual(unit['status'], 'reduced')
        self.assertEqual(list(self.unit_of(module='body_armor')['lods']), ['0p4', '0p2', '0p1'])
        self.assertEqual(self.unit_of()['lod'], '0p2')                                  # no pick changed, nothing approved
        self.assertEqual(self.item()['stage'], '3d')
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)    # a finished task never blocks the next (a rebuild)
        self.assertTrue(self.lane_tasks()[0]['args']['rebuild'])

    def test_whole_set_when_no_units_are_named_and_busy_units_are_skipped(self):
        self.full_set('s', 'j1', modules=('outfit',))
        races = self.item()['races']
        status, body = self.queue_colour('s')
        self.assertEqual((status, len(body['queued']), body['skipped']), (200, len(races), []))
        status, body = self.queue_colour('s', [('human_male', 'outfit')])
        self.assertEqual(status, 400)
        status, body = self.queue_colour('s')                                           # all busy: nothing queued
        self.assertEqual(status, 400)
        self.queue.cancel(self.lane_tasks()[-1]['id'], 'x')
        status, body = self.queue_colour('s')                                           # one free again: queued, the rest skipped
        self.assertEqual((status, len(body['queued']), len(body['skipped'])), (200, 1, len(races) - 1))

    def test_blocked_reasons(self):
        self.job('early', 'e1', 'processing_views', (('human_male', 'outfit'),))
        status, body = self.queue_colour('early')
        self.assertEqual(status, 400)
        self.assertIn('3D stage', body['error'])
        self.assertEqual(self.queue_colour('nosuch')[0], 404)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'colour_lod', 'set': '../x'})[0], 400)
        self.full_set('s', 'j1', modules=('outfit',))
        self.assertEqual(self.queue_colour('s', [('human_male', 'body_armor')])[0], 400)      # not a unit of the set
        self.assertEqual(self.post('/api/v2/queue', {'op': 'colour_lod', 'set': 's', 'units': []})[0], 400)
        self.build_bare(*self.item()['races'])
        self.assertEqual(self.approve('s', 0)[0], 200)
        status, body = self.queue_colour('s')
        self.assertEqual(status, 400)
        self.assertIn('approved', body['error'])
        item = self.item()
        self.assertEqual((item['colour_lod']['can_queue'], 'approved' in item['colour_lod']['blocked']), (False, True))
        self.assertEqual(self.lane_tasks(), [])

    def test_one_at_a_time_and_nothing_starts_in_pause_mode(self):
        self.full_set('s', 'j1', modules=('outfit', 'body_armor'))
        self.full_set('t', 'j2', modules=('outfit',))
        self.gen_ctl.write_text(json.dumps({'default': 'sleep:2'}))
        self.assertEqual(self.queue_colour('s')[0], 200)
        self.assertEqual(self.queue_colour('t', [('human_male', 'outfit')])[0], 200)
        queued = len(self.lane_tasks(state='queued'))
        self.assertGreater(queued, 2)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))
        orch = self.lane_orch()
        orch.tick()
        self.assertEqual(len(self.lane_tasks(state='queued')), queued)                  # Pause all: nothing starts
        mode.write_text(json.dumps({'mode': 'views-run'}))
        orch.tick()
        orch.tick()
        self.assertEqual(len(self.lane_tasks(state=taskqueue.ACTIVE)), 1)
        self.assertEqual(len(self.lane_tasks(state='queued')), queued - 1)
        running = [t for t in self.get('/api/v2/queue')[1]['tasks'] if t['lane'] == lane.LANE and t['stored_state'] in taskqueue.ACTIVE]
        self.assertEqual(len(running), 1)
        self.assertEqual(running[0]['step'], f'colour LODs: {running[0]["unit"]}')
        summary = self.item(running[0]['set'])['colour_lod']
        self.assertEqual(summary['running'], 1)
        self.assertEqual(self.unit_of(*running[0]['unit'].split('/'), name=running[0]['set'])['colour_lod']['state'], 'running')
        # the trash refuses while a task of the set runs
        status, body = self.act(f'set:{running[0]["set"]}', 'trash')
        self.assertEqual((status, body.get('code')), (409, 'active'), body)
        self.assertIn('colour LODs of', body['error'])
        self.drive(orch, self.settled, timeout=120)
        self.assertEqual({t['state'] for t in self.lane_tasks()}, {'done'})

    def test_a_queued_task_never_starts_once_the_set_is_approved(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.build_bare(*self.item()['races'])
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)
        self.assertEqual(self.approve('s', 0)[0], 200)
        orch = self.lane_orch()
        self.assertEqual(orch._start_colour_lods({'mode': None}, time.time()), 0)
        task = self.lane_tasks()[0]
        self.assertEqual(task['state'], 'failed')
        self.assertIn('not started: the set is approved', task['error'])
        self.assertEqual(self.runs(), [])
        status, body = self.post('/api/v2/queue', {'op': 'retry', 'id': task['id'], 'key': task['key']})
        self.assertEqual(status, 400)
        self.assertIn('approved', body['error'])

    def test_reconcile_keeps_a_queued_task_and_the_trash_cancels_it(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)
        orch = self.lane_orch()
        orch.reconcile()
        self.assertEqual(self.lane_tasks()[0]['state'], 'queued')                       # no approval stands behind this lane
        self.assertEqual(self.act('set:s', 'trash')[0], 200)
        task = self.lane_tasks()[0]
        self.assertEqual(task['state'], 'cancelled')
        self.assertEqual(lane.wanted(self.root, task), (False, 's is in the trash'))
        self.assertEqual(self.queue_colour('s')[0], 409)                                # `trashed`
        self.assertFalse(actions.task_approved(self.root, task))
        orch.tick()
        self.assertEqual(self.runs(), [])

    def test_a_converted_again_unit_is_not_started(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)
        task = self.lane_tasks()[0]
        self.assertEqual(lane.wanted(self.root, task), (True, None))
        older = dict(task, args=dict(task['args'], job='j0'))                           # the task was made for another conversion
        ok, why = lane.wanted(self.root, older)
        self.assertFalse(ok)
        self.assertIn('converted again', why)

    def test_a_failed_task_is_not_retried_by_itself_and_retry_runs_it_again(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.gen_ctl.write_text(json.dumps({'human_male/outfit': 'fail'}))
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        task = self.lane_tasks()[0]
        self.assertEqual((task['state'], task['attempts']), ('failed', 1))
        self.assertIn('no colour borders found', task['error'])
        for _ in range(3):
            orch.tick()
        self.assertEqual(len(self.runs()), 1)                                           # never an automatic second attempt
        unit = self.unit_of()
        self.assertEqual(unit['colour_lod']['state'], 'failed')
        self.assertIn('no colour borders', unit['colour_lod']['error'])
        self.assertEqual(self.item()['colour_lod']['failed'], 1)
        self.assertEqual(list(unit['lods']), ['0p4', '0p2', '0p1'])
        status, body = self.post('/api/v2/queue', {'op': 'retry', 'id': task['id'], 'key': task['key']})
        self.assertEqual(status, 200, body)
        self.drive(orch, self.settled)
        self.assertEqual(self.lane_tasks()[0]['state'], 'done')
        self.assertEqual(self.unit_of()['colour_lod']['state'], 'done')

    def test_cancel_a_queued_task(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')])[0], 200)
        task = self.lane_tasks()[0]
        status, body = self.post('/api/v2/queue', {'op': 'cancel', 'id': task['id'], 'key': task['key']})
        self.assertEqual((status, body.get('state')), (200, 'cancelled'))
        self.assertEqual(self.unit_of()['colour_lod']['state'], 'cancelled')
        self.assertEqual(self.item()['colour_lod']['can_queue'], True)
        self.lane_orch().tick()
        self.assertEqual(self.runs(), [])

    def test_requested_levels_passed_to_generator_and_validated(self):
        self.full_set('s', 'j1', modules=('outfit',))
        self.add_colour_files(levels=('0p4c',))
        # invalid level payloads are rejected with 400
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')], levels=[])[0], 400)
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')], levels=['0p2'])[0], 400)
        self.assertEqual(self.queue_colour('s', [('human_male', 'outfit')], levels=['0p3c'])[0], 400)
        # requesting new percentages (0p2c, 0p8c) does not flag rebuild when only 0p4c exists
        status, body = self.queue_colour('s', [('human_male', 'outfit')], levels=['0p2c', '0p8c'])
        self.assertEqual(status, 200, body)
        self.assertEqual(body['queued'][0]['levels'], ['0p8c', '0p2c'])
        task = self.lane_tasks()[0]
        self.assertEqual(task['args']['levels'], ['0p8c', '0p2c'])
        self.assertFalse(task['args']['rebuild'])
        argv = lane.task_argv(self.root, task)
        self.assertEqual(argv[5:], ['--force', '--levels', '0p8c,0p2c'])
        self.assertEqual(lane.step_of(self.root, task), 'colour LODs (0.8C, 0.2C): human_male/outfit')
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        self.assertEqual(self.runs()[0][1:4], ['--force', '--levels', '0p8c,0p2c'])
        # requesting 0p4c again flags rebuild
        status, _ = self.queue_colour('s', [('human_male', 'outfit')], levels=['0p4c'])
        self.assertEqual(status, 200)
        self.assertTrue(self.lane_tasks()[0]['args']['rebuild'])

    def test_away_only_gating_and_label_review_waits_for_colour_lod(self):
        import label_review_lane as lr_lane
        self.full_set('s', 'j1', modules=('outfit',))
        # Enqueue away_only colour_lod (0p4c) + away_only label_review (clean_hems)
        st1, _ = self.post('/api/v2/queue', {'op': 'colour_lod', 'set': 's', 'units': [{'race': 'human_male', 'module': 'outfit'}],
                                             'levels': ['0p4c'], 'away_only': True})
        self.assertEqual(st1, 200)
        st2, _ = self.post('/api/v2/queue', {'op': 'label_review', 'set': 's', 'away_only': True, 'clean_hems': True})
        self.assertEqual(st2, 200)
        ct = self.lane_tasks()[0]
        lt = self.queue.tasks(lane=lr_lane.LANE)[0]
        self.assertEqual((ct['priority'], ct['args'].get('away_only')), (10, True))
        self.assertEqual((lt['priority'], lt['args'].get('away_only'), lt['args'].get('clean_hems')), (10, True, True))
        self.assertIn('--clean-hems', lr_lane.task_argv(self.root, lt))

        orch = self.lane_orch()
        # While user is present: neither away_only colour_lod nor away_only label_review starts
        self.assertEqual(orch._start_colour_lods({'mode': 'run', 'present': True}, time.time()), 0)
        self.assertEqual(orch._start_label_reviews({'mode': 'run', 'present': True}, time.time()), 0)
        # While away: label_review STILL waits because colour_lod of set 's' is still queued!
        self.assertEqual(orch._start_label_reviews({'mode': 'run', 'present': False}, time.time()), 0)
        # An interactive (non-away_only) colour_lod on another unit starts even while present (priority 5 jumps ahead of priority 10)
        st3, _ = self.post('/api/v2/queue', {'op': 'colour_lod', 'set': 's', 'units': [{'race': 'dwarf_male', 'module': 'outfit'}],
                                             'levels': ['0p4c']})
        self.assertEqual(st3, 200)
        self.assertEqual(orch._start_colour_lods({'mode': 'run', 'present': True}, time.time()), 1)
        running = self.lane_tasks(state=taskqueue.ACTIVE)
        self.assertEqual(running[0]['unit'], 'dwarf_male/outfit')
        self.idle_value = 0.0   # user present: drive only the running non-away task to completion
        self.drive(orch, lambda: not self.lane_tasks(state=taskqueue.ACTIVE))
        # Now away: away_only colour_lod finishes first, then label_review immediately unblocks and runs!
        self.idle_value = 600.0
        self.drive(orch, lambda: not self.lane_tasks(state=taskqueue.OPEN))
        self.assertEqual(self.queue.count(taskqueue.OPEN, lanes=(lane.LANE,), set_name='s'), 0)
        # During the final tick after colour_lod finished, label_review left 'queued' and ran
        self.assertNotEqual(self.queue.tasks(lane=lr_lane.LANE)[0]['state'], 'queued')


if __name__ == '__main__':
    unittest.main()
