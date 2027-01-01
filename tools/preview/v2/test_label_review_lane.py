"""Tests of the automatic label review (user request 2026-11-27): the runner tools/tripo_pipeline/label_review/full_pass.py with FAKE step
scripts and FAKE judges (no Blender, no app, no Claude), and the app's `label_review` task lane (label_review_lane.py: the 3D dialog's Queue
label review button, POST /api/v2/queue {op: "label_review"}, the orchestrator's one-at-a-time lane, item.label_review, the summary route).

Run: python -m unittest tools/preview/v2/test_label_review_lane.py   (temp roots only: nothing under the real .codex_jobs/label_review or models/
is read or written, no real judge is started)
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
REVIEW = HERE.parents[1] / 'tripo_pipeline' / 'label_review'
for _p in (HERE.parent, HERE, REVIEW):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import label_review_lane as lane  # noqa: E402
import orchestrator  # noqa: E402
import settings as app_settings  # noqa: E402
import taskqueue  # noqa: E402
import full_pass  # noqa: E402
import judge_prompts  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402

RACES3 = ('human_male', 'dwarf_male', 'orc_female', 'gnome_female')


def unit(race, module, lod='0p2', job='j1', model_set='s'):
    return {'race': race, 'module': module, 'status': 'reduced', 'lod': lod, 'job': job, 'model_set': model_set}


class FakeWorld:
    """Stands in for the step scripts (run.py, cuff_review.py, shell_complete.py, apply.py), the judges and the app's item."""

    def __init__(self, root: Path, set_id='s', modules=('body_armor', 'right_gauntlet_boot'), races=RACES3):
        self.root, self.set = Path(root), set_id
        self.item = {'stage': '3d', 'locked': False, 'units': [unit(r, m, model_set=set_id) for r in races for m in modules]}
        self.calls: list[list[str]] = []
        self.prompts: list[str] = []
        self.no_candidates: set[str] = set()         # races whose body folder gets no sheets
        self.judge_skips: dict[str, int] = {}        # folder posix suffix -> how many times a judge leaves it without decisions
        self.fail_prepare: set[str] = set()
        self.chain_exit = 0                          # exit code of chain_rings.py
        self.after_judges = None                     # called once when the first apply step starts
        self.out = full_pass.out_root(self.root)

    def get_item(self):
        return self.item

    def arg(self, argv, name):
        return argv[argv.index(name) + 1]

    def run(self, argv, log):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        script = Path(argv[3]).name
        if script == 'run.py':
            race, module = self.arg(argv, '--race'), self.arg(argv, '--module')
            if race in self.fail_prepare:
                return 1, 'Traceback: boom'
            lod = next((u['lod'] for u in self.item['units'] if u['race'] == race and u['module'] == module), '0p2')
            folder = self.out / self.set / 'j1' / race / module / f'lod_{lod}'
            (folder / 'sheets').mkdir(parents=True, exist_ok=True)
            (folder / 'task.md').write_text('# task')
            (folder / 'suspects.json').write_text(json.dumps({'patches': [{'patch': 1, 'faces': [1, 2]}, {'patch': 2, 'faces': [3]}]}))
            if race not in self.no_candidates:
                (folder / 'sheets' / 'sheet_01.png').write_bytes(b'png')
            return 0, json.dumps({'race': race, 'module': module, 'job': 'j1', 'dir': str(folder), 'faces': 100, 'patches_rendered': 2}) + '\n'
        if script == 'cuff_review.py' and argv[4] == 'prepare':
            race = self.arg(argv, '--race')
            folder = self.out / self.set / 'gloves_boots' / race
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'candidates.json').write_text(json.dumps({'patches': [{'id': 0, 'faces': [5], 'to': 'primary'}]}))
            (folder / 'task.md').write_text('# gloves')
            return 0, f'{race}: 1 patches\n'
        if script == 'cuff_review.py' and argv[4] == 'apply':
            races = [argv[i + 1] for i, a in enumerate(argv) if a == '--race']
            for race in races:
                assert (self.out / self.set / 'gloves_boots' / race / 'decisions.json').is_file()
            (self.out / self.set / 'gloves_boots' / 'applied.json').write_text(json.dumps({'lods': [{'race': r, 'faces': {'5': 'primary'}} for r in races]}))
            return 0, ''.join(f'{r}: 1 faces from 1 of 1 patches (written)\n' for r in races)
        if script == 'shell_complete.py' and '--sheets' in argv:
            base = Path(self.arg(argv, '--sheets'))
            for race in ('human_male', 'dwarf_male'):
                (base / race).mkdir(parents=True, exist_ok=True)
                (base / race / 'candidates.json').write_text(json.dumps({'race': race, 'patches': [{'id': 0, 'faces': [9, 10], 'to': 'accent'}]}))
            return 0, 'sheets\n'
        if script == 'shell_complete.py' and '--decisions' in argv:
            races = [argv[i + 1] for i, a in enumerate(argv) if a == '--race']
            (self.out / self.set / 'shell_complete_pads.json').write_text(json.dumps({'lods': [{'race': r, 'pad_role': 'accent', 'faces': {'9': 'accent', '10': 'accent'}}
                                                                                            for r in races]}))
            return 0, 'applied\n'
        if script == 'apply.py':
            if self.after_judges:
                hook, self.after_judges = self.after_judges, None
                hook()
            folder = Path(argv[4])
            dec = json.loads((folder / 'decisions.json').read_text())
            partial = [{'patch': d['patch'], 'faces': [3], 'reason': d.get('reason', '')} for d in dec if d['decision'] == 'partial']
            (folder / 'applied.json').write_text(json.dumps({'posted': True, 'agent_changed_faces': 2, 'lips_applied': 4, 'marked': len(partial), 'partial': partial}))
            return 0, '{}\n'
        if script == 'left_foot.py':                      # outfit left-foot rule after the body step (a no-op here)
            return 0, '0 left-foot garment faces set to base\n'
        if script == 'chain_rings.py':                    # chain mail ring walls after the body step (chain sets only)
            if self.chain_exit:
                return self.chain_exit, 'Traceback: boom'
            rows = [{'race': 'human_male', 'lod': '0p2', 'to_green': 7, 'to_blue': 0, 'posted': True},
                    {'race': 'dwarf_male', 'lod': '0p2', 'to_green': 0, 'to_blue': 0},
                    {'race': 'elf_male', 'lod': '0p2', 'to_green': 3, 'to_blue': 0, 'posted': 'skipped: locked'}]
            return 0, ''.join(json.dumps(r) + '\n' for r in rows) + '10 chain ring wall faces set to green\n'
        raise AssertionError(f'unexpected command {argv}')

    def judge(self, prompt, n):
        self.prompts.append(prompt)
        kind = 'gloves' if 'gloves / boots module' in prompt else 'pads' if 'shoulder pads (pauldrons)' in prompt else 'body'
        for line in prompt.splitlines():
            if not (line.startswith('- `') and line.rstrip().endswith('/`')):
                continue
            rel = line.strip()[3:-2]
            folder = self.root / rel
            left = next((k for k in self.judge_skips if rel.endswith(k) and self.judge_skips[k] > 0), None)
            if left:
                self.judge_skips[left] -= 1
                continue
            if kind == 'body':
                data = [{'patch': 1, 'decision': 'recolour', 'role': 'secondary', 'confidence': .8, 'reason': 'lip'},
                        {'patch': 2, 'decision': 'partial', 'role': None, 'confidence': .5, 'reason': 'partial: one face'}]
            else:
                data = {'patches': {'0': {'decision': 'accept', 'reason': 'rim'}}}
            (folder / 'decisions.json').write_text(json.dumps(data))
        return 0, f'judged ({kind})\n\nUNCOVERED:\n- dwarf_male: red wedge under the left pad (sheet 2)\n', ''

    def make(self, **kw):
        kw.setdefault('run', self.run)
        kw.setdefault('judge', self.judge)
        return full_pass.FullPass(self.set, root=self.root, item=self.get_item, out=lambda text: None, **kw)

    def scripts(self):
        """The step calls in order, as short names."""
        out = []
        for argv in self.calls:
            name = Path(argv[3]).name
            if name == 'cuff_review.py':
                name += ' ' + argv[4]
            elif name == 'shell_complete.py':
                name += ' sheets' if '--sheets' in argv else ' apply'
            out.append(name)
        return out


