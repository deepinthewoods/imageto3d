#!/usr/bin/env python3
"""Stage-2 mesh cleanup: constrained short-edge collapse + same-role quality edge flips (2026-12-06).

Works on ANY labelled low-poly mesh — both new reductions (smooth attr_qem or sections) and already-approved
LOD meshes (in a shadow/trial copy; immutable GLBs in models/ are never overwritten).

Design invariants:
  1. Strictly manifold-preserving (link condition checked before every collapse and every flip; never creates
     non-manifold edges, duplicate faces, or zero-area triangles).
  2. Strictly role-boundary-preserving:
       - Interior vertices (1 role, not on an open boundary) may collapse to another interior vertex or onto
         a border vertex (keeping the border vertex fixed).
       - Role-border vertices (2 roles) may only collapse along the SAME 2-role border edge (or into a
         junction where >=3 roles meet), bounded by perpendicular polyline error <= max_err.
       - Open-boundary vertices may only collapse along an open boundary edge.
       - Junction vertices (>=3 roles) never move.
       - Edge flips only run across interior manifold edges shared by two faces of the SAME role with a flat
         dihedral angle (< flip_max_dihedral_deg), and only when min triangle quality strictly improves.
  3. Strictly normal-preserving & error-bounded: every affected triangle must keep positive area and outward
     normal agreement (cos >= 0.35), and every vertex move stays within `max_err` of all incident face planes.
  4. Parent face tracking: returns `parent` (m,) mapping each output face to an original input face index,
     so per-face attributes (role, body_part, label_source, etc.) carry through cleanly via `attr[parent]`.

Usage:
    from mesh_cleanup import cleanup_mesh, mesh_quality_metrics
    res = cleanup_mesh(V, F, role=role, height=2.0)
"""
from __future__ import annotations

import heapq
import math
from pathlib import Path
import sys
import time
import numpy as np

SQRT3_4 = 4.0 * math.sqrt(3.0)

DEFAULTS = {
    'min_edge_frac': 0.0045,        # edges shorter than 0.45% of height (~9 mm) are collapse targets
    'sliver_q': 0.22,               # equilateral quality below this counts as a sliver
    'sliver_max_edge_frac': 0.015,  # shortest edge of a sliver up to 1.5% of height may collapse
    'max_err_frac': 0.0035,         # max vertex-to-plane / border deviation (0.35% of height)
    'flip_max_dihedral_deg': 20.0,  # only flip interior same-role edges flatter than this
    'flip_min_gain': 0.06,          # minimum improvement in min(q0, q1) to accept an edge flip
    'min_normal_cos': 0.35,         # reject any move that bends a triangle normal past ~70 deg
    'collapse_rounds': 2,
    'flip_rounds': 2,
}


class CleanupResult:
    __slots__ = ('V', 'F', 'role', 'parent', 'info')

    def __init__(self, V, F, role, parent, info):
        self.V = V
        self.F = F
        self.role = role
        self.parent = parent
        self.info = info


