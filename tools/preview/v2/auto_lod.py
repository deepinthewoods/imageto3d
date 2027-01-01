"""Automatic LOD display default for the 3D tab (2026-12-06; same pattern as auto_amount.py).

Pure display default: NEVER writes chosen_lod.json, NEVER overrides a saved user pick, NEVER approves.
When a reduced unit has no saved `chosen_lod.json`, `catalog.py` shows `pick_for_unit(...)['lod']`
instead of the hardcoded `DEFAULT_LOD = '0p2'`, along with a plain-English `reason` tooltip.

Decision rule (calibrated on the 357 existing modules with colour LODs + user picks):
  * Evaluates wearable triangle budget (`MIN_WEAR` / `MAX_WEAR` / `HIGH_WEAR` per module kind),
    colour-border preservation on standard `0p4` (`mixed_area_share`, `lost_trim_area`, `trim_retention`),
    and surface normal error (`normal_error_p90_degrees`).
  * Prefers standard `0p4` whenever it keeps colour borders and geometry clean (avoiding C-variant
    tiny triangles and polygon bloat).
  * Uses `0p4c` when `0p4` smears/loses yellow/trim detail and `0p4c` fits within budget; drops to
    `0p8c` when `0p4c` (or `0p4`) exceeds the wearable triangle budget; steps up to `0p2` / `0p2c`
    when `0p4` is too sparse/blocky or still drops too much detail.
  * Falls back cleanly to `DEFAULT_LOD` ('0p2') when a module lacks manifest/evidence metrics (e.g.
    minimal test fixtures), keeping all existing tests backwards-compatible.
"""
from __future__ import annotations

import io
import json
import struct
import threading
import zipfile
from pathlib import Path

DEFAULT_LOD = '0p2'

# ---- Tuning knobs (restart server after editing; no rebuild needed) ---------------------------------------
BUDGET = {
    'outfit': {'min': 750, 'max': 2100, 'high': 2600},
    'body_armor': {'min': 750, 'max': 2100, 'high': 2600},
    'right_gauntlet_boot': {'min': 350, 'max': 1350, 'high': 1750},
}
DEFAULT_BUDGET = {'min': 750, 'max': 2100, 'high': 2600}

MAX_MIXED_SHARE = 0.025       # >2.5% area in ambiguous mixed-vote faces (<0.75 top share) -> colour loss
MAX_LOST_TRIM = 0.0022        # >0.22% of total mesh area of tertiary/accent trapped inside non-trim faces
MIN_TRIM_RETENTION = 0.85     # when 0p4c has >= 0.5% tertiary, 0p4 must retain at least 85% of it
TRIM_SIGNIFICANT = 0.005      # 0.5% area counts as significant trim/buttons
MAX_NORMAL_P90_DEG = 27.5     # 0p4 normal error above this with low tris -> prefer finer level

_CACHE: dict[str, tuple[tuple[int, int, int], dict]] = {}
_LOCK = threading.Lock()


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _read_npy_stdlib(raw: bytes) -> tuple[tuple[int, ...], str, bytes]:
    """Minimal stdlib .npy reader for uncompressed numeric arrays (for servers without numpy)."""
    if len(raw) < 10 or raw[:6] != b'\x93NUMPY':
        raise ValueError('not an npy buffer')
    major = raw[6]
    if major == 1:
        hlen = struct.unpack('<H', raw[8:10])[0]
        hstart = 10
    else:
        hlen = struct.unpack('<I', raw[8:12])[0]
        hstart = 12
    header = raw[hstart:hstart + hlen].decode('latin-1')
    # Parse descr and shape safely without ast/eval surprises
    import ast
    meta = ast.literal_eval(header)
    if meta.get('fortran_order'):
        raise ValueError('fortran order unsupported')
    return tuple(meta['shape']), str(meta['descr']), raw[hstart + hlen:]


