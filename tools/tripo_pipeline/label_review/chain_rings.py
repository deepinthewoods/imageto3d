"""Chain mail ring pass (user 2026-11-28, learned from the user's own chain_mail_05 dwarf_male body armour edit).

Chain mail rings should be green (primary) as a whole tube, outer and INNER wall, with blue (secondary) only in the middle of each
hole. The texture labels many inner-wall triangles of the low-poly rings blue. Rule (v2, 2026-11-28, from the user's elf_female
fixes after v1 missed many walls), on the app-selected LOD's current labels: a blue face steeper than the local mail surface
(cos < 0.8) whose nearby green stands above the nearby blue (inside a hole) becomes green, unless it touches blue that stands above
the green (a belt / raised band). Flat hole floors stay blue. Caught 79 of the 92 elf_female wall fixes; belt left alone (renders).
Written through /api/v2/label_edits like apply.py (locked sets skipped); only ever adds green, so the user's paint is kept.

Since 2026-11-29 full_pass.py runs it by itself after the body step of a chain mail set (`is_chain_set`: the set id says
`chain_mail`; `full_pass.py --chain auto|on|off`). Measured on chain_mail_05 (user's approved labels, 2026-11-29): the user kept 99.6%
of the faces the hand runs wrote; replayed on the labels right after the body review, the rule takes the 10 races it ran on from
10,862 faces that differ from the approved labels to 366 (dwarf_male, painted by hand before the rule existed, is not a check).

    python -X utf8 tools/tripo_pipeline/label_review/chain_rings.py <set> [--module body_armor] [--exclude race ...] [--apply] [--app URL]
"""
import argparse
import json
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
import apply as ap  # noqa: E402
import lips_reference as lr  # noqa: E402


def is_chain_set(set_id: str) -> bool:
    """A chain mail set (chain_mail_05_..., magic_chain_mail_03_...): the only kind of set this rule is meant for. On other armour a
    steep blue face beside raised green is a strap edge or a piece border, not a ring wall."""
    return 'chain_mail' in str(set_id).lower()


def features(v, f, r_frac=0.03):
    """Per face: centroid, normal, area, smoothed garment-surface normal S (area-weighted over r_frac * height) and cos to it."""
    P = v[f]
    C = P.mean(1)
    N = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    A = np.linalg.norm(N, axis=1) / 2
    N = N / np.maximum(2 * A, 1e-12)[:, None]
    H = np.ptp(v, 0).max()
    T = cKDTree(C)
    S = np.zeros_like(N)
    for i, js in enumerate(T.query_ball_point(C, r_frac * H)):
        js = np.asarray(js)
        s = (N[js] * A[js][:, None]).sum(0)
        S[i] = s / max(np.linalg.norm(s), 1e-12)
    return {'C': C, 'S': S, 'cos': (N * S).sum(1), 'H': H, 'T': T}


def edge_nbrs(f, v):
    """Edge neighbours, after welding the GLB's split corners by position."""
    key = np.round(v / (np.ptp(v, 0).max() * 1e-6)).astype(np.int64)
    _, inv = np.unique(key, axis=0, return_inverse=True)
    f = inv.reshape(-1)[f]
    e = defaultdict(list)
    for i, t in enumerate(f):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            e[(min(a, b), max(a, b))].append(i)
    nb = [[] for _ in range(len(f))]
    for fs in e.values():
        if len(fs) == 2:
            nb[fs[0]].append(fs[1])
            nb[fs[1]].append(fs[0])
    return nb


def green_over_blue(F, lab, r=0.015):
    """(mean height of nearby green - mean height of nearby blue) / H along the smoothed normal: > 0 inside a hole (the green ring
    stands above the blue floor), < 0 beside a raised blue band such as a belt (the blue stands above the green mail)."""
    C, S, H = F['C'], F['S'], F['H']
    out = np.full(len(C), np.nan)
    idx = {k: np.where(lab == k)[0] for k in ('primary', 'secondary')}
    near = {k: (cKDTree(C[v]).query_ball_point(C, r * H) if len(v) else [[] for _ in C]) for k, v in idx.items()}
    for i in range(len(C)):
        g = idx['primary'][near['primary'][i]]
        b = idx['secondary'][near['secondary'][i]]
        b = b[b != i]
        if len(g) and len(b):
            out[i] = ((C[g] @ S[i]).mean() - (C[b] @ S[i]).mean()) / H
    return out


