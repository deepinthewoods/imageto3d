"""Geometry helpers of the layer builder (from the shell / slot prototype geodiv.py, 2026-11-22; the prototype's combined-result method
(process_module / run_outfit / run_armour / variants / symmetry) was removed with the move to tools/layers/, see commit a626d23 / tag
pre-pipeline-v2 under experiments/shell_slots_20261122/geodiv.py).

What the layers use: the game body of a race (`game_body`, subdivided where its triangles are long), slot parts (`parts`, `lower_arm`, `lower_leg`,
`all_parts`, `game_faces`), the module loader re-exports from shell_slots (`load_shell`, `mirror_mesh`, ...), `relabel_off_body_skin`,
`inflate_to_body` (a layer generated far too slim), `centre_limb_pieces` (gauntlets / boots standing off the game limbs), `fit_glove_hand` (a gloved
hand posed differently from the game hand: the hand-fitted glove pair), `fit_boot_foot` (a boot whose foot does not follow the game foot: the
foot-fitted boot pair), `fit_outfit_arms` (an outfit's generated arms retargeted onto the game arms, user 2026-12-03), `kept_garment` and the Amount morph's fill: `coherent_fill` (since 2026-12-02: one smooth field on the game body moves
the garment out of it, riders go along; README "The Amount fill") or, with layers.FILL_MODE 'legacy', `fill_grouped` (each garment vertex pushed
out of the body on its own, per limb group) after `inflate_to_body`.
"""
import sys
from pathlib import Path

import numpy as np
from scipy import sparse
from scipy.sparse import csgraph

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from shell_slots import (SKIN, Mesh, ab, base_mesh, bf, components, compact, face_adjacency, load_npz,  # noqa: E402, F401  (several are re-exported: layers.py uses gd.load_shell, gd.ab, ...)
                         fill, fl, load_shell, log, mirror_mesh, module_identity, relabel_small_skin, split_edges,
                         vertex_part, ROOT, RAMP_PCT)

_DENS = {'iso_in': None, 'anat': 1.0, 'ref': None}    # per-module values while a module is processed
CODE_MTIME = max((Path(__file__).resolve().parent / f).stat().st_mtime for f in ('geodiv.py', 'shell_slots.py'))
GAME_PART_INSIDE_MM = 2.0  # garment faces on a game-owned part whose centre is less than this outside the game body are dropped
GAME_PART_FLAT_MM = 15.0   # garment faces nearest a game hand / bare foot and within this of its surface are dropped (hands stay bare)
TUCK_DROP = True          # garment faces within TUCK_MM of the garment edge, more than TUCK_IN_MM inside the game body and within TUCK_SKIN_MM of the
TUCK_MM = 30.0            # generator's skin are dropped (the game skin covers them)
TUCK_IN_MM = 2.0
TUCK_SKIN_MM = 10.0
HIDE_UNDER_SKIN = True    # garment faces with the generator's own skin over them (within UNDER_SKIN_MM along their normal) are dropped
UNDER_SKIN_MM = 25.0
SPECK_CM2 = 20.0         # garment patches smaller than this lying on a game-owned part (head, hands, bare feet) are dropped


# ----------------------------------------------------------------------------------------------- slots

def parts(body, *names):
    return [body.part_names.index(n) for n in names if n in body.part_names and (body.part == body.part_names.index(n)).sum() > 0]


def lower_arm(body, s):
    return parts(body, f'forearm_stretch.{s}', f'hand.{s}')


def lower_leg(body, s):
    return parts(body, f'leg_stretch.{s}', f'foot.{s}')


def all_parts(body):
    return [i for i in range(len(body.part_names)) if (body.part == i).sum() > 0]


GAME_SUBDIV = 'auto'         # 'auto': a game body with long triangles (median edge > GAME_SUBDIV_FROM_MM: the gnome, 127 mm) is subdivided before it is
GAME_SUBDIV_FROM_MM = 100.0  # cut and joined, every edge longer than GAME_MAX_EDGE_MM split at its midpoint (flat: the surface does not change). The
GAME_MAX_EDGE_MM = 100.0     # cut / joins / lips then work at the density they work at on humans (74-100 mm). 'on': always. 'off': never.
_GAME_BODY = {}


def game_body(race):
    """The game body the fit is made on: bf.get_body(race), subdivided where GAME_SUBDIV says so (same surface, same parts)."""
    body = bf.get_body(race)
    E = np.unique(np.sort(np.concatenate([body.F[:, [0, 1]], body.F[:, [1, 2]], body.F[:, [2, 0]]]), axis=1), axis=0)
    med = float(np.median(np.linalg.norm(body.V[E[:, 0]] - body.V[E[:, 1]], axis=1))) * 1000
    if GAME_SUBDIV == 'off' or (GAME_SUBDIV == 'auto' and med <= GAME_SUBDIV_FROM_MM):
        return body
    key = (race, GAME_MAX_EDGE_MM)
    if key not in _GAME_BODY:
        V, F, part = body.V, body.F, body.part
        for _ in range(4):
            E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
            L = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
            mark = {tuple(map(int, e)) for e in E[L > GAME_MAX_EDGE_MM / 1000]}
            if not mark:
                break
            V, F, par = split_edges(V, F, mark)
            part = part[par]
        sub = bf.Body(V, F, part, body.part_names)
        sub.subdivided_from = (len(body.F), len(sub.F), round(med, 1))
        sub.orig = body                     # the same surface with its original triangles: used where only the surface matters (the fill morph)
        _GAME_BODY[key] = sub
        log('game body', race, f'subdivided {len(body.F)} -> {len(sub.F)} faces (median edge {med:.0f} mm, max {GAME_MAX_EDGE_MM:.0f} mm)')
    return _GAME_BODY[key]


def game_faces(body, slot):
    g = base_mesh(body)
    return g.subset(np.isin(g.part, slot))


# ----------------------------------------------------------------------------------------------- loading


# ----------------------------------------------------------------------------------------------- inflate (a module generated too slim for its game body)
# Used only by the legacy fill (layers.FILL_MODE 'legacy'); the coherent fill (2026-12-02) lifts a slim layer by its own field and needs no
# separate widening (layers.INFLATE_LAYERS is False).

INFLATE_GROUPS = {'torso': ('root.x', 'spine_01.x', 'spine_02.x', 'neck.x', 'skirt'),
                  'arm.l': ('arm_stretch.l', 'forearm_stretch.l'), 'arm.r': ('arm_stretch.r', 'forearm_stretch.r'),
                  'leg.l': ('thigh_stretch.l', 'leg_stretch.l'), 'leg.r': ('thigh_stretch.r', 'leg_stretch.r')}
INFLATE_THETA = 24          # angular bins around each axis
INFLATE_BIN_MM = 30.0       # bin length along the axis
INFLATE_MARGIN_MM = 5.0     # garment ends up at least this far outside the game body (skin: on it)
INFLATE_MIN_MM = 8.0        # deficits below this are left alone (ordinary fits) ...
INFLATE_FULL_MM = 20.0      # ... and taken in full from this
INFLATE_SPHERE_ASPECT = 1.4  # a torso less tall than this times its width is widened outward from its centre (ball), not from a vertical axis
INFLATE_ELEV = 12
INFLATE_TRIGGER_MM = 40.0   # run only when the deepest 5 % of the garment lies this far inside the game body (60 until 2026-11-23: the sahel farmer at 58 mm lost its V-neck; humans / dwarf are 22-28 mm)
INFLATE_PASSES = 4
INFLATE_SMOOTH_ITERS = 8    # displacement smoothing over the module mesh (keeps neighbouring groups together)


def ray_first_hit(O, D, TA, TB, TC):
    """Smallest positive t of the rays O + t D on the triangles (inf where none)."""
    e1, e2 = TB - TA, TC - TA
    best = np.full(len(O), np.inf)
    for k in range(0, len(O), 256):
        o, d = O[k:k + 256, None, :], D[k:k + 256, None, :]
        pv = np.cross(d, e2[None])
        det = (e1[None] * pv).sum(2)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1. / np.where(ok, det, 1.), 0.)
        tv = o - TA[None]
        u = (tv * pv).sum(2) * inv
        qv = np.cross(tv, e1[None])
        v = (d * qv).sum(2) * inv
        t = (e2[None] * qv).sum(2) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-6)
        best[k:k + 256] = np.where(hit, t, np.inf).min(1)
    return best


def _smooth_grid(G, valid, sig=1.2):
    """Normalised Gaussian smoothing of a (s, theta) grid, theta periodic; empty cells filled from their neighbours."""
    from scipy import ndimage
    W = valid.astype(float)
    Z = np.where(valid, G, 0.)
    a = ndimage.gaussian_filter(Z, sig, mode=('nearest', 'wrap'))
    b = ndimage.gaussian_filter(W, sig, mode=('nearest', 'wrap'))
    return np.where(b > 1e-6, a / np.maximum(b, 1e-6), 0.)


