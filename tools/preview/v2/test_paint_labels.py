"""Tests of the face label edits endpoints (paint_labels.py). Run: python -m unittest tools/preview/v2/test_paint_labels.py (temp roots only)."""
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import catalog  # noqa: E402
import guard  # noqa: E402
import paint_labels  # noqa: E402,F401  (the module under test, through the server)
from test_v2 import V2Case  # noqa: E402


def painted_glb(counts=(2, 3), names=('base', 'primary'), tag='') -> bytes:
    """A GLB with one node / mesh and one non-indexed triangle primitive per material (`counts` triangles each)."""
    blob, views, accs, prims = b'', [], [], []
    for i, n in enumerate(counts):
        data = struct.pack(f'<{9 * n}f', *([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, float(i)] * n))
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)})
        accs.append({'bufferView': i, 'componentType': 5126, 'count': 3 * n, 'type': 'VEC3', 'min': [0, 0, 0], 'max': [1, 1, float(i)]})
        prims.append({'attributes': {'POSITION': i}, 'material': i})
        blob += data
    mats = [{'name': name, 'pbrMetallicRoughness': {'baseColorFactor': [1, 0, 0, 1]}} for name in names]
    js = json.dumps({'asset': {'version': '2.0', 'generator': tag}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}],
                     'meshes': [{'primitives': prims}], 'materials': mats, 'accessors': accs, 'bufferViews': views,
                     'buffers': [{'byteLength': len(blob)}]}).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(blob), 0x004E4942) + blob
    return struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body