def chain_rule(v, f, lab, cos_max=0.8, th=0.0005):
    """lab: current labels (object array). A blue face steeper than the local mail surface (cos < cos_max) with the nearby green
    ring standing above the nearby blue (a hole wall) becomes green, unless it touches raised blue (a belt). The flat hole floors
    stay blue. Returns (new labels, faces made green, faces made blue)."""
    F = features(v, f)
    gob = np.nan_to_num(green_over_blue(F, lab), nan=-1)
    sec = lab == 'secondary'
    toP = sec & (F['cos'] < cos_max) & (gob > th)
    raised = sec & (gob < -0.0005) & (gob > -1)
    E = edge_nbrs(f, v)
    toP &= ~np.array([any(raised[j] for j in e) for e in E])
    out = lab.copy()
    out[toP] = 'primary'
    return out, toP, np.zeros(len(f), bool)


def load(red, lod):
    v, f, orig = lr.read_glb(red / f'lod_error_{lod}.glb')
    lab = np.array(orig, dtype=object)
    p = red / 'label_edits' / f'lod_{lod}.json'
    if p.is_file():
        ed = json.loads(p.read_text())
        if not (ed.get('cuts') or {}).get('ops'):  # (knife cuts: the faces are numbered on the cut mesh, not on this GLB; the app refuses the save)
            for k, r in ed['faces'].items():
                lab[int(k)] = r
    return v, f, np.array(orig, dtype=object), lab


def run(set_id, module='body_armor', exclude=(), write=False):
    units = json.loads(urllib.request.urlopen(f'{ap.APP}/api/v2/item?id=set:{set_id}', timeout=60).read())['units']
    rows = []
    for u in units:
        if u['module'] != module or not u.get('lod') or u['race'] in exclude:
            continue
        red = ROOT / 'models' / set_id / u['job'] / u['race'] / module / 'reduced'
        v, f, orig, cur = load(red, u['lod'])
        out, a, b = chain_rule(v, f, cur)
        row = {'race': u['race'], 'lod': u['lod'], 'to_green': int(a.sum()), 'to_blue': int(b.sum())}
        if write and (a | b).any():
            c = ap.app_edits({'set': set_id, 'job': u['job'], 'race': u['race'], 'module': module, 'lod': u['lod']})
            e = c['edits']
            faces = dict(e.get('faces') or {})
            if c.get('locked'):
                row['posted'] = 'skipped: locked'
            else:
                for i in np.where(a | b)[0]:
                    if out[i] == orig[i]:
                        faces.pop(str(i), None)
                    else:
                        faces[str(i)] = out[i]
                body = {'id': f'set:{set_id}', 'race': u['race'], 'module': module, 'lod': u['lod'], 'job': u['job'],
                        'source_sha256': c['source_sha256'], 'base_updated_at': e['updated_at'], 'face_count': c['faces'],
                        'faces': faces, 'marks': e.get('marks') or []}
                if e.get('lips'):
                    body['lips'] = e['lips']
                try:
                    ap.post_edits(body)
                    row['posted'] = True
                except RuntimeError as exc:
                    row['posted'] = f'skipped: {exc}'[:200]
        rows.append(row)
        print(json.dumps(row), flush=True)
    return rows


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('set')
    a.add_argument('--module', default='body_armor')
    a.add_argument('--exclude', nargs='*', default=[], help='races to leave alone (e.g. the one the user painted)')
    a.add_argument('--apply', action='store_true')
    a.add_argument('--app')
    o = a.parse_args(argv)
    if o.app:
        ap.APP = o.app.rstrip('/')
    rows = run(o.set, o.module, set(o.exclude), o.apply)
    print(f"{sum(r['to_green'] for r in rows)} chain ring wall faces {'set to green' if o.apply else 'found (dry run)'}")


if __name__ == '__main__':
    main()
