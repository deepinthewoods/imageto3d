"""Make the label review folder of an app unit at the LOD the app has selected for it (user request 2026-11-27).

Reads the unit (model set, job, selected LOD) from the running app (GET /api/v2/item?id=set:<set> -> units[]), then runs suspects.py
(current labels = GLB + the user's saved edits, + Lips@100) and render.py into
.codex_jobs/label_review/<model set>/<job>/<race>/<module>/lod_<lv>/. Read-only towards the app and models/.

    python -X utf8 tools/tripo_pipeline/label_review/run.py <set> [--race human_male ...] [--module body_armor ...] [--top 50]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply as AP  # noqa: E402
import common as C  # noqa: E402
import render as RD  # noqa: E402
import suspects as SU  # noqa: E402


def app_units(set_id: str, app: str = AP.APP) -> list[dict]:
    q = urllib.parse.urlencode({'id': f'set:{set_id}'})
    with urllib.request.urlopen(f'{app}/api/v2/item?{q}', timeout=60) as r:
        item = json.loads(r.read())
    return item.get('units') or []


def review_unit(set_id: str, unit: dict, top: int = 50, procs: int = 4, lips: bool = True) -> dict:
    lv = unit.get('lod')
    if not lv:
        raise SystemExit(f"{unit['race']}/{unit['module']}: the app has no LOD selected")
    md = C.MODELS / unit['model_set'] / unit['job'] / unit['race'] / unit['module']
    t = time.time()
    lod = C.Lod(md, lv)
    res = SU.suspects(lod, 'current', lips=lips)
    res['app_set'] = set_id
    res['app_lod'] = lv
    out = C.out_dir(md, lv)
    SU.write(res, out)
    info = RD.render(out, top, procs)
    return {'dir': str(out), 'lod': lv, 'faces': lod.n, 'lips_faces': len(res['lips_applied']), 'lips_patches': res['n_lips_patches'],
            'patches_found': len(res['patches']), 'patches_rendered': info['patches_rendered'], 'sheets': len(info['sheets']),
            'user_edited_faces': res['edited_faces'], 'seconds': round(time.time() - t, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('set')
    ap.add_argument('--race', nargs='*')
    ap.add_argument('--module', nargs='*')
    ap.add_argument('--top', type=int, default=100)   # PB05 2026-11-27: 58 patches the user fixed were ranked 40-190
    ap.add_argument('--procs', type=int, default=4)
    ap.add_argument('--no-lips', action='store_true')
    ap.add_argument('--app', default=AP.APP)
    a = ap.parse_args(argv)
    units = [u for u in app_units(a.set, a.app) if (not a.race or u['race'] in a.race) and (not a.module or u['module'] in a.module)]
    if not units:
        raise SystemExit('no matching units')
    for u in units:
        if u.get('status') != 'reduced':
            print(f"skip {u['race']}/{u['module']}: {u.get('status')}")
            continue
        r = review_unit(a.set, u, a.top, a.procs, not a.no_lips)
        print(json.dumps({'race': u['race'], 'module': u['module'], 'job': u['job'], **r}))


if __name__ == '__main__':
    main()
