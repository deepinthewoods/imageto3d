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


def proposals_for(edits_file: Path, strength: float = 50) -> dict[str, str]:
    ed = json.loads(Path(edits_file).read_text(encoding='utf-8'))
    if (ed.get('cuts') or {}).get('ops'):
        raise SystemExit(f"{edits_file}: the LOD has knife cuts (its faces are numbered on the cut mesh); the reference works on the GLB's own faces")
    v, f, orig = read_glb(Path(edits_file).parent.parent / Path(ed['source_glb']).name)
    P, S, L, area, h = prep(v, f)
    lab = lip_pass(orig, P, S, L, area, h, **strength_params(strength))
    return {str(i): str(lab[i]) for i in np.nonzero(lab != orig)[0]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--strength', type=float, default=50)
    ap.add_argument('edits', nargs='+')
    args = ap.parse_args()
    print(json.dumps({e: proposals_for(Path(e), args.strength) for e in args.edits}))


if __name__ == '__main__':
    main()