class LabelEditTests(V2Case):
    def setUp(self):
        super().setUp()
        self.full_set('s', 'j1')
        self.reduced = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit' / 'reduced'
        (self.reduced / 'lod_error_0p2.glb').write_bytes(painted_glb())
        import numpy as np
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary', 'secondary']),
                 palette_garment_hex=np.array(['#19D228', '#1E41EB']), material_palette_source_rgb=np.array([[0.9, 0.1, 0.137], [0, 1, 0], [0, 0, 1]]))
        self.q = 'id=set:s&race=human_male&module=outfit&lod=0p2'

    def info(self):
        status, data = self.get(f'/api/v2/label_edits?{self.q}')
        self.assertEqual(status, 200, data)
        return data

    def save(self, faces=None, marks=None, **extra):
        info = self.info()
        body = {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'], 'source_sha256': info['source_sha256'],
                'base_updated_at': (info['edits'] or {}).get('updated_at'), 'faces': faces or {}, 'marks': marks or []} | extra
        return self.post('/api/v2/label_edits', body)

    def test_get_describes_the_glb(self):
        data = self.info()
        self.assertEqual(data['faces'], 5)
        self.assertEqual(data['primitives'], [{'mesh': 0, 'primitive': 0, 'material': 'base', 'faces': 2}, {'mesh': 0, 'primitive': 1, 'material': 'primary', 'faces': 3}])
        self.assertEqual(data['roles'], ['base', 'primary', 'secondary'])
        self.assertEqual(data['colors']['secondary'], '#1E41EB')
        self.assertEqual(data['colors']['base'], '#E61A23')
        self.assertIsNone(data['edits'])
        self.assertEqual(data['face_index'], 'glb_draw_order')

    def test_save_writes_the_contract_and_reloads(self):
        status, result = self.save({'1': 'secondary', '4': 'base'}, [3, 0, 3])
        self.assertEqual(status, 200, result)
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual(rec['schema'], 1)
        self.assertEqual(rec['lod'], '0p2')
        self.assertEqual(rec['source_glb'], 'reduced/lod_error_0p2.glb')
        self.assertEqual(rec['source_sha256'], self.sha('s', 'j1', 'human_male'))
        self.assertEqual(rec['roles'], ['base', 'primary', 'secondary'])
        self.assertEqual(rec['face_count'], 5)
        self.assertEqual(rec['faces'], {'1': 'secondary', '4': 'base'})
        self.assertEqual(rec['marks'], [0, 3])
        self.assertTrue(rec['updated_at'])
        self.assertEqual(self.info()['edits']['faces'], rec['faces'])
        unit, _item = self.unit('s')
        self.assertEqual(unit['label_edits']['0p2']['faces'], 2)
        self.assertEqual(unit['label_edits']['0p2']['marks'], 2)
        self.assertEqual(list(self.reduced.joinpath('label_edits').glob('*.tmp')), [])

    def test_overwrite_keeps_history_and_checks_base(self):
        self.assertEqual(self.save({'1': 'secondary'})[0], 200)
        first = (self.reduced / 'label_edits' / 'lod_0p2.json').read_bytes()
        status, data = self.save({'2': 'primary'}, base_updated_at='2020-01-01T00:00:00+00:00')
        self.assertEqual((status, data['code']), (409, 'changed'))
        self.assertEqual(self.save({'2': 'primary'})[0], 200)
        history = list((self.reduced / 'label_edits' / 'history').glob('lod_0p2.*.json'))
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].read_bytes(), first)

    def test_new_file_refuses_a_base(self):
        status, data = self.save({'1': 'secondary'}, base_updated_at='2020-01-01T00:00:00+00:00')
        self.assertEqual((status, data['code']), (409, 'changed'))

    def test_sha_mismatch_is_409(self):
        status, data = self.save({'1': 'secondary'}, source_sha256='0' * 64)
        self.assertEqual((status, data['code']), (409, 'glb'))
        self.assertFalse((self.reduced / 'label_edits' / 'lod_0p2.json').exists())

    def test_face_count_mismatch_is_409(self):
        status, data = self.save({'1': 'secondary'}, face_count=6)
        self.assertEqual((status, data['code']), (409, 'glb'))
        self.assertEqual(self.save({'1': 'secondary'}, face_count=5)[0], 200)

    def test_primitives_are_in_file_order(self):
        gltf = {'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'material': 1}]}, {'primitives': [{'attributes': {'POSITION': 1}, 'indices': 2, 'material': 0}]}],
                'nodes': [{'mesh': 1}, {'mesh': 0}], 'scenes': [{'nodes': [0, 1]}],
                'accessors': [{'count': 6}, {'count': 3}, {'count': 9}], 'materials': [{'name': 'base'}, {'name': 'primary'}]}
        self.assertEqual(paint_labels.primitives(gltf), [{'mesh': 0, 'primitive': 0, 'material': 'primary', 'faces': 2},
                                                         {'mesh': 1, 'primitive': 0, 'material': 'base', 'faces': 3}])

    def test_glb_rebuilt_marks_edits_stale(self):
        self.assertEqual(self.save({'1': 'secondary'})[0], 200)
        (self.reduced / 'lod_error_0p2.glb').write_bytes(painted_glb(tag='rebuilt'))
        self.assertTrue(self.info()['stale'])

    def test_validation(self):
        for faces, marks in (({'5': 'base'}, []), ({'1': 'joint'}, []), ({'-1': 'base'}, []), ({'01': 'base'}, []), ({'x': 'base'}, []),
                             ({}, [5]), ({}, [True]), ({}, ['1'])):
            status, data = self.save(faces, marks)
            self.assertEqual(status, 400, (faces, marks, data))
        info = self.info()
        status, _ = self.post('/api/v2/label_edits', {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'],
                                                      'source_sha256': info['source_sha256'], 'faces': [], 'marks': []})
        self.assertEqual(status, 400)
        self.assertFalse((self.reduced / 'label_edits').exists())
        self.assertEqual(self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p3')[0], 400)
        self.assertEqual(self.get('/api/v2/label_edits?id=set:s&race=human_male&module=body_armor&lod=0p2')[0], 404)
        self.assertEqual(self.get('/api/v2/label_edits?id=set:nope&race=human_male&module=outfit&lod=0p2')[0], 404)
        self.assertEqual(self.get('/api/v2/label_edits?id=set:..&race=human_male&module=outfit&lod=0p2')[0], 400)
        self.assertEqual(self.get('/api/v2/label_edits?id=set:s&race=..&module=outfit&lod=0p2')[0], 400)

    def test_remove_is_paintable_but_never_a_palette_role(self):
        """The pseudo-role `remove` (user 2026-12-05): GET names it and its swatch, a save takes it on any face, the file's `roles` stay the
        palette's (what the automatic writers pick from), and the pipeline's reader accepts it."""
        info = self.info()
        self.assertEqual(info['remove_role'], 'remove')
        self.assertEqual(info['colors']['remove'], '#2B2B2B')
        self.assertNotIn('remove', info['roles'])
        status, result = self.save({'1': 'remove', '4': 'remove', '0': 'secondary'}, [1])
        self.assertEqual(status, 200, result)
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual(rec['faces'], {'0': 'secondary', '1': 'remove', '4': 'remove'})
        self.assertEqual((rec['schema'], rec['roles']), (1, ['base', 'primary', 'secondary']))
        self.assertEqual(self.info()['edits']['faces'], rec['faces'])
        self.assertEqual(self.save({'1': 'removed'})[0], 400)
        tp = HERE.parent.parent / 'tripo_pipeline'
        if str(tp) not in sys.path:
            sys.path.insert(0, str(tp))
        import label_edits
        with mock.patch.object(label_edits, 'allowed_roles', lambda md, roles: ['base', 'primary', 'secondary'], create=True):
            edits = label_edits.load(self.reduced.parent, '0p2')
        self.assertEqual(edits['faces'], {0: 'secondary', 1: 'remove', 4: 'remove'})
        self.assertTrue(label_edits.has_remove(edits))

    def test_job_mismatch_and_token(self):
        status, data = self.save({'1': 'secondary'}, job='other')
        self.assertEqual((status, data['code']), (409, 'job'))
        info = self.info()
        status, _ = self.post('/api/v2/label_edits', {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2', 'job': info['job'],
                                                      'source_sha256': info['source_sha256'], 'faces': {}, 'marks': []}, token='wrong')
        self.assertEqual(status, 403)

    def test_locked_set_refuses(self):
        real = catalog.derive_one
        with mock.patch.object(catalog, 'derive_one', lambda root, name: dict(real(root, name), locked=True)):
            status, data = self.save({'1': 'secondary'})
        self.assertEqual((status, data['code']), (409, 'locked'))

    def test_atomic_write_keeps_old_file_on_failure(self):
        self.assertEqual(self.save({'1': 'secondary'})[0], 200)
        target = self.reduced / 'label_edits' / 'lod_0p2.json'
        before = target.read_bytes()
        calls = []

        def boom(src, dst, retries=8):
            calls.append(dst)
            if Path(dst) == target:
                raise PermissionError('locked by a scanner')
            return guard.os.replace(src, dst)
        with mock.patch.object(guard, 'replace_retry', boom):
            status, _ = self.save({'2': 'primary'})
        self.assertEqual(status, 400)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(target.parent.glob('*.tmp')), [])

    def test_lips_record_round_trips(self):
        lips = [{'strength': 50, 'applied': [4, 1, 1], 'rejected': [2], 'at': '2026-11-27T10:00:00.000Z'}, {'strength': 72.5, 'applied': [], 'rejected': []}]
        status, result = self.save({'1': 'secondary', '4': 'secondary'}, [], lips=lips)
        self.assertEqual(status, 200, result)
        self.assertEqual(result['lips'], 2)
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual(rec['lips'], [{'strength': 50, 'applied': [1, 4], 'rejected': [2], 'at': '2026-11-27T10:00:00.000Z'},
                                       {'strength': 72.5, 'applied': [], 'rejected': []}])
        self.assertEqual(self.info()['edits']['lips'], rec['lips'])
        # a save without lips drops the record; an empty list writes none
        self.assertEqual(self.save({'1': 'secondary'}, [], lips=[])[0], 200)
        self.assertNotIn('lips', json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text()))

    def test_lips_validation(self):
        for lips in ({'strength': 50}, [1], [{'strength': 101}], [{'strength': True}], [{'strength': '50'}], [{'strength': 50, 'applied': [5]}],
                     [{'strength': 50, 'applied': [-1]}], [{'strength': 50, 'rejected': ['1']}], [{'strength': 50, 'applied': 3}],
                     [{'strength': 50, 'at': 5}], [{'strength': 50, 'at': 'x' * 41}], [{'strength': 50}] * (paint_labels.LIPS_LIMIT + 1)):
            status, data = self.save({'1': 'secondary'}, [], lips=lips)
            self.assertEqual(status, 400, (lips, data))
        self.assertFalse((self.reduced / 'label_edits').exists())

    def test_label_edits_reader_ignores_lips(self):
        tp = HERE.parent.parent / 'tripo_pipeline'
        if str(tp) not in sys.path:
            sys.path.insert(0, str(tp))
        import label_edits
        self.assertEqual(self.save({'1': 'secondary'}, [], lips=[{'strength': 50, 'applied': [1], 'rejected': []}])[0], 200)
        module_dir = self.reduced.parent
        with mock.patch.object(label_edits, 'allowed_roles', lambda md, roles: ['base', 'primary', 'secondary'], create=True):
            data = label_edits.load(module_dir, '0p2')
        self.assertEqual(data['faces'], {1: 'secondary'})

    def test_large_body_is_accepted(self):
        (self.reduced / 'lod_error_0p2.glb').write_bytes(painted_glb(counts=(20000, 10)))
        faces = {str(i): 'secondary' for i in range(0, 20000, 2)}
        status, data = self.save(faces, list(range(0, 20000, 3)))
        self.assertEqual(status, 200, data)
        self.assertEqual(data['faces'], 10000)


