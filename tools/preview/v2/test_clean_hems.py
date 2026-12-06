"""Tests of the 3D dialog's Clean hems pass (clean_hems.py; temp roots only).

    python -X utf8 -m pytest tools/preview/v2/test_clean_hems.py -q
"""
import json
from pathlib import Path
import struct
import sys
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import catalog  # noqa: E402
import clean_hems  # noqa: E402
from test_v2 import V2Case  # noqa: E402

SOURCES = ['texture', 'symmetry', 'prior', 'neighbours', 'off_body', 'riser', 'mirrored']
# a flat strip of 8 triangles (face i shares an edge with i + 1):
#   0, 1 primary (texture) | 2 primary made by the riser rule, texture reads skin, flush with face 3: a spike -> base
#   3, 4 base | 5 primary made by the off-body rule, not joined to real garment -> base (orphan) | 6 base | 7 primary on foot.l -> base (anchor)
ROLES = ['primary', 'primary', 'primary', 'base', 'base', 'primary', 'base', 'primary']
SOURCE = [0, 0, 5, 0, 0, 4, 0, 0]
SKIN_TEX = [False, False, True, True, True, True, True, False]
PARTS = ['spine', 'spine', 'spine', 'spine', 'spine', 'spine', 'foot.l', 'foot.l']
EXPECTED = {'2': 'riser_veto', '5': 'orphan', '7': 'anchor_foot'}


def strip_glb(roles=ROLES) -> bytes:
    """One primitive per triangle (each with its own vertices, like a GLB split by material), material = the face's role."""
    pts = [(0.5 * k, float(k % 2), 0.0) for k in range(len(roles) + 2)]
    names = sorted(set(roles))
    blob, views, accs, prims = b'', [], [], []
    for i, role in enumerate(roles):
        tri = [*pts[i], *pts[i + 1], *pts[i + 2]] if i % 2 == 0 else [*pts[i], *pts[i + 2], *pts[i + 1]]   # consistent winding
        data = struct.pack('<9f', *tri)
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)})
        accs.append({'bufferView': i, 'componentType': 5126, 'count': 3, 'type': 'VEC3', 'min': [0, 0, 0], 'max': [9, 1, 0]})
        prims.append({'attributes': {'POSITION': i}, 'material': names.index(role)})
        blob += data
    mats = [{'name': n, 'pbrMetallicRoughness': {'baseColorFactor': [1, 0, 0, 1]}} for n in names]
    js = json.dumps({'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}],
                     'meshes': [{'primitives': prims}], 'materials': mats, 'accessors': accs, 'bufferViews': views,
                     'buffers': [{'byteLength': len(blob)}]}).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(blob), 0x004E4942) + blob
    return struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body


