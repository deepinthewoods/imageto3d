"""Python reference of the painter's lip proposals (tools/preview/web/lips.js; user request 2026-11-27).

The rule came out of an analysis of the user's own label edits: a thin strip of faces between two garment layers ("lip") meets the outer
layer at a convex fold and its own (inner) colour at a concave fold; such a strip takes the outer layer's role. lips.js is a port of
`prep` + `lip_pass` below; tools/preview/web/test_lips.mjs runs both on real edit files and requires identical proposals.

    python tools/preview/v2/lips_reference.py [--strength 50] <label_edits/lod_*.json> ...
prints {"<edits file>": {"<face>": "<new role>", ...}, ...} for the ORIGINAL GLB labels (the edits themselves are ignored).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import struct

import numpy as np

CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}


def read_glb(path: Path):
    """(V float64, F int64 (global vertex ids), roles per face) of every primitive in FILE order (the label edits' face index)."""
    b = Path(path).read_bytes()
    jl = struct.unpack('<I', b[12:16])[0]
    g = json.loads(b[20:20 + jl])
    off = 20 + jl
    bl = struct.unpack('<I', b[off:off + 4])[0]
    binc = b[off + 8: off + 8 + bl]

    def acc(i):
        a = g['accessors'][i]
        bv = g['bufferViews'][a['bufferView']]
        start = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
        n = NC[a['type']]
        dt = np.dtype(CT[a['componentType']])
        stride = bv.get('byteStride')
        if stride and stride != n * dt.itemsize:
            raw = np.frombuffer(binc, np.uint8, count=stride * a['count'], offset=start).reshape(a['count'], stride)
            return raw[:, :n * dt.itemsize].copy().view(dt).reshape(a['count'], n)
        return np.frombuffer(binc, dt, count=n * a['count'], offset=start).reshape(a['count'], n)
    V, F, R = [], [], []
    base = 0
    for mesh in g['meshes']:
        for prim in mesh['primitives']:
            p = acc(prim['attributes']['POSITION']).astype(np.float64)
            idx = acc(prim['indices']).reshape(-1, 3).astype(np.int64) if 'indices' in prim else np.arange(len(p)).reshape(-1, 3)
            mat = g['materials'][prim['material']]['name'] if 'material' in prim else ''
            V.append(p)
            F.append(idx + base)
            R += [mat] * len(idx)
            base += len(p)
    return np.concatenate(V), np.concatenate(F), np.array(R, dtype=object)


def strength_params(strength: float) -> dict:
    s = max(0.0, min(100.0, float(strength)))

    def lerp(a, b, c):
        return a + (b - a) * (s / 50) if s <= 50 else b + (c - b) * ((s - 50) / 50)
    return {'crease': 30.0, 'theta': lerp(40, 25, 15), 'maxw': lerp(0.005, 0.02, 0.04), 'contact': lerp(0.3, 0.15, 0.1), 'iters': 2}


def prep(v, f):
    """(P pairs, S signed dihedral deg, L edge length, area, h) of the welded mesh; only manifold edges are pairs."""
    h = np.ptp(v, axis=0).max()
    _, inv = np.unique(np.round(v / (h * 1e-5)).astype(np.int64), axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    fw = inv[f]
    p = v[f]
    vw = np.zeros((inv.max() + 1, 3))
    vw[inv] = v
    nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    area = np.linalg.norm(nr, axis=1) / 2
    n = nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20)
    c = p.mean(1)
    E = defaultdict(list)
    for i, t in enumerate(fw):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            if a != b:
                E[(min(a, b), max(a, b))].append(i)
    pairs = []
    for (a_, b_), fs in E.items():
        if len(fs) != 2:
            continue
        a, b = fs
        fold = np.degrees(np.arccos(np.clip(n[a] @ n[b], -1, 1)))
        convex = float(n[a] @ (c[b] - c[a])) < 0
        pairs.append((a, b, fold if convex else -fold, np.linalg.norm(vw[a_] - vw[b_])))
    P = np.array([(a, b) for a, b, _, _ in pairs]).reshape(-1, 2)
    S = np.array([s for _, _, s, _ in pairs])
    L = np.array([ln for *_, ln in pairs])
    return P, S, L, area, h


def lip_pass(lab, P, S, L, area, h, crease=30., theta=25., maxw=0.02, contact=0.15, iters=2, no_from=('base',), no_to=('base', 'uncertain')):
    lab = lab.copy()
    nF = len(lab)
    for _ in range(iters):
        par = np.arange(nF)

        def find(x):
            while par[x] != x:
                par[x] = par[par[x]]
                x = par[x]
            return x
        for (a, b), s in zip(P, S):
            if lab[a] == lab[b] and abs(s) < crease:
                ra, rb = find(a), find(b)
                if ra != rb:
                    par[ra] = rb
        root = np.array([find(i) for i in range(nF)])
        parea = defaultdict(float)
        perim = defaultdict(float)
        border = defaultdict(lambda: defaultdict(lambda: [0., 0.]))   # patch -> label -> [len, len*signed]
        for i in range(nF):
            parea[root[i]] += area[i]
        for (a, b), s, ln in zip(P, S, L):
            ra, rb = root[a], root[b]
            if ra == rb:
                continue
            for r, other in ((ra, b), (rb, a)):
                perim[r] += ln
                e = border[r][lab[other]]
                e[0] += ln
                e[1] += ln * s
        change = {}
        for r, bd in border.items():
            X = lab[r]
            if X in no_from:
                continue
            width = 2 * parea[r] / max(perim[r], 1e-12)
            if width > maxw * h:
                continue
            best = None
            for Y, (ly, sy) in bd.items():
                if Y == X or Y in no_to:
                    continue
                if sy / ly < theta or ly < contact * perim[r]:
                    continue
                if best is None or ly > best[1]:
                    best = (Y, ly)
            if not best:
                continue
            lx, sx = bd.get(X, [0., 0.])
            if lx > 0 and sx / lx > -theta * 0.5:   # its own colour must be on the inner (concave) side
                continue
            change[r] = best[0]
        if not change:
            break
        for i in range(nF):
            if root[i] in change:
                lab[i] = change[root[i]]
    return lab


YELLOW_EDGE_TARGET = 'tertiary'
YELLOW_EDGE_FROM = ('primary', 'secondary', 'base')


def face_normals(v, f) -> np.ndarray:
    """Unit normal per triangle (n, 3), float64 (matches prep / lips.js)."""
    p = np.asarray(v, dtype=np.float64)[np.asarray(f, dtype=np.int64)]
    nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    return nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20)


