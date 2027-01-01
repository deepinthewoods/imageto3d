"""The cheaper derivation of 2026-12-11: GET /api/v2/item derives ONE set (catalog.derive_shown) instead of all of them, a derivation of every
set reads the queue and the bare pointers once (catalog.Shared), and builds.pointer_problem checks links by lstat instead of resolving paths.
None of it may change an answer: the single-set item must equal the item made from the derivation of every set, and the pointer checks must
refuse what they refused before.

    python -m unittest test_derive_fast      (from tools/preview/v2)

`RealRepo` reads the REAL project (read-only: nothing is written, no queue row, no file) and compares real sets of every stage and kind; it is
skipped when the project has no claimed set, or with V2_SKIP_REAL=1.
"""
import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import builds  # noqa: E402
import catalog  # noqa: E402
import taskqueue  # noqa: E402
from test_v2 import V2Case  # noqa: E402

REPO = HERE.parents[2]
VOLATILE = ('elapsed',)          # a running task's seconds so far (time.time() of the derivation)


def norm(value):
    """A derived value as plain JSON data: tuple keys joined, tuples as lists, the volatile keys dropped."""
    if isinstance(value, dict):
        return {('|'.join(map(str, k)) if isinstance(k, tuple) else str(k)): norm(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, (list, tuple)):
        return [norm(v) for v in value]
    return value


def text(value) -> str:
    return json.dumps(norm(value), sort_keys=True, default=repr)


def full_item(root: Path, derived: dict, name: str) -> dict:
    """The item of a set made from a derivation of EVERY set: what catalog.set_item answered before the single-set path."""
    if name in derived['sets']:
        return catalog.set_item_of(root, derived['sets'][name])
    return catalog.trashed_item(root, name, derived['trashed'][name])


class PointerChecks(V2Case):
    """builds.pointer_problem without path resolution: a build folder / slot file that is a link or a junction is still refused."""

    def setUp(self):
        super().setUp()
        self.full_set('s')
        self.record = self.publish('s', 'j1', 'human_male', 'outfit')
        self.module = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        self.out = self.module / 'layers'
        self.folder = self.out / self.record['build_id']
        self.outside = Path(self.temp.name) / 'outside'
        self.outside.mkdir()

    def problem(self):
        return builds.module_snapshot(self.module, '0p2', fresh=True)[1]

    def test_published(self):
        self.assertIsNone(self.problem())
        self.assertIsNone(builds.module_snapshot(self.module, '0p2')[1])

    def test_slot_file_link_is_refused(self):
        glb = self.folder / 'outfit.glb'
        copy = self.outside / 'outfit.glb'
        shutil.copy2(glb, copy)
        glb.unlink()
        try:
            glb.symlink_to(copy)                  # the same bytes, somewhere else
        except OSError:
            self.skipTest('no symlink privilege')
        self.assertEqual(self.problem(), 'slot outfit outside its build')
        glb.unlink()
        inside = self.folder / 'copy.glb'         # ... and a link to a file of the same folder is a link too
        shutil.copy2(copy, inside)
        glb.symlink_to(inside)
        self.assertEqual(self.problem(), 'slot outfit outside its build')

    def test_slot_file_missing_or_a_folder(self):
        glb = self.folder / 'outfit.glb'
        glb.unlink()
        self.assertEqual(self.problem(), 'slot outfit missing')
        glb.mkdir()
        self.assertEqual(self.problem(), 'slot outfit missing')

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_build_folder_junction_is_refused(self):
        import _winapi
        moved = self.outside / self.folder.name
        shutil.move(str(self.folder), str(moved))
        self.assertEqual(self.problem(), 'build folder missing or linked')
        _winapi.CreateJunction(str(moved), str(self.folder))
        self.assertTrue((self.folder / 'outfit.glb').is_file())           # every file is there through the junction
        self.assertEqual(self.problem(), 'build folder missing or linked')
        os.rmdir(self.folder)                                               # (removes the junction only)
        sibling = self.out / 'elsewhere'                                    # a junction to a folder of the same output root is no build folder either
        shutil.move(str(moved), str(sibling))
        _winapi.CreateJunction(str(sibling), str(self.folder))
        self.assertEqual(self.problem(), 'build folder missing or linked')
        os.rmdir(self.folder)

    def test_build_folder_symlink_is_refused(self):
        moved = self.outside / self.folder.name
        shutil.move(str(self.folder), str(moved))
        try:
            self.folder.symlink_to(moved, target_is_directory=True)
        except OSError:
            self.skipTest('no symlink privilege')
        self.assertEqual(self.problem(), 'build folder missing or linked')

    def test_plain_names(self):
        for good in ('outfit.glb', 'lower_arm.l.glb', '0p2-abcdef012345', 'a..b'):
            self.assertTrue(builds.plain_name(good), good)
        for bad in ('', '.', '..', 'a/b', 'a\\b', '../x.glb', 'c:x', 'x.glb:stream', 'a\0b', None, 3):
            self.assertFalse(builds.plain_name(bad), repr(bad))
        with self.assertRaises(ValueError):
            builds.plain_child(self.folder, '../' + self.folder.name, want_dir=True)
        with self.assertRaises(ValueError):
            builds.plain_child(self.folder, 'outfit.glb', want_dir=True)       # a file is no folder
        self.assertTrue(builds.plain_child(self.out, self.folder.name, want_dir=True))

    def test_edits_active_follows_the_file(self):
        path = builds.edits_file(self.module, '0p2')
        self.assertFalse(builds.edits_active(self.module, '0p2'))
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'schema': 1, 'lod': '0p2', 'faces': {'3': 'primary'}}))
        self.assertTrue(builds.edits_active(self.module, '0p2'))
        self.assertTrue(builds.edits_active(self.module, '0p2'))             # (from the stamp cache)
        time.sleep(0.02)
        path.write_text(json.dumps({'schema': 1, 'lod': '0p2', 'faces': {}}))
        self.assertFalse(builds.edits_active(self.module, '0p2'))
        time.sleep(0.02)
        path.write_text('not json at all')
        self.assertFalse(builds.edits_active(self.module, '0p2'))
        time.sleep(0.02)
        path.write_text(json.dumps({'faces': {'1': 'secondary', '2': 'primary'}}))
        self.assertTrue(builds.edits_active(self.module, '0p2'))
        path.unlink()
        self.assertFalse(builds.edits_active(self.module, '0p2'))


