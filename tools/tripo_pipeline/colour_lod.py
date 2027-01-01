#!/usr/bin/env python3
"""Colour-guided LODs (`0p8c`, `0p4c`, `0p2c`, `0p1c`; user request 2026-11-29; ids and rules in lod_levels.py). Made for every new
conversion right after the reduction (user decision 2026-11-29: convert_job.colour_lod_step, on this PC or on the Colab CPU runtime that
reduced the module); the 3D tab's Colour LODs button (lane `colour_lod`) makes them for older modules and rebuilds them.

    python -X utf8 tools/tripo_pipeline/colour_lod.py <module_dir> [--levels 0p4c,0p2c,0p1c] [--force]
    python -X utf8 tools/tripo_pipeline/colour_lod.py <module_dir> --edited-wearable <shadow module dir> --lod 0p2c     (post_select.py)

The standard levels (reduce_model.py) reduce the whole high-poly mesh colour-blind and label the faces afterwards, so a thin coloured band
(yellow trim on green) comes out as a staircase or vanishes. A colour level has the SAME error as its standard level, but the geometry
follows the colour borders (segment first, simplify second, with piece = colour role):

 1. inputs: the cleaned high-poly mesh `wearcut/prep/prep.npz` (read from the offload drive when the set is completed; never moved) and its
    cleaned labels `wearcut/labels.npz` (all garment roles, same face order). A module without them (the `faces` wearable fallback) fails
    with a plain reason.
 2. light clean-up of the labels on the high-poly graph: specks absorbed (segment_first.absorb_small, default size), one-triangle teeth of
    the borders flipped (`flip_teeth`: a face with two neighbours of one other label takes it; a band two faces wide is untouched) and the
    border polylines relaxed (`smooth_label_borders`: Laplacian along the border, junctions fixed, no vertex farther than about one face
    edge). Thin bands are never absorbed and no minimum cut is run: a cut that shortens the border also removes a band narrower than
    about twice its reach, which is exactly what these levels are for.
 3. per level: every colour region (the base is one more region) is reduced on its own with segment_first.reduce_sections at the standard
    level's absolute error; the borders are simplified first as polylines and locked, so neighbouring regions share exactly the same
    border vertices. The role of a reduced face is its region; body part and label source are the majority of the high-poly faces it
    covers; the vote share is the high-poly area per role under it.
 4. the wearable is the level's garment faces (its opening is the base|garment border) with the module's pairing as the cut wearable does
    it (`wearable_from_level`): body_armor none; right_gauntlet_boot the right of the fitted mirror plane + its exact welded reflection;
    outfit right footwear per the manifest's `wearable.footwear` (component / ankle_cut / none). A pairing that fails keeps the unpaired
    wearable and records a warning.
 5. export through Blender exactly like the standard levels (colour_lod_blender.py -> wearcut_blender.export_level), winding checked with
    fix_winding on the new GLBs (and fixed there), every file written under a temporary folder and moved in together.

Outputs in `<module>/reduced/`: `lod_error_<lv>.glb`, `lod_error_<lv>_colors.npz` (the standard keys), `lod_error_<lv>__wearable.glb` and the
record `colour_lods.json`. NEVER touched: `manifest.json`, the standard level files, `wearcut/`, `segment_first/`, `fit/`. Paint edits of a
replaced level move to `reduced/label_edits/stale/`; the level's derived files in `reduced/` (`lod_error_<lv>__wearable_aligned*.glb` ...)
are removed with it (post_select.py makes them again).

The LAST stdout line is JSON: {"status": "ok", "module", "levels": {lv: {"triangles", "wearable_triangles", ...}}, "skipped": [...],
"seconds"} with exit 0, or {"status": "failed", "error": "<plain reason>"} with exit 1. Without --force a level whose inputs and parameters
are unchanged (and whose files exist) is skipped.

The interpreter may be the app server's (no scipy): the script then runs itself again with the pipeline's numpy + scipy python
(portable.venv_python_candidates).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import lod_levels  # noqa: E402
import portable  # noqa: E402

try:
    import numpy as np
    import scipy  # noqa: F401
    HAVE_NUMERIC = True
except ImportError:                                   # the app server's python: main() re-runs the script with the pipeline's
    np = None
    HAVE_NUMERIC = False

VERSION = 'colour-lod-20261206a'
RECORD_VERSION = 1
DEFAULT_LEVELS = ('0p4c', '0p2c')     # user decision 2026-12-16: compute 0.4C + 0.2C smooth+cleanup by default; other percentages requested on demand
LOCK_NAME = '.colour_lod.lock'
REEXEC_ENV = 'COLOUR_LOD_REEXEC'
SOURCES = ('texture', 'symmetry', 'prior', 'neighbours', 'off_body', 'riser', 'mirrored')       # face_labels.SOURCES

# every number that shapes a level (part of the freshness key, recorded in colour_lods.json)
PARAMS = {
    'absorb_min_share': 5e-4,        # segment_first.absorb_small default: specks under 0.05 % of the area
    'teeth_rounds': 3,               # flip_teeth passes
    'border_smooth_iterations': 8,   # smooth_label_borders: Laplacian passes along the high-poly borders
    'border_smooth_lambda': .5,
    'border_smooth_max_edges': 1.0,  # no border vertex moves farther than this x the mean high-poly edge length
    'smooth_reduced_border': True,   # segment_first.smooth_border_vertices after the reduction (0.35 x the level error)
    'weld_tol': 1e-6,
    # which colour borders the reduction keeps (user request 2026-12-01: "only for the yellow-coloured parts"; trial on
    # magic_plate_mail_19 orc_male / orc_female, experiments/colour_lod_yellow_20261201/; the user chose variant A = yellow + the base
    # edge crisp, 2026-12-01). A list of role names = only those roles keep their own region and the other garment roles are merged into
    # one region that is reduced colour-blind (a face then takes the role with the most high-poly area under it); None = every role is its
    # own region (the 2026-11-29 behaviour, `--crisp-roles all`).
    'crisp_roles': ['tertiary'],
    'crisp_base': True,              # with crisp_roles: the base (bare body) stays its own region, so the base|garment edge stays crisp
    # the high-poly labels (wearcut) force bare body in the module's bare zones (body_armor: forearm, lower leg) however clearly the
    # texture shows garment, so a sleeve flare past the elbow or a knee cop's lower rim came out red (user 2026-12-01, orc_female of
    # magic_plate_mail_19). The standard labels (face_labels) treat that prior as soft. release_prior gives such faces their texture role
    # back when the texture is clear, they connect to the garment and they lie within release_max_dist (normalised units, height 2).
    'release_prior': True,
    'release_min_share': .5,         # the face's texture vote for its garment role (0..1, of its 3 texture points)
    'release_max_dist': .24,         # 12 % of height through connected garment-coloured faces (covers knee-length shorts & tall cuffs)
    'release_allow_unseen': False,   # Phase 1 option: also release prior-forced faces adjacent to garment when neighbour crease is smooth
    # User decision 2026-12-06: smooth manifold attribute-guided QEM (no border_ridge spike, asymmetric weights scaled to err)
    # followed by Stage-2 constrained cleanup (mesh_cleanup.py) is the standard LOD method for new conversions and rebuilds.
    # Legacy 'sections' (per-region locked simplification) and 'budget_qem' remain available via CLI flags / params.
    'simplify_mode': 'attr_qem',
    'attr_weight': 0.05,
    'attr_base_mult': 1.2,           # smooth attr_qem / budget_qem: weight multiplier (x err) for base/primary/secondary
    'attr_trim_mult': 4.5,           # smooth attr_qem / budget_qem: weight multiplier (x err) for tertiary/accent (yellow/trim)
    'attr_ridge_mult': 0.0,          # 0.0 = smooth probabilities only (no tiny-triangle ridge spike)
    'budget_target': None,           # optional [lo, hi] wearable triangles for budget_qem (None = per-module default in sf.BUDGET_BANDS)
    'stage2_cleanup': True,          # Stage-2 constrained short-edge collapse + same-role quality edge flips (mesh_cleanup.py)
}
LEGACY_PARAMS = {'crisp_roles': None, 'crisp_base': True, 'release_allow_unseen': False,
                 'simplify_mode': 'sections', 'attr_weight': 0.05,
                 'attr_base_mult': 1.2, 'attr_trim_mult': 4.5, 'attr_ridge_mult': 0.0,
                 'budget_target': None, 'stage2_cleanup': False}    # left out of the freshness key at these values: older levels stay fresh


class Failed(RuntimeError):
    """A failure with a plain reason for the result line."""


def say(text):
    print(text, flush=True)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def stamp():
    return datetime.datetime.now().strftime('%Y%m%d-%H%M%S')


def rel(path):
    try:
        return str(Path(path).resolve().relative_to(ROOT)).replace('\\', '/')
    except ValueError:
        return str(path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as s:
        for chunk in iter(lambda: s.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json_atomic(path, data):
    path = Path(path)
    tmp = path.with_name(f'{path.name}.tmp-{os.getpid()}')
    tmp.write_text(json.dumps(jsonable(data), indent=1) + '\n', encoding='utf-8')
    replace(tmp, path)


def replace(src, dst):
    """os.replace with a few retries (Windows: a reader may hold the target for a moment)."""
    for attempt in range(20):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.25)


def jsonable(x):
    import math
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [jsonable(v) for v in x]
    if np is not None:
        if isinstance(x, np.ndarray):
            return jsonable(x.tolist())
        if isinstance(x, np.bool_):
            return bool(x)
        if isinstance(x, np.integer):
            return int(x)
        if isinstance(x, np.floating):
            x = float(x)
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, Path):
        return str(x)
    return x


# ----------------------------------------------------------------------------------------------- interpreter

def numeric_python():
    """An interpreter with numpy + scipy other than this one ($SEGMENT_FIRST_PYTHON, config.json segment_first.venv_python, the
    characters/.venv, the Windows Python 3.10 install, python on PATH), or None."""
    try:
        cfg = (json.loads((HERE / 'config.json').read_text(encoding='utf-8-sig')).get('segment_first') or {}).get('venv_python')
    except (OSError, ValueError):
        cfg = None
    here = os.path.normcase(os.path.realpath(sys.executable))
    for cand in portable.venv_python_candidates(ROOT, cfg):
        if not cand or not Path(cand).is_file() or os.path.normcase(os.path.realpath(cand)) == here:
            continue
        try:
            ok = subprocess.run([cand, '-c', 'import numpy, scipy'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=120).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if ok:
            return cand
    return None


def reexec(argv):
    """Run this script again with the pipeline's python; its stdout (progress and the result line) passes through."""
    if os.environ.get(REEXEC_ENV):
        print(json.dumps({'status': 'failed', 'error': 'numpy / scipy are not importable in the pipeline python either'}), flush=True)
        return 1
    python = numeric_python()
    if python is None:
        print(json.dumps({'status': 'failed', 'error': 'no python with numpy + scipy found for the colour LOD step '
                                                       '(set SEGMENT_FIRST_PYTHON or config.json segment_first.venv_python)'}), flush=True)
        return 1
    env = dict(os.environ, **{REEXEC_ENV: '1', 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})
    return subprocess.run([python, '-X', 'utf8', str(Path(__file__).resolve())] + list(argv), stdin=subprocess.DEVNULL, env=env).returncode