def inflate_to_body(m, body):
    """A module generated slimmer than its game body (a flat gnome torso) is widened, per body group, outward from the group's axis (vertical for the
    torso, the limb's own axis for arms / legs): per (position along the axis, angle) the deepest garment point must clear the game surface by
    INFLATE_MARGIN_MM, and everything at that angle and height moves out by that much, fading out over the garment that is already outside, so layers
    keep their order (a skirt stays under the bodice) and nothing moves up or down. The displacement is smoothed over the module's mesh."""
    pn = body.part_names
    vpart = body.measure(m.V)['part']
    D = np.zeros_like(m.V)
    garm_v = np.zeros(len(m.V), bool)
    garm_v[np.unique(m.F[m.role != SKIN])] = True
    used = np.zeros(len(m.V), bool)
    used[m.F] = True
    info = {}
    margin, lo, hi = INFLATE_MARGIN_MM / 1000, INFLATE_MIN_MM / 1000, INFLATE_FULL_MM / 1000
    for g, names in INFLATE_GROUPS.items():
        ids = [pn.index(n) for n in names if n in pn and (body.part == pn.index(n)).sum() > 0]
        if not ids:
            continue
        fm = np.isin(body.part, ids)
        GV = body.V[np.unique(body.F[fm])]
        c = GV.mean(0)
        sphere = g == 'torso' and np.ptp(GV[:, 2]) < INFLATE_SPHERE_ASPECT * max(np.ptp(GV[:, 0]), np.ptp(GV[:, 1]))
        sel = used & np.isin(vpart, ids)
        if not sel.any():
            continue
        X = m.V[sel]
        if sphere:                                   # a ball-shaped torso (gnome): outward from its centre, so shoulder tops are lifted too
            ns = INFLATE_ELEV
            el = -np.pi / 2 + (np.arange(ns) + .5) * np.pi / ns
            th = (np.arange(INFLATE_THETA) + .5) * 2 * np.pi / INFLATE_THETA
            dirs = np.stack([np.cos(el)[:, None] * np.cos(th)[None], np.cos(el)[:, None] * np.sin(th)[None], np.repeat(np.sin(el)[:, None], INFLATE_THETA, 1)], -1)
            Rg = ray_first_hit(np.repeat(c[None], ns * INFLATE_THETA, 0), dirs.reshape(-1, 3), body.A[fm], body.B[fm], body.C[fm]).reshape(ns, INFLATE_THETA)
            rel = X - c
            r = np.linalg.norm(rel, axis=1)
            elev = np.arcsin(np.clip(rel[:, 2] / np.maximum(r, 1e-9), -1., 1.))
            ks = np.clip(((elev + np.pi / 2) / np.pi * ns).astype(int), 0, ns - 1)
            ang = np.arctan2(rel[:, 1], rel[:, 0]) % (2 * np.pi)
            kt = np.clip((ang / (2 * np.pi) * INFLATE_THETA).astype(int), 0, INFLATE_THETA - 1)
        else:
            if g == 'torso':
                a = np.array([0., 0., 1.])
            else:
                w_, vec = np.linalg.eigh(np.cov((GV - c).T))
                a = vec[:, -1]
            e1 = np.cross(a, [0., 1., 0.]) if abs(a[1]) < .9 else np.cross(a, [1., 0., 0.])
            e1 /= np.linalg.norm(e1)
            e2 = np.cross(a, e1)
            sg = (GV - c) @ a
            s0, s1 = sg.min(), sg.max()
            ns = max(2, int(np.ceil((s1 - s0) / (INFLATE_BIN_MM / 1000))))
            sc = s0 + (np.arange(ns) + .5) * (s1 - s0) / ns
            th = (np.arange(INFLATE_THETA) + .5) * 2 * np.pi / INFLATE_THETA
            # axis centre per slice (torso: the slice's own centroid, so a belly in front is not off-centre)
            cen = np.repeat(c[None], ns, 0)
            if g == 'torso':
                for k in range(ns):
                    sl = np.abs(sg - sc[k]) <= (s1 - s0) / ns
                    if sl.sum() >= 3:
                        cen[k] = c + ((GV[sl] - c) - np.outer((GV[sl] - c) @ a, a)).mean(0) + (sc[k]) * a
                    else:
                        cen[k] = c + sc[k] * a
            else:
                cen = c[None] + sc[:, None] * a[None]
            dirs = np.cos(th)[:, None] * e1[None] + np.sin(th)[:, None] * e2[None]
            O = np.repeat(cen, INFLATE_THETA, 0)
            Dr = np.tile(dirs, (ns, 1))
            Rg = ray_first_hit(O, Dr, body.A[fm], body.B[fm], body.C[fm]).reshape(ns, INFLATE_THETA)
            sv = (X - c) @ a
            ks = np.clip(np.round((sv - s0) / (s1 - s0) * ns - .5).astype(int), 0, ns - 1)
            rel = X - cen[ks]
            rel -= np.outer(rel @ a, a)
            r = np.linalg.norm(rel, axis=1)
            ang = np.arctan2(rel @ e2, rel @ e1) % (2 * np.pi)
            kt = np.clip((ang / (2 * np.pi) * INFLATE_THETA).astype(int), 0, INFLATE_THETA - 1)
        Rv = Rg[ks, kt]
        need = np.where(garm_v[sel], Rv + margin - r, Rv - r)
        need[~np.isfinite(need)] = -np.inf
        grid = np.full((ns, INFLATE_THETA), -np.inf)
        np.maximum.at(grid, (ks, kt), need)
        valid = np.isfinite(grid)
        grid = np.where(valid, np.maximum(grid, 0.), 0.)
        grid = _smooth_grid(grid, valid)
        t_ = np.clip((grid - lo) / (hi - lo), 0., 1.)
        grid = grid * t_ * t_ * (3 - 2 * t_)
        dv = grid[ks, kt]
        if not (dv > 0).any():
            info[g] = {'max_mm': 0.}
            continue
        L = 2 * dv + .03
        R0 = Rv + margin
        fade = np.clip(1. - np.maximum(r - np.where(np.isfinite(R0), R0, r), 0.) / L, 0., 1.)
        u = rel / np.maximum(r, 1e-9)[:, None]
        D[np.flatnonzero(sel)] = u * (dv * fade)[:, None]
        info[g] = {'max_mm': round(float(dv.max() * 1000), 1), 'vertices_moved': int(((dv * fade) > 1e-3).sum()),
                   'median_moved_mm': round(float(np.median((dv * fade)[(dv * fade) > 1e-3]) * 1000), 1) if ((dv * fade) > 1e-3).any() else 0.}
    if not np.abs(D).any():
        return info
    # smooth over the mesh (Jacobi), so groups meet without a step
    e = np.unique(np.sort(np.concatenate([m.F[:, [0, 1]], m.F[:, [1, 2]], m.F[:, [2, 0]]]), axis=1), axis=0)
    A_ = sparse.coo_matrix((np.ones(2 * len(e)), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(len(m.V), len(m.V))).tocsr()
    deg = np.asarray(A_.sum(1)).ravel()
    for _ in range(INFLATE_SMOOTH_ITERS):
        nb = (A_ @ D) / np.maximum(deg, 1)[:, None]
        D = np.where((deg > 0)[:, None], .5 * D + .5 * nb, D)
    m.V = m.V + D
    info['moved_mm_max'] = round(float(np.linalg.norm(D, axis=1).max() * 1000), 1)
    return info


ROLE_ORDER = ('primary', 'secondary', 'tertiary', 'accent', 'joint')   # tie-break of the majority vote below (was: the set's string-hash order)
OFF_BODY_SKIN_MM = 15.0   # a generator 'skin' face standing this far off the game body with garment on at least 2 of its 3 sides is garment
                          # (a boot-top triangle labelled skin), and takes its neighbours' garment role


def pick_role(roles):
    """The majority garment role of `roles` (a list of role names). Ties go to the earlier role of ROLE_ORDER, then (custom roles, which have no
    canonical place) to the lexically smaller name: the result never depends on set order or PYTHONHASHSEED."""
    return sorted(set(roles), key=lambda r: (-roles.count(r), ROLE_ORDER.index(r) if r in ROLE_ORDER else len(ROLE_ORDER), r))[0]


def relabel_off_body_skin(m, body, iters=3):
    """Skin faces that are clearly not on a body (OFF_BODY_SKIN_MM off the game body) and mostly surrounded by garment are mislabelled garment."""
    pairs = face_adjacency(m.F, np.ones(len(m.F), bool))
    nb = [[] for _ in range(len(m.F))]
    for a_, b_ in pairs:
        nb[a_].append(b_)
        nb[b_].append(a_)
    d = body.measure(m.V[m.F].mean(1))['d']
    total = 0
    for _ in range(iters):
        changed = []
        for f in np.flatnonzero((m.role == SKIN) & (d > OFF_BODY_SKIN_MM / 1000)):
            roles = [str(m.role[x]) for x in nb[f] if m.role[x] != SKIN]
            if len(roles) >= 2:
                changed.append((f, pick_role(roles)))
        if not changed:
            break
        for f, r in changed:
            m.role[f] = r
        total += len(changed)
    return total


# ----------------------------------------------------------------------------------------------- (b) symmetry, (c) spikes


def _joint(body, va, vb):
    """Centre of the joint between two parts: their shared vertices, or where they are separate pieces (the halfling_male hand) the vertices of
    each that lie within 10 mm of the gap between them."""
    sh = sorted(va & vb)
    if sh:
        return body.V[sh].mean(0)
    from scipy.spatial import cKDTree
    A, B = np.array(sorted(va)), np.array(sorted(vb))
    da, _ = cKDTree(body.V[B]).query(body.V[A])
    db, _ = cKDTree(body.V[A]).query(body.V[B])
    g = min(da.min(), db.min())
    return np.concatenate([body.V[A[da <= g + 0.01]], body.V[B[db <= g + 0.01]]]).mean(0)


# ----------------------------------------------------------------------------------------------- centre gauntlets / boots on the game limbs

CENTRE_LIMBS = True
CENTRE_MAX_MM = 160.0      # a limb piece is moved at most this far across its limb (60 until 2026-11-24: a dwarf gauntlet generated 150 mm in front of the forearm stayed 90 mm off)
CENTRE_FALLOFF_MM = 60.0   # ... the module around it follows over this
CENTRE_MODES = ('shear', 'rigid', 'shift', 'none')
CENTRE_MODE = 'shift'      # how a limb piece is moved onto the game limb (see centre_limb_pieces): 'shear' = per vertex, the offset fitted along the limb
#                            (the piece is sheared when the fit has a slope); 'rigid' = one swing about the upper (elbow / knee) end + one move;
#                            'shift' = one move (the fitted offset at the middle station); 'none' = not centred
#                            Default 'shift' since 2026-12-02 (user, after a survey of all 143 gauntlet units, 'shear' before): the shear moved the two
#                            ends of a limb opposite ways (hide_04 dwarf_female boot: knee end 18 mm back, foot 19 mm forward; gnome glove: hand 24 mm
#                            forward); 'shift' never does: feet better in 22 / worse in 4 units, shins and forearms stay centred, gloves about neutral.
CENTRE_RIGID_MAX_DEG = 15.0   # 'rigid': the piece is swung by at most this
CENTRE_SHIN_LEAN = True       # 'shift', the SHIN only (user 2026-12-05: "the whole top part of the boot is quite far back compared to where the leg is"): a
#                               boot generated leaning against the game shin is bent at the ankle onto it. 'shift' alone moves the whole piece by the
#                               offset at the middle station, so with a lean the ankle fits and the TOP of the shaft stays off the leg (padded_06 orc_male:
#                               9.5 degrees, the boot top 30-40 mm behind the knee). The shaft from the middle station up (the boot top above the knee
#                               included) is turned about the module line's middle point onto the game shin's direction, the turn fades out towards the
#                               ankle-side station, and the FOOT stays exactly where 'shift' puts it (the 2026-12-02 survey and Fit boot feet stay valid).
#                               Gloves / forearms are not leaned.
CENTRE_LEAN_MIN_DEG = 2.0     # ... a lean under this is left alone (survey of the armour boots: the median lean is about 2.5 degrees)
CENTRE_LEAN_MAX_DEG = 15.0    # ... and the shaft is turned by at most this
CENTRE_LEAN_MIN_STATIONS = 5  # ... only with section centres at this many of the 7 stations
CENTRE_LEAN_FIT_MM = 20.0     # ... and only when the straight line through the MODULE's section centres fits them this well (RMS): a worse fit is
#                               not a lean (a flap or a wide flared cuff in the sections, an ankle boot with no shaft), and its "angle" is not trusted.
#                               From the 150 armour boots published on 2026-12-05: RMS median 4.5 mm, 90 % under 12, the largest real shafts 13-17 mm;
#                               then a gap, and 29-35 mm for the four whose "lean" was wrong when looked at (chain_mail_05 dwarf_male 43 degrees: an
#                               ankle boot with a flap; magic_leather_08 / magic_chain_mail_03 / magic_plate_mail_15 orc_female: flared tops). The game
#                               shin's own line is not judged (its centres bow by up to 7 mm RMS on every boot of a race: the calf).
CENTRE_LEAN_MIN_GAIN_MM = 0.25  # ... and only when it brings the leg further INSIDE the boot: the mean depth of the shaft's vertices inside the game body
#                               must drop by at least this against the plain shift. The line through a leg's section centres is not its surface: on
#                               the stubby dwarf legs (the calf bulges backwards) aligning the lines turned a well-fitting boot top BACK off the knee
#                               (hide_04 dwarf_female: mean depth 1.7 -> 6.8 mm, the case that made 'shear' go on 2026-12-02), while on the long orc
#                               legs it is what the user asked for (padded_06 orc_male 2.2 -> 1.3 mm, magic_plate_mail_15 orc_male 1.3 -> 0.2).
#                               Of the 150 boots: 20 are bent (9 orc_male, 6 dwarf_male, 5 others), 67 lean 2 degrees or more and gain nothing, all four bad fits above lose.


def _section_centre(V, F, c, a, s):
    """Length-weighted centre of the section of (V, F) by the plane through c + s a with normal a (None when it misses)."""
    d = (V - c) @ a - s
    da = d[F]
    cut = ~((da > 0).all(1) | (da < 0).all(1))
    mids, lens = [], []
    for tri in F[cut]:
        pts = []
        for i in range(3):
            x, y = tri[i], tri[(i + 1) % 3]
            if (d[x] > 0) != (d[y] > 0):
                u = d[x] / (d[x] - d[y])
                pts.append(V[x] + u * (V[y] - V[x]))
        if len(pts) == 2:
            mids.append((pts[0] + pts[1]) / 2)
            lens.append(np.linalg.norm(pts[1] - pts[0]))
    if not lens or sum(lens) < 1e-3:
        return None
    return (np.array(mids) * np.array(lens)[:, None]).sum(0) / sum(lens)


def _swing(u, v, max_deg):
    """The rotation matrix that turns the unit vector u onto the unit vector v the short way (about u x v: a swing, no twist), by at most max_deg.
    Returns (R, the angle applied in degrees, capped)."""
    ax = np.cross(u, v)
    n = float(np.linalg.norm(ax))
    ang = float(np.arctan2(n, float(u @ v)))
    if n < 1e-12 or ang < 1e-12:
        return np.eye(3), 0., False
    capped = ang > np.radians(max_deg)
    ang = min(ang, float(np.radians(max_deg)))
    k = ax / n
    K = np.array([[0., -k[2], k[1]], [k[2], 0., -k[0]], [-k[1], k[0], 0.]])
    return np.eye(3) + np.sin(ang) * K + (1. - np.cos(ang)) * (K @ K), float(np.degrees(ang)), bool(capped)


def _shin_lean(o, X, sv, a, A_, ss_, mcs, gcs, cap, held, signed):
    """The 'shift' move `o` (one row per vertex X of the shin piece, all the same) with the shaft bent onto the game shin: (o', notes).
    Straight lines centre(s) = l[0] + s l[1] are fitted through the module's (mcs) and the game shin's (gcs) section centres at the stations
    ss_ (A_ = [1, s]). With R = the swing of the module line's direction onto the game line's (at most CENTRE_LEAN_MAX_DEG) and Pm = the
    module line at the middle station, the full alignment is x -> R (x - Pm) + Pm + t (t = the shift: it puts Pm on the game line across the
    limb) and a vertex takes o' = t + w (R - I)(x - Pm), w by its station sv (s grows from the knee to the ankle): 1 up to the middle station
    and everything above it (the boot top), a smoothstep down to 0 at the last (ankle-side) station, 0 beyond (the foot) and on the vertices
    `held` (the foot's, wherever their station is). Where w is 0 the row of `o` is returned untouched. The part of o' across the limb is at
    most `cap`. No lean (o returned as it is, notes say why): fewer than CENTRE_LEAN_MIN_STATIONS stations, a module line that fits its
    centres worse than CENTRE_LEAN_FIT_MM, a lean under CENTRE_LEAN_MIN_DEG, or a bend that does not bring the leg further inside the boot
    (`signed(P)` = the signed distance of points to the game body, negative inside: the mean depth inside the body of the vertices the bend
    moves must drop by CENTRE_LEAN_MIN_GAIN_MM; notes['inside_mm'] = [plain shift, with the lean]).
    notes['fit_rms_mm'] = [module line, game line, their offset]."""
    lm, *_ = np.linalg.lstsq(A_, mcs, rcond=None)
    lg, *_ = np.linalg.lstsq(A_, gcs, rcond=None)
    res = [(A_ @ l) - pts for l, pts in ((lm, mcs), (lg, gcs))]
    rms = [float(np.sqrt((r_ ** 2).sum(1).mean())) for r_ in (res[0], res[1], res[1] - res[0])]      # module line, game line, their offset
    um, ug = lm[1] / max(float(np.linalg.norm(lm[1])), 1e-12), lg[1] / max(float(np.linalg.norm(lg[1])), 1e-12)
    deg = float(np.degrees(np.arctan2(float(np.linalg.norm(np.cross(um, ug))), float(um @ ug))))
    notes = {'deg': round(deg, 2), 'stations': int(len(ss_)), 'fit_rms_mm': [round(x * 1000 / _DENS['anat'], 2) for x in rms]}
    if len(ss_) < CENTRE_LEAN_MIN_STATIONS:
        return o, notes | {'status': 'skipped', 'reason': f'section centres at {len(ss_)} stations only (needs {CENTRE_LEAN_MIN_STATIONS})'}
    if rms[0] > CENTRE_LEAN_FIT_MM / 1000 * _DENS['anat']:
        return o, notes | {'status': 'skipped', 'reason': f"the boot's section centres are not on a straight line (RMS over {CENTRE_LEAN_FIT_MM:g} mm)"}
    if deg < CENTRE_LEAN_MIN_DEG:
        return o, notes | {'status': 'skipped', 'reason': f'a lean under {CENTRE_LEAN_MIN_DEG:g} degrees'}
    R, applied, capped = _swing(um, ug, CENTRE_LEAN_MAX_DEG)
    s_mid, s_low = float((ss_.min() + ss_.max()) / 2), float(ss_.max())
    Pm = lm[0] + s_mid * lm[1]
    x_ = np.clip((sv - s_mid) / max(s_low - s_mid, 1e-9), 0., 1.)
    w = np.where(held, 0., 1. - x_ * x_ * (3. - 2. * x_))
    on = w > 0
    out = o.copy()
    new = o[on] + w[on, None] * ((X[on] - Pm) @ R.T - (X[on] - Pm))
    along = new @ a
    across = new - np.outer(along, a)
    n_ = np.linalg.norm(across, axis=1)
    over = n_ > cap
    across[over] *= (cap / n_[over])[:, None]
    out[on] = across + np.outer(along, a)
    inside = [float(np.maximum(-np.asarray(signed(X[on] + d_)), 0.).mean()) / _DENS['anat'] for d_ in (o[on], out[on])] if on.any() else [0., 0.]
    notes['inside_mm'] = [round(x * 1000, 2) for x in inside]
    if inside[0] - inside[1] < CENTRE_LEAN_MIN_GAIN_MM / 1000:
        return o, notes | {'status': 'skipped', 'reason': 'the bend does not bring the leg further inside the boot'}
    return out, notes | {'status': 'ok', 'applied_deg': round(applied, 2), 'capped': capped, 'move_capped': int(over.sum()),
                         'blend_stations': [round(s_mid, 4), round(s_low, 4)], 'pivot': [round(float(x), 4) for x in Pm],
                         'vertices': {'full': int((w >= 1).sum()), 'blend': int(((w > 0) & (w < 1)).sum()), 'foot': int((w <= 0).sum())},
                         'top_moved_mm': round(float(np.linalg.norm(out - o, axis=1).max() * 1000), 1)}


def centre_limb_pieces(m, body, side='r'):
    """A gauntlet / boot module's generator puts the covered limb where it likes (no bare skin there to align with): each garment piece on the
    forearm / shin is moved across the limb so its cross-section centres (middle 60 % of the game limb) match the game limb's; the rest of the
    module follows over CENTRE_FALLOFF_MM. How the piece is moved is CENTRE_MODE:
      'shear'  the offset is fitted as o0 + o1 s along the limb and applied per vertex at its own s (clipped to the stations), so a tilt is followed
               by SHEARING the piece: its two ends move differently (the hand / foot past the last station take that end's offset);
      'rigid'  straight lines are fitted through the module's and the game limb's section centres; the piece (with its hand / foot) is swung about
               the module line's point at the upper station (elbow / knee end) so the directions agree (at most CENTRE_RIGID_MAX_DEG), then moved
               across the limb so the middle stations meet;
      'shift'  the piece is moved by the fitted offset at the middle station (no slope, no turn); with CENTRE_SHIN_LEAN the SHIN piece is also
               bent onto the game shin (`_shin_lean`: the shaft from the middle station up is turned onto the game shin's direction, fading out
               to the ankle-side station; the foot is exactly where the plain shift puts it; notes[limb]['lean']);
      'none'   nothing is moved.
    The moves are across the limb only (the lean's turn aside) and at most CENTRE_MAX_MM. Returns notes (per limb: mode, and what was applied)."""
    if CENTRE_MODE not in CENTRE_MODES:
        raise ValueError(f'CENTRE_MODE must be one of {CENTRE_MODES}, got {CENTRE_MODE!r}')
    if CENTRE_MODE == 'none':
        return {'mode': 'none'}
    pn = body.part_names
    garm = m.role != SKIN
    pairs = face_adjacency(m.F, garm)
    lab = components(len(m.F), pairs, garm)
    vpart = body.measure(m.V)['part']
    D = np.zeros_like(m.V)
    moved_any = np.zeros(len(m.V), bool)
    notes = {}
    for limb, main, extra in (('forearm', f'forearm_stretch.{side}', f'hand.{side}'), ('shin', f'leg_stretch.{side}', f'foot.{side}')):
        if main not in pn:
            continue
        ids = [pn.index(main)] + ([pn.index(extra)] if extra in pn else [])
        fm = body.part == pn.index(main)
        if fm.sum() < 4:
            continue
        GV = body.V[np.unique(body.F[fm])]
        c = GV.mean(0)
        # the limb axis runs joint to joint (elbow -> wrist, knee -> ankle). The main direction of the part's vertices was used before,
        # but a stubby part is wider than long (dwarf shins, gnome forearms: 66-87 degrees off), and centring "across" such an axis moved
        # every dwarf boot ~60 mm UP the leg (user, 2026-11-24: "the boots are way higher ... feet sticking out the bottom")
        up = {'forearm': f'arm_stretch.{side}', 'shin': f'thigh_stretch.{side}'}[limb]
        vm = set(body.F[fm].ravel())
        a, axis_from = None, 'joints'
        if up in pn and extra in pn and (body.part == pn.index(up)).any() and (body.part == pn.index(extra)).any():
            J1 = _joint(body, vm, set(body.F[body.part == pn.index(up)].ravel()))
            J2 = _joint(body, vm, set(body.F[body.part == pn.index(extra)].ravel()))
            if np.linalg.norm(J2 - J1) > 1e-3:
                a = (J2 - J1) / np.linalg.norm(J2 - J1)
        if a is None:
            w_, vec = np.linalg.eigh(np.cov((GV - c).T))
            a, axis_from = vec[:, -1], 'principal axis (no joints)'
        sg = (GV - c) @ a
        s0, s1 = sg.min(), sg.max()
        comps = [k for k in np.unique(lab[lab >= 0]) if np.isin(vpart[np.unique(m.F[lab == k])], ids).mean() > .5]
        if not comps:
            continue
        pf = np.isin(lab, comps)
        sl = np.linspace(s0 + .2 * (s1 - s0), s1 - .2 * (s1 - s0), 7)
        offs, ss_, gcs, mcs = [], [], [], []
        for s_ in sl:
            gc = _section_centre(body.V, body.F[fm], c, a, s_)
            mc = _section_centre(m.V, m.F[pf], c, a, s_)
            if gc is None or mc is None:
                continue
            o = gc - mc
            offs.append(o - (o @ a) * a)
            ss_.append(s_)
            gcs.append(gc)
            mcs.append(mc)
        if len(offs) < 3:
            notes[limb] = 'too few sections'
            continue
        offs, ss_ = np.array(offs), np.array(ss_)
        A_ = np.c_[np.ones(len(ss_)), ss_]
        coef, *_ = np.linalg.lstsq(A_, offs, rcond=None)
        verts = np.unique(m.F[pf])
        cap = CENTRE_MAX_MM / 1000 * _DENS['anat']
        applied = {}
        if CENTRE_MODE == 'shear':
            sv = np.clip((m.V[verts] - c) @ a, ss_.min(), ss_.max())
            o = coef[0][None] + sv[:, None] * coef[1][None]
            o -= np.outer(o @ a, a)
            n_ = np.linalg.norm(o, axis=1, keepdims=True)
            o = np.where(n_ > (CENTRE_MAX_MM / 1000 * _DENS['anat']), o * ((CENTRE_MAX_MM / 1000 * _DENS['anat'])) / np.maximum(n_, 1e-12), o)
        else:
            s_up, s_mid = float(ss_.min()), float((ss_.min() + ss_.max()) / 2)

            def capped_across(t):                      # a move across the limb, at most CENTRE_MAX_MM
                t = t - (t @ a) * a
                n = float(np.linalg.norm(t))
                return (t * cap / n, True) if n > cap else (t, False)
            if CENTRE_MODE == 'shift':
                t, t_capped = capped_across(coef[0] + s_mid * coef[1])
                o = np.repeat(t[None], len(verts), 0)
                if limb == 'shin' and CENTRE_SHIN_LEAN:
                    held = np.isin(vpart[verts], [pn.index(extra)]) if extra in pn else np.zeros(len(verts), bool)
                    o, applied['lean'] = _shin_lean(o, m.V[verts], (m.V[verts] - c) @ a, a, A_, ss_, np.array(mcs), np.array(gcs), cap, held,
                                                    lambda P: body.measure(P)['d'])
            else:                                      # 'rigid'
                lm, *_ = np.linalg.lstsq(A_, np.array(mcs), rcond=None)      # the lines centre(s) = l[0] + s l[1] through the section centres
                lg, *_ = np.linalg.lstsq(A_, np.array(gcs), rcond=None)
                R, deg, r_capped = _swing(lm[1] / np.linalg.norm(lm[1]), lg[1] / np.linalg.norm(lg[1]), CENTRE_RIGID_MAX_DEG)
                P = lm[0] + s_up * lm[1]               # the pivot: the module line at the upper station
                mid = P + R @ (lm[0] + s_mid * lm[1] - P)
                t, t_capped = capped_across(lg[0] + s_mid * lg[1] - mid)
                o = (m.V[verts] - P) @ R.T + P + t - m.V[verts]
                applied |= {'rotation_deg': round(deg, 2), 'rotation_capped': r_capped, 'pivot': [round(float(x), 4) for x in P]}
            applied |= {'translation_mm': [round(float(x), 1) for x in t * 1000], 'translation_capped': t_capped}
        D[verts] = o
        moved_any[verts] = True
        notes[limb] = {'pieces': len(comps), 'axis': axis_from, 'offset_mm': [round(float(x), 1) for x in np.median(offs, 0) * 1000],
                       'moved_mm_max': round(float(np.linalg.norm(o, axis=1).max() * 1000), 1), 'mode': CENTRE_MODE,
                       'slope_mm_per_m': [round(float(x), 1) for x in coef[1] * 1000]} | applied
    if moved_any.any():
        e = np.unique(np.sort(np.concatenate([m.F[:, [0, 1]], m.F[:, [1, 2]], m.F[:, [2, 0]]]), axis=1), axis=0)
        w = np.linalg.norm(m.V[e[:, 0]] - m.V[e[:, 1]], axis=1) + 1e-9
        G = sparse.coo_matrix((np.r_[w, w], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(len(m.V), len(m.V))).tocsr()
        src_v = np.flatnonzero(moved_any)
        dist, _, src = csgraph.dijkstra(G, directed=False, indices=src_v, min_only=True, return_predecessors=True)
        t = np.clip(np.where(np.isfinite(dist), dist, np.inf) / ((CENTRE_FALLOFF_MM / 1000 * _DENS['anat'])), 0., 1.)
        fall = 1. - t * t * (3. - 2. * t)
        ok = ~moved_any & (src >= 0) & (fall > 0)
        D[ok] = fall[ok, None] * D[src[ok]]
        m.V = m.V + D
    return notes


# ----------------------------------------------------------------------------------------------- glove hand fit

HAND_FIT = True            # the layer builder also builds the hand-fitted glove pair (lower_arm_handfit.r/.l, layers.py); False: never
HAND_FIT_MAX_DEG = 25.0    # the hand is turned about the wrist by at most this
HAND_FIT_BLEND_MM = 15.0   # the turn fades in over 2 x this, centred on the wrist: nothing at 15 mm before it, all of it 15 mm past it
HAND_FIT_REACH = 1.6       # only garment (and module vertices) within this many hand lengths of the wrist counts / moves
HAND_FIT_STATIONS = (0.2, 0.85, 8)   # slab positions along the game hand (fractions of its length from the wrist): start, stop, number
HAND_FIT_SLAB = 0.06       # a slab is this fraction of the hand length either side of its station
HAND_FIT_MIN_SAMPLES = 10  # a station needs this many surface samples on the game hand AND on the glove
HAND_FIT_MIN_STATIONS = 4
HAND_FIT_SAMPLES = (6000, 20000)     # area-weighted surface samples of the game hand / of the glove (fixed seeds: builds are deterministic)


def _surface_samples(T, n, seed):
    """n area-weighted random points on the triangles T (k, 3, 3), from a fixed seed."""
    ar = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    rg = np.random.default_rng(seed)
    i = rg.choice(len(T), n, p=ar / ar.sum())
    u, v = rg.random((2, n))
    k = u + v > 1
    u[k], v[k] = 1 - u[k], 1 - v[k]
    return T[i, 0] + u[:, None] * (T[i, 1] - T[i, 0]) + v[:, None] * (T[i, 2] - T[i, 0])


def fit_glove_hand(m, body, side='r'):
    """A gloved hand the generator posed differently from the game hand (breastplate_07 elf_female: the glove's fingers point straight where the
    bare left hand, which pins the alignment, angles down: the game hand pokes out under the fingers, 11-17 mm) is turned about the wrist onto the
    game hand. Run on a COPY of the module after `centre_limb_pieces` (which centres the forearm and lets the hand follow rigidly); `m.V` is changed.
    The wrist J2 and elbow J1 are the joints of the game forearm; a = the forearm axis; L = the game hand's reach past the wrist along a. At
    stations f L (f = HAND_FIT_STATIONS) the bounding-box centres of the game hand's and the glove's surface samples in a slab are compared: the
    offset d (across a) is fitted as d(s) = s w (a line through the wrist), the hand is turned about J2, about a x w, by atan |w| (at most
    HAND_FIT_MAX_DEG). Module vertices turn with a smoothstep weight over the wrist (HAND_FIT_BLEND_MM) and not at all farther than HAND_FIT_REACH
    hand lengths from it, so the forearm, boots, legs and torso stay. Returns notes {status 'ok' | 'skipped', reason?, angle_deg, capped,
    tip_offset_mm, centre_offset_mm_before / _after, stations}."""
    pn = body.part_names
    names = {k: f'{n}.{side}' for k, n in (('fore', 'forearm_stretch'), ('hand', 'hand'), ('up', 'arm_stretch'))}
    for n in names.values():
        if n not in pn or not (body.part == pn.index(n)).any():
            return {'status': 'skipped', 'reason': f'the game body has no {n}'}
    fa, ha, up = (pn.index(names[k]) for k in ('fore', 'hand', 'up'))
    vf = set(body.F[body.part == fa].ravel())
    J2 = _joint(body, vf, set(body.F[body.part == ha].ravel()))
    J1 = _joint(body, vf, set(body.F[body.part == up].ravel()))
    if np.linalg.norm(J2 - J1) < 1e-3:
        return {'status': 'skipped', 'reason': 'the forearm has no usable axis'}
    a = (J2 - J1) / np.linalg.norm(J2 - J1)
    H = _surface_samples(body.V[body.F[body.part == ha]], HAND_FIT_SAMPLES[0], 0)
    L = float(((H - J2) @ a).max())
    if L < 1e-3:
        return {'status': 'skipped', 'reason': 'the game hand does not reach past the wrist'}
    near = np.linalg.norm(m.V - J2, axis=1) < HAND_FIT_REACH * L
    garm = (m.role != SKIN) & near[m.F].all(1)
    if not garm.any():
        return {'status': 'skipped', 'reason': 'no garment near the wrist'}
    G = _surface_samples(m.V[m.F[garm]], HAND_FIT_SAMPLES[1], 1)
    bbc = lambda P: (P.min(0) + P.max(0)) / 2    # noqa: E731
    ss, ds = [], []
    f0, f1, nst = HAND_FIT_STATIONS
    for f in np.linspace(f0, f1, nst):
        s = f * L
        h = H[np.abs((H - J2) @ a - s) < HAND_FIT_SLAB * L]
        g = G[np.abs((G - J2) @ a - s) < HAND_FIT_SLAB * L]
        if len(h) < HAND_FIT_MIN_SAMPLES or len(g) < HAND_FIT_MIN_SAMPLES:
            continue
        d = bbc(h) - bbc(g)
        ss.append(s)
        ds.append(d - (d @ a) * a)
    if len(ss) < HAND_FIT_MIN_STATIONS:
        return {'status': 'skipped', 'reason': f'only {len(ss)} of {nst} hand stations have enough surface on both the game hand and the glove '
                                              f'(need {HAND_FIT_MIN_STATIONS})', 'stations': len(ss)}
    ss, ds = np.array(ss), np.array(ds)
    w = (ss[:, None] * ds).sum(0) / (ss ** 2).sum()
    raw = float(np.degrees(np.arctan(np.linalg.norm(w))))
    ang = min(raw, HAND_FIT_MAX_DEG)
    before = float(np.linalg.norm(ds, axis=1).mean()) * 1000
    after = float(np.linalg.norm(ds - ss[:, None] * w[None], axis=1).mean()) * 1000
    notes = {'status': 'ok', 'angle_deg': round(ang, 2), 'capped': bool(raw > HAND_FIT_MAX_DEG), 'tip_offset_mm': round(float(np.linalg.norm(w)) * L * 1000, 1),
             'centre_offset_mm_before': round(before, 1), 'centre_offset_mm_after': round(after, 1), 'stations': len(ss)}
    if np.linalg.norm(w) < 1e-9 or ang <= 0:
        return notes
    axis = np.cross(a, w)
    axis /= np.linalg.norm(axis)
    blend = HAND_FIT_BLEND_MM / 1000 * _DENS['anat']
    wt = np.clip(((m.V - J2) @ a + blend) / (2 * blend), 0., 1.)
    wt = wt * wt * (3. - 2. * wt)
    wt[~near] = 0.
    mv = np.flatnonzero(wt > 0)                                      # the others keep their exact coordinates
    th = (np.radians(ang) * wt[mv])[:, None]                         # per-vertex turn about the one axis: Rodrigues' formula
    r = m.V[mv] - J2
    V = m.V.copy()
    V[mv] = J2 + r * np.cos(th) + np.cross(axis[None], r) * np.sin(th) + axis[None] * (r @ axis)[:, None] * (1. - np.cos(th))
    m.V = V
    return notes


# ----------------------------------------------------------------------------------------------- boot foot fit

FOOT_FIT = True               # the layer builder also builds the foot-fitted boot pair (lower_leg_footfit.r/.l, layers.py); False: never
FOOT_FIT_MAX_DEG = 20.0       # the boot foot is turned about the vertical through the ankle by at most this
FOOT_FIT_MAX_MM = 40.0        # ... moved across the foot by at most this
FOOT_FIT_MAX_ALONG_MM = 60.0  # ... along it by at most this
FOOT_FIT_MAX_UP_MM = 30.0     # ... and up / down by at most this
FOOT_FIT_STRETCH = 1.25       # ... and lengthened along the foot (about its own middle) by at most this factor; never shortened
FOOT_FIT_GROW = (1.25, 1.25)  # ... and made taller (about the game sole) / wider (about the game foot's middle line) by at most these; never smaller
FOOT_FIT_BLEND = 0.45         # the move is whole up to the ankle joint's height and fades (smoothstep) to nothing over this fraction of the shin above it
FOOT_FIT_REACH = 1.6          # only module vertices within this many foot reaches (ankle to the farthest foot point, on the ground plan) of the ankle move
FOOT_FIT_STATIONS = (0.12, 0.88, 9)  # (start guess) slab positions along the game foot (fractions of the stretch both feet cover): start, stop, number
FOOT_FIT_SLAB = 0.06          # a slab is this fraction of the foot length either side of its station
FOOT_FIT_MIN_SAMPLES = 10     # a station needs this many surface samples on the game foot AND on the boot
FOOT_FIT_MIN_STATIONS = 4
FOOT_FIT_SAMPLES = (6000, 20000, 600, 250)  # area-weighted surface samples: game foot / boot foot (start guess); game foot (not its sole) / lower shin
#                                              for the objective (fixed seeds: builds are deterministic)
FOOT_FIT_END_PCT = 0.5        # the boot's heel / toe end and sole are this percentile of its samples (a stray triangle is not its end)
FOOT_FIT_HEEL_MM = 4.0        # (start guess) the boot's back end at least this far behind the game heel, its front end this far in front of the toe
FOOT_FIT_SOLE_MM = 1.0        # the boot's sole is put this far below the game sole
FOOT_FIT_SHIN_WEIGHT = 0.5    # objective: mean outside distance (mm) of the game foot + this x that of the lower shin (below the blend's top) ...
FOOT_FIT_COST_MM = 0.02       # ... + this per mm moved along / across (a move must buy coverage) ...
FOOT_FIT_COST_DEG = 0.05      # ... + this per degree turned ...
FOOT_FIT_COST_STRETCH = 10.0  # ... + this x (stretch - 1) and x (each growth - 1) ...
FOOT_FIT_COST_SINK = 0.05     # ... + this per mm a boot sunk below the game sole is left there (lifting it can bare the foot's lower edges) ...
FOOT_FIT_COST_ENDS = 0.1      # ... + this per mm the boot's back end is short of the game heel or its front end of the game toe (the small heel counts
#                               little in the area mean, but a heel sticking out behind the boot is what is seen)
FOOT_FIT_STEPS = ((8.0, 6.0, 3.0, 0.04, 0.04, 0.04, 4.0), (2.0, 2.0, 1.0, 0.02, 0.02, 0.02, 1.0))   # pattern search: first / last step of (along mm,
#                                                                                       across mm, yaw deg, stretch, taller, wider, up mm)
FOOT_FIT_MAX_EVALS = 150
FOOT_FIT_MIN_GAIN_MM = 0.3    # a fit whose objective is not at least this much better than leaving the boot (both up-rule moves included) is not made
FOOT_FIT_MIN_MOVE_MM = 0.5    # a fit that moves nothing by this much is not made


def fit_boot_foot(m, body, side='r'):
    """A boot whose foot the generator did not make follow the game foot (hide_04_scrap_fur_jerkin dwarf_female: the boot foot lies outward and
    forward of the game foot and the game heel stays ~72 mm bare behind the boot; orc_male: the boot heel ~50 mm in front of the game heel) is
    moved, turned and scaled onto the game foot about the ankle, so the game foot is covered by the boot. The result is an OPTIONAL second boot
    pair (`lower_leg_footfit.r/.l`, layers.py) the user picks per race; the plain boots are never changed. Run on a COPY of the module after
    `centre_limb_pieces` (which centres the shin and lets the foot follow); `m.V` is changed.
    Frame: A = the game ankle (joint of the shin and the foot), K = the knee; up = Z; f = the main direction of the game foot on the ground plan,
    towards the toe (the end farther from A); l = up x f (across the foot). The boot foot = the module's garment below the ankle's height, within
    FOOT_FIT_REACH of A on the ground plan, on this leg's side.
    The move (a vertex's weight w: 1 up to the ankle's height, smoothstep to 0 at FOOT_FIT_BLEND of the shin above it, 0 out of reach / on the
    other leg's side): stretch along f by (k - 1) about the boot foot's middle, turn about the vertical through A by yaw, then shift by
    along f + across l + up Z, then made taller about the game sole and wider about the game foot's middle line; every term times w.
      up       rule: the boot sole (FOOT_FIT_END_PCT percentile) FOOT_FIT_SOLE_MM under the game sole (at most FOOT_FIT_MAX_UP_MM). A boot floating
               above the game sole is lowered by the rule (fixed); a boot sunk below it may be lifted by 0 .. the rule (a search variable, each mm
               left sunk costs FOOT_FIT_COST_SINK): lifting a deep boot bares the game foot's lower edges (builds: hide_04 human_female, elf_*).
      start    v1's guess: yaw and across from the across-the-foot offsets of slab centres along f, stretch where the boot is shorter than the foot,
               along so the boot's ends cover the game heel and toe (centred when it cannot).
      search   from the better of no move and the guess, a compass search over (along, across, yaw, stretch) within the caps minimises
               J = mean outside distance (mm) of game foot samples (not the sole) + FOOT_FIT_SHIN_WEIGHT x that of lower-shin samples
                   + FOOT_FIT_COST_* x the size of the move,
               the outside distance being the signed distance to the module's surface near the foot (bf.Body.measure, pseudonormal sign).
    The fit is made only when J beats no move (up rule alone) by FOOT_FIT_MIN_GAIN_MM; else status 'skipped', reason 'already fits'.
    Returns notes {status, reason?, yaw_deg, across_mm, along_mm, up_mm, stretch, capped [..], start {..}, evals, objective_mm {none, start, fit},
    foot_out_pct / foot_out_mean_mm {before, after}, shin_out_mean_mm {before, after}, heel_cover_mm / toe_cover_mm {before, after}
    (boot end beyond the game end, negative = the game foot sticks out), boot_len_mm, foot_len_mm, moved_mm_max}."""
    pn = body.part_names
    names = {k: f'{n}.{side}' for k, n in (('shin', 'leg_stretch'), ('foot', 'foot'), ('thigh', 'thigh_stretch'))}
    for n in names.values():
        if n not in pn or not (body.part == pn.index(n)).any():
            return {'status': 'skipped', 'reason': f'the game body has no {n}'}
    sh, fo, th = (pn.index(names[k]) for k in ('shin', 'foot', 'thigh'))
    vs = set(body.F[body.part == sh].ravel())
    A = _joint(body, vs, set(body.F[body.part == fo].ravel()))
    K = _joint(body, vs, set(body.F[body.part == th].ravel()))
    rise = float(K[2] - A[2])
    if rise < 1e-3:
        return {'status': 'skipped', 'reason': 'the shin has no usable height'}
    mm = _DENS['anat'] / 1000
    H = _surface_samples(body.V[body.F[body.part == fo]], FOOT_FIT_SAMPLES[0], 0)
    f2 = np.linalg.eigh(np.cov((H[:, :2] - H[:, :2].mean(0)).T))[1][:, -1]
    sA = (H[:, :2] - A[:2]) @ f2
    if sA.max() < -sA.min():                                         # the toe is the end farther from the ankle
        f2 = -f2
    f = np.array([f2[0], f2[1], 0.])
    up = np.array([0., 0., 1.])
    lat = np.cross(up, f)
    hs, ht = (H - A) @ f, (H - A) @ lat
    g0, g1, gz = float(hs.min()), float(hs.max()), float(H[:, 2].min())
    L = g1 - g0
    if L < 1e-3:
        return {'status': 'skipped', 'reason': 'the game foot has no length'}
    reach = FOOT_FIT_REACH * float(np.linalg.norm(H[:, :2] - A[:2], axis=1).max())
    other = f'foot.{"l" if side == "r" else "r"}'
    mid = None
    if other in pn and (body.part == pn.index(other)).any():        # never the other leg: this side of the plane half way between the feet
        mid = (H[:, 0].mean() + body.V[np.unique(body.F[body.part == pn.index(other)]), 0].mean()) / 2

    def weight(P):
        """The move's weight at points P: 1 up to the ankle's height, smoothstep to 0 at FOOT_FIT_BLEND of the shin above, 0 out of reach."""
        w = np.clip((P[:, 2] - A[2]) / (FOOT_FIT_BLEND * rise), 0., 1.)
        w = 1. - w * w * (3. - 2. * w)
        w[np.linalg.norm(P[:, :2] - A[:2], axis=1) >= reach] = 0.
        if mid is not None:
            w[(P[:, 0] - mid) * (A[0] - mid) <= 0] = 0.
        return w

    wt = weight(m.V)
    near = wt > 0
    garm = (m.role != SKIN) & (near & (m.V[:, 2] < A[2]))[m.F].all(1)
    if not garm.any():
        return {'status': 'skipped', 'reason': 'no garment below the ankle'}
    G0 = _surface_samples(m.V[m.F[garm]], FOOT_FIT_SAMPLES[1], 1)
    q = FOOT_FIT_END_PCT

    def ends(G):
        return tuple(float(x) for x in np.percentile((G - A) @ f, (q, 100 - q)))

    bm = sum(ends(G0)) / 2                                            # the stretch's fixed point along f (from A): the boot foot's middle
    upd = float(np.clip(gz - FOOT_FIT_SOLE_MM * mm - float(np.percentile(G0[:, 2], q)), -FOOT_FIT_MAX_UP_MM * mm, FOOT_FIT_MAX_UP_MM * mm))
    up_capped = abs(gz - FOOT_FIT_SOLE_MM * mm - float(np.percentile(G0[:, 2], q))) > FOOT_FIT_MAX_UP_MM * mm

    cl = float(ht.min() + ht.max()) / 2                               # the game foot's middle line across f (from A)
    zs = gz - FOOT_FIT_SOLE_MM * mm                                   # the boot sole's height

    def move(P, w, x):
        """P (n,3) moved by x = (along, across, yaw rad, stretch, taller, wider, up) with weights w (n,)."""
        s, t, th_, k, kz, kw, u = x
        r = P - A
        r = r + (w * (k - 1.) * (r @ f - bm))[:, None] * f
        a = th_ * w                                                  # the turn f -> lat is the positive one about up (lat = up x f)
        c, si = np.cos(a), np.sin(a)
        rf, rl = r @ f, r @ lat
        r = r + ((c - 1) * rf - si * rl)[:, None] * f + (si * rf + (c - 1) * rl)[:, None] * lat
        r = r + w[:, None] * (s * f + t * lat + u * up)[None]
        r = r + (w * (kw - 1.) * (r @ lat - cl))[:, None] * lat + (w * (kz - 1.) * (r[:, 2] + A[2] - zs))[:, None] * up
        return A + r

    one = np.ones(len(G0))

    # ---- start guess (v1): slab centres across the foot, ends along it
    def offsets(G):
        gs, gt = (G - A) @ f, (G - A) @ lat
        b0, b1 = ends(G)
        lo, hi = max(g0, b0), min(g1, b1)
        ss, ds = [], []
        if hi - lo < .25 * L:
            return np.array(ss), np.array(ds)
        f0, f1, nst = FOOT_FIT_STATIONS
        for fr in np.linspace(f0, f1, nst):
            s = lo + fr * (hi - lo)
            h = ht[np.abs(hs - s) < FOOT_FIT_SLAB * L]
            g = gt[np.abs(gs - s) < FOOT_FIT_SLAB * L]
            if len(h) < FOOT_FIT_MIN_SAMPLES or len(g) < FOOT_FIT_MIN_SAMPLES:
                continue
            ss.append(s)
            ds.append((h.min() + h.max()) / 2 - (g.min() + g.max()) / 2)
        return np.array(ss), np.array(ds)

    caps = np.array([FOOT_FIT_MAX_ALONG_MM * mm, FOOT_FIT_MAX_MM * mm, np.radians(FOOT_FIT_MAX_DEG)])
    # up: a boot floating above the game sole is lowered onto it (fixed); a boot sunk below it may be lifted up to it, as far as that pays
    lo_b = np.array([-caps[0], -caps[1], -caps[2], 1., 1., 1., min(upd, 0.)])
    hi_b = np.array([caps[0], caps[1], caps[2], max(FOOT_FIT_STRETCH, 1.), max(FOOT_FIT_GROW[0], 1.), max(FOOT_FIT_GROW[1], 1.), upd])
    ss, ds = offsets(G0)
    start = None
    if len(ss) >= FOOT_FIT_MIN_STATIONS:
        yaw = float(np.arctan(np.polyfit(ss, ds, 1)[0]))
        x = np.array([0., 0., yaw, 1., 1., 1., upd])
        _, ds2 = offsets(move(G0, one, x))
        x[1] = float(ds2.mean()) if len(ds2) else 0.
        b0, b1 = ends(G0)
        x[3] = (L + 2 * FOOT_FIT_HEEL_MM * mm) / max(b1 - b0, 1e-6)
        x = np.clip(x, lo_b, hi_b)
        b0, b1 = ends(move(G0, one, x))
        t_hi, t_lo = g0 - FOOT_FIT_HEEL_MM * mm - b0, g1 + FOOT_FIT_HEEL_MM * mm - b1
        x[0] = float(np.clip(0., t_lo, t_hi)) if t_lo < t_hi else (t_lo + t_hi) / 2
        start = np.clip(x, lo_b, hi_b)

    # ---- objective: the game foot (not its sole) and lower shin outside the module surface near the foot
    Tf = body.V[body.F[body.part == fo]]
    nf = np.cross(Tf[:, 1] - Tf[:, 0], Tf[:, 2] - Tf[:, 0])
    Tf = Tf[nf[:, 2] / np.maximum(np.linalg.norm(nf, axis=1), 1e-30) > -.5]
    Pf = _surface_samples(Tf, FOOT_FIT_SAMPLES[2], 2)
    Ts = body.V[body.F[body.part == sh]]
    Ts = Ts[Ts[:, :, 2].min(1) < A[2] + FOOT_FIT_BLEND * rise]
    Ps = _surface_samples(Ts, FOOT_FIT_SAMPLES[3], 3)
    Ps = Ps[Ps[:, 2] < A[2] + FOOT_FIT_BLEND * rise]
    near_xy = (np.linalg.norm(m.V[:, :2] - A[:2], axis=1) < 1.25 * reach) & (m.V[:, 2] < A[2] + .8 * rise)
    Floc = m.F[near_xy[m.F].all(1)]                                  # the module surface the objective measures against (cheaper than all of it)
    used = np.unique(Floc)
    remap = np.full(len(m.V), -1)
    remap[used] = np.arange(len(used))
    Gb = bf.Body(m.V[used], remap[Floc], np.zeros(len(Floc), int), ['x'])   # built once: the samples are mapped back instead of moving the mesh
    Pall = np.r_[Pf, Ps]

    def outside(x):
        """Outside distances (mm, >= 0) of the foot / shin samples from the MOVED module surface: each sample p is mapped back through the move
        (q with move(q) = p, fixed-point iteration; the move is a smooth near-identity field) and measured against the unmoved surface."""
        Q = Pall.copy()
        for _ in range(8):
            Q = Pall - (move(Q, weight(Q), x) - Q)
        d = Gb.measure(Q)['d'] / mm
        return np.clip(d[:len(Pf)], 0., None), np.clip(d[len(Pf):], 0., None)

    cache = {}

    def J(x):
        key = tuple(np.round(x, 7))
        if key not in cache:
            df, dsh = outside(x)
            cost = df.mean() + FOOT_FIT_SHIN_WEIGHT * (dsh.mean() if len(dsh) else 0.)
            cost += FOOT_FIT_COST_MM * (abs(x[0]) + abs(x[1])) / mm + FOOT_FIT_COST_DEG * abs(np.degrees(x[2])) + FOOT_FIT_COST_STRETCH * (x[3:6] - 1.).sum()
            cost += FOOT_FIT_COST_SINK * (upd - x[6]) / mm                     # the boot sole left below the game sole
            e0, e1 = ends(move(G0, one, x))
            cost += FOOT_FIT_COST_ENDS * (max(0., e0 - g0) + max(0., g1 - e1)) / mm
            cache[key] = float(cost)
        return cache[key]

    x0 = np.clip(np.array([0., 0., 0., 1., 1., 1., 0.]), lo_b, hi_b)   # no move (but a floating boot lowered)
    j0 = J(x0)
    js = J(start) if start is not None else np.inf
    x, jx = (start.copy(), js) if js < j0 else (x0.copy(), j0)
    unit = np.array([mm, mm, np.radians(1.), 1., 1., 1., mm])
    step, last = np.array(FOOT_FIT_STEPS[0]) * unit, np.array(FOOT_FIT_STEPS[1]) * unit
    while len(cache) < FOOT_FIT_MAX_EVALS:
        better = False
        for i in range(len(x)):
            for sg in (1., -1.):
                y = x.copy()
                y[i] = np.clip(y[i] + sg * step[i], lo_b[i], hi_b[i])
                if y[i] == x[i]:
                    continue
                jy = J(y)
                if jy < jx - 1e-6:
                    x, jx, better = y, jy, True
                    break
        if not better:
            if (step <= last + 1e-12).all():
                break
            step = np.maximum(step / 2, last)
    df0, ds0 = outside(np.array([0., 0., 0., 1., 1., 1., 0.]))      # "before" = the boot as it is
    df1, ds1 = outside(x)
    G1 = move(G0, one, x)
    b0, b1 = ends(G0)
    c0, c1 = ends(G1)
    capped = [n for n, v, c in zip(('along', 'across', 'yaw'), x[:3], hi_b[:3]) if abs(v) >= c - 1e-9]
    capped += [n for n, v, c in zip(('stretch', 'taller', 'wider'), x[3:6], hi_b[3:6]) if c > 1. and v >= c - 1e-9]
    capped += ['up'] if up_capped else []
    notes = {'status': 'ok', 'yaw_deg': round(float(np.degrees(x[2])), 2), 'across_mm': round(float(x[1] / mm), 1), 'along_mm': round(float(x[0] / mm), 1),
             'up_mm': round(float(x[6]) / mm, 1), 'up_rule_mm': round(float(upd / mm), 1), 'stretch': round(float(x[3]), 3), 'taller': round(float(x[4]), 3), 'wider': round(float(x[5]), 3), 'capped': capped, 'evals': len(cache),
             'start': None if start is None else {'yaw_deg': round(float(np.degrees(start[2])), 2), 'across_mm': round(float(start[1] / mm), 1),
                                                  'along_mm': round(float(start[0] / mm), 1), 'stretch': round(float(start[3]), 3)},
             'objective_mm': {'none': round(j0, 2), 'start': None if start is None else round(js, 2), 'fit': round(jx, 2)},
             'foot_out_pct': {'before': round(float((df0 > .05).mean() * 100), 1), 'after': round(float((df1 > .05).mean() * 100), 1)},
             'foot_out_mean_mm': {'before': round(float(df0.mean()), 2), 'after': round(float(df1.mean()), 2)},
             'shin_out_mean_mm': {'before': round(float(ds0.mean()), 2) if len(ds0) else None, 'after': round(float(ds1.mean()), 2) if len(ds1) else None},
             'heel_cover_mm': {'before': round(float((g0 - b0) / mm), 1), 'after': round(float((g0 - c0) / mm), 1)},
             'toe_cover_mm': {'before': round(float((b1 - g1) / mm), 1), 'after': round(float((c1 - g1) / mm), 1)},
             'boot_len_mm': round(float((b1 - b0) / mm), 1), 'foot_len_mm': round(float(L / mm), 1)}
    jnone = float(df0.mean() + FOOT_FIT_SHIN_WEIGHT * (ds0.mean() if len(ds0) else 0.) + FOOT_FIT_COST_ENDS * (max(0., b0 - g0) + max(0., g1 - b1)) / mm)
    notes['objective_mm']['as_is'] = round(jnone, 2)
    if jx > jnone - FOOT_FIT_MIN_GAIN_MM:
        return notes | {'status': 'skipped', 'reason': f'already fits: the fit would gain {jnone - jx:.2f} mm (need {FOOT_FIT_MIN_GAIN_MM})'}
    mv = np.flatnonzero(wt > 0)                                      # the others keep their exact coordinates
    D = move(m.V[mv], wt[mv], x) - m.V[mv]
    notes['moved_mm_max'] = round(float(np.linalg.norm(D, axis=1).max()) / mm, 1) if len(mv) else 0.
    if notes['moved_mm_max'] < FOOT_FIT_MIN_MOVE_MM:
        return notes | {'status': 'skipped', 'reason': 'the fit moves nothing'}
    V = m.V.copy()
    V[mv] = m.V[mv] + D
    m.V = V
    return notes


# ----------------------------------------------------------------------------------------------- outfit arm fit (user 2026-12-03)
#
# An outfit's arms and hands are the GENERATOR's (bare skin hands, sleeves), placed only by the body alignment (align_body: a similarity + small
# per-bone rotations, no bone lengths). On some units the generated hand lies 50-110 mm from the game hand (the gnome peasant smock: the arm
# posed differently; the ragged goatherd gnome: the arm too short; human_female: too long). fit_outfit_arms retargets each generated arm onto the
# game arm with two bones: the upper arm turns about the shoulder (a swing, no twist) and stretches along itself so the generated elbow lands on the
# game elbow; the forearm turns about the elbow and stretches so the generated HAND lands on the game hand, the hand itself following rigidly
# (turned, never stretched). Weights: the arm against the rest of the module by distance along the mesh from the arm|torso label border (so the
# shoulder and armpit of a garment bend instead of tearing), the forearm against the upper arm across the elbow plane. Far vertices keep their
# exact coordinates.
ARM_FIT = True                # the layer builder fits the arms of every outfit module (layers.module_layers); False: never
ARM_FIT_MAX_DEG = 35.0        # each bone is turned by at most this
ARM_FIT_STRETCH = (0.8, 1.25)    # ... and stretched along itself by a factor within these (human_female: the label elbow sits 35-40 mm
                                 # towards the shoulder on every unit, an upper arm of 1.3: capped, the forearm then makes up for it)
ARM_FIT_SHOULDER_BLEND = 0.04    # x the body height: half width of the arm | rest blend, along the mesh from the arm's label border
ARM_FIT_ELBOW_BLEND = 0.03       # x the body height: half width of the upper arm | forearm blend, across the elbow plane
ARM_FIT_NEAR = 0.08           # x the body height: a separate arm-labelled piece this close to the main arm piece belongs to the arm (a cuff shell)
ARM_FIT_MIN_HAND_FACES = 3    # a side whose generated hand has fewer faces is not fitted
ARM_FIT_MIN_FORE = 0.4        # a side whose generated forearm (elbow to wrist) is shorter than this x the game's is not fitted
ARM_FIT_MIN_MOVE_MM = 0.5     # a side whose fit moves nothing by this much is left as it is
ARM_FIT_ELBOW_SKIN = 0.5      # the generated elbow is read from the label border only where the arm there is at least this share bare skin (a
                              # sleeve's section centre is not the arm's: wide gnome sleeves put it 60-110 mm off while the hand fitted within 10 mm,
                              # and bending the arm to it turned up to 61 faces) ...
ARM_FIT_ELBOW_TRUST = 0.03    # ... and lies within this x the body height of the elbow the game arm's own bend predicts; otherwise that prediction
                              # (the game arm turned and scaled about the shoulder so its hand is on the generated hand) is the generated elbow
# The HAND-ANCHORED variant (user 2026-12-10, `fit_outfit_arms(..., anchor='hand')`; optional, a build of its own: build.py `arm_align`). The
# normal fit anchors on the faces LABELLED hand, and on a wide sleeve that label also holds the sleeve end hanging round the hand
# (african_tribal_outfit_05 human_male: 803 cm2 labelled hand.r, 405 cm2 of it bare skin, the label's centre 77 mm below the bare hand's), so
# the bare hand ends up 60 mm above the game hand. The variant anchors on the VISIBLE hand: the bare skin of the arm's end (`_visible_hand`).
ARM_FIT_ANCHORS = ('label', 'hand')
ARM_FIT_HAND_MIN_FACES = 3    # hand anchor: a side whose bare hand has fewer skin faces ...
ARM_FIT_HAND_MIN_AREA = 0.15  # ... or less bare skin than this x the game hand's area ...
ARM_FIT_HAND_MIN_LEN = 0.25   # ... or shows less than this x the game hand's length is fitted the normal way (`hand_fallback` says why)
ARM_FIT_HAND_FULL = 0.85      # a bare hand at least this x the game hand's length is the whole hand: centre onto centre. A shorter one is partly
                              # inside the sleeve: its centre goes onto the centre of the game hand's END of the same length (like for like)
ARM_FIT_HAND_SAMPLES = 4000   # ... measured on this many area-weighted samples of the game hand (fixed seed)


def _area_centroid(V, F):
    T = V[F]
    a = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    return (T.mean(1) * a[:, None]).sum(0) / max(float(a.sum()), 1e-18)


def _bone_map(P, J, u, L, R, k, E):
    """Points P of a bone that starts at J with direction u and length L, turned by R and stretched by k along it, its start put at E: the part
    of each point along the bone (clipped to [0, L]) is stretched, beyond the end the bone continues rigidly."""
    X = P - J
    c = np.clip(X @ u, 0., L)
    return E + (X + (k - 1.) * c[:, None] * u[None]) @ R.T


def _graph_dist(V, F, src):
    """Distance along the edges of (V, F) from the vertices `src` (inf where unreachable)."""
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    w = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1) + 1e-9
    G = sparse.coo_matrix((np.r_[w, w], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(len(V), len(V))).tocsr()
    if not len(src):
        return np.full(len(V), np.inf)
    return csgraph.dijkstra(G, directed=False, indices=np.asarray(src), min_only=True)


def _arm_game_joints(body, side, rig=None):
    """(shoulder, elbow, wrist, hand centre, shoulder_from) of the game arm `side`, or None when the body has no such arm. The elbow and wrist
    are the centres of the part borders (the same rings the layers are cut on), the shoulder the rig's arm_stretch head (else the border of the
    upper arm with the torso), the hand centre the area-weighted centre of the game hand."""
    pn = body.part_names
    names = [f'{n}.{side}' for n in ('arm_stretch', 'forearm_stretch', 'hand')]
    if not all(n in pn and (body.part == pn.index(n)).any() for n in names):
        return None
    a, f, h = (pn.index(n) for n in names)
    vs = lambda ids: set(body.F[np.isin(body.part, ids)].ravel().tolist())   # noqa: E731
    va = vs([a])
    J1, J2 = _joint(body, va, vs([f])), _joint(body, vs([f]), vs([h]))
    J0, src = None, 'rig'
    if rig is not None and pn[a] in rig:
        J0 = np.asarray(rig[pn[a]], np.float64)
    if J0 is None:
        rest = [i for i in range(len(pn)) if i not in (a, f, h) and (body.part == i).any()]
        nb = [i for i in rest if va & vs([i])]
        if not nb:
            return None
        J0, src = _joint(body, va, vs(nb)), 'border'
    return J0, J1, J2, _area_centroid(body.V, body.F[body.part == h]), src


def _visible_hand(m, arm, f, h, J0, Hg, body, area):
    """The VISIBLE generated hand of one arm for the hand anchor: (None, why) when there is too little of it, else (dict, None) with
      faces   mask of the bare skin faces of the arm's end: the skin faces labelled hand, plus the skin connected to them (through skin, on
              the forearm + hand labels), no further from the tip than the game hand is long (a bare forearm is not the hand; a hand whose
              wrist end was labelled forearm is whole)
      centre  their area centre;  target = where it belongs on the game hand (its centre; for a hand partly inside the sleeve the centre of
              the game hand's end of the same length)
      reach   the centre past the hand's wrist edge (where the skin ends towards the elbow), along the shoulder -> hand line
      length, game_length, visible (= length / game_length, at most 1), wrist (the centre of the wrist edge: of `near`, its vertices),
      tip_dir (wrist edge -> centre, unit)
    `arm` = the arm's face mask, `f` / `h` = the forearm / hand part ids, `J0` = the game shoulder, `Hg` = the game hand's centre."""
    seed = arm & (m.part == h) & (m.role == SKIN)
    gh = body.F[body.part == h]
    garea = float(np.linalg.norm(np.cross(body.V[gh[:, 1]] - body.V[gh[:, 0]], body.V[gh[:, 2]] - body.V[gh[:, 0]]), axis=1).sum()) / 2.
    if seed.sum() < ARM_FIT_HAND_MIN_FACES:
        return None, f'the generated hand has {int(seed.sum())} bare skin faces (need {ARM_FIT_HAND_MIN_FACES})'
    ug = (Hg - J0) / max(float(np.linalg.norm(Hg - J0)), 1e-9)
    tg = (body.V[np.unique(gh)] - J0) @ ug
    Lg = float(tg.max() - tg.min())                                     # the game hand's length along the shoulder -> hand line
    um = _area_centroid(m.V, m.F[seed]) - J0
    um /= max(float(np.linalg.norm(um)), 1e-9)
    skin = arm & np.isin(m.part, [f, h]) & (m.role == SKIN)
    lab = components(len(m.F), face_adjacency(m.F, skin), skin)
    skin &= np.isin(lab, np.unique(lab[seed]))
    t = (m.V - J0) @ um
    tip = float(t[np.unique(m.F[seed])].max())
    faces = skin & (t[m.F].mean(1) >= tip - Lg)
    if area[faces].sum() < ARM_FIT_HAND_MIN_AREA * garea:
        return None, f'the generated hand shows {area[faces].sum() * 1e4:.0f} cm2 of bare skin (need {ARM_FIT_HAND_MIN_AREA:.0%} of the game hand, {garea * 1e4:.0f} cm2)'
    tv = t[np.unique(m.F[faces])]
    edge = max(float(tv.min()), tip - Lg)
    length = tip - edge
    if length < ARM_FIT_HAND_MIN_LEN * Lg:
        return None, f'the generated hand shows {length * 1000:.0f} mm of its length (need {ARM_FIT_HAND_MIN_LEN:.0%} of the game hand, {Lg * 1000:.0f} mm)'
    centre = _area_centroid(m.V, m.F[faces])
    target = Hg
    if length < ARM_FIT_HAND_FULL * Lg:                                  # partly inside the sleeve: the game hand's end of the same length
        S = _surface_samples(body.V[gh], ARM_FIT_HAND_SAMPLES, 0)
        ts = (S - J0) @ ug
        part = S[ts >= tg.max() - length]
        if len(part) >= 10:
            target = part.mean(0)
    vi = np.unique(m.F[faces])
    near = vi[t[vi] <= edge + 0.15 * length]
    wrist = m.V[near].mean(0) if len(near) else centre - (float((centre - J0) @ um) - edge) * um
    d = centre - wrist
    return {'faces': faces, 'centre': centre, 'target': target, 'reach': float((centre - J0) @ um) - edge, 'length': length, 'game_length': Lg,
            'visible': min(1., length / max(Lg, 1e-9)), 'wrist': wrist, 'tip_dir': d / max(float(np.linalg.norm(d)), 1e-9), 'near': near}, None


def fit_outfit_arms(m, body, rig_heads=None, anchor='label'):
    """Fit both generated arms of an outfit module `m` onto the game arms (see the section comment); `m.V` is changed in place. `rig_heads`
    = {bone name: head position} of the race's rig (the shoulder joints), or None. Returns notes {status: 'ok' | 'skipped', reason?, sides: {l, r:
    per side {status, reason?, elbow_from, joints_mm {before, after} (generated elbow / hand centre minus the game's), upper {angle_deg, stretch},
    fore {angle_deg, stretch}, capped [names], hand_offset_mm {before, after} (generated hand centre to the game's), moved_vertices,
    moved_mm_max, faces_turned}}}.
    `anchor` 'label' (default: everything as before, the notes too) | 'hand' (user 2026-12-10, the optional hand-aligned variant): the hand
    that is put on the game hand is the VISIBLE one, the bare skin of the arm's end (`_visible_hand`), not the faces labelled hand: its area
    centre goes onto the game hand's centre and its wrist edge so onto the game wrist ring (the forearm is measured up to that edge; the hand
    itself is never stretched). The caps, the stretch limits, the weights and `faces_turned` are the same. A side with too little bare hand
    skin is fitted the normal way. The notes then also carry `mode: 'hand'` and per side `mode` ('hand' | 'label'), `hand_fallback` (why a
    side was fitted the normal way), `hand_skin` {faces, area_cm2, length_mm, game_length_mm, visible, target ('centre' | 'end')},
    `hand_offset_mm` / `joints_mm.*.hand` of the VISIBLE hand against its target, `label_hand_offset_mm` {before, after} (the faces labelled
    hand against the game hand's centre: what the normal fit brings to 0), `wrist_edge_mm` {before, after} (the visible hand's wrist edge
    past the game wrist ring along the game forearm; for a hand partly in its sleeve: past where that edge belongs on the game hand) and
    `hand_dir_deg` {before, after} (the visible hand's direction against the game hand's)."""
    if anchor not in ARM_FIT_ANCHORS:
        raise ValueError(f'anchor must be one of {ARM_FIT_ANCHORS}, got {anchor!r}')
    by_hand = anchor == 'hand'
    H = float(body.H)
    pn = body.part_names
    mm = 1000.
    sides = {}
    V0 = m.V.copy()
    Vn = m.V.copy()
    area = m.tri_area()
    for side in ('r', 'l'):
        g = _arm_game_joints(body, side, rig_heads)
        if g is None:
            sides[side] = {'status': 'skipped', 'reason': f'the game body has no arm .{side}'}
            continue
        J0, J1g, J2g, Hg, j0_from = g
        a, f, h = (pn.index(f'{n}.{side}') for n in ('arm_stretch', 'forearm_stretch', 'hand'))
        on = np.isin(m.part, [a, f, h])
        if not on.any():
            sides[side] = {'status': 'skipped', 'reason': 'no generated faces labelled with this arm'}
            continue
        lab = components(len(m.F), face_adjacency(m.F, on), on)
        ids = np.unique(lab[lab >= 0])
        ca = np.bincount(lab[on], area[on], int(lab.max()) + 1)
        main = int(ids[np.argmax(ca[ids])])
        arm = lab == main
        from scipy.spatial import cKDTree
        tree = cKDTree(m.V[np.unique(m.F[arm])])
        for c in ids:
            if c != main and tree.query(_area_centroid(m.V, m.F[lab == c]))[0] < ARM_FIT_NEAR * H:
                arm |= lab == c
        hand = arm & (m.part == h)
        if hand.sum() < ARM_FIT_MIN_HAND_FACES:
            sides[side] = {'status': 'skipped', 'reason': f'the generated hand has {int(hand.sum())} faces (need {ARM_FIT_MIN_HAND_FACES})'}
            continue
        Hm = _area_centroid(m.V, m.F[hand])
        Hlab, Hg_all, vis, extra = Hm, Hg, None, {}
        if by_hand:                                                       # the hand anchor: the visible hand instead of the faces labelled hand
            vis, why_not = _visible_hand(m, arm, f, h, J0, Hg, body, area)
            if vis is None:
                extra = {'mode': 'label', 'hand_fallback': why_not}
            else:
                extra = {'mode': 'hand', 'hand_skin': {'faces': int(vis['faces'].sum()), 'area_cm2': round(float(area[vis['faces']].sum()) * 1e4, 1),
                                                       'length_mm': round(vis['length'] * mm, 1), 'game_length_mm': round(vis['game_length'] * mm, 1),
                                                       'visible': round(vis['visible'], 3), 'target': 'centre' if vis['target'] is Hg else 'end'}}
                hand, Hm, Hg = vis['faces'], vis['centre'], vis['target']
        # the generated elbow: the section of the arm through the centre of its arm_stretch | forearm_stretch label border, across the arm
        va = set(m.F[arm & (m.part == a)].ravel().tolist())
        vb = set(m.F[arm & np.isin(m.part, [f, h])].ravel().tolist())
        border = sorted(va & vb)
        L1g, L2gw = float(np.linalg.norm(J1g - J0)), float(np.linalg.norm(Hg - J1g))
        # the elbow the game arm's own bend predicts: the game arm turned and scaled about the shoulder so its hand centre is on the generated one
        Rp, _dp, _cp = _swing((Hg - J0) / max(float(np.linalg.norm(Hg - J0)), 1e-9), (Hm - J0) / max(float(np.linalg.norm(Hm - J0)), 1e-9), 180.)
        J1p = J0 + float(np.linalg.norm(Hm - J0)) / max(float(np.linalg.norm(Hg - J0)), 1e-9) * (Rp @ (J1g - J0))
        J1m, elbow_from, why = J1p, 'the game arm bend', 'no label border'
        if len(border) >= 3:
            cb = m.V[border].mean(0)
            n = (Hm - J0) / max(float(np.linalg.norm(Hm - J0)), 1e-9)
            sc = _section_centre(m.V, m.F[arm], cb, n, 0.)
            lab_e = sc if sc is not None else cb
            near = arm & (np.abs((m.V[m.F].mean(1) - cb) @ n) < ARM_FIT_ELBOW_BLEND * H)
            skin_share = float(area[near & (m.role == SKIN)].sum()) / max(float(area[near].sum()), 1e-18)
            off = float(np.linalg.norm(lab_e - J1p))
            if skin_share < ARM_FIT_ELBOW_SKIN:
                why = f'a sleeve at the elbow (bare skin {skin_share:.0%})'
            elif off > ARM_FIT_ELBOW_TRUST * H:
                why = f'the label border is {off * mm:.0f} mm off the predicted elbow'
            else:
                J1m, elbow_from, why = lab_e, 'label border section' if sc is not None else 'label border', None
        capped = []
        # upper arm: J0 -> J1m onto J0 -> J1g
        L1m = float(np.linalg.norm(J1m - J0))
        if L1m < 1e-3 or L1g < 1e-3:
            sides[side] = {'status': 'skipped', 'reason': 'no usable upper arm'}
            continue
        u1m, u1g = (J1m - J0) / L1m, (J1g - J0) / L1g
        R1, d1, c1 = _swing(u1m, u1g, ARM_FIT_MAX_DEG)
        k1 = L1g / L1m
        if not ARM_FIT_STRETCH[0] <= k1 <= ARM_FIT_STRETCH[1]:
            capped.append('upper stretch')
        k1 = float(np.clip(k1, *ARM_FIT_STRETCH))
        if c1:
            capped.append('upper angle')
        E = _bone_map(J1m[None], J0, u1m, L1m, R1, k1, J0)[0]           # where the generated elbow goes (J1g unless capped)
        # forearm + hand: J1m -> Hm onto E -> Hg; only the forearm part (up to the wrist) is stretched, the hand keeps its size
        Dg, Dm = float(np.linalg.norm(Hg - E)), float(np.linalg.norm(Hm - J1m))
        u2g, u2m = (Hg - E) / max(Dg, 1e-9), (Hm - J1m) / max(Dm, 1e-9)
        wg = float((J2g - J1g) @ ((Hg - J1g) / max(L2gw, 1e-9)))          # the game wrist along the elbow -> hand line
        reach = L2gw - wg                                                 # the hand centre past the wrist (kept as it is)
        if vis is not None:                                               # the hand anchor: the VISIBLE hand's centre past its own wrist edge, so
            reach = min(vis['reach'], Dm)                                 # the forearm is what lies before that edge and the edge lands on the ring
        L2m = Dm - reach
        if L2m < ARM_FIT_MIN_FORE * wg or wg < 1e-3:
            sides[side] = {'status': 'skipped', 'reason': f'the generated forearm is too short ({L2m * mm:.0f} mm, the game one {wg * mm:.0f} mm)'}
            continue
        R2, d2, c2 = _swing(u2m, u2g, ARM_FIT_MAX_DEG)
        k2 = (Dg - reach) / L2m
        if not ARM_FIT_STRETCH[0] <= k2 <= ARM_FIT_STRETCH[1]:
            capped.append('forearm stretch')
        k2 = float(np.clip(k2, *ARM_FIT_STRETCH))
        if c2:
            capped.append('forearm angle')
        # weights: the arm against the rest by the distance along the mesh from either side of the label border; the forearm across the elbow plane
        av = np.unique(m.F[arm])
        rv = np.unique(m.F[~arm])                                          # everything else (stray pieces of this arm's labels too)
        da, dr = _graph_dist(m.V, m.F, av), _graph_dist(m.V, m.F, rv)
        B = ARM_FIT_SHOULDER_BLEND * H
        da = np.where(np.isfinite(da), da, 1e3)
        dr = np.where(np.isfinite(dr), dr, 1e3)
        w_arm = _smoothstep_np(0.5 + (dr - da) / (2 * B))
        ne = u1m + u2m
        ne /= max(float(np.linalg.norm(ne)), 1e-9)
        Be = ARM_FIT_ELBOW_BLEND * H
        mv = np.flatnonzero(w_arm > 0)
        P = m.V[mv]
        w_f = _smoothstep_np(((P - J1m) @ ne + Be) / (2 * Be))
        Tu = _bone_map(P, J0, u1m, L1m, R1, k1, J0)
        Tf = _bone_map(P, J1m, u2m, L2m, R2, k2, E)
        new = P + w_arm[mv, None] * ((1 - w_f)[:, None] * Tu + w_f[:, None] * Tf - P)
        moved = np.linalg.norm(new - P, axis=1)
        note = {**extra, 'elbow_from': elbow_from, **({'elbow_why': why} if why else {}), 'shoulder_from': j0_from,
                'joints_mm': {'before': {'elbow': [round(float(x) * mm, 1) for x in J1m - J1g], 'hand': [round(float(x) * mm, 1) for x in Hm - Hg]}},
                'upper': {'angle_deg': round(d1, 2), 'stretch': round(k1, 3)}, 'fore': {'angle_deg': round(d2, 2), 'stretch': round(k2, 3)},
                'capped': capped, 'moved_vertices': int((moved > 1e-7).sum()), 'moved_mm_max': round(float(moved.max()) * mm, 1) if len(moved) else 0.}
        if not len(moved) or moved.max() * mm < ARM_FIT_MIN_MOVE_MM:
            sides[side] = note | {'status': 'skipped', 'reason': 'the arm already fits', 'hand_offset_mm': {'before': round(float(np.linalg.norm(Hm - Hg)) * mm, 1)}}
            continue
        Vn[mv] = Vn[mv] + (new - P)                                       # each side from the ORIGINAL positions (the arms never share a vertex
        sides[side] = note | {'status': 'ok', '_hand': hand, '_hg': Hg, '_moved': mv[moved > 1e-7]}   # that both move: the torso between them stays)
        if by_hand:
            sides[side]['_lab'] = (arm & (m.part == h), Hlab, Hg_all, vis, J1g, J2g)
    if np.any(Vn != V0):
        m.V = Vn
    n0 = np.cross(V0[m.F[:, 1]] - V0[m.F[:, 0]], V0[m.F[:, 2]] - V0[m.F[:, 0]])
    n1 = np.cross(m.V[m.F[:, 1]] - m.V[m.F[:, 0]], m.V[m.F[:, 2]] - m.V[m.F[:, 0]])
    turned = (np.linalg.norm(n0, axis=1) > 1e-12) & ((n0 * n1).sum(1) < 0)
    for side, note in sides.items():
        if note.get('status') != 'ok':
            continue
        hand, Hg, own = note.pop('_hand'), note.pop('_hg'), note.pop('_moved')
        Hm1 = _area_centroid(m.V, m.F[hand])
        if '_lab' in note:                                                # the hand anchor's own measures (see the doc)
            lab_hand, Hlab, Hg_all, vis, J1g, J2g = note.pop('_lab')
            note['label_hand_offset_mm'] = {'before': round(float(np.linalg.norm(Hlab - Hg_all)) * mm, 1),
                                            'after': round(float(np.linalg.norm(_area_centroid(m.V, m.F[lab_hand]) - Hg_all)) * mm, 1)}
            if vis is not None:
                ax = (Hg_all - J1g) / max(float(np.linalg.norm(Hg_all - J1g)), 1e-9)       # the game forearm -> hand line
                gd_ = (Hg_all - J2g) / max(float(np.linalg.norm(Hg_all - J2g)), 1e-9)      # the game hand's direction (wrist ring -> centre)
                vi = np.unique(m.F[hand])
                t0, t1 = (V0[vi] - J2g) @ ax, (m.V[vi] - J2g) @ ax
                shift = (1. - vis['visible']) * vis['game_length']       # a hand partly in its sleeve: its edge belongs this far past the ring
                note['wrist_edge_mm'] = {'before': round((float(t0.min()) - shift) * mm, 1), 'after': round((float(t1.min()) - shift) * mm, 1)}
                d1 = Hm1 - (m.V[vis['near']].mean(0) if len(vis['near']) else Hm1 - vis['tip_dir'])   # (the same wrist-edge vertices as before the fit)
                d1 /= max(float(np.linalg.norm(d1)), 1e-9)
                note['hand_dir_deg'] = {'before': round(float(np.degrees(np.arccos(np.clip(vis['tip_dir'] @ gd_, -1., 1.)))), 1),
                                        'after': round(float(np.degrees(np.arccos(np.clip(d1 @ gd_, -1., 1.)))), 1)}
        note['hand_offset_mm'] = {'before': round(float(np.linalg.norm(np.array(note['joints_mm']['before']['hand']))), 1),
                                  'after': round(float(np.linalg.norm(Hm1 - Hg)) * mm, 1)}
        note['joints_mm']['after'] = {'hand': [round(float(x) * mm, 1) for x in Hm1 - Hg]}
        note['faces_turned'] = int((turned & np.isin(m.F, own).any(1)).sum())
    ok = [s for s, n in sides.items() if n.get('status') == 'ok']
    out = {'status': 'ok' if ok else 'skipped', 'sides': sides, 'faces_turned': int(turned.sum())}
    if by_hand:
        out['mode'] = 'hand'
    if not ok:
        out['reason'] = '; '.join(f"{s}: {n.get('reason')}" for s, n in sides.items())
    return out


def _smoothstep_np(x):
    x = np.clip(x, 0., 1.)
    return x * x * (3. - 2. * x)


# ----------------------------------------------------------------------------------------------- one module in its slot

COVER_IN_MM = 40.0       # a game face is covered when the line along its normal, from this far inside ...
COVER_OUT_MM = 150.0     # ... to this far outside, meets the module's garment


def covered_count(Gm, garment_V, garment_F, cover_in=None, cover_out=None):
    """Per game face: how many of 4 samples (centroid and three inner points) have the module's garment on the line along the face normal
    (COVER_IN_MM inside to COVER_OUT_MM outside). A garment the generator put inside the game body still covers."""
    A0, B0, C0 = Gm.V[Gm.F[:, 0]], Gm.V[Gm.F[:, 1]], Gm.V[Gm.F[:, 2]]
    c = (A0 + B0 + C0) / 3
    n = np.cross(B0 - A0, C0 - A0)
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    P = np.concatenate([c, (2 * c + A0) / 3, (2 * c + B0) / 3, (2 * c + C0) / 3])
    N = np.concatenate([n] * 4)
    ci = COVER_IN_MM if cover_in is None else cover_in
    co = COVER_OUT_MM if cover_out is None else cover_out
    O = P - N * (ci / 1000)
    D = N * ((ci + co) / 1000)
    hit = np.zeros(len(P), bool)
    if not len(garment_F):
        return np.zeros(len(Gm.F), int)
    TA, TB, TC = garment_V[garment_F[:, 0]], garment_V[garment_F[:, 1]], garment_V[garment_F[:, 2]]
    e1, e2 = TB - TA, TC - TA
    for k in range(0, len(P), 256):
        o, d = O[k:k + 256, None, :], D[k:k + 256, None, :]
        pv = np.cross(d, e2[None])
        det = (e1[None] * pv).sum(2)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1. / np.where(ok, det, 1.), 0.)
        tv = o - TA[None]
        u = (tv * pv).sum(2) * inv
        qv = np.cross(tv, e1[None])
        v = (d * qv).sum(2) * inv
        t = (e2[None] * qv).sum(2) * inv
        hit[k:k + 256] = (ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1)).any(1)
    return hit.reshape(4, -1).sum(0)