def _colour_evidence_0p4(npz_path: Path) -> dict | None:
    """Extract {mixed_share, lost_trim, tert_share, accent_share} from lod_error_0p4_colors.npz."""
    if not npz_path.is_file():
        return None
    try:
        import numpy as np  # fast path when numpy is present
        with np.load(npz_path, allow_pickle=False) as z:
            if 'face_area' not in z.files or 'material_id' not in z.files:
                return None
            fa = z['face_area'].astype(np.float64)
            mid = z['material_id'].astype(np.int64)
            tot = float(fa.sum())
            if tot <= 1e-20:
                return None
            tert_share = float(fa[mid == 3].sum() / tot)
            accent_share = float(fa[mid == 4].sum() / tot)
            mixed_share = 0.0
            lost_trim = 0.0
            if 'face_role_vote_share' in z.files:
                vs = z['face_role_vote_share'].astype(np.float64)
                if vs.ndim == 2 and len(vs) == len(fa):
                    mixed_share = float(fa[vs.max(axis=1) < 0.75].sum() / tot)
                    if vs.shape[1] > 3:
                        lost_trim += float((fa[mid != 3] * vs[mid != 3, 3]).sum() / tot)
                    if vs.shape[1] > 4:
                        lost_trim += float((fa[mid != 4] * vs[mid != 4, 4]).sum() / tot)
            return {
                'mixed_share': round(mixed_share, 5),
                'lost_trim': round(lost_trim, 5),
                'tert_share': round(tert_share, 5),
                'accent_share': round(accent_share, 5),
            }
    except ImportError:
        pass
    except Exception:
        return None

    # Pure-stdlib fallback (zipfile + struct)
    try:
        with zipfile.ZipFile(npz_path, 'r') as zf:
            names = set(zf.namelist())
            if 'face_area.npy' not in names or 'material_id.npy' not in names:
                return None
            fa_shape, fa_d, fa_b = _read_npy_stdlib(zf.read('face_area.npy'))
            mi_shape, mi_d, mi_b = _read_npy_stdlib(zf.read('material_id.npy'))
            n = fa_shape[0]
            if n == 0 or mi_shape[0] != n:
                return None
            fa_fmt = '<' + ('d' if fa_d.endswith('f8') else 'f') * n
            mi_fmt = '<' + ('q' if mi_d.endswith('i8') else 'i') * n
            fa = struct.unpack(fa_fmt, fa_b[:struct.calcsize(fa_fmt)])
            mid = struct.unpack(mi_fmt, mi_b[:struct.calcsize(mi_fmt)])
            tot = sum(fa)
            if tot <= 1e-20:
                return None
            tert_share = sum(a for a, m in zip(fa, mid) if m == 3) / tot
            accent_share = sum(a for a, m in zip(fa, mid) if m == 4) / tot
            mixed_share = 0.0
            lost_trim = 0.0
            if 'face_role_vote_share.npy' in names:
                vs_shape, vs_d, vs_b = _read_npy_stdlib(zf.read('face_role_vote_share.npy'))
                if len(vs_shape) == 2 and vs_shape[0] == n:
                    k = vs_shape[1]
                    vs_fmt = '<' + ('d' if vs_d.endswith('f8') else 'f') * (n * k)
                    vals = struct.unpack(vs_fmt, vs_b[:struct.calcsize(vs_fmt)])
                    for i in range(n):
                        row = vals[i * k:(i + 1) * k]
                        if max(row) < 0.75:
                            mixed_share += fa[i]
                        if k > 3 and mid[i] != 3:
                            lost_trim += fa[i] * row[3]
                        if k > 4 and mid[i] != 4:
                            lost_trim += fa[i] * row[4]
                    mixed_share /= tot
                    lost_trim /= tot
            return {
                'mixed_share': round(mixed_share, 5),
                'lost_trim': round(lost_trim, 5),
                'tert_share': round(tert_share, 5),
                'accent_share': round(accent_share, 5),
            }
    except Exception:
        return None


def _wear_tris(entry: dict | None) -> int | None:
    if not isinstance(entry, dict):
        return None
    wt = entry.get('wearable_triangles')
    if isinstance(wt, int) and wt > 0:
        return wt
    t = entry.get('triangles')
    return t if isinstance(t, int) and t > 0 else None


