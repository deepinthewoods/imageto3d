"""Stage 1 (Auto 0.4C vs 0.2C LOD Selection) + Stage 2 (Dedicated Yellow Decorative Refinement)
for 3D sets (user request 2026-12-16).

Uses Blender Workbench + High-poly Texture + Gemini 4 Neon (Medium):
  * Stage 1 (`--pick-lod`): For each module kind of an unapproved 3D set, checks yellow (`tertiary`)
    decorative detail. Fast-paths to `0p4c` when there is no significant yellow detail; otherwise
    renders 3-row [High-poly Texture | 0p4c | 0p2c] yellow-zoom sheets for 2 representative races
    and lets Neon Medium pick `0p4c` vs `0p2c` (saving `chosen_lod.json` via `/api/v2/lod` only for
    units that don't already have a saved LOD pick, unless `--force-lod`).
  * Stage 2 (`--yellow`, default on): For each live reduced unit at its selected LOD (skipping units
    with knife cuts or locked sets), generates high-recall `+YELLOW` (missing stud/button/clasp dome
    sides) and `-BLEED` (flat clothing-side yellow spill) patches, renders `[Texture | Current | Proposed]`
    close-up contact sheets, lets Neon Medium accept/reject each patch in parallel across units, and
    posts accepted edits through `/api/v2/label_edits` (with Before/After visual renders saved).

CLI:
    python -X utf8 tools/tripo_pipeline/label_review/yellow_review.py <set> [--pick-lod] [--force-lod] [--no-yellow] [--apply] [--app http://127.0.0.1:8765] [--workers 3]
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
for _p in (str(HERE), str(ROOT / 'tools' / 'preview'), str(ROOT / 'tools' / 'preview' / 'v2')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import apply as ap  # noqa: E402
import edge_cleanup as EC  # noqa: E402
import lips_reference as lr  # noqa: E402
from render import BLENDER, outlined  # noqa: E402
import studs as ST  # noqa: E402

RB = HERE / 'render_blender.py'
COLOUR_LOD_PY = ROOT / 'tools' / 'tripo_pipeline' / 'colour_lod.py'
MODEL_NAME = 'gemini-4-neon-medium'
EFFORT = 'medium'
AGY_TIMEOUT_S = 300
ROLES = ['base', 'primary', 'secondary', 'tertiary', 'accent']
HEX = ['E61923', '19D228', '1E41EB', 'F5DC14', 'E119DC']
COLORS = [[int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)] for h in HEX]


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _tb(p):
    p = np.asarray(p, float)
    return np.stack([p[..., 0], -p[..., 2], p[..., 1]], -1)


def _find_source_glb(mdir: Path) -> Path | None:
    for name in ('source.glb', 'model_aligned.glb', 'model.glb', 'tripo.glb'):
        p = mdir / name
        if p.is_file():
            return p
    return None


def _run_neon_json(prompt: str, add_dirs: list[Path], out_json: Path) -> dict:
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
        cmd += ['--add-dir', str(Path(d).resolve())]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=AGY_TIMEOUT_S)
    if out_json.is_file():
        return json.loads(out_json.read_text(encoding='utf-8-sig'))
    txt = (proc.stdout or '').strip()
    s, e = txt.find('{'), txt.rfind('}')
    if s >= 0 and e > s:
        parsed = json.loads(txt[s:e + 1])
        out_json.write_text(json.dumps(parsed, indent=2), encoding='utf-8')
        return parsed
    raise RuntimeError(f'Neon Medium produced no JSON (rc={proc.returncode}): {(proc.stderr or proc.stdout)[-800:]}')


def _get_item(set_name: str, app_url: str) -> dict:
    q = urllib.parse.urlencode({'id': f'set:{set_name}'})
    with urllib.request.urlopen(f'{app_url.rstrip("/")}/api/v2/item?{q}', timeout=60) as r:
        return json.loads(r.read().decode('utf-8'))


def _post_json(path: str, body: dict, app_url: str) -> dict:
    app = app_url.rstrip('/')
    req = urllib.request.Request(
        f'{app}{path}',
        data=json.dumps(body).encode('utf-8'),
        method='POST',
        headers={'Content-Type': 'application/json', 'X-Token': ap.app_token(app), 'Origin': app},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'POST {path} refused ({e.code}): {e.read().decode("utf-8", "replace")[:500]}') from None


# ---------------------------------------------------------------------------------------------------- Stage 1: Auto 0p4c vs 0p2c LOD Picker

def _is_new_clod(red: Path, lv: str) -> bool:
    """True when `lv` exists in `red` AND was built with the NEW smooth attr_qem + Stage-2 cleanup method
    (matches catalog.py:2772 per-level check: not legacy `sections`)."""
    if not (red / f'lod_error_{lv}.glb').is_file():
        return False
    cl_p = red / 'colour_lods.json'
    if not cl_p.is_file():
        return False
    try:
        cl = json.loads(cl_p.read_text(encoding='utf-8-sig'))
        entry = (cl.get('levels') or {}).get(lv)
        if not isinstance(entry, dict) or not entry:
            return False
        if entry.get('simplify_mode') == 'sections' or (isinstance(entry.get('sections'), dict) and entry['sections']):
            return False
        return True
    except Exception:
        return False


def _ensure_new_clod(mdir: Path, lv: str) -> bool:
    """Rebuild `lv` with colour_lod.py (NEW smooth attr_qem + Stage-2 cleanup) if missing or built with legacy `sections`."""
    if _is_new_clod(mdir / 'reduced', lv):
        return True
    r = subprocess.run(
        [sys.executable, '-X', 'utf8', str(COLOUR_LOD_PY), str(mdir), '--levels', lv, '--force'],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600,
    )
    return r.returncode == 0 and _is_new_clod(mdir / 'reduced', lv)


def _yellow_metrics_4c(red: Path) -> tuple[float, float]:
    """Return (tert_area_share, lost_trim_share) from lod_error_0p4c_colors.npz."""
    npz_p = red / 'lod_error_0p4c_colors.npz'
    if not npz_p.is_file():
        return 0.0, 0.0
    try:
        z = np.load(npz_p, allow_pickle=False)
        fa = z['face_area'].astype(np.float64)
        mid = z['material_id'].astype(np.int64)
        tot = max(float(fa.sum()), 1e-20)
        tert = float(fa[mid == 3].sum() / tot)
        lost = 0.0
        if 'face_role_vote_share' in z.files:
            vs = z['face_role_vote_share'].astype(np.float64)
            if vs.ndim == 2 and vs.shape[1] > 3 and len(vs) == len(fa):
                lost = float((fa[mid != 3] * vs[mid != 3, 3]).sum() / tot)
        return tert, lost
    except Exception:
        return 0.0, 0.0


def _render_lod_sheet(mdir: Path, sid: str, race: str, mod: str, work: Path) -> Path | None:
    red = mdir / 'reduced'
    src_glb = _find_source_glb(mdir)
    rows_imgs = []
    for lv in ('0p4c', '0p2c'):
        glb = red / f'lod_error_{lv}.glb'
        if not glb.is_file():
            return None
        v, f, orig = lr.read_glb(glb)
        lab = list(orig)
        ed_p = red / 'label_edits' / f'lod_{lv}.json'
        if ed_p.is_file():
            try:
                ed = json.loads(ed_p.read_text(encoding='utf-8-sig'))
                for k, r in (ed.get('faces') or {}).items():
                    ki = int(k)
                    if 0 <= ki < len(lab) and r in ROLES:
                        lab[ki] = r
            except Exception:
                pass
        VB = _tb(v)
        H = max(float(np.ptp(VB[:, 2])), 0.1)
        c_all = 0.5 * (VB.min(0) + VB.max(0))
        C = VB[f].mean(1)
        ymask = np.array([r == 'tertiary' for r in lab])
        if ymask.any():
            yc = np.median(C[ymask], axis=0)
            yspan = min(max(float(np.percentile(np.linalg.norm(C[ymask] - yc, axis=1), 90)) * 2.2, 0.25 * H), 0.55 * H)
        else:
            yc = c_all + np.array([0, 0, 0.1 * H])
            yspan = 0.45 * H

        npz = work / f'{race}_{mod}_{lv}.npz'
        np.savez(npz, v=VB.astype(np.float32), f=f.astype(np.int32), mat=np.array([ROLES.index(r) for r in lab], dtype=np.int32))
        cam_specs = [
            ('front_zoom', yc, [0, 1, 0], yspan),
            ('back_zoom',  yc, [0, -1, 0], yspan),
            ('front_full', c_all, [0, 1, 0], H * 1.05),
            ('back_full',  c_all, [0, -1, 0], H * 1.05),
        ]
        styles = ['texture', 'labels'] if (lv == '0p4c' and src_glb is not None) else ['labels']
        tiles = []
        for st in styles:
            for nm, tgt, d, ortho in cam_specs:
                d = np.asarray(d, float); d /= np.linalg.norm(d)
                tiles.append({
                    'out': str((work / f'{race}_{mod}_{lv}_{st}_{nm}.png').resolve()),
                    'loc': (tgt - d * 2.5 * H).tolist(),
                    'dir': d.tolist(),
                    'up': [0, 0, 1],
                    'ortho': float(ortho),
                    'clip_start': 0.05,
                    'clip_end': float(6 * H),
                    'wire': (st == 'labels'),
                    **({'style': 'texture'} if st == 'texture' else {}),
                })
        sp = work / f'spec_{race}_{mod}_{lv}.json'
        sp.write_text(json.dumps({
            'mesh': str(npz.resolve()),
            'colors': COLORS,
            'dim': 0.6,
            'resolution': [360, 400],
            'wire_thickness': H * 0.00055,
            'source_glb': str(src_glb.resolve()) if (lv == '0p4c' and src_glb) else None,
            'tiles': tiles,
        }), encoding='utf-8')
        r = subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RB), '--', str(sp)], capture_output=True, text=True)
        if 'RENDER_DONE' not in r.stdout:
            raise RuntimeError(f'Blender LOD sheet render failed: {(r.stderr or r.stdout)[-800:]}')
        if lv == '0p4c' and src_glb:
            rows_imgs.append(('TEXTURE (source)', [work / f'{race}_{mod}_0p4c_texture_{nm}.png' for nm, *_ in cam_specs]))
        rows_imgs.append((f'{lv} ({len(f)} tris, {int(ymask.sum())} yel)', [work / f'{race}_{mod}_{lv}_labels_{nm}.png' for nm, *_ in cam_specs]))

    W, H_px = 360, 400
    lbl_w = 195
    im = Image.new('RGB', (lbl_w + 4 * W + 25, 32 + len(rows_imgs) * (H_px + 6)), (26, 28, 34))
    dr = ImageDraw.Draw(im)
    dr.text((10, 8), f'{sid} / {race} / {mod}', fill=(240, 240, 245))
    for ci, nm in enumerate(('Front Zoom', 'Back Zoom', 'Front Full', 'Back Full')):
        dr.text((lbl_w + ci * (W + 5) + 115, 8), nm, fill=(210, 220, 235))
    for ri, (rlbl, paths) in enumerate(rows_imgs):
        y = 32 + ri * (H_px + 6)
        dr.rectangle([4, y, lbl_w - 6, y + H_px], fill=(48, 56, 72))
        dr.text((10, y + H_px // 2 - 8), rlbl, fill=(255, 255, 255))
        for ci, p in enumerate(paths):
            if p.is_file():
                im.paste(Image.open(p), (lbl_w + ci * (W + 5), y))
    out_png = work / f'lod_{race}_{mod}.png'
    im.save(out_png)
    return out_png


def pick_lod_for_set(set_name: str, root: Path = ROOT, apply: bool = False, force_lod: bool = False,
                     app_url: str = ap.APP) -> dict:
    """Stage 1: Auto-pick `0p4c` vs `0p2c` per module based on yellow decorative detail."""
    t0 = time.monotonic()
    item = _get_item(set_name, app_url)
    if item.get('locked') or item.get('stage') != '3d':
        return {'status': 'skipped', 'reason': f"set stage={item.get('stage')}, locked={item.get('locked')}"}

    live = [u for u in (item.get('units') or []) if u.get('status') == 'reduced']
    by_mod: dict[str, list[dict]] = {}
    for u in live:
        by_mod.setdefault(u['module'], []).append(u)

    out_dir = Path(root).resolve() / '.codex_jobs' / 'label_review' / set_name / 'yellow_lod'
    out_dir.mkdir(parents=True, exist_ok=True)
    picks: dict[str, dict] = {}
    writes_applied: list[dict] = []

    for mod, ulist in sorted(by_mod.items()):
        # Collect all live units of this module and their module dirs
        mod_pairs = []
        for u in ulist:
            mdir = Path(root).resolve() / 'models' / (u.get('model_set') or set_name) / u['job'] / u['race'] / mod
            if (mdir / 'reduced').is_dir():
                mod_pairs.append((u, mdir))
        if not mod_pairs:
            picks[mod] = {'lod': '0p4c', 'source': 'fallback', 'reason': 'no reduced folder'}
            continue

        # Pick 2 representative races (prefer human_male + human_female)
        pref = ('human_male', 'human_female', 'elf_male', 'elf_female', 'dwarf_male', 'orc_male')
        by_r = {u['race']: (u, mdir) for u, mdir in mod_pairs}
        chosen_reps = [by_r[r] for r in pref if r in by_r][:2]
        for pair in mod_pairs:
            if pair not in chosen_reps and len(chosen_reps) < 2:
                chosen_reps.append(pair)

        # Ensure representative races have NEW smooth+cleanup 0p4c first
        for _, mdir in chosen_reps:
            _ensure_new_clod(mdir, '0p4c')

        # Fast-path: check yellow area & lost trim across the module
        max_tert = max_lost = 0.0
        for _, mdir in mod_pairs:
            t_s, l_s = _yellow_metrics_4c(mdir / 'reduced')
            max_tert = max(max_tert, t_s)
            max_lost = max(max_lost, l_s)
        if max_tert < 0.0025 and max_lost < 0.0010:
            picks[mod] = {'lod': '0p4c', 'source': 'fast_path', 'confidence': 'high',
                          'reason': f'minimal yellow detail ({100*max_tert:.2f}% area, {100*max_lost:.2f}% lost trim) -> 0p4c'}
        else:
            # Ensure representative races ALSO have NEW smooth+cleanup 0p2c (never compare against legacy `sections` 0p2c!)
            rebuilt_reps = []
            for u, mdir in chosen_reps:
                was_new = _is_new_clod(mdir / 'reduced', '0p2c')
                ok_2c = _ensure_new_clod(mdir, '0p2c')
                if ok_2c and not was_new:
                    rebuilt_reps.append(u['race'])
            sheet_paths = []
            for u, mdir in chosen_reps:
                if _is_new_clod(mdir / 'reduced', '0p4c') and _is_new_clod(mdir / 'reduced', '0p2c'):
                    sh = _render_lod_sheet(mdir, set_name, u['race'], mod, out_dir)
                    if sh:
                        sheet_paths.append((u['race'], sh))
            if not sheet_paths:
                picks[mod] = {'lod': '0p4c', 'source': 'fallback', 'reason': 'could not build new 0p2c for comparison'}
            else:
                files_str = '\n'.join(f'- {r}: {p}' for r, p in sheet_paths)
                out_json = out_dir / f'lod_pick_{mod}.json'
                prompt = f"""You are selecting the optimal colour-guided LOD (`0p4c` vs `0p2c`, BOTH built with smooth attr-QEM + Stage-2 cleanup) for a 3D RPG character module (`{set_name} / {mod}`).
