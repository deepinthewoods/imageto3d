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
import heapq
import time

import numpy as np

GLOVE_MORPH = 'glove_size'
HAND_SHAPE_MORPH = 'hand_shape'
BOOT_TOP_MORPH = 'boot_top'
BOOT_TOP_FIT_MORPH = 'boot_top_fit'
KNEE_MORPH = 'knee_cop'
SHOE_FIT_MORPH = 'shoe_fit'
SHOE_HEIGHT_MORPH = 'shoe_height'
TOE_POINT_MORPH = 'toe_point'
SOLE_LEVEL_MORPH = 'sole_level'
SHOE_PITCH_MORPH = 'shoe_pitch'
SHOE_MORPHS = (SHOE_FIT_MORPH, SHOE_HEIGHT_MORPH, TOE_POINT_MORPH, SOLE_LEVEL_MORPH, SHOE_PITCH_MORPH)
MORPHS = (GLOVE_MORPH, HAND_SHAPE_MORPH, BOOT_TOP_MORPH, BOOT_TOP_FIT_MORPH, KNEE_MORPH) + SHOE_MORPHS
GLOVE_LIMBS = ('lower_arm', 'lower_arm_handfit')
BOOT_LIMBS = ('lower_leg', 'lower_leg_footfit')
SHOE_FIT_LIMBS = ('foot', 'lower_leg', 'lower_leg_footfit')
GLOVE_SIZE = True            # False: no 'glove_size' target
HAND_SHAPE = True            # False: no 'hand_shape' hand-conformance target (user 2026-12-14, like toe_point for glove hands)
BOOT_TOPS = True             # False: no 'boot_top' target
BOOT_TOP_FIT = True          # False: no 'boot_top_fit' localized face-clearing target (user 2026-12-19)
BOOT_TOP_OUTFITS = True      # an outfit's knee-join shoes (lower_leg.r/.l) get 'boot_top' too (user 2026-12-05: "turn it on for outfits too")
BOOT_SIZE = False            # (not built: a size morph for boots, see the module doc)
KNEE_SIZE = True             # False: no 'knee_cop' target
SHOE_FIT = True              # False: no 'shoe_fit' horizontal (length + width) foot-fit target (user 2026-12-12, XY-only 2026-12-13)
SHOE_HEIGHT = True           # False: no 'shoe_height' vertical instep/top height target (user 2026-12-13)
TOE_POINT = True             # False: no 'toe_point' forefoot shape & pointiness target (user 2026-12-13)
SOLE_LEVEL = True            # False: no 'sole_level' bottom-of-shoe vertical shift target (user 2026-12-13)
SHOE_PITCH = True            # False: no 'shoe_pitch' foot pitch rotation target (user 2026-12-13)
HAND_SHAPE_CLEAR_MM = 5.0    # clearance kept around the game hand envelope at weight 1
HAND_SHAPE_MAX_LEN_MM = 45.0 # cap on fingertip length adjustment
HAND_SHAPE_SLICES = 13       # longitudinal stations along the game hand for width/thickness conformance
GLOVE_MAX_SLIM = 0.55        # cap on uniform cross-section slim share (preserves glove silhouette)
GLOVE_STATIONS = 14          # axial stations along the arm+hand chain for smooth cross-section slimming
SHOE_FIT_CLEAR_MM = 8.0      # weight 1 clears the game foot horizontally by this much ONLY in the directions needed (toe, heel, sides)
SHOE_FIT_MAX_END_MM = 150.0  # cap on lengthwise toe / heel directional stretch
SHOE_FIT_MAX_PUSH_MM = 35.0  # cap on horizontal Stage 2 local residual polish after Stage 1 cage fit
SHOE_FIT_FACE_MM = 3.0       # minimum clearance for foot-zone face samples (centroid + edge midpoints)
SHOE_FIT_TAPER_MM = 25.0     # fade to 0 at pinned seam vertices along the layer graph
SHOE_FIT_SMOOTH = 3          # light smoothing rounds for Stage 2 residual push
SHOE_FIT_FACE_ROUNDS = 3     # face-clearance lift rounds in Stage 2
SHOE_FIT_SLICES = 9          # longitudinal stations from heel to toe for lateral envelope fit
SHOE_HEIGHT_MIN_MM = 40.0    # minimum vertical instep range (+/-40 mm on thick instep; more if base foot instep needs more)
TOE_POINT_CLEAR_MM = 7.0     # lateral / dorsal clearance kept around the game forefoot (even at a sharp tip: >= 14 mm across)
TOE_POINT_PROW_MM = 22.0     # max extra center-tip forward nose on pointy base feet (scaled by base foot pointiness, 0 on wide feet)
TOE_POINT_SLICES = 13        # longitudinal stations for matching the base forefoot silhouette
SOLE_LEVEL_MM = 45.0         # uniform bottom-of-shoe vertical range (+45 mm up at +100, -45 mm down at -100)
SOLE_LEVEL_SLICES = 11       # longitudinal stations for sole bottom / top profiling
SHOE_PITCH_DEG = 20.0        # weight +1 / -1 rotation (degrees) around the ankle pivot (+/-20 deg)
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
GLOVE_SMOOTH = 8             # rounds of neighbour averaging of the share (smoothly blends around tight spots without dents)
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
BOOT_FIT_CLEAR_MM = 4.0      # weight 1 (slider 50%) puts every poking boot-top face sample this far outside the base body
BOOT_FIT_BELOW_MM = 40.0     # check garment faces touching a vertex from this far below the lowest knee ring vertex upwards (clean faces move 0)
BOOT_FIT_MAX_MM = 45.0       # per-vertex radial push cap at weight 1 (slider 50%; slider 100% = 2x)
BOOT_FIT_DEEP_MM = 45.0      # ignore hidden interior lining deeper than this inside the body
BOOT_FIT_SLOPE = 0.60        # geodesic Lipschitz falloff along welded garment edges (prevents spikes on dense studs/bevels while keeping clean parts at 0)
BOOT_FIT_SPREAD_BELOW_MM = 140.0  # lower limit for local Lipschitz / fold-lift transition below the knee ring (never drags the foot)
BOOT_FIT_FACE_ROUNDS = 8
BOOT_FIT_FOLD_LIFT = 8
_FACE_B_FIT = np.array([
    [1., 0., 0.], [0., 1., 0.], [0., 0., 1.],
    [.5, .5, 0.], [0., .5, .5], [.5, 0., .5],
    [1 / 3, 1 / 3, 1 / 3],
    [2 / 3, 1 / 6, 1 / 6], [1 / 6, 2 / 3, 1 / 6], [1 / 6, 1 / 6, 2 / 3],
], dtype=np.float64)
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


def chain_closest(P, chain, return_s=False):
    """The closest point of the bone chain `chain` ((k, 3) joints, k >= 2) to every point of P, the first and the last bone going on as
    straight lines past their outer joints (so the direction to the chain is always across a bone, except in the wedge at an inner joint).
    With `return_s=True`, also returns each point's cumulative arc-length `s` along the chain."""
    P = np.asarray(P, np.float64)
    chain = np.asarray(chain, np.float64)
    best = np.full(len(P), np.inf)
    out = np.zeros((len(P), 3))
    s_out = np.zeros(len(P))
    last = len(chain) - 2
    s_acc = 0.0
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
        s_out[take] = s_acc + t[take]
        s_acc += L
    return (out, s_out) if return_s else out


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
    C_bone, s_chain = chain_closest(V, chain, return_s=True)
    R = C_bone - V                                                     # the whole way to the bone
    rad = np.linalg.norm(R, axis=1)
    dirn = R / np.maximum(rad, 1e-12)[:, None]
    fixed = pinned | skip
    own = ~fixed & (rad > GLOVE_AXIS_MIN_MM / 1000)                    # vertices with a line of their own
    idx = np.flatnonzero(own)
    tmax = GLOVE_CAP * rad[idx]
    t = np.full(len(idx), np.inf)
    free = np.ones(len(idx), bool)
    d_start_min = np.full(len(idx), np.inf)
    for P in _bases(V, D):
        d_start_min = np.minimum(d_start_min, body.measure(P[idx])['d'])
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
    cap_w = np.where(known_w, lim_w, GLOVE_CAP)
    # Smooth cross-section axial slimming (user 2026-12-14): compute a uniform safe radial slim share at each axial station along the arm+hand
    # chain so every vertex around a ring shrinks proportionally instead of leaving individual vertices pinned at 0 while neighbours collapse.
    s_w = _welded(s_chain, inv, nw, 'mean')
    mov_w = _welded((~fixed).astype(float), inv, nw, 'min') > 0.5
    d_start_all = np.full(n, -1.0)
    d_start_all[idx] = d_start_min
    d_start_w = _welded(d_start_all, inv, nw, 'min')
    # Reference pool: movable vertices that start outside the body with a valid positive stop
    ref_w = mov_w & known_w & (lim_w > 0.01) & (d_start_w >= clear * 0.5)
    if ref_w.sum() >= 6:
        s_lo, s_hi = float(np.percentile(s_w[mov_w], 2)), float(np.percentile(s_w[mov_w], 98))
        span_s = max(s_hi - s_lo, 0.04)
        K = GLOVE_STATIONS
        s_grid = np.linspace(s_lo, s_hi, K)
        bw = 0.14 * span_s
        med_all = float(np.clip(np.percentile(lim_w[ref_w], 35), 0.0, GLOVE_MAX_SLIM))
        phi_st = np.full(K, med_all)
        for k, sk_pos in enumerate(s_grid):
            m = ref_w & (np.abs(s_w - sk_pos) <= bw)
            if m.sum() >= 4:
                phi_st[k] = float(np.clip(np.percentile(lim_w[m], 35), 0.0, GLOVE_MAX_SLIM))
        for _ in range(4):
            phi_st[1:-1] = 0.25 * phi_st[:-2] + 0.5 * phi_st[1:-1] + 0.25 * phi_st[2:]
        phi = np.interp(s_w, s_grid, phi_st)
    else:
        phi = np.where(known_w, np.minimum(lim_w, GLOVE_MAX_SLIM), float(np.clip(np.median(lim_w[known_w & (lim_w > 0)]), 0.0, GLOVE_MAX_SLIM)))
    # the seam taper, along the layer
    if pinned.any() and taper_mm > 0:
        dist = _graph_distance(V, F, np.flatnonzero(pinned))
        w = _smoothstep(np.where(np.isfinite(dist), dist, 1e3) / (taper_mm / 1000))
        taper_w = _welded(np.where(pinned, 0., w), inv, nw, 'min')
        cap_w = cap_w * taper_w
        phi = phi * taper_w
        notes['taper_vertices'] = int((w < 1).sum())
    # Clamp smoothly to per-vertex clearance cap and blend across neighbours so no single vertex stays frozen while neighbours collapse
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
    moved_m = mv > 1e-4
    dmin = [float(body.measure(P[mv > 1e-6] + G[mv > 1e-6])['d'].min()) * 1000 if (mv > 1e-6).any() else None for P in bases]
    # Geometric Auto for Slim gloves (user 2026-12-14): target a neat ~10 mm median clearance off the arm/hand (calibrated against Completed 48-66%)
    auto_glove = 0
    if moved_m.any():
        d0_m = body.measure(V[moved_m])['d'] * 1000
        d1_m = body.measure((V + G)[moved_m])['d'] * 1000
        med0, med1 = float(np.median(d0_m)), float(np.median(d1_m))
        if med0 > 10.0 and (med0 - med1) > 1.0:
            auto_glove = int(round(float(np.clip((med0 - 10.0) / (med0 - med1) * 100.0, 0.0, 65.0))))
    notes.update({'status': 'ok', 'clear_mm': clear_mm, 'moved': int(moved_m.sum()), 'move_mm_max': round(float(mv.max()) * 1000, 1),
                  'move_mm_mean': round(float(mv[moved_m].mean()) * 1000, 1) if moved_m.any() else 0.0,
                  'share_max': round(float(phi_v.max()), 3), 'share_mean': round(float(phi_v[moved_m].mean()), 3) if moved_m.any() else 0.0,
                  'min_clear_mm': [None if x is None else round(x, 2) for x in dmin],        # of the moved vertices at weight 1: [Amount 0, Amount 100]
                  'auto': auto_glove,
                  'seconds': round(time.monotonic() - t0, 2)})
    return G, notes