def heavy():
    """The numpy + scipy modules of the pipeline, imported on first use: (segment_first, wearcut, wearcut_rules, symmetry)."""
    import segment_first as sf
    import wearcut as wc
    import wearcut_rules as R
    import symmetry as sym
    return sf, wc, R, sym


# ----------------------------------------------------------------------------------------------- lock

class ModuleLock:
    """`<module>/reduced/.colour_lod.lock` with our pid (exclusive create); a lock whose pid is gone is taken over."""

    def __init__(self, module_dir):
        self.path = Path(module_dir) / 'reduced' / LOCK_NAME

    def __enter__(self):
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding='utf-8').strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if pid and pid != os.getpid() and portable.pid_alive(pid):
                    raise Failed(f'another colour LOD run (pid {pid}) is busy with this module') from None
                self.path.unlink(missing_ok=True)
        raise Failed('could not take the colour LOD lock (busy)')

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def conversion_busy(module_dir):
    """A conversion worker holds the module (rewear.module_busy: models/<set>/<job>/.module_locks/<race>__<module>.lock with a live pid)."""
    try:
        import rewear
        return bool(rewear.module_busy(Path(module_dir).resolve()))
    except Exception:  # noqa: BLE001 - no lock information: not busy
        return False


# ----------------------------------------------------------------------------------------------- inputs

def offload_root():
    try:
        cfg = json.loads((HERE / 'config.json').read_text(encoding='utf-8-sig')).get('offload') or {}
    except (OSError, ValueError):
        return None
    dest = cfg.get('dest')
    return Path(portable.local_path(dest)) if dest else None


def find_input(module_dir, name):
    """(path or None, where): a working file of the module in its folder, else its copy on the offload drive (read there, never moved)."""
    here = Path(module_dir) / name
    if here.is_file():
        return here, 'module'
    dest = offload_root()
    if dest is None:
        return None, 'no offload destination configured'
    try:
        tail = Path(module_dir).resolve().relative_to((ROOT / 'models').resolve())
    except ValueError:
        return None, 'not under models/'
    if not dest.is_dir():
        return None, f'the offload drive ({dest}) is not available'
    there = dest / tail / name
    return (there, 'offload') if there.is_file() else (None, f'not on the offload drive either ({there})')


def load_inputs(module_dir):
    """Everything a run reads, or Failed with a plain reason. Returns a dict (mesh arrays, labels, palette, plane, hashes)."""
    sf, wc, R, sym = heavy()
    module_dir = Path(module_dir).resolve()
    red = module_dir / 'reduced'
    manifest_path = red / 'manifest.json'
    manifest = read_json(manifest_path)
    if manifest is None:
        raise Failed(f'{rel(manifest_path)} is missing or unreadable (the module is not reduced)')
    labels_path = module_dir / 'wearcut' / 'labels.npz'
    if not labels_path.is_file():
        raise Failed('this module has no wearcut/labels.npz (its wearable is the faces fallback, not cut from the high-poly mesh): '
                     'colour LODs need the cleaned high-poly labels')
    prep_path, where = find_input(module_dir, 'wearcut/prep/prep.npz')
    if prep_path is None:
        raise Failed(f'the high-poly mesh wearcut/prep/prep.npz is not in the module folder and {where}')
    with np.load(prep_path, allow_pickle=False) as z:
        prep = {k: z[k] for k in ('v', 'f', 'colors', 'part', 'part_names')}
        for k in ('off_dist', 'off_thr', 'cos'):
            prep[k] = z[k] if k in z.files else None
    with np.load(labels_path, allow_pickle=False) as z:
        lab = z['label'].astype(np.int64)
        src = z['source'].astype(np.int64) if 'source' in z.files else np.zeros(len(lab), np.int64)
        source_names = [str(s) for s in z['source_names']] if 'source_names' in z.files else list(SOURCES)
    if len(lab) != len(prep['f']):
        raise Failed(f'wearcut/labels.npz has {len(lab)} faces but the high-poly mesh has {len(prep["f"])} (they are not the same run)')
    palette_dict = R.palette_dict(manifest)
    pal = wc.palette_from_dict(palette_dict)
    if int(lab.max()) > len(pal.roles):
        raise Failed(f'the high-poly labels use class {int(lab.max())} but the palette has {len(pal.roles)} garment roles')
    plane = None
    plane_dict = read_json(module_dir / 'wearcut' / 'plane.json')
    if plane_dict and 'normal' in plane_dict:
        plane = sym.Plane(plane_dict['normal'], plane_dict['offset'])
    module = manifest.get('module') or module_dir.name
    return {'module_dir': module_dir, 'module': module, 'manifest': manifest, 'manifest_path': manifest_path, 'palette_dict': palette_dict, 'pal': pal,
            'plane': plane, 'v': prep['v'].astype(np.float64), 'f': prep['f'].astype(np.int64), 'colors': prep['colors'],
            'part': prep['part'].astype(np.int64), 'part_names': [str(x) for x in prep['part_names']], 'off_dist': prep['off_dist'],
            'off_thr': prep['off_thr'], 'cos': prep['cos'], 'lab': lab, 'src': src, 'source_names': source_names,
            'footwear': (manifest.get('wearable') or {}).get('footwear'),
            'inputs': {'prep_sha256': sha256(prep_path), 'labels_sha256': sha256(labels_path), 'manifest_sha256': sha256(manifest_path),
                       'prep': rel(prep_path) if where == 'module' else str(prep_path), 'prep_from': where, 'labels': rel(labels_path),
                       'source': manifest.get('source')}}


