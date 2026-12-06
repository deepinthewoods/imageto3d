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


def write_cut_edits(mod, ops, faces, **extra):
    """A schema 2 edit file (knife cuts) as the app writes it: the ops, the effective face count and the mesh digest."""
    import body_fit as bf
    import mesh_cuts
    tri, _ = le.glb_triangles(bf.Glb(le.source_glb(mod, '0p4')))
    mesh = mesh_cuts.apply(tri, ops)
    cuts = {'version': mesh_cuts.VERSION, 'ops': ops, 'faces': len(mesh.F), 'mesh_sha256': mesh.sha256()}
    return write_edits(mod, faces, **{'schema': 2, 'cuts': cuts, 'face_count': len(mesh.F), 'source_face_count': len(tri), **extra}), mesh


class KnifeCuts(unittest.TestCase):
    """Label edits with knife cuts (mesh_cuts.py): the faces are those of the effective mesh, everywhere."""

    def setUp(self):
        import body_fit as bf
        import test_mesh_cuts as tm
        self.tmp = tempfile.TemporaryDirectory()
        self.mod, self.v, self.f, self.role = make_module(self.tmp.name)
        self.tri, _ = le.glb_triangles(bf.Glb(le.source_glb(self.mod, '0p4')))
        import mesh_cuts
        base = mesh_cuts.CutMesh(self.tri)
        # a horizontal cut at review z = 0.25 (glTF y) through the second quad of the strip (z 1/6 .. 2/6, primary), not reaching its sides
        self.ops = [tm.op(base, (0.02, 0.25, 0.), (0.08, 0.25, 0.), (0, 1, 0))]
        self.mesh = mesh_cuts.apply(self.tri, self.ops)
        cen = self.mesh.tri.mean(1)
        self.quad = [i for i in range(len(self.mesh.F)) if 1 / 6 < cen[i, 1] < 2 / 6]
        self.upper = [i for i in self.quad if (self.mesh.tri[i][:, 1] > 0.25 - 1e-9).all()]       # the pieces above the cut line
        self.assertTrue(self.upper and len(self.upper) < len(self.quad))

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_gives_the_effective_faces(self):
        n0, n = len(self.tri), len(self.mesh.F)
        self.assertGreater(n, n0)
        path, _mesh = write_cut_edits(self.mod, self.ops, {i: 'secondary' for i in self.upper})
        edits = le.load(self.mod, '0p4')
        self.assertEqual((edits['face_count'], edits['source_face_count']), (n, n0))
        self.assertEqual(sorted(edits['faces']), sorted(self.upper))
        self.assertTrue(np.array_equal(edits['cuts']['parent'], self.mesh.parent))
        import body_fit as bf
        roles0 = le.glb_roles(bf.Glb(le.source_glb(self.mod, '0p4')))
        roles = le.edited_roles(roles0, edits)
        self.assertEqual(len(roles), n)
        for i in range(n):
            self.assertEqual(roles[i], 'secondary' if i in self.upper else roles0[self.mesh.parent[i]])
        self.assertTrue(le.edits_active(self.mod, '0p4'))
        # a file with cuts but no painted face changes nothing: not active, the defaults are built
        write_cut_edits(self.mod, self.ops, {})
        self.assertFalse(le.edits_active(self.mod, '0p4'))
        self.assertIsNone(le.load(self.mod, '0p4'))
        self.assertEqual(len(le.effective(self.mod, '0p4')['parent']), n)

    def test_rejections(self):
        good = {i: 'secondary' for i in self.upper}
        import mesh_cuts
        bad_op = [{**self.ops[0], 'normal': [1, 0, 0]}]
        cases = [(self.ops, good, {'schema': 1}, 'schema'),
                 (self.ops, good, {'cuts': {'version': mesh_cuts.VERSION, 'ops': self.ops, 'mesh_sha256': '0' * 64}}, 'another mesh'),
                 (self.ops, good, {'cuts': {'version': 99, 'ops': self.ops, 'mesh_sha256': self.mesh.sha256()}}, 'version'),
                 (self.ops, good, {'cuts': {'version': mesh_cuts.VERSION, 'ops': bad_op, 'mesh_sha256': 'x'}}, 'cut 1'),
                 (self.ops, {len(self.mesh.F): 'primary'}, {}, 'out of range'),
                 (self.ops, good, {'face_count': len(self.tri)}, 'face_count'),
                 (self.ops, good, {'source_face_count': 3}, 'source_face_count')]
        for ops, faces, extra, text in cases:
            with self.subTest(text):
                write_cut_edits(self.mod, ops, faces, **extra)
                with self.assertRaises(le.EditsError) as ctx:
                    le.load(self.mod, '0p4')
                self.assertIn(text, str(ctx.exception))

    def test_edited_glb_and_npz_of_the_shadow(self):
        import body_fit as bf
        write_cut_edits(self.mod, self.ops, {i: 'secondary' for i in self.upper})
        edits = le.load(self.mod, '0p4')
        src = le.source_glb(self.mod, '0p4')
        before = src.read_bytes()
        n0, n = len(self.tri), len(self.mesh.F)
        rng = np.random.default_rng(1)
        rows = rng.permutation(n0)                                    # the npz rows are in another order than the GLB's faces
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=rows, body_part_glb_order=np.arange(n0) % 5,
                 material_id=np.arange(n0) % 3, body_part_names=np.array(['a', 'b', 'c', 'd', 'e']), wearable_body_part_glb_order=np.arange(n0),
                 face_area=np.ones(n0))
        shadow = le.shadow_dir(self.mod, '0p4')
        log = Path(self.tmp.name) / 'log.txt'
        rec = ps.prepare_shadow(self.mod, shadow, '0p4', 'none', edits, log)
        self.assertEqual(src.read_bytes(), before)                    # the default LOD is untouched
        self.assertEqual((rec['faces'], rec['cuts']['ops'], rec['cuts']['source_faces']), (n, 1, n0))
        self.assertEqual(sorted(rec['cuts']['npz_expanded']), ['body_part_glb_order', 'glb_face_order'])
        out = bf.Glb(le.source_glb(shadow, '0p4'))
        self.assertEqual(le.glb_roles(out), le.edited_roles(le.glb_roles(bf.Glb(src)), edits))
        tri, normals = le.glb_triangles(out)
        self.assertTrue(np.array_equal(tri, self.mesh.tri.astype(np.float32).astype(np.float64)))      # the cut mesh, in the effective order
        with np.load(shadow / 'reduced' / 'lod_error_0p4_colors.npz') as handle:
            z = {k: handle[k] for k in handle.files}
        self.assertTrue(np.array_equal(z['glb_face_order'], rows[self.mesh.parent]))
        self.assertTrue(np.array_equal(z['body_part_glb_order'], (np.arange(n0) % 5)[self.mesh.parent]))
        self.assertTrue(np.array_equal(z['cut_parent_face'], self.mesh.parent))
        self.assertEqual((len(z['material_id']), len(z['wearable_body_part_glb_order'])), (n0, n0))    # per-row and wearable arrays stay
        # the review-frame mesh of the transfer is the same cut mesh
        V, F = le.lod_mesh_review(self.mod, '0p4', cuts=edits['cuts'])
        self.assertEqual(len(F), n)
        self.assertTrue(np.allclose(V[F][:, :, 2], self.mesh.tri[:, :, 1]))                            # review z = glTF y
        # an npz of another face count cannot be expanded
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=np.arange(3))
        with self.assertRaises(ps.StepFailed) as ctx:
            ps.prepare_shadow(self.mod, shadow, '0p4', 'none', edits, log)
        self.assertIn('knife cuts', str(ctx.exception))

    def test_transfer_follows_the_cut_line(self):
        """High-poly faces take the role of the nearest EFFECTIVE face: above the cut line the new role, below it the old one."""
        write_cut_edits(self.mod, self.ops, {i: 'secondary' for i in self.upper})
        hv, hf, parent = subdivide(*subdivide(self.v, self.f)[:2])
        _v1, _f1, parent1 = subdivide(self.v, self.f)
        parent = parent1[parent]
        lab = self.role[parent].copy()
        new, info = le.HighpolyTransfer(self.mod, '0p4').apply(hv, hf, lab, NAMES)
        cen = hv[hf].mean(1)                                         # review frame: z up, x across
        up = np.zeros(len(hf), bool)
        for i in self.upper:
            t = self.mesh.tri[i]                                     # glTF (x, y=z_review, -y_review)
            a, b, c = t[:, [0, 1]]
            m = np.stack([b - a, c - a], 1)
            uv = np.linalg.solve(m, (cen[:, [0, 2]] - a).T).T
            up |= (uv[:, 0] > 1e-9) & (uv[:, 1] > 1e-9) & (uv.sum(1) < 1 - 1e-9)
        self.assertGreater(up.sum(), 0)
        self.assertTrue((new[up] == NAMES.index('secondary')).all())
        below = (cen[:, 2] > 1 / 6) & (cen[:, 2] < 0.25 - 1e-6)
        self.assertGreater(below.sum(), 0)
        self.assertTrue((new[below] == lab[below]).all())
        self.assertEqual(info['lod_faces_edited'], len(self.upper))

    def test_post_select_key_follows_the_cuts(self):
        """The record key is the edits file's sha256: a cut added to the same paint is another key (the unit is rebuilt)."""
        path, _ = write_cut_edits(self.mod, self.ops, {i: 'secondary' for i in self.upper})
        with_cut = le.load(self.mod, '0p4')['sha256']
        write_edits(self.mod, {0: 'secondary'})
        self.assertNotEqual(le.load(self.mod, '0p4')['sha256'], with_cut)


