"""Harvest the user's hand label corrections (3D modal paint mode) into per-face evidence and a pattern report.

Every `models/<set>/<job>/<race>/<module>/reduced/label_edits/lod_<lv>.json` the user saved is ground truth for "what the labelling got
wrong". This script joins each edited LOD with what the pipeline knew about every face (label source, texture confidence and vote
shares, body part, facing, height, size, whether the lip rule would have proposed it, whether the Lips tool or the user's hand set it)
and reports which kinds of faces get corrected more often than the rest (lift). The findings feed LABEL_REVIEW_GUIDE.md, the
instructions for an AI correction pass (user request 2026-11-27).

    python -X utf8 tools/tripo_pipeline/harvest_label_edits.py [--glob 'breastplate_07*'] [--out .codex_jobs/_batch/label_harvest]
writes faces.csv (one row per face of every edited LOD) and report.md (lift tables) in --out.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
import lips_reference as lr  # noqa: E402


def facing(n, c, mid_x):
    """up / down / side-in / side-out / front / back for a unit normal (glTF: +Y up, +Z front, X left-right)."""
    if n[1] > .6:
        return 'up'
    if n[1] < -.5:
        return 'down'
    if abs(n[0]) > max(abs(n[2]), .5):
        return 'side-in' if (n[0] > 0) == (c[0] < mid_x) else 'side-out'
    return 'front' if n[2] > 0 else 'back'


def harvest(edit_path: Path) -> list[dict]:
    ed = json.loads(edit_path.read_text(encoding='utf-8'))
    red = edit_path.parent.parent
    module_dir = red.parent
    rel = module_dir.relative_to(ROOT / 'models').parts           # set, job, race, module
    v, f, orig = lr.read_glb(red / Path(ed['source_glb']).name)
    if len(f) != ed.get('face_count', len(f)):
        return []
    n = len(f)
    final = orig.copy()
    for k, r in ed.get('faces', {}).items():
        final[int(k)] = r
    lip_set = {}
    for entry in ed.get('lips', []) or []:
        for i in entry.get('applied', []):
            lip_set[int(i)] = entry.get('strength')
    marks = set(int(i) for i in ed.get('marks', []))
    P, S, L, area, h = lr.prep(v, f)
    prop = lr.lip_pass(orig, P, S, L, area, h, **lr.strength_params(100))
    p = v[f]
    nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    nrm = nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20)
    cen = p.mean(1)
    ymin = v[:, 1].min()
    mid_x = (v[:, 0].min() + v[:, 0].max()) / 2
    med_area = float(np.median(area))
    # signed fold summary per face: most convex / most concave neighbour edge
    mx = np.full(n, -180.); mn = np.full(n, 180.)
    for (a, b), s in zip(P, S):
        for x in (a, b):
            mx[x] = max(mx[x], s); mn[x] = min(mn[x], s)
    npz = red / f"lod_error_{ed['lod']}_colors.npz"
    z = np.load(npz, allow_pickle=False) if npz.is_file() else None
    ok = z is not None and 'glb_face_order' in z.files and len(z['glb_face_order']) == n
    if ok:
        o = z['glb_face_order']
        src_names = [str(s) for s in z['label_source_names']]
        roles = ['base'] + [str(r) for r in z['palette_garment_roles']]
        src = z['face_label_source'][o]; conf = z['face_confidence'][o]; share = z['face_role_vote_share'][o]
        samples = z['texture_sample_count'][o]; prior = z['face_wear_prior'][o]
        offd = z['face_off_body_distance'][o]; offt = z['face_off_body_threshold'][o]
        part_names = [str(s) for s in z['body_part_names']]; part = z['body_part_glb_order']
    rows = []
    for i in range(n):
        changed = orig[i] != final[i]
        how = '' if not changed else ('lips' if i in lip_set and final[i] == prop[i] else 'hand')
        row = {'set': rel[0], 'job': rel[1], 'race': rel[2], 'module': rel[3], 'lod': ed['lod'], 'face': i,
               'orig': orig[i], 'final': final[i], 'changed': int(changed), 'how': how, 'marked': int(i in marks),
               'kind': ('' if not changed else 'base->garment' if orig[i] == 'base' else 'garment->base' if final[i] == 'base'
                        else 'garment->garment'),
               'lip_rule_100': prop[i] if prop[i] != orig[i] else '', 'facing': facing(nrm[i], cen[i], mid_x),
               'height': round(float((cen[i][1] - ymin) / h), 3), 'area_rel': round(float(area[i] / med_area), 2),
               'max_convex': round(float(mx[i]), 1), 'max_concave': round(float(mn[i]), 1)}
        if ok:
            def sh(role):
                return round(float(share[i][roles.index(role)]), 3) if role in roles and roles.index(role) < share.shape[1] else ''
            row.update({'source': src_names[src[i]] if 0 <= src[i] < len(src_names) else str(src[i]),
                        'confidence': round(float(conf[i]), 3), 'samples': int(samples[i]), 'prior': round(float(prior[i]), 3),
                        'share_orig': sh(orig[i]), 'share_final': sh(final[i]),
                        'off_body_excess': round(float(np.nan_to_num(offd[i] - offt[i], nan=0)), 4),
                        'body_part': part_names[part[i]] if 0 <= part[i] < len(part_names) else ''})
        rows.append(row)
    return rows


def bucket(row, key):
    v = row.get(key, '')
    if key == 'confidence' and v != '':
        return '<0.3' if v < .3 else '0.3-0.6' if v < .6 else '0.6-0.9' if v < .9 else '>=0.9'
    if key == 'height':
        return f'{int(min(v, .99) * 10) / 10:.1f}'
    if key == 'area_rel':
        return '<0.3' if v < .3 else '0.3-1' if v < 1 else '1-3' if v < 3 else '>=3'
    if key == 'body_part':
        return v.replace('_stretch', '').replace('.l', '').replace('.r', '') if v else ''
    return v


def lift_table(rows, key, title, min_n=20):
    tot = defaultdict(int); ch = defaultdict(int)
    for r in rows:
        b = bucket(r, key); tot[b] += 1; ch[b] += r['changed']
    base_rate = sum(ch.values()) / max(sum(tot.values()), 1)
    lines = [f'### {title}', '', '| value | faces | corrected | rate | lift |', '|---|---:|---:|---:|---:|']
    for b in sorted(tot, key=lambda b: -(ch[b] / tot[b])):
        if tot[b] < min_n:
            continue
        rate = ch[b] / tot[b]
        lines.append(f'| {b or "-"} | {tot[b]} | {ch[b]} | {rate:.1%} | {rate / base_rate if base_rate else 0:.1f}x |')
    return '\n'.join(lines) + '\n'


def report(rows) -> str:
    changed = [r for r in rows if r['changed']]
    sets = sorted({(r['set'], r['module']) for r in rows})
    lods = len({(r['set'], r['race'], r['module'], r['lod']) for r in rows})
    out = [f'# Label edit harvest', '', f'{lods} edited LODs, {len(rows)} faces, {len(changed)} corrected '
           f'({len(changed) / max(len(rows), 1):.1%}). Sets: ' + ', '.join(f'{s} ({m})' for s, m in sets), '']
    out.append('## Corrections by kind and by who made them\n')
    c = Counter((r['module'], r['kind'], r['how']) for r in changed)
    out += ['| module | kind | how | faces |', '|---|---|---|---:|'] + [f'| {m} | {k} | {h} | {n} |' for (m, k, h), n in sorted(c.items())]
    out.append('\n## Most common transitions\n')
    t = Counter((r['module'], r['orig'], r['final']) for r in changed)
    out += ['| module | from | to | faces |', '|---|---|---|---:|'] + [f'| {m} | {a} | {b} | {n} |' for (m, a, b), n in t.most_common(25)]
    for module in sorted({r['module'] for r in rows}):
        rs = [r for r in rows if r['module'] == module]
        out.append(f'\n## Where corrections concentrate: {module} (lift = rate / overall rate)\n')
        for key, title in (('body_part', 'Body part'), ('facing', 'Facing'), ('height', 'Height (0 = feet, 1 = top)'),
                           ('source', 'Label source'), ('confidence', 'Texture confidence'), ('area_rel', 'Face size (x median)'),
                           ('orig', 'Original role')):
            out.append(lift_table(rs, key, title))
        hand = [r for r in rs if r['how'] == 'hand']
        if hand:
            out.append('### Hand corrections (not Lips): body part x facing\n')
            c2 = Counter((bucket(r, 'body_part'), r['facing']) for r in hand)
            out += ['| body part | facing | faces |', '|---|---|---:|'] + [f'| {a} | {b} | {n} |' for (a, b), n in c2.most_common(15)]
        lip_ok = sum(1 for r in rs if r['lip_rule_100'] and r['lip_rule_100'] == r['final'] and r['changed'])
        lip_all = sum(1 for r in rs if r['lip_rule_100'])
        gg = sum(1 for r in rs if r['kind'] == 'garment->garment')
        out.append(f'\nLip rule at strength 100 (on the original labels): proposes {lip_all} faces, {lip_ok} match the final label; '
                   f'garment->garment corrections in total: {gg}.\n')
    return '\n'.join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--glob', default='*', help='set folder pattern under models/')
    ap.add_argument('--out', default=str(ROOT / '.codex_jobs' / '_batch' / 'label_harvest'))
    a = ap.parse_args(argv)
    files = sorted((ROOT / 'models').glob(f'{a.glob}/*/*/*/reduced/label_edits/lod_*.json'))
    rows = []
    for fp in files:
        try:
            got = harvest(fp)
        except Exception as e:      # one bad file must not stop the harvest
            print(f'skip {fp}: {e}', file=sys.stderr)
            continue
        if not got:
            print(f'skip {fp}: GLB face count differs from the edits', file=sys.stderr)
        rows += got
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(out / 'faces.csv', 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, keys); w.writeheader(); w.writerows(rows)
    (out / 'report.md').write_text(report(rows), encoding='utf-8')
    print(f'{len(files)} edit files, {len(rows)} faces, {sum(r["changed"] for r in rows)} corrected -> {out}')


if __name__ == '__main__':
    main()