def inputs_key(inputs, params):
    """The freshness key of a level: version + input hashes + parameters."""
    params = {k: v for k, v in params.items() if not (k in LEGACY_PARAMS and v == LEGACY_PARAMS[k])}
    blob = json.dumps({'version': VERSION, 'prep': inputs['prep_sha256'], 'labels': inputs['labels_sha256'], 'manifest': inputs['manifest_sha256'],
                       'params': params}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


# ----------------------------------------------------------------------------------------------- label clean-up on the high-poly mesh

def flip_teeth(lab, pairs, rounds=3):
    """One-triangle teeth of the label borders: a face with at least two neighbours that share ONE other label takes that label (a
    triangle of a strip two or more faces wide keeps two neighbours of its own label, so thin bands stay). Returns (labels, info)."""
    from scipy import sparse
    sf = heavy()[0]
    n = len(lab)
    adj = sf.csr_adjacency(pairs, n)
    out = lab.copy()
    K = int(out.max()) + 1
    flipped = []
    for _ in range(rounds):
        onehot = sparse.csr_matrix((np.ones(n, np.float32), (np.arange(n), out)), shape=(n, K))
        nb = (adj @ onehot).toarray()
        own = nb[np.arange(n), out]
        nb[np.arange(n), out] = 0
        best = nb.argmax(1)
        move = (nb.max(1) >= 2) & (own <= 1)
        flipped.append(int(move.sum()))
        if not move.any():
            break
        out = np.where(move, best, out)
    return out, {'rounds': rounds, 'faces_flipped_per_round': flipped}


def smooth_label_borders(v, f, lab, iterations=8, lam=.5, max_edges=1.0):
    """Relax the polylines between two labels on the high-poly mesh (positions only: the staircase of triangle edges becomes a
    smooth line; nothing is relabelled, so no band can vanish). A border vertex with exactly two border edges moves toward the
    midpoint of its two border neighbours; junctions (three labels meet, border ends) stay; no vertex moves farther than `max_edges`
    x the mean edge length; a move that flips or collapses a triangle is undone. Returns (new positions, info)."""
    sf = heavy()[0]
    edges, kind = sf.border_edges(f, lab)
    e = edges[kind == 1]
    if not len(e):
        return v, {'border_edges': 0, 'moved_vertices': 0}
    deg = np.bincount(e.ravel(), minlength=len(v))
    free = deg == 2
    ids = np.flatnonzero(deg > 0)
    loc = np.full(len(v), -1, np.int64)
    loc[ids] = np.arange(len(ids))
    a, b = loc[e[:, 0]], loc[e[:, 1]]
    P0 = v[ids]
    P = P0.copy()
    fr = free[ids]
    mean_edge = float(np.linalg.norm(v[f[:, 0]] - v[f[:, 1]], axis=1).mean())
    cap = max_edges * mean_edge
    for _ in range(iterations):
        s = np.zeros_like(P)
        np.add.at(s, a, P[b])
        np.add.at(s, b, P[a])
        Q = P + lam * (s / 2 - P)
        d = Q - P0
        L = np.linalg.norm(d, axis=1)
        Q = np.where((L > cap)[:, None], P0 + d * (cap / np.maximum(L, 1e-20))[:, None], Q)
        P = np.where(fr[:, None], Q, P)
    out = v.copy()
    out[ids] = P
    moved = np.zeros(len(v), bool)
    moved[ids[fr]] = True
    touched = np.flatnonzero(moved[f].any(1))
    ft = f[touched]
    n0 = np.cross(v[ft[:, 1]] - v[ft[:, 0]], v[ft[:, 2]] - v[ft[:, 0]])
    reverted = 0
    for _ in range(8):
        n1 = np.cross(out[ft[:, 1]] - out[ft[:, 0]], out[ft[:, 2]] - out[ft[:, 0]])
        bad = (n0 * n1).sum(1) <= .1 * (n0 * n0).sum(1)
        if not bad.any():
            break
        bv = np.unique(ft[bad])
        bv = bv[moved[bv] & (np.abs(out[bv] - v[bv]).max(1) > 0)]
        if not len(bv):
            break
        out[bv] = v[bv]
        reverted += len(bv)
    disp = np.linalg.norm(out[ids] - P0, axis=1)
    return out, {'border_edges': int(len(e)), 'border_vertices': int(len(ids)), 'junction_vertices': int((~fr).sum()),
                 'moved_vertices': int((disp > 0).sum()), 'reverted_vertices': int(reverted), 'mean_edge_pct_height': 100 * mean_edge / 2,
                 'max_move_pct_height': float(100 * disp.max() / 2), 'mean_move_pct_height': float(100 * disp[disp > 0].mean() / 2) if (disp > 0).any() else 0.}


def border_length(v, f, lab):
    sf = heavy()[0]
    edges, kind = sf.border_edges(f, lab)
    e = edges[kind == 1]
    return float(np.linalg.norm(v[e[:, 0]] - v[e[:, 1]], axis=1).sum()) if len(e) else 0.


def clean_highpoly(v, f, lab, params=None):
    """Step 2 of the module doc. Returns (positions, labels, info)."""
    sf = heavy()[0]
    p = dict(PARAMS, **(params or {}))
    area = np.linalg.norm(np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]]), axis=1) / 2
    pairs = sf.edge_pairs(f)
    info = {'border_length_pct_height': {'labels': 100 * border_length(v, f, lab) / 2}}
    out = lab
    if p['absorb_min_share'] > 0:
        out, info['absorb_small'] = sf.absorb_small(out, area, pairs, min_share=p['absorb_min_share'])
    if p['teeth_rounds'] > 0:
        out, info['flip_teeth'] = flip_teeth(out, pairs, p['teeth_rounds'])
        if p['absorb_min_share'] > 0:                               # a flipped tooth can leave a speck behind
            out, again = sf.absorb_small(out, area, pairs, min_share=p['absorb_min_share'])
            info['absorb_small']['faces_relabelled_after_teeth'] = again['faces_relabelled']
    info['faces_relabelled'] = int((out != lab).sum())
    info['area_share_relabelled'] = float(area[out != lab].sum() / max(area.sum(), 1e-20))
    info['area_share_by_label'] = {'before': (np.bincount(lab, weights=area) / area.sum()).tolist(),
                                   'after': (np.bincount(out, weights=area, minlength=int(lab.max()) + 1) / area.sum()).tolist()}
    info['border_length_pct_height']['cleaned'] = 100 * border_length(v, f, out) / 2
    v2 = v
    if p['border_smooth_iterations'] > 0:
        v2, info['smooth_borders'] = smooth_label_borders(v, f, out, p['border_smooth_iterations'], p['border_smooth_lambda'], p['border_smooth_max_edges'])
        info['border_length_pct_height']['smoothed'] = 100 * border_length(v2, f, out) / 2
    return v2, out, info


def release_prior(v, f, lab, src, source_names, colors, cos, pal, params=None):
    """Faces the module prior forced to base (label source `prior`) whose own texture clearly shows a garment role take that role, grown
    ring by ring from the garment (only through such faces) up to release_max_dist from the garment as it was. Returns (labels, info)."""
    p = dict(PARAMS, **(params or {}))
    if not p['release_prior'] or 'prior' not in source_names or cos is None:
        return lab, {'enabled': bool(p['release_prior']), 'faces': 0}
    sf = heavy()[0]
    from scipy.spatial import cKDTree
    forced = (lab == 0) & (src == source_names.index('prior'))
    if not forced.any() or not (lab > 0).any():
        return lab, {'enabled': True, 'faces': 0}
    tex, ev, _, _, _ = sf.classify_faces(pal, colors, cos, hue_fit=False)
    share = ev[np.arange(len(tex)), tex]
    cand = forced & (tex > 0) & (share >= p['release_min_share']) & (np.asarray(cos) > 0)
    cent = v[f].mean(1)
    dist = np.full(len(f), np.inf)
    if cand.any():
        dist[cand] = cKDTree(cent[lab > 0]).query(cent[cand])[0]
    cand &= dist <= p['release_max_dist']
    adj = sf.csr_adjacency(sf.edge_pairs(f), len(f))
    out = lab.copy()
    taken = np.zeros(len(f), bool)
    rings = 0
    while True:
        reach = np.asarray(adj @ (out > 0).astype(np.float32)).ravel() > 0
        new = cand & ~taken & reach
        if not new.any():
            break
        out[new] = tex[new]
        taken |= new
        rings += 1
    area = tri_area(v, f)
    return out, {'enabled': True, 'faces': int(taken.sum()), 'area_share': float(area[taken].sum() / area.sum()), 'rings': rings,
                 'forced_area_share': float(area[forced].sum() / area.sum()),
                 'candidates_beyond_max_dist': int((forced & (tex > 0) & (share >= p['release_min_share']) & (dist > p['release_max_dist'])).sum())}


def region_labels(lab, names, params=None):
    """The section id of every high-poly face for the reduction (PARAMS crisp_roles / crisp_base). lab: cleaned roles (0 = base);
    names: {id: role name}. Returns (region ids, info or None when every role is its own region)."""
    p = dict(PARAMS, **(params or {}))
    crisp = p.get('crisp_roles')
    if crisp is None:
        return lab, None
    keep = {i for i, n in names.items() if i > 0 and n in set(crisp)}
    if p.get('crisp_base', True):
        keep.add(0)
    merged = sorted(i for i in names if i not in keep)
    reg = lab.copy()
    if len(merged) > 1:
        reg[np.isin(lab, merged)] = merged[0]
    return reg, {'crisp': [names[i] for i in sorted(keep)], 'merged': [names[i] for i in merged],
                 'unknown_crisp_roles': sorted(set(crisp) - set(names.values()))}


# ----------------------------------------------------------------------------------------------- one level

def tri_area(v, f):
    return np.linalg.norm(np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]]), axis=1) / 2


def mesh_checks(V, F):
    """Cheap topology numbers of a welded mesh."""
    lo, hi = np.minimum(F, np.roll(F, -1, 1)).ravel(), np.maximum(F, np.roll(F, -1, 1)).ravel()
    key = lo.astype(np.int64) * (int(F.max()) + 1) + hi
    _, counts = np.unique(key, return_counts=True)
    a = tri_area(V, F)
    dup = len(F) - len(np.unique(np.sort(F, axis=1), axis=0))
    return {'faces': int(len(F)), 'vertices': int(len(V)), 'open_edges': int((counts == 1).sum()), 'non_manifold_edges': int((counts > 2).sum()),
            'degenerate_faces': int((a <= 1e-14).sum()), 'duplicate_faces': int(dup)}


