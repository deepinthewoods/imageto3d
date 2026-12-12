"""Tests of the layer builds on Colab in the v2 orchestrator (tools/layers/COLAB.md): the settings, when a layers task is started as a Colab
attempt (`layer_location` colab / auto, the colab service, a live layers manager, Pause all), its own limit beside the local pool, the
attempt's task file / command / status file, the Queue view, and that a Colab attempt is finished by the same verdict + publication rules.

Run: python -m unittest tools/preview/v2/test_layers_colab.py   (temp roots only)

The Colab client is replaced by test_phase3's FAKE builder (same command shape), run through the real detached wrapper; the client itself, the
manager, the worker and the runner are tested in tools/pixal3d_colab_pipeline/test_colab_layers.py.
"""
from datetime import datetime
import json
from pathlib import Path
import sys
import time
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import builds  # noqa: E402
import colab_status  # noqa: E402
import orchestrator  # noqa: E402
import settings as app_settings  # noqa: E402
import taskqueue  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402


class LayersColabTests(Phase3Case):
    def setUp(self):
        super().setUp()
        self.queue = taskqueue.for_root(self.root)
        self.settings_file = self.root / '.codex_jobs' / '_app' / 'settings.json'
        self.settings_file.parent.mkdir(parents=True, exist_ok=True)
        # the dispatch limit is runtimes x `expected_slots` x 1.25: pin the CPU-HM shape (8 slots) these tests count with, whatever runtime
        # the live layers_config.json names (standard CPU, 2 slots, since 2026-12-12)
        real = orchestrator.colab_layers.load_config
        patcher = mock.patch.object(orchestrator.colab_layers, 'load_config', lambda: real() | {'expected_slots': 8, 'dispatch_ahead': 0.25})
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------------------------------------------------ helpers
    def configure(self, location='colab', service=True, instances=1, **more):
        self.settings_file.write_text(json.dumps({'layer_location': location, 'colab_layer_instances': instances, 'services': {'colab': service}} | more))

    def manager_alive(self, age=0.0):
        """The layers manager's status file, written `age` seconds ago (a fresh one = the manager runs)."""
        path = self.root / '.codex_jobs' / '_batch' / colab_status.LAYERS_STATUS_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(time.time() - age).astimezone().isoformat(timespec='seconds')
        path.write_text(json.dumps({'updated_at': stamp, 'mode': 'idle', 'instances': [], 'backlog': {}}))

    def fake_colab_argv(self, task):
        """The REAL Colab command (Orchestrator.colab_argv on this root) with the fake builder in place of the client."""
        argv = orchestrator.Orchestrator.colab_argv(types.SimpleNamespace(root=self.root), task)
        self.assertEqual(argv[1], str(orchestrator.LAYERS_TASK_PY))
        self.assertEqual(argv[argv.index('--root') + 1], str(self.root))
        return [argv[0], str(self.fake)] + argv[2:] + ['--ctl', str(self.ctl), '--build-py', str(builds.BUILD_PY)]

    def colab_orch(self):
        orch = orchestrator.Orchestrator(self.root, argv_for=self.fake_argv, colab_argv_for=self.fake_colab_argv, idle=lambda: self.idle_value,
                                         scan_stale=False, require_approval=False, reconcile_queue=False)
        orch.logs.mkdir(parents=True, exist_ok=True)
        self.started.append(orch)
        return orch

    def enqueue(self, count, lane='layers'):
        ids = []
        for i in range(count):
            mod = self.module(f'j{i}')
            (mod / 'reduced' / 'lod_error_0p2.glb').write_bytes(b'x')
            ids.append(self.queue.enqueue(lane, f'{lane}{i}', 's', f'human_male/outfit{i}', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'}))
        return ids

    def finish(self, orch):
        """Let every started build end before the fixture root is removed (a builder that still holds its log files breaks the clean-up)."""
        self.manager_alive()
        self.drive(orch, self.settled)

    def where(self):
        return sorted(orchestrator.task_where(t) for t in self.queue.tasks(state=taskqueue.ACTIVE))

    def spec_of(self, task_id):
        task = next(t for t in self.queue.tasks() if t['id'] == task_id)
        return json.loads(orchestrator.paths_of(task)['spec'].read_text())

    # -------------------------------------------------------------------------------------------------------------- tests
    def test_a_hand_aligned_variant_task_goes_to_colab_with_its_option(self):
        """The hand-aligned variant build (user 2026-12-10, `args.arm_align`) is a layers task like any other: the Colab command carries
        --arm-align, a normal task's command is what it was."""
        args = {'module_dir': str(self.root / 'models/s/j1/human_male/outfit'), 'lod': '0p2'}
        me = types.SimpleNamespace(root=self.root)
        plain = orchestrator.Orchestrator.colab_argv(me, {'lane': 'layers', 'args': args})
        hand = orchestrator.Orchestrator.colab_argv(me, {'lane': 'layers', 'args': args | {'arm_align': 'hand'}})
        self.assertNotIn('--arm-align', plain)
        self.assertEqual(hand, plain + ['--arm-align', 'hand'])
        local = orchestrator.Orchestrator.default_argv(me, {'lane': 'layers', 'args': args | {'arm_align': 'hand'}})
        self.assertEqual(local[-2:], ['--arm-align', 'hand'])

    def test_a_stitch_pack_task_goes_to_colab_with_its_option(self):
        """The stitch pack (user 2026-12-11; Colab too since 2026-12-12, `args.stitch_pack`): the Colab command carries --stitch-pack."""
        args = {'module_dir': str(self.root / 'models/s/j1/human_male/outfit'), 'lod': '0p2'}
        me = types.SimpleNamespace(root=self.root)
        plain = orchestrator.Orchestrator.colab_argv(me, {'lane': 'layers', 'args': args})
        pack = orchestrator.Orchestrator.colab_argv(me, {'lane': 'layers', 'args': args | {'stitch_pack': True}})
        self.assertEqual(pack, plain + ['--stitch-pack'])
        local = orchestrator.Orchestrator.default_argv(me, {'lane': 'layers', 'args': args | {'stitch_pack': True}})
        self.assertEqual(local[-1], '--stitch-pack')

    def test_the_settings_are_validated_and_default_to_local(self):
        loaded = app_settings.load(self.root)
        self.assertEqual((loaded['layer_location'], loaded['colab_layer_instances']), ('local', 4))
        self.assertEqual(app_settings.validate({'layer_location': 'auto', 'colab_layer_instances': 32}), {'layer_location': 'auto', 'colab_layer_instances': 32})
        for bad in ({'layer_location': 'colab_cpu'}, {'layer_location': 1}, {'colab_layer_instances': 0}, {'colab_layer_instances': 33}):
            with self.assertRaises(app_settings.SettingsError):
                app_settings.validate(bad)
        self.assertEqual(orchestrator.colab_pool(self.root)['location'], 'local')
        self.settings_file.write_text(json.dumps({'layer_location': 'nonsense'}))          # an invalid value is the default: local
        self.assertEqual(orchestrator.colab_pool(self.root), orchestrator.colab_pool(self.root) | {'location': 'local', 'ready': False})

    def test_local_is_unchanged(self):
        self.control(default='sleep:1')
        self.enqueue(3)
        self.manager_alive()
        orch = self.colab_orch()
        self.idle_value = 5.0
        self.assertEqual(orch.tick()['started'], 1)                                       # present: one local build, as before
        self.assertEqual(self.where(), ['local'])
        view = orchestrator.queue_state(self.root, True)
        self.assertEqual((view['workers']['running'], view['workers']['colab']['location'], view['workers']['colab']['running']), (1, 'local', 0))
        self.assertNotIn('where', next(t for t in view['tasks'] if t['stored_state'] == 'running'))
        self.finish(orch)

    def test_colab_sends_every_layers_task_to_colab_beside_the_local_pool(self):
        self.control(default='sleep:1')
        ids = self.enqueue(6)
        self.configure('colab', instances=1)                                             # 1 runtime x 8 slots, a quarter ahead = 10 at once
        self.manager_alive()
        orch = self.colab_orch()
        self.idle_value = 5.0                                                            # at the PC: the local limit is 1
        self.assertEqual(orch.tick()['started'], 6)
        self.assertEqual(self.where(), ['colab'] * 6)
        spec = self.spec_of(ids[0])
        self.assertEqual(spec['where'], 'colab')
        self.assertEqual(spec['argv'][-2:], ['--status-file', spec['log'][:-4] + '.colab.json'])
        self.assertIn('--root', spec['argv'])
        view = orchestrator.queue_state(self.root, True)
        self.assertEqual(view['workers']['running'], 0)                                  # no local slot is taken (the view's limit follows the real PC's idle time)
        self.assertEqual(view['workers']['colab'] | {'why': ''}, {'location': 'colab', 'limit': 10, 'ready': True, 'why': '', 'running': 6})
        row = next(t for t in view['tasks'] if t['id'] == ids[0])
        self.assertEqual((row['where'], row['step']), ('colab', 'colab: starting'))
        Path(spec['argv'][-1]).write_text(json.dumps({'lid': 'x', 'state': 'processing', 'note': 'claimed by a worker'}))
        row = next(t for t in orchestrator.queue_state(self.root, True)['tasks'] if t['id'] == ids[0])
        self.assertEqual(row['step'], 'colab: processing (claimed by a worker)')
        self.finish(orch)

    def test_the_colab_limit_is_runtimes_times_slots_plus_a_quarter(self):
        self.control(default='sleep:1')
        self.enqueue(13)
        self.configure('colab', instances=1)
        self.manager_alive()
        orch = self.colab_orch()
        self.assertEqual(orch.tick()['started'], 10)
        self.assertEqual(orch.tick()['started'], 0)
        self.assertEqual(len(self.queue.tasks(state='queued')), 3)
        self.assertEqual(orch.colab_plan['running'], 10)
        self.finish(orch)

    def test_auto_fills_the_local_pool_first_then_colab(self):
        self.control(default='sleep:1')
        self.enqueue(5)
        self.configure('auto', instances=1)
        self.manager_alive()
        orch = self.colab_orch()
        self.idle_value = 5.0
        self.assertEqual(orch.tick()['started'], 5)
        self.assertEqual(self.where(), ['colab'] * 4 + ['local'])
        view = orchestrator.queue_state(self.root, True)['workers']
        self.assertEqual((view['running'], view['colab']['running']), (1, 4))
        self.finish(orch)

    def test_without_a_live_manager_colab_waits_and_auto_builds_locally(self):
        self.control(default='sleep:1')
        self.enqueue(3)
        self.configure('colab')
        orch = self.colab_orch()
        self.idle_value = 1000.0
        self.assertEqual(orch.tick()['started'], 0)                                       # no status file: the manager never ran
        self.assertIn('has not written a status', orchestrator.queue_state(self.root, True)['workers']['colab']['why'])
        self.manager_alive(age=1000.0)
        self.assertEqual(orch.tick()['started'], 0)                                       # a stale status: not running
        self.configure('colab', service=False)
        self.manager_alive()
        self.assertEqual(orch.tick()['started'], 0)                                       # the colab service is switched off
        self.assertEqual(len(self.queue.tasks(state='queued')), 3)
        self.configure('auto', service=False)
        self.assertEqual(orch.tick()['started'], 3)                                       # auto: the local pool (away: 4)
        self.assertEqual(self.where(), ['local'] * 3)
        self.finish(orch)

    def test_pause_all_stops_colab_dispatch_too(self):
        self.control(default='sleep:1')
        self.enqueue(2)
        self.configure('colab')
        self.manager_alive()
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.write_text(json.dumps({'mode': 'pause'}))
        orch = self.colab_orch()
        self.assertEqual(orch.tick()['started'], 0)
        self.assertEqual(orchestrator.queue_state(self.root, True)['workers']['colab']['why'], 'Pause all')
        mode.write_text(json.dumps({'mode': 'auto'}))
        self.assertEqual(orch.tick()['started'], 2)
        self.finish(orch)

    def test_bare_layers_always_build_locally(self):
        self.control(default='sleep:1')
        self.configure('colab')
        self.manager_alive()
        self.queue.enqueue('bare', 'bare:orc_male', None, 'orc_male', {'race': 'orc_male'})
        orch = self.colab_orch()
        self.idle_value = 5.0
        self.assertEqual(orch.tick()['started'], 1)
        self.assertEqual(self.where(), ['local'])
        self.finish(orch)

    def test_a_colab_attempt_is_finished_by_the_same_verdict_and_publication_check(self):
        self.control(default='ok', **{'human_male/outfit': 'ok'})
        ids = self.enqueue(1)
        self.configure('colab')
        self.manager_alive()
        orch = self.colab_orch()
        self.drive(orch, lambda: not self.queue.open_tasks())
        task = next(t for t in self.queue.tasks() if t['id'] == ids[0])
        self.assertEqual((task['state'], task['error']), ('done', None))
        mod = Path(task['args']['module_dir'])
        self.assertIsNotNone(builds.pointer_at(mod, '0p2', fresh=True))

    def test_a_colab_attempt_that_lies_about_its_publication_is_retried_then_failed(self):
        self.control(default='lie')
        ids = self.enqueue(1)
        self.configure('colab')
        self.manager_alive()
        orch = self.colab_orch()
        self.drive(orch, lambda: not self.queue.open_tasks())
        task = next(t for t in self.queue.tasks() if t['id'] == ids[0])
        self.assertEqual((task['state'], task['attempts']), ('failed', 3))
        self.assertIn('not the valid publication', task['error'])

    def test_the_queue_view_shows_the_layer_stage_of_the_colab_manager(self):
        self.configure('auto')
        self.manager_alive()
        view = colab_status.view(self.root, None, app_settings.load(self.root))
        self.assertEqual((view['layers']['show'], view['layers']['location'], view['layers']['manager'], view['show']), (True, 'auto', 'running', True))
        self.configure('local')
        self.assertFalse(colab_status.view(self.root, None, app_settings.load(self.root))['layers']['show'])


if __name__ == '__main__':
    unittest.main()
