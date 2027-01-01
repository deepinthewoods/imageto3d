"""Mirror in Aligned (user 2026-12-10): a FAST mirror of an already built, unmirrored outfit unit, made from its published layers.

    python tools/layers/layer_mirror.py <module>/layers --lod 0p2 --side left|right [--snap 1.0] [--source-variant hand] [--out DIR] [--force] [--gpu]

    mirror_build(layers_root, lod, side, snap=1.0, source_variant=None, out_root=None, force=False, gpu=False) -> dict     (the CLI's last stdout line, as JSON)

The 3D tab's Mirror (outfit_mirror.py) is a BUILD INPUT: the module is mirrored before anything is cut, so changing it means Back to 3D and a
full layer build (minutes). This module is the other way round: it takes the layers the normal build already published and mirrors THEM, in
seconds, with no fit, no fill and no cut being run again. It is NOT imported by the build (not in build.CODE_DEPS): a normal build is never
slower for it and never stale because of it. The result is a build of its own BESIDE the source build, in the builder's format (build.json,
slot GLBs with the morph targets, slot JSONs, scenes/), validated with build.validate_build and published under build's publish lock:

    source pointer                 mirror pointers
    current_<lod>.json             current_<lod>__mleft.json        current_<lod>__mright.json
    current_<lod>__hand.json       current_<lod>__hand__mleft.json  current_<lod>__hand__mright.json     (the hand-aligned variant's)
    build id  <lod>[__hand]__m<side>-<fp12>;  fingerprint = sha256(source build id, source fingerprint, side, snap, this file)

so it is out of date (and made again, in seconds) when the source build, the snap or this file changes; the source pointer is never touched.
build.json has `aligned_mirror` = {side, snap, source_build_id, source_fingerprint, source_tag} and `metrics.layer_mirror` (what was done per
slot); `mirror` (the 3D tab's choice) stays absent: the unit IS unmirrored in 3D.

WHAT IS MADE
  * the outfit's body layers (`outfit`, `outfit_above_knee`, `outfit_above_ankle`: whatever the source has): read from the source GLB (verified
    bytes; positions and the morph targets `fill` / `fill_shoulders`, welded; the `backing` faces dropped), then `mirror_layer`:
      - the plane is the GAME body's sagittal plane x = x0 (fit_lab.mirror_plane: the plane outfit_mirror puts the seam on);
      - CENTRE SNAP as outfit_mirror's (snap = % of the game body's height, 0..3, default 1.0): an end of an edge crossing the plane that lies
        within the snap distance is moved onto the plane; vertices lying on a game-body vertex and skin that does not move with the slider
        (seam rings, ring-line vertices, the seam band, ring caps) are never moved;
      - the faces still crossing are split on the plane (outfit_mirror.split_faces), the base position AND the morph move interpolated on
        every split edge; the chosen anatomical half is kept;
      - a vertex on the plane gets no morph move across it (x part 0 in every target: the centre seam stays welded at every Amount and
        Shoulders value), and a kept vertex whose move would cross the plane is stopped on it;
      - a kept vertex that lies on the plane without the kept half ending there (the surface only touches the plane) is put 0.01 mm into the
        kept half, so no edge carries four faces;
      - the fold guard of the builder runs on the faces at the seam only, and only on faces this step made turn (layers.patch_fold_guard;
        nothing away from the seam changes, so the borders to the shoes and the arm ends keep their exact moves);
      - the half is reflected (winding flipped, provenance `tripo` -> `mirror`), the vertices on the plane shared by both halves;
      - a reflected vertex whose source lies on a game-body vertex is put on the game vertex of the other side (RING_SNAP_MM), so the seams to
        the bare layers, the shoes and the arm ends are exact;
    then the builder's finishing steps on the new layer: the inside curve (layers.inside_curve; with the shoulder split the two weighted
    curves), the back-face pass (backfaces.fix_backfaces) and layers.write_layer.
  * the SHOES (`lower_leg.r/.l`, `foot.r/.l`): the source's files, unchanged (the shoes always come from the right).
  * the ARM ENDS (`forearm_gen.*`, `hand_gen.*`): both arms get the chosen side's. The chosen side's slots are the source's files, unchanged;
    the other side's are their plain reflection (`reflect_layer`: every vertex, the morphs, the backing faces; ring vertices onto the other
    side's game ring). Outfit and forearm are reflected by the same rule, so a divided sleeve's elbow border (layers.ElbowSeam) meets on the
    reflected side exactly as it does on the chosen side. The source's `_fromr` / `_froml` slots are not carried (they were fitted to the
    OTHER upper sleeve): the app's "Arm ends from" has nothing to offer on a mirrored build, Game hands (wrist / elbow) work as before.

Only for an UNMIRRORED outfit build (a unit mirrored in 3D is refused). The stdlib part (the choice, the names, the fingerprint) is read by
the v2 server; numpy and the layer code are imported only by `mirror_build`.
"""
import hashlib
import json
import math
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIDES = ('left', 'right')
SNAP_DEFAULT = 1.0           # % of the game body's height (outfit_mirror.SNAP_DEFAULT: the same slider)
SNAP_MAX = 3.0
SNAP_STEP = 0.1
SEP = '__'                   # build.VARIANT_SEP
SCHEMA = 1                   # bump with a change of what the fingerprint covers
BODY_SLOTS = ('outfit', 'outfit_above_knee', 'outfit_above_ankle')
ARM_ENDS = ('forearm_gen', 'hand_gen')                                # '<limb>.r' / '<limb>.l': each side from the chosen side
DROPPED = ('forearm_gen_fromr.l', 'hand_gen_fromr.l', 'forearm_gen_froml.r', 'hand_gen_froml.r')   # never in a mirrored build (module doc)
TARGETS = ('fill', 'fill_shoulders')
PIN_MM = 0.01                # a layer vertex this close to a game-body vertex lies ON it (a seam ring / body strip vertex; GLBs are float32)
RING_SNAP_MM = 1.0           # a reflected such vertex is put on the game vertex nearest to its reflection when that is this close
PLANE_EPS_M = 1e-7           # |x - x0| below this is on the plane
PIN_PLANE_M = 5e-4           # a pinned vertex this close to the plane counts as on it (it is not moved: both halves share it)
TOUCH_OFF_MM = 0.01          # a kept vertex that only touches the plane is put this far into the kept half (see mirror_layer)
GUARD_RINGS = 2              # the fold guard checks the faces within this many vertex rings of the seam / a stopped vertex


# ----------------------------------------------------------------------------------------------------- the choice, names, fingerprint (stdlib)

def normalise(side=None, snap=None, *, legs=None, arms=None):
    """Normalise a Mirror in Aligned choice:
      - Whole body: `{'side': 'left' | 'right', 'snap': 0..SNAP_MAX}` (existing format; `legs` / `arms` ignored when whole `side` is set)
      - Partial symmetry (user 2026-12-15): `{'legs'?: 'left' | 'right', 'arms'?: 'left' | 'right', 'snap': 0..SNAP_MAX}` (at least one of
        `legs` or `arms` set; `side` absent)
      - None when none of `side`, `legs`, `arms` is set.
    ValueError for anything else."""
    if isinstance(side, dict) and snap is None and legs is None and arms is None:
        return normalise(side.get('side'), side.get('snap'), legs=side.get('legs'), arms=side.get('arms'))
    def _opt(val, name):
        if val in (None, '', 'none'):
            return None
        if val not in SIDES:
            raise ValueError(f'{name} must be none, left or right, got {val!r}')
        return val
    s_whole = _opt(side, 'mirror')
    s_legs = _opt(legs, 'mirror legs')
    s_arms = _opt(arms, 'mirror arms')
    if s_whole is None and s_legs is None and s_arms is None:
        return None
    if snap is None:
        snap = SNAP_DEFAULT
    if isinstance(snap, bool) or not isinstance(snap, (int, float)) or not math.isfinite(snap) or not 0 <= snap <= SNAP_MAX:
        raise ValueError(f'mirror snap must be a number from 0 to {SNAP_MAX} (% of the height), got {snap!r}')
    snap_r = round(round(float(snap) / SNAP_STEP) * SNAP_STEP, 1)
    if s_whole is not None:
        return {'side': s_whole, 'snap': snap_r}
    out = {'snap': snap_r}
    if s_legs is not None:
        out['legs'] = s_legs
    if s_arms is not None:
        out['arms'] = s_arms
    return out


