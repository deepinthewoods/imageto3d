"""Knife cuts of a reduced LOD (3D modal Paint, user request 2026-12-04): the ONE implementation that turns the LOD's triangles and an ordered
list of cut operations into the EFFECTIVE mesh. The LOD files are never rewritten: the ops are stored with the label edits
(`<module>/reduced/label_edits/lod_<lv>.json`, `cuts`; tools/tripo_pipeline/label_edits.py, tools/preview/v2/paint_labels.py) and every reader
of per-face data builds the effective mesh here (the browser gets it from POST /api/v2/cut_mesh; only its preview line is its own).

    mesh = mesh_cuts.apply(tri, ops)       # tri: (n, 3, 3) corner positions of the GLB's triangles in face-index order; CutError on a bad op
    mesh.tri (m, 3, 3)  mesh.parent (m,)  mesh.origin (m,)  mesh.bary (m, 3, 3)  mesh.edge_flags()  mesh.sha256()

An op = {"a": <end>, "b": <end>, "normal": [x, y, z]}: two points of the mesh AS IT IS WHEN THE OP IS APPLIED (after the ops before it) and the
normal of the cut plane (the plane passes through both points; the painter uses the plane through the two points and the eye, i.e. the
screen line projected onto the surface). An <end> is (ops VERSION 2, user change 2026-12-04: end points never lie inside a triangle)
    {"face": i, "corner": k}            the VERTEX at corner k (0..2) of face i (the painter's default: the nearest vertex of the face under the mouse)
    {"face": i, "edge": k, "t": t}      the point at t (0..1) along the EDGE from corner k to corner k+1 of face i (the painter with Ctrl held);
                                        within END_TOL of an end of the edge it is that vertex
or, in ops written by VERSION 1 (still applied exactly as they were), {"face": i, "bary": [u, v, w]}: any point of face i.
The path starts / ends AT that vertex or edge point and leaves through whichever face around it the walk takes: no face is fanned around an
end point (a VERSION 1 end point inside a face still makes its fan).

What a cut does (a change of the result of stored ops needs a new DIGEST tag: the stored `mesh_sha256` refuses a silent difference):
* vertices are welded by position (bit-identical corners; also corners within WELD_TOL x the size, i.e. rounding noise). A vertex within max(ABS_TOL x bbox diagonal, REL_TOL x its shortest edge) of the plane is ON the
  plane: the cut runs through it instead of leaving a sliver beside it;
* the path is the shortest connected chain from a to b in the plane's intersection with the surface (Dijkstra over: on-plane vertices and
  edge crossings; one arc per crossed face = its segment, one per on-plane edge). So it crosses as many faces as lie between the points,
  never jumps a gap, and takes the shorter way round a closed loop. A vertex end point is on the plane by definition, an edge end point
  is that edge's crossing. (VERSION 1 end points: within END_TOL of the end of the face's segment they start at that edge crossing / vertex,
  otherwise they are a new vertex inside the face.) A path that only follows existing edges cuts nothing and is refused;
* every face with a piece of the path, or with a new vertex on one of its edges (no T-junctions), is re-triangulated: a chord gives two
  convex polygons (ear clipped), an end point inside the face a fan around it;
* FACE INDEX: the first piece keeps the index of the face that was cut, the others are appended. Indices of untouched faces never move and an
  op is undone by truncation. `parent` = the ORIGINAL face of every face, `origin` = the face it was split from by the op that made it (itself
  for faces 0..n0-1), `bary` = its corners as barycentric coordinates in the parent (interpolates any per-corner attribute).
Deterministic: same input, same arrays (numpy float64 arithmetic only, fixed orders). Needs numpy only.
"""
from __future__ import annotations

import hashlib
import heapq
import math

import numpy as np

VERSION = 2           # the op format written now (end points = a vertex or a point on an edge)
VERSIONS = (1, 2)     # `cuts.version` values that are applied (1: end points anywhere in a face, `bary`); the geometry of a stored op never changes
DIGEST = 'mesh_cuts-1'
ABS_TOL = 1e-7        # x the bounding box diagonal
WELD_TOL = 1e-9       # x the diagonal: corners of the GLB this close are one vertex (exact equality is the normal case)
REL_TOL = 0.01        # x the vertex's shortest edge: closer to the plane = on the plane
END_TOL = 0.03        # x the length of the edge (an edge end point) / of the face's segment (a v1 end point): this close to its end = that end
PLANE_TOL = 2e-3      # x the diagonal: how far apart the two points may be along the normal (float32 picks)
MAX_OPS = 2000
BARY_EPS = 1e-9


