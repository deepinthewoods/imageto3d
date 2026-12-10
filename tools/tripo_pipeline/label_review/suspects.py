"""Suspect label patches of one LOD (label review stage, user request 2026-11-27).

The review STARTS from the Lips tool at strength 100 applied to the labels (user, 2026-11-27: "lips on a hundred is a good starting
point"; `--no-lips` turns it off): the BASIS = original (or current = original + the user's saved edits, which Lips never overrides)
labels + Lips@100. Every face Lips changed is put up for review in its own patches (`lips: {"from": <role before Lips>}`, first candidate =
revert), because Lips sometimes flips a broad flat panel.
Per face: cue features from LABEL_REVIEW_GUIDE.md (changed by Lips and that Lips patch's shape, teeth / sawtooth runs, rare role, facing,
label source, texture confidence and vote margin, face size / sliver, off-body excess, boundary share, extremity), a logistic suspicion
score (weights in weights.json, fitted by `--fit` on the user's hand corrections of the basis with leave-one-set-out cross validation),
then PATCHES: suspicious faces of one role connected by an edge or a vertex that share the same likely new role, split above a size cap,
each with candidate roles, the cues that fired and a score; plus one patch per STUD that studs.py finds with faces off the stud colour
(`stud`, after the Lips patches, always rendered; `--no-studs` turns it off). Output suspects.json (Lips patches first, then by score) + face_scores.npz
(score, labels = the basis, labels_before_lips).

    python -X utf8 tools/tripo_pipeline/label_review/suspects.py <module dir> --lod 0p2 [--labels original|current] [--out DIR]
    python -X utf8 tools/tripo_pipeline/label_review/suspects.py <label_edits/lod_*.json> [--labels original]
    python -X utf8 tools/tripo_pipeline/label_review/suspects.py --fit          # refit weights.json on every edited LOD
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
import common as C  # noqa: E402
from common import lr  # noqa: E402

WEIGHTS = HERE / 'weights.json'
RARE_SHARE = 0.03
PATCH_CAP = 40            # faces; larger connected groups are split
FEATURES = ['lips_changed', 'lips_width', 'lips_size', 'tooth', 'sawtooth', 'rare_role', 'log_role_share', 'down', 'side_in', 'height', 'height2',
            'rule_label', 'low_conf', 'vote_margin', 'small', 'log_area', 'sliver', 'off_body', 'boundary', 'is_base',
            'garment_low_prior', 'base_high_prior', 'extremity']
# the cues reported per patch (fired when >= REASON_SHARE of its faces have them)
REASONS = {'lips_change': 'changed by Lips@100 (keep or revert)',
           'riser': 'made garment by the hem-riser rule although the texture saw SKIN here (base is a candidate to check first)',
           'tooth': 'tooth',
           'sawtooth': 'sawtooth run', 'rare_role': f'rare role (<{RARE_SHARE:.0%} of garment area)', 'down': 'faces down',
           'side_in': 'inward side', 'rule_label': 'label not from texture', 'low_conf': 'low texture confidence',
           'low_margin': 'weak vote for its role', 'small': 'small faces', 'off_body': 'off-body rule zone',
           'skin_continues': 'skin that smoothly continues a large bare-skin surface (the limb / body itself): usually really skin',
           'stud': 'stud / rivet dome found by studs.py: the whole bump takes the stud colour (first candidate)'}
REASON_SHARE = 0.3
RULE_CLASSES = ('riser', 'off_body')      # label sources that paint a face garment although the texture saw skin there
# Rule-class patches only for these modules. Measured on the 191 reviewed body units of the approved sets (2026-11-29; how many faces a
# perfect whole-patch judge of the rendered patches could bring to the approved labels): outfits 2287 -> 2404 with the split, body
# armour 7444 -> 7372 (the extra patches push others out of the rendered top 100, and only 3.6% of armour riser faces became skin).
RULE_CLASS_MODULES = ('outfit',)
# skin cues of a base face (user's corrections of 26 approved sets, 2026-11-29): the judges' skin -> garment recolours at openings were
# kept on 97% of the faces whose smooth skin region is tiny (<= SKIN_SMALL of the mesh area: a rim / wall cut off by creases) and on
# only 52% (armour) / 40% (outfits) of the faces that continue a large skin surface (> SKIN_BIG) with no smooth garment neighbour.
# Only `skin_continues` is shown to the judges, as a warning. `walled_off` is computed but NOT a cue: shown with its 97% it made the
# judges recolour sleeve-end rings they used to leave alone, and only 6 of those 26 faces matched the approved labels (re-judge of
# six approved units, 2026-11-29; the 97% holds for the patches judges chose by themselves, not for every walled-off patch: of the
# walled-off skin patches the judges kept, the user changed only 10-25%).
SKIN_CREASE, SKIN_SMOOTH, SKIN_SMALL, SKIN_BIG = 45.0, 30.0, 0.002, 0.02


# ----------------------------------------------------------------------------------------------------------------------------- cues
def teeth(lab, lod):
    """{face: surrounding role}: >= 2 edge neighbours of one other role and <= 1 of its own."""
    out = {}
    for i, ns in enumerate(lod.nb):
        if len(ns) < 2:
            continue
        c = Counter(lab[j] for j, _ in ns)
        own = c.pop(lab[i], 0)
        if c:
            q, k = c.most_common(1)[0]
            if k >= 2 and own <= 1:
                out[i] = q
    return out


def sawtooth(tooth, lab, lod):
    """Teeth that touch (by a vertex) another tooth of the same two-role boundary."""
    out = set()
    for i, q in tooth.items():
        pair = frozenset((lab[i], q))
        for j in lod.vnb[i]:
            if j in tooth and frozenset((lab[j], tooth[j])) == pair:
                out.add(i)
                break
    return out


def facing_flags(lod):
    n, c = lod.normal, lod.centroid
    mid_x = (lod.v[:, 0].min() + lod.v[:, 0].max()) / 2
    down = n[:, 1] < -.5
    side = (np.abs(n[:, 0]) > np.maximum(np.abs(n[:, 2]), .5)) & (n[:, 1] <= .6) & ~down
    side_in = side & ((n[:, 0] > 0) == (c[:, 0] < mid_x))
    return down, side_in


def skin_cues(lod, lab) -> tuple[np.ndarray, np.ndarray]:
    """(skin_continues, walled_off) per face, True only on base faces. A base face's smooth skin region = the base faces reached across
    edges folded less than SKIN_CREASE. `skin_continues`: the region is a large part of the mesh (the limb / body itself) and the face
    has no smooth edge to a garment face; `walled_off`: the region is tiny (a rim or wall that creases cut off from the skin)."""
    n = lod.n
    base = np.asarray(lab == 'base')
    par = np.arange(n)

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    smooth_garment = np.zeros(n, bool)
    for (a, b), s in zip(lod.P, lod.S):
        if base[a] and base[b]:
            if abs(s) < SKIN_CREASE:
                ra, rb = find(a), find(b)
                if ra != rb:
                    par[ra] = rb
        elif base[a] != base[b] and abs(s) < SKIN_SMOOTH:
            smooth_garment[a if base[a] else b] = True
    root = np.array([find(i) for i in range(n)])
    area = np.asarray(lod.area, float)
    share = (np.bincount(root, weights=area, minlength=n) / (float(area.sum()) or 1.0))[root]
    return base & (share > SKIN_BIG) & ~smooth_garment, base & (share <= SKIN_SMALL)


def lips_basis(lod: C.Lod, lab: np.ndarray, keep=None) -> np.ndarray:
    """`lab` + the Lips tool at strength 100; faces in `keep` (the user's own edits) never change."""
    new = lr.lip_pass(lab, lod.P, lod.S, lod.L, lod.area, lod.h, **lr.strength_params(100))
    if keep is not None and len(keep):
        k = np.asarray(sorted(keep), dtype=np.int64)
        new[k] = lab[k]
    return new


def basis_labels(lod: C.Lod, which: str = 'current', lips: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """(basis, labels before Lips) for the review: original or current labels, + Lips@100 unless lips=False."""
    before = lod.labels(which)
    if not lips:
        return before.copy(), before
    keep = np.flatnonzero(lod.final != lod.orig) if which == 'current' else None
    return lips_basis(lod, before, keep), before


def lips_components(lod, lab, before):
    """Per face: (width / h, faces) of its connected group of Lips changes with the same (before, after) roles; 0 for unchanged faces."""
    ch = lab != before
    par = np.arange(lod.n)

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for (a, b) in lod.P:
        if ch[a] and ch[b] and lab[a] == lab[b] and before[a] == before[b]:
            ra, rb = find(a), find(b)
            if ra != rb:
                par[ra] = rb
    root = np.array([find(i) for i in range(lod.n)])
    area = defaultdict(float); perim = defaultdict(float); cnt = Counter()
    for i in np.flatnonzero(ch):
        area[root[i]] += lod.area[i]; cnt[root[i]] += 1
    for (a, b), ln in zip(lod.P, lod.L):
        if ch[a] and root[a] != root[b]:
            perim[root[a]] += ln
        if ch[b] and root[a] != root[b]:
            perim[root[b]] += ln
    width = np.zeros(lod.n); size = np.zeros(lod.n)
    for i in np.flatnonzero(ch):
        r = root[i]
        width[i] = 2 * area[r] / max(perim[r], 1e-12) / lod.h
        size[i] = np.log(cnt[r])
    return width, size


def features(lod: C.Lod, lab: np.ndarray, before: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """(X [n, len(FEATURES)], aux) for labels `lab` (the basis) and `before` (the labels before Lips; None = no Lips applied)."""
    n = lod.n
    before = lab if before is None else before
    lips_changed = lab != before
    lips_width, lips_size = lips_components(lod, lab, before) if lips_changed.any() else (np.zeros(n), np.zeros(n))
    tooth = teeth(lab, lod)
    saw = sawtooth(tooth, lab, lod)
    garment = lab != 'base'
    g_area = float(lod.area[garment].sum()) or 1.0
    role_share = {r: float(lod.area[lab == r].sum()) / g_area for r in set(lab) if r != 'base'}
    rs = np.array([role_share.get(r, 1.0) if r != 'base' else 1.0 for r in lab])
    down, side_in = facing_flags(lod)
    ymin = lod.v[:, 1].min()
    height = (lod.centroid[:, 1] - ymin) / lod.h
    med = float(np.median(lod.area)) or 1e-12
    area_rel = lod.area / med
    sliver = np.log(np.maximum(lod.max_edge ** 2 / np.maximum(lod.area, 1e-20) / 2.31, 1.0))
    ri = {r: k for k, r in enumerate(lod.roles)}
    share = lod.share
    own = np.array([share[i, ri[lab[i]]] if lab[i] in ri and ri[lab[i]] < share.shape[1] else 0. for i in range(n)])
    other = share.copy()
    for i in range(n):
        if lab[i] in ri and ri[lab[i]] < share.shape[1]:
            other[i, ri[lab[i]]] = -1
    best_other = other.max(1) if share.shape[1] else np.zeros(n)
    margin = own - best_other if lod.has_evidence else np.ones(n)
    bnd = np.zeros(n)
    tot = np.zeros(n)
    for i, ns in enumerate(lod.nb):
        for j, ln in ns:
            tot[i] += ln
            if lab[j] != lab[i]:
                bnd[i] += ln
    boundary = bnd / np.maximum(tot, 1e-20)
    extremity = np.array([any(k in str(p) for k in C.EXTREMITY_PARTS) for p in lod.body_part])
    rule = np.array([s not in ('texture', 'mirrored') for s in lod.source])
    X = np.stack([
        lips_changed, lips_width * 100, lips_size,
        np.isin(np.arange(n), list(tooth)), np.isin(np.arange(n), list(saw)),
        rs < RARE_SHARE, np.log(np.maximum(rs, 1e-4)),
        down, side_in, height, height ** 2,
        rule, 1 - lod.confidence, margin,
        area_rel < .3, np.log(np.maximum(area_rel, 1e-3)), sliver,
        lod.off_excess > 0, boundary, ~garment,
        garment * (1 - lod.prior), (~garment) * lod.prior, extremity,
    ], 1).astype(float)
    aux = {'before': before, 'lips_changed': lips_changed, 'lips_width': lips_width, 'tooth': tooth, 'saw': saw, 'role_share': role_share, 'boundary': boundary,
           'low_margin': margin < .2, 'low_conf': lod.confidence < .6, 'small': area_rel < .3, 'down': down, 'side_in': side_in,
           'rule': rule, 'off_body': lod.off_excess > 0, 'rare': rs < RARE_SHARE, 'rule_class': rule_class(lod, lab)}
    aux['skin_continues'], aux['walled_off'] = skin_cues(lod, lab)
    return X, aux


# ------------------------------------------------------------------------------------------------------------------------ logistic
def fit_logistic(X, y, l2=1.0, iters=30):
    mu, sd = X.mean(0), X.std(0)
    sd[sd < 1e-9] = 1.0
    Z = np.hstack([np.ones((len(X), 1)), (X - mu) / sd])
    w = np.zeros(Z.shape[1])
    R = np.eye(Z.shape[1]) * l2
    R[0, 0] = 0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(Z @ w, -30, 30)))
        g = Z.T @ (p - y) + R @ w
        H = (Z * (p * (1 - p))[:, None]).T @ Z + R
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-7:
            break
    return {'features': FEATURES, 'mean': mu.tolist(), 'std': sd.tolist(), 'coef': w[1:].tolist(), 'intercept': float(w[0])}


def predict(model, X):
    z = (X - np.array(model['mean'])) / np.array(model['std'])
    return 1 / (1 + np.exp(-np.clip(z @ np.array(model['coef']) + model['intercept'], -30, 30)))


def auc(y, s):
    order = np.argsort(s, kind='mergesort')
    ranks = np.empty(len(s)); ranks[order] = np.arange(1, len(s) + 1)
    # average ranks of ties
    _, inv, cnt = np.unique(s, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, ranks); ranks = (sums / cnt)[inv]
    npos = y.sum(); nneg = len(y) - npos
    return float((ranks[y == 1].sum() - npos * (npos + 1) / 2) / max(npos * nneg, 1))


def avg_precision(y, s):
    o = np.argsort(-s); yy = y[o]
    tp = np.cumsum(yy); prec = tp / np.arange(1, len(yy) + 1)
    return float((prec * yy).sum() / max(yy.sum(), 1))


# ------------------------------------------------------------------------------------------------------------------------- patches
def face_threshold(model, default=0.02):
    return float(model.get('face_threshold', default))


def rule_class(lod, lab) -> np.ndarray:
    """Per face '' or the rule that made a GARMENT label against the texture: `riser` (hem-riser: a skin-textured face beside a garment
    edge) / `off_body` (outside the fitted body). Patches never mix these with texture-labelled faces (user's corrections 2026-11-29:
    on sandals the user set the riser faces, the foot's sides between the straps, back to skin and kept the straps beside them; a
    patch holding both could only be kept whole)."""
    out = np.array([''] * lod.n, dtype=object)
    src = np.asarray(lod.source, dtype=object)
    for name in RULE_CLASSES:
        out[(src == name) & (lab != 'base')] = name
    return out


def make_patches(lod: C.Lod, lab: np.ndarray, p: np.ndarray, aux: dict, thr: float, cap: int = PATCH_CAP,
                 rank: str = 'sum', vertex_join: bool = True, by_candidate: bool = True, by_rule: bool = True) -> list[dict]:
    cand = (p >= thr) | aux['lips_changed']        # every Lips change is reviewed
    n = lod.n
    fc = face_candidates(lod, lab, aux) if by_candidate else np.array([''] * n, dtype=object)
    if by_rule:                                    # the join key: same likely new role AND same rule class
        rc = aux['rule_class'] if 'rule_class' in aux else rule_class(lod, lab)
        fc = np.array([f'{a}|{b}' for a, b in zip(fc, rc)], dtype=object)
    par = np.arange(n)

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            par[ra] = rb
    for (a, b) in lod.P:
        if cand[a] and cand[b] and lab[a] == lab[b] and fc[a] == fc[b]:
            union(a, b)
    tooth, saw = aux['tooth'], aux['saw']
    for i in saw:        # a sawtooth run is one patch even though its teeth only share vertices
        if not cand[i]:
            continue
        for j in lod.vnb[i]:
            if j in saw and cand[j] and lab[j] == lab[i] and tooth[j] == tooth[i] and fc[j] == fc[i]:
                union(i, j)
    if vertex_join:      # suspicious faces of one role touching at a corner are one patch (strips along a boundary zig-zag)
        for i in np.flatnonzero(cand):
            for j in lod.vnb[i]:
                if j > i and cand[j] and lab[j] == lab[i] and fc[j] == fc[i]:
                    union(i, j)
    groups = defaultdict(list)
    for i in np.flatnonzero(cand):
        groups[find(i)].append(int(i))
    pieces = []
    for fs in groups.values():
        pieces += split_group(fs, p, lod, lab, cap) if len(fs) > cap else [fs]
    tot_area = float(lod.area.sum())
    out = []
    for fs in pieces:
        out.append(describe(fs, lod, lab, p, aux, tot_area))
    key = {'sum': lambda d: -d['expected'], 'max': lambda d: -d['score_max'], 'mean': lambda d: -d['score_mean'],
           'sqrt': lambda d: -d['expected'] / np.sqrt(d['n_faces'])}[rank]
    out.sort(key=lambda d: (not d.get('lips'), key(d)))      # Lips patches first (all of them are judged), then by score
    for k, d in enumerate(out):
        d['patch'] = k + 1
    return out


def make_micro_patches(lod: C.Lod, lab: np.ndarray, p: np.ndarray, aux: dict, thr: float,
                       crease_deg: float = 20.0, cap: int = 8, probs: np.ndarray | None = None,
                       roles_vocab: list[str] | None = None) -> list[dict]:
    """Phase-3 crease-respecting atomic micro-patches (eliminates mixed 40-face blobs):
    Joins suspect faces ONLY across manifold edges smoother than `crease_deg`, with the same current
    role and same top candidate role, capped at `cap` faces per patch."""
    cand = (p >= thr) | aux.get('lips_changed', np.zeros(lod.n, bool))
    n = lod.n
    if probs is not None and roles_vocab is not None:
        # Top candidate role != current role from GNN probabilities
        ri_map = {r: k for k, r in enumerate(roles_vocab)}
        fc = np.empty(n, dtype=object)
        for i in range(n):
            pr = probs[i].copy()
            ci = ri_map.get(str(lab[i]))
            if ci is not None and ci < len(pr):
                pr[ci] = -1.0
            fc[i] = str(roles_vocab[int(np.argmax(pr))])
    else:
        fc = face_candidates(lod, lab, aux)
    par = np.arange(n)

    def find(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    for (a, b), s in zip(lod.P, lod.S):
        if cand[a] and cand[b] and lab[a] == lab[b] and fc[a] == fc[b] and abs(s) < crease_deg:
            ra, rb = find(a), find(b)
            if ra != rb:
                par[ra] = rb
    groups = defaultdict(list)
    for i in np.flatnonzero(cand):
        groups[find(i)].append(int(i))
    pieces = []
    for fs in groups.values():
        pieces += split_group(fs, p, lod, lab, cap) if len(fs) > cap else [fs]
    tot_area = float(lod.area.sum()) or 1.0
    out = []
    for fs in pieces:
        d = describe(fs, lod, lab, p, aux, tot_area)
        if probs is not None and roles_vocab is not None:
            mean_pr = probs[fs].mean(axis=0)
            ranked = sorted(
                ((roles_vocab[k], float(mean_pr[k])) for k in range(len(roles_vocab)) if roles_vocab[k] != d['role']),
                key=lambda kv: -kv[1],
            )
            d['candidates'] = [r for r, _ in ranked[:3]]
            d['gnn_probs'] = {roles_vocab[k]: round(float(mean_pr[k]), 3) for k in range(len(roles_vocab))}
        out.append(d)
    out.sort(key=lambda d: (-d['expected'], -d['score_max']))
    for k, d in enumerate(out):
        d['patch'] = k + 1
    return out


def face_candidates(lod, lab, aux):
    """Per face the role it would most likely become: lip proposal, else tooth surroundings, else the other role with the longest
    shared edge, else the best other texture vote. Patches only join faces with the same candidate."""
    out = np.empty(lod.n, dtype=object)
    ri = {r: k for k, r in enumerate(lod.roles)}
    for i in range(lod.n):
        X = lab[i]
        if aux['lips_changed'][i]:
            out[i] = 'revert:' + str(aux['before'][i]); continue
        if i in aux['tooth']:
            out[i] = aux['tooth'][i]; continue
        bl = defaultdict(float)
        for j, ln in lod.nb[i]:
            if lab[j] != X:
                bl[lab[j]] += ln
        if bl:
            out[i] = max(bl, key=bl.get); continue
        if lod.has_evidence:
            sh = lod.share[i].copy()
            if X in ri and ri[X] < len(sh):
                sh[ri[X]] = -1
            out[i] = lod.roles[int(np.argmax(sh))] if len(sh) else ''
        else:
            out[i] = ''
    return out


def split_group(fs, p, lod, lab, cap):
    """Split a large group into BFS chunks of <= cap faces grown from the most suspicious unassigned face."""
    left = set(fs)
    adj = defaultdict(list)
    for i in fs:
        for j, _ in lod.nb[i]:
            if j in left:
                adj[i].append(j)
        for j in lod.vnb[i]:
            if j in left and j not in adj[i]:
                adj[i].append(j)
    order = sorted(fs, key=lambda i: -p[i])
    chunks = []
    for s in order:
        if s not in left:
            continue
        chunk, queue = [], [s]
        left.discard(s)
        while queue and len(chunk) < cap:
            x = queue.pop(0)
            chunk.append(x)
            for j in sorted(adj[x], key=lambda j: -p[j]):
                if j in left:
                    left.discard(j); queue.append(j)
        for x in queue:          # not taken: back into the pool
            left.add(x)
        chunks.append(chunk)
    return chunks


def describe(fs, lod, lab, p, aux, tot_area):
    fs = sorted(int(x) for x in fs)
    X = lab[fs[0]]
    a = lod.area[fs]
    A = float(a.sum()) or 1e-20
    S = set(fs)
    # candidate roles: lip proposals, tooth surroundings, border length, vote share
    score = defaultdict(float)
    lips_share = float((aux['lips_changed'][fs] * a).sum() / A)
    lips_from = Counter(str(aux['before'][i]) for i in fs if aux['lips_changed'][i]).most_common(1)
    for i in fs:
        w = lod.area[i] / A
        if aux['lips_changed'][i]:
            score[aux['before'][i]] += 10 * w          # revert to the role before Lips comes first
        if i in aux['tooth']:
            score[aux['tooth'][i]] += w
    border = defaultdict(float)
    for i in fs:
        for j, ln in lod.nb[i]:
            if j not in S:
                border[lab[j]] += ln
    bl = sum(border.values()) or 1e-20
    other_border = {r: v for r, v in border.items() if r != X}
    for r, v in other_border.items():
        score[r] += v / bl
    if lod.has_evidence:
        ms = (lod.share[fs] * (a / A)[:, None]).sum(0)
        for k, r in enumerate(lod.roles[:lod.share.shape[1]]):
            if r != X:
                score[r] += .5 * float(ms[k])
    rc = aux.get('rule_class')
    rule = Counter(str(rc[i]) for i in fs if rc[i]).most_common(1) if rc is not None else []
    rule = rule[0][0] if rule and rule[0][1] * 2 >= len(fs) and lips_share < .5 else None
    if rule == 'riser' and X != 'base':
        score['base'] += 10                           # the texture saw skin on a hem-riser face: skin is the first candidate
    cands = [r for r, _ in sorted(score.items(), key=lambda t: -t[1]) if r != X and r != 'uncertain']
    flags = {'lips_change': aux['lips_changed'][fs], 'riser': np.array([rule == 'riser'] * len(fs)),
             'tooth': np.array([i in aux['tooth'] for i in fs]), 'sawtooth': np.array([i in aux['saw'] for i in fs]),
             'rare_role': aux['rare'][fs], 'down': aux['down'][fs], 'side_in': aux['side_in'][fs], 'rule_label': aux['rule'][fs],
             'low_conf': aux['low_conf'][fs], 'low_margin': aux['low_margin'][fs], 'small': aux['small'][fs],
             'off_body': aux['off_body'][fs]}
    if 'skin_continues' in aux:
        flags['skin_continues'] = aux['skin_continues'][fs]
    reasons = [k for k, m in flags.items() if (m * (a / A)).sum() >= REASON_SHARE or (k in ('lips_change', 'sawtooth') and m.any())]
    c = (lod.centroid[fs] * a[:, None]).sum(0) / A
    nrm = (lod.normal[fs] * a[:, None]).sum(0)
    nrm = nrm / (np.linalg.norm(nrm) or 1)
    pts = lod.v[lod.f[fs]].reshape(-1, 3)
    parts = Counter(str(lod.body_part[i]) for i in fs)
    lips = ({'from': lips_from[0][0], 'share': round(lips_share, 3),
             'width_rel_h': round(float(aux['lips_width'][fs].max()), 4)} if lips_share >= .5 and lips_from else None)
    return {'patch': 0, 'faces': fs, 'n_faces': len(fs), 'role': str(X), 'lips': lips, 'rule': rule, 'candidates': cands,
            'candidate_scores': {r: round(score[r], 3) for r in cands},
            'border': {r: round(v / bl, 3) for r, v in sorted(border.items(), key=lambda t: -t[1])},
            'reasons': reasons, 'expected': round(float(p[fs].sum()), 3), 'score_max': round(float(p[fs].max()), 4),
            'score_mean': round(float(p[fs].mean()), 4), 'centroid': [round(float(x), 5) for x in c],
            'normal': [round(float(x), 4) for x in nrm], 'bbox': [pts.min(0).round(5).tolist(), pts.max(0).round(5).tolist()],
            'extent': round(float(np.ptp(pts, axis=0).max()), 5), 'area_share': round(A / tot_area, 5),
            'body_part': parts.most_common(1)[0][0] if parts else ''}


def stud_patches(lod: C.Lod, lab: np.ndarray, p: np.ndarray, aux: dict, patches: list[dict], keep=frozenset()) -> tuple[list[dict], str | None]:
    """Candidate kind `stud` (studs.py; user request 2026-11-27): one patch per detected stud with faces to change (`stud`:
    {kind, role, score, dome_faces}; first candidate = the stud colour), placed after the Lips patches; its faces leave the other
    non-Lips patches. Includes the old scratchpad stud-centre rule (a face whose edge neighbours are all the stud colour)."""
    import studs as ST
    found, info = ST.detect(lod.v, lod.f, lab, part=lod.body_part if lod.has_evidence else None, keep=keep, return_info=True)
    found = [s for s in found if s['change']]
    if not found:
        return patches, info['role']
    taken = {i for s in found for i in s['change']}
    tot_area = float(lod.area.sum())
    rest = []
    for d in patches:
        if d.get('lips') or not taken.intersection(d['faces']):
            rest.append(d); continue
        left = [i for i in d['faces'] if i not in taken]
        if left:
            rest.append(describe(left, lod, lab, p, aux, tot_area))
    new = []
    for s in found:
        by_role = defaultdict(list)                 # a patch has one current role (apply.py / the sheets assume it)
        for i in s['change']:
            by_role[str(lab[i])].append(i)
        for fs in by_role.values():
            d = describe(fs, lod, lab, p, aux, tot_area)
            d['candidates'] = [s['proposed']] + [r for r in d['candidates'] if r != s['proposed']]
            d['reasons'] = ['stud'] + d['reasons']
            d['stud'] = {'kind': s['kind'], 'role': s['proposed'], 'score': s['score'], 'dome_faces': s['faces']}
            new.append(d)
    new.sort(key=lambda d: -d['stud']['score'])
    out = [d for d in rest if d.get('lips')] + new + [d for d in rest if not d.get('lips')]
    for k, d in enumerate(out):
        d['patch'] = k + 1
    return out, info['role']


# ---------------------------------------------------------------------------------------------------------------------------- run
def load_model(path: Path = WEIGHTS) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8'))


def suspects(lod: C.Lod, which: str = 'current', model: dict | None = None, cap: int = PATCH_CAP, rank: str | None = None,
             lips: bool = True, studs: bool = True) -> dict:
    model = model or load_model()
    lab, before = basis_labels(lod, which, lips)
    X, aux = features(lod, lab, before)
    if lod.rel()[3] not in RULE_CLASS_MODULES:
        aux['rule_class'] = np.array([''] * lod.n, dtype=object)       # no rule-class patches, no `riser` cue (RULE_CLASS_MODULES)
    p = predict(model, X)
    patches = make_patches(lod, lab, p, aux, face_threshold(model), cap, rank or model.get('rank', 'sum'))
    stud_role = None
    if studs:
        keep = frozenset(int(i) for i in np.flatnonzero(lod.final != lod.orig)) if which == 'current' else frozenset()
        patches, stud_role = stud_patches(lod, lab, p, aux, patches, keep)
    s, j, r, m = lod.rel()
    lips_faces = np.flatnonzero(lab != before)
    return {'set': s, 'job': j, 'race': r, 'module': m, 'lod': lod.lod, 'labels': which, 'lips_strength': 100 if lips else None,
            'basis': f'{which}{" + lips@100" if lips else ""}', 'lips_applied': [int(i) for i in lips_faces],
            'source_sha256': C.sha256(lod.glb),
            'edits_updated_at': (lod.edits or {}).get('updated_at') if lod.edits_valid else None,
            'edited_faces': int((lod.final != lod.orig).sum()) if lod.edits_valid else 0, 'glb': str(lod.glb),
            'face_count': lod.n, 'roles': lod.roles, 'hex': {k: lod.hex.get(k, C.DEFAULT_HEX.get(k, '#808080')) for k in lod.roles},
            'face_threshold': face_threshold(model), 'n_suspect_faces': int((p >= face_threshold(model)).sum()),
            'n_lips_patches': sum(1 for d in patches if d.get('lips')),
            'n_stud_patches': sum(1 for d in patches if d.get('stud')), 'stud_role': stud_role,
            'reason_names': REASONS, 'patches': patches, '_p': p, '_lab': lab, '_before': before}


def write(res: dict, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in res.items() if not k.startswith('_')}
    (out / 'suspects.json').write_text(json.dumps(clean, indent=1), encoding='utf-8')
    np.savez_compressed(out / 'face_scores.npz', score=res['_p'].astype(np.float32), labels=np.array([str(x) for x in res['_lab']]),
                        labels_before_lips=np.array([str(x) for x in res['_before']]))
    return out / 'suspects.json'


# ---------------------------------------------------------------------------------------------------------------------------- fit
def training_rows(files=None):
    """[(set, lod key, X, y)] on the ORIGINAL labels of every edited LOD with valid edits."""
    rows = []
    for ep in files or C.all_edit_files():
        md, lv = C.module_of_edits(ep)
        lod = C.Lod(md, lv)
        if not lod.edits_valid:
            print(f'skip {ep}: face count differs', file=sys.stderr)
            continue
        lab, before = basis_labels(lod, 'original', True)
        X, _ = features(lod, lab, before)
        y = (lab != lod.final).astype(float)
        rows.append((lod.rel()[0], '/'.join(lod.rel()) + f'/{lv}', X, y))
    return rows


def recall_at(rows_y_p, frac):
    hit = tot = 0
    for y, p in rows_y_p:
        k = max(1, int(round(len(y) * frac)))
        top = np.argsort(-p)[:k]
        hit += y[top].sum(); tot += y.sum()
    return float(hit / max(tot, 1))


def threshold_for_recall(rows_y_p, target=0.9):
    ps = np.concatenate([p[y == 1] for y, p in rows_y_p])
    return float(np.quantile(ps, 1 - target)) if len(ps) else 0.02


def cv(rows, l2=1.0, recall_target=0.9):
    sets = sorted({r[0] for r in rows})
    folds = {}
    for s in sets:
        tr = [r for r in rows if r[0] != s]
        te = [r for r in rows if r[0] == s]
        Xtr = np.vstack([r[2] for r in tr]); ytr = np.concatenate([r[3] for r in tr])
        m = fit_logistic(Xtr, ytr, l2)
        m['face_threshold'] = threshold_for_recall([(r[3], predict(m, r[2])) for r in tr], recall_target)
        yp = [(r[3], predict(m, r[2])) for r in te]
        y = np.concatenate([a for a, _ in yp]); p = np.concatenate([b for _, b in yp])
        folds[s] = {'model': m, 'lods': len(te), 'faces': int(len(y)), 'corrected': int(y.sum()), 'auc': round(auc(y, p), 4),
                    'avg_precision': round(avg_precision(y, p), 4), 'base_rate': round(float(y.mean()), 4),
                    'recall_top5pct': round(recall_at(yp, .05), 4), 'recall_top10pct': round(recall_at(yp, .10), 4),
                    'recall_top20pct': round(recall_at(yp, .20), 4),
                    'recall_at_threshold': round(float(y[p >= m['face_threshold']].sum() / max(y.sum(), 1)), 4),
                    'flagged_at_threshold': round(float((p >= m['face_threshold']).mean()), 4)}
    return folds


def fit_all(l2=1.0, recall_target=0.9, out=WEIGHTS):
    t = time.time()
    rows = training_rows()
    folds = cv(rows, l2, recall_target)
    X = np.vstack([r[2] for r in rows]); y = np.concatenate([r[3] for r in rows])
    m = fit_logistic(X, y, l2)
    m['face_threshold'] = threshold_for_recall([(r[3], predict(m, r[2])) for r in rows], recall_target)
    m['rank'] = 'max'
    m['patch_cap'] = PATCH_CAP
    m['l2'] = l2
    m['recall_target'] = recall_target
    m['trained_on'] = {'lods': len(rows), 'faces': int(len(y)), 'corrected': int(y.sum()), 'sets': sorted({r[0] for r in rows})}
    m['cv_leave_one_set_out'] = {s: {k: v for k, v in f.items() if k != 'model'} for s, f in folds.items()}
    m['coef_by_feature'] = {k: round(c, 4) for k, c in zip(FEATURES, m['coef'])}
    m['fitted_at'] = time.strftime('%Y-%m-%d %H:%M')
    Path(out).write_text(json.dumps(m, indent=1), encoding='utf-8')
    print(json.dumps(m['cv_leave_one_set_out'], indent=1))
    print(json.dumps(m['coef_by_feature'], indent=1))
    print(f'fit on {len(rows)} LODs in {time.time() - t:.0f}s -> {out}')
    return m, folds, rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('target', nargs='?', help='module dir (with --lod) or a label_edits/lod_*.json')
    ap.add_argument('--lod')
    ap.add_argument('--labels', choices=('original', 'current'), default='current')
    ap.add_argument('--no-lips', action='store_true', help='do not start from Lips@100')
    ap.add_argument('--no-studs', action='store_true', help='no stud patches (studs.py)')
    ap.add_argument('--out', help='output dir (default .codex_jobs/label_review/<set>/<job>/<race>/<module>/lod_<lv>)')
    ap.add_argument('--weights', default=str(WEIGHTS))
    ap.add_argument('--cap', type=int, default=PATCH_CAP)
    ap.add_argument('--fit', action='store_true', help='refit weights.json on every edited LOD (leave-one-set-out CV report)')
    ap.add_argument('--l2', type=float, default=1.0)
    a = ap.parse_args(argv)
    if a.fit:
        fit_all(a.l2, out=Path(a.weights))
        return
    tp = Path(a.target)
    md, lv = C.module_of_edits(tp) if tp.suffix == '.json' else (tp, a.lod)
    if not lv:
        ap.error('--lod is required with a module dir')
    t = time.time()
    lod = C.Lod(md, lv)
    res = suspects(lod, a.labels, load_model(Path(a.weights)), a.cap, lips=not a.no_lips, studs=not a.no_studs)
    out = Path(a.out) if a.out else C.out_dir(md, lv)
    path = write(res, out)
    print(f'{len(res["patches"])} patches ({res["n_lips_patches"]} Lips patches, {len(res["lips_applied"])} Lips faces; '
          f'{res["n_suspect_faces"]} suspect faces of {lod.n}) in {time.time() - t:.1f}s -> {path}')


if __name__ == '__main__':
    main()
