"""Tests of mesh_cuts.py (knife cuts of a LOD: the effective mesh), on synthetic meshes (numpy only).

    python -m unittest tools/tripo_pipeline/test_mesh_cuts.py
"""
import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mesh_cuts as mc  # noqa: E402


def grid(nx=4, ny=4):
    """A flat nx x ny grid of unit squares in z = 0, two triangles each: (n, 3, 3)."""
    tri = []
    for j in range(ny):
        for i in range(nx):
            a, b, c, d = (i, j, 0.), (i + 1., j, 0.), (i + 1., j + 1., 0.), (i, j + 1., 0.)
            tri += [(a, b, c), (a, c, d)]
    return np.array(tri, np.float64)


def cylinder(n=12, rings=3, r=1.0):
    """An open tube around z: n quads per ring, two triangles each."""
    tri = []
    for k in range(rings):
        for i in range(n):
            a0, a1 = 2 * np.pi * i / n, 2 * np.pi * (i + 1) / n
            p = lambda a, z: (r * np.cos(a), r * np.sin(a), float(z))       # noqa: E731
            a, b, c, d = p(a0, k), p(a1, k), p(a1, k + 1), p(a0, k + 1)
            tri += [(a, b, c), (a, c, d)]
    return np.array(tri, np.float64)


def at(mesh, point):
    """{face, bary} of a 3-D point on the mesh (the face that contains it best)."""
    T = mesh.tri
    best = None
    for f in range(len(T)):
        a, b, c = T[f]
        m = np.stack([b - a, c - a], 1)
        (u, v), res, *_ = np.linalg.lstsq(m, np.asarray(point, float) - a, rcond=None)
        w = np.array([1 - u - v, u, v])
        err = float(np.linalg.norm(w @ T[f] - point))
        score = (err > 1e-9, -w.min())
        if best is None or score < best[0]:
            best = (score, f, w)
    return {'face': best[1], 'bary': [float(x) for x in np.clip(best[2], 0, None) / np.clip(best[2], 0, None).sum()]}


def op(mesh, p, q, normal):
    return {'a': at(mesh, p), 'b': at(mesh, q), 'normal': [float(x) for x in normal]}


def area(tri):
    return np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2


def edges_of(mesh):
    """{(vertex, vertex): count of faces} over welded vertices."""
    out = {}
    for f in mesh.F.tolist():
        for k in range(3):
            e = tuple(sorted((f[k], f[(k + 1) % 3])))
            out[e] = out.get(e, 0) + 1
    return out


def has_segment(mesh, p, q, tol=1e-9):
    """Edges of the mesh cover the straight segment p-q (every edge on the segment's line, their lengths summing to |pq|)."""
    p, q = np.asarray(p, float), np.asarray(q, float)
    d = q - p
    length = np.linalg.norm(d)
    covered = 0.0
    for a, b in edges_of(mesh):
        pa, pb = mesh.V[a], mesh.V[b]
        ta, tb = (pa - p) @ d / length ** 2, (pb - p) @ d / length ** 2
        if (np.linalg.norm(p + ta * d - pa) < tol and np.linalg.norm(p + tb * d - pb) < tol
                and -1e-9 <= min(ta, tb) and max(ta, tb) <= 1 + 1e-9):
            covered += abs(tb - ta) * length
    return abs(covered - length) < 1e-6


class Invariants(unittest.TestCase):
    def check(self, mesh, tri0):
        """Area kept per original face, pieces inside their parent with the parent's orientation, a conforming mesh, stable indices."""
        T = mesh.tri
        n0 = len(tri0)
        a0 = area(tri0)
        got = np.zeros(n0)
        np.add.at(got, mesh.parent, area(T))
        np.testing.assert_allclose(got, a0, rtol=1e-9, atol=1e-12)
        self.assertTrue((area(T) > 0).all())
        n_parent = np.cross(tri0[:, 1] - tri0[:, 0], tri0[:, 2] - tri0[:, 0])[mesh.parent]
        n_piece = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        self.assertTrue(((n_parent * n_piece).sum(1) > 0).all(), 'a piece is flipped')
        np.testing.assert_allclose(np.einsum('fck,fkx->fcx', mesh.bary, tri0[mesh.parent]), T, atol=1e-9)
        self.assertTrue((mesh.bary > -1e-9).all())
        np.testing.assert_allclose(mesh.bary.sum(2), 1, atol=1e-9)
        self.assertTrue((mesh.parent[:n0] == np.arange(n0)).all())
        self.assertTrue((mesh.origin < np.arange(len(T))).sum() == len(T) - n0)
        # conforming: no vertex lies strictly inside an edge of another face (T-junction)
        for (a, b) in edges_of(mesh):
            pa, pb = mesh.V[a], mesh.V[b]
            d = pb - pa
            t = (mesh.V - pa) @ d / (d @ d)
            off = np.linalg.norm(pa + t[:, None] * d - mesh.V, axis=1)
            inside = (t > 1e-9) & (t < 1 - 1e-9) & (off < 1e-9)
            self.assertFalse(inside.any(), f'T-junction on edge {a}-{b}')


