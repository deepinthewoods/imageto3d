"""Tests for the Approved tab's "Regenerate all failed" (`regenerate_failed`) and "Regenerate all held" (`regenerate_held`)
buttons and their backend rules (user request 2026-12-26).

Run: python -X utf8 -m unittest tools/preview/v2/test_approved_bulk.py
"""
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
for _p in (HERE.parent, HERE, TOOLS, TOOLS / 'tripo_pipeline', TOOLS / 'pixal3d_colab_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import catalog  # noqa: E402
import convert_list  # noqa: E402
import progress  # noqa: E402
from test_v2 import V2Case  # noqa: E402


class ApprovedBulkPureTest(unittest.TestCase):
    def test_held_named_views_matches_exact_view_filenames_in_canonical_order(self):
        reason = ('dwarf_female/outfit: framing back_three_quarter.png: - SIDE; '
                  'dwarf_female/outfit: framing back.png: - SIDE')
        self.assertEqual(progress.held_named_views(reason), ['back', 'back_three_quarter'])
        # front_three_quarter.png must NOT match front.png
        self.assertEqual(progress.held_named_views('gnome_female: front_three_quarter.png colour DRIFT'), ['front_three_quarter'])
        self.assertEqual(progress.held_named_views('views task failed: s--elf_male--outfit'), [])
        self.assertEqual(progress.held_named_views(None), [])

    def test_held_unit_plan_excludes_views_only_and_busy_and_already_pending_empty(self):
        va_all = {v: {'regenerate': True} for v in progress.VIEWS}
        # views_only hold -> None
        self.assertIsNone(progress.held_unit_plan({'held_kind': 'views_only', 'held_reason': 'views only', 'views_state': 'done', 'views_task': 't', 'view_actions': va_all}))
        # running/launching -> None
        self.assertIsNone(progress.held_unit_plan({'held_kind': 'supervisor', 'held_reason': 'framing back.png', 'views_state': 'running', 'views_task': 't', 'view_actions': va_all}))
        # already pending with flagged view already removed -> None
        self.assertIsNone(progress.held_unit_plan({'held_kind': 'supervisor', 'held_reason': 'framing back.png', 'views_state': 'pending', 'views_task': 't', 'view_actions': {'front': {'regenerate': True}}}))
        # already pending BUT flagged view still on disk -> actionable!
        plan = progress.held_unit_plan({'held_kind': 'supervisor', 'held_reason': 'framing back.png; framing back_three_quarter.png',
                                        'views_state': 'pending', 'views_task': 't', 'view_actions': va_all})
        self.assertEqual(plan, {'named': ['back', 'back_three_quarter'], 'aside': ['back', 'back_three_quarter'], 'reset_task': True})
        # unnamed hold -> falls back to all present regenerable views
        plan2 = progress.held_unit_plan({'held_kind': 'supervisor', 'held_reason': 'workflow.py ready failed',
                                         'views_state': 'done', 'views_task': 't', 'view_actions': va_all})
        self.assertEqual(plan2['aside'], list(progress.VIEWS))


class ApprovedBulkIntegrationTest(V2Case):
    def op(self, **body):
        return self.post('/api/v2/queue', body)

    def _write_task(self, name, outputs, state='done', attempts=1, prompt='generate views'):
        batch = self.root / '.codex_jobs' / '_batch'
        (batch / 'tasks').mkdir(parents=True, exist_ok=True)
        (batch / 'status').mkdir(parents=True, exist_ok=True)
        (batch / 'tasks' / f'{name}.json').write_text(
            json.dumps({'name': name, 'outputs': [str(p) for p in outputs], 'prompt': prompt}), encoding='utf-8')
        (batch / 'status' / f'{name}.json').write_text(
            json.dumps({'state': state, 'attempts': attempts, 'jobs': [{'job': 'j1'}], 'error': 'boom' if state == 'failed' else None}),
            encoding='utf-8')

    def _write_holds(self, holds: dict):
        batch = self.root / '.codex_jobs' / '_batch'
        batch.mkdir(parents=True, exist_ok=True)
        (batch / 'supervisor_state.json').write_text(json.dumps({'holds': holds}), encoding='utf-8')

    def _write_fails(self, job_name: str, count: int):
        folder = self.root / '.codex_jobs' / '_batch' / 'convert_locks'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{job_name}.fails').write_text(str(count), encoding='utf-8')

    def _task_status(self, name: str) -> dict:
        return json.loads((self.root / '.codex_jobs' / '_batch' / 'status' / f'{name}.json').read_text(encoding='utf-8'))

    def _make_views(self, mod_dir: Path, views=progress.VIEWS):
        for v in views:
            (mod_dir / f'{v}.png').write_bytes(b'png')

    def test_regenerate_failed_retries_failed_view_tasks_and_resets_maxed_convert_jobs(self):
        # Set A: failed views task (1 view missing -> should keep existing 3 views!)
        job_a = self.job('set_a', '111111111111', 'processing_views', state='generating_other_views')
        mod_a = job_a / 'human_male' / 'outfit'
        self._make_views(mod_a, ('front', 'front_three_quarter', 'back'))
        task_a = 'views--set_a--human_male--outfit'
        self._write_task(task_a, [mod_a / f'{v}.png' for v in progress.VIEWS], state='failed', attempts=3)
        self._write_holds({job_a.name: {'reasons': [f'views task failed: set_a--human_male--outfit'], 'sig': 'x'}})

        # Set B: maxed-out conversion failure (.fails = 3)
        job_b = self.job('set_b', '222222222222', 'processing', state='converting')
        self._write_fails(job_b.name, progress.CONVERT_MAX_TRIES)

        # Set C: conversion failure below max tries (.fails = 1) -> worker already retries it, should NOT be touched
        job_c = self.job('set_c', '333333333333', 'processing', state='converting')
        self._write_fails(job_c.name, 1)

        catalog.invalidate()
        _s, state = self.get('/api/v2/state')
        by_name = {c['name']: c for c in state['tabs']['approved']}
        self.assertEqual(by_name['set_a']['approved_bulk']['failed'], {'tasks': 1, 'convert_jobs': 0, 'total': 1})
        self.assertEqual(by_name['set_b']['approved_bulk']['failed'], {'tasks': 0, 'convert_jobs': 1, 'total': 1})
        self.assertIsNone(by_name['set_c']['approved_bulk'])

        status, body = self.op(op='regenerate_failed', sets=['set_a', 'set_b', 'set_c'])
        self.assertEqual(status, 200, body)
        self.assertEqual(body['sets'], ['set_a', 'set_b'])
        self.assertEqual(body['tasks_retried'], [task_a])
        self.assertEqual(body['jobs_reset'], [job_b.name])
        self.assertIn('set_c', body['skipped'])
        # Existing 3 views of set_a must STILL be present (missing views only!)
        self.assertEqual(sorted(p.name for p in mod_a.glob('*.png')), ['back.png', 'front.png', 'front_three_quarter.png'])
        # Task reset to pending, attempts 0, jobs kept
        st_a = self._task_status(task_a)
        self.assertEqual((st_a['state'], st_a['attempts'], len(st_a['jobs'])), ('pending', 0, 1))
        # .fails removed for set_b, untouched for set_c
        self.assertFalse((self.root / '.codex_jobs/_batch/convert_locks' / f'{job_b.name}.fails').exists())
        self.assertTrue((self.root / '.codex_jobs/_batch/convert_locks' / f'{job_c.name}.fails').exists())

    def test_regenerate_held_sets_aside_only_flagged_views_and_falls_back_to_all_when_unnamed(self):
        # Set F: framing hold naming ONLY back.png and back_three_quarter.png
        job_f = self.job('set_f', 'aaaa11111111', 'processing_views', state='generating_other_views')
        mod_f = job_f / 'human_male' / 'outfit'
        self._make_views(mod_f)
        task_f = 'views--set_f--human_male--outfit'
        self._write_task(task_f, [mod_f / f'{v}.png' for v in progress.VIEWS], state='done', attempts=1)

        # Set U: unnamed supervisor hold -> fallback to all 4 views
        job_u = self.job('set_u', 'bbbb22222222', 'processing_views', state='generating_other_views')
        mod_u = job_u / 'human_male' / 'outfit'
        self._make_views(mod_u)
        task_u = 'views--set_u--human_male--outfit'
        self._write_task(task_u, [mod_u / f'{v}.png' for v in progress.VIEWS], state='done', attempts=1)

        # Set V: views_only hold in multiview_ready -> MUST NOT be touched by regenerate_held!
        job_v = self.job('set_v', 'cccc33333333', 'multiview_ready', state='ready_for_tripo')
        self._make_views(job_v / 'human_male' / 'outfit')
        convert_list.mark_views_only(self.root, 'set_v')

        # Set T: held on failed view task -> retries task without removing existing views
        job_t = self.job('set_t', 'dddd44444444', 'processing_views', state='generating_other_views')
        mod_t = job_t / 'human_male' / 'outfit'
        self._make_views(mod_t, ('front', 'front_three_quarter', 'back_three_quarter'))
        task_t = 'views--set_t--human_male--outfit'
        self._write_task(task_t, [mod_t / f'{v}.png' for v in progress.VIEWS], state='failed', attempts=3)

        self._write_holds({
            job_f.name: {'reasons': ['human_male/outfit: framing back.png: - SIDE; human_male/outfit: framing back_three_quarter.png: - SIDE'], 'sig': 'f'},
            job_u.name: {'reasons': ['workflow.py ready failed: something unexpected'], 'sig': 'u'},
            job_t.name: {'reasons': ['views task failed: set_t--human_male--outfit'], 'sig': 't'},
        })

        catalog.invalidate()
        _s, state = self.get('/api/v2/state')
        by_name = {c['name']: c for c in state['tabs']['approved']}
        self.assertEqual(by_name['set_f']['approved_bulk']['held'], {'retry_tasks': 0, 'regen_units': 1, 'regen_views': 2, 'total': 1})
        self.assertEqual(by_name['set_u']['approved_bulk']['held'], {'retry_tasks': 0, 'regen_units': 1, 'regen_views': 4, 'total': 1})
        self.assertEqual(by_name['set_t']['approved_bulk']['held'], {'retry_tasks': 1, 'regen_units': 0, 'regen_views': 0, 'total': 1})
        self.assertIsNone(by_name['set_v']['approved_bulk'])

        status, body = self.op(op='regenerate_held')
        self.assertEqual(status, 200, body)
        self.assertEqual(body['sets'], ['set_f', 'set_t', 'set_u'])
        self.assertEqual(body['tasks_retried'], [task_t])
        self.assertEqual(sorted(body['units_regenerated']), ['set_f/human_male/outfit', 'set_u/human_male/outfit'])
        self.assertEqual(body['views_set_aside'], 6)

        # set_f kept front & front_three_quarter, set aside back & back_three_quarter into .concept_notes
        self.assertEqual(sorted(p.name for p in mod_f.glob('*.png')), ['front.png', 'front_three_quarter.png'])
        notes_f = sorted(p.name for p in (job_f / 'human_male' / '.concept_notes').glob('*.png'))
        self.assertTrue(any('outfit_back.regenerated-' in n for n in notes_f))
        self.assertTrue(any('outfit_back_three_quarter.regenerated-' in n for n in notes_f))
        self.assertEqual((self._task_status(task_f)['state'], self._task_status(task_f)['attempts']), ('pending', 0))

        # set_u set aside all 4 views
        self.assertEqual(list(mod_u.glob('*.png')), [])
        self.assertEqual(len(list((job_u / 'human_male' / '.concept_notes').glob('*.png'))), 4)
        self.assertEqual((self._task_status(task_u)['state'], self._task_status(task_u)['attempts']), ('pending', 0))

        # set_t kept its 3 existing views and retried its failed task
        self.assertEqual(sorted(p.name for p in mod_t.glob('*.png')), ['back_three_quarter.png', 'front.png', 'front_three_quarter.png'])
        self.assertEqual((self._task_status(task_t)['state'], self._task_status(task_t)['attempts']), ('pending', 0))

        # set_v views_only marker untouched
        self.assertIn('set_v', convert_list.read_views_only(self.root))

        # Second call immediately after is a clean no-op (nothing left to set aside, tasks already pending; stale task-failed hold untouched!)
        status2, body2 = self.op(op='regenerate_held')
        self.assertEqual(status2, 200, body2)
        self.assertEqual(body2['sets'], [])
        # set_t's 3 good views must STILL be intact after the second call
        self.assertEqual(sorted(p.name for p in mod_t.glob('*.png')), ['back_three_quarter.png', 'front.png', 'front_three_quarter.png'])

    def test_regenerate_failed_then_held_before_supervisor_tick_keeps_good_views(self):
        job_a = self.job('set_seq', 'eeee55555555', 'processing_views', state='generating_other_views')
        mod_a = job_a / 'human_male' / 'outfit'
        self._make_views(mod_a, ('front', 'front_three_quarter', 'back'))
        task_a = 'views--set_seq--human_male--outfit'
        self._write_task(task_a, [mod_a / f'{v}.png' for v in progress.VIEWS], state='failed', attempts=3)
        self._write_holds({job_a.name: {'reasons': ['views task failed: set_seq--human_male--outfit'], 'sig': 's'}})
        status1, body1 = self.op(op='regenerate_failed')
        self.assertEqual((status1, body1['sets'], body1['tasks_retried']), (200, ['set_seq'], [task_a]))
        # Now immediately call regenerate_held before supervisor clears the stale hold
        status2, body2 = self.op(op='regenerate_held')
        self.assertEqual((status2, body2['sets']), (200, []))
        self.assertEqual(sorted(p.name for p in mod_a.glob('*.png')), ['back.png', 'front.png', 'front_three_quarter.png'])

    def test_validation_rejects_bad_sets_arg(self):
        for op_name in ('regenerate_failed', 'regenerate_held'):
            self.assertEqual(self.op(op=op_name, sets='bad')[0], 400)
            self.assertEqual(self.op(op=op_name, sets=['Bad Name'])[0], 400)


if __name__ == '__main__':
    unittest.main()
