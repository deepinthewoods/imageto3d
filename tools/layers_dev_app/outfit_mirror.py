"""Mirrored outfits (user decisions 2026-11-29): the per-unit **Mirror** control of the 3D tab, None / Left / Right, for `outfit` units.

With Left (Right) the final outfit is the anatomical-left (right) half of the generated mesh plus its reflection across the body's sagittal
plane, so the layers, Aligned, ready.json and the game get a symmetric outfit. **The shoes always come from the RIGHT** (the concepts keep
the anatomical-left foot bare as an anchor): the outfit's own shoe slots, cut from the right leg, the left one its mirror (layers.module_layers,
unchanged). **The hands** (white left hand = alignment anchor) follow the unit's HAND JOIN, see "The hands"; nothing of them is made here.

Where everything happens (ONE place, after the label edits: the build reads the edited shadow module when the user painted):
`layers.module_layers(..., mirror=choice)` calls `mirror_arrays` on the loaded module and builds the outfit slots from the result.
The 3D modal's editor / viewer shows the same cut on the unaligned LOD GLB (tools/preview/web/mirror3d.js, the same rules in JS).

THE CUT is made in the model's OWN space (the GLB before the alignment field: `Mesh.pre`, a uniform scale + shift of the GLB), so the editor
and the build keep the same faces and split the same faces:
  * the plane is the base's sagittal plane as the reduction fitted it to the model (reduced/manifest.json `mirror.plane_x_mesh`; without it
    the ICP fit's own x shift): `plane_review`;
  * CENTRE SNAP (user 2026-11-29: "a distance threshold slider so we can avoid tiny triangles in the middle of the mesh"): a vertex within
    `snap` (% of the model's height, 0..SNAP_MAX, default SNAP_DEFAULT) of the plane, on either side, that is an end of an edge CROSSING the
    plane is MOVED onto it; a face left with all its corners on the plane or on the discarded side is dropped; only a face that still crosses
    the plane (corners beyond the band on both sides) is split along it. snap 0 = a plain split. (Only the ends of crossing edges: a surface
    that merely comes near the plane without crossing it, the inside of a thigh, is not pulled onto it and welded to its reflection.);
  * the kept half is reflected (winding flipped, `.l` / `.r` body parts swapped, roles kept, provenance `mirror`) and the vertices on the plane
    are SHARED by both halves: the seam is welded by construction, no gap and no overlap.
In game space the seam vertices are put exactly on the game body's plane x = x0 (`fit_lab.mirror_plane`); where the aligned seam was not on it
the difference fades out over SEAM_FADE_M from the seam (no kept vertex may end beyond the plane: it is clamped onto it and welded too).

THE HANDS and the HAND JOIN (user 2026-11-29). "The left hand is stitched weirdly" (an orc whose generated arms were not symmetric: the
reflected right hand was grafted onto the left forearm at a wrist plane measured on the model, 166 open edges), then "it does make sense
because the left hand is white coloured for alignment ... I'd like to select wrist or elbow for the hand bits, some of them have complicated
stuff going on at the cuffs", then a third option "on a lot of meshes it doesn't matter, they are the same". So Left has a per-unit
`hand_join` (Right has none: its hand and forearm are already the kept half's; the build is the plain half + reflection with no hand cut):
  * 'wrist' (the DEFAULT; spec 'left:1.0'): the outfit layers END at the game body's wrist rings (forearm_stretch.* | hand.*); the right hand is
    cut from the UNMIRRORED module at the right wrist ring, the left hand is the same cut of the reflected module (gd.mirror_mesh), and both
    are welded into each outfit layer on the ring's own vertices (layers.hand_layers / join_hands);
  * 'elbow' (spec 'left:1.0:elbow'): the same with the right FOREARM + hand cut at the game body's elbow ring (arm_stretch.* | forearm_stretch.*,
    the armour gloves' lower_arm seam): the outfit layers end at the elbow rings;
  * 'mirrored' (spec 'left:1.0:mirrored'): nothing special: the left half's own hand and forearm are kept and reflected with everything else.
So every wrist / elbow seam lies on the game body's vertices and no stitch between two different cut loops is needed. `preview_faces` is the
editor's version (whole faces by body part, no ring).

Label edits stay per ORIGINAL face of the GLB: nothing here renumbers or rewrites them; the face a mirrored copy shows is its source face.

The choice itself (stdlib part, read by the v2 server too): `<module>/mirror_choice.json` = {"mirror": "left" | "right", "snap": 1.0,
"updated": ISO}; no file = None (everything as before). It is a BUILD INPUT: `build.fingerprint_module(..., mirror=spec)` (spec = 'left:1.0'),
so another choice is another build id and published layers of the old choice are stale. The hand join is part of the spec only when it is not
the default (and only with Left): 'left:1.0' = wrist, 'left:1.0:elbow', 'left:1.0:mirrored'; the file also has "hand_join" for Left.
"""
import json
import math
from pathlib import Path