def choice_suffix(side_or_choice):
    """Tag suffix after `SEP`: `'mleft'` / `'mright'` for whole-body mirror, `'mlr'` / `'mal'` / `'mlr_mal'` for legs/arms-only."""
    if isinstance(side_or_choice, dict):
        c = normalise(side_or_choice)
        if not c:
            raise ValueError('a mirror choice (side, legs, or arms) is required')
        if c.get('side'):
            return f"m{c['side']}"
        parts = []
        if c.get('legs'):
            parts.append(f"ml{c['legs'][0]}")
        if c.get('arms'):
            parts.append(f"ma{c['arms'][0]}")
        return '_'.join(parts)
    if side_or_choice not in SIDES:
        raise ValueError(f'side must be left or right, got {side_or_choice!r}')
    return f'm{side_or_choice}'


def source_tag(lod, source_variant=None):
    """The tag of the source build: '<lod>' or '<lod>__hand' (build.variant_tag)."""
    return f'{lod}{SEP}{source_variant}' if source_variant else str(lod)


def tag(lod, side_or_choice, source_variant=None):
    """'<lod>__mleft', '<lod>__hand__mright', '<lod>__mlr', '<lod>__mlr_mal': the tag of a mirror build."""
    return f'{source_tag(lod, source_variant)}{SEP}{choice_suffix(side_or_choice)}'


def pointer_name(lod, side_or_choice, source_variant=None):
    return f'current_{tag(lod, side_or_choice, source_variant)}.json'


_CODE = {}


def code_hash():
    """sha256 of this file with LF line endings (cached by size and mtime)."""
    path = Path(__file__).resolve()
    st = path.stat()
    key = (st.st_size, st.st_mtime_ns)
    if _CODE.get('key') != key:
        _CODE['key'], _CODE['hash'] = key, hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
    return _CODE['hash']


def fingerprint(source_record, side_or_choice, snap=None, *, legs=None, arms=None):
    """The fingerprint of the mirror build of `source_record` (a source pointer / build.json): its build id and fingerprint, the choice,
    the snap and this file. ValueError for a record without them or a bad choice."""
    choice = normalise(side_or_choice, snap, legs=legs, arms=arms)
    if not choice:
        raise ValueError('a mirror side (or legs / arms) is required')
    if not isinstance(source_record, dict) or not isinstance(source_record.get('build_id'), str) or not isinstance(source_record.get('fingerprint'), str):
        raise ValueError('the source record has no build id / fingerprint')
    h = hashlib.sha256()
    if choice.get('side'):
        pairs = (('schema', SCHEMA), ('source', source_record['build_id']), ('source_fingerprint', source_record['fingerprint']),
                 ('side', choice['side']), ('snap', f"{choice['snap']:.1f}"), ('code', code_hash()))
    else:
        pairs = (('schema', SCHEMA), ('source', source_record['build_id']), ('source_fingerprint', source_record['fingerprint']),
                 ('legs', choice.get('legs') or ''), ('arms', choice.get('arms') or ''), ('snap', f"{choice['snap']:.1f}"), ('code', code_hash()))
    for k, v in pairs:
        h.update(f'{k}={v}\n'.encode())
    return h.hexdigest()


def source_problem(source_record):
    """Why a build record cannot be mirrored here (None = it can): only an unmirrored outfit build that is not itself a mirror build."""
    if not isinstance(source_record, dict) or source_record.get('status') != 'ok':
        return 'no published source build'
    if source_record.get('kind') != 'outfit':
        return f"mirror in Aligned is for outfit units only, not {source_record.get('kind')!r}"
    if source_record.get('mirror'):
        return 'the unit is mirrored in 3D already'
    if source_record.get('aligned_mirror') is not None:
        return 'the source is itself a mirror build'
    return None


def current_problem(record, source_record, side_or_choice, snap=None, *, legs=None, arms=None):
    """Why the mirror build `record` (a mirror pointer / build.json) is not the mirror of `source_record` with this choice as this code makes
    it (None = it is)."""
    try:
        choice = normalise(side_or_choice, snap, legs=legs, arms=arms)
        want = fingerprint(source_record, choice)
    except ValueError as error:
        return str(error)
    am = record.get('aligned_mirror') if isinstance(record, dict) else None
    if not isinstance(am, dict):
        return 'not a mirror build'
    if am.get('source_build_id') != source_record['build_id']:
        return 'the source build changed'
    if am.get('side') != choice.get('side') or am.get('legs') != choice.get('legs') or am.get('arms') != choice.get('arms') or am.get('snap') != choice.get('snap'):
        return 'another mirror choice'
    if record.get('fingerprint') != want:
        return 'the mirror code or the source changed'
    return None


# ----------------------------------------------------------------------------------------------------------------------- geometry (numpy)

def read_layer(path):
    """A layer GLB of the builder (shell_slots.glb_bytes: unindexed, one primitive per 'role:prov' material) as welded arrays in the builder's
    Z-up space: {'V' (n, 3), 'F' (m, 3), 'role', 'prov' (per face), 'D': {target name: (n, 3) move}}. Corners are welded when their position
    AND every target's move are bit-identical (float32, as written)."""
    import struct

    import numpy as np
    b = Path(path).read_bytes()
    n = struct.unpack_from('<I', b, 12)[0]
    js = json.loads(b[20:20 + n])
    off = 20 + n
    blen = struct.unpack_from('<I', b, off)[0]
    bin_ = b[off + 8:off + 8 + blen]

    def acc(i):
        a = js['accessors'][i]
        bv = js['bufferViews'][a['bufferView']]
        if a['componentType'] != 5126 or a['type'] != 'VEC3':
            raise ValueError(f'{path}: accessor {i} is not float VEC3')
        return np.frombuffer(bin_, np.float32, a['count'] * 3, bv.get('byteOffset', 0) + a.get('byteOffset', 0)).reshape(-1, 3)
    mesh = js['meshes'][0]
    names = list((mesh.get('extras') or {}).get('targetNames', []))
    P, T, roles, provs = [], {k: [] for k in names}, [], []
    for prim in mesh['primitives']:
        if 'indices' in prim:
            raise ValueError(f'{path}: indexed primitive (layers are written unindexed)')
        pos = acc(prim['attributes']['POSITION'])
        P.append(pos)
        for k, t in zip(names, prim.get('targets') or []):
            T[k].append(acc(t['POSITION']))
        role, _, prov = str(js['materials'][prim['material']].get('name', '')).partition(':')
        roles += [role] * (len(pos) // 3)
        provs += [prov] * (len(pos) // 3)
    P = np.concatenate(P)
    T = {k: np.concatenate(v) for k, v in T.items()}
    if any(len(v) != len(P) for v in T.values()):
        raise ValueError(f'{path}: a morph target does not cover every primitive')
    key = np.ascontiguousarray(np.concatenate([P] + [T[k] for k in names], axis=1))
    _, first, inv = np.unique(key.view([('', key.dtype)] * key.shape[1]).ravel(), return_index=True, return_inverse=True)

    def zup(A):
        A = A[first].astype(np.float64)
        return np.c_[A[:, 0], -A[:, 2], A[:, 1]]
    return {'V': zup(P), 'F': inv.reshape(-1, 3).astype(np.int64), 'role': np.asarray(roles, '<U10'), 'prov': np.asarray(provs, '<U8'),
            'D': {k: zup(T[k]) for k in names}}


def split_weights(D):
    """(Dtot, w | None) of a layer's targets {'fill'[, 'fill_shoulders']} (the shoulder split: fill = (1 - w) Dtot, fill_shoulders = w Dtot).
    w where Dtot is zero is taken from the neighbours later (`fill_weights`); NaN here."""
    import numpy as np
    extra = sorted(set(D) - set(TARGETS))
    if extra or 'fill' not in D:
        raise ValueError(f'unsupported morph targets {sorted(D)} (an outfit layer has fill and optionally fill_shoulders)')
    if 'fill_shoulders' not in D:
        return D['fill'].copy(), None
    tot = D['fill'] + D['fill_shoulders']
    den = (tot * tot).sum(1)
    w = np.where(den > 1e-14, (D['fill_shoulders'] * tot).sum(1) / np.maximum(den, 1e-30), np.nan)
    return tot, np.clip(w, 0., 1.)


def fill_weights(w, F):
    """NaN weights (vertices that do not move) take the mean of their neighbours' weights, repeated; what is left is 0."""
    import numpy as np
    w = w.copy()
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    E = np.concatenate([E, E[:, ::-1]])
    for _ in range(50):
        bad = np.isnan(w)
        if not bad.any():
            break
        ok = ~np.isnan(w[E[:, 1]]) & bad[E[:, 0]]
        if not ok.any():
            break
        acc, cnt = np.zeros(len(w)), np.zeros(len(w))
        np.add.at(acc, E[ok, 0], w[E[ok, 1]])
        np.add.at(cnt, E[ok, 0], 1)
        got = cnt > 0
        w[got] = acc[got] / cnt[got]
    return np.nan_to_num(w, nan=0.)


def _edges(F):
    import numpy as np
    return np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1) if len(F) else np.zeros((0, 2), np.int64)


def edge_counts(F):
    """(edges used by one face, edges used by more than two faces) of the triangles F."""
    import numpy as np
    if not len(F):
        return 0, 0
    cnt = np.unique(_edges(F), axis=0, return_counts=True)[1]
    return int((cnt == 1).sum()), int((cnt > 2).sum())


def open_edges(F):
    """The edges used by exactly one face, (k, 2) sorted vertex pairs."""
    import numpy as np
    if not len(F):
        return np.zeros((0, 2), np.int64)
    u, cnt = np.unique(_edges(F), axis=0, return_counts=True)
    return u[cnt == 1]


def turning(V, F, D):
    """Per face: it turns over somewhere along the slider (layers.slider_fold_guard's test: the area along the original normal, a quadratic in
    t, falls to 0.1 % of the start or below on [0, 1]). Faces without area are never turning."""
    import numpy as np
    e1, e2 = V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]
    n0 = np.cross(e1, e2)
    a0 = (n0 * n0).sum(1)
    d1, d2 = D[F[:, 1]] - D[F[:, 0]], D[F[:, 2]] - D[F[:, 0]]
    b_ = (n0 * (np.cross(e1, d2) + np.cross(d1, e2))).sum(1)
    c_ = (n0 * np.cross(d1, d2)).sum(1)
    tm = np.clip(np.where(c_ > 0, -b_ / np.where(c_ > 0, 2 * c_, 1.), 1.), 0, 1)
    return (a0 > 1e-16) & (np.minimum(a0 + b_ + c_, a0 + b_ * tm + c_ * tm * tm) <= 1e-3 * a0)