def kept_garment(m, slot, game_only=None, body=None):
    """Garment faces kept for the module: whole connected garment pieces whose area lies mostly in the slot."""
    garm = m.role != SKIN
    pairs = face_adjacency(m.F, garm)
    lab = components(len(m.F), pairs, garm)
    area = m.tri_area()
    keep = np.zeros(len(m.F), bool)
    dropped = 0.
    for c in np.unique(lab[lab >= 0]):
        f = lab == c
        if area[f & np.isin(m.part, slot)].sum() >= .5 * area[f].sum():
            keep |= f
        else:
            dropped += area[f].sum()
    # specks of garment on a game-owned part (the generator's sleeve colour painted onto a hand) go too
    if game_only is not None and len(game_only):
        on_game = keep & np.isin(m.part, game_only)
        pairs = face_adjacency(m.F, on_game)
        lab2 = components(len(m.F), pairs, on_game)
        for c in np.unique(lab2[lab2 >= 0]):
            f = lab2 == c
            if area[f].sum() * 1e4 < SPECK_CM2:
                keep &= ~f
                dropped += area[f].sum()
        # garment faces on a game-owned part that lie inside the game body (the generator's cuff painted onto a smaller hand) cannot show: dropped
        if body is not None:                               # garment lying flat on a game hand / bare foot (sleeve colour painted onto the hand)
            limbs_only = [g for g in game_only if not body.part_names[g].startswith('head')]
            if limbs_only:
                ms_ = body.measure(m.V[m.F].mean(1))
                flat = keep & np.isin(ms_['part'], limbs_only) & (np.abs(ms_['d']) < GAME_PART_FLAT_MM / 1000)
                keep &= ~flat
                dropped += area[flat].sum()
        if HIDE_UNDER_SKIN and body is not None:
            sk = m.role == SKIN
            kf = np.flatnonzero(keep)
            if len(kf) and sk.any():
                subk = Mesh(m.V, m.F[kf], m.role[kf], m.part[kf], m.prov[kf])
                under = covered_count(subk, m.V, m.F[sk], cover_in=0., cover_out=UNDER_SKIN_MM) >= 3
                keep[kf[under]] = False
                dropped += area[kf[under]].sum()
                m.under_skin = int(under.sum())
        if TUCK_DROP and body is not None and keep.any() and (m.role == SKIN).any():
            # the tuck zone: garment faces near the garment edge, under the game skin, that the generator's own skin lay right on (the bodice edge
            # tucked under the shoulder skin): on the game body they would show as slivers inside the skin, so the game skin covers them instead
            sk = m.role == SKIN
            gvx = np.zeros(len(m.V), bool); gvx[np.unique(m.F[keep])] = True
            svx = np.zeros(len(m.V), bool); svx[np.unique(m.F[~keep])] = True
            rim = np.flatnonzero(gvx & svx)
            if len(rim):
                ge = np.unique(np.sort(np.concatenate([m.F[keep][:, [0, 1]], m.F[keep][:, [1, 2]], m.F[keep][:, [2, 0]]]), axis=1), axis=0)
                w = np.linalg.norm(m.V[ge[:, 0]] - m.V[ge[:, 1]], axis=1) + 1e-9
                G = sparse.coo_matrix((np.r_[w, w], (np.r_[ge[:, 0], ge[:, 1]], np.r_[ge[:, 1], ge[:, 0]])), shape=(len(m.V), len(m.V))).tocsr()
                dist = csgraph.dijkstra(G, directed=False, indices=rim, min_only=True)
                kf = np.flatnonzero(keep & (dist[m.F] <= TUCK_MM / 1000).all(1))
                if len(kf):
                    cen = m.V[m.F[kf]].mean(1)
                    inside = body.measure(cen)['d'] < -TUCK_IN_MM / 1000
                    skb = bf.Body(m.V, m.F[sk], np.flatnonzero(sk), [])
                    dsk = skb.closest(cen)[0]
                    tuck = inside & (dsk < TUCK_SKIN_MM / 1000)
                    keep[kf[tuck]] = False
                    dropped += area[kf[tuck]].sum()
                    m.tucked = int(tuck.sum())
        on_game = keep & np.isin(m.part, game_only)
        if on_game.any() and body is not None:
            dd = body.measure(m.V[m.F[on_game]].mean(1))['d']
            inside = np.flatnonzero(on_game)[dd < GAME_PART_INSIDE_MM / 1000]
            keep[inside] = False
            dropped += area[inside].sum()
    return keep, float(dropped * 1e4)


