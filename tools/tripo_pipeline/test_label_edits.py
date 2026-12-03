"""Tests of label_edits.py (the user's LOD label edits: validation, the per-triangle overlay, the transfer to a high-poly mesh) and of the decision
logic of post_select.py (current / existing / failures), on synthetic modules (numpy + scipy, no Blender).

    python -m unittest tools/tripo_pipeline/test_label_edits.py
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import label_edits as le  # noqa: E402
import post_select as ps  # noqa: E402

NAMES = ['base', 'primary', 'secondary', 'tertiary', 'accent', 'uncertain']


def strip(n=6):
    """A vertical strip of 2n triangles in the review frame (x across, z up), its faces' roles (0 base, 1 primary, 2 secondary)."""
    xs, zs = np.array([0., .1]), np.linspace(0, 1, n + 1)
    v = np.array([(x, 0., z) for z in zs for x in xs])
    f = []
    for j in range(n):
        a, b, c, d = 2 * j, 2 * j + 1, 2 * j + 3, 2 * j + 2
        f += [(a, b, c), (a, c, d)]
    f = np.array(f, np.int64)
    role = np.array([0, 0, 1, 1, 1, 1, 2, 2, 1, 1, 0, 0][:len(f)], np.int64)
    return v, f, role


def subdivide(v, f):
    """Each triangle -> 4 (midpoints); returns (v, f, parent)."""
    v = list(map(tuple, v))
    index = {p: i for i, p in enumerate(v)}

    def mid(a, b):
        p = tuple((np.array(v[a]) + np.array(v[b])) / 2)
        if p not in index:
            index[p] = len(v)
            v.append(p)
        return index[p]
    out, parent = [], []
    for k, (a, b, c) in enumerate(f):
        ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
        out += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
        parent += [k] * 4
    return np.array(v), np.array(out, np.int64), np.array(parent)


def make_module(root, set_name='set_x', job='job1', race='human_male', module='outfit'):
    """models/<set>/<job>/<race>/<module> with reduced/manifest.json (identity normalisation) and reduced/lod_error_0p4.glb."""
    mod = Path(root) / 'models' / set_name / job / race / module
    (mod / 'reduced').mkdir(parents=True)
    v, f, role = strip()
    manifest = {'module': module, 'normalization_scale': 1.0, 'normalization_origin_rotated': [0, 0, 0],
                'rotation_to_review': np.eye(3).tolist(),
                'palette': {'garments': [{'role': 'primary', 'hex': '#19D228'}, {'role': 'secondary', 'hex': '#1E41EB'}],
                            'classes': ['base', 'primary', 'secondary', 'unusable']},
                'levels': {'0p4': {'wearable_method': 'cut'}}}
    (mod / 'reduced' / 'manifest.json').write_text(json.dumps(manifest))
    # review = native here (identity), native = gl_to_bl(glb): glb = bl_to_gl(review)
    v_glb = np.stack([v[:, 0], v[:, 2], -v[:, 1]], 1)
    write_glb(mod / 'reduced' / 'lod_error_0p4.glb', v_glb, f, role)
    return mod, v, f, role


def write_glb(path, v_glb, f, role):
    """A GLB like the reduction's export: one primitive per used role (own POSITION accessor each), faces of a role in mesh order."""
    import struct
    chunks, accessors, views, prims, mats = [], [], [], [], []
    offset = 0

    def add(buf, target):
        nonlocal offset
        pad = (-len(buf)) % 4
        views.append({'buffer': 0, 'byteOffset': offset, 'byteLength': len(buf), 'target': target})
        chunks.append(buf + b'\0' * pad)
        offset += len(buf) + pad
        return len(views) - 1
    for r in sorted(set(int(x) for x in role)):
        sel = f[role == r]
        ids, inv = np.unique(sel, return_inverse=True)
        pos = np.ascontiguousarray(v_glb[ids], np.float32)
        accessors.append({'bufferView': add(pos.tobytes(), 34962), 'componentType': 5126, 'count': len(pos), 'type': 'VEC3',
                          'min': pos.min(0).tolist(), 'max': pos.max(0).tolist()})
        pa = len(accessors) - 1
        idx = np.ascontiguousarray(inv.reshape(-1), np.uint32)
        accessors.append({'bufferView': add(idx.tobytes(), 34963), 'componentType': 5125, 'count': len(idx), 'type': 'SCALAR'})
        mats.append({'name': NAMES[r]})
        prims.append({'attributes': {'POSITION': pa}, 'indices': len(accessors) - 1, 'material': len(mats) - 1})
    gltf = {'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0}], 'meshes': [{'primitives': prims}],
            'materials': mats, 'accessors': accessors, 'bufferViews': views, 'buffers': [{'byteLength': offset}]}
    js = json.dumps(gltf).encode()
    js += b' ' * ((-len(js)) % 4)
    bin_ = b''.join(chunks)
    Path(path).write_bytes(struct.pack('<4sII', b'glTF', 2, 12 + 8 + len(js) + 8 + len(bin_)) + struct.pack('<I4s', len(js), b'JSON') + js +
                           struct.pack('<I4s', len(bin_), b'BIN\0') + bin_)