class SingleFace(Invariants):
    def test_segment_inside_one_face(self):
        tri = np.array([[(0., 0., 0.), (4., 0., 0.), (0., 4., 0.)]])
        mesh = mc.CutMesh(tri)
        info = mesh.cut(op(mesh, (1., 1., 0.), (2., 1., 0.), (0, 1, 0)))
        self.assertEqual(len(mesh.F), 5)
        self.assertEqual(info['new_vertices'], 2)
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, (1., 1., 0.), (2., 1., 0.)))
        self.assertEqual(mesh.parent.tolist(), [0] * 5)
        self.assertEqual(mesh.origin.tolist(), [0, 0, 0, 0, 0])

    def test_points_on_one_ray_from_a_corner(self):
        tri = np.array([[(0., 0., 0.), (4., 0., 0.), (0., 4., 0.)]])
        mesh = mc.CutMesh(tri)
        mesh.cut(op(mesh, (.5, .5, 0.), (1.5, 1.5, 0.), (1, -1, 0)))       # on the line through corner 0: the second point lies on a spoke
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, (.5, .5, 0.), (1.5, 1.5, 0.)))

    def test_chord_from_edge_to_edge(self):
        tri = np.array([[(0., 0., 0.), (4., 0., 0.), (0., 4., 0.)]])
        mesh = mc.CutMesh(tri)
        # both points within END_TOL of the edges: the cut goes edge to edge, no vertex inside the face
        mesh.cut(op(mesh, (0.01, 1., 0.), (2.99, 1., 0.), (0, 1, 0)))
        self.assertEqual(len(mesh.F), 3)
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, (0., 1., 0.), (3., 1., 0.)))

    def test_end_on_a_vertex(self):
        tri = np.array([[(0., 0., 0.), (4., 0., 0.), (0., 4., 0.)]])
        mesh = mc.CutMesh(tri)
        mesh.cut(op(mesh, (0.001, 0.001, 0.), (1., 1., 0.), (1, -1, 0)))    # starts at corner 0 (snapped), ends inside
        self.check(mesh, tri)
        self.assertEqual(len(mesh.V), 4)
        self.assertTrue(has_segment(mesh, (0., 0., 0.), (1., 1., 0.)))


