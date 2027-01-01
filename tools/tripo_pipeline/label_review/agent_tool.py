"""Phase-3 sandboxed interactive inspection & painting CLI for the Claude label-review agent.

Operates strictly inside a unit's work directory (`draft.json`) — NEVER touches `models/`, GLBs,
or user-edited faces (`user_locked`). Outputs `decisions_v2.json` for `apply.py` to POST through
the app's `/api/v2/label_edits` API.

Commands:
    init             Prepare work dir: load LOD, apply optional Mesh-GNN auto-edits, build atomic
                     crease-respecting micro-patches, render initial 3-panel sheets (flat|clay|texture).
    status           Compact JSON summary: set design, GNN auto-edits, top uncertain micro-patches, draft log.
    render_view      On-demand 3-panel render (flat|clay|texture) of any patch, face, body part, or camera
                     angle, optionally with numbered face IDs (`--label-faces`).
    paint_faces      Set exact face IDs to a role.
    paint_patch      Set all faces of a micro-patch to a role.
    flood_to_crease  Grow a role from seed face(s) across smooth edges, stopping at concave/sharp creases.
    revert_faces     Revert specific faces, a patch, or all GNN auto-edits back to GLB defaults.
    render_diff      Render before | after | clay verification sheets of every region modified in the draft.
    finalize         Validate draft and emit `decisions_v2.json`.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import common as C  # noqa: E402
from common import lr  # noqa: E402
import geo_prepass as GP  # noqa: E402
import render as RD  # noqa: E402
import studs as ST  # noqa: E402
import suspects as SU  # noqa: E402

DRAFT_FILE = 'draft.json'
DECISIONS_V2 = 'decisions_v2.json'
RB = HERE / 'render_blender.py'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _write_json(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp')
    tmp.write_text(json.dumps(data, indent=1) + '\n', encoding='utf-8')
    tmp.replace(path)


def _font(size: int):
    for name in ('arial.ttf', 'DejaVuSans.ttf', 'segoeui.ttf'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _load_draft(work: Path) -> tuple[dict, C.Lod, np.ndarray]:
    work = Path(work).resolve()
    draft = _read_json(work / DRAFT_FILE)
    lod = C.Lod(Path(draft['module_dir']), draft['lod'])
    lab = lod.orig.copy()
    for k, r in (draft.get('user_locked') or {}).items():
        if int(k) < lod.n and r != 'remove':
            lab[int(k)] = r
    for k, r in (draft.get('faces') or {}).items():
        if int(k) < lod.n:
            lab[int(k)] = r
    return draft, lod, lab


def _current_face_map(orig: np.ndarray, lab: np.ndarray, user_locked: dict[str, str]) -> dict[str, str]:
    """Only non-user-locked faces whose draft role differs from `orig`."""
    locked_ids = {int(k) for k in user_locked}
    return {str(i): str(lab[i]) for i in range(len(orig)) if i not in locked_ids and str(lab[i]) != str(orig[i])}


def _draw_face_labels(im: Image.Image, projected: list[list], max_labels: int = 80) -> Image.Image:
    """Draw readable numbered face-ID tags on a rendered tile without overlapping."""
    im = im.copy()
    dr = ImageDraw.Draw(im)
    f = _font(11)
    placed = []
    for fid, x, y in projected:
        if len(placed) >= max_labels:
            break
        if any(abs(x - px) < 24 and abs(y - py) < 13 for px, py in placed):
            continue
        txt = str(fid)
        tw = dr.textlength(txt, font=f)
        dr.rectangle([x - tw / 2 - 2, y - 6, x + tw / 2 + 2, y + 7], fill=(255, 255, 255), outline=(0, 0, 0))
        dr.text((x - tw / 2, y - 6), txt, fill=(0, 0, 0), font=f)
        placed.append((x, y))
    return im


def _clearance_classes(lod: C.Lod, lab: np.ndarray, geo: dict, module: str = 'body_armor',
                       lab_after_prior: np.ndarray | None = None) -> np.ndarray:
    """0=flush bare skin (slate-blue), 1=off-body shell >=15mm centroid (orange),
    2=perpendicular rim / inner-underside wall / armor-meets-body seam rim (cyan),
    3=prior raw-RGB garment (lime)."""
    n = lod.n
    cls = np.zeros(n, dtype=np.int32)
    d_cent = geo.get('d_base_centroid')
    if d_cent is None:
        d_cent = geo.get('d_base')
    d_ex = geo['d_base_excess']
    ndot_sm = geo.get('base_ndot_smooth')
    if ndot_sm is None:
        ndot_sm = geo['base_ndot']
    ax_dot = geo.get('limb_axis_dot')
    back_g = geo['back_ray_garment']
    rgb_r = geo['raw_rgb_role']
    rgb_w = geo['raw_rgb_weight']
    src = np.array([str(x) for x in lod.source], dtype=object)
    bp = np.array([str(x) for x in lod.body_part], dtype=object)
    # Use centroid signed distance >= 15mm (no vertex-max bleed onto flush border skin!)
    off_mask = (d_ex > 0.01) if d_cent is None else ((d_cent >= 0.015) | (d_ex > 0.01))
    cls[off_mask] = 1
    # Perpendicular-to-base or along-limb-axis or garment-backed inner walls -> cyan
    is_limb = np.isin(bp, list(GP.LIMB_PARTS))
    perp_mask = (ndot_sm <= 0.55) & (d_cent >= -0.005 if d_cent is not None else True)
    if ax_dot is not None:
        perp_mask = perp_mask | (is_limb & (ax_dot >= 0.65) & (ndot_sm <= 0.65))
    cls[perp_mask | back_g] = 2
    try:
        seam_lab = lab_after_prior if lab_after_prior is not None else lab
        seam_map = GP.detect_seam_rims(lod, seam_lab, geo, module=module)
        if seam_map:
            cls[list(seam_map)] = 2
    except Exception:
        pass
    prior_g = (lab == 'base') & (src == 'prior') & (rgb_r != 'base') & (rgb_r != 'none') & (rgb_w >= 0.40)
    cls[prior_g] = 3
    return cls


def _split_components_by_crease(lod: C.Lod, face_role: dict[int, str], crease_deg: float = 45.0, cap: int = 40,
                                concave_only: bool = True) -> list[tuple[list[int], str]]:
    """Group `face_role` into connected components of same target role across smooth/convex edges
    (splitting only at sharp concave creases when `concave_only=True`, so faceted low-poly hems stay whole)."""
    if not face_role:
        return []
    fset = set(face_role)
    adj = defaultdict(list)
    for (a, b), s in zip(lod.P, lod.S):
        ai, bi, sf = int(a), int(b), float(s)
        if ai in fset and bi in fset and face_role[ai] == face_role[bi]:
            blocked = (sf <= -crease_deg) if concave_only else (abs(sf) >= crease_deg)
            if not blocked:
                adj[ai].append(bi)
                adj[bi].append(ai)
    seen = set()
    comps = []
    for s0 in sorted(fset):
        if s0 in seen:
            continue
        q = deque([s0])
        seen.add(s0)
        comp = []
        while q:
            u = q.popleft()
            comp.append(u)
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        # Split oversized components cleanly into chunks of `cap` in BFS order
        tgt_r = face_role[s0]
        for k0 in range(0, len(comp), cap):
            comps.append((comp[k0:k0 + cap], tgt_r))
    comps.sort(key=lambda it: -len(it[0]))
    return comps


def _structured_patches(lod: C.Lod, lab: np.ndarray, geo: dict, module: str, set_design: dict | None,
                        locked_ids: set[int], p_scores: np.ndarray,
                        probs: np.ndarray | None = None,
                        roles_vocab: list[str] | None = None) -> tuple[list[dict], set[int]]:
    """Build coherent high-priority patches from geo_prepass (PRIOR_RGB, INSIDE_WALL, OFFBODY_SPILL,
    SKIRT_CAVITY, OFFBODY_SKIRT), studs.py, and Lips@100 so big connected errors stay whole instead
    of shattering into 8-face shards."""
    active_roles = set((set_design or {}).get('active_roles') or []) | {'base'}
    allowed_garment = ((active_roles if len(active_roles) > 1 else set(lod.roles)) & set(lod.roles)) - {'base'}
    pre = GP.propose_fixes(lod, lab, geo, module=module,
                           active_roles=active_roles if len(active_roles) > 1 else None,
                           locked=locked_ids)
    patches = []
    covered: set[int] = set()

    def _best_garment_role(fi: int, fallback: str = 'primary') -> str:
        if probs is not None and roles_vocab:
            best_r, best_p = None, -1.0
            for ci, rname in enumerate(roles_vocab):
                if rname in allowed_garment:
                    pv = float(probs[fi, ci])
                    if pv > best_p:
                        best_p, best_r = pv, str(rname)
            if best_r is not None:
                return best_r
        rr = str(geo['raw_rgb_role'][fi])
        if rr in allowed_garment and float(geo['raw_rgb_weight'][fi]) >= 0.45:
            return rr
        br = str(geo['back_ray_role'][fi])
        if geo['back_ray_garment'][fi] and br in allowed_garment and br not in ('tertiary', 'accent'):
            return br
        nb_votes = Counter()
        for nb, ln in lod.nb[fi]:
            rl = str(lab[nb])
            if rl in allowed_garment:
                nb_votes[rl] += float(ln)
        if nb_votes:
            return nb_votes.most_common(1)[0][0]
        return fallback if fallback in allowed_garment else (next(iter(sorted(allowed_garment)), 'primary'))

    def add_patch(fs: list[int], tgt_role: str, tag: str, base_score: float):
        fs = [int(i) for i in fs if int(i) not in covered and int(i) not in locked_ids and str(lab[int(i)]) != tgt_role]
        if not fs:
            return
        covered.update(fs)
        orig_role = Counter(str(lab[i]) for i in fs).most_common(1)[0][0]
        bp = Counter(str(lod.body_part[i]) for i in fs).most_common(1)[0][0]
        d_cent_arr = geo.get('d_base_centroid')
        d_med = float(np.median((d_cent_arr if d_cent_arr is not None else geo['d_base'])[fs])) * 1000.0
        nd_arr = geo.get('base_ndot_smooth')
        nd_med = float(np.median((nd_arr if nd_arr is not None else geo['base_ndot'])[fs]))
        ang_med = float(np.degrees(np.arccos(np.clip(nd_med, -1.0, 1.0))))
        ax_arr = geo.get('limb_axis_dot')
        ax_med = float(np.median(ax_arr[fs])) if ax_arr is not None else 0.0
        sc = max(base_score, float(np.max(p_scores[fs])) if len(fs) else base_score)
        reasons = [tag, f'd={d_med:+.0f}mm', f'ang={ang_med:.0f}deg']
        if ax_med >= 0.45:
            reasons.append(f'ax={ax_med:.2f}')
        if any(geo['back_ray_garment'][i] for i in fs):
            reasons.append('backed_by_garment')
        fs_arr = np.asarray(fs, dtype=np.int64)
        cent = lod.centroid[fs_arr].mean(0)
        nrm = lod.normal[fs_arr].mean(0)
        nlen = float(np.linalg.norm(nrm))
        nrm = (nrm / nlen) if nlen > 1e-9 else np.array([0.0, 0.0, 1.0])
        ext = float(np.linalg.norm(lod.centroid[fs_arr] - cent, axis=1).max()) if len(fs_arr) > 1 else float(lod.h * 0.015)
        patches.append({
            'patch': len(patches) + 1,
            'faces': sorted(fs),
            'n_faces': len(fs),
            'role': orig_role,
            'candidates': [tgt_role],
            'body_part': bp,
            'centroid': [float(x) for x in cent],
            'normal': [float(x) for x in nrm],
            'extent': max(ext, float(lod.h * 0.015)),
            'score_max': round(sc, 3),
            'score_mean': round(float(np.mean(p_scores[fs])), 3),
            'reasons': reasons,
            'source_tag': tag,
        })

    # 1. geo_prepass rules: PRIOR_RGB, INSIDE_WALL, OFFBODY_SPILL, SEAM_RIM, ENCLOSED_RED
    tag_map = [
        ('release_prior_rgb', 'PRIOR_RGB', 0.98, 60, 35.0),
        ('inside_surface_flood', 'INSIDE_WALL', 0.96, 80, 30.0),
        ('veto_offbody_skin', 'OFFBODY_SPILL', 0.95, 40, 35.0),
    ]
    for rkey, tag, bsc, cap, cdeg in tag_map:
        fids = pre['by_rule'].get(rkey) or []
        fmap = {int(i): str(pre['labels'][int(i)]) for i in fids if int(i) not in covered}
        for comp, tgt_r in _split_components_by_crease(lod, fmap, crease_deg=cdeg, cap=cap, concave_only=True):
            if len(comp) >= 2 or float(p_scores[comp[0]]) >= 0.45:
                add_patch(comp, tgt_r, tag, bsc)

    # 1b. Armor-meets-body perpendicular seam rims (run on pre['labels'] AFTER PRIOR_RGB / INSIDE_WALL
    # so perpendicular undersides right below red skirt hems and sleeve cuffs are caught immediately!)
    try:
        smap = GP.detect_seam_rims(lod, pre['labels'], geo, module=module, locked=locked_ids)
        smap = {k: v for k, v in smap.items() if k not in covered}
        for comp, tgt_r in _split_components_by_crease(lod, smap, crease_deg=35.0, cap=50, concave_only=True):
            if len(comp) >= 2:
                add_patch(comp, tgt_r, 'SEAM_RIM', 0.96)
    except Exception:
        pass

    # 1c. Enclosed red islands completely surrounded by garment (excluding sandals/anchors)
    try:
        open_sandals = bool(((set_design or {}).get('features') or {}).get('open_sandals', False))
        for isl in GP.find_enclosed_red_islands(lod, lab, geo, module=module, max_faces=20,
                                                locked=locked_ids, open_sandals=open_sandals):
            fs_i = [f for f in isl['faces'] if f not in covered]
            if fs_i:
                add_patch(fs_i, isl['major_role'], 'ENCLOSED_RED', 0.96)
    except Exception:
        pass

    # 1d & 1e. Outfit long-skirt coherent patches (cap=80): SKIRT_CAVITY (covered under-skirt /
    # inner-skirt / crotch cavities) and OFFBODY_SKIRT (floating skirt drapery / hems where GNN
    # predicts garment). Keeps whole false-skin skirts as 1-3 coherent patches at the top of the
    # judge's sheets instead of shattering into 100+ tiny shards past the top_patches cap.
    if module == 'outfit' and geo.get('base_aligned') and allowed_garment:
        base_idx = (roles_vocab.index('base')
                    if (probs is not None and roles_vocab and 'base' in roles_vocab) else None)
        bp_arr = np.array([str(x) for x in lod.body_part], dtype=object)
        d_base = geo['d_base']
        d_ex = geo['d_base_excess']
        back_g = geo['back_ray_garment']
        ndot = geo['base_ndot']

        try:
            cav_mask = GP.skirt_cavity_mask(lod, geo)
            cmap: dict[int, str] = {}
            for i in np.flatnonzero(cav_mask):
                ii = int(i)
                if ii in covered or ii in locked_ids or str(lab[ii]) != 'base':
                    continue
                if bp_arr[ii] == 'foot.l' and not GP.is_skirt_over_left_foot(ii, geo):
                    continue
                p_nb = (1.0 - float(probs[ii, base_idx])) if base_idx is not None else 1.0
                if p_nb >= 0.55 or bool(back_g[ii]):
                    cmap[ii] = _best_garment_role(ii)
            for comp, tgt_r in _split_components_by_crease(lod, cmap, crease_deg=45.0, cap=80, concave_only=True):
                if len(comp) >= 2 or float(p_scores[comp[0]]) >= 0.65:
                    add_patch(comp, tgt_r, 'SKIRT_CAVITY', 0.95)
        except Exception:
            pass

        if probs is not None and base_idx is not None:
            try:
                omap: dict[int, str] = {}
                for ii in range(lod.n):
                    if ii in covered or ii in locked_ids or str(lab[ii]) != 'base':
                        continue
                    part = bp_arr[ii]
                    if part not in GP.SKIRT_CAVITY_PARTS:
                        continue
                    if part == 'foot.l' and not GP.is_skirt_over_left_foot(ii, geo):
                        continue
                    p_nb = 1.0 - float(probs[ii, base_idx])
                    is_off = float(d_base[ii]) > 0.022 and p_nb >= 0.65
                    is_backed = bool(back_g[ii]) and float(ndot[ii]) < 0.35 and p_nb >= 0.65
                    is_close_skirt = (part not in ('foot.l', 'foot.r')) and float(d_base[ii]) > 0.012 and p_nb >= 0.70
                    if is_off or is_backed or is_close_skirt:
                        omap[ii] = _best_garment_role(ii)
                for comp, tgt_r in _split_components_by_crease(lod, omap, crease_deg=45.0, cap=80, concave_only=True):
                    if len(comp) >= 2:
                        add_patch(comp, tgt_r, 'OFFBODY_SKIRT', 0.95)
            except Exception:
                pass

    # 2. Studs detector (when set has studs or tertiary role; keep domes with >= 2 missing faces)
    feats = (set_design or {}).get('features') or {}
    want_studs = bool(feats.get('has_studs', 'tertiary' in lod.roles))
    if want_studs and len(lod.f) >= 20:
        try:
            st_role = str(feats.get('stud_role') or 'tertiary')
            if st_role in lod.roles:
                st_list = ST.detect(lod.v, lod.f, lab, part=lod.body_part, role=st_role, keep=frozenset(locked_ids))
                for st_p in ST.as_patches(st_list, lab, part=lod.body_part):
                    if len(st_p['faces']) >= 2:
                        add_patch(st_p['faces'], st_role, 'STUD', 0.94)
        except Exception:
            pass

    # 3. Lips@100 structured proposals (99.7% precision; keep >= 2 faces)
    try:
        lips_lab = lr.lip_pass(lab, lod.P, lod.S, lod.L, lod.area, lod.h, **lr.strength_params(100))
        lmap = {i: str(lips_lab[i]) for i in range(lod.n)
                if i not in covered and i not in locked_ids and str(lips_lab[i]) != str(lab[i])}
        for comp, tgt_r in _split_components_by_crease(lod, lmap, crease_deg=35.0, cap=24, concave_only=True):
            if len(comp) >= 2:
                add_patch(comp, tgt_r, 'LIPS', 0.92)
    except Exception:
        pass

    return patches, covered


def _run_blender_tiles(lod: C.Lod, lab: np.ndarray, tiles: list[dict], res: list[int],
                       work: Path, include_texture: bool = False,
                       clearance: np.ndarray | None = None,
                       raw_rgb: np.ndarray | None = None) -> None:
    if not tiles:
        return
    work = Path(work).resolve()
    norm_tiles = []
    for t in tiles:
        nt = dict(t)
        for k in ('out', 'project_out', 'project_faces_out'):
            if nt.get(k):
                nt[k] = str(Path(nt[k]).resolve())
        norm_tiles.append(nt)
    roles = list(lod.roles)
    for r in sorted(set(str(x) for x in lab) - set(roles)):
        roles.append(r)
    ri = {r: k for k, r in enumerate(roles)}
    hexes = {r: lod.hex.get(r, C.DEFAULT_HEX.get(r, '#808080')) for r in roles}
    VB = RD.to_blender(lod.vw)
    H = float(np.ptp(VB, axis=0).max()) or 1.0
    tmp = Path(tempfile.mkdtemp(prefix='ag_', dir=str(work)))
    try:
        mesh = tmp / 'mesh.npz'
        npz_kw = {'v': VB, 'f': lod.fw, 'mat': np.array([ri[str(x)] for x in lab], np.int32)}
        if clearance is not None and len(clearance) == lod.n:
            npz_kw['clearance'] = np.asarray(clearance, np.int32)
        if raw_rgb is not None and len(raw_rgb) == lod.n:
            npz_kw['raw_rgb'] = np.asarray(raw_rgb, np.float32)
        np.savez(mesh, **npz_kw)
        src_glb = lod.module_dir / 'source.glb'
        spec = {
            'mesh': str(mesh.resolve()),
            'colors': [RD.hex_rgb(hexes[r]) for r in roles],
            'dim': 0.72,
            'resolution': res,
            'wire_thickness': 0.0007 * H,
            'tiles': norm_tiles,
        }
        if include_texture and src_glb.is_file():
            spec['source_glb'] = str(src_glb.resolve())
        sp = tmp / 'spec.json'
        sp.write_text(json.dumps(spec), encoding='utf-8')
        # Keep local Blender renders polite (below-normal priority + capped threads) so desktop stays responsive
        cflags = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)) if os.name == 'nt' else 0
        proc = subprocess.run([RD.BLENDER, '-b', '--factory-startup', '-t', '4', '--python', str(RB), '--', str(sp)],
                              capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300,
                              creationflags=cflags)
        if proc.returncode != 0 or 'RENDER_DONE' not in proc.stdout:
            raise RuntimeError(f'Blender render failed (exit {proc.returncode}): {(proc.stdout + proc.stderr)[-1200:]}')
    finally:
        for p in tmp.iterdir():
            p.unlink(missing_ok=True)
        tmp.rmdir()


# ---------------------------------------------------------------------------------------------------- init
def cmd_init(module_dir: Path, lod_lv: str, work: Path, *, set_design_path: Path | None = None,
             use_gnn: bool = True, auto_apply_gnn: bool = False, gnn_model: Path | None = None,
             render_sheets: bool = True, top_patches: int = 40, cross_race_prior: np.ndarray | None = None,
             cross_race_prior_path: Path | None = None) -> dict:
    """Initialize a draft workspace for one unit, running posed-base geometric analysis, Mesh-GNN ranking,
    structured pre-pass patching (PRIOR_RGB, INSIDE_WALL, OFFBODY_SPILL, STUD, LIPS), and rendering
    4-panel (flat | clay | texture | clearance) contact sheets + overview."""
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    lod = C.Lod(Path(module_dir).resolve(), lod_lv)
    set_id, job, race, mod = lod.rel()
    if cross_race_prior is None and cross_race_prior_path and Path(cross_race_prior_path).is_file():
        with np.load(cross_race_prior_path, allow_pickle=False) as z:
            if 'prior' in z.files and len(z['prior']) == lod.n:
                cross_race_prior = z['prior'].astype(np.float32)

    # Preserve existing saved user edits as read-only user_locked
    user_locked = {}
    if lod.edits_valid and isinstance(lod.edits, dict):
        for k, r in (lod.edits.get('faces') or {}).items():
            user_locked[str(int(k))] = str(r)

    lab = lod.orig.copy()
    for k, r in user_locked.items():
        if r != 'remove':
            lab[int(k)] = r

    set_design = None
    if set_design_path and Path(set_design_path).is_file():
        set_design = _read_json(Path(set_design_path))

    # Posed-base distance + raw-RGB + inward back-ray shell analysis (fast pure numpy/scipy)
    geo = GP.compute_base_geometry(lod, lab=lab, race=race, compute_back_rays=True)
    # Cache lightweight base geometry for instant dynamic `status` / `sweep_seam_rims`
    try:
        np.savez_compressed(
            work / 'geo_cache.npz',
            d_base=geo['d_base'],
            d_base_centroid=geo['d_base_centroid'],
            d_base_excess=geo['d_base_excess'],
            base_ndot=geo['base_ndot'],
            base_ndot_smooth=geo['base_ndot_smooth'],
            limb_axis_dot=geo['limb_axis_dot'],
            back_ray_garment=geo['back_ray_garment'],
            raw_rgb_weight=geo['raw_rgb_weight'],
            raw_rgb_role=np.asarray([str(x) for x in geo['raw_rgb_role']], dtype='<U16'),
        )
    except Exception:
        pass
    active_roles_init = set((set_design or {}).get('active_roles') or []) | {'base'}
    pre_init = GP.propose_fixes(lod, lab, geo, module=mod,
                                active_roles=active_roles_init if len(active_roles_init) > 1 else None,
                                locked={int(k) for k in user_locked})
    clearance_cls = _clearance_classes(lod, lab, geo, module=mod, lab_after_prior=pre_init['labels'])

    # Optional Mesh-GNN pre-pass
    gnn_info = {'used': False, 'auto_edits': 0}
    gnn_auto = {}
    probs = None
    roles_vocab = None
    p_scores = None
    locked_ids = {int(k) for k in user_locked}
    if use_gnn:
        try:
            import gnn_relabeller as GR
            mpath = Path(gnn_model) if gnn_model else GR.latest_model_path()
            if mpath.is_file():
                pred = GR.predict_lod(lod, lab=lab, module=mod, model_path=mpath,
                                      extra_prior=cross_race_prior, geo=geo)
                probs = pred['probs']
                roles_vocab = pred['roles']
                p_scores = pred['p_change']
                if auto_apply_gnn:
                    bp_gnn = np.array([str(x) for x in lod.body_part], dtype=object)
                    rgb_r_g = geo['raw_rgb_role']
                    rgb_w_g = geo['raw_rgb_weight']
                    ny_g = lod.normal[:, 1]
                    for fi, role in pred['auto_edits'].items():
                        if fi in locked_ids or role not in lod.roles or str(lab[fi]) == role:
                            continue
                        # Guard (2026-12-16): never let GNN overwrite a draping skirt/hem face on `foot.l`
                        # back to `base` (skin) when it is off-foot, downward-facing hem underside, or
                        # clearly garment-coloured in raw RGB.
                        if (
                            role == 'base'
                            and str(lab[fi]) != 'base'
                            and mod == 'outfit'
                            and bp_gnn[fi] == 'foot.l'
                            and (
                                GP.is_skirt_over_left_foot(fi, geo)
                                or float(ny_g[fi]) < -0.35
                                or (str(rgb_r_g[fi]) not in ('base', 'none') and float(rgb_w_g[fi]) >= 0.45)
                            )
                        ):
                            continue
                        gnn_auto[str(fi)] = role
                        lab[fi] = role
                    pred2 = GR.predict_lod(lod, lab=lab, module=mod, model_path=mpath,
                                           extra_prior=cross_race_prior, geo=geo)
                    probs = pred2['probs']
                    p_scores = pred2['p_change']
                gnn_info = {'used': True, 'model': str(mpath), 'threshold': pred['auto_threshold'],
                            'auto_applied': bool(auto_apply_gnn), 'auto_edits': len(gnn_auto)}
        except Exception as exc:
            gnn_info = {'used': False, 'error': f'{type(exc).__name__}: {exc}'}

    # Fallback suspicion scores via weights.json when GNN unavailable
    X_f, aux = SU.features(lod, lab, lod.orig)
    if p_scores is None:
        p_scores = SU.predict(SU.load_model(), X_f)
        thr = SU.face_threshold(SU.load_model())
    else:
        thr = 0.12

    # 1. Coherent structured patches first (PRIOR_RGB, INSIDE_WALL, OFFBODY_SPILL, SKIRT_CAVITY, OFFBODY_SKIRT, STUD, LIPS)
    struct_patches, covered = _structured_patches(lod, lab, geo, mod, set_design, locked_ids, p_scores,
                                                  probs=probs, roles_vocab=roles_vocab)
    # 2. Fill remaining budget with GNN-ranked crease-respecting micro-patches (cap=16, excluding already covered)
    p_rem = p_scores.copy()
    if covered:
        p_rem[list(covered)] = 0.0
    gnn_patches = SU.make_micro_patches(lod, lab, p_rem, aux, thr=thr, crease_deg=20.0, cap=16,
                                        probs=probs, roles_vocab=roles_vocab)
    # Attach posed-base distance + smooth normal angle cue to every GNN patch
    d_cent_g = geo.get('d_base_centroid')
    nd_sm_g = geo.get('base_ndot_smooth')
    ax_g = geo.get('limb_axis_dot')
    for gp in gnn_patches:
        fs = gp['faces']
        d_med = float(np.median((d_cent_g if d_cent_g is not None else geo['d_base'])[fs])) * 1000.0
        nd_med = float(np.median((nd_sm_g if nd_sm_g is not None else geo['base_ndot'])[fs]))
        ang_med = float(np.degrees(np.arccos(np.clip(nd_med, -1.0, 1.0))))
        gp.setdefault('reasons', []).extend([f'd={d_med:+.0f}mm', f'ang={ang_med:.0f}deg'])
        if ax_g is not None and float(np.median(ax_g[fs])) >= 0.45:
            gp['reasons'].append(f'ax={float(np.median(ax_g[fs])):.2f}')
    patches = struct_patches + gnn_patches
    # Rank jointly by expected error face mass (sum of p_change, boosted slightly for structured tags)
    # so big shorts hems / inner walls / arm spills always land ahead of stray 1-2 face slivers!
    def _rank_key(pt: dict) -> float:
        mass = float(np.sum(p_scores[pt['faces']]))
        boost = {'PRIOR_RGB': 1.9, 'ENCLOSED_RED': 1.7, 'OFFBODY_SKIRT': 1.55, 'SKIRT_CAVITY': 1.50,
                 'SEAM_RIM': 1.5, 'INSIDE_WALL': 1.45, 'OFFBODY_SPILL': 1.5, 'STUD': 1.2, 'LIPS': 1.15}.get(
            pt.get('source_tag', ''), 1.0)
        return mass * boost + 0.25 * float(pt.get('score_max', 0.0))
    patches.sort(key=_rank_key, reverse=True)
    for idx_p, pt in enumerate(patches, 1):
        pt['patch'] = idx_p

    draft = {
        'schema': 2,
        'created': _now(),
        'updated': _now(),
        'set': set_id, 'job': job, 'race': race, 'module': mod, 'lod': lod_lv,
        'module_dir': str(Path(module_dir).resolve()),
        'glb': str(lod.glb),
        'source_sha256': C.sha256(lod.glb),
        'face_count': lod.n,
        'roles': list(lod.roles),
        'user_locked': user_locked,
        'gnn': gnn_info,
        'gnn_auto': gnn_auto,
        'clearance': clearance_cls.tolist(),
        'faces': _current_face_map(lod.orig, lab, user_locked),
        'set_design': set_design,
        'patches': patches[:max(top_patches * 2, 100)],
        'log': [{'at': _now(), 'op': 'init', 'gnn_auto_faces': len(gnn_auto),
                 'structured_patches': len(struct_patches), 'micro_patches': len(patches)}],
    }
    _write_json(work / DRAFT_FILE, draft)
    # Fresh init supersedes any prior finalized decisions / apply receipt in this work folder
    for stale in (DECISIONS_V2, 'applied_v2.json'):
        sp = work / stale
        if sp.is_file():
            try:
                sp.unlink()
            except OSError:
                pass

    # Views reference sheet
    RD.view_sheet(work, {'set': set_id, 'job': job, 'race': race, 'module': mod})

    rendered = []
    if render_sheets:
        rendered = _render_initial_sheets(lod, lab, patches[:top_patches], work,
                                          clearance=clearance_cls, raw_rgb=geo.get('raw_rgb'))
    return {'work': str(work), 'faces': lod.n, 'gnn_auto_faces': len(gnn_auto),
            'structured_patches': len(struct_patches),
            'micro_patches_total': len(patches), 'micro_patches_rendered': min(len(patches), top_patches),
            'sheets': rendered}


def _render_initial_sheets(lod: C.Lod, lab: np.ndarray, patches: list[dict], work: Path,
                           clearance: np.ndarray | None = None,
                           raw_rgb: np.ndarray | None = None) -> list[str]:
    """Render 4-panel (flat+wire | clay+cavity | texture/raw_rgb | clearance) contact sheets for top patches."""
    if not patches:
        return []
    VB = RD.to_blender(lod.vw)
    H = float(np.ptp(VB, axis=0).max()) or 1.0
    centre = (VB.min(0) + VB.max(0)) / 2.0
    tdir = work / 'tiles_v2'
    tdir.mkdir(parents=True, exist_ok=True)
    has_src = (lod.module_dir / 'source.glb').is_file()
    has_raw = raw_rgb is not None and len(raw_rgb) == lod.n and float(np.abs(raw_rgb).max()) > 1e-6
    modes_list = ['flat', 'clay']
    if has_src or has_raw:
        modes_list.append('texture')
    if clearance is not None and len(clearance) == lod.n:
        modes_list.append('clearance')
    modes = tuple(modes_list)
    tiles = []
    for pt in patches:
        c, n, D, close, clip_r = RD.patch_camera(pt, lod, VB, H, centre)
        # Wider context framing for multi-face regions so Claude sees surrounding garment/limb context
        if pt.get('n_faces', len(pt['faces'])) >= 10:
            close = max(close * 1.25, 0.22 * H)
        loc = (c + n * D).tolist()
        fs = np.array(pt['faces'])
        probe = RD.to_blender(lod.centroid[fs[np.linspace(0, len(fs) - 1, min(6, len(fs))).astype(int)]]).tolist()
        base = {'loc': loc, 'dir': (-n).tolist(), 'target': c.tolist(), 'probe': probe, 'probe_faces': pt['faces'],
                'ortho': close, 'clip_start': D - clip_r, 'clip_end': D + 2 * H}
        pid = pt['patch']
        for mode in modes:
            t = {**base, 'out': str(tdir / f'p{pid:03d}_{mode}.png'), 'style': mode, 'wire': mode == 'flat'}
            if mode == 'flat':
                t['mask_faces'] = pt['faces']
            tiles.append(t)
    # Also append 6 overview views (front, 3/4, back, back 3/4, below_front, below_back) to the SAME Blender call!
    ov_dir = work / 'tiles_v2'
    ov_views = [
        ('front', np.array([0.0, -1.0, 0.0])),
        ('front_34', np.array([-0.6, -0.8, 0.0])),
        ('back', np.array([0.0, 1.0, 0.0])),
        ('back_34', np.array([0.6, 0.8, 0.0])),
        ('below_front', np.array([0.0, -0.55, -0.835])),
        ('below_back', np.array([0.0, 0.55, -0.835])),
    ]
    D_ov = 2.5 * H
    for vnm, vn in ov_views:
        vn = vn / np.linalg.norm(vn)
        tiles.append({
            'loc': (centre + vn * D_ov).tolist(), 'dir': (-vn).tolist(), 'target': centre.tolist(),
            'ortho': 1.08 * H, 'clip_start': 0.01, 'clip_end': D_ov + 2.5 * H,
            'style': 'flat', 'wire': False, 'out': str(ov_dir / f'ov_{vnm}.png'),
        })
    W = 240
    _run_blender_tiles(lod, lab, tiles, [W, W], work, include_texture=has_src, clearance=clearance, raw_rgb=raw_rgb)
    # Stitch overview.png (3x2 grid of whole-model flat views including undersides)
    ov_im = Image.new('RGB', (3 * W + 8, 2 * (W + 18) + 20), (26, 26, 26))
    ov_dr = ImageDraw.Draw(ov_im)
    ov_dr.text((8, 3), 'Overview (front | front_34 | back / back_34 | below_front | below_back)', fill=(225, 225, 225), font=_font(12))
    for k_ov, (vnm, _) in enumerate(ov_views):
        ox, oy = (k_ov % 3) * (W + 4), 20 + (k_ov // 3) * (W + 18)
        ov_p = ov_dir / f'ov_{vnm}.png'
        if ov_p.is_file():
            ov_im.paste(Image.open(ov_p).convert('RGB'), (ox, oy))
        ov_dr.text((ox + 5, oy + W + 2), vnm, fill=(210, 210, 210), font=_font(11))
    ov_im.save(work / 'overview.png')
    # Assemble 2 columns x 4 rows = 8 patches per sheet
    ncols = len(modes)
    cell_w, cell_h = ncols * W + 10, W + 38
    f, fs = _font(14), _font(12)
    sdir = work / 'sheets_v2'
    sdir.mkdir(parents=True, exist_ok=True)
    out_paths = []
    per_sheet = 8
    for s0 in range(0, len(patches), per_sheet):
        grp = patches[s0:s0 + per_sheet]
        rows = (len(grp) + 1) // 2
        im = Image.new('RGB', (2 * cell_w, rows * cell_h + 26), (26, 26, 26))
        dr = ImageDraw.Draw(im)
        dr.text((8, 5), f"Patches (panels: {' | '.join(modes)}) — clearance: blue=skin, orange=off-base, cyan=inner/under, lime=prior-RGB",
                fill=(220, 220, 220), font=fs)
        for k, pt in enumerate(grp):
            cx, cy = (k % 2) * cell_w, 26 + (k // 2) * cell_h
            for j, mode in enumerate(modes):
                pth = tdir / f"p{pt['patch']:03d}_{mode}.png"
                tile = RD.outlined(pth) if mode == 'flat' else Image.open(pth).convert('RGB')
                im.paste(tile, (cx + j * (W + 2), cy))
            cands = ' / '.join(pt.get('candidates') or [])
            dr.rectangle([cx, cy + W, cx + cell_w - 6, cy + W + 34], fill=(242, 242, 242))
            dr.text((cx + 5, cy + W + 2),
                    f"#{pt['patch']} {pt['role']}->{cands} ({pt['n_faces']}f, {pt['body_part']}) p={pt['score_max']:.2f}",
                    fill=(0, 0, 0), font=f)
            dr.text((cx + 5, cy + W + 18), ', '.join(pt.get('reasons') or [])[:115], fill=(70, 70, 70), font=fs)
        out_p = sdir / f'sheet_{s0 // per_sheet + 1:02d}.png'
        im.save(out_p)
        out_paths.append(str(out_p))
    return out_paths


# --------------------------------------------------------------------------------------------- mutations
def cmd_paint_faces(work: Path, faces: list[int], role: str, reason: str = '') -> dict:
    draft, lod, lab = _load_draft(work)
    if role not in draft['roles']:
        raise ValueError(f'Unknown role {role!r} (allowed: {draft["roles"]})')
    locked = {int(k) for k in draft.get('user_locked') or {}}
    changed, skipped_locked, skipped_oob = [], [], []
    for fi in sorted(set(int(x) for x in faces)):
        if not 0 <= fi < lod.n:
            skipped_oob.append(fi)
        elif fi in locked:
            skipped_locked.append(fi)
        else:
            if str(lab[fi]) != role:
                lab[fi] = role
                changed.append(fi)
    draft['faces'] = _current_face_map(lod.orig, lab, draft.get('user_locked') or {})
    draft['updated'] = _now()
    draft['log'].append({'at': _now(), 'op': 'paint_faces', 'role': role, 'faces': changed, 'reason': reason})
    _write_json(work / DRAFT_FILE, draft)
    return {'op': 'paint_faces', 'role': role, 'changed': len(changed), 'changed_faces': changed,
            'skipped_user_locked': skipped_locked, 'skipped_oob': skipped_oob, 'total_draft_faces': len(draft['faces'])}


def cmd_paint_patch(work: Path, patch_id: int, role: str, reason: str = '') -> dict:
    draft = _read_json(work / DRAFT_FILE)
    pt = next((p for p in draft.get('patches') or [] if int(p['patch']) == int(patch_id)), None)
    if pt is None:
        raise ValueError(f'Unknown patch #{patch_id}')
    res = cmd_paint_faces(work, pt['faces'], role, reason=f'patch #{patch_id}: {reason}')
    res['patch'] = patch_id
    return res


def cmd_flood_to_crease(work: Path, seeds: list[int], role: str, *, crease_deg: float = 28.0,
                        concave_only: bool = False, same_role_only: bool = True,
                        max_faces: int = 30, reason: str = '') -> dict:
    """Geometric flood-fill brush: grows from `seeds` across edges smoother than `crease_deg`
    (stopping at sharp or concave creases), capped at `max_faces`."""
    draft, lod, lab = _load_draft(work)
    if role not in draft['roles']:
        raise ValueError(f'Unknown role {role!r} (allowed: {draft["roles"]})')
    locked = {int(k) for k in draft.get('user_locked') or {}}
    adj = defaultdict(list)
    for (a, b), s in zip(lod.P, lod.S):
        adj[int(a)].append((int(b), float(s)))
        adj[int(b)].append((int(a), float(s)))
    valid_seeds = [int(s) for s in seeds if 0 <= int(s) < lod.n and int(s) not in locked]
    if not valid_seeds:
        return {'op': 'flood_to_crease', 'changed': 0, 'faces': [], 'note': 'no valid unlocked seeds'}
    seed_roles = {str(lab[s]) for s in valid_seeds}
    visited = set(valid_seeds)
    q = deque(valid_seeds)
    picked = []
    while q and len(picked) < max_faces:
        u = q.popleft()
        picked.append(u)
        for v, s in adj[u]:
            if v in visited or v in locked:
                continue
            if same_role_only and str(lab[v]) not in seed_roles:
                continue
            blocked = (s <= -crease_deg) if concave_only else (abs(s) >= crease_deg)
            if blocked:
                continue
            visited.add(v)
            q.append(v)
    res = cmd_paint_faces(work, picked, role, reason=f'flood_to_crease(seeds={valid_seeds}, deg={crease_deg}): {reason}')
    res['op'] = 'flood_to_crease'
    res['flooded_count'] = len(picked)
    return res


def cmd_revert_faces(work: Path, faces: list[int] | None = None, patch_id: int | None = None,
                     all_gnn: bool = False, reason: str = '') -> dict:
    draft, lod, lab = _load_draft(work)
    locked = {int(k) for k in draft.get('user_locked') or {}}
    target = set()
    if all_gnn:
        target.update(int(k) for k in (draft.get('gnn_auto') or {}))
    if patch_id is not None:
        pt = next((p for p in draft.get('patches') or [] if int(p['patch']) == int(patch_id)), None)
        if pt is None:
            raise ValueError(f'Unknown patch #{patch_id}')
        target.update(int(i) for i in pt['faces'])
    if faces:
        target.update(int(i) for i in faces)
    reverted = []
    for fi in sorted(target):
        if 0 <= fi < lod.n and fi not in locked and str(lab[fi]) != str(lod.orig[fi]):
            lab[fi] = lod.orig[fi]
            reverted.append(fi)
    draft['faces'] = _current_face_map(lod.orig, lab, draft.get('user_locked') or {})
    draft['updated'] = _now()
    draft['log'].append({'at': _now(), 'op': 'revert_faces', 'faces': reverted, 'reason': reason})
    _write_json(work / DRAFT_FILE, draft)
    return {'op': 'revert_faces', 'reverted': len(reverted), 'reverted_faces': reverted,
            'total_draft_faces': len(draft['faces'])}


# --------------------------------------------------------------------------------------------- on-demand views
def cmd_render_view(work: Path, *, patch_id: int | None = None, face_id: int | None = None,
                    body_part: str | None = None, preset: str | None = None,
                    azim: float | None = None, elev: float | None = None,
                    zoom: float = 1.0, label_faces: bool = False,
                    modes: tuple[str, ...] = ('flat', 'clay', 'texture', 'clearance'), out_name: str | None = None) -> dict:
    """Render an on-demand 3-panel inspection view (with optional numbered face IDs)."""
    draft, lod, lab = _load_draft(work)
    VB = RD.to_blender(lod.vw)
    H = float(np.ptp(VB, axis=0).max()) or 1.0
    centre = (VB.min(0) + VB.max(0)) / 2.0
    C_bl = RD.to_blender(lod.centroid)
    N_bl = RD.to_blender(lod.normal)

    focus_faces = []
    if patch_id is not None:
        pt = next((p for p in draft.get('patches') or [] if int(p['patch']) == int(patch_id)), None)
        if pt is None:
            raise ValueError(f'Unknown patch #{patch_id}')
        focus_faces = [int(i) for i in pt['faces']]
    elif face_id is not None:
        if not 0 <= face_id < lod.n:
            raise ValueError(f'Face {face_id} out of range')
        focus_faces = [int(face_id)]
    elif body_part is not None:
        focus_faces = [i for i in range(lod.n) if str(lod.body_part[i]) == body_part]
        if not focus_faces:
            raise ValueError(f'No faces with body_part={body_part!r}')

    if focus_faces:
        tgt = C_bl[focus_faces].mean(0)
        n = N_bl[focus_faces].mean(0)
        if np.linalg.norm(n) < 0.3:
            n = tgt - centre
            n[2] = 0
        n = n / (np.linalg.norm(n) or 1.0)
        ext = max(float(np.linalg.norm(C_bl[focus_faces] - tgt, axis=1).max()), 0.02 * H)
        ortho = max(4.0 * ext, 0.12 * H) / max(zoom, 0.2)
        clip_r = max(1.8 * ext, 0.08 * H)
    else:
        tgt = centre
        presets = {'front': (0, -1, 0), 'back': (0, 1, 0), 'left': (1, 0, 0), 'right': (-1, 0, 0),
                   'below_front': (0, -0.55, -0.835), 'below_back': (0, 0.55, -0.835)}
        n = np.array(presets.get(preset or 'front', (0, -1, 0)), float)
        n = n / (np.linalg.norm(n) or 1.0)
        ortho = (1.08 * H) / max(zoom, 0.2)
        clip_r = 1.5 * H

    if azim is not None or elev is not None:
        az = math.radians(azim or 0.0)
        el = math.radians(elev or 0.0)
        # azim=0 -> front (-Y in Blender), +90 -> +X
        n = np.array([math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)], float)
        n /= np.linalg.norm(n)

    D = 2.5 * H
    loc = (tgt + n * D).tolist()
    has_src = (lod.module_dir / 'source.glb').is_file()
    clr_arr = np.asarray(draft['clearance'], dtype=np.int32) if draft.get('clearance') and len(draft['clearance']) == lod.n else None
    use_modes = [m for m in modes if (m != 'texture' or has_src) and (m != 'clearance' or clr_arr is not None)]
    vdir = work / 'views_v2'
    vdir.mkdir(parents=True, exist_ok=True)
    tag = out_name or f'view_{len(list(vdir.glob("*.png"))) + 1:03d}'

    # Candidate faces near target for face-ID projection
    proj_in = None
    proj_out = vdir / f'{tag}_faces.json'
    if label_faces:
        d_tgt = np.linalg.norm(C_bl - tgt, axis=1)
        near_ids = np.flatnonzero(d_tgt <= ortho * 0.75)
        if len(near_ids) > 250:
            near_ids = near_ids[np.argsort(d_tgt[near_ids])[:250]]
        proj_in = [[int(i), float(C_bl[i, 0]), float(C_bl[i, 1]), float(C_bl[i, 2])] for i in near_ids]

    tiles = []
    for mode in use_modes:
        t = {'loc': loc, 'dir': (-n).tolist(), 'target': tgt.tolist(), 'ortho': ortho,
             'clip_start': max(0.01, D - clip_r), 'clip_end': D + 2.5 * H,
             'style': mode, 'wire': mode == 'flat', 'out': str(vdir / f'{tag}_{mode}.png')}
        if focus_faces and mode == 'flat':
            t['mask_faces'] = focus_faces
        if mode == 'flat' and proj_in:
            t['project_faces'] = proj_in
            t['project_faces_out'] = str(proj_out)
            t['project_tol'] = 0.012 * H
        tiles.append(t)

    W = 360
    _run_blender_tiles(lod, lab, tiles, [W, W], work, include_texture=has_src and ('texture' in use_modes), clearance=clr_arr)
    sheet = Image.new('RGB', (W * len(use_modes) + 4 * (len(use_modes) - 1), W + 24), (28, 28, 28))
    dr = ImageDraw.Draw(sheet)
    for j, mode in enumerate(use_modes):
        pth = vdir / f'{tag}_{mode}.png'
        tile = RD.outlined(pth) if (mode == 'flat' and focus_faces) else Image.open(pth).convert('RGB')
        if mode == 'flat' and label_faces and proj_out.is_file():
            tile = _draw_face_labels(tile, _read_json(proj_out))
        sheet.paste(tile, (j * (W + 4), 24))
        dr.text((j * (W + 4) + 6, 4), mode, fill=(230, 230, 230), font=_font(14))
    out_png = vdir / f'{tag}.png'
    sheet.save(out_png)
    return {'image': str(out_png), 'modes': use_modes, 'focus_faces': len(focus_faces), 'label_faces': label_faces}


def cmd_render_diff(work: Path) -> dict:
    """Render before | after | clay verification sheet of all spatial clusters modified in the draft."""
    draft, lod, lab = _load_draft(work)
    changed = sorted(int(k) for k in (draft.get('faces') or {}))
    if not changed:
        return {'changed_faces': 0, 'sheet': None, 'note': 'no draft edits to verify'}
    # Group changed faces into connected spatial clusters
    adj = defaultdict(list)
    ch_set = set(changed)
    for a, b in lod.P:
        if int(a) in ch_set and int(b) in ch_set:
            adj[int(a)].append(int(b))
            adj[int(b)].append(int(a))
    seen, clusters = set(), []
    for s0 in changed:
        if s0 in seen:
            continue
        comp, q = [], deque([s0])
        seen.add(s0)
        while q:
            u = q.popleft()
            comp.append(u)
            for v in adj[u]:
                if v not in seen:
                    seen.add(v)
                    q.append(v)
        clusters.append(comp)
    clusters.sort(key=len, reverse=True)
    clusters = clusters[:16]

    VB = RD.to_blender(lod.vw)
    H = float(np.ptp(VB, axis=0).max()) or 1.0
    centre = (VB.min(0) + VB.max(0)) / 2.0
    C_bl = RD.to_blender(lod.centroid)
    N_bl = RD.to_blender(lod.normal)
    roles = list(lod.roles)
    ri = {r: k for k, r in enumerate(roles)}
    ddir = work / 'diff_v2'
    ddir.mkdir(parents=True, exist_ok=True)

    tiles = []
    for k, fs in enumerate(clusters):
        tgt = C_bl[fs].mean(0)
        n = N_bl[fs].mean(0)
        if np.linalg.norm(n) < 0.3:
            n = tgt - centre
            n[2] = 0
        n /= (np.linalg.norm(n) or 1.0)
        ext = max(float(np.linalg.norm(C_bl[fs] - tgt, axis=1).max()), 0.02 * H)
        D = 2.0 * H
        close = max(4.0 * ext, 0.12 * H)
        clip_r = max(1.8 * ext, 0.07 * H)
        base = {'loc': (tgt + n * D).tolist(), 'dir': (-n).tolist(), 'target': tgt.tolist(),
                'ortho': close, 'clip_start': D - clip_r, 'clip_end': D + 2 * H, 'mask_faces': fs}
        ov_before = [[i, ri.get(str(lod.orig[i]), 0)] for i in fs]
        tiles.append({**base, 'out': str(ddir / f'c{k:02d}_before.png'), 'style': 'flat', 'wire': True, 'override': ov_before})
        tiles.append({**base, 'out': str(ddir / f'c{k:02d}_after.png'), 'style': 'flat', 'wire': True})
        tiles.append({**base, 'out': str(ddir / f'c{k:02d}_clay.png'), 'style': 'clay', 'wire': False})

    W = 240
    _run_blender_tiles(lod, lab, tiles, [W, W], work, include_texture=False)
    cell_w, cell_h = 3 * W + 10, W + 24
    rows = (len(clusters) + 1) // 2
    im = Image.new('RGB', (2 * cell_w, rows * cell_h + 24), (26, 26, 26))
    dr = ImageDraw.Draw(im)
    dr.text((8, 4), 'Verification diff (before | after | clay) — check every cluster before finalize', fill=(230, 230, 230), font=_font(13))
    for k, fs in enumerate(clusters):
        cx, cy = (k % 2) * cell_w, 24 + (k // 2) * cell_h
        for j, nm in enumerate(('before', 'after', 'clay')):
            pth = ddir / f'c{k:02d}_{nm}.png'
            tile = RD.outlined(pth) if nm != 'clay' else Image.open(pth).convert('RGB')
            im.paste(tile, (cx + j * (W + 2), cy))
        roles_after = Counter(str(lab[i]) for i in fs).most_common(2)
        f_ids = ','.join(str(i) for i in fs[:6]) + (',...' if len(fs) > 6 else '')
        lbl = f'c{k + 1} ({len(fs)}f [{f_ids}]) -> ' + ', '.join(f'{r}({c})' for r, c in roles_after)
        dr.rectangle([cx, cy + W, cx + cell_w - 6, cy + W + 20], fill=(242, 242, 242))
        dr.text((cx + 5, cy + W + 3), lbl, fill=(0, 0, 0), font=_font(12))
    out_png = work / 'diff_verify.png'
    im.save(out_png)
    return {'changed_faces': len(changed), 'clusters': len(clusters), 'sheet': str(out_png)}


def cmd_finalize(work: Path) -> dict:
    """Validate draft edits and write `decisions_v2.json` for `apply.py`."""
    draft, lod, lab = _load_draft(work)
    locked = {int(k) for k in draft.get('user_locked') or {}}
    allowed = set(draft['roles'])
    faces = {}
    for k, role in (draft.get('faces') or {}).items():
        fi = int(k)
        if fi in locked:
            continue
        if not 0 <= fi < lod.n or role not in allowed:
            raise ValueError(f'Invalid draft edit face={fi} role={role!r}')
        if str(lod.orig[fi]) != role:
            faces[str(fi)] = role
    gnn_auto = draft.get('gnn_auto') or {}
    gnn_applied = sorted(int(k) for k, r in gnn_auto.items() if faces.get(k) == r)
    gnn_reverted = sorted(int(k) for k, r in gnn_auto.items() if faces.get(k) != r)
    out = {
        'schema': 2,
        'finalized_at': _now(),
        'set': draft['set'], 'job': draft['job'], 'race': draft['race'], 'module': draft['module'], 'lod': draft['lod'],
        'source_sha256': draft['source_sha256'],
        'face_count': draft['face_count'],
        'faces': faces,
        'gnn_applied': gnn_applied,
        'gnn_reverted': gnn_reverted,
        'log': draft.get('log') or [],
    }
    _write_json(work / DECISIONS_V2, out)
    return {'decisions_v2': str(work / DECISIONS_V2), 'faces': len(faces),
            'gnn_applied': len(gnn_applied), 'gnn_reverted': len(gnn_reverted)}


def cmd_fill_enclosed(work: Path, *, max_faces: int = 20, reason: str = '') -> dict:
    """Fill every isolated red (`base`) island completely enclosed by garment (excluding head/hand.l/foot.l
    anchors and `foot.r` on open sandals), picking each face's garment role via raw RGB -> Mesh-GNN v2 ->
    edge-length weighted garment neighbours."""
    work = Path(work).resolve()
    draft, lod, lab = _load_draft(work)
    locked = {int(k) for k in draft.get('user_locked') or {}}
    open_sandals = bool(((draft.get('set_design') or {}).get('features') or {}).get('open_sandals', False))
    geo = GP.compute_base_geometry(lod, lab=lab, race=draft.get('race'), compute_back_rays=False)
    islands = GP.find_enclosed_red_islands(lod, lab, geo, module=str(draft.get('module') or 'body_armor'),
                                           max_faces=max_faces, locked=locked, open_sandals=open_sandals)
    changed = []
    by_role = Counter()
    for isl in islands:
        for fi, r in isl['face_roles'].items():
            if fi not in locked and str(lab[fi]) != r:
                lab[fi] = r
                changed.append(fi)
                by_role[r] += 1
    draft['faces'] = _current_face_map(lod.orig, lab, draft.get('user_locked') or {})
    draft['updated'] = _now()
    draft['log'].append({'at': _now(), 'op': 'fill_enclosed', 'islands': len(islands),
                         'faces': sorted(changed), 'reason': reason})
    _write_json(work / DRAFT_FILE, draft)
    return {
        'op': 'fill_enclosed',
        'filled_islands': len(islands),
        'filled_faces': len(changed),
        'by_role': dict(by_role),
        'total_draft_faces': len(draft['faces']),
    }


def cmd_auto_apply(work: Path) -> dict:
    """Non-Claude automatic V2 pass: applies high-confidence geometric + raw-RGB + Lips + Studs +
    Mesh-GNN v2 + enclosed-red-island fixes directly into `draft.json` and writes `decisions_v2.json`.
    Respects `user_locked` faces at every step."""
    work = Path(work).resolve()
    draft, lod, lab = _load_draft(work)
    locked = {int(k) for k in draft.get('user_locked') or {}}
    mod = str(draft.get('module') or 'body_armor')
    race = draft.get('race')
    sd = draft.get('set_design') or {}
    feats = sd.get('features') or {}
    active_roles = set(sd.get('active_roles') or []) | {'base'}
    allowed_g = (active_roles if len(active_roles) > 1 else set(lod.roles)) - {'base'}
    open_sandals = bool(feats.get('open_sandals', False))

    geo = GP.compute_base_geometry(lod, lab=lab, race=race, compute_back_rays=True)
    counts = Counter()

    # 1. geo_prepass: release_prior_rgb + veto_offbody_skin + inside_surface_flood
    pre = GP.propose_fixes(lod, lab, geo, module=mod,
                           active_roles=active_roles if len(active_roles) > 1 else None,
                           locked=locked)
    for rkey in ('release_prior_rgb', 'veto_offbody_skin', 'inside_surface_flood'):
        for fi in pre['by_rule'].get(rkey) or []:
            if fi not in locked and str(lab[fi]) != str(pre['labels'][fi]):
                lab[fi] = pre['labels'][fi]
                counts[rkey] += 1

    # 2. Armor-meets-body seam rims
    try:
        for fi, r in GP.detect_seam_rims(lod, lab, geo, module=mod, locked=locked).items():
            if fi not in locked and r in allowed_g and str(lab[fi]) == 'base':
                lab[fi] = r
                counts['seam_rim'] += 1
    except Exception:
        pass

    # 3. Studs detector (when set has studs or tertiary active)
    if bool(feats.get('has_studs', 'tertiary' in lod.roles)) and len(lod.f) >= 20:
        try:
            st_role = str(feats.get('stud_role') or 'tertiary')
            if st_role in lod.roles:
                st_list = ST.detect(lod.v, lod.f, lab, part=lod.body_part, role=st_role, keep=frozenset(locked))
                for st_p in ST.as_patches(st_list, lab, part=lod.body_part):
                    for fi in st_p['faces']:
                        if fi not in locked and str(lab[fi]) != st_role:
                            lab[fi] = st_role
                            counts['studs'] += 1
        except Exception:
            pass

    # 4. Lips@100
    try:
        lips_lab = lr.lip_pass(lab, lod.P, lod.S, lod.L, lod.area, lod.h, **lr.strength_params(100))
        for fi in range(lod.n):
            if fi not in locked and str(lips_lab[fi]) != str(lab[fi]) and str(lips_lab[fi]) in lod.roles:
                lab[fi] = lips_lab[fi]
                counts['lips'] += 1
    except Exception:
        pass

    # 5. Mesh-GNN v2 high-confidence auto edits (body_armor / outfit only)
    if mod != 'right_gauntlet_boot':
        try:
            import gnn_relabeller as GR
            mpath = GR.latest_model_path()
            if mpath.is_file():
                pred = GR.predict_lod(lod, lab=lab, module=mod, model_path=mpath, geo=geo)
                for fi, role in pred['auto_edits'].items():
                    if fi not in locked and role in lod.roles and str(lab[fi]) != role:
                        lab[fi] = role
                        counts['gnn_auto'] += 1
        except Exception:
            pass

    # 5b. Second perpendicular seam-rim pass on faces newly exposed after GNN edits (strict angle>=60)
    try:
        for pt in GP.find_seam_rim_patches(lod, lab, geo, module=mod, locked=locked):
            if pt['angle_deg'] >= 60.0 and (pt['d_centroid_mm'] >= 10.0 or pt['axis_dot'] >= 0.65):
                for fi, r in pt['face_roles'].items():
                    if fi not in locked and r in allowed_g and str(lab[fi]) == 'base':
                        lab[fi] = r
                        counts['seam_rim_post'] += 1
    except Exception:
        pass

    # 6. Enclosed red islands sweep
    try:
        islands = GP.find_enclosed_red_islands(lod, lab, geo, module=mod, max_faces=20,
                                               locked=locked, open_sandals=open_sandals)
        for isl in islands:
            for fi, r in isl['face_roles'].items():
                if fi not in locked and str(lab[fi]) != r:
                    lab[fi] = r
                    counts['fill_enclosed'] += 1
    except Exception:
        pass

    draft['faces'] = _current_face_map(lod.orig, lab, draft.get('user_locked') or {})
    draft['updated'] = _now()
    draft['log'].append({'at': _now(), 'op': 'auto_apply', 'counts': dict(counts),
                         'total_draft_faces': len(draft['faces'])})
    _write_json(work / DRAFT_FILE, draft)
    fin = cmd_finalize(work)
    return {'op': 'auto_apply', 'counts': dict(counts), **fin}


def _load_geo_fast(work: Path, lod: C.Lod, lab: np.ndarray, race: str | None) -> dict:
    """Load cached base geometry from `geo_cache.npz` if present and matching `lod.n`, else compute."""
    cp = work / 'geo_cache.npz'
    if cp.is_file():
        try:
            with np.load(cp, allow_pickle=False) as z:
                if len(z['d_base']) == lod.n:
                    return {
                        'base_aligned': True,
                        'd_base': z['d_base'],
                        'd_base_centroid': z['d_base_centroid'],
                        'd_base_excess': z['d_base_excess'],
                        'base_ndot': z['base_ndot'],
                        'base_ndot_smooth': z['base_ndot_smooth'],
                        'limb_axis_dot': z['limb_axis_dot'],
                        'back_ray_garment': z['back_ray_garment'].astype(bool),
                        'raw_rgb_weight': z['raw_rgb_weight'],
                        'raw_rgb_role': np.asarray(z['raw_rgb_role'], dtype=object),
                    }
        except Exception:
            pass
    return GP.compute_base_geometry(lod, lab=lab, race=race, compute_back_rays=False)


def cmd_sweep_seam_rims(work: Path, ids: list[int] | None = None, min_angle: float = 55.0,
                        reason: str = 'paint perpendicular armor-meets-skin rim') -> dict:
    """Paint currently-exposed perpendicular armor-meets-skin rim clusters (as reported by `status`
    under `remaining_seam_rims`) using per-face smooth garment / raw-RGB band roles.
    Pass `ids` (1-based indices from `remaining_seam_rims`) to paint only confirmed rims."""
    work = Path(work).resolve()
    draft, lod, lab = _load_draft(work)
    locked = {int(k) for k in draft.get('user_locked') or {}}
    mod = str(draft.get('module') or 'body_armor')
    geo = _load_geo_fast(work, lod, lab, draft.get('race'))
    rims = GP.find_seam_rim_patches(lod, lab, geo, module=mod, locked=locked)
    wanted = set(ids) if ids else None
    changed = []
    by_role = Counter()
    applied_ids = []
    for idx, pt in enumerate(rims, 1):
        if wanted is not None and idx not in wanted:
            continue
        if wanted is None and pt['angle_deg'] < min_angle:
            continue
        applied_ids.append(idx)
        for fi, r in pt['face_roles'].items():
            if fi not in locked and r in draft['roles'] and str(lab[fi]) != r:
                lab[fi] = r
                changed.append(fi)
                by_role[r] += 1
    draft['faces'] = _current_face_map(lod.orig, lab, draft.get('user_locked') or {})
    draft['updated'] = _now()
    draft['log'].append({'at': _now(), 'op': 'sweep_seam_rims', 'rim_ids': applied_ids,
                         'faces': sorted(changed), 'reason': reason})
    _write_json(work / DRAFT_FILE, draft)
    return {
        'op': 'sweep_seam_rims',
        'applied_rim_ids': applied_ids,
        'painted_faces': len(changed),
        'by_role': dict(by_role),
        'total_draft_faces': len(draft['faces']),
    }


def cmd_status(work: Path, top: int = 20) -> dict:
    draft, lod, lab = _load_draft(work)
    faces = draft.get('faces') or {}
    locked = {int(k) for k in draft.get('user_locked') or {}}
    open_sandals = bool(((draft.get('set_design') or {}).get('features') or {}).get('open_sandals', False))
    # Count remaining isolated enclosed red islands in the current draft (fast pure-numpy BFS)
    encl_islands, encl_faces = 0, 0
    try:
        comp_id, comp_size = GP.base_component_sizes(lod, lab)
        bp = np.array([str(x) for x in lod.body_part], dtype=object)
        tot_area = float(lod.area.sum()) or 1.0
        by_cid: dict[int, list[int]] = {}
        for i in range(lod.n):
            cid = int(comp_id[i])
            if cid >= 0 and comp_size[i] <= 20 and i not in locked:
                by_cid.setdefault(cid, []).append(i)
        for comp in by_cid.values():
            if float(lod.area[comp].sum()) / tot_area > 0.012:
                continue
            parts = {bp[i] for i in comp}
            if parts & GP.ANCHOR_PARTS or (open_sandals and 'foot.r' in parts):
                continue
            if draft.get('module') == 'right_gauntlet_boot' and any(p.endswith('.l') or p in ('neck.x', 'spine_01.x', 'root.x') for p in parts):
                continue
            if any(lab[nb] != 'base' for x in comp for nb, _ in lod.nb[x]):
                encl_islands += 1
                encl_faces += len(comp)
    except Exception:
        pass
    # Dynamically detect remaining perpendicular armor-meets-skin rims on the CURRENT draft labels
    # (catches underside/cuff rims newly exposed AFTER painting PRIOR_RGB skirt hems / sleeves!)
    rem_rims = []
    rem_rim_faces = 0
    try:
        geo = _load_geo_fast(work, lod, lab, draft.get('race'))
        rims = GP.find_seam_rim_patches(lod, lab, geo, module=str(draft.get('module') or 'body_armor'), locked=locked)
        for idx, pt in enumerate(rims[:12], 1):
            rem_rim_faces += len(pt['faces'])
            rem_rims.append({
                'id': idx,
                'n_faces': len(pt['faces']),
                'body_part': pt['body_part'],
                'major_role': pt['major_role'],
                'angle_deg': pt['angle_deg'],
                'd_centroid_mm': pt['d_centroid_mm'],
                'axis_dot': pt['axis_dot'],
                'faces': pt['faces'],
            })
    except Exception:
        pass
    patches = []
    for pt in (draft.get('patches') or [])[:top]:
        patches.append({
            'patch': pt['patch'], 'n_faces': pt['n_faces'], 'role': pt['role'],
            'candidates': pt.get('candidates')[:3], 'body_part': pt.get('body_part'),
            'score_max': pt.get('score_max'), 'reasons': pt.get('reasons'),
            'faces': pt['faces'],
        })
    return {
        'unit': f"{draft['set']}/{draft['race']}/{draft['module']}/lod_{draft['lod']}",
        'face_count': draft['face_count'], 'roles': draft['roles'],
        'user_locked_faces': len(draft.get('user_locked') or {}),
        'gnn': draft.get('gnn'),
        'current_draft_edits': len(faces),
        'remaining_enclosed_red_islands': encl_islands,
        'remaining_enclosed_red_faces': encl_faces,
        'remaining_seam_rim_faces': rem_rim_faces,
        'remaining_seam_rims': rem_rims,
        'set_design': draft.get('set_design'),
        'top_micro_patches': patches,
    }


def _parse_ints(text: str) -> list[int]:
    return [int(x.strip()) for x in str(text).split(',') if x.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_init = sub.add_parser('init')
    p_init.add_argument('module_dir')
    p_init.add_argument('--lod', required=True)
    p_init.add_argument('--work', required=True)
    p_init.add_argument('--set-design')
    p_init.add_argument('--cross-race-prior', help='optional .npz with `prior` (N, 5) from cross_race.py')
    p_init.add_argument('--no-gnn', action='store_true')
    p_init.add_argument('--auto-apply-gnn', action='store_true', help='apply high-confidence GNN predictions automatically before review (default: rank & propose only)')
    p_init.add_argument('--no-render', action='store_true')
    p_init.add_argument('--top', type=int, default=48)

    p_st = sub.add_parser('status')
    p_st.add_argument('--work', required=True)
    p_st.add_argument('--top', type=int, default=20)

    p_rv = sub.add_parser('render_view')
    p_rv.add_argument('--work', required=True)
    p_rv.add_argument('--patch', type=int)
    p_rv.add_argument('--face', type=int)
    p_rv.add_argument('--part')
    p_rv.add_argument('--preset')
    p_rv.add_argument('--azim', type=float)
    p_rv.add_argument('--elev', type=float)
    p_rv.add_argument('--zoom', type=float, default=1.0)
    p_rv.add_argument('--label-faces', action='store_true')
    p_rv.add_argument('--modes', default='flat,clay,texture,clearance')
    p_rv.add_argument('--out')

    p_pf = sub.add_parser('paint_faces')
    p_pf.add_argument('--work', required=True)
    p_pf.add_argument('--faces', required=True)
    p_pf.add_argument('--role', required=True)
    p_pf.add_argument('--reason', default='')

    p_pp = sub.add_parser('paint_patch')
    p_pp.add_argument('--work', required=True)
    p_pp.add_argument('--patch', type=int, required=True)
    p_pp.add_argument('--role', required=True)
    p_pp.add_argument('--reason', default='')

    p_fl = sub.add_parser('flood_to_crease')
    p_fl.add_argument('--work', required=True)
    p_fl.add_argument('--seed', required=True)
    p_fl.add_argument('--role', required=True)
    p_fl.add_argument('--crease-deg', type=float, default=28.0)
    p_fl.add_argument('--concave-only', action='store_true')
    p_fl.add_argument('--any-role', action='store_true')
    p_fl.add_argument('--max-faces', type=int, default=30)
    p_fl.add_argument('--reason', default='')

    p_fe = sub.add_parser('fill_enclosed')
    p_fe.add_argument('--work', required=True)
    p_fe.add_argument('--max-faces', type=int, default=20)
    p_fe.add_argument('--reason', default='')

    p_sr = sub.add_parser('sweep_seam_rims')
    p_sr.add_argument('--work', required=True)
    p_sr.add_argument('--ids', help='comma-separated 1-based rim IDs from status remaining_seam_rims')
    p_sr.add_argument('--min-angle', type=float, default=55.0)
    p_sr.add_argument('--reason', default='paint perpendicular armor-meets-skin rim')

    p_aa = sub.add_parser('auto_apply')
    p_aa.add_argument('--work', required=True)

    p_rev = sub.add_parser('revert_faces')
    p_rev.add_argument('--work', required=True)
    p_rev.add_argument('--faces')
    p_rev.add_argument('--patch', type=int)
    p_rev.add_argument('--all-gnn', action='store_true')
    p_rev.add_argument('--reason', default='')

    p_rd = sub.add_parser('render_diff')
    p_rd.add_argument('--work', required=True)

    p_fin = sub.add_parser('finalize')
    p_fin.add_argument('--work', required=True)

    a = ap.parse_args(argv)
    work_path = Path(a.work).resolve()
    if a.cmd == 'init':
        res = cmd_init(Path(a.module_dir).resolve(), a.lod, work_path,
                       set_design_path=Path(a.set_design).resolve() if a.set_design else None,
                       use_gnn=not a.no_gnn, auto_apply_gnn=a.auto_apply_gnn, render_sheets=not a.no_render,
                       top_patches=a.top, cross_race_prior_path=Path(a.cross_race_prior).resolve() if a.cross_race_prior else None)
    elif a.cmd == 'status':
        res = cmd_status(work_path, a.top)
    elif a.cmd == 'render_view':
        res = cmd_render_view(work_path, patch_id=a.patch, face_id=a.face, body_part=a.part,
                              preset=a.preset, azim=a.azim, elev=a.elev, zoom=a.zoom,
                              label_faces=a.label_faces, modes=tuple(x.strip() for x in a.modes.split(',') if x.strip()),
                              out_name=a.out)
    elif a.cmd == 'paint_faces':
        res = cmd_paint_faces(work_path, _parse_ints(a.faces), a.role, a.reason)
    elif a.cmd == 'paint_patch':
        res = cmd_paint_patch(work_path, a.patch, a.role, a.reason)
    elif a.cmd == 'flood_to_crease':
        res = cmd_flood_to_crease(work_path, _parse_ints(a.seed), a.role, crease_deg=a.crease_deg,
                                  concave_only=a.concave_only, same_role_only=not a.any_role,
                                  max_faces=a.max_faces, reason=a.reason)
    elif a.cmd == 'fill_enclosed':
        res = cmd_fill_enclosed(work_path, max_faces=a.max_faces, reason=a.reason)
    elif a.cmd == 'sweep_seam_rims':
        res = cmd_sweep_seam_rims(work_path, ids=_parse_ints(a.ids) if a.ids else None,
                                  min_angle=a.min_angle, reason=a.reason)
    elif a.cmd == 'auto_apply':
        res = cmd_auto_apply(work_path)
    elif a.cmd == 'revert_faces':
        res = cmd_revert_faces(work_path, _parse_ints(a.faces) if a.faces else None, a.patch, a.all_gnn, a.reason)
    elif a.cmd == 'render_diff':
        res = cmd_render_diff(work_path)
    else:
        res = cmd_finalize(work_path)
    print(json.dumps(res, indent=1))


if __name__ == '__main__':
    main()