Each PNG shows 3 rows for one race:
  Row 1: High-poly TEXTURE (ground truth of yellow/gold decorative buttons, studs, orbs, trim)
  Row 2: `0p4c` (coarser, lower-poly — preferred whenever yellow decorative bits still hold clean shape!)
  Row 3: `0p2c` (finer — ONLY use when `0p4c` visibly degrades/collapses the yellow decorative bits!)

Artist rule:
- Prefer `"0p4c"` when clothing is low-detail and the yellow buttons/studs/trim already read cleanly as distinct shapes at `0p4c`.
- Pick `"0p2c"` when small yellow buttons, studs, clasps, or orbs collapse into jagged 2-4 triangle slivers, half-disappear, or bleed heavily into cloth at `0p4c`, AND `0p2c` clearly restores clean rounded shapes.

Use read_file to inspect EVERY PNG below:
{files_str}

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "lod": "0p4c" | "0p2c",
  "confidence": "high" | "medium",
  "reason": "One concise sentence comparing 0p4c vs 0p2c yellow detail preservation."
}}
"""
                res = _run_neon_json(prompt, [out_dir], out_json)
                lod_choice = res.get('lod') if res.get('lod') in ('0p4c', '0p2c') else '0p4c'
                picks[mod] = {
                    'lod': lod_choice,
                    'source': 'neon_medium',
                    'confidence': str(res.get('confidence', 'medium')),
                    'reason': str(res.get('reason', ''))[:300],
                    'rebuilt_reps_0p2c': rebuilt_reps,
                    'sheets': [str(p) for _, p in sheet_paths],
                }

        # Ensure EVERY live unit of this module has the NEW smooth+cleanup version of `chosen_lv` before applying!
        if apply:
            chosen_lv = picks[mod]['lod']
            need_build = [(u, mdir) for u, mdir in mod_pairs if not _is_new_clod(mdir / 'reduced', chosen_lv)]
            if need_build:
                with ThreadPoolExecutor(max_workers=min(3, len(need_build))) as ex:
                    list(ex.map(lambda pair: _ensure_new_clod(pair[1], chosen_lv), need_build))
            rev = item['rev']
            for u, mdir in mod_pairs:
                if not _is_new_clod(mdir / 'reduced', chosen_lv):
                    continue
                if u.get('lod_saved') and not force_lod:
                    continue
                if u.get('lod') == chosen_lv and u.get('lod_saved'):
                    continue
                resp = _post_json('/api/v2/lod', {
                    'id': f'set:{set_name}',
                    'race': u['race'],
                    'module': mod,
                    'job': u['job'],
                    'lod': chosen_lv,
                    'rev': rev,
                }, app_url)
                if isinstance(resp.get('rev'), int):
                    rev = resp['rev']
                    item['rev'] = rev
                writes_applied.append({'race': u['race'], 'module': mod, 'lod': chosen_lv})

    summary = {
        'set': set_name,
        'at': _now_iso(),
        'model': MODEL_NAME,
        'applied': bool(apply),
        'picks': picks,
        'writes': writes_applied,
        'seconds': round(time.monotonic() - t0, 1),
    }
    (out_dir.parent / 'yellow_lod_pick.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    return summary


# ---------------------------------------------------------------------------------------------------- Stage 2: Yellow Patch Refinement

def build_yellow_patches(v, f, cur_labels, npz_path: Path | None):
    """High-recall candidate generator for Stage 2:
      * ADD (`non-yellow -> tertiary`): missing stud/button/clasp dome faces & border faces with strong yellow vote
      * REMOVE (`tertiary -> cloth`): flat/concave cloth-side bleed triangles around yellow bits
    """
    n = len(f)
    g = ST.geometry(v, f)
    h = max(g['h'], 1e-6)
    cur_y = np.array([r == 'tertiary' for r in cur_labels], dtype=bool)
    if not cur_y.any():
        return [], g

    y_vote = np.zeros(n, dtype=np.float64)
    has_vote = False
    if npz_path and npz_path.is_file():
        try:
            z = np.load(npz_path, allow_pickle=False)
            if 'face_role_vote_share' in z.files:
                vs = z['face_role_vote_share'].astype(np.float64)
                if vs.ndim == 2 and vs.shape[1] > 3 and len(vs) == n:
                    y_vote = vs[:, 3]
                    has_vote = True
        except Exception:
            pass

    add_faces: dict[int, str] = {}
    for sd in ST.detect(v, f, list(cur_labels)):
        for fi, r in sd['change'].items():
            if r == 'tertiary' and cur_labels[fi] not in ('tertiary', 'accent', 'remove'):
                add_faces[int(fi)] = 'stud_dome'

    small = (g['max_edge'] / h) <= 0.033
    for i in range(n):
        if cur_y[i] or cur_labels[i] in ('accent', 'remove'):
            continue
        nbs = g['nb'][i]
        if not nbs:
            continue
        y_nbs = [(j, s, ln) for j, s, ln in nbs if cur_y[j]]
        nb_areas = [g['area'][j] for j, _, _ in nbs]
        area_rat = float(g['area'][i] / max(float(np.median(nb_areas)), 1e-12))
        if not y_nbs:
            if has_vote and y_vote[i] >= 0.42 and small[i] and area_rat <= 2.0:
                add_faces.setdefault(i, 'high_y_vote')
            continue
        max_sy = max(s for _, s, _ in y_nbs)
        c_nbs = [(j, s, ln) for j, s, ln in nbs if not cur_y[j]]
        min_sc = min((s for _, s, _ in c_nbs), default=0.0)
        if small[i] and max_sy >= 12.0 and (min_sc <= -18.0 or len(y_nbs) >= 2):
            add_faces.setdefault(i, 'dome_side')
        elif has_vote and y_vote[i] >= 0.32 and small[i] and max_sy >= -10.0 and area_rat <= 2.0:
            add_faces.setdefault(i, 'y_vote_border')

    rem_faces: dict[int, tuple[str, str]] = {}
    for i in range(n):
        if not cur_y[i]:
            continue
        nbs = g['nb'][i]
        c_nbs = [(j, s, ln) for j, s, ln in nbs if not cur_y[j] and cur_labels[j] != 'remove']
        if not c_nbs:
            continue
        y_nbs = [(j, s, ln) for j, s, ln in nbs if cur_y[j]]
        max_sy = max((s for _, s, _ in y_nbs), default=-90.0)
        mean_s = float(np.mean([s for _, s, _ in nbs])) if nbs else 0.0
        smooth_c = [t for t in c_nbs if abs(t[1]) < 24.0]
        if not smooth_c:
            continue
        best_c = max(smooth_c, key=lambda t: t[2])
        target_role = cur_labels[best_c[0]]
        if target_role in ('tertiary', 'remove'):
            continue
        edge_h = float(g['max_edge'][i] / h)
        is_bleed = False
        why = ''
        if len(y_nbs) == 0:
            is_bleed, why = True, 'isolated_yellow'
        elif max_sy < 8.0 and (len(y_nbs) == 1 or mean_s < 5.0):
            is_bleed, why = True, 'flat_cloth_bleed'
        elif edge_h >= 0.024 and mean_s < 12.0 and len(y_nbs) <= 1:
            is_bleed, why = True, 'oversized_bleed'
        elif has_vote and y_vote[i] < 0.40 and mean_s < 15.0:
            is_bleed, why = True, 'low_y_vote_bleed'
        if is_bleed:
            rem_faces[i] = (target_role, why)

    def group_faces(face_dict, kind):
        seen = set()
        patches = []
        keys_sorted = sorted(face_dict)
        for s0 in keys_sorted:
            if s0 in seen:
                continue
            st = [s0]; seen.add(s0); comp = []
            while st:
                cur = st.pop(); comp.append(cur)
                for j, _, _ in g['nb'][cur]:
                    if j in face_dict and j not in seen:
                        seen.add(j); st.append(j)
                for k in keys_sorted:
                    if k not in seen and np.linalg.norm(g['c'][k] - g['c'][cur]) < 0.030 * h:
                        seen.add(k); st.append(k)
            if kind == 'add':
                to_role = 'tertiary'
                whys = sorted(set(face_dict[x] for x in comp))
            else:
                roles_c = Counter(face_dict[x][0] for x in comp)
                to_role = roles_c.most_common(1)[0][0]
                whys = sorted(set(face_dict[x][1] for x in comp))
            patches.append({
                'kind': kind,
                'faces': sorted(comp),
                'to_role': to_role,
                'why': ','.join(whys),
                'center': g['c'][comp].mean(0),
            })
        return patches

    patches = group_faces(add_faces, 'add') + group_faces(rem_faces, 'remove')
    patches.sort(key=lambda p: (-p['center'][2], p['center'][0]))
    for idx, p in enumerate(patches, 1):
        p['id'] = f'P{idx:02d}'
    return patches, g


def _review_one_unit(set_name: str, u: dict, root: Path, app_url: str, apply: bool,
                     lod_override: str | None = None, preserve_existing: bool = False) -> dict:
    """Run Stage 2 yellow patch review on one reduced unit."""
    t0 = time.monotonic()
    race, mod, job = u['race'], u['module'], u['job']
    lv = lod_override or u['lod']
    mdir = Path(root).resolve() / 'models' / (u.get('model_set') or set_name) / job / race / mod
    red = mdir / 'reduced'
    glb = red / f'lod_error_{lv}.glb'
    if not glb.is_file():
        return {'race': race, 'module': mod, 'lod': lv, 'status': 'skipped', 'reason': f'{glb.name} missing'}

    cur_api = ap.app_edits({'set': set_name, 'app_set': set_name, 'race': race, 'module': mod, 'lod': lv}, app_url)
    if cur_api.get('locked'):
        return {'race': race, 'module': mod, 'lod': lv, 'status': 'skipped', 'reason': 'set locked'}
    rec = cur_api.get('edits') if isinstance(cur_api.get('edits'), dict) and 'error' not in cur_api.get('edits') else None
    if rec and rec.get('cuts'):
        return {'race': race, 'module': mod, 'lod': lv, 'status': 'skipped', 'reason': 'unit has knife cuts'}

    v, f, orig = lr.read_glb(glb)
    saved_faces = {int(k): str(val) for k, val in ((rec or {}).get('faces') or {}).items() if k.isdigit() and 0 <= int(k) < len(f)}
    cur = list(orig)
    for fi, r in saved_faces.items():
        if r in ROLES or r == 'remove':
            cur[fi] = r

    # Step 2A (2026-12-16): Deterministic slam-dunk raised-section side-wall, thin-sliver & smooth-tooth cleanup
    adj, area, aspect, h_mesh, cent_mesh = EC.build_mesh_graph(v, f)
    frozen_set = set(saved_faces) if preserve_existing else set()
    cur_auto, auto_edge_reasons = EC.clean_cloth_edges(cur, adj, area, aspect, h_mesh, frozen=frozen_set)

    # Step 2B: Build visual candidate patches on top of `cur_auto` (yellow studs/bleed + softer cloth borders)
    npz_c = red / f'lod_error_{lv}_colors.npz'
    yellow_patches, _ = build_yellow_patches(v, f, cur_auto, npz_c)
    edge_patches = EC.propose_border_edge_patches(
        v, f, cur_auto, adj, area, aspect, h_mesh, cent_mesh, npz_c, frozen=frozen_set, max_patches=18
    )
    patches = yellow_patches + edge_patches
    if preserve_existing:
        patches = [p for p in patches if any(fi not in saved_faces for fi in p['faces'])]
    for idx, p in enumerate(patches, 1):
        p['id'] = f'P{idx:02d}'

    if not patches and not auto_edge_reasons:
        return {'race': race, 'module': mod, 'lod': lv, 'status': 'ok', 'candidates': 0, 'accepted': 0,
                'auto_edge_faces': 0, 'faces_changed': 0, 'seconds': round(time.monotonic() - t0, 1)}

    work = Path(root).resolve() / '.codex_jobs' / 'label_review' / set_name / 'yellow_stage' / f'{race}_{mod}_{lv}'
    work.mkdir(parents=True, exist_ok=True)
    src_glb = _find_source_glb(mdir)
    VB = _tb(v)
    H = max(float(np.ptp(VB[:, 2])), 0.1)
    CB = VB[f].mean(1)
    NB = np.cross(VB[f[:, 1]] - VB[f[:, 0]], VB[f[:, 2]] - VB[f[:, 0]])
    NB = NB / np.maximum(np.linalg.norm(NB, axis=1, keepdims=True), 1e-12)

    # `mesh.npz` stores `cur_auto` (used for patch close-up tiles), while `before_after` compares `cur` -> `after`!
    npz_mesh = work / 'mesh.npz'
    mat_auto = np.array([ROLES.index(r) if r in ROLES else 0 for r in cur_auto], dtype=np.int32)
    np.savez(npz_mesh, v=VB.astype(np.float32), f=f.astype(np.int32), mat=mat_auto)

    decs: dict = {}
    acc: list[dict] = []
    if patches:
        tiles = []
        for p in patches:
            pid = p['id']
            flist = p['faces']
            tgt = CB[flist].mean(0)
            nrm = NB[flist].mean(0)
            nl = np.linalg.norm(nrm)
            nrm = nrm / nl if nl > 1e-6 else np.array([0.0, -1.0, 0.0])
            d = -nrm
            rad = max(float(np.linalg.norm(VB[f[flist]].reshape(-1, 3) - tgt, axis=1).max()), 0.015 * H)
            ortho = max(rad * 6.0, 0.14 * H)
            loc = tgt - d * 2.2 * H
            base_t = {
                'loc': loc.tolist(),
                'dir': d.tolist(),
                'up': [0.0, 0.0, 1.0] if abs(d[2]) < 0.9 else [0.0, 1.0, 0.0],
                'ortho': float(ortho),
                'clip_start': float(2.2 * H - 0.35 * H),
                'clip_end': float(4.5 * H),
            }
            tiles.append(base_t | {'out': str((work / f'{pid}_tex.png').resolve()), 'style': 'texture', 'wire': False})
            tiles.append(base_t | {'out': str((work / f'{pid}_cur.png').resolve()), 'wire': True, 'mask_faces': flist})
            ov = [[fi, ROLES.index(p['to_role'])] for fi in flist]
            tiles.append(base_t | {'out': str((work / f'{pid}_prop.png').resolve()), 'wire': True, 'override': ov, 'mask_faces': flist})

        sp = work / 'spec.json'
        sp.write_text(json.dumps({
            'mesh': str(npz_mesh.resolve()),
            'colors': COLORS,
            'dim': 0.6,
            'resolution': [240, 240],
            'wire_thickness': H * 0.0005,
            'source_glb': str(src_glb.resolve()) if src_glb else None,
            'tiles': tiles,
        }), encoding='utf-8')
        r = subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RB), '--', str(sp)], capture_output=True, text=True)
        if 'RENDER_DONE' not in r.stdout:
            raise RuntimeError(f'Blender yellow/edge sheet render failed for {race}/{mod}: {(r.stderr or r.stdout)[-800:]}')

        W = 240
        strip_w = W * 3 + 12
        strip_h = W + 28
        sheet_paths = []
        for si in range(0, len(patches), 10):
            chunk = patches[si:si + 10]
            cols = 2 if len(chunk) > 1 else 1
            rows = (len(chunk) + cols - 1) // cols
            im = Image.new('RGB', (cols * (strip_w + 14) + 14, rows * (strip_h + 10) + 34), (24, 26, 32))
            dr = ImageDraw.Draw(im)
            dr.text((12, 8), f'{set_name} / {race} / {mod} ({lv}) — YELLOW & EDGE PATCH REVIEW [Texture | Current | Proposed]', fill=(235, 240, 250))
            for ci, p in enumerate(chunk):
                pid = p['id']
                r_i, c_i = divmod(ci, cols)
                x0 = 14 + c_i * (strip_w + 14)
                y0 = 34 + r_i * (strip_h + 10)
                if p['kind'] == 'add':
                    hdr_c = (46, 98, 60)
                    act = f"+YELLOW ({len(p['faces'])}f)"
                elif p['kind'] == 'remove':
                    hdr_c = (128, 62, 54)
                    act = f"-BLEED->{p['to_role']} ({len(p['faces'])}f)"
                else:
                    hdr_c = (42, 74, 132)
                    act = f"EDGE->{p['to_role']} ({len(p['faces'])}f)"
                dr.rectangle([x0, y0, x0 + strip_w, y0 + 24], fill=hdr_c)
                dr.text((x0 + 6, y0 + 6), f"{pid}: {act} [{p['why']}]  |  Texture / Current / Proposed", fill=(255, 255, 255))
                im.paste(Image.open(work / f'{pid}_tex.png'), (x0, y0 + 26))
                im.paste(outlined(work / f'{pid}_cur.png'), (x0 + W + 4, y0 + 26))
                im.paste(outlined(work / f'{pid}_prop.png'), (x0 + 2 * W + 8, y0 + 26))
            sh_p = work / f'yellow_sheet_{si // 10 + 1}.png'
            im.save(sh_p)
            sheet_paths.append(sh_p)

        files_str = '\n'.join(f'- {p}' for p in sheet_paths)
        patch_desc = '\n'.join(f"- {p['id']}: {p['kind']} -> {p['to_role']} ({len(p['faces'])} faces, {p['why']})" for p in patches)
        out_json = work / 'yellow_decisions.json'
        prompt = f"""You are a 3D game-asset QA judge doing a dedicated YELLOW (`tertiary`) & RAISED CLOTH-EDGE refinement pass.
