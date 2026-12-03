"""The v2 app's side of the post-select step (2026-11-27): with label edits for a LOD the layer build reads the edited SHADOW module, the module
folder otherwise; pointers, fingerprints and the dispatcher command follow that (builds.build_source).

    python -m unittest test_post_select_v2      (from tools/preview/v2)
"""
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import builds  # noqa: E402
import orchestrator  # noqa: E402


class BuildSource(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.mod = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        (self.mod / 'reduced').mkdir(parents=True)
        (self.mod / 'reduced' / 'lod_error_0p4.glb').write_bytes(b'glb')
        self.shadow = self.root.resolve() / 'post_select' / 'lod_0p4' / 's' / 'j1' / 'human_male' / 'outfit'

    def tearDown(self):
        self.tmp.cleanup()

    def edits(self, faces):
        path = self.mod / 'reduced' / 'label_edits' / 'lod_0p4.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema': 1, 'lod': '0p4', 'faces': faces}))
        time.sleep(0.01)

    def test_source_follows_the_edits(self):
        self.assertEqual(builds.build_source(self.mod, '0p4'), self.mod)
        self.edits({'3': 'primary'})
        self.assertEqual(builds.build_source(self.mod, '0p4'), self.shadow)
        self.assertEqual(builds.build_source(self.mod, '0p2'), self.mod)                  # another LOD has no edits
        self.edits({})                                                                       # cleared = undo: back to the defaults
        self.assertEqual(builds.build_source(self.mod, '0p4'), self.mod)
        (self.mod / 'reduced' / 'label_edits' / 'lod_0p4.json').write_text('not json')
        self.assertEqual(builds.build_source(self.mod, '0p4'), self.mod)

    def test_expect_and_fingerprint_follow_the_source(self):
        plain_expect = builds.module_expect(self.mod, '0p4')
        plain_fp = builds.fingerprint_module(self.mod, '0p4')
        self.edits({'3': 'primary'})
        expect = builds.module_expect(self.mod, '0p4')
        self.assertEqual((expect['kind'], expect['race'], expect['lod']), ('outfit', 'human_male', '0p4'))
        self.assertTrue(expect['module'].replace('\\', '/').endswith('post_select/lod_0p4/s/j1/human_male/outfit'), expect['module'])
        self.assertNotEqual(plain_expect['module'], expect['module'])
        shadow_fp = builds.fingerprint_module(self.mod, '0p4')                             # the edit file's stamp invalidates the cache
        self.assertNotEqual(plain_fp, shadow_fp)
        self.assertEqual(shadow_fp, builds.lb().fingerprint_module(self.shadow, '0p4'))
        self.edits({})
        self.assertEqual(builds.fingerprint_module(self.mod, '0p4'), plain_fp)

    def test_dispatcher_runs_post_select(self):
        task = {'lane': 'layers', 'args': {'module_dir': str(self.mod), 'lod': '0p4', 'glb_sha256': 'a' * 64}}
        argv = orchestrator.Orchestrator.default_argv(types.SimpleNamespace(root=self.root), task)
        self.assertEqual(argv[1:4], [str(orchestrator.POST_SELECT_PY), 'module', str(self.mod)])
        self.assertEqual(argv[argv.index('--out') + 1], str(self.mod / 'layers'))
        self.assertEqual(argv[argv.index('--expect-source-sha256') + 1], 'a' * 64)


if __name__ == '__main__':
    unittest.main()