def make_grid_module(root, nx=6, ny=6):
    """A module whose LOD is an nx x ny grid of quads in the review plane y = 0 (x across, z up; faces look along -y): everything primary but
    the two top rows (secondary). Returns (module dir, v, f, role) with the faces in the GLB's order."""
    mod, _v, _f, _role = make_module(root, set_name='set_grid')
    v = np.array([(i * .1, 0., j * .1) for j in range(ny + 1) for i in range(nx + 1)])
    f = []
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            f += [(a, a + 1, a + nx + 2), (a, a + nx + 2, a + nx + 1)]
    f = np.array(f, np.int64)
    role = np.where(np.arange(len(f)) >= 2 * nx * (ny - 2), 2, 1)
    write_glb(mod / 'reduced' / 'lod_error_0p4.glb', np.stack([v[:, 0], v[:, 2], -v[:, 1]], 1), f, role)
    order = glb_order(role)
    return mod, v, f[order], role[order]


def cell_faces(f, v, cells):
    """Faces (GLB order) whose centroid lies in one of the unit cells (i, j) of the 0.1 grid."""
    cen = v[f].mean(1)
    return [k for k in range(len(f)) if (int(cen[k, 0] / .1), int(cen[k, 2] / .1)) in cells]


class RemovePaint(unittest.TestCase):
    """The pseudo-role `remove` (user 2026-12-05): faces deleted, holes closed (mesh_remove.py), in everything built from the shadow."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod, self.v, self.f, self.role = make_grid_module(self.tmp.name)
        self.n0 = len(self.f)
        self.patch = cell_faces(self.f, self.v, {(2, 2), (3, 2), (2, 3), (3, 3)})          # 2 x 2 cells inside the primary area
        self.assertEqual(len(self.patch), 8)

    def tearDown(self):
        self.tmp.cleanup()

    def test_remove_is_always_an_allowed_role(self):
        write_edits(self.mod, {i: 'remove' for i in self.patch})
        edits = le.load(self.mod, '0p4')
        self.assertEqual(sorted(edits['faces']), sorted(self.patch))
        self.assertEqual(edits['roles'], ['remove'])
        self.assertTrue(le.has_remove(edits) and le.edits_active(self.mod, '0p4'))
        write_edits(self.mod, {0: 'removed'})
        with self.assertRaises(le.EditsError):
            le.load(self.mod, '0p4')
        write_edits(self.mod, {0: 'secondary'})
        self.assertIsNone(le.removal(self.mod, '0p4', le.load(self.mod, '0p4')))

    def test_hole_is_closed_and_the_shadow_lines_up(self):
        import body_fit as bf
        import mesh_remove
        write_edits(self.mod, {**{i: 'remove' for i in self.patch}, 0: 'secondary'})
        edits = le.load(self.mod, '0p4')
        final = le.removal(self.mod, '0p4', edits)
        fill = int(final['filled'].sum())
        self.assertEqual((final['info']['holes'], final['info']['trims'], fill), (1, 0, 6))
        self.assertEqual(len(final['roles']), self.n0 - 8 + 6)
        self.assertNotIn('remove', final['roles'])
        self.assertEqual(set(np.array(final['roles'], object)[final['filled']]), {'primary'})
        self.assertFalse(np.isin(final['parent'], self.patch).any())
        kept = [i for i in range(self.n0) if i not in self.patch]
        self.assertEqual(final['parent'][~final['filled']].tolist(), kept)                  # the kept faces in their order, then the fill
        self.assertEqual(final['roles'][0], 'secondary')                                   # the other edits still apply
        V, F = mesh_remove.weld(final['tri'])
        self.assertEqual(mesh_remove.open_edges(F), 24)                                     # only the grid's own border
        area = np.linalg.norm(np.cross(final['tri'][:, 1] - final['tri'][:, 0], final['tri'][:, 2] - final['tri'][:, 0]), axis=1).sum() / 2
        self.assertAlmostEqual(area, 0.36)
        # the shadow: GLB = the final mesh with its roles, the sidecar expanded by the parent, the default LOD untouched
        src = le.source_glb(self.mod, '0p4')
        before = src.read_bytes()
        rows = np.random.default_rng(2).permutation(self.n0)
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=rows, body_part_glb_order=np.arange(self.n0) % 5,
                 material_id=np.arange(self.n0) % 3, body_part_names=np.array(['a', 'b', 'c', 'd', 'e']),
                 wearable_body_part_glb_order=np.arange(self.n0))
        shadow = le.shadow_dir(self.mod, '0p4')
        rec = ps.prepare_shadow(self.mod, shadow, '0p4', 'none', edits, Path(self.tmp.name) / 'log.txt')
        self.assertEqual(src.read_bytes(), before)
        self.assertEqual((rec['faces'], rec['remove']['removed'], rec['remove']['holes'], rec['remove']['fill_faces']), (self.n0 - 2, 8, 1, 6))
        self.assertNotIn('cuts', rec)
        self.assertEqual(sorted(rec['remove']['npz_expanded']), ['body_part_glb_order', 'glb_face_order'])
        self.assertTrue(str(rec['remove']['highpoly']['wearcut/prep']).startswith('missing'))   # no high-poly prep in this module: said so
        out = bf.Glb(le.source_glb(shadow, '0p4'))
        self.assertEqual(le.glb_roles(out), final['roles'])
        tri, _ = le.glb_triangles(out)
        self.assertTrue(np.allclose(tri, final['tri'], atol=1e-6))
        with np.load(shadow / 'reduced' / 'lod_error_0p4_colors.npz') as handle:
            z = {k: handle[k] for k in handle.files}
        self.assertTrue(np.array_equal(z['glb_face_order'], rows[final['parent']]))
        self.assertTrue(np.array_equal(z['body_part_glb_order'], (np.arange(self.n0) % 5)[final['parent']]))
        self.assertTrue(np.array_equal(z['filled_glb_order'], final['filled']))
        self.assertTrue(np.array_equal(z['cut_parent_face'], final['parent']))
        self.assertEqual((len(z['material_id']), len(z['wearable_body_part_glb_order'])), (self.n0, self.n0))
        # a sidecar that does not describe the GLB stays as it is (its arrays were unusable before), unless its length would now look valid
        del out
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=np.arange(3))
        rec = ps.prepare_shadow(self.mod, Path(self.tmp.name) / 'shadow_b', '0p4', 'none', edits, Path(self.tmp.name) / 'log.txt')
        self.assertIsNone(rec['remove']['npz_expanded'])
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=np.arange(self.n0 - 2))
        with self.assertRaises(ps.StepFailed):
            ps.prepare_shadow(self.mod, Path(self.tmp.name) / 'shadow_c', '0p4', 'none', edits, Path(self.tmp.name) / 'log.txt')
        # the role itself can never be written to a GLB
        with self.assertRaises(le.EditsError):
            le.write_edited_glb(src, Path(self.tmp.name) / 'x.glb', le.edited_roles(le.glb_roles(bf.Glb(src)), edits))

    def test_trim_at_the_border_stays_open_and_all_removed_fails(self):
        edge = cell_faces(self.f, self.v, {(0, 1), (1, 1), (0, 2)})
        write_edits(self.mod, {i: 'remove' for i in edge})
        final = le.removal(self.mod, '0p4', le.load(self.mod, '0p4'))
        self.assertEqual((final['info']['holes'], final['info']['trims'], int(final['filled'].sum())), (0, 1, 0))
        self.assertEqual(len(final['roles']), self.n0 - len(edge))
        write_edits(self.mod, {i: 'remove' for i in range(self.n0)})
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=np.arange(self.n0))
        with self.assertRaises(ps.StepFailed) as ctx:
            ps.prepare_shadow(self.mod, le.shadow_dir(self.mod, '0p4'), '0p4', 'none', le.load(self.mod, '0p4'), Path(self.tmp.name) / 'log.txt')
        self.assertIn('nothing would be left', str(ctx.exception))

    def test_fill_takes_the_dominant_neighbour_role(self):
        top = cell_faces(self.f, self.v, {(2, 3), (3, 3), (2, 4), (3, 4), (2, 5), (3, 5)})  # 2 edges on primary, the rest on secondary / the border
        inner = cell_faces(self.f, self.v, {(2, 3), (3, 3), (2, 4), (3, 4)})                # 6 edges on secondary?  rows 4.. are secondary
        write_edits(self.mod, {i: 'remove' for i in inner})
        final = le.removal(self.mod, '0p4', le.load(self.mod, '0p4'))
        self.assertEqual(final['info']['holes'], 1)
        # rim: bottom 2 edges + the sides of row 3 (2 edges) on primary, the sides of row 4 (2) + the top (2) on secondary: a tie in length,
        # decided for the role that sorts first
        self.assertEqual(set(np.array(final['roles'], object)[final['filled']]), {'primary'})
        self.assertTrue(top)

    def test_with_knife_cuts(self):
        import body_fit as bf
        import mesh_cuts
        import test_mesh_cuts as tm
        tri, _ = le.glb_triangles(bf.Glb(le.source_glb(self.mod, '0p4')))
        base = mesh_cuts.CutMesh(tri)
        ops = [tm.op(base, (0.2, 0.25, 0.), (0.4, 0.25, 0.), (0, 1, 0))]                    # across the patch at review z = 0.25
        mesh = mesh_cuts.apply(tri, ops)
        cen = mesh.tri.mean(1)
        lower = [i for i in range(len(mesh.F)) if 0.2 < cen[i, 0] < 0.4 and 0.2 < cen[i, 1] < 0.25]      # the pieces of row 2 under the cut
        self.assertTrue(lower)
        src = le.source_glb(self.mod, '0p4')
        data = {'schema': 2, 'lod': '0p4', 'source_sha256': le.file_sha256(src), 'faces': {str(i): 'remove' for i in lower}, 'marks': [],
                'cuts': {'version': mesh_cuts.VERSION, 'ops': ops, 'faces': len(mesh.F), 'mesh_sha256': mesh.sha256()},
                'face_count': len(mesh.F), 'source_face_count': len(tri)}
        le.edits_path(self.mod, '0p4').parent.mkdir(parents=True, exist_ok=True)
        le.edits_path(self.mod, '0p4').write_text(json.dumps(data))
        edits = le.load(self.mod, '0p4')
        final = le.removal(self.mod, '0p4', edits)
        self.assertEqual((final['info']['holes'], final['info']['trims']), (1, 0))
        self.assertEqual(len(final['roles']), len(mesh.F) - len(lower) + int(final['filled'].sum()))
        self.assertTrue(np.array_equal(final['parent'], mesh.parent[final['effective_parent']]))      # the GLB face behind every final face
        self.assertLess(final['parent'].max(), len(tri))
        np.savez(self.mod / 'reduced' / 'lod_error_0p4_colors.npz', glb_face_order=np.arange(len(tri)), body_part_glb_order=np.arange(len(tri)) % 4)
        shadow = le.shadow_dir(self.mod, '0p4')
        rec = ps.prepare_shadow(self.mod, shadow, '0p4', 'none', edits, Path(self.tmp.name) / 'log.txt')
        self.assertEqual((rec['cuts']['faces'], rec['faces']), (len(mesh.F), len(final['roles'])))
        self.assertEqual(le.glb_roles(bf.Glb(le.source_glb(shadow, '0p4'))), final['roles'])
        with np.load(shadow / 'reduced' / 'lod_error_0p4_colors.npz') as handle:
            self.assertTrue(np.array_equal(handle['body_part_glb_order'], (np.arange(len(tri)) % 4)[final['parent']]))

    def test_highpoly_faces_go_too(self):
        """The high-poly prep of the shadow loses the faces on the removed LOD faces (hole closed, per-face arrays carried), and the label
        transfer then works on the final LOD mesh: nothing is ever labelled `remove`."""
        import mesh_remove
        write_edits(self.mod, {**{i: 'remove' for i in self.patch}, 0: 'secondary'})
        hv, hf, parent1 = subdivide(self.v, self.f)
        hv, hf, parent2 = subdivide(hv, hf)
        parent = parent1[parent2]
        lab = self.role[parent].copy()
        prep = Path(self.tmp.name) / 'shadow' / 'wearcut' / 'prep'
        prep.mkdir(parents=True)
        np.savez(prep / 'prep.npz', v=hv.astype(np.float32), f=hf.astype(np.int32), colors=np.arange(len(hf) * 9, dtype=np.float32).reshape(-1, 3, 3),
                 part=(np.arange(len(hf)) % 7).astype(np.int16), part_names=np.array(['p%d' % i for i in range(7)]),
                 cos=np.ones((len(hf), 4), np.float32), source_tri=np.arange(len(hf), dtype=np.int32))
        (prep / 'prep.json').write_text(json.dumps({'faces': len(hf)}))
        transfer = le.HighpolyTransfer(self.mod, '0p4')
        gone = transfer.removed_faces(hv, hf)
        self.assertEqual(sorted(gone.tolist()), sorted(np.flatnonzero(np.isin(parent, self.patch)).tolist()))
        info = le.remove_from_prep(prep, transfer)
        self.assertEqual((info['holes'], info['faces_before']), (1, len(hf)))
        self.assertIn(len(gone) - info['removed'], (0, 2))            # (the mask tidy-up may give back a corner face with two kept neighbours)
        with np.load(prep / 'prep.npz') as handle:
            z = {k: handle[k] for k in handle.files}
        n = len(z['f'])
        self.assertEqual(n, len(hf) - info['removed'] + info['fill_faces'])
        self.assertEqual(json.loads((prep / 'prep.json').read_text())['faces'], n)
        for name in ('colors', 'part', 'cos', 'source_tri', 'remove_parent', 'remove_filled'):
            self.assertEqual(len(z[name]), n, name)
        self.assertTrue(np.array_equal(z['source_tri'], z['remove_parent']))                # source_tri was arange: carried by the parent
        raw = np.zeros(len(hf), bool)
        raw[gone] = True
        self.assertFalse(le.clean_face_mask(hf, raw)[z['remove_parent']].any())            # a parent is always a face that stayed
        self.assertEqual(int(z['remove_filled'].sum()), info['fill_faces'])
        self.assertEqual(mesh_remove.open_edges(z['f']), mesh_remove.open_edges(hf))       # only the grid's border is open
        self.assertLess(len(z['v']), len(hv) - 20)                                         # the vertices inside the patch are gone
        with self.assertRaises(le.EditsError):
            le.remove_from_prep(prep, transfer)                                             # never twice
        # the labels of the new mesh: fill faces take the fill role (primary), the other edit applies, no label is out of the palette
        new, info2 = transfer.apply(z['v'].astype(float), z['f'].astype(np.int64), lab[z['remove_parent']], NAMES)
        self.assertTrue((new[z['remove_filled']] == NAMES.index('primary')).all())
        self.assertEqual((info2['lod_faces_removed'], info2['lod_fill_faces']), (8, 6))
        on_first = parent[z['remove_parent']] == 0
        self.assertTrue((new[on_first & ~z['remove_filled']] == NAMES.index('secondary')).all())
        # without `remove` paint the prep is left alone
        write_edits(self.mod, {0: 'secondary'})
        prep2 = Path(self.tmp.name) / 'shadow2' / 'wearcut' / 'prep'
        prep2.mkdir(parents=True)
        np.savez(prep2 / 'prep.npz', v=hv.astype(np.float32), f=hf.astype(np.int32))
        self.assertIsNone(le.remove_from_prep(prep2, le.HighpolyTransfer(self.mod, '0p4')))

    def test_clean_face_mask(self):
        hv, hf, _ = subdivide(*subdivide(self.v, self.f)[:2])
        cen = hv[hf].mean(1)
        mask = (cen[:, 0] > .2) & (cen[:, 0] < .4) & (cen[:, 2] > .2) & (cen[:, 2] < .4)
        ragged = mask.copy()
        inside = np.flatnonzero(mask)
        outside = np.flatnonzero(~mask & (cen[:, 0] > .05) & (cen[:, 0] < .15))
        ragged[inside[5]] = False                                                         # a kept speck inside, a removed speck outside
        ragged[outside[3]] = True
        tidy = le.clean_face_mask(hf, mask)
        self.assertLessEqual(int((tidy != mask).sum()), 2)            # (a corner face with two kept neighbours goes back)
        self.assertFalse((tidy & ~mask).any())
        self.assertTrue(np.array_equal(le.clean_face_mask(hf, ragged), tidy))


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