Use read_file to inspect EVERY contact sheet below:
{files_str}

Each numbered cell (`P01`, `P02`, ...) shows 3 close-up tiles of the SAME region:
  1. Left: High-poly TEXTURE (ground truth of yellow/gold buttons/studs/trim AND raised cloth straps/panels/edges!)
  2. Middle: CURRENT low-poly role labels (candidate faces outlined in black/white!)
  3. Right: PROPOSED fix (`+YELLOW` completing a button/stud, `-BLEED->blue/green` removing yellow spill from flat cloth, or `EDGE->blue/green` fixing a raised strap/panel side wall, thin sliver, or jagged border!).

Patches to judge:
{patch_desc}

Decision rules:
- For `+YELLOW` patches: `"accept"` ONLY if the outlined faces clearly belong to a gold/yellow button, stud, buckle, or trim visible in the Left Texture tile; `"reject"` if any of those faces spill onto flat green/blue/red cloth or skin in the Texture!
- For `-BLEED` patches: `"accept"` if the outlined yellow faces clearly spill onto the flat green/blue clothing background (not part of the raised gold button/trim in the Left Texture); `"reject"` if those yellow faces actually belong to a real gold button/stud/belt/trim in the Texture!
- For `EDGE` patches (`primary <-> secondary`):
  * Artist rule: wherever there is a RAISED section (strap, panel, collar, cuff, trim), the ENTIRE raised section INCLUDING ITS SLOPED SIDE WALLS should be that colour, with a clean NON-JAGGED edge and NO thin wrong-colour slivers!
  * `"accept"` if the outlined faces are part of a raised section's side wall, a thin wrong-colour sliver, or a jagged notch that should match the proposed colour to make a clean straight border matching the Left Texture!
  * `"reject"` if flipping them would bleed across a true colour boundary or eat into a different garment section visible in the Left Texture!