def glb_order(role):
    """The face index order of a write_glb GLB: primitives by role, faces of a role in mesh order."""
    return np.argsort(role, kind='stable')


def write_edits(mod, faces, **extra):
    src = le.source_glb(mod, '0p4')
    data = {'schema': 1, 'lod': '0p4', 'source_glb': 'reduced/lod_error_0p4.glb', 'source_sha256': le.file_sha256(src),
            'roles': ['base', 'primary', 'secondary'], 'faces': {str(k): r for k, r in faces.items()}, 'marks': [], 'updated_at': 'now', **extra}
    path = le.edits_path(mod, '0p4')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


class ClosestPoint(unittest.TestCase):
    def test_matches_dense_sampling(self):
        rng = np.random.default_rng(3)
        A, B, C = (rng.normal(size=(300, 3)) for _ in range(3))
        P = rng.normal(size=(300, 3)) * 2
        d2 = le.closest_on_triangles(P, A, B, C)
        r = rng.random((100000, 2))
        r[r.sum(1) > 1] = 1 - r[r.sum(1) > 1]
        for i in range(0, 300, 37):
            pts = A[i] + np.outer(r[:, 0], B[i] - A[i]) + np.outer(r[:, 1], C[i] - A[i])
            brute = ((pts - P[i]) ** 2).sum(1).min()
            self.assertLessEqual(d2[i], brute + 1e-9)
            self.assertLess(np.sqrt(brute) - np.sqrt(d2[i]), 0.02)