class CleanHemsTests(V2Case):
    def setUp(self):
        super().setUp()
        self.full_set('s', 'j1')
        self.reduced = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit' / 'reduced'
        (self.reduced / 'lod_error_0p2.glb').write_bytes(strip_glb())
        n = len(ROLES)
        share = np.array([[1., 0, 0] if s else [0, 1., 0] for s in SKIN_TEX])
        names = ['spine', 'foot.l']
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary', 'secondary']),
                 palette_garment_hex=np.array(['#19D228', '#1E41EB']), material_palette_source_rgb=np.array([[0.9, 0.1, 0.1], [0, 1, 0], [0, 0, 1]]),
                 glb_face_order=np.arange(n), face_role_vote_share=share, face_confidence=np.ones(n), face_label_source=np.array(SOURCE),
                 label_source_names=np.array(SOURCES), body_part_names=np.array(names), body_part_glb_order=np.array([names.index(p) for p in PARTS]))
        self.edits = self.reduced / 'label_edits' / 'lod_0p2.json'

    def queue(self, op='clean_hems', **extra):
        return self.post('/api/v2/queue', {'op': op, 'set': 's'} | extra)

    def paint(self, faces, marks=()):
        _, info = self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2')
        status, data = self.post('/api/v2/label_edits', {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'],
                                                         'source_sha256': info['source_sha256'], 'base_updated_at': (info['edits'] or {}).get('updated_at'),
                                                         'faces': faces, 'marks': list(marks)})
        self.assertEqual(status, 200, data)
        return data

    def saved(self):
        return json.loads(self.edits.read_text(encoding='utf-8'))

    def test_writes_only_the_rule_faces_and_records_them(self):
        status, data = self.queue()
        self.assertEqual(status, 200, data)
        self.assertEqual(self.saved()['faces'], {k: 'base' for k in EXPECTED})
        unit = next(u for u in data['units'] if u['race'] == 'human_male')
        self.assertEqual(unit['status'], 'applied')
        self.assertEqual(unit['changed'], {'anchor_foot': 1, 'orphans': 1, 'offbody_vetoed': 0, 'riser_vetoed': 1})
        self.assertEqual(data['totals']['faces'], 3)
        others = [u for u in data['units'] if u['race'] != 'human_male']
        self.assertTrue(others and all(u['status'] == 'skipped' for u in others))     # stub GLBs without evidence: skipped, never written
        run = clean_hems.read_run(self.root, 's')
        row = next(r for r in run['units'] if r['race'] == 'human_male')
        self.assertEqual({k: v['why'] for k, v in row['faces'].items()}, EXPECTED)
        self.assertEqual(row['faces']['2']['from'], 'primary')
        self.assertEqual(row['updated_after'], self.saved()['updated_at'])
        self.assertEqual(len(list((self.root / '.codex_jobs' / 'clean_hems' / 's' / 'runs').glob('*.json'))), 1)
        _, item = self.get('/api/v2/item?id=set:s')
        self.assertTrue(item['clean_hems']['can_run'])
        self.assertTrue(item['clean_hems']['can_undo'])
        self.assertEqual(item['clean_hems']['last']['totals']['faces'], 3)
        status, view = self.get('/api/v2/clean_hems?id=set:s')
        self.assertEqual((status, view['summary']['totals']['faces']), (200, 3))

    def test_existing_edits_win_and_are_kept_with_history(self):
        self.paint({'2': 'secondary', '6': 'primary'}, marks=[4])
        before = self.edits.read_bytes()
        self.assertEqual(self.queue()[0], 200)
        rec = self.saved()
        # face 2 painted by the user stays; face 6 (painted garment) stays; 5 and 7 are new. Face 7 now neighbours the user's garment
        # face 6 but is still the outfit's left foot.
        self.assertEqual(rec['faces'], {'2': 'secondary', '5': 'base', '6': 'primary', '7': 'base'})
        self.assertEqual(rec['marks'], [4])
        history = list((self.edits.parent / 'history').glob('lod_0p2.*.json'))
        self.assertEqual([h.read_bytes() for h in history], [before])

    def test_faces_painted_remove_are_kept_and_never_written(self):
        """`remove` (user 2026-12-05) is the user's paint: the pass leaves those faces alone and never writes that role itself."""
        self.paint({'5': 'remove', '0': 'remove'})
        self.assertEqual(self.queue()[0], 200)
        rec = self.saved()
        self.assertEqual((rec['faces']['5'], rec['faces']['0']), ('remove', 'remove'))
        written = {k: v for k, v in rec['faces'].items() if k not in ('0', '5')}
        self.assertTrue(written and set(written.values()) == {'base'})
        run = clean_hems.read_run(self.root, 's')
        row = next(r for r in run['units'] if r['race'] == 'human_male')
        self.assertFalse({'0', '5'} & set(row['faces']))
        self.assertEqual(self.queue('clean_hems_undo')[0], 200)
        self.assertEqual(self.saved()['faces'], {'0': 'remove', '5': 'remove'})

    def test_nothing_to_change_writes_no_edits(self):
        self.paint({k: 'secondary' for k in EXPECTED})
        stamp = self.saved()['updated_at']
        status, data = self.queue()
        self.assertEqual(status, 200, data)
        self.assertEqual(next(u for u in data['units'] if u['race'] == 'human_male')['status'], 'unchanged')
        self.assertEqual(self.saved()['updated_at'], stamp)

    def test_undo_removes_only_the_pass_faces_still_as_written(self):
        self.assertEqual(self.queue()[0], 200)
        faces = dict(self.saved()['faces'])
        faces['5'] = 'secondary'                                   # repainted after the run: stays
        faces['1'] = 'secondary'                                   # the user's own paint: stays
        self.paint(faces)
        status, data = self.queue('clean_hems_undo')
        self.assertEqual(status, 200, data)
        self.assertEqual(self.saved()['faces'], {'1': 'secondary', '5': 'secondary'})
        unit = next(u for u in data['undone']['units'] if u['race'] == 'human_male')
        self.assertEqual((unit['removed'], unit['kept']), (2, 1))
        status, data = self.queue('clean_hems_undo')
        self.assertEqual(status, 400)                              # undone already
        _, item = self.get('/api/v2/item?id=set:s')
        self.assertFalse(item['clean_hems']['can_undo'])

    def test_approved_set_is_refused(self):
        real = catalog.derive_one
        with mock.patch.object(catalog, 'derive_one', lambda root, name: dict(real(root, name), locked=True)):
            status, data = self.queue()
        self.assertEqual((status, data.get('code')), (409, 'locked'))
        self.assertFalse(self.edits.exists())

    def test_other_stage_is_refused(self):
        real = catalog.derive_one
        with mock.patch.object(catalog, 'derive_one', lambda root, name: dict(real(root, name), stage='aligned')):
            status, _data = self.queue()
        self.assertEqual(status, 400)
        self.assertFalse(self.edits.exists())

    def test_unit_with_knife_cuts_is_skipped(self):
        self.paint({'1': 'secondary'})
        rec = self.saved()
        rec.update(schema=2, cuts={'version': 2, 'ops': [{'a': {'face': 0, 'corner': 0}, 'b': {'face': 1, 'corner': 2}}], 'faces': 9})
        self.edits.write_text(json.dumps(rec))
        before = self.edits.read_bytes()
        status, data = self.queue()
        self.assertEqual(status, 200, data)
        unit = next(u for u in data['units'] if u['race'] == 'human_male')
        self.assertEqual(unit['status'], 'skipped')
        self.assertIn('knife cuts', unit['reason'])
        self.assertEqual(self.edits.read_bytes(), before)

    def test_stale_edits_are_skipped(self):
        self.paint({'1': 'secondary'})
        (self.reduced / 'lod_error_0p2.glb').write_bytes(strip_glb(ROLES[:-1] + ['secondary']))   # the LOD was rebuilt since
        status, data = self.queue()
        unit = next(u for u in data['units'] if u['race'] == 'human_male')
        self.assertEqual((status, unit['status']), (200, 'skipped'))
        self.assertIn('stale', unit['reason'])

    def test_missing_evidence_is_skipped(self):
        import numpy as np_
        np_.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np_.array(['primary']), glb_face_order=np_.arange(len(ROLES)))
        status, data = self.queue()
        unit = next(u for u in data['units'] if u['race'] == 'human_male')
        self.assertEqual((status, unit['status']), (200, 'skipped'))
        self.assertIn('no label evidence', unit['reason'])
        self.assertFalse(self.edits.exists())