LIMB_GROUPS = {'arm.l': ('arm_stretch.l', 'forearm_stretch.l', 'hand.l'), 'arm.r': ('arm_stretch.r', 'forearm_stretch.r', 'hand.r')}


def keep_winding(sub, F):
    """bf.Body orients a mesh by its signed volume about the origin, which means nothing for an OPEN piece (an arm without the torso: the sign
    depends on where the arm is, so a whole group could come out inside-out). Give the piece back the winding its faces have on the closed body."""
    F = np.asarray(F, np.int64)
    if len(sub.F) != len(F) or np.array_equal(sub.F, F) or not np.array_equal(sub.F, F[:, [0, 2, 1]]):
        return sub
    sub.F = F.copy()
    sub.B, sub.C = sub.C, sub.B
    sub.tri_n = -sub.tri_n
    sub.vn = -sub.vn
    return sub


def fill_grouped(out, body, margin):
    """The LEGACY Amount fill (layers.FILL_MODE 'legacy'; the default is coherent_fill below), per limb group: a sleeve is pushed out of its own
    arm only, the rest out of the body without the arms (so arms that hang close to the torso do not push sleeves sideways off it). Returns
    (U1, info)."""
    vp = vertex_part(out, np.flatnonzero((out.role != SKIN) & (out.prov != 'patch')))
    pn = body.part_names
    groups = {}
    used = np.zeros(len(pn), bool)
    for g, names in LIMB_GROUPS.items():
        ids = [pn.index(n) for n in names if n in pn]
        if ids:
            groups[g] = ids
            used[ids] = True
    groups['core'] = list(np.flatnonzero(~used))
    U1 = out.V.copy()
    info = {}
    for g, ids in groups.items():
        sel = np.isin(vp, ids)
        if not sel.any():
            continue
        fm = np.isin(body.part, ids)
        if fm.sum() < 4:
            continue
        sub = keep_winding(bf.Body(body.V, body.F[fm], body.part[fm], body.part_names), body.F[fm])
        sub.H, sub.o = body.H, body.o
        keep = out.copy()
        # free in this group's pass: garment faces with ANY vertex of the group (a shoulder face with corners in the arm and the core is free in
        # both passes; each vertex takes the move of its own group). All-vertices made it pinned skin in both: never pushed out
        mask_f = np.isin(out.F, np.flatnonzero(sel)).any(1)
        keep.role = np.where(mask_f | (out.role == SKIN), out.role, SKIN)
        try:
            Ug, gi = fill(keep, sub, margin)
        except Exception as error:  # noqa: BLE001
            info[g] = f'{type(error).__name__}: {error}'
            continue
        U1[sel] = Ug[sel]
        info[g] = {k: gi.get(k) for k in ('vertices_moved', 'moved_mm_max')}
    return U1, info


