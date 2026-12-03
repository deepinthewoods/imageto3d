"""Tests of the trash for claimed sets (set_trash.py, DESIGN.md section 7): the set verbs `trash` / `restore` at every claimed stage
(Approved in progress, 3D, 3D with queued builds, Aligned, Completed), what stops the processing (convert-list excludes, withdrawn task
descriptors, cancelled builds, enforce), the refusals while something of the set runs, Recovery of an interrupted trash, and data safety
(no file of the set is moved, changed or deleted; links stay links; Restore leaves the project byte for byte as it was).

Run: python -m unittest tools/preview/v2/test_set_trash.py   (temp roots only; the real root is never touched)
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock
import uuid

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import catalog  # noqa: E402
import convert_list  # noqa: E402
import guard  # noqa: E402
import set_trash  # noqa: E402
import taskqueue  # noqa: E402
from claim_lock import claim_lock  # noqa: E402
from test_phase3 import Phase3Case  # noqa: E402

LIST = '# Sets the conversion workers convert\r\ns\r\nother\r\nnoble_*\r\n'
# what a trash / restore may touch besides the convert list and the task descriptors: the app's own state and lock files
IGNORED = ('trash/sets/', '.codex_jobs/_app/', '.codex_jobs/_batch/claim_locks/', '.codex_jobs/_batch/convert_sets.lock', 'tools/preview/actions.jsonl',
           'tools/preview/cache/')


class TrashCase(Phase3Case):
    def setUp(self):
        super().setUp()
        self.old_settle = set_trash.SETTLE
        set_trash.SETTLE = 0
        self.batch = self.root / '.codex_jobs' / '_batch'
        for name in ('tasks', 'status', 'convert_locks'):
            (self.batch / name).mkdir(parents=True, exist_ok=True)
        self.list_file = self.batch / 'convert_sets.txt'
        self.list_file.write_bytes(LIST.encode())

    def tearDown(self):
        set_trash.SETTLE = self.old_settle
        super().tearDown()

    # ------------------------------------------------------------------------------------------------------------ helpers
    def tabs(self):
        catalog.invalidate()
        return {tab: {c['id']: c for c in cards} for tab, cards in self.get('/api/v2/state')[1]['tabs'].items()}

    def task(self, name, state=None, outputs=(), **status):
        """A view-runner task descriptor (and its status file when `state` is given)."""
        (self.batch / 'tasks' / f'{name}.json').write_text(json.dumps({'name': name, 'priority': 2, 'outputs': list(outputs), 'max_attempts': 3}))
        if state:
            (self.batch / 'status' / f'{name}.json').write_text(json.dumps({'state': state, 'attempts': 0, 'jobs': []} | status))

    def task_names(self):
        return sorted(p.stem for p in (self.batch / 'tasks').glob('*.json'))

    def held(self, name='s'):
        return sorted(p.stem for p in (self.root / 'trash' / 'sets' / name / 'tasks').glob('*.json'))

    def lines(self):
        return convert_list.patterns(self.root)

    def tree(self):
        """{relative path: sha256} of every file of the project the trash has no business changing (links are followed: their bytes count)."""
        out = {}
        for path in sorted(self.root.rglob('*')):
            rel = path.relative_to(self.root).as_posix()
            if path.is_dir() or rel.startswith(IGNORED) or rel.endswith('.lock'):
                continue
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        return out

    def marker(self, name='s'):
        return json.loads((self.root / 'trash' / 'sets' / name / 'trashed.json').read_text())

    def trash(self, name='s'):
        return self.act(f'set:{name}', 'trash')

    def restore(self, name='s'):
        return self.act(f'set:{name}', 'restore')

    def assert_trashed(self, name, stage):
        tabs = self.tabs()
        for tab in ('concepts', 'provisional', 'approved', '3d', 'aligned', 'completed'):
            self.assertNotIn(f'set:{name}', tabs[tab], tab)
        card = tabs['trash'][f'set:{name}']
        self.assertEqual((card['stage'], card['actions'], card['model']), ('trash', ['restore'], None), card)
        self.assertIn(f'trashed from {catalog.STAGE_LABELS[stage]}', [b['text'] for b in card['badges']])
        self.assertIsNone(catalog.derive_one(self.root, name))                       # no verb, write or reconcile step sees it
        self.assertNotIn(name, catalog.derive_all(self.root)['sets'])
        return card

    def assert_live(self, name, stage):
        tabs = self.tabs()
        self.assertNotIn(f'set:{name}', tabs['trash'])
        self.assertIn(f'set:{name}', tabs[stage])
        self.assertEqual(tabs[stage][f'set:{name}']['actions'], ['trash'])
        self.assertFalse(set_trash.is_trashed(self.root, name))

    def nothing_pending(self):
        self.assertEqual(guard.list_intents(self.root), [])


# ============================================================================================================== each stage

class StageTests(TrashCase):
    def test_approved_in_progress_trash_stops_everything_and_restore_puts_it_back(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.job('other', 'k1', 'multiview_ready', (('human_male', 'outfit'),), state='ready')
        self.fronts('s', 'dwarf_male')                                               # the other race's front: pending
        self.task('views--s--human_male--outfit', 'pending')
        self.task('views--other--human_male--outfit', 'done')
        (self.root / 'concepts' / 's' / 'dwarf_male').mkdir(parents=True)             # a front waiting for gate 1
        (self.root / 'concepts' / 's' / 'dwarf_male' / 'outfit_front.png').write_bytes(b'png')
        self.assertEqual(self.tabs()['approved']['set:s']['actions'], ['trash'])
        before, statuses = self.tree(), {p.name: p.read_bytes() for p in (self.batch / 'status').glob('*.json')}

        status, body = self.trash()
        self.assertEqual((status, body.get('stage_before'), body.get('undo')), (200, 'approved', {'verb': 'restore', 'id': 'set:s'}), body)
        self.assert_trashed('s', 'approved')
        self.assertNotIn('s', [c['name'] for c in self.tabs()['concepts'].values()])   # its leftover race fronts are no concept card
        # conversions: the exact family ids are excluded (an exclude wins over every allow pattern), nobody else's
        self.assertEqual(body['excludes'], ['!s', '!s_dwarf_male', '!s_human_male'])
        self.assertFalse(any(convert_list.matches(i, self.lines()) for i in ('s', 's_human_male', 's_dwarf_male')))
        self.assertTrue(convert_list.matches('other', self.lines()) and convert_list.matches('noble_1', self.lines()))
        self.assertEqual([j['job'] for j in convert_list.pending_jobs(self.root)], ['other--k1'])
        # views / fronts / claims: the set's descriptors are withdrawn, their status files untouched, other sets' tasks stay
        self.assertEqual(self.task_names(), ['views--other--human_male--outfit'])
        self.assertEqual(self.held(), ['fronts--s--dwarf_male', 'views--s--human_male--outfit'])
        self.assertEqual({p.name: p.read_bytes() for p in (self.batch / 'status').glob('*.json')}, statuses)
        # nothing of the set moved, changed or was deleted: only the convert list and the two descriptors differ
        after = self.tree()
        self.assertEqual({k for k in before if before[k] != after.get(k)},
                         {'.codex_jobs/_batch/convert_sets.txt', '.codex_jobs/_batch/tasks/fronts--s--dwarf_male.json',
                          '.codex_jobs/_batch/tasks/views--s--human_male--outfit.json'})
        self.assertEqual(set(after) - set(before), set())
        record = self.marker()
        self.assertEqual((record['stage'], record['jobs'], record['tasks']),
                         ('approved', ['processing_views/s--j1'], ['fronts--s--dwarf_male', 'views--s--human_male--outfit']))
        # the trashed set is no set for any other verb or write
        for status, body in (self.act('set:s', 'drop_race', rev=0, args={'race': 'human_male'}), self.trash(),
                             self.post('/api/v2/lod', {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': 'j1', 'rev': 0}),
                             self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 50, 'rev': 0}),
                             self.post('/api/v2/queue', {'op': 'release', 'set': 's'})):
            self.assertEqual((status, body.get('code')), (409, 'trashed'), body)
        # the Trash tab's dialog: fronts and the record
        status, item = self.get('/api/v2/item?id=set:s')
        self.assertEqual((status, item['stage'], item['actions']), (200, 'trash', ['restore']))
        self.assertEqual(item['detail']['races'][0]['info']['trash']['from_stage'], 'approved')
        self.assertIn('front', item['detail']['races'][0]['images']['outfit'])

        status, body = self.restore()
        self.assertEqual((status, body.get('stage'), body.get('tasks_restored'), body.get('undo')), (200, 'approved', 2, None), body)
        self.assertNotIn('warning', body)
        self.assert_live('s', 'approved')
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())                  # exactly the lines the trash added are gone
        self.assertEqual(self.tree(), before)                                         # byte for byte as it was
        self.assertEqual(self.held(), [])
        folder = self.root / 'trash' / 'sets' / 's'
        self.assertFalse((folder / 'trashed.json').exists())
        self.assertEqual(len(list(folder.glob('restored-*.json'))), 1)                # the record is kept as history
        self.nothing_pending()
        self.assertEqual(self.trash()[0], 200)                                        # and it can be trashed again
        self.assertEqual(self.restore()[0], 200)
        self.assertEqual(self.tree(), before)

    def test_3d_trash_and_restore_keeps_picks_links_and_rev(self):
        self.full_set('s', 'j1')
        self.assertEqual(self.lod('s', 0, race='human_male', module='outfit', lod='0p4')[0], 200)
        module = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        offload = Path(self.temp.name) / 'offload_drive' / 'source.glb'               # the offload drive: outside the project
        offload.parent.mkdir()
        offload.write_bytes(b'highpoly' * 100)
        os.link(offload, module / 'download.glb')                                     # a hard link, as the backend download beside source.glb
        linked = False
        try:
            os.symlink(offload, module / 'source.glb')                                # (needs the symlink privilege on Windows)
            linked = True
        except OSError:
            pass
        before, rev = self.tree(), self.item('s')['rev']
        self.assertEqual(self.tabs()['3d']['set:s']['actions'], ['trash'])

        status, body = self.trash()
        self.assertEqual((status, body['stage_before']), (200, '3d'), body)
        self.assert_trashed('s', '3d')
        self.assertEqual(self.marker()['models'], ['models/s'])
        self.assertTrue(os.path.samefile(offload, module / 'download.glb'))           # still the same file, not a copy
        self.assertEqual(os.stat(offload).st_nlink, 2)
        if linked:
            self.assertTrue((module / 'source.glb').is_symlink())
            self.assertEqual(Path(os.readlink(module / 'source.glb')).name, 'source.glb')
        self.assertEqual({k for k in before if before[k] != self.tree().get(k)}, {'.codex_jobs/_batch/convert_sets.txt'})
        self.assertEqual(self.get('/api/v2/layers?race=human_male')[1]['layers'], [])

        status, body = self.restore()
        self.assertEqual((status, body['stage'], body['stage_before']), (200, '3d', '3d'), body)
        self.assert_live('s', '3d')
        self.assertEqual(self.tree(), before)
        item = self.item('s')
        self.assertEqual(item['rev'], rev)                                            # no decision changed
        self.assertEqual(self.unit('s')[0]['lod'], '0p4')
        self.assertEqual(os.stat(offload).st_nlink, 2)

    def test_3d_building_queued_builds_are_cancelled_and_queued_again_after_restore(self):
        self.sets_ready('s')
        self.assertEqual(self.approve('s', 0)[0], 200)
        queue = taskqueue.for_root(self.root)
        self.assertEqual(len(queue.tasks(state='queued', set_name='s')), 2)
        orch = self.orch()
        self.assertEqual(self.trash()[0], 200)
        self.assert_trashed('s', '3d')
        self.assertEqual(queue.tasks(state='queued', set_name='s'), [])
        self.assertEqual({t['state'] for t in queue.tasks(set_name='s')}, {'cancelled'})
        task = queue.tasks(set_name='s')[0]
        self.assertFalse(actions.task_approved(self.root, task))                      # never (re)started while it is in the trash
        out = orch.reconcile()
        self.assertEqual((out['queued'], out['errors']), ({}, []))                    # nothing is queued for a trashed set
        self.assertEqual(queue.tasks(state='queued'), [])                             # (its bare builds are not needed by anyone either)
        status, body = self.post('/api/v2/queue', {'op': 'retry', 'id': task['id']})
        self.assertEqual(status, 400, body)                                           # a cancelled build of a trashed set cannot be retried

        self.assertEqual(self.restore()[0], 200)
        out = orch.reconcile()
        self.assertEqual(sorted(out['queued']), ['s'])                                # the reconcile step queues the missing builds again
        self.assertEqual(len(queue.tasks(state='queued', set_name='s')), 2)
        self.started.append(orch)
        self.idle_value = 1000.0
        self.drive(orch, self.settled)
        self.assert_live('s', 'aligned')

    def test_aligned_trash_and_restore(self):
        self.approve_and_build('s')
        self.assertEqual(self.item('s')['stage'], 'aligned')
        # (an outfit on a body with legs: outfit + the outfit above each shoe join + the two shoe pairs, tools/layers "Outfit shoes")
        self.assertEqual(len(self.get('/api/v2/layers?race=human_male')[1]['layers']), 7)
        before = self.tree()
        self.assertEqual(self.trash()[0], 200)
        self.assert_trashed('s', 'aligned')
        self.assertEqual(self.get('/api/v2/layers?race=human_male')[1]['layers'], [])    # no donor / Mix layer of a trashed set
        self.assertEqual(self.orch().reconcile()['queued'], {})
        status, body = self.act('set:s', 'rebuild', rev=1)
        self.assertEqual((status, body.get('code')), (409, 'trashed'), body)
        self.assertEqual(self.restore()[1]['stage'], 'aligned')
        self.assert_live('s', 'aligned')
        self.assertEqual(self.tree(), before)
        self.assertEqual(len(self.get('/api/v2/layers?race=human_male')[1]['layers']), 7)
        self.assertEqual(self.approve_aligned('s')[1].get('stage'), 'completed')         # and it goes on from where it was

    def test_completed_trash_and_restore_keeps_the_manifest(self):
        orch, _ = self.completed_set('s')
        ready = self.root / 'models' / 's' / 'ready.json'
        manifest, before = ready.read_bytes(), self.tree()
        self.assertEqual(self.tabs()['completed']['set:s']['actions'], ['trash'])
        status, body = self.trash()
        self.assertEqual((status, body['stage_before']), (200, 'completed'), body)
        self.assert_trashed('s', 'completed')
        out = orch.reconcile()
        self.assertEqual((out['revoked'], out['quarantined'], out['errors']), ([], [], []))
        self.assertEqual(ready.read_bytes(), manifest)                                # in place and untouched (never revoked while trashed)
        status, body = self.restore()
        self.assertEqual((status, body['stage']), (200, 'completed'), body)
        self.assert_live('s', 'completed')
        self.assertEqual(self.tree(), before)
        self.assertEqual(orch.reconcile()['revoked'], [])


# ================================================================================================================ refusals

class RefusalTests(TrashCase):
    def staged(self):
        self.job('s', 'j1', 'processing', (('human_male', 'outfit'),), state='converting')
        self.task('views--s--human_male--outfit', 'done')
        return self.tree()

    def refused(self, before, word, code='active'):
        status, body = self.trash()
        self.assertEqual((status, body.get('code')), (409, code), body)
        self.assertIn(word, body['error'])
        self.assertEqual(self.tree(), before)                                         # nothing changed: no exclude, no withdrawn descriptor
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())
        self.assertFalse(set_trash.is_trashed(self.root, 's'))
        self.assertIn('set:s', self.tabs()['approved'])
        self.nothing_pending()
        return body

    def test_refused_while_the_convert_worker_has_the_job(self):
        before = self.staged()
        lock = self.batch / 'convert_locks' / 's--j1.lock'
        lock.write_text(str(os.getpid()))                                             # a live holder
        body = self.refused(before, 'converting s--j1')
        self.assertIn('Nothing was changed', body['error'])
        self.assertTrue(body['changes'])
        lock.write_text('999999999')                                                  # a dead holder's lock is no conversion
        self.assertEqual(self.trash()[0], 200)

    def test_refused_while_a_module_is_being_converted(self):
        self.staged()
        locks = self.root / 'models' / 's' / 'j1' / '.module_locks'
        locks.mkdir(parents=True)
        (locks / 'human_male__outfit.lock').write_text(str(os.getpid()))
        self.refused(self.tree(), 'human_male/outfit of s--j1 is being converted')

    def test_refused_while_a_colab_module_is_in_flight(self):
        self.staged()
        module = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        module.mkdir(parents=True)
        (module / 'colab_state.json').write_text(json.dumps({'state': 'generating'}))
        self.refused(self.tree(), 'is on Colab')
        (module / 'colab_state.json').write_text(json.dumps({'state': 'failed', 'error': 'x'}))     # nothing runs for a failed module
        self.assertEqual(self.trash()[0], 200)

    def test_refused_while_a_view_job_runs(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        for state in ('running', 'launching'):
            self.task('views--s--human_male--outfit', state, jobs=[{'job': 'views--s--human_male--outfit-a01'}])
            self.refused(self.tree(), 'the view runner is generating views--s--human_male--outfit')
        self.task('views--s--human_male--outfit', 'pending')
        self.assertEqual(self.trash()[0], 200)

    def test_refused_while_a_layer_build_runs(self):
        self.full_set('s', 'j1')
        queue = taskqueue.for_root(self.root)
        task_id = queue.enqueue('layers', 'k-run', 's', 'human_male/outfit', {})
        token = uuid.uuid4().hex
        self.assertTrue(queue.claim(task_id, token, None) and queue.mark_running(task_id, token, None, None))
        status, body = self.trash()
        self.assertEqual((status, body.get('code')), (409, 'active'), body)
        self.assertIn('the layer build of human_male/outfit is running', body['error'])
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())
        self.nothing_pending()
        self.assertTrue(queue.finish(task_id, token, False, {}, 'x'))
        self.assertEqual(self.trash()[0], 200)

    def test_refused_while_the_set_is_being_claimed(self):
        before = self.staged()
        with claim_lock(self.root, 's'):
            self.refused(before, 'being claimed', code='busy')

    def test_a_conversion_that_starts_between_the_excludes_and_the_check_rolls_the_trash_back(self):
        """The worker read the list just before the excludes were written and took the job: seen by the second check, everything is undone."""
        before = self.staged()
        real = convert_list.add_excludes

        def add_then_claim(root, ids):
            out = real(root, ids)
            (self.batch / 'convert_locks' / 's--j1.lock').write_text(str(os.getpid()))
            return out
        with mock.patch.object(convert_list, 'add_excludes', add_then_claim):
            status, body = self.trash()
        self.assertEqual((status, body.get('code')), (409, 'active'), body)
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())                  # the excludes it added are gone again
        self.assertEqual(self.task_names(), ['views--s--human_male--outfit'])
        self.assertFalse(set_trash.is_trashed(self.root, 's'))
        self.nothing_pending()
        (self.batch / 'convert_locks' / 's--j1.lock').unlink()
        self.assertEqual(self.tree(), before)

    def test_a_submitted_conversion_that_is_not_finished_is_named_not_refused(self):
        """A paid generation that waits at the provider (a submission record, no live lock) cannot be stopped and does not run here: the
        trash goes through and says that it is only collected after a Restore."""
        self.job('s', 'j1', 'processing', (('human_male', 'outfit'), ('dwarf_male', 'outfit')), state='converting')
        self.reduce('s', 'j1', 'dwarf_male', 'outfit')
        for race in ('human_male', 'dwarf_male'):
            module = self.root / 'models' / 's' / 'j1' / race / 'outfit'
            module.mkdir(parents=True, exist_ok=True)
            (module / 'studio_submission.json').write_text(json.dumps({'backend': 'hyper3d', 'stage': 'submitted'}))
        status, body = self.trash()
        self.assertEqual(status, 200, body)
        self.assertIn('human_male/outfit of s--j1 (hyper3d)', body['warning'])
        self.assertNotIn('dwarf_male', body['warning'])                               # reduced: finished
        self.assertIn('only collected and reduced after a Restore', body['warning'])
        self.assert_trashed('s', 'approved')

    def test_unknown_twice_and_wrong_ids(self):
        self.full_set('s', 'j1')
        self.concept('c1')
        self.assertEqual(self.trash('nope')[0], 404)
        self.assertEqual(self.restore('s')[0], 404)                                   # not in the trash
        self.assertFalse((self.root / 'trash' / 'sets' / 'nope').exists())
        self.assertFalse((self.root / 'models' / 'nope').exists())                    # nothing was created for an unknown set
        for item_id in ('concepts:c1', 'approved:c1', 'trash:c1'):
            self.assertEqual(self.act(item_id, 'trash')[0], 400)                      # a set verb only
        self.assertEqual(self.trash()[0], 200)
        status, body = self.trash()
        self.assertEqual((status, body['code']), (409, 'trashed'))
        self.assertIn(('set', 'trash'), actions.ALLOWED)
        self.assertIn(('set', 'restore'), actions.ALLOWED)

    def test_an_approval_never_reuses_the_id_of_a_trashed_set(self):
        self.full_set('s', 'j1')
        self.assertEqual(self.trash()[0], 200)
        self.concept('s')
        for verb in ('approve',):
            status, body = self.act('concepts:s', verb)
            self.assertEqual((status, body.get('code')), (409, 'trashed'), body)
        self.assertTrue((self.root / 'concepts' / 's').is_dir())
        self.assertFalse((self.root / 'approved' / 's').exists())


# ================================================================================================================ excludes

class ExcludeTests(TrashCase):
    def test_only_the_sets_own_ids_are_excluded_and_only_the_added_lines_are_lifted(self):
        self.full_set('s', 'j1')
        self.job('s', 'g1', 'completed', (('dwarf_male', 'outfit'),), state='converted', suffix='_dwarf_male', extra={'parent_set': 's'})
        self.concept('s_human_male')                                                  # an independent set that only LOOKS like a family id
        self.list_file.write_bytes(b'# list\ns\n!s\n  !s_dwarf_male  \n')              # the user excluded two of them before
        status, body = self.trash()
        self.assertEqual(status, 200, body)
        self.assertEqual(body['excludes'], [])                                        # nothing to add: both lines were there
        record = self.marker()
        self.assertEqual((record['excludes'], record['excludes_present']), ([], ['!s', '!s_dwarf_male']))
        self.assertNotIn('!s_human_male', self.lines())                               # never another set's id
        status, body = self.restore()
        self.assertEqual(status, 200, body)
        self.assertEqual(self.list_file.read_bytes(), b'# list\ns\n!s\n  !s_dwarf_male  \n')      # the user's own excludes stay
        self.assertIn('still excluded from conversion by !s', body['warning'])

    def test_add_and_remove_excludes_touch_nothing_else(self):
        raw = b'# keep me\r\n\r\ns\r\n#!s\r\nplate_*\r\n!keep\r\n'
        self.list_file.write_bytes(raw)
        out = convert_list.add_excludes(self.root, ['s', 's_gnome', 'keep'])
        self.assertEqual(out, {'added': ['!s', '!s_gnome'], 'present': ['!keep']})
        self.assertEqual(self.list_file.read_bytes(), raw + b'!s\r\n!s_gnome\r\n')
        self.assertEqual(convert_list.add_excludes(self.root, ['s'])['added'], [])    # idempotent
        self.assertEqual(convert_list.remove_excludes(self.root, out['added']), ['!s', '!s_gnome'])
        self.assertEqual(self.list_file.read_bytes(), raw)                            # the commented `#!s` and `!keep` are untouched
        self.assertEqual(convert_list.remove_excludes(self.root, out['added']), [])
        for bad in (['s'], ['!s*'], ['!'], ['# x'], ['!a b']):
            with self.assertRaises(ValueError):
                convert_list.remove_excludes(self.root, bad)                          # never an allow line, never a wildcard
        with self.assertRaises(ValueError):
            convert_list.add_excludes(self.root, ['s*'])
        self.list_file.unlink()
        self.assertEqual(convert_list.remove_excludes(self.root, ['!s']), [])
        self.assertEqual(convert_list.add_excludes(self.root, ['s'])['added'], ['!s'])
        self.assertEqual(self.list_file.read_bytes(), b'!s\n')


# ================================================================================================================= enforce

class EnforceTests(TrashCase):
    def test_reconcile_keeps_a_trashed_set_stopped(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        self.assertEqual(self.trash()[0], 200)
        orch = self.orch()
        self.assertEqual(orch.reconcile()['trash'], {})                               # nothing to do
        # a supervisor pass that was already running queues the next race's views; the user removes an exclude by hand; a new job appears
        self.task('views--s--dwarf_male--outfit', 'pending')
        self.task('fronts--s--dwarf_male', 'running', jobs=[{'job': 'fronts--s--dwarf_male-a01'}])       # in flight: cannot be stopped
        self.task('views--other--human_male--outfit', 'pending')
        self.job('s', 'g1', 'processing_views', (('dwarf_male', 'outfit'),), suffix='_x', extra={'parent_set': 's'})
        self.list_file.write_bytes(self.list_file.read_bytes().replace(b'!s\r\n', b''))
        self.assertTrue(convert_list.matches('s', self.lines()))
        out = orch.reconcile()
        self.assertEqual(out['trash'], {'withdrawn': {'s': ['views--s--dwarf_male--outfit']}, 'excluded': {'s': ['!s', '!s_x']}})
        self.assertFalse(convert_list.matches('s', self.lines()) or convert_list.matches('s_x', self.lines()))
        self.assertEqual(self.task_names(), ['fronts--s--dwarf_male', 'views--other--human_male--outfit'])
        self.assertEqual(self.marker()['tasks'], ['views--s--dwarf_male--outfit', 'views--s--human_male--outfit'])
        self.assertEqual(orch.reconcile()['trash'], {})                               # idempotent
        (self.batch / 'status' / 'fronts--s--dwarf_male.json').write_text(json.dumps({'state': 'done'}))     # its Codex job finished
        self.assertEqual(orch.reconcile()['trash'], {'withdrawn': {'s': ['fronts--s--dwarf_male']}})
        self.assert_trashed('s', 'approved')

        status, body = self.restore()
        self.assertEqual((status, body['tasks_restored']), (200, 3), body)
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())                  # what enforce added is lifted too
        self.assertEqual(self.task_names(), ['fronts--s--dwarf_male', 'views--other--human_male--outfit', 'views--s--dwarf_male--outfit',
                                             'views--s--human_male--outfit'])
        self.assertEqual(orch.reconcile()['trash'], {})                               # a restored set is left alone

    def test_a_task_cancelled_by_its_withdrawal_is_pending_again_after_restore(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        self.task('views--s--human_male--outfit-r2', 'cancelled', reason='guard: withdrawn')       # cancelled for another reason: stays
        self.assertEqual(self.trash()[0], 200)
        status_file = self.batch / 'status' / 'views--s--human_male--outfit.json'
        # the runner was about to launch it when its descriptor went away (tools/view_batch.py launch_withdrawn)
        status_file.write_text(json.dumps({'state': 'cancelled', 'reason': 'task withdrawn', 'attempts': 1, 'jobs': []}))
        self.assertEqual(self.restore()[0], 200)
        self.assertEqual(json.loads(status_file.read_text()), {'state': 'pending', 'attempts': 1, 'jobs': []})
        self.assertEqual(json.loads((self.batch / 'status' / 'views--s--human_male--outfit-r2.json').read_text())['state'], 'cancelled')

    def test_a_descriptor_created_again_while_trashed_is_kept_and_the_old_one_set_aside(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        self.assertEqual(self.trash()[0], 200)
        self.task('views--s--human_male--outfit', 'running')                          # made again and already running: enforce leaves it
        newer = (self.batch / 'tasks' / 'views--s--human_male--outfit.json').read_bytes()
        self.assertEqual(self.orch().reconcile()['trash'], {})
        status, body = self.restore()
        self.assertEqual((status, body['tasks_restored'], len(body['superseded'])), (200, 0, 1), body)
        self.assertIn('created again', body['warning'])
        self.assertEqual((self.batch / 'tasks' / 'views--s--human_male--outfit.json').read_bytes(), newer)
        self.assertTrue((self.root / body['superseded'][0]).is_file())                # never deleted


# ================================================================================================================ recovery

class RecoveryTests(TrashCase):
    def interrupted(self):
        """A trash whose last step AND whose rollback failed: the intent stays as a Recovery card."""
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        before = self.tree()
        with mock.patch.object(set_trash, '_write_marker', side_effect=OSError('disk full')), \
                mock.patch.object(set_trash, '_to_live', side_effect=OSError('still broken')):
            status, body = self.trash()
        self.assertEqual(status, 400, body)
        intents = guard.list_intents(self.root)
        self.assertEqual([(i['kind'], i['verb'], i['set']) for i in intents], [('set_trash', 'trash', 's')])
        tabs = self.tabs()
        card = tabs['trash'][f'intent:{intents[0]["id"]}']
        self.assertEqual((card['kind'], card['actions']), ('recovery', ['complete', 'rollback']))
        self.assertIn('set s read-only', [b['text'] for b in card['badges']])
        live = tabs['approved']['set:s']                                              # half done: still shown where it was, read-only
        self.assertEqual(live['actions'], [])
        self.assertIn('recovering: read-only', [b['text'] for b in live['badges']])
        status, body = self.trash()
        self.assertEqual((status, body['code']), (409, 'recovering'), body)
        self.assertEqual(self.orch().reconcile()['trash'], {})                        # enforce leaves an unresolved set alone
        return before, f'intent:{intents[0]["id"]}'

    def test_interrupted_trash_complete(self):
        _before, intent = self.interrupted()
        status, body = self.act(intent, 'complete')
        self.assertEqual(status, 200, body)
        self.nothing_pending()
        self.assert_trashed('s', 'approved')
        self.assertEqual(self.held(), ['views--s--human_male--outfit'])
        self.assertFalse(convert_list.matches('s', self.lines()))
        self.assertEqual(self.restore()[0], 200)
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())

    def test_interrupted_trash_rollback(self):
        before, intent = self.interrupted()
        status, body = self.act(intent, 'rollback')
        self.assertEqual(status, 200, body)
        self.nothing_pending()
        self.assert_live('s', 'approved')
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.list_file.read_bytes(), LIST.encode())

    def test_a_failed_trash_rolls_itself_back(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        before = self.tree()
        with mock.patch.object(set_trash, '_write_marker', side_effect=OSError('disk full')):
            status, body = self.trash()
        self.assertEqual(status, 400, body)
        self.nothing_pending()
        self.assertEqual(self.tree(), before)
        self.assert_live('s', 'approved')

    def test_a_failed_restore_stays_trashed(self):
        self.job('s', 'j1', 'processing_views', (('human_male', 'outfit'),))
        self.task('views--s--human_male--outfit', 'pending')
        self.assertEqual(self.trash()[0], 200)
        record = self.marker()
        with mock.patch.object(convert_list, 'remove_excludes', side_effect=OSError('locked')):
            status, body = self.restore()
        self.assertEqual(status, 400, body)
        self.nothing_pending()
        self.assert_trashed('s', 'approved')
        self.assertEqual(self.held(), ['views--s--human_male--outfit'])               # withdrawn again
        self.assertEqual(self.marker()['trashed_at'], record['trashed_at'])
        self.assertEqual(self.restore()[0], 200)

    def test_an_unreadable_marker_keeps_the_set_trashed(self):
        self.full_set('s', 'j1')
        self.assertEqual(self.trash()[0], 200)
        (self.root / 'trash' / 'sets' / 's' / 'trashed.json').write_text('{not json')
        tabs = self.tabs()
        self.assertNotIn('set:s', tabs['3d'])                                         # fail closed
        card = tabs['trash']['set:s']
        self.assertEqual(card['actions'], [])
        self.assertIn('trash record unreadable', [b['text'] for b in card['badges']])
        status, body = self.restore()
        self.assertEqual(status, 400, body)
        self.assertIn('trashed.json', body['error'])
        self.assertEqual(self.orch().reconcile()['errors'], [])


if __name__ == '__main__':
    unittest.main()
