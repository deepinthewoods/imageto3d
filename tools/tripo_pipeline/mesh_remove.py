"""Remove faces from a mesh and close the holes that leaves (3D Paint role `remove`, user request 2026-12-05).

THE one implementation (numpy only): the post-select shadow's labelled LOD (label_edits.removal), the high-poly preps of the shadow
(label_edits.remove_from_prep) and every test use it; the browser only hides the painted faces.

    res = remove(V, F, mask, labels=None)
        V (k, 3) WELDED vertices, F (n, 3) triangles, mask (n,) bool = the faces to delete, labels (n,) optional (any dtype: e.g. the role per
        face) = what "the same kind of face" means when a hole picks the face its fill copies.
    res.V (k2, 3), res.F (m, 3)   the kept faces IN THEIR ORIGINAL ORDER, then the fill faces; unused vertices dropped, new ones appended
    res.parent (m,)               the INPUT face every output face came from; a fill face: the kept face next to its hole whose label has the
                                  most edge length round the hole (within that label: the face with the longest edge there), so every per-face
                                  attribute (role, body part, colour evidence ...) can be carried with `attr[res.parent]`; one parent per hole
    res.filled (m,) bool          the fill faces
    res.vsrc (k2,)                the INPUT vertex of every output vertex (a new vertex: the nearest vertex of its hole), for per-vertex data
    res.info                      counts: removed, holes, fill_faces, fans, new_vertices, trims (loops left open at an old border), unfilled

Rule. After the deletion the open edges (an edge with exactly one kept face) are walked into loops, round each vertex through the kept faces,
and a walk that passes a vertex twice (a pinch) is split into simple loops. A loop made ONLY of edges that had two or more faces before the
deletion is a HOLE and is filled; a loop with an edge that was already open (the removed faces touched the garment's own hem) is a TRIM and
stays open. A removed region that leaves no open edge (a whole floating fragment) just goes.
Fill of a hole: its loop is projected on its best-fit plane and triangulated by ear clipping (no new vertex; small loops take the best shaped
ear each time). When the projection is not a simple polygon, the loop is strongly non-planar (FAN_DEVIATION), too long (MAX_EAR) or no ear is
found, the fill is a fan round one new vertex at the loop's length-weighted centre. The fill triangles run against the kept faces' edge
direction, so their winding agrees with the neighbours'. Deterministic: everything is ordered by index.
"""
from __future__ import annotations

import numpy as np

WELD_TOL = 1e-9          # x the bounding box diagonal (weld: the rule of mesh_cuts.py)
FAN_DEVIATION = 0.35     # a loop whose vertices leave its plane by more than this x its extent in the plane is filled with a fan
MAX_EAR = 1500           # loops longer than this are filled with a fan (ear clipping is quadratic)
BEST_EAR = 96            # loops up to this length take the best shaped ear each time; longer ones the first ear found
EPS = 1e-12


class Result:
    __slots__ = ('V', 'F', 'parent', 'filled', 'vsrc', 'info')

    def __init__(self, V, F, parent, filled, vsrc, info):
        self.V, self.F, self.parent, self.filled, self.vsrc, self.info = V, F, parent, filled, vsrc, info


def weld(tri, tol=WELD_TOL):
    """(V, F) of a triangle soup (n, 3, 3): corners closer than tol x the diagonal are one vertex (vertices in order of first use)."""
    tri = np.asarray(tri, np.float64).reshape(-1, 3, 3)
    P = tri.reshape(-1, 3)
    if not len(P):
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
    diag = float(np.linalg.norm(P.max(0) - P.min(0))) or 1.0
    q = np.round(P / (diag * tol)).astype(np.int64)
    _, first, inv = np.unique(q, axis=0, return_index=True, return_inverse=True)
    inv = np.asarray(inv).ravel()
    order = np.argsort(first, kind='stable')                  # vertices numbered in order of first use
    rank = np.empty(len(order), np.int64)
    rank[order] = np.arange(len(order))
    return P[first[order]], rank[inv].reshape(-1, 3)


def _edge_keys(F, nv):
    a = F[:, [0, 1, 2]].ravel()
    b = F[:, [1, 2, 0]].ravel()
    return np.minimum(a, b) * np.int64(nv) + np.maximum(a, b), a, b