class CutError(ValueError):
    """An op that cannot be applied (bad face / coordinates, no connected path, a degenerate result)."""


def clean_ops(ops) -> list[dict]:
    """The ops as plain JSON values in the stored form; CutError on a malformed list (faces are range-checked when applied)."""
    if ops is None:
        return []
    if not isinstance(ops, list):
        raise CutError('cuts must be a list of {a, b, normal}')
    if len(ops) > MAX_OPS:
        raise CutError(f'at most {MAX_OPS} cuts')
    out = []
    for k, op in enumerate(ops):
        if not isinstance(op, dict):
            raise CutError(f'cut {k + 1}: not an object')
        clean = {}
        for end in ('a', 'b'):
            ref = op.get(end)
            if not isinstance(ref, dict):
                raise CutError(f'cut {k + 1}: `{end}` must be {{face, corner}}, {{face, edge, t}} or {{face, bary}}')
            face = ref.get('face')
            if isinstance(face, bool) or not isinstance(face, int) or face < 0:
                raise CutError(f'cut {k + 1}: bad face {face!r}')
            if 'corner' in ref or 'edge' in ref:
                key = 'corner' if 'corner' in ref else 'edge'
                index = ref.get(key)
                if isinstance(index, bool) or index not in (0, 1, 2):
                    raise CutError(f'cut {k + 1}: {end}.{key} must be 0, 1 or 2')
                clean[end] = {'face': face, key: int(index)}
                if key == 'edge':
                    t = ref.get('t')
                    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or not 0 <= t <= 1:
                        raise CutError(f'cut {k + 1}: {end}.t must be a number from 0 to 1')
                    clean[end]['t'] = float(t)
            else:
                clean[end] = {'face': face, 'bary': _floats(ref.get('bary'), f'cut {k + 1}: {end}.bary')}
        clean['normal'] = _floats(op.get('normal'), f'cut {k + 1}: normal')
        out.append(clean)
    return out


def _floats(value, what) -> list[float]:
    if not isinstance(value, list) or len(value) != 3:
        raise CutError(f'{what} must be three numbers')
    out = []
    for x in value:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            raise CutError(f'{what} must be three finite numbers')
        out.append(float(x))
    return out


