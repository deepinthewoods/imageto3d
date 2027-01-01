"""Tests of the standalone building blocks of phase 4 of the v2 preview backend: settings, modes, convert list, credits, the service manager,
the supervisor's claim-lock fix and the convert worker's stop file.

Run: python -X utf8 -m unittest tools/preview/v2/test_phase4.py   (temp roots only; the real root and the live services are never touched)

The service manager is tested against FAKE services: tiny python scripts placed at `<temp root>/tools/<real script name>` that match the
manager's process patterns for that temp root only (it resolves the script path against the process cwd), so the live supervisor / view runner /
convert worker of the real checkout are invisible to these tests. Every process a test starts is killed in tearDown.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import warnings
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
for _p in (HERE.parent, HERE, TOOLS, TOOLS / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import convert_list  # noqa: E402
import credits  # noqa: E402
import guard  # noqa: E402
import modes  # noqa: E402
import orchestrator  # noqa: E402
import services  # noqa: E402
import settings  # noqa: E402

import psutil  # noqa: E402


FAKE = textwrap.dedent('''
    import datetime, json, os, pathlib, subprocess, sys, time
    child = None                                         # ctl {"child": [args]}: start ONE child `python <args>` (a job it launched)
    stem = pathlib.Path(__file__).stem
    root = pathlib.Path.cwd()
    batch, app = root / '.codex_jobs' / '_batch', root / '.codex_jobs' / '_app'
    batch.mkdir(parents=True, exist_ok=True)
    app.mkdir(parents=True, exist_ok=True)
    (app / f'fake_{stem}.args').write_text(json.dumps(sys.argv[1:]))
    if stem == 'pipeline_supervisor' and sys.argv[-1] == 'stop':
        (batch / 'supervisor.stop').write_text('stop')
        sys.exit(0)
    worker = int(sys.argv[sys.argv.index('--worker') + 1]) if '--worker' in sys.argv else 1
    stopfile = {'pipeline_supervisor': 'supervisor.stop', 'convert_queue': f'convert_worker{worker}.stop'}.get(stem)
    ctl_path = app / f'fake_{stem}.json'
    t0 = time.time()

    def event(text):
        with open(batch / 'convert_events.log', 'a') as handle:
            handle.write(f'{datetime.datetime.now():%m-%d %H:%M:%S} {text}\\n')

    def names_me(path):
        try:
            return json.loads(path.read_text()).get('pid') == os.getpid()
        except (OSError, ValueError, AttributeError):
            return False
    if stem == 'convert_queue' and (json.loads(ctl_path.read_text()) if ctl_path.exists() else {}).get('sleep_event'):
        event('PAUSED (PAUSE file); not starting conversions')
    ctl = {}
    while True:
        try:
            ctl = json.loads(ctl_path.read_text()) if ctl_path.exists() else {}
        except (OSError, ValueError):                     # (read while the test rewrites it: keep the last one)
            pass
        if ctl.get('child') and child is None:
            child = subprocess.Popen([sys.executable, *ctl['child']])
        if stem == 'pipeline_supervisor' and not ctl.get('no_tick'):     # the supervisor's end-of-tick record (DESIGN_PHASE4 I.1)
            tmp = batch / f'supervisor_tick.{os.getpid()}.tmp'
            tmp.write_text(json.dumps({'pid': os.getpid(), 'time': time.time(), 'mode': 'auto', 'paused': False}))
            try:
                os.replace(tmp, batch / 'supervisor_tick.json')
            except OSError:                                  # a reader has it open (Windows): the next pass writes it
                pass
        if stem == 'pipeline_supervisor' and not ctl.get('ignore_stop') and (batch / stopfile).exists():
            (batch / stopfile).unlink()
            (batch / 'PAUSE').unlink(missing_ok=True)   # like Supervisor.release_all on exit
            break
        if stem == 'convert_queue' and not ctl.get('ignore_stop') and names_me(batch / stopfile):   # the per-worker stop (I.2)
            (batch / f'convert_worker{worker}.stopping').write_text(json.dumps({'pid': os.getpid(), 'time': time.time()}))
            while (json.loads(ctl_path.read_text()) if ctl_path.exists() else {}).get('busy'):
                time.sleep(0.05)                         # finishing the job in flight
            event('STOP requested; exiting')
            (batch / stopfile).unlink(missing_ok=True)
            (batch / f'convert_worker{worker}.stopping').unlink(missing_ok=True)
            break
        if ctl.get('exit_after') is not None and time.time() - t0 >= ctl['exit_after']:
            if ctl.get('idle_exit'):
                with open(batch / 'convert_events.log', 'a') as handle:
                    handle.write('11-25 10:00:00 IDLE: view batch runner gone, nothing staged and no conversion in flight; exiting\\n')
            sys.exit(ctl.get('code', 0))
        time.sleep(0.05)
''')
SCRIPTS = {'supervisor': 'tools/pipeline_supervisor.py', 'views': 'tools/view_batch.py', 'convert': 'tools/convert_queue.py',
           'convert_job': 'tools/tripo_pipeline/convert_job.py', 'colab': 'tools/pixal3d_colab_pipeline/colab_manager.py'}
VIEWS_ONLY = {'services': {'supervisor': False, 'views': True, 'convert': False}}
CONVERT_ONLY = {'services': {'supervisor': False, 'views': False, 'convert': True}}


class TempRoot(unittest.TestCase):
    """A temp root with the fake service scripts; tearDown kills every fake process of the root and removes it."""

    def setUp(self):
        warnings.simplefilter('ignore', ResourceWarning)   # the manager's detached Popen objects are dropped on purpose; tearDown kills them
        self.root = Path(tempfile.mkdtemp(prefix='v2p4_')).resolve()
        xdg = mock.patch.dict(os.environ, {'XDG_DATA_HOME': str(self.root / '_xdg')})   # the Tripo profile reservation of the temp root
        xdg.start()
        self.addCleanup(xdg.stop)
        for rel in SCRIPTS.values():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(FAKE, encoding='utf-8')
        (self.root / '.codex_jobs' / '_batch').mkdir(parents=True)
        (self.root / '.codex_jobs' / '_app').mkdir(parents=True)
        self.popens = []

    def tearDown(self):
        self.kill_all()
        for _ in range(20):
            try:
                shutil.rmtree(self.root)
                break
            except OSError:
                time.sleep(0.2)

    def kill_all(self):
        for name, items in services.scan(self.root, list(SCRIPTS)).items():
            for inst in items:
                try:
                    psutil.Process(inst['pid']).kill()
                except psutil.Error:
                    pass
        for popen in self.popens:
            try:
                popen.kill()
                popen.wait(5)
            except (OSError, subprocess.SubprocessError):
                pass

    def spawn(self, name, *extra):
        """Start a fake the way a user would by hand (relative script, cwd = root): adoptable, not started by the manager."""
        args = {'supervisor': ['run'], 'views': ['run', '--parallel', '8'], 'convert': ['--sets-file', 'x.txt', '--worker', '1'],
                'convert_job': ['job--abc'], 'colab': ['run']}[name]
        popen = subprocess.Popen([sys.executable, SCRIPTS[name], *args, *extra], cwd=str(self.root),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.popens.append(popen)
        self.wait_for(lambda: services.scan(self.root, [name])[name])
        return popen

    def wait_for(self, condition, timeout=15.0, what='condition'):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            result = condition()
            if result:
                return result
            time.sleep(0.1)
        self.fail(f'timed out waiting for {what}')

    def running(self, name):
        return services.scan(self.root, [name])[name]

    def ctl(self, stem, data):
        (self.root / '.codex_jobs' / '_app' / f'fake_{stem}.json').write_text(json.dumps(data))

    def kill(self, name):
        for inst in self.running(name):
            psutil.Process(inst['pid']).kill()
        self.wait_for(lambda: not self.running(name), what=f'{name} to die')


# ------------------------------------------------------------------------------------------------------------------------ settings

class SettingsTest(TempRoot):
    def test_defaults_when_the_file_is_missing_or_broken(self):
        self.assertEqual(settings.load(self.root), settings.DEFAULTS)
        self.assertEqual(settings.health(self.root)['source'], 'defaults')
        settings.path(self.root).write_text('{not json', encoding='utf-8')
        self.assertEqual(settings.load(self.root), settings.DEFAULTS)              # the last valid policy (the defaults of the missing file)
        settings.path(self.root).write_text('[1, 2]', encoding='utf-8')
        self.assertEqual(settings.load(self.root), settings.DEFAULTS)
        self.assertEqual(settings.health(self.root)['source'], 'last_valid')

    def test_an_unreadable_file_keeps_the_last_valid_policy_or_holds_starts(self):
        """Review F16: a read failure never turns a disabled service back on."""
        settings.save(self.root, {'services': {'convert': False}, 'tripo': 'off'})
        self.assertFalse(settings.load(self.root)['services']['convert'])
        settings.path(self.root).write_text('{"services": {"convert": fal', encoding='utf-8')    # a torn / broken write
        loaded = settings.load(self.root)
        self.assertFalse(loaded['services']['convert'])
        health = settings.health(self.root)
        self.assertEqual((health['source'], health['hold_starts']), ('last_valid', False))
        self.assertIn('not valid JSON', health['error'])
        # a fresh process (no last valid policy) with a broken file: defaults for display, but every start is held
        settings._LAST.clear()
        self.assertEqual(settings.load(self.root), settings.DEFAULTS)
        self.assertTrue(settings.health(self.root)['hold_starts'])
        with self.assertRaises(settings.SettingsError):                          # nothing to merge a patch onto
            settings.save(self.root, {'view_parallel': 3})
        events = services.tick(self.root)['events']
        self.assertTrue(any('not started' in e and 'settings.json' in e for e in events), events)
        self.assertEqual({k: v for k, v in services.scan(self.root).items() if v}, {})
        self.assertTrue(any('settings' in e for e in services.status(self.root)['errors']))
        settings.path(self.root).write_text(json.dumps({'services': {'supervisor': False, 'views': False, 'convert': False}}), encoding='utf-8')
        self.assertFalse(settings.health(self.root)['hold_starts'])

    def test_load_merges_a_legacy_file_and_replaces_invalid_values(self):
        settings.path(self.root).write_text(json.dumps({
            'layer_workers_away': 2, 'layer_workers_present': -1, 'view_parallel': 'many', 'tripo': 'sometimes',
            'services': {'convert': False, 'views': 'yes', 'other': True}, 'allowed_hosts': ['a.ts.net', 7], 'extra': 1}), encoding='utf-8')
        loaded = settings.load(self.root)
        self.assertEqual(loaded['layer_workers_away'], 2)
        self.assertEqual(loaded['layer_workers_present'], 1)          # invalid -> default
        self.assertEqual(loaded['view_parallel'], 8)
        self.assertEqual(loaded['tripo'], 'off')
        self.assertEqual(loaded['services'], {'supervisor': True, 'views': False, 'convert': False, 'colab': False})   # invalid flag: off, never a start (F16)
        self.assertTrue(any('services.views' in p for p in settings.health(self.root)['problems']))
        self.assertEqual(loaded['allowed_hosts'], [])                  # one bad entry invalidates the list
        self.assertNotIn('extra', loaded)
        self.assertEqual(set(loaded), set(settings.DEFAULTS))          # a superset of what the orchestrator reads
        self.assertTrue({'layer_workers_present', 'layer_workers_away'} <= set(loaded))

    def test_save_validates_merges_and_keeps_unknown_keys(self):
        settings.path(self.root).write_text(json.dumps({'future_key': {'a': 1}, 'services': {'views': False}}), encoding='utf-8')
        saved = settings.save(self.root, {'view_parallel': 4, 'services': {'convert': False}, 'allowed_hosts': ['x.ts.net', 'x.ts.net', '[::1]']})
        self.assertEqual(saved['view_parallel'], 4)
        self.assertEqual(saved['services'], {'supervisor': True, 'views': False, 'convert': False, 'colab': False})
        self.assertEqual(saved['allowed_hosts'], ['x.ts.net', '[::1]'])
        raw = json.loads(settings.path(self.root).read_text(encoding='utf-8'))
        self.assertEqual(raw['future_key'], {'a': 1})
        self.assertEqual(list(settings.path(self.root).parent.glob('settings.json.*')), [])   # no temp files left

    def test_the_colab_service_flag_defaults_off_and_is_accepted_like_the_others(self):
        self.assertEqual(settings.SERVICE_NAMES, ('supervisor', 'views', 'convert', 'colab'))
        self.assertEqual(settings.DEFAULTS['services'], {'supervisor': True, 'views': True, 'convert': True, 'colab': False})
        self.assertFalse(settings.load(self.root)['services']['colab'])                  # nothing starts until the user enables it
        self.assertTrue(settings.save(self.root, {'services': {'colab': True}})['services']['colab'])
        self.assertFalse(settings.save(self.root, {'services': {'colab': False}})['services']['colab'])
        with self.assertRaises(settings.SettingsError):
            settings.save(self.root, {'services': {'colab': 'yes'}})
        with self.assertRaises(settings.SettingsError) as raised:
            settings.save(self.root, {'services': {'colabs': True}})                      # an unknown service is still refused
        self.assertIn('unknown service', raised.exception.problems[0])
        settings.path(self.root).write_text(json.dumps({'services': {'colab': 'maybe'}}), encoding='utf-8')
        self.assertFalse(settings.load(self.root)['services']['colab'])                  # an invalid flag never starts a service

    def test_the_colab_downloads_and_max_instances_settings(self):
        self.assertEqual((settings.DEFAULTS['colab_downloads'], settings.DEFAULTS['colab_max_instances']), (False, 2))
        self.assertEqual(settings.INT_RANGES['colab_max_instances'], (1, 32))
        saved = settings.save(self.root, {'colab_downloads': True, 'colab_max_instances': 32})
        self.assertEqual((saved['colab_downloads'], saved['colab_max_instances']), (True, 32))
        self.assertEqual(settings.save(self.root, {'colab_max_instances': 1})['colab_max_instances'], 1)
        for patch in ({'colab_max_instances': 0}, {'colab_max_instances': 33}, {'colab_max_instances': '4'}, {'colab_max_instances': True},
                      {'colab_downloads': 'yes'}, {'colab_downloads': 1}):
            with self.subTest(patch=patch), self.assertRaises(settings.SettingsError):
                settings.save(self.root, patch)
        settings.path(self.root).write_text(json.dumps({'colab_downloads': 'yes', 'colab_max_instances': 99}), encoding='utf-8')
        loaded = settings.load(self.root)
        self.assertEqual((loaded['colab_downloads'], loaded['colab_max_instances']), (False, 2))      # invalid values take their defaults
        self.assertEqual(len(settings.health(self.root)['problems']), 2)

    def test_the_colab_cpu_batching_settings(self):
        self.assertEqual((settings.DEFAULTS['colab_cpu_min_batch'], settings.DEFAULTS['colab_cpu_max_wait_min']), (8, 180))
        saved = settings.save(self.root, {'colab_cpu_min_batch': 50, 'colab_cpu_max_wait_min': 0})
        self.assertEqual((saved['colab_cpu_min_batch'], saved['colab_cpu_max_wait_min']), (50, 0))
        self.assertEqual(settings.save(self.root, {'colab_cpu_min_batch': 1})['colab_cpu_min_batch'], 1)
        for patch in ({'colab_cpu_min_batch': 0}, {'colab_cpu_min_batch': 51}, {'colab_cpu_min_batch': '8'}, {'colab_cpu_min_batch': True},
                      {'colab_cpu_max_wait_min': -1}, {'colab_cpu_max_wait_min': 1441}, {'colab_cpu_max_wait_min': 1.5}):
            with self.subTest(patch=patch), self.assertRaises(settings.SettingsError):
                settings.save(self.root, patch)

    def test_the_tripo_setting_takes_the_five_backend_modes(self):
        self.assertEqual(settings.TRIPO_MODES, ('off', 'auto', 'pixal3d', 'auto_pixal3d', 'pixal3d_colab', 'formy3d'))
        self.assertEqual(settings.DEFAULTS['tripo'], 'off')
        for mode in settings.TRIPO_MODES:
            self.assertEqual(settings.save(self.root, {'tripo': mode})['tripo'], mode)
            self.assertEqual(settings.load(self.root)['tripo'], mode)
        with self.assertRaises(settings.SettingsError) as raised:
            settings.save(self.root, {'tripo': 'pixal'})
        self.assertIn('pixal3d', raised.exception.problems[0])
        self.assertEqual(settings.load(self.root)['tripo'], 'formy3d')                 # the bad patch wrote nothing (the last mode saved)
        settings.path(self.root).write_text(json.dumps({'tripo': 'sometimes'}), encoding='utf-8')
        self.assertEqual(settings.load(self.root)['tripo'], 'off')                     # an unknown value in the file still means off

    def test_save_rejects_bad_values_and_writes_nothing(self):
        bad = [{'view_parallel': 0}, {'view_parallel': 17}, {'view_parallel': True}, {'view_parallel': '8'}, {'tripo': 'on'},
               {'services': {'convert': 'no'}}, {'services': {'nope': True}}, {'services': []}, {'allowed_hosts': 'a'},
               {'allowed_hosts': ['has space']}, {'allowed_hosts': ['http://x']}, {'paid_budget_hyper3d': -1}, {'layer_workers_away': 99},
               {'mystery': 1}]
        for patch in bad:
            with self.subTest(patch=patch), self.assertRaises(settings.SettingsError):
                settings.save(self.root, patch)
        with self.assertRaises(settings.SettingsError) as raised:
            settings.save(self.root, {'view_parallel': 0, 'tripo': 'x'})
        self.assertEqual(len(raised.exception.problems), 2)
        self.assertFalse(settings.path(self.root).exists())
        with self.assertRaises(settings.SettingsError):
            settings.save(self.root, 'text')


# --------------------------------------------------------------------------------------------------------------------------- modes

class ModesTest(TempRoot):
    def test_constants_match_the_supervisor(self):
        import pipeline_supervisor
        self.assertEqual(modes.MODES, pipeline_supervisor.MODES)
        self.assertEqual(modes.AWAY_AFTER, pipeline_supervisor.AWAY_AFTER)
        self.assertEqual(modes.LOCK_OFFSET, pipeline_supervisor.LOCK_OFFSET)

    def test_write_mode_uses_the_supervisors_file_format(self):
        import pipeline_supervisor
        self.assertEqual(modes.read_mode(self.root)['mode'], 'auto')          # missing file = the supervisor default
        for preset, mode in modes.PRESETS.items():
            self.assertEqual(modes.write_mode(self.root, preset)['mode'], mode)
        self.assertEqual(modes.write_mode(self.root, 'pause')['mode'], 'pause')
        raw = json.loads((self.root / '.codex_jobs/_batch/supervisor_mode.json').read_text(encoding='utf-8'))
        self.assertEqual(set(raw) - {'pause_id'}, {'mode', 'since'})          # (pause_id: the pause identity of modes.py, review finding 5)
        sup = pipeline_supervisor.Supervisor(self.root)
        self.assertEqual(sup.mode(), 'pause')                                  # the supervisor reads what we wrote
        with self.assertRaises(modes.ModeError):
            modes.write_mode(self.root, 'turbo')
        self.assertEqual(sup.mode(), 'pause')

    def test_invalid_mode_file_reads_as_auto(self):
        (self.root / '.codex_jobs/_batch/supervisor_mode.json').write_text('{"mode": "banana"}', encoding='utf-8')
        self.assertEqual(modes.read_mode(self.root)['mode'], 'auto')

    def test_read_pause(self):
        self.assertIsNone(modes.read_pause(self.root))
        path = self.root / '.codex_jobs/_batch/PAUSE'
        path.write_text(json.dumps({'since': 's', 'reason': 'manual pause', 'scope': ['conversions']}), encoding='utf-8')
        pause = modes.read_pause(self.root)
        self.assertEqual({k: v for k, v in pause.items() if k != 'pause_id'}, {'since': 's', 'reason': 'manual pause', 'scope': ['conversions']})
        path.write_text(json.dumps({'since': 's', 'reason': 'old'}), encoding='utf-8')
        self.assertEqual(modes.read_pause(self.root)['scope'], ['conversions', 'views'])
        path.write_text('garbage', encoding='utf-8')
        self.assertEqual(modes.read_pause(self.root)['reason'], 'unreadable PAUSE file')

    def test_idle_seconds_prefers_a_fresh_presence_file(self):
        presence = self.root / 'presence.json'
        presence.write_text(json.dumps({'updated_unix': 1000.0, 'user_idle_seconds': 412.0}), encoding='utf-8')
        with mock.patch.object(modes, 'win_idle_seconds', return_value=7.0):
            self.assertEqual(modes.idle_seconds(1010.0, presence), (412.0, 'presence.json'))
            self.assertEqual(modes.idle_seconds(1100.0, presence), (7.0, 'GetLastInputInfo'))      # stale file
            self.assertEqual(modes.idle_seconds(1010.0, self.root / 'missing.json'), (7.0, 'GetLastInputInfo'))
        with mock.patch.object(modes, 'win_idle_seconds', return_value=None):
            self.assertEqual(modes.idle_seconds(1100.0, presence), (None, 'unknown'))

    def test_presence_file_defaults_follow_the_current_user_home(self):
        """The preview and supervisor start separately but must read one per-user presence file."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
            code = (
                'import json, sys; '
                'sys.path[:0] = sys.argv[1:]; '
                'import modes, orchestrator; '
                'print(json.dumps([str(modes.PRESENCE_FILE), str(orchestrator.PRESENCE_FILE)]))'
            )
            result = subprocess.run(
                [sys.executable, '-c', code, str(HERE), str(HERE.parent), str(TOOLS), str(TOOLS / 'tripo_pipeline')],
                env=env, capture_output=True, text=True, check=True,
            )
            expected = [str(home / '.claude' / 'presence.json')] * 2
            self.assertTrue(
                json.loads(result.stdout) == expected,
                'The preview and supervisor presence paths did not follow the current user home.',
            )

    def test_supervisor_running_probes_the_lock_without_disturbing_it(self):
        import pipeline_supervisor
        self.assertEqual(modes.supervisor_running(self.root), (False, ''))     # no lock file; nothing is created
        self.assertFalse((self.root / '.codex_jobs/_batch/supervisor.lock').exists())
        sup = pipeline_supervisor.Supervisor(self.root)
        handle = sup.acquire()
        try:
            self.assertEqual(modes.supervisor_running(self.root), (True, str(os.getpid())))
            self.assertEqual(modes.supervisor_running(self.root), (True, str(os.getpid())))   # the probe did not release the lock
            second = pipeline_supervisor.Supervisor(self.root)
            self.assertIsNone(second.acquire())
        finally:
            handle.close()
        self.assertEqual(modes.supervisor_running(self.root)[0], False)         # released: the probe lock is taken and dropped again
        again = pipeline_supervisor.Supervisor(self.root).acquire()
        self.assertIsNotNone(again)
        again.close()

    def test_snapshot(self):
        presence = self.root / 'presence.json'
        presence.write_text(json.dumps({'updated_unix': time.time(), 'user_idle_seconds': 600.0}), encoding='utf-8')
        snap = modes.snapshot(self.root, presence_file=presence)
        self.assertTrue(snap['away'])
        self.assertFalse(snap['supervisor_running'])
        self.assertIn('supervisor not running', snap['warning'])

    def test_monsters_only_blocks_characters_and_allows_monsters_fail_closed(self):
        import hashlib
        import monster_lane
        import paid_gate
        import pipeline_supervisor
        self.assertEqual(modes.MODES, paid_gate.MODES)
        self.assertEqual(modes.write_mode(self.root, 'monsters_only')['mode'], 'monsters-only')
        sup = pipeline_supervisor.Supervisor(self.root)
        self.assertEqual(sup.desired_pause(), (True, 'manual monsters-only'))
        # Before supervisor ticks: characters blocked, monsters open even while user is present
        self.assertIsNotNone(paid_gate.file_reason(self.root))
        self.assertIsNone(paid_gate.file_reason(self.root, monsters=True))
        self.assertTrue(monster_lane.gate(self.root, {}, idle=0.0, idle_known=True)['open'])
        # After supervisor writes its own reflection + PAUSE mirror: still blocked for characters, open for monsters
        batch = self.root / '.codex_jobs/_batch'
        want = {'since': '2026-12-27T15:00:00', 'reason': 'manual monsters-only', 'scope': ['conversions']}
        raw = (json.dumps(want, indent=2) + '\n').encode('utf-8')
        (batch / 'PAUSE').write_bytes(raw)
        own = dict(want, pid=99999, mirror=hashlib.sha256(raw).hexdigest())
        (batch / 'supervisor_pause.json').write_text(json.dumps(own, indent=2) + '\n', encoding='utf-8')
        self.assertIsNotNone(paid_gate.file_reason(self.root))
        self.assertIsNone(paid_gate.file_reason(self.root, monsters=True))
        self.assertTrue(monster_lane.gate(self.root, {}, idle=0.0, idle_known=True)['open'])
        # Independent foreign PAUSE must still fail closed for monsters too
        (batch / 'PAUSE').write_text(json.dumps({'since': '2026-12-27T15:01:00', 'reason': 'maintenance', 'scope': ['conversions']}) + '\n', encoding='utf-8')
        self.assertIsNotNone(paid_gate.file_reason(self.root, monsters=True))
        g = monster_lane.gate(self.root, {}, idle=0.0, idle_known=True)
        self.assertFalse(g['open'])
        self.assertEqual(g['code'], 'paused')