def _tri_quality_one(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Return (quality in [0,1], area, unit_normal or zero vec) for one triangle."""
    ab = b - a
    ac = c - a
    bc = c - b
    cr = np.cross(ab, ac)
    nlen = float(np.linalg.norm(cr))
    area = 0.5 * nlen
    if nlen <= 1e-14:
        return 0.0, 0.0, np.zeros(3, np.float64)
    l2 = float(ab @ ab + ac @ ac + bc @ bc)
    q = (SQRT3_4 * area) / max(l2, 1e-20)
    return q, area, cr / nlen


def mesh_quality_metrics(V: np.ndarray, F: np.ndarray, role: np.ndarray | None = None, height: float = 2.0) -> dict:
    """Authoritative triangle quality & topology metrics for a welded mesh (height-2 normalized coordinates)."""
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    n = len(F)
    if n == 0:
        return {
            'triangles': 0, 'wearable_triangles': 0, 'vertices': len(V),
            'tiny_area': 0, 'short_edges': 0, 'slivers': 0,
            'open_edges': 0, 'non_manifold_edges': 0, 'degenerate_faces': 0,
            'min_angle_p05_deg': 0.0, 'median_area': 0.0,
        }
    t = V[F]
    e0 = np.linalg.norm(t[:, 1] - t[:, 0], axis=1)
    e1 = np.linalg.norm(t[:, 2] - t[:, 1], axis=1)
    e2 = np.linalg.norm(t[:, 0] - t[:, 2], axis=1)
    area = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    emin = np.minimum(np.minimum(e0, e1), e2)
    q = (SQRT3_4 * area) / np.maximum(e0 * e0 + e1 * e1 + e2 * e2, 1e-20)

    # Minimum interior angle per triangle (degrees)
    def _angle(u, v):
        un = np.linalg.norm(u, axis=1)
        vn = np.linalg.norm(v, axis=1)
        c = (u * v).sum(1) / np.maximum(un * vn, 1e-20)
        return np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))

    a0 = _angle(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    a1 = _angle(t[:, 2] - t[:, 1], t[:, 0] - t[:, 1])
    a2 = _angle(t[:, 0] - t[:, 2], t[:, 1] - t[:, 2])
    min_ang = np.minimum(np.minimum(a0, a1), a2)

    # Edge topology
    ea = np.concatenate([F[:, 0], F[:, 1], F[:, 2]])
    eb = np.concatenate([F[:, 1], F[:, 2], F[:, 0]])
    nv = int(F.max()) + 1
    key = np.minimum(ea, eb) * np.int64(nv) + np.maximum(ea, eb)
    _, counts = np.unique(key, return_counts=True)

    # Thresholds scaled to height (height = 2 -> short_edge = 0.01 = 0.5% height; tiny_area = 5e-5 = (0.5% h)^2 * 0.5)
    short_thr = 0.005 * height
    tiny_area_thr = 0.5 * (short_thr ** 2)
    wear = int((np.asarray(role) > 0).sum()) if role is not None else n
    return {
        'triangles': int(n),
        'wearable_triangles': int(wear),
        'vertices': int(len(np.unique(F))),
        'tiny_area': int((area < tiny_area_thr).sum()),
        'short_edges': int((emin < short_thr).sum()),
        'slivers': int((q < 0.25).sum()),
        'open_edges': int((counts == 1).sum()),
        'non_manifold_edges': int((counts > 2).sum()),
        'degenerate_faces': int((area <= 1e-14).sum()),
        'min_angle_p05_deg': round(float(np.percentile(min_ang, 5)), 1),
        'median_area': float(np.median(area)),
    }


def _build_state(V: np.ndarray, F: np.ndarray, role: np.ndarray):
    """Mutable adjacency structures for fast low-poly (~1k-15k face) topological ops."""
    nv = len(V)
    nf = len(F)
    verts = V.astype(np.float64, copy=True)
    faces = [list(map(int, row)) for row in F]
    alive = [True] * nf
    frole = [int(r) for r in role]
    parent = list(range(nf))
    vfaces: list[set[int]] = [set() for _ in range(nv)]
    efaces: dict[tuple[int, int], set[int]] = {}
    for fi, (a, b, c) in enumerate(faces):
        vfaces[a].add(fi)
        vfaces[b].add(fi)
        vfaces[c].add(fi)
        for u, w in ((a, b), (b, c), (c, a)):
            e = (u, w) if u < w else (w, u)
            efaces.setdefault(e, set()).add(fi)
    return verts, faces, alive, frole, parent, vfaces, efaces


def _edge_key(u: int, v: int) -> tuple[int, int]:
    return (u, v) if u < v else (v, u)


def _vert_neighbors(u: int, faces, vfaces) -> set[int]:
    nbrs = set()
    for fi in vfaces[u]:
        a, b, c = faces[fi]
        if a != u:
            nbrs.add(a)
        if b != u:
            nbrs.add(b)
        if c != u:
            nbrs.add(c)
    return nbrs


def _vert_roles(u: int, frole, vfaces) -> set[int]:
    return {frole[fi] for fi in vfaces[u]}


def _vert_is_open(u: int, faces, vfaces, efaces) -> bool:
    for fi in vfaces[u]:
        a, b, c = faces[fi]
        for x, y in ((a, b), (b, c), (c, a)):
            if x == u or y == u:
                if len(efaces.get(_edge_key(x, y), ())) == 1:
                    return True
    return False


def _vert_is_nonmanifold(u: int, faces, vfaces, efaces) -> bool:
    for fi in vfaces[u]:
        a, b, c = faces[fi]
        for x, y in ((a, b), (b, c), (c, a)):
            if x == u or y == u:
                if len(efaces.get(_edge_key(x, y), ())) > 2:
                    return True
    return False


def _same_role_flips(verts, faces, alive, frole, vfaces, efaces, max_dihedral_deg: float, min_gain: float, max_err: float) -> int:
    """Flip interior manifold same-role edges on flat regions whenever min triangle quality improves."""
    cos_dih = math.cos(math.radians(max_dihedral_deg))
    flipped = 0
    # Snapshot edges; deterministic order
    edges = sorted(efaces.keys())
    for u, v in edges:
        fs = efaces.get((u, v))
        if not fs or len(fs) != 2:
            continue
        f0, f1 = tuple(fs)
        if not (alive[f0] and alive[f1]):
            continue
        if frole[f0] != frole[f1]:
            continue
        t0, t1 = faces[f0], faces[f1]
        # Find opposite vertices o0, o1 and check consistent winding
        # In f0, (u, v) appears in cyclic order as (u, v, o0) or (v, u, o0)
        def _opp_and_dir(tri):
            for i in range(3):
                a, b, c = tri[i], tri[(i + 1) % 3], tri[(i + 2) % 3]
                if a == u and b == v:
                    return c, True
                if a == v and b == u:
                    return c, False
            return -1, False

        o0, d0 = _opp_and_dir(t0)
        o1, d1 = _opp_and_dir(t1)
        if o0 < 0 or o1 < 0 or o0 == o1 or d0 == d1:
            continue
        # Ensure diagonal (o0, o1) does not already exist (preserves manifoldness)
        diag = _edge_key(o0, o1)
        if diag in efaces and len(efaces[diag]) > 0:
            continue

        # Current geometry
        if not d0:
            # Make f0 have (u, v, o0) and f1 have (v, u, o1)
            f0, f1 = f1, f0
            o0, o1 = o1, o0
        q0, a0, n0 = _tri_quality_one(verts[u], verts[v], verts[o0])
        q1, a1, n1 = _tri_quality_one(verts[v], verts[u], verts[o1])
        if a0 <= 1e-14 or a1 <= 1e-14:
            continue
        if float(n0 @ n1) < cos_dih:
            continue

        # Candidate flipped triangles: (u, o1, o0) and (v, o0, o1)
        nq0, na0, nn0 = _tri_quality_one(verts[u], verts[o1], verts[o0])
        nq1, na1, nn1 = _tri_quality_one(verts[v], verts[o0], verts[o1])
        if na0 <= 1e-14 or na1 <= 1e-14:
            continue
        if min(nq0, nq1) < min(q0, q1) + min_gain:
            continue
        avg_n = n0 + n1
        an_len = float(np.linalg.norm(avg_n))
        if an_len <= 1e-12:
            continue
        avg_n /= an_len
        if float(nn0 @ avg_n) < 0.65 or float(nn1 @ avg_n) < 0.65:
            continue
        # Geometric deviation of the flipped edge midpoint from original shared edge
        # Distance from o0/o1 diagonal to original (u, v) plane
        err0 = abs(float((verts[o1] - verts[u]) @ n0))
        err1 = abs(float((verts[o0] - verts[v]) @ n1))
        if max(err0, err1) > max_err * 1.5:
            continue

        # Apply flip
        old_e = _edge_key(u, v)
        efaces[old_e].discard(f0)
        efaces[old_e].discard(f1)
        if not efaces[old_e]:
            del efaces[old_e]
        for fi, tri in ((f0, faces[f0]), (f1, faces[f1])):
            for x in tri:
                vfaces[x].discard(fi)
            for x, y in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                ek = _edge_key(x, y)
                if ek in efaces:
                    efaces[ek].discard(fi)
                    if not efaces[ek]:
                        del efaces[ek]

        faces[f0] = [u, o1, o0]
        faces[f1] = [v, o0, o1]
        for fi, tri in ((f0, faces[f0]), (f1, faces[f1])):
            for x in tri:
                vfaces[x].add(fi)
            for x, y in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
                efaces.setdefault(_edge_key(x, y), set()).add(fi)
        flipped += 1
    return flipped


def _try_collapse(u: int, v: int, verts, faces, alive, frole, vfaces, efaces, max_err: float, min_normal_cos: float) -> bool:
    """Attempt manifold-, role-, and error-safe collapse of edge (u, v). Returns True if collapsed."""
    ek = _edge_key(u, v)
    shared = efaces.get(ek)
    if not shared or len(shared) not in (1, 2):
        return False
    shared_list = list(shared)
    if any(not alive[fi] for fi in shared_list):
        return False

    # Never touch vertices incident to existing non-manifold edges
    if _vert_is_nonmanifold(u, faces, vfaces, efaces) or _vert_is_nonmanifold(v, faces, vfaces, efaces):
        return False

    # Link condition: common neighbours of u and v must equal the opposite vertices of the shared face(s)
    nu = _vert_neighbors(u, faces, vfaces)
    nv = _vert_neighbors(v, faces, vfaces)
    common = nu & nv
    if len(common) != len(shared_list):
        return False
    opp_set = set()
    for fi in shared_list:
        for x in faces[fi]:
            if x != u and x != v:
                opp_set.add(x)
    if common != opp_set:
        return False

    # Role & boundary constraints
    ru = _vert_roles(u, frole, vfaces)
    rv = _vert_roles(v, frole, vfaces)
    ou = _vert_is_open(u, faces, vfaces, efaces)
    ov = _vert_is_open(v, faces, vfaces, efaces)
    edge_is_open = len(shared_list) == 1
    edge_roles = {frole[fi] for fi in shared_list}
    edge_is_role_border = len(edge_roles) == 2

    # Which target positions are permissible?
    # Convention: we collapse `src` into `dst` (deleting `src`, placing `dst` at `p_new`).
    # We test candidate (dst, p_new) pairs and pick the one with lowest geometric plane error.
    candidates: list[tuple[int, int, np.ndarray]] = []

    def _can_move_to(src: int, dst: int, r_src: set[int], r_dst: set[int], o_src: bool, o_dst: bool) -> bool:
        if len(r_src) >= 3:
            return False                        # junction vertex (>=3 roles): fixed
        if o_src:
            if not (o_dst and edge_is_open):
                return False                    # open boundary may only collapse along open boundary
        if len(r_src) == 2:
            if not (r_src <= r_dst and edge_is_role_border and r_src == edge_roles):
                return False                    # role border may only collapse along the SAME role border
        return True

    can_u_to_v = _can_move_to(u, v, ru, rv, ou, ov)
    can_v_to_u = _can_move_to(v, u, rv, ru, ov, ou)
    if not (can_u_to_v or can_v_to_u):
        return False

    if can_u_to_v:
        candidates.append((u, v, verts[v].copy()))
    if can_v_to_u:
        candidates.append((v, u, verts[u].copy()))
    # Midpoint only if BOTH endpoints have identical topological status (both interior, or both same 2-role border, or both open)
    if can_u_to_v and can_v_to_u and ru == rv and ou == ov:
        candidates.append((u, v, 0.5 * (verts[u] + verts[v])))

    # Evaluate candidates against ALL faces incident to u or v (excluding the 1 or 2 collapsed faces)
    affected = (vfaces[u] | vfaces[v]) - set(shared_list)
    if not affected:
        return False

    # Reject if collapsing (u, v) would turn two distinct affected faces into the same vertex triple
    # (e.g. collapsing an edge of a closed 4-triangle tetrahedron component: (u,a,b) and (v,a,b) -> duplicate (v,a,b)).
    seen_tri: set[tuple[int, int, int]] = set()
    for fi in affected:
        t = faces[fi]
        nt = tuple(sorted((v if x == u else x) for x in t))
        if nt[0] == nt[1] or nt[1] == nt[2] or nt in seen_tri:
            return False
        seen_tri.add(nt)

    # Precompute original face planes & normals for affected + shared faces
    orig_planes: list[tuple[np.ndarray, np.ndarray]] = []
    affected_orig: dict[int, tuple[np.ndarray, float]] = {}
    for fi in (vfaces[u] | vfaces[v]):
        a, b, c = faces[fi]
        _, ar, nrm = _tri_quality_one(verts[a], verts[b], verts[c])
        if ar > 1e-14:
            orig_planes.append((verts[a], nrm))
        if fi in affected:
            affected_orig[fi] = (nrm, ar)

    # Also protect border polyline linearity if this is a role-border or open-boundary collapse
    border_dirs: list[tuple[np.ndarray, np.ndarray]] = []
    if len(ru) == 2 or len(rv) == 2 or ou or ov:
        for w in (u, v):
            for nb in _vert_neighbors(w, faces, vfaces):
                if nb == u or nb == v:
                    continue
                fs_nb = efaces.get(_edge_key(w, nb))
                if not fs_nb:
                    continue
                is_bdr = (len(fs_nb) == 1) or (len({frole[x] for x in fs_nb}) >= 2)
                if is_bdr:
                    d = verts[nb] - verts[w]
                    dl = float(np.linalg.norm(d))
                    if dl > 1e-12:
                        border_dirs.append((verts[w], d / dl))

    best = None
    best_cost = float('inf')
    for src, dst, p_new in candidates:
        # 1. Plane error against all incident original planes
        max_pe = 0.0
        for p0, nrm in orig_planes:
            pe = abs(float((p_new - p0) @ nrm))
            if pe > max_pe:
                max_pe = pe
        if max_pe > max_err:
            continue
        # 2. Border-line deviation check (prevents rounding sharp border corners)
        b_err = 0.0
        for p0, udir in border_dirs:
            diff = p_new - p0
            perp = float(np.linalg.norm(diff - float(diff @ udir) * udir))
            if perp > b_err:
                b_err = perp
        if b_err > max_err * 1.25:
            continue
        # 3. Check every surviving face for inversion / degeneracy / severe quality collapse
        ok = True
        worst_q = 1.0
        for fi in affected:
            a, b, c = faces[fi]
            pa = p_new if (a == src or a == dst) else verts[a]
            pb = p_new if (b == src or b == dst) else verts[b]
            pc = p_new if (c == src or c == dst) else verts[c]
            q_new, ar_new, n_new = _tri_quality_one(pa, pb, pc)
            if ar_new <= 1e-14:
                ok = False
                break
            n_old, ar_old = affected_orig[fi]
            if ar_old > 1e-14 and float(n_new @ n_old) < min_normal_cos:
                ok = False
                break
            if q_new < worst_q:
                worst_q = q_new
        if not ok:
            continue
        # Prefer smallest geometric error, breaking ties by better triangle quality
        cost = max_pe + 0.5 * b_err - 0.0005 * worst_q
        if cost < best_cost:
            best_cost = cost
            best = (src, dst, p_new)

    if best is None:
        return False

    src, dst, p_new = best
    # Execute collapse: delete shared faces, rewrite src -> dst in all surviving faces of src
    for fi in shared_list:
        alive[fi] = False
        a, b, c = faces[fi]
        for x in (a, b, c):
            vfaces[x].discard(fi)
        for x, y in ((a, b), (b, c), (c, a)):
            e = _edge_key(x, y)
            if e in efaces:
                efaces[e].discard(fi)
                if not efaces[e]:
                    del efaces[e]

    verts[dst] = p_new
    for fi in list(vfaces[src]):
        if not alive[fi]:
            continue
        old_tri = faces[fi]
        for x, y in ((old_tri[0], old_tri[1]), (old_tri[1], old_tri[2]), (old_tri[2], old_tri[0])):
            e = _edge_key(x, y)
            if e in efaces:
                efaces[e].discard(fi)
                if not efaces[e]:
                    del efaces[e]
        new_tri = [dst if x == src else x for x in old_tri]
        faces[fi] = new_tri
        vfaces[src].discard(fi)
        vfaces[dst].add(fi)
        for x, y in ((new_tri[0], new_tri[1]), (new_tri[1], new_tri[2]), (new_tri[2], new_tri[0])):
            efaces.setdefault(_edge_key(x, y), set()).add(fi)
    vfaces[src].clear()
    return True


def _collapse_pass(verts, faces, alive, frole, vfaces, efaces, min_edge: float, sliver_q: float, sliver_max_edge: float, max_err: float, min_normal_cos: float) -> int:
    """Greedy shortest-edge-first collapse pass over short edges and sliver shortest edges."""
    cand_edges: dict[tuple[int, int], float] = {}
    for (u, v), fs in efaces.items():
        if len(fs) not in (1, 2):
            continue
        L = float(np.linalg.norm(verts[u] - verts[v]))
        if L < min_edge:
            cand_edges[(u, v)] = L
    # Also add the shortest edge of every sliver triangle (up to sliver_max_edge)
    for fi, is_alive in enumerate(alive):
        if not is_alive:
            continue
        a, b, c = faces[fi]
        q, _, _ = _tri_quality_one(verts[a], verts[b], verts[c])
        if q < sliver_q:
            lens = [
                (float(np.linalg.norm(verts[a] - verts[b])), _edge_key(a, b)),
                (float(np.linalg.norm(verts[b] - verts[c])), _edge_key(b, c)),
                (float(np.linalg.norm(verts[c] - verts[a])), _edge_key(c, a)),
            ]
            shortest_l, shortest_e = min(lens, key=lambda x: x[0])
            if shortest_l < sliver_max_edge:
                cand_edges.setdefault(shortest_e, shortest_l)

    heap = [(L, u, v) for (u, v), L in cand_edges.items()]
    heapq.heapify(heap)
    collapsed = 0
    while heap:
        L, u, v = heapq.heappop(heap)
        ek = _edge_key(u, v)
        if ek not in efaces:
            continue
        cur_l = float(np.linalg.norm(verts[u] - verts[v]))
        if cur_l > L * 1.15 + 1e-9:
            continue
        if _try_collapse(u, v, verts, faces, alive, frole, vfaces, efaces, max_err, min_normal_cos):
            collapsed += 1
            # Re-check newly shortened incident edges around the surviving vertex
            for w in (u, v):
                if not vfaces[w]:
                    continue
                for nb in _vert_neighbors(w, faces, vfaces):
                    ne = _edge_key(w, nb)
                    nl = float(np.linalg.norm(verts[w] - verts[nb]))
                    if nl < min_edge:
                        heapq.heappush(heap, (nl, ne[0], ne[1]))
    return collapsed


def cleanup_mesh(V: np.ndarray, F: np.ndarray, role: np.ndarray | None = None, height: float = 2.0, **kwargs) -> CleanupResult:
    """Run Stage-2 constrained cleanup on welded (V, F) in normalized coordinates (height = 2).

    Returns CleanupResult(V, F, role, parent, info). `role` is preserved per surviving face; `parent` gives
    each output face's index in the input `F`.
    """
    t0 = time.monotonic()
    p = dict(DEFAULTS, **kwargs)
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    if role is None:
        role_arr = np.zeros(len(F), np.int64)
    else:
        role_arr = np.asarray(role, np.int64)
    if len(F) == 0:
        return CleanupResult(V.copy(), F.copy(), role_arr.copy(), np.zeros(0, np.int64), {'seconds': 0.0, 'collapsed': 0, 'flipped': 0})

    before = mesh_quality_metrics(V, F, role_arr if role is not None else None, height=height)
    verts, faces, alive, frole, parent, vfaces, efaces = _build_state(V, F, role_arr)

    min_edge = float(p['min_edge_frac']) * height
    sliver_max_edge = float(p['sliver_max_edge_frac']) * height
    max_err = float(p['max_err_frac']) * height

    flipped_pre = 0
    for _ in range(max(1, int(p['flip_rounds']))):
        n_fl = _same_role_flips(verts, faces, alive, frole, vfaces, efaces, p['flip_max_dihedral_deg'], p['flip_min_gain'], max_err)
        flipped_pre += n_fl
        if n_fl == 0:
            break

    collapsed = 0
    for _ in range(max(1, int(p['collapse_rounds']))):
        n_col = _collapse_pass(verts, faces, alive, frole, vfaces, efaces, min_edge, p['sliver_q'], sliver_max_edge, max_err, p['min_normal_cos'])
        collapsed += n_col
        if n_col == 0:
            break

    flipped_post = 0
    for _ in range(max(1, int(p['flip_rounds']))):
        n_fl = _same_role_flips(verts, faces, alive, frole, vfaces, efaces, p['flip_max_dihedral_deg'], p['flip_min_gain'], max_err)
        flipped_post += n_fl
        if n_fl == 0:
            break

    kept_idx = [i for i, ok in enumerate(alive) if ok]
    F_raw = np.asarray([faces[i] for i in kept_idx], np.int64)
    parent_out = np.asarray([parent[i] for i in kept_idx], np.int64)
    role_out = np.asarray([frole[i] for i in kept_idx], np.int64)
    ids, inv = np.unique(F_raw, return_inverse=True)
    V_out = verts[ids]
    F_out = inv.reshape(-1, 3).astype(np.int64)
    after = mesh_quality_metrics(V_out, F_out, role_out if role is not None else None, height=height)
    info = {
        'collapsed_edges': int(collapsed),
        'flipped_edges_pre': int(flipped_pre),
        'flipped_edges_post': int(flipped_post),
        'flipped_edges': int(flipped_pre + flipped_post),
        'before': before,
        'after': after,
        'seconds': round(time.monotonic() - t0, 3),
        'params': {k: p[k] for k in DEFAULTS},
    }
    return CleanupResult(V_out, F_out, role_out, parent_out, info)


def cleanup_glb(src_glb: str | Path, dst_glb: str | Path, manifest_path: str | Path, **kwargs) -> dict:
    """Clean an existing labelled GLB non-destructively (writes to `dst_glb`, never overwrites `src_glb`)."""
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import json
    import wearcut as wc
    import wearcut_rules as R
    src_glb, dst_glb = Path(src_glb).resolve(), Path(dst_glb).resolve()
    if src_glb == dst_glb:
        raise ValueError('cleanup_glb refuses to overwrite the source GLB in place')
    manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8-sig'))
    pal = wc.palette_from_dict(R.palette_dict(manifest))
    mat_names = list(pal.material_names())
    mat_rgb = np.asarray(pal.material_srgb(), np.float64)
    gv, gf, names = R.read_glb(src_glb)
    v_norm = R.from_glb(gv, manifest)
    role = np.array([mat_names.index(n) if n in mat_names else 0 for n in names], np.int64)
    V, F, at = wc.weld_with_attrs(v_norm, gf, 2e-6, role=role)
    res = cleanup_mesh(V, F, role=at['role'], height=2.0, **kwargs)
    order = np.argsort(res.role, kind='stable')
    F_ord, role_ord = res.F[order], res.role[order]
    v_glb = wc.sf.to_glb(res.V, manifest)
    dst_glb.parent.mkdir(parents=True, exist_ok=True)
    wc.write_glb(dst_glb, v_glb, F_ord, role_ord, mat_names, mat_rgb)
    return res.info


def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description='Stage-2 mesh cleanup: constrained short-edge collapse + same-role quality edge flips.')
    ap.add_argument('src_glb', help='Input labelled GLB (never modified)')
    ap.add_argument('dst_glb', help='Output cleaned GLB (must differ from src_glb)')
    ap.add_argument('--manifest', required=True, help='Path to reduced/manifest.json')
    ap.add_argument('--min-edge-frac', type=float, default=DEFAULTS['min_edge_frac'],
                    help='Collapse edges shorter than this fraction of height (default 0.0045)')
    ap.add_argument('--max-err-frac', type=float, default=DEFAULTS['max_err_frac'],
                    help='Max vertex plane/border deviation fraction of height (default 0.0035)')
    a = ap.parse_args(argv)
    info = cleanup_glb(a.src_glb, a.dst_glb, a.manifest, min_edge_frac=a.min_edge_frac, max_err_frac=a.max_err_frac)
    print(json.dumps(info), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
