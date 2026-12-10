#!/usr/bin/env python3
"""Non-destructive LOD / Decimation A/B Trial runner for the preview app's LOD Lab (2026-12-06).

Reads immutable files from `models/<set>/<job>/<race>/<module>/` (and `wearcut/prep/prep.npz` from the
module folder or offload drive) and writes trial GLBs + `trial.json` ONLY under
`<root>/experiments/lod_ab_trial/<set>__<job>__<race>__<module>/`.

Supports side-by-side A/B comparison of:
  * Existing standard & colour LODs (0p4, 0p2, 0p8c, 0p4c, 0p2c)
  * Recommendation B (`cleanup_existing`): Stage-2 constrained short-edge collapse + same-role quality flips
    on ANY existing or already-approved LOD (works even without high-poly prep.npz!)
  * Recommendation A (`attr_qem_0p8`, `attr_qem_0p4`, `attr_qem_0p2`, `attr_qem_clean_0p4`):
    single-pass smooth manifold attribute-guided QEM (no border_ridge spike, asymmetric role weights)
  * Recommendation C (+ A [+ B]) (`budget_qem`, `budget_qem_clean`):
    budget-guided smooth attribute-guided QEM binary-searching `err` to hit a target wearable triangle band.

Exports GLBs directly with `wearcut.write_glb` (~0.02s, no Blender startup) so a full multi-method trial
completes in a few seconds. If the app server runs without numpy/scipy, delegates to the pipeline's numeric
Python interpreter automatically.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT_DEFAULT = HERE.parents[2]
TRIPO = ROOT_DEFAULT / 'tools' / 'tripo_pipeline'
for _p in (HERE.parent, HERE, TRIPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import auto_lod  # noqa: E402
import lod_levels  # noqa: E402
import portable  # noqa: E402
import serve  # noqa: E402

TRIAL_ROOT_REL = 'experiments/lod_ab_trial'
SAFE_SEG = re.compile(r'^[A-Za-z0-9._-]+$')

METHOD_CATALOG = [
    {'id': 'cleanup_existing', 'group': 'stage2', 'label': 'Stage-2 cleanup (on current LOD)',
     'desc': 'Rec B: constrained short-edge collapse + flat same-role edge flips on an existing/approved LOD (no high-poly needed).',
     'needs_hp': False, 'default_on': True},
    {'id': 'attr_qem_0p4', 'group': 'attr_qem', 'label': 'Smooth attr-QEM 0.4%',
     'desc': 'Rec A: single-pass manifold attribute QEM (no border_ridge, stronger weight on yellow/trim).',
     'needs_hp': True, 'default_on': True},
    {'id': 'attr_qem_clean_0p4', 'group': 'attr_qem', 'label': 'Smooth attr-QEM 0.4% + Cleanup',
     'desc': 'Rec A + B: smooth attr-QEM 0.4% followed by Stage-2 short-edge & sliver cleanup.',
     'needs_hp': True, 'default_on': True},
    {'id': 'budget_qem', 'group': 'budget', 'label': 'Budget-guided attr-QEM',
     'desc': 'Rec C (+ A): binary-searches geometric error with smooth attr-QEM to land in the target wearable triangle band.',
     'needs_hp': True, 'default_on': True},
    {'id': 'budget_qem_clean', 'group': 'budget', 'label': 'Budget-guided attr-QEM + Cleanup',
     'desc': 'Rec C + A + B: budget-guided smooth attr-QEM followed by Stage-2 cleanup.',
     'needs_hp': True, 'default_on': True},
    {'id': 'attr_qem_0p8', 'group': 'attr_qem', 'label': 'Smooth attr-QEM 0.8%',
     'desc': 'Rec A at coarser 0.8% error (for very dense chainmail/scales).',
     'needs_hp': True, 'default_on': False},
    {'id': 'attr_qem_0p2', 'group': 'attr_qem', 'label': 'Smooth attr-QEM 0.2%',
     'desc': 'Rec A at finer 0.2% error (for intricate trim/buttons).',
     'needs_hp': True, 'default_on': False},
]
METHOD_IDS = {m['id'] for m in METHOD_CATALOG}

DEFAULT_PARAMS = {
    'base_mult': 1.2,
    'trim_mult': 4.5,
    'budget_lo': None,     # None -> module default (1200 body/outfit, 700 gloves+boots)
    'budget_hi': None,     # None -> module default (1850 body/outfit, 1200 gloves+boots)
    'min_edge_frac': 0.0045,
    'cleanup_source_lod': None,  # None -> unit's saved/approved LOD else 0p4c else 0p4
}


def _check_seg(val: str, name: str) -> str:
    if not isinstance(val, str) or not val or not SAFE_SEG.match(val) or val in ('.', '..'):
        raise ValueError(f'Invalid {name}: {val!r}')
    return val


def resolve_module_dir(root: Path, set_name: str, job: str, race: str, module: str) -> Path:
    s = _check_seg(set_name, 'set')
    j = _check_seg(job, 'job')
    r = _check_seg(race, 'race')
    m = _check_seg(module, 'module')
    mod_dir = (Path(root) / 'models' / s / j / r / m).resolve()
    models_root = (Path(root) / 'models').resolve()
    try:
        mod_dir.relative_to(models_root)
    except ValueError as exc:
        raise ValueError('Module path escapes models/') from exc
    if not (mod_dir / 'reduced' / 'manifest.json').is_file():
        raise FileNotFoundError(f'Reduced module not found: {s}/{j}/{r}/{m}')
    return mod_dir


def trial_dir_for(root: Path, set_name: str, job: str, race: str, module: str) -> Path:
    key = f'{_check_seg(set_name, "set")}__{_check_seg(job, "job")}__{_check_seg(race, "race")}__{_check_seg(module, "module")}'
    return Path(root) / TRIAL_ROOT_REL / key


def _read_json(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding='utf-8-sig'))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _unit_saved_or_approved_lod(root: Path, set_name: str, job: str, race: str, module: str) -> tuple[str | None, str]:
    """Return (lod, stage_tag) for a module from pipeline_v2.json or chosen_lod.json."""
    sdir = Path(root) / 'models' / set_name
    pv = _read_json(sdir / 'pipeline_v2.json') or {}
    la = pv.get('lod_approval') or {}
    aa = pv.get('aligned_approval') or {}
    stage = 'completed' if ((sdir / 'ready.json').is_file() or aa.get('time')) else ('aligned' if la.get('time') else '3d')
    units = la.get('units') or {}
    ukey = f'{race}/{module}'
    if ukey in units and isinstance(units[ukey], dict) and units[ukey].get('job') == job and units[ukey].get('lod'):
        return str(units[ukey]['lod']), stage
    cl = _read_json(sdir / job / race / module / 'chosen_lod.json') or {}
    if cl.get('lod'):
        return str(cl['lod']), stage
    return None, stage


def list_modules(root: Path) -> dict:
    """List selectable sets/modules for the LOD Lab dropdown (fast scan using manifest.json)."""
    root = Path(root).resolve()
    models = root / 'models'
    trial_root = root / TRIAL_ROOT_REL
    cached_keys = {p.name for p in trial_root.iterdir() if p.is_dir() and (p / 'trial.json').is_file()} if trial_root.is_dir() else set()
    sets_out = []
    if models.is_dir():
        for sdir in sorted(models.iterdir()):
            if not sdir.is_dir():
                continue
            pv = _read_json(sdir / 'pipeline_v2.json') or {}
            la = pv.get('lod_approval') or {}
            aa = pv.get('aligned_approval') or {}
            stage = 'completed' if ((sdir / 'ready.json').is_file() or aa.get('time')) else ('aligned' if la.get('time') else '3d')
            la_units = la.get('units') or {}
            units = []
            # Pick newest job per (race, module) or pinned job
            by_rm: dict[tuple[str, str], tuple[float, Path]] = {}
            for mfp in sdir.glob('*/*/*/reduced/manifest.json'):
                md = mfp.parent.parent
                rm = (md.parent.name, md.name)
                try:
                    mt = mfp.stat().st_mtime
                except OSError:
                    mt = 0.0
                pin_job = (la_units.get(f'{rm[0]}/{rm[1]}') or {}).get('job') if isinstance(la_units.get(f'{rm[0]}/{rm[1]}'), dict) else None
                if pin_job and md.parent.parent.name == pin_job:
                    by_rm[rm] = (float('inf'), md)
                elif rm not in by_rm or mt > by_rm[rm][0]:
                    by_rm[rm] = (mt, md)
            if not by_rm:
                continue
            has_c_any = False
            for (race, mod), (_, md) in sorted(by_rm.items()):
                job = md.parent.parent.name
                red = md / 'reduced'
                has_c = (red / 'colour_lods.json').is_file()
                if has_c:
                    has_c_any = True
                lod, _ = _unit_saved_or_approved_lod(root, sdir.name, job, race, mod)
                tkey = f'{sdir.name}__{job}__{race}__{mod}'
                units.append({
                    'race': race, 'module': mod, 'job': job,
                    'lod': lod, 'has_colour': has_c,
                    'has_trial': tkey in cached_keys,
                })
            sets_out.append({
                'set': sdir.name, 'stage': stage, 'has_colour': has_c_any,
                'units': units,
            })
    return {'sets': sets_out, 'methods': METHOD_CATALOG, 'defaults': DEFAULT_PARAMS}


def _existing_entries(root: Path, mod_dir: Path, set_name: str, job: str, race: str, module: str) -> list[dict]:
    """Quick list of existing LODs on disk for a module (no geometry parsing required)."""
    red = mod_dir / 'reduced'
    mf = _read_json(red / 'manifest.json') or {}
    cl = _read_json(red / 'colour_lods.json') or {}
    std_lvs = mf.get('levels') or {}
    col_lvs = cl.get('levels') or {}
    out = []
    for lv in lod_levels.present(red):
        glb = red / f'lod_error_{lv}.glb'
        wglb = red / f'lod_error_{lv}__wearable.glb'
        ent = (col_lvs.get(lv) if lod_levels.is_colour(lv) else std_lvs.get(lv)) or {}
        surf = ent.get('surface') if isinstance(ent.get('surface'), dict) else {}
        out.append({
            'id': f'existing_{lv}',
            'lod': lv,
            'label': f'Existing {lod_levels.label(lv)}',
            'kind': 'existing',
            'url': serve.rel_url(root, glb),
            'wearable_url': serve.rel_url(root, wglb) if wglb.is_file() else None,
            'triangles': ent.get('triangles'),
            'wearable_triangles': ent.get('wearable_triangles'),
            'normal_p90_deg': round(float(surf['normal_error_p90_degrees']), 1) if isinstance(surf.get('normal_error_p90_degrees'), (int, float)) else None,
        })
    return out


def get_unit_view(root: Path, set_name: str, job: str, race: str, module: str) -> dict:
    """GET /api/v2/lod_trial?set=...&job=...&race=...&module=..."""
    root = Path(root).resolve()
    mod_dir = resolve_module_dir(root, set_name, job, race, module)
    lod_saved, stage = _unit_saved_or_approved_lod(root, set_name, job, race, module)
    alod = auto_lod.pick_for_unit(mod_dir, module)
    existing = _existing_entries(root, mod_dir, set_name, job, race, module)
    tdir = trial_dir_for(root, set_name, job, race, module)
    cached = _read_json(tdir / 'trial.json')
    # Check if high-poly prep.npz + wearcut/labels.npz exist (locally or offload)
    import colour_lod as cl_mod
    prep_path, prep_where = cl_mod.find_input(mod_dir, 'wearcut/prep/prep.npz')
    has_labels = (mod_dir / 'wearcut' / 'labels.npz').is_file()
    has_hp = bool(prep_path and has_labels)
    default_budget = {'outfit': [1200, 1850], 'body_armor': [1200, 1900], 'right_gauntlet_boot': [700, 1200]}.get(module, [1200, 1850])
    return {
        'ok': True,
        'unit': {
            'set': set_name, 'job': job, 'race': race, 'module': module,
            'stage': stage, 'lod': lod_saved, 'auto_lod': alod,
            'has_hp': has_hp, 'prep_from': prep_where if prep_path else None,
            'default_budget': default_budget,
        },
        'existing': existing,
        'trial': cached,
        'methods': METHOD_CATALOG,
        'defaults': DEFAULT_PARAMS,
    }


def _params_hash(params: dict) -> str:
    blob = json.dumps(params, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def _run_numeric_trial(root: Path, set_name: str, job: str, race: str, module: str, methods: list[str], params: dict, force: bool = False) -> dict:
    """Run requested trial methods in-process (requires numpy + scipy)."""
    import numpy as np
    import colour_lod as cl_mod
    import mesh_cleanup as mc
    import segment_first as sf
    import wearcut as wc
    import wearcut_rules as R

    t_start = time.monotonic()
    root = Path(root).resolve()
    mod_dir = resolve_module_dir(root, set_name, job, race, module)
    red = mod_dir / 'reduced'
    tdir = trial_dir_for(root, set_name, job, race, module)
    tdir.mkdir(parents=True, exist_ok=True)
    mf = _read_json(red / 'manifest.json')
    if not mf:
        raise ValueError('Missing reduced/manifest.json')
    pal = wc.palette_from_dict(R.palette_dict(mf))
    mat_names = list(pal.material_names())
    mat_rgb = np.asarray(pal.material_srgb(), np.float64)
    role_names = ['base'] + list(pal.roles)
    K = len(pal.roles)

    lod_saved, stage = _unit_saved_or_approved_lod(root, set_name, job, race, module)
    alod = auto_lod.pick_for_unit(mod_dir, module)
    p = dict(DEFAULT_PARAMS, **(params or {}))
    default_band = sf.BUDGET_BANDS.get(module, (1200, 1850))
    b_lo = int(p['budget_lo']) if p.get('budget_lo') else default_band[0]
    b_hi = int(p['budget_hi']) if p.get('budget_hi') else default_band[1]
    if b_lo >= b_hi:
        b_hi = b_lo + 300
    base_mult = float(p.get('base_mult', 1.2))
    trim_mult = float(p.get('trim_mult', 4.5))
    min_edge_frac = float(p.get('min_edge_frac', 0.0045))

    # Decide which existing LOD to clean for `cleanup_existing`
    present_lods = lod_levels.present(red)
    clean_src_lv = p.get('cleanup_source_lod')
    if not clean_src_lv or clean_src_lv not in present_lods:
        clean_src_lv = lod_saved if (lod_saved in present_lods) else ('0p4c' if '0p4c' in present_lods else ('0p4' if '0p4' in present_lods else present_lods[0]))

    # Load high-poly inputs ONCE if any requested method needs high-poly OR if available for ground-truth yellow recall metrics!
    need_hp = any(m != 'cleanup_existing' for m in methods)
    hp_ctx = None
    prep_path, _ = cl_mod.find_input(mod_dir, 'wearcut/prep/prep.npz')
    if prep_path is not None and (mod_dir / 'wearcut' / 'labels.npz').is_file():
        M = cl_mod.load_inputs(mod_dir)
        lab0, _ = cl_mod.release_prior(M['v'], M['f'], M['lab'], M['src'], M['source_names'], M['colors'], M['cos'], M['pal'])
        v_s, lab, _ = cl_mod.clean_highpoly(M['v'], M['f'], lab0)
        v0, f0 = M['v'], M['f']
        hp_area = cl_mod.tri_area(v0, f0)
        hp_ctx = {
            'M': M, 'v_s': v_s, 'lab': lab, 'v0': v0, 'f0': f0,
            'hp': {'cent': v0[f0].mean(1), 'area': hp_area, 'part': M['part'], 'src': M['src'],
                   'rgb': M['colors'].astype(np.float64).mean(1), 'off_dist': M['off_dist'], 'off_thr': M['off_thr']},
            'hp_tert_area': float(hp_area[lab == 3].sum()),
        }
    elif need_hp:
        raise ValueError('High-poly prep.npz or wearcut/labels.npz is not available for this module (try Stage-2 cleanup on existing LODs instead)')

    def _eval_metrics(V, F, role):
        qm = mc.mesh_quality_metrics(V, F, role, height=2.0)
        extra = {'mixed_pct': None, 'tert_recall_pct': None, 'tert_prec_pct': None}
        if hp_ctx is not None and len(F) > 0:
            t = V[F]
            area = cl_mod.tri_area(V, F)
            votes, _ = sf.cover_votes(t, hp_ctx['hp']['cent'], hp_ctx['hp']['area'], hp_ctx['lab'], K + 1)
            mix = sf.top_share_stats(votes, area)
            extra['mixed_pct'] = round(100.0 * mix['mixed_area_share'], 2)
            if hp_ctx['hp_tert_area'] > 1e-12:
                t_rec = float(votes[role == 3, 3].sum() / hp_ctx['hp_tert_area']) if (role == 3).any() else 0.0
                t_prec = float(votes[role == 3, 3].sum() / max(votes[role == 3].sum(), 1e-20)) if (role == 3).any() else 1.0
                extra['tert_recall_pct'] = round(100.0 * t_rec, 1)
                extra['tert_prec_pct'] = round(100.0 * t_prec, 1)
        return qm | extra

    def _write_pair(stem: str, V, F, role):
        order = np.argsort(role, kind='stable')
        F_ord, r_ord = F[order], role[order]
        v_glb = sf.to_glb(V, mf)
        full_path = tdir / f'{stem}.glb'
        wc.write_glb(full_path, v_glb, F_ord, r_ord, mat_names, mat_rgb)
        wear_mask = r_ord > 0
        wear_path = tdir / f'{stem}__wearable.glb'
        if wear_mask.any():
            vw, fw = wc.compact(V, F_ord[wear_mask])
            wc.write_glb(wear_path, sf.to_glb(vw, mf), fw, r_ord[wear_mask], mat_names, mat_rgb)
        else:
            wear_path = None
        return full_path, wear_path

    # Compute exact quality metrics for existing LODs on disk too so the table compares apples-to-apples!
    existing_rows = []
    for lv in present_lods:
        glb = red / f'lod_error_{lv}.glb'
        wglb = red / f'lod_error_{lv}__wearable.glb'
        gv, gf, names = R.read_glb(glb)
        v_norm = R.from_glb(gv, mf)
        role_e = np.array([mat_names.index(n) if n in mat_names else 0 for n in names], np.int64)
        Ve, Fe, ate = wc.weld_with_attrs(v_norm, gf, 2e-6, role=role_e)
        met = _eval_metrics(Ve, Fe, ate['role'])
        existing_rows.append({
            'id': f'existing_{lv}',
            'lod': lv,
            'label': f'Existing {lod_levels.label(lv)}',
            'kind': 'existing',
            'url': serve.rel_url(root, glb),
            'wearable_url': serve.rel_url(root, wglb) if wglb.is_file() else None,
            'metrics': met,
            'notes': ('current/approved' if lv == lod_saved else '') + (' · auto' if alod.get('lod') == lv else ''),
        })

    # Load previous trial results to allow incremental caching per method+params
    prev = _read_json(tdir / 'trial.json') or {}
    prev_map = {r['id']: r for r in (prev.get('results') or []) if isinstance(r, dict) and r.get('id')}

    def _run_one(mid: str) -> dict:
        t0 = time.monotonic()
        if mid == 'cleanup_existing':
            mparams = {'cleanup_source_lod': clean_src_lv, 'min_edge_frac': min_edge_frac}
            pkey = _params_hash(mparams)
            if not force and mid in prev_map and prev_map[mid].get('pkey') == pkey and (tdir / f'{mid}.glb').is_file():
                return prev_map[mid]
            src_glb = red / f'lod_error_{clean_src_lv}.glb'
            gv, gf, names = R.read_glb(src_glb)
            v_norm = R.from_glb(gv, mf)
            role_e = np.array([mat_names.index(n) if n in mat_names else 0 for n in names], np.int64)
            Ve, Fe, ate = wc.weld_with_attrs(v_norm, gf, 2e-6, role=role_e)
            cres = mc.cleanup_mesh(Ve, Fe, role=ate['role'], height=2.0, min_edge_frac=min_edge_frac)
            fp, wp = _write_pair(mid, cres.V, cres.F, cres.role)
            met = _eval_metrics(cres.V, cres.F, cres.role)
            return {
                'id': mid, 'label': f'Stage-2 cleanup ({lod_levels.label(clean_src_lv)})', 'kind': 'trial',
                'pkey': pkey, 'params': mparams,
                'url': serve.rel_url(root, fp), 'wearable_url': serve.rel_url(root, wp) if wp else None,
                'metrics': met,
                'notes': f"collapsed {cres.info['collapsed_edges']} edges, flipped {cres.info['flipped_edges']}",
                'seconds': round(time.monotonic() - t0, 2),
            }

        # High-poly methods (attr_qem / budget_qem, with or without Stage-2 cleanup)
        if mid.startswith('attr_qem'):
            frac_map = {'attr_qem_0p8': 0.008, 'attr_qem_0p4': 0.004, 'attr_qem_clean_0p4': 0.004, 'attr_qem_0p2': 0.002}
            frac = frac_map[mid]
            do_clean = 'clean' in mid
            mparams = {'mode': 'attr_qem', 'fraction': frac, 'base_mult': base_mult, 'trim_mult': trim_mult,
                       'cleanup': do_clean, 'min_edge_frac': min_edge_frac if do_clean else None}
            pkey = _params_hash(mparams)
            if not force and mid in prev_map and prev_map[mid].get('pkey') == pkey and (tdir / f'{mid}.glb').is_file():
                return prev_map[mid]
            L = cl_mod.reduce_level(
                hp_ctx['v_s'], hp_ctx['f0'], hp_ctx['lab'], frac, hp_ctx['hp'], K,
                {'simplify_mode': 'attr_qem', 'attr_base_mult': base_mult, 'attr_trim_mult': trim_mult, 'attr_ridge_mult': 0.0},
                role_names=role_names, module=module,
            )
            V, F, role_o = L['V'], L['F'], L['role']
            note = f'err {frac*100:.1f}%, mult {base_mult:g}/{trim_mult:g}'
            if do_clean:
                cres = mc.cleanup_mesh(V, F, role=role_o, height=2.0, min_edge_frac=min_edge_frac)
                V, F, role_o = cres.V, cres.F, cres.role
                note += f" · col {cres.info['collapsed_edges']}, flip {cres.info['flipped_edges']}"
            fp, wp = _write_pair(mid, V, F, role_o)
            met = _eval_metrics(V, F, role_o)
            lbl = next((m['label'] for m in METHOD_CATALOG if m['id'] == mid), mid)
            return {
                'id': mid, 'label': lbl, 'kind': 'trial', 'pkey': pkey, 'params': mparams,
                'url': serve.rel_url(root, fp), 'wearable_url': serve.rel_url(root, wp) if wp else None,
                'metrics': met, 'notes': note, 'seconds': round(time.monotonic() - t0, 2),
            }

        if mid in ('budget_qem', 'budget_qem_clean'):
            do_clean = mid == 'budget_qem_clean'
            mparams = {'mode': 'budget_qem', 'budget': [b_lo, b_hi], 'base_mult': base_mult, 'trim_mult': trim_mult,
                       'cleanup': do_clean, 'min_edge_frac': min_edge_frac if do_clean else None}
            pkey = _params_hash(mparams)
            if not force and mid in prev_map and prev_map[mid].get('pkey') == pkey and (tdir / f'{mid}.glb').is_file():
                return prev_map[mid]
            L = cl_mod.reduce_level(
                hp_ctx['v_s'], hp_ctx['f0'], hp_ctx['lab'], 0.004, hp_ctx['hp'], K,
                {'simplify_mode': 'budget_qem', 'budget_target': [b_lo, b_hi], 'attr_base_mult': base_mult, 'attr_trim_mult': trim_mult},
                role_names=role_names, module=module,
            )
            V, F, role_o = L['V'], L['F'], L['role']
            rinfo = L['info']['reduction']
            note = f"auto err {rinfo['fraction_used']*100:.2f}% ({rinfo['iterations']} iters, target {b_lo}–{b_hi})"
            if do_clean:
                cres = mc.cleanup_mesh(V, F, role=role_o, height=2.0, min_edge_frac=min_edge_frac)
                V, F, role_o = cres.V, cres.F, cres.role
                note += f" · col {cres.info['collapsed_edges']}, flip {cres.info['flipped_edges']}"
            fp, wp = _write_pair(mid, V, F, role_o)
            met = _eval_metrics(V, F, role_o)
            lbl = next((m['label'] for m in METHOD_CATALOG if m['id'] == mid), mid)
            return {
                'id': mid, 'label': lbl, 'kind': 'trial', 'pkey': pkey, 'params': mparams,
                'url': serve.rel_url(root, fp), 'wearable_url': serve.rel_url(root, wp) if wp else None,
                'metrics': met, 'notes': note, 'seconds': round(time.monotonic() - t0, 2),
            }

        raise ValueError(f'Unknown trial method: {mid!r}')

    results = []
    for mid in methods:
        if mid not in METHOD_IDS:
            raise ValueError(f'Unknown trial method: {mid!r}')
        results.append(_run_one(mid))

    # Merge with any previously computed methods still on disk so switching checkboxes doesn't lose them
    merged = {r['id']: r for r in prev_map.values() if (tdir / f"{r['id']}.glb").is_file()}
    for r in results:
        merged[r['id']] = r
    ordered = [merged[m['id']] for m in METHOD_CATALOG if m['id'] in merged]

    record = {
        'ok': True,
        'unit': {
            'set': set_name, 'job': job, 'race': race, 'module': module,
            'stage': stage, 'lod': lod_saved, 'auto_lod': alod,
            'has_hp': hp_ctx is not None,
            'default_budget': list(default_band),
        },
        'params': {'base_mult': base_mult, 'trim_mult': trim_mult, 'budget_lo': b_lo, 'budget_hi': b_hi,
                   'min_edge_frac': min_edge_frac, 'cleanup_source_lod': clean_src_lv},
        'existing': existing_rows,
        'results': ordered,
        'seconds': round(time.monotonic() - t_start, 2),
    }
    tmp = tdir / f'trial.json.tmp-{os.getpid()}'
    tmp.write_text(json.dumps(record, indent=1) + '\n', encoding='utf-8')
    os.replace(tmp, tdir / 'trial.json')
    return record


def run_trial(root: Path, body: dict) -> dict:
    """POST /api/v2/lod_trial handler: runs in-process when numpy+scipy are importable, else via pipeline python."""
    if not isinstance(body, dict):
        raise ValueError('Request body must be a JSON object')
    set_name = _check_seg(body.get('set') or '', 'set')
    job = _check_seg(body.get('job') or '', 'job')
    race = _check_seg(body.get('race') or '', 'race')
    module = _check_seg(body.get('module') or '', 'module')
    methods = body.get('methods')
    if not isinstance(methods, list) or not methods:
        methods = [m['id'] for m in METHOD_CATALOG if m['default_on']]
    methods = [str(m) for m in methods]
    bad = [m for m in methods if m not in METHOD_IDS]
    if bad:
        raise ValueError(f'Unknown methods: {bad}')
    params = body.get('params') if isinstance(body.get('params'), dict) else {}
    force = bool(body.get('force'))
    # Validate module exists before spawning anything
    resolve_module_dir(Path(root), set_name, job, race, module)

    try:
        import numpy  # noqa: F401
        import scipy  # noqa: F401
        have_num = True
    except ImportError:
        have_num = False

    if have_num:
        return _run_numeric_trial(Path(root), set_name, job, race, module, methods, params, force=force)

    # Delegate to pipeline numeric Python
    import colour_lod as cl_mod
    py = cl_mod.numeric_python()
    if not py:
        raise RuntimeError('No Python interpreter with numpy + scipy found for LOD trial')
    cmd = [
        py, '-X', 'utf8', str(Path(__file__).resolve()),
        '--root', str(Path(root).resolve()),
        '--set', set_name, '--job', job, '--race', race, '--module', module,
        '--methods', ','.join(methods),
        '--params', json.dumps(params),
    ]
    if force:
        cmd.append('--force')
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    run = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, env=env,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    lines = [ln for ln in (run.stdout or '').splitlines() if ln.strip()]
    if run.returncode != 0 or not lines:
        err = (run.stderr or run.stdout or f'exit {run.returncode}').strip()[-600:]
        raise RuntimeError(f'LOD trial failed: {err}')
    return json.loads(lines[-1])


def main() -> int:
    ap = argparse.ArgumentParser(description='Run non-destructive LOD A/B trial for one module.')
    ap.add_argument('--root', default=str(ROOT_DEFAULT))
    ap.add_argument('--set', dest='set_name', required=True)
    ap.add_argument('--job', required=True)
    ap.add_argument('--race', required=True)
    ap.add_argument('--module', required=True)
    ap.add_argument('--methods', required=True)
    ap.add_argument('--params', default='{}')
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    res = _run_numeric_trial(Path(a.root), a.set_name, a.job, a.race, a.module,
                             [x for x in a.methods.split(',') if x], json.loads(a.params), force=a.force)
    print(json.dumps(res), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