def _game_match(P, game_V, tol):
    """(index of the nearest game vertex, within `tol`) for the points P."""
    import numpy as np
    from scipy.spatial import cKDTree
    if game_V is None or not len(game_V) or not len(P):
        return np.zeros(len(P), np.int64), np.zeros(len(P), bool)
    dist, idx = cKDTree(np.asarray(game_V, np.float64)).query(P)
    return idx, dist <= tol


def _ring_snap(P, src_on_game, game_V, notes):
    """Put the reflected vertices P whose source lies on a game vertex (`src_on_game`) on the game vertex nearest to them (within RING_SNAP_MM)."""
    import numpy as np
    sel = np.flatnonzero(src_on_game)
    notes.update({'ring_vertices': int(len(sel)), 'ring_vertices_matched': 0, 'ring_snap_mm_max': 0.0})
    if not len(sel):
        return P
    idx, ok = _game_match(P[sel], game_V, RING_SNAP_MM / 1000)
    moved = np.linalg.norm(np.asarray(game_V, np.float64)[idx[ok]] - P[sel[ok]], axis=1)
    P = P.copy()
    P[sel[ok]] = np.asarray(game_V, np.float64)[idx[ok]]
    notes.update({'ring_vertices_matched': int(ok.sum()), 'ring_snap_mm_max': round(float(moved.max()) * 1000, 5) if len(moved) else 0.0})
    return P


