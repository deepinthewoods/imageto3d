"""Back faces of a finished layer (user 2026-12-02: "create a double-sided mesh, a duplicate with the normal flipped, so they don't show up as
invisible in the game engine"). The app's viewer paints back-facing pixels red; a game engine culls back faces, so there they are holes.

`fix_backfaces(lay, U1, body)` runs on a slot's final mesh (after the slot geometry, the Amount morph, the caps and the inside curve; layers.py
`module_layers.one`) and returns (lay, U1, notes). Three kinds, fixed in this order:
  2. faces wound against their neighbours (a welded edge used twice in the same direction): every piece of faces joined by two-face edges is
     oriented consistently (a BFS over the edge graph) and its smaller side by area is flipped; a piece that cannot be oriented consistently
     (a conflict) only gets the local rule (a face flips when most of its two-face edges disagree, repeated)
  3. whole pieces inside out: a closed piece (every edge two faces, agreeing) with a negative signed volume, unless it is seen far more from
     the front; an open piece whose back is seen more than FLIP_RATIO x its front (at least FLIP_MIN_PX), all composed with the game body
  1. openings: faces whose back is still seen (from inside, through sleeve ends, hems, collars; at Amount 0, 50 or 100; at least BACK_MIN_PX,
     plus their edge neighbours with any back pixel) get a BACKING face: the same triangle with reversed winding, BACKING_MM behind it (along
     the backed faces' mean vertex normal, or the face's own normal at a fold corner), at Amount 0 and at Amount 100 separately (so its
     'fill' delta is the original's within ~2 x BACKING_MM), the same role and part, prov 'backing' (material 'role:backing'), appended after
     every original face. From outside the original is nearer, from inside the backing: no z-fighting in a double-sided viewer, and a
     back-face-culling engine draws the original from outside and the backing from inside. The returned mesh carries `vsrc` (per vertex, the
     input vertex it copies; a backing vertex the one it backs), so per-vertex data of the input (layers.py's shoulder weight) can follow.
Visibility: an orthographic z-buffer from the visibility.py directions (42), pixel VIS_PX, the layer composed with the game body as occluder
(its back-facing faces dropped: the body is closed), each image cropped to the layer; a scanline rasteriser here (`zbuffer_ids`, ~7x faster
than visibility.zbuffer on the CPU, the same pixels), visibility.zbuffer on the GPU when BODY_FIT_GPU is on. The z-buffer does not depend on
the winding, so it runs once per Amount and turned faces just swap their front / back counts.
Notes (build.json metrics.backfaces[slot]): components_flipped, component_faces_flipped, faces_flipped, orient_conflicts, backing_faces,
backing_private_corners, back_px_before {0, 50, 100} (the input winding), back_px_after (back pixels of the faces left without a backing:
the estimate; MEASURE_AFTER renders the result again for the exact count), seconds.
"""
import time

import numpy as np

import visibility as vis

BACKING_MM = 0.5             # the backing sits this far behind the original (inward), at Amount 0 and at Amount 100
BACK_MIN_PX = 2              # a face is backed when its back shows in at least this many pixels at one of the Amounts
BACK_RING = 1                # ... and its edge neighbours this many rings out that show any back pixel at all
VIS_PX = 0.005               # z-buffer pixel (m)
VIS_AMOUNTS = (0.0, 0.5, 1.0)
FLIP_RATIO = 3.0             # an open piece is turned over when its back shows more than this x its front ...
FLIP_MIN_PX = 50             # ... and at least this many back pixels
WELD_DECIMALS = 6            # positions are welded at 1 micrometre for the winding analysis
MEASURE_AFTER = False        # True: render the result again for back_px_after (doubles the time; validation only)


