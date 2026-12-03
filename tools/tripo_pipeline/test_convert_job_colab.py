"""convert_job.py with the pixal3d_colab backend (tools/pixal3d_colab_pipeline/DESIGN.md, Components 4): explicit routing (never the
Studio fall-through), collect exit 5 = the module waits (lock released, job exit 5), regeneration with the next seed.

colab_backend.py, Blender and the post steps are faked (convert_job.main runs against a temp ROOT with a fake subprocess.run).

    python -X utf8 -m pytest tools/tripo_pipeline/test_convert_job_colab.py -q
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

LEVELS = {'0.4': {'triangles': 5, 'mesh_checks_pass': True, 'material_review_required': False}}
CLEAN = {'interior': {'interior_area_share': 0.0, 'threshold': 0.15}, 'levels': LEVELS}
BROKEN = {'interior': {'interior_area_share': 0.9, 'threshold': 0.15, 'stripped': True,
                       'after_strip': {'interior_area_share': 0.5}}, 'levels': LEVELS}
# a normal Pixal3D mesh: ~55% of the raw area is enclosed (double skin by design), ~2% after reduce_model's interior strip
DOUBLE_WALLED = {'interior': {'interior_area_share': 0.55, 'threshold': 0.15, 'stripped': True,
                              'after_strip': {'interior_area_share': 0.02}}, 'levels': LEVELS}


class Base(unittest.TestCase):
    modules = ('outfit',)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = self.root / 'processing' / 's--j'
        self.job.mkdir(parents=True)
        (self.job / '.tripo-job.json').write_text(json.dumps(
            {'set': 's', 'job_id': 'j', 'modules': [{'race_gender': 'human_male', 'module': m} for m in self.modules]}))
        self.commands = []
        self.collect_codes = {}      # module -> exit code of `colab_backend.py collect` (default 0)
        self.manifests = {}          # module -> manifest dict the fake Blender reduction writes (default CLEAN)
        self.submit_code = 0
        patches = [mock.patch.object(convert_job, 'ROOT', self.root), mock.patch.object(convert_job.subprocess, 'run', self.fake_run),
                   mock.patch.object(convert_job, 'split_step', lambda *a, **k: {'status': 'skipped', 'method': 'none'}),
                   mock.patch.object(convert_job, 'align_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch.object(convert_job, 'winding_step', lambda *a, **k: {'status': 'skipped'}),
                   mock.patch.object(convert_job, 'pixal3d_retries', lambda: 2),
                   mock.patch.dict(os.environ, {'XDG_DATA_HOME': str(self.root / 'xdg')})]
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])

    def out(self, module):
        return self.root / 'models' / 's' / 'j' / 'human_male' / module

    def locks(self):
        folder = self.root / 'models' / 's' / 'j' / '.module_locks'
        return sorted(p.name for p in folder.glob('*.lock')) if folder.exists() else []

    def write_submission(self, module, **extra):
        out = self.out(module)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'studio_submission.json').write_text(json.dumps({'backend': 'pixal3d_colab', 'status': 'submitted', **extra}))

    def module_of(self, cmd):
        out = next(Path(a) for a in cmd if str(a).startswith(str(self.root / 'models')))
        return out.name, out

    def fake_run(self, cmd, **kwargs):
        self.commands.append([str(c) for c in cmd])
        text = ' '.join(self.commands[-1])
        if 'colab_backend.py' in text and ' submit ' in text:
            module, out = self.module_of(cmd)
            if self.submit_code == 0:
                out.mkdir(parents=True, exist_ok=True)
                (out / 'studio_submission.json').write_text(json.dumps({'backend': 'pixal3d_colab', 'status': 'submitted'}))
            return mock.Mock(returncode=self.submit_code)
        if 'colab_backend.py' in text and ' collect ' in text:
            module, out = self.module_of(cmd)
            code = self.collect_codes.get(module, 0)
            if code == 0:
                glb = out / 'glb_pixal3d.glb'
                glb.write_bytes(b'glb')
                record = json.loads((out / 'studio_submission.json').read_text())
                record.update(status='exported', exports={'GLB': {'path': str(glb)}})
                (out / 'studio_submission.json').write_text(json.dumps(record))
            return mock.Mock(returncode=code)
        if '--python' in text:   # the Blender reduction
            out = Path(str(cmd[cmd.index('--') + 1])).parent    # reduce_model.py -- <out>/source.glb <out>/reduced
            module = out.name
            (out / 'reduced').mkdir(parents=True, exist_ok=True)
            (out / 'reduced' / 'manifest.json').write_text(json.dumps(self.manifests.get(module, CLEAN)))
            return mock.Mock(returncode=0)
        raise AssertionError(f'unexpected command {text}')

    def run_main(self, *extra, backend='pixal3d_colab'):
        try:
            convert_job.main(['s--j', '--backend', backend, *extra])
            code = 0
        except SystemExit as exc:
            code = exc.code
        return code, json.loads((self.job / '.tripo-job.json').read_text())

    def colab(self, kind):
        return [c for c in self.commands if any('colab_backend.py' in a for a in c) and kind in c]

    def studio(self):
        return [c for c in self.commands if any('studio.mjs' in a for a in c)]


class RoutingTests(Base):
    def test_commands_are_explicit_and_unknown_backends_are_refused(self):
        views, out = Path('/v'), Path('/o')
        submit = convert_job.submit_command('pixal3d_colab', views, out)
        self.assertEqual(submit[0], sys.executable)
        self.assertTrue(submit[1].endswith('colab_backend.py'))
        self.assertEqual(submit[2:], ['submit', str(views), str(out)])
        self.assertEqual(convert_job.submit_command('pixal3d_colab', views, out, options={'seed_offset': 2})[-2:], ['--seed-offset', '2'])
        self.assertEqual(convert_job.collect_command('pixal3d_colab', out)[2:], ['collect', str(out)])
        self.assertNotIn('--allow-paid', convert_job.submit_command('pixal3d_colab', views, out, options={'allow_paid': True}))
        for command in (convert_job.submit_command, convert_job.collect_command):
            with self.assertRaises(SystemExit):
                command('pixal3d_colb', views, out) if command is convert_job.submit_command else command('pixal3d_colb', out)
        self.assertEqual(convert_job.submit_command('tripo', views, out)[0], 'node')   # tripo is still the Studio call
        self.assertIn('pixal3d_colab', convert_job.BACKENDS)

    def test_an_unknown_backend_in_a_record_is_refused_not_sent_to_studio(self):
        self.write_submission('outfit', backend='pixal3d_colb')
        code, _ = self.run_main()
        self.assertNotEqual(code, 0)
        self.assertIn('unknown backend', str(code))
        self.assertEqual(self.commands, [])   # nothing ran, in particular no studio.mjs
        with self.assertRaises(SystemExit):
            convert_job.collect_and_reduce('human_male/outfit', self.out('outfit'), 'nope')

    def test_a_cli_backend_that_does_not_exist_is_refused(self):
        code, _ = self.run_main(backend='pixal3d_colb')
        self.assertIn('--backend must be one of', str(code))


class WaitingTests(Base):
    modules = ('outfit', 'body_armor')

    def test_a_new_module_is_submitted_without_paid_flags_and_waits(self):
        self.collect_codes = {'outfit': 5, 'body_armor': 5}
        code, record = self.run_main('--allow-paid', '--accept-preview')
        self.assertEqual(code, 5)
        self.assertEqual(len(self.colab('submit')), 2)
        self.assertFalse(any('--allow-paid' in c for c in self.commands))
        self.assertFalse(any('--seed-offset' in c for c in self.commands))
        self.assertEqual(self.studio(), [])
        self.assertEqual(self.locks(), [])                       # both module locks released
        self.assertEqual(record.get('module_conversion', {}), {})
        self.assertNotIn('state', record)                        # not converted, not an error: nobody finished the job

    def test_a_waiting_module_does_not_stop_the_others_and_the_converted_one_is_recorded(self):
        self.write_submission('outfit')
        self.write_submission('body_armor')
        self.collect_codes = {'outfit': 5}                       # the first module waits, the second one is downloaded
        code, record = self.run_main()
        self.assertEqual(code, 5)
        self.assertEqual(list(record['module_conversion']), ['human_male/body_armor'])
        self.assertEqual(record['module_conversion']['human_male/body_armor']['backend'], 'pixal3d_colab')
        self.assertTrue((self.out('body_armor') / 'reduced' / 'manifest.json').exists())
        self.assertFalse((self.out('outfit') / 'reduced').exists())
        self.assertEqual(self.locks(), [])
        self.assertEqual(self.colab('submit'), [])               # existing records are collected, never resubmitted

    def test_a_waiting_module_is_collected_and_reduced_by_the_next_run(self):
        self.write_submission('outfit')
        self.write_submission('body_armor')
        self.collect_codes = {'outfit': 5, 'body_armor': 5}
        self.assertEqual(self.run_main()[0], 5)
        self.collect_codes = {}
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(record['state'], 'converted')
        self.assertEqual(sorted(record['module_conversion']), ['human_male/body_armor', 'human_male/outfit'])

    def test_a_failed_collect_is_an_error_not_waiting(self):
        self.write_submission('outfit')
        self.write_submission('body_armor')
        self.collect_codes = {'outfit': 1}
        code, _ = self.run_main()
        self.assertIn('collect stopped (exit 1)', str(code))     # SystemExit(message) = exit 1
        self.assertNotEqual(code, 5)

    def test_an_error_wins_over_waiting(self):
        self.write_submission('outfit')
        self.write_submission('body_armor')
        self.collect_codes = {'outfit': 5}
        self.manifests = {'body_armor': BROKEN}                  # still broken after the retries below: an error
        for n in (1, 2):
            (self.out('body_armor').parent / f'body_armor_attempt{n:02d}_interior_shell').mkdir()
        code, record = self.run_main()
        self.assertEqual(code, 1)                                # errors -> 1 even though outfit is waiting
        self.assertIn('human_male/body_armor', record['module_conversion'])
        self.assertTrue(record['conversion_errors'])


class RegenerateTests(Base):
    def test_a_broken_mesh_is_resubmitted_with_the_next_seed_and_waits(self):
        self.write_submission('outfit')
        self.manifests = {'outfit': BROKEN}
        code, record = self.run_main()
        self.assertEqual(code, 5)
        submits = self.colab('submit')
        self.assertEqual(len(submits), 1)
        self.assertEqual(submits[0][-2:], ['--seed-offset', '1'])
        attempt = self.out('outfit').parent / 'outfit_attempt01_interior_shell'
        self.assertTrue((attempt / 'reduced' / 'manifest.json').exists())          # the broken attempt is kept
        self.assertEqual(json.loads((self.out('outfit') / 'studio_submission.json').read_text())['status'], 'submitted')
        self.assertFalse((self.out('outfit') / 'reduced').exists())
        self.assertEqual(record.get('module_conversion', {}), {})
        self.assertEqual(self.locks(), [])

    def test_the_next_attempt_uses_the_next_offset_then_the_retries_run_out(self):
        self.write_submission('outfit')
        self.manifests = {'outfit': BROKEN}
        self.assertEqual(self.run_main()[0], 5)                  # attempt 1 -> offset 1, waiting
        self.assertEqual(self.run_main()[0], 5)                  # the new download is broken too -> offset 2
        self.assertEqual(self.colab('submit')[-1][-2:], ['--seed-offset', '2'])
        code, record = self.run_main()                           # offset 2 is broken as well: retries (2) are used up
        self.assertEqual(code, 1)
        self.assertEqual(len(self.colab('submit')), 2)
        self.assertIn('still broken after 2 pixal3d_colab regeneration', record['conversion_errors'][0])
        self.assertIn('human_male/outfit', record['module_conversion'])

    def test_a_double_walled_mesh_that_is_clean_after_the_strip_is_converted_without_error_or_resubmit(self):
        self.write_submission('outfit')
        self.manifests = {'outfit': DOUBLE_WALLED}
        code, record = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.colab('submit'), [])                                  # no regeneration
        self.assertFalse(list(self.out('outfit').parent.glob('outfit_attempt*')))
        self.assertEqual(record['conversion_errors'], [])
        self.assertEqual(record['state'], 'converted')
        self.assertIn('human_male/outfit', record['module_conversion'])

    def test_a_double_walled_mesh_is_judged_like_the_local_pixal3d_backend(self):
        for manifest, broken in ((DOUBLE_WALLED, False), (BROKEN, True)):
            self.assertEqual(bool(convert_job.pixal3d_regenerate_reason(manifest)), broken)
        self.assertEqual(convert_job.PIXAL3D_BACKENDS, ('pixal3d', 'pixal3d_colab'))

    def test_a_failed_resubmit_puts_the_attempt_back(self):
        self.write_submission('outfit')
        self.manifests = {'outfit': BROKEN}
        self.submit_code = 1
        code, _ = self.run_main()
        self.assertIn('resubmit stopped (exit 1)', str(code))
        self.assertTrue((self.out('outfit') / 'studio_submission.json').exists())
        self.assertFalse(list(self.out('outfit').parent.glob('outfit_attempt*')))


if __name__ == '__main__':
    unittest.main()