# ----------------------------------------------------------------------------------------------- the Amount fill: one coherent body field (2026-12-02)
#
# fill_grouped above pushes every garment vertex out of the body on its own (shell_slots.fill); the fold guards and the face push then held some
# of it back. A layer is ONE welded mesh (its buttons, lapels and trims are not separate pieces): on the gnomes (a generated body far slimmer
# than the game body) the details were pushed out while the guards held the panels under them back, so riders came off, panels stayed inside
# and faces turned over. coherent_fill moves the garment by ONE smooth field that lives on the game body instead (README "The Amount fill").

FILL_FIELD_EDGE_PCT = 2.0     # field mesh: the game body with every edge longer than this % of the height split (gnome 26 mm, human 36 mm)
FILL_SIGMA_PCT = 4.0          # smoothing scale of the field (% of the height): the solve's sigma^2 L term and the direction field's smoother
FILL_SMOOTH_STEPS = 40        # the direction field's smoother: (I + tau L)^-1 with tau = sigma^2 / (3 x this), applied FILL_NORMAL_SMOOTH times
FILL_NORMAL_SMOOTH = 4
FILL_KERNEL_SIGMA_PCT = 2.0   # a garment vertex reads the field through a Gaussian kernel of this width (% of the height) over its group's field
FILL_KERNEL_DEPTH = 0.0       # ... vertices (+ this x its distance to the body), weighted by the facing of their normals
FILL_DIR_SMOOTH_PCT = 8.0     # the move direction is also smoothed over the garment's own edges at this scale (no shear flips between neighbours)
FILL_NO_PROJECT = ('head.x',)  # body parts never read (a collar projected onto the head's underside was pushed down into the coat)
FILL_FACE_SAMPLES = np.array([[1 / 3, 1 / 3, 1 / 3], [.5, .5, 0], [0, .5, .5], [.5, 0, .5], [2 / 3, 1 / 6, 1 / 6], [1 / 6, 2 / 3, 1 / 6],
                              [1 / 6, 1 / 6, 2 / 3]])
