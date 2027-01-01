"""Automatic Aligned visual judging (user request 2026-12-16).

Uses Blender Workbench lower-leg contact sheets + Gemini 4 Neon (Medium) (`agy -p --model gemini-4-neon-medium --effort medium`)
to automate Aligned shoe/boot decisions WITHOUT ever approving any set or overwriting races the user manually edited:

  * Outfits:
      1. Own-shoe races: renders blinded Option A vs Option B (ankle vs knee, Transition strip + auto morphs, 4 angles).
         Neon picks the cleaner join AND checks whether the own shoes are genuinely malformed.
      2. Barefoot & malformed races: builds/reuses a visual Donor Shoe Catalog of Completed (and judged-good) outfits,
         shows Neon the target outfit's full-body context + the Donor Shoe Catalog sheet to pick primary & backup donors,
         renders the target outfit actually wearing the donor shoes (ankle vs knee) with the donor's morph amounts,
         and closes the loop by letting Neon verify the rendered swap (falling back to backup donor if needed,
         and flagging `needs_manual_review` only when even the backup looks broken).
  * Armour:
      Renders 4-angle lower-leg/boot sheets (`strip` + auto amounts/morphs). Neon checks for genuinely malformed boots
      and flags `needs_manual_review` only when broken (never swaps armour boots).

CLI:
    python -X utf8 tools/layers/aligned_judge.py <set_name> [--root <repo>] [--force] [--dry-run]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
V2_DIR = REPO / 'tools' / 'preview' / 'v2'
for _p in (str(REPO / 'tools' / 'preview'), str(V2_DIR), str(REPO / 'tools' / 'tripo_pipeline' / 'label_review')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import auto_amount  # noqa: E402
from render import BLENDER  # noqa: E402

RENDER_SCRIPT = HERE / 'aligned_judge_render.py'
MODEL_NAME = 'gemini-4-neon-medium'
EFFORT = 'medium'
BATCH_SIZE = 5
MAX_PARALLEL_JUDGES = 3
AGY_TIMEOUT_S = 300

SHOE_MORPH_NAMES = ('shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch')
DONOR_AMOUNT_GROUPS = ('shoes', 'boot_tops', 'boot_top_fit', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch')

ROLE_PALETTE = [
    ('skin',      [0.86, 0.67, 0.53]),
    ('primary',   [0.16, 0.72, 0.24]),
    ('secondary', [0.18, 0.36, 0.86]),
    ('tertiary',  [0.92, 0.80, 0.14]),
    ('accent',    [0.82, 0.18, 0.78]),
    ('other',     [0.65, 0.65, 0.65]),
]
ROLE_IDX = {name: i for i, (name, _) in enumerate(ROLE_PALETTE)}

VIEWS_4 = [
    ('Front',     [0.0,  1.0,  0.0]),
    ('3/4 Front', [-0.62, 0.78, -0.06]),
    ('Side',      [-1.0, 0.0,  0.0]),
    ('Back',      [0.0, -1.0,  0.0]),
]
VIEWS_3_FULL = [
    ('Front',     [0.0,  1.0,  0.0]),
    ('3/4 Front', [-0.60, 0.80, -0.04]),
    ('Back',      [0.0, -1.0,  0.0]),
]
VIEWS_2_DONOR = [
    ('3/4',  [-0.62, 0.78, -0.06]),
    ('Side', [-1.0,  0.0,  0.0]),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _pretty(name: str) -> str:
    return name.replace('_', ' ').title()


def _write_json_atomic(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f'.tmp.{os.getpid()}')
    tmp.write_text(json.dumps(obj, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def _write_progress(out_dir: Path, step: str, detail: str = '') -> None:
    _write_json_atomic(out_dir / 'progress.json', {
        'step': step,
        'detail': detail,
        'updated_at': _now_iso(),
    })


# ---------------------------------------------------------------------------------------------------- GLB reading & morphing

def glb_to_blender_mesh(glb_path: Path, morph_weights: dict[str, float]):
    """Read a layer GLB, apply named morph weights, return (V_blender [N,3], F [M,3], mat_idx [M])."""
    data = glb_path.read_bytes()
    jlen, _ = struct.unpack_from('<II', data, 12)
    gltf = json.loads(data[20:20 + jlen].decode('utf-8'))
    blen, _ = struct.unpack_from('<II', data, 20 + jlen)
    bin_buf = data[28 + jlen:28 + jlen + blen]

    def read_acc(idx):
        acc = gltf['accessors'][idx]
        bv = gltf['bufferViews'][acc['bufferView']]
        off = bv.get('byteOffset', 0) + acc.get('byteOffset', 0)
        comp = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}[acc['componentType']]
        ncomp = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[acc['type']]
        stride = bv.get('byteStride')
        cnt = acc['count']
        if stride and stride != np.dtype(comp).itemsize * ncomp:
            arr = np.empty((cnt, ncomp), dtype=comp)
            for i in range(cnt):
                arr[i] = np.frombuffer(bin_buf, dtype=comp, count=ncomp, offset=off + i * stride)
        else:
            arr = np.frombuffer(bin_buf, dtype=comp, count=cnt * ncomp, offset=off).reshape(cnt, ncomp)
        return arr.squeeze() if ncomp == 1 else arr

    mats = gltf.get('materials', [])
    mesh = gltf['meshes'][0]
    target_names = mesh.get('extras', {}).get('targetNames', [])

    Vs, Fs, Ms = [], [], []
    v_off = 0
    for prim in mesh['primitives']:
        V = read_acc(prim['attributes']['POSITION']).astype(np.float64).copy()
        for t_i, t_name in enumerate(target_names):
            w = morph_weights.get(t_name, 0.0)
            if w != 0.0 and 'targets' in prim and t_i < len(prim['targets']):
                if 'POSITION' in prim['targets'][t_i]:
                    V += w * read_acc(prim['targets'][t_i]['POSITION']).astype(np.float64)
        if 'indices' in prim:
            F = read_acc(prim['indices']).astype(np.int64).reshape(-1, 3)
        else:
            F = np.arange(len(V), dtype=np.int64).reshape(-1, 3)
        mat_i = prim.get('material', 0)
        mname = mats[mat_i].get('name', 'other') if mat_i < len(mats) else 'other'
        role = mname.split(':')[0]
        r_idx = ROLE_IDX.get(role, ROLE_IDX['other'])
        # GLTF Y-up (+Z front) -> Blender Z-up (-Y front)
        Vb = np.stack([V[:, 0], -V[:, 2], V[:, 1]], axis=-1)
        Vs.append(Vb)
        Fs.append(F + v_off)
        Ms.append(np.full(len(F), r_idx, dtype=np.int32))
        v_off += len(Vb)
    if not Vs:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), np.zeros((0,), dtype=np.int32)
    return np.vstack(Vs), np.vstack(Fs), np.concatenate(Ms)


def _merge_meshes(parts):
    Vs, Fs, Ms = [], [], []
    v_off = 0
    for V, F, M in parts:
        if len(V) == 0:
            continue
        Vs.append(V)
        Fs.append(F + v_off)
        Ms.append(M)
        v_off += len(V)
    if not Vs:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), np.zeros((0,), dtype=np.int32)
    return np.vstack(Vs), np.vstack(Fs), np.concatenate(Ms)


def slot_auto_weights(cur: dict, slot: str, is_body: bool, override_amounts: dict | None = None) -> dict[str, float]:
    """Morph weights for one slot using auto values, optionally overridden by a donor's saved amounts."""
    m = cur.get('metrics') or {}
    w: dict[str, float] = {}
    ins = m.get('inside') or {}
    if is_body:
        e = auto_amount.group_auto(ins, [slot]) if slot in ins else None
        w['fill'] = (e['value'] / 100.0) if isinstance(e, dict) else 0.0
    else:
        ov = override_amounts or {}
        if 'shoes' in ov and isinstance(ov['shoes'], (int, float)):
            w['fill'] = float(ov['shoes']) / 100.0
        elif 'boots' in ov and isinstance(ov['boots'], (int, float)):
            w['fill'] = float(ov['boots']) / 100.0
        else:
            e = auto_amount.group_auto(ins, [slot], depth=auto_amount.SHOES_DEPTH_MM, share=auto_amount.SHOES_SHARE) if slot in ins else None
            w['fill'] = (e['value'] / 100.0) if isinstance(e, dict) else 0.0
        for mn in SHOE_MORPH_NAMES:
            if mn in ov and isinstance(ov[mn], (int, float)):
                w[mn] = float(ov[mn]) / 100.0
            else:
                rec = (m.get(mn) or {}).get(slot)
                if isinstance(rec, dict) and isinstance(rec.get('auto'), int):
                    w[mn] = rec['auto'] / 100.0
        if 'boot_tops' in ov and isinstance(ov['boot_tops'], (int, float)):
            w['boot_top'] = (float(ov['boot_tops']) / 100.0) * 2.0
        else:
            bt = m.get('boot_top') or {}
            if slot in bt and isinstance(bt[slot], dict):
                eb = auto_amount.group_auto({slot: bt[slot].get('inside')}, [slot],
                                            depth=auto_amount.BOOT_TOPS_DEPTH_MM, share=auto_amount.BOOT_TOPS_SHARE, gain=2)
                if eb is None:
                    thigh = ((m.get('shoes') or {}).get('evidence') or {}).get('thigh')
                    if isinstance(thigh, dict) and float(thigh.get('skin') or 0.0) >= 0.5:
                        eb = auto_amount.boot_top_fallback(bt, [slot], gain=2)
                if isinstance(eb, dict):
                    w['boot_top'] = (eb['value'] / 100.0) * 2.0
        if 'boot_top_fit' in ov and isinstance(ov['boot_top_fit'], (int, float)):
            w['boot_top_fit'] = (float(ov['boot_top_fit']) / 100.0) * 2.0
    return w