class AcrossFaces(Invariants):
    def test_across_a_grid(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        p, q = (0.3, 0.6, 0.), (3.7, 2.3, 0.)
        d = np.subtract(q, p)
        mesh.cut(op(mesh, p, q, (-d[1], d[0], 0)))
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, p, q))
        self.assertGreater(len(mesh.F), len(tri) + 8)
        # untouched faces keep their index and corners
        same = [f for f in range(len(tri)) if np.array_equal(mesh.tri[f], tri[f])]
        self.assertGreater(len(same), 10)
        self.assertEqual(mesh.edge_flags()[same].tolist(), [0] * len(same))
        self.assertTrue(mesh.edge_flags().any())

    def test_through_existing_vertices_makes_no_slivers(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        # 0.2 % off the grid line y = 2 over squares of size 1: every vertex of that line is "on the plane", the path follows the edges
        with self.assertRaises(mc.CutError) as ctx:
            mesh.cut(op(mesh, (0.5, 2.002, 0.), (3.5, 2.002, 0.), (0, 1, 0)))
        self.assertIn('existing edges', str(ctx.exception))
        self.assertEqual(len(mesh.F), len(tri))
        # along the diagonal direction of other squares: passes exactly through grid vertices, new edges only inside the squares
        mesh.cut(op(mesh, (0.5, 3.5, 0.), (3.5, 0.5, 0.), (1, 1, 0)))
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, (0.5, 3.5, 0.), (3.5, 0.5, 0.)))
        self.assertGreater(area(mesh.tri).min(), 0.05)

    def test_two_cuts_cross(self):
        tri = grid()
        mesh = mc.apply(tri, [])
        mesh.cut(op(mesh, (0.3, 1.4, 0.), (3.6, 1.4, 0.), (0, 1, 0)))
        n1 = len(mesh.F)
        mesh.cut(op(mesh, (1.3, 0.2, 0.), (1.3, 3.7, 0.), (1, 0, 0)))
        self.check(mesh, tri)
        self.assertGreater(len(mesh.F), n1)
        self.assertTrue(has_segment(mesh, (0.3, 1.4, 0.), (3.6, 1.4, 0.)))
        self.assertTrue(has_segment(mesh, (1.3, 0.2, 0.), (1.3, 3.7, 0.)))
        self.assertTrue((mesh.origin[n1:] < n1).all())

    def test_gap_is_not_jumped(self):
        tri = np.concatenate([grid(2, 2), grid(2, 2) + np.array([5., 0., 0.])])
        mesh = mc.CutMesh(tri)
        with self.assertRaises(mc.CutError) as ctx:
            mesh.cut(op(mesh, (0.5, 0.7, 0.), (6.5, 0.7, 0.), (0, 1, 0)))
        self.assertIn('not connected', str(ctx.exception))
        self.assertEqual(len(mesh.F), len(tri))

    def test_bad_ops(self):
        tri = grid(2, 2)
        mesh = mc.CutMesh(tri)
        good = op(mesh, (0.3, 0.6, 0.), (1.7, 0.6, 0.), (0, 1, 0))
        for change, text in (({'normal': [0, 0, 0]}, 'no normal'), ({'normal': [1, 0, 0]}, 'both points'),
                             ({'a': {'face': 99, 'bary': [1, 0, 0]}}, 'out of range'), ({'b': good['a']}, 'same point')):
            with self.assertRaises(mc.CutError) as ctx:
                mesh.cut({**good, **change})
            self.assertIn(text, str(ctx.exception))
        for bad in ('x', [1], [{'a': 1}], [{'a': {'face': -1, 'bary': [1, 0, 0]}}], [{**good, 'normal': [1, 2]}], [{**good, 'normal': [1, 2, float('nan')]}]):
            with self.assertRaises(mc.CutError):
                mc.clean_ops(bad)
        self.assertEqual(mc.clean_ops([good]), [good])
        with self.assertRaises(mc.CutError) as ctx:
            mc.apply(tri, [good, {**good, 'normal': [1, 0, 0]}])
        self.assertTrue(str(ctx.exception).startswith('cut 2:'))


def vertex_at(mesh, point):
    """{face, corner} of the mesh vertex at `point` (the first face that has it)."""
    d = np.linalg.norm(mesh.tri - np.asarray(point, float), axis=2)
    f, k = np.argwhere(d < 1e-9)[0]
    return {'face': int(f), 'corner': int(k)}


def edge_at(mesh, p, q, t):
    """{face, edge, t} of the point at t along the mesh edge from vertex position p to q (the first face that has the edge that way round)."""
    T = mesh.tri
    for f in range(len(T)):
        for k in range(3):
            if np.linalg.norm(T[f][k] - p) < 1e-9 and np.linalg.norm(T[f][(k + 1) % 3] - q) < 1e-9:
                return {'face': f, 'edge': k, 't': float(t)}
    raise AssertionError('no such edge')


