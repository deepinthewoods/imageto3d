"""Outfit rule: the anatomical LEFT foot is always bare (AGENTS.md "Regular outfit": head, both hands and the left foot stay base).

Label reviews kept finding whole outfit "shoes" on the left foot (wizard_robes_03 halfling_female + orc_male, peasant_outfit_01
orc_female; user request 2026-11-28 to run the review automatically). For every `outfit` unit of a set at the app-selected LOD, any face
whose body part is `foot.l` and whose current label (GLB + saved edits) is a garment role becomes `base`, written through the app's
/api/v2/label_edits like apply.py (optimistic base_updated_at; approved / locked sets are skipped).

    python -X utf8 tools/tripo_pipeline/label_review/left_foot.py <set> [--apply] [--app URL]
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
import apply as ap  # noqa: E402
import common as C  # noqa: E402
import geo_prepass as GP  # noqa: E402
import lips_reference as lr  # noqa: E402

PART = 'foot.l'


def run(set_id, write=False, app=None, races=None):
    app = (app or ap.APP).rstrip('/')
    units = json.loads(urllib.request.urlopen(f'{app}/api/v2/item?id=set:{set_id}', timeout=60).read())['units']
    out = []
    for u in units:
        if u.get('module') != 'outfit' or not u.get('lod') or (races and u['race'] not in races):
            continue
        red = ROOT / 'models' / set_id / u['job'] / u['race'] / 'outfit' / 'reduced'
        glb, npz = red / f"lod_error_{u['lod']}.glb", red / f"lod_error_{u['lod']}_colors.npz"
        if not glb.is_file() or not npz.is_file():
            continue
        v, f, orig = lr.read_glb(glb)
        z = np.load(npz)
        names = [str(x) for x in z['body_part_names']]
        order = z['body_part_glb_order']
        if len(order) != len(f):
            continue
        sj = {'set': set_id, 'job': u['job'], 'race': u['race'], 'module': 'outfit', 'lod': u['lod']}
        cur = ap.app_edits(sj)
        e = cur['edits']
        faces = dict(e.get('faces') or {})
        cur_lab = np.array([faces.get(str(i), orig[i]) for i in range(len(f))], dtype=object)
        ids = [i for i in range(len(f)) if names[order[i]] == PART and cur_lab[i] != 'base']
        skirt_kept = 0
        if ids:
            try:
                lod = C.Lod(red.parent, u['lod'])
                geo = GP.compute_base_geometry(lod, lab=cur_lab, race=u['race'], compute_back_rays=True)
                if geo.get('base_aligned'):
                    kept = [i for i in ids if GP.is_skirt_over_left_foot(i, geo)]
                    skirt_kept = len(kept)
                    if kept:
                        kept_set = set(kept)
                        ids = [i for i in ids if i not in kept_set]
            except Exception:
                pass
        row = {'race': u['race'], 'lod': u['lod'], 'faces': len(ids)}
        if skirt_kept:
            row['skirt_over_foot_kept'] = skirt_kept
        if ids and write:
            if cur.get('locked'):
                row['posted'] = 'skipped: locked'
            else:
                for i in ids:
                    if orig[i] == 'base':
                        faces.pop(str(i), None)
                    else:
                        faces[str(i)] = 'base'
                body = {'id': f'set:{set_id}', 'race': u['race'], 'module': 'outfit', 'lod': u['lod'], 'job': u['job'],
                        'source_sha256': cur['source_sha256'], 'base_updated_at': e['updated_at'], 'face_count': cur['faces'],
                        'faces': faces, 'marks': e.get('marks') or []}
                if e.get('lips'):
                    body['lips'] = e['lips']
                try:
                    ap.post_edits(body)
                    row['posted'] = True
                except RuntimeError as exc:
                    row['posted'] = f'skipped: {exc}'[:200]
        out.append(row)
        print(json.dumps(row), flush=True)
    return out


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('set')
    a.add_argument('--apply', action='store_true')
    a.add_argument('--app')
    a.add_argument('--race', action='append', help='only these races (repeatable; the units review of the app, 2026-11-29)')
    o = a.parse_args(argv)
    if o.app:
        ap.APP = o.app.rstrip('/')
    rows = run(o.set, o.apply, o.app, set(o.race) if o.race else None)
    print(f"{sum(r['faces'] for r in rows)} left-foot garment faces {'set to base' if o.apply else 'found (dry run)'}")


if __name__ == '__main__':
    main()