Write ONLY valid JSON (no markdown fences) to `{out_json}` using write_file (Overwrite=true):
{{
  "P01": {{"decision": "accept" | "reject", "reason": "Concise 1-sentence reason comparing to Texture."}},
  ...
}}
"""
        decs = _run_neon_json(prompt, [work], out_json)
        acc = [p for p in patches if (decs.get(p['id']) or {}).get('decision') == 'accept']

    after = list(cur_auto)
    allowed_roles = set(cur_api.get('roles') or ROLES)
    for p in acc:
        if p['to_role'] not in allowed_roles:
            continue
        for fi in p['faces']:
            if preserve_existing and fi in saved_faces:
                continue
            if after[fi] != p['to_role'] and after[fi] != 'remove':
                after[fi] = p['to_role']
    changed_faces = sorted(i for i in range(len(after)) if after[i] != cur[i])

    # Render compact Before/After torso-zoom PNG for audit (comparing `cur` -> `after`!)
    npz_before = work / 'mesh_before.npz'
    mat_before = np.array([ROLES.index(r) if r in ROLES else 0 for r in cur], dtype=np.int32)
    np.savez(npz_before, v=VB.astype(np.float32), f=f.astype(np.int32), mat=mat_before)
    ymask = np.array([r == 'tertiary' for r in after])
    yc = np.median(CB[ymask], axis=0) if ymask.any() else 0.5 * (VB.min(0) + VB.max(0))
    yspan = min(max(float(np.percentile(np.linalg.norm(CB[ymask] - yc, axis=1), 90)) * 2.2, 0.28 * H), 0.62 * H) if ymask.any() else 0.55 * H
    ov_after = [[i, ROLES.index(after[i])] for i in changed_faces if after[i] in ROLES]
    ba_tiles = []
    for side_nm, dvec in (('front', [0, 1, 0]), ('back', [0, -1, 0])):
        d = np.array(dvec, float); d /= np.linalg.norm(d)
        bt = {'loc': (yc - d * 2.5 * H).tolist(), 'dir': d.tolist(), 'up': [0, 0, 1], 'ortho': float(yspan), 'clip_start': 0.05, 'clip_end': float(6 * H)}
        ba_tiles.append(bt | {'out': str((work / f'ba_{side_nm}_tex.png').resolve()), 'style': 'texture', 'wire': False})
        ba_tiles.append(bt | {'out': str((work / f'ba_{side_nm}_before.png').resolve()), 'wire': True})
        ba_tiles.append(bt | {'out': str((work / f'ba_{side_nm}_after.png').resolve()), 'wire': True, 'override': ov_after or None, 'mask_faces': changed_faces or None})
    sp2 = work / 'spec_ba.json'
    sp2.write_text(json.dumps({
        'mesh': str(npz_before.resolve()), 'colors': COLORS, 'dim': 0.6, 'resolution': [360, 400], 'wire_thickness': H * 0.0005,
        'source_glb': str(src_glb.resolve()) if src_glb else None, 'tiles': ba_tiles,
    }), encoding='utf-8')
    subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RB), '--', str(sp2)], capture_output=True, text=True)
    im = Image.new('RGB', (3 * 360 + 24, 2 * 400 + 44), (24, 26, 32))
    dr = ImageDraw.Draw(im)
    dr.text((12, 8), f'{set_name} / {race} / {mod} ({lv}) — auto_edge={len(auto_edge_reasons)}f, Neon={len(acc)}/{len(patches)} ({len(changed_faces)} total f)', fill=(235, 240, 250))
    for ci, lbl in enumerate(('Texture', 'Before Stage 2', 'After Stage 2 (Edge + Yellow)')):
        dr.text((12 + ci * 366 + 75, 24), lbl, fill=(210, 220, 235))
    for ri, side_nm in enumerate(('front', 'back')):
        y = 40 + ri * 404
        for ci, nm in enumerate(('tex', 'before', 'after')):
            pp = work / f'ba_{side_nm}_{nm}.png'
            if pp.is_file():
                im.paste(outlined(pp) if (nm == 'after' and changed_faces) else Image.open(pp), (6 + ci * 366, y))
    ba_png = work / 'before_after.png'
    im.save(ba_png)

    posted = False
    post_resp = None
    if apply and changed_faces:
        faces_out = {str(i): str(after[i]) for i in range(len(after)) if after[i] != orig[i]}
        body = {
            'id': f'set:{set_name}',
            'race': race,
            'module': mod,
            'lod': lv,
            'job': cur_api['job'],
            'source_sha256': cur_api['source_sha256'],
            'base_updated_at': (rec or {}).get('updated_at'),
            'faces': faces_out,
            'marks': list((rec or {}).get('marks') or []),
            'lips': list((rec or {}).get('lips') or []),
        }
        if (rec or {}).get('yellow_edges'):
            body['yellow_edges'] = rec['yellow_edges']
        post_resp = ap.post_edits(body, app_url)
        posted = True

    rec_out = {
        'race': race,
        'module': mod,
        'lod': lv,
        'status': 'ok',
        'auto_edge_faces': len(auto_edge_reasons),
        'candidates': len(patches),
        'yellow_candidates': len(yellow_patches),
        'edge_candidates': len(edge_patches),
        'accepted': len(acc),
        'yellow_accepted': sum(1 for p in acc if p['kind'] != 'edge'),
        'edge_accepted': sum(1 for p in acc if p['kind'] == 'edge'),
        'faces_changed': len(changed_faces),
        'posted': posted,
        'before_after': str(ba_png),
        'seconds': round(time.monotonic() - t0, 1),
    }
    (work / 'applied.json').write_text(json.dumps(rec_out | {'decisions': decs, 'response': post_resp}, indent=2), encoding='utf-8')
    return rec_out


def run_yellow_stage(set_name: str, root: Path = ROOT, apply: bool = False, lod_override: str | None = None,
                     app_url: str = ap.APP, max_workers: int = 3, preserve_existing: bool = False,
                     races: list[str] | None = None) -> dict:
    """Stage 2: Run dedicated yellow refinement across all live reduced units of `set_name` in parallel."""
    t0 = time.monotonic()
    item = _get_item(set_name, app_url)
    if item.get('locked') or item.get('stage') != '3d':
        return {'status': 'skipped', 'reason': f"set stage={item.get('stage')}, locked={item.get('locked')}"}

    live = [u for u in (item.get('units') or []) if u.get('status') == 'reduced']
    if races:
        rset = set(races)
        live = [u for u in live if u['race'] in rset]

    results = []
    failures = []
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(live) or 1))) as ex:
        futs = [(u, ex.submit(_review_one_unit, set_name, u, root, app_url, apply, lod_override, preserve_existing)) for u in live]
        for u, fut in futs:
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                failures.append({'race': u['race'], 'module': u['module'], 'error': f'{type(exc).__name__}: {exc}'})

    summary = {
        'set': set_name,
        'at': _now_iso(),
        'model': MODEL_NAME,
        'applied': bool(apply),
        'units': results,
        'failures': failures,
        'totals': {
            'units': len(results),
            'candidates': sum(int(r.get('candidates') or 0) for r in results),
            'accepted': sum(int(r.get('accepted') or 0) for r in results),
            'faces_changed': sum(int(r.get('faces_changed') or 0) for r in results),
            'posted': sum(1 for r in results if r.get('posted')),
            'failures': len(failures),
        },
        'seconds': round(time.monotonic() - t0, 1),
    }
    out_dir = Path(root).resolve() / '.codex_jobs' / 'label_review' / set_name / 'yellow_stage'
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    return summary


def main(argv=None) -> int:
    ap_cli = argparse.ArgumentParser(description=__doc__)
    ap_cli.add_argument('set')
    ap_cli.add_argument('--root', default=str(ROOT))
    ap_cli.add_argument('--app', default=ap.APP)
    ap_cli.add_argument('--pick-lod', action='store_true', help='Run Stage 1 automatic 0p4c vs 0p2c LOD selection first')
    ap_cli.add_argument('--force-lod', action='store_true', help='With --pick-lod, overwrite already-saved chosen_lod.json')
    ap_cli.add_argument('--no-yellow', action='store_true', help='Skip Stage 2 yellow patch refinement')
    ap_cli.add_argument('--lod', default=None, help='Override LOD for Stage 2')
    ap_cli.add_argument('--races', nargs='*', default=None)
    ap_cli.add_argument('--workers', type=int, default=3)
    ap_cli.add_argument('--preserve-existing', action='store_true', help='Never touch faces already in saved label_edits')
    ap_cli.add_argument('--apply', action='store_true')
    args = ap_cli.parse_args(argv)

    out = {'set': args.set}
    if args.pick_lod:
        out['lod_pick'] = pick_lod_for_set(args.set, Path(args.root), apply=args.apply, force_lod=args.force_lod, app_url=args.app)
    if not args.no_yellow:
        out['yellow_stage'] = run_yellow_stage(
            args.set, Path(args.root), apply=args.apply, lod_override=args.lod, app_url=args.app,
            max_workers=args.workers, preserve_existing=args.preserve_existing, races=args.races,
        )
    print(json.dumps(out))
    ys_fail = len((out.get('yellow_stage') or {}).get('failures') or [])
    return 1 if ys_fail else 0


if __name__ == '__main__':
    raise SystemExit(main())