def args_after(argv, name):
    """The values after each `name` flag of a command line (repeatable flags)."""
    return [argv[i + 1] for i, a in enumerate(argv) if a == name]


class FullPassCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.world = FakeWorld(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def summary(self):
        return json.loads(full_pass.summary_path('s', self.root).read_text())


class FullPassTests(FullPassCase):
    def test_armour_pass_runs_every_step_in_order(self):
        verdict = self.world.make(judges=2).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        calls = self.world.scripts()
        # prepare body + gloves, then their applies, and only then the pads (they build on the applied body labels)
        self.assertEqual(calls[:8], ['run.py'] * 4 + ['cuff_review.py prepare'] * 4)
        self.assertEqual(calls[8:12], ['apply.py'] * 4)
        self.assertEqual(calls[12:], ['cuff_review.py apply', 'shell_complete.py sheets', 'shell_complete.py apply'])
        apply = next(a for a in self.world.calls if Path(a[3]).name == 'apply.py')
        self.assertIn('--apply', apply)
        self.assertIn('--mark-partial', apply)                       # the faces of `partial` patches become marks
        self.assertNotIn('--top', self.world.calls[0])               # armour: run.py's own default
        s = self.summary()
        self.assertEqual((s['status'], s['step'], s['failures']), ('done', 'done', []))
        self.assertEqual(len(s['units']), 4 + 4 + 2)                 # body, gloves, pads (two races had pad candidates)
        self.assertEqual(s['units']['body:human_male/body_armor']['decisions'], {'recolour': 1, 'partial': 1})
        self.assertEqual(s['units']['pads:dwarf_male/body_armor']['applied']['faces_written'], 2)
        self.assertEqual(s['totals']['partial_patches'], 4)
        self.assertEqual(s['totals']['agent_changed_faces'], 4 * 2 + 4 * 1 + 2 * 2)
        self.assertEqual([p['reason'] for p in s['partials']][:1], ['partial: one face'])
        # about three folders per judge: 4 body -> 2, 4 gloves -> 2, 2 pads -> 1
        self.assertEqual(s['totals']['judges'], 5)
        self.assertEqual(len(self.world.prompts), 5)
        self.assertTrue(all(note['uncovered'].startswith('- dwarf_male: red wedge') for note in s['judge_notes']))
        judges = self.root / '.codex_jobs' / 'label_review' / 's' / 'judges'
        self.assertIn('judged (body)', (judges / 'judge_1.md').read_text())
        self.assertTrue((judges / 'judge_1.prompt.md').is_file())

    def test_a_chain_mail_set_runs_the_ring_rule_after_the_body_step_and_before_the_pads(self):
        world = FakeWorld(self.root, set_id='chain_mail_99_test')
        self.assertEqual(world.make().run()['status'], 'ok')
        calls = world.scripts()
        self.assertEqual(calls.count('chain_rings.py'), 1)
        self.assertGreater(calls.index('chain_rings.py'), max(i for i, c in enumerate(calls) if c == 'apply.py'))
        self.assertLess(calls.index('chain_rings.py'), calls.index('shell_complete.py sheets'))
        argv = next(a for a in world.calls if Path(a[3]).name == 'chain_rings.py')
        self.assertEqual(argv[4:], ['chain_mail_99_test', '--apply', '--app', full_pass.APP])
        state = json.loads(full_pass.summary_path('chain_mail_99_test', self.root).read_text())['steps']['chain_rings']
        self.assertEqual(state['faces'], 7)                                 # only what was posted counts
        self.assertEqual(state['skipped'], ['elf_male: skipped: locked'])
        self.assertTrue(state['applied'])

    def test_the_ring_rule_is_for_chain_mail_only_and_can_be_forced_either_way(self):
        self.assertEqual(self.world.make().run()['status'], 'ok')           # the set `s`: not chain mail
        self.assertNotIn('chain_rings.py', self.world.scripts())
        off = FakeWorld(self.root, set_id='magic_chain_mail_03_x')
        self.assertEqual(off.make(chain='off').run()['status'], 'ok')
        self.assertNotIn('chain_rings.py', off.scripts())
        on = FakeWorld(self.root, set_id='plate_01')
        self.assertEqual(on.make(chain='on').run()['status'], 'ok')
        self.assertIn('chain_rings.py', on.scripts())
        outfit = FakeWorld(self.root, set_id='chain_mail_outfit', modules=('outfit',))
        self.assertEqual(outfit.make().run()['status'], 'ok')               # the rule is for body armour
        self.assertNotIn('chain_rings.py', outfit.scripts())

    def test_a_failing_ring_rule_is_reported_but_never_fails_the_review(self):
        world = FakeWorld(self.root, set_id='chain_mail_99_test')
        world.chain_exit = 1
        verdict = world.make().run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        self.assertIn('shell_complete.py apply', world.scripts())           # the pads still ran on the judged labels
        state = json.loads(full_pass.summary_path('chain_mail_99_test', self.root).read_text())['steps']['chain_rings']
        self.assertIn('exit 1', state['error'])
        self.assertNotIn('applied', state)

    def test_the_ring_rule_waits_for_a_completely_applied_body_step(self):
        world = FakeWorld(self.root, set_id='chain_mail_99_test')
        world.judge_skips = {'human_male/body_armor/lod_0p2': 2}            # never judged: the body step stays incomplete
        self.assertEqual(world.make().run()['status'], 'failed')
        self.assertNotIn('chain_rings.py', world.scripts())

    def test_outfit_uses_top_60_and_the_outfit_prompt_and_has_no_other_step(self):
        world = FakeWorld(self.root, modules=('outfit',))
        self.assertEqual(world.make().run()['status'], 'ok')
        self.assertEqual(world.arg(world.calls[0], '--top'), '60')
        self.assertEqual(set(world.scripts()), {'run.py', 'apply.py', 'left_foot.py'})
        self.assertIn('Lips tool is unreliable on soft outfits', world.prompts[0])
        self.assertIn('anatomical LEFT foot are always bare', world.prompts[0])
        self.assertIn('the rim is garment, the limb is skin', world.prompts[0])      # openings + sandals (user's corrections 2026-11-29)
        self.assertIn('only the sole slab and the strap bands are garment', world.prompts[0])
        self.assertNotIn('Lips tool is unreliable', FakeWorldPrompt.armour())

    def test_a_folder_without_candidates_is_skipped_not_failed(self):
        self.world.no_candidates = {'orc_female'}
        verdict = self.world.make(steps=('body',)).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        rec = self.summary()['units']['body:orc_female/body_armor']
        self.assertEqual(rec.get('skipped'), 'no candidates')
        self.assertEqual(self.world.scripts().count('apply.py'), 3)
        self.assertFalse(any('orc_female' in p for p in self.world.prompts))

    def test_a_folder_left_without_decisions_gets_one_more_judge(self):
        self.world.judge_skips = {'dwarf_male/body_armor/lod_0p2': 1}
        verdict = self.world.make(steps=('body',), per_judge=4).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        self.assertEqual(len(self.world.prompts), 2)                 # the second judge got only the missing folder
        self.assertEqual(self.world.prompts[1].count('lod_0p2/`'), 1)
        self.assertIn('dwarf_male', self.world.prompts[1])

    def test_unjudged_folder_fails_the_run_but_the_rest_is_applied_and_resume_finishes_it(self):
        self.world.judge_skips = {'dwarf_male/body_armor/lod_0p2': 2}
        verdict = self.world.make(run_id='label_review:s:1', resume=True).run()
        self.assertEqual(verdict['status'], 'failed')
        self.assertIn('body dwarf_male: not judged', verdict['error'])
        self.assertIn('pads: skipped', verdict['error'])             # the pads build on the body labels: not on a partly applied body step
        first = self.world.scripts()
        self.assertEqual(first.count('apply.py'), 3)
        self.assertIn('cuff_review.py apply', first)
        self.assertNotIn('shell_complete.py sheets', first)
        s = self.summary()
        self.assertEqual(s['status'], 'failed')
        self.assertTrue(s['steps']['gloves'].get('applied'))
        self.assertFalse(s['steps']['body'].get('applied'))
        # Retry = the same run id with --resume: nothing is prepared again, only the missing folder is judged and applied, then the pads
        self.world.calls.clear()
        self.world.prompts.clear()
        verdict = self.world.make(run_id='label_review:s:1', resume=True).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        self.assertEqual(self.world.scripts(), ['apply.py', 'shell_complete.py sheets', 'shell_complete.py apply'])
        self.assertEqual(self.world.prompts[0].count('lod_0p2/`'), 1)
        self.assertEqual(len(self.world.prompts), 2)                 # the missing body folder, then the pads
        s = self.summary()
        self.assertEqual((s['status'], s['resumed_from'] is not None), ('done', True))

    def test_a_fresh_run_sets_older_decisions_aside(self):
        self.assertEqual(self.world.make(steps=('body',)).run()['status'], 'ok')
        folder = self.root / '.codex_jobs' / 'label_review' / 's' / 'j1' / 'human_male' / 'body_armor' / 'lod_0p2'
        self.world.calls.clear()
        self.assertEqual(self.world.make(steps=('body',)).run()['status'], 'ok')       # no --resume: everything again
        self.assertEqual(self.world.scripts(), ['run.py'] * 4 + ['apply.py'] * 4)
        self.assertEqual(len(list(folder.glob('decisions.prev-*.json'))), 1)
        self.assertEqual(len(list(folder.glob('applied.prev-*.json'))), 1)

    def lods_file(self, set_id='s'):
        return json.loads(full_pass.lods_path(set_id, self.root).read_text())

    def out_dir(self):
        return self.root / '.codex_jobs' / 'label_review' / 's'

    def test_a_full_run_records_the_lod_every_unit_was_reviewed_at(self):
        self.assertEqual(self.world.make().run()['status'], 'ok')
        data = self.lods_file()
        self.assertEqual(sorted(data['modules']), ['body_armor', 'right_gauntlet_boot'])
        self.assertEqual(sorted(data['units']), sorted(f'{r}/{m}' for r in RACES3 for m in ('body_armor', 'right_gauntlet_boot')))
        self.assertEqual({v['lod'] for v in data['units'].values()}, {'0p2'})
        self.assertTrue(all(v['run_id'] == self.summary()['run_id'] and v['at'] for v in data['units'].values()))
        self.assertFalse([k for k in data['units'] if k.startswith('pads')])        # pads have no LOD of their own

    def test_a_units_run_reviews_only_those_units_and_keeps_the_rest_recorded(self):
        self.assertEqual(self.world.make().run()['status'], 'ok')
        self.world.calls.clear()
        self.world.prompts.clear()
        for u in self.world.item['units']:
            if u['race'] == 'dwarf_male' and u['module'] == 'body_armor':
                u['lod'] = '0p4'                                              # the user changed this pick after the review
        verdict = self.world.make(only=[('dwarf_male', 'body_armor', '0p4')]).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        self.assertEqual(self.world.scripts(), ['run.py', 'apply.py', 'shell_complete.py sheets', 'shell_complete.py apply'])
        run = self.world.calls[0]
        self.assertEqual((self.world.arg(run, '--race'), self.world.arg(run, '--module')), ('dwarf_male', 'body_armor'))
        self.assertTrue(Path(self.world.calls[1][4]).as_posix().endswith('dwarf_male/body_armor/lod_0p4'))   # the new LOD's own folder
        self.assertEqual(args_after(self.world.calls[2], '--race'), ['dwarf_male'])            # pads prepared for that race only
        self.assertEqual(args_after(self.world.calls[3], '--race'), ['dwarf_male'])
        s = self.summary()
        self.assertEqual(s['only'], [{'race': 'dwarf_male', 'module': 'body_armor', 'lod': '0p4'}])
        self.assertEqual(sorted(k for k in s['units'] if not k.startswith('pads:')), ['body:dwarf_male/body_armor'])
        data = self.lods_file()                                                # the other seven stay recorded at their old LOD
        self.assertEqual(data['units']['dwarf_male/body_armor']['lod'], '0p4')
        self.assertEqual(len(data['units']), 8)
        self.assertEqual({v['lod'] for k, v in data['units'].items() if k != 'dwarf_male/body_armor'}, {'0p2'})
        old_folder = self.out_dir() / 'j1' / 'dwarf_male' / 'body_armor' / 'lod_0p2'
        self.assertTrue((old_folder / 'applied.json').is_file())                  # the old LOD's folder is not touched
        self.assertEqual(list(old_folder.glob('*.prev-*')), [])

    def test_a_units_run_leaves_the_other_races_pad_folders_alone(self):
        self.assertEqual(self.world.make().run()['status'], 'ok')
        pads = self.out_dir() / 'pads'
        human_before = sorted(p.name for p in (pads / 'human_male').iterdir())
        self.assertEqual(self.world.make(only=[('dwarf_male', 'body_armor', None)]).run()['status'], 'ok')
        self.assertEqual(sorted(p.name for p in (pads / 'human_male').iterdir()), human_before)   # nothing set aside there
        self.assertTrue(list((pads / 'dwarf_male').glob('decisions.prev-*.json')))

    def test_a_units_run_of_gloves_only_has_no_body_or_pads_step(self):
        self.assertEqual(self.world.make(only=[('orc_female', 'right_gauntlet_boot', '0p2')]).run()['status'], 'ok')
        self.assertEqual(self.world.scripts(), ['cuff_review.py prepare', 'cuff_review.py apply'])
        self.assertEqual(args_after(self.world.calls[0], '--race'), ['orc_female'])
        self.assertEqual(list(self.lods_file()['units']), ['orc_female/right_gauntlet_boot'])

    def test_a_unit_with_knife_cuts_is_not_reviewed(self):
        """Knife cuts (3D Paint, user 2026-12-04): the saved faces of a cut LOD are numbered on its cut mesh, the review works on the GLB's
        own faces. Such a unit is left out (log + summary); a run with nothing else to review is refused."""
        cut = next(u for u in self.world.item['units'] if u['race'] == 'orc_female' and u['module'] == 'right_gauntlet_boot')
        cut['label_edits'] = {cut['lod']: {'faces': 3, 'marks': 0, 'cuts': 2}}
        said = []
        job = full_pass.FullPass('s', root=self.root, item=self.world.get_item, out=said.append, run=self.world.run, judge=self.world.judge)
        self.assertEqual(job.run()['status'], 'ok')
        self.assertTrue(any('knife cuts' in line and 'orc_female/right_gauntlet_boot' in line for line in said), said)
        prepared = [args_after(a, '--race') for a in self.world.calls if Path(a[3]).name == 'cuff_review.py' and a[4] == 'prepare']
        self.assertTrue(prepared and all('orc_female' not in races for races in prepared), prepared)
        self.assertEqual(self.summary()['cut_units_skipped'], [f"orc_female/right_gauntlet_boot {cut['lod']}"])
        self.assertNotIn('orc_female/right_gauntlet_boot', self.summary()['units'])
        self.world.calls.clear()
        with self.assertRaises(full_pass.Refused) as ctx:
            self.world.make(only=[('orc_female', 'right_gauntlet_boot', None)]).run()
        self.assertIn('knife cuts', str(ctx.exception))
        self.assertEqual(self.world.calls, [])
        cut['label_edits'] = {cut['lod']: {'faces': 3, 'marks': 0, 'cuts': 0}, '0p1' if cut['lod'] != '0p1' else '0p4': {'faces': 1, 'cuts': 5}}
        self.assertFalse(full_pass.has_cuts(cut))                                     # cuts of another LOD do not count

    def test_a_units_run_naming_units_the_set_does_not_have_is_refused(self):
        with self.assertRaises(full_pass.Refused) as ctx:
            self.world.make(only=[('elf_male', 'body_armor', None)]).run()
        self.assertIn('none of the requested units', str(ctx.exception))
        self.assertEqual(self.world.calls, [])

    def test_a_units_run_notes_a_lod_that_changed_again_and_reviews_the_current_one(self):
        for u in self.world.item['units']:
            if u['race'] == 'orc_female' and u['module'] == 'right_gauntlet_boot':
                u['lod'] = '0p1'
        said = []
        job = full_pass.FullPass('s', root=self.root, item=self.world.get_item, out=said.append, run=self.world.run, judge=self.world.judge,
                                 only=[('orc_female', 'right_gauntlet_boot', '0p4')])
        self.assertEqual(job.run()['status'], 'ok')
        self.assertTrue(any('the LOD is 0p1 now (asked for 0p4)' in line for line in said))
        self.assertEqual(self.lods_file()['units']['orc_female/right_gauntlet_boot']['lod'], '0p1')

    def test_chain_rings_and_the_left_foot_rule_are_limited_to_the_run_units(self):
        chain = FakeWorld(self.root, set_id='chain_mail_99_test')
        self.assertEqual(chain.make(only=[('human_male', 'body_armor', None), ('dwarf_male', 'body_armor', None)]).run()['status'], 'ok')
        argv = next(a for a in chain.calls if Path(a[3]).name == 'chain_rings.py')
        self.assertEqual(argv[argv.index('--exclude') + 1:argv.index('--exclude') + 3], ['gnome_female', 'orc_female'])
        outfit = FakeWorld(self.root, set_id='o', modules=('outfit',))
        self.assertEqual(outfit.make(only=[('gnome_female', 'outfit', None)]).run()['status'], 'ok')
        foot = next(a for a in outfit.calls if Path(a[3]).name == 'left_foot.py')
        self.assertEqual(args_after(foot, '--race'), ['gnome_female'])
        whole = FakeWorld(self.root, set_id='o2', modules=('outfit',))
        self.assertEqual(whole.make().run()['status'], 'ok')
        self.assertEqual(next(a for a in whole.calls if Path(a[3]).name == 'left_foot.py')[4:], ['o2', '--apply', '--app', full_pass.APP])   # unchanged

    def test_an_older_summary_seeds_the_record_before_a_units_run_replaces_it(self):
        # a run of the earlier format: a summary only (no label_review_lods.json yet)
        self.assertEqual(self.world.make().run()['status'], 'ok')
        full_pass.lods_path('s', self.root).unlink()
        self.assertEqual(self.world.make(only=[('human_male', 'body_armor', None)]).run()['status'], 'ok')
        self.assertEqual(len(self.lods_file()['units']), 8)

    def test_a_failed_unit_is_not_recorded_as_reviewed_but_its_module_is(self):
        self.world.fail_prepare = {'orc_female'}
        self.assertEqual(self.world.make(steps=('body',)).run()['status'], 'failed')
        data = self.lods_file()
        self.assertEqual(sorted(data['units']), ['dwarf_male/body_armor', 'gnome_female/body_armor', 'human_male/body_armor'])
        self.assertEqual(data['modules'], ['body_armor'])

    def test_unit_arguments_are_parsed_and_validated(self):
        self.assertEqual(full_pass.parse_units('human_male/outfit:0p2, orc_male/body_armor'), [('human_male', 'outfit', '0p2'), ('orc_male', 'body_armor', None)])
        self.assertIsNone(full_pass.parse_units(None))
        for bad in ('', 'human_male', 'human_male/', '/outfit', 'a/b/c'):
            with self.assertRaises(ValueError):
                full_pass.parse_units(bad)

    def test_prepare_failure_of_one_race_is_reported(self):
        self.world.fail_prepare = {'orc_female'}
        verdict = self.world.make(steps=('body',)).run()
        self.assertEqual(verdict['status'], 'failed')
        self.assertIn('body orc_female: prepare failed', verdict['error'])
        self.assertEqual(self.world.scripts().count('apply.py'), 3)

    def test_refused_outside_the_3d_stage_and_when_approved(self):
        for change, word in (({'stage': 'aligned'}, 'not in 3D'), ({'locked': True}, 'approved'), ({'stage': 'trash'}, 'not in 3D')):
            world = FakeWorld(self.root)
            world.item.update(change)
            with self.assertRaises(full_pass.Refused) as ctx:
                world.make().run()
            self.assertIn(word, str(ctx.exception))
            self.assertEqual(world.calls, [])

    def test_nothing_is_applied_once_the_set_was_approved_meanwhile(self):
        original = self.world.judge

        def judge(prompt, n):
            self.world.item['locked'] = True                          # the user approved the set while the judges ran
            return original(prompt, n)
        verdict = self.world.make(steps=('body',), judge=judge).run()
        self.assertEqual(verdict['status'], 'failed')
        self.assertIn('stopped: the set is approved', verdict['error'])
        self.assertNotIn('apply.py', self.world.scripts())

    def test_prepare_only_then_apply_only(self):
        verdict = self.world.make(prepare_only=True).run()
        self.assertEqual(verdict['status'], 'ok')
        self.assertEqual(self.world.prompts, [])
        self.assertEqual(self.world.scripts(), ['run.py'] * 4 + ['cuff_review.py prepare'] * 4 + ['shell_complete.py sheets'])
        s = self.summary()
        self.assertEqual(s['status'], 'prepared')
        self.assertEqual(sorted({t['kind'] for t in s['to_judge']}), ['body', 'gloves', 'pads'])
        for todo in s['to_judge']:                                    # the caller's own judges
            data = [{'patch': 1, 'decision': 'keep'}] if todo['kind'] == 'body' else {'patches': {'0': {'decision': 'reject'}}}
            (Path(todo['dir']) / 'decisions.json').write_text(json.dumps(data))
        self.world.calls.clear()
        verdict = self.world.make(apply_only=True).run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        self.assertEqual(self.world.prompts, [])
        self.assertEqual(self.world.scripts(), ['apply.py'] * 4 + ['cuff_review.py apply', 'shell_complete.py apply'])

    def test_two_passes_of_one_set_exclude_each_other(self):
        lock = full_pass.FileLock(self.root / '.codex_jobs' / 'label_review' / 's' / 'label_review_run.lock')
        self.assertTrue(lock.acquire())
        try:
            with self.assertRaises(full_pass.Refused):
                self.world.make().run()
        finally:
            lock.release()
        self.assertEqual(self.world.make(steps=('gloves',)).run()['status'], 'ok')

    def test_invalid_decisions_do_not_count(self):
        folder = self.root / 'f'
        folder.mkdir()
        (folder / 'suspects.json').write_text('{}')
        (folder / 'candidates.json').write_text('{}')
        (folder / 'decisions.json').write_text('{"patches": {"0": {"decision": "accept"}}}')
        self.assertFalse(full_pass.decisions_fresh('body', folder))   # the body apply step reads a list
        self.assertTrue(full_pass.decisions_fresh('gloves', folder))
        (folder / 'decisions.json').write_text('not json')
        self.assertFalse(full_pass.decisions_fresh('gloves', folder))
        (folder / 'decisions.json').write_text('[{"patch": 1, "decision": "keep"}]')
        self.assertTrue(full_pass.decisions_fresh('body', folder))
        os.utime(folder / 'decisions.json', (time.time() - 100, time.time() - 100))   # older than the candidates: of an earlier prepare
        self.assertFalse(full_pass.decisions_fresh('body', folder))


class FakeWorldPrompt:
    @staticmethod
    def armour():
        return judge_prompts.build('body', [Path('a/b')], Path('.'))


class JudgeTests(FullPassCase):
    def test_prompts_name_the_folders_the_guides_and_the_answer_format(self):
        root = self.root
        body = judge_prompts.build('body', [root / 'x' / 'lod_0p2', root / 'y' / 'lod_0p2'], root)
        self.assertIn('- `x/lod_0p2/`', body)
        self.assertIn(judge_prompts.GUIDE, body)
        self.assertIn('"keep" | "recolour" | "revert" | "partial"', body)
        gloves = judge_prompts.build('gloves', [root / 'g'], root)
        self.assertIn(judge_prompts.GLOVES_GUIDE, gloves)
        self.assertIn('"accept" | "reject" | "recolour"', gloves)
        pads = judge_prompts.build('pads', [root / 'p'], root)
        self.assertIn('hidden wall of the shoulder pad', pads)
        self.assertIn('"accept" | "reject"', pads)
        for text in (body, gloves, pads):
            self.assertIn('UNCOVERED:', text)
            self.assertIn('Do not edit, create, move or delete any other file', text)
        with self.assertRaises(ValueError):
            judge_prompts.build('other', [], root)

    def test_uncovered_section(self):
        self.assertEqual(judge_prompts.uncovered('a\nUNCOVERED: none\n'), '')
        self.assertEqual(judge_prompts.uncovered('no section'), '')
        self.assertEqual(judge_prompts.uncovered('x\n**UNCOVERED:**\n- red wall deep in the cuff\n- gem'), '- red wall deep in the cuff\n- gem')
        self.assertEqual(judge_prompts.uncovered('UNCOVERED: one thing'), 'one thing')

    def test_the_judge_command_line_and_a_fake_claude_end_to_end(self):
        """The real judge runner (subprocess, prompt on stdin, cwd = the root) against a fake `claude` that records its command line."""
        fake = self.root / 'fake_claude.py'
        fake.write_text('''import json, pathlib, sys
prompt = sys.stdin.read()
pathlib.Path('claude_argv.json').write_text(json.dumps(sys.argv[1:]))
for line in prompt.splitlines():
    if line.startswith('- `') and line.rstrip().endswith('/`'):
        pathlib.Path(line.strip()[3:-2], 'decisions.json').write_text(json.dumps({'patches': {'0': {'decision': 'reject', 'reason': 'unsure'}}}))
print('g: accept 0 / recolour 0 / reject 1')
print('UNCOVERED: none')
''')
        world = FakeWorld(self.root, modules=('right_gauntlet_boot',), races=('human_male',))
        verdict = world.make(judge=None, claude=str(fake), judge_model='sonnet').run()
        self.assertEqual(verdict['status'], 'ok', verdict)
        argv = json.loads((self.root / 'claude_argv.json').read_text())
        self.assertEqual(argv, ['--model', 'sonnet', '--effort', 'medium', '-p', '--tools', 'Read,Write,Glob,Grep', '--allowedTools', 'Read,Write,Glob,Grep',
                                '--permission-mode', 'acceptEdits', '--permission-prompts', 'none', '--strict-mcp-config',
                                '--no-session-persistence', '--output-format', 'text'])
        s = json.loads(full_pass.summary_path('s', self.root).read_text())
        self.assertEqual(s['units']['gloves:human_male/right_gauntlet_boot']['decisions'], {'reject': 1})
        self.assertEqual(s['judge_notes'], [])
        self.assertIn('reject 1', (self.root / '.codex_jobs' / 'label_review' / 's' / 'judges' / 'judge_1.md').read_text())

    def test_a_judge_that_cannot_start_is_a_failure_not_a_crash(self):
        world = FakeWorld(self.root, modules=('right_gauntlet_boot',), races=('human_male',))
        verdict = world.make(judge=None, claude=str(self.root / 'missing' / 'claude.exe'), judge_retries=0).run()
        self.assertEqual(verdict['status'], 'failed')
        self.assertIn('not judged', verdict['error'])
        self.assertNotIn('cuff_review.py apply', world.scripts())


# ------------------------------------------------------------------------------------------------------------- the app's lane

FAKE_PASS = '''import json, pathlib, sys, time
args = sys.argv[1:]
set_id = args[0]
root = pathlib.Path(args[args.index('--root') + 1])
ctl = pathlib.Path(args[args.index('--ctl') + 1])
cfg = json.loads(ctl.read_text()) if ctl.exists() else {}
mode = cfg.get(set_id, cfg.get('default', 'ok'))
out = root / '.codex_jobs' / 'label_review' / set_id
out.mkdir(parents=True, exist_ok=True)
runs = out / 'fake_runs.json'
seen = json.loads(runs.read_text()) if runs.exists() else []
seen.append(args)
runs.write_text(json.dumps(seen))
run_id = args[args.index('--run-id') + 1]
summary = {'set': set_id, 'run_id': run_id, 'status': 'running', 'step': 'judging 1/2', 'failures': [], 'totals': {}}
(out / 'label_review_run.json').write_text(json.dumps(summary))
print('[fake] judging 1/2', flush=True)
if mode.startswith('sleep:'):
    time.sleep(float(mode.split(':')[1]))
if mode == 'fail' and len(seen) == 1:
    summary.update(status='failed', step='failed', failures=['body orc_male: not judged'], totals={'failures': 1})
    (out / 'label_review_run.json').write_text(json.dumps(summary))
    print(json.dumps({'status': 'failed', 'error': 'body orc_male: not judged'}), flush=True)
    sys.exit(1)
summary.update(status='done', step='done', totals={'agent_changed_faces': 12, 'partial_patches': 1, 'failures': 0})
(out / 'label_review_run.json').write_text(json.dumps(summary))
print(json.dumps({'status': 'ok', 'error': None, 'summary': str(out / 'label_review_run.json'), 'totals': summary['totals']}), flush=True)
'''


class LaneCase(Phase3Case):
    def setUp(self):
        super().setUp()
        base = Path(self.temp.name)
        self.fake_pass = base / 'fake_pass.py'
        self.fake_pass.write_text(FAKE_PASS)
        self.pass_ctl = base / 'pass_ctl.json'
        self.queue = taskqueue.for_root(self.root)

    def review_argv(self, task):
        if task['lane'] != lane.LANE:
            return self.fake_argv(task)
        argv = lane.task_argv(self.root, task, f'http://127.0.0.1:{self.server.server_port}')
        self.assertEqual(argv[3], str(lane.FULL_PASS))
        return [argv[0], str(self.fake_pass)] + argv[4:] + ['--root', str(self.root), '--ctl', str(self.pass_ctl)]

    def lane_orch(self):
        orch = orchestrator.Orchestrator(self.root, argv_for=self.review_argv, idle=lambda: self.idle_value, scan_stale=False)
        orch.logs.mkdir(parents=True, exist_ok=True)
        self.started.append(orch)
        return orch

    def queue_review(self, name='s'):
        return self.post('/api/v2/queue', {'op': 'label_review', 'set': name})

    def review(self, name='s'):
        return self.get(f'/api/v2/item?id=set:{name}')[1]['label_review']

    def runs(self, name='s'):
        path = self.root / '.codex_jobs' / 'label_review' / name / 'fake_runs.json'
        return json.loads(path.read_text()) if path.exists() else []

    def lane_tasks(self, **kw):
        return self.queue.tasks(lane=lane.LANE, **kw)


class LaneTests(LaneCase):
    def test_queue_run_and_show_done_with_the_summary(self):
        self.full_set('s', 'j1', modules=('body_armor', 'right_gauntlet_boot'))
        before = self.review()
        self.assertEqual((before['state'], before['can_queue'], before['blocked']), (None, True, None))
        status, body = self.queue_review()
        self.assertEqual(status, 200, body)
        self.assertEqual(body['state'], 'queued')
        self.assertTrue(body['key'].startswith('label_review:s:'))
        now = self.review()
        self.assertEqual((now['state'], now['can_queue']), ('queued', False))
        self.assertIn('queued', now['blocked'])
        status, again = self.queue_review()                           # one per set
        self.assertEqual(status, 400)
        self.assertIn('already queued', again['error'])
        rev = self.get('/api/v2/item?id=set:s')[1]['rev']
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        task = self.lane_tasks()[0]
        self.assertEqual((task['state'], task['max_attempts'], task['set_name'], task['unit']), ('done', 1, 's', None))
        argv = self.runs()[0]
        self.assertEqual(argv[argv.index('--app') + 1], f'http://127.0.0.1:{self.server.server_port}')
        self.assertEqual(argv[argv.index('--judges') + 1], '4')       # the Queue setting label_review_judges (default 4)
        self.assertEqual(argv[argv.index('--judge-model') + 1], 'sonnet')
        self.assertEqual(argv[argv.index('--run-id') + 1], task['key'])
        self.assertIn('--resume', argv)
        done = self.review()
        self.assertEqual((done['state'], done['can_queue'], done['error']), ('done', True, None))
        self.assertIsNotNone(done['finished'])
        self.assertEqual(done['totals']['agent_changed_faces'], 12)
        self.assertEqual(done['summary'], '/api/v2/label_review?id=set:s')
        status, view = self.get(done['summary'])
        self.assertEqual(status, 200)
        self.assertEqual((view['summary']['status'], view['summary']['run_id'], view['label_review']['state']), ('done', task['key'], 'done'))
        # nothing of the set's decisions changed: no approval, no LOD pick, the same rev
        item = self.get('/api/v2/item?id=set:s')[1]
        self.assertEqual((item['rev'], item['stage'], item['locked'], item['decisions']['lod_approval']), (rev, '3d', False, None))
        self.assertEqual(self.queue_review()[0], 200)                 # a finished review never blocks the next one (a new key)
        self.assertEqual(len(self.lane_tasks()), 2)

    def test_judges_setting_is_validated_and_used(self):
        self.assertEqual(app_settings.load(self.root)['label_review_judges'], 4)
        with self.assertRaises(app_settings.SettingsError):
            app_settings.validate({'label_review_judges': 0})
        app_settings.save(self.root, {'label_review_judges': 7})
        self.full_set('s', 'j1')
        self.assertEqual(self.queue_review()[0], 200)
        task = self.lane_tasks()[0]
        self.assertEqual(task['args'], {'judges': 7, 'judge_model': 'sonnet'})
        argv = lane.task_argv(self.root, task, None)
        self.assertEqual(argv[argv.index('--judges') + 1], '7')
        self.assertEqual(argv[argv.index('--app') + 1], lane.DEFAULT_APP)

    def test_only_for_an_unapproved_set_in_3d(self):
        self.job('early', 'e1', 'processing_views', (('human_male', 'outfit'),))          # still in Approved
        status, body = self.queue_review('early')
        self.assertEqual(status, 400)
        self.assertIn('3D stage', body['error'])
        self.assertEqual(self.queue_review('nosuch')[0], 404)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'label_review', 'set': '../x'})[0], 400)
        self.full_set('s', 'j1')
        self.build_bare(*self.get('/api/v2/item?id=set:s')[1]['races'])
        self.assertEqual(self.approve('s', 0)[0], 200)
        status, body = self.queue_review('s')
        self.assertEqual(status, 400)
        self.assertIn('approved', body['error'])
        review = self.review('s')
        self.assertEqual(review['can_queue'], False)
        self.assertEqual(self.lane_tasks(), [])

    def test_one_review_at_a_time_and_nothing_starts_in_pause_mode(self):
        self.full_set('a', 'j1')
        self.full_set('b', 'j2')
        self.pass_ctl.write_text(json.dumps({'default': 'sleep:2'}))
        self.assertEqual(self.queue_review('a')[0], 200)
        self.assertEqual(self.queue_review('b')[0], 200)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))
        orch = self.lane_orch()
        orch.tick()
        self.assertEqual(len(self.lane_tasks(state='queued')), 2)     # Pause all: nothing starts
        mode.write_text(json.dumps({'mode': 'pause-conversions'}))
        orch.tick()
        self.assertEqual(len(self.lane_tasks(state='queued')), 2)     # Pause conversions: nothing starts
        mode.write_text(json.dumps({'mode': 'views-run'}))
        self.assertEqual(orch._start_label_reviews({'mode': 'views-run', 'present': True}, time.time()), 0)  # Auto while active: waits
        mode.write_text(json.dumps({'mode': 'run'}))
        orch.tick()
        orch.tick()
        self.assertEqual(len(self.lane_tasks(state=taskqueue.ACTIVE)), 1)
        self.assertEqual(len(self.lane_tasks(state='queued')), 1)
        end = time.time() + 30
        while time.time() < end and not self.runs('a'):
            time.sleep(0.1)
        running = self.review('a')
        self.assertEqual(running['state'], 'running')
        self.assertEqual(running['step'], 'judging 1/2')
        self.assertIn('running', running['blocked'])
        views = [t for t in self.get('/api/v2/queue')[1]['tasks'] if t['lane'] == lane.LANE and t['stored_state'] in taskqueue.ACTIVE]
        self.assertEqual([v['step'] for v in views], ['judging 1/2'])  # the Now running strip's detail
        self.drive(orch, self.settled)
        self.assertEqual(sorted(t['state'] for t in self.lane_tasks()), ['done', 'done'])
        self.assertEqual((len(self.runs('a')), len(self.runs('b'))), (1, 1))

    def test_a_queued_review_never_starts_once_the_set_is_approved(self):
        self.full_set('s', 'j1')
        self.build_bare(*self.get('/api/v2/item?id=set:s')[1]['races'])
        self.assertEqual(self.queue_review()[0], 200)
        self.assertEqual(self.approve('s', 0)[0], 200)
        orch = self.lane_orch()
        self.assertEqual(orch._start_label_reviews({'mode': None}, time.time()), 0)
        task = self.lane_tasks()[0]
        self.assertEqual(task['state'], 'failed')
        self.assertIn('not started: the set is approved', task['error'])
        self.assertEqual(self.runs(), [])
        status, body = self.post('/api/v2/queue', {'op': 'retry', 'id': task['id'], 'key': task['key']})
        self.assertEqual(status, 400)
        self.assertIn('approved', body['error'])

    def test_reconcile_keeps_a_queued_review_and_the_trash_cancels_it(self):
        self.full_set('s', 'j1')
        self.assertEqual(self.queue_review()[0], 200)
        orch = self.lane_orch()
        orch.reconcile()
        self.assertEqual(self.lane_tasks()[0]['state'], 'queued')     # no approval stands behind this lane: reconcile leaves it alone
        self.assertEqual(self.act('set:s', 'trash')[0], 200)
        self.assertEqual(self.lane_tasks()[0]['state'], 'cancelled')
        self.assertEqual(lane.wanted(self.root, self.lane_tasks()[0]), (False, 's is in the trash'))
        self.assertEqual(self.queue_review()[0], 409)                 # `trashed`
        self.assertFalse(actions.task_approved(self.root, self.lane_tasks()[0]))
        orch.tick()
        self.assertEqual(self.runs(), [])

    def test_a_failed_review_is_not_retried_by_itself_and_retry_resumes_the_same_run(self):
        self.full_set('s', 'j1')
        self.pass_ctl.write_text(json.dumps({'s': 'fail'}))
        self.assertEqual(self.queue_review()[0], 200)
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        task = self.lane_tasks()[0]
        self.assertEqual((task['state'], task['attempts']), ('failed', 1))
        self.assertIn('not judged', task['error'])
        for _ in range(3):
            orch.tick()
        self.assertEqual(len(self.runs()), 1)                         # the judges cost money: never an automatic second attempt
        failed = self.review()
        self.assertEqual((failed['state'], failed['can_queue']), ('failed', True))
        self.assertIn('not judged', failed['error'])
        status, body = self.post('/api/v2/queue', {'op': 'retry', 'id': task['id'], 'key': task['key']})
        self.assertEqual(status, 200, body)
        self.drive(orch, self.settled)
        self.assertEqual(self.lane_tasks()[0]['state'], 'done')
        first, second = self.runs()
        self.assertEqual(first[first.index('--run-id') + 1], second[second.index('--run-id') + 1])
        self.assertIn('--resume', second)
        self.assertEqual(self.review()['state'], 'done')

    def test_cancel_a_queued_review(self):
        self.full_set('s', 'j1')
        self.assertEqual(self.queue_review()[0], 200)
        task = self.lane_tasks()[0]
        status, body = self.post('/api/v2/queue', {'op': 'cancel', 'id': task['id'], 'key': task['key']})
        self.assertEqual((status, body.get('state')), (200, 'cancelled'))
        review = self.review()
        self.assertEqual((review['state'], review['can_queue']), ('cancelled', True))
        self.lane_orch().tick()
        self.assertEqual(self.runs(), [])

    def test_a_command_line_pass_blocks_the_button_while_it_runs(self):
        self.full_set('s', 'j1')
        out = lane.out_dir(self.root, 's')
        out.mkdir(parents=True)
        (out / lane.SUMMARY).write_text(json.dumps({'run_id': 's:20261127T100000', 'status': 'running', 'step': 'judging 3/8'}))
        review = self.review()
        self.assertEqual(review['can_queue'], False)
        self.assertIn('command line', review['blocked'])
        self.assertEqual(self.queue_review()[0], 400)
        (out / lane.SUMMARY).write_text(json.dumps({'run_id': 's:20261127T100000', 'status': 'done', 'step': 'done', 'failures': [],
                                                    'finished': '2026-11-27T10:30:00+00:00', 'totals': {'agent_changed_faces': 3}}))
        review = self.review()
        self.assertEqual((review['state'], review['source'], review['can_queue']), ('done', 'cli', True))
        self.assertIsNotNone(review['finished'])