def yellow_edge_params(strength: float) -> dict:
    """Parameters of the 3D view's Yellow edges slider (0..100, 0 = off; parity with tools/preview/web/lips.js yellowEdgeParams)."""
    s = max(0, min(100, int(round(float(strength or 0)))))
    if s <= 0:
        return {'strength': 0, 'theta': 90.0, 'wall_theta': 90.0, 'flat_tol': 0.0,
                'own_conc': -90.0, 'own_conv': -90.0, 'step_dot': 1.0, 'maxw': 0.0, 'contact': 1.0, 'iters': 0}

    def lerp(a: float, b: float, c: float) -> float:
        return a + (b - a) * (s / 50.0) if s <= 50 else b + (c - b) * ((s - 50.0) / 50.0)

    return {
        'strength': s,
        'theta': lerp(75.0, 42.0, 21.5),
        'wall_theta': lerp(70.0, 42.0, 23.5),
        'flat_tol': lerp(15.0, 25.0, 35.5),
        'own_conc': lerp(-50.0, -30.0, -17.5),
        'own_conv': lerp(-22.0, -10.0, -1.8),
        'step_dot': lerp(0.45, 0.25, 0.085),
        'maxw': lerp(0.014, 0.03, 0.05),
        'contact': lerp(0.2, 0.12, 0.07),
        'iters': 4,
    }


YELLOW_LADDER_STEP = 2