def _load_unit_layers(root: Path, set_name: str, job_id: str, race: str, module: str, lod: str):
    lay_dir = root / 'models' / set_name / job_id / race / module / 'layers'
    cur_p = lay_dir / f'current_{lod}.json'
    if not cur_p.is_file():
        return None, None, None
    cur = json.loads(cur_p.read_text(encoding='utf-8-sig'))
    sp_p = lay_dir / f'current_{lod}__stitch.json'
    sp = json.loads(sp_p.read_text(encoding='utf-8-sig')) if sp_p.is_file() else None
    return lay_dir, cur, sp


def _limb_glb(lay_dir: Path, cur: dict, sp: dict | None, base_slot: str, stitch: str = 'strip') -> Path | None:
    if stitch in ('strip', 'socket', 'garment') and sp is not None:
        k = f'{base_slot}__{stitch}'
        entry = (sp.get('slots') or {}).get(k)
        if isinstance(entry, dict) and entry.get('glb'):
            p = lay_dir / entry['glb']
            if p.is_file():
                return p
    entry = (cur.get('slots') or {}).get(base_slot)
    if isinstance(entry, dict) and entry.get('glb'):
        p = lay_dir / entry['glb']
        if p.is_file():
            return p
    return None


def compose_outfit_mesh(root: Path, set_name: str, uinfo: dict, race: str, join: str,
                        donor: dict | None = None, stitch: str = 'strip'):
    """Compose upper outfit + shoes (`join` = 'ankle' | 'knee'). If `donor` is given ({set, job, lod, amounts}),
    uses the donor's shoe GLBs + donor's saved/auto shoe amounts (matching the Aligned UI)."""
    lay_dir, cur, sp = _load_unit_layers(root, set_name, uinfo['job'], race, 'outfit', uinfo['lod'])
    if cur is None:
        return None
    above_slot = 'outfit_above_ankle' if join == 'ankle' else 'outfit_above_knee'
    above_entry = (cur.get('slots') or {}).get(above_slot)
    if not isinstance(above_entry, dict) or not above_entry.get('glb'):
        return None
    above_glb = lay_dir / above_entry['glb']
    if not above_glb.is_file():
        return None
    parts = [glb_to_blender_mesh(above_glb, slot_auto_weights(cur, above_slot, is_body=True))]

    if donor is not None:
        d_lay, d_cur, d_sp = _load_unit_layers(root, donor['set'], donor['job'], race, 'outfit', donor['lod'])
        if d_cur is None:
            return None
        ov = donor.get('amounts') or {}
    else:
        d_lay, d_cur, d_sp, ov = lay_dir, cur, sp, None

    limb_stem = 'foot' if join == 'ankle' else 'lower_leg'
    for side in ('l', 'r'):
        base_slot = f'{limb_stem}.{side}'
        glb = _limb_glb(d_lay, d_cur, d_sp, base_slot, stitch=stitch)
        if glb is None:
            return None
        parts.append(glb_to_blender_mesh(glb, slot_auto_weights(d_cur, base_slot, is_body=False, override_amounts=ov)))
    return _merge_meshes(parts)


def compose_full_outfit_mesh(root: Path, set_name: str, uinfo: dict, race: str):
    """Compose full outfit (including bare lower legs if barefoot) for full-body style context."""
    lay_dir, cur, sp = _load_unit_layers(root, set_name, uinfo['job'], race, 'outfit', uinfo['lod'])
    if cur is None:
        return None
    slots = cur.get('slots') or {}
    full_entry = slots.get('outfit')
    if isinstance(full_entry, dict) and full_entry.get('glb'):
        full_glb = lay_dir / full_entry['glb']
        if not full_glb.is_file():
            return None
        return glb_to_blender_mesh(full_glb, slot_auto_weights(cur, 'outfit', is_body=True))
    above_entry = slots.get('outfit_above_ankle')
    if isinstance(above_entry, dict) and above_entry.get('glb'):
        above_glb = lay_dir / above_entry['glb']
        if not above_glb.is_file():
            return None
        parts = [glb_to_blender_mesh(above_glb, slot_auto_weights(cur, 'outfit_above_ankle', is_body=True))]
        for side in ('l', 'r'):
            glb = _limb_glb(lay_dir, cur, sp, f'foot.{side}', stitch='strip')
            if glb is not None:
                parts.append(glb_to_blender_mesh(glb, slot_auto_weights(cur, f'foot.{side}', is_body=False)))
        return _merge_meshes(parts)
    return None


