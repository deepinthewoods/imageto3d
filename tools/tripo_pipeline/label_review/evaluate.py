"""Evaluate the label review stage against the user's own hand corrections (user request 2026-11-27).

The user's edits are judgment calls, not definitive ground truth (user, 2026-11-27: several colourings are equally valid), so these
numbers are a rough guide; the real test is the user judging the review's results on uncorrected LODs.

The baseline is the review's starting point: the ORIGINAL labels + Lips@100 (suspects.basis_labels).
(a) Recall curve (no agent): on every corrected LOD, with LEAVE-ONE-SET-OUT weights (the LOD's set never trains its model), the share
    of the faces whose user label still differs from the baseline that lie inside the flagged patches (every Lips patch + the top N
    other patches), and the share whose patch's top candidate role is the user's final role; per set and overall. Also how Lips@100
    alone fares against the user's labels (faces it changed that the user kept / reverted / painted otherwise; corrections it made).

    python -X utf8 tools/tripo_pipeline/label_review/evaluate.py recall [--cutoffs 10,20,30,50,80,all] [--rank sum|max|mean] [--cap 60]

(b) Scoring an agent's decisions.json for one reviewed LOD (patches judged on the review's basis labels): per patch the user's verdict is the
    majority final role over its faces ("kept" when most faces are unchanged); reports keep/recolour accuracy, role accuracy and the
    faces the decisions would fix vs break.

    python -X utf8 tools/tripo_pipeline/label_review/evaluate.py decisions <review dir with suspects.json + decisions.json> [...]

(c) Review dirs for scoring an agent honestly: suspects of ORIGINAL + Lips@100 with the LEAVE-ONE-SET-OUT model of each LOD's set,
    rendered, under .codex_jobs/label_review/_eval/loso/<set>/<job>/<race>/<module>/lod_<lv>/ (never the production review dirs).

    python -X utf8 tools/tripo_pipeline/label_review/evaluate.py prepare [--glob 'breastplate_07*'] [--top 50] [--no-render]
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply as AP  # noqa: E402
import common as C  # noqa: E402
import suspects as SU  # noqa: E402

CUTOFFS = (10, 20, 30, 50, 80, 'all')


def recall_curve(cutoffs=CUTOFFS, rank='max', cap=SU.PATCH_CAP, l2=1.0, recall_target=0.9, verbose=True):
    t0 = time.time()
    lods = []
    for ep in C.all_edit_files():
        md, lv = C.module_of_edits(ep)
        lod = C.Lod(md, lv)
        if lod.edits_valid:
            lab, before = SU.basis_labels(lod, 'original', True)
            X, aux = SU.features(lod, lab, before)
            lods.append((lod, X, aux, lab))
    rows = [(lod.rel()[0], '', X, (lab != lod.final).astype(float)) for lod, X, _, lab in lods]
    folds = SU.cv(rows, l2, recall_target)
    per = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0]))   # set -> cutoff -> [corrected, inside, role ok, patch faces]
    lips = defaultdict(Counter)
    per_lod = []
    for lod, X, aux, lab in lods:
        s = lod.rel()[0]
        m = folds[s]['model']
        p = SU.predict(m, X)
        t = time.time()
        patches = SU.make_patches(lod, lab, p, aux, SU.face_threshold(m), cap, rank)
        changed = lab != lod.final
        lc = aux['lips_changed']
        L = lips[s]
        L['faces'] += lod.n
        L['user_changed_original'] += int((lod.orig != lod.final).sum())
        L['lips_changed'] += int(lc.sum())
        L['lips_kept_by_user'] += int((lc & (lab == lod.final)).sum())
        L['lips_reverted_by_user'] += int((lc & (lod.orig == lod.final)).sum())
        L['lips_painted_otherwise'] += int((lc & (lab != lod.final) & (lod.orig != lod.final)).sum())
        L['still_differs_after_lips'] += int(changed.sum())
        lp = [d for d in patches if d.get('lips')]
        other = [d for d in patches if not d.get('lips')]
        L['lips_patches'] += len(lp)
        L['lips_patches_user_reverted'] += sum(1 for d in lp if (lod.final[d['faces']] == lod.orig[d['faces']]).mean() > .5)
        rec = {'lod': '/'.join(lod.rel()) + f'/{lod.lod}', 'faces': lod.n, 'corrected': int(changed.sum()),
               'patches': len(patches), 'lips_patches': len(lp), 'patch_seconds': round(time.time() - t, 2)}
        for c in cutoffs:
            sel = lp + (other if c == 'all' else other[:c])
            inside = np.zeros(lod.n, bool); role_ok = np.zeros(lod.n, bool)
            for d in sel:
                fs = np.array(d['faces'])
                inside[fs] = True
                if d['candidates']:
                    role_ok[fs] = lod.final[fs] == d['candidates'][0]
            k = per[s][c]
            k[0] += int(changed.sum()); k[1] += int((changed & inside).sum()); k[2] += int((changed & role_ok).sum())
            k[3] += int(inside.sum())
            rec[f'recall@{c}'] = round(float((changed & inside).sum() / max(changed.sum(), 1)), 3)
        per_lod.append(rec)
    table = {}
    for s in list(per) + ['ALL']:
        table[s] = {}
        for c in cutoffs:
            if s == 'ALL':
                k = [sum(per[x][c][i] for x in per) for i in range(4)]
            else:
                k = per[s][c]
            table[s][str(c)] = {'recall': round(k[1] / max(k[0], 1), 4), 'role_match': round(k[2] / max(k[0], 1), 4),
                                'role_match_of_inside': round(k[2] / max(k[1], 1), 4), 'flagged_faces': k[3]}
    lips_all = Counter()
    for c in lips.values():
        lips_all.update(c)
    res = {'rank': rank, 'cap': cap, 'l2': l2, 'recall_target': recall_target, 'cutoffs': [str(c) for c in cutoffs],
           'table': table, 'lips_alone': {**{s: dict(c) for s, c in lips.items()}, 'ALL': dict(lips_all)}, 'per_lod': per_lod, 'cv': {s: {k: v for k, v in f.items() if k != 'model'} for s, f in folds.items()},
           'seconds': round(time.time() - t0, 1)}
    if verbose:
        print(markdown(res))
    return res


def markdown(res):
    cs = res['cutoffs']
    lines = [f"rank={res['rank']} cap={res['cap']} recall_target={res['recall_target']}", '',
             '| set | ' + ' | '.join(f'top {c}' for c in cs) + ' |', '|---|' + '---:|' * len(cs)]
    for s, row in res['table'].items():
        lines.append(f'| {s[:28]} | ' + ' | '.join(f"{row[c]['recall']:.0%} / {row[c]['role_match']:.0%}" for c in cs) + ' |')
    lines.append('\n(baseline = original + Lips@100; cell = share of the faces where the user\'s label still differs from the baseline that '
                 'lie inside the flagged patches (all Lips patches + the top N others) / inside a patch whose top candidate is the user\'s role)')
    la = res.get('lips_alone') or {}
    if la:
        keys = ['lips_changed', 'lips_kept_by_user', 'lips_reverted_by_user', 'lips_painted_otherwise', 'user_changed_original',
                'still_differs_after_lips', 'lips_patches', 'lips_patches_user_reverted']
        lines += ['', '## Lips@100 alone vs the user\'s labels', '', '| set | ' + ' | '.join(k.replace('_', ' ') for k in keys) + ' |',
                  '|---|' + '---:|' * len(keys)]
        for s, c in la.items():
            lines.append(f'| {s[:28]} | ' + ' | '.join(str(c.get(k, 0)) for k in keys) + ' |')
    return '\n'.join(lines)


# ------------------------------------------------------------------------------------------------------------------- decisions
def score_decisions(review_dir: Path, decisions: Path | None = None) -> dict:
    """Compare an agent's decisions.json with the user's final labels of the same LOD."""
    review_dir = Path(review_dir)
    sj = json.loads((review_dir / 'suspects.json').read_text(encoding='utf-8'))
    dp = Path(decisions or review_dir / 'decisions.json')
    if not dp.is_file():
        raise SystemExit(f'{dp}: no decisions yet')
    dec = json.loads(dp.read_text(encoding='utf-8'))
    if isinstance(dec, dict):
        dec = dec.get('decisions', [])
    md = C.MODELS / sj['set'] / sj['job'] / sj['race'] / sj['module']
    lod = C.Lod(md, sj['lod'])
    if not lod.edits_valid:
        raise SystemExit(f'{md}: no valid user edits for lod {sj["lod"]}')
    z = np.load(review_dir / 'face_scores.npz')
    start = z['labels'].astype(object)
    final = lod.final
    by_id = {d['patch']: d for d in sj['patches']}
    rows = []
    agent, _ = AP.decide(sj, start, dec)
    for d in dec:
        pt = by_id.get(d.get('patch'))
        if pt is None:
            continue
        fs = np.array(pt['faces'])
        changed = start[fs] != final[fs]
        user_keep = bool(changed.sum() * 2 < len(fs))
        maj = Counter(final[fs]).most_common(1)[0][0]
        agent_keep = d.get('decision') == 'keep'
        role = AP.decision_role(pt, d)
        rows.append({'patch': pt['patch'], 'user_keep': bool(user_keep), 'user_role': str(maj), 'agent_keep': agent_keep,
                     'agent_role': role, 'decision_ok': agent_keep == user_keep,
                     'role_ok': (not agent_keep and not user_keep and role == maj)})
    judged = np.zeros(lod.n, bool)
    for d in dec:
        if d.get('patch') in by_id:
            judged[by_id[d['patch']]['faces']] = True
    fixed = int(((agent != start) & (agent == final) & (start != final)).sum())
    broken = int(((agent != start) & (start == final)).sum())
    wrong_role = int(((agent != start) & (agent != final) & (start != final)).sum())
    rec = [r for r in rows if not r['user_keep']]
    return {'review_dir': str(review_dir), 'patches_judged': len(rows),
            'decision_accuracy': round(sum(r['decision_ok'] for r in rows) / max(len(rows), 1), 4),
            'user_recoloured_patches': len(rec),
            'role_accuracy_on_user_recoloured': round(sum(r['role_ok'] for r in rec) / max(len(rec), 1), 4),
            'agent_recolours': sum(not r['agent_keep'] for r in rows),
            'faces_fixed': fixed, 'faces_broken': broken, 'faces_changed_to_wrong_role': wrong_role,
            'user_corrections_in_judged_patches': int(((start != final) & judged).sum()),
            'user_corrections_total': int((start != final).sum()), 'patches': rows}


def prepare(glob='*', top=50, do_render=True, procs=4, out_root=C.OUT_ROOT / '_eval' / 'loso'):
    import render as RD
    rows, lods = [], []
    for ep in C.all_edit_files():
        md, lv = C.module_of_edits(ep)
        lod = C.Lod(md, lv)
        if lod.edits_valid:
            lab, before = SU.basis_labels(lod, 'original', True)
            X, aux = SU.features(lod, lab, before)
            rows.append((lod.rel()[0], '', X, (lab != lod.final).astype(float)))
            lods.append(lod)
    folds = SU.cv(rows)
    wanted = {Path(p).resolve() for p in C.all_edit_files(glob)}
    done = []
    for lod in lods:
        if lod.edits_path.resolve() not in wanted:
            continue
        m = folds[lod.rel()[0]]['model']
        m.setdefault('rank', 'max')
        res = SU.suspects(lod, 'original', m)
        res['model'] = f'leave-one-set-out (without {lod.rel()[0]})'
        out = out_root.joinpath(*lod.rel(), f'lod_{lod.lod}')
        SU.write(res, out)
        if do_render:
            RD.render(out, top, procs)
        done.append(str(out))
        print(out)
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('recall')
    r.add_argument('--cutoffs', default='10,20,30,50,80,all')
    r.add_argument('--rank', default='max', choices=('sum', 'max', 'mean', 'sqrt'))
    r.add_argument('--cap', type=int, default=SU.PATCH_CAP)
    r.add_argument('--recall-target', type=float, default=0.9)
    r.add_argument('--out', default=str(C.OUT_ROOT / '_eval'))
    d = sub.add_parser('decisions')
    d.add_argument('review_dirs', nargs='+')
    pr = sub.add_parser('prepare')
    pr.add_argument('--glob', default='*')
    pr.add_argument('--top', type=int, default=50)
    pr.add_argument('--procs', type=int, default=4)
    pr.add_argument('--no-render', action='store_true')
    a = ap.parse_args(argv)
    if a.cmd == 'recall':
        cs = tuple(c if c == 'all' else int(c) for c in a.cutoffs.split(','))
        res = recall_curve(cs, a.rank, a.cap, recall_target=a.recall_target)
        out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
        tag = f'recall_{a.rank}_cap{a.cap}_rt{a.recall_target}'
        (out / f'{tag}.json').write_text(json.dumps(res, indent=1), encoding='utf-8')
        (out / f'{tag}.md').write_text(markdown(res), encoding='utf-8')
        print(f'-> {out / tag}.json ({res["seconds"]}s)')
    elif a.cmd == 'prepare':
        prepare(a.glob, a.top, not a.no_render, a.procs)
    else:
        allr = [score_decisions(Path(x)) for x in a.review_dirs]
        for x in allr:
            print(json.dumps({k: v for k, v in x.items() if k != 'patches'}))


if __name__ == '__main__':
    main()