def _cross2(o, a, b):
    return (a[..., 0] - o[..., 0]) * (b[..., 1] - o[..., 1]) - (a[..., 1] - o[..., 1]) * (b[..., 0] - o[..., 0])


def _simple(p):
    """The closed 2-D polygon p (n, 2) has no two points on one place and no two edges that meet (except neighbours at their shared vertex)."""
    n = len(p)
    scale = float(np.ptp(p, axis=0).max()) or 1.0
    if len(np.unique(np.round(p / (scale * 1e-9)), axis=0)) != n:
        return False
    if n <= 3:
        return True
    a, b = p, np.roll(p, -1, axis=0)
    i, j = np.triu_indices(n, 2)
    ok = ~((i == 0) & (j == n - 1))                             # neighbours share a vertex
    i, j = i[ok], j[ok]
    d1 = _cross2(a[i], b[i], a[j])
    d2 = _cross2(a[i], b[i], b[j])
    d3 = _cross2(a[j], b[j], a[i])
    d4 = _cross2(a[j], b[j], b[i])
    eps = scale * scale * 1e-12
    proper = (((d1 > eps) & (d2 < -eps)) | ((d1 < -eps) & (d2 > eps))) & (((d3 > eps) & (d4 < -eps)) | ((d3 < -eps) & (d4 > eps)))
    if proper.any():
        return False
    # a vertex of one edge lying inside the other edge (touching)
    for d, s0, s1, pt in ((d1, a[i], b[i], a[j]), (d2, a[i], b[i], b[j]), (d3, a[j], b[j], a[i]), (d4, a[j], b[j], b[i])):
        on = np.abs(d) <= eps
        if on.any():
            t = ((pt[on] - s0[on]) * (s1[on] - s0[on])).sum(1)
            ln = ((s1[on] - s0[on]) ** 2).sum(1)
            if ((t > ln * 1e-9) & (t < ln * (1 - 1e-9))).any():
                return False
    return True


def _ear_clip(p, pts3):
    """Triangles (index triples into the polygon) of the simple counter-clockwise 2-D polygon p, or None when no ear is found."""
    n = len(p)
    scale = float(np.ptp(p, axis=0).max()) or 1.0
    eps = scale * scale * 1e-12
    idx = list(range(n))
    out = []
    best_mode = n <= BEST_EAR
    start = 0
    while len(idx) > 3:
        arr = np.array(idx)
        m = len(arr)
        prev, nxt = np.roll(arr, 1), np.roll(arr, -1)
        cr = _cross2(p[prev], p[arr], p[nxt])
        convex = cr > eps
        reflex = arr[~convex]
        found, score = -1, -1.0
        order = np.flatnonzero(convex)
        if not best_mode and len(order):
            order = np.concatenate([order[order >= start], order[order < start]])
        for k in order.tolist():
            a, b, c = prev[k], arr[k], nxt[k]
            others = reflex[(reflex != a) & (reflex != b) & (reflex != c)]
            if len(others):
                q = p[others]
                inside = (_cross2(p[a], p[b], q) >= -eps) & (_cross2(p[b], p[c], q) >= -eps) & (_cross2(p[c], p[a], q) >= -eps)
                if inside.any():
                    continue
            if not best_mode:
                found = k
                break
            A, B, C = pts3[a], pts3[b], pts3[c]
            longest = max(float(((B - A) ** 2).sum()), float(((C - B) ** 2).sum()), float(((A - C) ** 2).sum()))
            s = float(np.linalg.norm(np.cross(B - A, C - A))) / max(longest, 1e-300)
            if s > score + 1e-12:
                found, score = k, s
        if found < 0:
            return None
        out.append((int(prev[found]), int(arr[found]), int(nxt[found])))
        idx.pop(found)
        start = found % max(len(idx), 1) if m > 1 else 0
    out.append((idx[0], idx[1], idx[2]))
    return out