def grid_glb(nx=3, ny=2, split=4) -> bytes:
    """A flat nx x ny grid of unit squares (two triangles each) as two non-indexed primitives: the first `split` triangles 'base', the rest
    'primary' (one node, one mesh: the reduction's layout)."""
    tris = []
    for j in range(ny):
        for i in range(nx):
            a, b, c, d = (i, j, 0.), (i + 1., j, 0.), (i + 1., j + 1., 0.), (i, j + 1., 0.)
            tris += [(a, b, c), (a, c, d)]
    blob, views, accs, prims = b'', [], [], []
    for k, part in enumerate((tris[:split], tris[split:])):
        flat = [x for t in part for v in t for x in v]
        data = struct.pack(f'<{len(flat)}f', *flat)
        views.append({'buffer': 0, 'byteOffset': len(blob), 'byteLength': len(data)})
        accs.append({'bufferView': k, 'componentType': 5126, 'count': 3 * len(part), 'type': 'VEC3', 'min': [0, 0, 0], 'max': [nx, ny, 0]})
        prims.append({'attributes': {'POSITION': k}, 'material': k})
        blob += data
    mats = [{'name': name, 'pbrMetallicRoughness': {'baseColorFactor': [1, 0, 0, 1]}} for name in ('base', 'primary')]
    js = json.dumps({'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}],
                     'meshes': [{'primitives': prims}], 'materials': mats, 'accessors': accs, 'bufferViews': views,
                     'buffers': [{'byteLength': len(blob)}]}).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(blob), 0x004E4942) + blob
    return struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body


