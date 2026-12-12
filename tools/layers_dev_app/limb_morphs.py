"""Radial morph targets of the armour gloves and boots (user 2026-12-05): 'glove_size' and 'boot_top'; and the knee cops' 'knee_cop'.

Both are extra morph targets of a finished layer beside 'fill' (the Amount), written by layers.write_layer through shell_slots.glb_bytes
`extra`. Every vertex moves ONLY across a bone of the game body's rig (straight towards / away from the bone's line), never along it, so a
piece gets slimmer or wider and never shorter. The engine adds morph targets linearly, so both are measured with the Amount at 0 AND at 100.

GLOVE SIZE ('glove_size', the app's "Glove size" slider; slots lower_arm.l/.r and lower_arm_handfit.r/.l of a right_gauntlet_boot build).
  User: "the gloves are huge ... scale them down along the arm and hand bones axis only, because I don't want them to be shorter, but I do want
  them to be closer to the arm". At weight 1 every glove vertex has moved straight towards the nearest point of the arm's bone chain (the rig's
  forearm.<s> then hand.<s>; the two ends of the chain go on as straight lines, so a finger tip past the hand bone's tail and a cuff past the
  elbow still move across the bone, not along it) until it is GLOVE_CLEAR_MM off the game body:
    1. the stop of each vertex: a sphere trace along its line (step = the signed distance to the body minus the clearance, so the line never
       crosses the body's offset surface), from its Amount 0 place and from its Amount 100 place; the smaller of the two is used, so the slim
       glove stays out of the body at any Amount. A vertex inside the body or closer than the clearance (at either end) does not move.
    2. a vertex whose line reaches GLOVE_CAP of the way to the bone without meeting the body (the end of a glove that is longer than the hand)
       has no stop of its own: it takes its neighbours' share (a harmonic fill from the stopped vertices).
    3. seam: the share fades to 0 at the elbow ring (pinned vertices: the ring, the seam band, ring caps) over GLOVE_TAPER_MM ALONG THE LAYER,
       like the Amount's RING_TAPER_MM, so the layer's own skin stays on the ring; garment that only overlaps the seam is not connected to it
       and slims in full.
    4. the share (the fraction of the vertex's distance to the bone) is smoothed over the welded vertex graph, GLOVE_SMOOTH rounds, never above
       a vertex's own stop.
    5. faces (low-poly gloves: a face between corners that are all just off a round arm cuts through it): no face sample (centre, edge
       midpoints) that starts at least GLOVE_FACE_FROM_MM off the body may end nearer to it than GLOVE_FACE_MM (a sample next to where
       the glove as built already cuts into the body is the Amount's business: guarding it would freeze every face around a poking hand). Before the smoothing the corners of the faces that cannot take their corners' own stops grow from 0 towards
       them in GLOVE_FACE_STEPS steps, and a step that breaks the rule for a face is taken back for its corners, which stay; after it, what is left scales its corners back (GLOVE_FACE_ROUNDS rounds); then faces
       the move turns over take their corners' smallest share.
  0 = the glove as built.

BOOT TOPS ('boot_top', the app's "Boot tops" slider; slots lower_leg.l/.r and lower_leg_footfit.r/.l of a right_gauntlet_boot build; an
  outfit's knee-join shoes lower_leg.r/.l too: BOOT_TOP_OUTFITS, on since the user's "turn it on for outfits too", 2026-12-05).
  User: "when the boots go up past the knees there'll be poke throughs of the base mesh above the knee ... give them a bit of a flare above the
  knee". The vertices from BOOT_BELOW_MM under the knee seam upwards move, straight away from the thigh bone's line (the rig's thigh.<s>).
  Heights are measured across the knee ring's OWN plane from its lowest vertex (user 2026-12-10; until then along the thigh bone from the
  ring's centre: the ring is tilted against the bone, by 40 mm either way on an orc, so on its low side the whole zone began well above the
  seam). Each vertex needs the smallest move that puts it BOOT_CLEAR_MM outside the game body (traced from its Amount 0 and its Amount 100
  place, the larger wins; at most BOOT_MAX_MM, a vertex that cannot get out by then has no need of its own, and neither has one more than
  BOOT_DEEP_MM inside the body: lining the leg hides; both go with their neighbours, BOOT_DEEP_FOLLOW); the need is smoothed over the
  moving vertices (never below a vertex's own need) and the whole move is multiplied by
    - a ramp along the leg: all of it at the seam and everywhere above, smoothstep down to nothing at BOOT_BELOW_MM (120) under it (user
      2026-12-05: "everything above the knee slice point and then even some below that a little bit, maybe proportionally less"; user
      2026-12-10: "it needs to flare out lower ... the bottom of the skin ... is still sticking out because it's at the bottom of where it
      flares out": 60 mm from the ring's centre until then);
    - one level of connectedness below (user 2026-12-10): a vertex ONE EDGE under the whole zone takes at least BOOT_HOP (0.75) of the move
      however long that edge is (rows are 50-110 mm apart on a coarse boot, so the faces up to the seam hinged at the knee), unless it is
      more than BOOT_HOP_MAX_MM under the seam;
    - a seam taper: 0 at the pinned seam vertices (the layer's own skin on the ring, the seam band, ring caps) and whole BOOT_TAPER_MM away
      ALONG THE LAYER, so a welded seam stays shut; garment that only overlaps the seam is not connected to it and moves in full.
  Faces: every face with at least BOOT_FACE_RAMP of the move (the ones that straddle the ramp too, since 2026-12-10: they are the bottom of
  the flare) has its samples go at least their share of the way to BOOT_FACE_MM outside the body, by lifting its corners (samples deeper
  than BOOT_DEEP_MM as built are lining and not guarded). Folds: no face may be turned over at weight 1 or 2 (BOOT_FOLD_WEIGHTS; 2 = the
  app's slider at 100): the lagging corners of such a face are lifted to the face's mean move (BOOT_FOLD_LIFT rounds), and only what is
  left takes its corners' smallest move. The centres of cap fans take the mean move of their rim (until 2026-12-10 they stayed, so a lid
  was dragged across the opening as its rim flared).
  A layer with no movable vertex ABOVE the ring has no target (a boot that ends under the knee gets no slider). The base thigh is what is
  cleared; another set's body armour over the thigh is not looked at (its own Amount moves it).
  The slot's notes carry `inside` = the inside curve (`weight_curve`, the format of layers.inside_curve) of the garment faces wholly above the
  ring along the weight, at Amount 0: the app's automatic value of the slider (tools/preview/v2/auto_amount.py, the Amount's own rule).

KNEE SIZE ('knee_cop', the app's "Knee size" slider; slot torso of a body_armor build of a plate set WITH KNEE COPS, AGENTS.md "Plate sets with
  knee cops"). User 2026-12-05: "for the separated armor, like the plate mail ... a separate scale control for the knee bits? Because sometimes
  they don't overlap the boots parts properly". Not a radial morph: at weight 1 each knee cop is KNEE_SCALE (1.4) x its size about the knee
  joint (the tail of the rig's thigh.<s>), the same in every direction, so it is wider all round AND reaches further down over the boot top.
  The cop is found from the module's own labels: the reduction writes the base's knee band as the body part knee_cop.<side> (only for such
  sets; shell_slots.load_shell keeps it as `m.knee_cop`), and the cop is the garment of the band's colour role (the blue `secondary` of the
  prompt) connected to it (`knee_cop_faces`). In the labelled LOD the layers are cut from, the cop is ONE surface with the thigh plate (welded
  along its top edge; it hangs over the knee ring with an open lower rim that the layer end-caps), so the scale fades in from the vertices the
  cop shares with anything else (over KNEE_TAPER_MM or more, at most KNEE_TAPER of the cop's length) and nothing but the cop moves (`knee_cop_scale`).
  0 = as built; no automatic value. `knee_cop_prepare` / `knee_cop_morph` are the two calls from layers.module_layers; a set without knee
  cops, the gnome (no knee section, no legs) and every other module have no target and their layers are unchanged.

BOOTS have no size morph yet (BOOT_SIZE False): `slot_morphs` is where it would be added (the leg chain leg.<s> + foot.<s>, `radial_slim`).

`slot_morphs` is the one call from layers.module_layers (after `wants`) for the radial morphs; they leave every other layer (body armour,
the bare layers, an outfit's layers other than its knee-join shoes) as it was (tools/layers/restamp.py checked that for the 2026-12-05
baseline, before the Knee size morph and the hem split of layers.select_layer; and again for restamp_baselines/2026-12-05_boot_lean.json,
the reach below the ring).
"""
import time

