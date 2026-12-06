"""Tests of mesh_remove.py (3D Paint role `remove`: delete faces, close the holes), on synthetic meshes (numpy only).

    python -m unittest tools/tripo_pipeline/test_mesh_remove.py
"""
import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mesh_remove as mr  # noqa: E402


def grid(nx=6, ny=6, z=None):
    """A welded nx x ny grid of unit squares (two triangles each, counter-clockwise seen from +z): V, F. z(x, y) lifts it."""
    V = np.array([(i, j, 0.) for j in range(ny + 1) for i in range(nx + 1)], float)
    if z is not None:
        V[:, 2] = [z(x, y) for x, y, _ in V]
    F = []
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            b, c, d = a + 1, a + nx + 2, a + nx + 1
            F += [(a, b, c), (a, c, d)]
    return V, np.array(F, np.int64)


def cells(nx, which):
    """Face mask helper: the two triangles of every (i, j) cell in `which` of a grid nx wide."""
    return [2 * (j * nx + i) + k for i, j in which for k in (0, 1)]


def sphere(n=12, m=8):
    """A closed UV sphere, outward winding: V, F."""
    V = [(0., 0., 1.)]
    for j in range(1, m):
        t = np.pi * j / m
        for i in range(n):
            p = 2 * np.pi * i / n
            V.append((np.sin(t) * np.cos(p), np.sin(t) * np.sin(p), np.cos(t)))
    V.append((0., 0., -1.))
    F = []
    ring = lambda j, i: 1 + (j - 1) * n + i % n                     # noqa: E731
    for i in range(n):
        F.append((0, ring(1, i), ring(1, i + 1)))
        F.append((len(V) - 1, ring(m - 1, i + 1), ring(m - 1, i)))
    for j in range(1, m - 1):
        for i in range(n):
            a, b, c, d = ring(j, i), ring(j + 1, i), ring(j + 1, i + 1), ring(j, i + 1)
            F += [(a, b, c), (a, c, d)]
    return np.array(V, float), np.array(F, np.int64)


def mask_of(n, faces):
    m = np.zeros(n, bool)
    m[list(faces)] = True
    return m


def directed_ok(F):
    """No directed edge is used twice (consistent winding of a manifold surface)."""
    d = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    return len(np.unique(d, axis=0)) == len(d)


def area(V, F):
    return float(np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1).sum() / 2)


def normals(V, F):
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-30)


def volume(V, F):
    return float(np.einsum('ij,ij->', V[F[:, 0]], np.cross(V[F[:, 1]], V[F[:, 2]])) / 6)


