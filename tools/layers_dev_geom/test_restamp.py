"""Tests of tools/layers/restamp.py (re-stamping published builds after a code change that cannot have changed them), on test_build's
fixture: a module built with the stub layer code.

    python tools/layers/test_restamp.py
"""
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402
import restamp  # noqa: E402
from test_build import Base, make_module  # noqa: E402


class RestampTest(Base):
    def setUp(self):
        super().setUp()
        self.out = self.mod / 'layers'                                 # published where the app reads it
        self.assertEqual(self.build()['status'], 'ok')
        self.baseline = self.tmp / 'baseline.json'
        restamp.snapshot(self.baseline, note='before the change')
        self.old_fp = self.pointer()['fingerprint']
        # "the code changed": another hash for one dependency
        changed = [(k, 'f' * 64 if k.endswith('layers.py') else v) for k, v in build.code_parts()]
        self.patch = mock.patch.object(build, 'code_parts', lambda: list(changed))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.new_fp = build.fingerprint_module(self.mod, '0p2')
        self.assertNotEqual(self.old_fp, self.new_fp)
        self.logs = []

    def build_before_the_change(self, mod):
        """Publish `mod` (layers/ beside it) with the code as it was at the baseline."""
        self.patch.stop()
        try:
            self.assertEqual(build.build_module(mod, '0p2', mod / 'layers', gpu=False)['status'], 'ok')
        finally:
            self.patch.start()

    def run_tool(self, same=True, **kw):
        def rebuild(entry, scratch):
            """Stands in for the real rebuild: the published build again (or one with another slot file)."""
            rec = entry['record']
            scratch = Path(scratch)
            shutil.copytree(Path(entry['out_root']) / rec['build_id'], scratch / rec['build_id'])
            if not same:
                slot = sorted(rec['slots'])[0]
                (scratch / rec['build_id'] / f'{slot}.glb').write_bytes((HERE / 'build.py').read_bytes()[:200])
            return dict(rec, fingerprint=entry['new_fp']), scratch / rec['build_id']
        with mock.patch.object(restamp, 'rebuild', rebuild):
            return restamp.run(self.baseline, ['right_gauntlet_boot'], scratch=self.tmp / 'scratch', root=self.tmp, bare_root=self.tmp / 'no_bare',
                               log=self.logs.append, **kw)

    def test_the_baseline_gives_the_old_fingerprint(self):
        code = restamp.load_baseline(self.baseline)['code_parts']
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', code=code), self.old_fp)
        self.assertEqual(build.fingerprint_module(self.mod, '0p2'), self.new_fp)
        self.assertEqual(build.fingerprint_bare('human_male', code=code) == build.fingerprint_bare('human_male'), False)
        entries = restamp.classify(restamp.published(self.tmp, self.tmp / 'no_bare'), code)
        self.assertEqual([(e['kind'], e['race'], e['lod'], e['state']) for e in entries], [('right_gauntlet_boot', 'human_male', '0p2', 'old')])

    def test_a_dry_run_writes_nothing(self):
        before = (self.out / 'current_0p2.json').read_bytes()
        report = self.run_tool()
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((report['ok'], report['applied'], row['old'], row['would_restamp'], row['verification']['ok']), (True, False, 1, 1, True))
        self.assertEqual(set(row['verification']['samples'][0]['slots'].values()), {'bytes'})
        self.assertEqual((self.out / 'current_0p2.json').read_bytes(), before)
        self.assertEqual(self.build()['status'], 'ok')                 # still stale for the builder: it builds again (a '-r' free id is not needed: new fp)

    def test_apply_restamps_with_an_audit_entry_and_the_build_is_current(self):
        report = self.run_tool(apply=True)
        self.assertEqual(report['kinds']['right_gauntlet_boot']['restamped'], 1)
        ptr = self.pointer()
        build_json = json.loads((self.out / ptr['build_id'] / 'build.json').read_text(encoding='utf-8'))
        self.assertEqual(ptr, build_json)                              # the pointer is still exactly its build.json
        self.assertEqual(ptr['fingerprint'], self.new_fp)
        self.assertTrue(ptr['build_id'].endswith(self.old_fp[:12]))    # the id (and so every slot path and digest) is what it was
        audit = ptr['restamped']
        self.assertEqual((len(audit), audit[0]['from'], audit[0]['to'], audit[0]['baseline'], audit[0]['note']), (1, self.old_fp, self.new_fp, 'baseline.json', 'before the change'))
        self.assertEqual(audit[0]['verified']['samples'][0]['build_id'], ptr['build_id'])
        self.assertEqual(build.validate_build(self.out / ptr['build_id'], fp=self.new_fp, expect_id=ptr['build_id']), [])
        calls = self.stub.calls if hasattr(self.stub, 'calls') else None
        res = self.build()
        self.assertEqual((res['status'], res['build_id']), ('current', ptr['build_id']))     # nothing is built again
        if calls is not None:
            self.assertEqual(self.stub.calls, calls)
        # a second run finds nothing to do
        report = self.run_tool(apply=True)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((row['old'], row['new'], row['restamped']), (0, 1, 0))

    def test_a_sample_that_differs_blocks_the_kind(self):
        before = (self.out / 'current_0p2.json').read_bytes()
        report = self.run_tool(same=False, apply=True)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((report['ok'], row['verification']['ok'], row['restamped']), (False, False, 0))
        self.assertTrue(row['verification']['samples'][0]['problems'])
        self.assertEqual((self.out / 'current_0p2.json').read_bytes(), before)

    def test_a_build_that_was_stale_before_is_left_alone_and_other_kinds_are_only_counted(self):
        (self.mod / 'fit' / 'align.json').write_text('{"b": 3}', encoding='utf-8')          # an input changed after the build: stale before the change
        other = make_module(self.tmp, set_name='set_b', kind='body_armor')
        self.stub.module = 'body_armor' if hasattr(self.stub, 'module') else None
        report = self.run_tool(apply=True)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((row['old'], row['other'], row['restamped']), (0, 1, 0))
        self.assertEqual(self.pointer()['fingerprint'], self.old_fp)
        self.assertEqual(report['kinds']['body_armor'], {'published': 0, 'old': 0, 'new': 0, 'other': 0, 'invalid': 0, 'restamp': False, 'goes_stale': 0})
        self.assertTrue(other.is_dir())

    def test_compare_glb_reads_the_arrays(self):
        ptr = self.pointer()
        slot = sorted(ptr['slots'])[0]
        glb = self.out / ptr['build_id'] / f'{slot}.glb'
        self.assertEqual(restamp.compare_glb(glb, glb), [])
        cmp_ = restamp.compare_build(self.out / ptr['build_id'], self.out / ptr['build_id'])
        self.assertTrue(cmp_['ok'], cmp_)

    def test_tol_decides_whether_float_noise_passes(self):
        def noisy(ref, new, tol=restamp.TOL):
            return [] if tol >= 1e-5 else ['morph fill differs by 3.22e-06']
        with mock.patch.object(restamp, 'compare_glb', noisy):
            report = self.run_tool(same=False, apply=True)              # the default 1e-6: the noise blocks the kind
            row = report['kinds']['right_gauntlet_boot']
            self.assertEqual((report['ok'], report['tol'], row['verification']['ok'], row['restamped']), (False, restamp.TOL, False, 0))
            self.assertIn('3.22e-06', row['verification']['samples'][0]['problems'][0])
            self.assertEqual(self.pointer()['fingerprint'], self.old_fp)
            shutil.rmtree(self.tmp / 'scratch')
            report = self.run_tool(same=False, apply=True, tol=1e-5)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((report['ok'], report['tol'], row['restamped']), (True, 1e-5, 1))
        ptr = self.pointer()
        self.assertEqual((ptr['fingerprint'], ptr['restamped'][0]['verified']['tol']), (self.new_fp, 1e-5))

    def test_tol_reaches_the_glb_comparison(self):
        ptr = self.pointer()
        calls = []
        with mock.patch.object(restamp, 'compare_glb', lambda a, b, tol=restamp.TOL: calls.append(tol) or []):
            cmp_ = restamp.compare_build(self.out / ptr['build_id'], self.out / ptr['build_id'])      # identical bytes: not compared
            self.assertTrue(cmp_['ok'])
        self.assertEqual(calls, [])
        glb = self.out / ptr['build_id'] / f"{sorted(ptr['slots'])[0]}.glb"
        self.assertEqual(restamp.compare_glb(glb, glb, tol=1e-5), [])

    def test_only_limits_the_sample_and_the_restamp_to_the_listed_modules(self):
        mod2 = make_module(self.tmp, set_name='set_b', race='gnome_female')
        self.build_before_the_change(mod2)
        self.assertEqual(build._read_json(mod2 / 'layers' / 'current_0p2.json')['fingerprint'],
                         build.fingerprint_module(mod2, '0p2', code=restamp.load_baseline(self.baseline)['code_parts']))
        only = self.tmp / 'only.txt'
        only.write_text(f"# the second module, by its pointer path (relative to the root)\n\n"
                        f"{(mod2 / 'layers' / 'current_0p2.json').relative_to(self.tmp).as_posix()}\n", encoding='utf-8')
        self.assertEqual(restamp.load_only(only, self.tmp), {mod2.resolve()})
        report = self.run_tool(apply=True, only=only, sample=2)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((row['old'], row['not_listed'], row['restamped']), (2, 1, 1))
        self.assertEqual([s['module'] for s in row['verification']['samples']], [build._rel(mod2)])
        self.assertEqual(report['only'], {'file': str(only), 'count': 1})
        self.assertEqual(self.pointer()['fingerprint'], self.old_fp)                                # the unlisted build is untouched
        ptr2 = build._read_json(mod2 / 'layers' / 'current_0p2.json')
        self.assertEqual(ptr2['fingerprint'], build.fingerprint_module(mod2, '0p2'))
        self.assertEqual(ptr2['restamped'][0]['verified']['only'], {'file': 'only.txt', 'count': 1})
        # a module dir works as an entry too; the other build is then re-stamped by a second run
        only.write_text(f"{self.mod}\n", encoding='utf-8')
        report = self.run_tool(apply=True, only=only)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((row['old'], row['not_listed'], row['restamped']), (1, 0, 1))
        self.assertEqual(self.pointer()['fingerprint'], self.new_fp)

    def test_only_with_nothing_listed_restamps_nothing(self):
        only = self.tmp / 'only.txt'
        only.write_text(str(self.tmp / 'models' / 'nowhere') + '\n', encoding='utf-8')
        report = self.run_tool(apply=True, only=only)
        row = report['kinds']['right_gauntlet_boot']
        self.assertEqual((report['ok'], row['old'], row['not_listed'], row['restamped'], row['verification']['samples']), (True, 1, 1, 0, []))
        self.assertEqual(self.pointer()['fingerprint'], self.old_fp)

    def test_a_hand_aligned_variant_pointer_is_an_entry_of_its_own(self):
        """`current_<lod>__hand.json` (user 2026-12-10): listed beside the unit's normal pointer with `arm_align`, with its OWN old and new
        fingerprints; a pointer with an unknown variant suffix is not this builder's and is ignored."""
        outfit = make_module(self.tmp, set_name='set_o', kind='outfit')
        self.stub.module, self.stub.expected = 'outfit', ['outfit']
        self.patch.stop()
        try:
            self.assertEqual(build.build_module(outfit, '0p2', outfit / 'layers', gpu=False)['status'], 'ok')
            self.assertEqual(build.build_module(outfit, '0p2', outfit / 'layers', gpu=False, arm_align='hand')['status'], 'ok')
        finally:
            self.patch.start()
        (outfit / 'layers' / 'current_0p2__other.json').write_text('{}', encoding='utf-8')
        entries = [e for e in restamp.published(self.tmp, self.tmp / 'no_bare') if e['kind'] == 'outfit']
        self.assertEqual([(e['lod'], e['arm_align'], e['pointer'].name) for e in entries],
                         [('0p2', None, 'current_0p2.json'), ('0p2', 'hand', 'current_0p2__hand.json')])
        restamp.classify(entries, restamp.load_baseline(self.baseline)['code_parts'])
        self.assertEqual([e['state'] for e in entries], ['old', 'old'])
        self.assertEqual(len({e['old_fp'] for e in entries} | {e['new_fp'] for e in entries}), 4)
        self.assertEqual(entries[1]['new_fp'], build.fingerprint_module(outfit, '0p2', arm_align='hand'))

    def test_a_baseline_of_another_fingerprint_schema_is_refused(self):
        data = json.loads(self.baseline.read_text())
        data['fp_schema'] = build.FP_SCHEMA + 1
        self.baseline.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            restamp.load_baseline(self.baseline)


if __name__ == '__main__':
    unittest.main(verbosity=1)