def _hand_context(V, F, role, prov, body, side, bones, gd, pinned=None, skip=None):
    """Shared local hand coordinate frame, dense base-hand point cloud, hand-zone mask and welded graph for `hand_shape_morph`."""
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    n = len(V)
    pn = body.part_names
    hd_name = f'hand.{side}'
    if hd_name not in pn:
        return None, f'the body has no {hd_name} part'
    hd_id = pn.index(hd_name)
    hd_faces = body.F[body.part == hd_id]
    if len(hd_faces) < 4:
        return None, f'{hd_name} has too few faces'
    hd_pts = _sample_tris(body.V, hd_faces, steps=5)

    chain = arm_chain(bones, side)
    if chain is not None and len(chain) >= 3:
        wrist = np.asarray(chain[1], np.float64)
        tip = np.asarray(chain[2], np.float64)
        fwd = tip - wrist
    else:
        fa_name = f'forearm_stretch.{side}'
        if fa_name in pn and (body.part == pn.index(fa_name)).any():
            vs_fa = set(body.F[body.part == pn.index(fa_name)].ravel().tolist())
            vs_hd = set(hd_faces.ravel().tolist())
            wrist = np.asarray(gd._joint(body, vs_fa, vs_hd), np.float64)
        else:
            wrist = hd_pts.mean(0)
        fwd = hd_pts.mean(0) - wrist
    fn = float(np.linalg.norm(fwd))
    if fn < 1e-6:
        return None, f'degenerate hand axis on {hd_name}'
    fwd = fwd / fn

    rel_b = hd_pts - wrist
    bf = rel_b @ fwd
    perp = rel_b - np.outer(bf, fwd)
    # Principal axes perpendicular to fwd: lat = palm width (largest variance), thick = palm thickness (smallest non-zero variance)
    cov = (perp.T @ perp) / max(len(perp), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    # Drop the axis parallel to fwd (smallest abs dot with perpendicular space)
    dots = np.abs(eigvecs.T @ fwd)
    perp_idx = np.argsort(dots)[:2]
    # Order by eigenvalue descending -> lat (wider), thick (thinner)
    order = perp_idx[np.argsort(eigvals[perp_idx])[::-1]]
    lat = eigvecs[:, order[0]]
    lat = lat - np.dot(lat, fwd) * fwd
    lat /= max(float(np.linalg.norm(lat)), 1e-12)
    thick = np.cross(fwd, lat)
    thick /= max(float(np.linalg.norm(thick)), 1e-12)

    bw_b = rel_b @ lat
    bt_b = rel_b @ thick
    f_lo_b, f_hi_b = float(bf.min()), float(bf.max())
    hand_len = max(f_hi_b - f_lo_b, 0.04)

    inv, nw = _weld(V)
    pin = np.zeros(n, bool) if pinned is None else np.asarray(pinned, bool).copy()
    sk = np.zeros(n, bool) if skip is None else np.asarray(skip, bool).copy()
    role_a = np.asarray(role)
    prov_a = np.asarray(prov)
    garm_f = (role_a != gd.SKIN) & ~np.isin(prov_a, ['cap', 'endcap', 'backing', 'seamband'])
    if not garm_f.any():
        return None, 'no movable glove garment'
    garm_v = np.zeros(n, bool)
    garm_v[F[garm_f].ravel()] = True
    non_cap_f = ~np.isin(prov_a, ['cap', 'endcap', 'seamband'])
    mesh_v = np.zeros(n, bool)
    if non_cap_f.any():
        mesh_v[F[non_cap_f].ravel()] = True
    movable = mesh_v & ~pin & ~sk
    if not (garm_v & movable).any():
        return None, 'no movable glove garment'

    rel_v = V - wrist
    vf = rel_v @ fwd
    vw = rel_v @ lat
    vt = rel_v @ thick
    # Zone ramps smoothly across the wrist into the hand so forearm & elbow seam stay untouched
    w_f = _smoothstep((vf - (f_lo_b - 0.12 * hand_len)) / max(0.32 * hand_len, 0.025))
    if pin.any():
        dist_pin = _graph_distance(V, F, np.flatnonzero(pin))
        w_seam = _smoothstep(np.where(np.isfinite(dist_pin), dist_pin, 1e3) / (SHOE_FIT_TAPER_MM / 1000))
    else:
        w_seam = np.ones(n)
    zone = np.where(movable, w_f * w_seam, 0.0)
    in_hand = movable & (w_f > 0.35)
    if in_hand.sum() < 6:
        return None, 'too few vertices in hand zone'
    meas_v = (garm_v & in_hand) if (garm_v & in_hand).sum() >= 6 else in_hand
    return dict(V=V, F=F, n=n, wrist=wrist, fwd=fwd, lat=lat, thick=thick,
                bf=bf, bw=bw_b, bt=bt_b, f_lo_b=f_lo_b, f_hi_b=f_hi_b, hand_len=hand_len,
                inv=inv, nw=nw, pin=pin, sk=sk, garm_v=garm_v, movable=movable,
                zone=zone, in_hand=in_hand, meas_v=meas_v, vf=vf, vw=vw, vt=vt), None


def hand_shape_morph(V, F, role, prov, D, body, side, bones, gd, pinned=None, skip=None):
    """Hand-conformance morph for armour gloves ('hand_shape', user 2026-12-14, like toe_point for feet): conforms the glove's hand/fingers
    envelope (length, palm breadth, and palm thickness along wrist->fingertip stations) smoothly to the race's base game hand while keeping the
    forearm and elbow seam untouched."""
    t0 = time.monotonic()
    ctx, reason = _hand_context(V, F, role, prov, body, side, bones, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F, n = ctx['V'], ctx['F'], ctx['n']
    fwd, lat, thick = ctx['fwd'], ctx['lat'], ctx['thick']
    bf, bw_b, bt_b = ctx['bf'], ctx['bw'], ctx['bt']
    f_lo_b, f_hi_b, hand_len = ctx['f_lo_b'], ctx['f_hi_b'], ctx['hand_len']
    inv, nw, pin, sk = ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    zone, in_hand, meas_v = ctx['zone'], ctx['in_hand'], ctx['meas_v']
    vf, vw, vt = ctx['vf'], ctx['vw'], ctx['vt']

    clear = HAND_SHAPE_CLEAR_MM / 1000
    K = HAND_SHAPE_SLICES
    s_grid = np.linspace(0.0, 1.0, K)
    f_grid = f_lo_b + s_grid * hand_len
    bw = 0.08 * hand_len
    bw_min, bw_max = np.zeros(K), np.zeros(K)
    bt_min, bt_max = np.zeros(K), np.zeros(K)
    for k, fk in enumerate(f_grid):
        mb = np.abs(bf - fk) <= bw
        if not mb.any():
            mb = np.argsort(np.abs(bf - fk))[:6]
        bw_min[k], bw_max[k] = float(bw_b[mb].min()) - clear, float(bw_b[mb].max()) + clear
        bt_min[k], bt_max[k] = float(bt_b[mb].min()) - clear, float(bt_b[mb].max()) + clear
    for arr in (bw_min, bw_max, bt_min, bt_max):
        arr[1:-1] = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]

    # Current glove hand bounds
    f_g_lo = float(np.percentile(vf[meas_v], 2))
    f_g_hi = float(np.percentile(vf[meas_v], 98))
    span_g = max(f_g_hi - f_g_lo, 0.04)
    idx_h = np.flatnonzero(in_hand)
    f_sgrid = np.linspace(f_g_lo, f_g_hi, K)
    sw_min, sw_max = np.zeros(K), np.zeros(K)
    st_min, st_max = np.zeros(K), np.zeros(K)
    bw_s = 0.14 * span_g
    for k, fk in enumerate(f_sgrid):
        ms = in_hand & (np.abs(vf - fk) <= bw_s)
        if ms.sum() < 4:
            ms = np.zeros(n, bool)
            ms[idx_h[np.argsort(np.abs(vf[idx_h] - fk))[:6]]] = True
        p_lo, p_hi = (2, 98) if ms.sum() < 24 else (4, 96)
        sw_min[k], sw_max[k] = float(np.percentile(vw[ms], p_lo)), float(np.percentile(vw[ms], p_hi))
        st_min[k], st_max[k] = float(np.percentile(vt[ms], p_lo)), float(np.percentile(vt[ms], p_hi))
    for arr in (sw_min, sw_max, st_min, st_max):
        for _ in range(2):
            arr[1:-1] = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]

    s_wmin, s_wmax = np.interp(vf, f_sgrid, sw_min), np.interp(vf, f_sgrid, sw_max)
    s_tmin, s_tmax = np.interp(vf, f_sgrid, st_min), np.interp(vf, f_sgrid, st_max)
    u_w = np.clip((vw - s_wmin) / np.maximum(s_wmax - s_wmin, 0.015), 0.0, 1.0)
    u_t = np.clip((vt - s_tmin) / np.maximum(s_tmax - s_tmin, 0.012), 0.0, 1.0)

    # Lengthwise conformance at the fingertips (gentle, capped)
    max_len = HAND_SHAPE_MAX_LEN_MM / 1000
    d_tip = float(np.clip((f_hi_b + clear) - f_g_hi, -max_len, max_len))
    u_tip = _smoothstep((vf - f_g_lo) / max(span_g, 0.03))
    df = zone * u_tip * d_tip
    vf1 = vf + df

    # Cross-section breadth & thickness conformance to the base hand envelope
    s_v = np.clip((vf1 - f_lo_b) / hand_len, 0.0, 1.0)
    tgt_w = np.interp(s_v, s_grid, bw_min) + u_w * (np.interp(s_v, s_grid, bw_max) - np.interp(s_v, s_grid, bw_min))
    tgt_t = np.interp(s_v, s_grid, bt_min) + u_t * (np.interp(s_v, s_grid, bt_max) - np.interp(s_v, s_grid, bt_min))
    dw = zone * (tgt_w - vw)
    dt = zone * (tgt_t - vt)

    G = df[:, None] * fwd[None] + dw[:, None] * lat[None] + dt[:, None] * thick[None]
    G, folds_first, folds = _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk)
    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    # Geometric Auto: conform oversized/boxy glove hands (0..70% based on excess breadth/thickness vs base hand; recalibrated 2026-12-15)
    excess_w = max(0.0, float(np.median((sw_max - sw_min) - (bw_max - bw_min))) * 1000)
    excess_t = max(0.0, float(np.median((st_max - st_min) - (bt_max - bt_min))) * 1000)
    excess = max(excess_w, excess_t, abs(d_tip) * 1000 * 0.5)
    auto_hs = int(round(float(np.clip((excess - 3.0) * 2.4, 0.0, 70.0)))) if moved else 0
    notes = {'status': 'ok', 'd_tip_mm': round(d_tip * 1000, 1),
             'excess_w_mm': round(excess_w, 1), 'excess_t_mm': round(excess_t, 1),
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'folds_first': folds_first, 'folds': folds,
             'auto': auto_hs,
             'seconds': round(time.monotonic() - t0, 2)}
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