#                               constraints: every garment vertex AND these barycentric points of every garment face (a big low-poly face pierced
#                               in its middle is lifted too; this replaces the old face push)
FILL_QP_RHO = 1000.0          # weight of a violated constraint in the quadratic solve
FILL_PASSES = 4               # re-measures at the moved positions (moving along a curved field does not clear by exactly the field value)
FILL_TOL_MM = 0.5             # a constraint met within this is met
FILL_STUCK_FRAC = 0.7         # a constraint whose residual after a pass is more than this share of what it was is dropped (a crease: neck, armpit)
FILL_SLOPE_CAP = 0.5          # the field's slope (lift per metre along the body) is capped at this: deep narrow creases stay a little inside
FILL_FIELD_CAP = 1.25         # the field never exceeds this x the 99th percentile of the first needs, + the margin
RIDER_SYNC = True             # riders (small role pieces lying on other garment: buttons, buckles, trims) copy the move of the surface under them
RIDER_SHARE = 0.02            # a role piece smaller than this share of the layer's garment area is a rider ...
RIDER_MAX_CM2 = 400.0         # ... and never larger than this (x (H / 1.8 m)^2)
RIDER_REACH_PCT = 3.0         # ... with another garment surface within this % of the height of its vertices
RIDER_BELOW_MM = 3.0          # a rider copies only a support point it is not more than this behind