class KnifeTests(V2Case):
    """The Knife of the painter: POST /api/v2/cut_mesh (compute only) and cuts saved with the label edits (schema 2)."""

    def setUp(self):
        super().setUp()
        self.full_set('s', 'j1')
        self.module = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        self.reduced = self.module / 'reduced'
        (self.reduced / 'lod_error_0p2.glb').write_bytes(grid_glb())
        import numpy as np
        np.savez(self.reduced / 'lod_error_0p2_colors.npz', palette_garment_roles=np.array(['primary', 'secondary']),
                 palette_garment_hex=np.array(['#19D228', '#1E41EB']), material_palette_source_rgb=np.array([[0.9, 0.1, 0.137], [0, 1, 0], [0, 0, 1]]))
        self.unit_ref = {'id': 'set:s', 'race': 'human_male', 'module': 'outfit', 'lod': '0p2'}
        # square 0 = faces 0 (a, b, c) and 1 (a, c, d); the line y = 0.4 from x = 0.5 to x = 2.5 crosses squares 0, 1, 2
        self.op = {'a': {'face': 0, 'bary': [0.5, 0.1, 0.4]}, 'b': {'face': 4, 'bary': [0.5, 0.1, 0.4]}, 'normal': [0, 1, 0]}

    def info(self):
        status, data = self.get('/api/v2/label_edits?id=set:s&race=human_male&module=outfit&lod=0p2')
        self.assertEqual(status, 200, data)
        return data

    def mesh(self, cuts, **extra):
        return self.post('/api/v2/cut_mesh', self.unit_ref | {'cuts': cuts} | extra)

    def arrays(self, data):
        import base64
        import numpy as np
        parent = np.frombuffer(base64.b64decode(data['parent']), '<i4')
        origin = np.frombuffer(base64.b64decode(data['origin']), '<i4')
        flags = np.frombuffer(base64.b64decode(data['edge_flags']), 'u1')
        pos = np.frombuffer(base64.b64decode(data['positions']), '<f4').reshape(-1, 3, 3)
        return parent, origin, flags, pos

    def save(self, faces, cuts=None, **extra):
        info = self.info()
        body = self.unit_ref | {'job': info['job'], 'source_sha256': info['source_sha256'], 'base_updated_at': (info['edits'] or {}).get('updated_at'),
                                'faces': faces, 'marks': []} | ({} if cuts is None else {'cuts': cuts}) | extra
        return self.post('/api/v2/label_edits', body)

    def test_get_says_the_knife_is_available(self):
        info = self.info()
        self.assertEqual((info['faces'], info['effective_faces']), (12, 12))
        self.assertEqual(info['knife'], {'version': 2, 'available': True, 'reason': None})

    def test_cut_mesh_computes_and_writes_nothing(self):
        status, plain = self.mesh([])
        self.assertEqual((status, plain['faces'], plain['source_faces'], plain['cuts']), (200, 12, 12, 0), plain)
        status, data = self.mesh([self.op], job=self.info()['job'], source_sha256=self.info()['source_sha256'])
        self.assertEqual(status, 200, data)
        parent, origin, flags, pos = self.arrays(data)
        self.assertEqual((data['source_faces'], data['cuts'], len(parent), len(pos)), (12, 1, data['faces'], data['faces']))
        self.assertGreater(data['faces'], 12)
        self.assertEqual(parent[:12].tolist(), list(range(12)))
        self.assertTrue(set(parent[12:].tolist()) <= set(range(6)))                       # pieces of the squares 0..2
        self.assertTrue((origin[12:] < 12).all())
        self.assertTrue(flags.any() and not flags[6:12].any())                             # the second row of squares is untouched
        self.assertEqual(self.arrays(plain)[3][6:12].tolist(), pos[6:12].tolist())           # untouched faces: the GLB's own corners
        import numpy as np
        area = np.linalg.norm(np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0]), axis=1) / 2
        self.assertAlmostEqual(float(area.sum()), 6.0, places=5)
        self.assertFalse((self.reduced / 'label_edits').exists())                           # nothing was written
        again = self.mesh([self.op])[1]
        self.assertEqual((again['mesh_sha256'], again['positions']), (data['mesh_sha256'], data['positions']))
        # a second cut on the first one's mesh (the painter sends all ops): faces of the effective mesh are valid end points
        op2 = {'a': {'face': 6, 'bary': [0.3, 0.3, 0.4]}, 'b': {'face': 10, 'bary': [0.3, 0.3, 0.4]}, 'normal': [0, 1, 0]}
        status, two = self.mesh([self.op, op2])
        self.assertEqual(status, 200, two)
        self.assertGreater(two['faces'], data['faces'])
        self.assertEqual(self.arrays(two)[0][:data['faces']].tolist(), parent.tolist())    # appended: the first cut's faces keep their numbers

    def test_cut_mesh_refusals(self):
        status, data = self.mesh([{**self.op, 'normal': [1, 0, 0]}])
        self.assertEqual(status, 400, data)
        self.assertIn('cut 1', data['error'])
        self.assertEqual(self.mesh('x')[0], 400)
        self.assertEqual(self.mesh([self.op], source_sha256='0' * 64)[0:1], (409,))
        self.assertEqual(self.mesh([self.op], job='other')[1]['code'], 'job')
        self.assertEqual(self.post('/api/v2/cut_mesh', self.unit_ref | {'cuts': [self.op]}, token=False)[0], 403)
        self.assertEqual(self.post('/api/v2/cut_mesh', self.unit_ref | {'cuts': [], 'lod': '9p9'})[0], 400)

    def test_a_read_only_server_answers_cut_mesh(self):
        import http.client
        import threading
        import server
        second = server.create_server(self.root, port=0, web=self.web, extra_hosts=[])
        threading.Thread(target=second.serve_forever, daemon=True).start()
        try:
            self.assertTrue(second.ctx['read_only'])

            def post(path, payload):
                conn = http.client.HTTPConnection('127.0.0.1', second.server_port)
                conn.request('POST', path, json.dumps(payload).encode(), {'X-Token': second.token, 'Content-Type': 'application/json'})
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            status, data = post('/api/v2/cut_mesh', self.unit_ref | {'cuts': [self.op]})
            self.assertEqual(status, 200, data)
            self.assertGreater(data['faces'], 12)
            status, data = post('/api/v2/label_edits', self.unit_ref | {'faces': {}, 'marks': [], 'cuts': [self.op]})
            self.assertEqual((status, data['code']), (503, 'read_only'))
        finally:
            second.shutdown()
            second.server_close()

    def test_save_with_cuts_writes_schema_2_and_the_pipeline_reads_it(self):
        n = self.mesh([self.op])[1]['faces']
        parent = self.arrays(self.mesh([self.op])[1])[0]
        child = int(n - 1)                                                                   # an appended piece
        status, result = self.save({'0': 'secondary', str(child): 'secondary'}, [self.op], face_count=n)
        self.assertEqual(status, 200, result)
        self.assertEqual((result['cuts'], result['face_count']), (1, n))
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual((rec['schema'], rec['face_count'], rec['source_face_count']), (2, n, 12))
        self.assertEqual((rec['cuts']['version'], rec['cuts']['ops'], rec['cuts']['faces']), (2, [self.op], n))
        self.assertEqual(rec['cuts']['mesh_sha256'], self.mesh([self.op])[1]['mesh_sha256'])
        info = self.info()
        self.assertEqual((info['faces'], info['effective_faces']), (12, n))                 # `faces` stays the GLB's (the scripts' check)
        self.assertEqual(info['edits']['cuts']['ops'], [self.op])
        unit, _item = self.unit('s')
        self.assertEqual((unit['label_edits']['0p2']['cuts'], unit['label_edits']['0p2']['faces']), (1, 2))
        # the pipeline's reader (post-select) accepts the file and gets the same mesh
        tp = HERE.parent.parent / 'tripo_pipeline'
        if str(tp) not in sys.path:
            sys.path.insert(0, str(tp))
        import label_edits
        with mock.patch.object(label_edits, 'allowed_roles', lambda md, roles: ['base', 'primary', 'secondary']):
            edits = label_edits.load(self.module, '0p2')
        self.assertEqual((edits['face_count'], edits['source_face_count'], sorted(edits['faces'])), (n, 12, [0, child]))
        self.assertEqual(edits['cuts']['parent'].tolist(), parent.tolist())
        # face indices are checked against the effective mesh
        self.assertEqual(self.save({str(n): 'secondary'}, [self.op])[0], 400)
        self.assertEqual(self.save({'0': 'secondary'}, [self.op], face_count=12)[1].get('code'), 'glb')
        self.assertEqual(self.save({'0': 'secondary'}, [{**self.op, 'normal': [1, 0, 0]}])[0], 400)

    def test_a_save_without_cuts_cannot_wipe_them(self):
        """A writer that numbers the GLB's own faces (the label review scripts send no `cuts`) is refused on a cut file; `cuts: []` removes them."""
        n = self.mesh([self.op])[1]['faces']
        self.assertEqual(self.save({str(n - 1): 'secondary'}, [self.op])[0], 200)
        before = (self.reduced / 'label_edits' / 'lod_0p2.json').read_bytes()
        status, data = self.save({'1': 'secondary'}, face_count=12)
        self.assertEqual((status, data['code']), (409, 'cuts'), data)
        self.assertIn('knife cuts', data['error'])
        self.assertEqual((self.reduced / 'label_edits' / 'lod_0p2.json').read_bytes(), before)
        self.assertEqual(self.save({str(n - 1): 'secondary'}, [])[0], 400)                   # without the cuts that face does not exist
        status, data = self.save({'1': 'secondary'}, [])
        self.assertEqual((status, data['cuts']), (200, 0), data)
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual((rec['schema'], rec['face_count'], 'cuts' in rec, 'source_face_count' in rec), (1, 12, False, False))
        self.assertEqual(len(list((self.reduced / 'label_edits' / 'history').glob('lod_0p2.*.json'))), 1)
        self.assertEqual(self.save({'2': 'secondary'})[0], 200)                              # no cuts any more: the old contract again

    def test_cuts_painted_on_an_older_glb_do_not_block(self):
        n = self.mesh([self.op])[1]['faces']
        self.assertEqual(self.save({str(n - 1): 'secondary'}, [self.op])[0], 200)
        (self.reduced / 'lod_error_0p2.glb').write_bytes(grid_glb(split=6))                  # the level was rebuilt
        info = self.info()
        self.assertTrue(info['stale'])
        self.assertEqual(info['effective_faces'], 12)
        self.assertEqual(self.save({'1': 'secondary'})[0], 200)                              # the stale file is replaced as before

    def test_snapped_end_points_vertex_and_edge(self):
        """Ops as the painter writes them since the user's change of 2026-12-04: an end point is a vertex ({face, corner}) or a point on an edge
        ({face, edge, t}), never inside a triangle; the cut then makes new vertices only on existing edges (no fan at the ends)."""
        import numpy as np
        # vertex (0, 0) = corner 0 of face 0 -> the point at 40 % of the top edge (c -> d = (3, 1) -> (2, 1)) of square 2 (face 5 = a, c, d)
        op = {'a': {'face': 0, 'corner': 0}, 'b': {'face': 5, 'edge': 1, 't': 0.4}, 'normal': [-1.0, 2.6, 0.0]}
        status, data = self.mesh([op])
        self.assertEqual(status, 200, data)
        parent, _origin, _flags, pos = self.arrays(data)
        plain = self.arrays(self.mesh([])[1])[3]
        old = {tuple(v) for v in plain.reshape(-1, 3).tolist()}
        new = np.array(sorted({tuple(v) for v in pos.reshape(-1, 3).tolist()} - old))
        self.assertTrue(len(new) >= 3)
        self.assertTrue(any(np.allclose(v, (2.6, 1.0, 0.0), atol=1e-6) for v in new))             # the edge end point is a vertex now
        self.assertTrue(np.allclose(new[:, 1], new[:, 0] / 2.6, atol=1e-6))                        # all on the line from (0, 0)
        on_edge = (np.abs(new[:, 0] - np.round(new[:, 0])) < 1e-6) | (np.abs(new[:, 1] - np.round(new[:, 1])) < 1e-6) | (np.abs((new[:, 0] % 1) - new[:, 1]) < 1e-6)
        self.assertTrue(on_edge.all(), new)                                                       # every new vertex on an edge the mesh had
        status, result = self.save({str(data['faces'] - 1): 'secondary'}, [op], face_count=data['faces'])
        self.assertEqual(status, 200, result)
        rec = json.loads((self.reduced / 'label_edits' / 'lod_0p2.json').read_text())
        self.assertEqual((rec['cuts']['version'], rec['cuts']['ops']), (2, [op]))
        for bad in ({'face': 0, 'corner': 3}, {'face': 0, 'edge': 0}, {'face': 0, 'edge': 0, 't': 2}, {'face': 99, 'corner': 0}):
            self.assertEqual(self.mesh([{**op, 'a': bad}])[0], 400, bad)

    def test_a_version_1_file_with_in_face_end_points_still_applies(self):
        """A file saved before the end points were snapped (cuts.version 1, {face, bary}): shown, read by the pipeline and saved again as it was."""
        n = self.mesh([self.op])[1]['faces']
        self.assertEqual(self.save({str(n - 1): 'secondary'}, [self.op])[0], 200)
        path = self.reduced / 'label_edits' / 'lod_0p2.json'
        rec = json.loads(path.read_text())
        rec['cuts']['version'] = 1
        path.write_text(json.dumps(rec))
        catalog.invalidate()
        self.assertEqual(self.info()['effective_faces'], n)
        tp = HERE.parent.parent / 'tripo_pipeline'
        if str(tp) not in sys.path:
            sys.path.insert(0, str(tp))
        import label_edits
        with mock.patch.object(label_edits, 'allowed_roles', lambda md, roles: ['base', 'primary', 'secondary']):
            self.assertEqual(label_edits.load(self.module, '0p2')['face_count'], n)

    def test_knife_needs_the_pipeline_face_order(self):
        gltf = {'meshes': [{'primitives': [{}]}, {'primitives': [{}]}], 'nodes': [{'mesh': 1}, {'mesh': 0}], 'scenes': [{'nodes': [0, 1]}]}
        prims = [{'mesh': 0, 'primitive': 0}, {'mesh': 1, 'primitive': 0}]
        self.assertFalse(paint_labels.knife_info(gltf, prims)['available'])
        gltf['nodes'] = [{'mesh': 0}, {'mesh': 1}]
        self.assertTrue(paint_labels.knife_info(gltf, prims)['available'])


if __name__ == '__main__':
    unittest.main()