def reduce_level(v, f, lab, fraction, hp, n_roles, params=None, reg=None, role_names=None, module=None):
    """One colour level from the cleaned high-poly mesh. v: (smoothed) positions, f, lab: faces and their role (0 = base); hp: dict of the
    per-high-poly-face arrays (cent, area, part, src, rgb, off_dist, off_thr; positions of the ORIGINAL mesh); n_roles = garment roles K;
    reg: the section id per high-poly face (region_labels; default = the role, every colour border kept). A face of a region that holds
    several roles takes the role with the most high-poly area under it inside its region.
    Returns a dict: V, F (welded, faces sorted by role), role, part, src, rgb, share (n, K + 1), confidence, counts, off_dist, off_thr, info."""
    sf, wc, _, _ = heavy()
    from scipy.spatial import cKDTree
    p = dict(PARAMS, **(params or {}))
    if reg is None:
        reg = lab
    if role_names is None:
        role_names = ['base', 'primary', 'secondary', 'tertiary', 'accent'][:n_roles + 1]
        while len(role_names) < n_roles + 1:
            role_names.append(f'role_{len(role_names)}')
    t0 = time.monotonic()
    mode = p.get('simplify_mode', 'sections')
    if mode == 'attr_qem':
        err = 2.0 * fraction
        rw = sf.asymmetric_role_weights(role_names, err, base_mult=float(p.get('attr_base_mult', 1.2)),
                                        trim_mult=float(p.get('attr_trim_mult', 4.5)))
        F_all, merr = sf.simplify_with_role_attributes(
            v, f, lab, n_roles + 1, err, attr_weight=float(p.get('attr_weight', 0.05)),
            role_weights=rw, ridge_mult=float(p.get('attr_ridge_mult', 0.0)))
        rinfo = {'mode': 'attr_qem', 'role_weights': [round(x, 5) for x in rw], 'ridge_mult': float(p.get('attr_ridge_mult', 0.0)), 'meshopt_error': merr}
        v_lv = v
        regions = [0]
        reg_used = np.zeros(len(f), np.int64)
        role = np.zeros(len(F_all), np.int64)
    elif mode == 'budget_qem':
        target = p.get('budget_target') or sf.BUDGET_BANDS.get(module or '', (1200, 1850))
        F_all, rinfo = sf.simplify_budget_guided(
            v, f, lab, n_roles + 1, role_names, target_wear=target,
            base_mult=float(p.get('attr_base_mult', 1.2)), trim_mult=float(p.get('attr_trim_mult', 4.5)))
        v_lv = v
        regions = [0]
        reg_used = np.zeros(len(f), np.int64)
        role = np.zeros(len(F_all), np.int64)
    else:
        faces_by, rinfo, v_lv = sf.reduce_sections(v, f, reg, fraction, {} if p['smooth_reduced_border'] else None, True)
        regions = sorted(faces_by)
        F_all = np.concatenate([faces_by[l] for l in regions])
        role = np.concatenate([np.full(len(faces_by[l]), l, np.int64) for l in regions])        # the region id until the roles are voted below
        reg_used = reg
    # a sliver of one region folded onto its neighbour leaves the same triangle in both, wound opposite ways (a zero-volume pocket: the
    # border runs along two of its edges on one side and along the third on the other): both go, like cancel_pairs inside a region, and
    # the mesh is closed again. Other duplicates cannot be told apart by the exporter: the first is kept. Zero-area faces carry nothing.
    ok = sf.cancel_pairs_np(v_lv, F_all)
    pockets = int((~ok).sum()) // 2
    ok &= tri_area(v_lv, F_all) > 1e-14
    _, first = np.unique(np.sort(F_all, axis=1), axis=0, return_index=True)
    uniq = np.zeros(len(F_all), bool)
    uniq[first] = True
    ok &= uniq | ~sf.cancel_pairs_np(v_lv, F_all)
    dropped = int((~ok).sum())
    F_all, role = F_all[ok], role[ok]
    ids, inv = np.unique(F_all, return_inverse=True)
    V, F = v_lv[ids], inv.reshape(-1, 3)
    t_reduce = time.monotonic() - t0
    tris = V[F]
    n = len(F)
    cen = tris.mean(1)
    # the high-poly faces under every reduced face, inside its own region (role is exact; part / source / colour are majorities)
    n_part, n_src = int(hp['part'].max()) + 1, len(SOURCES)
    pv, sv = np.zeros((n, n_part)), np.zeros((n, n_src))
    rgb, wsum, count = np.zeros((n, 3)), np.zeros(n), np.zeros(n, np.int64)
    nsum = np.zeros((n, 3))
    hp_normal = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]]) / 2          # area-weighted normals of the high-poly faces
    off = np.zeros((n, 2))
    off_w = np.zeros(n)
    have_off = hp.get('off_dist') is not None and hp.get('off_thr') is not None
    region = role.copy()
    mixed_regions = {}
    for l in regions:
        tsel = np.flatnonzero(region == l)
        hsel = np.flatnonzero(reg_used == l)
        if not len(tsel) or not len(hsel):
            continue
        rv, tri_of = sf.cover_votes(tris[tsel], hp['cent'][hsel], hp['area'][hsel], lab[hsel], n_roles + 1)
        if len(np.unique(lab[hsel])) > 1:                        # a merged region: every face takes its majority role (colour-blind reduction)
            got = rv.sum(1) > 0
            if got.any():
                role[tsel[got]] = rv[got].argmax(1)
                if (~got).any():
                    near = cKDTree(cen[tsel[got]]).query(cen[tsel[~got]])[1]
                    role[tsel[~got]] = role[tsel[got]][near]
            mixed_regions[int(l)] = {'faces': int(len(tsel)), 'roles': np.bincount(role[tsel], minlength=n_roles + 1).tolist()}
        owner = tsel[tri_of]
        w = hp['area'][hsel]
        np.add.at(pv, (owner, hp['part'][hsel]), w)
        np.add.at(sv, (owner, np.clip(hp['src'][hsel], 0, n_src - 1)), w)
        np.add.at(rgb, owner, hp['rgb'][hsel] * w[:, None])
        np.add.at(wsum, owner, w)
        np.add.at(nsum, owner, hp_normal[hsel])
        np.add.at(count, owner, 1)
        if have_off:
            d_h = hp['off_dist'][hsel]
            t_h = hp['off_thr'][hsel]
            ok_o = np.isfinite(d_h) & (np.abs(d_h) < 1e6) & np.isfinite(t_h) & (np.abs(t_h) < 1e6)
            if ok_o.any():
                wo = w[ok_o]
                np.add.at(off, owner[ok_o], np.stack([d_h[ok_o], t_h[ok_o]], 1) * wo[:, None])
                np.add.at(off_w, owner[ok_o], wo)
    part, src = pv.argmax(1), sv.argmax(1)
    empty = wsum <= 0
    rgb = rgb / np.maximum(wsum, 1e-20)[:, None]
    off = off / np.maximum(off_w, 1e-20)[:, None]
    if have_off and (off_w <= 0).any() and (off_w > 0).any():
        good_o = np.flatnonzero(off_w > 0)
        bad_o = np.flatnonzero(off_w <= 0)
        near_o = good_o[cKDTree(cen[good_o]).query(cen[bad_o])[1]]
        off[bad_o] = off[near_o]
    if empty.any() and (~empty).any():
        near = np.flatnonzero(~empty)[cKDTree(cen[~empty]).query(cen[empty])[1]]
        part[empty], src[empty], rgb[empty], off[empty] = part[near], src[near], rgb[near], off[near]
    cleanup_info = None
    if p.get('stage2_cleanup'):
        import mesh_cleanup
        cres = mesh_cleanup.cleanup_mesh(V, F, role=role, height=2.0)
        V, F, role = cres.V, cres.F, cres.role
        par = cres.parent
        part, src, rgb, off, count, nsum, empty = part[par], src[par], rgb[par], off[par], count[par], nsum[par], empty[par]
        tris = V[F]
        n = len(F)
        cleanup_info = cres.info
    # the high-poly area per role under every reduced face, regions ignored: the honest vote share (mixed only along the borders)
    votes, _ = sf.cover_votes(tris, hp['cent'], hp['area'], lab, n_roles + 1)
    tot = votes.sum(1)
    share = votes / np.maximum(tot, 1e-20)[:, None]
    none = tot <= 0
    share[none] = 0
    share[none, role[none]] = 1.
    confidence = share[np.arange(n), role]
    a = tri_area(V, F)
    # a face that looks the other way than the high-poly faces it covers is folded over (a sliver between two border vertices)
    fn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    against = ((fn * nsum).sum(1) < 0) & ~empty
    mixing = sf.top_share_stats(votes, a)
    own = float((a * confidence).sum() / max(a.sum(), 1e-20))
    order = np.argsort(role, kind='stable')                      # the exporter groups faces by material slot: store them that way
    out = {'V': V, 'F': F[order], 'role': role[order], 'part': part[order], 'src': src[order], 'rgb': rgb[order], 'share': share[order],
           'confidence': confidence[order], 'count': (count * 3)[order], 'off_dist': off[order, 0] if have_off else None,
           'off_thr': off[order, 1] if have_off else None}
    out['info'] = {'reduction': rinfo, 'reduce_seconds': round(t_reduce, 2), 'attribute_seconds': round(time.monotonic() - t0 - t_reduce, 2),
                   'dropped_duplicate_or_degenerate_faces': dropped, 'cancelled_pockets': pockets, 'faces_without_highpoly_cover': int(empty.sum()),
                   'faces_against_highpoly_normal': int(against.sum()), 'area_share_against_highpoly_normal': float(a[against].sum() / max(a.sum(), 1e-20)),
                   'border_mixing': {**mixing, 'own_role_area_share': own}}
    if cleanup_info is not None:
        out['info']['stage2_cleanup'] = cleanup_info
    if mixed_regions:
        out['info']['merged_regions'] = mixed_regions
    return out


# ----------------------------------------------------------------------------------------------- the wearable of a level

