"""Phase-3 set-level design specification (1 cheap pass per set, shared by all 11 races).

Combines:
1. Deterministic pixel analysis of the set's crisp 2D concept views (`detect_view_roles`): accurately
   measures which garment roles actually exist in the design so bleed cannot fabricate phantom roles.
2. Optional 1-shot headless Claude vision call (`claude -p`) on representative race concept views
   (`human_male` / `human_female`) producing `.codex_jobs/label_review/<set>/set_design.json`:
   piece-to-role map, active roles, and design flags (`has_studs`, `has_thin_trim`, `open_sandals`,
   `crotch_covered`, `chain_mail`).

CLI:
    python -X utf8 tools/tripo_pipeline/label_review/set_design.py <set_id> [--no-llm] [--out PATH]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import common as C  # noqa: E402
from palette import Palette, hsv  # noqa: E402

REP_RACES = ('human_male', 'human_female', 'elf_male', 'dwarf_male')


def find_set_views(set_id: str, module: str | None = None, root: Path = ROOT) -> list[dict]:
    """Locate representative 4-view image folders for `set_id` (read-only across completed/processing/multiview_ready)."""
    out = []
    for stage in C.VIEW_STAGES:
        base = Path(root) / stage
        if not base.is_dir():
            continue
        for job_dir in sorted(base.glob(f'{set_id}--*')):
            if not job_dir.is_dir():
                continue
            races = [r for r in REP_RACES if (job_dir / r).is_dir()]
            if not races:
                races = sorted(p.name for p in job_dir.iterdir() if p.is_dir() and not p.name.startswith('.'))[:2]
            for race in races:
                rdir = job_dir / race
                mods = [module] if module else [m for m in ('body_armor', 'outfit', 'right_gauntlet_boot') if (rdir / m).is_dir()]
                for mod in mods:
                    mdir = rdir / mod
                    views = {v: str(mdir / f'{v}.png') for v in C.VIEW_NAMES if (mdir / f'{v}.png').is_file()}
                    if views:
                        pal_path = job_dir / '.base_views' / race / 'palette.json'
                        if not pal_path.is_file():
                            pal_path = Path(root) / 'base_views' / race / 'palette.json'
                        out.append({'stage': stage, 'job': job_dir.name, 'race': race, 'module': mod,
                                    'views': views, 'palette': str(pal_path) if pal_path.is_file() else None})
            if out:
                return out
    return out


def detect_view_roles(view_paths: list[str], palette_path: str | None = None,
                      min_share: float = 0.005) -> dict:
    """Deterministic active-role analysis on clean RGBA concept view PNGs."""
    pal = Palette.load(palette_path) if palette_path and Path(palette_path).is_file() else Palette.for_dir(ROOT / 'base_views' / 'human_male')
    totals = np.zeros(pal.n_garments, dtype=np.float64)
    sampled_px = 0
    for vp in view_paths:
        p = Path(vp)
        if not p.is_file():
            continue
        im = Image.open(p).convert('RGBA')
        arr = np.asarray(im, dtype=np.float32) / 255.0
        fg = arr[..., 3] > 0.85
        rgb = arr[..., :3][fg]
        if not len(rgb):
            continue
        # Subsample for speed while keeping 100k+ pixels
        if len(rgb) > 80000:
            step = max(1, len(rgb) // 80000)
            rgb = rgb[::step]
        _, s, v = hsv(rgb)
        clean = (s >= 0.55) & (v >= 0.30)
        if not clean.any():
            continue
        role, weight = pal.classify(rgb[clean])
        gar = (role >= 1) & (role <= pal.n_garments)
        if gar.any():
            totals += np.bincount(role[gar] - 1, weights=weight[gar], minlength=pal.n_garments)
            sampled_px += int(gar.sum())
    grand = float(totals.sum()) or 1.0
    shares = {r: round(float(t / grand), 4) for r, t in zip(pal.roles, totals)}
    active = [r for r, t in zip(pal.roles, totals) if t / grand >= min_share]
    return {'palette_scheme': pal.scheme, 'active_roles': active or list(pal.roles),
            'view_role_shares': shares, 'sampled_garment_pixels': sampled_px}


LLM_PROMPT = """You are writing a concise `set_design.json` design specification for 3D character face-colouring review.
Every colour in these concept views is a material ROLE (not final colour):
- red = `base` (bare body / skin)
- white = bare alignment anchor (head, left hand, left foot)
- green = `primary`
- blue = `secondary`
- yellow = `tertiary`
- magenta = `accent`