class LodMismatchTests(LaneCase):
    """Re-review changed LODs (user 2026-11-29): which units' selected LOD differs from the LOD their review covered."""

    MODULES = ('body_armor', 'right_gauntlet_boot')

    def reviewed(self, units, modules=None, name='s', lods_file=True, status='done'):
        """What a review left: label_review_lods.json (units {"race/module": lod | None}) and a summary of the status."""
        out = lane.out_dir(self.root, name)
        out.mkdir(parents=True, exist_ok=True)
        modules = sorted(modules if modules is not None else {k.split('/')[1] for k in units})
        if lods_file:
            (out / lane.LODS_FILE).write_text(json.dumps({'schema': 1, 'units': {k: {'lod': v} for k, v in units.items()}, 'modules': modules}))
        (out / lane.SUMMARY).write_text(json.dumps({'run_id': 'x', 'status': status, 'step': status, 'failures': [], 'totals': {}}))

    def everything(self, lod='0p2'):
        return {f'{r}/{m}': lod for r in ('human_male', 'dwarf_male') for m in self.MODULES}

    def mismatch(self, name='s'):
        return self.review(name)['lod_mismatch']

    def badges(self, name='s'):
        return [(b['text'], b['tone']) for b in self.get(f'/api/v2/item?id=set:{name}')[1]['card']['badges']]

    def test_no_review_no_mismatch_and_nothing_to_compare(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        review = self.review()
        self.assertEqual((review['lod_mismatch'], review['reviewed_lods'], review['reviewed_modules']), ([], {}, []))
        self.assertFalse([b for b in self.badges() if b[0].startswith('label review')])

    def test_a_pick_made_after_the_review_is_listed_and_the_badge_says_so(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed(self.everything('0p2'))
        self.assertEqual(self.mismatch(), [])
        self.assertIn(('label reviewed', 'ok'), self.badges())
        self.assertEqual(self.lod('s', race='dwarf_male', module='body_armor', lod='0p4')[0], 200)
        self.assertEqual(self.mismatch(), [{'race': 'dwarf_male', 'module': 'body_armor', 'reviewed_lod': '0p2', 'selected_lod': '0p4'}])
        badges = self.badges()
        self.assertIn(('label review: LOD changed', 'warn'), badges)
        self.assertNotIn(('label reviewed', 'ok'), badges)
        review = self.review()                                                  # the dialog recomputes the list from these
        self.assertEqual((review['reviewed_modules'], review['reviewed_lods']['dwarf_male/body_armor']), (['body_armor', 'right_gauntlet_boot'], '0p2'))
        self.assertEqual(self.lod('s', rev=1, race='dwarf_male', module='body_armor', lod='0p2')[0], 200)      # back to the reviewed LOD
        self.assertEqual(self.mismatch(), [])
        self.assertIn(('label reviewed', 'ok'), self.badges())

    def test_all_units_at_a_new_lod_are_all_listed_in_order(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed(self.everything('0p2'))
        status, _ = self.lod('s', lod='0p1', all=True)
        self.assertEqual(status, 200)
        self.assertEqual([(m['race'], m['module'], m['reviewed_lod'], m['selected_lod']) for m in self.mismatch()],
                         [('dwarf_male', 'body_armor', '0p2', '0p1'), ('dwarf_male', 'right_gauntlet_boot', '0p2', '0p1'),
                          ('human_male', 'body_armor', '0p2', '0p1'), ('human_male', 'right_gauntlet_boot', '0p2', '0p1')])

    def test_a_unit_missing_from_a_review_that_ran_on_its_module_counts_as_not_reviewed(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        units = self.everything('0p2')
        del units['dwarf_male/body_armor']
        self.reviewed(units)
        self.assertEqual(self.mismatch(), [{'race': 'dwarf_male', 'module': 'body_armor', 'reviewed_lod': None, 'selected_lod': '0p2'}])

    def test_a_module_the_review_never_ran_on_is_not_a_mismatch(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed({k: v for k, v in self.everything('0p4').items() if k.endswith('body_armor')})      # no gloves review at all
        self.assertEqual([(m['race'], m['module']) for m in self.mismatch()], [('dwarf_male', 'body_armor'), ('human_male', 'body_armor')])

    def test_an_unknown_reviewed_lod_is_never_a_mismatch(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        units = self.everything('0p2')
        units['human_male/body_armor'] = None                                  # an older record without LOD information
        self.reviewed(units)
        self.assertEqual(self.mismatch(), [])
        self.assertIsNone(self.review()['reviewed_lods']['human_male/body_armor'])

    def test_an_older_run_summary_without_the_cumulative_file_is_used(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        out = lane.out_dir(self.root, 's')
        out.mkdir(parents=True)
        units = {f'body:{r}/body_armor': {'step': 'body', 'race': r, 'module': 'body_armor', 'lod': '0p4', 'applied': {'posted': True}}
                 for r in ('human_male', 'dwarf_male')}
        units['gloves:human_male/right_gauntlet_boot'] = {'step': 'gloves', 'race': 'human_male', 'module': 'right_gauntlet_boot', 'lod': '0p2',
                                                          'applied': {'posted': True}}
        units['gloves:dwarf_male/right_gauntlet_boot'] = {'step': 'gloves', 'race': 'dwarf_male', 'module': 'right_gauntlet_boot',
                                                          'skipped': 'no candidates'}                        # no LOD recorded: unknown
        units['pads:human_male/body_armor'] = {'step': 'pads', 'race': 'human_male', 'module': 'body_armor', 'applied': {'posted': True}}
        (out / lane.SUMMARY).write_text(json.dumps({'run_id': 'x', 'status': 'done', 'units': units, 'failures': []}))
        self.assertEqual([(m['race'], m['module'], m['reviewed_lod']) for m in self.mismatch()],
                         [('dwarf_male', 'body_armor', '0p4'), ('human_male', 'body_armor', '0p4')])           # the selected LOD is 0p2
        self.assertIn(('label review: LOD changed', 'warn'), self.badges())

    def test_a_failed_review_keeps_its_failed_badge_and_still_lists_the_mismatch(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed(self.everything('0p4'), status='failed')
        self.assertEqual(len(self.mismatch()), 4)
        badges = self.badges()
        self.assertIn(('label review failed', 'error'), badges)
        self.assertFalse([b for b in badges if b[0] == 'label review: LOD changed'])

    def test_an_approved_set_still_shows_the_mismatch_but_cannot_queue(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed(self.everything('0p4'))
        self.build_bare(*self.get('/api/v2/item?id=set:s')[1]['races'])
        self.assertEqual(self.approve('s', 0)[0], 200)
        review = self.review()
        self.assertEqual((review['can_queue'], len(review['lod_mismatch'])), (False, 4))
        self.assertIn('approved', review['blocked'])
        self.assertEqual(self.queue_units([('human_male', 'body_armor')])[0], 400)
        self.assertEqual(self.lane_tasks(), [])

    def queue_units(self, units, name='s', lod=None):
        item = self.get(f'/api/v2/item?id=set:{name}')[1]
        now = {(u['race'], u['module']): u['lod'] for u in item['units']}
        return self.post('/api/v2/queue', {'op': 'label_review', 'set': name,
                                           'units': [{'race': r, 'module': m, 'lod': lod or now.get((r, m))} for r, m in units]})

    def test_queue_a_units_review_passes_them_to_full_pass_and_a_done_set_can_be_queued_again(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.reviewed(self.everything('0p2'))                                  # a DONE review: it does not block the next
        self.assertEqual(self.lod('s', race='dwarf_male', module='body_armor', lod='0p4')[0], 200)
        status, body = self.queue_units([('dwarf_male', 'body_armor')])
        self.assertEqual(status, 200, body)
        task = self.lane_tasks()[0]
        self.assertEqual(task['args']['units'], [{'race': 'dwarf_male', 'module': 'body_armor', 'lod': '0p4'}])
        argv = lane.task_argv(self.root, task, None)
        self.assertEqual(argv[argv.index('--units') + 1], 'dwarf_male/body_armor:0p4')
        self.assertIn('--resume', argv)
        self.assertEqual(self.review()['can_queue'], False)                    # queued: the button is disabled with the reason
        self.assertIn('queued', self.review()['blocked'])
        status, again = self.queue_units([('dwarf_male', 'body_armor')])
        self.assertEqual(status, 400)
        self.assertIn('already queued', again['error'])
        self.assertEqual(self.post('/api/v2/queue', {'op': 'label_review', 'set': 's'})[0], 400)          # nor a whole-set one meanwhile

    def test_a_whole_set_review_has_no_units_argument_and_its_args_are_unchanged(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.assertEqual(self.queue_review()[0], 200)
        task = self.lane_tasks()[0]
        self.assertEqual(task['args'], {'judges': 4, 'judge_model': 'sonnet'})
        self.assertNotIn('--units', lane.task_argv(self.root, task, None))

    def test_the_units_of_the_op_are_checked_against_the_set(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        for units, word in (([], 'non-empty'), ('x', 'non-empty'), ([{'race': 'human_male'}], 'race and a module'),
                            ([{'race': 'elf_male', 'module': 'body_armor', 'lod': '0p2'}], 'not a reduced unit'),
                            ([{'race': 'human_male', 'module': 'body_armor', 'lod': '0p4'}], 'is 0p2 now, not 0p4')):
            status, body = self.post('/api/v2/queue', {'op': 'label_review', 'set': 's', 'units': units})
            self.assertEqual(status, 400, (units, body))
            self.assertIn(word, body['error'])
        self.assertEqual(self.lane_tasks(), [])
        status, body = self.post('/api/v2/queue', {'op': 'label_review', 'set': 's', 'units': [{'race': 'human_male', 'module': 'body_armor'}] * 2})
        self.assertEqual(status, 200, body)                                    # a unit named twice is queued once; the lod is optional
        self.assertEqual(self.lane_tasks()[0]['args']['units'], [{'race': 'human_male', 'module': 'body_armor', 'lod': '0p2'}])

    def test_a_retry_of_a_failed_units_review_keeps_its_units(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        self.pass_ctl.write_text(json.dumps({'s': 'fail'}))
        self.assertEqual(self.queue_units([('human_male', 'right_gauntlet_boot')])[0], 200)
        orch = self.lane_orch()
        self.drive(orch, self.settled)
        task = self.lane_tasks()[0]
        self.assertEqual(task['state'], 'failed')
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': task['id'], 'key': task['key']})[0], 200)
        self.drive(orch, self.settled)
        first, second = self.runs()
        for argv in (first, second):
            self.assertEqual(argv[argv.index('--units') + 1], 'human_male/right_gauntlet_boot:0p2')
        self.assertIn('--resume', second)

    def test_use_claude_false_passes_no_claude_flag_and_omitted_uses_v2_claude(self):
        self.full_set('s', 'j1', modules=self.MODULES)
        status, body = self.post('/api/v2/queue', {'op': 'label_review', 'set': 's', 'use_claude': False})
        self.assertEqual(status, 200, body)
        task = self.lane_tasks()[0]
        self.assertIs(task['args'].get('use_claude'), False)
        argv = lane.task_argv(self.root, task, None)
        self.assertEqual(argv[argv.index('--engine') + 1], 'v2')
        self.assertIn('--no-claude', argv)
        # Default (use_claude omitted) keeps args clean and runs v2 with Claude
        self.full_set('s2', 'j1', modules=self.MODULES)
        self.assertEqual(self.queue_review('s2')[0], 200)
        task2 = [t for t in self.lane_tasks() if t['set_name'] == 's2'][0]
        self.assertNotIn('use_claude', task2['args'])
        argv2 = lane.task_argv(self.root, task2, None)
        self.assertEqual(argv2[argv2.index('--engine') + 1], 'v2')
        self.assertNotIn('--no-claude', argv2)


if __name__ == '__main__':
    unittest.main()
