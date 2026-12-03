"""Glove / boot (right_gauntlet_boot) colouring review: candidate patches for the agents that follow
tools/tripo_pipeline/LABEL_REVIEW_GLOVES_BOOTS.md, close-up renders, and writing the accepted ones (user request 2026-11-27).

    python -X utf8 tools/tripo_pipeline/label_review/cuff_review.py prepare <set> [--race R ...]
    python -X utf8 tools/tripo_pipeline/label_review/cuff_review.py apply <set> [--race R ...] [--apply]

prepare: for each race, at the LOD the app has selected, writes .codex_jobs/label_review/<set>/gloves_boots/<race>/ with
  candidates.json (patches: id, faces, from -> to, why), sheet_p<N>.png (per patch: context / now / proposed, outlined),
  cuffs.png (cuff_views.py) and task.md. Candidates (right forearm / hand / lower leg / foot / knee only):
    rim    base faces of a cuff's rim / inner wall: a garment neighbour across a convex fold (>= 30 deg), grown over smooth
           base faces up to 2 rings, never across a concave crease (rule 1)
    lips   the Lips rule at strength 100 with skin allowed as a source colour (rule 1)
    spike  garment faces with 2+ skin neighbours (rule 2), proposed -> base
    strip  a small garment patch (<= 12 faces, grouped across smooth edges) whose border is mostly skin: a spike, strip or
           island lying on the bare forearm / shin, joined to the cuff only across its crease (rule 2), proposed -> base
    bite   skin faces on the outer surface clearly below that level (a red wedge cut into the shaft), -> the colour around them
    tooth  skin faces with 2+ garment neighbours, proposed -> their colour (rule 2)
    odd    a garment face whose neighbours are all one other garment colour (rules 4, 5)
    stud   a stud / rivet dome found by studs.py with faces off the stud colour, -> the stud colour (the whole bump is one colour)
apply: reads decisions.json in each race folder:
  {"patches": {"<id>": {"decision": "accept" | "reject" | "recolour", "role": "<role, for recolour>", "reason": "..."}}}
  and merges the accepted / recoloured faces into the edits file through the app's API (never over the user's own edits).
  Without --apply it only reports.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import urllib.parse

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import shell_complete as sc  # noqa: E402  (geometry, read_glb via lr, lips_reference)
import apply as ap  # noqa: E402
from render import outlined, BLENDER  # noqa: E402
import cuff_views  # noqa: E402
import studs as ST  # noqa: E402

lr = sc.lr
RB = HERE / 'render_blender.py'
ROLES = ['base', 'primary', 'secondary', 'tertiary', 'accent']
HEX = ['E61923', '19D228', '1E41EB', 'F5DC14', 'E119DC']
LIMB = ('arm', 'forearm', 'hand', 'thigh', 'leg', 'foot', 'knee')
MODULE = 'right_gauntlet_boot'
SUBDIR = 'gloves_boots'        # output folder under .codex_jobs/label_review/<set>/ (the sandal run sets 'sandals')


def tb(p):
    p = np.asarray(p, float)
    return np.stack([p[..., 0], -p[..., 2], p[..., 1]], -1)


def units(set_id):
    import urllib.request
    q = urllib.parse.urlencode({'id': f'set:{set_id}'})
    with urllib.request.urlopen(f'{ap.APP}/api/v2/item?{q}', timeout=60) as r:
        d = json.loads(r.read())
    return [u for u in d['units'] if u['module'] == MODULE and u.get('lod')]


def load(set_id, u):
    red = ROOT / 'models' / set_id / u['job'] / u['race'] / MODULE / 'reduced'
    lod = u['lod']
    v, f, orig = lr.read_glb(red / f'lod_error_{lod}.glb')
    cur = ap.app_edits({'set': set_id, 'race': u['race'], 'module': MODULE, 'lod': lod, 'job': u['job']})
    rec = cur.get('edits') if isinstance(cur.get('edits'), dict) and 'error' not in cur.get('edits') else {}
    user = {int(k): r for k, r in ((rec or {}).get('faces') or {}).items()}
    lab = orig.copy()
    for k, r in user.items():
        lab[k] = r
    z = np.load(red / f'lod_error_{lod}_colors.npz')
    names = [str(x) for x in z['body_part_names']]
    bp = z['body_part_glb_order']
    part = [names[k] if 0 <= k < len(names) else '' for k in bp] if len(bp) == len(f) else [''] * len(f)
    return red, lod, v, f, orig, lab, user, part, cur, rec


def candidates(v, f, lab, part, user):
    g = sc.geometry(v, f)
    P, S, L, area, h = lr.prep(v, f)
    right = np.array([p.endswith('.r') and p.startswith(LIMB) for p in part])
    prop, why = {}, defaultdict(set)

    def put(i, r, w):
        if i in user or not right[i] or r == lab[i]:
            return
        prop.setdefault(i, r)
        why[i].add(w)
    # studs / rivets (studs.py, user request 2026-11-27): the whole dome takes the stud colour; first, so a stud face keeps this
    # proposal whatever the rules below say about it (its sub-case `centre` = a face whose edge neighbours are all the stud colour)
    stud_groups = []
    for sd in ST.detect(v, f, lab, part=part, keep=frozenset(user)):
        for i, r in sd['change'].items():
            put(i, r, 'stud')
        stud_groups.append([i for i in sd['change'] if 'stud' in why.get(i, ())])
    # lips with skin as a source colour
    lp = lr.lip_pass(lab, P, S, L, area, h, no_from=(), **lr.strength_params(100))
    for i in range(len(f)):
        if lab[i] == 'base' and lp[i] != 'base':
            put(i, lp[i], 'lips')
    # rim: base face with a garment neighbour across a convex fold, grown over smooth base faces (<= 2 rings, no concave)
    seed = {}
    for i in range(len(f)):
        if lab[i] != 'base' or not right[i]:
            continue
        c = Counter(lab[j] for j, s in g['nb'][i] if lab[j] != 'base' and s >= 30)
        if c:
            seed[i] = c.most_common(1)[0][0]
    fr = dict(seed)
    for i, r in seed.items():
        put(i, r, 'rim')
    for _ in range(2):
        nf = {}
        for i, r in fr.items():
            for j, s in g['nb'][i]:
                if lab[j] == 'base' and right[j] and j not in seed and j not in nf and abs(s) < 30:
                    nf[j] = r
        for j, r in nf.items():
            put(j, r, 'rim')
        seed.update(nf); fr = nf
    # spikes / teeth / odd single faces
    for i in range(len(f)):
        nb = [lab[j] for j, _ in g['nb'][i]]
        if len(nb) < 3:
            continue
        nbase = sum(r == 'base' for r in nb)
        if lab[i] != 'base' and nbase >= 2:
            put(i, 'base', 'spike')
        elif lab[i] == 'base' and len(nb) - nbase >= 2:
            put(i, Counter(r for r in nb if r != 'base').most_common(1)[0][0], 'tooth')
        elif lab[i] != 'base' and nbase == 0 and len(set(nb)) == 1 and nb[0] != lab[i]:
            put(i, nb[0], 'odd')
    # strips / islands on the skin (rule 2; the user's corrections after the first run, 2026-11-27): garment faces grouped
    # across SMOOTH edges only (|fold| < 30 deg); a small group (<= 12 faces) whose border is mostly skin (>= 60% of its edge
    # length) lies on the skin, joined to the cuff only across the cuff's crease -> base. MP10 + MP15: 10 faces flagged, 4 of
    # them the user's own fixes (of 13).
    gar = np.array([r != 'base' for r in lab])
    par = list(range(len(f)))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]; x = par[x]
        return x
    for (a_, b_), s_ in zip(P, S):
        if gar[a_] and gar[b_] and abs(s_) < 30:
            par[find(a_)] = find(b_)
    per = defaultdict(float); bas = defaultdict(float); mem = defaultdict(list)
    for i in np.flatnonzero(gar):
        mem[find(i)].append(i)
    for (a_, b_), l_ in zip(P, L):
        for x, y in ((a_, b_), (b_, a_)):
            if gar[x] and (not gar[y] or find(x) != find(y)):
                per[find(x)] += l_
                if not gar[y]:
                    bas[find(x)] += l_
    for r_, fs in mem.items():
        if len(fs) <= 12 and all(right[i] for i in fs) and per[r_] > 0 and bas[r_] / per[r_] >= .6:
            for i in fs:
                put(i, 'base', 'strip')
    # red bites below the cuff top (rule 1, outer surface): per limb, the cuff's top level is the median position of its
    # skin|garment boundary along the limb axis (hand / foot -> body); a skin face on the limb's outer surface clearly below
    # it (not on the hand / foot) -> the garment colour around it.
    cen = g['c']; nrm = g['n']
    for limb, ends in (('arm', ('hand',)), ('leg', ('foot',))):
        sel = np.array([right[i] and part[i].startswith(('arm', 'forearm', 'hand') if limb == 'arm' else ('thigh', 'leg', 'foot', 'knee'))
                        for i in range(len(f))])
        end = np.array([sel[i] and part[i].startswith(ends) for i in range(len(f))])
        if sel.sum() < 20 or not end.any():
            continue
        X = cen[sel]; c0 = X.mean(0)
        ax = np.linalg.svd(X - c0, full_matrices=False)[2][0]
        if (c0 - cen[end].mean(0)) @ ax < 0:
            ax = -ax
        t = (cen - c0) @ ax
        bnd = [i for i in np.flatnonzero(sel) if any((lab[j] == 'base') != (lab[i] == 'base') for j, _ in g['nb'][i])]
        if len(bnd) < 6:
            continue
        lev = float(np.median(t[bnd])); q1, q3 = np.percentile(t[bnd], [25, 75])
        m = max(.75 * (q3 - q1), .01 * h)
        radial = cen - (c0 + np.outer(t, ax))
        rn = radial / np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1e-12)
        outer = (nrm * rn).sum(1) > .3
        for i in np.flatnonzero(sel & outer):
            if lab[i] == 'base' and t[i] < lev - m and not part[i].startswith(ends):
                cc = Counter(lab[j] for j, _ in g['nb'][i] if lab[j] != 'base')
                if cc:
                    put(i, cc.most_common(1)[0][0], 'bite')
    # a 'spike' next to a face proposed to become garment is the same rim seen from the other side: rule 1 wins (first run,
    # MP15 2026-11-27: the judges rejected those spikes as unfixed inner walls)
    # (Plate Basic 05 run, same day: the 'strip' candidates had the same failure, 3 right of 13: guarded the same way)
    for i in [i for i, w in why.items() if w <= {'spike', 'strip'}]:
        if any(prop.get(j, 'base') != 'base' and lab[j] == 'base' for j, _ in g['nb'][i]):
            prop.pop(i, None); why.pop(i, None)
    # patches: connected candidate faces with the same proposal
    seen, pats = set(), []
    for sg in stud_groups:              # one patch per stud, although the faces to change on it need not touch
        sg = sorted(i for i in sg if i in prop and i not in seen)
        if sg:
            seen.update(sg); pats.append(sg)
    for s0 in sorted(prop):
        if s0 in seen:
            continue
        st, pf = [s0], []
        seen.add(s0)
        while st:
            i = st.pop(); pf.append(i)
            for j, _ in g['nb'][i]:
                if j in prop and j not in seen and prop[j] == prop[s0]:
                    seen.add(j); st.append(j)
        pats.append(sorted(pf))
    pats.sort(key=len, reverse=True)
    out = []
    for k, pf in enumerate(pats):
        out.append({'id': k, 'faces': [int(i) for i in pf], 'from': dict(Counter(str(lab[i]) for i in pf)), 'to': prop[pf[0]],
                    'why': sorted({w for i in pf for w in why[i]}),
                    'body_part': Counter(part[i] for i in pf).most_common(1)[0][0]})
    return g, out


def render_sheets(v, f, lab, g, pats, outdir: Path, per_page=16):
    outdir = Path(outdir).resolve(); work = outdir / "_render"; work.mkdir(parents=True, exist_ok=True)
    VB = tb(v); H = np.ptp(VB, 0).max(); C = VB[f].mean(1); N = tb(g['n'])
    np.savez(work / 'mesh.npz', v=VB, f=f, mat=np.array([ROLES.index(r) for r in lab]))
    tiles = []
    for p in pats:
        cf = p['faces']; k = p['id']
        tgt = C[cf].mean(0); n = N[cf].mean(0)
        if np.linalg.norm(n) < .3:
            n = tgt - C.mean(0); n[2] = 0
        n /= np.linalg.norm(n); d = -n; D = 2 * H
        ext = max(np.linalg.norm(C[cf] - tgt, axis=1).max(), .01 * H)
        close = max(5 * ext, .10 * H); clip_r = max(1.5 * ext, .05 * H)
        base = dict(loc=(tgt - d * D).tolist(), dir=d.tolist(), up=[0, 0, 1] if abs(d[2]) < .95 else [0, 1, 0], clip_end=4 * H,
                    mask_faces=cf, target=tgt.tolist(), probe=C[cf][:12].tolist(), wire=True)
        ov = [[i, ROLES.index(p['to'])] for i in cf]
        tiles.append(dict(base, out=str(work / f'{k}_ctx.png'), ortho=.35 * H, clip_start=D - .2 * H))
        tiles.append(dict(base, out=str(work / f'{k}_now.png'), ortho=close, clip_start=D - clip_r))
        tiles.append(dict(base, out=str(work / f'{k}_new.png'), ortho=close, clip_start=D - clip_r, override=ov))
    if not tiles:
        return []
    spec = {'mesh': str(work / 'mesh.npz'), 'colors': [[int(x[i:i + 2], 16) / 255 for i in (0, 2, 4)] for x in HEX], 'dim': .6,
            'resolution': [280, 280], 'wire_thickness': H * .0008, 'tiles': tiles}
    (work / 'spec.json').write_text(json.dumps(spec))
    r = subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RB), '--', str(work / 'spec.json')], capture_output=True, text=True)
    if 'RENDER_DONE' not in r.stdout:
        raise RuntimeError(r.stdout[-1500:])
    W = 280; pages = []
    for p0 in range(0, len(pats), per_page):
        chunk = pats[p0:p0 + per_page]; rows = (len(chunk) + 1) // 2
        im = Image.new('RGB', (W * 6 + 10, rows * (W + 18)), 'white'); dr = ImageDraw.Draw(im)
        for kk, p in enumerate(chunk):
            x0 = (kk % 2) * (W * 3 + 10); y0 = (kk // 2) * (W + 18)
            fr = ', '.join(f'{a}' for a in p['from'])
            dr.text((x0 + 3, y0 + 3), f"#{p['id']} {len(p['faces'])}f {fr} -> {p['to']} ({'/'.join(p['why'])}) {p['body_part']}", fill='black')
            for j, nm in enumerate(('ctx', 'now', 'new')):
                im.paste(outlined(work / f"{p['id']}_{nm}.png"), (x0 + j * W, y0 + 18))
        pth = outdir / f'sheet_p{p0 // per_page}.png'; im.save(pth); pages.append(pth)
    return pages


TASK = """# Glove / boot colouring review: {set} / {race} (LOD {lod})