class SingleSet(V2Case):
    """catalog.set_item without a cached derivation derives one set; the answer is the one made from the derivation of every set."""

    def setUp(self):
        super().setUp()
        self.job('s_views', 'a', 'processing_views')
        self.job('s_ready', 'a', 'multiview_ready', state='ready_for_tripo')
        self.job('s_err', 'a', 'processing', errors=['human_male/outfit: doubled interior shell'], state='partially_converted')
        self.full_set('s_3d')
        self.full_set('s_arm', modules=('body_armor', 'right_gauntlet_boot'))
        self.fronts('s_views', 'dwarf_male')
        (self.root / 'models' / 's_3d' / 'pipeline_v2.json').parent.mkdir(parents=True, exist_ok=True)

    def compare(self, names):
        derived = catalog._derive_all(self.root)
        for name in names:
            self.assertEqual(text(catalog.set_item(self.root, name)), text(full_item(self.root, derived, name)), name)

    def test_same_item_as_the_full_derivation(self):
        self.assertIsNone(catalog._peek('derive', self.root))                 # STATE_TTL 0 in tests: always the single-set path
        self.compare(['s_views', 's_ready', 's_err', 's_3d', 's_arm'])

    def test_broken_decisions_and_unknown_set(self):
        (self.root / 'models' / 's_3d' / 'pipeline_v2.json').write_text('{not json')
        self.compare(['s_3d'])
        self.assertTrue(catalog.set_item(self.root, 's_3d')['error'])
        with self.assertRaises(catalog.NotFound):
            catalog.set_item(self.root, 'no_such_set')
        self.assertEqual(self.get('/api/v2/item?id=set:no_such_set')[0], 404)

    def test_cached_derivation_is_used_while_valid(self):
        catalog.STATE_TTL = 60
        try:
            catalog.invalidate()
            self.assertIsNone(catalog._peek('derive', self.root))
            derived = catalog.derive_all(self.root)
            self.assertIs(catalog._peek('derive', self.root), derived)
            marked = dict(derived['sets']['s_3d'], modules=['from_the_cache'])
            derived['sets']['s_3d'] = marked
            self.assertEqual(catalog.set_item(self.root, 's_3d')['modules'], ['from_the_cache'])
            catalog.invalidate()                                                # a mutation: the cached derivation is not used any more
            self.assertIsNone(catalog._peek('derive', self.root))
            self.assertEqual(catalog.set_item(self.root, 's_3d')['modules'], ['outfit'])
        finally:
            catalog.STATE_TTL = 0
            catalog.invalidate()

    def test_invalidate_sets_refreshes_only_dirty_sets(self):
        catalog.STATE_TTL = 60
        try:
            catalog.invalidate()
            derived = catalog.derive_all(self.root)
            derived['sets']['s_arm'] = dict(derived['sets']['s_arm'], modules=['untouched_cache'])
            derived['sets']['s_3d'] = dict(derived['sets']['s_3d'], modules=['stale_cache'])
            catalog.invalidate_sets(self.root, ['s_3d'])
            self.assertIsNone(catalog._peek('derive', self.root))
            refreshed = catalog.derive_all(self.root)
            self.assertEqual(refreshed['sets']['s_3d']['modules'], ['outfit'])
            self.assertEqual(refreshed['sets']['s_arm']['modules'], ['untouched_cache'])
            catalog.invalidate()
            full = catalog.derive_all(self.root)
            self.assertEqual(full['sets']['s_arm']['modules'], ['body_armor', 'right_gauntlet_boot'])
        finally:
            catalog.STATE_TTL = 0
            catalog.invalidate()

    def test_trashed_set(self):
        status, body = self.act('set:s_views', 'trash')
        self.assertEqual(status, 200, body)
        derived = catalog._derive_all(self.root)
        self.assertIn('s_views', derived['trashed'])
        self.compare(['s_views', 's_3d'])
        self.assertEqual(catalog.set_item(self.root, 's_views')['stage'], 'trash')

    def test_shared_rows_are_the_per_set_rows(self):
        queue = taskqueue.for_root(self.root)
        for i, (name, unit) in enumerate((('s_3d', 'human_male/outfit'), ('s_3d', 'dwarf_male/outfit'), ('s_arm', 'human_male/body_armor'))):
            queue.enqueue('layers', f'layers:{name}:{unit}:{i}', name, unit, {'lod': '0p2'})
        queue.enqueue('bare', 'bare:human_male:x', None, 'human_male', {'race': 'human_male'})
        whole, single = catalog.Shared(self.root, whole=True), catalog.Shared(self.root)
        for name in ('s_3d', 's_arm', 's_views'):
            rows = queue.tasks(lane='layers', set_name=name, limit=catalog.TASK_LIMIT)
            want = [{k: v for k, v in row.items() if k != 'result'} for row in rows]
            self.assertEqual(whole.layer_tasks(name), want, name)
            self.assertEqual(single.layer_tasks(name), want, name)
        self.assertEqual(len(whole.layer_tasks('s_3d')), 2)
        self.assertNotIn('result', whole.layer_tasks('s_3d')[0])
        for race in ('human_male', 'dwarf_male'):
            want = [{k: v for k, v in row.items() if k != 'result'} for row in queue.tasks(lane='bare', limit=catalog.TASK_LIMIT) if row['unit'] == race]
            self.assertEqual(whole.bare_tasks(race), want, race)