import numpy as np

GLOVE_MORPH = 'glove_size'
BOOT_TOP_MORPH = 'boot_top'
KNEE_MORPH = 'knee_cop'
MORPHS = (GLOVE_MORPH, BOOT_TOP_MORPH, KNEE_MORPH)
GLOVE_LIMBS = ('lower_arm', 'lower_arm_handfit')
BOOT_LIMBS = ('lower_leg', 'lower_leg_footfit')
GLOVE_SIZE = True            # False: no 'glove_size' target
BOOT_TOPS = True             # False: no 'boot_top' target
BOOT_TOP_OUTFITS = True      # an outfit's knee-join shoes (lower_leg.r/.l) get 'boot_top' too (user 2026-12-05: "turn it on for outfits too")
BOOT_SIZE = False            # (not built: a size morph for boots, see the module doc)
KNEE_SIZE = True             # False: no 'knee_cop' target
KNEE_SCALE = 1.4             # weight 1: each knee cop this many times its size about the knee joint
KNEE_TAPER_MM = 40.0         # the scale fades in from the vertices a cop shares with anything else over at least this distance along the cop
KNEE_TAPER = 0.5             # (more where they are far from the joint, see knee_cop_scale) ... and at most this share of the cop's length
KNEE_REACH = 1.6             # the cop's colour piece is followed past the base's knee band up to this x the band's own reach from the knee joint
KNEE_MATCH_MM = 10.0         # a layer face is the module face whose centre is nearest, within this (the cut moves a few vertices by millimetres)
KNEE_MIN_FACES = 4           # fewer cop faces than this on a side: no cop there

GLOVE_CLEAR_MM = 2.5         # weight 1 stops this far off the game body
GLOVE_CAP = 0.95             # ... and never moves a vertex more than this share of its distance to the bone
GLOVE_AXIS_MIN_MM = 5.0      # a vertex nearer the bone than this has no direction of its own (it takes its neighbours' share)
GLOVE_TAPER_MM = 40.0        # the share fades to 0 at the pinned seam vertices over this distance along the layer
GLOVE_SMOOTH = 2             # rounds of neighbour averaging of the share
GLOVE_FACE_FROM_MM = 5.0     # a face sample that starts at least this far off the body ...
GLOVE_FACE_MM = 0.5          # ... may not end nearer to it than this
GLOVE_FACE_STEPS = 12        # the corners of a face that cannot take their own stops grow towards them in this many steps
GLOVE_FACE_ROUNDS = 8
GLOVE_FACE_SCALE = 0.7       # ... the corners' shares are scaled by this per round
BOOT_CLEAR_MM = 4.0          # weight 1 puts every vertex above the ring this far outside the game body
BOOT_MAX_MM = 35.0           # ... moving it at most this far (a vertex that needs more does not move)
BOOT_DEEP_MM = 20.0          # a vertex deeper inside the body than this is hidden lining, not a boot top: it does not move
BOOT_BELOW_MM = 120.0        # the move reaches this far BELOW the knee seam (the ring's lowest vertex): 0 there, whole at the seam and everywhere above
BOOT_HOP = 0.75              # a vertex one edge under the whole zone takes at least this share of the move (user 2026-12-10: "one level of connectedness below")
BOOT_HOP_MAX_MM = 200.0      # ... unless it is further under the seam than this (one long triangle must not drag the ankle)
BOOT_DEEP_FOLLOW = True      # a vertex deeper than BOOT_DEEP_MM has no need of its own but goes with its neighbours (False: it stays)
BOOT_FOLD_FIX = True
BOOT_FOLD_LIFT = 6           # rounds of lifting the lagging corners of a face the move turns over, before any move is taken back
BOOT_FOLD_WEIGHTS = (1., 2.)  # the morph weights no face may be turned over at (2 = the app's slider at 100: MORPH_GAIN boot_tops)
BOOT_FACE_RAMP = 0.05        # faces / samples with less of the move than this are not guarded
BOOT_TAPER_MM = 30.0         # the move fades to 0 at the pinned seam vertices over this distance along the layer (a welded seam stays shut)
BOOT_AXIS_MIN_MM = 5.0
BOOT_SMOOTH = 6
BOOT_FACE_MM = 1.0           # a face sample above the ramp must end this far outside the body
BOOT_FACE_ROUNDS = 4
TRACE_ITERS = 16
TRACE_TOL_MM = 0.05
FILL_ROUNDS = 80             # Jacobi rounds of the harmonic fill (glove vertices without a stop of their own)
FOLD_ROUNDS = 6
CURVE_STEPS = 21             # the Boot tops inside curve: weights 0, 0.05, ..., 1 (layers.INSIDE_STEPS)
CURVE_DEPTHS_MM = (0, 2, 5, 10, 15, 20, 30)                            # (layers.INSIDE_DEPTHS_MM: the depths the app's rule may read)
CURVE_DEPTH_MM = 5
CURVE_SAMPLES = 600
_FACE_B = np.array([[1 / 3, 1 / 3, 1 / 3], [.5, .5, 0.], [0., .5, .5], [.5, 0., .5]])


# ----------------------------------------------------------------------------------------------- small helpers

def _smoothstep(x):
    x = np.clip(x, 0., 1.)
    return x * x * (3 - 2 * x)


def _weld(V):
    """(inverse index, count) of the positions welded at 1 micrometre (seams and caps are separate vertices at one place)."""
    _, inv = np.unique(np.round(np.asarray(V, np.float64), 6), axis=0, return_inverse=True)
    inv = inv.ravel()
    return inv, int(inv.max()) + 1 if len(inv) else 0


