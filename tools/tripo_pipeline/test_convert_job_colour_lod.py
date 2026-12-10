"""convert_job.py's colour LOD step (user decision 2026-11-29: every new conversion makes the colour-guided levels with the standard ones).

The local path (after the reduction), the switch (`--no-colour-lod`, config.json colour_lod), a failure that never fails the conversion,
a Colab-reduced module that brought its colour levels, and the safety net (a Colab result without them gets one local run).
colour_lod.py, Blender and the backend are faked (convert_job.main against a temp ROOT, as in test_convert_job_colab.py).

    python -X utf8 -m unittest tools/tripo_pipeline/test_convert_job_colour_lod.py
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import convert_job  # noqa: E402
import lod_levels  # noqa: E402
from test_convert_job_colab import Base  # noqa: E402

ALL = ['0p4c']            # user decision 2026-12-06: default config.json colour_lod.levels = 0.4% smooth+cleanup only; others on demand


def write_levels(out, levels):
    red = Path(out) / 'reduced'
    red.mkdir(parents=True, exist_ok=True)
    for lv in levels:
        for name in (f'lod_error_{lv}.glb', f'lod_error_{lv}_colors.npz', f'lod_error_{lv}__wearable.glb'):
            (red / name).write_bytes(b'x')
    (red / lod_levels.COLOUR_RECORD).write_text(json.dumps({'levels': {lv: {'triangles': 100, 'wearable_triangles': 60} for lv in levels}}))


class ColourBase(Base):
    colour_exit = 0
    colour_verdict = None      # None = ok with the levels written

    def setUp(self):
        super().setUp()
        self.colour_runs = []
        patches = [mock.patch.object(convert_job, 'segment_first_python', lambda: 'venv-python'),
                   mock.patch.object(convert_job, 'labelled_winding_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch('builtins.print')]
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])

    def fake_run(self, cmd, **kwargs):
        words = [str(c) for c in cmd]
        if any(w.endswith('colour_lod.py') for w in words):
            self.commands.append(words)
            out = Path(words[words.index(next(w for w in words if w.endswith('colour_lod.py'))) + 1])
            levels = words[words.index('--levels') + 1].split(',')
            self.colour_runs.append({'out': out, 'levels': levels, 'env': kwargs.get('env') or {}, 'timeout': kwargs.get('timeout')})
            verdict = self.colour_verdict
            if verdict is None:
                write_levels(out, levels)
                verdict = {'status': 'ok', 'levels': {lv: {} for lv in levels}, 'warnings': ['0p8c: 2 pinched edges'], 'seconds': 12.0}
            kwargs['stdout'].write('COLOUR_LOD load\n' + (json.dumps(verdict) + '\n' if verdict else ''))
            kwargs['stdout'].flush()
            return mock.Mock(returncode=self.colour_exit)
        return super().fake_run(cmd, **kwargs)

    def entry(self, record, module='outfit'):
        return record['module_conversion'][f'human_male/{module}']


class LocalTests(ColourBase):
    def test_a_local_conversion_makes_the_colour_levels_after_the_reduction(self):
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.colour_runs), 1)
        run = self.colour_runs[0]
        self.assertEqual((run['out'], run['levels']), (self.out('outfit'), ALL))
        self.assertEqual(run['env'].get('MODULE_LOCK_OWNER'), str(convert_job.os.getpid()))     # our own module lock is not "busy"
        self.assertEqual(run['env'].get('BLENDER'), str(convert_job.BLENDER))
        self.assertEqual(run['timeout'], convert_job.COLOUR_LOD_TIMEOUT)
        order = [' '.join(c) for c in self.commands]
        self.assertLess(next(i for i, c in enumerate(order) if 'reduce_model.py' in c), next(i for i, c in enumerate(order) if 'colour_lod.py' in c))
        colour = self.entry(record)['colour_lod']
        self.assertEqual((colour['status'], colour['where'], list(colour['levels'])), ('done', 'local', ALL))
        self.assertEqual(colour['levels']['0p4c'], {'triangles': 100, 'wearable_triangles': 60})
        self.assertEqual(colour['warnings'], ['0p8c: 2 pinched edges'])
        self.assertNotIn('remote', colour)
        self.assertEqual(record['state'], 'converted')

    def test_no_colour_lod_and_the_config_switch_skip_it(self):
        code, record = self.run_main('--no-colour-lod')
        self.assertEqual((code, self.colour_runs), (0, []))
        self.assertEqual(self.entry(record)['colour_lod'], {'status': 'skipped', 'why': '--no-colour-lod'})

    def test_the_config_switch_and_levels(self):
        with mock.patch.object(convert_job, 'colour_lod_config', lambda: (False, ALL)):
            code, record = self.run_main()
        self.assertEqual((code, self.colour_runs), (0, []))
        self.assertEqual(self.entry(record)['colour_lod']['status'], 'skipped')

    def test_configured_levels_are_the_ones_made(self):
        with mock.patch.object(convert_job, 'colour_lod_config', lambda: (True, ['0p4c', '0p2c'])):
            code, record = self.run_main()
        self.assertEqual(self.colour_runs[0]['levels'], ['0p4c', '0p2c'])
        self.assertEqual(list(self.entry(record)['colour_lod']['levels']), ['0p4c', '0p2c'])

    def test_config_defaults(self):
        enabled, levels = convert_job.colour_lod_config()       # the checked-in config.json: on, 0.4% and 0.2%
        self.assertTrue(enabled)
        self.assertEqual(levels, ALL)

    def test_a_failure_is_recorded_and_never_fails_the_conversion(self):
        self.colour_exit, self.colour_verdict = 1, {'status': 'failed', 'error': 'this module has no wearcut/labels.npz'}
        code, record = self.run_main()
        self.assertEqual(code, 0)
        colour = self.entry(record)['colour_lod']
        self.assertEqual((colour['status'], colour['where'], colour['levels']), ('failed', 'local', {}))
        self.assertIn('no wearcut/labels.npz', colour['error'])
        self.assertEqual(record['state'], 'converted')
        self.assertNotIn('conversion_errors', {k: v for k, v in record.items() if v})

    def test_a_crash_or_a_timeout_is_recorded_too(self):
        self.out('outfit').mkdir(parents=True)
        for error in (OSError('exec failed'), convert_job.subprocess.TimeoutExpired('colour_lod.py', 900)):
            with mock.patch.object(convert_job.subprocess, 'run', side_effect=error):
                record = convert_job.colour_lod_step(self.out('outfit'), 'outfit', ALL)
            self.assertEqual((record['status'], record['where']), ('failed', 'local'))
            self.assertIn(type(error).__name__, record['error'])

    def test_ok_without_the_files_is_a_failure(self):
        self.colour_verdict = {'status': 'ok', 'levels': {}}
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.entry(record)['colour_lod']['status'], 'failed')
        self.assertIn('are missing', self.entry(record)['colour_lod']['error'])


class ColabTests(ColourBase):
    """A module reduced on a Colab CPU runtime and downloaded (colab_reduce.json `downloaded` + colab_reduce_steps.json)."""

    def downloaded(self, colour=None, levels=()):
        out = self.out('outfit')
        self.write_submission('outfit', status='exported', exports={'GLB': {'path': str(out / 'glb_pixal3d.glb')}})
        (out / 'glb_pixal3d.glb').write_bytes(b'glb')
        (out / 'reduced').mkdir()
        (out / 'reduced' / 'manifest.json').write_text(json.dumps({'interior': {'interior_area_share': 0.0, 'threshold': 0.15},
                                                                   'levels': {'0.4': {'triangles': 5, 'mesh_checks_pass': True,
                                                                                      'material_review_required': False}}}))
        (out / 'colab_reduce.json').write_text(json.dumps({'rid': 'r1', 'state': 'downloaded', 'spec': {}}))
        steps = {'steps': ['reduce'], 'timings': {'reduce_s': 150.0}, 'host': {}, 'rid': 'r1', 'code': 'abc'}
        if colour is not None:
            steps.update(steps=['reduce', 'colour_lod'], colour_lod=colour)
        (out / 'colab_reduce_steps.json').write_text(json.dumps(steps))
        write_levels(out, levels) if levels else None
        return out

    def test_levels_made_on_colab_are_kept_and_recorded(self):
        remote = {'status': 'done', 'levels': {lv: {'triangles': 100, 'wearable_triangles': 60} for lv in ALL}, 'seconds': 31.5,
                  'warnings': [], 'where': 'colab'}
        self.downloaded(remote, ALL)
        code, record = self.run_main()
        self.assertEqual((code, self.colour_runs), (0, []))
        entry = self.entry(record)
        self.assertEqual(entry['colour_lod'], remote)
        self.assertEqual(entry['processed_on']['where'], 'colab_cpu')

    def test_a_result_of_an_older_snapshot_gets_one_local_run(self):
        self.downloaded()                                        # no colour record, no colour files
        code, record = self.run_main()
        self.assertEqual((code, len(self.colour_runs)), (0, 1))
        colour = self.entry(record)['colour_lod']
        self.assertEqual((colour['status'], colour['where'], list(colour['levels'])), ('done', 'local', ALL))
        self.assertEqual(colour['remote']['status'], 'missing')
        code, _ = self.run_main()                                # the module is converted: nothing runs again
        self.assertEqual((code, len(self.colour_runs)), (0, 1))

    def test_a_remote_colour_failure_gets_one_local_run(self):
        self.downloaded({'status': 'failed', 'levels': {}, 'error': 'Failed: the Blender export failed', 'where': 'colab', 'seconds': 9.0})
        code, record = self.run_main()
        self.assertEqual((code, len(self.colour_runs)), (0, 1))
        colour = self.entry(record)['colour_lod']
        self.assertEqual((colour['status'], colour['where']), ('done', 'local'))
        self.assertEqual(colour['remote'], {'status': 'failed', 'error': 'Failed: the Blender export failed', 'seconds': 9.0})

    def test_a_partial_remote_result_is_completed_locally(self):
        self.downloaded({'status': 'failed', 'levels': {}, 'error': 'x', 'where': 'colab'}, ['0p4c'])
        with mock.patch.object(convert_job, 'colour_lod_config', lambda: (True, ['0p4c', '0p2c'])):
            code, record = self.run_main()
        self.assertEqual(self.colour_runs[0]['levels'], ['0p4c', '0p2c'])     # colour_lod.py itself skips a level that is still fresh
        self.assertEqual(self.entry(record)['colour_lod']['status'], 'done')

    def test_the_hand_over_spec_names_the_switch(self):
        import importlib
        sys.path.insert(0, str(HERE.parent / 'pixal3d_colab_pipeline'))
        rb = importlib.import_module('reduce_backend')
        settings = self.root / '.codex_jobs' / '_app' / 'settings.json'
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({'reduce_location': 'colab_cpu'}))
        self.write_submission('outfit', status='exported', exports={'GLB': {'path': str(self.out('outfit') / 'g.glb')}})
        (self.out('outfit') / 'g.glb').write_bytes(b'glb')
        with mock.patch.object(rb, 'ROOT', self.root):
            code, _ = self.run_main('--no-colour-lod')
        self.assertEqual(code, 5)
        self.assertEqual(rb.read_state(self.out('outfit'))['spec']['colour_lod'], {'enabled': False, 'levels': ALL})
        self.assertEqual(self.colour_runs, [])


if __name__ == '__main__':
    unittest.main()