def zbuffer_ids(X, F, d, r, u, px, lo, hi):
    """Face id per pixel (-1 none) of an orthographic z-buffer along d (image axes r, u; pixel px; window lo..hi): scanline spans (one
    fragment per covered pixel centre, not per bounding-box pixel), depth from each face's plane, nearest wins."""
    W = int(np.ceil((hi[0] - lo[0]) / px)); H = int(np.ceil((hi[1] - lo[1]) / px))
    x = (X @ r - lo[0]) / px; y = (X @ u - lo[1]) / px; Z = X @ d
    tx, ty, tz = x[F], y[F], Z[F]
    ex1, ey1, ex2, ey2 = tx[:, 1] - tx[:, 0], ty[:, 1] - ty[:, 0], tx[:, 2] - tx[:, 0], ty[:, 2] - ty[:, 0]
    den = ex1 * ey2 - ey1 * ex2
    ok = np.abs(den) > 1e-9
    fid = np.full(W * H, -1, np.int64)
    if not ok.any():
        return fid.reshape(H, W)
    fs = np.flatnonzero(ok)
    tx, ty, tz, den = tx[fs], ty[fs], tz[fs], den[fs]
    ez1, ez2 = tz[:, 1] - tz[:, 0], tz[:, 2] - tz[:, 0]
    ga = (ez1 * ey2[fs] - ez2 * ey1[fs]) / den                       # dz/dx
    gb = (ex1[fs] * ez2 - ex2[fs] * ez1) / den                       # dz/dy
    gc = tz[:, 0] - ga * tx[:, 0] - gb * ty[:, 0]
    y0 = np.clip(np.ceil(ty.min(1) - .5 - 1e-7), 0, H).astype(np.int64)
    y1 = np.clip(np.floor(ty.max(1) - .5 + 1e-7), -1, H - 1).astype(np.int64)
    ny = np.maximum(y1 - y0 + 1, 0)
    rows = int(ny.sum())
    if not rows:
        return fid.reshape(H, W)
    ri = np.repeat(np.arange(len(fs)), ny)
    yy = (y0[ri] + np.arange(rows) - np.repeat(np.cumsum(ny) - ny, ny)).astype(np.int64)
    yc = yy + .5
    xl = np.full(rows, np.inf); xr = np.full(rows, -np.inf)
    for a, b in ((0, 1), (1, 2), (2, 0)):
        pxa, pya, pxb, pyb = tx[ri, a], ty[ri, a], tx[ri, b], ty[ri, b]
        lo_, hi_ = np.minimum(pya, pyb), np.maximum(pya, pyb)
        inr = (yc >= lo_ - 1e-7) & (yc <= hi_ + 1e-7)
        dy = pyb - pya
        flat = np.abs(dy) < 1e-12
        t = np.where(flat, 0., (yc - pya) / np.where(flat, 1., dy))
        xa = pxa + np.clip(t, 0, 1) * (pxb - pxa)
        xl = np.where(inr, np.minimum(xl, np.where(flat, np.minimum(pxa, pxb), xa)), xl)
        xr = np.where(inr, np.maximum(xr, np.where(flat, np.maximum(pxa, pxb), xa)), xr)
    xs = np.clip(np.ceil(xl - .5 - 1e-7), 0, W).astype(np.int64)
    xe = np.clip(np.floor(xr - .5 + 1e-7), -1, W - 1).astype(np.int64)
    nx = np.maximum(xe - xs + 1, 0)
    tot = int(nx.sum())
    if not tot:
        return fid.reshape(H, W)
    rr = np.repeat(np.arange(rows), nx)
    xx = xs[rr] + np.arange(tot) - np.repeat(np.cumsum(nx) - nx, nx)
    fi = ri[rr]
    z = ga[fi] * (xx + .5) + gb[fi] * yc[rr] + gc[fi]
    pix = yy[rr] * W + xx
    best = np.full(W * H, np.inf)
    np.minimum.at(best, pix, z)
    win = z <= best[pix]
    fid[pix[win]] = fs[fi[win]]
    return fid.reshape(H, W)


def _weld(V):
    _, inv = np.unique(np.round(np.asarray(V, np.float64), WELD_DECIMALS), axis=0, return_inverse=True)
    return inv.ravel()


def _edge_pairs(G):
    """Welded faces G -> (fa, fb, disagree) for every edge shared by exactly two faces, plus the sorted edge table (lo, hi, face, edge id,
    faces per edge id)."""
    n = len(G)
    a = np.concatenate([G[:, 0], G[:, 1], G[:, 2]])
    b = np.concatenate([G[:, 1], G[:, 2], G[:, 0]])
    fi = np.tile(np.arange(n), 3)
    ok = a != b
    a, b, fi = a[ok], b[ok], fi[ok]
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    fwd = a < b
    o = np.lexsort((hi, lo))
    lo, hi, fi, fwd = lo[o], hi[o], fi[o], fwd[o]
    start = np.r_[True, (lo[1:] != lo[:-1]) | (hi[1:] != hi[:-1])]
    gid = np.cumsum(start) - 1
    cnt = np.bincount(gid)
    first = np.flatnonzero(start)
    two = first[cnt == 2]
    fa, fb = fi[two], fi[two + 1]
    dis = fwd[two] == fwd[two + 1]
    keep = fa != fb
    return fa[keep], fb[keep], dis[keep], (lo, hi, fi, gid, cnt)