def yellow_edge_pass(lab, P, S, L, area, h, strength: float, *, nrm=None, target: str = YELLOW_EDGE_TARGET,
                     allow_from=YELLOW_EDGE_FROM, frozen=None):
    """Monotonic yellow-only bevel / edge spread (parity with tools/preview/web/lips.js yellowEdgeMap + yellowEdgePass).
    Runs cumulatively along the fixed ladder 2, 4, ..., <= strength so increasing strength NEVER unsets any face.
    `nrm`: unit face normals (n, 3) from `face_normals(v, f)` (required for half-quad step-parallelism).
    `frozen`: optional bool array of faces that are never merged or changed (hand-painted edits), while still counting as neighbours.
    Returns (new_labels, sorted list of changed face indices)."""
    import math
    orig_lab = np.array(lab, dtype=object, copy=True)
    nF = len(orig_lab)
    max_s = max(0, min(100, int(round(float(strength or 0)))))
    allowed = set(allow_from)
    if max_s < YELLOW_LADDER_STEP or not allowed or target not in set(orig_lab.tolist()):
        return orig_lab, []

    lab_l = orig_lab.tolist()
    frz = [bool(x) for x in frozen] if frozen is not None else [False] * nF
    area_l = [float(x) for x in area]
    has_nrm = nrm is not None
    if has_nrm:
        nrm_arr = np.asarray(nrm, dtype=np.float64)
        n0 = [float(x) for x in nrm_arr[:, 0]]
        n1 = [float(x) for x in nrm_arr[:, 1]]
        n2 = [float(x) for x in nrm_arr[:, 2]]
    else:
        n0 = n1 = n2 = []

    nE = len(P)
    ea = [int(x) for x in P[:, 0]]
    eb = [int(x) for x in P[:, 1]]
    es = [float(x) for x in S]
    el = [float(x) for x in L]
    nb = [[] for _ in range(nF)]
    f_perim = [0.0] * nF
    for k in range(nE):
        a, b, sk, lk = ea[k], eb[k], es[k], el[k]
        nb[a].append((b, sk, lk))
        nb[b].append((a, sk, lk))
        f_perim[a] += lk
        f_perim[b] += lk
    f_width = [2.0 * area_l[i] / f_perim[i] if f_perim[i] > 1e-12 else 1e9 for i in range(nF)]

    deg = 180.0 / math.pi

    def dot_n(i: int, j: int) -> float:
        return n0[i] * n0[j] + n1[i] * n1[j] + n2[i] * n2[j]

    def ang_n(i: int, j: int) -> float:
        d = dot_n(i, j)
        return math.acos(1.0 if d > 1.0 else (-1.0 if d < -1.0 else d)) * deg

    def refresh_active():
        yy_conv = []
        yy_flat = []
        cand = []
        for k in range(nE):
            a, b = ea[k], eb[k]
            if lab_l[a] == target and lab_l[b] == target:
                sk = es[k]
                if sk >= 18.0:
                    yy_conv.append((a, b, sk))
                if -20.0 < sk < 20.0:
                    yy_flat.append((a, b))
        for i in range(nF):
            if not frz[i] and lab_l[i] in allowed:
                for j, _, _ in nb[i]:
                    if lab_l[j] == target:
                        cand.append(i)
                        break
        return yy_conv, yy_flat, cand

    def build_outers(yy_conv, yy_flat, wt: float, maxw_h: float):
        outer: dict[int, list[int]] = {}
        if not has_nrm:
            return outer
        for a, b, sk in yy_conv:
            if sk >= wt:
                outer.setdefault(a, []).append(b)
                outer.setdefault(b, []).append(a)
        extra: dict[int, list[int]] = {}
        for a, b in yy_flat:
            oa = outer.get(a)
            ob = outer.get(b)
            if oa is not None and ob is None and f_width[b] <= maxw_h:
                extra.setdefault(b, []).extend(oa)
            if ob is not None and oa is None and f_width[a] <= maxw_h:
                extra.setdefault(a, []).extend(ob)
        if extra:
            outer.update(extra)
        return outer

    def build_patches():
        par = list(range(nF))
        for k in range(nE):
            sk = es[k]
            if -14.0 < sk < 22.0:
                a, b = ea[k], eb[k]
                if not frz[a] and not frz[b] and lab_l[a] == lab_l[b]:
                    ra = a
                    while par[ra] != ra:
                        par[ra] = par[par[ra]]
                        ra = par[ra]
                    rb = b
                    while par[rb] != rb:
                        par[rb] = par[par[rb]]
                        rb = par[rb]
                    if ra != rb:
                        par[ra] = rb
        root = [0] * nF
        parea = [0.0] * nF
        for i in range(nF):
            x = i
            while par[x] != x:
                par[x] = par[par[x]]
                x = par[x]
            root[i] = x
            parea[x] += area_l[i]
        perim = [0.0] * nF
        y_roots = set()
        cross = []
        for k in range(nE):
            a, b = ea[k], eb[k]
            ra, rb = root[a], root[b]
            if ra != rb:
                lk = el[k]
                perim[ra] += lk
                perim[rb] += lk
                cross.append((ra, a, rb, b, es[k], lk))
                if lab_l[b] == target and not frz[ra] and lab_l[ra] in allowed:
                    y_roots.add(ra)
                if lab_l[a] == target and not frz[rb] and lab_l[rb] in allowed:
                    y_roots.add(rb)
        p_edges = [e for e in cross if e[0] in y_roots or e[2] in y_roots]
        return root, parea, perim, p_edges, y_roots

    active = None
    patches = None

    for lv in range(YELLOW_LADDER_STEP, max_s + 1, YELLOW_LADDER_STEP):
        p = yellow_edge_params(lv)
        maxw_h = p['maxw'] * h
        wall_min_ang = p['wall_theta'] * 0.75
        theta = p['theta']
        flat_tol = p['flat_tol']
        own_conc = p['own_conc']
        own_conv = p['own_conv']
        step_dot = p['step_dot']
        contact = p['contact']
        wt = p['wall_theta']

        for _ in range(2):
            if active is None:
                active = refresh_active()
            yy_conv, yy_flat, cand = active
            outer = build_outers(yy_conv, yy_flat, wt, maxw_h)

            f_chg = []
            for i in cand:
                if f_width[i] > maxw_h:
                    continue
                pr = f_perim[i]
                pos_tl = all_tl = flat_wl = ol = ols = 0.0
                flat_outer = []
                own_conc_nbs = []
                li = lab_l[i]
                for j, sj, lj in nb[i]:
                    lj_role = lab_l[j]
                    if lj_role == target:
                        all_tl += lj
                        if sj >= theta:
                            pos_tl += lj
                        oj = outer.get(j)
                        if oj is not None and -flat_tol <= sj <= flat_tol:
                            for fk in oj:
                                if ang_n(i, fk) >= wall_min_ang:
                                    flat_wl += lj
                                    flat_outer.append(fk)
                                    break
                    elif lj_role == li:
                        ol += lj
                        ols += lj * sj
                        if sj <= own_conc:
                            own_conc_nbs.append(j)
                if all_tl <= 0.0:
                    continue
                own_s = (ols / ol) if ol > 0.0 else -999.0
                ok = False
                if pos_tl > 0.0 and (pos_tl >= contact * pr or all_tl >= 0.45 * pr):
                    if ol == 0.0 or own_s <= own_conv:
                        ok = True
                if not ok and flat_wl >= contact * pr:
                    if ol == 0.0:
                        ok = True
                    elif own_s <= own_conc:
                        for onb in own_conc_nbs:
                            for fk in flat_outer:
                                if dot_n(onb, fk) >= step_dot:
                                    ok = True
                                    break
                            if ok:
                                break
                if ok:
                    f_chg.append(i)
            if f_chg:
                for i in f_chg:
                    lab_l[i] = target
                active = refresh_active()
                yy_conv, yy_flat, cand = active
                outer = build_outers(yy_conv, yy_flat, wt, maxw_h)
                patches = None

            if patches is None:
                patches = build_patches()
            root, parea, perim, p_edges, y_roots = patches

            all_t: dict[int, float] = {}
            pos_t: dict[int, float] = {}
            flat_w: dict[int, float] = {}
            flat_nk: dict[int, list[int]] = {}
            own: dict[int, list[float]] = {}
            own_conc_m: dict[int, list[int]] = {}
            for ra, a, rb, b, sk, lk in p_edges:
                for r, me, other in ((ra, a, b), (rb, b, a)):
                    if r not in y_roots:
                        continue
                    y = lab_l[other]
                    if y == target:
                        all_t[r] = all_t.get(r, 0.0) + lk
                        if sk >= theta:
                            pos_t[r] = pos_t.get(r, 0.0) + lk
                        oo = outer.get(other)
                        if oo is not None and -flat_tol <= sk <= flat_tol:
                            for fk in oo:
                                if ang_n(me, fk) >= wall_min_ang:
                                    flat_w[r] = flat_w.get(r, 0.0) + lk
                                    flat_nk.setdefault(r, []).append(fk)
                                    break
                    elif y == lab_l[r]:
                        e = own.get(r)
                        if e is None:
                            own[r] = [lk, lk * sk]
                        else:
                            e[0] += lk
                            e[1] += lk * sk
                        if sk <= own_conc:
                            own_conc_m.setdefault(r, []).append(other)

            pchg = set()
            for r, atl in all_t.items():
                pr = perim[r]
                if pr <= 1e-12 or (2.0 * parea[r] / pr) > maxw_h:
                    continue
                oe = own.get(r)
                ol = oe[0] if oe else 0.0
                own_s = (oe[1] / ol) if ol > 0.0 else -999.0
                ptl = pos_t.get(r, 0.0)
                fwl = flat_w.get(r, 0.0)
                ok = False
                if ptl > 0.0 and (ptl >= contact * pr or atl >= 0.45 * pr):
                    if ol == 0.0 or own_s <= own_conv:
                        ok = True
                if not ok and fwl >= contact * pr:
                    if ol == 0.0:
                        ok = True
                    elif own_s <= own_conc:
                        nks = flat_nk.get(r, [])
                        for onb in own_conc_m.get(r, []):
                            for fk in nks:
                                if dot_n(onb, fk) >= step_dot:
                                    ok = True
                                    break
                            if ok:
                                break
                if ok:
                    pchg.add(r)
            if pchg:
                for i in range(nF):
                    if root[i] in pchg:
                        lab_l[i] = target
                active = None
                patches = None
            if not f_chg and not pchg:
                break

    out_lab = np.array(lab_l, dtype=object)
    changed = [int(i) for i in range(nF) if out_lab[i] != orig_lab[i]]
    return out_lab, changed