def compose_armour_boot_mesh(root: Path, set_name: str, units: dict, race: str, stitch: str = 'strip'):
    """Compose armour torso + lower_leg boots (with auto amounts + boot_tops + shoe morphs)."""
    gb = units.get(f'{race}/right_gauntlet_boot')
    if not gb:
        return None
    gb_lay, gb_cur, gb_sp = _load_unit_layers(root, set_name, gb['job'], race, 'right_gauntlet_boot', gb['lod'])
    if gb_cur is None:
        return None
    parts = []
    # Include body_armor torso for knee/thigh context if built
    ba = units.get(f'{race}/body_armor')
    if ba:
        ba_lay, ba_cur, _ = _load_unit_layers(root, set_name, ba['job'], race, 'body_armor', ba['lod'])
        if ba_cur is not None:
            t_ent = (ba_cur.get('slots') or {}).get('torso')
            if isinstance(t_ent, dict) and t_ent.get('glb'):
                p = ba_lay / t_ent['glb']
                if p.is_file():
                    parts.append(glb_to_blender_mesh(p, slot_auto_weights(ba_cur, 'torso', is_body=True)))
    # Prefer footfit variant when built (matches default Fit boot feet ON)
    slots = gb_cur.get('slots') or {}
    use_ff = all(f'lower_leg_footfit.{s}' in slots for s in ('l', 'r'))
    stem = 'lower_leg_footfit' if use_ff else 'lower_leg'
    for side in ('l', 'r'):
        base_slot = f'{stem}.{side}'
        glb = _limb_glb(gb_lay, gb_cur, gb_sp, base_slot, stitch=stitch)
        if glb is None:
            glb = _limb_glb(gb_lay, gb_cur, gb_sp, f'lower_leg.{side}', stitch=stitch)
            base_slot = f'lower_leg.{side}'
        if glb is None:
            return None
        parts.append(glb_to_blender_mesh(glb, slot_auto_weights(gb_cur, base_slot, is_body=False)))
    return _merge_meshes(parts)


# ---------------------------------------------------------------------------------------------------- Blender runner & framing

def _lower_leg_camera(meshes: list, tile_w: int, tile_h: int, z_top_frac: float = 0.48):
    z_min = min(float(V[:, 2].min()) for V, _, _ in meshes)
    z_max = max(float(V[:, 2].max()) for V, _, _ in meshes)
    total_h = max(z_max - z_min, 0.5)
    z_lo = z_min - 0.02 * total_h
    z_hi = z_min + z_top_frac * total_h
    z_mid = 0.5 * (z_lo + z_hi)
    span_z = z_hi - z_lo
    low_pts = [V[V[:, 2] <= z_hi] for V, _, _ in meshes if (V[:, 2] <= z_hi).any()]
    all_low = np.vstack(low_pts) if low_pts else np.vstack([V for V, _, _ in meshes])
    cx = float(0.5 * (all_low[:, 0].min() + all_low[:, 0].max()))
    cy = float(0.5 * (all_low[:, 1].min() + all_low[:, 1].max()))
    span_xy = max(float(np.ptp(all_low[:, 0])), float(np.ptp(all_low[:, 1])), 0.25 * total_h)
    ortho = max(span_z * 1.08, span_xy * 1.18 * (tile_h / tile_w))
    return np.array([cx, cy, z_mid], dtype=np.float64), float(ortho), float(2.5 * total_h)


def _full_body_camera(V: np.ndarray, tile_w: int, tile_h: int):
    z_min, z_max = float(V[:, 2].min()), float(V[:, 2].max())
    total_h = max(z_max - z_min, 0.5)
    cx = float(0.5 * (V[:, 0].min() + V[:, 0].max()))
    cy = float(0.5 * (V[:, 1].min() + V[:, 1].max()))
    span_xy = max(float(np.ptp(V[:, 0])), float(np.ptp(V[:, 1])), 0.35 * total_h)
    ortho = max(total_h * 1.08, span_xy * 1.12 * (tile_h / tile_w))
    return np.array([cx, cy, 0.5 * (z_min + z_max)], dtype=np.float64), float(ortho), float(2.5 * total_h)


def _run_blender(spec_path: Path, jobs: list, resolution=(360, 420)) -> None:
    if not jobs:
        return
    spec_path.write_text(json.dumps({
        'resolution': list(resolution),
        'palette': [rgb for _, rgb in ROLE_PALETTE],
        'jobs': jobs,
    }), encoding='utf-8')
    r = subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RENDER_SCRIPT), '--', str(spec_path)],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
    if 'ALIGNED_JUDGE_RENDER_DONE' not in r.stdout:
        raise RuntimeError(f'Blender render failed (rc={r.returncode}): {(r.stderr or r.stdout)[-1000:]}')


def _make_tiles(tgt, ortho, dist, views, out_prefix: Path, res=None):
    out_prefix = Path(out_prefix).resolve()
    tiles = []
    for vi, (_, vdir) in enumerate(views):
        d = np.array(vdir, dtype=np.float64)
        d /= np.linalg.norm(d)
        loc = tgt - d * dist
        t = {
            'out': str(out_prefix.parent / f'{out_prefix.name}_{vi}.png'),
            'loc': loc.tolist(),
            'dir': d.tolist(),
            'up': [0.0, 0.0, 1.0],
            'ortho': float(ortho),
            'clip_start': 0.05,
            'clip_end': float(dist * 3.0),
        }
        if res is not None:
            t['resolution'] = list(res)
        tiles.append(t)
    return tiles