def _components(n, fa, fb):
    from scipy import sparse
    from scipy.sparse import csgraph
    if not len(fa):
        return n, np.arange(n)
    M = sparse.coo_matrix((np.ones(len(fa)), (fa, fb)), shape=(n, n))
    return csgraph.connected_components(M, directed=False)


def _orient(n, fa, fb, dis, area):
    """Per face +1 / -1: the flip that makes each consistently orientable piece (faces joined by two-face edges) agree, its smaller side (by
    area) flipped. Pieces that cannot be oriented (a conflict) fall back to the local rule: a face flips when most of its two-face edges
    disagree, repeated. Returns (sign, conflicts)."""
    from scipy import sparse
    from scipy.sparse import csgraph
    sign = np.ones(n, np.int8)
    if not len(fa):
        return sign, 0
    nc, lab = _components(n, fa, fb)
    # BFS spanning tree of each piece: the relative sign of every face to its piece's root
    w = np.where(dis, 2, 1).astype(np.float64)                        # 1 = agree, 2 = disagree (sparse drops zeros)
    M = sparse.coo_matrix((np.r_[w, w], (np.r_[fa, fb], np.r_[fb, fa])), shape=(n, n)).tocsr()
    keys = np.r_[fa * n + fb, fb * n + fa]
    kw = np.r_[dis, dis]
    ko = np.argsort(keys)
    keys, kw = keys[ko], kw[ko]
    rel = np.zeros(n, np.int8)
    for c in range(nc):
        root = int(np.flatnonzero(lab == c)[0])
        order, pred = csgraph.breadth_first_order(M, root, directed=False, return_predecessors=True)
        rel[root] = 1
        if len(order) < 2:
            continue
        ch = order[1:]
        flipw = kw[np.searchsorted(keys, pred[ch].astype(np.int64) * n + ch)]
        r = rel.tolist()
        for f, p, fw in zip(ch.tolist(), pred[ch].tolist(), flipw.tolist()):
            r[f] = -r[p] if fw else r[p]
        rel = np.asarray(r, np.int8)
    bad = (rel[fa] * rel[fb] * np.where(dis, -1, 1)) != 1               # an edge the tree's signs cannot satisfy
    conflicts = int(bad.sum())
    badc = set(lab[fa[bad]].tolist())
    for c in range(nc):
        if c in badc:
            continue
        f = lab == c
        neg = area[f & (rel < 0)].sum()
        pos = area[f & (rel > 0)].sum()
        sign[f] = rel[f] if pos >= neg else -rel[f]
    if badc:                                                          # local majority on the pieces with conflicts
        inb = np.isin(lab, list(badc))
        for _ in range(10):
            d = (sign[fa] * sign[fb] * np.where(dis, -1, 1)) < 0        # still disagreeing
            vote = np.zeros(n)
            tot = np.zeros(n)
            np.add.at(vote, fa, d)
            np.add.at(vote, fb, d)
            np.add.at(tot, fa, 1)
            np.add.at(tot, fb, 1)
            flip = inb & (vote * 2 > tot) & (tot >= 2)
            if not flip.any():
                break
            sign[flip] *= -1
    return sign, conflicts


def _signed_volume(V, F):
    return float(np.einsum('ij,ij->i', V[F[:, 0]], np.cross(V[F[:, 1]], V[F[:, 2]])).sum() / 6)