def mirror_layer(V, F, role, prov, D, w=None, *, side, x0, left_sign, snap_m, game_V=None, guard=True):
    """The mirrored layer of a built layer (module doc). `V` (n, 3) base positions in game space, `F` faces with `role` / `prov` per face, `D`
    (n, 3) the whole Amount move (base -> Amount 100), `w` the shoulder weight per vertex or None; `x0` the plane, `left_sign` the sign of
    (x - x0) of the anatomical left, `snap_m` the centre snap distance in metres, `game_V` the game body's vertices (None: no pinning, no ring
    snap). Returns {'V', 'F', 'role', 'prov', 'D', 'w', 'mirrored' (per face), 'notes'}."""
    import numpy as np
    from outfit_mirror import split_faces
    if side not in SIDES:
        raise ValueError(f'side must be left or right, got {side!r}')
    V, D = np.array(V, np.float64), np.array(D, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    role, prov = np.asarray(role), np.asarray(prov)
    w = None if w is None else np.array(w, np.float64)
    keep = float(left_sign) if side == 'left' else -float(left_sign)
    notes = {'side': side, 'snap_mm': round(float(snap_m) * 1000, 2), 'faces_in': int(len(F))}
    notes['open_edges_in'], notes['nonmanifold_edges_in'] = edge_counts(F)
    used = np.zeros(len(V), bool)
    used[F.ravel()] = True
    on_game = np.zeros(len(V), bool)
    if game_V is not None:
        on_game = _game_match(V, game_V, PIN_MM / 1000)[1] & used
    # never moved by the centre snap: the vertices on a game vertex, and the skin that does not move with the slider (seam rings and the
    # vertices the builder put on a ring line, the seam band, ring caps): they are where the neighbouring layers expect them
    still = np.zeros(len(V), bool)
    still[F[np.asarray(role) == 'skin'].ravel()] = True
    pinned = on_game | (still & (np.linalg.norm(D, axis=1) <= 1e-9))

    was_turning = turning(V, F, D) if len(F) else np.zeros(0, bool)   # the source's own (seam curtains of the builder): never this step's business

    # ---- the centre: snap, split, keep the chosen half
    d = keep * (V[:, 0] - x0)
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]) if len(F) else np.zeros((0, 2), np.int64)
    crossing = np.zeros(len(V), bool)
    crossing[E[d[E[:, 0]] * d[E[:, 1]] < 0].ravel()] = True          # the ends of the edges that cross the plane
    near = (np.abs(d) <= max(float(snap_m), PLANE_EPS_M)) & crossing & ~pinned
    exact = (np.abs(d) <= PLANE_EPS_M) | (pinned & (np.abs(d) <= PIN_PLANE_M))
    notes['snapped_vertices'] = int((near & ~exact & used).sum())
    notes['pinned_vertices'] = int((pinned & used).sum())
    V[near & ~exact, 0] = x0
    d[near | exact] = 0.
    sp = split_faces(F, d)
    if len(sp['pairs']):
        a, b, t = sp['pairs'][:, 0], sp['pairs'][:, 1], sp['t'][:, None]
        V = np.concatenate([V, V[a] + t * (V[b] - V[a])])
        D = np.concatenate([D, D[a] + t * (D[b] - D[a])])
        if w is not None:
            w = np.concatenate([w, w[a] + sp['t'] * (w[b] - w[a])])
        V[len(d):, 0] = x0
        on_game = np.concatenate([on_game, np.zeros(len(a), bool)])
        d = np.concatenate([d, np.zeros(len(a))])
    Kf, Kp = sp['pos']
    notes.update({'split_edges': int(len(sp['pairs'])), 'flat_faces_dropped': int(len(sp['flat'])), 'kept_faces': int(len(Kf))})
    usedK = np.zeros(len(V), bool)
    usedK[Kf.ravel()] = True
    # a kept vertex on the plane that is on no edge where the kept half ENDS (the surface only touches the plane there and comes back) would be
    # welded to its own reflection for nothing, and an edge between two of them would carry four faces: it goes TOUCH_OFF_MM into the kept half
    plane = usedK & (d == 0)
    notes['touching_vertices'] = 0
    if len(Kf) and plane.any():
        KE = _edges(Kf)
        KE = KE[plane[KE].all(1)]
        seam_v = np.zeros(len(V), bool)
        if len(KE):
            u, cnt = np.unique(KE, axis=0, return_counts=True)
            seam_v[u[cnt == 1].ravel()] = True
        off = plane & ~seam_v & ~on_game
        V[off, 0] = x0 + keep * TOUCH_OFF_MM / 1000
        d[off] = TOUCH_OFF_MM / 1000
        plane &= ~off
        notes['touching_vertices'] = int(off.sum())

    def clamp():
        """No move across the plane: none at all in x on it, and a kept vertex stops on it."""
        D[plane, 0] = 0.
        s_end = d + keep * D[:, 0]
        over = usedK & ~plane & (s_end < 0)
        D[over, 0] = -keep * d[over]
        return over
    stopped = clamp()
    notes['seam_vertices'] = int(plane.sum())
    notes['stopped_vertices'] = int(stopped.sum())

    # ---- the fold guard, on the faces at the seam only (nothing else was changed, and nothing else may change)
    local = np.zeros(len(Kf), bool)
    if len(Kf):
        mark = plane | stopped
        for _ in range(GUARD_RINGS):
            touch = mark[Kf].any(1)
            mark = mark.copy()
            mark[Kf[touch].ravel()] = True
        local = mark[Kf].any(1)
    new = local & ~was_turning[Kp] if len(Kf) else local              # only faces this step made turn (the source's own are left as built)
    g = {'faces_checked': int(local.sum()), 'faces_turning': 0, 'left': 0}
    if guard and new.any():
        g['faces_turning'] = int((turning(V, Kf, D) & new).sum())
        if g['faces_turning']:
            import layers
            pn = layers.patch_fold_guard(V, Kf, D, lambda Dx: turning(V, Kf, Dx) & new)
            clamp()
            g.update({'rounds': pn['rounds'], 'shrink': pn['shrink'], 'vertices': pn['vertices']})
        g['left'] = int((turning(V, Kf, D) & new).sum())
    notes['fold_guard'] = g
    notes['faces_turning_in_source'] = int(was_turning[Kp].sum()) if len(Kf) else 0

    # ---- reflect; the vertices on the plane are shared by both halves (the welded seam)
    twin = np.arange(len(V))
    dup = np.flatnonzero(usedK & ~plane)
    twin[dup] = len(V) + np.arange(len(dup))
    Vm, Dm = V[dup].copy(), D[dup].copy()
    Vm[:, 0] = 2 * x0 - Vm[:, 0]
    Dm[:, 0] = -Dm[:, 0]
    rs = {}
    Vm = _ring_snap(Vm, on_game[dup], game_V, rs)
    notes['rings'] = rs
    Vall, Dall = np.concatenate([V, Vm]), np.concatenate([D, Dm])
    wall = None if w is None else np.concatenate([w, w[dup]])
    Mf = twin[Kf][:, [0, 2, 1]]
    Fall = np.concatenate([Kf, Mf])
    used_v, Fc = np.unique(Fall, return_inverse=True)
    out = {'V': Vall[used_v], 'F': Fc.reshape(-1, 3), 'D': Dall[used_v], 'w': None if wall is None else wall[used_v],
           'role': np.concatenate([role[Kp], role[Kp]]), 'prov': np.concatenate([prov[Kp], np.where(prov[Kp] == 'tripo', 'mirror', prov[Kp])]),
           'mirrored': np.r_[np.zeros(len(Kf), bool), np.ones(len(Mf), bool)]}
    P = out['V']
    seam = np.abs(P[:, 0] - x0) <= PLANE_EPS_M
    tri = P[out['F'][seam[out['F']].any(1)]]
    if len(tri):
        e = np.stack([np.linalg.norm(tri[:, i] - tri[:, (i + 1) % 3], axis=1) for i in range(3)], 1)
        height = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / np.maximum(e.max(1), 1e-30)
        notes['seam_faces'] = {'faces': int(len(tri)), 'thinnest_mm': round(float(height.min()) * 1000, 3), 'thinner_than_1mm': int((height < 1e-3).sum())}
    else:
        notes['seam_faces'] = {'faces': 0}
    notes['open_edges'], notes['nonmanifold_edges'] = edge_counts(out['F'])
    oe = open_edges(out['F'])                                         # (a source ring that crosses the plane is cut there: one open edge more per cut)
    notes['seam_open_edges'] = int(seam[oe].all(1).sum()) if len(oe) else 0      # open edges ALONG the seam: none, it is welded
    notes.update({'faces_out': int(len(out['F'])), 'vertices_out': int(len(P)),
                  'seam_move_x_mm_max': round(float(np.abs(out['D'][seam, 0]).max()) * 1000, 6) if seam.any() else 0.0})
    out['notes'] = notes
    return out


def reflect_layer(V, F, role, prov, D, w=None, *, x0, game_V=None):
    """The plain reflection of a whole layer across x = x0 (an arm end for the other arm): every vertex and its move reflected, the winding
    flipped, provenance `tripo` -> `mirror` (`backing` and the others kept), ring vertices put on the other side's game vertices. Returns the
    same dict as `mirror_layer`."""
    import numpy as np
    V, D = np.array(V, np.float64), np.array(D, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    prov = np.asarray(prov)
    notes = {'faces': int(len(F))}
    on_game = _game_match(V, game_V, PIN_MM / 1000)[1] if game_V is not None else np.zeros(len(V), bool)
    V[:, 0] = 2 * x0 - V[:, 0]
    D[:, 0] = -D[:, 0]
    rs = {}
    V = _ring_snap(V, on_game, game_V, rs)
    notes['rings'] = rs
    return {'V': V, 'F': F[:, [0, 2, 1]], 'D': D, 'w': None if w is None else np.array(w, np.float64), 'role': np.asarray(role),
            'prov': np.where(prov == 'tripo', 'mirror', prov), 'mirrored': np.ones(len(F), bool), 'notes': notes}


# --------------------------------------------------------------------------------------------- partial symmetry (legs-only / arms-only, 2026-12-15)

PARTIAL_GAP_M = 0.004       # 4 mm bridge strip gap between kept and mirrored cut planes (non-degenerate manifold triangles)
PARTIAL_BAND_M = 0.045      # 45 mm smoothstep contour transition band into the mirrored region
ARM_CUT_OUTBOARD_M = 0.015  # 15 mm outboard of the shoulder pivot (arm.l / arm.r) = clean upper-arm loop


def _ordered_chains(F, mask_v):
    """Extract ordered boundary vertex chains from directed boundary edges of F whose both endpoints satisfy mask_v.
    Returns list of (chain_verts, is_closed)."""
    import numpy as np
    if not len(F):
        return []
    he = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]], axis=0)
    e_sorted = np.sort(he, axis=1)
    _, idx, cnt = np.unique(e_sorted, axis=0, return_index=True, return_counts=True)
    b_he = he[idx[cnt == 1]]
    b_he = b_he[mask_v[b_he[:, 0]] & mask_v[b_he[:, 1]]]
    if not len(b_he):
        return []
    nxt, prv = {}, {}
    for a, b in b_he:
        a, b = int(a), int(b)
        nxt.setdefault(a, []).append(b)
        prv.setdefault(b, []).append(a)
    visited, chains = set(), []
    for s in [v for v in nxt if v not in prv]:
        for nb in nxt[s]:
            if (s, nb) in visited:
                continue
            ch, cur = [s, nb], nb
            visited.add((s, nb))
            while cur in nxt:
                cand = [x for x in nxt[cur] if (cur, x) not in visited]
                if not cand:
                    break
                visited.add((cur, cand[0]))
                ch.append(cand[0])
                cur = cand[0]
            chains.append((ch, False))
    for a, b in b_he:
        a, b = int(a), int(b)
        if (a, b) in visited:
            continue
        ch, cur = [a, b], b
        visited.add((a, b))
        while cur in nxt:
            cand = [x for x in nxt[cur] if (cur, x) not in visited]
            if not cand:
                break
            nx = cand[0]
            visited.add((cur, nx))
            if nx == a:
                chains.append((ch, True))
                break
            ch.append(nx)
            cur = nx
        else:
            chains.append((ch, False))
    return chains


