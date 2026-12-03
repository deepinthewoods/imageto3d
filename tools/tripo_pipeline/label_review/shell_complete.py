"""Complete a closed piece's hidden walls with the piece's colour (user request 2026-11-27: "make sure the whole shoulder pad is
coloured magenta", the inside / underneath surfaces next to the shoulder are hard to see and paint; then: "the pads might or
might not be magenta": the default mode `pads` finds the pauldrons' colour per model (the garment role covering most of the
`shoulder` body parts) and only adds that colour, only on shoulder / upper-arm / upper-torso faces; mode `any` lets every hidden
wall take the colour of the piece it bounds, but on magic_plate_mail_15 that repainted yellow decoration and took colour off the
pads, so it is not the default).

Hyper3D pauldrons are closed solids (box-like lamellae). Their outer and top walls take magenta from the texture, but the walls
facing the neck, the arm and the floor are barely seen by the concept cameras and come out green / blue / yellow. A face is a hidden
wall of an X piece when a ray from it BACKWARDS (into the solid) hits an X face within `near` (x model height) facing the other way
(dot < `dot`), or within `far` when the two walls are parallel (dot < -0.95); it must face sideways or down (normal y < `maxny`) and
something must lie in front of it (a ray forwards hits a face within `cavity`, i.e. it faces into a gap, not open air). Faces are
judged per smooth same-colour patch (crease `crease` deg): a patch turns X when `share` of its area passes. Run twice (new X walls
seed the next pass). Faces the user edited are never changed; base faces are never changed.

Measured on magic_plate_mail_10 (11 races, 0p2) against the user's own pauldron painting (177 faces): precision ~0.64, recall
~0.82 (the rest of the "misses" were mostly arm-tube strips under the pad, which the patch vote and cavity test now reject).
The same test does NOT find the hidden crotch / tasset undersides the user turned from base to armour (precision 0.27, recall 0.09).

    python -X utf8 tools/tripo_pipeline/label_review/shell_complete.py <set> [--module body_armor] [--lod 0p2]
        [--mode pads|any|<role>] [--exclude rejected.json] [--apply]
Without --apply it only reports. With --apply it merges the new faces into each race's edits file through the app's API
(POST /api/v2/label_edits, optimistic base_updated_at) and writes .codex_jobs/label_review/<set>/shell_complete_<role>.json.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
sys.path.insert(0, str(HERE))
import lips_reference as lr  # noqa: E402
import apply as ap  # noqa: E402

DEFAULTS = dict(near=.08, dot=-.4, far=.14, far_dot=-.95, maxny=.2, cavity=.2, share=.5, crease=30.0, iters=2)


def normals(v, f):
    p = v[f]
    nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    return nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20), p.mean(1)


def first_hit(v, f, O, D, chunk=256):
    """Nearest triangle hit by each ray (t > 0), brute-force Moller-Trumbore (LODs are a few thousand faces)."""
    p = v[f]; A = p[:, 0]; E1 = p[:, 1] - A; E2 = p[:, 2] - A
    hit = np.full(len(O), -1); dist = np.full(len(O), np.inf)
    for s in range(0, len(O), chunk):
        o = O[s:s + chunk, None]; d = D[s:s + chunk, None]
        P = np.cross(d, E2[None]); det = (E1[None] * P).sum(-1)
        ok = np.abs(det) > 1e-14
        inv = np.where(ok, 1 / np.where(ok, det, 1), 0)
        T = o - A[None]; u = (T * P).sum(-1) * inv
        Q = np.cross(T, E1[None]); w = (d * Q).sum(-1) * inv
        t = (E2[None] * Q).sum(-1) * inv
        t = np.where(ok & (u >= 0) & (w >= 0) & (u + w <= 1) & (t > 0), t, np.inf)
        j = t.argmin(1); tm = t[np.arange(len(j)), j]
        hit[s:s + chunk] = np.where(np.isfinite(tm), j, -1); dist[s:s + chunk] = tm
    return hit, dist


def geometry(v, f) -> dict:
    h = float(np.ptp(v, 0).max())
    P, S, _L, area, _h = lr.prep(v, f)
    nb = defaultdict(list)
    for (a, b), s in zip(P, S):
        nb[a].append((b, s)); nb[b].append((a, s))
    n, c = normals(v, f)
    bh, bd = first_hit(v, f, c - n * h * 1e-4, -n)
    fh, fd = first_hit(v, f, c + n * h * 1e-4, n)
    return dict(h=h, nb=nb, n=n, c=c, area=area, bh=bh, bd=bd / h, fh=fh, fd=fd / h)


def patches(lab, g, crease):
    n = len(lab); par = list(range(n))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]; x = par[x]
        return x
    for i, lst in g['nb'].items():
        for j, s in lst:
            if lab[i] == lab[j] and abs(s) < crease:
                par[find(i)] = find(j)
    grp = defaultdict(list)
    for i in range(n):
        grp[find(i)].append(i)
    return list(grp.values())


def complete(lab, g, role=None, keep=frozenset(), region=None, **kw) -> dict[int, str]:
    """{face: new role} of hidden walls; role None = any garment role (each wall takes the colour of the piece it bounds),
    else only that role. `keep` = faces never changed (the user's edits)."""
    o = dict(DEFAULTS, **kw)
    lab = np.array(lab, dtype=object).copy(); new = {}
    bh, bd, nn, area = g['bh'], g['bd'], g['n'], g['area']
    for it in range(o['iters']):
        cand = {}
        for i in range(len(lab)):
            j = bh[i]
            if j < 0 or lab[i] == 'base' or lab[j] in ('base', lab[i]) or (role and lab[j] != role):
                continue
            if region is not None and not region[i]:
                continue
            if nn[i][1] > o['maxny'] or g['fd'][i] > o['cavity']:
                continue
            d = nn[i] @ nn[j]
            if (bd[i] < o['near'] and d < o['dot']) or (bd[i] < o['far'] and d < o['far_dot']):
                cand[i] = lab[j]
        add = {}
        for P in patches(lab, g, o['crease']):
            if lab[P[0]] == 'base':
                continue
            votes = defaultdict(float)
            for i in P:
                if i in cand:
                    votes[cand[i]] += area[i]
            if not votes:
                continue
            r, a = max(votes.items(), key=lambda kv: kv[1])
            if a >= o['share'] * area[P].sum():
                add.update({i: r for i in P if i not in keep and (region is None or region[i])})
        if not add:
            break
        for i, r in add.items():
            lab[i] = r; new[i] = r
    return new


def patch_list(g, new):
    """Connected groups of proposed faces with the same new role, largest first, as review patches."""
    seen, out = set(), []
    for s0 in sorted(new):
        if s0 in seen:
            continue
        st, pf = [s0], []
        seen.add(s0)
        while st:
            i = st.pop(); pf.append(int(i))
            for j, _ in g['nb'][i]:
                if j in new and j not in seen and new[j] == new[s0]:
                    seen.add(j); st.append(j)
        out.append(sorted(pf))
    out.sort(key=len, reverse=True)
    return [{'id': k, 'faces': pf, 'from': {}, 'to': new[pf[0]], 'why': ['shell'], 'body_part': ''} for k, pf in enumerate(out)]


PAD_PARTS = ('shoulder', 'arm_stretch', 'spine_01', 'neck')


def pad_role(red: Path, lod: str, lab, area, up, sky, c, ymin, h):
    """The pauldrons' colour and the pad region (shoulder / upper-arm / upper-torso faces), or (None, None) without body parts.

    The colour is the garment role covering most of the pads' exposed tops: faces facing up with nothing above them, in the top
    40% of the model, just outside the head (|x| between 1 and 3 head half-widths). Not by body part: the transfer often puts the
    pad on spine_01 (dwarves) and the bare top of the upper arm then outweighs it."""
    npz = red / f'lod_error_{lod}_colors.npz'
    if not npz.is_file():
        return None, None
    z = np.load(npz, allow_pickle=False)
    if 'body_part_glb_order' not in z.files or len(z['body_part_glb_order']) != len(lab):
        return None, None
    names = [str(x) for x in z['body_part_names']]
    part = np.array([names[k] if 0 <= k < len(names) else '' for k in z['body_part_glb_order']])
    head = np.array([p.startswith('head') for p in part])
    if not head.any():
        return None, None
    mid = float(np.median(c[head, 0]))
    hw = max(float(np.percentile(np.abs(c[head, 0] - mid), 95)), 1e-6)
    dx = np.abs(c[:, 0] - mid)
    sel = (lab != 'base') & (up > .3) & (sky < 0) & (dx > hw) & (dx < 3 * hw) & (c[:, 1] > ymin + .6 * h)
    votes = defaultdict(float)
    for k in np.flatnonzero(sel):
        votes[lab[k]] += area[k]
    if not votes:
        return None, None
    region = np.array([p.startswith(PAD_PARTS) for p in part])
    return max(votes, key=votes.get), region


def propose(red: Path, lod: str, user_faces: dict, mode: str = 'pads'):
    """(orig labels, current labels, geometry, {face: new role}, info) for one LOD. mode 'pads': walls of the pauldrons' colour,
    only on shoulder / upper-arm / upper-torso faces; 'any': every garment role anywhere; else a role name."""
    v, f, orig = lr.read_glb(red / f'lod_error_{lod}.glb')
    lab = orig.copy()
    for k, r in user_faces.items():
        lab[int(k)] = r
    g = geometry(v, f)
    keep = frozenset(int(k) for k in user_faces)
    info = {}
    if mode == 'pads':
        sky = first_hit(v, f, g['c'] + np.array([0, g['h'] * 1e-4, 0]), np.tile([0., 1., 0.], (len(f), 1)))[0]
        role, region = pad_role(red, lod, lab, g['area'], g['n'][:, 1], sky, g['c'], float(v[:, 1].min()), float(np.ptp(v[:, 1])))
        info['pad_role'] = role
        if role is None:
            return orig, lab, g, {}, info
        new = complete(lab, g, role, keep=keep, region=region)
    else:
        new = complete(lab, g, None if mode == 'any' else mode, keep=keep)
    return orig, lab, g, {i: r for i, r in new.items() if r != lab[i]}, info


def main(argv=None):
    ap_ = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap_.add_argument('set')
    ap_.add_argument('--module', default='body_armor')
    ap_.add_argument('--lod', default='selected', help="a LOD (0p2) or 'selected' (default: the LOD the app has selected per race)")
    ap_.add_argument('--mode', default='pads', help="pads (default: the pauldrons' own colour, found per model), any, or a role")
    ap_.add_argument('--race', action='append', help='only these races (repeatable)')
    ap_.add_argument('--exclude', help='json {race: [face, ...]} of proposals rejected in a visual check')
    ap_.add_argument('--sheets', help='dir: write <dir>/<race>/candidates.json + sheet_p*.png (one block per patch) for a visual check')
    ap_.add_argument('--decisions', help="dir of <race>/decisions.json ({'patches': {id: {'decision': 'accept'|'reject'}}}) from "
                     "that check: only accepted patches are written")
    ap_.add_argument('--apply', action='store_true')
    a = ap_.parse_args(argv)
    excl = json.loads(Path(a.exclude).read_text(encoding='utf-8')) if a.exclude else {}
    log = []
    sel = {}
    if a.lod == 'selected':
        import urllib.parse, urllib.request
        with urllib.request.urlopen(f"{ap.APP}/api/v2/item?{urllib.parse.urlencode({'id': f'set:{a.set}'})}", timeout=60) as r:
            sel = {(u['race'], u['job']): u.get('lod') for u in json.loads(r.read())['units'] if u['module'] == a.module}
    for red in sorted((ROOT / 'models' / a.set).glob(f'*/*/{a.module}/reduced')):
        job, race = red.parts[-4], red.parts[-3]
        if a.race and race not in a.race:
            continue
        lod = sel.get((race, job)) if a.lod == 'selected' else a.lod
        if not lod:
            continue
        sj = {'set': a.set, 'race': race, 'module': a.module, 'lod': lod, 'job': job}
        cur = ap.app_edits(sj)
        if cur.get('job') not in (None, job):
            continue                      # an older conversion of this race; the app serves another job
        if cur.get('locked'):
            print(f'{race}: approved (locked), skipped')
            continue
        if not (red / f'lod_error_{lod}.glb').is_file():
            continue
        rec = cur.get('edits') if isinstance(cur.get('edits'), dict) and 'error' not in cur.get('edits') else {}
        faces = dict((rec or {}).get('faces') or {})
        orig, lab, g, new, info = propose(red, lod, faces, a.mode)
        if cur.get('faces') != len(orig):
            print(f'{race}: face count {cur.get("faces")} != GLB {len(orig)}, skipped')
            continue
        drop = set(int(i) for i in excl.get(race, []))
        if a.sheets or a.decisions:
            pats = patch_list(g, new)
            for p_ in pats:
                p_['from'] = dict(Counter(str(lab[i]) for i in p_['faces']))
            if a.sheets and pats:
                import cuff_review
                od = Path(a.sheets).resolve() / race; od.mkdir(parents=True, exist_ok=True)
                (od / 'candidates.json').write_text(json.dumps({'race': race, 'job': job, 'lod': lod, 'patches': pats}, indent=1))
                v, f, _ = lr.read_glb(red / f'lod_error_{lod}.glb')
                cuff_review.render_sheets(v, f, lab, g, pats, od)
            if a.decisions:
                dp = Path(a.decisions) / race / 'decisions.json'
                dec = json.loads(dp.read_text(encoding='utf-8')).get('patches', {}) if dp.is_file() else {}
                cj = json.loads((Path(a.decisions) / race / 'candidates.json').read_text()) if (Path(a.decisions) / race / 'candidates.json').is_file() else {'patches': []}
                ok = {i for p in cj['patches'] if str((dec.get(str(p['id'])) or {}).get('decision', '')).lower() == 'accept' for i in p['faces']}
                drop |= set(new) - ok
        add = sorted(i for i in new if i not in drop)
        entry = {'race': race, 'job': job, 'lod': lod, **info, 'faces': {str(i): new[i] for i in add}, 'from': {str(i): str(lab[i]) for i in add},
                 'rejected_in_check': sorted(drop & set(new)), 'base_updated_at': (rec or {}).get('updated_at')}
        if a.apply and add:
            for i in add:
                faces[str(i)] = new[i]
            body = {'id': f'set:{a.set}', 'race': race, 'module': a.module, 'lod': lod, 'job': job,
                    'source_sha256': cur['source_sha256'], 'base_updated_at': (rec or {}).get('updated_at'), 'face_count': cur['faces'],
                    'faces': faces, 'marks': sorted((rec or {}).get('marks') or [])}
            if (rec or {}).get('lips'):
                body['lips'] = rec['lips']
            ap.post_edits(body)
        print(f'{race}: {info} {len(add)} faces', dict(Counter((str(lab[i]), new[i]) for i in add)),
              '(written)' if a.apply and add else '')
        log.append(entry)
    if a.apply:
        out = ROOT / '.codex_jobs' / 'label_review' / a.set / f'shell_complete_{a.mode}.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'module': a.module, 'lod': a.lod, 'mode': a.mode,
                                   'params': DEFAULTS, 'lods': log}, indent=1), encoding='utf-8')
        print(out)


if __name__ == '__main__':
    main()