def wearable_from_level(V, F, role, part, src, module, part_names, plane=None, footwear=None, row=None):
    """The garment of a labelled colour level with the module's pairing (the same rules as the cut wearable, wearcut.py part D, applied to the
    level's own faces, so an edited level gives an edited wearable):
      body_armor (and any other module): the faces with a garment role;
      right_gauntlet_boot: the garment right of `plane` + its exact reflection (winding flipped, part .r -> .l, source `mirrored`);
      outfit: `footwear` 'component' = the right footwear components reflected, the left ones dropped (wearcut.split_pair); 'ankle_cut' = the
        foot part cut off a copy of the garment at the ankle and reflected (wearcut.ankle_foot_piece); 'none' = nothing added; None = try
        component, then ankle.
    Never raises for a pairing problem: the unpaired garment is returned with a warning. Returns (v, f, attrs, info); attrs: role, part, src,
    mirrored, row (index of the level face, -1 for a reflected face)."""
    sf, wc, R, _ = heavy()
    g = np.flatnonzero(role > 0)
    info = {'method': 'colour', 'module': module, 'pair': {'status': 'no_pair_module'}, 'warnings': []}
    if not len(g):
        raise Failed('the level has no garment faces (every face is base)')
    Vg, Fg = wc.compact(V, F[g])
    at = {'role': role[g].astype(np.int64), 'part': part[g].astype(np.int64), 'src': src[g].astype(np.int64),
          'mirrored': np.zeros(len(g), np.int64), 'row': (g if row is None else np.asarray(row)[g]).astype(np.int64)}
    mirror_id = R.mirror_part_ids(part_names)
    pieces = None

    def sub(mask):
        vs, fs = wc.compact(Vg, Fg[mask])
        return vs, fs, {k: a[mask] for k, a in at.items()}

    def reflected(vr, fr, ar):
        (vm, fm, am), check = wc.reflect_piece(vr, fr, ar, plane, mirror_id)
        am['row'] = np.full(len(fm), -1, np.int64)
        return (vm, fm, am), check

    try:
        if module == 'right_gauntlet_boot':
            if plane is None:
                raise ValueError('no fitted mirror plane (wearcut/plane.json)')
            right = plane.signed(Vg[Fg].mean(1)) < 0
            if not right.any():
                raise ValueError('no garment right of the mirror plane')
            vr, fr, ar = sub(right)
            mirrored, check = reflected(vr, fr, ar)
            pieces = [(vr, fr, ar), mirrored]
            info['pair'] = {'status': 'pair', 'rule': 'right of the plane', 'right_faces': int(right.sum()), 'discarded_left_faces': int((~right).sum()),
                            'pair_check': check}
        elif module == 'outfit' and footwear != 'none':
            if plane is None:
                raise ValueError('no fitted mirror plane (wearcut/plane.json)')
            area_g = tri_area(Vg, Fg)
            pair = None
            if footwear in ('component', None):
                M = {'plane': plane, 'part_names': part_names, 'part': at['part']}
                pair, pinfo = wc.split_pair(M, 'outfit', Vg, Fg, np.arange(len(Fg)), area_g)
                info['pair'] = pinfo
            if pair is not None:
                vr, fr, ar = sub(pair['right'])
                mirrored, check = reflected(vr, fr, ar)
                pieces = ([sub(pair['rest'])] if pair['rest'].any() else []) + [(vr, fr, ar), mirrored]
                info['pair']['pair_check'] = check
                info['footwear'] = 'component'
            elif footwear == 'component':
                raise ValueError('the manifest says the right footwear is a separate component, but this level has none')
            else:
                M = {'plane': plane, 'part_names': part_names, 'part': np.asarray(part, np.int64)}
                foot, ankle = wc.ankle_foot_piece(M, Vg, Fg, np.arange(len(Fg)), area_g, tri_area(V, F), at['role'], at['part'], at['src'])
                info['pair'] = {'status': ankle['status'], 'ankle': ankle}
                if ankle['status'] == 'ankle_cut':
                    ar = {'role': foot['role'], 'part': foot['part'], 'src': foot['src']}
                    mirrored, check = reflected(foot['v'], foot['f'], ar)
                    pieces = [(Vg, Fg, at), mirrored]
                    info['pair']['pair_check'] = check
                    info['footwear'] = 'ankle_cut'
                elif ankle['status'] == 'none':
                    info['footwear'] = 'none'
                    if footwear == 'ankle_cut':
                        info['warnings'].append(f'no mirrored left shoe: {ankle.get("reason")}')
                else:
                    raise ValueError(f'the ankle cut failed: {ankle.get("reason")}')
        elif module == 'outfit':
            info['pair'] = {'status': 'no_footwear_mirror'}
            info['footwear'] = 'none'
    except Exception as error:  # noqa: BLE001 - the unpaired wearable is kept
        pieces = None
        info['pair'] = {**(info.get('pair') or {}), 'status': 'failed', 'error': f'{type(error).__name__}: {error}'}
        info['warnings'].append(f'pairing failed, the wearable is unpaired: {error}')
    if pieces is None:
        vv, ff = Vg, Fg
    else:
        vv, ff, at = wc.assemble(pieces, PARAMS['weld_tol'])
    order = np.argsort(at['role'], kind='stable')
    ff, at = ff[order], {k: a[order] for k, a in at.items()}
    a = tri_area(vv, ff)
    info.update(triangles=int(len(ff)), area=float(a.sum()), mirrored_faces=int(at['mirrored'].sum()),
                mirrored_area_share=float(a[at['mirrored'] > 0].sum() / max(a.sum(), 1e-20)))
    return vv, ff, at, info


# ----------------------------------------------------------------------------------------------- sidecars

def level_arrays(L, pal, module, part_names, source_names):
    """The standard `_colors.npz` keys of a labelled level (rows = faces of L, already in the GLB's face order)."""
    _, _, R, _ = heavy()
    n = len(L['F'])
    allowed = R.part_tables(part_names, module)['allowed'][L['part']]
    order = np.arange(n, dtype=np.int64)
    arrays = {
        'face_mean_source_rgb': L['rgb'].astype(np.float64), 'face_area': tri_area(L['V'], L['F']).astype(np.float64),
        'material_id': L['role'].astype(np.int64), 'material_palette_source_rgb': np.asarray(pal.material_srgb(), np.float64),
        'texture_sample_count': L['count'].astype(np.int64),
        'palette_scheme': np.array(pal.scheme), 'palette_garment_roles': np.array(pal.roles), 'palette_garment_hex': np.array([h for _, h in pal.garments]),
        'face_role_vote_share': L['share'].astype(np.float64), 'face_confidence': L['confidence'].astype(np.float64),
        # the module prior per face from its body part: neutral (0.5) where the module lets garment be, low where the base must stay bare
        'face_wear_prior': np.where(allowed, .5, .05).astype(np.float64),
        'face_label_source': L['src'].astype(np.int64), 'label_source_names': np.array(source_names),
        'body_part': L['part'].astype(np.int64), 'body_part_names': np.array(part_names),
        'glb_face_order': order, 'body_part_glb_order': L['part'].astype(np.int64),
        'colour_lod': np.array(VERSION)}
    if L.get('off_dist') is not None:
        arrays.update(face_off_body_distance=L['off_dist'].astype(np.float64), face_off_body_threshold=L['off_thr'].astype(np.float64))
    return arrays


def wearable_arrays(at, plane):
    """The `wearable_*` / `mirror_*` sidecar keys (rows = faces of the wearable GLB)."""
    out = {'wearable_face_order': at['row'].astype(np.int64), 'wearable_body_part_glb_order': at['part'].astype(np.int64),
           'wearable_label_source_glb_order': at['src'].astype(np.int64), 'wearable_method': np.array('colour')}
    if at['mirrored'].any() and plane is not None:
        out.update(wearable_mirrored_glb_order=at['mirrored'].astype(np.int64), mirror_plane_x=np.array(float(plane.x_at(0., 1.))),
                   mirror_plane_normal=np.asarray(plane.n, float), mirror_plane_offset=np.array(float(plane.d)))
    return out


# ----------------------------------------------------------------------------------------------- export (Blender) and checks

def export_glbs(manifest_path, palette_dict, items, work, log=None):
    """Export meshes through Blender like the standard levels (colour_lod_blender.py). items: [{name, v, f, role, dest}] (v normalised,
    faces sorted by role). Returns {name: {triangles, materials}}; Failed when Blender fails."""
    work = Path(work)
    job = {'manifest': str(manifest_path), 'palette': palette_dict, 'items': [], 'result': str(work / 'export_result.json')}
    for it in items:
        mesh = work / f'{it["name"]}.mesh.npz'
        np.savez(mesh, v=np.asarray(it['v'], np.float64), f=np.asarray(it['f'], np.int64), role=np.asarray(it['role'], np.int64))
        job['items'].append({'name': it['name'], 'mesh': str(mesh), 'dest': str(it['dest'])})
    (work / 'export_job.json').write_text(json.dumps(jsonable(job)), encoding='utf-8')
    blender = portable.default_blender()
    command = [blender, '-b', '--factory-startup', '-t', '3', '--python-exit-code', '1', '--python', str(HERE / 'colour_lod_blender.py'), '--',
               str(work / 'export_job.json')]
    try:
        run = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as error:
        raise Failed(f'Blender could not be started ({blender}): {error}') from error
    text = run.stdout.decode('utf-8', 'replace')
    if log is not None:
        Path(log).write_text(text, encoding='utf-8', errors='replace')
    result = read_json(job['result'])
    if run.returncode != 0 or result is None:
        tail = ' | '.join(text.strip().splitlines()[-4:])
        raise Failed(f'the Blender export failed (exit {run.returncode}): {tail[:500]}')
    for it in items:
        mesh = work / f'{it["name"]}.mesh.npz'
        mesh.unlink(missing_ok=True)
    return result