def _adjacency(F, n, drop=None):
    """(A csr of the vertex graph of faces F, degree); edges touching a vertex of `drop` (bool per vertex) are left out."""
    from scipy import sparse
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    if drop is not None and len(E):
        E = E[~(drop[E[:, 0]] | drop[E[:, 1]])]
    A = sparse.coo_matrix((np.ones(2 * len(E)), (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    return A, np.asarray(A.sum(1)).ravel()


def _welded(vals, inv, n, how='mean'):
    """Per welded vertex: the mean / min / max of `vals` over its copies."""
    if how == 'mean':
        acc, cnt = np.zeros(n), np.zeros(n)
        np.add.at(acc, inv, vals)
        np.add.at(cnt, inv, 1)
        return acc / np.maximum(cnt, 1)
    out = np.full(n, np.inf if how == 'min' else -np.inf)
    (np.minimum if how == 'min' else np.maximum).at(out, inv, vals)
    return out


def _graph_distance(V, F, sources):
    """Distance along the edges of (V, F) from the vertices `sources` (inf where not connected), with coincident vertices joined."""
    from scipy import sparse
    from scipy.sparse import csgraph
    n = len(V)
    if not len(sources):
        return np.full(n, np.inf)
    inv, nw = _weld(V)
    G = inv[F]
    E = np.unique(np.sort(np.concatenate([G[:, [0, 1]], G[:, [1, 2]], G[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    P = np.zeros((nw, 3))
    P[inv] = V
    w = np.linalg.norm(P[E[:, 0]] - P[E[:, 1]], axis=1) + 1e-12
    M = sparse.coo_matrix((np.r_[w, w], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nw, nw)).tocsr()
    d = csgraph.dijkstra(M, directed=False, indices=np.unique(inv[sources]), min_only=True)
    return d[inv]


def chain_closest(P, chain):
    """The closest point of the bone chain `chain` ((k, 3) joints, k >= 2) to every point of P, the first and the last bone going on as
    straight lines past their outer joints (so the direction to the chain is always across a bone, except in the wedge at an inner joint)."""
    P = np.asarray(P, np.float64)
    chain = np.asarray(chain, np.float64)
    best = np.full(len(P), np.inf)
    out = np.zeros((len(P), 3))
    last = len(chain) - 2
    for i in range(len(chain) - 1):
        p, q = chain[i], chain[i + 1]
        L = float(np.linalg.norm(q - p))
        if L < 1e-9:
            continue
        u = (q - p) / L
        t = (P - p) @ u
        t = np.clip(t, -np.inf if i == 0 else 0., np.inf if i == last else L)
        C = p + t[:, None] * u
        d = np.linalg.norm(P - C, axis=1)
        take = d < best
        best[take], out[take] = d[take], C[take]
    return out


def _trace_in(body, P, dirn, tmax, clear):
    """Sphere trace from P along the unit directions `dirn`, at most `tmax` each: (t, free). t = how far a point can go before it is `clear`
    off the body (0 for a point that starts inside or nearer than that); `free` = it went all of tmax without meeting the body."""
    n = len(P)
    t = np.zeros(n)
    free = np.zeros(n, bool)
    if not n:
        return t, free
    d = body.measure(P)['d']
    active = (d >= clear) & (tmax > 0)
    tol = TRACE_TOL_MM / 1000
    for _ in range(TRACE_ITERS):
        idx = np.flatnonzero(active)
        if not len(idx):
            break
        step = d[idx] - clear
        done = step < tol
        active[idx[done]] = False
        idx, step = idx[~done], step[~done]
        if not len(idx):
            break
        tn = t[idx] + step
        over = tn >= tmax[idx]
        t[idx] = np.minimum(tn, tmax[idx])
        free[idx[over]] = True
        active[idx[over]] = False
        go = idx[~over]
        if len(go):
            d[go] = body.measure(P[go] + t[go, None] * dirn[go])['d']
    return t, free


def _trace_out(body, P, dirn, tmax, clear):
    """The smallest move along `dirn` (at most tmax) that puts each point `clear` outside the body: (t, reached). The signed distance changes
    by at most the step, so stepping by (clear - d) never passes the first such place."""
    n = len(P)
    t = np.zeros(n)
    reached = np.ones(n, bool)
    if not n:
        return t, reached
    d = body.measure(P)['d']
    active = d < clear - TRACE_TOL_MM / 1000
    for _ in range(4 * TRACE_ITERS):
        idx = np.flatnonzero(active)
        if not len(idx):
            break
        t[idx] += np.maximum(clear - d[idx], 0.2e-3)
        over = t[idx] > tmax
        reached[idx[over]] = False
        active[idx[over]] = False
        go = idx[~over]
        if len(go):
            d[go] = body.measure(P[go] + t[go, None] * dirn[go])['d']
            active[go] = d[go] < clear - TRACE_TOL_MM / 1000
    reached[active] = False
    t[~reached] = 0.
    return t, reached


def _turned(V, F, X):
    """Faces of (V, F) turned over at the positions X (area along the original normal at most 0.1 % of the start)."""
    n0 = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    a0 = (n0 * n0).sum(1)
    val = (n0 * np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])).sum(1)
    return (a0 > 1e-16) & (val <= 1e-3 * a0)


def _bases(V, D):
    """The positions the morph is measured from: Amount 0, and Amount 100 when the layer has the 'fill' morph."""
    V = np.asarray(V, np.float64)
    if D is None or not np.abs(D).max() > 0:
        return [V]
    return [V, V + np.asarray(D, np.float64)]


# ----------------------------------------------------------------------------------------------- glove size

def radial_slim(V, F, D, body, chain, pinned=None, skip=None, clear_mm=GLOVE_CLEAR_MM, taper_mm=GLOVE_TAPER_MM):
    """(G (n, 3), notes): the displacement of the slimming morph of a layer (V, F) towards the bone chain `chain` (see the module doc; D = the
    layer's Amount displacement or None). `pinned` (bool per vertex): seam vertices that never move and that the move fades to; `skip`: vertices
    that are left where they are and out of the smoothing (end-cap fan centres)."""
    t0 = time.monotonic()
    V = np.asarray(V, np.float64)
    n = len(V)
    pinned = np.zeros(n, bool) if pinned is None else np.asarray(pinned, bool)
    skip = np.zeros(n, bool) if skip is None else np.asarray(skip, bool)
    clear = clear_mm / 1000
    R = chain_closest(V, chain) - V                                    # the whole way to the bone
    rad = np.linalg.norm(R, axis=1)
    dirn = R / np.maximum(rad, 1e-12)[:, None]
    fixed = pinned | skip
    own = ~fixed & (rad > GLOVE_AXIS_MIN_MM / 1000)                    # vertices with a line of their own
    idx = np.flatnonzero(own)
    tmax = GLOVE_CAP * rad[idx]
    t = np.full(len(idx), np.inf)
    free = np.ones(len(idx), bool)
    for P in _bases(V, D):
        ta, fa = _trace_in(body, P[idx], dirn[idx], tmax, clear)
        t, free = np.minimum(t, ta), free & fa
    lim = np.zeros(n)                                                  # the largest share each vertex may take
    lim[idx] = t / np.maximum(rad[idx], 1e-12)
    known = fixed.copy()                                               # share known: pinned / skipped (0) and stopped vertices
    known[idx[~free]] = True
    bases = _bases(V, D)
    # faces (a low-poly glove: a face between corners that are all just off a round arm cuts through it)
    vcap = np.where(known, lim, GLOVE_CAP)
    vcap[fixed] = 0.
    T = F[(vcap[F] > 0).any(1)]
    face_cut = 0
    if len(T):
        base_d = [body.measure(np.einsum('sj,fjd->fsd', _FACE_B, P[T]).reshape(-1, 3))['d'].reshape(len(T), -1) for P in bases]

        def fits(sel, ph):
            """Per face of T[sel]: with the vertex shares `ph`, no guarded sample ends too near the body."""
            ok = np.ones(len(sel), bool)
            for k, P in enumerate(bases):
                X = P[T[sel]] + ph[T[sel]][..., None] * R[T[sel]]
                d1 = body.measure(np.einsum('sj,fjd->fsd', _FACE_B, X).reshape(-1, 3))['d'].reshape(len(sel), -1)
                ok &= ~((d1 < GLOVE_FACE_MM / 1000) & (base_d[k][sel] >= GLOVE_FACE_FROM_MM / 1000)).any(1)
            return ok
        sel = np.arange(len(T))
        sel = sel[~fits(sel, vcap)]                                    # the faces that cannot take their corners' own stops
        if len(sel):
            # those faces' corners grow from 0 in GLOVE_FACE_STEPS equal steps of their own stop; a step that puts a face's sample into the
            # body is taken back for its corners, which stay there (every other vertex is at its stop already)
            face_cut = int(len(sel))
            grow = np.zeros(n, bool)
            grow[T[sel].ravel()] = True
            ph = np.where(grow, 0., vcap)
            live = grow.copy()
            for k in range(1, GLOVE_FACE_STEPS + 1):
                if not live.any():
                    break
                trial = np.where(live, vcap * k / GLOVE_FACE_STEPS, ph)
                act = sel[live[T[sel]].any(1)]
                bad = act[~fits(act, trial)]
                stop = np.zeros(n, bool)
                stop[T[bad].ravel()] = True
                ph = np.where(live & ~stop, trial, ph)
                live &= ~stop
            cut = grow & (ph < vcap)
            lim = np.where(cut, ph, lim)
            known |= cut
            free_v = np.zeros(n, bool)
            free_v[idx[free]] = True
            free = (free_v & ~cut)[idx]
    # welded graph (seam copies of one position are one vertex); the skipped vertices are out of it
    inv, nw = _weld(V)
    A, deg = _adjacency(inv[F], nw, drop=_welded(skip.astype(float), inv, nw, 'max') > 0)
    lim_w = _welded(lim, inv, nw, 'min')
    known_w = _welded(known.astype(float), inv, nw, 'max') > 0
    notes = {'vertices': int(n), 'stopped': int((~free).sum()), 'free': int(free.sum()), 'pinned': int(pinned.sum()), 'faces_limiting': face_cut}
    if not known_w.any() or not (lim_w[known_w] > 0).any():            # nothing to hold on to: no morph
        notes.update({'status': 'skipped', 'reason': 'no glove vertex is stopped by the game body'})
        return np.zeros((n, 3)), notes
    phi = np.where(known_w, lim_w, float(np.median(lim_w[known_w & (lim_w > 0)])))
    unknown = ~known_w & (deg > 0)
    for _ in range(FILL_ROUNDS):                                       # harmonic fill of the vertices without a stop
        if not unknown.any():
            break
        phi[unknown] = (A @ phi)[unknown] / deg[unknown]
    phi[~known_w & (deg == 0)] = 0.
    cap_w = np.where(known_w, lim_w, GLOVE_CAP)
    # the seam taper, along the layer
    if pinned.any() and taper_mm > 0:
        dist = _graph_distance(V, F, np.flatnonzero(pinned))
        w = _smoothstep(np.where(np.isfinite(dist), dist, 1e3) / (taper_mm / 1000))
        cap_w = cap_w * _welded(np.where(pinned, 0., w), inv, nw, 'min')
        notes['taper_vertices'] = int((w < 1).sum())
    phi = np.minimum(phi, cap_w)
    has = deg > 0
    for _ in range(GLOVE_SMOOTH):
        phi = np.minimum(cap_w, np.where(has, 0.5 * phi + 0.5 * (A @ phi) / np.maximum(deg, 1), phi))
    phi_v = phi[inv]
    phi_v[fixed] = 0.
    # faces again, after the smoothing: what is left over is scaled back
    moving = (phi_v[F] > 0).any(1)
    fidx = np.flatnonzero(moving)
    rounds = left = 0
    if len(fidx):
        T = F[fidx]
        check = np.ones(len(fidx), bool)
        base_d = [body.measure(np.einsum('sj,fjd->fsd', _FACE_B, P[T]).reshape(-1, 3))['d'].reshape(len(fidx), -1) for P in bases]
        bad = np.zeros(len(fidx), bool)
        for rounds in range(GLOVE_FACE_ROUNDS + 1):
            ci = np.flatnonzero(check)
            if not len(ci):
                break
            bad[ci] = False
            for k, P in enumerate(bases):
                S1 = np.einsum('sj,fjd->fsd', _FACE_B, (P + phi_v[:, None] * R)[T[ci]]).reshape(-1, 3)
                d1 = body.measure(S1)['d'].reshape(len(ci), -1)
                bad[ci] |= ((d1 < GLOVE_FACE_MM / 1000) & (base_d[k][ci] >= GLOVE_FACE_FROM_MM / 1000)).any(1)
            left = int(bad.sum())
            if not left or rounds == GLOVE_FACE_ROUNDS:
                break
            scale = np.ones(n)
            scale[np.unique(T[bad])] = GLOVE_FACE_SCALE
            sw = _welded(scale, inv, nw, 'min')[inv]
            phi_v *= sw
            touched = sw < 1
            check = touched[T].any(1)
    notes['face_guard'] = {'rounds': int(rounds), 'left': left}
    # folds: a face the move turns over takes its corners' smallest share (one share over a face is a plain scaling across the bone)
    folds_first = None
    for it in range(FOLD_ROUNDS + 1):
        bad = np.zeros(len(F), bool)
        for P in bases:
            bad |= _turned(P, F, P + phi_v[:, None] * R) & ~_turned(V, F, P)
        if folds_first is None:
            folds_first = int(bad.sum())
        if not bad.any() or it == FOLD_ROUNDS:
            break
        low = np.full(n, np.inf)
        np.minimum.at(low, F[bad].ravel(), np.repeat(phi_v[F[bad]].min(1), 3))
        low = _welded(low, inv, nw, 'min')[inv]
        phi_v = np.minimum(phi_v, low)
    notes['folds'] = {'first': folds_first, 'left': int(bad.sum())}
    G = phi_v[:, None] * R
    mv = np.linalg.norm(G, axis=1)
    dmin = [float(body.measure(P[mv > 1e-6] + G[mv > 1e-6])['d'].min()) * 1000 if (mv > 1e-6).any() else None for P in bases]
    notes.update({'status': 'ok', 'clear_mm': clear_mm, 'moved': int((mv > 1e-4).sum()), 'move_mm_max': round(float(mv.max()) * 1000, 1),
                  'move_mm_mean': round(float(mv[mv > 1e-4].mean()) * 1000, 1) if (mv > 1e-4).any() else 0.0,
                  'share_max': round(float(phi_v.max()), 3), 'share_mean': round(float(phi_v[mv > 1e-4].mean()), 3) if (mv > 1e-4).any() else 0.0,
                  'min_clear_mm': [None if x is None else round(x, 2) for x in dmin],        # of the moved vertices at weight 1: [Amount 0, Amount 100]
                  'seconds': round(time.monotonic() - t0, 2)})
    return G, notes


# ----------------------------------------------------------------------------------------------- boot tops

def boot_top_flare(V, F, D, body, hip, knee, ring_c, pinned=None, skip=None, clear_mm=BOOT_CLEAR_MM, below_mm=BOOT_BELOW_MM, max_mm=BOOT_MAX_MM,
                   taper_mm=BOOT_TAPER_MM, ring_P=None, hop=BOOT_HOP):
    """(G (n, 3), notes, above (bool per vertex)): the displacement of the flare morph of a boot layer (see the module doc). `hip`, `knee` = the
    thigh bone's joints, `ring_c` = the centre of the knee ring; D = the layer's Amount displacement or None. `pinned` (bool per vertex): seam
    vertices that never move and that the move fades to over `taper_mm` along the layer; `skip`: the centres of cap fans, which take the mean
    move of their rim. `ring_P` = the knee ring's vertices: heights are then measured across the ring's own plane from its lowest vertex (the
    seam itself; without it: along the thigh bone from `ring_c`). `hop`: the least share of a vertex one edge below the whole zone (0: none)."""
    t0 = time.monotonic()
    V = np.asarray(V, np.float64)
    n = len(V)
    pinned = np.zeros(n, bool) if pinned is None else np.asarray(pinned, bool)
    skip = np.zeros(n, bool) if skip is None else np.asarray(skip, bool)
    hip, knee, ring_c = (np.asarray(x, np.float64) for x in (hip, knee, ring_c))
    u = (hip - knee) / max(float(np.linalg.norm(hip - knee)), 1e-12)
    Rv = (V - knee) - np.outer((V - knee) @ u, u)                      # away from the bone's line
    rad = np.linalg.norm(Rv, axis=1)
    dirn = Rv / np.maximum(rad, 1e-12)[:, None]
    # the height above the seam: across the knee ring's own plane (the ring is tilted against the thigh bone, by 40 mm either way on an orc),
    # from the ring's LOWEST vertex, so "whole at the seam and above" holds all the way round the leg
    nrm, low = u, 0.
    if ring_P is not None and len(ring_P) >= 3:
        Q = np.asarray(ring_P, np.float64) - ring_c
        nrm = np.linalg.eigh(np.cov(Q.T))[1][:, 0]
        if nrm @ u < 0:
            nrm = -nrm
        if nrm @ u < 0.5:                                              # not a ring across the leg: the bone's own axis
            nrm = u
        low = min(float((Q @ nrm).min()), 0.)
    h = (V - ring_c) @ nrm                                             # height above the ring's plane
    above = h > 0
    hr = h - low                                                       # ... and above the lowest seam vertex
    below = below_mm / 1000
    ramp = _smoothstep(1. + hr / below) if below > 0 else (hr > 0).astype(float)  # 0 at `below_mm` under the seam, whole at the seam and above
    inv, nw = _weld(V)
    movable = ~pinned & ~skip & (rad > BOOT_AXIS_MIN_MM / 1000)
    # one level of connectedness below (user 2026-12-10): a vertex one edge under the whole zone takes at least `hop` of the move, however long
    # that edge is (on a coarse boot the first row under the knee is 50-110 mm down: the faces up to the seam hinged at the knee)
    hopped = np.zeros(n, bool)
    if hop > 0:
        A_all, _ = _adjacency(inv[F], nw, drop=_welded(skip.astype(float), inv, nw, 'max') > 0)
        whole_w = _welded((movable & (hr >= 0)).astype(float), inv, nw, 'max') > 0
        ring1 = ((A_all @ whole_w.astype(float)) > 0) & ~whole_w
        hopped = ring1[inv] & movable & (hr < 0) & (hr > -BOOT_HOP_MAX_MM / 1000) & (ramp < hop)
        ramp = np.where(hopped, hop, ramp)
    cand = (ramp > 0) & movable                                        # from `below_mm` under the seam upwards (+ the hop)
    bases = _bases(V, D)
    deep = np.zeros(n, bool)
    if cand.any():
        for P in bases:
            deep[cand] |= body.measure(P[cand])['d'] < -BOOT_DEEP_MM / 1000
    if not BOOT_DEEP_FOLLOW:
        cand &= ~deep
    idx = np.flatnonzero(cand)
    notes = {'vertices': int(n), 'above_ring': int(above.sum()), 'below_ring': int((cand & ~above).sum()), 'candidates': int(len(idx)),
             'deep': int(deep.sum()), 'hop_vertices': int((hopped & cand).sum()), 'seam_low_mm': round(low * 1000, 1)}
    if not (cand & ~deep & above).any():                                      # a boot that ends under the knee has no top to flare (no slider)
        notes.update({'status': 'skipped', 'reason': 'no boot vertex above the knee ring'})
        return np.zeros((n, 3)), notes, above
    clear = clear_mm / 1000
    need = np.zeros(len(idx))
    ok = np.ones(len(idx), bool)
    for P in bases:
        ta, ra = _trace_out(body, P[idx], dirn[idx], max_mm / 1000, clear)
        need, ok = np.maximum(need, ta), ok & ra
    need[~ok] = 0.
    need[deep[idx]] = 0.                                               # (a deep vertex has no need of its own: it goes with its neighbours)
    notes['unreachable'] = int((~ok).sum())
    own_need = np.zeros(n, bool)                                       # the vertices that were put clear by their own trace
    own_need[idx[ok & ~deep[idx]]] = True
    m = np.zeros(n)
    m[idx] = need
    A, deg = _adjacency(inv[F], nw, drop=_welded((skip | ~cand).astype(float), inv, nw, 'min') > 0)   # the candidates' own graph
    cand_w = _welded(cand.astype(float), inv, nw, 'max') > 0
    need_w = _welded(m, inv, nw, 'max')
    mw = need_w.copy()
    has = deg > 0
    for _ in range(BOOT_SMOOTH):                                       # smooth over the candidates, never below a vertex's own need
        mw = np.where(cand_w, np.maximum(need_w, np.where(has, 0.5 * mw + 0.5 * (A @ mw) / np.maximum(deg, 1), mw)), 0.)
    m = np.where(cand, mw[inv], 0.)
    if pinned.any() and taper_mm > 0:                                  # ... and 0 at the seam, along the layer (garment that only overlaps the
        dist = _graph_distance(V, F, np.flatnonzero(pinned))           # seam is not connected to it and moves in full)
        tw = _smoothstep(np.where(np.isfinite(dist), dist, 1e3) / (taper_mm / 1000))
        ramp = ramp * _welded(np.where(pinned, 0., tw), inv, nw, 'min')[inv]
        notes['taper_vertices'] = int((cand & (tw < 1)).sum())
    # faces: every sample out of the body too, as far as the face's own share of the move goes (the faces that straddle the ramp as well:
    # they are the ones at the bottom of the flare)
    fidx = np.flatnonzero(cand[F].all(1) & (ramp[F].max(1) > BOOT_FACE_RAMP))
    rounds = left = 0
    if len(fidx):
        T = F[fidx]
        sw = np.einsum('sj,fj->fs', _FACE_B, ramp[T])                 # the share at each sample
        # (a sample deeper than BOOT_DEEP_MM as built is hidden lining, like such a vertex: not guarded)
        base_d = [body.measure(np.einsum('sj,fjd->fsd', _FACE_B, P[T]).reshape(-1, 3))['d'].reshape(len(fidx), -1) for P in bases]
        for rounds in range(BOOT_FACE_ROUNDS + 1):
            lack = np.zeros((len(fidx), len(_FACE_B)))
            for k, P in enumerate(bases):
                X = P + (ramp * m)[:, None] * dirn
                S = np.einsum('sj,fjd->fsd', _FACE_B, X[T]).reshape(-1, 3)
                d = body.measure(S)['d'].reshape(len(fidx), -1)
                d0 = base_d[k]                                        # a sample goes at least its share of the way out (all of it: BOOT_FACE_MM outside)
                goal = np.where(d0 < BOOT_FACE_MM / 1000, d0 + np.minimum(sw, 1.) * (BOOT_FACE_MM / 1000 - d0), -np.inf)
                lack = np.maximum(lack, np.where(d0 >= -BOOT_DEEP_MM / 1000, goal - d, 0.))
            lack = np.where(sw > BOOT_FACE_RAMP, lack, 0.).max(1)
            bad = lack > 0
            left = int(bad.sum())
            if not left or rounds == BOOT_FACE_ROUNDS:
                break
            add = np.zeros(n)
            np.maximum.at(add, T[bad].ravel(), np.repeat(lack[bad] * 1.5 + 0.5e-3, 3))
            add = _welded(add / np.maximum(ramp, 0.5), inv, nw, 'max')[inv]       # a corner with part of the move lifts by more of it
            m = np.where(cand, np.minimum(m + add, max_mm / 1000), 0.)
    notes['face_guard'] = {'rounds': int(rounds), 'left': left, 'faces': int(len(fidx))}
    move = ramp * m
    # folds: no face may be turned over at weight 1 or at the app's whole range (BOOT_FOLD_WEIGHTS). A face turns over where one corner moves
    # far and its neighbour hardly: first the corners that lag are LIFTED to the face's mean move (BOOT_FOLD_LIFT rounds; the flare gets wider
    # there, the clearance is kept), and only what is left then takes its corners' smallest move
    folds_first = None
    liftable = cand & (ramp > 0)
    lifted = np.zeros(n, bool)
    rounds_f = (BOOT_FOLD_LIFT + FOLD_ROUNDS + 1) if BOOT_FOLD_FIX else 0
    for it in range(rounds_f):
        bad = np.zeros(len(F), bool)
        for P in bases:
            for wgt in BOOT_FOLD_WEIGHTS:
                bad |= _turned(P, F, P + wgt * move[:, None] * dirn) & ~_turned(V, F, P)
        bad &= ~skip[F].any(1)                                         # (fan faces follow their rim, below)
        if folds_first is None:
            folds_first = int(bad.sum())
        if not bad.any() or it == rounds_f - 1:
            break
        T = F[bad]
        if it < BOOT_FOLD_LIFT:
            up = np.zeros(n)
            np.maximum.at(up, T.ravel(), np.repeat(move[T].mean(1), 3))
            up = np.minimum(_welded(up, inv, nw, 'max')[inv], max_mm / 1000)
            new = np.where(liftable, np.maximum(move, up), move)
            lifted |= new > move + 1e-9
            move = new
        else:
            lowm = np.full(n, np.inf)
            np.minimum.at(lowm, T.ravel(), np.repeat(move[T].min(1), 3))
            move = np.minimum(move, _welded(lowm, inv, nw, 'min')[inv])
    notes['fold_lifted'] = int(lifted.sum())
    G = move[:, None] * dirn
    # the centres of cap fans go with their rim (the mean move of the vertices their fan faces use): the lid stays in its opening
    if skip.any():
        Gw = np.stack([_welded(G[:, k], inv, nw) for k in range(3)], 1)
        Af, degf = _adjacency(inv[F], nw)
        sk = np.flatnonzero(skip & ~pinned)
        k_w = inv[sk]
        G[sk] = (Af[k_w] @ Gw) / np.maximum(degf[k_w], 1)[:, None]
        notes['fan_centres_moved'] = int((np.linalg.norm(G[sk], axis=1) > 1e-4).sum())
    folds = np.zeros(len(F), bool)
    for P in bases:
        for wgt in BOOT_FOLD_WEIGHTS:
            folds |= _turned(P, F, P + wgt * G) & ~_turned(V, F, P)
    notes['folds_first'] = folds_first
    full = own_need & (ramp > 0.99)
    dmin = [float(body.measure((P + G)[full])['d'].min()) * 1000 if full.any() else None for P in bases]
    d0 = body.measure(V[idx])['d'] * 1000
    notes.update({'status': 'ok', 'clear_mm': clear_mm, 'below_mm': below_mm, 'taper_mm': taper_mm, 'hop': hop, 'moved': int((move > 1e-4).sum()),
                  'moved_below_ring': int(((move > 1e-4) & ~above).sum()),
                  'move_mm_max': round(float(move.max()) * 1000, 1),
                  'move_mm_mean': round(float(move[move > 1e-4].mean()) * 1000, 1) if (move > 1e-4).any() else 0.0,
                  'inside_before': int((d0 < 0).sum()), 'deepest_before_mm': round(float(max(-d0.min(), 0.)), 1),
                  'min_clear_mm': [None if x is None else round(x, 2) for x in dmin],        # above the ramp at weight 1: [Amount 0, Amount 100]
                  'folds': int(folds.sum()), 'seconds': round(time.monotonic() - t0, 2)})
    return G, notes, above


def weight_curve(V, G, faces, body, samples=None, seed=0):
    """The inside curve of the faces `faces` ((k, 3) vertex indices) along a morph's weight: the format of layers.inside_curve ({depth_mm,
    curve, curves, p90_mm, garment_cm2, samples}; what tools/preview/v2/auto_amount.py reads), with the positions V + w G for w = 0, 0.05,
    ..., 1. None without area."""
    samples = CURVE_SAMPLES if samples is None else samples
    V = np.asarray(V, np.float64)
    T = np.asarray(faces)
    if not len(T):
        return None
    area = np.linalg.norm(np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]]), axis=1) / 2
    total = float(area.sum())
    if total < 1e-4:                                                   # under 1 cm2
        return None
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(T), size=samples, p=area / total)
    r1, r2 = np.sqrt(rng.random(samples)), rng.random(samples)
    w = np.stack([1 - r1, r1 * (1 - r2), r1 * r2], 1)
    S0 = np.einsum('kj,kjd->kd', w, V[T[pick]])
    SG = np.einsum('kj,kjd->kd', w, np.asarray(G, np.float64)[T[pick]])
    ts = np.linspace(0., 1., CURVE_STEPS)
    depth = -body.measure((S0[None] + ts[:, None, None] * SG[None]).reshape(-1, 3))['d'].reshape(CURVE_STEPS, samples) * 1000.0
    curves = {str(D): [round(float(x), 4) for x in (depth > D).mean(1)] for D in CURVE_DEPTHS_MM}
    p90 = [round(float(np.percentile(row[row > 0], 90)), 1) if (row > 0).any() else 0.0 for row in depth]
    return {'depth_mm': CURVE_DEPTH_MM, 'curve': curves[str(CURVE_DEPTH_MM)], 'curves': curves, 'p90_mm': p90,
            'garment_cm2': round(total * 1e4, 1), 'samples': int(samples)}


# ----------------------------------------------------------------------------------------------- the layer hook

def rig_bones(race, gd):
    """{bone name: (head, tail)} of the race's rig cache, or {} without it."""
    rp = gd.bf.BASE_CACHE / f'{race}_rig.npz'
    if not rp.is_file():
        return {}
    z = gd.load_npz(rp, {'bone_names': 'US', 'bone_head': 'f', 'bone_tail': 'f'})
    return {str(nm): (np.asarray(h, np.float64), np.asarray(t, np.float64)) for nm, h, t in zip(z['bone_names'], z['bone_head'], z['bone_tail'])}


def arm_chain(bones, side):
    """The joints elbow, wrist, hand end of the game arm `side` ((3, 3)), or None when the rig has no forearm.<s> / hand.<s>."""
    fore, hand = bones.get(f'forearm.{side}'), bones.get(f'hand.{side}')
    if fore is None or hand is None:
        return None
    return np.array([fore[0], hand[0], hand[1]])


def thigh_bone(bones, side):
    """(hip, knee) of the game leg `side`, or None when the rig has no thigh.<s>."""
    thigh = bones.get(f'thigh.{side}')
    return None if thigh is None else (thigh[0], thigh[1])


def _seam_vertices(lay, rings):
    """(pinned, skip) of a finished layer: the vertices on a seam ring (by position) and of the seam band / ring caps; the vertices only fan
    faces use (the centres of ring caps and end caps)."""
    n = len(lay.V)
    key = lambda P: [tuple(x) for x in np.round(np.asarray(P) * 1e7).astype(np.int64)]   # noqa: E731  (positions as the layer code compares them)
    rq = {k for R in rings for k in key(R['P'])}
    pinned = np.array([k in rq for k in key(lay.V)], bool) if rq else np.zeros(n, bool)
    prov = np.asarray(lay.prov)
    pinned[np.unique(lay.F[np.isin(prov, ['seamband', 'cap', 'skinfill'])])] = True
    fan = np.isin(prov, ['cap', 'endcap'])
    in_fan, in_other = np.zeros(n, bool), np.zeros(n, bool)
    in_fan[lay.F[fan].ravel()] = True
    in_other[lay.F[~fan].ravel()] = True
    return pinned, in_fan & ~in_other


def wants(module, slot_key):
    """The morph names layer `slot_key` of a module of kind `module` gets (the switches above)."""
    limb = slot_key.rsplit('.', 1)[0]
    out = []
    if module == 'right_gauntlet_boot' and GLOVE_SIZE and limb in GLOVE_LIMBS:
        out.append(GLOVE_MORPH)
    if BOOT_TOPS and ((module == 'right_gauntlet_boot' and limb in BOOT_LIMBS) or (module == 'outfit' and BOOT_TOP_OUTFITS and limb == 'lower_leg')):
        out.append(BOOT_TOP_MORPH)
    return out


def slot_morphs(module, slot_key, lay, U1, body, gd, race, rings):
    """({morph name: displacement per vertex}, {morph name: notes}) of one finished layer (before the back-face pass): 'glove_size' for an
    armour glove, 'boot_top' for an armour boot, ({}, {}) for every other layer. `rings` = the slot's seam rings (layers.rings_of on the output
    body). A morph that cannot be made (no rig bone, nothing to move, an error) is left out and says why in its notes; the layer itself
    is never the worse for it."""
    names = wants(module, slot_key)
    if not names:
        return {}, {}
    side = slot_key.rsplit('.', 1)[1]
    out, notes = {}, {}
    D = None if U1 is None else np.asarray(U1, np.float64) - np.asarray(lay.V, np.float64)
    try:
        bones = rig_bones(race, gd)
        pinned, skip = _seam_vertices(lay, rings)
    except Exception as error:  # noqa: BLE001
        return {}, {nm: {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]} for nm in names}
    for name in names:
        try:
            if name == GLOVE_MORPH:
                chain = arm_chain(bones, side)
                if chain is None:
                    notes[name] = {'status': 'skipped', 'reason': f'the rig has no forearm.{side} / hand.{side} bone'}
                    continue
                G, nt = radial_slim(lay.V, lay.F, D, body, chain, pinned, skip)
            else:
                bone = thigh_bone(bones, side)
                if bone is None or not rings:
                    notes[name] = {'status': 'skipped', 'reason': f'the rig has no thigh.{side} bone' if bone is None else 'the slot has no seam ring'}
                    continue
                ring = min(rings, key=lambda R: float(np.linalg.norm(R['c'] - bone[1])))        # the knee ring
                G, nt, above = boot_top_flare(lay.V, lay.F, D, body, bone[0], bone[1], ring['c'], pinned, skip, ring_P=ring['P'])
                if nt['status'] == 'ok' and nt['moved']:
                    # the Boot tops auto value: the garment above the ring (its own faces: no cap fans, no backing faces), at Amount 0
                    own = (np.asarray(lay.role) != gd.SKIN) & ~np.isin(np.asarray(lay.prov), ['cap', 'endcap', 'backing', 'seamband'])
                    nt['inside'] = weight_curve(lay.V, G, lay.F[own & above[lay.F].all(1)], body)
            notes[name] = nt
            if nt['status'] == 'ok' and nt['moved'] > 0:
                out[name] = G
            elif nt['status'] == 'ok':
                nt.update({'status': 'skipped', 'reason': 'nothing to move'})
        except Exception as error:  # noqa: BLE001  (an optional morph: reported, never the reason a layer is not built)
            notes[name] = {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}
    return out, notes


# ----------------------------------------------------------------------------------------------- knee size (plate sets with knee cops)

def _same_role_pieces(F, role, mask):
    """Connected pieces of the faces `mask` over shared edges between faces of ONE role (the positions' vertex indices as given): a label per
    face (-1 outside the mask)."""
    from scipy import sparse
    from scipy.sparse import csgraph
    idx = np.flatnonzero(mask)
    lab = np.full(len(F), -1, np.int64)
    if not len(idx):
        return lab
    E = np.sort(np.concatenate([F[idx][:, [0, 1]], F[idx][:, [1, 2]], F[idx][:, [2, 0]]]), axis=1)
    fi = np.tile(np.arange(len(idx)), 3)
    order = np.lexsort((E[:, 1], E[:, 0]))
    E, fi = E[order], fi[order]
    same = (E[1:] == E[:-1]).all(1)
    a, b = fi[:-1][same], fi[1:][same]
    keep = role[idx][a] == role[idx][b]
    G = sparse.coo_matrix((np.ones(int(keep.sum())), (a[keep], b[keep])), shape=(len(idx), len(idx)))
    lab[idx] = csgraph.connected_components(G, directed=False)[1]
    return lab


def knee_cop_faces(m, knees, skin):
    """The knee cops of a loaded body-armour module `m` (shell_slots.load_shell: `m.knee_cop` = 1 / 2 where the face's raw body part is
    knee_cop.r / .l, the base's knee band of a plate set with knee cops; AGENTS.md). `knees` = {side: the knee joint}. Per side the cop is the
    garment of the cop's colour role (the role with the most area among the garment faces of the band) connected to the band's faces of that
    role (it runs a little past the band at both ends), no further from the joint than KNEE_REACH x the band's own garment. Returns {side:
    bool per face of m} for the sides that have one, {} for a module without the label (every set without knee cops)."""
    flag = getattr(m, 'knee_cop', None)
    if flag is None or len(flag) != len(m.F) or not np.any(flag):
        return {}
    garm = np.asarray(m.role) != skin
    cen = m.V[m.F].mean(1)
    area = np.linalg.norm(np.cross(m.V[m.F[:, 1]] - m.V[m.F[:, 0]], m.V[m.F[:, 2]] - m.V[m.F[:, 0]]), axis=1) / 2
    out = {}
    for k, side in enumerate('rl', 1):
        band = (flag == k) & garm
        if side not in knees or band.sum() < KNEE_MIN_FACES:
            continue
        roles, inv = np.unique(np.asarray(m.role)[band], return_inverse=True)
        role = roles[int(np.argmax(np.bincount(inv.ravel(), weights=area[band])))]
        seed = band & (np.asarray(m.role) == role)
        dist = np.linalg.norm(cen - np.asarray(knees[side], np.float64), axis=1)
        near = garm & (np.asarray(m.role) == role) & (dist <= KNEE_REACH * float(dist[seed].max()))
        lab = _same_role_pieces(m.F, np.asarray(m.role), near)
        cop = near & np.isin(lab, np.unique(lab[seed]))
        if cop.sum() >= KNEE_MIN_FACES:
            out[side] = cop
    return out


def knee_cop_reference(m, cops, skin):
    """What the finished layer is matched against (`knee_cop_scale`): (the centres of every garment face of the module, 0 / 1 / 2 = not a cop /
    the right / the left cop per such face), or None without cops."""
    if not cops:
        return None
    garm = np.asarray(m.role) != skin
    side = np.zeros(len(m.F), np.int8)
    for k, sd in enumerate('rl', 1):
        if sd in cops:
            side[cops[sd]] = k
    return m.V[m.F[garm]].mean(1), side[garm]


def knee_cop_scale(lay, D, ref, knees, skin, pinned=None, scale=None):
    """(G (n, 3), notes): the displacement of the 'knee_cop' morph of a finished body-armour layer `lay` (the app's "Knee size" slider, user
    2026-12-05: "a separate scale control for the knee bits ... sometimes they don't overlap the boots parts properly"). At weight 1 each knee
    cop is `scale` (KNEE_SCALE) x its size about the knee joint `knees[side]`, the same in every direction: wider all round and longer over
    the boot top. `ref` = knee_cop_reference of the module the layer was cut from: a garment face of the layer is cop when the module face
    its centre is nearest to (within KNEE_MATCH_MM) is; the end-cap fan that closes a cop's open rim goes with it.
    A cop is one surface with the thigh plate (welded along its top edge), so the scale fades in: nothing at the vertices the cop shares with
    anything else (the thigh plate, skin, seam vertices `pinned`) and all of it one taper length from them along the cop (KNEE_TAPER_MM or
    1.5 x the border's own full move, whichever is more, at most KNEE_TAPER of the cop's length: the part that grows must not run over the
    part that stays); a cop that shares no vertex is scaled whole. Nothing else moves: no skin, no other garment.
    A face the move would turn over (at Amount 0 or 100, `D` = the Amount displacement or None) takes its corners' smallest share."""
    from scipy.spatial import cKDTree
    t0 = time.monotonic()
    scale = KNEE_SCALE if scale is None else scale
    V = np.asarray(lay.V, np.float64)
    F = np.asarray(lay.F)
    n = len(V)
    G = np.zeros((n, 3))
    notes = {'scale': scale, 'sides': {}}
    prov, role = np.asarray(lay.prov), np.asarray(lay.role)
    own = (role != skin) & ~np.isin(prov, ['cap', 'endcap', 'backing', 'seamband'])
    side_f = np.zeros(len(F), np.int8)
    if ref is not None and own.any() and len(ref[0]):
        d, j = cKDTree(ref[0]).query(V[F[own]].mean(1))
        side_f[np.flatnonzero(own)] = np.where(d <= KNEE_MATCH_MM / 1000, ref[1][j], 0)
    inv, nw = _weld(V)
    WF = inv[F]
    pin_w = np.zeros(nw, bool)
    if pinned is not None:
        pin_w[inv[np.asarray(pinned, bool)]] = True
    bases = _bases(V, D)
    cop_all = np.zeros(len(F), bool)
    for k, side in enumerate('rl', 1):
        cop = side_f == k
        if side not in knees or cop.sum() < KNEE_MIN_FACES:
            continue
        c = np.asarray(knees[side], np.float64)
        for _ in range(3):                                            # the fan that closes the cop's open rim (two corners on the cop, the centre its own)
            on = np.zeros(nw, bool)
            on[WF[cop].ravel()] = True
            fan = (prov == 'endcap') & ~cop & (on[WF].sum(1) >= 2)
            if not fan.any():
                break
            cop |= fan
        on = np.zeros(nw, bool)
        on[WF[cop].ravel()] = True
        other = np.zeros(nw, bool)
        other[WF[~cop].ravel()] = True
        border = on & (other | pin_w)
        # the distance from the border along the cop (welded positions)
        if border.any():
            P = np.zeros((nw, 3))
            P[inv] = V
            dist = _graph_distance(P, WF[cop], np.flatnonzero(border))
            ext = P[on] - c
            length = float(np.ptp(ext @ _main_axis(ext))) if on.sum() > 2 else 0.
            # wide enough that the scaled part does not run over the part that stays: the steepest step of the fade (1.5 / taper) times the
            # full move of the border's furthest vertex stays under 1
            reach = float(np.linalg.norm(P[border] - c, axis=1).max())
            taper = min(max(KNEE_TAPER_MM / 1000, 1.5 * (scale - 1.) * reach), KNEE_TAPER * length)
            ww = np.where(on, _smoothstep(np.where(np.isfinite(dist), dist, 1e3) / max(taper, 1e-6)), 0.)
            ww[border] = 0.
        else:
            taper = 0.
            ww = on.astype(float)
        w = ww[inv]
        # folds: a face the move turns over takes its corners' smallest share (one share over a face is a plain scaling about the joint)
        R = (scale - 1.) * (V - c)
        folds_first = None
        T = F[cop]
        for it in range(FOLD_ROUNDS + 1):
            bad = np.zeros(len(T), bool)
            for P_ in bases:
                for t in (0.5, 1.):
                    bad |= _turned(P_, T, P_ + t * w[:, None] * R) & ~_turned(V, T, P_)
            if folds_first is None:
                folds_first = int(bad.sum())
            if not bad.any() or it == FOLD_ROUNDS:
                break
            low = np.full(n, np.inf)
            np.minimum.at(low, T[bad].ravel(), np.repeat(w[T[bad]].min(1), 3))
            w = np.minimum(w, _welded(low, inv, nw, 'min')[inv])
        Gs = w[:, None] * R
        G += Gs
        cop_all |= cop
        mv = np.linalg.norm(Gs, axis=1)
        notes['sides'][side] = {'faces': int(cop.sum()), 'end_cap_faces': int((cop & (prov == 'endcap')).sum()), 'vertices': int(on[inv].sum()),
                                'shared_vertices': int(border.sum()), 'welded': bool(border.any()), 'taper_mm': round(taper * 1000, 1),
                                'full_vertices': int((w > 0.999).sum()), 'moved': int((mv > 1e-4).sum()),
                                'move_mm_max': round(float(mv.max()) * 1000, 1), 'folds': {'first': folds_first, 'left': int(bad.sum())}}
    moved = int((np.linalg.norm(G, axis=1) > 1e-4).sum())
    # nothing but the cops' own vertices moves: a vertex any face outside the cops uses stays (checked, not assumed)
    stay = np.zeros(nw, bool)
    stay[WF[~cop_all].ravel()] = True
    notes['others_moved'] = int((stay[inv] & (np.linalg.norm(G, axis=1) > 1e-9)).sum())
    G[stay[inv]] = 0.
    notes.update({'status': 'ok' if moved else 'skipped', 'moved': moved, 'seconds': round(time.monotonic() - t0, 2)}
                 | ({} if moved else {'reason': 'no knee cop found in the layer'}))
    return G, notes


def _main_axis(X):
    """The unit direction a point cloud is longest along."""
    X = np.asarray(X, np.float64)
    return np.linalg.eigh(np.cov((X - X.mean(0)).T))[1][:, -1]


def knee_joints(bones):
    """{side: the knee joint (the tail of the rig's thigh.<s>)} for the sides the rig has."""
    return {s: np.asarray(thigh_bone(bones, s)[1], np.float64) for s in 'rl' if thigh_bone(bones, s) is not None}


def knee_cop_prepare(m, gd, race):
    """The Knee size reference of a body-armour module just before its torso layer is cut (after the leg centring: the positions the layer
    keeps): {'ref', 'knees', 'faces': {side: n}} or None (a set without knee cops, a race without legs / thigh bones, KNEE_SIZE off). Never
    raises: the layer is built without the morph."""
    if not KNEE_SIZE:
        return None
    try:
        knees = knee_joints(rig_bones(race, gd))
        cops = knee_cop_faces(m, knees, gd.SKIN) if knees else {}
        if not cops:
            return None
        return {'ref': knee_cop_reference(m, cops, gd.SKIN), 'knees': knees, 'faces': {s: int(c.sum()) for s, c in cops.items()}}
    except Exception as error:  # noqa: BLE001
        return {'error': f'{type(error).__name__}: {error}'[:300]}


def knee_cop_morph(lay, U1, gd, rings, prep):
    """({'knee_cop': displacement} or {}, {'knee_cop': notes}) of the finished torso layer of a module with knee cops (`prep` =
    knee_cop_prepare; before the back-face pass). An optional morph: what cannot be made is left out with its reason."""
    if prep.get('error'):
        return {}, {KNEE_MORPH: {'status': 'skipped', 'reason': prep['error']}}
    try:
        D = None if U1 is None else np.asarray(U1, np.float64) - np.asarray(lay.V, np.float64)
        pinned, _skip = _seam_vertices(lay, rings)
        G, nt = knee_cop_scale(lay, D, prep['ref'], prep['knees'], gd.SKIN, pinned)
        nt['module_faces'] = prep['faces']
        return ({KNEE_MORPH: G} if nt['status'] == 'ok' else {}), {KNEE_MORPH: nt}
    except Exception as error:  # noqa: BLE001  (an optional morph: reported, never the reason a layer is not built)
        return {}, {KNEE_MORPH: {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}}