CHOICE_FILE = 'mirror_choice.json'
SIDES = ('left', 'right')
HAND_JOINS = ('mirrored', 'wrist', 'elbow')   # Left only (user 2026-11-29): see THE HANDS above
HAND_JOIN_DEFAULT = 'wrist'                   # (a saved choice without one, and 'left:1.0', are this: existing choices stay valid)
SNAP_DEFAULT = 1.0           # % of the model's height (about 18 mm on a 1.8 m body). Scratch builds 2026-11-29 (README "Mirrored outfits"): from here
                             # on no face thinner than 1 mm is left along the seam; the chest / back are not visibly bent
SNAP_MAX = 3.0               # the slider's limit: moving vertices further flattens the chest / back towards the centre plane
SNAP_STEP = 0.1
WRIST_UP = 0.15              # NOT USED any more (the wrist plane of the old hand graft, user 2026-11-29). Kept only because a v2 server started
                             # before that change still reads it for mirror_info; remove once no such server runs
SEAM_FADE_M = 0.10           # game space: the seam's move onto x0 fades out over this distance from the seam
EPS = 1e-9


# ------------------------------------------------------------------------------------------------------------- the choice (stdlib)

def normalise(side, snap=None, hand_join=None):
    """{'side': 'left' | 'right', 'snap': 0..SNAP_MAX in steps of SNAP_STEP} or None (`side` None / 'none'); Left with a hand join other than the
    default also has 'hand_join': 'mirrored' | 'elbow' (Right has none, the wrist is the default: neither is stored, so a choice made before
    the hand join existed is the same dict). ValueError for anything else, a bad `hand_join` too."""
    if side in (None, '', 'none'):
        return None
    if side not in SIDES:
        raise ValueError(f'mirror must be none, left or right, got {side!r}')
    if hand_join in ('',):
        hand_join = None
    if hand_join is not None and hand_join not in HAND_JOINS:
        raise ValueError(f'hand join must be one of {", ".join(HAND_JOINS)}, got {hand_join!r}')
    if snap is None:
        snap = SNAP_DEFAULT
    if isinstance(snap, bool) or not isinstance(snap, (int, float)) or not math.isfinite(snap) or not 0 <= snap <= SNAP_MAX:
        raise ValueError(f'mirror snap must be a number from 0 to {SNAP_MAX} (% of the height), got {snap!r}')
    choice = {'side': side, 'snap': round(round(float(snap) / SNAP_STEP) * SNAP_STEP, 1)}
    if side == 'left' and hand_join not in (None, HAND_JOIN_DEFAULT):
        choice['hand_join'] = hand_join
    return choice


def hand_join_of(choice):
    """The hand join in force of a choice: 'wrist' / 'elbow' / 'mirrored' for Left, None for Right (plain half + reflection) and for no choice."""
    if not choice or choice['side'] != 'left':
        return None
    return choice.get('hand_join') or HAND_JOIN_DEFAULT