def check_export(path, V, F, role, manifest, mat_names):
    """The exported GLB must carry the mesh's faces in order (one primitive per material slot, faces of a slot in mesh order): compares the
    triangle count, the material name and the centroid of every face. Returns the largest centroid error (normalised units); Failed otherwise."""
    sf, _, R, _ = heavy()
    gv, gf, names = R.read_glb(path)
    if len(gf) != len(F):
        raise Failed(f'{Path(path).name}: the GLB has {len(gf)} triangles, expected {len(F)}')
    want = np.array([mat_names[r] for r in role])
    if (names != want).any():
        raise Failed(f'{Path(path).name}: the GLB materials are not the palette roles in face order ({sorted(set(names.tolist()))})')
    cen = R.from_glb(gv, manifest)[gf].mean(1)
    err = float(np.abs(cen - V[F].mean(1)).max()) if len(F) else 0.
    if err > 1e-4:
        raise Failed(f'{Path(path).name}: the GLB faces are not in the mesh order (centroid error {err:.2g})')
    return err


def winding_check(path):
    """fix_winding on a new GLB: flipped faces are turned there (corner order only, the face order stays). Returns its record."""
    import fix_winding
    g, masks, info = fix_winding.check_glb(path)
    rec = {k: info.get(k) for k in ('faces', 'pieces', 'flipped', 'flipped_in_piece', 'closed_pieces_turned', 'non_orientable_pieces',
                                    'pieces_needing_review') if k in info}
    if info.get('flipped'):
        fix_winding.apply_glb(path, g, masks)
        Path(str(path) + '.prewinding').unlink(missing_ok=True)       # the file is new: there is no original to keep
        rec['fixed'] = True
    return rec


def seam_stats(V, F, role, names):
    """Length and jaggedness of the borders between the colour regions (seam_metrics.level_report). Its gap / T-junction counts are not
    used: they take every boundary vertex within 0.8 % of the height of a neighbour's boundary, which a thin band's own far border is;
    the regions share their vertex ids, so a gap or T-junction is an open or non-manifold edge of the whole level (mesh_checks)."""
    try:
        import seam_metrics
        rep = seam_metrics.level_report(V.astype(np.float64), F, role, names)
        return {'jaggedness': rep.get('all_seams'),
                'border_length_pct_height': float(sum(e.get('seam_length_pct', 0) for e in rep['pairs'].values())),
                'pairs': {k: {'length_pct': e.get('seam_length_pct'), 'edges': e.get('seam_edges')} for k, e in rep['pairs'].items()}}
    except Exception as error:  # noqa: BLE001 - statistics only
        return {'error': f'{type(error).__name__}: {error}'}


def region_stats(F, role, names):
    """Per role: faces and connected components of the level."""
    sf = heavy()[0]
    from scipy import sparse
    from scipy.sparse import csgraph
    pairs = sf.edge_pairs(F)
    same = role[pairs[:, 0]] == role[pairs[:, 1]]
    g = sparse.coo_matrix((np.ones(int(same.sum()), np.int8), (pairs[same, 0], pairs[same, 1])), shape=(len(F), len(F)))
    _, comp = csgraph.connected_components(g, directed=False)
    return {names.get(int(r), str(r)): {'faces': int((role == r).sum()), 'components': int(len(np.unique(comp[role == r])))} for r in np.unique(role)}


# ----------------------------------------------------------------------------------------------- install

def stale_edits(red, lv):
    """Paint edits of a level that is being replaced index faces of the old GLB: moved to label_edits/stale/. Returns the new path or None."""
    src = Path(red) / 'label_edits' / f'lod_{lv}.json'
    if not src.is_file():
        return None
    dst = src.parent / 'stale' / f'lod_{lv}.{stamp()}.json'
    dst.parent.mkdir(parents=True, exist_ok=True)
    k = 1
    while dst.exists():
        dst = dst.with_name(f'lod_{lv}.{stamp()}-{k}.json')
        k += 1
    replace(src, dst)
    return dst


def remove_derived(red, lv):
    """The level's derived files in reduced/ (aligned / fitted wearables, body overlays, winding backups, clearance records) belong to the
    geometry that is being replaced. Returns the removed names."""
    gone = []
    keep = {f'lod_error_{lv}.glb', f'lod_error_{lv}_colors.npz', f'lod_error_{lv}__wearable.glb'}
    for p in sorted(Path(red).glob(f'lod_error_{lv}*')):
        if p.name in keep or not p.is_file():
            continue
        if p.name.startswith(f'lod_error_{lv}__') or p.name.startswith((f'lod_error_{lv}.glb.', f'lod_error_{lv}_colors')):
            p.unlink(missing_ok=True)
            gone.append(p.name)
    return gone


def update_record(red, change):
    """Read-modify-write of reduced/colour_lods.json (atomic)."""
    path = Path(red) / lod_levels.COLOUR_RECORD
    rec = read_json(path) or {}
    rec.setdefault('version', RECORD_VERSION)
    rec.setdefault('created', now_iso())
    rec.setdefault('levels', {})
    change(rec)
    rec['updated'] = now_iso()
    write_json_atomic(path, rec)
    return rec


def level_fresh(red, lv, key):
    info = lod_levels.level_info(red, lv)
    files = [red / f'lod_error_{lv}.glb', red / f'lod_error_{lv}_colors.npz', red / f'lod_error_{lv}__wearable.glb']
    return bool(info) and info.get('key') == key and all(p.is_file() for p in files)


# ----------------------------------------------------------------------------------------------- the whole module

def run(module_dir, levels=DEFAULT_LEVELS, force=False, params=None, out_dir=None):
    """Make the colour levels of one module. Returns the result dict of the last stdout line (status ok); raises Failed.
    out_dir: write the level files and their colour_lods.json there instead of <module>/reduced/ (trials; nothing in the module changes)."""
    t0 = time.monotonic()
    module_dir = Path(module_dir).resolve()
    levels = lod_levels.order([lv for lv in dict.fromkeys(levels)])
    bad = [lv for lv in levels if not lod_levels.is_colour(lv)]
    if bad or not levels:
        raise Failed(f'--levels must name colour levels {lod_levels.COLOUR}, got {bad or "nothing"}')
    red = module_dir / 'reduced'
    if not red.is_dir():
        raise Failed(f'{rel(module_dir)} has no reduced/ folder')
    if conversion_busy(module_dir):
        raise Failed('a conversion worker is busy with this module right now; try again when it has finished')
    p = dict(PARAMS, **(params or {}))
    with ModuleLock(module_dir):
        return _run_locked(module_dir, red, levels, force, p, t0, Path(out_dir).resolve() if out_dir else None)