def _dp_bridge_open(P_a, P_b, ids_a, ids_b):
    """Minimum-edge-length triangulation bridging two parallel-oriented chains ids_a and ids_b (consistent outward winding with A)."""
    import numpy as np
    n, m = len(ids_a), len(ids_b)
    if n < 2 or m < 2:
        return []
    INF = 1e30
    dp = np.full((n, m), INF)
    par = np.zeros((n, m), np.int8)
    dp[0, 0] = 0.0
    Dab = np.linalg.norm(P_a[:, None, :] - P_b[None, :, :], axis=2)
    for i in range(n):
        for j in range(m):
            if i == 0 and j == 0:
                continue
            c1 = dp[i - 1, j] + Dab[i, j] if i > 0 else INF
            c2 = dp[i, j - 1] + Dab[i, j] if j > 0 else INF
            if c1 <= c2:
                dp[i, j], par[i, j] = c1, 1
            else:
                dp[i, j], par[i, j] = c2, 2
    tris = []
    i, j = n - 1, m - 1
    while i > 0 or j > 0:
        if par[i, j] == 1:
            a0, a1, b0 = ids_a[i - 1], ids_a[i], ids_b[j]
            if len({a0, a1, b0}) == 3:
                tris.append((a1, a0, b0))
            i -= 1
        else:
            a0, b0, b1 = ids_a[i], ids_b[j - 1], ids_b[j]
            if len({a0, b0, b1}) == 3:
                tris.append((a0, b0, b1))
            j -= 1
    return tris


def _dp_bridge_closed(P_a, P_b, ids_a, ids_b):
    import numpy as np
    k = int(np.argmin(np.linalg.norm(P_b - P_a[0], axis=1)))
    ids_b_rot = ids_b[k:] + ids_b[:k]
    P_b_rot = np.roll(P_b, -k, axis=0)
    return _dp_bridge_open(
        np.vstack([P_a, P_a[:1]]), np.vstack([P_b_rot, P_b_rot[:1]]),
        list(ids_a) + [ids_a[0]], list(ids_b_rot) + [ids_b_rot[0]],
    )


def _split_plane(V, F, D, w, signed_d):
    import numpy as np
    from outfit_mirror import split_faces
    V, D = np.array(V, np.float64), np.array(D, np.float64)
    w = None if w is None else np.array(w, np.float64)
    d = np.array(signed_d, np.float64)
    d[np.abs(d) <= PLANE_EPS_M] = 0.0
    sp = split_faces(F, d)
    if len(sp['pairs']):
        a, b, t = sp['pairs'][:, 0], sp['pairs'][:, 1], sp['t'][:, None]
        V = np.concatenate([V, V[a] + t * (V[b] - V[a])])
        D = np.concatenate([D, D[a] + t * (D[b] - D[a])])
        if w is not None:
            w = np.concatenate([w, w[a] + sp['t'] * (w[b] - w[a])])
        d = np.concatenate([d, np.zeros(len(a))])
    return V, D, w, sp['pos'][0], sp['pos'][1], sp['neg'][0], sp['neg'][1], (d == 0.0)


def _blend_and_stitch(V_keep, F_keep, role_keep, prov_keep, D_keep, w_keep, cut_keep_mask,
                      V_rep, F_rep, role_rep, prov_rep, D_rep, w_rep, cut_rep_mask,
                      dist_rep, *, band_m=PARTIAL_BAND_M, guard=True):
    """Smoothly blend V_rep's cut boundary onto V_keep's contour over band_m and stitch their matched boundary chains."""
    import numpy as np
    from scipy.spatial import cKDTree
    ch_keep = _ordered_chains(F_keep, cut_keep_mask)
    ch_rep = _ordered_chains(F_rep, cut_rep_mask)
    V_rep, D_rep = V_rep.copy(), D_rep.copy()
    w_rep = None if w_rep is None else w_rep.copy()

    matched, used_k = [], set()
    for cr, cl_r in ch_rep:
        c_r = V_rep[cr].mean(0)
        best = None
        for ki, (ck, cl_k) in enumerate(ch_keep):
            if ki in used_k or cl_k != cl_r:
                continue
            dist = float(np.linalg.norm(V_keep[ck].mean(0) - c_r))
            if best is None or dist < best[0]:
                best = (dist, ki)
        if best is not None and best[0] < 0.25:
            used_k.add(best[1])
            matched.append((ch_keep[best[1]], (cr, cl_r)))

    rep_b_verts, rep_b_dv, rep_b_dd, rep_b_dw = [], [], [], []
    for (ck, cl_k), (cr, cl_r) in matched:
        segs = list(zip(ck, ck[1:] + ([ck[0]] if cl_k else [])))
        for vr in reversed(cr):
            p = V_rep[vr]
            best_d2, best_q, best_dq, best_wq = 1e30, p, D_rep[vr], (0.0 if w_rep is None else w_rep[vr])
            for u, v in segs:
                a, b = V_keep[u], V_keep[v]
                ab = b - a
                l2 = float(np.dot(ab, ab))
                t = float(np.clip(np.dot(p - a, ab) / l2, 0.0, 1.0)) if l2 > 1e-16 else 0.0
                q = a + t * ab
                d2 = float(np.dot(p - q, p - q))
                if d2 < best_d2:
                    best_d2, best_q = d2, q
                    best_dq = D_keep[u] + t * (D_keep[v] - D_keep[u])
                    if w_keep is not None and w_rep is not None:
                        best_wq = w_keep[u] + t * (w_keep[v] - w_keep[u])
            rep_b_verts.append(vr)
            rep_b_dv.append(best_q - p)
            rep_b_dd.append(best_dq - D_rep[vr])
            if w_rep is not None:
                rep_b_dw.append(best_wq - w_rep[vr])

    if rep_b_verts:
        bv = np.asarray(rep_b_verts, np.int64)
        bdv, bdd = np.asarray(rep_b_dv, np.float64), np.asarray(rep_b_dd, np.float64)
        bdw = np.asarray(rep_b_dw, np.float64) if w_rep is not None else None
        tree_b = cKDTree(V_rep[bv])
        s = np.maximum(dist_rep, 0.0)
        in_band = s < band_m
        if in_band.any():
            idx_band = np.flatnonzero(in_band)
            k_nn = min(4, len(bv))
            dists, idxs = tree_b.query(V_rep[idx_band], k=k_nn)
            if k_nn == 1:
                dists, idxs = dists[:, None], idxs[:, None]
            wts = 1.0 / np.maximum(dists, 1e-5)
            wts /= wts.sum(1, keepdims=True)
            u = np.clip(1.0 - s[idx_band] / band_m, 0.0, 1.0)
            alpha = u * u * (3.0 - 2.0 * u)
            # Keep the gap along the cut normal by blending only the lateral/tangential offset on the boundary?
            # Actually best_q lies at s=0 and p lies at s=gap, so scaling by 0.9*alpha preserves a clean bridge width while smoothing the contour.
            V_rep[idx_band] += (0.85 * alpha)[:, None] * np.einsum('nk,nkd->nd', wts, bdv[idxs])
            D_rep[idx_band] += alpha[:, None] * np.einsum('nk,nkd->nd', wts, bdd[idxs])
            if w_rep is not None and bdw is not None:
                w_rep[idx_band] = np.clip(w_rep[idx_band] + alpha * np.einsum('nk,nk->n', wts, bdw[idxs]), 0.0, 1.0)

    nK = len(V_keep)
    V_all = np.concatenate([V_keep, V_rep])
    D_all = np.concatenate([D_keep, D_rep])
    w_all = None if (w_keep is None or w_rep is None) else np.concatenate([w_keep, w_rep])
    F_rep_off = F_rep + nK

    edge_face = {}
    for fi, tri in enumerate(F_keep):
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            edge_face[(int(a), int(b))] = fi
    bridge_F, bridge_role, bridge_prov = [], [], []
    for (ck, cl_k), (cr, cl_r) in matched:
        cr_rev = [v + nK for v in reversed(cr)]
        if cl_k:
            tris = _dp_bridge_closed(V_all[ck], V_all[cr_rev], ck, cr_rev)
        else:
            if np.linalg.norm(V_all[ck[0]] - V_all[cr_rev[0]]) > np.linalg.norm(V_all[ck[0]] - V_all[cr_rev[-1]]):
                cr_rev = list(reversed(cr_rev))
            tris = _dp_bridge_open(V_all[ck], V_all[cr_rev], ck, cr_rev)
        default_fi = edge_face.get((ck[0], ck[1]), 0)
        for t in tris:
            fi = edge_face.get((t[1], t[0]), default_fi)
            bridge_F.append(t)
            bridge_role.append(role_keep[fi])
            bridge_prov.append('mirror')

    F_all = np.concatenate([F_keep, F_rep_off] + ([np.asarray(bridge_F, np.int64)] if bridge_F else []))
    role_all = np.concatenate([role_keep, role_rep] + ([np.asarray(bridge_role, role_keep.dtype)] if bridge_role else []))
    prov_all = np.concatenate([prov_keep, prov_rep] + ([np.asarray(bridge_prov, prov_keep.dtype)] if bridge_prov else []))
    key = np.round(V_all * 20000).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    F_w = inv[F_all]
    nondeg = (F_w[:, 0] != F_w[:, 1]) & (F_w[:, 1] != F_w[:, 2]) & (F_w[:, 2] != F_w[:, 0])
    F_w, role_w, prov_w = F_w[nondeg], role_all[nondeg], prov_all[nondeg]
    used, Fc = np.unique(F_w, return_inverse=True)
    V_out, D_out, F_out = V_all[first[used]], D_all[first[used]], Fc.reshape(-1, 3)
    w_out = None if w_all is None else w_all[first[used]]
    oe, nm = edge_counts(F_out)
    notes = {'chains_keep': len(ch_keep), 'chains_rep': len(ch_rep), 'chains_matched': len(matched),
             'bridge_faces': len(bridge_F), 'faces_out': int(len(F_out)), 'open_edges': oe, 'nonmanifold_edges': nm}
    return {'V': V_out, 'F': F_out, 'D': D_out, 'w': w_out, 'role': role_w, 'prov': prov_w, 'notes': notes}