def decide(manifest: dict | None, colour_rec: dict | None, ev4: dict | None,
           module: str = '', available: list[str] | tuple[str, ...] | None = None) -> dict:
    """Pure decision logic: returns {'lod': str, 'reason': str, 'metrics': dict, 'auto': bool}."""
    avail_set = set(available or ())
    std_lvs = (manifest or {}).get('levels') if isinstance(manifest, dict) else None
    col_lvs = (colour_rec or {}).get('levels') if isinstance(colour_rec, dict) else None
    # User decision 2026-12-06: smooth attr-QEM + Stage-2 cleanup at 0.4% (0p4c) and 0.2% (0p2c) is the
    # standard pipeline, with 0.4% (0p4c) as the default (and 0p2c selectable). When colour_lods.json was
    # built with smooth attr_qem + stage2_cleanup and 0p4c is present, always default to 0p4c.
    # User decision 2026-12-16: always prefer colour-guided C levels (`0p4c` default, `0p2c` when fine yellow
    # detail requires it) over non-C levels whenever C levels are present.
    c_params = (colour_rec or {}).get('params') if isinstance(colour_rec, dict) else None
    if isinstance(col_lvs, dict) and isinstance(col_lvs.get('0p4c'), dict) and (not avail_set or '0p4c' in avail_set):
        wt4c_s = _wear_tris(col_lvs.get('0p4c'))
        wt_txt = f' · {wt4c_s:,} wear tris' if wt4c_s is not None else ''
        smooth = isinstance(c_params, dict) and c_params.get('simplify_mode') == 'attr_qem' and c_params.get('stage2_cleanup')
        tag = 'smooth attr-QEM + cleanup default' if smooth else 'colour-guided C default'
        return {'lod': '0p4c', 'reason': f'0.4C{wt_txt} ({tag})',
                'metrics': {'wt4c': wt4c_s, 'smooth_cleanup': bool(smooth)}, 'auto': True}
    if isinstance(col_lvs, dict) and isinstance(col_lvs.get('0p2c'), dict) and (not avail_set or '0p2c' in avail_set):
        wt2c_s = _wear_tris(col_lvs.get('0p2c'))
        wt_txt = f' · {wt2c_s:,} wear tris' if wt2c_s is not None else ''
        return {'lod': '0p2c', 'reason': f'0.2C{wt_txt} (colour-guided C default)',
                'metrics': {'wt2c': wt2c_s}, 'auto': True}
    if not isinstance(std_lvs, dict) or not std_lvs or ev4 is None:
        fb = DEFAULT_LOD if (not avail_set or DEFAULT_LOD in avail_set) else next(iter(available or [DEFAULT_LOD]))
        return {'lod': fb, 'reason': 'default fallback (no colour evidence / reduction metrics)', 'metrics': {}, 'auto': False}

    def has(lv: str) -> bool:
        if avail_set and lv not in avail_set:
            return False
        if lv.endswith('c'):
            return isinstance(col_lvs, dict) and isinstance(col_lvs.get(lv), dict)
        return isinstance(std_lvs.get(lv), dict)

    b = BUDGET.get(module, DEFAULT_BUDGET)
    l4 = std_lvs.get('0p4') or {}
    l2 = std_lvs.get('0p2') or {}
    c8 = (col_lvs or {}).get('0p8c') or {}
    c4 = (col_lvs or {}).get('0p4c') or {}
    c2 = (col_lvs or {}).get('0p2c') or {}

    wt4 = _wear_tris(l4)
    wt2 = _wear_tris(l2)
    wt8c = _wear_tris(c8) if has('0p8c') else None
    wt4c = _wear_tris(c4) if has('0p4c') else None
    wt2c = _wear_tris(c2) if has('0p2c') else None

    if wt4 is None:
        fb = DEFAULT_LOD if has(DEFAULT_LOD) else (next(iter(available)) if available else DEFAULT_LOD)
        return {'lod': fb, 'reason': 'default fallback (missing 0p4 metrics)', 'metrics': {}, 'auto': False}

    surf4 = l4.get('surface') if isinstance(l4.get('surface'), dict) else {}
    n90_4 = float(surf4.get('normal_error_p90_degrees') or 0.0)

    mixed4 = float((ev4 or {}).get('mixed_share', 0.0))
    lost_trim4 = float((ev4 or {}).get('lost_trim', 0.0))
    tert4 = float((ev4 or {}).get('tert_share', 0.0))
    tert4c = None
    if isinstance(c4.get('material_area_share'), list) and len(c4['material_area_share']) > 3:
        tert4c = float(c4['material_area_share'][3])
    trim_ret = (tert4 / tert4c) if (tert4c is not None and tert4c >= TRIM_SIGNIFICANT) else 1.0

    # Colour loss flags on standard 0p4
    colour_bad = (mixed4 > MAX_MIXED_SHARE) or (lost_trim4 > MAX_LOST_TRIM) or (trim_ret < MIN_TRIM_RETENTION)
    sparse_0p4 = (wt4 < b['min']) or (n90_4 > MAX_NORMAL_P90_DEG and wt4 < b['max'] * 0.75)

    metrics = {
        'wt4': wt4, 'wt2': wt2, 'wt8c': wt8c, 'wt4c': wt4c, 'wt2c': wt2c,
        'n90_4': round(n90_4, 1), 'mixed4_pct': round(100.0 * mixed4, 2),
        'lost_trim4_pct': round(100.0 * lost_trim4, 2), 'trim_ret': round(trim_ret, 2),
        'colour_bad': colour_bad, 'sparse_0p4': sparse_0p4,
    }

    # 1. Very dense 0p4 (e.g. chainmail/ornate plate): if 0p8c fits cleanly, drop to 0p8c
    if wt4 > b['high'] and wt8c is not None and wt8c >= b['min']:
        return {'lod': '0p8c', 'reason': f'0.8C · {wt8c:,} wear tris (0.4% is {wt4:,})', 'metrics': metrics, 'auto': True}

    # 2. Standard 0p4 is colour-clean and geometrically detailed enough -> pick 0p4 (cleanest topology, no C-bloat)
    if not colour_bad and not sparse_0p4 and has('0p4'):
        return {'lod': '0p4', 'reason': f'0.4% · {wt4:,} wear tris, clean colour ({100*mixed4:.1f}% mixed)', 'metrics': metrics, 'auto': True}

    # 3. Colour/trim loss on 0p4 -> use a colour-guided LOD if available, respecting triangle budget
    if colour_bad:
        if wt4c is not None:
            # If 0p4c blows past the wearable budget and 0p8c is healthy, choose 0p8c
            if wt4c > b['max'] and wt8c is not None and wt8c >= b['min']:
                return {'lod': '0p8c', 'reason': f'0.8C · {wt8c:,} tris (0.4C is {wt4c:,}; 0.4% loses {100*lost_trim4:.2f}% trim)',
                        'metrics': metrics, 'auto': True}
            # If 0p4c is still too sparse and 0p2c fits budget, step up to 0p2c
            if wt4c < b['min'] and wt2c is not None and wt2c <= int(b['high'] * 1.25):
                return {'lod': '0p2c', 'reason': f'0.2C · {wt2c:,} tris (0.4C sparse at {wt4c:,})', 'metrics': metrics, 'auto': True}
            why_c = f'0.4% loses {100*lost_trim4:.2f}% trim' if lost_trim4 > MAX_LOST_TRIM else f'0.4% has {100*mixed4:.1f}% mixed colour'
            return {'lod': '0p4c', 'reason': f'0.4C · {wt4c:,} wear tris ({why_c})', 'metrics': metrics, 'auto': True}
        # No colour LODs made -> fall back to 0p2 if within reasonable budget
        if has('0p2') and wt2 is not None and wt2 <= int(b['high'] * 1.35):
            return {'lod': '0p2', 'reason': f'0.2% · {wt2:,} tris (no C LOD; 0.4% loses trim/colour)', 'metrics': metrics, 'auto': True}

    # 4. Sparse / high normal error at 0p4 -> step up to 0p2 (or 0p4c if 0p2 is huge)
    if sparse_0p4 and has('0p2') and wt2 is not None and wt2 <= int(b['high'] * 1.3):
        why_s = f'0.4% has {wt4:,} tris' if wt4 < b['min'] else f'0.4% normal error {n90_4:.0f} deg'
        return {'lod': '0p2', 'reason': f'0.2% · {wt2:,} wear tris ({why_s})', 'metrics': metrics, 'auto': True}

    if has('0p4'):
        return {'lod': '0p4', 'reason': f'0.4% · {wt4:,} wear tris', 'metrics': metrics, 'auto': True}
    fb = DEFAULT_LOD if has(DEFAULT_LOD) else (next(iter(available)) if available else DEFAULT_LOD)
    return {'lod': fb, 'reason': 'default fallback', 'metrics': metrics, 'auto': False}


def pick_for_unit(module_dir: Path, module: str = '', available: list[str] | tuple[str, ...] | None = None) -> dict:
    """Cached auto-LOD recommendation for one `<set>/<job>/<race>/<module>` directory."""
    reduced = Path(module_dir) / 'reduced'
    mf_path = reduced / 'manifest.json'
    cl_path = reduced / 'colour_lods.json'
    npz_path = reduced / 'lod_error_0p4_colors.npz'
    stamp = (_mtime_ns(mf_path), _mtime_ns(cl_path), _mtime_ns(npz_path))
    avail_key = tuple(sorted(available)) if available is not None else None
    key = f'{reduced}|{module}|{avail_key}'
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
    mf = _read_json(mf_path)
    cl = _read_json(cl_path)
    ev4 = _colour_evidence_0p4(npz_path) if mf else None
    res = decide(mf, cl, ev4, module=module or Path(module_dir).name, available=available)
    with _LOCK:
        if len(_CACHE) > 8192:
            _CACHE.clear()
        _CACHE[key] = (stamp, res)
    return res