def _run_locked(module_dir, red, levels, force, p, t0, out_dir=None):
    sf, wc, R, _ = heavy()
    say(f'COLOUR_LOD load {rel(module_dir)}')
    M = load_inputs(module_dir)
    key = inputs_key(M['inputs'], p)
    dest = out_dir or red
    if out_dir:
        dest.mkdir(parents=True, exist_ok=True)
    todo = [lv for lv in levels if force or not level_fresh(dest, lv, key)]
    skipped = [lv for lv in levels if lv not in todo]
    result = {'status': 'ok', 'module': rel(module_dir), 'levels': {}, 'skipped': skipped, 'stale_edits': {}, 'warnings': []}
    for lv in skipped:
        info = lod_levels.level_info(dest, lv)
        result['levels'][lv] = {k: info.get(k) for k in ('triangles', 'wearable_triangles', 'base_level')} | {'skipped': True}
    if not todo:
        result['seconds'] = round(time.monotonic() - t0, 1)
        say('COLOUR_LOD every requested level is up to date')
        return result
    pal, manifest = M['pal'], M['manifest']
    K = len(pal.roles)
    names = {0: 'base', **{i + 1: r for i, r in enumerate(pal.roles)}}
    t = time.monotonic()
    t = time.monotonic()
    lab0, released = release_prior(M['v'], M['f'], M['lab'], M['src'], M['source_names'], M['colors'], M['cos'], pal, p)
    if released.get('faces'):
        say(f'COLOUR_LOD release_prior {time.monotonic() - t:.1f}s: {released["faces"]} faces ({100 * released["area_share"]:.2f} % of the area) '
            f'that the bare-zone prior forced to base take their texture role back')
    v_s, lab, clean = clean_highpoly(M['v'], M['f'], lab0, p)
    clean['release_prior'] = released
    say(f'COLOUR_LOD clean {time.monotonic() - t:.1f}s: {clean["faces_relabelled"]} faces relabelled, border '
        f'{clean["border_length_pct_height"]["labels"]:.0f} -> {clean["border_length_pct_height"].get("smoothed", clean["border_length_pct_height"]["cleaned"]):.0f} % of height')
    reg, regions_info = region_labels(lab, names, p)
    if regions_info:
        clean['regions'] = regions_info
        say(f'COLOUR_LOD crisp borders: {regions_info["crisp"]}; reduced colour-blind together: {regions_info["merged"]}')
    v0, f = M['v'], M['f']
    hp = {'cent': v0[f].mean(1), 'area': tri_area(v0, f), 'part': M['part'], 'src': M['src'], 'rgb': M['colors'].astype(np.float64).mean(1),
          'off_dist': M['off_dist'], 'off_thr': M['off_thr']}
    hp_checks = mesh_checks(v0, f)
    tmp = dest / f'.colour_lod_tmp_{os.getpid()}'
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        built = {}
        role_names = ['base'] + list(pal.roles)
        for lv in todo:
            t = time.monotonic()
            L = reduce_level(v_s, f, lab, lod_levels.fraction(lv), hp, K, p, reg, role_names=role_names, module=M['module'])
            wv, wf, wat, winfo = wearable_from_level(L['V'], L['F'], L['role'], L['part'], L['src'], M['module'], M['part_names'], M['plane'], M['footwear'])
            built[lv] = {'L': L, 'wearable': (wv, wf, wat, winfo), 'seconds': time.monotonic() - t}
            say(f'COLOUR_LOD level {lv}: {len(L["F"])} triangles, wearable {len(wf)} ({built[lv]["seconds"]:.1f}s)')
        t = time.monotonic()
        items = []
        for lv, b in built.items():
            L, (wv, wf, wat, _) = b['L'], b['wearable']
            items.append({'name': f'lod_error_{lv}', 'v': L['V'], 'f': L['F'], 'role': L['role'], 'dest': tmp / f'lod_error_{lv}.glb'})
            items.append({'name': f'lod_error_{lv}__wearable', 'v': wv, 'f': wf, 'role': wat['role'], 'dest': tmp / f'lod_error_{lv}__wearable.glb'})
        exported = export_glbs(M['manifest_path'], M['palette_dict'], items, tmp, tmp / 'export.log')
        export_s = time.monotonic() - t
        say(f'COLOUR_LOD export {export_s:.1f}s')
        mat_names = list(pal.material_names())
        for lv, b in built.items():
            L, (wv, wf, wat, winfo) = b['L'], b['wearable']
            name = f'lod_error_{lv}'
            base = lod_levels.base_level(lv)
            std = (manifest.get('levels') or {}).get(base) or {}
            warnings = list(winfo['warnings'])
            glb, wglb, npz = tmp / f'{name}.glb', tmp / f'{name}__wearable.glb', tmp / f'{name}_colors.npz'
            check_export(glb, L['V'], L['F'], L['role'], manifest, mat_names)
            check_export(wglb, wv, wf, wat['role'], manifest, mat_names)
            arrays = level_arrays(L, pal, M['module'], M['part_names'], M['source_names'])
            arrays.update(wearable_arrays(wat, M['plane']))
            with open(npz, 'wb') as handle:
                np.savez_compressed(handle, **arrays)
            winding = {'level': winding_check(glb), 'wearable': winding_check(wglb)}
            for which, w in winding.items():
                if w.get('flipped'):
                    warnings.append(f'{which}: {w["flipped"]} flipped faces were turned')
                if w.get('pieces_needing_review'):
                    warnings.append(f'{which}: {w["pieces_needing_review"]} pieces with mixed winding need review')
            checks = mesh_checks(L['V'], L['F'])
            seams = seam_stats(L['V'], L['F'], L['role'], names)
            # the regions share their vertex ids, so a gap / T-junction between two regions is an open edge of the level that the high-poly
            # mesh does not have; an edge with four faces is a pinch (a band squeezed to zero width between two kept border vertices): closed
            gaps = max(checks['open_edges'] - hp_checks['open_edges'], 0)
            pinches = max(checks['non_manifold_edges'] - hp_checks['non_manifold_edges'], 0)
            seams.update(gap_edges=int(gaps), pinched_edges=int(pinches))
            if gaps:
                warnings.append(f'{gaps} open edges more than the high-poly mesh has (gaps or T-junctions between regions)')
            if pinches:
                warnings.append(f'{pinches} non-manifold edges (a thin region pinched to zero width; the surface is closed)')
            if L['info']['area_share_against_highpoly_normal'] > .005:
                warnings.append(f'{L["info"]["faces_against_highpoly_normal"]} faces ({100 * L["info"]["area_share_against_highpoly_normal"]:.1f} % of the area) '
                                'face the other way than the high-poly surface under them (folded slivers)')
            a = tri_area(L['V'], L['F'])
            low_ev = np.isin(L['src'], [SOURCES.index('prior'), SOURCES.index('neighbours')])
            entry = {
                'base_level': base, 'error_fraction_of_height': lod_levels.fraction(lv), 'key': key, 'created': now_iso(),
                'triangles': int(len(L['F'])), 'wearable_triangles': int(len(wf)), 'wearable_method': 'colour',
                'standard_triangles': std.get('triangles'), 'standard_wearable_triangles': std.get('wearable_triangles'),
                'serialized_triangles': (exported.get(name) or {}).get('triangles'),
                'material_face_counts': np.bincount(L['role'], minlength=len(mat_names)).tolist(),
                'material_area_share': (np.bincount(L['role'], weights=a, minlength=len(mat_names)) / max(a.sum(), 1e-20)).tolist(),
                'regions': region_stats(L['F'], L['role'], names),
                'borders': {**seams, 'border_mixing': L['info']['border_mixing'], 'plan': L['info']['reduction'].get('border'),
                            'smoothing': L['info']['reduction'].get('border_smoothing')},
                'sections': L['info']['reduction'].get('sections'), 'merged_regions': L['info'].get('merged_regions'),
                'simplify_mode': p.get('simplify_mode'), 'stage2_cleanup': bool(p.get('stage2_cleanup')),
                'mesh_checks': {**checks, 'winding': winding, 'faces_against_highpoly_normal': L['info']['faces_against_highpoly_normal'],
                                'area_share_against_highpoly_normal': L['info']['area_share_against_highpoly_normal'],
                                'faces_without_highpoly_cover': L['info']['faces_without_highpoly_cover'], 'cancelled_pockets': L['info']['cancelled_pockets'], 'mesh_checks_pass': bool(checks['degenerate_faces'] == 0 and checks['duplicate_faces'] == 0 and
                                                                                         not gaps),
                                'highpoly': hp_checks},
                'low_evidence_area_share': float(a[low_ev].sum() / max(a.sum(), 1e-20)),
                'wearable': {k: v for k, v in winfo.items() if k != 'warnings'},
                'files': {'glb': f'{name}.glb', 'colors': f'{name}_colors.npz', 'wearable_glb': f'{name}__wearable.glb'},
                'warnings': warnings,
                'seconds': round(b['seconds'] + export_s / len(built), 1),
                'timings_s': {'reduce': L['info']['reduce_seconds'], 'attributes': L['info']['attribute_seconds']}}
            # install: the edits of the old GLB first, then the three files together (the GLB last: a level is listed when its GLB exists)
            moved = stale_edits(red, lv) if dest == red and (red / f'{name}.glb').exists() else None
            removed = remove_derived(red, lv) if dest == red else []
            replace(npz, dest / npz.name)
            replace(wglb, dest / wglb.name)
            replace(glb, dest / glb.name)
            entry['glb_sha256'] = sha256(dest / glb.name)
            if moved is not None:
                entry['stale_edits'] = rel(moved)
                result['stale_edits'][lv] = rel(moved)
            if removed:
                entry['removed_derived_files'] = removed

            def change(rec, lv=lv, entry=entry):
                rec['inputs'] = M['inputs']
                rec['params'] = p
                rec['code_version'] = VERSION
                rec['clean'] = clean
                rec['module'] = M['module']
                rec['levels'][lv] = entry
            update_record(dest, change)
            result['levels'][lv] = {'triangles': entry['triangles'], 'wearable_triangles': entry['wearable_triangles'], 'base_level': base,
                                    'standard_triangles': entry['standard_triangles'], 'standard_wearable_triangles': entry['standard_wearable_triangles'],
                                    'seconds': entry['seconds'], 'warnings': warnings}
            result['warnings'] += [f'{lv}: {w}' for w in warnings]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    result['seconds'] = round(time.monotonic() - t0, 1)
    say(f'COLOUR_LOD done in {result["seconds"]}s')
    return result


# ----------------------------------------------------------------------------------------------- post-select: the wearable of an edited level