def proposals_for(edits_file: Path, strength: float = 50) -> dict[str, str]:
    ed = json.loads(Path(edits_file).read_text(encoding='utf-8'))
    if (ed.get('cuts') or {}).get('ops'):
        raise SystemExit(f"{edits_file}: the LOD has knife cuts (its faces are numbered on the cut mesh); the reference works on the GLB's own faces")
    v, f, orig = read_glb(Path(edits_file).parent.parent / Path(ed['source_glb']).name)
    P, S, L, area, h = prep(v, f)
    lab = lip_pass(orig, P, S, L, area, h, **strength_params(strength))
    return {str(i): str(lab[i]) for i in np.nonzero(lab != orig)[0]}


def yellow_proposals_for(glb_path: Path, strength: float = 50) -> list[int]:
    v, f, orig = read_glb(glb_path)
    P, S, L, area, h = prep(v, f)
    _lab, changed = yellow_edge_pass(orig, P, S, L, area, h, strength, nrm=face_normals(v, f))
    return changed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--strength', type=float, default=50)
    ap.add_argument('--yellow', action='store_true', help='run yellow_edge_pass on GLB files instead of lip_pass on edit files')
    ap.add_argument('edits', nargs='+')
    args = ap.parse_args()
    if args.yellow:
        print(json.dumps({e: yellow_proposals_for(Path(e), args.strength) for e in args.edits}))
    else:
        print(json.dumps({e: proposals_for(Path(e), args.strength) for e in args.edits}))


if __name__ == '__main__':
    main()