class CutMesh:
    """The effective mesh; `cut(op)` applies one more op in place."""

    def __init__(self, tri):
        tri = np.ascontiguousarray(np.asarray(tri, np.float64).reshape(-1, 3, 3))
        n = len(tri)
        if not np.isfinite(tri).all():
            raise CutError('the mesh has non-finite positions')
        if n:
            self.V, inv = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
            inv = np.asarray(inv, np.int64).reshape(-1)
            self.scale = float(np.linalg.norm(self.V.max(0) - self.V.min(0))) or 1.0
            # corners that differ only by rounding noise (-7e-17 beside 0 on a seam) are one vertex too: a cut that starts AT a vertex must
            # be able to leave through every face round it. Nothing changes for a mesh whose shared corners are bit-identical.
            _keys, first, merged = np.unique(np.round(self.V / (WELD_TOL * self.scale)), axis=0, return_index=True, return_inverse=True)
            if len(first) < len(self.V):
                self.V, inv = self.V[first], np.asarray(merged, np.int64).reshape(-1)[inv]
            self.F = inv.reshape(n, 3)
        else:
            self.V, self.F, self.scale = np.zeros((0, 3)), np.zeros((0, 3), np.int64), 1.0
        self.n0 = n
        self.parent = np.arange(n, dtype=np.int64)
        self.origin = np.arange(n, dtype=np.int64)
        self.bary = np.tile(np.eye(3), (n, 1, 1))
        self.ops = 0

    def copy(self):
        """An independent copy (cut() replaces the arrays, it never writes into them)."""
        other = CutMesh.__new__(CutMesh)
        other.__dict__.update(self.__dict__)
        return other

    # ------------------------------------------------------------------------------------------------------- results
    @property
    def tri(self):
        return self.V[self.F]

    def edge_flags(self):
        """uint8 per face, bit k set = the edge from corner k to corner k+1 is NEW (inside an original face, made by a cut)."""
        zero = self.bary < BARY_EPS                                   # (m, corner, component)
        flags = np.zeros(len(self.F), np.uint8)
        for k in range(3):
            on_boundary = (zero[:, k, :] & zero[:, (k + 1) % 3, :]).any(1)
            flags |= (~on_boundary).astype(np.uint8) << k
        return flags

    def sha256(self):
        h = hashlib.sha256(DIGEST.encode())
        h.update(np.ascontiguousarray(self.parent, '<i4').tobytes())
        h.update(np.ascontiguousarray(self.tri, '<f4').tobytes())
        return h.hexdigest()

    # ----------------------------------------------------------------------------------------------------------- cut
    def _end(self, ref, what):
        """An end point of an op: {kind: 'vertex' | 'edge' | 'bary', face, point, vertex?, edge? (u, v), t?}."""
        face = int(ref['face'])
        if not 0 <= face < len(self.F):
            raise CutError(f'{what}: face {face} out of range (0..{len(self.F) - 1})')
        ids = self.F[face].tolist()
        if 'corner' in ref:
            v = ids[int(ref['corner'])]
            return {'kind': 'vertex', 'face': face, 'vertex': v, 'point': self.V[v]}
        if 'edge' in ref:
            k, t = int(ref['edge']), float(ref['t'])
            u, v = ids[k], ids[(k + 1) % 3]
            length = float(np.linalg.norm(self.V[v] - self.V[u]))
            limit = max(ABS_TOL * self.scale, END_TOL * length)
            if u == v or t * length <= limit or (1 - t) * length <= limit:               # at an end of the edge: that vertex
                w = u if (u == v or t <= 0.5) else v
                return {'kind': 'vertex', 'face': face, 'vertex': w, 'point': self.V[w]}
            return {'kind': 'edge', 'face': face, 'edge': (u, v), 't': t, 'point': self.V[u] + t * (self.V[v] - self.V[u])}
        bary = np.asarray(ref['bary'], np.float64)
        if bary.min() < -1e-4 or abs(bary.sum() - 1) > 1e-3:
            raise CutError(f'{what}: bad barycentric coordinates')
        bary = np.clip(bary, 0, None)
        bary = bary / bary.sum()
        return {'kind': 'bary', 'face': face, 'point': bary @ self.V[self.F[face]]}

    def cut(self, op):
        V, F = self.V, self.F
        ends = [self._end(op['a'], 'start'), self._end(op['b'], 'end')]
        (fa, A), (fb, B) = [(e['face'], e['point']) for e in ends]
        nrm = np.asarray(op['normal'], np.float64)
        length = float(np.linalg.norm(nrm))
        if not length > 1e-12:
            raise CutError('the cut plane has no normal')
        nrm = nrm / length
        da, db = float(nrm @ A), float(nrm @ B)
        if abs(da - db) > PLANE_TOL * self.scale:
            raise CutError('the cut plane does not pass through both points')
        if float(np.linalg.norm(B - A)) <= ABS_TOL * self.scale:
            raise CutError('start and end are the same point')
        s = V @ nrm - (da + db) / 2
        # per-vertex tolerance: on the plane = within ABS_TOL of the size or REL_TOL of the vertex's shortest edge
        P = V[F]
        elen = np.linalg.norm(P[:, [1, 2, 0]] - P, axis=2)                       # edge k: corner k -> k+1
        shortest = np.full(len(V), np.inf)
        usable = np.where(elen > 0, elen, np.inf)
        np.minimum.at(shortest, F, usable)
        np.minimum.at(shortest, F[:, [1, 2, 0]], usable)
        tol = np.maximum(ABS_TOL * self.scale, REL_TOL * np.where(np.isfinite(shortest), shortest, 0.0))
        sg = np.where(s > tol, 1, np.where(s < -tol, -1, 0)).astype(np.int8)
        for e in ends:                                # a vertex end point is on the plane; an edge end point is its edge's crossing
            if e['kind'] == 'vertex':
                sg[e['vertex']] = 0
        for e in ends:
            if e['kind'] == 'edge' and sg[e['edge'][0]] * sg[e['edge'][1]] != -1:
                # the plane runs along the edge (an end of it is on the plane): the path leaves through that vertex anyway
                on = [x for x in e['edge'] if sg[x] == 0]
                if not on:
                    raise CutError('the cut plane does not cross the edge of one of the points')
                w = min(on, key=lambda i: (float(np.linalg.norm(V[i] - e['point'])), i))
                e.update(kind='vertex', vertex=w, point=V[w])
        fs = sg[F]
        area = np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1) / 2
        usable_face = ((F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2]) & (area > 1e-14 * self.scale ** 2))
        crossed = np.flatnonzero((fs == 1).any(1) & (fs == -1).any(1) & usable_face)
        flat = np.flatnonzero(((fs == 0).sum(1) >= 2) & usable_face)

        pos, edge_t, adj, seg = {}, {}, {}, {}
        for e in ends:                                # an edge end point IS the crossing of its edge (its own t, not the plane's rounding)
            if e['kind'] == 'edge':
                u, v = e['edge']
                node = ('e', u, v) if u < v else ('e', v, u)
                edge_t[node] = e['t'] if u < v else 1 - e['t']
                pos[node] = np.asarray(e['point'], np.float64)
                e['node'] = node

        def edge_node(i, j):
            lo, hi = (i, j) if i < j else (j, i)
            node = ('e', lo, hi)
            if node not in pos:
                t = float(s[lo] / (s[lo] - s[hi]))
                edge_t[node] = t
                pos[node] = V[lo] + t * (V[hi] - V[lo])
            return node

        def vertex_node(i):
            node = ('v', int(i))
            pos.setdefault(node, V[i])
            return node

        def arc(p, q, face):
            if p == q:
                return
            w = float(np.linalg.norm(pos[p] - pos[q]))
            adj.setdefault(p, []).append((q, w, face))
            adj.setdefault(q, []).append((p, w, face))

        for f in crossed.tolist():
            ids, sf = F[f].tolist(), fs[f].tolist()
            nodes = [vertex_node(ids[k]) for k in range(3) if sf[k] == 0]
            nodes += [edge_node(ids[k], ids[(k + 1) % 3]) for k in range(3) if sf[k] * sf[(k + 1) % 3] == -1]
            if len(nodes) == 2 and nodes[0] != nodes[1]:
                seg[f] = (nodes[0], nodes[1])
        for f in flat.tolist():
            ids, sf = F[f].tolist(), fs[f].tolist()
            for k in range(3):
                if sf[k] == 0 and sf[(k + 1) % 3] == 0:
                    arc(vertex_node(ids[k]), vertex_node(ids[(k + 1) % 3]), -1)

        inner = {}                                                             # face -> [(tau, node)]: end points inside its segment

        def attach(face, point, tag):
            if face in seg:
                n1, n2 = seg[face]
                p1, p2 = pos[n1], pos[n2]
                d = p2 - p1
                length = float(np.linalg.norm(d))
                tau = min(1.0, max(0.0, float((point - p1) @ d) / (length * length)))
                limit = max(ABS_TOL * self.scale, END_TOL * length)
                near1, near2 = tau * length <= limit, (1 - tau) * length <= limit
                if near1 and (not near2 or tau <= 0.5):
                    return n1
                if near2:
                    return n2
                node = ('p', tag)
                pos[node] = p1 + tau * d
                inner.setdefault(face, []).append((tau, node))
                return node
            ids = F[face].tolist()
            on = [ids[k] for k in range(3) if fs[face][k] == 0]
            if not on:
                raise CutError('the cut plane does not cross the face of one of the points')
            best = min(on, key=lambda i: (float(np.linalg.norm(V[i] - point)), i))
            return vertex_node(best)

        def end_node(e, tag):
            if e['kind'] == 'vertex':
                return vertex_node(e['vertex'])
            if e['kind'] == 'edge':
                return e['node']
            return attach(e['face'], e['point'], tag)

        start = end_node(ends[0], 0)
        end = end_node(ends[1], 1)
        if start == end:
            raise CutError('start and end are the same point (after snapping to the mesh)')
        for f, (n1, n2) in seg.items():
            chain = [n1] + [node for _tau, node in sorted(inner.get(f, []), key=lambda e: (e[0], e[1][1]))] + [n2]
            for p, q in zip(chain, chain[1:]):
                arc(p, q, f)

        # shortest path start -> end (ties: the arc added first)
        dist, prev, done = {start: 0.0}, {}, set()
        heap, counter = [(0.0, 0, start)], 1
        while heap:
            d, _c, node = heapq.heappop(heap)
            if node in done:
                continue
            done.add(node)
            if node == end:
                break
            for other, w, face in adj.get(node, ()):
                nd = d + w
                if other not in done and nd < dist.get(other, math.inf):
                    dist[other] = nd
                    prev[other] = (node, face)
                    heapq.heappush(heap, (nd, counter, other))
                    counter += 1
        if end not in done:
            raise CutError('the two points are not connected along the cut line (the surface is interrupted between them)')
        path = [end]
        constraint = {}
        while path[-1] != start:
            node, face = prev[path[-1]]
            if face >= 0:
                if face in constraint:
                    raise CutError('the cut line passes a face twice')
                constraint[face] = (node, path[-1])
            path.append(node)
        path.reverse()

        new_id, extra = {}, []
        for node in path:
            if node[0] != 'v':
                new_id[node] = len(V) + len(extra)
                extra.append(pos[node])
        if not constraint and not extra:
            raise CutError('the cut follows existing edges: nothing to cut')
        vid = lambda node: node[1] if node[0] == 'v' else new_id[node]          # noqa: E731

        V2 = np.concatenate([V, np.asarray(extra, np.float64).reshape(-1, 3)])
        newF, newParent, newOrigin, newBary = [], [], [], []
        F2 = F.copy()
        replaced = {}
        eye = np.eye(3)
        for f in crossed.tolist():
            ids = F[f].tolist()
            local = {}                                                          # node -> local barycentric coordinates in face f

            def local_of(node, ids=ids, local=local):
                if node in local:
                    return local[node]
                if node[0] == 'v':
                    lb = eye[ids.index(node[1])]
                elif node[0] == 'e':
                    t = edge_t[node]
                    lb = (1 - t) * eye[ids.index(node[1])] + t * eye[ids.index(node[2])]
                else:
                    n1, n2 = seg[f]
                    tau = next(t for t, n in inner[f] if n == node)
                    lb = (1 - tau) * local_of(n1) + tau * local_of(n2)
                local[node] = lb
                return lb

            polygon = []                                                        # [(vertex id, local bary)] counter-clockwise
            for k in range(3):
                polygon.append((ids[k], eye[k]))
                i, j = ids[k], ids[(k + 1) % 3]
                node = ('e', i, j) if i < j else ('e', j, i)
                if node in new_id:
                    polygon.append((new_id[node], local_of(node)))
            con = constraint.get(f)
            if con is None and len(polygon) == 3:
                continue
            corners = V[F[f]]
            tris = _triangulate(polygon, None if con is None else [(vid(n), local_of(n)) for n in con], corners)
            if not tris:
                raise CutError('a face could not be re-triangulated')
            pieces = []
            for t in tris:
                lb = np.stack([p[1] for p in t])
                q = lb @ corners
                if np.linalg.norm(np.cross(q[1] - q[0], q[2] - q[0])) / 2 <= 1e-9 * area[f]:
                    raise CutError('the cut would make a degenerate face: move a point a little')
                pieces.append(([p[0] for p in t], lb @ self.bary[f]))
            replaced[f] = pieces[0]
            for verts, bary in pieces[1:]:
                newF.append(verts)
                newBary.append(bary)
                newParent.append(int(self.parent[f]))
                newOrigin.append(f)
        if not replaced:
            raise CutError('the cut follows existing edges: nothing to cut')
        bary2 = self.bary.copy()
        for f, (verts, bary) in replaced.items():
            F2[f] = verts
            bary2[f] = bary
        self.V = V2
        self.F = np.concatenate([F2, np.asarray(newF, np.int64).reshape(-1, 3)])
        self.bary = np.concatenate([bary2, np.asarray(newBary, np.float64).reshape(-1, 3, 3)])
        self.parent = np.concatenate([self.parent, np.asarray(newParent, np.int64)])
        self.origin = np.concatenate([self.origin, np.asarray(newOrigin, np.int64)])
        self.ops += 1
        return {'faces_cut': len(replaced), 'new_faces': len(newF), 'new_vertices': len(extra)}


