"""convert_job.py and the Hyper3D multi-tab lane (tools/hyper3d_pipeline/LANE.md): with `--hyper3d-lane` a Hyper3D module is queued
for the lane and WAITS (exit 5, module lock released); a module the lane exported is reduced here; without the flag the serial
path is what it was. rodin_backend.py, Blender and the post steps are faked (convert_job.main against a temp ROOT).

    python -X utf8 -m pytest tools/tripo_pipeline/test_convert_job_lane.py -q
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convert_job  # noqa: E402

lane = convert_job._lane_client()
LEVELS = {'0.4': {'triangles': 5, 'mesh_checks_pass': True, 'material_review_required': False}}
CLEAN = {'interior': {'interior_area_share': 0.0, 'threshold': 0.15}, 'levels': LEVELS}
HYPER3D = ['--backend', 'hyper3d', '--allow-paid', '--accept-preview']


class Hyper3DInterpreterConfigTests(unittest.TestCase):
    def test_interpreter_config_resolves_from_the_current_user_home(self):
        """A shared project must not pin one account's interpreter path."""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            if os.name == 'nt':
                expected = home / '.cache' / 'hyper3d-venv' / 'Scripts' / 'python.exe'
                profile = {'USERPROFILE': str(home)}
            else:
                expected = home / '.cache' / 'codex-firefox-playwright' / 'venv' / 'bin' / 'python'
                profile = {'HOME': str(home)}
            with mock.patch.dict(os.environ, {'HYPER3D_VENV': '', **profile}):
                self.assertTrue(
                    Path(convert_job.hyper3d_python()) == expected,
                    'The Hyper3D interpreter config did not follow the current user home.',
                )


class Base(unittest.TestCase):
    modules = ('outfit',)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.job = self.root / 'processing' / 's--j'
        self.job.mkdir(parents=True)
        (self.job / '.tripo-job.json').write_text(json.dumps(
            {'set': 's', 'job_id': 'j', 'modules': [{'race_gender': 'human_male', 'module': m} for m in self.modules]}))
        self.commands, self.gates = [], []
        patches = [mock.patch.object(convert_job, 'ROOT', self.root), mock.patch.object(convert_job.subprocess, 'run', self.fake_run),
                   mock.patch.object(convert_job, 'hyper3d_python', lambda: 'venv-python'),
                   mock.patch.object(convert_job, 'wait_for_gate', lambda key, step: self.gates.append((key, step))),
                   mock.patch.object(convert_job, 'labelled_winding_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch.object(convert_job, 'split_step', lambda *a, **k: {'status': 'skipped', 'method': 'none'}),
                   mock.patch.object(convert_job, 'align_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch.object(convert_job, 'winding_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch.dict(os.environ, {'XDG_DATA_HOME': str(self.root / 'xdg')})]
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])

    def out(self, module='outfit'):
        return self.root / 'models' / 's' / 'j' / 'human_male' / module

    def locks(self):
        folder = self.root / 'models' / 's' / 'j' / '.module_locks'
        return sorted(p.name for p in folder.glob('*.lock')) if folder.exists() else []

    def write_submission(self, module='outfit', status='submitted', backend='hyper3d', exported=False):
        out = self.out(module)
        out.mkdir(parents=True, exist_ok=True)
        record = {'backend': backend, 'status': status, 'project_id': 'model-1'}
        if exported:
            glb = out / 'glb_base_basic_pbr.glb'
            glb.write_bytes(b'glb')
            record.update(status='exported', exports={'GLB': {'path': str(glb)}})
        (out / 'studio_submission.json').write_text(json.dumps(record))

    def fake_run(self, cmd, **kwargs):
        words = [str(c) for c in cmd]
        self.commands.append(words)
        text = ' '.join(words)
        if 'rodin_backend.py' in text:
            if '--dry-run' in words:      # a dry run fills the form in a temp folder and submits nothing
                return mock.Mock(returncode=0)
            out = next(Path(a) for a in words if a.startswith(str(self.root / 'models')))
            if ' submit ' in text:
                out.mkdir(parents=True, exist_ok=True)
                (out / 'studio_submission.json').write_text(json.dumps({'backend': 'hyper3d', 'status': 'submitted', 'project_id': 'm'}))
            else:
                glb = out / 'glb_base_basic_pbr.glb'
                glb.write_bytes(b'glb')
                (out / 'studio_submission.json').write_text(json.dumps(
                    {'backend': 'hyper3d', 'status': 'exported', 'project_id': 'm', 'exports': {'GLB': {'path': str(glb)}}}))
            return mock.Mock(returncode=0)
        if '--python' in text:   # the Blender reduction
            out = Path(words[words.index('--') + 1]).parent
            (out / 'reduced').mkdir(parents=True, exist_ok=True)
            (out / 'reduced' / 'manifest.json').write_text(json.dumps(CLEAN))
            return mock.Mock(returncode=0)
        raise AssertionError(f'unexpected command {text}')

    def run_main(self, *extra):
        try:
            convert_job.main(['s--j', *HYPER3D, *extra])
            code = 0
        except SystemExit as exc:
            code = exc.code
        return code, json.loads((self.job / '.tripo-job.json').read_text())

    def browser_runs(self):
        return [c for c in self.commands if any('rodin_backend.py' in a for a in c)]

    def reductions(self):
        return [c for c in self.commands if '--python' in c]


