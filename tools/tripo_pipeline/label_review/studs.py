"""Stud detector for the label review (user request 2026-11-27: "the yellow studs ... are on a lot of the models and they're often not
painted right; develop a system so you can identify these").

A stud / rivet on a reduced LOD is a small DOME: a compact cluster of small faces (the reduction keeps small faces only where there is
detail), convex inside, meeting the plate around it at a concave crease. The automatic labels usually get most of the dome yellow
(tertiary) and leave green / blue / red faces on its sides and sometimes its centre; a few studs are missed whole. `detect` finds the domes
from the GEOMETRY and uses the existing labels only to learn the stud colour and to confirm candidates:

  1. small faces (longest edge <= `edge_max` x model size) are grouped across every edge that is not a concave crease (signed fold
     > -`concave` deg): each group is a convex cap;
  2. a cap is a dome when it is small (`r_min`..`r_max` x model size), round (`round_min`), its normals fan out from its centre
     (`diverge_min`), it stands proud of the ring of faces around it (`proud_min` x its radius) and most of its outline is a concave crease
     or a drop onto larger faces (`rim_min`); caps bigger than a stud that still hold stud colour are cut again at sharper concave creases;
  3. the stud colour is the garment role that domes have and their surrounding rings do not (`role=` forces it; default tertiary);
  4. SEEDED domes (>= `seed_share` of their area already in the stud colour) are studs; PLAIN domes (no stud colour at all) are studs only
     when the model has at least `plain_min_seeded` seeded studs and the dome has their size (`plain_size` x the seeded median radius) and
     a clearly better shape (`plain_*`): "the studs of this design look like this";
  5. the stud is the whole dome: every face of it -> the stud colour. Then the old scratchpad rule as a sub-case (kind `centre`): a face
     whose edge neighbours are all the stud colour takes it too.
No texture is used. The `_colors.npz` vote shares do carry some extra evidence (ground truth: 37 of the 86 faces the user turned yellow
have a tertiary vote share > 0.2, median 0.11, against 20 such faces elsewhere on the model), but the geometry alone already finds 85 of
the 86, so they are left out to keep the detector usable on any labelled mesh.

Ground truth (the user's hand-painted studs, breastplate_07 dwarf_female right_gauntlet_boot LOD 0p2, 16 studs): see `score` /
`--score` and LABEL_REVIEW_GUIDE.md "Stud detector".

    python -X utf8 tools/tripo_pipeline/label_review/studs.py <set> [--race R ...] [--module M ...] [--lod selected|0p2] [--role tertiary]
        [--labels current|original] [--sheets DIR] [--apply]
    python -X utf8 tools/tripo_pipeline/label_review/studs.py --score          # precision / recall on the ground truth
Without --apply it only reports and writes <out>/<race>/<module>/studs.json (+ sheets with --sheets; default out
.codex_jobs/label_review/<set>/studs/). --apply merges the proposed faces into each unit's edits through the app's API (POST
/api/v2/label_edits, optimistic base_updated_at; a face the user's saved edits already set is never changed; approved / locked sets are
skipped) and writes <out>/applied.json.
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

DEFAULTS = dict(
    edge_max=.03,          # a stud face's longest edge <= edge_max x model size
    concave=25.0,          # caps are cut at concave creases sharper than this (deg)
    trim_flat=18.0,        # plate faces are taken off a cap: reached from outside it across edges flatter than this (deg)
    long_edge=3.0,         # ... and faces whose longest edge is over this x the cap's median (plate slivers)
    r_min=.004, r_max=.024,   # dome radius / model size
    min_faces=4,
    round_min=.45,         # sqrt(minor / major variance) of the dome's footprint
    diverge_min=.25,       # mean outward tilt of the normals (sin of the angle to the dome axis, signed by the direction from the centre)
    proud_min=.15,         # height of the dome's top above its surrounding ring / radius (not asked of strongly seeded domes)
    rim_min=.5,            # share of the outline length that is a concave crease
    split_concave=(40.0, 60.0),   # oversized caps holding stud colour are cut again at these sharper concave creases
    seed_share=.15,        # a dome with at least this area share of the stud colour is seeded
    seed_strong=.5,        # ... strongly: below it the dome needs the weak_* shape too
    weak_round=.6, weak_diverge=.5,
    plain_min_seeded=3,    # plain domes need this many seeded studs on the model ...
    plain_size=(.7, 1.4),  # ... their size (x the seeded median radius) ...
    plain_ref=None,        # ... or, with too few seeded studs, this radius / model size (the stud size of the set's other races;
                           #     user 2026-11-28: colonial_warm_outfit_20 buttons uncoloured on six races, right on the others)
    plain_round=.7, plain_diverge=.6, plain_proud=.8, plain_rim=.65,   # ... and a clearly better shape
    centre=True,           # sub-case: a face whose edge neighbours are all the stud colour
    default_role='tertiary',
)
GROUND_TRUTH = ('breastplate_07_hand_me_down_cuirass', '924972d38d74', 'dwarf_female', 'right_gauntlet_boot', '0p2')


# ------------------------------------------------------------------------------------------------------------------------ geometry
def geometry(v, f) -> dict:
    """Per-face normals, centroids, areas, longest edge; manifold edge pairs with signed fold (deg, + convex) and length; edge and
    vertex neighbours (welded)."""
    v = np.asarray(v, float); f = np.asarray(f, np.int64)
    P, S, L, area, h = lr.prep(v, f)
    p = v[f]
    nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    n = nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20)
    e = np.stack([np.linalg.norm(p[:, 1] - p[:, 0], axis=1), np.linalg.norm(p[:, 2] - p[:, 1], axis=1),
                  np.linalg.norm(p[:, 0] - p[:, 2], axis=1)], 1)
    nb = [[] for _ in range(len(f))]
    for (a, b), s, ln in zip(P, S, L):
        nb[a].append((int(b), float(s), float(ln))); nb[b].append((int(a), float(s), float(ln)))
    _, inv = np.unique(np.round(v / (h * 1e-5)).astype(np.int64), axis=0, return_inverse=True)
    fw = inv.reshape(-1)[f]
    vf = defaultdict(list)
    for i, t in enumerate(fw):
        for x in set(t.tolist()):
            vf[x].append(i)
    return dict(h=float(h), P=P, S=S, L=L, area=area, n=n, c=p.mean(1), max_edge=e.max(1), nb=nb, fw=fw, vf=vf, perim=e.sum(1))


def _caps(g, mask, concave):
    """Groups of `mask` faces joined across edges that are not concave creases sharper than `concave`."""
    par = np.arange(len(mask))

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for (a, b), s in zip(g['P'], g['S']):
        if mask[a] and mask[b] and s > -concave:
            ra, rb = find(a), find(b)
            if ra != rb:
                par[ra] = rb
    out = defaultdict(list)
    for i in np.flatnonzero(mask):
        out[find(i)].append(int(i))
    return list(out.values())


def _trim(g, fs, flat, long_edge=3.0):
    """Take the plate's own faces off a cap: faces reached from outside the cap across edges flatter than `flat` deg (a cap leaks onto
    the small plate faces beside a stud where its crease is shallow). Returns the remaining edge-connected pieces; a cap that would
    lose more than half its faces is returned whole (it is a flat patch, the shape test rejects it)."""
    S = set(fs)
    gone = set()
    queue = [i for i in fs if any(j not in S and abs(s) < flat for j, s, _l in g['nb'][i])]
    gone.update(queue)
    while queue:
        i = queue.pop()
        for j, s, _l in g['nb'][i]:
            if j in S and j not in gone and abs(s) < flat:
                gone.add(j); queue.append(j)
    if len(gone) > .5 * len(fs):
        gone = set()
    # long plate slivers that hang on a dome: a stud's faces are all about the same size
    med = float(np.median(g['max_edge'][list(fs)]))
    gone |= {i for i in fs if g['max_edge'][i] > long_edge * med}
    if not gone:
        return [list(fs)]
    left = S - gone
    out = []
    while left:
        s0 = left.pop(); comp = [s0]; st = [s0]
        while st:
            i = st.pop()
            for j, _s, _l in g['nb'][i]:
                if j in left:
                    left.discard(j); comp.append(j); st.append(j)
        out.append(comp)
    return out


def cap_features(g, fs) -> dict:
    """Shape of one cap: centre, axis, radius (/ model size), roundness, divergence of the normals, height above the surrounding ring
    (/ radius), share of the outline that is a concave crease, the ring faces."""
    fs = np.asarray(fs); S = set(fs.tolist())
    a = g['area'][fs]; A = float(a.sum()) or 1e-20
    c = (g['c'][fs] * a[:, None]).sum(0) / A
    ax = (g['n'][fs] * a[:, None]).sum(0)
    spread = float(np.linalg.norm(ax) / A)              # 1 flat, ~0.5 hemisphere, 0 closed
    ax = ax / (np.linalg.norm(ax) or 1)
    d = g['c'][fs] - c
    dt = d - np.outer(d @ ax, ax)
    nt = g['n'][fs] - np.outer(g['n'][fs] @ ax, ax)
    dl = np.linalg.norm(dt, axis=1)
    diverge = float(((dt * nt).sum(1) / np.maximum(dl, 1e-20) * a).sum() / A)
    # footprint: second moments of the corner points in the plane across the axis
    pts = g['_v'][g['_f'][fs]].reshape(-1, 3) - c
    pt = pts - np.outer(pts @ ax, ax)
    radius = float(np.linalg.norm(pt, axis=1).max())
    ev = np.linalg.eigvalsh(pt.T @ pt / len(pt))
    roundness = float(np.sqrt(max(ev[1], 0) / max(ev[2], 1e-30)))
    ring = set()
    for x in set(g['fw'][fs].reshape(-1).tolist()):
        ring.update(g['vf'][x])
    ring -= S
    ring = sorted(ring)
    out_len = conc_len = 0.0
    for i in fs:
        for j, s, ln in g['nb'][i]:
            if j in S:
                continue
            out_len += ln
            if s < -20:
                conc_len += ln
        if len(g['nb'][i]) < 3:          # naked / non-manifold edges count as open outline (never a crease)
            out_len += max(g['perim'][i] - sum(ln for _j, _s, ln in g['nb'][i]), 0.0)
    if ring:
        ra = g['area'][ring]
        rc = (g['c'][ring] * ra[:, None]).sum(0) / max(float(ra.sum()), 1e-20)
        top = float((pts @ ax).max())
        proud = float(((c - rc) @ ax + top) / max(radius, 1e-20))     # the dome's top above the ring's mean level
        ring_edge = float(np.median(g['max_edge'][ring]))
    else:
        proud, ring_edge = 0.0, 0.0
    return dict(centre=c, axis=ax, radius=radius / g['h'], area=A, spread=spread, diverge=diverge, roundness=roundness, proud=proud,
                rim=conc_len / max(out_len, 1e-20), ring=ring, ring_edge=ring_edge / g['h'])


def _is_dome(ft, n_faces, o, share=1.0) -> bool:
    """The less of the dome is already in the stud colour, the better its shape must be: STRONG (share >= seed_strong): round, fanning
    normals, creased outline; WEAK (seed_share..seed_strong): + proud of its ring and the `weak_*` shape; PLAIN (below seed_share):
    the `plain_*` shape."""
    if n_faces < o['min_faces'] or not (o['r_min'] <= ft['radius'] <= o['r_max']):
        return False
    if share < o['seed_share']:
        return (ft['roundness'] >= o['plain_round'] and ft['diverge'] >= o['plain_diverge'] and ft['proud'] >= o['plain_proud']
                and ft['rim'] >= o['plain_rim'])
    ok = ft['roundness'] >= o['round_min'] and ft['diverge'] >= o['diverge_min'] and ft['rim'] >= o['rim_min']
    if share < o['seed_strong']:
        ok = ok and ft['proud'] >= o['proud_min'] and ft['roundness'] >= o['weak_round'] and ft['diverge'] >= o['weak_diverge']
    return ok


def _role_area(lab, area, fs) -> dict:
    out = defaultdict(float)
    for i in fs:
        out[str(lab[i])] += float(area[i])
    return dict(out)


def stud_role(g, lab, domes, default='tertiary'):
    """The garment role the domes have and their rings do not: sum over domes of (area share inside - area share in the ring), domes
    voting only with a positive contrast >= 0.15. None when no role stands out on at least one dome."""
    score = defaultdict(float); votes = Counter()
    for fs, ft in domes:
        ins = _role_area(lab, g['area'], fs); A = sum(ins.values()) or 1e-20
        rng = _role_area(lab, g['area'], ft['ring']); R = sum(rng.values()) or 1e-20
        for r, x in ins.items():
            if r in ('base', 'uncertain'):
                continue
            d = x / A - rng.get(r, 0.0) / R
            if d >= .15:
                score[r] += d; votes[r] += 1
    if not score:
        return None
    best = max(score, key=lambda r: (score[r], r == default))
    return best


# -------------------------------------------------------------------------------------------------------------------------- detect
def detect(v, f, labels, part=None, role=None, keep=frozenset(), g=None, return_info=False, **params):
    """Studs of one labelled mesh. v [nv, 3], f [n, 3], labels [n] role names; part = per-face body part names (optional: studs on the
    head and the bare anchor hand / foot parts whose faces are all base are skipped by the garment test anyway; given, `head` faces are
    never studs); role = force the stud colour (None: learnt, see stud_role); keep = faces never changed (the user's own edits).
    Returns a list of {id, kind: seeded | plain | centre, faces, change: {face: role} (faces that would change), centre [x, y, z],
    radius (model units), roles: {role: faces} now, proposed, score, features}, sorted by id; with return_info also
    {'role', 'candidates' (rejected domes), 'params'}."""
    o = dict(DEFAULTS, **params)
    v = np.asarray(v, float); f = np.asarray(f, np.int64)
    lab = np.asarray(labels, dtype=object)
    g = dict(g or geometry(v, f)); g['_v'] = v; g['_f'] = f
    h = g['h']; n = len(f)
    small = g['max_edge'] <= o['edge_max'] * h
    if part is not None:
        small &= ~np.array([str(p).startswith('head') for p in part])
    caps = [(q, cap_features(g, q)) for fs in _caps(g, small, o['concave']) if len(fs) >= o['min_faces']
            for q in _trim(g, fs, o['trim_flat'], o['long_edge']) if len(q) >= o['min_faces']]
    # the stud colour, from the caps that are already domes
    first = [(fs, ft) for fs, ft in caps if _is_dome(ft, len(fs), o, o['seed_share'])]
    colour = role or stud_role(g, lab, first, o['default_role']) or o['default_role']

    def share(fs):
        a = g['area'][fs]
        return float(a[np.array([lab[i] == colour for i in fs])].sum() / max(float(a.sum()), 1e-20))
    # oversized caps that hold stud colour: cut again at sharper concave creases (a stud whose crease is shallow on one side has merged
    # with its neighbour or the plate)
    work = []
    for fs, ft in caps:
        if ft['radius'] > o['r_max'] and share(fs) >= .05:
            pieces = [(fs, ft)]
            for cc in o['split_concave']:
                nxt = []
                for pf, pt in pieces:
                    if pt['radius'] <= o['r_max']:
                        nxt.append((pf, pt)); continue
                    m = np.zeros(n, bool); m[pf] = True
                    nxt += [(q2, cap_features(g, q2)) for q in _caps(g, m, cc) if len(q) >= o['min_faces']
                            for q2 in _trim(g, q, o['trim_flat'], o['long_edge']) if len(q2) >= o['min_faces']]
                pieces = nxt
            work += pieces
        else:
            work.append((fs, ft))
    seeded, plain, rejected = [], [], []
    for fs, ft in work:
        sh = share(fs)
        garment = sum(lab[i] != 'base' for i in fs) + sum(lab[i] != 'base' for i in ft['ring'])
        if garment < .5 * (len(fs) + len(ft['ring'])):          # a bump of bare skin (knuckle, toe, nose): not a stud
            rejected.append((fs, ft, sh, 'skin')); continue
        if sh >= o['seed_share'] and _is_dome(ft, len(fs), o, sh):
            seeded.append((fs, ft, sh))
        elif sh < o['seed_share'] and _is_dome(ft, len(fs), o, 0.0):
            plain.append((fs, ft, sh))
        else:
            rejected.append((fs, ft, sh, 'shape'))
    studs = [dict(kind='seeded', fs=fs, ft=ft, share=sh) for fs, ft, sh in seeded]
    if len(seeded) >= o['plain_min_seeded'] or o['plain_ref']:
        med = float(np.median([ft['radius'] for _, ft, _ in seeded])) if len(seeded) >= o['plain_min_seeded'] else float(o['plain_ref'])
        for fs, ft, sh in plain:
            if o['plain_size'][0] * med <= ft['radius'] <= o['plain_size'][1] * med:
                studs.append(dict(kind='plain', fs=fs, ft=ft, share=sh))
            else:
                rejected.append((fs, ft, sh, 'plain size'))
    else:
        rejected += [(fs, ft, sh, 'plain, too few seeded studs') for fs, ft, sh in plain]
    out = []
    new = lab.copy()
    for s in studs:
        fs, ft = s['fs'], s['ft']
        change = {int(i): colour for i in fs if lab[i] != colour and i not in keep}
        for i in change:
            new[i] = colour
        score = min(1.0, .25 * min(ft['diverge'] / .5, 1) + .25 * min(ft['proud'] / .6, 1) + .25 * ft['rim'] + .25 * min(s['share'] / .5, 1))
        out.append(dict(kind=s['kind'], faces=sorted(int(i) for i in fs), change=change, centre=[float(x) for x in ft['centre']],
                        radius=float(ft['radius'] * h), roles=dict(Counter(str(lab[i]) for i in fs)), proposed=colour,
                        score=round(score, 3), features=_round_features(ft, s['share'])))
    if o['centre']:
        # sub-case (the scratchpad stud_fill.py rule, LABEL_REVIEW_GUIDE.md run notes): all edge neighbours are the stud colour
        in_stud = {i for d in out for i in d['faces']}
        for i in range(n):
            if new[i] == colour or i in keep or i in in_stud:
                continue
            nbr = [new[j] for j, _s, _l in g['nb'][i]]
            if len(nbr) >= 3 and all(r == colour for r in nbr):
                out.append(dict(kind='centre', faces=[i], change={i: colour}, centre=[float(x) for x in g['c'][i]],
                                radius=float(g['max_edge'][i] / 2), roles={str(lab[i]): 1}, proposed=colour, score=.9, features={}))
    for k, d in enumerate(out):
        d['id'] = k
    if return_info:
        cand = [dict(faces=sorted(int(i) for i in fs), why=why, features=_round_features(ft, sh)) for fs, ft, sh, why in rejected]
        return out, dict(role=colour, role_forced=bool(role), candidates=cand, params={k: o[k] for k in DEFAULTS},
                         seeded=len(seeded), plain=sum(1 for d in out if d['kind'] == 'plain'))
    return out


def _round_features(ft, share):
    return dict(radius_rel=round(ft['radius'], 5), roundness=round(ft['roundness'], 3), diverge=round(ft['diverge'], 3),
                proud=round(ft['proud'], 3), rim=round(ft['rim'], 3), spread=round(ft['spread'], 3), stud_colour_share=round(share, 3))


def apply_studs(labels, studs) -> np.ndarray:
    new = np.asarray(labels, dtype=object).copy()
    for s in studs:
        for i, r in s['change'].items():
            new[int(i)] = r
    return new


# --------------------------------------------------------------------------------------------------------------------------- score
def score(orig, final, studs, role='tertiary') -> dict:
    """Per-face confusion of "should be `role`" (the labels after the proposals vs the user's FINAL labels) and per-stud counts
    (a truth stud = an edge-connected group of final `role` faces, given by the caller's adjacency in `studs`' mesh)."""
    orig = np.asarray(orig, dtype=object); final = np.asarray(final, dtype=object)
    new = apply_studs(orig, studs)
    truth = final == role; pred = new == role
    changed = new != orig
    tp = int((truth & pred).sum()); fp = int((~truth & pred).sum()); fn = int((truth & ~pred).sum())
    c_ok = int((changed & truth).sum()); c_bad = int((changed & ~truth).sum())
    need = (final == role) & (orig != role)
    return {'faces': {'tp': tp, 'fp': fp, 'fn': fn, 'tn': int((~truth & ~pred).sum()),
                      'precision': round(tp / max(tp + fp, 1), 4), 'recall': round(tp / max(tp + fn, 1), 4)},
            'before': {'precision': round(float(((orig == role) & truth).sum() / max((orig == role).sum(), 1)), 4),
                       'recall': round(float(((orig == role) & truth).sum() / max(truth.sum(), 1)), 4)},
            'changes': {'proposed': int(changed.sum()), 'right': c_ok, 'wrong': c_bad, 'needed': int(need.sum()),
                        'needed_found': int((need & changed).sum()),
                        'precision': round(c_ok / max(c_ok + c_bad, 1), 4), 'recall': round(int((need & changed).sum()) / max(int(need.sum()), 1), 4),
                        'wrong_final_roles': dict(Counter(str(x) for x in final[changed & ~truth]))}}


def truth_studs(g, final, role='tertiary') -> list[list[int]]:
    m = np.asarray(final, dtype=object) == role
    return _caps(g, m, 1e9)


def stud_counts(truth_groups, studs) -> dict:
    """Truth studs matched (a detected stud covering >= half of its faces), missed, and detected studs lying mostly outside every truth
    stud (false studs); `centre` sub-case entries are not counted as studs."""
    det = [set(s['faces']) for s in studs if s['kind'] != 'centre']
    allt = set(i for t in truth_groups for i in t)
    matched = sum(1 for t in truth_groups if any(len(d & set(t)) >= .5 * len(t) for d in det))
    false = sum(1 for d in det if len(d & allt) < .5 * len(d))
    return {'truth': len(truth_groups), 'detected': len(det), 'matched': matched, 'missed': len(truth_groups) - matched, 'false': false}


def ground_truth_score(**params) -> dict:
    import common as C
    s, j, r, m, lv = GROUND_TRUTH
    lod = C.Lod(C.MODELS / s / j / r / m, lv)
    g = geometry(lod.v, lod.f)
    studs, info = detect(lod.v, lod.f, lod.orig, part=lod.body_part, g=g, return_info=True, **params)
    res = score(lod.orig, lod.final, studs, 'tertiary')
    g['_v'] = lod.v; g['_f'] = lod.f
    res['studs'] = stud_counts(truth_studs(g, lod.final), studs)
    res['role'] = info['role']
    res['kinds'] = dict(Counter(d['kind'] for d in studs))
    return res


# ----------------------------------------------------------------------------------------------------------------------------- CLI
def set_units(set_id, races=None, modules=None, app=None) -> list[dict]:
    import run as RU
    import apply as AP
    us = RU.app_units(set_id, app or AP.APP)
    return [u for u in us if (not races or u['race'] in races) and (not modules or u['module'] in modules)]


def load_unit(set_id, u, lod=None, app=None):
    """Geometry, GLB labels, current labels (GLB + the user's saved edits as the app has them) of one unit."""
    import apply as AP
    lv = u.get('lod') if lod in (None, 'selected') else lod
    if not lv:
        return None
    md = ROOT / 'models' / (u.get('model_set') or set_id) / u['job'] / u['race'] / u['module']
    red = md / 'reduced'
    v, f, orig = lr.read_glb(red / f'lod_error_{lv}.glb')
    sj = {'app_set': set_id, 'set': set_id, 'race': u['race'], 'module': u['module'], 'lod': lv, 'job': u['job']}
    cur = AP.app_edits(sj, app or AP.APP)
    rec = cur.get('edits') if isinstance(cur.get('edits'), dict) and 'error' not in cur.get('edits') else None
    user = {int(k): r for k, r in ((rec or {}).get('faces') or {}).items()}
    lab = orig.copy()
    if cur.get('faces') == len(f):
        for k, r in user.items():
            lab[k] = r
    part = None
    npz = red / f'lod_error_{lv}_colors.npz'
    if npz.is_file():
        z = np.load(npz)
        if 'body_part_glb_order' in z.files and len(z['body_part_glb_order']) == len(f):
            names = [str(x) for x in z['body_part_names']]
            part = [names[k] if 0 <= k < len(names) else '' for k in z['body_part_glb_order']]
    return dict(md=md, lod=lv, v=v, f=f, orig=orig, lab=lab, user=user, part=part, cur=cur, rec=rec, sj=sj)


def as_patches(studs, lab, part=None) -> list[dict]:
    """Studs with something to change, in cuff_review's candidate patch form (render_sheets / candidates.json)."""
    out = []
    for s in studs:
        if not s['change']:
            continue
        cf = sorted(int(i) for i in s['change'])
        bp = Counter(str(part[i]) for i in s['faces']).most_common(1)[0][0] if part is not None else ''
        out.append({'id': len(out), 'faces': cf, 'from': dict(Counter(str(lab[i]) for i in cf)), 'to': s['proposed'],
                    'why': ['stud' if s['kind'] != 'centre' else 'stud_centre'], 'body_part': bp, 'stud': s['id'], 'stud_kind': s['kind'],
                    'stud_faces': s['faces'], 'score': s['score']})
    return out


def render(v, f, lab, pats, outdir: Path):
    import cuff_review as CR
    import shell_complete as sc
    return CR.render_sheets(v, f, lab, {'n': sc.normals(np.asarray(v, float), np.asarray(f))[0]}, pats, outdir)


def post_unit(set_id, d, changes: dict, app=None) -> dict | None:
    """Merge {face: role} into the unit's edits through the app (the user's own faces are never in `changes`). None = nothing / skipped."""
    import apply as AP
    cur, rec = d['cur'], d['rec']
    faces = {str(k): r for k, r in d['user'].items()}
    add = {str(i): r for i, r in changes.items() if int(i) not in d['user'] and d['orig'][int(i)] != r}
    if not add:
        return None
    faces.update(add)
    body = {'id': f'set:{set_id}', 'race': d['sj']['race'], 'module': d['sj']['module'], 'lod': d['lod'], 'job': d['sj']['job'],
            'source_sha256': cur['source_sha256'], 'base_updated_at': (rec or {}).get('updated_at'), 'face_count': cur['faces'],
            'faces': faces, 'marks': sorted((rec or {}).get('marks') or [])}
    if (rec or {}).get('lips'):
        body['lips'] = rec['lips']
    return AP.post_edits(body, app or AP.APP)


def run_set(set_id, races=None, modules=None, lod='selected', role=None, out=None, sheets=None, write=False, app=None,
            labels='current', decisions=False, exclude=(), **params) -> dict:
    if write and labels != 'current':
        raise SystemExit('--apply needs --labels current')
    out = Path(out) if out else ROOT / '.codex_jobs' / 'label_review' / set_id / 'studs'
    loaded = []
    for u in set_units(set_id, races, modules, app):
        if f"{u['race']}/{u['module']}" in exclude:
            print(f"skip {u['race']}/{u['module']}: excluded"); continue
        if u.get('status') not in (None, 'reduced'):
            print(f"skip {u['race']}/{u['module']}: {u.get('status')}"); continue
        d = load_unit(set_id, u, lod, app)
        if d is None:
            print(f"skip {u['race']}/{u['module']}: the app has no LOD selected"); continue
        d['g'] = geometry(d['v'], d['f'])
        if labels == 'original':          # development: what the detector does on the GLB's own labels (never written)
            d['lab'] = d['orig'].copy(); d['user'] = {}
        loaded.append(d)
    # the stud colour of the SET: the role most units' studs agree on (weighted by their seeded studs)
    if role is None:
        vote = Counter()
        for d in loaded:
            _, info = detect(d['v'], d['f'], d['lab'], part=d['part'], g=d['g'], return_info=True, **params)
            vote[info['role']] += info['seeded']
        role = vote.most_common(1)[0][0] if vote and vote.most_common(1)[0][1] > 0 else None
    log = []
    for d in loaded:
        sj = d['sj']
        studs, info = detect(d['v'], d['f'], d['lab'], part=d['part'], role=role, keep=frozenset(d['user']), g=d['g'], return_info=True, **params)
        od = out / sj['race'] / sj['module']
        if decisions:      # judged run: keep only the studs whose patch a judge accepted (decisions.json from the dry run)
            dp = od / 'decisions.json'
            prev = json.loads((od / 'studs.json').read_text(encoding='utf-8')) if (od / 'studs.json').is_file() else None
            dec = json.loads(dp.read_text(encoding='utf-8')).get('patches', {}) if dp.is_file() else {}
            ok_studs = {p['stud'] for p in (prev or {}).get('patches', [])
                        if str((dec.get(str(p['id'])) or {}).get('decision', '')).lower() == 'accept'}
            studs = [st for st in studs if st['id'] in ok_studs]
        changes = {i: r for s in studs for i, r in s['change'].items()}
        od.mkdir(parents=True, exist_ok=True)
        pats = as_patches(studs, d['lab'], d['part'])
        rec = {'set': set_id, 'race': sj['race'], 'module': sj['module'], 'job': sj['job'], 'lod': d['lod'],
               'source_sha256': d['cur'].get('source_sha256'), 'edits_updated_at': (d['rec'] or {}).get('updated_at'),
               'role': info['role'], 'studs': studs, 'patches': pats, 'rejected_candidates': info['candidates'], 'params': info['params']}
        if not decisions:  # the judged run keeps the dry run's studs.json (its patch ids are what the judge decided on)
            (od / 'studs.json').write_text(json.dumps(rec, indent=1, default=_json), encoding='utf-8')
        row = {'race': sj['race'], 'module': sj['module'], 'job': sj['job'], 'lod': d['lod'], 'role': info['role'],
               'studs': dict(Counter(s['kind'] for s in studs)), 'studs_to_fix': len(pats), 'faces': len(changes),
               'from': dict(Counter(str(d['lab'][i]) for i in changes)), 'user_edited_faces': len(d['user'])}
        if sheets and pats:
            sd = Path(sheets) / sj['race'] / sj['module']
            row['sheets'] = [str(p) for p in render(d['v'], d['f'], d['lab'], pats, sd)]
        if write and changes:
            if d['cur'].get('locked'):
                row['posted'] = 'skipped: the set is approved (locked)'
            elif d['cur'].get('faces') != len(d['f']):
                row['posted'] = 'skipped: face count differs from the app'
            else:
                try:
                    row['posted'] = bool(post_unit(set_id, d, changes, app))
                except RuntimeError as e:        # 409 locked / changed in between: skip this unit
                    row['posted'] = f'skipped: {e}'
            row['changes'] = {str(i): r for i, r in changes.items()}
        print(json.dumps({k: v for k, v in row.items() if k != 'changes'}))
        log.append(row)
    if write:
        (out / 'applied.json').write_text(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'role': role, 'units': log}, indent=1),
                                          encoding='utf-8')
    return {'set': set_id, 'role': role, 'units': log, 'out': str(out)}


def _json(x):
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        return float(x)
    if isinstance(x, np.ndarray):
        return x.tolist()
    if isinstance(x, (set, frozenset)):
        return sorted(x)
    raise TypeError(type(x))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('set', nargs='?')
    ap.add_argument('--race', nargs='*')
    ap.add_argument('--module', nargs='*')
    ap.add_argument('--lod', default='selected', help="'selected' (the app's LOD per unit, default) or a level such as 0p2")
    ap.add_argument('--role', help='force the stud colour (default: learnt per set, tertiary when nothing stands out)')
    ap.add_argument('--out', help='output dir (default .codex_jobs/label_review/<set>/studs)')
    ap.add_argument('--sheets', metavar='DIR', help='render before / after sheets of every stud to fix into DIR/<race>/<module>/')
    ap.add_argument('--labels', choices=('current', 'original'), default='current',
                    help="current = the GLB's labels + the saved edits (default); original = ignore the edits (dry run only)")
    ap.add_argument('--apply', action='store_true', help='write the proposals through the app (default: dry run)')
    ap.add_argument('--decisions', action='store_true', help='with --apply: write only the studs a judge accepted in '
                    '<out>/<race>/<module>/decisions.json ({"patches": {"<id>": {"decision": "accept"|"reject"}}}, ids of the dry run)')
    ap.add_argument('--exclude', nargs='*', default=[], help='race/module units to skip (e.g. the user ground-truth unit)')
    ap.add_argument('--score', action='store_true', help='precision / recall on the ground truth unit')
    ap.add_argument('--app')
    a = ap.parse_args(argv)
    if a.score:
        print(json.dumps(ground_truth_score(), indent=1))
        return
    if not a.set:
        ap.error('a set id is required')
    res = run_set(a.set, a.race, a.module, a.lod, a.role, a.out, a.sheets, a.apply, a.app, a.labels, a.decisions, set(a.exclude))
    tot = sum(u['faces'] for u in res['units'])
    print(f"{len(res['units'])} unit(s), stud colour {res['role']}, {tot} faces proposed -> {res['out']}"
          + ('' if a.apply else '  (dry run: nothing posted, use --apply)'))


if __name__ == '__main__':
    main()
