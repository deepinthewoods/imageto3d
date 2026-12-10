"""Tests for the 3D view's Yellow edges slider persistence and set-wide apply endpoint (yellow_edges.py + paint_labels.py).

Run: python -X utf8 -m unittest tools/preview/v2/test_yellow_edges.py
"""
import json
from pathlib import Path
import struct
import sys
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import paint_labels  # noqa: E402
from test_v2 import V2Case  # noqa: E402


def step_glb(lip_roles=('primary', 'secondary', 'base', 'accent')) -> bytes:
    """Build a GLB containing raised yellow (`tertiary`) bars with vertical lip strips of each role in `lip_roles`."""
    by_mat: dict[str, list[list[float]]] = {'tertiary': []}
    for r in lip_roles:
        by_mat.setdefault(r, [])

    def add_quad(mat: str, a, b, c, d):
        by_mat[mat].extend([a, b, c, a, c, d])

    for idx, r in enumerate(lip_roles):
        x0 = idx * 10.0
        for step in range(6):
            x = x0 + step
            add_quad('tertiary', [x, 0.0, 0.25], [x + 1, 0.0, 0.25], [x + 1, 10.0, 0.25], [x, 10.0, 0.25])
            add_quad(r, [x, 0.0, 0.01], [x + 1, 0.0, 0.01], [x + 1, 0.0, 0.25], [x, 0.0, 0.25])
            add_quad(r, [x, -20.0, 0.0], [x + 1, -20.0, 0.0], [x + 1, 0.0, 0.01], [x, 0.0, 0.01])

    names = list(by_mat.keys())
    blob, views, accs, prims = b'', [], [], []
    for i, name in enumerate(names):
        pts = by_mat[name]
        flat = [coord for pt in pts for coord in pt]
        data = struct.pack(f'<{len(flat)}f', *flat)
        arr = np.asarray(pts, dtype=np.float32)
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)})
        accs.append({'bufferView': i, 'componentType': 5126, 'count': len(pts), 'type': 'VEC3',
                     'min': arr.min(0).tolist(), 'max': arr.max(0).tolist()})
        prims.append({'attributes': {'POSITION': i}, 'material': i})
        blob += data
    mats = [{'name': name, 'pbrMetallicRoughness': {'baseColorFactor': [1, 1, 0, 1] if name == 'tertiary' else [0, 1, 0, 1]}} for name in names]
    js = json.dumps({'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}],
                     'meshes': [{'primitives': prims}], 'materials': mats, 'accessors': accs, 'bufferViews': views,
                     'buffers': [{'byteLength': len(blob)}]}).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(blob), 0x004E4942) + blob
    return struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body


def write_palette_npz(path: Path, roles=('primary', 'secondary', 'tertiary', 'accent')) -> None:
    hex_map = {'primary': '#19D228', 'secondary': '#1E41EB', 'tertiary': '#F5DC14', 'accent': '#E119DC'}
    np.savez(path,
             palette_garment_roles=np.array(list(roles)),
             palette_garment_hex=np.array([hex_map[r] for r in roles]),
             material_palette_source_rgb=np.array([[0.9, 0.1, 0.137]] + [[0.5, 0.5, 0.5]] * len(roles)))