def spec(choice):
    """'left:1.0' / 'left:1.0:elbow' (the CLI / fingerprint form; the default wrist has no suffix) or None."""
    if not choice:
        return None
    base = f"{choice['side']}:{choice['snap']:.1f}"
    return f"{base}:{choice['hand_join']}" if choice.get('hand_join') else base


def parse(text):
    """The choice of a spec ('none', 'left', 'right:0.5', 'left:1.0:elbow', 'left::mirrored'); ValueError for a bad one."""
    if text in (None, '', 'none'):
        return None
    side, _, rest = str(text).partition(':')
    snap, _, join = rest.partition(':')
    try:
        value = float(snap) if snap else None
    except ValueError:
        raise ValueError(f'bad mirror snap in {text!r}') from None
    return normalise(side, value, join or None)


def read_choice(module_dir, strict=False):
    """The saved choice of a module folder, or None (no file). An unreadable / invalid file is None too, or a ValueError with `strict` (the
    build: never silently unmirrored)."""
    path = Path(module_dir) / CHOICE_FILE
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError('not an object')
        return normalise(data.get('mirror'), data.get('snap'), data.get('hand_join'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        if strict:
            raise ValueError(f'{path}: unreadable mirror choice ({error})') from error
        return None


def plane_review(manifest):
    """(x, source): the sagittal plane x = const of the model in the reduction's review space (height 2, the space of reduced/manifest.json):
    `mirror.plane_x_mesh` (the base's own symmetry plane mapped through the ICP fit), else the ICP fit's x shift, else 0."""
    mir = manifest.get('mirror') if isinstance(manifest.get('mirror'), dict) else {}
    x = mir.get('plane_x_mesh')
    if mir.get('enabled') and isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x):
        return float(x), 'manifest mirror.plane_x_mesh'
    fit = (manifest.get('parts') or {}).get('fit') if isinstance(manifest.get('parts'), dict) else None
    if isinstance(fit, dict) and fit.get('used') == 'icp':
        try:
            return float(fit['translation'][0]), 'manifest parts.fit translation'
        except (KeyError, IndexError, TypeError, ValueError):
            pass
    return 0., 'x = 0'


def left_sign_review(manifest):
    """+1 / -1: the sign of (x - plane) of the anatomical LEFT in review space (the base symmetry record; +1 without one: the bases face -y)."""
    sym = (manifest.get('mirror') or {}).get('base_symmetry') if isinstance(manifest.get('mirror'), dict) else None
    x = sym.get('left_mean_x') if isinstance(sym, dict) else None
    return -1. if isinstance(x, (int, float)) and x < 0 else 1.


# ------------------------------------------------------------------------------------------------------------------- geometry (numpy)

def split_faces(F, d):
    """Split the triangles `F` along the zero set of the per-vertex value `d` (already snapped: exactly 0 on the plane). A triangle with
    corners on both sides is cut along the plane (one new vertex per crossed edge, shared by both triangles of the edge); nothing else changes.
    Returns {'pairs': (k, 2) vertex pairs, 't': (k,) (new vertex n + i = a + t (b - a)), 'pos' / 'neg': (faces, parent face per face) on the
    d >= 0 / d <= 0 side, 'flat': faces with all three corners on the plane (in neither side)}; every face keeps its winding."""
    import numpy as np
    F = np.asarray(F, np.int64).reshape(-1, 3)
    d = np.asarray(d, np.float64)
    s = np.sign(d)[F] if len(F) else np.zeros((0, 3))
    pos = (s >= 0).all(1) & (s > 0).any(1)
    neg = (s <= 0).all(1) & (s < 0).any(1)
    flat = (s == 0).all(1)
    n, cache, pairs, ts = len(d), {}, [], []

    def mid(a, b):
        key = (a, b) if a < b else (b, a)
        i = cache.get(key)
        if i is None:
            i = cache[key] = n + len(pairs)
            pairs.append(key)
            ts.append(d[key[0]] / (d[key[0]] - d[key[1]]))
        return i
    out = {1: ([], []), -1: ([], [])}
    for f in np.flatnonzero(~(pos | neg | flat)):
        tri = [int(x) for x in F[f]]
        sg = [int(x) for x in s[f]]
        if 0 in sg:                                                   # one corner on the plane, the other two on opposite sides
            k = sg.index(0)
            z, x, y = tri[k], tri[(k + 1) % 3], tri[(k + 2) % 3]
            m = mid(x, y)
            for t, side in (((z, x, m), sg[(k + 1) % 3]), ((z, m, y), sg[(k + 2) % 3])):
                out[side][0].append(t)
                out[side][1].append(f)
        else:                                                         # one corner alone on its side
            k = next(i for i in range(3) if sg[i] != sg[(i + 1) % 3] and sg[i] != sg[(i + 2) % 3])
            a, b, c = tri[k], tri[(k + 1) % 3], tri[(k + 2) % 3]
            mab, mca = mid(a, b), mid(c, a)
            out[sg[k]][0].append((a, mab, mca))
            out[sg[k]][1].append(f)
            out[-sg[k]][0].extend([(mab, b, c), (mab, c, mca)])
            out[-sg[k]][1].extend([f, f])

    def side(mask, extra):
        whole = np.flatnonzero(mask)
        return (np.concatenate([F[whole], np.asarray(extra[0], np.int64).reshape(-1, 3)]),
                np.concatenate([whole, np.asarray(extra[1], np.int64)]))
    return {'pairs': np.asarray(pairs, np.int64).reshape(-1, 2), 't': np.asarray(ts, np.float64), 'pos': side(pos, out[1]),
            'neg': side(neg, out[-1]), 'flat': np.flatnonzero(flat)}


def _nearest(P, Q, chunk=2048):
    """(index into Q, distance) of the nearest point of Q for every point of P (brute force in chunks: Q is the seam, small)."""
    import numpy as np
    idx, dist = np.zeros(len(P), np.int64), np.zeros(len(P))
    for i in range(0, len(P), chunk):
        D = np.linalg.norm(P[i:i + chunk, None] - Q[None], axis=2)
        idx[i:i + chunk] = D.argmin(1)
        dist[i:i + chunk] = D.min(1)
    return idx, dist


def _swap_table(part_names):
    return [part_names.index(n[:-2] + ('.r' if n.endswith('.l') else '.l')) if n[-2:] in ('.l', '.r') and (n[:-2] + ('.r' if n.endswith('.l') else '.l')) in part_names
            else i for i, n in enumerate(part_names)]


def open_edges(F):
    """The edges used by exactly one face, (k, 2) sorted vertex pairs."""
    import numpy as np
    F = np.asarray(F, np.int64).reshape(-1, 3)
    if not len(F):
        return np.zeros((0, 2), np.int64)
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    u, cnt = np.unique(E, axis=0, return_counts=True)
    return u[cnt == 1]


def preview_faces(parent, part, part_names, side, hand_join=HAND_JOIN_DEFAULT):
    """The SOURCE faces the 3D modal's editor shows for a mirrored unit (tools/preview/web/mirror3d.js; user 2026-11-29): the faces `parent` of
    the plain half + reflection (mirror_arrays), with the hands from the right by body part for Left and the 'wrist' / 'elbow' join: the faces
    labelled hand.l (elbow: and forearm_stretch.l) are not shown and every face labelled hand.r (elbow: and forearm_stretch.r) is (whole, in
    its place and reflected). With Right, or the 'mirrored' join, the kept half is shown as it is. `part` = the raw body-part index per source
    face. The build cuts the same piece at the game body's wrist / elbow ring instead (module doc, THE HANDS); the editor has no game body, so
    its border is the label border. Returns a sorted list."""
    import numpy as np
    part = np.asarray(part, np.int64)
    shown = np.zeros(len(part), bool)
    shown[np.asarray(parent, np.int64)] = True
    names = list(part_names)
    if side == 'left' and hand_join != 'mirrored' and 'hand.r' in names and (part == names.index('hand.r')).any():
        pairs = [('hand.l', 'hand.r')] + ([('forearm_stretch.l', 'forearm_stretch.r')] if hand_join == 'elbow' else [])
        for left, right in pairs:
            if left in names:
                shown[part == names.index(left)] = False
            if right in names:
                shown[part == names.index(right)] = True
    return [int(i) for i in np.flatnonzero(shown)]


def mirror_arrays(U, V, F, role, part, prov, part_names, *, side, plane_u, x0, left_sign, snap_u):
    """The mirrored outfit of a loaded module (module doc). `U` = the vertices in the model's own space (before the alignment field), `V` = the
    same vertices in game space, `F` faces with `role` / `part` (index into `part_names`) / `prov` per face; `plane_u` = the cut plane's x in U
    space, `x0` = the game body's plane, `left_sign` = sign of (x - plane) of the anatomical left (the same in both spaces), `snap_u` = the
    centre snap distance in U units. The plain half + reflection: the hands are the layer code's (module doc, THE HANDS).
    Returns {'V', 'F', 'role', 'part', 'prov', 'parent' (source face per face), 'mirrored' (bool per face: the reflected copy), 'notes'}."""
    import numpy as np
    if side not in SIDES:
        raise ValueError(f'side must be left or right, got {side!r}')
    U, V = np.array(U, np.float64), np.array(V, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    role, part, prov = np.asarray(role), np.asarray(part, np.int64), np.asarray(prov)
    keep = float(left_sign) if side == 'left' else -float(left_sign)
    band = max(float(snap_u), EPS)
    notes = {'side': side, 'snap_m': round(float(snap_u), 6), 'faces_in': int(len(F))}

    def grow(sp):
        nonlocal U, V
        if len(sp['pairs']):
            a, b, t = sp['pairs'][:, 0], sp['pairs'][:, 1], sp['t'][:, None]
            U = np.concatenate([U, U[a] + t * (U[b] - U[a])])
            V = np.concatenate([V, V[a] + t * (V[b] - V[a])])

    # ---- the centre: snap, split, keep the chosen half
    d = keep * (U[:, 0] - plane_u)
    d_model = d.copy()                                                # where every vertex was, before the snap
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]) if len(F) else np.zeros((0, 2), np.int64)
    crossing = np.zeros(len(U), bool)
    crossing[E[d[E[:, 0]] * d[E[:, 1]] < 0].ravel()] = True          # the ends of the edges that cross the plane
    near = (np.abs(d) <= band) & (crossing | (np.abs(d) <= EPS))
    used = np.zeros(len(U), bool)
    used[F.ravel()] = True
    U[near, 0] = plane_u
    d[near] = 0.
    sp = split_faces(F, d)
    grow(sp)
    d = np.concatenate([d, np.zeros(len(sp['pairs']))])
    d_model = np.concatenate([d_model, np.zeros(len(sp['pairs']))])
    Kf, Kp = sp['pos']
    Of, Op = sp['neg']
    notes['centre'] = {'snapped_vertices': int((near & used & (np.abs(d_model[:len(near)]) > EPS)).sum()), 'split_faces': int(len(np.intersect1d(Kp, Op))),
                       'split_edges': int(len(sp['pairs'])), 'flat_faces_dropped': int(len(sp['flat'])), 'kept_faces': int(len(Kf))}
    Xf, Xp = Kf, Kp
    names = list(part_names)

    # ---- game space: the seam onto x = x0, the difference fading out; nothing of the kept half may stay beyond the plane
    usedX = np.zeros(len(V), bool)
    usedX[Xf.ravel()] = True
    seam = usedX & (d == 0)
    s = keep * (V[:, 0] - x0)
    # how far the model's own plane lies from x0 at each seam vertex (its aligned place minus its place in the model; a snapped vertex's own
    # snap distance is NOT part of it: that move stays local)
    off = s[:len(d_model)] - d_model
    on_plane = seam.copy()
    cn = {'seam_vertices': int(seam.sum())}
    if seam.any():
        vs = np.flatnonzero(usedX)
        idx, dist = _nearest(V[vs], V[seam])
        delta = off[np.flatnonzero(seam)][idx]
        s_new = s[vs] - delta * np.clip(1. - dist / SEAM_FADE_M, 0., 1.)
        beyond = s_new < 0
        s_new[beyond | seam[vs]] = 0.
        on_plane[vs[beyond]] = True
        V[vs, 0] = x0 + keep * s_new
        ds = np.abs(off[np.flatnonzero(seam)])
        cn.update({'seam_shift_mm_median': round(float(np.median(ds)) * 1000, 2), 'seam_shift_mm_max': round(float(ds.max()) * 1000, 2),
                   'clamped_vertices': int((beyond & ~seam[vs]).sum())})
    else:
        vs = np.flatnonzero(usedX)
        beyond = s[vs] < 0
        V[vs[beyond], 0] = x0
        on_plane[vs[beyond]] = True
        cn['clamped_vertices'] = int(beyond.sum())
    notes['game'] = cn
    flat = on_plane[Xf].all(1)
    Xf, Xp = Xf[~flat], Xp[~flat]
    notes['game']['flat_faces_dropped'] = int(flat.sum())

    # ---- reflect; the vertices on the plane are shared by both halves (the welded seam)
    twin = np.arange(len(V))
    dup = np.flatnonzero(usedX & ~on_plane)
    twin[dup] = len(V) + np.arange(len(dup))
    Vm = V[dup].copy()
    Vm[:, 0] = 2 * x0 - Vm[:, 0]
    V = np.concatenate([V, Vm])
    Mf = twin[Xf][:, [0, 2, 1]]
    swap = np.asarray(_swap_table(names), np.int64)
    safe = lambda p: np.where((p >= 0) & (p < len(swap)), swap[np.clip(p, 0, len(swap) - 1)], p)   # noqa: E731
    prov_x = prov[Xp].copy()
    part_x = part[Xp].copy()
    prov_m = np.where(prov[Xp] == 'tripo', 'mirror', prov[Xp])
    Fall = np.concatenate([Xf, Mf])
    used_v, Fc = np.unique(Fall, return_inverse=True)
    out = {'V': V[used_v], 'F': Fc.reshape(-1, 3), 'role': np.concatenate([role[Xp], role[Xp]]),
           'part': np.concatenate([part_x, safe(part_x)]), 'prov': np.concatenate([prov_x, prov_m]),
           'parent': np.concatenate([Xp, Xp]), 'mirrored': np.r_[np.zeros(len(Xf), bool), np.ones(len(Mf), bool)]}
    # what the result looks like: open edges (the source's own: the cut adds none) and the thinnest faces along the seam
    oe = open_edges(out['F'])
    Pm = out['V']
    seam_new = np.abs(Pm[:, 0] - x0) <= 1e-12
    touch = seam_new[out['F']].any(1)
    tri = Pm[out['F'][touch]]
    if len(tri):
        e = np.stack([np.linalg.norm(tri[:, i] - tri[:, (i + 1) % 3], axis=1) for i in range(3)], 1)
        area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2
        height = 2 * area / np.maximum(e.max(1), 1e-30)
        notes['seam_faces'] = {'faces': int(len(tri)), 'thinnest_mm': round(float(height.min()) * 1000, 3),
                               'thinner_than_1mm': int((height < 1e-3).sum()), 'shortest_edge_mm': round(float(e.min()) * 1000, 3)}
    else:
        notes['seam_faces'] = {'faces': 0}
    notes.update({'faces_out': int(len(out['F'])), 'vertices_out': int(len(Pm)), 'open_edges': int(len(oe)),
                  'open_edges_source': int(len(open_edges(F))), 'seam_vertices_shared': int(seam_new.sum())})
    out['notes'] = notes
    return out