def _cross2(o, a, b):
    return (a[1] - o[1]) * (b[2] - o[2]) - (a[2] - o[2]) * (b[1] - o[1])       # local barycentric (b1, b2) as the 2-D frame


def _quality(points, corners):
    """The smallest angle (as its cosine, negated: larger = better) of the 3-D triangle of three (id, local bary) points."""
    q = np.stack([p[1] for p in points]) @ corners
    worst = -1.0
    for k in range(3):
        u, v = q[(k + 1) % 3] - q[k], q[(k + 2) % 3] - q[k]
        den = float(np.linalg.norm(u) * np.linalg.norm(v))
        worst = max(worst, float(u @ v) / den if den > 0 else 1.0)
    return -worst


def _ear_clip(polygon, corners):
    """Triangles of a convex polygon [(id, local bary)] that may have collinear vertices (points on the original edges)."""
    poly = list(polygon)
    out = []
    eps = 1e-12
    while len(poly) > 3:
        best = None
        for i in range(len(poly)):
            a, b, c = poly[i - 1], poly[i], poly[(i + 1) % len(poly)]
            if _cross2(a[1], b[1], c[1]) <= eps:
                continue
            blocked = False
            for other in poly:
                if other is a or other is b or other is c:
                    continue
                if (_cross2(a[1], b[1], other[1]) >= -eps and _cross2(b[1], c[1], other[1]) >= -eps
                        and _cross2(c[1], a[1], other[1]) >= -eps):
                    blocked = True
                    break
            if blocked:
                continue
            quality = _quality((a, b, c), corners)
            if best is None or quality > best[0] + 1e-12:
                best = (quality, i)
        if best is None:
            return None
        i = best[1]
        out.append((poly[i - 1], poly[i], poly[(i + 1) % len(poly)]))
        del poly[i]
    if _cross2(poly[0][1], poly[1][1], poly[2][1]) <= eps:
        return None
    out.append(tuple(poly))
    return out