def mirror_legs_layer(V, F, role, prov, D, w=None, *, side, x0, left_sign, snap_m, z_cut, game_V=None, guard=True):
    """Mirror ONLY the lower body (below z = z_cut, the hip joint) across x = x0, keeping the upper body (torso, sash, arms) untouched."""
    import numpy as np
    V, D = np.array(V, np.float64), np.array(D, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    role, prov = np.asarray(role), np.asarray(prov)
    w = None if w is None else np.array(w, np.float64)
    oe_in, nm_in = edge_counts(F)
    Vs, Ds, ws, F_up, p_up, F_lo, p_lo, on_z = _split_plane(V, F, D, w, V[:, 2] - z_cut)
    if not len(F_lo) or not len(F_up):
        return {'V': V, 'F': F, 'D': D, 'w': w, 'role': role, 'prov': prov,
                'notes': {'legs': side, 'z_cut': round(float(z_cut), 4), 'noop': True, 'open_edges': oe_in, 'nonmanifold_edges': nm_in}}
    mlo = mirror_layer(Vs, F_lo, role[p_lo], prov[p_lo], Ds, ws, side=side, x0=x0, left_sign=left_sign, snap_m=snap_m, game_V=game_V, guard=guard)
    V_l2, D_l2, w_l2, _, _, F_lo2, p_lo2, on_z2 = _split_plane(mlo['V'], mlo['F'], mlo['D'], mlo['w'], mlo['V'][:, 2] - (z_cut - PARTIAL_GAP_M))
    if not len(F_lo2):
        return {'V': V, 'F': F, 'D': D, 'w': w, 'role': role, 'prov': prov,
                'notes': {'legs': side, 'z_cut': round(float(z_cut), 4), 'noop': True, 'open_edges': oe_in, 'nonmanifold_edges': nm_in}}
    out = _blend_and_stitch(Vs, F_up, role[p_up], prov[p_up], Ds, ws, on_z,
                            V_l2, F_lo2, mlo['role'][p_lo2], mlo['prov'][p_lo2], D_l2, w_l2, on_z2,
                            dist_rep=(z_cut - PARTIAL_GAP_M) - V_l2[:, 2], guard=guard)
    out['notes'].update({'legs': side, 'z_cut': round(float(z_cut), 4), 'open_edges_in': oe_in, 'nonmanifold_edges_in': nm_in})
    return out


def mirror_arms_layer(V, F, role, prov, D, w=None, *, side, x0, left_sign, x_cut, z_min, game_V=None, guard=True):
    """Mirror ONLY the arms (beyond |x - x0| = x_cut above z_min) from `side` onto the opposite arm, keeping the torso and legs untouched."""
    import numpy as np
    V, D = np.array(V, np.float64), np.array(D, np.float64)
    F = np.asarray(F, np.int64).reshape(-1, 3)
    role, prov = np.asarray(role), np.asarray(prov)
    w = None if w is None else np.array(w, np.float64)
    oe_in, nm_in = edge_counts(F)
    keep_sign = float(left_sign) if side == 'left' else -float(left_sign)
    rep_sign = -keep_sign
    d_rep = np.where(V[:, 2] >= z_min, rep_sign * (V[:, 0] - x0) - x_cut, -1.0)
    d_keep = np.where(V[:, 2] >= z_min, keep_sign * (V[:, 0] - x0) - (x_cut + PARTIAL_GAP_M), -1.0)
    Vk, Dk, wk, F_removed, _, F_keep, p_keep, on_rep = _split_plane(V, F, D, w, d_rep)
    Va, Da, wa, F_arm, p_arm, _, _, _ = _split_plane(V, F, D, w, d_keep)
    if not len(F_arm) or not len(F_removed) or not len(F_keep):
        return {'V': V, 'F': F, 'D': D, 'w': w, 'role': role, 'prov': prov,
                'notes': {'arms': side, 'x_cut': round(float(x_cut), 4), 'noop': True, 'open_edges': oe_in, 'nonmanifold_edges': nm_in}}
    r_arm = reflect_layer(Va, F_arm, role[p_arm], prov[p_arm], Da, wa, x0=x0, game_V=game_V)
    on_arm_cut = np.abs(rep_sign * (r_arm['V'][:, 0] - x0) - (x_cut + PARTIAL_GAP_M)) < 1e-4
    out = _blend_and_stitch(Vk, F_keep, role[p_keep], prov[p_keep], Dk, wk, on_rep,
                            r_arm['V'], r_arm['F'], r_arm['role'], r_arm['prov'], r_arm['D'], r_arm['w'], on_arm_cut,
                            dist_rep=rep_sign * (r_arm['V'][:, 0] - x0) - (x_cut + PARTIAL_GAP_M), guard=guard)
    out['notes'].update({'arms': side, 'x_cut': round(float(x_cut), 4), 'z_min': round(float(z_min), 4), 'open_edges_in': oe_in, 'nonmanifold_edges_in': nm_in})
    return out


# --------------------------------------------------------------------------------------------------------------------------- the build

def _fail(error, **extra):
    return {'status': 'failed', 'error': str(error)} | extra


def _other(slot):
    return slot[:-1] + ('l' if slot.endswith('r') else 'r')


def _copy_slot(src_dir, dst_dir, slot):
    for rel in (f'{slot}.glb', f'{slot}.json', f'scenes/{slot}__a0.npz', f'scenes/{slot}__a100.npz'):
        if (src_dir / rel).is_file():
            (dst_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_dir / rel, dst_dir / rel)


def mirror_build(layers_root, lod, side=None, snap=SNAP_DEFAULT, source_variant=None, out_root=None, force=False, gpu=False, *, legs=None, arms=None):
    """Make (or find) the mirror build of the published source build `current_<lod>[__<source_variant>].json` of `layers_root` (module doc).
    `side` may also be a choice dict `{side?, legs?, arms?, snap}`. `out_root` (default `layers_root`): where the mirror build and its pointer
    are published (a scratch folder for checks). `force`: build even when a current one is published (a fresh '-r<n>' id). `gpu`: the measuring
    steps (inside curve, back faces) on the GPU path of body_fit, as the app's layer builds run (the results are the same). Returns
    {'status': 'ok' | 'current' | 'failed', 'build_id', 'pointer', 'seconds', 'notes' / 'error', ...}; never raises for a bad input or a failed build."""
    t0 = time.monotonic()
    try:
        choice = normalise(side, snap if not isinstance(side, dict) else None, legs=legs, arms=arms)
        if not choice:
            return _fail('a mirror side (or legs / arms) is required')
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import build
        layers_root = Path(layers_root).resolve()
        out_root = Path(out_root).resolve() if out_root else layers_root
        stag = build.variant_tag(lod, source_variant)
        src = build._read_json(layers_root / build.pointer_name(stag))
        problem = source_problem(src)
        if problem:
            return _fail(problem)
        if src.get('lod') != lod or (src.get('arm_align') or None) != (source_variant or None):
            return _fail(f"the source pointer is a build of lod {src.get('lod')!r} / variant {src.get('arm_align')!r}")
        src_dir = layers_root / src['build_id']
        bad = build.validate_build(src_dir, expect_id=src['build_id'])
        if bad or build._read_json(src_dir / 'build.json') != src:
            return _fail('the source build is not a valid publication: ' + '; '.join(bad[:3] or ['its pointer differs from build.json']))
        fp = fingerprint(src, choice)
        mtag = tag(lod, choice, source_variant)
        base_id = f'{mtag}-{fp[:12]}'
        ptr_path = out_root / build.pointer_name(mtag)
        expect = {'kind': 'outfit', 'race': src['race'], 'module': src['module'], 'lod': lod}

        def published():
            rec = build._read_json(ptr_path)
            if isinstance(rec, dict) and rec.get('fingerprint') == fp and isinstance(rec.get('build_id'), str) and \
                    build.BUILD_ID_RE.fullmatch(rec['build_id']) and build._read_json(out_root / rec['build_id'] / 'build.json') == rec and \
                    not build.validate_build(out_root / rec['build_id'], fp=fp, expect_id=rec['build_id'], expect=expect):
                return rec
            return None
        out_root.mkdir(parents=True, exist_ok=True)
        if not force:
            with build._publish_lock(out_root):
                rec = published()
            if rec:
                return {'status': 'current', 'build_id': rec['build_id'], 'pointer': str(ptr_path), 'seconds': round(time.monotonic() - t0, 2)}
        attempt = out_root / f'.attempt-{mtag}-{fp[:12]}-{os.getpid()}'
        if attempt.exists():
            shutil.rmtree(attempt, ignore_errors=True)
        attempt.mkdir(parents=True)
    except (OSError, ValueError, TimeoutError) as error:
        return _fail(f'{type(error).__name__}: {error}')
    try:
        build._gpu_configure(gpu)
        build._reset_caches(src['race'])
        res = _make(build, src, src_dir, attempt, choice)
        seconds = round(time.monotonic() - t0, 2)
        with build._publish_lock(out_root):
            build._clean_abandoned(out_root, keep=attempt)
            now = build._read_json(layers_root / build.pointer_name(stag))
            if now != src:
                raise RuntimeError('the source build changed while mirroring (retry)')
            if not force:
                rec = published()
                if rec:
                    shutil.rmtree(attempt, ignore_errors=True)
                    return {'status': 'current', 'build_id': rec['build_id'], 'pointer': str(ptr_path), 'seconds': seconds}
            build_id = build._free_id(out_root, base_id)
            record = _record(build, src, res, build_id, fp, choice, stag, seconds, attempt, gpu)
            build._write_json_atomic(attempt / 'build.json', record)
            bad = build.validate_build(attempt, fp=fp, expect_id=build_id, expect=expect, name=build_id)
            if bad:
                raise RuntimeError('build check failed: ' + '; '.join(bad))
            build._rename_dir(attempt, out_root / build_id)
            build._write_json_atomic(ptr_path, record)
        return {'status': 'ok', 'build_id': build_id, 'pointer': str(ptr_path), 'seconds': seconds, 'notes': record['metrics']['layer_mirror']}
    except (KeyboardInterrupt, SystemExit):
        shutil.rmtree(attempt, ignore_errors=True)
        raise
    except BaseException as error:  # noqa: BLE001
        shutil.rmtree(attempt, ignore_errors=True)
        return _fail(f'{type(error).__name__}: {error}', traceback=''.join(traceback.format_exception(type(error), error, error.__traceback__)),
                     seconds=round(time.monotonic() - t0, 2))


def _rig_cuts(race, x0, game_V):
    """(z_hip, x_arm_cut) from the race's cached rig for legs-only and arms-only symmetry."""
    tp = HERE.parent / 'tripo_pipeline'
    if str(tp) not in sys.path:
        sys.path.insert(0, str(tp))
    import align_body as ab
    import body_fit as bf
    rig = ab.Rig.from_npz(bf.BASE_CACHE / f'{race}_rig.npz')
    z_hip = float(rig.pivot[rig.names.index('thigh.l')][2])
    arm_x = float(abs(rig.pivot[rig.names.index('arm.l')][0] - x0))
    return z_hip, arm_x + ARM_CUT_OUTBOARD_M


def _make(build, src, src_dir, attempt, choice):
    """Write every slot of the mirror build into `attempt`; returns {'slots': {slot: {'faces', ...metrics}}, 'notes'}."""
    import numpy as np

    import geodiv as gd
    import layers
    side, legs_side, arms_side, race = choice.get('side'), choice.get('legs'), choice.get('arms'), src['race']
    arm_mirror_side = side or arms_side                               # which side supplies both arm ends (None for legs-only)
    kept_arm = ('l' if arm_mirror_side == 'left' else 'r') if arm_mirror_side else None
    body = layers.get_body(race, gd)
    game_V = np.asarray(getattr(body, 'orig', body).V, np.float64)   # the real game body's vertices (what the bare layers and the rings are made of)
    x0, sign = gd.fl.mirror_plane(race, body)[:2]
    height = float(game_V[:, 2].max() - game_V[:, 2].min())
    snap_m = choice['snap'] / 100. * height
    z_hip, x_arm_cut = _rig_cuts(race, x0, game_V) if (legs_side or arms_side) else (None, None)
    layers.OUT_DIR = Path(attempt)
    out = {'slots': {}, 'notes': {**({k: choice[k] for k in ('side', 'legs', 'arms') if k in choice}),
                                  'snap': choice['snap'], 'snap_mm': round(snap_m * 1000, 2), 'plane_x': float(x0),
                                  'body_height_m': round(height, 4), 'slots': {}, 'arm_ends': {}, 'copied': []}}
    have = dict(src['slots'])

    def source_json(slot):
        rec = build._read_json(src_dir / f'{slot}.json')
        return rec if isinstance(rec, dict) else {}

    def mesh_of(r):
        return gd.Mesh(r['V'], r['F'], r['role'], np.zeros(len(r['F']), np.int64), r['prov'])

    for slot in sorted(have):
        limb, _, sd = slot.rpartition('.')
        t1 = time.monotonic()
        if arm_mirror_side and slot in DROPPED:
            continue
        if slot in BODY_SLOTS:
            L = read_layer(src_dir / f'{slot}.glb')
            real = L['prov'] != 'backing'
            Dtot, w = split_weights(L['D'])
            if w is not None:
                w = fill_weights(w, L['F'][real])
            if side:
                r = mirror_layer(L['V'], L['F'][real], L['role'][real], L['prov'][real], Dtot, w, side=side, x0=x0, left_sign=sign, snap_m=snap_m,
                                 game_V=game_V)
            else:
                cur = {'V': L['V'], 'F': L['F'][real], 'role': L['role'][real], 'prov': L['prov'][real], 'D': Dtot, 'w': w}
                pnotes = {}
                if legs_side:
                    cur = mirror_legs_layer(cur['V'], cur['F'], cur['role'], cur['prov'], cur['D'], cur['w'],
                                            side=legs_side, x0=x0, left_sign=sign, snap_m=snap_m, z_cut=z_hip, game_V=game_V)
                    pnotes['legs'] = cur['notes']
                if arms_side:
                    cur = mirror_arms_layer(cur['V'], cur['F'], cur['role'], cur['prov'], cur['D'], cur['w'],
                                            side=arms_side, x0=x0, left_sign=sign, x_cut=x_arm_cut, z_min=z_hip, game_V=game_V)
                    pnotes['arms'] = cur['notes']
                oe_f, nm_f = edge_counts(cur['F'])
                cur['notes'] = pnotes | {'open_edges': oe_f, 'nonmanifold_edges': nm_f, 'faces_out': int(len(cur['F']))}
                r = cur
            lay, U1, split = mesh_of(r), r['V'] + r['D'], r['w']
            rec = source_json(slot)
            notes = dict(rec.get('notes') or {})
            notes['layer_mirror'] = r['notes']
            metrics = {'boundary_edges': r['notes']['open_edges']}
            if split is None:
                notes['inside'] = layers.inside_curve(lay, U1, body, gd)
            else:
                folds = layers.shoulder_fold_guard(lay, r['D'], split)
                r['notes']['shoulder_folds'] = {k: folds[k] for k in ('faces_turning', 'left', 'rounds')}
                notes['inside'] = layers.inside_curve(lay, U1, body, gd, weight=1 - split)
                notes['inside_shoulders'] = layers.inside_curve(lay, U1, body, gd, weight=split)
                metrics['inside_shoulders'] = notes['inside_shoulders']
            metrics['inside'] = notes['inside']
            import backfaces
            try:
                lay, U1, notes['backfaces'] = backfaces.fix_backfaces(lay, U1, body)
                if split is not None and len(split) != len(lay.V):
                    split = split[lay.vsrc]
            except Exception as error:  # noqa: BLE001  (as in the builder: the layer is published as it is, with a warning)
                notes['backfaces'] = {'error': f'{type(error).__name__}: {error}'[:300]}
                rec.setdefault('warnings', []).append(f"back faces not fixed: {notes['backfaces']['error']}")
            metrics['backfaces'] = notes['backfaces']
            rec['notes'] = notes
            rec['slot_seconds'] = round(time.monotonic() - t1, 2)
            layers.write_layer(race, slot, src.get('set'), lay, U1, rec, gd, split=split)
            r['notes']['seconds'] = rec['slot_seconds']
            out['slots'][slot] = {'faces': int(len(lay.F)), **metrics}
            out['notes']['slots'][slot] = r['notes']
        elif kept_arm and limb in ARM_ENDS and sd != kept_arm:
            source = f'{limb}.{kept_arm}'
            if source not in have:
                continue                                              # the chosen side has no such arm end: neither has its reflection
            L = read_layer(src_dir / f'{source}.glb')
            Dtot, w = split_weights(L['D'])
            if w is not None:
                w = fill_weights(w, L['F'])
            r = reflect_layer(L['V'], L['F'], L['role'], L['prov'], Dtot, w, x0=x0, game_V=game_V)
            rec = source_json(source)
            rec['notes'] = dict(rec.get('notes') or {}) | {'layer_mirror': r['notes'] | {'reflection_of': source}}
            rec['mirror_of'] = source
            rec['slot_seconds'] = round(time.monotonic() - t1, 2)
            layers.write_layer(race, slot, src.get('set'), mesh_of(r), r['V'] + r['D'], rec, gd, split=r['w'])
            out['slots'][slot] = {'faces': int(len(r['F'])), 'reflection_of': source}
            out['notes']['arm_ends'][slot] = r['notes'] | {'reflection_of': source}
        else:
            _copy_slot(src_dir, Path(attempt), slot)
            out['slots'][slot] = {'faces': have[slot]['faces'], 'copied': True}
            out['notes']['copied'].append(slot)
    if kept_arm:
        for limb in ARM_ENDS:                                         # an arm end only the chosen side has: its reflection is a new slot
            source, slot = f'{limb}.{kept_arm}', _other(f'{limb}.{kept_arm}')
            if source in have and slot not in have and slot not in out['slots']:
                L = read_layer(src_dir / f'{source}.glb')
                Dtot, w = split_weights(L['D'])
                if w is not None:
                    w = fill_weights(w, L['F'])
                r = reflect_layer(L['V'], L['F'], L['role'], L['prov'], Dtot, w, x0=x0, game_V=game_V)
                rec = source_json(source)
                rec['notes'] = dict(rec.get('notes') or {}) | {'layer_mirror': r['notes'] | {'reflection_of': source}}
                rec['mirror_of'] = source
                layers.write_layer(race, slot, src.get('set'), mesh_of(r), r['V'] + r['D'], rec, gd, split=r['w'])
                out['slots'][slot] = {'faces': int(len(r['F'])), 'reflection_of': source}
                out['notes']['arm_ends'][slot] = r['notes'] | {'reflection_of': source}
    return out


def _record(build, src, res, build_id, fp, choice, stag, seconds, folder, gpu=False):
    """The mirror build's build.json (= its pointer): the source record with the new slots, digests and metrics."""
    slots = {}
    for k in sorted(res['slots']):
        glb = Path(folder) / f'{k}.glb'
        slots[k] = {'glb': f'{build_id}/{k}.glb', 'json': f'{build_id}/{k}.json', 'faces': res['slots'][k]['faces'], 'size': glb.stat().st_size,
                    'sha256': build._sha256(glb)}
    required = list(src['required'])
    optional = sorted(k for k in slots if k not in required)
    metrics = json.loads(json.dumps(src.get('metrics') or {}))
    made = {k: v for k, v in res['slots'].items() if not v.get('copied')}
    for name in ('boundary_edges', 'inside', 'inside_shoulders', 'backfaces', 'wall_crossings_left_by_slot', 'ring_vertices_merged',
                 'ring_vertices_inserted', 'shoulders', 'skinfill'):
        table = metrics.get(name)
        if not isinstance(table, dict):
            if not any(name in v for v in made.values()):
                continue
            table = metrics[name] = {}
        for k in list(table):
            if k not in slots:
                del table[k]
        for k, v in made.items():
            src_k = v.get('reflection_of') or k
            if name in v:
                table[k] = v[name]
            elif v.get('reflection_of') and src_k in (src.get('metrics') or {}).get(name, {}):
                table[k] = json.loads(json.dumps(src['metrics'][name][src_k]))       # a reflection measures the same as its source
    metrics['mirrored_from_right'] = [k for k in metrics.get('mirrored_from_right') or [] if k in slots]
    if choice.get('side') or choice.get('arms'):
        metrics.pop('mirrored_from_left', None)
        hands = metrics.get('hands')
        if isinstance(hands, dict):
            hands.pop('mirrored', None)
            if isinstance(hands.get('pieces'), dict):
                hands['pieces'] = {k: ('built' if k in slots else 'not built (mirror in Aligned: the chosen side has none)')
                                   for k in sorted(set(hands['pieces']) | {f'{limb}.{s}' for limb in ARM_ENDS for s in 'rl'}) if k not in DROPPED}
    metrics['layer_mirror'] = res['notes'] | {'seconds': seconds}
    record = {k: v for k, v in src.items() if k not in ('slots', 'metrics', 'optional', 'required')}
    am_meta = {k: choice[k] for k in ('side', 'legs', 'arms', 'snap') if k in choice}
    am_meta.update({'source_build_id': src['build_id'], 'source_fingerprint': src['fingerprint'], 'source_tag': stag, 'source_seconds': src.get('seconds')})
    record.update({'build_id': build_id, 'fingerprint': fp, 'status': 'ok', 'time': build._now(), 'seconds': seconds, 'slots': slots,
                   'required': required, 'optional': optional, 'metrics': metrics, 'gpu': build._gpu_used(gpu), 'peak_rss_mb': build._peak_mb(),
                   'aligned_mirror': am_meta})
    return record


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='Mirror in Aligned: the fast mirror build of a published outfit build (see the module doc).')
    ap.add_argument('layers_root', help="the unit's layers folder (<module>/layers): the source pointer is read here")
    ap.add_argument('--lod', required=True)
    ap.add_argument('--side', default=None, choices=SIDES)
    ap.add_argument('--legs', default=None, choices=SIDES)
    ap.add_argument('--arms', default=None, choices=SIDES)
    ap.add_argument('--snap', type=float, default=SNAP_DEFAULT, help='centre snap, %% of the body height (0..3)')
    ap.add_argument('--source-variant', default=None, help="'hand': mirror the hand-aligned variant build (current_<lod>__hand.json)")
    ap.add_argument('--out', default=None, help='publish into this folder instead of layers_root (scratch checks)')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--gpu', action='store_true', help='measure on the GPU path of body_fit (default: the CPU)')
    try:
        a = ap.parse_args(argv)
    except SystemExit as error:
        if error.code == 0:
            raise
        print(json.dumps(_fail('argument error')), flush=True)
        return 1
    result = mirror_build(a.layers_root, a.lod, a.side, a.snap, a.source_variant or None, a.out, a.force, a.gpu, legs=a.legs, arms=a.arms)
    print(json.dumps(result, default=float), flush=True)
    return 0 if result['status'] in ('ok', 'current') else 1


if __name__ == '__main__':
    sys.exit(main())