class SnappedEnds(Invariants):
    """Ops of version 2 (user change 2026-12-04): an end point is a vertex or a point on an edge, never inside a triangle; no fan at the ends."""

    def no_fan(self, mesh, tri0, new_vertices):
        """Every new vertex lies on an original edge of the mesh it was made on, i.e. none inside a face."""
        self.assertEqual(len(mesh.V) - len(mc.CutMesh(tri0).V), new_vertices)

    def test_vertex_to_vertex_across_many_faces(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        a, b = (0., 1., 0.), (4., 2., 0.)                              # grid vertices; the line crosses the four squares of row 1 (6 faces)
        info = mesh.cut({'a': vertex_at(mesh, a), 'b': vertex_at(mesh, b), 'normal': [-1., 4., 0.]})
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, a, b))
        self.assertEqual(info['faces_cut'], 6)
        # the new vertices are exactly the crossings of the line with the grid's edges: all strictly between a and b, none at the ends
        new = mesh.V[len(mc.CutMesh(tri).V):]
        t = (new[:, 0] - a[0]) / 4
        self.assertTrue(((t > 1e-9) & (t < 1 - 1e-9)).all())
        self.assertTrue(np.allclose(new[:, 1], 1 + t))
        # ... and the faces round the two end vertices that the line does not enter are untouched
        untouched = [f for f in range(len(tri)) if np.array_equal(mesh.tri[f], tri[f])]
        self.assertEqual(len(untouched), len(tri) - info['faces_cut'])
        self.assertEqual(len(mesh.F), len(tri) + info['new_faces'])
        self.assertLessEqual(len(mesh.F), len(tri) + 2 * info['faces_cut'])

    def test_vertex_end_makes_no_new_vertex_and_no_fan(self):
        tri = np.array([[(0., 0., 0.), (4., 0., 0.), (0., 4., 0.)], [(4., 0., 0.), (4., 4., 0.), (0., 4., 0.)]])
        mesh = mc.CutMesh(tri)
        # corner (0, 0) of face 0 to corner (4, 4) of face 1: one new vertex where the line crosses the shared edge, each face in two pieces
        mesh.cut({'a': vertex_at(mesh, (0., 0., 0.)), 'b': vertex_at(mesh, (4., 4., 0.)), 'normal': [1., -1., 0.]})
        self.check(mesh, tri)
        self.assertEqual((len(mesh.F), len(mesh.V)), (4, 5))
        self.assertTrue(has_segment(mesh, (0., 0., 0.), (4., 4., 0.)))

    def test_edge_points(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        # from a point on the left border edge of square (0, 0) to a point on the top edge of square (3, 1)
        a = edge_at(mesh, (0., 1., 0.), (0., 0., 0.), 0.4)             # (0, 0.6)
        b = edge_at(mesh, (4., 2., 0.), (3., 2., 0.), 0.3)             # (3.7, 2)
        pa, pb = np.array([0., .6, 0.]), np.array([3.7, 2., 0.])
        d = pb - pa
        mesh.cut({'a': a, 'b': b, 'normal': [-d[1], d[0], 0.]})
        self.check(mesh, tri)
        self.assertTrue(has_segment(mesh, pa, pb))
        new = mesh.V[len(mc.CutMesh(tri).V):]
        self.assertTrue(any(np.allclose(v, pa) for v in new) and any(np.allclose(v, pb) for v in new))     # the end points are vertices now
        # every new vertex is on a grid line (an original edge): nothing inside a square's triangle except on its diagonal
        on_line = (np.abs(new[:, 0] - np.round(new[:, 0])) < 1e-9) | (np.abs(new[:, 1] - np.round(new[:, 1])) < 1e-9) \
            | (np.abs((new[:, 0] % 1) - (new[:, 1] % 1)) < 1e-9)
        self.assertTrue(on_line.all())

    def test_edge_point_near_the_end_of_its_edge_is_that_vertex(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        a = edge_at(mesh, (0., 1., 0.), (0., 0., 0.), 0.01)            # 1 % from (0, 1): that vertex
        b = vertex_at(mesh, (4., 3., 0.))
        mesh.cut({'a': a, 'b': b, 'normal': [-2., 4., 0.]})
        same = mc.apply(tri, [{'a': vertex_at(mc.CutMesh(tri), (0., 1., 0.)), 'b': vertex_at(mc.CutMesh(tri), (4., 3., 0.)), 'normal': [-2., 4., 0.]}])
        self.assertEqual(mesh.sha256(), same.sha256())

    def test_path_leaves_a_vertex_along_an_existing_edge(self):
        """The plane holds existing edges on part of the way: those are followed (nothing is cut there, no zero-area faces), the rest is cut."""
        tri = grid()
        # square (1, 1) gets the other diagonal: (2, 1)-(1, 2) instead of (1, 1)-(2, 2)
        k = 2 * (1 * 4 + 1)
        a, b, c, d = (1., 1., 0.), (2., 1., 0.), (2., 2., 0.), (1., 2., 0.)
        tri[k], tri[k + 1] = (a, b, d), (b, c, d)
        mesh = mc.CutMesh(tri)
        info = mesh.cut({'a': vertex_at(mesh, (0., 0., 0.)), 'b': vertex_at(mesh, (3., 3., 0.)), 'normal': [1., -1., 0.]})
        self.check(mesh, tri)                                           # (area > 0 for every face, no T-junction)
        self.assertEqual((info['faces_cut'], info['new_vertices'], info['new_faces']), (2, 1, 2))     # only square (1, 1), at its centre
        self.assertTrue(np.allclose(mesh.V[-1], (1.5, 1.5, 0.)))
        self.assertTrue(has_segment(mesh, (0., 0., 0.), (3., 3., 0.)))
        # the whole way along existing edges: nothing to cut
        plain = mc.CutMesh(grid())
        with self.assertRaises(mc.CutError) as ctx:
            plain.cut({'a': vertex_at(plain, (0., 0., 0.)), 'b': vertex_at(plain, (3., 3., 0.)), 'normal': [1., -1., 0.]})
        self.assertIn('existing edges', str(ctx.exception))
        # an EDGE point whose edge lies in the plane: the path starts at the edge's vertex on the way
        m2 = mc.CutMesh(tri)
        m2.cut({'a': edge_at(m2, (0., 0., 0.), (1., 1., 0.), 0.5), 'b': vertex_at(m2, (3., 3., 0.)), 'normal': [1., -1., 0.]})
        self.assertEqual(m2.sha256(), mesh.sha256())

    def test_chained_cut_from_the_vertex_the_last_one_made(self):
        tri = grid()
        mesh = mc.CutMesh(tri)
        pb = np.array([3.7, 2., 0.])
        mesh.cut({'a': vertex_at(mesh, (0., 1., 0.)), 'b': edge_at(mesh, (4., 2., 0.), (3., 2., 0.), 0.3), 'normal': [-1., 3.7, 0.]})
        n1 = len(mesh.F)
        mesh.cut({'a': vertex_at(mesh, pb), 'b': vertex_at(mesh, (2., 4., 0.)), 'normal': [2., 1.7, 0.]})     # on from the new vertex
        self.check(mesh, tri)
        self.assertGreater(len(mesh.F), n1)
        self.assertTrue(has_segment(mesh, pb, (2., 4., 0.)))

    def test_corners_that_differ_by_rounding_noise_are_one_vertex(self):
        """A seam whose two sides differ by 1e-17 (sin(2 pi) beside 0): a cut that starts at that vertex leaves through either side."""
        left = [(-1., 0., 0.), (-7e-17, 0., 0.), (-7e-17, 1., 0.)]
        right = [(0., 0., 0.), (1., 0., 0.), (0., 1., 0.)]
        far = [(1., 0., 0.), (1., 1., 0.), (0., 1., 0.)]
        tri = np.array([left, right, far])
        mesh = mc.CutMesh(tri)
        self.assertEqual(len(mesh.V), 5)
        info = mesh.cut({'a': {'face': 0, 'corner': 1}, 'b': {'face': 2, 'corner': 1}, 'normal': [1., -1., 0.]})     # (0,0) of the LEFT face -> (1,1)
        self.assertEqual((info['faces_cut'], info['new_vertices']), (2, 1))
        self.assertTrue(np.allclose(mesh.V[-1], (.5, .5, 0.)))

    def test_ops_and_versions(self):
        good = [{'a': {'face': 0, 'corner': 2}, 'b': {'face': 3, 'edge': 1, 't': 0.25}, 'normal': [0, 1, 0]},
                {'a': {'face': 0, 'bary': [0.2, 0.3, 0.5]}, 'b': {'face': 1, 'corner': 0}, 'normal': [0., 1., 0.]}]     # a version 1 end point still parses
        clean = mc.clean_ops(good)
        self.assertEqual(clean[0], {'a': {'face': 0, 'corner': 2}, 'b': {'face': 3, 'edge': 1, 't': 0.25}, 'normal': [0., 1., 0.]})
        self.assertEqual(clean[1]['a'], {'face': 0, 'bary': [0.2, 0.3, 0.5]})
        for bad in ({'face': 0, 'corner': 3}, {'face': 0, 'corner': True}, {'face': 0, 'edge': 1}, {'face': 0, 'edge': 1, 't': 1.5},
                    {'face': 0, 'edge': '1', 't': .5}, {'face': 0}):
            with self.assertRaises(mc.CutError):
                mc.clean_ops([{**good[0], 'a': bad}])
        self.assertEqual((mc.VERSION, mc.VERSIONS), (2, (1, 2)))
        # the digest of a mesh made by version 1 ops did not change with the new op format (their geometry is as it was)
        tri = grid()
        m = mc.CutMesh(tri)
        m.cut(op(m, (0.3, 0.6, 0.), (3.7, 2.3, 0.), (-1.7, 3.4, 0)))
        self.assertEqual(m.sha256(), '0b106b8fe8d0a9aff8e30cd557e50ea4023f3d8f2400144075cda5b3c717f15e')


class ClosedLoop(Invariants):
    def test_the_shorter_way_round(self):
        tri = cylinder()
        z = 1.4
        p = lambda deg: (np.cos(np.radians(deg)) * 0.97, np.sin(np.radians(deg)) * 0.97, z)       # noqa: E731

        def on(mesh, deg):
            """The point of the tube's surface at this angle and height (the tube is a 12-gon: scale the direction onto its face)."""
            T = mesh.tri
            d = np.array([np.cos(np.radians(deg)), np.sin(np.radians(deg)), 0.])
            best = None
            for f in range(len(T)):
                a, b, c = T[f]
                n = np.cross(b - a, c - a)
                den = n @ d
                if abs(den) < 1e-12:
                    continue
                t = (n @ (a - np.array([0, 0, z]))) / den
                if t <= 0:
                    continue
                x = np.array([0, 0, z]) + t * d
                m = np.stack([b - a, c - a], 1)
                (u, v), *_ = np.linalg.lstsq(m, x - a, rcond=None)
                w = np.array([1 - u - v, u, v])
                if w.min() > -1e-9 and (best is None or w.min() > best[1].min()):
                    best = (f, w, x)
            return {'face': best[0], 'bary': [float(k) for k in np.clip(best[1], 0, None)]}, best[2]

        mesh = mc.CutMesh(tri)
        a, pa = on(mesh, 20)
        b, pb = on(mesh, 100)
        mesh.cut({'a': a, 'b': b, 'normal': [0, 0, 1]})
        self.check(mesh, tri)
        new = mesh.V[len(mc.CutMesh(tri).V):]
        ang = np.degrees(np.arctan2(new[:, 1], new[:, 0])) % 360
        self.assertTrue(((ang > 19) & (ang < 101)).all(), ang)             # the short arc, never the 280 degrees round the back
        self.assertTrue(np.allclose(new[:, 2], z))
        _ = p


class Determinism(unittest.TestCase):
    def test_same_arrays_and_digest(self):
        tri = grid()
        m0 = mc.CutMesh(tri)
        ops = [op(m0, (0.3, 0.6, 0.), (3.7, 2.3, 0.), (-1.7, 3.4, 0))]
        m1 = mc.apply(tri, ops)
        ops.append(op(m1, (1.3, 0.2, 0.), (1.3, 3.7, 0.), (1, 0, 0)))
        a, b = mc.apply(tri, ops), mc.apply(tri.copy(), mc.clean_ops(ops))
        for name in ('F', 'V', 'parent', 'origin', 'bary'):
            self.assertTrue(np.array_equal(getattr(a, name), getattr(b, name)), name)
        self.assertEqual(a.sha256(), b.sha256())
        self.assertNotEqual(a.sha256(), m1.sha256())
        self.assertNotEqual(m1.sha256(), m0.sha256())
        # a prefix of the ops gives a prefix of the faces' parents (appended numbering)
        self.assertTrue(np.array_equal(a.parent[:len(m1.F)], m1.parent))

    def test_float32_positions_weld(self):
        """The pieces written as float32 (the shadow GLB) still share their new vertices exactly."""
        tri = grid()
        mesh = mc.CutMesh(tri * 0.137)
        mesh.cut(op(mesh, (0.3 * 0.137, 0.6 * 0.137, 0.), (3.7 * 0.137, 2.3 * 0.137, 0.), (-1.7, 3.4, 0)))
        again = mc.CutMesh(mesh.tri.astype(np.float32))
        self.assertEqual(len(again.V), len(mesh.V))


if __name__ == '__main__':
    unittest.main()