def _triangulate(polygon, constraint, corners):
    """Triangles [(p, q, r)] of points (vertex id, local bary), counter-clockwise, of a face whose boundary is `polygon` and that must
    contain the edge `constraint` = [P, Q] (None: only the boundary points). None when it cannot be done."""
    if constraint is None:
        return _ear_clip(polygon, corners)
    index = {p[0]: k for k, p in enumerate(polygon)}
    (pid, plb), (qid, qlb) = constraint
    on_p, on_q = pid in index, qid in index
    if on_p and on_q:                                               # a chord: two polygons
        i, j = sorted((index[pid], index[qid]))
        out = []
        for part in (polygon[i:j + 1], polygon[j:] + polygon[:i + 1]):
            if len(part) < 3:
                continue
            tris = _ear_clip(part, corners)
            if tris is None:
                return None
            out += tris
        return out
    if on_p:                                                        # the fan goes around the point inside the face
        (pid, plb), (qid, qlb) = (qid, qlb), (pid, plb)
        on_q = True
    centre = (pid, plb)
    fan = [(centre, polygon[k], polygon[(k + 1) % len(polygon)]) for k in range(len(polygon))]
    if on_q:
        return fan
    # both ends inside the face: the second point splits the fan triangle it lies in (or the two that share the spoke it lies on)
    other = (qid, qlb)
    best, best_min = None, -math.inf
    for k, (c, a, b) in enumerate(fan):
        den = _cross2(c[1], a[1], b[1])
        if den <= 0:
            return None
        w = (_cross2(a[1], b[1], qlb) / den, _cross2(b[1], c[1], qlb) / den, _cross2(c[1], a[1], qlb) / den)    # weights of c, a, b
        if min(w) > best_min:
            best, best_min = (k, w), min(w)
    k, w = best
    c, a, b = fan[k]
    if best_min > 1e-9:
        return fan[:k] + [(c, a, other), (a, b, other), (b, c, other)] + fan[k + 1:]
    if w[2] <= 1e-9 and w[0] > 1e-9 and w[1] > 1e-9:                # on the spoke centre - a: shared with the fan triangle before
        k2 = (k - 1) % len(fan)
        c2, a2, _b2 = fan[k2]
        split = [(c, other, b), (other, a, b), (c2, a2, other), (a2, a, other)]
    elif w[1] <= 1e-9 and w[0] > 1e-9 and w[2] > 1e-9:              # on the spoke centre - b: shared with the fan triangle after
        k2 = (k + 1) % len(fan)
        c2, _a2, b2 = fan[k2]
        split = [(c, a, other), (other, a, b), (c2, other, b2), (other, b, b2)]
    else:
        return None
    return [t for i, t in enumerate(fan) if i not in (k, k2)] + split


def apply(tri, ops) -> CutMesh:
    """The effective mesh of `tri` ((n, 3, 3) positions) after `ops` (clean_ops form). CutError names the op that failed."""
    mesh = CutMesh(tri)
    for k, op in enumerate(ops or []):
        try:
            mesh.cut(op)
        except CutError as error:
            raise CutError(f'cut {k + 1}: {error}') from None
    return mesh