def _stitch_ab_sheet(title: str, row_labels: list[str], tile_paths: list[list[Path]], views, out_png: Path, tile_w=360, tile_h=420):
    hdr_h = 34
    row_lbl_w = 110
    pad = 8
    nrows = len(row_labels)
    sheet_w = row_lbl_w + len(views) * tile_w + (len(views) + 1) * pad
    sheet_h = hdr_h + nrows * tile_h + (nrows + 1) * pad
    im = Image.new('RGB', (sheet_w, sheet_h), (28, 30, 36))
    dr = ImageDraw.Draw(im)
    dr.text((12, 10), title, fill=(230, 235, 245))
    for vi, (vname, _) in enumerate(views):
        x = row_lbl_w + pad + vi * (tile_w + pad)
        dr.text((x + tile_w // 2 - 25, 10), vname, fill=(210, 218, 230))
    colors = [(52, 84, 130), (118, 66, 98)]
    for ri, rlbl in enumerate(row_labels):
        y = hdr_h + pad + ri * (tile_h + pad)
        dr.rectangle([pad, y, row_lbl_w - pad, y + tile_h], fill=colors[ri % len(colors)])
        dr.text((pad + 10, y + tile_h // 2 - 8), rlbl, fill=(255, 255, 255))
        for vi, p in enumerate(tile_paths[ri]):
            x = row_lbl_w + pad + vi * (tile_w + pad)
            im.paste(Image.open(p), (x, y))
    im.save(out_png)


# ---------------------------------------------------------------------------------------------------- Neon Medium runner

def _run_agy_json(prompt: str, add_dirs: list[Path], out_json: Path) -> dict:
    if out_json.exists():
        out_json.unlink()
    cmd = [
        'agy', '-p', prompt,
        '--model', MODEL_NAME,
        '--effort', EFFORT,
        '--dangerously-skip-permissions',
        '--disable-slash-commands',
    ]
    for d in add_dirs:
        cmd += ['--add-dir', str(d)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=AGY_TIMEOUT_S)
    if out_json.is_file():
        return json.loads(out_json.read_text(encoding='utf-8-sig'))
    txt = (proc.stdout or '').strip()
    s, e = txt.find('{'), txt.rfind('}')
    if s >= 0 and e > s:
        parsed = json.loads(txt[s:e + 1])
        out_json.write_text(json.dumps(parsed, indent=2), encoding='utf-8')
        return parsed
    raise RuntimeError(f'Neon judge produced no JSON (rc={proc.returncode}): {(proc.stderr or proc.stdout)[-800:]}')


# ---------------------------------------------------------------------------------------------------- Donor Shoe Catalog

def _donor_shoe_amounts_from_pv2(d: dict, race: str, is_completed: bool) -> dict:
    """Saved/approved shoe morph amounts for a donor race (matches actions.py donor copy semantics)."""
    src = {}
    if is_completed:
        aa = d.get('aligned_approval') or {}
        src = dict((aa.get('amount') or {}).get(race) or {})
    saved = (d.get('amount') or {}).get(race) or {}
    src.update(saved)
    return {g: src[g] for g in DONOR_AMOUNT_GROUPS if g in src and isinstance(src[g], int)}


def ensure_donor_catalog(root: Path, exclude_set: str | None = None) -> tuple[list[dict], Path | None]:
    """Scan Completed + judged-good Aligned outfits, cache and return (donors_list, catalog_sheet_png).
    Completed sets come first, then judged-good Aligned outfits."""
    root = Path(root).resolve()
    cat_dir = root / '.codex_jobs' / '_app' / 'aligned_judge' / 'donor_catalog'
    cat_dir.mkdir(parents=True, exist_ok=True)
    candidates = []
    for pv2_p in sorted((root / 'models').glob('*/pipeline_v2.json')):
        sid = pv2_p.parent.name
        if sid == exclude_set:
            continue
        try:
            d = json.loads(pv2_p.read_text(encoding='utf-8-sig'))
        except Exception:
            continue
        la = d.get('lod_approval')
        if not isinstance(la, dict) or not isinstance(la.get('units'), dict):
            continue
        units = la['units']
        if not any(k.endswith('/outfit') for k in units):
            continue
        aa = d.get('aligned_approval')
        is_completed = isinstance(aa, dict) and bool(aa)
        aj = d.get('auto_judge') if isinstance(d.get('auto_judge'), dict) else {}
        is_judged_good = (not is_completed) and aj.get('status') == 'done'
        if not is_completed and not is_judged_good:
            continue

        # Collect races that actually have clean OWN shoes published
        avail_races: dict[str, dict] = {}
        own_good_count = 0
        for key, uinfo in units.items():
            if not key.endswith('/outfit'):
                continue
            race = key.split('/')[0]
            if race == 'gnome_female':
                continue
            if is_completed:
                sh = (aa.get('shoes') or {}).get(race) or (d.get('shoes') or {}).get(race) or {}
                src = sh.get('source')
                if src is not None and src != 'own':
                    continue
                pref_join = sh.get('join')
            else:
                rinfo = (aj.get('races') or {}).get(race) or {}
                if rinfo.get('action') != 'own' or rinfo.get('quality') == 'malformed':
                    continue
                pref_join = rinfo.get('join')
            lay_dir, cur, _ = _load_unit_layers(root, sid, uinfo['job'], race, 'outfit', uinfo['lod'])
            if cur is None:
                continue
            slots = cur.get('slots') or {}
            ms = (cur.get('metrics') or {}).get('shoes') or {}
            if ms.get('barefoot'):
                continue
            joins = []
            if 'foot.l' in slots and 'foot.r' in slots:
                joins.append('ankle')
            if 'lower_leg.l' in slots and 'lower_leg.r' in slots:
                joins.append('knee')
            if not joins:
                continue
            own_good_count += 1
            avail_races[race] = {
                'job': uinfo['job'],
                'lod': uinfo['lod'],
                'build_id': cur.get('build_id', ''),
                'joins': joins,
                'pref_join': pref_join or ms.get('join') or joins[0],
                'shoe_height': ms.get('shoe_height'),
                'amounts': _donor_shoe_amounts_from_pv2(d, race, is_completed),
            }
        # Require at least 4 clean own races (or >= 6 for non-completed judged sets) to be a reliable donor
        min_req = 4 if is_completed else 6
        if own_good_count < min_req:
            continue
        candidates.append({
            'set': sid,
            'title': _pretty(sid),
            'stage': 'completed' if is_completed else 'aligned_judged',
            'own_races': own_good_count,
            'races': avail_races,
        })

    # Completed first, then diverse round-robin across outfit themes (e.g. peasant, noble, colonial, polynesian...)
    # so the Donor Shoe Catalog covers every era/culture instead of filling up alphabetically with one theme.
    completed_c = sorted([c for c in candidates if c['stage'] == 'completed'], key=lambda c: (-c['own_races'], c['set']))
    judged_c = [c for c in candidates if c['stage'] != 'completed']
    by_theme: dict[str, list[dict]] = {}
    for c in sorted(judged_c, key=lambda c: (-c['own_races'], c['set'])):
        theme = '_'.join(c['set'].split('_')[:2])
        by_theme.setdefault(theme, []).append(c)
    diverse_judged: list[dict] = []
    themes = sorted(by_theme)
    while any(by_theme.values()):
        for th in themes:
            if by_theme[th]:
                diverse_judged.append(by_theme[th].pop(0))
    candidates = (completed_c + diverse_judged)[:28]
    for idx, c in enumerate(candidates, 1):
        c['donor_id'] = f'D{idx:02d}'
        # Representative preview race
        for pref_r in ('human_male', 'human_female', 'elf_male', 'orc_male', 'dwarf_male'):
            if pref_r in c['races']:
                c['preview_race'] = pref_r
                break
        else:
            c['preview_race'] = sorted(c['races'])[0]
        pr = c['races'][c['preview_race']]
        h = pr.get('shoe_height')
        c['is_boot'] = bool(h is not None and h >= 0.25)

    if not candidates:
        return [], None

    # Fingerprint to avoid re-rendering unchanged donor catalog
    fp_src = json.dumps([(c['set'], c['stage'], c['preview_race'], c['races'][c['preview_race']]['build_id']) for c in candidates], sort_keys=True)
    fp = hashlib.sha256(fp_src.encode('utf-8')).hexdigest()[:12]
    sheet_path = cat_dir / f'catalog_{fp}.png'
    meta_path = cat_dir / f'catalog_{fp}.json'
    if sheet_path.is_file() and meta_path.is_file():
        return candidates, sheet_path

    # Render donor catalog sheet (each donor = 2 tiles side-by-side: 3/4 + Side of lower leg)
    work = cat_dir / f'_work_{fp}'
    work.mkdir(parents=True, exist_ok=True)
    tw, th = 220, 260
    jobs = []
    tile_map = {}
    for c in candidates:
        did = c['donor_id']
        pr = c['preview_race']
        ri = c['races'][pr]
        join = ri['pref_join'] if ri['pref_join'] in ri['joins'] else ri['joins'][0]
        mesh = compose_outfit_mesh(root, c['set'], {'job': ri['job'], 'lod': ri['lod']}, pr, join, stitch='strip')
        if mesh is None:
            continue
        V, F, M = mesh
        tgt, ortho, dist = _lower_leg_camera([mesh], tw, th, z_top_frac=0.45)
        npz = work / f'{did}.npz'
        np.savez(npz, v=V.astype(np.float32), f=F.astype(np.int32), mat=M.astype(np.int32))
        tiles = _make_tiles(tgt, ortho, dist, VIEWS_2_DONOR, work / did, res=(tw, th))
        jobs.append({'mesh': str(npz), 'tiles': tiles})
        tile_map[did] = [Path(t['out']) for t in tiles]

    _run_blender(work / 'spec.json', jobs, resolution=(tw, th))

    # Stitch into a clean 4-column grid
    cols = min(4, max(1, len(candidates)))
    rows = (len(candidates) + cols - 1) // cols
    cell_w = tw * 2 + 8
    cell_h = th + 34
    pad = 10
    im = Image.new('RGB', (cols * cell_w + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad + 28), (22, 24, 30))
    dr = ImageDraw.Draw(im)
    dr.text((12, 8), f'DONOR SHOE CATALOG ({len(candidates)} outfits) - pick donor_id matching target outfit style', fill=(235, 240, 250))
    for i, c in enumerate(candidates):
        did = c['donor_id']
        if did not in tile_map:
            continue
        r_i, c_i = divmod(i, cols)
        x0 = pad + c_i * (cell_w + pad)
        y0 = 28 + pad + r_i * (cell_h + pad)
        hdr_col = (44, 90, 68) if c['stage'] == 'completed' else (55, 76, 112)
        dr.rectangle([x0, y0, x0 + cell_w, y0 + 28], fill=hdr_col)
        star = '*' if c['stage'] == 'completed' else ''
        kind_tag = 'BOOT' if c['is_boot'] else 'SHOE'
        lbl = f"{did}{star} [{kind_tag}] {c['title'][:36]}"
        dr.text((x0 + 6, y0 + 8), lbl, fill=(255, 255, 255))
        im.paste(Image.open(tile_map[did][0]), (x0, y0 + 30))
        im.paste(Image.open(tile_map[did][1]), (x0 + tw + 4, y0 + 30))
    im.save(sheet_path)
    _write_json_atomic(meta_path, {'fp': fp, 'donors': [{'donor_id': c['donor_id'], 'set': c['set'], 'title': c['title'], 'stage': c['stage'], 'is_boot': c['is_boot']} for c in candidates]})
    return candidates, sheet_path


# ---------------------------------------------------------------------------------------------------- Prompts

OWN_SHOE_PROMPT = """You are a 3D game-character QA judge evaluating contact sheets of lower-leg outfit shoe joins.
Each PNG shows OPTION A (top row) and, when available, OPTION B (bottom row) of the exact same character and outfit from 4 angles: Front, 3/4 Front, Side, Back.
When both options are shown, they differ ONLY in where the lower-leg/shoe piece is cut and stitched to the upper outfit (one joins near the ankle, the other near the knee). When only A is shown, evaluate the single available join.

Use read_file to inspect EVERY PNG listed below:
{files}

For each race, return:
1. "pick": "A" or "B" — whichever option looks CLEANER, SMOOTHER, and MORE NATURAL overall:
   - Avoid ugly ankle/shin creases, diagonal pinches, jagged facets, or narrowing kinks.
   - Avoid gaps, holes, exposed skin spikes/slivers poking through a boot or trouser cuff, or sharp colour breaks.
   - Avoid pinched/distorted trouser hems, skirt-hem clipping/steps, or boxy knee seams.
2. "confidence": "high" | "medium" | "low"
3. "quality": "good" | "minor_issue" | "malformed"
   - Use "good" or "minor_issue" for normal low-poly stylized shoes/boots/sandals that look plausible on the feet.
   - Use "malformed" only when the single available option or both available options have genuinely broken, severely blobby/melted, twisted, floating, missing, or badly misaligned 3D shoe geometry. Do NOT mark normal low-poly chunky shoes as malformed!
4. "reason": one concise sentence explaining the visual choice and shoe quality.

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "<race>": {{"pick": "A", "confidence": "high", "quality": "good", "reason": "..."}},
  ...
}}
"""

DONOR_PICK_PROMPT = """You are choosing substitute donor shoes for a 3D RPG outfit whose own shoes are barefoot or malformed.

Use read_file to inspect these TWO images:
1. Target outfit full-body view: {outfit_png}
2. Available Donor Shoe Catalog: {catalog_png}

Target outfit name: {set_title}
Available donors:
{donor_list}

Pick the BEST style-matching donor shoe set (`primary_donor`) and a second-best backup (`backup_donor`) from the catalog:
- Match the outfit's era, culture, formality, and silhouette (e.g. sandals for tribal/tropical/Japanese robes, dress shoes for colonial/formal/suits, boots for travel/military/adventurer/cold-weather, rustic shoes/boots for peasant/ragged outfits).
- Remember colour roles get recoloured by the game later, so judge SHAPE & STYLE (sandal vs low shoe vs ankle boot vs tall boot), not the green/blue/yellow material palette!
- Set `preferred_join` to `"ankle"` for low shoes/sandals, or `"knee"` for tall boots.

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "primary_donor": "D01",
  "backup_donor": "D02",
  "preferred_join": "ankle",
  "reason": "One concise sentence explaining why this shoe style fits the outfit."
}}
"""

DONOR_VERIFY_PROMPT = """You are verifying substitute donor shoes fitted onto a 3D RPG outfit.
Each PNG shows the outfit wearing the chosen donor shoes from 4 angles (Front, 3/4 Front, Side, Back).
If TWO rows are shown (OPTION A and OPTION B), they are the two seam join heights (ankle vs knee) for that same donor shoe. If ONE row is shown (OPTION A only), evaluate OPTION A.

Use read_file to inspect EVERY PNG listed below:
{files}

For each race:
1. "pick": "A" or "B" (whichever row has the cleaner seam, smoother transition from trouser/skirt/shin into the shoe, and no gaps/pinches/skin spikes).
2. "verdict":
   - "ok": the picked row looks clean and plausible on the outfit (normal low-poly faceting is totally fine!).
   - "try_backup": the donor shoe clashes badly or has a noticeable seam gap/clipping/floating defect and we should try the backup donor shoe instead.
   - "needs_manual_review": severely broken even as a swap.
3. "reason": one concise sentence.

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "<race>": {{"pick": "A", "verdict": "ok", "reason": "..."}},
  ...
}}
"""

ARMOUR_BOOT_PROMPT = """You are a 3D game-character QA judge checking armour boots in Aligned view.
Each PNG shows one race's armour boots from 4 angles: Front, 3/4 Front, Side, Back.
Armour boots are NOT swapped with donors — your ONLY job is to catch genuinely broken/malformed boots that require manual review.

Use read_file to inspect EVERY PNG listed below:
{files}

For each race, rate "quality":
- "good": boots look clean and intact (normal low-poly chunky plate/mail/leather stylization is completely fine!).
- "minor_issue": tiny cosmetic imperfections that do not require manual intervention.
- "malformed": ONLY when boots are genuinely broken — missing/exploded geometry, severe floating/misaligned feet, gaping holes at the knee/ankle, or extreme distortion that truly needs manual fixing. Be conservative and avoid unnecessary flags!

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "<race>": {{"quality": "good", "reason": "One concise sentence."}},
  ...
}}
"""


# ---------------------------------------------------------------------------------------------------- Outfit judging

def _judge_batches(items: list[tuple[str, Path]], prompt_tmpl: str, out_dir: Path, prefix: str, add_dirs: list[Path]) -> dict:
    batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
    merged: dict = {}

    def run_one(bi, batch):
        files_str = '\n'.join(f'- {race}: {png}' for race, png in batch)
        out_json = out_dir / f'{prefix}_batch_{bi}.json'
        prompt = prompt_tmpl.format(files=files_str, out_json=str(out_json))
        return _run_agy_json(prompt, add_dirs, out_json)

    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_JUDGES, max(1, len(batches)))) as ex:
        futs = [ex.submit(run_one, bi, b) for bi, b in enumerate(batches, 1)]
        for f in futs:
            res = f.result()
            if isinstance(res, dict):
                merged.update(res)
    return merged


def _pick_donor_for_race(donor_candidates: list[dict], preferred_ids: list[str], race: str) -> dict | None:
    by_id = {c['donor_id']: c for c in donor_candidates}
    for did in preferred_ids:
        c = by_id.get(did)
        if c and race in c['races']:
            return c
    for c in donor_candidates:
        if race in c['races']:
            return c
    return None


def _render_and_verify_donors(root: Path, set_name: str, units: dict, race_to_donor: dict[str, dict],
                              out_dir: Path, tag: str, rng: random.Random) -> dict:
    """Render each race wearing its assigned donor (blinded A/B when both joins exist) and let Neon verify."""
    work = out_dir / f'_work_{tag}'
    work.mkdir(parents=True, exist_ok=True)
    jobs = []
    meta = {}
    for race, donor_c in sorted(race_to_donor.items()):
        uinfo = units[f'{race}/outfit']
        ri = donor_c['races'][race]
        donor_arg = {'set': donor_c['set'], 'job': ri['job'], 'lod': ri['lod'], 'amounts': ri['amounts']}
        # Check which joins both target outfit and donor have
        lay_dir, cur, _ = _load_unit_layers(root, set_name, uinfo['job'], race, 'outfit', uinfo['lod'])
        slots = (cur or {}).get('slots') or {}
        usable_joins = [j for j in ('ankle', 'knee')
                        if j in ri['joins'] and (('outfit_above_ankle' if j == 'ankle' else 'outfit_above_knee') in slots)]
        if not usable_joins:
            continue
        if len(usable_joins) == 2:
            flip = rng.choice([True, False])
            order = ['knee', 'ankle'] if flip else ['ankle', 'knee']
        else:
            order = usable_joins
        meshes = []
        valid_order = []
        for j in order:
            m = compose_outfit_mesh(root, set_name, uinfo, race, j, donor=donor_arg, stitch='strip')
            if m is not None:
                meshes.append(m)
                valid_order.append(j)
        if not meshes:
            continue
        tgt, ortho, dist = _lower_leg_camera(meshes, 360, 420)
        row_tiles = []
        for idx_r, (j, (V, F, M)) in enumerate(zip(valid_order, meshes)):
            lbl = 'A' if idx_r == 0 else 'B'
            npz = work / f'{race}_{lbl}.npz'
            np.savez(npz, v=V.astype(np.float32), f=F.astype(np.int32), mat=M.astype(np.int32))
            tiles = _make_tiles(tgt, ortho, dist, VIEWS_4, work / f'{race}_{lbl}')
            jobs.append({'mesh': str(npz), 'tiles': tiles})
            row_tiles.append([Path(t['out']) for t in tiles])
        meta[race] = {'donor': donor_c, 'order': valid_order, 'row_tiles': row_tiles}

    if not jobs:
        return {}
    _run_blender(work / 'spec.json', jobs, resolution=(360, 420))
    items = []
    for race, info in sorted(meta.items()):
        png = out_dir / f'{tag}_{race}.png'
        labels = [f'OPTION {"A" if i == 0 else "B"}' for i in range(len(info['order']))]
        _stitch_ab_sheet(f"{set_name} / {race} (donor: {info['donor']['donor_id']})", labels, info['row_tiles'], VIEWS_4, png)
        items.append((race, png))
        info['png'] = str(png)

    preds = _judge_batches(items, DONOR_VERIFY_PROMPT, out_dir, tag, [out_dir])
    out = {}
    for race, info in meta.items():
        pr = preds.get(race)
        if not isinstance(pr, dict):
            out[race] = {
                'donor_set': info['donor']['set'],
                'donor_id': info['donor']['donor_id'],
                'join': info['order'][0],
                'verdict': 'needs_manual_review',
                'reason': 'Missing model prediction; manual review required',
            }
            continue
        pick_ab = str(pr.get('pick', '')).strip().upper()
        verdict = str(pr.get('verdict', '')).strip().lower()
        valid_picks = ('A', 'B') if len(info['order']) > 1 else ('A',)
        if pick_ab not in valid_picks or verdict not in ('ok', 'try_backup', 'needs_manual_review'):
            verdict = 'needs_manual_review'
            reason = 'Missing or invalid model prediction; manual review required'
        else:
            reason = str(pr.get('reason', ''))[:260]
        idx_pick = 1 if pick_ab == 'B' else 0
        chosen_join = info['order'][idx_pick]
        out[race] = {
            'donor_set': info['donor']['set'],
            'donor_id': info['donor']['donor_id'],
            'join': chosen_join,
            'verdict': verdict,
            'reason': reason,
        }
    return out


def judge_outfit(root: Path, set_name: str, pv2: dict, out_dir: Path, force: bool = False) -> dict:
    units = (pv2.get('lod_approval') or {}).get('units') or {}
    saved_shoes = pv2.get('shoes') or {}
    prev_aj = pv2.get('auto_judge') if isinstance(pv2.get('auto_judge'), dict) else {}
    prev_applied = set(prev_aj.get('applied_races') or [])
    rng = random.Random(hashlib.sha256(set_name.encode('utf-8')).hexdigest()[:8])

    own_races: list[str] = []
    own_joins: dict[str, list[str]] = {}
    barefoot_races: list[str] = []
    skipped_user: list[str] = []

    for key in sorted(units):
        if not key.endswith('/outfit'):
            continue
        race = key.split('/')[0]
        if race == 'gnome_female':
            continue
        # Respect user's manual edits (never overwrite a race the user saved manually)
        if not force and race in saved_shoes and race not in prev_applied:
            skipped_user.append(race)
            continue
        uinfo = units[key]
        _, cur, _ = _load_unit_layers(root, set_name, uinfo['job'], race, 'outfit', uinfo['lod'])
        if cur is None:
            continue
        slots = cur.get('slots') or {}
        ms = (cur.get('metrics') or {}).get('shoes') or {}
        has_ankle = 'outfit_above_ankle' in slots and 'foot.l' in slots and 'foot.r' in slots
        has_knee = 'outfit_above_knee' in slots and 'lower_leg.l' in slots and 'lower_leg.r' in slots
        joins = [join for join, available in (('ankle', has_ankle), ('knee', has_knee)) if available]
        if ms.get('barefoot') or not joins:
            barefoot_races.append(race)
        else:
            own_races.append(race)
            own_joins[race] = joins

    race_results: dict[str, dict] = {}
    shoes_updates: dict[str, dict] = {}
    needs_donor: dict[str, str] = {r: 'barefoot' for r in barefoot_races}
    needs_review: list[dict] = []

    # ---- Phase 1: Own-shoe blinded A/B + malformed check ----
    if own_races:
        _write_progress(out_dir, 'rendering own shoes', f'{len(own_races)} races')
        work = out_dir / '_work_own'
        work.mkdir(parents=True, exist_ok=True)
        jobs = []
        ab_map = {}
        for race in own_races:
            uinfo = units[f'{race}/outfit']
            order = own_joins[race]
            if len(order) == 2:
                flip = rng.choice([True, False])
                order = ['knee', 'ankle'] if flip else ['ankle', 'knee']
            mA = compose_outfit_mesh(root, set_name, uinfo, race, order[0], stitch='strip')
            mB = compose_outfit_mesh(root, set_name, uinfo, race, order[1], stitch='strip') if len(order) > 1 else None
            if mA is None or (len(order) > 1 and mB is None):
                needs_donor[race] = 'missing own shoe mesh'
                continue
            meshes = [mA] + ([mB] if mB is not None else [])
            tgt, ortho, dist = _lower_leg_camera(meshes, 360, 420)
            row_tiles = []
            candidates = [('A', mA)] + ([('B', mB)] if mB is not None else [])
            for lbl, (V, F, M) in candidates:
                npz = work / f'{race}_{lbl}.npz'
                np.savez(npz, v=V.astype(np.float32), f=F.astype(np.int32), mat=M.astype(np.int32))
                tiles = _make_tiles(tgt, ortho, dist, VIEWS_4, work / f'{race}_{lbl}')
                jobs.append({'mesh': str(npz), 'tiles': tiles})
                row_tiles.append([Path(t['out']) for t in tiles])
            ab_map[race] = {'A': order[0], 'B': order[1] if len(order) > 1 else None, 'row_tiles': row_tiles}

        if jobs:
            _run_blender(work / 'spec.json', jobs, resolution=(360, 420))
            items = []
            for race, info in sorted(ab_map.items()):
                png = out_dir / f'own_{race}.png'
                labels = ['OPTION A', 'OPTION B'] if info['B'] else ['OPTION A']
                _stitch_ab_sheet(f'{set_name} / {race}', labels, info['row_tiles'], VIEWS_4, png)
                items.append((race, png))

            _write_progress(out_dir, 'judging own shoes', f'{len(items)} races (Neon Medium)')
            preds = _judge_batches(items, OWN_SHOE_PROMPT, out_dir, 'own', [out_dir])
            for race, info in sorted(ab_map.items()):
                pr = preds.get(race)
                if not isinstance(pr, dict):
                    reason = 'Missing model prediction; manual review required'
                    needs_review.append({'race': race, 'reason': reason})
                    race_results[race] = {'action': 'flagged', 'reason': reason}
                    continue
                pick_ab = str(pr.get('pick', '')).strip().upper()
                quality = str(pr.get('quality', '')).strip().lower()
                valid_picks = ('A', 'B') if info['B'] else ('A',)
                if pick_ab not in valid_picks or quality not in ('good', 'minor_issue', 'malformed'):
                    reason = 'Missing or invalid model prediction; manual review required'
                    needs_review.append({'race': race, 'reason': reason})
                    race_results[race] = {'action': 'flagged', 'reason': reason}
                    continue
                chosen_join = info['B'] if pick_ab == 'B' else info['A']
                conf = str(pr.get('confidence', 'medium')).strip().lower()
                reason = str(pr.get('reason', ''))[:260]
                if quality == 'malformed':
                    needs_donor[race] = f'malformed own shoes: {reason}'
                else:
                    shoes_updates[race] = {'join': chosen_join, 'source': 'own'}
                    race_results[race] = {
                        'action': 'own',
                        'join': chosen_join,
                        'source': 'own',
                        'quality': quality,
                        'confidence': conf,
                        'reason': reason,
                    }

    # ---- Phase 2: Donor shoe picker + closed-loop verification ----
    donor_pick_info = None
    if needs_donor:
        _write_progress(out_dir, 'building donor catalog', f'{len(needs_donor)} races need donor shoes')
        donors, catalog_png = ensure_donor_catalog(root, exclude_set=set_name)
        if not donors or catalog_png is None:
            for race, why in sorted(needs_donor.items()):
                needs_review.append({'race': race, 'reason': f'No donor shoes available ({why})'})
                race_results[race] = {'action': 'flagged', 'reason': f'No donor shoes available ({why})'}
        else:
            # Render full-outfit context shot of one representative race
            ctx_race = None
            for pref_r in ('human_male', 'human_female', 'elf_male', 'elf_female', 'orc_male', 'dwarf_male'):
                if f'{pref_r}/outfit' in units:
                    ctx_race = pref_r
                    break
            if ctx_race is None:
                ctx_race = sorted(needs_donor)[0]
            ctx_mesh = compose_full_outfit_mesh(root, set_name, units[f'{ctx_race}/outfit'], ctx_race)
            ctx_png = out_dir / 'outfit_context.png'
            work_ctx = out_dir / '_work_ctx'
            work_ctx.mkdir(parents=True, exist_ok=True)
            if ctx_mesh is not None:
                V, F, M = ctx_mesh
                tgt, ortho, dist = _full_body_camera(V, 320, 480)
                npz = work_ctx / 'ctx.npz'
                np.savez(npz, v=V.astype(np.float32), f=F.astype(np.int32), mat=M.astype(np.int32))
                tiles = _make_tiles(tgt, ortho, dist, VIEWS_3_FULL, work_ctx / 'ctx', res=(320, 480))
                _run_blender(work_ctx / 'spec.json', [{'mesh': str(npz), 'tiles': tiles}], resolution=(320, 480))
                _stitch_ab_sheet(f'{_pretty(set_name)} ({ctx_race})', ['OUTFIT'], [[Path(t['out']) for t in tiles]], VIEWS_3_FULL, ctx_png, 320, 480)

            _write_progress(out_dir, 'picking donor style', f'{len(needs_donor)} races')
            donor_list_txt = '\n'.join(
                f"- {c['donor_id']}: {c['title']} ({'boot' if c['is_boot'] else 'low shoe/sandal'}, {'completed' if c['stage'] == 'completed' else 'judged'})"
                for c in donors
            )
            pick_prompt = DONOR_PICK_PROMPT.format(
                outfit_png=str(ctx_png),
                catalog_png=str(catalog_png),
                set_title=_pretty(set_name),
                donor_list=donor_list_txt,
                out_json=str(out_dir / 'donor_pick.json'),
            )
            donor_pick_info = _run_agy_json(pick_prompt, [out_dir, catalog_png.parent], out_dir / 'donor_pick.json')
            if not isinstance(donor_pick_info, dict):
                raise RuntimeError('Donor picker returned no JSON object')
            donor_ids = {str(c['donor_id']).strip().upper() for c in donors}
            prim_id = str(donor_pick_info.get('primary_donor') or '').strip().upper()
            if prim_id not in donor_ids:
                raise RuntimeError('Donor picker returned no valid primary_donor')
            back_id = str(donor_pick_info.get('backup_donor') or '').strip().upper()
            if back_id not in donor_ids or back_id == prim_id:
                back_id = None

            # Verify only the model-selected donors; do not substitute an unselected catalog entry.
            selected_donors = [c for c in donors if c['donor_id'] in {prim_id, back_id}]
            _write_progress(out_dir, 'verifying donor shoes', f'{len(needs_donor)} races ({prim_id})')
            prim_assign = {}
            for race in sorted(needs_donor):
                c = _pick_donor_for_race(selected_donors, [prim_id, back_id], race)
                if c is not None:
                    prim_assign[race] = c
                else:
                    needs_review.append({'race': race, 'reason': f'No published donor shoe for {race}'})
                    race_results[race] = {'action': 'flagged', 'reason': f'No published donor shoe for {race}'}

            v1 = _render_and_verify_donors(root, set_name, units, prim_assign, out_dir, 'donor_v1', rng)

            # Retry backup donor for any race Neon flagged 'try_backup'
            retry_assign = {}
            for race, res in v1.items():
                if res['verdict'] == 'try_backup' and back_id:
                    used_id = res['donor_id']
                    backup_candidates = [c for c in donors if c['donor_id'] == back_id and c['donor_id'] != used_id]
                    alt = _pick_donor_for_race(backup_candidates, [back_id], race)
                    if alt is not None:
                        retry_assign[race] = alt

            v2 = {}
            if retry_assign:
                _write_progress(out_dir, 'verifying backup donor', f'{len(retry_assign)} races ({back_id})')
                v2 = _render_and_verify_donors(root, set_name, units, retry_assign, out_dir, 'donor_v2', rng)

            for race in sorted(prim_assign):
                r1 = v1.get(race)
                r2 = v2.get(race)
                chosen = r2 if (r2 and r2['verdict'] == 'ok') else (r2 if (r2 and r1 and r1['verdict'] != 'ok') else r1)
                if not chosen:
                    needs_review.append({'race': race, 'reason': 'Donor render failed'})
                    race_results[race] = {'action': 'flagged', 'reason': 'Donor render failed'}
                    continue
                shoes_updates[race] = {'join': chosen['join'], 'source': f"set:{chosen['donor_set']}"}
                flagged = chosen['verdict'] != 'ok'
                if flagged:
                    needs_review.append({'race': race, 'reason': f"Donor {chosen['donor_set']} still had issues: {chosen['reason']}"})
                race_results[race] = {
                    'action': 'donor',
                    'join': chosen['join'],
                    'source': f"set:{chosen['donor_set']}",
                    'why_donor': needs_donor[race],
                    'verdict': chosen['verdict'],
                    'reason': chosen['reason'],
                }

    return {
        'kind': 'outfit',
        'shoes': shoes_updates,
        'applied_races': sorted(shoes_updates.keys()),
        'skipped_user_races': sorted(skipped_user),
        'needs_manual_review': needs_review,
        'donor_pick': donor_pick_info,
        'races': race_results,
    }


# ---------------------------------------------------------------------------------------------------- Armour judging

def judge_armour(root: Path, set_name: str, pv2: dict, out_dir: Path) -> dict:
    units = (pv2.get('lod_approval') or {}).get('units') or {}
    races = sorted({k.split('/')[0] for k in units if k.endswith('/right_gauntlet_boot') and not k.startswith('gnome_female/')})
    if not races:
        return {'kind': 'armour', 'shoes': {}, 'applied_races': [], 'skipped_user_races': [], 'needs_manual_review': [], 'races': {}}

    _write_progress(out_dir, 'rendering armour boots', f'{len(races)} races')
    work = out_dir / '_work_armour'
    work.mkdir(parents=True, exist_ok=True)
    jobs = []
    meta = {}
    for race in races:
        mesh = compose_armour_boot_mesh(root, set_name, units, race, stitch='strip')
        if mesh is None:
            continue
        V, F, M = mesh
        tgt, ortho, dist = _lower_leg_camera([mesh], 360, 420)
        npz = work / f'{race}.npz'
        np.savez(npz, v=V.astype(np.float32), f=F.astype(np.int32), mat=M.astype(np.int32))
        tiles = _make_tiles(tgt, ortho, dist, VIEWS_4, work / race)
        jobs.append({'mesh': str(npz), 'tiles': tiles})
        meta[race] = [Path(t['out']) for t in tiles]

    if not jobs:
        return {'kind': 'armour', 'shoes': {}, 'applied_races': [], 'skipped_user_races': [], 'needs_manual_review': [], 'races': {}}

    _run_blender(work / 'spec.json', jobs, resolution=(360, 420))
    items = []
    for race, tpaths in sorted(meta.items()):
        png = out_dir / f'boots_{race}.png'
        _stitch_ab_sheet(f'{set_name} / {race} (armour boots)', ['BOOTS'], [tpaths], VIEWS_4, png)
        items.append((race, png))

    _write_progress(out_dir, 'judging armour boots', f'{len(items)} races (Neon Medium)')
    preds = _judge_batches(items, ARMOUR_BOOT_PROMPT, out_dir, 'armour', [out_dir])

    race_results = {}
    needs_review = []
    for race in sorted(meta):
        pr = preds.get(race)
        if not isinstance(pr, dict) or str(pr.get('quality', '')).strip().lower() not in ('good', 'minor_issue', 'malformed'):
            reason = 'Missing or invalid model prediction; manual review required'
            needs_review.append({'race': race, 'reason': reason})
            race_results[race] = {'action': 'flagged', 'reason': reason}
            continue
        q = str(pr['quality']).strip().lower()
        reason = str(pr.get('reason', ''))[:260]
        if q == 'malformed':
            needs_review.append({'race': race, 'reason': reason})
        race_results[race] = {
            'action': 'flagged' if q == 'malformed' else 'armour_ok',
            'quality': q,
            'reason': reason,
        }
    return {
        'kind': 'armour',
        'shoes': {},
        'applied_races': [],
        'skipped_user_races': [],
        'needs_manual_review': needs_review,
        'races': race_results,
    }


# ---------------------------------------------------------------------------------------------------- Apply & CLI

def _apply_result(root: Path, set_name: str, payload: dict) -> dict:
    import actions
    return actions.apply_aligned_judge(root, set_name, payload)


def run_set(root: Path, set_name: str, force: bool = False, dry_run: bool = False) -> dict:
    root = Path(root).resolve()
    t0 = time.monotonic()
    pv2_p = root / 'models' / set_name / 'pipeline_v2.json'
    if not pv2_p.is_file():
        raise RuntimeError(f'No pipeline_v2.json for {set_name}')
    pv2 = json.loads(pv2_p.read_text(encoding='utf-8-sig'))
    la = pv2.get('lod_approval')
    if not isinstance(la, dict) or not isinstance(la.get('units'), dict):
        raise RuntimeError(f'{set_name} is not approved in 3D')
    if pv2.get('aligned_approval'):
        raise RuntimeError(f'{set_name} is already approved in Aligned (Completed)')

    units = la['units']
    kind = 'outfit' if any(k.endswith('/outfit') for k in units) else 'armour'
    out_dir = root / '.codex_jobs' / 'aligned_judge' / set_name
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_progress(out_dir, 'starting', f'{kind}')

    result = judge_outfit(root, set_name, pv2, out_dir, force=force) if kind == 'outfit' else judge_armour(root, set_name, pv2, out_dir)
    result['set'] = set_name
    result['model'] = MODEL_NAME
    result['effort'] = EFFORT
    result['at'] = _now_iso()
    result['seconds'] = round(time.monotonic() - t0, 1)

    if not dry_run:
        _write_progress(out_dir, 'applying', f"{len(result['shoes'])} shoe updates, {len(result['needs_manual_review'])} flagged")
        applied = _apply_result(root, set_name, result)
        result['applied'] = applied

    _write_json_atomic(out_dir / 'summary.json', result)
    _write_progress(out_dir, 'done', f"{result['seconds']}s")
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('set_name')
    ap.add_argument('--root', default=str(REPO))
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    try:
        res = run_set(Path(args.root), args.set_name, force=args.force, dry_run=args.dry_run)
        verdict = {
            'status': 'ok',
            'set': args.set_name,
            'kind': res['kind'],
            'applied_races': len(res.get('applied_races') or []),
            'needs_manual_review': len(res.get('needs_manual_review') or []),
            'seconds': res['seconds'],
        }
        print(json.dumps(verdict))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({'status': 'failed', 'set': args.set_name, 'error': f'{type(exc).__name__}: {exc}'[:400]}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