class SerialTests(Base):
    """Without the flag (the Queue setting hyper3d_parallel = 1) nothing changes."""

    def test_the_serial_path_submits_collects_and_reduces_here(self):
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([c[2] for c in self.browser_runs()], ['submit', 'collect'])
        self.assertEqual(self.browser_runs()[1][-2:], ['--allow-paid', '--accept-preview'])
        self.assertEqual(len(self.reductions()), 1)
        self.assertEqual(record['module_conversion']['human_male/outfit']['backend'], 'hyper3d')
        self.assertEqual(lane.pending(self.root), [])                         # nothing was queued for a lane
        self.assertFalse(lane.lane_dir(self.root).exists())                   # and no lane folder appears at all
        self.assertFalse((self.out() / lane.RESULT).exists())

    def test_a_leftover_request_is_withdrawn_when_no_lane_runs(self):
        """The setting went back to 1 with a module still queued: the serial path takes it over."""
        lane.enqueue(self.root, self.out(), self.job / 'human_male' / 'outfit', key='human_male/outfit')
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual([c[2] for c in self.browser_runs()], ['submit', 'collect'])
        self.assertEqual(lane.pending(self.root), [])
        self.assertIn('human_male/outfit', record['module_conversion'])

    def test_a_leftover_request_waits_while_a_lane_is_alive(self):
        """The setting went back to 1 while a lane still works: it finishes what it has; this process never opens a browser on it."""
        lane.enqueue(self.root, self.out(), self.job / 'human_male' / 'outfit', key='human_male/outfit')
        with lane.try_lane_lock(self.root, owner=True):
            code, record = self.run_main()
        self.assertEqual(code, convert_job.WAITING_EXIT)
        self.assertEqual((self.browser_runs(), self.locks()), ([], []))
        self.assertTrue(lane.waiting(self.root, self.out()))
        self.assertEqual(record.get("module_conversion", {}), {})