class LoadAndOverlay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod, self.v, self.f, self.role = make_module(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_file_is_none(self):
        self.assertIsNone(le.load(self.mod, '0p4'))

    def test_roles_follow_the_glb_face_order(self):
        import body_fit as bf
        roles = le.glb_roles(bf.Glb(le.source_glb(self.mod, '0p4')))
        self.assertEqual(roles, [NAMES[r] for r in self.role[glb_order(self.role)]])

    def test_valid_edits_and_noops(self):
        order = glb_order(self.role)
        roles = [NAMES[r] for r in self.role[order]]
        first_base = roles.index('base')
        first_primary = roles.index('primary')
        write_edits(self.mod, {first_base: 'primary', first_primary: 'primary'})     # the second one changes nothing
        edits = le.load(self.mod, '0p4')
        self.assertEqual(edits['faces'], {first_base: 'primary'})
        self.assertEqual(edits['noop'], 1)
        after = le.edited_roles(roles, edits)
        self.assertEqual(after[first_base], 'primary')
        self.assertEqual(sum(a != b for a, b in zip(after, roles)), 1)

    def test_only_noops_and_empty(self):
        write_edits(self.mod, {0: le.glb_roles(__import__('body_fit').Glb(le.source_glb(self.mod, '0p4')))[0]})
        edits = le.load(self.mod, '0p4')
        self.assertEqual((edits['faces'], edits['noop']), ({}, 1))          # still active (the shadow is built; it changes nothing)
        self.assertTrue(le.edits_active(self.mod, '0p4'))
        write_edits(self.mod, {})
        self.assertIsNone(le.load(self.mod, '0p4'))
        self.assertFalse(le.edits_active(self.mod, '0p4'))

    def test_shadow_dir_and_edited_glb(self):
        shadow = le.shadow_dir(self.mod, '0p4')
        self.assertEqual(shadow.parts[-6:], ('post_select', 'lod_0p4', 'set_x', 'job1', 'human_male', 'outfit'))
        self.assertEqual(shadow.parents[5], self.mod.resolve().parents[4])          # beside models/, never inside it
        import body_fit as bf
        src = le.source_glb(self.mod, '0p4')
        roles = le.glb_roles(bf.Glb(src))
        roles[0], roles[3], roles[-1] = 'secondary', 'accent', 'primary'           # 'accent' has no material in the source yet
        before = src.read_bytes()
        n = le.write_edited_glb(src, le.source_glb(shadow, '0p4'), roles)
        self.assertEqual(src.read_bytes(), before)                                  # the default is untouched
        out = bf.Glb(le.source_glb(shadow, '0p4'))
        self.assertEqual(le.glb_roles(out), roles)
        self.assertGreater(n, 3)
        V0, F0 = le.lod_mesh_review(self.mod, '0p4')
        V1, F1 = le.lod_mesh_review(shadow, '0p4', manifest=json.loads((self.mod / 'reduced' / 'manifest.json').read_text()))
        self.assertTrue(np.allclose(V0[F0], V1[F1], atol=1e-6))                     # same triangles in the same order

    def test_rejections(self):
        n = len(self.f)
        cases = [({0: 'primary'}, {'source_sha256': '0' * 64}, 'another file'),
                 ({n: 'primary'}, {}, 'out of range'),
                 ({0: 'purple'}, {}, 'unknown role'),
                 ({'x': 'primary'}, {}, 'not an integer'),
                 ({0: 'primary'}, {'face_count': n + 1}, 'face_count'),
                 ({0: 'primary'}, {'schema': 2}, 'schema'),
                 ({0: 'primary'}, {'lod': '0p2'}, 'lod')]
        for faces, extra, text in cases:
            with self.subTest(text):
                write_edits(self.mod, faces, **extra)
                with self.assertRaises(le.EditsError) as ctx:
                    le.load(self.mod, '0p4')
                self.assertIn(text, str(ctx.exception))

    def test_transfer_to_highpoly(self):
        order = glb_order(self.role)                     # face index i = mesh face order[i]
        target = int(np.flatnonzero(self.role[order] == 0)[0])      # a base face -> secondary
        target2 = int(np.flatnonzero(self.role[order] == 1)[0])     # a primary face -> base
        write_edits(self.mod, {target: 'secondary', target2: 'base'})
        hv, hf, parent = subdivide(self.v, self.f)
        lab = self.role[parent].copy()                   # the high-poly labels before the edits = the LOD labels
        tr = le.HighpolyTransfer(self.mod, '0p4')
        new, info = tr.apply(hv, hf, lab, NAMES)
        mesh_face = order[target]
        mesh_face2 = order[target2]
        self.assertTrue((new[parent == mesh_face] == NAMES.index('secondary')).all())
        self.assertTrue((new[parent == mesh_face2] == 0).all())
        others = ~np.isin(parent, [mesh_face, mesh_face2])
        self.assertTrue((new[others] == lab[others]).all())
        self.assertEqual(info['hp_faces_changed'], 8)
        self.assertEqual((info['hp_base_to_garment'], info['hp_garment_to_base']), (4, 4))

    def test_override_callable(self):
        order = glb_order(self.role)
        target = int(np.flatnonzero(self.role[order] == 0)[0])
        path = write_edits(self.mod, {target: 'primary'})
        hv, hf, parent = subdivide(self.v, self.f)

        class Pal:
            @staticmethod
            def material_names():
                return NAMES
        out = tempfile.mkdtemp(dir=self.tmp.name)
        res = le.make_override(path, log=lambda *a, **k: None)(dict(v=hv, f=hf, lab=self.role[parent], pal=Pal, out_dir=out))
        self.assertTrue((res['lab'][parent == order[target]] == 1).all())
        z = np.load(Path(out) / 'label_edits_hp.npz')
        self.assertEqual(len(z['face']), 4)


class PostSelectDecisions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod, *_ = make_module(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def outputs(self):
        red = self.mod / 'reduced'
        for name in ('lod_error_0p4__wearable.glb', 'lod_error_0p4__wearable_aligned.glb', 'lod_error_0p4__wearable_aligned_fitted.glb'):
            (red / name).write_bytes(b'x')
        (self.mod / 'fit').mkdir(exist_ok=True)
        (self.mod / 'fit' / 'align.json').write_text(json.dumps({'levels': {'0p4': {}}}))

    def test_existing_then_current(self):
        self.outputs()
        rec = ps.run(self.mod, '0p4')
        self.assertEqual(rec['result'], 'existing')
        self.assertEqual(Path(rec['build_source']).resolve(), self.mod.resolve())
        self.assertEqual(ps.build_source(self.mod, '0p4'), self.mod)
        self.assertEqual(ps.run(self.mod, '0p4')['result'], 'current')
        saved = json.loads(ps.record_path(self.mod, '0p4').read_text())
        self.assertEqual(saved['key']['edits_sha256'], None)
        self.assertFalse((self.mod / 'post_select' / '.lock').exists())

    def test_source_changed_and_bad_edits_fail(self):
        with self.assertRaises(ps.StepFailed) as ctx:
            ps.run(self.mod, '0p4', expect_source_sha256='0' * 64)
        self.assertIn('source changed', str(ctx.exception))
        write_edits(self.mod, {0: 'purple'})
        with self.assertRaises(ps.StepFailed) as ctx:
            ps.run(self.mod, '0p4')
        self.assertIn('invalid input: label edits', str(ctx.exception))
        with self.assertRaises(ps.StepFailed):
            ps.run(self.mod, '0p9')

    def test_busy_lock(self):
        lock = self.mod / 'post_select' / '.lock'
        lock.parent.mkdir(parents=True)
        import os
        lock.write_text(str(os.getpid()))                # a live pid (ours)
        with self.assertRaises(ps.StepFailed) as ctx:
            ps.run(self.mod, '0p4')
        self.assertTrue(ctx.exception.retryable)
        lock.write_text('999999999')                     # a dead pid: taken over
        self.outputs()
        self.assertEqual(ps.run(self.mod, '0p4')['result'], 'existing')

    def test_build_source_follows_the_edits(self):
        write_edits(self.mod, {0: 'secondary'})
        self.assertEqual(ps.build_source(self.mod, '0p4'), le.shadow_dir(self.mod, '0p4'))
        write_edits(self.mod, {})
        self.assertEqual(ps.build_source(self.mod, '0p4'), self.mod)

    def test_level_glbs_never_include_the_labelled_lod(self):
        self.outputs()
        names = [p.name for p in ps.level_glbs(self.mod, '0p4')]
        self.assertNotIn('lod_error_0p4.glb', names)
        self.assertIn('lod_error_0p4__wearable_aligned_fitted.glb', names)


if __name__ == '__main__':
    unittest.main()
