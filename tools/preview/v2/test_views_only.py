"""Tests of "Approve (views only)" (user request 2026-12-05): a set approved with `args.views_only` is claimed and gets its fronts and views like
any approved set, but it is never put on the convert list; its marker (`.codex_jobs/_app/views_only.json`) owns the exact `!<id>` exclude lines
that keep the convert worker off it, Release (op `release`) and Release all views-only (op `release_views_only`) end the state.

Run: python -X utf8 -m unittest tools/preview/v2/test_views_only.py   (temp roots only; the real root and the live services are never touched)
"""
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
for _p in (HERE.parent, HERE, TOOLS, TOOLS / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import catalog  # noqa: E402
import convert_list  # noqa: E402
import progress  # noqa: E402
from test_phase4 import TempRoot  # noqa: E402
from test_v2 import V2Case  # noqa: E402


def fam(set_id):
    return [set_id, f'{set_id}_dwarf_male', f'{set_id}_human_male']


def excludes(set_id):
    return [f'!{i}' for i in fam(set_id)]


class MarkerTest(TempRoot):
    """convert_list.mark_views_only / clear_views_only against a temp root."""

    def setUp(self):
        super().setUp()
        for race in ('dwarf_male', 'human_male'):
            (self.root / 'base_views' / race).mkdir(parents=True, exist_ok=True)
            (self.root / 'base_views' / race / 'palette.json').write_text('{}')

    def lines(self):
        path = convert_list.list_path(self.root)
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else []

    def write(self, text):
        path = convert_list.list_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def test_the_marked_ids_are_exactly_the_ids_add_sets_would_write(self):
        marked = convert_list.mark_views_only(self.root, 'plate_01')
        self.assertEqual(marked['excludes'], excludes('plate_01'))
        self.assertEqual(self.lines(), excludes('plate_01'))
        other = self.root / 'second_root'
        (other / 'base_views').mkdir(parents=True)
        for race in ('dwarf_male', 'human_male'):
            (other / 'base_views' / race).mkdir()
            (other / 'base_views' / race / 'palette.json').write_text('{}')
        written = convert_list.add_sets(other, ['plate_01'])['added']
        self.assertEqual(['!' + line for line in written], marked['excludes'])

    def test_a_family_id_that_is_a_set_of_its_own_is_not_excluded(self):
        (self.root / 'concepts' / 'plate_01_dwarf_male').mkdir(parents=True)             # another independent set that ends in a race suffix
        marked = convert_list.mark_views_only(self.root, 'plate_01')
        self.assertEqual(marked['excludes'], ['!plate_01', '!plate_01_human_male'])
        self.assertNotIn('!plate_01_dwarf_male', self.lines())

    def test_wildcards_cannot_list_a_marked_set_and_release_lists_it(self):
        self.write('# keep\nplate_*\n!user_line\n')
        convert_list.mark_views_only(self.root, 'plate_01')
        pats = convert_list.patterns(self.root)
        self.assertEqual([convert_list.matches(i, pats) for i in fam('plate_01')], [False, False, False])
        self.assertTrue(convert_list.matches('plate_02', pats))                           # another set of the family is unaffected
        cleared = convert_list.clear_views_only(self.root, 'plate_01')
        self.assertEqual((cleared['was'], cleared['removed']), (True, excludes('plate_01')))
        self.assertEqual(self.lines(), ['# keep', 'plate_*', '!user_line'])               # exactly the marker's lines went
        self.assertEqual(convert_list.read_views_only(self.root), {})

    def test_an_exclude_of_the_user_is_never_owned_or_removed(self):
        self.write('!plate_01\n')
        marked = convert_list.mark_views_only(self.root, 'plate_01')
        self.assertEqual((marked['added'], marked['present']), (excludes('plate_01')[1:], ['!plate_01']))
        self.assertEqual(marked['excludes'], excludes('plate_01')[1:])
        convert_list.clear_views_only(self.root, 'plate_01')
        self.assertEqual(self.lines(), ['!plate_01'])

    def test_marking_twice_changes_nothing_and_clearing_an_unmarked_set_is_a_no_op(self):
        first = convert_list.mark_views_only(self.root, 'plate_01')
        again = convert_list.mark_views_only(self.root, 'plate_01')
        self.assertEqual((again['added'], again['excludes']), ([], first['excludes']))
        self.assertEqual(self.lines().count('!plate_01'), 1)
        self.assertEqual(convert_list.clear_views_only(self.root, 'never'), {'was': False, 'removed': []})

    def test_the_set_is_registered_like_an_approval(self):
        convert_list.mark_views_only(self.root, 'plate_01')
        data = convert_list.read_namespace(self.root)
        self.assertIn('plate_01', data['sets'])
        self.assertEqual(data['families'].get('plate_01_human_male'), 'plate_01')

    def test_an_unreadable_record_refuses_every_write_and_shows_nothing(self):
        path = convert_list.views_only_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        for bad in ('{"sets": ', '{"sets": []}', '{"sets": {"Bad Name": {}}}', '{"sets": {"x": {"excludes": ["plate"]}}}'):
            path.write_text(bad, encoding='utf-8')
            with self.assertRaises(convert_list.ViewsOnlyUnreadable):
                convert_list.mark_views_only(self.root, 'plate_01')
            with self.assertRaises(convert_list.ViewsOnlyUnreadable):
                convert_list.clear_views_only(self.root, 'plate_01')
            self.assertEqual(convert_list.read_views_only(self.root), {})
            self.assertEqual(self.lines(), [])                                             # nothing was written to the list either
        self.assertEqual(path.read_text(encoding='utf-8'), '{"sets": {"x": {"excludes": ["plate"]}}}')   # never replaced

    def test_a_bad_id_is_refused(self):
        for bad in ('', 'a b', '../x', 5):
            with self.assertRaises(ValueError):
                convert_list.mark_views_only(self.root, bad)

    def test_views_only_of_maps_a_job_id_back_to_its_set(self):
        suffixes = convert_list.family_suffixes(['dwarf_male', 'human_male'])
        marked = {'plate_01': {}}
        self.assertEqual([convert_list.views_only_of(p, marked, suffixes) for p in ('plate_01', 'plate_01_dwarf_male', 'plate_01_x', 'plate_011')],
                         ['plate_01', 'plate_01', None, None])

    def test_the_worker_rule_leaves_a_marked_set_alone(self):
        import convert_queue
        convert_list.mark_views_only(self.root, 'plate_01')
        self.write(self.lines() and '\n'.join(['plate_*'] + self.lines()) + '\n')
        pats = convert_list.patterns(self.root)
        for job_set in fam('plate_01'):
            self.assertFalse(convert_queue.listed(job_set, pats), job_set)                 # the worker's own predicate
        self.assertTrue(convert_queue.listed('plate_02', pats))


class ViewsOnlyApproveTest(V2Case):
    def lines(self):
        path = self.root / '.codex_jobs/_batch/convert_sets.txt'
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else []

    def views_only(self):
        return convert_list.read_views_only(self.root)

    def op(self, **body):
        return self.post('/api/v2/queue', body)

    def test_direct_approve_marks_and_never_lists(self):
        self.concept('one')
        status, result = self.act('concepts:one', 'approve', args={'views_only': True})
        self.assertEqual(status, 200, result)
        self.assertTrue((self.root / 'approved/one').is_dir())                              # the same move as an Approve
        self.assertIsNone(result['convert_list'])
        self.assertEqual(result['views_only']['added'], excludes('one'))
        self.assertEqual(self.lines(), excludes('one'))                                       # no allow line
        self.assertEqual(list(self.views_only()), ['one'])
        self.assertEqual(result['undo'], {'verb': 'unapprove', 'id': 'approved:one', 'args': {'to': 'concepts'}})
        self.assertEqual(convert_list.is_listed(self.root, 'one'), False)

    def test_provisional_and_archive_approve_do_the_same(self):
        self.concept('two', 'provisional')
        self.assertEqual(self.act('provisional:two', 'approve', args={'views_only': True})[0], 200)
        self.concept('three', 'archive/concepts')
        self.assertEqual(self.act('archive:three', 'approve', args={'views_only': True})[0], 200)
        self.assertEqual(sorted(self.views_only()), ['three', 'two'])
        self.assertEqual(self.lines(), excludes('two') + excludes('three'))

    def test_legacy_promote_marks_the_promoted_set(self):
        batch = self.root / 'concepts/batch'
        batch.mkdir(exist_ok=True)
        (batch / '01_plate__outfit.png').write_bytes(b'png')
        (batch / '01_plate.json').write_text('{"race_gender": "human_male"}')
        status, result = self.act('legacy:batch:01_plate', 'approve', args={'views_only': True})
        self.assertEqual(status, 200, result)
        self.assertTrue((self.root / 'approved/batch_01_plate').is_dir())
        self.assertEqual(list(self.views_only()), ['batch_01_plate'])
        self.assertEqual(self.lines(), excludes('batch_01_plate'))

    def test_a_failed_move_takes_the_marker_away_again(self):
        self.concept('one')
        with mock.patch.object(actions, 'direct_approve', side_effect=OSError('disk full')):
            status, _body = self.act('concepts:one', 'approve', args={'views_only': True})
        self.assertNotEqual(status, 200)
        self.assertEqual((self.views_only(), self.lines()), ({}, []))
        self.assertTrue((self.root / 'concepts/one').is_dir())

    def test_a_failed_legacy_promotion_takes_the_marker_away_again(self):
        batch = self.root / 'concepts/batch'
        batch.mkdir(exist_ok=True)
        (batch / '01_plate__outfit.png').write_bytes(b'png')
        (batch / '01_plate.json').write_text('{}')
        with mock.patch.object(actions, 'flat_move', side_effect=ValueError('promote failed')):
            status, _body = self.act('legacy:batch:01_plate', 'approve', args={'views_only': True})
        self.assertEqual(status, 400)
        self.assertEqual((self.views_only(), self.lines()), ({}, []))

    def test_an_unreadable_record_refuses_the_approval_before_anything_moves(self):
        path = convert_list.views_only_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('not json', encoding='utf-8')
        self.concept('one')
        status, body = self.act('concepts:one', 'approve', args={'views_only': True})
        self.assertNotEqual(status, 200, body)
        self.assertTrue((self.root / 'concepts/one').is_dir())
        self.assertEqual(self.lines(), [])

    def test_the_flag_is_checked(self):
        self.concept('one')
        self.assertEqual(self.act('concepts:one', 'approve', args={'views_only': 'yes'})[0], 400)
        self.assertEqual(self.act('concepts:one', 'provisional', args={'views_only': True})[0], 400)
        self.assertTrue((self.root / 'concepts/one').is_dir())
        status, result = self.act('concepts:one', 'approve', args={'views_only': False})      # false = an ordinary approval
        self.assertEqual((status, result['convert_list']['added']), (200, fam('one')))
        self.assertEqual((self.views_only(), self.lines()), ({}, fam('one')))

    def test_unapprove_ends_the_state_and_its_undo_stays_views_only(self):
        self.concept('one')
        self.act('concepts:one', 'approve', args={'views_only': True})
        status, result = self.act('approved:one', 'unapprove', args={'to': 'concepts'})
        self.assertEqual(status, 200, result)
        self.assertEqual((self.views_only(), self.lines()), ({}, []))                       # marker and its lines are gone
        self.assertEqual(result['views_only_cleared'], excludes('one'))
        self.assertEqual(result['undo'], {'verb': 'approve', 'id': 'concepts:one', 'args': {'views_only': True}})
        status, again = self.act(result['undo']['id'], result['undo']['verb'], args=result['undo']['args'])
        self.assertEqual(status, 200, again)
        self.assertEqual(list(self.views_only()), ['one'])                                  # the undo did not turn it into a converting approval
        self.assertEqual(self.lines(), excludes('one'))

    def test_an_ordinary_approve_of_an_ordinary_set_is_unchanged(self):
        self.concept('one')
        self.act('concepts:one', 'approve')
        status, result = self.act('approved:one', 'unapprove', args={'to': 'concepts'})
        self.assertEqual(result['undo'], {'verb': 'approve', 'id': 'concepts:one'})        # no args: still an ordinary approval
        self.assertNotIn('views_only_cleared', result)

    def test_a_stale_marker_does_not_hold_back_an_ordinary_approval(self):
        self.concept('one')
        convert_list.mark_views_only(self.root, 'one')                                        # e.g. left by an interrupted change
        status, result = self.act('concepts:one', 'approve')
        self.assertEqual(status, 200, result)
        self.assertEqual((self.views_only(), self.lines()), ({}, fam('one')))
        self.assertTrue(convert_list.is_listed(self.root, 'one'))

    def test_monsters_have_no_views_only(self):
        # the monster flow is its own allowlist (monsters_v2.perform): a views_only arg is simply not part of it
        import monsters_v2
        self.assertNotIn('views_only', open(monsters_v2.__file__, encoding='utf-8').read())


class ViewsOnlyProgressTest(V2Case):
    def op(self, **body):
        return self.post('/api/v2/queue', body)

    def lines(self):
        path = self.root / '.codex_jobs/_batch/convert_sets.txt'
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else []

    def staged(self, name, stage='multiview_ready'):
        self.concept(name)
        self.act(f'concepts:{name}', 'approve', args={'views_only': True})
        # (the supervisor would claim approved/<name>; the fixture stages the claimed job straight away)
        import shutil
        shutil.rmtree(self.root / 'approved' / name)
        return self.job(name, 'a1b2c3d4e5f6', stage, state='ready_for_tripo' if stage == 'multiview_ready' else 'generating_other_views')

    def test_a_staged_job_reads_views_only_and_is_not_taken(self):
        self.staged('r')
        unit, item = self.unit('r')
        self.assertEqual((unit['progress']['held_kind'], unit['progress']['held_reason'], unit['progress']['views_only']),
                         ('views_only', 'views only - Release to convert', True))
        self.assertEqual(item['card']['views_only'], {'state': 'done'})
        self.assertIn('views only: done, not converted', [b['text'] for b in item['card']['badges']])
        self.assertNotIn('not in convert list', [b['text'] for b in item['card']['badges']])
        self.assertEqual(item['card']['progress']['human_male']['outfit']['held_kind'], 'views_only')
        _s, queue = self.get('/api/v2/queue')
        self.assertEqual([(h['job'], h['reason'], h['views_only']) for h in queue['conversions']['held']], [('r--a1b2c3d4e5f6', 'views_only', 'r')])
        self.assertEqual(convert_list.pending_jobs(self.root), [])
        self.assertEqual(convert_list.eligible_jobs(self.root), [])

    def test_views_still_being_made_read_views_only_but_not_done(self):
        self.staged('p', 'processing_views')
        unit, item = self.unit('p')
        self.assertEqual((unit['progress']['views_only'], unit['progress']['held_kind']), (True, None))
        self.assertEqual(item['card']['views_only'], {'state': 'waiting'})
        self.assertIn('views only', [b['text'] for b in item['card']['badges']])

    def test_an_unclaimed_set_in_approved_shows_the_badge(self):
        self.concept('one')
        self.act('concepts:one', 'approve', args={'views_only': True})
        _s, state = self.get('/api/v2/state')
        card = next(c for c in state['tabs']['approved'] if c['name'] == 'one')
        self.assertIn('views only', [b['text'] for b in card['badges']])

    def test_release_lists_the_set_and_ends_the_state(self):
        self.staged('r')
        status, body = self.op(op='release', set='r')
        self.assertEqual(status, 200, body)
        self.assertEqual(body['views_only_cleared'], excludes('r'))
        self.assertNotIn('warning', body)                                                   # the marker's own lines do not read as "still excluded"
        self.assertEqual(body['excluded'], {})
        self.assertEqual(self.lines(), fam('r'))                                             # the marker's `!` lines are gone, the exact ids are listed
        self.assertEqual([convert_list.is_listed(self.root, i) for i in fam('r')], [True, True, True])
        self.assertEqual(convert_list.read_views_only(self.root), {})
        unit, item = self.unit('r')
        self.assertIsNone(unit['progress']['held_kind'])
        self.assertFalse(unit['progress']['views_only'])
        self.assertIsNone(item['card']['views_only'])
        self.assertEqual(len(convert_list.pending_jobs(self.root)), 1)                      # the worker would take it now

    def test_release_reports_an_exclude_of_the_user_that_still_matches(self):
        self.staged('r')
        with convert_list.list_path(self.root).open('a', encoding='utf-8') as handle:
            handle.write('!r*\n')
        status, body = self.op(op='release', set='r')
        self.assertEqual(status, 200, body)
        self.assertIn('still excluded by !r*', body['warning'])
        self.assertEqual(body['excluded'], {'r': ['!r*']})

    def test_release_all_views_only_releases_only_complete_sets(self):
        self.staged('done_one')
        self.staged('done_two')
        self.staged('busy', 'processing_views')
        self.concept('early')                                                               # approved but not claimed yet
        self.act('concepts:early', 'approve', args={'views_only': True})
        status, body = self.op(op='release_views_only')
        self.assertEqual(status, 200, body)
        self.assertEqual(body['released'], ['done_one', 'done_two'])
        self.assertEqual(body['skipped'], {'busy': 'its views are not complete yet', 'early': 'not claimed yet, or in the trash'})
        self.assertEqual(body['failed'], {})
        self.assertEqual(sorted(convert_list.read_views_only(self.root)), ['busy', 'early'])
        self.assertTrue(convert_list.is_listed(self.root, 'done_one') and convert_list.is_listed(self.root, 'done_two'))
        self.assertFalse(convert_list.is_listed(self.root, 'busy'))
        self.assertEqual(self.op(op='release_views_only')[1]['released'], [])               # nothing left that is complete

    def test_release_all_views_only_obeys_the_list_the_client_confirmed(self):
        self.staged('one')
        self.staged('two')
        status, body = self.op(op='release_views_only', sets=['one', 'ordinary'])
        self.assertEqual((status, body['released'], body['skipped']), (200, ['one'], {'ordinary': 'not a views-only set (any more)'}))
        self.assertEqual(list(convert_list.read_views_only(self.root)), ['two'])
        self.assertEqual(self.op(op='release_views_only', sets='one')[0], 400)
        self.assertEqual(self.op(op='release_views_only', sets=['Bad Name'])[0], 400)

    def test_a_supervisor_hold_or_an_error_keeps_a_set_out_of_release_all(self):
        self.staged('r')
        with mock.patch.object(progress, 'unit_views_complete', return_value=False):
            self.assertEqual(self.op(op='release_views_only')[1]['released'], [])
        self.assertEqual(self.op(op='release_views_only')[1]['released'], ['r'])

    def test_a_trashed_views_only_set_cannot_be_released_and_keeps_its_marker(self):
        import set_trash
        self.staged('r')
        with mock.patch.object(set_trash, 'is_trashed', return_value=True):
            status, body = self.op(op='release', set='r')
        self.assertNotEqual(status, 200)
        self.assertEqual(list(convert_list.read_views_only(self.root)), ['r'])
        self.assertEqual(self.lines(), excludes('r'))

    def test_pure_helpers(self):
        done = {'status': 'ready', 'progress': {'views_total': 4, 'views_done': 4, 'error': None, 'held_kind': 'views_only', 'views_only': True}}
        self.assertTrue(progress.unit_views_complete(done))
        for change in ({'views_done': 3}, {'views_total': 0}, {'error': 'x'}, {'held_kind': 'supervisor'}):
            self.assertFalse(progress.unit_views_complete({**done, 'progress': {**done['progress'], **change}}), change)
        self.assertFalse(progress.unit_views_complete({**done, 'status': 'missing'}))
        self.assertIsNone(progress.views_only_state([{**done, 'progress': {**done['progress'], 'views_only': False}}]))
        self.assertEqual(progress.views_only_state([done]), 'done')
        self.assertEqual(progress.views_only_state([done, {**done, 'status': 'views', 'progress': {**done['progress'], 'views_done': 1}}]), 'waiting')
        self.assertEqual(progress.views_only_state([{'status': 'dropped', 'progress': None}, done]), 'done')


class RecoveryTest(V2Case):
    def intent(self, **extra):
        """An interrupted legacy approve (the intent file as flat_move writes it) whose promotion is in approved/ with its mark."""
        import guard
        folder = self.root / 'approved' / 'batch_01_plate'
        folder.mkdir(parents=True)
        (folder / '.preview-promotion.json').write_text(json.dumps({'promotion_id': 'abc'}))
        rec = {'id': 'feed00000000beef', 'kind': 'flat_move', 'verb': 'approve', 'label': 'approve 01_plate', 'files': [], 'sidecar': None,
               'approved_set': 'batch_01_plate', 'promotion_id': 'abc', 'promoted': True, 'created': '2026-12-05T00:00:00+00:00', 'pid': 1} | extra
        guard.write_atomic(guard.intents_dir(self.root) / 'feed00000000beef.json', json.dumps(rec).encode())
        return 'intent:feed00000000beef'

    def lines(self):
        path = self.root / '.codex_jobs/_batch/convert_sets.txt'
        return path.read_text(encoding='utf-8').splitlines() if path.exists() else []

    def test_completing_an_interrupted_views_only_approval_marks_instead_of_listing(self):
        status, body = self.act(self.intent(views_only=True), 'complete')
        self.assertEqual(status, 200, body)
        self.assertEqual(list(convert_list.read_views_only(self.root)), ['batch_01_plate'])
        self.assertEqual(self.lines(), excludes('batch_01_plate'))
        self.assertFalse(convert_list.is_listed(self.root, 'batch_01_plate'))

    def test_completing_an_interrupted_ordinary_approval_still_lists(self):
        status, body = self.act(self.intent(), 'complete')
        self.assertEqual(status, 200, body)
        self.assertEqual((convert_list.read_views_only(self.root), self.lines()), ({}, fam('batch_01_plate')))

    def test_rolling_back_an_interrupted_views_only_approval_clears_the_marker(self):
        convert_list.mark_views_only(self.root, 'batch_01_plate')
        status, body = self.act(self.intent(views_only=True), 'rollback')
        self.assertEqual(status, 200, body)
        self.assertEqual((convert_list.read_views_only(self.root), self.lines()), ({}, []))
        self.assertFalse((self.root / 'approved' / 'batch_01_plate').exists())            # (the promotion was withdrawn as before)

    def test_the_helper_marks_without_listing(self):
        result = actions.mark_views_only_result(self.root, 'batch_01_plate', {'ok': True})
        self.assertEqual(result['views_only']['excludes'], excludes('batch_01_plate'))
        self.assertFalse(convert_list.is_listed(self.root, 'batch_01_plate'))


if __name__ == '__main__':
    unittest.main()
