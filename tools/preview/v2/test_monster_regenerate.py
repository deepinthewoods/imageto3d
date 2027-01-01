"""Unit tests for monster Approved modal `view_regenerate` (tools/preview/v2/monsters_v2.py)."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

V2 = Path(__file__).resolve().parent
sys.path.insert(0, str(V2))
import monsters_v2 as mv  # noqa: E402


def _rgba_png(path: Path, size: int = 32):
    """Write a valid 8-bit RGBA PNG with both transparent border and opaque centre."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter type 0
        for x in range(size):
            if 4 <= x < size - 4 and 4 <= y < size - 4:
                row.extend((40, 180, 60, 255))
            else:
                row.extend((0, 0, 0, 0))
        rows.append(bytes(row))
    raw = b''.join(rows)

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    ihdr = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
    path.write_bytes(png)


class MonsterViewRegenerateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # monsters_v2 expects <root>/../monsters/aaa
        self.root = Path(self.tmp.name) / 'imageto3d'
        self.root.mkdir(parents=True)
        self.mroot = Path(self.tmp.name) / 'monsters' / 'aaa'
        self.vdir = self.mroot / 'pipeline' / 'Goblin' / 'views' / '1'
        _rgba_png(self.vdir / 'front.png')
        _rgba_png(self.vdir / 'left.png')
        (self.vdir / 'left.prompts.json').write_text(json.dumps({'prompt': 'draw left'}), encoding='utf-8')
        _rgba_png(self.vdir / 'back.png')
        (self.vdir / 'back.prompts.json').write_text(json.dumps({'prompt': 'draw back'}), encoding='utf-8')
        mv.write_views_json(self.vdir, {'version': 1, 'planned': ['left', 'back', 'right'],
                                        'views': [{'name': n, 'enabled': True} for n in ('front', 'left', 'back')],
                                        'frozen': None, 'unattended': False})
        # Create an existing finished task for `left`
        name = mv.view_task_name('Goblin', '1', 'left')
        tdir = self.root / '.codex_jobs' / '_batch' / 'tasks'
        sdir = self.root / '.codex_jobs' / '_batch' / 'status'
        tdir.mkdir(parents=True, exist_ok=True)
        sdir.mkdir(parents=True, exist_ok=True)
        (tdir / f'{name}.json').write_text(json.dumps({'name': name, 'monster': 'Goblin', 'variant': '1', 'view': 'left'}), encoding='utf-8')
        (sdir / f'{name}.json').write_text(json.dumps({'name': name, 'state': 'done', 'attempts': 1}), encoding='utf-8')
        self.item_id = 'monster:Goblin/1'

    def test_item_exposes_regenerate_flags_and_moves_aside_on_action(self):
        item = mv.item(self.root, self.item_id)
        by_name = {v['name']: v for v in item['views']}
        self.assertFalse(by_name['front']['regenerate'])
        self.assertIsNone(by_name['front']['regenerate_blocked'])
        self.assertTrue(by_name['left']['regenerate'])
        self.assertTrue(by_name['back']['regenerate'])
        self.assertFalse(by_name['right']['regenerate'])  # missing -> Retry, not Regenerate

        res = mv.perform(self.root, {'id': self.item_id, 'verb': 'view_regenerate', 'args': {'view': 'left'}})
        self.assertTrue(res['ok'])
        self.assertEqual(res['state'], 'pending')
        self.assertFalse((self.vdir / 'left.png').exists())
        self.assertFalse((self.vdir / 'left.prompts.json').exists())
        self.assertTrue(any(p.name.startswith('left.png.regenerated-') for p in self.vdir.iterdir()))
        self.assertTrue(any(p.name.startswith('left.prompts.json.regenerated-') for p in self.vdir.iterdir()))
        st = json.loads((self.root / '.codex_jobs' / '_batch' / 'status' / f'{res["name"]}.json').read_text())
        self.assertEqual((st['state'], st['attempts']), ('pending', 0))

    def test_refuses_front_missing_running_and_frozen(self):
        with self.assertRaises(ValueError):
            mv.perform(self.root, {'id': self.item_id, 'verb': 'view_regenerate', 'args': {'view': 'front'}})
        with self.assertRaises(ValueError):
            mv.perform(self.root, {'id': self.item_id, 'verb': 'view_regenerate', 'args': {'view': 'right'}})
        # Running task blocks regeneration
        name = mv.view_task_name('Goblin', '1', 'left')
        sp = self.root / '.codex_jobs' / '_batch' / 'status' / f'{name}.json'
        sp.write_text(json.dumps({'name': name, 'state': 'running', 'attempts': 1}), encoding='utf-8')
        item = mv.item(self.root, self.item_id)
        left = next(v for v in item['views'] if v['name'] == 'left')
        self.assertFalse(left['regenerate'])
        self.assertIn('queued or running', left['regenerate_blocked'])
        with self.assertRaises(ValueError):
            mv.perform(self.root, {'id': self.item_id, 'verb': 'view_regenerate', 'args': {'view': 'left'}})

        # Frozen view blocks regeneration with Frozen (409)
        sp.write_text(json.dumps({'name': name, 'state': 'done', 'attempts': 1}), encoding='utf-8')
        vj = mv.read_views_json(self.vdir)
        vj['frozen'] = mv.freeze(self.vdir, ['front.png', 'left.png'])
        mv.write_views_json(self.vdir, vj)
        item2 = mv.item(self.root, self.item_id)
        by_name = {v['name']: v for v in item2['views']}
        self.assertFalse(by_name['left']['regenerate'])
        self.assertIn('frozen', by_name['left']['regenerate_blocked'])
        self.assertTrue(by_name['back']['regenerate'])  # non-frozen view still regenerable!
        with self.assertRaises(mv.Frozen):
            mv.perform(self.root, {'id': self.item_id, 'verb': 'view_regenerate', 'args': {'view': 'left'}})


if __name__ == '__main__':
    unittest.main()