@unittest.skipIf(os.environ.get('V2_SKIP_REAL') == '1', 'V2_SKIP_REAL=1')
class RealRepo(unittest.TestCase):
    """Real sets of every stage and kind (read-only): the single-set item is the item of the derivation of every set."""
    PER_GROUP = 2
    RETRIES = 2          # the pipeline writes while this runs: a set that changed between the two derivations is compared again

    @classmethod
    def setUpClass(cls):
        cls.ttl = catalog.STATE_TTL
        catalog.STATE_TTL = 0
        cls.derived = catalog._derive_all(REPO)
        if not cls.derived['sets']:
            raise unittest.SkipTest('the project has no claimed set')

    @classmethod
    def tearDownClass(cls):
        catalog.STATE_TTL = cls.ttl

    def sample(self) -> list[str]:
        groups: dict[tuple, list[str]] = {}
        donors = []
        for name, info in sorted(self.derived['sets'].items()):
            groups.setdefault((info['stage'], info['kind'], bool(info.get('derive_error'))), []).append(name)
            shoes = info['decisions'].get('shoes') or {}
            if any(isinstance(c, dict) and str(c.get('source', '')).startswith('set:') for c in shoes.values()):
                donors.append(name)                                   # an outfit showing another set's shoes: the cross-set pass
        names = [n for members in groups.values() for n in members[:self.PER_GROUP]] + donors[:4] + sorted(self.derived['trashed'])
        return list(dict.fromkeys(names))

    def test_items_equal(self):
        names = self.sample()
        derived, pending, seconds = self.derived, names, []
        for attempt in range(self.RETRIES + 1):
            differing = []
            for name in pending:
                if name not in derived['sets'] and name not in derived['trashed']:
                    continue                                          # (gone since: nothing to compare)
                start = time.perf_counter()
                fast = catalog.set_item(REPO, name)
                seconds.append(time.perf_counter() - start)
                if text(fast) != text(full_item(REPO, derived, name)):
                    differing.append(name)
            if not differing:
                break
            pending = differing
            if attempt < self.RETRIES:
                derived = catalog._derive_all(REPO)
        stages = sorted({(derived['sets'][n]['stage'], derived['sets'][n]['kind']) for n in names if n in derived['sets']})
        print(f'\n  RealRepo: {len(names)} sets compared ({", ".join(f"{s}/{k}" for s, k in stages)}; trashed {len(self.derived["trashed"])}); '
              f'single-set item {max(seconds):.2f} s max, {sum(seconds) / len(seconds):.2f} s mean', file=sys.stderr)
        self.assertEqual(differing, [], 'the single-set item differs from the item of the full derivation')

    def test_shared_layer_tasks_equal_the_per_set_query(self):
        queue = taskqueue.for_root(REPO)
        for attempt in range(self.RETRIES + 1):
            whole = catalog.Shared(REPO, whole=True)
            names = [n for n, info in sorted(self.derived['sets'].items()) if info['locked']][:12]
            bad = []
            for name in names:
                rows = queue.tasks(lane='layers', set_name=name, limit=catalog.TASK_LIMIT)
                if whole.layer_tasks(name) != [{k: v for k, v in row.items() if k != 'result'} for row in rows]:
                    bad.append(name)
            if not bad:
                break
        self.assertEqual(bad, [])


if __name__ == '__main__':
    unittest.main()