class YellowEdgesTests(V2Case):
    def setUp(self):
        super().setUp()
        self.full_set('s', 'j1')
        for race in ('human_male', 'dwarf_male'):
            red = self.root / 'models' / 's' / 'j1' / race / 'outfit' / 'reduced'
            (red / 'lod_error_0p2.glb').write_bytes(step_glb())
            write_palette_npz(red / 'lod_error_0p2_colors.npz')

    def test_set_wide_apply_adjust_revert_and_preserve_hand_edits(self):
        # First hand-paint one face on human_male (a floor face -> secondary, and a lip face -> primary? Pick a lip face -> accent)
        st, info = self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2')
        self.assertEqual(st, 200, info)
        # Primitives: 0=tertiary (48 faces), 1=primary (24 faces: 12 lip + 12 floor), 2=secondary (24), 3=base (24), 4=accent (24)
        # First lip face of primary is face index 48. Hand-paint face 48 to 'secondary' (frozen!)
        st, saved = self.post('/api/v2/label_edits', {
            'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'],
            'source_sha256': info['source_sha256'], 'base_updated_at': None,
            'faces': {'48': 'secondary'}, 'marks': [48],
        })
        self.assertEqual(st, 200, saved)

        # Apply yellow_edges at strength 50 across the whole set
        st, res = self.post('/api/v2/queue', {'op': 'yellow_edges', 'set': 's', 'strength': 50})
        self.assertEqual(st, 200, res)
        self.assertEqual(res['strength'], 50)
        self.assertEqual(res['totals']['units'], 2)
        self.assertEqual(res['totals']['applied'], 2)
        self.assertEqual(res['totals']['skipped'], 0)
        # dwarf_male: all 36 lip faces (primary + secondary + base; accent untouched)
        # human_male: 35 lip faces (face 48 was hand-painted and frozen!)
        by_race = {u['race']: u for u in res['units']}
        self.assertEqual(by_race['dwarf_male']['faces'], 36)
        self.assertEqual(by_race['human_male']['faces'], 35)

        # Check saved files and summary
        st, hm_info = self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2')
        self.assertEqual(st, 200)
        self.assertEqual(hm_info['edits']['faces']['48'], 'secondary')   # hand edit preserved
        self.assertEqual(hm_info['edits']['marks'], [48])                # marks preserved
        self.assertEqual(hm_info['edits']['yellow_edges']['strength'], 50)
        self.assertEqual(len(hm_info['edits']['yellow_edges']['faces']), 35)
        self.assertNotIn(48, hm_info['edits']['yellow_edges']['faces'])
        # Accent faces (indices 120..143) untouched
        for idx in range(120, 144):
            self.assertNotIn(str(idx), hm_info['edits']['faces'])

        unit, _item = self.unit('s', 'human_male')
        self.assertEqual(unit['label_edits']['0p2']['yellow_edges'], 50)

        # External save without 'yellow_edges' key (e.g. label_review/apply.py) preserves yellow_edges metadata
        # while dropping any face whose role changed away from 'tertiary'
        faces_ext = dict(hm_info['edits']['faces'])
        repainted_face = hm_info['edits']['yellow_edges']['faces'][0]
        faces_ext[str(repainted_face)] = 'primary'
        st, ext_saved = self.post('/api/v2/label_edits', {
            'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': hm_info['job'],
            'source_sha256': hm_info['source_sha256'], 'base_updated_at': hm_info['edits']['updated_at'],
            'faces': faces_ext, 'marks': [48],
        })
        self.assertEqual(st, 200, ext_saved)
        self.assertEqual(ext_saved['yellow_edges'], 50)

        # Setting strength back to 0 cleanly reverts yellow_edges faces while keeping hand edits (face 48 and repainted_face!)
        st, cleared = self.post('/api/v2/queue', {'op': 'yellow_edges', 'set': 's', 'strength': 0})
        self.assertEqual(st, 200, cleared)
        self.assertEqual(cleared['totals']['faces'], 0)
        st, hm_after = self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2')
        self.assertNotIn('yellow_edges', hm_after['edits'])
        self.assertEqual(hm_after['edits']['faces'], {'48': 'secondary', str(repainted_face): 'primary'})
        st, dw_after = self.get('/api/v2/label_edits?id=set:s&race=dwarf_male&module=outfit&lod=0p2')
        self.assertEqual(dw_after['edits']['faces'], {})
        self.assertNotIn('yellow_edges', dw_after['edits'])

    def test_skips_unit_without_tertiary_role(self):
        red = self.root / 'models' / 's' / 'j1' / 'dwarf_male' / 'outfit' / 'reduced'
        write_palette_npz(red / 'lod_error_0p2_colors.npz', roles=('primary', 'secondary'))
        (red / 'lod_error_0p2.glb').write_bytes(step_glb(lip_roles=('primary', 'secondary'))
                                                .replace(b'"tertiary"', b'"primary2"'))
        st, res = self.post('/api/v2/queue', {'op': 'yellow_edges', 'set': 's', 'strength': 50})
        self.assertEqual(st, 200, res)
        by_race = {u['race']: u for u in res['units']}
        self.assertEqual(by_race['human_male']['status'], 'applied')
        self.assertEqual(by_race['dwarf_male']['status'], 'skipped')
        self.assertIn('tertiary', by_race['dwarf_male']['reason'])

    def test_refuses_locked_set_and_bad_strength(self):
        st, bad = self.post('/api/v2/queue', {'op': 'yellow_edges', 'set': 's', 'strength': 150})
        self.assertEqual(st, 400, bad)
        # Approve the set -> locked
        _, item = self.get('/api/v2/item?id=set:s')
        units = {f'{u["race"]}/{u["module"]}': {'job': u['job'], 'lod': u['lod'], 'mirror': None} for u in item['units']}
        lods = {k: v['lod'] for k, v in units.items()}
        st, _ = self.post('/api/v2/action', {'id': 'set:s', 'verb': 'approve', 'rev': item['rev'], 'args': {'units': units, 'lods': lods}})
        self.assertEqual(st, 200)
        st, locked = self.post('/api/v2/queue', {'op': 'yellow_edges', 'set': 's', 'strength': 50})
        self.assertEqual((st, locked.get('code')), (409, 'locked'))


if __name__ == '__main__':
    unittest.main()