def fill_loop(pts):
    """Triangulation of one closed loop of 3-D points (n >= 3, in the order the fill faces must wind): (triangles as index triples into the
    loop, where index n = the new centre vertex, centre (3,) or None). Ear clipping in the best-fit plane, else a fan round the centre."""
    pts = np.asarray(pts, np.float64)
    n = len(pts)
    if n == 3:
        return [(0, 1, 2)], None
    nxt = np.roll(pts, -1, axis=0)
    ln = np.linalg.norm(nxt - pts, axis=1)
    c = pts.mean(0)
    newell = np.cross(pts - c, nxt - c).sum(0)
    tris = None
    if n <= MAX_EAR and float(np.linalg.norm(newell)) > EPS:
        _, _, vh = np.linalg.svd(pts - c, full_matrices=False)
        normal = vh[2]
        if float(normal @ newell) < 0:
            normal = -normal
        u = vh[0]
        w = np.cross(normal, u)
        d = pts - c
        p2 = np.stack([d @ u, d @ w], 1)
        extent = float(np.ptp(p2, axis=0).max())
        area2 = float(_cross2(np.zeros(2), p2, np.roll(p2, -1, axis=0)).sum())
        if extent > 0 and area2 > 0 and float(np.abs(d @ normal).max()) <= FAN_DEVIATION * extent and _simple(p2):
            tris = _ear_clip(p2, pts)
    if tris is not None:
        return tris, None
    total = float(ln.sum())
    centre = ((pts + nxt) / 2 * ln[:, None]).sum(0) / total if total > 0 else c
    return [(i, (i + 1) % n, n) for i in range(n)], centre


def _loops(F, keep, nv):
    """Open-edge loops of the kept faces: [(half-edge ids in walking order, closed bool)]; a half-edge id = face * 3 + corner, from that
    corner to the next. Walks round each vertex through the kept faces (a pinched vertex keeps its two fans apart)."""
    key, a, b = _edge_keys(F, nv)
    kept_he = np.repeat(keep, 3) & (a != b)
    uniq, inv = np.unique(key, return_inverse=True)
    inv = np.asarray(inv).ravel()
    ok = a != b
    before = np.bincount(inv[ok], minlength=len(uniq))
    after = np.bincount(inv[kept_he], minlength=len(uniq))
    bnd = np.flatnonzero(kept_he & (after[inv] == 1))
    was_interior = before[inv] >= 2
    if not len(bnd):
        return [], was_interior, a, b
    start_of = {}
    for he in bnd.tolist():
        start_of.setdefault(int(a[he]), []).append(he)
    # directed edges of the kept faces round the boundary vertices (for the walk round a vertex)
    bv = np.zeros(nv, bool)
    bv[a[bnd]] = True
    near = np.flatnonzero(keep & bv[F].any(1))
    dmap, bad = {}, set()
    for t in near.tolist():
        for k in range(3):
            e = (int(F[t, k]), int(F[t, (k + 1) % 3]))
            if e[0] == e[1]:
                continue
            if e in dmap:
                bad.add(e)
            dmap[e] = t * 3 + k
    is_bnd = np.zeros(len(a), bool)
    is_bnd[bnd] = True
    used = np.zeros(len(a), bool)

    def following(he, he0):
        """The open edge after `he` round the hole (he0 = where this walk began: reaching it again closes the loop), or None."""
        v = int(b[he])
        cur = he
        for _ in range(4096):
            t, k = divmod(cur, 3)
            out = t * 3 + (k + 1) % 3                          # the edge of this face that leaves v
            if int(a[out]) != v:
                break
            if is_bnd[out]:
                if out == he0 or not used[out]:
                    return out
                break
            e = (int(b[out]), v)                               # the neighbour's half-edge that arrives at v over the same edge
            if e in bad or e not in dmap:
                break
            cur = dmap[e]
        for cand in start_of.get(v, ()):                       # inconsistent winding / non-manifold: any unused open edge from here
            if not used[cand]:
                return cand
        return he0 if int(a[he0]) == v else None

    loops = []
    for he0 in bnd.tolist():
        if used[he0]:
            continue
        used[he0] = True
        seq = [he0]
        he = following(he0, he0)
        while he is not None and he != he0:
            used[he] = True
            seq.append(he)
            he = following(he, he0)
        loops.append((seq, he == he0))
    return loops, was_interior, a, b


def _split_simple(seq, a):
    """A closed walk of half-edges split at every vertex it passes twice: a list of simple loops (each a list of half-edge ids)."""
    out, path, pos = [], [], {}
    for he in seq:
        v = int(a[he])
        if v in pos:
            i = pos[v]
            sub = path[i:]
            out.append(sub)
            for h in sub:
                pos.pop(int(a[h]), None)
            path = path[:i]
        pos[v] = len(path)
        path.append(he)
    if path:
        out.append(path)
    return out