def _fill_laplacian(V, F):
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    w = 1. / (np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1) + 1e-9) ** 2
    n = len(V)
    W = sparse.coo_matrix((np.r_[w, w], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    return sparse.diags(np.asarray(W.sum(1)).ravel()) - W


def _fill_smoother(V, F, sigma, steps):
    """The factorised (I + tau L)^-1, tau = sigma^2 / (3 steps)."""
    from scipy.sparse.linalg import factorized
    return factorized((sparse.identity(len(V)) + sigma ** 2 / (3. * steps) * _fill_laplacian(V, F)).tocsc())


def fill_field_mesh(body):
    """The field mesh: the game body with every edge longer than FILL_FIELD_EDGE_PCT of its height split (same surface, same parts). Cached on the
    body object."""
    cache = body.__dict__.setdefault('_fill_field', {})
    if FILL_FIELD_EDGE_PCT not in cache:
        V, F, part = body.V, body.F, body.part
        lim = FILL_FIELD_EDGE_PCT / 100 * body.H
        for _ in range(6):
            E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
            L = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
            mark = {tuple(map(int, e)) for e in E[L > lim]}
            if not mark:
                break
            V, F, par = split_edges(V, F, mark)
            part = part[par]
        fb = bf.Body(V, F, part, body.part_names)
        fb.H, fb.o = body.H, body.o
        cache[FILL_FIELD_EDGE_PCT] = fb
    return cache[FILL_FIELD_EDGE_PCT]


def _fill_groups(body):
    """{group: part ids}: LIMB_GROUPS (the arms), 'core' = every other part (as fill_grouped)."""
    pn = body.part_names
    groups, used = {}, np.zeros(len(pn), bool)
    for g, names in LIMB_GROUPS.items():
        ids = [pn.index(n) for n in names if n in pn]
        if ids:
            groups[g] = ids
            used[ids] = True
    groups['core'] = list(np.flatnonzero(~used))
    return groups


def _fill_sub_body(fb, ids):
    fm = np.isin(fb.part, ids)
    if fm.sum() < 4:
        return None
    sub = keep_winding(bf.Body(fb.V, fb.F[fm], fb.part[fm], fb.part_names), fb.F[fm])
    sub.H, sub.o = fb.H, fb.o
    return sub


def _smoothstep(x):
    return x * x * (3 - 2 * x)


def _fill_ramp(m, garm, H, ring_v):
    """The seam ramp, garment vertices only: 0 on the ring vertices, smoothstep to 1 over shell_slots.RAMP_PCT of the height along the layer
    (any face). Without rings (ring_v None) the old fill's ramp: 0 on vertices of non-garment faces, rising along the garment."""
    w = np.zeros(len(m.V))
    gv = np.unique(m.F[garm])
    ramp = RAMP_PCT / 100 * H
    if ring_v is not None:
        ring_v = np.asarray(ring_v, np.int64)
        if len(ring_v):
            dist = fl.graph_distance(m, ring_v)
            x = np.clip(np.where(np.isfinite(dist), dist, ramp) / ramp, 0., 1.)
            w[gv] = _smoothstep(x)[gv]
        else:
            w[gv] = 1.
        w[ring_v] = 0.
        return w
    pinned_v = np.unique(m.F[~garm])
    sources = np.intersect1d(pinned_v, gv)
    if len(sources):
        dist = fl.graph_distance(m.subset(garm), sources)
        w = np.clip(np.where(np.isfinite(dist), dist, ramp) / ramp, 0., 1.)
    else:
        w[gv] = 1.
    w[pinned_v] = 0.
    used = np.zeros(len(m.V), bool)
    used[m.F[garm]] = True
    w[~used] = 0.
    return _smoothstep(w)


def _kernel_weights(X, dist, tri, bb, sub, fb, N, sig):
    """Per point of X (projected onto the group body `sub`: distance, triangle, barycentric weights): its normalised Gaussian kernel over the
    group's field vertices within 2.5 sig + dist, weighted by (N . the closest point's normal)^2 (the point's own side of the body); the closest
    triangle's corners when the ball is empty, its barycentric weights when every weight is 0. Returns (row, col, weight) arrays. Vectorised:
    the per-point Python loop of the prototype made the chain-mail orc build twice as slow."""
    import itertools
    from scipy.spatial import cKDTree
    n = len(X)
    gverts = np.unique(sub.F)
    nc = np.einsum('kj,kjd->kd', bb, N[sub.F[tri]])
    sig = np.broadcast_to(np.asarray(sig, float), (n,))
    lists = cKDTree(fb.V[gverts]).query_ball_point(X, 2.5 * sig + dist, return_sorted=False)   # (the per-point queries' order)
    cnt = np.fromiter((len(x) for x in lists), np.int64, n)
    row = np.repeat(np.arange(n), cnt)
    col = gverts[np.fromiter(itertools.chain.from_iterable(lists), np.int64, int(cnt.sum()))]
    empty = np.flatnonzero(cnt == 0)
    if len(empty):
        row, col = np.r_[row, np.repeat(empty, 3)], np.r_[col, sub.F[tri[empty]].ravel()]
    dd = np.linalg.norm(fb.V[col] - X[row], axis=1) - dist[row]
    w = np.exp(-.5 * (dd / sig[row]) ** 2) * np.clip((N[col] * nc[row]).sum(1), 0., None) ** 2
    ws = np.bincount(row, w, n)
    bad = ws < 1e-12
    ok = ~bad[row]
    row, col, w = row[ok], col[ok], w[ok] / ws[row[ok]]
    if bad.any():
        b = np.flatnonzero(bad)
        row, col = np.r_[row, np.repeat(b, 3)], np.r_[col, sub.F[tri[b]].ravel()]
        w = np.r_[w, (bb[b] / bb[b].sum(1, keepdims=True)).ravel()]
    return row, col, w


def _slope_cap(f, V, F, lam):
    """The largest field <= f whose slope along the mesh edges never exceeds lam: f'_i = min_j (f_j + lam * graph distance(i, j)) (Dijkstra from a
    virtual source joined to every vertex by an edge of weight f_j). Peaks narrower than f / lam are cut down."""
    n = len(V)
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    w = lam * np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1) + 1e-12
    src = np.full(n, n)
    off = f - f.min() + 1e-9                                         # Dijkstra needs positive weights: shifted, then shifted back
    G = sparse.coo_matrix((np.r_[w, w, off], (np.r_[E[:, 0], E[:, 1], src], np.r_[E[:, 1], E[:, 0], np.arange(n)])), shape=(n + 1, n + 1)).tocsr()
    d = csgraph.dijkstra(G, directed=True, indices=n)[:n]
    return np.minimum(f, d + f.min() - 1e-9)


def _solve_field(A, b, L, sigma, f0=None, iters=12):
    """min sigma^2 f'Lf + f'f + rho |(b - A f)+|^2 (active set, each step one Jacobi-preconditioned CG solve); f >= 0."""
    from scipy.sparse.linalg import LinearOperator, cg
    n = A.shape[1]
    M0 = (sigma ** 2 * L + sparse.identity(n)).tocsr()
    A = A.tocsr()
    A2 = A.multiply(A).tocsc()
    f = np.zeros(n) if f0 is None else f0.copy()
    act_prev = None
    for _ in range(iters):
        act = (A @ f) < b - 1e-5
        if act_prev is not None:
            act |= act_prev & ((A @ f) < b + 1e-4)                  # rows just met stay active (no chattering)
        if act_prev is not None and np.array_equal(act, act_prev):
            break
        act_prev = act
        Aa = A[act]
        dg = M0.diagonal() + FILL_QP_RHO * np.asarray(A2[act].sum(0)).ravel()
        op = LinearOperator((n, n), matvec=lambda x, Aa=Aa: M0 @ x + FILL_QP_RHO * (Aa.T @ (Aa @ x)))
        pre = LinearOperator((n, n), matvec=lambda x, dg=dg: x / dg)
        f, _ = cg(op, FILL_QP_RHO * (Aa.T @ b[act]), x0=f, M=pre, rtol=1e-7, maxiter=800)
    return np.maximum(f, 0.)


def _role_pieces(m, garm):
    """Per garment face its role piece (edge-connected faces of one role), -1 elsewhere."""
    lab = np.full(len(m.F), -1)
    nxt = 0
    for r in np.unique(m.role[garm]):
        sel = garm & (m.role == r)
        l2 = components(len(m.F), face_adjacency(m.F, sel), sel)
        u, inv = np.unique(l2[sel], return_inverse=True)
        lab[sel] = inv.ravel() + nxt
        nxt += len(u)
    return lab


_SUPPORT_B = np.array([[a, b, 1 - a - b] for a in np.linspace(0, 1, 6) for b in np.linspace(0, 1, 6) if a + b <= 1 + 1e-9])


def _support_samples(V, F, sup):
    fi = np.flatnonzero(sup)
    P = np.einsum('kj,fjd->fkd', _SUPPORT_B, V[F[fi]]).reshape(-1, 3)
    return P, np.repeat(fi, len(_SUPPORT_B)), np.tile(np.arange(len(_SUPPORT_B)), len(fi))


def fill_riders(V, F, role, H):
    """(rider face mask, rider-only vertex ids, support face mask) of a layer: role pieces smaller than RIDER_SHARE of its garment area (at most
    RIDER_MAX_CM2 scaled by the height) lying within RIDER_REACH_PCT of other garment."""
    from scipy.spatial import cKDTree
    m = Mesh(V, F, role, 0, 'tripo')
    garm = m.role != SKIN
    if not garm.any():
        return np.zeros(len(F), bool), np.zeros(0, int), garm
    lab = _role_pieces(m, garm)
    area = m.tri_area()
    cap = min(RIDER_SHARE * area[garm].sum(), RIDER_MAX_CM2 * 1e-4 * (H / 1.8) ** 2)
    small = np.flatnonzero(np.bincount(lab[garm], weights=area[garm]) < cap)
    rf = np.isin(lab, small) & garm
    sup = garm & ~rf
    if not rf.any() or not sup.any():
        return np.zeros(len(F), bool), np.zeros(0, int), sup
    rv = np.setdiff1d(np.unique(F[rf]), np.unique(F[~rf]))          # vertices used ONLY by rider faces
    if len(rv):
        d, _ = cKDTree(_support_samples(V, F, sup)[0]).query(V[rv])
        rv = rv[d < RIDER_REACH_PCT / 100 * H]
    return rf, rv, sup


def rider_sync(V, F, role, U1, H):
    """Rider-only vertices take the move (U1 - V) of the closest point of the supporting garment they lie outside of (in place on U1)."""
    from scipy.spatial import cKDTree
    rf, rv, sup = fill_riders(V, F, role, H)
    if not len(rv):
        return {'riders_vertices': 0}
    P, fi, si = _support_samples(V, F, sup)
    _, kk = cKDTree(P).query(V[rv], k=min(12, len(P)))
    kk = kk.reshape(len(rv), -1)
    nf = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    nf /= np.maximum(np.linalg.norm(nf, axis=1, keepdims=True), 1e-18)
    above = ((V[rv][:, None] - P[kk]) * nf[fi[kk]]).sum(2) > -RIDER_BELOW_MM / 1000   # the rider lies on the OUTSIDE of that support
    ok = above.any(1)
    rv, kk, above = rv[ok], kk[ok], above[ok]
    if not len(rv):
        return {'riders_vertices': 0, 'rider_faces': int(rf.sum())}
    k = kk[np.arange(len(rv)), above.argmax(1)]
    D = U1 - V
    Dk = np.einsum('kj,kjd->kd', _SUPPORT_B[si[k]], D[F[fi[k]]])
    before = np.linalg.norm(D[rv] - Dk, axis=1)
    U1[rv] = V[rv] + Dk
    return {'riders_vertices': int(len(rv)), 'rider_faces': int(rf.sum()), 'moved_back_mm_max': round(float(before.max() * 1000), 1),
            'moved_back_mm_median': round(float(np.median(before) * 1000), 1)}


def coherent_fill(out, body, margin, ring_v=None):
    """The Amount slider's fill as ONE smooth field (layers.FILL_MODE 'coherent'; the legacy fill is fill_grouped). Returns (U1, info); info has
    no string values (layers.amount_morph reads a string as a failed group).

    The field f >= 0 lives on the game body's field mesh (fill_field_mesh) with a smoothed outward direction field N. Every garment vertex is
    projected onto its limb group's part of the body (a sleeve onto its arm, the rest onto the body without the arms; never FILL_NO_PROJECT) and
    reads the field through a Gaussian kernel (Wk); it moves by ramp x (Wk f) along the normalised Wk N, smoothed over the garment's edges. So
    everything over the same patch of body (a coat panel, the lapel on it, the buttons sewn on it) moves by nearly the same vector and keeps its
    offset and layer order. ramp = 0 on the ring vertices (ring_v), rising over RAMP_PCT of the height along the layer.
    f is the smallest smooth field that clears the garment: one constraint per garment vertex and per FILL_FACE_SAMPLES point of every garment
    face (ramp-weighted reading >= need = max(0, margin - signed distance to the group's body)), solved as a soft-constrained quadratic
    (_solve_field) at FILL_SIGMA_PCT, the slope capped at FILL_SLOPE_CAP, the value at FILL_FIELD_CAP; FILL_PASSES re-measure and raise the
    needs by the residual (constraints making no progress are dropped). Riders then copy the move of the surface under them (rider_sync)."""
    import time
    t0 = time.monotonic()
    H = float(body.H)
    garm = (out.role != SKIN) & (out.prov != 'game') & (out.prov != 'stitch')
    U1 = out.V.copy()
    if not garm.any():
        return U1, {'no_garment': True}
    ramp = _fill_ramp(out, garm, H, ring_v)
    vp = vertex_part(out, np.flatnonzero(garm & (out.prov != 'patch')))
    gvs = np.flatnonzero((vp >= 0) & (ramp > 0))
    groups = _fill_groups(body)
    fb = fill_field_mesh(body)
    n = len(fb.V)
    S = _fill_smoother(fb.V, fb.F, FILL_SIGMA_PCT / 100 * H, FILL_SMOOTH_STEPS)
    N = fb.vn.copy()
    for _ in range(FILL_NORMAL_SMOOTH):
        N = np.c_[S(N[:, 0]), S(N[:, 1]), S(N[:, 2])]
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    pn = body.part_names
    subs = {g: _fill_sub_body(fb, [i for i in ids if pn[i] not in FILL_NO_PROJECT] or ids) for g, ids in groups.items()}   # projection
    msubs = {g: _fill_sub_body(body, ids) for g, ids in groups.items()}                    # signed distance (the same surface, coarse)
    nV = len(out.V)
    grp = np.full(nV, '', '<U8')
    rr, cc, vv = [], [], []
    for g, ids in groups.items():
        sel = gvs[np.isin(vp[gvs], ids)]
        if not len(sel) or subs[g] is None:
            continue
        grp[sel] = g
        dist, tri, bb = subs[g].closest(out.V[sel])
        sig = FILL_KERNEL_SIGMA_PCT / 100 * H + FILL_KERNEL_DEPTH * dist
        row, col, w = _kernel_weights(out.V[sel], dist, tri, bb, subs[g], fb, N, sig)
        rr.append(sel[row])
        cc.append(col)
        vv.append(w)
    if not rr:
        return U1, {'no_garment': True}
    Wk = sparse.coo_matrix((np.concatenate(vv), (np.concatenate(rr), np.concatenate(cc))), shape=(nV, n)).tocsr()
    Ud = Wk @ N
    Ud /= np.maximum(np.linalg.norm(Ud, axis=1, keepdims=True), 1e-12)
    if FILL_DIR_SMOOTH_PCT > 0:                                     # neighbouring garment vertices share a direction (no shear flips)
        Sg = _fill_smoother(out.V, out.F[garm], FILL_DIR_SMOOTH_PCT / 100 * H, 1)
        Ud = np.c_[Sg(Ud[:, 0]), Sg(Ud[:, 1]), Sg(Ud[:, 2])]
        Ud /= np.maximum(np.linalg.norm(Ud, axis=1, keepdims=True), 1e-12)
    live = grp != ''
    vi = np.flatnonzero(live)
    Fs = out.F[np.flatnonzero(garm & live[out.F].all(1))]
    A = sparse.vstack([sparse.diags(ramp[vi]) @ Wk[vi]] +
                      [sum(sparse.diags(bta[j] * ramp[Fs[:, j]]) @ Wk[Fs[:, j]] for j in range(3)) for bta in FILL_FACE_SAMPLES]).tocsr()
    rsum = np.r_[ramp[vi], np.concatenate([(bta[None] * ramp[Fs]).sum(1) for bta in FILL_FACE_SAMPLES])]
    pg = np.r_[grp[vi], np.concatenate([grp[Fs[:, 0]] for _ in FILL_FACE_SAMPLES])]

    def points(X):
        return np.r_[X[vi], np.concatenate([np.einsum('j,fjd->fd', bta, X[Fs]) for bta in FILL_FACE_SAMPLES])]

    def need_at(X):
        P = points(X)
        d = np.zeros(len(P))
        for g in groups:
            s = pg == g
            if s.any() and msubs[g] is not None:
                d[s] = msubs[g].measure(P[s])['d']
        return np.maximum(margin - d, 0.)

    def disp(f):
        D = Ud * ((Wk @ f) * ramp)[:, None]
        D[~live] = 0.
        return D

    tol = FILL_TOL_MM / 1000
    need = need_at(out.V)
    b = need * rsum
    fcap = FILL_FIELD_CAP * float(np.percentile(need[need > 0], 99)) + margin if (need > 0).any() else 0.
    Lf = _fill_laplacian(fb.V, fb.F)
    sigma = FILL_SIGMA_PCT / 100 * H

    def run(b_, f0=None):
        f_ = _solve_field(A, b_, Lf, sigma, f0)
        if FILL_SLOPE_CAP > 0:
            f_ = _slope_cap(f_, fb.V, fb.F, FILL_SLOPE_CAP)
        return np.minimum(f_, fcap)

    f = run(b)
    passes = [{'need_mm_max': round(float(need.max() * 1000), 1), 'points_needing': int((need > 0).sum())}]
    prev = need.copy()
    live_c = np.ones(len(need), bool)                               # constraints still raised (dropped when a pass made no progress)
    for _ in range(FILL_PASSES - 1):
        res = need_at(out.V + disp(f))
        stuck = (res > tol) & (res > FILL_STUCK_FRAC * prev)        # moving along the field does not clear it (a concave crease, another part)
        live_c &= ~stuck
        passes.append({'residual_mm_max': round(float(res.max() * 1000), 1), 'points': int((res > tol).sum()), 'dropped': int((~live_c).sum())})
        go = live_c & (res > tol)
        if not go.any():
            break
        b = b + np.where(go, res, 0.) * rsum
        prev = np.where(go, res, prev)
        f = run(b, f)
    D = disp(f)
    res = need_at(out.V + D)
    passes.append({'final_residual_mm_max': round(float(res.max() * 1000), 1), 'points': int((res > 2e-3).sum())})
    U1 = out.V + D
    info = {'passes': passes, 'field_mm_max': round(float(f.max() * 1000), 1), 'constraint_points': int(A.shape[0]), 'field_vertices': int(n)}
    if RIDER_SYNC:
        info['riders'] = rider_sync(out.V, out.F, out.role, U1, H)
    mv = np.linalg.norm(U1 - out.V, axis=1) * 1000
    info.update({'seconds': round(time.monotonic() - t0, 2), 'moved_mm_max': round(float(mv.max()), 1),
                 'moved_mm_p90': round(float(np.percentile(mv[mv > .5], 90)), 1) if (mv > .5).any() else 0., 'vertices_moved': int((mv > .5).sum())})
    return U1, info