class LaneModeTests(Base):
    modules = ('body_armor', 'right_gauntlet_boot')

    def test_modules_are_queued_and_the_job_waits(self):
        code, record = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)
        self.assertEqual(self.commands, [])                                   # no browser, no Blender in this process
        requests = lane.pending(self.root)
        self.assertEqual([r['rid'] for r in requests], ['s__j__human_male__body_armor', 's__j__human_male__right_gauntlet_boot'])
        first = requests[0]
        self.assertEqual((first['key'], first['job'], first['allow_paid'], first['accept_preview']),
                         ('human_male/body_armor', 's--j', True, True))
        self.assertEqual(Path(first['views']), self.job / 'human_male' / 'body_armor')
        self.assertEqual(Path(first['out']), self.out('body_armor'))
        self.assertEqual(self.locks(), [])                                    # module locks released: the lane works on them
        self.assertEqual(record.get("module_conversion", {}), {})
        self.assertNotIn('conversion_errors', {k: v for k, v in record.items() if v})
        # a new submission still waits for the conversion gate first (CONVERT_HOLD, pauses), as on the serial path
        self.assertEqual(self.gates, [('human_male/body_armor', 'a new submission'), ('human_male/right_gauntlet_boot', 'a new submission')])

    def test_a_module_in_a_tab_is_left_to_the_lane(self):
        """The lane holds the module lock of a module in a tab: this process neither claims nor queues it (no failure)."""
        self.run_main('--hyper3d-lane')
        lock = lane.module_lock_path(self.out('body_armor'))
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getppid()))                                    # a live process: the lane, with the module in a tab
        code, record = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)                      # the other module is still queued: waiting, not failed
        self.assertEqual(self.commands, [])
        self.assertEqual(lock.read_text(), str(os.getppid()))                 # the lane's lock is untouched
        Path(lane.request_path(self.root, self.out('right_gauntlet_boot'))).unlink()
        lane.write_result(self.out('right_gauntlet_boot'), 'exported')
        self.write_submission('right_gauntlet_boot', exported=True)
        code, record = self.run_main('--hyper3d-lane')
        self.assertEqual(code, 4)                                             # SHARED: the rest is being converted elsewhere
        self.assertEqual(sorted(record['module_conversion']), ['human_male/right_gauntlet_boot'])

    def test_a_second_run_while_they_are_in_the_lane_only_waits(self):
        self.run_main('--hyper3d-lane')
        before = {r['rid']: r['queued_at'] for r in lane.pending(self.root)}
        code, _ = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)
        self.assertEqual({r['rid']: r['queued_at'] for r in lane.pending(self.root)}, before)    # not queued twice
        self.assertEqual(self.commands, [])

    def test_a_module_the_lane_exported_is_reduced_here_and_the_other_keeps_waiting(self):
        self.run_main('--hyper3d-lane')
        # what the lane does for body_armor: the exported record, its result, the request removed
        self.write_submission('body_armor', exported=True)
        lane.write_result(self.out('body_armor'), 'exported')
        Path(lane.request_path(self.root, self.out('body_armor'))).unlink()
        code, record = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)                       # the boot module is still in the lane
        self.assertEqual(self.browser_runs(), [])                              # collect is skipped: the record says exported
        self.assertEqual(len(self.reductions()), 1)
        self.assertEqual(record['module_conversion']['human_male/body_armor']['backend'], 'hyper3d')
        self.assertTrue((self.out('body_armor') / 'source.glb').exists())
        self.write_submission('right_gauntlet_boot', exported=True)
        lane.write_result(self.out('right_gauntlet_boot'), 'exported')
        Path(lane.request_path(self.root, self.out('right_gauntlet_boot'))).unlink()
        code, record = self.run_main('--hyper3d-lane')
        self.assertEqual(code, 0)
        self.assertEqual(record['state'], 'converted')
        self.assertEqual(sorted(record['module_conversion']), ['human_male/body_armor', 'human_male/right_gauntlet_boot'])
        self.assertEqual(self.browser_runs(), [])

    def test_a_module_the_lane_failed_stops_the_run_and_is_queued_again_by_the_next(self):
        self.run_main('--hyper3d-lane')
        out = self.out('body_armor')
        lane.write_result(out, 'failed', 'geometry: displayed cost 2 does not match expected 0.5')
        Path(lane.request_path(self.root, out)).unlink()
        code, record = self.run_main('--hyper3d-lane')
        self.assertIn('the Hyper3D lane stopped this module: geometry: displayed cost 2', str(code))   # exit 1 for the worker
        self.assertEqual(record.get("module_conversion", {}), {})
        self.assertIsNone(lane.result(out))                                    # reported once
        self.assertEqual(self.commands, [])
        code, _ = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)
        self.assertTrue(lane.waiting(self.root, out))                          # the retry is a new request

    def test_a_submitted_record_left_by_the_serial_path_is_handed_to_the_lane_for_collect(self):
        """A job half-done under the old code (submitted, not collected) is picked up: the lane resumes it by server stage."""
        self.write_submission('body_armor', status='submitted')
        code, _ = self.run_main('--hyper3d-lane')
        self.assertEqual(code, convert_job.WAITING_EXIT)
        self.assertEqual(self.browser_runs(), [])                              # this process does not collect it itself
        self.assertTrue(lane.waiting(self.root, self.out('body_armor')))
        self.assertNotIn(('human_male/body_armor', 'a new submission'), self.gates)   # it is not a new submission

    def test_a_module_of_another_backend_is_not_sent_to_the_lane(self):
        self.write_submission('body_armor', backend='tripo')
        with mock.patch.object(convert_job, 'run_studio', side_effect=SystemExit('tripo collect ran')):
            code, _ = self.run_main('--hyper3d-lane')
        self.assertEqual(code, 'tripo collect ran')                            # collected by the backend that submitted it
        self.assertFalse(lane.waiting(self.root, self.out('body_armor')))

    def test_a_dry_run_queues_nothing(self):
        staged = self.root / 'multiview_ready' / 's--j'
        staged.parent.mkdir()
        self.job.rename(staged)
        self.job = staged
        code, _ = self.run_main('--hyper3d-lane', '--dry-run')
        self.assertEqual(code, 0)
        self.assertEqual(lane.pending(self.root), [])
        self.assertTrue(all('--dry-run' in c for c in self.browser_runs()))


if __name__ == '__main__':
    unittest.main()