def _lipschitz_spread(mw, V_w, F_w, movable_w, slope):
    """Strictly local geodesic Lipschitz relaxation along welded edges: mw[v] >= mw[u] - slope * ||V_w[u] - V_w[v]||.
    Prevents needle spikes on dense studs/bevels next to a poking face while leaving clean vertices (> move/slope away) at 0."""
    nw = len(mw)
    if not len(F_w) or slope <= 0:
        return mw.copy()
    E = np.unique(np.sort(np.concatenate([F_w[:, [0, 1]], F_w[:, [1, 2]], F_w[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    if not len(E):
        return mw.copy()
    el = np.linalg.norm(V_w[E[:, 0]] - V_w[E[:, 1]], axis=1)
    adj = [[] for _ in range(nw)]
    for (a, b), d in zip(E, el):
        if movable_w[b]:
            adj[a].append((b, float(d)))
        if movable_w[a]:
            adj[b].append((a, float(d)))
    out = mw.copy()
    pq = [(-float(out[i]), i) for i in np.flatnonzero(out > 1e-6)]
    heapq.heapify(pq)
    while pq:
        neg_val, u = heapq.heappop(pq)
        val = -neg_val
        if val < out[u] - 1e-9:
            continue
        for v, d in adj[u]:
            nv = val - slope * d
            if nv > out[v] + 1e-6:
                out[v] = nv
                heapq.heappush(pq, (-nv, v))
    return out


def boot_top_fit_morph(V, F, role, prov, D, body, hip, knee, ring_c, pinned=None, skip=None,
                       clear_mm=BOOT_FIT_CLEAR_MM, below_mm=BOOT_FIT_BELOW_MM, max_mm=BOOT_FIT_MAX_MM,
                       deep_mm=BOOT_FIT_DEEP_MM, slope=BOOT_FIT_SLOPE, ring_P=None, skin_role='skin'):
    """Localized face-aware clearance morph for above-knee boots ('boot_top_fit', user 2026-12-19):
    Unlike `boot_top_flare` (which flares the whole upper shaft uniformly), pushes ONLY the garment vertices/faces around
    and above the knee that actually poke through the base game body straight away from the thigh bone axis, using 10-point
    barycentric face sampling so low-poly triangle chords clear the curved thigh at weight 1 (slider 50%; slider 100% = 2x).
    Clean non-poking parts of the boot stay at 0; geodesic Lipschitz falloff keeps adjacent studs/bevels spike-free."""
    t0 = time.monotonic()
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    n = len(V)
    pinned = np.zeros(n, bool) if pinned is None else np.asarray(pinned, bool)
    skip = np.zeros(n, bool) if skip is None else np.asarray(skip, bool)
    hip, knee, ring_c = (np.asarray(x, np.float64) for x in (hip, knee, ring_c))
    u = (hip - knee) / max(float(np.linalg.norm(hip - knee)), 1e-12)
    Rv = (V - knee) - np.outer((V - knee) @ u, u)
    rad = np.linalg.norm(Rv, axis=1)
    dirn = Rv / np.maximum(rad, 1e-12)[:, None]

    nrm, low = u, 0.0
    if ring_P is not None and len(ring_P) >= 3:
        Q = np.asarray(ring_P, np.float64) - ring_c
        nrm = np.linalg.eigh(np.cov(Q.T))[1][:, 0]
        if nrm @ u < 0:
            nrm = -nrm
        if nrm @ u < 0.5:
            nrm = u
        low = min(float((Q @ nrm).min()), 0.0)
    h = (V - ring_c) @ nrm
    above = h > 0
    hr = h - low

    role_a = np.asarray(role)
    prov_a = np.asarray(prov)
    own_f = (role_a != skin_role) & ~np.isin(prov_a, ['cap', 'endcap', 'backing', 'seamband', 'skinfill'])
    inv, nw = _weld(V)
    V_w = np.stack([_welded(V[:, k], inv, nw) for k in range(3)], axis=1)

    own_v = np.zeros(n, bool)
    if own_f.any():
        own_v[F[own_f].ravel()] = True
    own_v = (_welded(own_v.astype(float), inv, nw, 'max') > 0)[inv]
    movable_all = ~pinned & ~skip & (rad > BOOT_AXIS_MIN_MM / 1000.0) & own_v
    if not (movable_all & above).any():
        return np.zeros((n, 3)), {'status': 'skipped', 'reason': 'no boot vertex above the knee ring'}

    in_zone = hr >= -(below_mm / 1000.0)
    target_f = own_f & in_zone[F].any(1)
    if not target_f.any():
        return np.zeros((n, 3)), {'status': 'skipped', 'reason': 'no boot garment face in knee zone'}

    T_all = F[target_f]
    fn = np.cross(V[T_all[:, 1]] - V[T_all[:, 0]], V[T_all[:, 2]] - V[T_all[:, 0]])
    fn_u = fn / np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    fc_dir = dirn[T_all].mean(axis=1)
    fc_dir /= np.maximum(np.linalg.norm(fc_dir, axis=1, keepdims=True), 1e-12)
    inward_f = (fn_u * fc_dir).sum(axis=1) < -0.55

    in_target = np.zeros(n, bool)
    in_target[T_all.ravel()] = True
    in_target = (_welded(in_target.astype(float), inv, nw, 'max') > 0)[inv]
    movable_spread = movable_all & (hr >= -(BOOT_FIT_SPREAD_BELOW_MM / 1000.0))

    bases = _bases(V, D)
    clear = clear_mm / 1000.0
    max_m = max_mm / 1000.0
    deep_m = deep_mm / 1000.0
    m = np.zeros(n, np.float64)

    # 1. Direct radial vertex trace-out ONLY for vertices of target_f currently inside clear_mm
    idx = np.flatnonzero(in_target & movable_all)
    need = np.zeros(len(idx), np.float64)
    for P in bases:
        d0 = body.measure(P[idx])['d']
        ins = (d0 < clear) & (d0 >= -deep_m)
        if ins.any():
            sub = idx[ins]
            ta, ra = _trace_out(body, P[sub], dirn[sub], max_m, clear)
            need[ins] = np.maximum(need[ins], np.where(ra, ta, 0.0))
    m[idx] = need
    m = _welded(m, inv, nw, 'max')[inv]

    # 2. Bounded barycentric face-chord clearance ONLY on poking outer faces of target_f
    d0_base = np.full((len(T_all), len(_FACE_B_FIT)), np.inf)
    for P in bases:
        Sp = np.einsum('sj,fjd->fsd', _FACE_B_FIT, P[T_all]).reshape(-1, 3)
        d0_base = np.minimum(d0_base, body.measure(Sp)['d'].reshape(len(T_all), len(_FACE_B_FIT)))
    keep_f = ~(inward_f & (d0_base.min(axis=1) < -0.005))
    T = T_all[keep_f]
    d0_T = d0_base[keep_f]
    valid_s = d0_T >= -deep_m

    poking_before = 0
    rounds_used = 0
    if len(T):
        prev_worst = np.full(len(T), np.inf)
        stalled = np.zeros(len(T), bool)
        for r_i in range(BOOT_FIT_FACE_ROUNDS + 1):
            rounds_used = r_i
            lack_fs = np.full((len(T), len(_FACE_B_FIT)), -np.inf)
            for P in bases:
                X = P + m[:, None] * dirn
                S = np.einsum('sj,fjd->fsd', _FACE_B_FIT, X[T]).reshape(-1, 3)
                d = body.measure(S)['d'].reshape(len(T), len(_FACE_B_FIT))
                lack_fs = np.maximum(lack_fs, np.where(valid_s, clear - d, -np.inf))
            worst_s = np.argmax(lack_fs, axis=1)
            worst_l = lack_fs[np.arange(len(T)), worst_s]
            bad = worst_l > 0.2e-3
            if r_i == 0:
                poking_before = int(bad.sum())
            if not bad.any() or r_i == BOOT_FIT_FACE_ROUNDS:
                break
            if r_i > 0:
                stalled |= bad & (worst_l > prev_worst - 0.3e-3)
            prev_worst = np.minimum(prev_worst, worst_l)
            active = bad & ~stalled
            if not active.any():
                break
            add = np.zeros(n, np.float64)
            for fi in np.flatnonzero(active):
                tri = T[fi]
                w = _FACE_B_FIT[worst_s[fi]]
                cm = movable_all[tri]
                w_mov = float(w[cm].sum())
                if w_mov < 0.25:
                    continue
                step = min(float(worst_l[fi]) * 1.15, float(worst_l[fi]) / max(w_mov, 0.5))
                w_max_cm = float(w[cm].max())
                for j in range(3):
                    if cm[j]:
                        share = 0.25 + 0.75 * (float(w[j]) / max(w_max_cm, 1e-6))
                        lv = step * share
                        if lv > add[tri[j]]:
                            add[tri[j]] = lv
            add = _welded(add, inv, nw, 'max')[inv]
            if add.max() <= 1e-6:
                break
            m = np.where(movable_all, np.minimum(m + add, max_m), m)

    # 3. Strictly local geodesic Lipschitz relaxation (prevents spikes on dense bevels/studs, clean areas stay 0)
    mw = _welded(m, inv, nw, 'max')
    movable_w = _welded(movable_spread.astype(float), inv, nw, 'min') > 0.5
    if slope > 0 and mw.max() > 1e-6:
        mw = _lipschitz_spread(mw, V_w, inv[F[~skip[F].any(1)]], movable_w, slope)
    move = np.where(movable_spread, np.minimum(mw[inv], max_m), 0.0)
    move[pinned | skip] = 0.0

    # 4. Fold guard at weight 1 (slider 50%) and weight 2 (slider 100%): lift lagging corners first, then gentle pullback
    folds_first = None
    rounds_f = (BOOT_FIT_FOLD_LIFT + FOLD_ROUNDS + 1) if BOOT_FOLD_FIX else 0
    for it in range(rounds_f):
        bad = np.zeros(len(F), bool)
        for P in bases:
            for wgt in BOOT_FOLD_WEIGHTS:
                bad |= _turned(P, F, P + wgt * move[:, None] * dirn) & ~_turned(V, F, P)
        bad &= ~skip[F].any(1)
        if folds_first is None:
            folds_first = int(bad.sum())
        if not bad.any() or it == rounds_f - 1:
            break
        Tf = F[bad]
        if it < BOOT_FIT_FOLD_LIFT:
            up = np.zeros(n)
            np.maximum.at(up, Tf.ravel(), np.repeat(move[Tf].mean(1), 3))
            up = np.minimum(_welded(up, inv, nw, 'max')[inv], max_m)
            move = np.where(movable_spread, np.maximum(move, up), move)
        else:
            lowm = np.full(n, np.inf)
            np.minimum.at(lowm, Tf.ravel(), np.repeat(move[Tf].min(1), 3))
            lowm = _welded(lowm, inv, nw, 'min')[inv]
            touched = np.isfinite(lowm) & (lowm < move)
            move = np.where(touched, 0.5 * move + 0.5 * lowm, move)

    G = move[:, None] * dirn
    if skip.any():
        Gw = np.stack([_welded(G[:, k], inv, nw) for k in range(3)], 1)
        Af, degf = _adjacency(inv[F], nw)
        sk = np.flatnonzero(skip & ~pinned)
        k_w = inv[sk]
        G[sk] = (Af[k_w] @ Gw) / np.maximum(degf[k_w], 1)[:, None]

    folds = np.zeros(len(F), bool)
    for P in bases:
        for wgt in BOOT_FOLD_WEIGHTS:
            folds |= _turned(P, F, P + wgt * G) & ~_turned(V, F, P)
    folds &= ~skip[F].any(1)

    in_before = int((d0_T.min(axis=1) < -0.5e-3).sum()) if len(T) else 0
    in_after = 0
    poking_after = 0
    if len(T):
        d1_min = np.full(len(T), np.inf)
        lack_end = np.full((len(T), len(_FACE_B_FIT)), -np.inf)
        for P in bases:
            S1 = np.einsum('sj,fjd->fsd', _FACE_B_FIT, (P + G)[T]).reshape(-1, 3)
            d1 = body.measure(S1)['d'].reshape(len(T), len(_FACE_B_FIT))
            d1_min = np.minimum(d1_min, d1.min(axis=1))
            lack_end = np.maximum(lack_end, np.where(valid_s, clear - d1, -np.inf))
        in_after = int((d1_min < -0.5e-3).sum())
        poking_after = int((lack_end.max(axis=1) > 0.2e-3).sum())

    moved_n = int((move > 1e-4).sum())
    notes = {
        'status': 'ok' if moved_n else 'skipped',
        'clear_mm': clear_mm, 'below_mm': below_mm, 'slope': slope,
        'moved': moved_n, 'total_vertices': int(n),
        'target_faces': int(len(T)),
        'inside_faces_before': in_before, 'inside_faces_after': in_after,
        'poking_before': poking_before, 'poking_after': poking_after,
        'rounds': int(rounds_used),
        'move_mm_max': round(float(move.max()) * 1000, 1) if len(move) else 0.0,
        'move_mm_mean': round(float(move[move > 1e-4].mean()) * 1000, 1) if moved_n else 0.0,
        'folds_first': folds_first, 'folds': int(folds.sum()),
        'seconds': round(time.monotonic() - t0, 2),
    }
    if not moved_n:
        notes['reason'] = 'nothing to move'
    return G, notes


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


def _segment_closest(P, a, b):
    """Closest point on the finite segment [a, b] to each point in P."""
    ab = b - a
    L2 = float(np.dot(ab, ab))
    if L2 < 1e-12:
        return np.broadcast_to(a, P.shape).copy()
    t = np.clip(((P - a) @ ab) / L2, 0.0, 1.0)
    return a[None] + t[:, None] * ab[None]


def _sample_tris(V, F, steps=6):
    """Uniform barycentric sample points across triangles `(V, F)` (gives continuous width/height profiles even on very low-poly game feet)."""
    bary = [(i / steps, j / steps, 1.0 - (i + j) / steps) for i in range(steps + 1) for j in range(steps + 1 - i)]
    B = np.asarray(bary, np.float64)
    return np.einsum('sj,fjd->fsd', B, V[F]).reshape(-1, 3)


def _foot_context(V, F, role, prov, body, side, gd, pinned=None, skip=None):
    """Shared local foot coordinate frame, dense base-foot point cloud, foot-zone masks and welded graph for all shoe morph targets.
    Returns `(ctx, None)` on success or `(None, reason)` when the mesh / body cannot host foot morphs."""
    V = np.asarray(V, np.float64)
    F = np.asarray(F, np.int64)
    n = len(V)
    pn = body.part_names
    ft_name = f'foot.{side}'
    if ft_name not in pn:
        return None, f'the body has no {ft_name} part'
    ft_id = pn.index(ft_name)
    ft_faces = body.F[body.part == ft_id]
    if len(ft_faces) < 4:
        return None, f'{ft_name} has too few faces'
    ft_V = body.V[np.unique(ft_faces)]
    ft_pts = _sample_tris(body.V, ft_faces, steps=6)

    lg_name = f'leg_stretch.{side}'
    if lg_name in pn and (body.part == pn.index(lg_name)).any():
        lg_id = pn.index(lg_name)
        vs_lg = set(body.F[body.part == lg_id].ravel().tolist())
        vs_ft = set(ft_faces.ravel().tolist())
        ankle = np.asarray(gd._joint(body, vs_lg, vs_ft), np.float64)
    else:
        ankle = ft_V[ft_V[:, 2] >= np.percentile(ft_V[:, 2], 85)].mean(0)

    fc = ft_V.mean(0)
    fwd = fc - ankle
    fwd[2] = 0.0
    fn = float(np.linalg.norm(fwd))
    fwd = np.array([0.0, -1.0, 0.0]) if fn < 1e-6 else fwd / fn
    up = np.array([0.0, 0.0, 1.0])
    lat = np.cross(up, fwd)

    rel_b = ft_pts - ankle
    bf = rel_b @ fwd
    bl = rel_b @ lat
    bz = ft_pts[:, 2]
    f_heel_b, f_toe_b = float(bf.min()), float(bf.max())
    z_sole_b, z_ankle = float(bz.min()), float(ankle[2])
    foot_h = max(z_ankle - z_sole_b, 0.04)
    foot_len = max(f_toe_b - f_heel_b, 0.05)

    inv, nw = _weld(V)
    pin = np.zeros(n, bool) if pinned is None else np.asarray(pinned, bool).copy()
    sk = np.zeros(n, bool) if skip is None else np.asarray(skip, bool).copy()
    role_a = np.asarray(role)
    prov_a = np.asarray(prov)
    garm_f = (role_a != gd.SKIN) & ~np.isin(prov_a, ['cap', 'endcap', 'backing', 'seamband'])
    if not garm_f.any():
        return None, 'no movable foot garment'
    garm_v = np.zeros(n, bool)
    garm_v[F[garm_f].ravel()] = True
    non_cap_f = ~np.isin(prov_a, ['cap', 'endcap', 'seamband'])
    mesh_v = np.zeros(n, bool)
    if non_cap_f.any():
        mesh_v[F[non_cap_f].ravel()] = True
    movable = mesh_v & ~pin & ~sk
    if not (garm_v & movable).any():
        return None, 'no movable foot garment'

    fade_h = min(max(0.45 * foot_h, 0.030), 0.065)
    w_z = 1.0 - _smoothstep((V[:, 2] - z_ankle) / fade_h)
    if pin.any():
        dist_pin = _graph_distance(V, F, np.flatnonzero(pin))
        w_seam = _smoothstep(np.where(np.isfinite(dist_pin), dist_pin, 1e3) / (SHOE_FIT_TAPER_MM / 1000))
    else:
        w_seam = np.ones(n)
    zone = np.where(movable, w_z * w_seam, 0.0)

    in_foot = movable & (w_z > 0.5)
    if in_foot.sum() < 4:
        return None, 'too few vertices in the foot zone'
    in_foot_z = movable & (V[:, 2] <= z_ankle + max(0.35 * foot_h, 0.030))

    rel_v = V - ankle
    vf = rel_v @ fwd
    vl = rel_v @ lat
    vz = V[:, 2]
    meas_v = (garm_v & in_foot) if (garm_v & in_foot).sum() >= 6 else in_foot
    return {'V': V, 'F': F, 'n': n, 'ankle': ankle, 'fwd': fwd, 'lat': lat, 'up': up,
            'bf': bf, 'bl': bl, 'bz': bz, 'f_heel_b': f_heel_b, 'f_toe_b': f_toe_b,
            'z_sole_b': z_sole_b, 'z_ankle': z_ankle, 'foot_h': foot_h, 'foot_len': foot_len,
            'inv': inv, 'nw': nw, 'pin': pin, 'sk': sk, 'garm_v': garm_v, 'non_cap_f': non_cap_f,
            'movable': movable, 'w_z': w_z, 'w_seam': w_seam, 'zone': zone,
            'in_foot': in_foot, 'in_foot_z': in_foot_z, 'vf': vf, 'vl': vl, 'vz': vz, 'meas_v': meas_v}, None


def _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk, weights=(0.5, 1.0)):
    """Attach cap fan centres to their rim, guard against inverted triangles at Amount 0 & 100 across `weights`, and keep pinned seam vertices fixed."""
    n = len(V)
    if sk.any():
        Gw = np.stack([_welded(G[:, k], inv, nw) for k in range(3)], 1)
        Af, degf = _adjacency(inv[F], nw)
        sk_idx = np.flatnonzero(sk & ~pin)
        if len(sk_idx):
            k_w = inv[sk_idx]
            G[sk_idx] = (Af[k_w] @ Gw) / np.maximum(degf[k_w], 1)[:, None]
    bases = _bases(V, D)
    scale = np.ones(n)
    folds_first = None
    bad = np.zeros(len(F), bool)
    for it in range(FOLD_ROUNDS + 1):
        bad = np.zeros(len(F), bool)
        for P_ in bases:
            for wt in weights:
                bad |= _turned(P_, F, P_ + wt * scale[:, None] * G) & ~_turned(V, F, P_)
        if folds_first is None:
            folds_first = int(bad.sum())
        if not bad.any() or it == FOLD_ROUNDS:
            break
        cul = np.unique(F[bad])
        scale[cul] *= 0.75
        scale = _welded(scale, inv, nw, 'min')[inv]
    G = scale[:, None] * G
    G[pin] = 0.0
    return G, folds_first, int(bad.sum())


def shoe_fit_morph(V, F, role, prov, D, body, side, gd, pinned=None, skip=None):
    """Directional local foot-fit morph ('shoe_fit', user 2026-12-12, refined 2026-12-13): unlike the Shoes/Boots Amount slider (`coherent_fill`),
    which expands uniformly in all directions, this morph fits the shoe/boot smoothly to the game foot's actual outline ONLY in the directions
    where it falls short:
      Stage 1A (longitudinal): stretches the forefoot (+fwd) and/or heel (-fwd) only where short of the game foot.
      Stage 1B (slice envelope): along longitudinal slices from heel to toe, expands ONLY the lateral edges (-lat / +lat, covering splayed toes
        or laterally offset shoes) and the upper surface (+up, keeping the sole grounded and the ankle collar untouched) to enclose the foot's
        outline + clearance. Never shrinks where the shoe already clears. Deforms foot-zone sandal/collar skin together with the shoe so the
        collar border never folds.
      Stage 2 (shin-safe local polish): bounded residual outward push (capped at SHOE_FIT_MAX_PUSH_MM) ONLY for remaining below-ankle spots
        still inside the foot, with upward push suppressed near/behind the ankle so rays never shoot up into the shin.
    Pinned seam vertices never move; cap fan centres follow their rim; fold-guarded at Amount 0 and 100 (damping Stage 2 first so Stage 1's
    clean diffeomorphic fit stays intact). Returns (G (n, 3), notes)."""
    t0 = time.monotonic()
    ctx, reason = _foot_context(V, F, role, prov, body, side, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F, n = ctx['V'], ctx['F'], ctx['n']
    ankle, fwd, lat, up = ctx['ankle'], ctx['fwd'], ctx['lat'], ctx['up']
    bf, bl, bz = ctx['bf'], ctx['bl'], ctx['bz']
    f_heel_b, f_toe_b = ctx['f_heel_b'], ctx['f_toe_b']
    z_sole_b, z_ankle, foot_h, foot_len = ctx['z_sole_b'], ctx['z_ankle'], ctx['foot_h'], ctx['foot_len']
    inv, nw, pin, sk = ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    garm_v, non_cap_f, zone = ctx['garm_v'], ctx['non_cap_f'], ctx['zone']
    in_foot, in_foot_z, vf, vl, vz, meas_v = ctx['in_foot'], ctx['in_foot_z'], ctx['vf'], ctx['vl'], ctx['vz'], ctx['meas_v']

    clear = SHOE_FIT_CLEAR_MM / 1000
    max_end = SHOE_FIT_MAX_END_MM / 1000

    # Stage 1A: directional lengthwise stretch of toe (+fwd) and/or heel (-fwd) only where short
    f_shoe_toe = float(np.percentile(vf[meas_v], 98))
    f_shoe_heel = float(np.percentile(vf[meas_v], 2))
    d_toe = float(np.clip((f_toe_b + clear) - f_shoe_toe, 0.0, max_end))
    d_heel = float(np.clip(f_shoe_heel - (f_heel_b - clear), 0.0, max_end))
    span_f = max(f_shoe_toe - f_shoe_heel, 0.04)
    f_mid = float(np.clip(0.0, f_shoe_heel + 0.2 * span_f, f_shoe_toe - 0.2 * span_f))
    w_toe = _smoothstep((vf - f_mid) / max(f_shoe_toe - f_mid, 0.025))
    w_heel = _smoothstep((f_mid - vf) / max(f_mid - f_shoe_heel, 0.025))
    df = zone * (d_toe * w_toe - d_heel * w_heel)
    vf1 = vf + df

    # Stage 1B: slice-wise lateral (-lat / +lat) expand-only envelope fit (HORIZONTAL XY ONLY — vertical height is `shoe_height`)
    K = SHOE_FIT_SLICES
    s_grid = np.linspace(0.0, 1.0, K)
    f_grid = f_heel_b + s_grid * foot_len
    bw_lat = 0.16 * foot_len

    bl_min = np.zeros(K)
    bl_max = np.zeros(K)
    sl_min = np.zeros(K)
    sl_max = np.zeros(K)
    idx_s = np.flatnonzero(in_foot)
    for k, fk in enumerate(f_grid):
        mb = np.abs(bf - fk) <= bw_lat
        if not mb.any():
            mb = np.argsort(np.abs(bf - fk))[:6]
        bl_min[k] = float(bl[mb].min()) - clear
        bl_max[k] = float(bl[mb].max()) + clear

        ms = in_foot & (np.abs(vf1 - fk) <= bw_lat * 1.15)
        if ms.sum() < 4:
            ms = np.zeros(n, bool)
            ms[idx_s[np.argsort(np.abs(vf1[idx_s] - fk))[:6]]] = True
        p_lo, p_hi = (2, 98) if ms.sum() < 24 else (4, 96)
        sl_min[k] = float(np.percentile(vl[ms], p_lo))
        sl_max[k] = float(np.percentile(vl[ms], p_hi))

    # Smooth profiles while preserving the body's outer envelope (never smooth down a body peak)
    for arr, mode in ((bl_min, 'min'), (bl_max, 'max'), (sl_min, 'avg'), (sl_max, 'avg')):
        for _ in range(2):
            tmp = arr.copy()
            avg = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]
            if mode == 'max':
                tmp[1:-1] = np.maximum(arr[1:-1], avg)
            elif mode == 'min':
                tmp[1:-1] = np.minimum(arr[1:-1], avg)
            else:
                tmp[1:-1] = avg
            arr[:] = tmp

    s_v = np.clip((vf1 - f_heel_b) / foot_len, 0.0, 1.0)
    b_lmin = np.interp(s_v, s_grid, bl_min)
    b_lmax = np.interp(s_v, s_grid, bl_max)
    s_lmin = np.interp(s_v, s_grid, sl_min)
    s_lmax = np.interp(s_v, s_grid, sl_max)

    # Order-preserving expand-only lateral map: zero where already wide enough, smooth expansion on any short side
    tgt_lmin = np.minimum(s_lmin, b_lmin)
    tgt_lmax = np.maximum(s_lmax, b_lmax)
    s_lspan = np.maximum(s_lmax - s_lmin, 0.03)
    u_l = np.clip((vl - s_lmin) / s_lspan, 0.0, 1.0)
    dl = zone * ((1.0 - u_l) * (tgt_lmin - s_lmin) + u_l * (tgt_lmax - s_lmax))

    G1 = df[:, None] * fwd[None] + dl[:, None] * lat[None]
    V1 = V + G1

    # Stage 2: bounded HORIZONTAL-ONLY local residual polish for remaining below-ankle spots still inside the foot horizontally
    s_cap = np.clip((vf1 - f_heel_b) / foot_len, 0.15, 0.85)
    c_l = 0.5 * (np.interp(s_cap, s_grid, bl_min) + np.interp(s_cap, s_grid, bl_max))
    c_z = z_sole_b + 0.015
    C_low = ankle[None] + (f_heel_b + s_cap * foot_len)[:, None] * fwd[None] + c_l[:, None] * lat[None] + (c_z - z_ankle) * up[None]
    rad = V1 - C_low
    rad[:, 2] = 0.0                                          # strictly horizontal (XY only)
    rn = np.linalg.norm(rad, axis=1, keepdims=True)
    dirn = np.where(rn > 0.005, rad / np.maximum(rn, 1e-12), fwd[None])
    is_sole = (V1[:, 2] < z_sole_b + 0.014) & ((V[:, 2] - z_sole_b) < 0.014)
    w_s2 = zone * (1.0 - _smoothstep((V1[:, 2] - (z_ankle - 0.15 * foot_h)) / max(0.20 * foot_h, 0.020)))

    max_push = SHOE_FIT_MAX_PUSH_MM / 1000
    t_need, _ = _trace_out(body, V1, dirn, max_push, clear)
    t_need = np.where((w_s2 > 0.05) & ~is_sole, t_need, 0.0)

    active_f = np.flatnonzero(non_cap_f & (w_s2[F].max(1) > 0.05) & ~(is_sole[F].all(1)))
    face_clear = SHOE_FIT_FACE_MM / 1000
    for _ in range(SHOE_FIT_FACE_ROUNDS):
        if not len(active_f):
            break
        Vw = V1 + (t_need * w_s2)[:, None] * dirn
        T = F[active_f]
        S = np.einsum('sk,fkc->fsc', _FACE_B, Vw[T])
        d_s = np.asarray(body.measure(S.reshape(-1, 3))['d'], np.float64).reshape(len(T), -1)
        need_f = np.maximum(face_clear - d_s.min(1), 0.0)
        hit = need_f > 5e-4
        if not hit.any():
            break
        add = np.zeros(n)
        np.maximum.at(add, T[hit].ravel(), np.repeat(need_f[hit], 3))
        add = np.where(is_sole, 0.0, add)
        t_need = np.minimum(t_need + add, max_push)

    # Light neighbour smoothing of Stage 2 push (without 1/zone amplification)
    t_w = _welded(t_need * w_s2, inv, nw, 'max')
    drop_w = _welded((pin | sk).astype(float), inv, nw, 'max') > 0.5
    A_g, deg = _adjacency(inv[F], nw, drop=drop_w)
    for _ in range(SHOE_FIT_SMOOTH):
        avg = (A_g @ t_w) / np.maximum(deg, 1.0)
        t_w = np.maximum(t_w, np.where(deg > 0, 0.5 * t_w + 0.5 * avg, t_w))
    t_b = np.minimum(t_w[inv], max_push) * np.where(zone > 0, 1.0, 0.0)
    G = G1 + t_b[:, None] * dirn
    G[:, 2] = 0.0                                            # strictly XY only

    # Cap fan centres follow their rim so open collar lids stay attached
    if sk.any():
        Gw = np.stack([_welded(G[:, k], inv, nw) for k in range(3)], 1)
        Af, degf = _adjacency(inv[F], nw)
        sk_idx = np.flatnonzero(sk & ~pin)
        if len(sk_idx):
            k_w = inv[sk_idx]
            G[sk_idx] = (Af[k_w] @ Gw) / np.maximum(degf[k_w], 1)[:, None]

    # Fold guard against Amount 0 and Amount 100: damp Stage 2 first so Stage 1's smooth cage fit stays intact
    bases = _bases(V, D)
    G_s2 = G - G1
    sc2 = np.ones(n)
    for it in range(8):
        bad = np.zeros(len(F), bool)
        for P_ in bases:
            for wt in (0.5, 1.0):
                bad |= _turned(P_, F, P_ + wt * (G1 + sc2[:, None] * G_s2)) & ~_turned(V, F, P_)
        if not bad.any():
            break
        cul = np.unique(F[bad])
        sc2[cul] *= 0.65
        sc2 = _welded(sc2, inv, nw, 'min')[inv]
    G = G1 + sc2[:, None] * G_s2

    scale = np.ones(n)
    folds_first = None
    for it in range(FOLD_ROUNDS + 1):
        bad = np.zeros(len(F), bool)
        for P_ in bases:
            for wt in (0.5, 1.0):
                bad |= _turned(P_, F, P_ + wt * scale[:, None] * G) & ~_turned(V, F, P_)
        if folds_first is None:
            folds_first = int(bad.sum())
        if not bad.any() or it == FOLD_ROUNDS:
            break
        cul = np.unique(F[bad])
        scale[cul] *= 0.75
        scale = _welded(scale, inv, nw, 'min')[inv]
    G = scale[:, None] * G
    G[pin] = 0.0

    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    upper_garm = garm_v & in_foot & ~is_sole
    eval_v = upper_garm if upper_garm.any() else in_foot
    d0 = body.measure(V[eval_v])['d'] * 1000
    d1 = body.measure((V + G)[eval_v])['d'] * 1000
    inside0 = 100 * float((d0 < 0).mean())
    # Geometric Auto for shoe_fit (recalibrated 2026-12-16 on 130 approved shoes/boots; refined in compute_shoe_autos after pitch/sole/toe/height)
    auto_sf = 0
    d_heel_mm = d_heel * 1000.0
    if moved and (inside0 >= 1.5 or d_heel_mm >= 12.0):
        auto_sf = int(round(float(np.clip(8.0 + 0.55 * inside0 + 0.40 * d_heel_mm, 0.0, 80.0))))
    notes = {'status': 'ok', 'clear_mm': SHOE_FIT_CLEAR_MM,
             'd_toe_mm': round(d_toe * 1000, 1), 'd_heel_mm': round(d_heel * 1000, 1),
             'd_lat_max_mm': round(float(np.abs(dl).max()) * 1000, 1),
             'stage_b_max_mm': round(float(t_b.max()) * 1000, 1),
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'inside_pct_before': round(inside0, 1),
             'inside_pct_after': round(100 * float((d1 < 0).mean()), 1),
             'folds_first': folds_first, 'folds': int(bad.sum()),
             'auto': auto_sf,
             'seconds': round(time.monotonic() - t0, 2)}
    return G, notes


def shoe_height_morph(V, F, role, prov, D, body, side, gd, pinned=None, skip=None):
    """Vertical top/instep height morph ('shoe_height', user 2026-12-13, separated from horizontal `shoe_fit`): adjusts ONLY the upper/instep
    height of the shoe (`+Z` at +100, `-Z` at -100, `0` = as built), keeping the sole grounded and the ankle/shin untouched. Clears at least
    the base foot's dorsal height + clearance (and at least SHOE_HEIGHT_MIN_MM on thick instep slices, scaled safely on thin toes so negative
    weights never invert)."""
    t0 = time.monotonic()
    ctx, reason = _foot_context(V, F, role, prov, body, side, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F, n = ctx['V'], ctx['F'], ctx['n']
    up = ctx['up']
    bf, bz = ctx['bf'], ctx['bz']
    f_heel_b, z_sole_b, z_ankle, foot_h, foot_len = ctx['f_heel_b'], ctx['z_sole_b'], ctx['z_ankle'], ctx['foot_h'], ctx['foot_len']
    inv, nw, pin, sk = ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    zone, in_foot, in_foot_z, vf, vz = ctx['zone'], ctx['in_foot'], ctx['in_foot_z'], ctx['vf'], ctx['vz']

    clear = SHOE_FIT_CLEAR_MM / 1000
    K = SHOE_FIT_SLICES
    s_grid = np.linspace(0.0, 1.0, K)
    f_grid = f_heel_b + s_grid * foot_len
    bw_z = 0.14 * foot_len
    bz_max, sz_min, sz_max = np.zeros(K), np.zeros(K), np.zeros(K)
    idx_s = np.flatnonzero(in_foot)
    idx_sz = np.flatnonzero(in_foot_z)
    for k, fk in enumerate(f_grid):
        mb = np.abs(bf - fk) <= bw_z
        if not mb.any():
            mb = np.argsort(np.abs(bf - fk))[:6]
        bz_max[k] = float(bz[mb].max()) + clear
        ms = in_foot & (np.abs(vf - fk) <= bw_z * 1.15)
        if ms.sum() < 4:
            ms = np.zeros(n, bool)
            ms[idx_s[np.argsort(np.abs(vf[idx_s] - fk))[:6]]] = True
        sz_min[k] = float(np.percentile(vz[ms], 5))
        msz = in_foot_z & (np.abs(vf - fk) <= bw_z * 1.15)
        if msz.sum() < 4:
            msz = np.zeros(n, bool)
            msz[idx_sz[np.argsort(np.abs(vf[idx_sz] - fk))[:6]]] = True
        sz_max[k] = float(np.percentile(vz[msz], 95))
    for arr, mode in ((bz_max, 'max'), (sz_min, 'avg'), (sz_max, 'avg')):
        for _ in range(2):
            tmp = arr.copy()
            avg = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]
            tmp[1:-1] = np.maximum(arr[1:-1], avg) if mode == 'max' else avg
            arr[:] = tmp

    s_v = np.clip((vf - f_heel_b) / foot_len, 0.0, 1.0)
    b_zmax = np.interp(s_v, s_grid, bz_max)
    s_zmin = np.interp(s_v, s_grid, sz_min)
    s_zmax = np.interp(s_v, s_grid, sz_max)
    thick = np.maximum(s_zmax - s_zmin, 0.015)

    # Full dorsal clearance where short of base foot, plus at least +/-40 mm on thick instep (scaled to 0.55*thick on thin toes for clean negative range)
    need_up = np.maximum(b_zmax - s_zmax, 0.0)
    min_amp = np.minimum(SHOE_HEIGHT_MIN_MM / 1000, 0.55 * thick)
    amp = np.maximum(need_up, min_amp)

    u_z = _smoothstep((vz - (s_zmin + 0.12 * thick)) / (0.88 * thick))
    w_dorsal = 1.0 - _smoothstep((vz - (z_ankle - 0.12 * foot_h)) / max(0.22 * foot_h, 0.020))
    dz = zone * u_z * w_dorsal * amp
    G = dz[:, None] * up[None]
    G, folds_first, folds = _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk, weights=(-1.0, -0.5, 0.5, 1.0))
    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    # Geometric Auto for shoe_height (recalibrated 2026-12-15: measure forefoot toe-box top clearance s=0.80..0.90 instead of single-vertex max,
    # with +/-3 mm deadzone around +2 mm clearance so normal shoes stay at 0% instead of overusing positive height; refined post-pitch/sole/toe in compute_shoe_autos)
    auto_sh = 0
    if moved:
        prof_sh = _sole_profile_tris(V, F, ctx)
        td = []
        for s_st in (0.80, 0.85, 0.90):
            fk = f_heel_b + s_st * foot_len
            bw_st = 0.06 * foot_len
            mb = np.abs(bf - fk) <= bw_st
            ms = np.abs(prof_sh['pf'] - fk) <= bw_st
            if mb.any() and ms.sum() >= 3:
                td.append((float(np.percentile(prof_sh['pz'][ms], 95)) - float(bz[mb].max())) * 1000.0)
        toe_d = float(np.mean(td)) if td else 1.5
        delta_mm = 1.5 - toe_d
        if abs(delta_mm) > 3.0:
            adj = delta_mm - float(np.sign(delta_mm)) * 3.0
            auto_sh = int(round(float(np.clip(adj * 1.35, -65.0, 65.0))))
    notes = {'status': 'ok', 'd_up_max_mm': round(float(G[:, 2].max()) * 1000, 1) if len(G) else 0.0,
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'folds_first': folds_first, 'folds': folds,
             'auto': auto_sh,
             'seconds': round(time.monotonic() - t0, 2)}
    return G, notes


def toe_point_morph(V, F, role, prov, D, body, side, gd, pinned=None, skip=None):
    """Forefoot shape & pointiness morph ('toe_point', user 2026-12-13): shapes ONLY the front half of the shoe toward the game base foot's
    forefoot silhouette — extending the toe forward and tapering (narrowing blunt human/elf/dwarf toes to a sleek point, or widening narrow
    halfling toes) and gently sloping the toe height to match the base foot's profile. Heel, ankle and shin stay untouched."""
    t0 = time.monotonic()
    ctx, reason = _foot_context(V, F, role, prov, body, side, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F, n = ctx['V'], ctx['F'], ctx['n']
    fwd, lat, up = ctx['fwd'], ctx['lat'], ctx['up']
    bf, bl, bz = ctx['bf'], ctx['bl'], ctx['bz']
    f_heel_b, f_toe_b = ctx['f_heel_b'], ctx['f_toe_b']
    z_sole_b, z_ankle, foot_h, foot_len = ctx['z_sole_b'], ctx['z_ankle'], ctx['foot_h'], ctx['foot_len']
    inv, nw, pin, sk = ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    zone, in_foot, in_foot_z = ctx['zone'], ctx['in_foot'], ctx['in_foot_z']
    vf, vl, vz, meas_v = ctx['vf'], ctx['vl'], ctx['vz'], ctx['meas_v']

    clear = TOE_POINT_CLEAR_MM / 1000
    f_shoe_heel = float(np.percentile(vf[meas_v], 2))
    f_shoe_toe = float(np.percentile(vf[meas_v], 98))
    span_f = max(f_shoe_toe - f_shoe_heel, 0.04)
    f_start = f_shoe_heel + 0.25 * span_f
    f_full = f_shoe_heel + 0.92 * span_f
    w_front = _smoothstep((vf - f_start) / max(f_full - f_start, 0.025))
    w_act = zone * w_front

    # Continuous base-foot profile along longitudinal stations (dense triangle samples; tight window + plain average so pointy tips stay sharp)
    K = TOE_POINT_SLICES
    s_grid = np.linspace(0.0, 1.0, K)
    f_grid = f_heel_b + s_grid * foot_len
    bw = 0.05 * foot_len
    bl_min, bl_max, bz_max = np.zeros(K), np.zeros(K), np.zeros(K)
    for k, fk in enumerate(f_grid):
        mb = np.abs(bf - fk) <= bw
        if not mb.any():
            mb = np.argsort(np.abs(bf - fk))[:6]
        bl_min[k] = float(bl[mb].min()) - clear
        bl_max[k] = float(bl[mb].max()) + clear
        bz_max[k] = float(bz[mb].max()) + clear
    for arr in (bl_min, bl_max, bz_max):
        arr[1:-1] = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]

    # Measure base foot pointiness: ~0.85..1.0 on pointy human/elf/dwarf feet, ~0.0 on broad halfling feet
    bw_raw = np.maximum((bl_max - bl_min) - 2 * clear, 0.0)
    w_mid_b = max(float(bw_raw[K // 3: (2 * K) // 3 + 1].max()), 0.03)
    w_tip_b = float(bw_raw[-1])
    pointiness = float(np.clip(1.0 - w_tip_b / max(w_mid_b, 0.03), 0.0, 1.0))

    # Measure current shoe lateral bounds to get each vertex's normalised lateral position u_l0
    idx_s = np.flatnonzero(in_foot)
    f_sgrid = np.linspace(f_shoe_heel, f_shoe_toe, K)
    sl_min0, sl_max0 = np.zeros(K), np.zeros(K)
    bw_s = 0.12 * span_f
    for k, fk in enumerate(f_sgrid):
        ms = in_foot & (np.abs(vf - fk) <= bw_s)
        if ms.sum() < 4:
            ms = np.zeros(n, bool)
            ms[idx_s[np.argsort(np.abs(vf[idx_s] - fk))[:6]]] = True
        p_lo, p_hi = (2, 98) if ms.sum() < 24 else (4, 96)
        sl_min0[k] = float(np.percentile(vl[ms], p_lo))
        sl_max0[k] = float(np.percentile(vl[ms], p_hi))
    for arr in (sl_min0, sl_max0):
        for _ in range(2):
            arr[1:-1] = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]
    s_lmin0 = np.interp(vf, f_sgrid, sl_min0)
    s_lmax0 = np.interp(vf, f_sgrid, sl_max0)
    u_l0 = np.clip((vl - s_lmin0) / np.maximum(s_lmax0 - s_lmin0, 0.02), 0.0, 1.0)

    # Forward extension + prow shaping: centerline tip reaches past base toe, outer front edges taper back smoothly on pointy feet
    prow_extra = pointiness * min(0.08 * foot_len, TOE_POINT_PROW_MM / 1000)
    f_target_tip = max(f_shoe_toe, f_toe_b + clear) + prow_extra
    d_center = float(np.clip(f_target_tip - f_shoe_toe, 0.0, SHOE_FIT_MAX_END_MM / 1000))
    d_edge = max(0.0, d_center - pointiness * min(0.14 * foot_len, 0.035))
    u_center = 1.0 - np.clip(2.0 * np.abs(u_l0 - 0.5), 0.0, 1.0)
    prow = np.power(u_center, 1.4)
    df = w_act * (d_edge + (d_center - d_edge) * prow)
    vf1 = vf + df

    # Lateral shaping: match base foot's exact forefoot width (narrowing blunt toes on human/elf, widening narrow toes on halfling)
    s_v = np.clip((vf1 - f_heel_b) / foot_len, 0.0, 1.0)
    tgt_lmin = np.interp(s_v, s_grid, bl_min)
    tgt_lmax = np.interp(s_v, s_grid, bl_max)
    vl_target = tgt_lmin + u_l0 * (tgt_lmax - tgt_lmin)
    dl = w_act * (vl_target - vl)

    # Gentle vertical forefoot shaping: slope boxy tall toes down toward the base foot's wedge height while staying >= base top + clear
    sz_max = np.zeros(K)
    idx_sz = np.flatnonzero(in_foot_z)
    for k, fk in enumerate(f_sgrid):
        msz = in_foot_z & (np.abs(vf - fk) <= bw_s)
        if msz.sum() < 4:
            msz = np.zeros(n, bool)
            msz[idx_sz[np.argsort(np.abs(vf[idx_sz] - fk))[:6]]] = True
        sz_max[k] = float(np.percentile(vz[msz], 95))
    for _ in range(2):
        sz_max[1:-1] = 0.25 * sz_max[:-2] + 0.5 * sz_max[1:-1] + 0.25 * sz_max[2:]
    s_zmax = np.interp(vf, f_sgrid, sz_max)
    b_zmax = np.interp(s_v, s_grid, bz_max)
    z_base_s = float(np.percentile(vz[in_foot], 5))
    s_zspan = np.maximum(s_zmax - z_base_s, 0.020)
    u_z = _smoothstep((vz - (z_base_s + 0.15 * s_zspan)) / (0.85 * s_zspan))
    w_dorsal = 1.0 - _smoothstep((vz - (z_ankle - 0.15 * foot_h)) / max(0.22 * foot_h, 0.020))
    # Only taper tall boxy toes down on pointy feet (or lift if short of base foot), never crushing below 18 mm thickness
    tgt_zmax = np.maximum(b_zmax, z_base_s + 0.018)
    dz_delta = np.where(pointiness > 0.25, tgt_zmax - s_zmax, np.maximum(tgt_zmax - s_zmax, 0.0))
    dz = w_act * u_z * w_dorsal * dz_delta

    G = df[:, None] * fwd[None] + dl[:, None] * lat[None] + dz[:, None] * up[None]
    z_floor = np.minimum(V[:, 2], z_sole_b - 0.002)
    G[:, 2] = np.maximum(G[:, 2], z_floor - V[:, 2])
    G, folds_first, folds = _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk)
    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    # Geometric Auto for toe_point (recalibrated 2026-12-16 on 130 approved shoes/boots: ~70% on pointy human/elf, ~38-50% on dwarf/halfling/orc)
    auto_tp = int(round(float(np.clip(30.0 + 40.0 * pointiness, 0.0, 80.0)))) if moved else 0
    notes = {'status': 'ok', 'pointiness': round(pointiness, 2),
             'd_center_mm': round(d_center * 1000, 1), 'd_edge_mm': round(d_edge * 1000, 1),
             'd_lat_max_mm': round(float(np.abs(dl).max()) * 1000, 1),
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'folds_first': folds_first, 'folds': folds,
             'auto': auto_tp,
             'seconds': round(time.monotonic() - t0, 2)}
    return G, notes


def _sole_line_deg_z(f_arr, z_arr):
    """(slope_deg, median_sole_z) of the bottom 5th-percentile profile along 8 forefoot/midfoot stations."""
    qs = np.linspace(float(np.percentile(f_arr, 15)), float(np.percentile(f_arr, 90)), 8)
    bw = max((qs[-1] - qs[0]) * 0.18, 0.01)
    xs, ys = [], []
    for q in qs:
        m = np.abs(f_arr - q) <= bw
        if m.sum() >= 3:
            xs.append(q)
            ys.append(float(np.percentile(z_arr[m], 5)))
    if len(xs) < 3:
        return 0.0, float(np.percentile(z_arr, 5))
    c = np.polyfit(xs, ys, 1)
    return float(np.degrees(np.arctan(c[0]))), float(np.median(ys))


def _sole_profile_tris(V_arr, F_arr, ctx):
    """Dense triangle-sampled sole profile of foot-zone non-cap faces: avoids sparse-vertex noise on low-poly shoes (2026-12-15)."""
    V_arr = np.asarray(V_arr, np.float64)
    F_arr = np.asarray(F_arr, np.int64)
    if len(F_arr):
        fc_z = V_arr[F_arr, 2].mean(axis=1)
        mask = ctx['non_cap_f'] & (fc_z <= ctx['z_ankle'] + 0.02)
        P = _sample_tris(V_arr, F_arr[mask] if mask.any() else F_arr, steps=3)
    else:
        P = V_arr[ctx['in_foot']]
    pf = (P - ctx['ankle']) @ ctx['fwd']
    pz = P[:, 2]
    deg, med_z = _sole_line_deg_z(pf, pz)
    return {'deg': deg, 'med_z': med_z, 'p2_z': float(np.percentile(pz, 2)), 'pf': pf, 'pz': pz}


def compute_shoe_autos(ctx, morph_G, notes, body):
    """Coupled geometric Auto calibration for all 5 shoe morphs in physical order (2026-12-15, calibrated on 63 tuned shoes/boots):
      1. shoe_pitch  -> dense-triangle sole slope matched to base foot sole slope (r=+0.88, MAE=6.7%)
      2. sole_level  -> post-pitch dense-triangle sole bottom (p2) aligned ~10 mm below base sole (r=+0.86, MAE=7.5%)
      3. toe_point   -> forefoot taper from base foot pointiness
      4. shoe_height -> post-(pitch+sole+toe_point) toe-box top clearance s=0.80..0.90 with +/-3 mm deadzone (3x lower MAE, no overuse)
      5. shoe_fit    -> post-(pitch+sole+toe_point+shoe_height) residual horizontal protrusion above sole
    Updates `notes[name]['auto']` in place for every present ok morph."""
    bs_deg, bs_z = _sole_line_deg_z(ctx['bf'], ctx['bz'])
    V = ctx['V']
    F = ctx['F']

    # 1. shoe_pitch
    auto_sp = 0
    if SHOE_PITCH_MORPH in notes and notes[SHOE_PITCH_MORPH].get('status') == 'ok' and notes[SHOE_PITCH_MORPH].get('moved'):
        prof0 = _sole_profile_tris(V, F, ctx)
        auto_sp = int(round(float(np.clip(0.80 * (bs_deg - prof0['deg']) / SHOE_PITCH_DEG * 100.0, -80.0, 80.0))))
        notes[SHOE_PITCH_MORPH]['shoe_slope_deg'] = round(prof0['deg'], 1)
        notes[SHOE_PITCH_MORPH]['auto'] = auto_sp
    G_sp = morph_G.get(SHOE_PITCH_MORPH)
    Vp = V + (auto_sp / 100.0) * G_sp if G_sp is not None else V

    # 2. sole_level (recalibrated 2026-12-16 on 130 approved shoes/boots: 9 mm below base sole, gain 0.90)
    auto_sl = 0
    if SOLE_LEVEL_MORPH in notes and notes[SOLE_LEVEL_MORPH].get('status') == 'ok' and notes[SOLE_LEVEL_MORPH].get('moved'):
        profp = _sole_profile_tris(Vp, F, ctx)
        auto_sl = int(round(float(np.clip(0.90 * ((bs_z - 0.009) - profp['p2_z']) / (SOLE_LEVEL_MM / 1000.0) * 100.0, -80.0, 80.0))))
        notes[SOLE_LEVEL_MORPH]['auto'] = auto_sl
    G_sl = morph_G.get(SOLE_LEVEL_MORPH)
    V2 = Vp + (auto_sl / 100.0) * G_sl if G_sl is not None else Vp

    # 3. toe_point (recalibrated 2026-12-16: 30 + 40 * pointiness)
    auto_tp = 0
    if TOE_POINT_MORPH in notes and notes[TOE_POINT_MORPH].get('status') == 'ok' and notes[TOE_POINT_MORPH].get('moved'):
        pt = float(notes[TOE_POINT_MORPH].get('pointiness', 0.5))
        auto_tp = int(round(float(np.clip(30.0 + 40.0 * pt, 0.0, 80.0))))
        notes[TOE_POINT_MORPH]['auto'] = auto_tp
    G_tp = morph_G.get(TOE_POINT_MORPH)
    V3 = V2 + (auto_tp / 100.0) * G_tp if G_tp is not None else V2

    # 4. shoe_height (recalibrated 2026-12-16: 1.5 mm target, +/-3 mm deadzone, gain 1.35, [-65, +65])
    auto_sh = 0
    if SHOE_HEIGHT_MORPH in notes and notes[SHOE_HEIGHT_MORPH].get('status') == 'ok' and notes[SHOE_HEIGHT_MORPH].get('moved'):
        prof3 = _sole_profile_tris(V3, F, ctx)
        td = []
        for s_st in (0.80, 0.85, 0.90):
            fk = ctx['f_heel_b'] + s_st * ctx['foot_len']
            bw_st = 0.06 * ctx['foot_len']
            mb = np.abs(ctx['bf'] - fk) <= bw_st
            ms = np.abs(prof3['pf'] - fk) <= bw_st
            if mb.any() and ms.sum() >= 3:
                td.append((float(np.percentile(prof3['pz'][ms], 95)) - float(ctx['bz'][mb].max())) * 1000.0)
        toe_d = float(np.mean(td)) if td else 1.5
        delta_mm = 1.5 - toe_d
        if abs(delta_mm) > 3.0:
            adj = delta_mm - float(np.sign(delta_mm)) * 3.0
            auto_sh = int(round(float(np.clip(adj * 1.35, -65.0, 65.0))))
        notes[SHOE_HEIGHT_MORPH]['auto'] = auto_sh
    G_sh = morph_G.get(SHOE_HEIGHT_MORPH)
    V4 = V3 + (auto_sh / 100.0) * G_sh if G_sh is not None else V3

    # 5. shoe_fit (recalibrated 2026-12-16: post-step residual inside% + heel shortfall d_heel_mm, cap 80%)
    if SHOE_FIT_MORPH in notes and notes[SHOE_FIT_MORPH].get('status') == 'ok' and notes[SHOE_FIT_MORPH].get('moved'):
        ev = ctx['garm_v'] & ctx['in_foot'] & (V4[:, 2] > ctx['z_sole_b'] + 0.014)
        if not ev.any():
            ev = ctx['in_foot']
        bd4 = body.measure(V4[ev])['d'] * 1000.0
        in4 = float((bd4 < -1.0).mean()) * 100.0
        d_heel_mm = float(notes[SHOE_FIT_MORPH].get('d_heel_mm', 0.0))
        notes[SHOE_FIT_MORPH]['auto'] = 0 if (in4 < 1.5 and d_heel_mm < 12.0) else int(round(float(np.clip(8.0 + 0.55 * in4 + 0.40 * d_heel_mm, 0.0, 80.0))))


def sole_level_morph(V, F, role, prov, D, body, side, gd, pinned=None, skip=None):
    """Bipolar bottom-of-shoe vertical morph ('sole_level', user 2026-12-13): moves the bottom of the shoe uniformly UP (+SOLE_LEVEL_MM at +100)
    or DOWN (-SOLE_LEVEL_MM at -100, 0 = as built), keeping the upper/ankle independent on thick parts while gently carrying thin toe tops so
    both positive and negative weights never invert triangles."""
    t0 = time.monotonic()
    ctx, reason = _foot_context(V, F, role, prov, body, side, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F, n = ctx['V'], ctx['F'], ctx['n']
    up = ctx['up']
    inv, nw, pin, sk = ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    zone, in_foot, in_foot_z = ctx['zone'], ctx['in_foot'], ctx['in_foot_z']
    vf, vz, meas_v = ctx['vf'], ctx['vz'], ctx['meas_v']

    f_lo = float(np.percentile(vf[meas_v], 2))
    f_hi = float(np.percentile(vf[meas_v], 98))
    span_f = max(f_hi - f_lo, 0.04)
    K = SOLE_LEVEL_SLICES
    f_grid = np.linspace(f_lo, f_hi, K)
    bw = 0.14 * span_f
    idx_s = np.flatnonzero(in_foot)
    idx_sz = np.flatnonzero(in_foot_z)
    sz_min, sz_max = np.zeros(K), np.zeros(K)
    for k, fk in enumerate(f_grid):
        ms = in_foot & (np.abs(vf - fk) <= bw)
        if ms.sum() < 4:
            ms = np.zeros(n, bool)
            ms[idx_s[np.argsort(np.abs(vf[idx_s] - fk))[:6]]] = True
        sz_min[k] = float(np.percentile(vz[ms], 3))
        msz = in_foot_z & (np.abs(vf - fk) <= bw)
        if msz.sum() < 4:
            msz = np.zeros(n, bool)
            msz[idx_sz[np.argsort(np.abs(vf[idx_sz] - fk))[:6]]] = True
        sz_max[k] = float(np.percentile(vz[msz], 95))
    for arr in (sz_min, sz_max):
        for _ in range(2):
            arr[1:-1] = 0.25 * arr[:-2] + 0.5 * arr[1:-1] + 0.25 * arr[2:]

    amp = SOLE_LEVEL_MM / 1000
    s_zmin = np.interp(vf, f_grid, sz_min)
    s_zmax = np.interp(vf, f_grid, sz_max)
    thick = np.maximum(s_zmax - s_zmin, 0.015)
    # Keep top stationary on thick midfoot; on thin toes lift top just enough so +100% never squashes below 45% thickness
    dz_top = np.maximum(0.0, amp - 0.55 * thick)
    u_z = np.clip((vz - s_zmin) / thick, 0.0, 1.0)
    dz = zone * (amp + u_z * (dz_top - amp))
    G = dz[:, None] * up[None]
    G, folds_first, folds = _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk, weights=(-1.0, -0.5, 0.5, 1.0))
    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    # Geometric Auto for sole_level (recalibrated 2026-12-15: dense-triangle post-pitch sole bottom aligned ~10 mm below base sole; r=+0.86, MAE=7.5%)
    prof0 = _sole_profile_tris(V, F, ctx)
    bs_deg, bs_z = _sole_line_deg_z(ctx['bf'], ctx['bz'])
    theta_auto = zone * np.radians(np.clip(0.80 * (bs_deg - prof0['deg']), -SHOE_PITCH_DEG, SHOE_PITCH_DEG))
    c_p, s_p = np.cos(theta_auto), np.sin(theta_auto)
    df0, dz0 = vf, vz - ctx['z_ankle']
    Vp = V + ((df0 * c_p - dz0 * s_p) - df0)[:, None] * ctx['fwd'][None] + ((df0 * s_p + dz0 * c_p) - dz0)[:, None] * up[None]
    profp = _sole_profile_tris(Vp, F, ctx)
    auto_sl = int(round(float(np.clip(0.90 * ((bs_z - 0.009) - profp['p2_z']) / (SOLE_LEVEL_MM / 1000.0) * 100.0, -80.0, 80.0)))) if moved else 0
    notes = {'status': 'ok', 'range_mm': SOLE_LEVEL_MM,
             'dz_max_mm': round(float(G[:, 2].max()) * 1000, 1) if len(G) else 0.0,
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'folds_first': folds_first, 'folds': folds,
             'auto': auto_sl,
             'seconds': round(time.monotonic() - t0, 2)}
    return G, notes


def shoe_pitch_morph(V, F, role, prov, D, body, side, gd, pinned=None, skip=None):
    """Bipolar foot-pitch morph ('shoe_pitch', user 2026-12-13): rotates the entire foot zone around the ankle joint (+SHOE_PITCH_DEG upward at
    +100, -SHOE_PITCH_DEG downward at -100, 0 = as built), fading smoothly into the ankle/shin and pinned seam ring."""
    t0 = time.monotonic()
    ctx, reason = _foot_context(V, F, role, prov, body, side, gd, pinned, skip)
    if ctx is None:
        return np.zeros((len(V), 3)), {'status': 'skipped', 'reason': reason}
    V, F = ctx['V'], ctx['F']
    fwd, up = ctx['fwd'], ctx['up']
    z_ankle, inv, nw, pin, sk = ctx['z_ankle'], ctx['inv'], ctx['nw'], ctx['pin'], ctx['sk']
    zone, vf, vz = ctx['zone'], ctx['vf'], ctx['vz']

    theta = zone * np.radians(SHOE_PITCH_DEG)
    df0 = vf
    dz0 = vz - z_ankle
    c, s = np.cos(theta), np.sin(theta)
    df1 = df0 * c - dz0 * s
    dz1 = df0 * s + dz0 * c
    G = (df1 - df0)[:, None] * fwd[None] + (dz1 - dz0)[:, None] * up[None]
    G, folds_first, folds = _finalize_foot_morph(V, F, D, G, inv, nw, pin, sk, weights=(-1.0, -0.5, 0.5, 1.0))
    mv = np.linalg.norm(G, axis=1)
    moved = int((mv > 1e-4).sum())
    # Geometric Auto for shoe_pitch (recalibrated 2026-12-15: dense-triangle sole slope matched to base foot sole slope; r=+0.88, MAE=6.7%)
    prof0 = _sole_profile_tris(V, F, ctx)
    sh_deg = prof0['deg']
    bs_deg, _ = _sole_line_deg_z(ctx['bf'], ctx['bz'])
    auto_sp = int(round(float(np.clip(0.80 * (bs_deg - sh_deg) / SHOE_PITCH_DEG * 100.0, -80.0, 80.0)))) if moved else 0
    notes = {'status': 'ok', 'pitch_deg': SHOE_PITCH_DEG,
             'shoe_slope_deg': round(sh_deg, 1), 'base_slope_deg': round(bs_deg, 1),
             'moved': moved, 'move_mm_max': round(float(mv.max()) * 1000, 1) if len(mv) else 0.0,
             'folds_first': folds_first, 'folds': folds,
             'auto': auto_sp,
             'seconds': round(time.monotonic() - t0, 2)}
    return G, notes


def wants(module, slot_key):
    """The morph names layer `slot_key` of a module of kind `module` gets (the switches above)."""
    limb = slot_key.rsplit('.', 1)[0]
    out = []
    if module == 'right_gauntlet_boot' and limb in GLOVE_LIMBS:
        if GLOVE_SIZE:
            out.append(GLOVE_MORPH)
        if HAND_SHAPE:
            out.append(HAND_SHAPE_MORPH)
    if BOOT_TOPS and ((module == 'right_gauntlet_boot' and limb in BOOT_LIMBS) or (module == 'outfit' and BOOT_TOP_OUTFITS and limb == 'lower_leg')):
        out.append(BOOT_TOP_MORPH)
        if BOOT_TOP_FIT:
            out.append(BOOT_TOP_FIT_MORPH)
    is_shoe = (module == 'outfit' and limb in ('foot', 'lower_leg')) or (module == 'right_gauntlet_boot' and limb in BOOT_LIMBS)
    if is_shoe:
        if SHOE_FIT:
            out.append(SHOE_FIT_MORPH)
        if SHOE_HEIGHT:
            out.append(SHOE_HEIGHT_MORPH)
        if TOE_POINT:
            out.append(TOE_POINT_MORPH)
        if SOLE_LEVEL:
            out.append(SOLE_LEVEL_MORPH)
        if SHOE_PITCH:
            out.append(SHOE_PITCH_MORPH)
    return out


def slot_morphs(module, slot_key, lay, U1, body, gd, race, rings):
    """({morph name: displacement per vertex}, {morph name: notes}) of one finished layer (before the back-face pass): 'glove_size' / 'hand_shape'
    for an armour glove, 'boot_top' for an armour boot / outfit knee-join shoe, 'shoe_fit' / 'shoe_height' / 'toe_point' / 'sole_level' / 'shoe_pitch'
    for an outfit shoe or armour boot, ({}, {}) for every other layer. `rings` = the slot's seam rings (layers.rings_of on the output body).
    A morph that cannot be made (no rig bone, nothing to move, an error) is left out and says why in its notes; the layer itself is never the worse for it."""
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
    boot_has_above = None
    for name in names:
        try:
            if name == GLOVE_MORPH:
                chain = arm_chain(bones, side)
                if chain is None:
                    notes[name] = {'status': 'skipped', 'reason': f'the rig has no forearm.{side} / hand.{side} bone'}
                    continue
                G, nt = radial_slim(lay.V, lay.F, D, body, chain, pinned, skip)
            elif name == HAND_SHAPE_MORPH:
                G, nt = hand_shape_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, bones, gd, pinned, skip)
            elif name == SHOE_FIT_MORPH:
                G, nt = shoe_fit_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, gd, pinned, skip)
            elif name == SHOE_HEIGHT_MORPH:
                G, nt = shoe_height_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, gd, pinned, skip)
            elif name == TOE_POINT_MORPH:
                G, nt = toe_point_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, gd, pinned, skip)
            elif name == SOLE_LEVEL_MORPH:
                G, nt = sole_level_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, gd, pinned, skip)
            elif name == SHOE_PITCH_MORPH:
                G, nt = shoe_pitch_morph(lay.V, lay.F, lay.role, lay.prov, D, body, side, gd, pinned, skip)
            elif name == BOOT_TOP_FIT_MORPH:
                if boot_has_above is False:
                    continue                                           # below-knee boot: omit notes so build.json stays identical for restamp.py
                bone = thigh_bone(bones, side)
                if bone is None or not rings:
                    continue
                ring = min(rings, key=lambda R: float(np.linalg.norm(R['c'] - bone[1])))
                G, nt = boot_top_fit_morph(lay.V, lay.F, lay.role, lay.prov, D, body, bone[0], bone[1], ring['c'],
                                           pinned, skip, ring_P=ring['P'], skin_role=gd.SKIN)
                if nt['status'] != 'ok' and boot_has_above is None:
                    continue
            else:
                bone = thigh_bone(bones, side)
                if bone is None or not rings:
                    boot_has_above = False
                    notes[name] = {'status': 'skipped', 'reason': f'the rig has no thigh.{side} bone' if bone is None else 'the slot has no seam ring'}
                    continue
                ring = min(rings, key=lambda R: float(np.linalg.norm(R['c'] - bone[1])))        # the knee ring
                G, nt, above = boot_top_flare(lay.V, lay.F, D, body, bone[0], bone[1], ring['c'], pinned, skip, ring_P=ring['P'])
                boot_has_above = bool(above.any()) and nt.get('status') == 'ok'
                if nt['status'] == 'ok' and nt['moved']:
                    # the Boot tops auto value: the garment above the ring (its own faces: no cap fans, no backing faces), at Amount 0.
                    # When the boot cuff ends right at the knee ring (no face has all 3 vertices strictly above the ring), measure the
                    # cuff faces touching any vertex above the ring so knee-high boots narrower than the thigh still get an auto curve.
                    own = (np.asarray(lay.role) != gd.SKIN) & ~np.isin(np.asarray(lay.prov), ['cap', 'endcap', 'backing', 'seamband'])
                    cuff = above[lay.F].all(1)
                    if not (own & cuff).any():
                        cuff = above[lay.F].any(1)
                    nt['inside'] = weight_curve(lay.V, G, lay.F[own & cuff], body)
            notes[name] = nt
            if nt['status'] == 'ok' and nt['moved'] > 0:
                out[name] = G
            elif nt['status'] == 'ok':
                nt.update({'status': 'skipped', 'reason': 'nothing to move'})
        except Exception as error:  # noqa: BLE001  (an optional morph: reported, never the reason a layer is not built)
            notes[name] = {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}
    if any(k in out for k in (SHOE_FIT_MORPH, SHOE_HEIGHT_MORPH, TOE_POINT_MORPH, SOLE_LEVEL_MORPH, SHOE_PITCH_MORPH)):
        try:
            ctx, _ = _foot_context(lay.V, lay.F, lay.role, lay.prov, body, side, gd, pinned, skip)
            if ctx is not None:
                compute_shoe_autos(ctx, out, notes, body)
        except Exception:  # noqa: BLE001
            pass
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