class Holes(unittest.TestCase):
    def test_nothing_removed(self):
        V, F = grid()
        res = mr.remove(V, F, np.zeros(len(F), bool))
        self.assertTrue(np.array_equal(res.F, F) and np.array_equal(res.V, V))
        self.assertTrue(np.array_equal(res.parent, np.arange(len(F))) and not res.filled.any())
        self.assertEqual(res.info['holes'], 0)

    def test_single_hole(self):
        V, F = grid()
        gone = cells(6, [(2, 2), (3, 2), (2, 3), (3, 3)])
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 1)
        self.assertEqual(res.info['trims'], 0)
        self.assertEqual(res.info['fans'], 0)
        self.assertEqual(int(res.filled.sum()), 8 - 2)                 # an 8-vertex loop -> 6 triangles, no new vertex
        self.assertEqual(len(res.F), len(F) - 8 + 6)
        self.assertAlmostEqual(area(res.V, res.F), 36.0)               # the flat hole is covered exactly
        self.assertTrue(directed_ok(res.F))
        self.assertTrue((normals(res.V, res.F)[:, 2] > 0.99).all())    # same side as the neighbours
        self.assertEqual(mr.open_edges(res.F), mr.open_edges(F))       # only the grid's own border is open
        self.assertEqual(len(res.V), len(V) - 1)                       # the vertex inside the patch is dropped
        kept = np.flatnonzero(~mask_of(len(F), gone))
        self.assertTrue(np.array_equal(res.parent[~res.filled], kept))  # kept faces keep their order
        self.assertTrue(np.allclose(res.V, V[res.vsrc]))

    def test_concave_hole(self):
        V, F = grid(7, 7)
        gone = cells(7, [(1, 1), (2, 1), (3, 1), (4, 1), (1, 2), (1, 3), (1, 4), (2, 4), (3, 4), (4, 4), (4, 2)])   # a C shape + a spur
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 1)
        self.assertEqual(res.info['fans'], 0)
        self.assertAlmostEqual(area(res.V, res.F), 49.0)
        self.assertTrue(directed_ok(res.F))
        self.assertTrue((normals(res.V, res.F[res.filled])[:, 2] > 0.99).all())
        self.assertEqual(mr.open_edges(res.F), mr.open_edges(F))

    def test_non_planar_hole_is_a_fan(self):
        n, rings = 12, 6
        V = np.array([(np.cos(2 * np.pi * i / n), np.sin(2 * np.pi * i / n), float(k)) for k in range(rings + 1) for i in range(n)])
        F = []
        for k in range(rings):
            for i in range(n):
                a, b = k * n + i, k * n + (i + 1) % n
                F += [(a, b, b + n), (a, b + n, a + n)]
        F = np.array(F, np.int64)
        gone = [2 * (k * n + i) + s for k in (2, 3) for i in range(7) for s in (0, 1)]       # over half the way round: a strongly bent hole
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 1)
        self.assertEqual(res.info['fans'], 1)
        self.assertEqual(res.info['new_vertices'], 1)
        loop = 2 * 7 + 2 * 2
        self.assertEqual(int(res.filled.sum()), loop)
        self.assertTrue(directed_ok(res.F))
        self.assertEqual(mr.open_edges(res.F), mr.open_edges(F))
        self.assertTrue(np.allclose(res.V[:-1], V[res.vsrc[:-1]]))
        self.assertLess(res.vsrc[-1], len(V))

    def test_trim_at_an_open_border_is_not_filled(self):
        V, F = grid()
        gone = cells(6, [(0, 2), (1, 2), (0, 3)])                       # touches the grid's own border
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 0)
        self.assertEqual(res.info['trims'], 1)
        self.assertFalse(res.filled.any())
        self.assertEqual(len(res.F), len(F) - 6)

    def test_floating_fragment_just_goes(self):
        V, F = grid(3, 3)
        V2, F2 = grid(2, 2)
        Vb = np.concatenate([V, V2 + (10, 0, 0)])
        Fb = np.concatenate([F, F2 + len(V)])
        res = mr.remove(Vb, Fb, np.arange(len(Fb)) >= len(F))
        self.assertTrue(np.array_equal(res.F, F) and np.array_equal(res.V, V))
        self.assertEqual(res.info['holes'], 0)
        self.assertEqual(res.info['trims'], 0)                          # (the first grid's own border is not a trim)
        s, sf = sphere()
        Vc = np.concatenate([V, s + (0, 0, 9)])
        res = mr.remove(Vc, np.concatenate([F, sf + len(V)]), np.arange(len(F) + len(sf)) >= len(F))    # a closed fragment: no border at all
        self.assertTrue(np.array_equal(res.F, F))
        self.assertFalse(res.filled.any())

    def test_two_holes(self):
        V, F = grid(8, 6)
        gone = cells(8, [(1, 1), (1, 2)]) + cells(8, [(5, 3), (6, 3), (5, 4)])
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 2)
        self.assertAlmostEqual(area(res.V, res.F), 48.0)
        self.assertTrue(directed_ok(res.F))
        self.assertEqual(len(set(res.parent[res.filled].tolist())), 2)  # one parent per hole

    def test_pinched_loop(self):
        V, F = grid()
        gone = cells(6, [(1, 1), (2, 2)])                               # two squares that share only the vertex (2, 2)
        res = mr.remove(V, F, mask_of(len(F), gone))
        self.assertEqual(res.info['holes'], 2)
        self.assertEqual(int(res.filled.sum()), 4)
        self.assertAlmostEqual(area(res.V, res.F), 36.0)
        self.assertTrue(directed_ok(res.F))
        self.assertEqual(mr.open_edges(res.F), mr.open_edges(F))

    def test_attribute_carry(self):
        V, F = grid()
        role = np.array(['green'] * len(F), object)
        role[cells(6, [(i, j) for i in range(6) for j in range(3, 6)])] = 'blue'            # the upper half
        gone = cells(6, [(2, 1), (3, 1), (2, 2), (3, 2)])               # a 2 x 2 hole: 6 edges on green, 2 on blue
        mask = mask_of(len(F), gone)
        res = mr.remove(V, F, mask, labels=role)
        new = role[res.parent]
        self.assertEqual(set(new[res.filled].tolist()), {'green'})
        self.assertFalse(mask[res.parent].any())                        # a parent is always a kept face
        self.assertEqual(len(set(res.parent[res.filled].tolist())), 1)
        gone = cells(6, [(2, 2), (3, 2), (2, 3), (3, 3), (2, 4), (3, 4)])   # 2 edges on green, 8 on blue
        res = mr.remove(V, F, mask_of(len(F), gone), labels=role)
        self.assertEqual(set(role[res.parent][res.filled].tolist()), {'blue'})

    def test_closed_mesh_stays_watertight(self):
        V, F = sphere(16, 10)
        self.assertEqual(mr.open_edges(F), 0)
        cen = V[F].mean(1)
        mask = (cen[:, 0] > 0.55)                                       # a cap on the +x side
        self.assertGreater(int(mask.sum()), 10)
        res = mr.remove(V, F, mask)
        self.assertEqual(res.info['holes'], 1)
        self.assertEqual(mr.open_edges(res.F), 0)
        self.assertTrue(directed_ok(res.F))
        self.assertGreater(volume(res.V, res.F), 0)                     # still outward
        self.assertLess(volume(res.V, res.F), volume(V, F))
        nf = np.cross(res.V[res.F[res.filled][:, 1]] - res.V[res.F[res.filled][:, 0]], res.V[res.F[res.filled][:, 2]] - res.V[res.F[res.filled][:, 0]])
        self.assertGreater(nf.sum(0)[0] / np.linalg.norm(nf, axis=1).sum(), 0.9)   # the lid faces out along +x
        self.assertTrue((nf[:, 0] > -1e-9).all())
        self.assertLess(res.V[:, 0].max(), V[:, 0].max())

    def test_cap_at_the_pole_and_single_face(self):
        V, F = sphere()
        res = mr.remove(V, F, mask_of(len(F), [0]))                      # one triangle: the hole is refilled by one triangle
        self.assertEqual((res.info['holes'], int(res.filled.sum())), (1, 1))
        self.assertEqual(mr.open_edges(res.F), 0)
        self.assertAlmostEqual(volume(res.V, res.F), volume(V, F))

    def test_deterministic(self):
        V, F = sphere(16, 10)
        mask = V[F].mean(1)[:, 2] > 0.3
        a, b = mr.remove(V, F, mask), mr.remove(V.copy(), F.copy(), mask.copy())
        self.assertTrue(np.array_equal(a.F, b.F) and np.array_equal(a.V, b.V) and np.array_equal(a.parent, b.parent))

    def test_everything_removed(self):
        V, F = grid(2, 2)
        res = mr.remove(V, F, np.ones(len(F), bool))
        self.assertEqual((len(res.F), len(res.V)), (0, 0))


class Soup(unittest.TestCase):
    def test_soup_and_weld(self):
        V, F = grid()
        tri = V[F]
        W, G = mr.weld(tri)
        self.assertEqual(len(W), len(V))
        self.assertTrue(np.allclose(W[G], tri))
        out, parent, filled, info = mr.remove_soup(tri, mask_of(len(F), cells(6, [(2, 2)])))
        self.assertEqual(info['holes'], 1)
        self.assertEqual(out.shape, (len(F), 3, 3))
        self.assertTrue(np.allclose(out[~filled], tri[parent[~filled]]))

    def test_fill_loop_shapes(self):
        sq = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], float)
        tris, centre = mr.fill_loop(sq)
        self.assertIsNone(centre)
        self.assertEqual(len(tris), 2)
        bow = np.array([(0, 0, 0), (1, 1, 0), (1, 0, 0), (0, 1, 0)], float)       # self-crossing in its plane: a fan
        tris, centre = mr.fill_loop(bow)
        self.assertIsNotNone(centre)
        self.assertEqual(len(tris), 4)


if __name__ == '__main__':
    unittest.main()