# ----------------------------------------------------------------------------------------------------------------------- convert list

class ConvertListTest(TempRoot):
    def sets_file(self, text):
        convert_list.list_path(self.root).write_text(text, encoding='utf-8', newline='')

    def stage(self, stage, set_id, job_id='aaa111', state='ready', modules=(('human_male', 'outfit'),), converted=()):
        job = self.root / stage / f'{set_id}--{job_id}'
        job.mkdir(parents=True)
        record = {'set': set_id, 'job_id': job_id, 'state': state, 'modules': [{'race_gender': r, 'module': m} for r, m in modules],
                  'module_conversion': {f'{r}/{m}': {} for r, m in converted}}
        (job / '.tripo-job.json').write_text(json.dumps(record), encoding='utf-8')
        for r, m in converted:
            out = self.root / 'models' / set_id / job_id / r / m / 'reduced'
            out.mkdir(parents=True)
            (out / 'manifest.json').write_text('{}', encoding='utf-8')
        return job

    def test_matches_follows_the_workers_semantics(self):
        pats = convert_list.parse('# comment\n\nnoble_outfit_*\n!noble_outfit_09_*\nexact_set\n  padded  \n # not a comment, a pattern\n')
        self.assertEqual(pats, ['noble_outfit_*', '!noble_outfit_09_*', 'exact_set', 'padded', '# not a comment, a pattern'])
        self.assertTrue(convert_list.matches('noble_outfit_01_x', pats))
        self.assertFalse(convert_list.matches('noble_outfit_09_x', pats))     # exclude wins
        self.assertTrue(convert_list.matches('exact_set', pats))
        self.assertFalse(convert_list.matches('exact_set_2', pats))
        self.assertFalse(convert_list.matches('unknown', pats))
        self.assertEqual(convert_list.status('noble_outfit_09_x', pats)['state'], 'excluded')
        self.assertEqual(convert_list.status('unknown', pats)['state'], 'unlisted')

    def test_matches_agrees_with_convert_queue_next_job(self):
        import convert_queue
        self.sets_file('good_set\n!bad_*\nbad_set\n')
        for set_id in ('good_set', 'bad_set', 'other_set'):
            self.stage('multiview_ready', set_id)
        with mock.patch.object(convert_queue, 'ROOT', self.root), mock.patch.object(convert_queue, 'LOCKS', self.root / 'locks'):
            job, owner = convert_queue.next_job(set(convert_list.patterns(self.root)))
        self.assertEqual(job.name.split('--')[0], 'good_set')
        self.assertEqual(sorted(j['set'] for j in convert_list.pending_jobs(self.root)), ['good_set'])
        self.assertEqual(sorted((j['set'], j['reason']) for j in convert_list.held_jobs(self.root)),
                         [('bad_set', 'excluded'), ('other_set', 'unlisted')])

    def races(self, *races):
        for race in races:
            (self.root / 'base_views' / race).mkdir(parents=True, exist_ok=True)
            (self.root / 'base_views' / race / 'palette.json').write_text('{}', encoding='utf-8')

    def test_add_sets_appends_exact_family_ids_idempotently_and_keeps_everything_else(self):
        """DESIGN_PHASE4.md I.6: `<set>`, `<set>_<race>` for every race with a palette.json and `<set>_gnome`; never a wildcard."""
        self.races('human_male', 'gnome_female')
        (self.root / 'base_views' / 'no_palette').mkdir(parents=True)
        original = '# header\nalpha_*\n\n!beta_*\n# tail comment\ngamma'
        self.sets_file(original)                                              # no trailing newline
        result = convert_list.add_sets(self.root, ['delta_01_x'])
        family = ['delta_01_x', 'delta_01_x_gnome_female', 'delta_01_x_human_male', 'delta_01_x_gnome']
        self.assertEqual(result['added'], family)
        text = convert_list.list_path(self.root).read_text(encoding='utf-8')
        self.assertEqual(text, original + '\n' + ''.join(f + '\n' for f in family))
        self.assertFalse(any('*' in line for line in family))
        again = convert_list.add_sets(self.root, ['delta_01_x', 'eps_02'])
        self.assertEqual(again['added'], ['eps_02', 'eps_02_gnome_female', 'eps_02_human_male', 'eps_02_gnome'])
        self.assertEqual(again['present'], family)
        pats = convert_list.patterns(self.root)
        self.assertTrue(convert_list.matches('delta_01_x_gnome', pats))         # the historical gnome-only job `<set>_gnome--<id>`
        self.assertTrue(convert_list.matches('delta_01_x_gnome_female', pats))
        self.assertFalse(convert_list.matches('delta_01_x_other', pats))         # no wildcard: an unrelated name never matches
        self.assertEqual(convert_list.add_sets(self.root, ['zeta'], extra=['zeta_legacy'])['added'][-1], 'zeta_legacy')

    def test_add_sets_keeps_crlf_creates_the_file_and_reports_excludes(self):
        self.assertEqual(convert_list.patterns(self.root), [])
        convert_list.add_sets(self.root, 'first_set')
        self.assertEqual(convert_list.list_path(self.root).read_text(encoding='utf-8'), 'first_set\n')
        self.sets_file('# h\r\n!blocked_*\r\n')
        result = convert_list.add_sets(self.root, ['blocked_set'])
        self.assertEqual(result['excluded'], {'blocked_set': ['!blocked_*']})
        self.assertEqual(convert_list.list_path(self.root).read_bytes(), b'# h\r\n!blocked_*\r\nblocked_set\r\n')
        self.assertFalse(convert_list.is_listed(self.root, 'blocked_set'))     # still excluded: only the user can lift the `!`

    def test_add_sets_rejects_bad_ids_with_the_approval_grammar(self):
        import serve
        self.assertEqual(convert_list.NAME.pattern, serve.NAME.pattern)        # ONE set-name grammar for approve and release (F3)
        for bad in ('', 'Has Space', '../x', 'a/b', '*', 'x*', '!x', '#x', '-x', 'a?b', '[a]'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                convert_list.add_sets(self.root, [bad])
        self.assertFalse(convert_list.list_path(self.root).exists())
        self.assertEqual(convert_list.add_sets(self.root, ['red-coat', 'Upper_1'])['added'], ['red-coat', 'Upper_1'])

    def test_add_sets_is_safe_under_concurrent_writers(self):
        self.races('human_male')
        self.sets_file('# x\n')
        threads = [threading.Thread(target=convert_list.add_sets, args=(self.root, [f'set_{i}'])) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        lines = convert_list.patterns(self.root)
        self.assertEqual(len(lines), 24)
        self.assertEqual(len(set(lines)), 24)

    def test_eligible_jobs_follow_the_workers_rules(self):
        """Review F20: work = a listed staged job under MAX_TRIES failures with a module nobody converts."""
        self.sets_file('s\n')
        self.stage('multiview_ready', 's')
        self.assertEqual([j['job'] for j in convert_list.eligible_jobs(self.root)], ['s--aaa111'])
        locks = self.root / '.codex_jobs/_batch/convert_locks'
        locks.mkdir(parents=True)
        (locks / 's--aaa111.fails').write_text(str(convert_list.MAX_TRIES))
        self.assertEqual(convert_list.eligible_jobs(self.root), [])            # stuck: the worker would only exit idle again
        self.assertFalse(services.has_work(self.root))
        (locks / 's--aaa111.fails').write_text('2')
        self.assertTrue(services.has_work(self.root))
        mod_locks = self.root / 'models/s/aaa111/.module_locks'
        mod_locks.mkdir(parents=True)
        (mod_locks / 'human_male__outfit.lock').write_text(str(os.getpid()))  # a live holder converts the only module
        self.assertEqual(convert_list.eligible_jobs(self.root), [])
        import convert_queue
        self.assertEqual(convert_list.MAX_TRIES, convert_queue.MAX_TRIES)

    def test_held_jobs_skip_converted_and_finished_jobs(self):
        self.sets_file('listed_set\n')
        self.stage('multiview_ready', 'held_set')
        self.stage('processing', 'held_done', state='converted')
        self.stage('processing', 'held_all_modules', converted=(('human_male', 'outfit'),))
        self.stage('processing', 'held_half', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')), converted=(('human_male', 'outfit'),))
        self.stage('multiview_ready', 'listed_set')
        broken = self.root / 'processing' / 'held_broken--zzz'
        broken.mkdir(parents=True)
        (broken / '.tripo-job.json').write_text('{oops', encoding='utf-8')
        held = convert_list.held_jobs(self.root)
        self.assertEqual(sorted(j['set'] for j in held), ['held_half', 'held_set'])
        self.assertEqual({j['stage'] for j in held}, {'processing', 'multiview_ready'})
        self.assertEqual([j['modules_left'] for j in held if j['set'] == 'held_half'], [1])
        convert_list.add_sets(self.root, ['held_set', 'held_half'])
        self.assertEqual(convert_list.held_jobs(self.root), [])                # Release
        self.assertEqual(sorted(j['set'] for j in convert_list.pending_jobs(self.root)), ['held_half', 'held_set', 'listed_set'])


# ------------------------------------------------------------------------------------------------------------- Run everything now estimate

class RunEstimateTest(TempRoot):
    """run_estimate.py: the modules / credits "Run everything now" would take, from the convert worker's own rules (read-only, temp roots)."""
    stage = ConvertListTest.stage
    sets_file = ConvertListTest.sets_file

    def setUp(self):
        super().setUp()
        import run_estimate
        self.est = run_estimate
        run_estimate.forget()
        self.addCleanup(run_estimate.forget)

    def credits_of(self, mode='off', tripo=None, hyper=871.5):
        return {'tripo': {'mode': mode, 'credits': tripo, 'checked_at': '2026-11-26T10:00:00+00:00' if tripo is not None else None},
                'hyper3d': {'credits': hyper, 'at': '2026-11-26T09:00:00+00:00'}}

    def fill(self):
        """Ready: 2 modules in s--aaa111 (multiview_ready) + 1 of 2 in t--bbb222 (processing) = 2 jobs, 3 modules."""
        self.sets_file('s\nt\n')
        self.stage('multiview_ready', 's', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')))
        self.stage('processing', 't', 'bbb222', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')), converted=(('human_male', 'outfit'),))

    def estimate(self, credits, **kw):
        self.est.forget(self.root)
        return self.est.get(self.root, credits, wait=True, **kw)

    def test_the_prices_are_read_not_invented(self):
        import convert_queue
        import monster_lane
        self.assertEqual(self.est.tripo_cost(), convert_queue.TRIPO_COST)
        self.assertEqual(self.est.hyper3d_cost(), 0.5)                                  # tools/hyper3d_pipeline/config.json expected_costs
        self.assertEqual(self.est.monster_cost(), monster_lane.CREDITS_PER_MODEL)
        self.assertEqual(self.est.TRIPO_RESERVE, 0)
        command = services.SERVICES['convert'].command(settings.defaults())
        self.assertNotIn('--reserve', command)                                          # the app starts the worker with convert_queue's default reserve

    def test_tripo_off_puts_every_module_on_hyper3d(self):
        self.fill()
        out = self.estimate(self.credits_of('off'))
        self.assertFalse(out['pending'])
        self.assertIsNone(out['error'])
        self.assertEqual((out['ready']['jobs'], out['ready']['modules']), (2, 3))
        self.assertEqual((out['ready']['tripo_modules'], out['ready']['hyper3d_modules']), (0, 3))
        self.assertEqual((out['ready']['tripo_credits'], out['ready']['hyper3d_credits'], out['ready']['credits']), (0, 1.5, 1.5))
        self.assertEqual((out['coming']['modules'], out['coming']['credits']), (0, 0))
        self.assertEqual(out['monsters'], {'queued': 0, 'failed_retryable': 0, 'credits': 0})
        self.assertEqual((out['total']['credits'], out['total']['hyper3d_credits'], out['total']['tripo_credits']), (1.5, 1.5, 0))
        self.assertEqual(out['balances']['hyper3d']['credits'], 871.5)
        self.assertEqual(out['balances']['hyper3d']['at'], '2026-11-26T09:00:00+00:00')
        self.assertTrue(out['computed_at'])
        self.assertEqual(out['costs']['hyper3d_per_module'], 0.5)

    def test_tripo_auto_with_a_partial_balance_splits_like_the_worker(self):
        self.fill()
        self.stage('processing_views', 's', 'ccc333', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')))
        out = self.estimate(self.credits_of('auto', tripo=60))          # (60 - 0) // 25 = 2 Tripo modules
        self.assertEqual((out['ready']['tripo_modules'], out['ready']['hyper3d_modules']), (2, 1))
        self.assertEqual((out['ready']['tripo_credits'], out['ready']['hyper3d_credits'], out['ready']['credits']), (50, 0.5, 50.5))
        self.assertEqual((out['coming']['modules'], out['coming']['tripo_modules'], out['coming']['hyper3d_modules']), (2, 0, 2))
        self.assertEqual(out['coming']['credits'], 1.0)                 # the ready modules took the Tripo credits first
        self.assertEqual((out['total']['tripo_credits'], out['total']['hyper3d_credits'], out['total']['credits']), (50, 1.5, 51.5))
        self.assertTrue(out['tripo_balance_known'])
        self.assertEqual(out['balances']['tripo']['credits'], 60)
        short = self.estimate(self.credits_of('auto', tripo=24))        # a verified shortfall: below one module -> Hyper3D for all of it
        self.assertEqual((short['ready']['tripo_modules'], short['total']['credits']), (0, 2.5))
        rich = self.estimate(self.credits_of('auto', tripo=1000))
        self.assertEqual((rich['ready']['tripo_modules'], rich['coming']['tripo_modules'], rich['total']['credits']), (3, 2, 125))

    def test_tripo_auto_with_an_unread_balance_says_so_and_gives_a_range(self):
        self.fill()
        out = self.estimate(self.credits_of('auto', tripo=None))
        self.assertFalse(out['tripo_balance_known'])
        self.assertIsNone(out['ready']['tripo_modules'])
        self.assertIsNone(out['total']['credits'])
        self.assertEqual((out['total']['min'], out['total']['max']), (1.5, 75))        # all Hyper3D .. all Tripo for 3 modules

    def test_tripo_pixal3d_puts_every_module_on_the_free_local_backend(self):
        self.fill()
        self.stage('processing_views', 's', 'ccc333', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')))
        out = self.estimate(self.credits_of('pixal3d', tripo=None, hyper=5))
        self.assertIsNone(out['error'])
        self.assertEqual(out['tripo_mode'], 'pixal3d')
        self.assertTrue(out['tripo_balance_known'])                                     # the Tripo balance is never needed
        seconds = self.est.pixal3d_seconds()
        self.assertEqual(seconds, 270)                                                  # no time_estimate_s in the config: the named constant
        self.assertEqual((out['ready']['tripo_modules'], out['ready']['hyper3d_modules'], out['ready']['pixal3d_modules']), (0, None, 3))
        self.assertEqual((out['coming']['modules'], out['coming']['pixal3d_modules']), (2, 2))
        self.assertEqual((out['ready']['credits'], out['coming']['credits'], out['total']['credits']), (0, 0, 0))
        self.assertEqual((out['total']['pixal3d_modules'], out['total']['pixal3d_seconds']), (5, 5 * seconds))
        self.assertEqual((out['costs']['pixal3d_per_module'], out['costs']['pixal3d_seconds_per_module']), (0, seconds))

    def test_tripo_pixal3d_colab_prices_every_module_in_compute_units_not_credits(self):
        self.fill()
        self.stage('processing_views', 's', 'ccc333', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')))
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config.json'
            with mock.patch.object(self.est, 'COLAB_CONFIG', config):
                self.assertEqual(self.est.colab_params(), {'seconds': 207, 'cu': 0.13, 'instances': 2})    # no config: the named constants
                config.write_text(json.dumps({'max_instances': 9}))
                settings.save(self.root, {'colab_max_instances': 3})                        # the Queue setting wins over the config file
                out = self.estimate(self.credits_of('pixal3d_colab', tripo=None, hyper=5))
                self.assertIsNone(out['error'])
                self.assertEqual(out['tripo_mode'], 'pixal3d_colab')
                self.assertTrue(out['tripo_balance_known'])                                 # no Tripo balance is needed
                self.assertEqual((out['ready']['modules'], out['ready']['tripo_modules'], out['ready']['hyper3d_modules'], out['ready']['pixal3d_modules']),
                                 (3, 0, None, 0))
                self.assertEqual((out['ready']['colab_modules'], out['ready']['colab_compute_units'], out['ready']['colab_seconds']), (3, 0.39, 207))
                self.assertEqual((out['coming']['colab_modules'], out['coming']['colab_compute_units'], out['coming']['colab_seconds']), (2, 0.26, 138))
                self.assertEqual((out['ready']['credits'], out['coming']['credits'], out['total']['credits']), (0, 0, 0))     # no Tripo / Hyper3D credits
                self.assertEqual((out['total']['colab_modules'], out['total']['colab_compute_units'], out['total']['colab_seconds']), (5, 0.65, 345))
                self.assertIn('not included', out['total']['colab_download'])               # the download time is unknown, and says so
                self.assertEqual((out['costs']['colab_cu_per_module'], out['costs']['colab_seconds_per_module'], out['costs']['colab_instances']),
                                 (0.13, 207, 3))
                settings.save(self.root, {'colab_max_instances': 1})
                self.assertEqual(self.est.get(self.root, self.credits_of('pixal3d_colab'), wait=True)['total']['colab_seconds'], 5 * 207)   # a change shows at once
                config.write_text(json.dumps({'max_instances': 0, 'cu_per_module': 0.2, 'time_estimate_s': 'soon'}))
                self.assertEqual(self.est.colab_params(), {'seconds': 207, 'cu': 0.2, 'instances': 2})     # unusable numbers fall back one by one
        other = self.estimate(self.credits_of('pixal3d', tripo=None, hyper=5))
        self.assertEqual((other['total']['colab_modules'], other['total']['colab_compute_units']), (0, None))      # other modes carry no Colab figures

    def test_pixal3d_time_comes_from_the_config_when_it_has_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config.json'
            with mock.patch.object(self.est, 'PIXAL3D_CONFIG', config):
                self.assertEqual(self.est.pixal3d_seconds(), 270)                       # missing file
                config.write_text(json.dumps({'time_estimate_s': 300}))
                self.assertEqual(self.est.pixal3d_seconds(), 300)
                config.write_text(json.dumps({'time_estimate_s': 'soon'}))
                self.assertEqual(self.est.pixal3d_seconds(), 270)

    def test_tripo_auto_pixal3d_sends_the_rest_to_pixal3d_not_hyper3d(self):
        self.fill()
        self.stage('processing_views', 's', 'ccc333', modules=(('human_male', 'outfit'), ('elf_male', 'outfit')))
        out = self.estimate(self.credits_of('auto_pixal3d', tripo=60))                  # 2 Tripo modules, then Pixal3D
        self.assertEqual((out['ready']['tripo_modules'], out['ready']['pixal3d_modules'], out['ready']['hyper3d_modules']), (2, 1, None))
        self.assertEqual((out['ready']['tripo_credits'], out['ready']['hyper3d_credits'], out['ready']['credits']), (50, 0, 50))
        self.assertEqual((out['coming']['tripo_modules'], out['coming']['pixal3d_modules'], out['coming']['credits']), (0, 2, 0))
        self.assertEqual((out['total']['tripo_credits'], out['total']['credits'], out['total']['pixal3d_modules']), (50, 50, 3))
        self.assertTrue(out['tripo_balance_known'])
        self.assertEqual(out['balances']['tripo']['credits'], 60)
        short = self.estimate(self.credits_of('auto_pixal3d', tripo=24))
        self.assertEqual((short['ready']['tripo_modules'], short['total']['credits'], short['total']['pixal3d_modules']), (0, 0, 5))
        unread = self.estimate(self.credits_of('auto_pixal3d', tripo=None))
        self.assertFalse(unread['tripo_balance_known'])
        self.assertIsNone(unread['ready']['pixal3d_modules'])
        self.assertIsNone(unread['total']['pixal3d_modules'])
        self.assertEqual((unread['total']['min'], unread['total']['max']), (0, 125))     # all Pixal3D (free) .. all Tripo for 5 modules

    def test_an_excluded_or_unlisted_set_is_not_counted(self):
        self.sets_file('s\nx*\n!x_blocked\n')
        self.stage('multiview_ready', 's')
        self.stage('multiview_ready', 'x_blocked', 'ddd444')
        self.stage('multiview_ready', 'unlisted', 'eee555')
        self.stage('processing_views', 'x_blocked', 'fff666')
        self.stage('processing_views', 'unlisted', 'ggg777')
        out = self.estimate(self.credits_of('off'))
        self.assertEqual((out['ready']['jobs'], out['ready']['modules']), (1, 1))
        self.assertEqual((out['coming']['jobs'], out['coming']['modules']), (0, 0))

    def test_a_job_at_max_tries_is_not_ready(self):
        self.fill()
        locks = self.root / '.codex_jobs/_batch/convert_locks'
        locks.mkdir(parents=True)
        (locks / 's--aaa111.fails').write_text(str(convert_list.MAX_TRIES))
        (locks / 't--bbb222.fails').write_text(str(convert_list.MAX_TRIES - 1))
        out = self.estimate(self.credits_of('off'))
        self.assertEqual((out['ready']['jobs'], out['ready']['modules']), (1, 1))      # t: its one unconverted module; s is stuck

    def test_coming_modules_are_the_listed_jobs_still_getting_views(self):
        self.sets_file('s\n')
        self.stage('processing_views', 's', 'aaa111', modules=(('human_male', 'outfit'), ('elf_male', 'outfit'), ('orc_male', 'outfit')))
        self.stage('processing_views', 's', 'bbb222', modules=(('human_male', 'outfit'),), converted=(('human_male', 'outfit'),))
        out = self.estimate(self.credits_of('off'))
        self.assertEqual((out['ready']['jobs'], out['ready']['modules']), (0, 0))
        self.assertEqual((out['coming']['jobs'], out['coming']['modules'], out['coming']['hyper3d_credits']), (1, 3, 1.5))
        self.assertEqual(out['total']['credits'], 1.5)
        self.assertEqual([j['job'] for j in convert_list.coming_jobs(self.root)], ['s--aaa111'])

    def test_monster_tasks_are_priced_per_queued_wanted_task(self):
        import monster_lane
        q = monster_lane.queue(self.root)
        ids = {}
        for name in ('Ogre/1', 'Ogre/2', 'Troll/1', 'Troll/2', 'Imp/1'):
            monster, variant = name.split('/')
            ids[name], _created = q.enqueue_once(monster_lane.LANE, f'k:{name}', f'monster:{name}', 'convert',
                                                 {'monster': monster, 'variant': variant, 'frozen_sha': name}, priority=4, max_attempts=1)
        q.fail_queued(ids['Troll/1'], 'boom')
        q.fail_queued(ids['Troll/2'], 'boom')

        def check(_root, task):
            name = task['set_name'].removeprefix('monster:')
            return {'wanted': name not in ('Ogre/2', 'Troll/2'), 'why': None, 'damaged': name == 'Imp/1'}
        self.sets_file('')
        with mock.patch.object(monster_lane, 'task_check', check):
            out = self.estimate(self.credits_of('off'))
        # queued and wanted: Ogre/1 (Ogre/2 is not wanted any more, Imp/1 is damaged); failed and retryable: Troll/1 (needs Retry, not priced)
        self.assertEqual(out['monsters'], {'queued': 1, 'failed_retryable': 1, 'credits': monster_lane.CREDITS_PER_MODEL})
        self.assertEqual(out['total']['credits'], monster_lane.CREDITS_PER_MODEL)
        self.assertEqual(out['total']['hyper3d_credits'], monster_lane.CREDITS_PER_MODEL)

    def test_get_never_blocks_and_serves_the_cache_with_a_background_refresh(self):
        self.fill()
        gate, started = threading.Event(), threading.Event()
        real = self.est.scan

        def slow(root):
            started.set()
            gate.wait(10)
            return real(root)
        with mock.patch.object(self.est, 'scan', slow):
            first = self.est.get(self.root, self.credits_of('off'))
            self.assertTrue(first['pending'])                                               # answered at once, the scan runs in the background
            self.assertTrue(started.wait(5))
            self.assertTrue(self.est.get(self.root, self.credits_of('off'))['pending'])      # still running: no second scan, no waiting
            gate.set()
            self.wait_for(lambda: not self.est.get(self.root, self.credits_of('off'))['pending'], what='the scan')
            served = self.est.get(self.root, self.credits_of('off'))
            self.assertEqual(served['ready']['modules'], 3)
            self.assertFalse(served['stale'])
            gate.clear()
            started.clear()
            stale = self.est.get(self.root, self.credits_of('off'), ttl=0.0)               # older than the TTL: the old answer, marked, + a new scan
            self.assertTrue(stale['stale'])
            self.assertEqual(stale['ready']['modules'], 3)
            self.assertTrue(started.wait(5))
            gate.set()
            self.wait_for(lambda: not self.est.get(self.root, self.credits_of('off'), ttl=3600.0)['stale'], what='the refresh')

    def test_the_balance_in_the_answer_is_always_the_current_one(self):
        self.fill()
        self.estimate(self.credits_of('off'))
        out = self.est.get(self.root, self.credits_of('auto', tripo=50, hyper=10))         # same cached scan, other setting and balances
        self.assertEqual((out['tripo_mode'], out['ready']['tripo_modules'], out['balances']['hyper3d']['credits']), ('auto', 2, 10))

    def test_an_error_is_a_field_not_an_exception(self):
        self.fill()
        with mock.patch.object(convert_list, 'eligible_jobs', side_effect=RuntimeError('disk gone')):
            out = self.estimate(self.credits_of('off'))
        self.assertIn('disk gone', out['error'])
        self.assertIsNone(out['ready'])
        self.assertEqual(out['coming']['modules'], 0)                                       # the other parts survive
        with mock.patch.object(self.est, 'scan', side_effect=ValueError('whole scan')):
            out = self.estimate(self.credits_of('off'))
        self.assertIn('whole scan', out['error'])
        self.assertFalse(out['pending'])

    def test_the_scan_writes_nothing(self):
        self.fill()
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*'))
        stamps = {p: p.stat().st_mtime_ns for p in self.root.rglob('*') if p.is_file()}
        self.estimate(self.credits_of('auto', tripo=100))
        self.assertEqual(sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*')), before)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.root.rglob('*') if p.is_file()}, stamps)


# ----------------------------------------------------------------------------------------------------------------------- credits

class CreditsTest(TempRoot):
    def submission(self, rel, balances, mtime=None):
        path = self.root / rel / 'studio_submission.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'balances': balances}), encoding='utf-8')
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def test_tripo_state_off_and_cached(self):
        state = credits.tripo_state(self.root)
        self.assertEqual(state['mode'], 'off')
        self.assertEqual(state['text'], 'off (no credits this month)')
        self.assertIsNone(state['credits'])

    def test_tripo_state_words_every_mode(self):
        texts = {}
        for mode in settings.TRIPO_MODES:
            settings.save(self.root, {'tripo': mode})
            state = credits.tripo_state(self.root)
            self.assertEqual(state['mode'], mode)
            texts[mode] = state['text']
        self.assertEqual(texts, {'off': 'off (no credits this month)', 'auto': 'on (Tripo first, then Hyper3D)',
                                 'pixal3d': 'Pixal3D only (local, free; Tripo is not used)', 'auto_pixal3d': 'on (Tripo first, then Pixal3D)',
                                 'pixal3d_colab': 'Pixal3D on Colab (L4, uses compute units)',
                                 'formy3d': 'Formy3D (Tripo3D H3.1 Standard)'})

    def test_check_tripo_runs_node_only_when_nothing_uses_the_profile(self):
        calls = []

        def run(root):
            calls.append(root)
            return 0, 'log noise\n{"credits": 123}\n', ''
        job = self.spawn('convert_job')
        busy = credits.check_tripo(self.root, run=run)
        self.assertEqual(busy['status'], 'busy')
        self.assertIn('convert_job.py', busy['message'])
        self.assertEqual(calls, [])                                            # never started the check while a conversion runs
        self.assertFalse(credits.cache_path(self.root).exists())
        job.kill()
        job.wait(10)
        self.wait_for(lambda: not self.running('convert_job'))
        result = credits.check_tripo(self.root, run=run, now=1_700_000_000)
        self.assertEqual((result['status'], result['credits']), ('ok', 123))
        self.assertEqual(len(calls), 1)
        cached = json.loads(credits.cache_path(self.root).read_text(encoding='utf-8'))['tripo']
        self.assertEqual((cached['credits'], cached['ok']), (123, True))
        state = credits.tripo_state(self.root)
        self.assertEqual((state['credits'], state['checked_at']), (123, cached['checked_at']))

    def test_check_tripo_failures_keep_the_last_good_balance(self):
        credits.check_tripo(self.root, run=lambda r: (0, '{"credits": 50}', ''))
        failed = credits.check_tripo(self.root, run=lambda r: (1, 'no json here', 'browser profile locked'))
        self.assertEqual(failed['status'], 'error')
        self.assertIn('browser profile locked', failed['message'])
        state = credits.tripo_state(self.root)
        self.assertEqual((state['credits'], state['ok']), (50, False))

        def explode(root):
            raise OSError('node missing')
        self.assertEqual(credits.check_tripo(self.root, run=explode)['status'], 'error')

    def test_hyper3d_picks_the_newest_balance_across_models_and_extra_roots(self):
        extra = self.root / 'monsters' / 'pipeline'
        old, new = 1_700_000_000, 1_700_100_000
        self.submission('models/s1/j1/human_male/outfit',
                        [{'stage': 'a', 'credits': 900, 'at': '2026-11-01T10:00:00+00:00'}, {'stage': 'b', 'credits': 880.5, 'at': '2026-11-02T10:00:00+00:00'}], old)
        self.submission('models/s2/j2/elf_male/outfit', [{'stage': 'c', 'credits': 700, 'at': '2026-11-03T09:00:00.123456+00:00'}], old + 10)
        self.submission('models/s3/j3/elf_male/outfit', [{'stage': 'x'}, {'credits': 'n/a', 'at': '2026-12-01T00:00:00+00:00'}], old + 20)
        (self.root / 'models/s4/j4/dwarf/outfit').mkdir(parents=True)
        (self.root / 'models/s4/j4/dwarf/outfit/studio_submission.json').write_text('{broken', encoding='utf-8')
        self.submission('models/s5/j5/dwarf_male/outfit/too/deep', [{'credits': 1, 'at': '2026-12-31T00:00:00+00:00'}], new)    # beyond the depth limit
        self.submission('monsters/pipeline/Goblin/models/1/hyper3d', [{'stage': 'm', 'credits': 650, 'at': '2026-11-10T08:00:00+00:00'}], new)
        state = credits.hyper3d_state(self.root, [extra])
        self.assertEqual((state['credits'], state['at'], state['stage']), (650, '2026-11-10T08:00:00+00:00', 'm'))
        self.assertTrue(state['source'].endswith('studio_submission.json'))
        cached = json.loads(credits.cache_path(self.root).read_text(encoding='utf-8'))['hyper3d']
        self.assertEqual(cached['best']['credits'], 650)
        self.assertEqual(credits.hyper3d_state(self.root, [], scan=False)['credits'], 650)

    def test_hyper3d_none_when_no_submission_has_a_balance(self):
        self.assertEqual(credits.hyper3d_state(self.root, [])['credits'], None)
        self.submission('models/s/j/r/m', [])
        self.assertIsNone(credits.hyper3d_state(self.root, [])['credits'])

    def test_hyper3d_rescan_reads_only_changed_files(self):
        def entry(credits_, day, stage='s'):
            return {'credits': credits_, 'at': f'2026-11-{day:02d}T00:00:00+00:00', 'stage': stage}

        def stamp(day):
            return credits._parse_time(f'2026-11-{day:02d}T00:00:00+00:00') + 5      # a file is written just after its newest balance
        self.submission('models/a/j/r/m', [entry(500, 1)], stamp(1))
        self.submission('models/b/j/r/m', [entry(600, 2)], stamp(2))
        reads = []
        real = credits._best_balance
        with mock.patch.object(credits, '_best_balance', side_effect=lambda p: reads.append(p.parent.parent.parent.parent.name) or real(p)):
            self.assertEqual(credits.hyper3d_state(self.root, [])['credits'], 600)
            self.assertGreaterEqual(len(reads), 1)
            reads.clear()
            self.assertEqual(credits.hyper3d_state(self.root, [])['credits'], 600)
            self.assertEqual(reads, [])                                        # nothing changed: no file is read
            self.submission('models/c/j/r/m', [entry(550, 3)], stamp(3))
            state = credits.hyper3d_state(self.root, [])
            self.assertEqual(reads, ['c'])                                     # only the new file
            self.assertEqual(state['credits'], 550)                            # newest by time, not the highest number
            reads.clear()
            self.submission('models/b/j/r/m', [entry(600, 2), entry(400, 9, 't')], stamp(9))
            self.assertEqual(credits.hyper3d_state(self.root, [])['credits'], 400)   # an updated file is read again
            self.assertEqual(reads, ['b'])

    def test_hyper3d_first_scan_stops_at_files_older_than_the_best_balance(self):
        base = 1_700_000_000
        for i in range(6):
            self.submission(f'models/s{i}/j/r/m', [{'credits': 100 + i, 'at': f'2026-11-0{i + 1}T00:00:00+00:00', 'stage': 's'}], base + i * 86400)
        reads = []
        real = credits._best_balance
        with mock.patch.object(credits, '_best_balance', side_effect=lambda p: reads.append(p) or real(p)):
            self.assertEqual(credits.hyper3d_state(self.root, [])['credits'], 105)
        self.assertLess(len(reads), 6)

    def test_snapshot(self):
        snap = credits.snapshot(self.root, [])
        self.assertEqual(set(snap), {'tripo', 'hyper3d'})


# --------------------------------------------------------------------------------------------------------------------------- services

class ServicesTest(TempRoot):
    def tick(self, now=None, holds=False, **overrides):
        """services.tick; the conversion-hold events (I.1, tested on their own) are dropped unless `holds`."""
        result = services.tick(self.root, {**settings.load(self.root), **overrides} if overrides else None, now=now)
        if not holds:
            result['events'] = [e for e in result['events'] if 'conversion hold' not in e]
        return result

    def rec(self, name):
        return services.read_record(self.root, name)

    def settle(self, **overrides):
        """Tick until every enabled service runs (the convert worker starts only after the supervisor's first tick, I.1); returns the events.
        Then one more tick, so the hold release / adoption events are behind us."""
        cfg = {**settings.load(self.root), **overrides}
        events = []
        end = time.monotonic() + 20
        while time.monotonic() < end:
            events += self.tick(**overrides)['events']
            if all(self.running(n) for n, on in cfg['services'].items() if on):
                break
            time.sleep(0.2)
        else:
            self.fail('services did not settle')
        time.sleep(0.2)
        events += self.tick(**overrides)['events']
        return events

    def test_commands_follow_the_settings(self):
        cfg = settings.load(self.root)
        sup = services.SERVICES['supervisor'].command(cfg)
        self.assertEqual(sup[1:], ['-X', 'utf8', '-u', 'tools/pipeline_supervisor.py', 'run'])
        self.assertEqual(services.SERVICES['views'].command({**cfg, 'view_parallel': 5})[1:],
                         ['-u', 'tools/view_batch.py', 'run', '--parallel', '5'])
        convert = services.SERVICES['convert'].command(cfg)
        self.assertEqual(convert[1:], ['-X', 'utf8', '-u', 'tools/convert_queue.py', '--sets-file', '.codex_jobs/_batch/convert_sets.txt',
                                       '--worker', '1', '--no-tripo'])
        base = ['-X', 'utf8', '-u', 'tools/convert_queue.py', '--sets-file', '.codex_jobs/_batch/convert_sets.txt', '--worker', '1']
        for mode, flags in (('off', ['--no-tripo']), ('auto', []), ('pixal3d', ['--backend', 'pixal3d']),
                            ('auto_pixal3d', ['--fallback', 'pixal3d']), ('pixal3d_colab', ['--backend', 'pixal3d_colab'])):
            self.assertEqual(services.SERVICES['convert'].command({**cfg, 'tripo': mode})[1:], base + flags, mode)
        self.assertNotIn('--no-tripo', services.SERVICES['convert'].command({**cfg, 'tripo': 'auto'}))

    def test_command_differs_compares_the_backend_flags_of_every_mode(self):
        convert = services.SERVICES['convert']
        cfg = settings.load(self.root)
        cmdlines = {mode: convert.command({**cfg, 'tripo': mode}) for mode in settings.TRIPO_MODES}
        for running in settings.TRIPO_MODES:
            for saved in settings.TRIPO_MODES:
                self.assertEqual(services._tripo_differs(convert, {**cfg, 'tripo': saved}, cmdlines[running]), running != saved, (running, saved))
        self.assertIsNone(services._tripo_differs(convert, cfg, None))                  # no command line known (not running)
        self.assertIsNone(services._tripo_differs(services.SERVICES['views'], cfg, cmdlines['off']))
        self.assertEqual(services.backend_flags(['x', '--backend=pixal3d', '--worker', '1']), ['--backend', 'pixal3d'])   # argparse's `=` form
        self.assertFalse(services._tripo_differs(convert, {**cfg, 'tripo': 'pixal3d'}, cmdlines['pixal3d'] + ['--poll', '60']))   # other flags are not backend policy
        self.assertTrue(services._tripo_differs(convert, {**cfg, 'tripo': 'pixal3d_colab'}, cmdlines['pixal3d']))      # pixal3d -> pixal3d_colab restarts the worker
        self.assertTrue(services._tripo_differs(convert, {**cfg, 'tripo': 'pixal3d'}, cmdlines['pixal3d_colab']))
        self.assertEqual(services.backend_flags(cmdlines['pixal3d_colab']), ['--backend', 'pixal3d_colab'])

    def test_the_colab_manager_is_the_fourth_service_off_by_default(self):
        colab = services.SERVICES['colab']
        self.assertEqual(list(services.SERVICES), ['supervisor', 'views', 'convert', 'colab'])
        self.assertEqual((colab.script, colab.subcommand, colab.events_log, colab.log_stems, colab.lock_file),
                         ('tools/pixal3d_colab_pipeline/colab_manager.py', 'run', 'colab_events.log', ('colab_win',), 'colab_manager.lock'))
        cfg = settings.load(self.root)
        self.assertEqual(colab.command(cfg)[1:], ['-X', 'utf8', '-u', 'tools/pixal3d_colab_pipeline/colab_manager.py', 'run'])
        self.assertEqual(colab.command({**cfg, 'tripo': 'pixal3d_colab'}), colab.command(cfg))   # the manager reads the backend setting itself
        status = services.status_one(self.root, colab, cfg)
        self.assertEqual((status['name'], status['enabled'], status['state'], status['command_differs']), ('colab', False, 'stopped', None))
        self.assertFalse(services.status_one(self.root, colab, {'services': {'supervisor': True}, 'tripo': 'off', 'view_parallel': 8})['enabled'])   # a missing flag = its default
        with self.assertRaises(services.ServiceError):
            services.Service('other', 'tools/x.py').command(cfg)

    def test_identify_matches_only_this_checkouts_colab_manager_run(self):
        colab, py = services.SERVICES['colab'], sys.executable
        root = str(self.root)
        cwd = root
        self.assertEqual(services.identify(root, colab, [py, '-X', 'utf8', '-u', 'tools/pixal3d_colab_pipeline/colab_manager.py', 'run'], cwd), 'match')
        for cmd in ([py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'stop-instances'],       # the one-shot ops are not the daemon
                    [py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'status'],
                    [py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'build-cache'],
                    [py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'run', '--help'],
                    [py, '-m', 'colab_manager', 'run'],
                    [py, 'tools/pixal3d_colab_pipeline/colab_backend.py', 'run']):
            self.assertIsNone(services.identify(root, colab, cmd, cwd), cmd)
        self.assertIsNone(services.identify(root, colab, [py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'run'], str(self.root.parent)))   # another checkout
        self.assertEqual(services.identify(root, colab, [py, 'tools/pixal3d_colab_pipeline/colab_manager.py', 'run'], None), 'unverified')

    def test_a_disabled_colab_service_is_never_started_and_an_enabled_one_is_adopted_or_started(self):
        events = self.tick(services={'supervisor': False, 'views': False, 'convert': False})['events']
        self.assertEqual(events, [])
        self.assertEqual(self.running('colab'), [])
        events = self.tick(services={'supervisor': False, 'views': False, 'convert': False, 'colab': True})['events']
        self.assertTrue(any(e.startswith('colab: started pid') for e in events), events)       # no supervisor tick needed (unlike the convert worker)
        self.wait_for(lambda: self.running('colab'), what='the colab manager to run')
        self.assertEqual(json.loads((self.root / '.codex_jobs/_app/fake_colab_manager.args').read_text()), ['run'])
        self.assertTrue((self.root / '.codex_jobs/_batch/colab_win.out.log').exists())
        self.assertEqual(services.status(self.root, settings={**settings.load(self.root), 'services': {'colab': True}})['services']['colab']['state'], 'running')
        self.assertEqual(self.tick(services={'supervisor': False, 'views': False, 'convert': False, 'colab': True})['events'], [])   # once only

    def test_the_colab_manager_is_asked_to_leave_first_and_terminated_only_after_the_grace(self):
        self.spawn('colab')
        self.tick(services={'supervisor': False, 'views': False, 'convert': False, 'colab': True})
        cfg = {**settings.load(self.root), 'services': {'colab': True}}
        out = services.stop(self.root, 'colab', wait=0.3, settings=cfg)
        self.assertEqual((out['ok'], out['pending']), (True, True), out)                    # the fake ignores colab_manager.stop: still pending
        self.assertTrue(services.colab_stop_path(self.root).exists())                       # the graceful request
        self.assertEqual(len(self.running('colab')), 1)
        self.assertEqual(out['status']['state'], 'stopping')
        rec = self.rec('colab')
        inst = self.running('colab')[0]
        gone, note = services._colab_stop_step(self.root, services.SERVICES['colab'], inst, rec, rec['stop_requested'] + 5)
        self.assertFalse(gone)                                                                # inside the grace
        self.assertIn('waiting', note)
        gone, note = services._colab_stop_step(self.root, services.SERVICES['colab'], inst, rec, rec['stop_requested'] + services.COLAB_STOP_GRACE + 1)
        self.assertTrue(gone)                                                                 # past the grace: terminated by its verified handle
        self.wait_for(lambda: not self.running('colab'), what='the manager to be terminated')
        self.assertFalse(services.colab_stop_path(self.root).exists())
        stale = services.colab_stop_path(self.root)
        stale.write_text('old')
        with mock.patch.object(services.subprocess, 'Popen', mock.Mock(side_effect=OSError('no spawn'))):
            with self.assertRaises(OSError):
                services._spawn(self.root, services.SERVICES['colab'], settings.load(self.root))
        self.assertFalse(stale.exists())                                                      # a stale stop request never reaches a new manager

    def test_stopping_the_colab_service_stops_only_the_manager_process(self):
        self.spawn('colab')
        self.tick(services={'supervisor': False, 'views': False, 'convert': False, 'colab': True})
        self.assertEqual(len(self.running('colab')), 1)
        with mock.patch.object(services, 'COLAB_STOP_GRACE', 0.0):                           # no grace: the fake does not know the stop file
            out = services.stop(self.root, 'colab', wait=10.0, settings={**settings.load(self.root), 'services': {'colab': True}})
        self.assertEqual((out['ok'], out['pending']), (True, False), out)
        self.assertFalse(services.colab_stop_path(self.root).exists())
        self.assertIn('Colab runtimes keep running', out['message'])
        self.assertEqual(self.running('colab'), [])
        self.assertTrue(self.rec('colab')['user_stopped'])
        self.tick(services={'supervisor': False, 'views': False, 'convert': False, 'colab': True})
        self.assertEqual(self.running('colab'), [])                                         # a deliberate stop is not restarted

    def test_spawn_is_detached_with_utf8_and_appended_logs(self):
        seen = {}

        class FakePopen:
            pid = os.getpid()

            def __init__(self, cmd, **kwargs):
                seen.update(kwargs, cmd=cmd)

        with mock.patch.object(services.subprocess, 'Popen', FakePopen):
            inst = services._spawn(self.root, services.SERVICES['views'], settings.load(self.root))
        self.assertEqual(seen['cwd'], str(self.root))
        self.assertEqual(seen['env']['PYTHONUTF8'], '1')
        if os.name == 'nt':
            self.assertEqual(seen['creationflags'], 0x00000200 | 0x08000000)   # own hidden console, not DETACHED_PROCESS (no empty terminal tabs)
        self.assertEqual(seen['stdout'].name, str(self.root / '.codex_jobs/_batch/views_win.out.log'))
        self.assertEqual(seen['stderr'].name, str(self.root / '.codex_jobs/_batch/views_win.err.log'))
        self.assertEqual(inst['cmdline'][-2:], ['--parallel', '8'])
        with mock.patch.object(services.subprocess, 'Popen', FakePopen):
            services._spawn(self.root, services.SERVICES['views'], settings.load(self.root))
        self.assertEqual((self.root / '.codex_jobs/_batch/views_win.out.log').read_text(encoding='utf-8').count('preview app starts'), 2)

    def test_adopts_a_hand_started_service_and_never_starts_a_second(self):
        popen = self.spawn('supervisor')
        events = self.tick()['events']
        self.assertIn(f'supervisor: adopted pid {popen.pid}', events)
        rec = self.rec('supervisor')
        self.assertEqual((rec['pid'], rec['adopted'], rec['running']), (popen.pid, True, True))
        self.assertAlmostEqual(rec['create_time'], psutil.Process(popen.pid).create_time(), delta=1.5)
        self.assertIn('pipeline_supervisor.py', ' '.join(rec['cmdline']))
        self.assertEqual(len(self.running('supervisor')), 1)
        self.tick()
        self.assertEqual([i['pid'] for i in self.running('supervisor')], [popen.pid])
        status = services.status(self.root)['services']['supervisor']
        self.assertEqual((status['state'], status['pid'], status['adopted']), ('running', popen.pid, True))
        self.assertGreaterEqual(status['uptime'], 0)

    def test_starts_missing_enabled_services_detached_and_only_once(self):
        result = self.tick()
        started = sorted(e.split(':')[0] for e in result['events'] if ': started' in e)
        self.assertEqual(started, ['supervisor', 'views'])                         # the convert worker waits for the supervisor's first tick
        self.assertTrue(any(e.startswith('convert: waiting for the supervisor') for e in result['events']), result['events'])
        self.assertTrue(services.read_hold(self.root))                              # no supervisor ran: conversions are held (I.1)
        self.assertEqual(self.running('convert'), [])
        self.assertEqual(services.status(self.root)['services']['convert']['state'], 'waiting')
        self.wait_for(lambda: services.supervisor_tick(self.root), what='the supervisor tick')
        events = self.tick()['events']
        self.assertTrue(any(e.startswith('convert: started') for e in events), events)
        for name in ('supervisor', 'views', 'convert'):
            self.wait_for(lambda n=name: self.running(n), what=f'{name} to run')
            self.assertEqual(len(self.running(name)), 1)
            rec = self.rec(name)
            self.assertFalse(rec['adopted'])
            self.assertTrue((self.root / f'.codex_jobs/_batch/{name}_win.out.log').exists())
        args = json.loads((self.root / '.codex_jobs/_app/fake_view_batch.args').read_text())
        self.assertEqual(args, ['run', '--parallel', '8'])
        convert_args = json.loads((self.root / '.codex_jobs/_app/fake_convert_queue.args').read_text())
        self.assertIn('--no-tripo', convert_args)
        self.wait_for(lambda: services.read_hold(self.root) is None or self.tick() and services.read_hold(self.root) is None,
                      what='the hold to be released after the supervisor ticked')
        self.assertEqual(self.tick()['events'], [])                                   # next pass: nothing to do
        for name in ('supervisor', 'views', 'convert'):
            self.assertEqual(len(self.running(name)), 1)
            self.assertEqual(services.status(self.root)['services'][name]['state'], 'running')

    def test_a_disabled_service_is_not_started_but_a_running_one_is_left_alone(self):
        self.tick(services={'supervisor': True, 'views': False, 'convert': False})
        self.wait_for(lambda: self.running('supervisor'))
        self.assertEqual(self.running('views'), [])
        self.assertEqual(services.status(self.root)['services']['views']['state'], 'stopped')
        self.spawn('views')
        self.tick(services={'supervisor': True, 'views': False, 'convert': False})
        self.assertEqual(len(self.running('views')), 1)

    def test_processes_of_other_roots_and_lookalikes_are_ignored(self):
        other = Path(tempfile.mkdtemp(prefix='v2p4_other_')).resolve()
        try:
            script = other / 'tools' / 'view_batch.py'
            script.parent.mkdir(parents=True)
            script.write_text(FAKE, encoding='utf-8')
            popen = subprocess.Popen([sys.executable, 'tools/view_batch.py', 'run'], cwd=str(other), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.popens.append(popen)
            lookalike = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'view_batch.py', 'run'], cwd=str(self.root))
            self.popens.append(lookalike)
            time.sleep(0.7)
            self.assertEqual(self.running('views'), [])
            self.assertEqual(services.scan(other, ['views'])['views'][0]['pid'], popen.pid)
            # `run` is required: a service script started with another sub-command is not the service
            plain = subprocess.Popen([sys.executable, 'tools/view_batch.py', 'status'], cwd=str(self.root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.popens.append(plain)
            time.sleep(0.7)
            self.assertEqual(self.running('views'), [])
            # convert workers other than 1 belong to the user
            w2 = subprocess.Popen([sys.executable, 'tools/convert_queue.py', '--sets-file', 'x', '--worker', '2'], cwd=str(self.root),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.popens.append(w2)
            time.sleep(0.7)
            self.assertEqual(self.running('convert'), [])
        finally:
            for popen in self.popens:
                popen.kill()
            shutil.rmtree(other, ignore_errors=True)

    def test_duplicate_instances_are_an_error_and_nothing_is_touched(self):
        settings.save(self.root, VIEWS_ONLY)
        first, second = self.spawn('views'), self.spawn('views')
        self.wait_for(lambda: len(self.running('views')) == 2)
        result = self.tick()
        self.assertTrue(any('2 instances run' in e for e in result['events']))
        status = services.status(self.root)
        self.assertEqual(status['services']['views']['state'], 'duplicate')
        self.assertEqual(len(status['services']['views']['duplicates']), 2)
        self.assertTrue(any('views' in e for e in status['errors']))
        self.assertEqual({i['pid'] for i in self.running('views')}, {first.pid, second.pid})   # neither was killed
        self.assertEqual(self.tick()['events'], [e for e in self.tick()['events'] if 'views' not in e])   # no repeated event for the same pids
        with self.assertRaises(services.ServiceError):
            services.stop(self.root, 'views')
        with self.assertRaises(services.ServiceError):
            services.start(self.root, 'views')
        self.assertEqual(len(self.running('views')), 2)
        second.kill()
        second.wait(10)
        self.wait_for(lambda: len(self.running('views')) == 1)
        self.tick()
        self.assertEqual(services.status(self.root)['services']['views']['state'], 'running')

    def test_stop_supervisor_uses_its_stop_command_and_is_not_restarted(self):
        popen = self.spawn('supervisor')
        self.tick()
        result = services.stop(self.root, 'supervisor', wait=10)
        self.assertTrue(result['ok'])
        self.assertFalse(result['pending'])
        self.assertEqual(self.running('supervisor'), [])
        popen.wait(10)
        self.assertEqual(result['status']['state'], 'stopped')
        self.assertTrue(self.rec('supervisor')['user_stopped'])
        self.assertEqual([e for e in self.tick(now=time.time() + 100000)['events'] if e.startswith('supervisor')], [])   # a deliberate stop is never auto-restarted
        self.assertEqual(self.running('supervisor'), [])
        status = services.start(self.root, 'supervisor')
        self.assertEqual(status['state'], 'running')
        self.assertFalse(status['adopted'])
        self.wait_for(lambda: self.running('supervisor'))

    def test_restart_supervisor(self):
        popen = self.spawn('supervisor')
        self.tick()
        result = services.restart(self.root, 'supervisor', wait=10)
        self.assertEqual(result['status']['state'], 'running')
        self.assertNotEqual(result['status']['pid'], popen.pid)
        self.wait_for(lambda: len(self.running('supervisor')) == 1)
        self.assertFalse(self.rec('supervisor')['user_stopped'])

    def test_supervisor_restart_puts_the_pause_file_back(self):
        pause = self.root / '.codex_jobs/_batch/PAUSE'
        pause.write_text('{"since": "s", "reason": "manual pause-conversions", "scope": ["conversions"]}\n', encoding='utf-8')
        self.spawn('supervisor')
        self.tick()
        result = services.restart(self.root, 'supervisor', wait=10)
        self.assertEqual(result['status']['state'], 'running')
        self.assertTrue(pause.exists())                                                 # the fake removed it on exit; the manager restored it
        self.assertEqual(json.loads(pause.read_text(encoding='utf-8'))['reason'], 'manual pause-conversions')
        self.assertNotIn('pause_backup', self.rec('supervisor'))
        services.stop(self.root, 'supervisor', wait=10)                                 # a plain stop leaves the supervisor's own cleanup alone
        self.assertFalse(pause.exists())

    def test_stop_views_by_pid_after_rechecking_the_process(self):
        settings.save(self.root, VIEWS_ONLY)
        popen = self.spawn('views')
        self.tick()
        inst = self.running('views')[0]
        with self.assertRaises(services.ServiceError):                              # another create time = another process: refuse
            services._terminate(self.root, services.SERVICES['views'], {**inst, 'create_time': inst['create_time'] - 100})
        self.assertEqual(len(self.running('views')), 1)
        result = services.stop(self.root, 'views')
        self.assertFalse(result['pending'])
        self.assertEqual(self.running('views'), [])
        popen.wait(10)
        self.assertEqual(self.tick()['events'], [])
        self.assertEqual(self.running('views'), [])
        self.assertEqual(services.status(self.root)['services']['views']['state'], 'stopped')

    def test_stop_of_a_service_that_is_not_running_blocks_the_auto_start(self):
        result = services.stop(self.root, 'views')
        self.assertIn('not running', result['message'])
        self.assertEqual(self.tick(services={'supervisor': False, 'views': True, 'convert': False})['events'], [])
        self.assertEqual(self.running('views'), [])

    def stop_file(self, worker=1):
        path = self.root / f'.codex_jobs/_batch/convert_worker{worker}.stop'
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def test_convert_stop_is_graceful_while_a_conversion_runs(self):
        """I.2: the stop names the worker process; the worker acknowledges (.stopping), finishes its job and exits. Never killed."""
        settings.save(self.root, CONVERT_ONLY)
        worker, job = self.spawn('convert'), self.spawn('convert_job')
        self.tick()
        self.assertEqual(services.status(self.root, deep=True)['convert_jobs'][0]['pid'], job.pid)
        with self.assertRaisesRegex(services.ServiceError, 'convert_job.py is running'):
            services.stop(self.root, 'convert', force=True)
        self.assertIsNone(self.stop_file())
        self.ctl('convert_queue', {'busy': True})                                    # it acknowledges, then finishes the job in flight
        result = services.stop(self.root, 'convert', wait=1.0, request=7)
        self.assertTrue(result['pending'])
        self.assertIn('acknowledged', result['message'])
        stop = self.stop_file()
        self.assertEqual((stop['pid'], stop['request']), (worker.pid, 7))
        self.assertAlmostEqual(stop['create_time'], psutil.Process(worker.pid).create_time(), delta=1.5)
        self.assertTrue((self.root / '.codex_jobs/_batch/convert_worker1.stopping').exists())
        self.assertEqual(result['status']['state'], 'stopping')
        self.assertTrue(result['status']['stop_pending'])
        for _ in range(3):
            self.tick()                                                                # re-evaluated, never killed on a timeout
        self.assertEqual(len(self.running('convert')), 1)
        self.assertEqual(len(self.running('convert_job')), 1)
        self.ctl('convert_queue', {})                                                  # the job (finish + offload) is done: it exits
        self.wait_for(lambda: not self.running('convert'), what='the worker to exit through its stop file')
        worker.wait(10)
        events = self.tick(now=time.time())['events']
        self.assertIn('convert: stopped', events)
        self.assertTrue(self.rec('convert')['user_stopped'])
        self.assertEqual(self.tick()['events'], [])
        self.assertEqual(self.running('convert'), [])
        self.assertIsNone(self.stop_file())
        self.assertFalse((self.root / '.codex_jobs/_batch/convert_worker.stop').exists())   # the old shared marker is never written

    def test_a_convert_stop_never_kills_on_timeout(self):
        """Review F6: a timeout is no proof of an old worker; a worker that has not acknowledged keeps running and the stop stays pending."""
        settings.save(self.root, CONVERT_ONLY)
        worker = self.spawn('convert')
        self.ctl('convert_queue', {'ignore_stop': True})                              # (a busy worker that has not reached its loop top yet)
        self.tick()
        result = services.stop(self.root, 'convert', wait=0.6)
        self.assertTrue(result['pending'])
        self.assertIn('acknowledge', result['message'])
        for _ in range(3):
            self.tick(now=time.time() + 3600)
        self.assertEqual([i['pid'] for i in self.running('convert')], [worker.pid])
        self.assertEqual(services.status(self.root)['services']['convert']['state'], 'stopping')
        self.ctl('convert_queue', {})
        self.wait_for(lambda: not self.running('convert'), what='the worker to honour the stop')
        self.assertIn('convert: stopped', self.tick()['events'])

    def test_a_stop_for_worker_1_is_never_taken_by_worker_2(self):
        settings.save(self.root, CONVERT_ONLY)
        w1 = self.spawn('convert')
        w2 = subprocess.Popen([sys.executable, 'tools/convert_queue.py', '--sets-file', 'x', '--worker', '2'], cwd=str(self.root),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.popens.append(w2)
        self.ctl('convert_queue', {'busy': True})
        self.tick()
        self.assertEqual([i['pid'] for i in self.running('convert')], [w1.pid])        # worker 2 is the user's own
        result = services.stop(self.root, 'convert', wait=1.0)
        self.assertTrue(result['pending'])
        self.assertEqual(self.stop_file()['pid'], w1.pid)
        self.assertIsNone(self.stop_file(2))
        self.ctl('convert_queue', {})
        self.wait_for(lambda: not self.running('convert'), what='worker 1 to exit')
        time.sleep(0.5)
        self.assertIsNone(w2.poll())                                                   # worker 2 keeps running

    def test_a_legacy_worker_is_stopped_only_while_it_sleeps(self):
        """I.2 legacy rule: no stop support -> stopped through its verified handle only when no convert_job.py runs and its last event since it
        started is PAUSED / IDLE / LOW DISK after its last CONVERT."""
        settings.save(self.root, CONVERT_ONLY)
        events_log = self.root / '.codex_jobs/_batch/convert_events.log'
        old = self.spawn('convert')
        self.ctl('convert_queue', {'ignore_stop': True})                               # it never reads a stop file
        script = self.root / 'tools/convert_queue.py'
        os.utime(script, (time.time() + 600, time.time() + 600))                       # it runs code older than the current file
        self.assertTrue(services.legacy_worker(self.root, self.running('convert')[0]))
        self.tick()

        def event(text):
            with open(events_log, 'a', encoding='utf-8') as handle:
                handle.write(f'{datetime.now():%m-%d %H:%M:%S} {text}\n')
        event('CONVERT s--abc123')
        result = services.stop(self.root, 'convert', wait=0.5)
        self.assertTrue(result['pending'])
        self.assertIn('sleeps', result['message'])
        event('[w2] PAUSED (PAUSE file); not starting conversions')                   # another worker's line does not count
        self.tick()
        self.assertEqual(len(self.running('convert')), 1)
        job = self.spawn('convert_job')
        event('PAUSED (PAUSE file); not starting conversions')
        self.tick()
        self.assertEqual(len(self.running('convert')), 1)                             # a convert_job.py runs: not touched
        self.assertIn('convert_job.py', services.status(self.root)['services']['convert']['message'])
        job.kill()
        job.wait(10)
        self.wait_for(lambda: not self.running('convert_job'))
        events = self.tick()['events']
        self.assertTrue(any('asleep' in e for e in events), events)
        old.wait(10)
        self.assertEqual(self.running('convert'), [])
        self.assertTrue(self.rec('convert')['user_stopped'])

    def test_convert_restart_waits_for_the_conversion_then_restarts(self):
        settings.save(self.root, CONVERT_ONLY)
        self.spawn('convert')
        job = self.spawn('convert_job')
        self.ctl('convert_queue', {'busy': True})
        self.tick()
        result = services.restart(self.root, 'convert', wait=0.5)
        self.assertTrue(result['pending'])
        self.ctl('convert_queue', {})
        self.wait_for(lambda: not self.running('convert'), what='worker exit')
        self.tick()
        self.wait_for(lambda: self.running('convert'), what='restart by the next tick')
        self.assertFalse(self.rec('convert')['user_stopped'])
        self.assertIn(job.pid, [i['pid'] for i in self.running('convert_job')])

    def test_a_stale_per_worker_stop_file_is_removed(self):
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait(10)
        path = self.root / '.codex_jobs/_batch/convert_worker1.stop'
        path.write_text(json.dumps({'pid': dead.pid, 'create_time': 1.0, 'request': 1, 'time': 'x'}), encoding='utf-8')
        (self.root / '.codex_jobs/_batch/convert_worker1.stopping').write_text(json.dumps({'pid': dead.pid}), encoding='utf-8')
        self.tick(services={'supervisor': False, 'views': False, 'convert': False})
        self.assertFalse(path.exists())
        self.assertFalse((self.root / '.codex_jobs/_batch/convert_worker1.stopping').exists())

    def test_crash_restart_backoff_then_hold(self):
        self.settle()
        for name in ('supervisor', 'views', 'convert'):
            self.wait_for(lambda n=name: self.running(n))
        t0 = time.time()
        self.kill('views')
        events = self.tick(now=t0)['events']
        self.assertTrue(any(e.startswith('views: exited unexpectedly; restart in 60 s') for e in events), events)
        status = services.status(self.root, now=t0)['services']['views']
        self.assertEqual((status['state'], status['restart_in'], status['fails']), ('crashed', 60, 1))
        self.assertEqual(self.tick(now=t0 + 30)['events'], [])                          # too early
        self.assertEqual(self.running('views'), [])
        events = self.tick(now=t0 + 61)['events']
        self.assertTrue(any('views: started' in e for e in events), events)
        self.wait_for(lambda: self.running('views'))
        self.kill('views')                                                              # second quick failure
        events = self.tick(now=t0 + 62)['events']
        self.assertTrue(any('restart in 300 s' in e for e in events), events)
        self.assertEqual(self.tick(now=t0 + 200)['events'], [])
        self.assertTrue(any('views: started' in e for e in self.tick(now=t0 + 363)['events']))
        self.wait_for(lambda: self.running('views'))
        self.kill('views')                                                              # third failure: held
        events = self.tick(now=t0 + 364)['events']
        self.assertTrue(any('held after 3 failures' in e for e in events), events)
        status = services.status(self.root, now=t0 + 364)['services']['views']
        self.assertEqual(status['state'], 'held')
        self.assertIn('restart failed 3 times', status['error'])
        self.assertEqual(self.tick(now=t0 + 100000)['events'], [])                      # never again by itself
        self.assertEqual(self.running('views'), [])
        started = services.start(self.root, 'views')                                    # the Start button clears the hold
        self.assertEqual(started['state'], 'running')
        self.assertEqual((started['fails'], started['error']), (0, None))
        self.wait_for(lambda: self.running('views'))
        self.assertEqual(self.rec('views')['held'], False)

    def test_a_clean_exit_counts_as_a_failure_for_non_convert_services(self):
        self.tick()
        self.wait_for(lambda: self.running('views'))
        self.ctl('view_batch', {'exit_after': 0.0, 'code': 0})
        self.wait_for(lambda: not self.running('views'), what='clean exit')
        events = self.tick(now=time.time())['events']
        self.assertTrue(any('views: exited unexpectedly' in e for e in events), events)

    def test_a_stable_run_resets_the_failure_count(self):
        self.tick()
        self.wait_for(lambda: self.running('views'))
        t0 = time.time()
        self.kill('views')
        self.tick(now=t0)
        self.tick(now=t0 + 61)
        self.wait_for(lambda: self.running('views'))
        self.assertEqual(self.rec('views')['fails'], 1)
        self.tick(now=t0 + 61 + services.STABLE_AFTER + 5)
        self.assertEqual((self.rec('views')['fails'], self.rec('views')['error']), (0, None))

    def test_the_convert_worker_idle_exit_restarts_only_when_work_appears(self):
        self.settle()
        self.wait_for(lambda: self.running('convert'))
        self.ctl('convert_queue', {'exit_after': 0.0, 'code': 0, 'idle_exit': True})
        self.wait_for(lambda: not self.running('convert'), what='idle exit')
        events = self.tick(now=time.time())['events']
        self.assertIn('convert: exited (idle, nothing staged)', events)
        status = services.status(self.root)['services']['convert']
        self.assertEqual((status['state'], status['fails']), ('idle', 0))
        self.ctl('convert_queue', {})
        self.assertEqual(self.tick()['events'], [])                                      # still nothing staged: stays down
        self.assertEqual(self.running('convert'), [])
        job = self.root / 'multiview_ready' / 'new_set--abc123'
        job.mkdir(parents=True)
        (job / '.tripo-job.json').write_text(json.dumps({'set': 'new_set', 'job_id': 'abc123', 'state': 'ready',
                                                          'modules': [{'race_gender': 'human_male', 'module': 'outfit'}]}), encoding='utf-8')
        self.assertEqual(self.tick()['events'], [])                                      # staged but not in the convert list: held, no start
        convert_list.add_sets(self.root, ['new_set'])
        events = self.tick()['events']
        self.assertTrue(any('convert: started' in e and 'work appeared' in e for e in events), events)
        self.wait_for(lambda: self.running('convert'))

    def test_a_stale_stop_file_is_removed_when_nothing_runs(self):
        stop = self.root / '.codex_jobs/_batch/convert_worker.stop'
        stop.write_text('old', encoding='utf-8')
        self.tick(services={'supervisor': False, 'views': False, 'convert': False})
        self.assertFalse(stop.exists())

    def test_start_refuses_when_running_and_a_spawn_failure_counts_as_a_failure(self):
        self.spawn('views')
        with self.assertRaisesRegex(services.ServiceError, 'already running'):
            services.start(self.root, 'views')
        with self.assertRaises(services.ServiceError):
            services.start(self.root, 'nope')
        self.kill('views')
        with mock.patch.object(services, '_spawn', side_effect=OSError('no python')):
            events = self.tick(services={'supervisor': False, 'views': True, 'convert': False})['events']
            self.assertTrue(any('views: exited unexpectedly' in e for e in events) or any('could not start' in e for e in events), events)
            with self.assertRaisesRegex(services.ServiceError, 'could not start'):
                services.start(self.root, 'views')

    def test_status_shows_the_last_log_lines_and_the_last_error(self):
        batch = self.root / '.codex_jobs/_batch'
        (batch / 'views_win.out.log').write_text('\n'.join(f'line {i}' for i in range(50)) + '\n', encoding='utf-8')
        (batch / 'views_win.err.log').write_text('Traceback\nValueError: boom\n', encoding='utf-8')
        (batch / 'events.log').write_text('10:00 DONE x ok\n', encoding='utf-8')
        status = services.status(self.root, lines=5)['services']['views']
        self.assertEqual(status['logs']['out'], [f'line {i}' for i in range(45, 50)])
        self.assertEqual(status['logs']['err'][-1], 'ValueError: boom')
        self.assertEqual(status['logs']['events'], ['10:00 DONE x ok'])
        self.assertEqual(status['logs']['out_file'], 'views_win.out.log')
        legacy = batch / 'view_batch_win8.out.log'                                      # an adopted hand-started runner logs elsewhere: the newest wins
        legacy.write_text('legacy line\n', encoding='utf-8')
        os.utime(legacy, (time.time() + 50, time.time() + 50))
        self.assertEqual(services.status(self.root, lines=5)['services']['views']['logs']['out'], ['legacy line'])
        self.tick(services={'supervisor': False, 'views': True, 'convert': False})
        self.wait_for(lambda: self.running('views'))
        self.kill('views')
        self.tick(now=time.time())
        self.assertIn('ValueError: boom', services.status(self.root)['services']['views']['error'])

    def test_a_reused_pid_is_not_a_running_service(self):
        services.write_record(self.root, 'views', {'pid': os.getpid(), 'create_time': time.time() - 99999, 'running': True, 'adopted': False})
        self.assertEqual(services.status(self.root)['services']['views']['state'], 'stopped')

    def test_scan_scopes_convert_job_to_the_root(self):
        self.assertEqual(services.convert_job_running(self.root), [])
        job = self.spawn('convert_job')
        self.assertEqual([i['pid'] for i in services.convert_job_running(self.root)], [job.pid])
        other = Path(tempfile.mkdtemp(prefix='v2p4_other_')).resolve()
        try:
            self.assertEqual(services.convert_job_running(other), [])
        finally:
            shutil.rmtree(other, ignore_errors=True)


# --------------------------------------------------------------------------- supervisor claim lock (DESIGN_PHASE4 D) and convert stop file

class SupervisorClaimLockTest(unittest.TestCase):
    def setUp(self):
        import test_pipeline_supervisor as tps
        import pipeline_supervisor as ps
        self.tps, self.ps = tps, ps
        self.root = Path(tempfile.mkdtemp(prefix='v2p4_sup_')).resolve()
        for race in tps.RACES:
            tps.png(self.root / 'base_views' / race / 'front.png')
        (self.root / '.codex_jobs' / '_batch' / 'tasks').mkdir(parents=True)
        (self.root / '.codex_jobs' / '_batch' / 'status').mkdir(parents=True)
        tps.write(self.root / '.codex_jobs' / '_batch' / 'briefs' / 'rules.txt', 'rules')
        tps.write(self.root / '.codex_jobs' / '_batch' / 'advance.json', {'sets': [
            {'pattern': 'ragged_outfit_*', 'extra_file': '.codex_jobs/_batch/briefs/rules.txt', 'views_priority': 2}]})
        for race in tps.RACES:
            tps.make_front(self.root, race=race)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def make_sup(self, observe):
        tps = self.tps
        sup = tps.make_sup(self.root)
        inner = sup.run_cmd

        def run(command, timeout=900):
            command_text = ' '.join(str(c) for c in command)
            if ' claim ' in command_text:
                observe(sup)
            return inner(command, timeout)
        run.of = inner.of
        sup.run_cmd = run
        return sup

    def test_gate1_holds_the_set_lock_from_before_the_first_move_until_claim_returns(self):
        from claim_lock import ClaimBusy, claim_lock
        seen = {}

        def observe(sup):
            seen['approved_exists'] = (self.root / 'approved' / self.tps.SET).is_dir()
            seen['env'] = sup.environment().get('IMAGETO3D_CLAIM_LOCK_HELD')
            try:
                with claim_lock(self.root, self.tps.SET):
                    seen['busy'] = False
            except ClaimBusy:
                seen['busy'] = True

        sup = self.make_sup(observe)
        real_rename = Path.rename
        moves = []

        def watching_rename(path, target):
            if 'concepts' in str(path) and 'approved' in str(target):
                try:
                    with claim_lock(self.root, self.tps.SET):
                        moves.append('unlocked')
                except ClaimBusy:
                    moves.append('locked')
            return real_rename(path, target)

        with mock.patch.object(Path, 'rename', watching_rename):
            sup.advance()
        self.assertEqual(moves, ['locked', 'locked'])                  # both race folders moved while the lock was held
        self.assertTrue(seen['approved_exists'] and seen['busy'])      # still held while the claim child runs
        self.assertEqual(seen['env'], self.tps.SET)                    # the child is told its caller holds the lock
        self.assertIsNone(sup.claim_held)
        self.assertNotIn('IMAGETO3D_CLAIM_LOCK_HELD', sup.environment())
        with claim_lock(self.root, self.tps.SET):                      # released after the claim returned
            pass
        self.assertEqual(len(sup.run_cmd.of('add-views')), 1)
        self.assertTrue(self.ps.read_json(sup.state_file)['sets'][self.tps.SET]['views_added'])

    def test_a_busy_claim_lock_leaves_the_folders_in_concepts_for_the_next_pass(self):
        from claim_lock import claim_lock
        sup = self.make_sup(lambda s: None)
        with mock.patch.object(self.ps, 'CLAIM_LOCK_WAIT', 0.2):
            with claim_lock(self.root, self.tps.SET):                  # the preview app is unapproving this set
                sup.advance()
                self.assertTrue((self.root / 'concepts' / self.tps.SET / 'dwarf_male').is_dir())
                self.assertFalse((self.root / 'approved' / self.tps.SET).exists())
                self.assertFalse(sup.run_cmd.of('claim'))
                self.assertIsNone(sup.claim_held)
            text = (self.root / '.codex_jobs/_batch/events.log').read_text(encoding='utf-8')
            self.assertIn('claim lock busy', text)
            sup.advance()                                              # free again: the next pass claims
        self.assertTrue(sup.run_cmd.of('claim'))
        self.assertTrue(self.ps.read_json(sup.state_file)['sets'][self.tps.SET]['views_added'])

    def test_the_claim_child_skips_its_own_lock_only_when_told(self):
        """workflow.claim waits for the lock unless IMAGETO3D_CLAIM_LOCK_HELD names this set (the supervisor holds it)."""
        import workflow
        from claim_lock import claim_lock
        calls = []
        with mock.patch.object(workflow, '_claim_locked', side_effect=lambda root, name, base: calls.append(name) or {'path': 'x'}):
            with claim_lock(self.root, 'some_set'):
                with mock.patch.dict(os.environ, {'IMAGETO3D_CLAIM_LOCK_HELD': 'some_set'}):
                    self.assertEqual(workflow.claim(self.root, 'some_set'), {'path': 'x'})
                self.assertEqual(calls, ['some_set'])
                with mock.patch.dict(os.environ, {'IMAGETO3D_CLAIM_LOCK_HELD': 'another_set'}), \
                        mock.patch.object(workflow, 'claim_lock', side_effect=RuntimeError('would take the lock')):
                    with self.assertRaisesRegex(RuntimeError, 'would take the lock'):
                        workflow.claim(self.root, 'some_set')


class ConvertQueueStopFileTest(unittest.TestCase):
    def setUp(self):
        import convert_queue
        self.cq = convert_queue
        self.real_nap = convert_queue.nap
        self.root = Path(tempfile.mkdtemp(prefix='v2p4_cq_')).resolve()
        batch = self.root / '.codex_jobs' / '_batch'
        batch.mkdir(parents=True)
        self.stop = batch / 'convert_worker.stop'
        self.patches = [mock.patch.object(convert_queue, 'ROOT', self.root), mock.patch.object(convert_queue, 'EVENTS', batch / 'convert_events.log'),
                        mock.patch.object(convert_queue, 'LOCKS', batch / 'convert_locks'), mock.patch.object(convert_queue, 'PAUSE', batch / 'PAUSE'),
                        mock.patch.object(convert_queue, 'STOP_FILE', self.stop), mock.patch.object(convert_queue, 'MIN_FREE', 0),
                        mock.patch.object(convert_queue, 'nap', lambda seconds: None),
                        mock.patch.object(convert_queue.portable, 'process_running', lambda pattern: pattern.startswith('view_batch'))]
        self.finished = []
        self.patches.append(mock.patch.object(convert_queue, 'finish', lambda name=None: self.finished.append(name)))
        for patch in self.patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.addCleanup(shutil.rmtree, self.root, True)

    def events(self):
        path = self.root / '.codex_jobs/_batch/convert_events.log'
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else []

    def test_stop_file_makes_an_idle_worker_exit_through_finish(self):
        self.stop.write_text('stale', encoding='utf-8')               # left from before the worker started: removed, no exit
        calls = []

        def next_job(sets):
            calls.append(not self.stop.exists())                        # first call: the stale file is already gone
            if len(calls) == 1:
                self.stop.write_text('stop now', encoding='utf-8')     # the app asks for a stop while the worker waits for jobs
            return None, False

        with mock.patch.object(self.cq, 'next_job', next_job):
            self.cq.main(['--sets', 'x', '--poll', '1', '--no-tripo'])
        self.assertEqual(calls, [True])
        self.assertFalse(self.stop.exists())
        self.assertTrue(any(line.endswith('STOP requested; exiting') for line in self.events()), self.events())
        self.assertEqual(self.finished, [None])                         # finish() ran like the idle exit

    def test_stop_during_a_conversion_is_honoured_before_the_next_job(self):
        taken = []

        def next_job(sets):
            taken.append(1)
            return self.root / 'processing' / 'set_a--abc', True

        def convert(job, args):
            self.stop.write_text('x', encoding='utf-8')               # requested while the job converts: it finishes first
            return 0

        with mock.patch.object(self.cq, 'next_job', next_job), mock.patch.object(self.cq, 'convert', convert), \
                mock.patch.object(self.cq, 'release', lambda name: None):
            self.cq.main(['--sets', 'x', '--no-tripo'])
        self.assertEqual(len(taken), 1)                                 # no second job was taken
        events = self.events()
        self.assertTrue(any('CONVERTED set_a--abc' in line for line in events), events)
        self.assertTrue(events[-1].endswith('STOP requested; exiting'))
        self.assertFalse(self.stop.exists())
        self.assertEqual(self.finished, ['set_a--abc', None])

    def test_stop_file_is_checked_while_paused(self):
        (self.root / '.codex_jobs/_batch/PAUSE').write_text('{}', encoding='utf-8')
        naps = []

        def nap(seconds):
            naps.append(seconds)
            self.stop.write_text('x', encoding='utf-8')

        with mock.patch.object(self.cq, 'nap', nap), mock.patch.object(self.cq, 'next_job', side_effect=AssertionError('took a job')):
            self.cq.main(['--sets', 'x', '--no-tripo'])
        self.assertEqual(len(naps), 1)
        self.assertTrue(any('PAUSED' in line for line in self.events()))
        self.assertTrue(self.events()[-1].endswith('STOP requested; exiting'))

    def test_nap_wakes_for_a_stop_request(self):
        self.stop.write_text('x', encoding='utf-8')
        started = time.time()
        self.real_nap(30)                                              # returns at once: the stop file is there
        self.assertLess(time.time() - started, 2)
        self.stop.unlink()
        started = time.time()
        with mock.patch.object(self.cq, 'STOP_NAP', 0.1):
            self.real_nap(0.3)
        self.assertGreaterEqual(time.time() - started, 0.25)


class ColabStatusTest(TempRoot):
    """colab_status.py: the Queue tab's Colab section reads `.codex_jobs/_batch/colab_status.json` (written by the manager) without ever failing."""

    def setUp(self):
        super().setUp()
        import colab_status
        self.cs = colab_status

    def write(self, data, raw=None):
        self.cs.status_path(self.root).write_text(raw if raw is not None else json.dumps(data), encoding='utf-8')

    def full(self, now):
        def iso(ago):
            return datetime.fromtimestamp(now - ago).isoformat(timespec='seconds')
        return {'updated_at': iso(5), 'pid': 4321, 'mode': 'active', 'paused_reason': None, 'balance': 594.2, 'rate_hourly': 2.33, 'cu_reserve': 50,
                'instances': [{'name': 'p3dc-1', 'gpu': 'L4', 'state': 'busy', 'qid': 'magic_leather_08__abc123def456__dwarf_male__body_armor__s42',
                               'since': iso(600), 'heartbeat_at': iso(20), 'jobs_done': 3},
                              {'name': 'p3dc-2', 'gpu': 'L4', 'state': 'idle', 'qid': None, 'since': iso(900), 'heartbeat_at': iso(400), 'jobs_done': 0},
                              {'name': 'p3dc-3', 'gpu': 'L4', 'state': 'stopping', 'heartbeat_at': iso(900), 'jobs_done': 1}],
                'backlog': {'staged': 0, 'queued': 4, 'generating': 1, 'generated': 2, 'downloading': 1, 'failed': 1},
                'downloads': {'active': [{'qid': 'a__b__c__d__s1', 'bytes': 13250000, 'total': 53000000}, {'qid': 'x', 'bytes': 5}],
                              'window': '01:00-07:00', 'bwlimit': '500k', 'enabled': False, 'waiting': 2},
                'setting': 'pixal3d_colab', 'max_instances': 32, 'orphans': ['old__q', 7],
                'capacity_backoff_until': iso(-90),
                'events': [{'at': iso(i), 'event': 'SUBMIT', 'detail': f'module {i}'} for i in range(15, 0, -1)]}

    def test_a_missing_file_says_the_manager_never_ran(self):
        out = self.cs.read(self.root)
        self.assertEqual((out['file'], out['manager'], out['error'], out['instances'], out['updated_at']), ('missing', 'not running', None, [], None))
        self.assertEqual(out['backlog'], {k: 0 for k in self.cs.BACKLOG_KEYS})
        self.assertFalse(self.cs.view(self.root, {}, settings.defaults())['show'])                      # no file and the service is off: no section
        self.assertTrue(self.cs.view(self.root, {}, {**settings.defaults(), 'services': {'colab': True}})['show'])   # the service is enabled: shown

    def test_corrupt_or_partial_files_never_raise(self):
        for raw in ('{"updated_at": "2026-11-26T1', '[1, 2]', '', 'null', '\x00\x01'):
            self.write(None, raw=raw)
            out = self.cs.read(self.root)
            self.assertEqual((out['file'], out['manager']), ('corrupt', 'not running'), raw)
            self.assertTrue(out['error'])
            self.assertTrue(self.cs.view(self.root, {}, settings.defaults())['show'])                  # a file exists: shown, with the error
        now = time.time()
        # wrong types everywhere: every field is dropped to None / 0 / [] and the rest survives
        self.write({'updated_at': datetime.fromtimestamp(now - 3).isoformat(), 'mode': 5, 'balance': 'lots', 'rate_hourly': True, 'instances': 'two',
                    'backlog': {'queued': '4', 'generating': 2, 'failed': -1}, 'downloads': {'active': [None, 'x', {'qid': 'q', 'bytes': 'a', 'total': 0}], 'window': 7},
                    'events': ['x', {'event': 'START'}], 'capacity_backoff_until': 'soon', 'pid': 'x'})
        out = self.cs.read(self.root, now)
        self.assertEqual((out['file'], out['manager']), ('ok', 'running'))
        self.assertEqual((out['mode'], out['balance'], out['rate_hourly'], out['instances'], out['pid']), ('5', None, None, [], None))
        self.assertEqual(out['backlog'], {'staged': 0, 'queued': 0, 'generating': 2, 'generated': 0, 'downloading': 0, 'failed': 0})
        self.assertEqual(out['downloads']['active'], [{'qid': 'q', 'bytes': None, 'total': None, 'percent': None}])
        self.assertEqual((out['downloads']['window'], out['capacity_backoff_s']), ('7', None))
        self.assertEqual([(e['event'], e['detail']) for e in out['events']], [('START', None)])
        self.write({'instances': [None, 3, {'name': 'p3dc-9'}]})                                          # no updated_at at all: not a running manager
        out = self.cs.read(self.root, now)
        self.assertEqual((out['manager'], out['age_s']), ('stale', None))
        self.assertEqual([(i['name'], i['state'], i['stale'], i['module']) for i in out['instances']], [('p3dc-9', 'unknown', True, None)])

    def test_a_full_status_is_normalised_with_ages_and_the_stale_flags(self):
        now = time.time()
        self.write(self.full(now))
        out = self.cs.read(self.root, now)
        self.assertEqual((out['file'], out['manager'], out['mode'], out['pid']), ('ok', 'running', 'active', 4321))
        self.assertEqual((out['balance'], out['rate_hourly'], out['cu_reserve']), (594.2, 2.33, 50))
        self.assertEqual(out['backlog'], {'staged': 0, 'queued': 4, 'generating': 1, 'generated': 2, 'downloading': 1, 'failed': 1})
        busy, idle, stopping = out['instances']
        self.assertEqual((busy['module'], busy['set'], busy['stale'], busy['jobs_done']), ('dwarf_male/body_armor', 'magic_leather_08', False, 3))
        self.assertAlmostEqual(busy['heartbeat_age_s'], 20, delta=2)
        self.assertEqual((idle['stale'], stopping['stale']), (True, False))                               # 400 s without a heartbeat is stale; a stopping runtime is quiet on purpose
        self.assertEqual([(d['qid'], d['percent']) for d in out['downloads']['active']], [('a__b__c__d__s1', 25.0), ('x', None)])
        self.assertEqual((out['downloads']['window'], out['downloads']['bwlimit']), ('01:00-07:00', '500k'))
        self.assertEqual((out['downloads']['enabled'], out['downloads']['waiting']), (False, 2))                 # deferred on purpose
        self.assertEqual((out['setting'], out['max_instances'], out['orphans']), ('pixal3d_colab', 32, ['old__q']))
        self.assertEqual(out['instance_states'], {'busy': 1, 'idle': 1, 'stopping': 1, 'stale': 1})
        self.assertAlmostEqual(out['capacity_backoff_s'], 90, delta=2)
        self.assertEqual(len(out['events']), self.cs.EVENT_LIMIT)
        self.assertEqual(out['events'][-1]['detail'], 'module 1')                                         # the NEWEST ten
        later = self.cs.read(self.root, now + 600)
        self.assertEqual((later['manager'], later['capacity_backoff_s']), ('stale', None))                # no update for 10 minutes: the manager is gone
        self.assertTrue(all(i['stale'] for i in later['instances'][:2]))

    def test_a_large_fleet_and_an_older_manager_without_the_download_fields(self):
        now = time.time()
        beat = datetime.fromtimestamp(now - 10).isoformat(timespec='seconds')
        self.write({'updated_at': beat, 'mode': 'active', 'last_error_ignored': 1,
                    'instances': [{'name': f'p3dc-{n}', 'gpu': 'L4', 'state': 'busy' if n % 3 else 'idle', 'heartbeat_at': beat, 'jobs_done': n,
                                   'last_error': 'bootstrap failed' if n == 5 else None} for n in range(1, 33)]})
        out = self.cs.read(self.root, now)
        self.assertEqual(len(out['instances']), 32)
        self.assertEqual(out['instance_states'], {'busy': 22, 'idle': 10})
        self.assertEqual(out['instances'][4]['last_error'], 'bootstrap failed')
        self.assertEqual((out['downloads']['enabled'], out['downloads']['waiting'], out['max_instances'], out['orphans']), (None, None, None, []))

    def test_the_view_adds_show_the_service_flag_and_the_stop_state(self):
        self.write(self.full(time.time()))
        stopper = self.cs.StopInstances(self.root, run=lambda root: (0, 'stopped 2\n', ''))
        view = self.cs.view(self.root, {'colab_stop': stopper}, {**settings.defaults(), 'tripo': 'pixal3d_colab'})
        self.assertEqual((view['show'], view['service_enabled'], view['tripo_mode'], view['stop']['running']), (True, False, 'pixal3d_colab', False))
        self.assertIsNone(self.cs.view(self.root, {}, settings.defaults())['stop'])

    def test_stop_instances_runs_the_manager_one_shot_on_a_thread_once_at_a_time(self):
        seen = []
        gate = threading.Event()

        def run(root):
            seen.append(Path(root))
            gate.wait(10)
            return 0, 'stopped p3dc-1, p3dc-2\n', ''
        stopper = self.cs.StopInstances(self.root, run=run)
        self.assertEqual(stopper.request(), {'ok': True, 'status': 'running', 'pending': True})
        busy = stopper.request()
        self.assertEqual((busy['ok'], busy['status']), (False, 'busy'))
        self.assertTrue(stopper.view()['running'])
        gate.set()
        self.wait_for(lambda: stopper.view()['last'], what='the stop to finish')
        self.assertEqual(seen, [self.root])
        last = stopper.view()['last']
        self.assertEqual((last['status'], last['message']), ('ok', 'stopped p3dc-1, p3dc-2'))
        failing = self.cs.StopInstances(self.root, run=lambda root: (1, '', 'colab: not logged in'))
        failing.request()
        self.wait_for(lambda: failing.view()['last'], what='the failing stop')
        self.assertEqual((failing.view()['last']['status'], failing.view()['last']['exit']), ('error', 1))
        self.assertIn('not logged in', failing.view()['last']['message'])
        boom = self.cs.StopInstances(self.root, run=mock.Mock(side_effect=OSError('no colab')))
        boom.request()
        self.wait_for(lambda: boom.view()['last'], what='the crashing stop')
        self.assertEqual(boom.view()['last']['status'], 'error')

    def test_the_default_run_calls_stop_instances_of_the_manager_script_and_reports_a_missing_one(self):
        script = self.root / self.cs.MANAGER_SCRIPT
        script.unlink()                                                                                   # (TempRoot writes a fake service loop there)
        self.assertEqual(self.cs._run_stop(self.root)[0], 127)                                            # a temp root without the manager script
        script.write_text('import sys; print("args", sys.argv[1:])', encoding='utf-8')
        code, out, _err = self.cs._run_stop(self.root)
        self.assertEqual((code, out.strip()), (0, "args ['stop-instances']"))

    def test_the_stop_op_needs_a_writer_server_and_the_runner(self):
        import actions
        stopper = self.cs.StopInstances(self.root, run=lambda root: (0, 'ok', ''))
        self.assertIn('colab_stop_instances', actions.PIPELINE_OPS)
        with self.assertRaises(guard.ReadOnly):
            actions.pipeline_op(self.root, {'op': 'colab_stop_instances'}, {'read_only': True, 'colab_stop': stopper})
        self.assertIsNone(stopper.thread)                                                                 # a read-only server starts nothing
        with self.assertRaises(ValueError):
            actions.pipeline_op(self.root, {'op': 'colab_stop_instances'}, {})
        result = actions.pipeline_op(self.root, {'op': 'colab_stop_instances'}, {'colab_stop': stopper})
        self.assertEqual((result['ok'], result['status']), (True, 'running'))
        self.wait_for(lambda: stopper.view()['last'], what='the stop')


class GateTransitionTest(TempRoot):
    """Last-check review row 6: every write / removal of CONVERT_HOLD and CONVERT_DRAIN (and the PAUSE the manager puts back) happens under
    the paid-gate transition mutex (tools/paid_gate.py), which a paid click holds from its final gate check to its dispatch."""

    def setUp(self):
        super().setUp()
        import paid_gate
        self.gate = paid_gate
        self.batch = self.root / '.codex_jobs' / '_batch'

    def test_every_hold_and_drain_change_is_made_under_the_mutex(self):
        seen, watched = [], {'CONVERT_HOLD', 'CONVERT_DRAIN', 'PAUSE'}
        real_write, real_unlink = guard.write_atomic, Path.unlink

        def owner():
            return (self.gate.lock_owner(self.root) or {}).get('what')   # None: nobody holds the lock (an unserialized write)

        def write(path, data):
            if Path(path).name in watched:
                seen.append(('write', Path(path).name, owner()))
            real_write(path, data)

        def unlink(path, missing_ok=False):
            if path.name in watched and path.parent == self.batch:
                seen.append(('unlink', path.name, owner()))
            real_unlink(path, missing_ok=missing_ok)
        me = {'pid': os.getpid(), 'create_time': services._my_create_time()}
        old = {'pid': 999999, 'create_time': 1.0}
        with mock.patch.object(guard, 'write_atomic', write), mock.patch.object(Path, 'unlink', unlink):
            services.write_hold(self.root, 'supervisor restart', now=time.time() - 60, retiring=[old])
            self.assertTrue(services.withdraw_retiring(self.root, old))
            (self.batch / services.TICK_FILE).write_text(json.dumps({'pid': me['pid'], 'create_time': me['create_time'], 'time': time.time()}))
            self.assertIn('released', services.release_hold(self.root, me) or '')
            services.write_drain(self.root, old)
            services.settle_drain(self.root)
            services._restore_pause(self.root, {'pause_backup': '{"reason": "user active"}'})
        self.assertEqual(seen, [('write', 'CONVERT_HOLD', 'CONVERT_HOLD (supervisor restart)'),
                                ('write', 'CONVERT_HOLD', 'CONVERT_HOLD (retiring withdrawn)'),
                                ('unlink', 'CONVERT_HOLD', 'CONVERT_HOLD released'),
                                ('write', 'CONVERT_DRAIN', 'CONVERT_DRAIN'), ('unlink', 'CONVERT_DRAIN', 'CONVERT_DRAIN removed'),
                                ('write', 'PAUSE', 'PAUSE restored after a supervisor restart')])
        self.assertFalse(self.gate.lock_busy(self.root))                # released every time
        self.assertFalse((self.batch / 'CONVERT_HOLD').exists() or (self.batch / 'CONVERT_DRAIN').exists())

    def test_the_reviewers_case_a_hold_written_during_the_intent_write_cannot_be_followed_by_a_click(self):
        """The click's critical section (final check, intent, dispatch) holds the mutex: the manager's hold lands after the click was
        dispatched, or before the check (then nothing is clicked). Never between the two."""
        env = self.gate.env_for(self.root)
        hold, order = self.batch / 'CONVERT_HOLD', []
        writer = threading.Thread(target=lambda: (services.write_hold(self.root, 'supervisor restart'), order.append('hold written')))

        def intent_then_click():
            order.append('intent')
            writer.start()                                              # the hold is requested exactly while the intent is written
            writer.join(0.4)
            self.assertTrue(writer.is_alive(), 'the hold writer did not wait for the click')
            self.assertFalse(hold.exists())
            order.append('click')
        self.gate.checked_dispatch(intent_then_click, env)
        writer.join(20)
        self.assertEqual(order, ['intent', 'click', 'hold written'])
        self.assertTrue(hold.exists())
        with self.assertRaisesRegex(self.gate.GateClosed, 'CONVERT_HOLD'):  # and the next click sees it under the mutex
            self.gate.checked_dispatch(lambda: order.append('second click'), env)
        self.assertNotIn('second click', order)
        self.assertFalse(self.gate.lock_busy(self.root))

    def test_a_crashed_holder_leaves_no_lock_and_a_busy_lock_is_retried_then_refused(self):
        """Post-cut-over review, blocker 2: the lock is an OS byte lock. A holder that died holds nothing (the kernel released it; no
        stale folder to reclaim), and a holder that is alive is never overtaken: after the retries the write is refused, not made."""
        holder = subprocess.Popen([sys.executable, '-X', 'utf8', str(Path(self.gate.__file__)), 'hold', '--root', str(self.root),
                                   '--what', 'crashed click'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdin.close(), holder.stdout.close()))
        self.assertEqual(holder.stdout.readline().strip(), b'held')
        self.assertEqual(self.gate.lock_owner(self.root)['pid'], holder.pid)
        holder.kill()                                                   # the click's process dies inside its critical section
        holder.wait(10)
        services.write_hold(self.root, 'manager start')                 # at once: nothing to wait out
        self.assertTrue((self.batch / 'CONVERT_HOLD').exists())
        (self.batch / 'CONVERT_HOLD').unlink()
        calls = []
        with self.gate.transition_lock(self.root, what='slow click'), \
                mock.patch.object(self.gate, 'transition_lock', lambda root, wait=0, what='': calls.append(what) or self.gate_busy()):
            with self.assertRaisesRegex(services.ServiceError, 'stayed busy.*slow click'):
                services.gate_transition(self.root, lambda: calls.append('action'), 'x')
        self.assertEqual(calls, ['x'] * services.GATE_LOCK_TRIES)       # retried, then refused: never written beside a live holder
        with self.gate.transition_lock(self.root, what='slow click'), mock.patch.object(services, 'GATE_LOCK_TRIES', 2), \
                mock.patch.object(services, 'GATE_LOCK_WAIT', 0.05):
            with self.assertRaises(services.ServiceError):
                services.write_hold(self.root, 'supervisor restart')
            self.assertFalse((self.batch / 'CONVERT_HOLD').exists())    # the real lock: not written while the click is inside
        services.write_hold(self.root, 'supervisor restart')
        self.assertTrue((self.batch / 'CONVERT_HOLD').exists())

    def gate_busy(self):
        class Busy:
            def __enter__(inner):
                raise self.gate.GateBusy('busy')
        return Busy()



@unittest.skipUnless(os.name == 'nt', 'Windows consoles')
class HiddenConsoleTest(unittest.TestCase):
    """User 2026-11-26: a service or task the app starts must OWN a (hidden) console, so the console programs it starts inherit it
    instead of each getting a new console (which Windows Terminal, as the default terminal, shows as an empty tab)."""

    def test_services_and_tasks_get_a_console_their_children_inherit(self):
        import subprocess as sp
        probe = PROBE
        for flags in (services.DETACHED, orchestrator.DETACHED):
            self.assertFalse(flags & 0x00000008)                       # never DETACHED_PROCESS
            out = sp.run([sys.executable, '-c', probe], capture_output=True, text=True, creationflags=flags, timeout=60).stdout.split()
            self.assertGreaterEqual(int(out[0]), 1, out)               # the started process has a console
            self.assertGreaterEqual(int(out[1]), 2, out)               # and its child shares it (no new console of its own)


PROBE = """
import ctypes, subprocess, sys
buf = (ctypes.c_uint * 8)()
mine = ctypes.windll.kernel32.GetConsoleProcessList(buf, 8)
kid = subprocess.run([sys.executable, '-c',
                      'import ctypes; b = (ctypes.c_uint * 8)(); print(ctypes.windll.kernel32.GetConsoleProcessList(b, 8))'],
                     capture_output=True, text=True).stdout.strip()
print(mine, kid)
"""

if __name__ == '__main__':
    unittest.main()