Look at these design view images with Read:
{images}

Deterministic pixel scan already measured garment colour shares: {shares} (active roles: {active}).

Write ONLY a valid JSON object (no markdown fences, no commentary) with this exact schema:
{{
  "piece_roles": {{"<garment piece, e.g. chest, pauldrons, belt, skirt, boots, trim, studs>": "<role>"}},
  "features": {{
    "has_studs": true/false,
    "stud_role": "<role or null>",
    "has_thin_trim": true/false,
    "trim_role": "<role or null>",
    "open_sandals": true/false,
    "crotch_covered": true/false,
    "crotch_role": "<role or base>"
  }},
  "notes": "<2-3 short sentences describing tricky borders, intended trim/studs, and what must stay bare skin>"
}}
"""


def _extract_json(text: str) -> dict | None:
    text = (text or '').strip()
    lo, hi = text.find('{'), text.rfind('}')
    if lo < 0 or hi <= lo:
        return None
    try:
        obj = json.loads(text[lo:hi + 1])
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def build_set_design(set_id: str, *, use_llm: bool = True, model: str = 'sonnet',
                     claude: str | None = None, root: Path = ROOT, out_path: Path | None = None) -> dict:
    """Build and save `set_design.json` for `set_id`."""
    found = find_set_views(set_id, root=root)
    view_paths = []
    pal_path = None
    for entry in found:
        if entry['module'] in ('body_armor', 'outfit'):
            view_paths += list(entry['views'].values())
            pal_path = pal_path or entry.get('palette')
    if not view_paths and found:
        view_paths = list(found[0]['views'].values())
        pal_path = found[0].get('palette')

    det = detect_view_roles(view_paths, pal_path)
    design = {
        'schema': 1,
        'set': set_id,
        'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'chain_mail': 'chain_mail' in set_id.lower(),
        'source_views': view_paths[:8],
        **det,
        'piece_roles': {},
        'features': {
            'has_studs': 'studded' in set_id.lower(),
            'stud_role': 'tertiary' if 'studded' in set_id.lower() else None,
            'has_thin_trim': False,
            'trim_role': None,
            'open_sandals': False,
            'crotch_covered': False,
            'crotch_role': 'base',
        },
        'notes': '',
        'llm_used': False,
    }

    if use_llm and view_paths:
        exe = claude or shutil.which('claude')
        if not exe:
            for nm in ('claude.exe', 'claude'):
                cand = Path.home() / '.local' / 'bin' / nm
                if cand.is_file():
                    exe = str(cand)
                    break
        if exe:
            rel_imgs = '\n'.join(f'- `{Path(p).as_posix()}`' for p in view_paths[:4])
            prompt = LLM_PROMPT.format(images=rel_imgs, shares=json.dumps(det['view_role_shares']),
                                       active=json.dumps(det['active_roles']))
            argv = [str(exe), '--model', model, '--effort', 'low', '-p', '--tools', 'Read', '--allowedTools', 'Read',
                    '--permission-prompts', 'none', '--strict-mcp-config', '--no-session-persistence', '--output-format', 'text']
            try:
                proc = subprocess.run(argv, input=prompt, capture_output=True, text=True, encoding='utf-8',
                                      errors='replace', cwd=str(root), timeout=180)
                parsed = _extract_json(proc.stdout)
                if parsed:
                    if isinstance(parsed.get('piece_roles'), dict):
                        design['piece_roles'] = parsed['piece_roles']
                    if isinstance(parsed.get('features'), dict):
                        design['features'].update(parsed['features'])
                    if isinstance(parsed.get('notes'), str):
                        design['notes'] = parsed['notes'].strip()
                    design['llm_used'] = True
            except Exception as exc:
                design['llm_error'] = f'{type(exc).__name__}: {exc}'

    if out_path is None:
        out_path = Path(root) / '.codex_jobs' / 'label_review' / set_id / 'set_design.json'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(design, indent=2) + '\n', encoding='utf-8')
    return design


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('set_id')
    ap.add_argument('--no-llm', action='store_true', help='deterministic concept-view scan only')
    ap.add_argument('--model', default='sonnet')
    ap.add_argument('--out')
    a = ap.parse_args(argv)
    res = build_set_design(a.set_id, use_llm=not a.no_llm, model=a.model,
                           out_path=Path(a.out) if a.out else None)
    print(json.dumps(res, indent=2))


if __name__ == '__main__':
    main()