def remove(V, F, mask, labels=None):
    """Delete the faces `mask` of the welded mesh (V, F) and fill the holes (module doc). Returns a Result."""
    V = np.asarray(V, np.float64).reshape(-1, 3)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    mask = np.asarray(mask, bool).ravel()
    if len(mask) != len(F):
        raise ValueError(f'mask has {len(mask)} entries, the mesh {len(F)} faces')
    nv = len(V)
    keep = ~mask
    info = {'removed': int(mask.sum()), 'holes': 0, 'fill_faces': 0, 'fans': 0, 'new_vertices': 0, 'trims': 0, 'unfilled': 0}
    kept_idx = np.flatnonzero(keep)
    new_faces, new_parent, new_verts, new_vsrc = [], [], [], []
    if mask.any() and keep.any():
        if labels is None:
            code = np.arange(len(F), dtype=np.int64)
        else:
            _, code = np.unique(np.asarray(labels).ravel(), return_inverse=True)
            code = np.asarray(code, np.int64).ravel()
            if len(code) != len(F):
                raise ValueError(f'labels has {len(code)} entries, the mesh {len(F)} faces')
        loops, was_interior, a, b = _loops(F, keep, nv)
        for seq, closed in loops:
            if not closed:
                info['unfilled'] += 1
                continue
            for loop in _split_simple(seq, a):
                hes = np.array(loop, np.int64)
                if not was_interior[hes].all():
                    info['trims'] += int(was_interior[hes].any())       # (a loop of old open edges only is the mesh's own border)
                    continue
                if len(hes) < 3:
                    info['unfilled'] += 1
                    continue
                ring = a[hes][::-1]                              # the fill runs against the kept faces' edges
                tris, centre = fill_loop(V[ring])
                # the face the fill copies: the label with the most edge length round the hole, its face with the longest edge there
                faces = hes // 3
                ln = np.linalg.norm(V[b[hes]] - V[a[hes]], axis=1)
                lab = code[faces]
                labs = np.unique(lab)
                total = np.array([ln[lab == x].sum() for x in labs])
                top = labs[int(np.argmax(total))]                # (argmax: the first = lowest label code of a tie)
                sel = np.flatnonzero(lab == top)
                order = np.lexsort((faces[sel], -ln[sel]))
                parent = int(faces[sel][order[0]])
                ids = ring.tolist()
                if centre is not None:
                    ids.append(nv + len(new_verts))
                    new_verts.append(centre)
                    new_vsrc.append(int(ring[int(np.argmin(((V[ring] - centre) ** 2).sum(1)))]))
                    info['fans'] += 1
                for t in tris:
                    new_faces.append((ids[t[0]], ids[t[1]], ids[t[2]]))
                    new_parent.append(parent)
                info['holes'] += 1
    Vall = np.concatenate([V, np.array(new_verts, np.float64).reshape(-1, 3)])
    vsrc_all = np.concatenate([np.arange(nv, dtype=np.int64), np.array(new_vsrc, np.int64)])
    Fall = np.concatenate([F[kept_idx], np.array(new_faces, np.int64).reshape(-1, 3)])
    parent = np.concatenate([kept_idx, np.array(new_parent, np.int64)])
    filled = np.zeros(len(Fall), bool)
    filled[len(kept_idx):] = True
    used = np.zeros(len(Vall), bool)
    used[Fall.ravel()] = True
    remap = np.cumsum(used) - 1
    info['fill_faces'] = int(len(new_faces))
    info['new_vertices'] = int(len(new_verts))
    return Result(Vall[used], remap[Fall].reshape(-1, 3), parent, filled, vsrc_all[used], info)


def remove_soup(tri, mask, labels=None, tol=WELD_TOL):
    """The same for a triangle soup (n, 3, 3) (welded by position first): (tri (m, 3, 3), parent, filled, info)."""
    V, F = weld(tri, tol)
    res = remove(V, F, mask, labels)
    return res.V[res.F], res.parent, res.filled, res.info


def open_edges(F):
    """Number of edges of the welded triangles F with exactly one face."""
    F = np.asarray(F, np.int64).reshape(-1, 3)
    if not len(F):
        return 0
    key, a, b = _edge_keys(F, int(F.max()) + 1)
    _, cnt = np.unique(key[a != b], return_counts=True)
    return int((cnt == 1).sum())