def _face_vis(Vs, F, body, px=VIS_PX, dirs=None):
    """Front / back pixel counts per face of (Vs[k], F) composed with the game body as occluder, for every position set in Vs. Each view's
    image covers the layer only (the body is cropped to it)."""
    dirs = vis.view_dirs() if dirs is None else dirs
    out = []
    nb = len(body.F)
    NB = vis.face_normals(body.V, body.F)
    for V in Vs:
        V = np.asarray(V, np.float64)
        X = np.vstack([body.V, V])
        FF = np.vstack([body.F, F + len(body.V)])
        N = vis.face_normals(V, F)
        front = np.zeros(len(F), np.int64)
        back = np.zeros(len(F), np.int64)
        for d in dirs:
            dd, r, u = vis._frame(d)
            x, y = X @ r, X @ u
            lo = np.array([x[len(body.V):].min(), y[len(body.V):].min()]) - 2 * px
            hi = np.array([x[len(body.V):].max(), y[len(body.V):].max()]) + 2 * px
            bx, by = x[body.F], y[body.F]
            keepb = (NB @ dd < 0) & (bx.max(1) >= lo[0]) & (bx.min(1) <= hi[0]) & (by.max(1) >= lo[1]) & (by.min(1) <= hi[1])
            sel = np.r_[np.flatnonzero(keepb), nb + np.arange(len(F))]
            if vis._GPU_ON:
                img = vis.zbuffer(X, FF[sel], d, px, lo, hi)[0]
            else:
                img = zbuffer_ids(X, FF[sel], dd, r, u, px, lo, hi)
            f = img[img >= 0]
            f = sel[f]
            f = f[f >= nb] - nb
            facing = N[f] @ dd
            np.add.at(front, f[facing <= 0], 1)
            np.add.at(back, f[facing > 0], 1)
        out.append((front, back))
    return out


def _vertex_normals(V, F, faces):
    n = np.zeros_like(V)
    c = np.cross(V[F[faces, 1]] - V[F[faces, 0]], V[F[faces, 2]] - V[F[faces, 0]])   # area weighted
    for k in range(3):
        np.add.at(n, F[faces, k], c)
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-18)