def edited_wearable(module_dir, work, lv):
    """post_select.py, a colour level with label edits: in the shadow module `work` the labelled level GLB already carries the edited roles
    (label_edits.write_edited_glb, same triangle order). Rebuild the shadow's wearable from that level (wearable_from_level), replace the
    `wearable_*` arrays of its colours npz, and write the shadow's `wearcut/labels.npz` = the module's high-poly labels with the edits
    transferred (label_edits.make_override), which align_body reads as bare-body evidence. Nothing in `module_dir` is written.
    Returns the record; raises Failed."""
    sf, wc, R, sym = heavy()
    t0 = time.monotonic()
    module_dir, work = Path(module_dir).resolve(), Path(work).resolve()
    if work == module_dir:
        raise Failed('the shadow module is the module folder itself (defaults are never rewritten)')
    if not lod_levels.is_colour(lv):
        raise Failed(f'{lv} is not a colour level')
    red = work / 'reduced'
    manifest = read_json(red / 'manifest.json') or read_json(module_dir / 'reduced' / 'manifest.json')
    if manifest is None:
        raise Failed('no reduced/manifest.json')
    glb, npz_path = red / f'lod_error_{lv}.glb', red / f'lod_error_{lv}_colors.npz'
    for path in (glb, npz_path):
        if not path.is_file():
            raise Failed(f'missing input: {path}')
    palette_dict = R.palette_dict(manifest)
    pal = wc.palette_from_dict(palette_dict)
    mat_names = list(pal.material_names())
    gv, gf, names = R.read_glb(glb)
    unknown = sorted(set(names.tolist()) - set(mat_names))
    if unknown:
        raise Failed(f'the level GLB has materials {unknown} that are not palette roles')
    role = np.array([mat_names.index(n) for n in names], np.int64)
    with np.load(npz_path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    if len(arrays.get('glb_face_order', ())) != len(gf):
        raise Failed('the colours npz does not match the level GLB (face count)')
    order = arrays['glb_face_order']
    part = arrays['body_part_glb_order'].astype(np.int64)
    src = arrays['face_label_source'][order].astype(np.int64)
    part_names = [str(x) for x in arrays['body_part_names']]
    V, F, at = wc.weld_with_attrs(R.from_glb(gv, manifest), gf, 2e-6, role=role, part=part, src=src, row=order.astype(np.int64))
    plane = None
    plane_dict = read_json(work / 'wearcut' / 'plane.json') or read_json(module_dir / 'wearcut' / 'plane.json')
    if plane_dict and 'normal' in plane_dict:
        plane = sym.Plane(plane_dict['normal'], plane_dict['offset'])
    module = manifest.get('module') or module_dir.name
    footwear = ((lod_levels.level_info(module_dir / 'reduced', lv).get('wearable') or {}).get('footwear')
                or (manifest.get('wearable') or {}).get('footwear'))
    wv, wf, wat, winfo = wearable_from_level(V, F, at['role'], at['part'], at['src'], module, part_names, plane, footwear, row=at['row'])
    tmp = red / f'.colour_lod_tmp_{os.getpid()}'
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        name = f'lod_error_{lv}__wearable'
        export_glbs(red / 'manifest.json' if (red / 'manifest.json').is_file() else module_dir / 'reduced' / 'manifest.json', palette_dict,
                    [{'name': name, 'v': wv, 'f': wf, 'role': wat['role'], 'dest': tmp / f'{name}.glb'}], tmp, tmp / 'export.log')
        check_export(tmp / f'{name}.glb', wv, wf, wat['role'], manifest, mat_names)
        winding = winding_check(tmp / f'{name}.glb')
        for k in [k for k in arrays if k.startswith(('wearable_', 'mirror_'))]:
            del arrays[k]
        arrays.update(wearable_arrays(wat, plane))
        with open(tmp / npz_path.name, 'wb') as handle:
            np.savez_compressed(handle, **arrays)
        replace(tmp / npz_path.name, npz_path)
        replace(tmp / f'{name}.glb', red / f'{name}.glb')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rec = {'status': 'done', 'method': 'colour', 'recut': True, 'triangles': int(len(wf)), 'mirrored_faces': int(wat['mirrored'].sum()),
           'pair': (winfo.get('pair') or {}).get('status'), 'winding': winding, 'warnings': winfo['warnings']}
    # the high-poly labels with the edits, for align_body's bare-body evidence (the shadow already holds a copy of prep.npz)
    edits_file = module_dir / 'reduced' / 'label_edits' / f'lod_{lv}.json'
    labels = module_dir / 'wearcut' / 'labels.npz'
    prep = work / 'wearcut' / 'prep' / 'prep.npz'
    try:
        if not edits_file.is_file():
            # Stage-2 cleanup shadow with no paint edits: copy original high-poly labels if present.
            if labels.is_file():
                out = work / 'wearcut' / 'labels.npz'
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(labels, out)
                rec['label_edits'] = {'note': 'no paint edits; copied original wearcut/labels.npz'}
        else:
            if not (labels.is_file() and prep.is_file()):
                raise FileNotFoundError('wearcut/labels.npz or the shadow prep.npz is missing')
            import label_edits
            with np.load(labels, allow_pickle=False) as z:
                lz = {k: z[k] for k in z.files}
            with np.load(prep, allow_pickle=False) as z:
                hv, hf = z['v'].astype(np.float64), z['f'].astype(np.int64)
                hp_parent = z['remove_parent'].astype(np.int64) if 'remove_parent' in z.files else None
            if hp_parent is not None:           # `remove` paint (label_edits.remove_from_prep): the shadow's high-poly mesh lost faces and got
                n_before = len(lz['label'])     # fill faces; the module's per-face label arrays follow by the parent face
                lz = {k: (a[hp_parent] if a.ndim >= 1 and len(a) == n_before and k not in ('part_names', 'source_names') else a) for k, a in lz.items()}
                if len(lz['label']) != len(hf):
                    raise ValueError(f'wearcut/labels.npz has {len(lz["label"])} faces, the shadow prep {len(hf)}')
            override = label_edits.make_override(edits_file, log=lambda *a, **k: say(' '.join(str(x) for x in a)))
            res = override({'v': hv, 'f': hf, 'lab': lz['label'].astype(np.int64), 'pal': pal, 'out_dir': work / 'wearcut'})
            lz['label'] = np.asarray(res['lab']).astype(np.int8)
            out = work / 'wearcut' / 'labels.npz'
            with open(str(out) + f'.tmp-{os.getpid()}', 'wb') as handle:
                np.savez_compressed(handle, **lz)
            replace(str(out) + f'.tmp-{os.getpid()}', out)
            rec['label_edits'] = res.get('info')
    except Exception as error:  # noqa: BLE001 - the alignment then reads the labelled LOD instead
        rec['warnings'].append(f'the high-poly labels were not updated with the edits: {type(error).__name__}: {error}')
    rec['seconds'] = round(time.monotonic() - t0, 1)
    return rec


# ----------------------------------------------------------------------------------------------- cli

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not HAVE_NUMERIC:
        return reexec(argv)
    portable.utf8_environment()
    ap = argparse.ArgumentParser(description='Smooth attribute-QEM + Stage-2 cleanup LODs (default 0p4c) of one module.')
    ap.add_argument('module_dir')
    ap.add_argument('--levels', default=','.join(DEFAULT_LEVELS), help='comma separated colour levels (default 0p4c)')
    ap.add_argument('--force', action='store_true', help='make the levels again although their inputs and parameters are unchanged')
    ap.add_argument('--edited-wearable', metavar='SHADOW', help='post_select.py: rebuild the wearable of --lod in this shadow module from its edited level')
    ap.add_argument('--lod', help='with --edited-wearable: the colour level')
    ap.add_argument('--sections', action='store_true', help='legacy mode: per-region locked simplification (reduce_sections) instead of smooth attr_qem')
    ap.add_argument('--crisp-roles', help='with --sections: comma separated garment roles whose colour borders are kept. Default: tertiary (yellow). "all" = every role')
    ap.add_argument('--merge-base', action='store_true', help='with --sections --crisp-roles: reduce the base together with the merged roles too')
    ap.add_argument('--attr-qem', action='store_true', help='single-pass smooth manifold attribute-guided QEM (default)')
    ap.add_argument('--budget-qem', action='store_true', help='budget-guided smooth attribute-guided QEM')
    ap.add_argument('--budget-target', help='with --budget-qem: target wearable triangle band LO,HI (e.g. 1200,1850)')
    ap.add_argument('--attr-weight', type=float, default=0.05, help='with --attr-qem: uniform fallback role attribute weight (default 0.05)')
    ap.add_argument('--base-mult', type=float, default=1.2, help='with --attr-qem/--budget-qem: weight mult (x err) for base/primary/secondary')
    ap.add_argument('--trim-mult', type=float, default=4.5, help='with --attr-qem/--budget-qem: weight mult (x err) for tertiary/accent')
    ap.add_argument('--cleanup', dest='cleanup', action='store_true', default=None, help='enable Stage-2 mesh cleanup (default on)')
    ap.add_argument('--no-cleanup', dest='cleanup', action='store_false', help='disable Stage-2 mesh cleanup')
    ap.add_argument('--out-dir', help='write the levels and their colour_lods.json here instead of <module>/reduced/ (trials)')
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        if exc.code:
            print(json.dumps({'status': 'failed', 'error': 'argument error: see stderr'}), flush=True)
        raise
    module_dir = Path(a.module_dir)
    try:
        if not module_dir.is_dir():
            raise Failed(f'module dir not found: {a.module_dir}')
        if a.edited_wearable:
            if not a.lod:
                raise Failed('--edited-wearable needs --lod')
            rec = edited_wearable(module_dir, a.edited_wearable, a.lod)
            print(json.dumps(jsonable({'status': 'ok', 'wearable': rec})), flush=True)
            return 0
        params = {}
        if a.sections:
            params['simplify_mode'] = 'sections'
        if a.crisp_roles:
            params['crisp_roles'] = None if a.crisp_roles == 'all' else [x for x in a.crisp_roles.split(',') if x]
        if a.merge_base:
            if a.crisp_roles == 'all':
                raise Failed('--merge-base cannot be used with --crisp-roles all')
            params['crisp_base'] = False
        if a.attr_qem:
            params['simplify_mode'] = 'attr_qem'
            params['attr_weight'] = float(a.attr_weight)
            params['attr_base_mult'] = float(a.base_mult)
            params['attr_trim_mult'] = float(a.trim_mult)
        if a.budget_qem:
            params['simplify_mode'] = 'budget_qem'
            params['attr_base_mult'] = float(a.base_mult)
            params['attr_trim_mult'] = float(a.trim_mult)
            if a.budget_target:
                lo, hi = [int(x) for x in a.budget_target.split(',', 1)]
                params['budget_target'] = [lo, hi]
        if a.cleanup is not None:
            params['stage2_cleanup'] = bool(a.cleanup)
        result = run(module_dir, [x for x in a.levels.split(',') if x], a.force, params or None, a.out_dir)
    except Failed as error:
        print(json.dumps({'status': 'failed', 'error': str(error)}), flush=True)
        return 1
    except Exception as error:  # noqa: BLE001 - the last line is always the verdict
        import traceback
        traceback.print_exc()
        print(json.dumps({'status': 'failed', 'error': f'{type(error).__name__}: {error}'[:800]}), flush=True)
        return 1
    print(json.dumps(jsonable(result)), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