Follow `tools/tripo_pipeline/LABEL_REVIEW_GLOVES_BOOTS.md` (read it first). Goal: clean separation between skin (red, `base`)
and the gauntlet / boot.

- `cuffs.png`: the skin|garment boundary rings, 4 views around the limb + 2 along it (into the opening).
- `sheet_p*.png`: one candidate patch per block: context / now / proposed (outlined). The header says
  `#id faces from -> to (why) body part`.
- Design views (what the colours should be): {views}
- `candidates.json`: the patches (faces, from, to, why).

Judge EVERY patch and write `decisions.json` in this folder:
{{"patches": {{"<id>": {{"decision": "accept" | "reject" | "recolour", "role": "<only for recolour>", "reason": "<short>"}}}}}}
Accept a patch only when the proposed colour is clearly right by the rules (cuff rim / inner wall -> the cuff band's colour;
a spike or flap above the cuff -> base; a tooth / odd face -> its surroundings; `stud`: the outlined faces are part of a
stud / rivet bump (its sides, base or centre) -> the stud colour, the whole bump is one colour). Reject when unsure: skipping costs little,
a wrong colour costs the user a repaint. Do not edit any other file.
"""


def prepare(set_id, races):
    out = []
    for u in units(set_id):
        if races and u['race'] not in races:
            continue
        red, lod, v, f, orig, lab, user, part, cur, rec = load(set_id, u)
        od = ROOT / '.codex_jobs' / 'label_review' / set_id / SUBDIR / u['race']
        od.mkdir(parents=True, exist_ok=True)
        g, pats = candidates(v, f, lab, part, user)
        (od / 'candidates.json').write_text(json.dumps({'set': set_id, 'race': u['race'], 'job': u['job'], 'lod': lod,
                                                        'source_sha256': cur.get('source_sha256'),
                                                        'edits_updated_at': (rec or {}).get('updated_at'), 'patches': pats}, indent=1))
        pages = render_sheets(v, f, lab, g, pats, od)
        e = red / 'label_edits' / f'lod_{lod}.json'
        if not e.is_file():
            tmp = od / '_noedits' / 'reduced' / 'label_edits'; tmp.mkdir(parents=True, exist_ok=True)
            e = tmp / f'lod_{lod}.json'; e.write_text(json.dumps({'lod': lod, 'faces': {}}))
            cuff_views.red_override[str(e)] = red
        cuff_views.sheet(e, od / 'cuffs.png')
        views = ', '.join(f'`{(ROOT / u["views"][k].lstrip("/").replace("files/", "", 1)).as_posix()}`'
                          for k in ('front', 'front_three_quarter', 'back', 'back_three_quarter') if k in (u.get('views') or {}))
        (od / 'task.md').write_text(TASK.format(set=set_id, race=u['race'], lod=lod, views=views), encoding='utf-8')
        print(f"{u['race']}: {len(pats)} patches, {sum(len(p['faces']) for p in pats)} faces, {len(pages)} sheet(s) -> {od}")
        out.append(str(od))
    return out


def apply_(set_id, races, write):
    log = []
    for u in units(set_id):
        if races and u['race'] not in races:
            continue
        od = ROOT / '.codex_jobs' / 'label_review' / set_id / SUBDIR / u['race']
        if not (od / 'decisions.json').is_file():
            print(f"{u['race']}: no decisions.json, skipped"); continue
        cj = json.loads((od / 'candidates.json').read_text())
        dec = json.loads((od / 'decisions.json').read_text()).get('patches', {})
        red, lod, v, f, orig, lab, user, part, cur, rec = load(set_id, u)
        if cur.get('source_sha256') != cj.get('source_sha256') or (rec or {}).get('updated_at') != cj.get('edits_updated_at'):
            print(f"{u['race']}: the LOD or its edits changed since prepare, skipped (prepare again)"); continue
        faces = {str(k): r for k, r in user.items()}
        add = {}
        for p in cj['patches']:
            d = dec.get(str(p['id'])) or {}
            dd = str(d.get('decision', '')).lower()
            role = p['to'] if dd == 'accept' else d.get('role') if dd == 'recolour' else None
            if role is None:
                continue
            if role not in (cur.get('roles') or ROLES):
                print(f"{u['race']}: patch {p['id']} role {role} not assignable, skipped"); continue
            for i in p['faces']:
                if i not in user and orig[i] != role:
                    add[str(i)] = role
        faces.update(add)
        print(f"{u['race']}: {len(add)} faces from {sum(1 for d in dec.values() if str(d.get('decision','')).lower() in ('accept','recolour'))}"
              f" of {len(cj['patches'])} patches", '(written)' if write and add else '')
        if write and add:
            body = {'id': f'set:{set_id}', 'race': u['race'], 'module': MODULE, 'lod': lod, 'job': u['job'],
                    'source_sha256': cur['source_sha256'], 'base_updated_at': (rec or {}).get('updated_at'), 'face_count': cur['faces'],
                    'faces': faces, 'marks': sorted((rec or {}).get('marks') or [])}
            if (rec or {}).get('lips'):
                body['lips'] = rec['lips']
            ap.post_edits(body)
        log.append({'race': u['race'], 'job': u['job'], 'lod': lod, 'faces': add})
    if write:
        p = ROOT / '.codex_jobs' / 'label_review' / set_id / SUBDIR / 'applied.json'
        p.write_text(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'lods': log}, indent=1))
        print(p)


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('cmd', choices=('prepare', 'apply'))
    a.add_argument('set')
    a.add_argument('--race', action='append')
    a.add_argument('--apply', action='store_true')
    a = a.parse_args(argv)
    if a.cmd == 'prepare':
        prepare(a.set, a.race)
    else:
        apply_(a.set, a.race, a.apply)


if __name__ == '__main__':
    main()