def fix_backfaces(lay, U1, body, amounts=VIS_AMOUNTS, px=VIS_PX, measure_after=None):
    """See the module doc. `lay` (shell_slots.Mesh: V, F, role, part, prov) and U1 (Amount 100 positions or None) are not changed; returns a new
    Mesh, the new U1 and the notes. `body` (V, F) is the race's game body: the occluder."""
    t0 = time.monotonic()
    V0 = np.asarray(lay.V, np.float64)
    V1 = V0 if U1 is None else np.asarray(U1, np.float64)
    F = lay.F.copy()
    n = len(F)
    notes = {'components_flipped': 0, 'component_faces_flipped': 0, 'faces_flipped': 0, 'backing_faces': 0}
    if not n:
        return lay, U1, notes | {'seconds': 0.0}
    G = _weld(V0)[F]
    fa, fb, dis, _ = _edge_pairs(G)
    area = np.linalg.norm(np.cross(V0[F[:, 1]] - V0[F[:, 0]], V0[F[:, 2]] - V0[F[:, 0]]), axis=1) / 2
    # (b) faces against their neighbours
    sign, conflicts = _orient(n, fa, fb, dis, area)
    flip_f = sign < 0
    notes['faces_flipped'] = int(flip_f.sum())
    notes['orient_conflicts'] = conflicts
    F[flip_f] = F[flip_f][:, ::-1]
    # visibility (z-buffer ids do not depend on the winding: computed once, front / back swapped for every face turned later)
    Vs = [V0 + t * (V1 - V0) for t in amounts]
    vis_before = _face_vis(Vs, F, body, px)
    fr = np.array([v[0] for v in vis_before])                         # (amounts, faces)
    bk = np.array([v[1] for v in vis_before])
    # (a) whole pieces inside out (pieces joined by any shared welded edge, after (b) every two-face edge agrees)
    G = _weld(V0)[F]
    fa2, fb2, dis2, (elo, ehi, efi, egid, ecnt) = _edge_pairs(G)
    nc, lab = _components(n, fa2, fb2)
    comp_notes = []
    flip_c = np.zeros(n, bool)
    open_face = np.zeros(n, bool)
    open_face[efi[ecnt[egid] != 2]] = True
    for c in range(nc):
        f = lab == c
        fpx, bpx = int(fr[:, f].sum()), int(bk[:, f].sum())
        closed = not open_face[f].any() and not dis2[f[fa2]].any()
        vol = _signed_volume(V0, F[f]) if closed else None
        if closed:
            turn = vol < 0 and not (fpx > FLIP_RATIO * bpx and fpx >= FLIP_MIN_PX)
        else:
            turn = bpx > FLIP_RATIO * fpx and bpx >= FLIP_MIN_PX
        if turn:
            flip_c |= f
            comp_notes.append({'faces': int(f.sum()), 'closed': closed, 'front_px': fpx, 'back_px': bpx,
                               **({'volume_cm3': round(vol * 1e6, 1)} if vol is not None else {})})
    F[flip_c] = F[flip_c][:, ::-1]
    fr[:, flip_c], bk[:, flip_c] = bk[:, flip_c].copy(), fr[:, flip_c].copy()
    notes['components_flipped'] = len(comp_notes)
    notes['component_faces_flipped'] = int(flip_c.sum())
    if comp_notes:
        notes['components'] = comp_notes
    turned = flip_f ^ flip_c                                          # faces whose winding changed from the input
    # back_px_before: the INPUT winding (a turned face's counts swapped back)
    bk_in = np.where(turned[None], fr, bk)
    notes['back_px_before'] = {str(int(round(t * 100))): int(x) for t, x in zip(amounts, bk_in.sum(1))}
    # (c) backing faces where a back is still seen
    need = (bk >= BACK_MIN_PX).any(0)
    if BACK_RING and need.any():
        anyback = (bk > 0).any(0)
        for _ in range(BACK_RING):
            grow = np.zeros(n, bool)
            grow[fb2[need[fa2]]] = True
            grow[fa2[need[fb2]]] = True
            need |= grow & anyback
    bf = np.flatnonzero(need)
    lay2 = lay.copy()
    lay2.F = F
    lay2.vsrc = np.arange(len(V0))                                    # per vertex: the input vertex it copies (a backing vertex: the one it backs)
    U2 = None if U1 is None else V1.copy()
    if len(bf):
        off = BACKING_MM / 1000.0
        # shared backing vertices offset along the backed faces' mean normal; a corner where that normal is more than 60 deg off its face's
        # own normal (a fold, a cap fan) gets a private vertex offset along the face normal, so every backing face lies BEHIND its original
        vn0, vn1 = _vertex_normals(V0, F, bf), _vertex_normals(V1, F, bf)
        fn0, fn1 = vis.face_normals(V0, F[bf]), vis.face_normals(V1, F[bf])
        C = F[bf]
        good = ((vn0[C] * fn0[:, None]).sum(2) >= 0.5) & ((vn1[C] * fn1[:, None]).sum(2) >= 0.5)
        vids = np.unique(C[good])
        remap = np.full(len(V0), -1, np.int64)
        remap[vids] = len(V0) + np.arange(len(vids))
        bad = np.argwhere(~good)                                      # (face row, corner)
        P0 = [V0[vids] - off * vn0[vids], V0[C[~good]] - off * fn0[bad[:, 0]]]
        P1 = [V1[vids] - off * vn1[vids], V1[C[~good]] - off * fn1[bad[:, 0]]]
        Fb = np.where(good, remap[C], 0)
        Fb[~good] = len(V0) + len(vids) + np.arange(len(bad))
        Fb = Fb[:, ::-1]
        lay2.V = np.vstack([V0] + P0)
        lay2.vsrc = np.r_[np.arange(len(V0)), vids, C[~good]]          # (the order of P0: shared vertices, then the private corners)
        if U2 is not None:
            U2 = np.vstack([V1] + P1)
        notes['backing_private_corners'] = int(len(bad))
        lay2.F = np.vstack([F, Fb])
        lay2.role = np.r_[lay.role, lay.role[bf]]
        lay2.part = np.r_[lay.part, lay.part[bf]]
        lay2.prov = np.r_[lay.prov, np.full(len(bf), 'backing', '<U8')]
    notes['backing_faces'] = int(len(bf))
    notes['back_px_after'] = {str(int(round(t * 100))): int(x) for t, x in zip(amounts, bk[:, ~need].sum(1))}   # faces left without a backing
    notes['seconds'] = round(time.monotonic() - t0, 2)
    if MEASURE_AFTER if measure_after is None else measure_after:
        Vs2 = [lay2.V + t * ((U2 if U2 is not None else lay2.V) - lay2.V) for t in amounts]
        after = _face_vis(Vs2, lay2.F, body, px)
        notes['back_px_after_measured'] = {str(int(round(t * 100))): int(a[1].sum()) for t, a in zip(amounts, after)}
    return lay2, U2, notes
