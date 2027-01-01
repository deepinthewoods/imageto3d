"""Hem clean-up rules of the face labelling (user decision 2026-12-04; numpy only, shared by reduce_model.py and the app's Clean hems pass).

Two override rules of face_labels.py make garment out of faces the texture calls skin: `off_body` (a face outside the fitted base body's
clearance cannot be bare; but the fit misses the generated limb's pose, so bare forearms / ankles count as "outside") and the hem `riser`
(a base face next to garment that faces along the limb). Compared with the user's own paint on 35 units (2026-12-04 analysis, scratch
hemclean.py, variant "A+B": 238 faces fixed / 29 wrong, leave-one-set-out 244 / 40) they made most of the garment spikes on bare forearms,
ankles and feet. These rules undo exactly that:

  A  anchor_foot  an OUTFIT's anatomical-left foot (`foot.l`) is a bare alignment anchor (AGENTS.md "Regular outfit"): garment there
                  becomes base. Only the labelled LOD: the wearable mirrors the right shoe onto the left foot separately.
  B  veto         a face the off_body or riser rule made garment, whose OWN texture clearly reads skin (garment vote share < `skin_share`
                  and evidence confidence > `skin_conf`), goes back to base when it is off_body, or when it is a spike: it meets the skin
                  next to it at a fold flatter than `spike_fold` degrees (it continues the skin surface; a real hem riser stands at a
                  crease). Repeated `rounds` times, each round only where the previous one exposed new skin borders.
     orphans      (part of B, no texture gate) a rule-made garment face that is not joined to garment the rules did not make (texture /
                  neighbours / prior / symmetry) within `orphan_hops` steps through other rule-made faces goes back to base: the rules
                  only extend a real hem, a patch of rule-made garment on its own is a fit error.

Faces in `frozen` (a user's / label review's own edits in the app pass) never change; they still count as skin / garment neighbours.
Nothing here reads files; callers pass per-face arrays in one face order and the manifold edge pairs (a, b) with their fold angle.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

VERSION = 'hem-rules-20261204a'
ANCHOR_PART = 'foot.l'
RULE_SOURCES = ('off_body', 'riser')
DEFAULTS = {
    'enabled': True,          # config.json hem_rules.enabled; False = labels exactly as before
    'anchor_foot': True,      # A
    'veto': True,             # B
    'skin_share': .05,        # garment share of the face's texture votes below this ...
    'skin_conf': .8,          # ... with evidence confidence above this = the texture clearly reads skin
    'spike_fold': 45.,        # degrees: a rule-made face meeting the skin flatter than this is a spike
    'rounds': 3,
    'orphan_hops': 5,         # rule-made garment farther than this (through rule-made faces) from core garment is dropped; 0 = off
}
CONFIG = Path(__file__).resolve().parent / 'config.json'


def params(overrides: dict | None = None, config: Path | None = CONFIG) -> dict:
    """DEFAULTS, then config.json `hem_rules` (unknown keys ignored), then `overrides`."""
    out = dict(DEFAULTS)
    if config is not None:
        try:
            cfg = json.loads(Path(config).read_text(encoding='utf-8-sig')).get('hem_rules') or {}
        except (OSError, ValueError):
            cfg = {}
        out.update({k: v for k, v in cfg.items() if k in DEFAULTS})
    out.update({k: v for k, v in (overrides or {}).items() if k in DEFAULTS})
    return out


def texture_skin(share: np.ndarray, conf: np.ndarray, p: dict | None = None) -> np.ndarray:
    """Per face: its own texture clearly reads skin. `share` = (n, classes) vote shares with column 0 = base; `conf` = evidence confidence."""
    p = p or DEFAULTS
    share = np.asarray(share, float)
    garment = 1 - share[:, 0]
    return (garment < float(p['skin_share'])) & (np.asarray(conf, float) > float(p['skin_conf']))


def fold_angles(normals: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Unsigned angle (degrees) between the unit normals of the faces of each edge pair."""
    return np.degrees(np.arccos(np.clip((normals[a] * normals[b]).sum(1), -1, 1)))


def weld_pairs(v: np.ndarray, f: np.ndarray, tol: float = 1e-5):
    """Manifold face pairs (a, b) of a triangle soup (a GLB split by material has duplicated border vertices): vertices closer than `tol`
    x the model's size are welded first. Edges with more or fewer than two faces are left out."""
    v = np.asarray(v, float)
    f = np.asarray(f, np.int64)
    h = float(np.ptp(v, axis=0).max()) or 1.0
    _, inv = np.unique(np.round(v / (h * tol)).astype(np.int64), axis=0, return_inverse=True)
    fw = np.asarray(inv).reshape(-1)[f]
    return face_pairs(fw)


def face_pairs(f: np.ndarray):
    """Manifold face pairs (a, b) of an indexed triangle mesh (face_labels.face_adjacency without the import)."""
    f = np.asarray(f, np.int64)
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e.sort(axis=1)
    keep = e[:, 0] != e[:, 1]
    owner = np.tile(np.arange(len(f)), 3)[keep]
    e = e[keep]
    key = e[:, 0] * (int(f.max()) + 1 if len(f) else 1) + e[:, 1]
    order = np.argsort(key, kind='stable')
    key, owner = key[order], owner[order]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]]) if len(key) else np.zeros(0, np.int64)
    counts = np.diff(np.r_[starts, len(key)])
    two = starts[counts == 2]
    return owner[two], owner[two + 1]


def face_normals(v: np.ndarray, f: np.ndarray) -> np.ndarray:
    v = np.asarray(v, float)
    f = np.asarray(f, np.int64)
    n = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-20)


def apply(labels, source, source_names, share, conf, part_names, module, a, b, fold, frozen=None, p: dict | None = None,
          off_body_mask=None):
    """Run A + B on integer `labels` (0 = base, >0 garment roles). `source` = label source index per face into `source_names`;
    `part_names` = body part name per face (or None: no anchor rule); `a`, `b`, `fold` = manifold edge pairs and their fold angle (degrees).
    `off_body_mask` (optional bool array): faces outside the fitted base body's clearance envelope (draping skirts/robes over `foot.l`).
    Returns (labels, reason, stats): reason per face '' | 'anchor_foot' | 'orphan' | 'offbody_veto' | 'riser_veto', stats = counts."""
    p = dict(DEFAULTS, **(p or {}))
    labels = np.asarray(labels).copy()
    n = len(labels)
    reason = np.full(n, '', dtype=object)
    stats = {'anchor_foot': 0, 'orphans': 0, 'offbody_vetoed': 0, 'riser_vetoed': 0}
    if not p.get('enabled', True):
        return labels, reason, stats
    frozen = np.zeros(n, bool) if frozen is None else np.asarray(frozen, bool)
    names = [str(s) for s in source_names]
    source = np.asarray(source)
    if p.get('anchor_foot') and module == 'outfit' and part_names is not None:
        is_fl = np.asarray(part_names, dtype=object) == ANCHOR_PART
        # Guard (2026-12-16): never overwrite a draping skirt/robe hem hanging over `foot.l`.
        # Any `foot.l` garment face that is off-body OR smoothly connected (across non-extreme
        # garment edges, stopping at bare skin) to non-`foot.l` garment above belongs to the
        # draping garment, not a mistaken shoe on the bare left anchor foot.
        is_g = labels != 0
        drape = is_g & ~is_fl
        if off_body_mask is not None and len(off_body_mask) == n:
            drape = drape | (is_g & is_fl & np.asarray(off_body_mask, dtype=bool))
        if drape.any() and (is_g & is_fl & ~drape).any():
            a_arr = np.asarray(a, np.int64)
            b_arr = np.asarray(b, np.int64)
            f_arr = np.asarray(fold, float)
            adj: list[list[tuple[int, float]]] = [[] for _ in range(n)]
            for ai, bi, ang in zip(a_arr, b_arr, f_arr):
                adj[int(ai)].append((int(bi), float(ang)))
                adj[int(bi)].append((int(ai), float(ang)))
            from collections import deque
            q = deque(int(i) for i in np.flatnonzero(drape))
            while q:
                u = q.popleft()
                for nb, ang in adj[u]:
                    if not drape[nb] and is_g[nb] and is_fl[nb] and ang < 85.0:
                        drape[nb] = True
                        q.append(nb)
        m = is_fl & is_g & ~frozen & ~drape
        labels[m] = 0
        reason[m] = 'anchor_foot'
        stats['anchor_foot'] = int(m.sum())
    if p.get('veto') and share is not None and conf is not None:
        idx = [names.index(s) for s in RULE_SOURCES if s in names]
        rule = np.isin(source, idx) if idx else np.zeros(n, bool)
        offbody = source == names.index('off_body') if 'off_body' in names else np.zeros(n, bool)
        skin = texture_skin(share, conf, p)
        a = np.asarray(a, np.int64)
        b = np.asarray(b, np.int64)
        fold = np.asarray(fold, float)
        hops = int(p.get('orphan_hops') or 0)
        if hops > 0:
            g = labels != 0
            far = hops + 1
            dist = np.where(g & ~rule, 0, far)             # steps from core garment through rule-made faces
            for k in range(1, hops + 1):
                nb = np.full(n, far)
                np.minimum.at(nb, a, dist[b])
                np.minimum.at(nb, b, dist[a])
                dist[rule & (dist == far) & (nb == k - 1)] = k
            m = g & rule & ~frozen & (dist == far)
            labels[m] = 0
            reason[m] = 'orphan'
            stats['orphans'] = int(m.sum())
        for _ in range(int(p['rounds'])):
            g = labels != 0
            border = g[a] != g[b]
            fs = np.full(n, -1.0)                          # steepest fold to a skin neighbour (-1: none)
            np.maximum.at(fs, a[border], fold[border])
            np.maximum.at(fs, b[border], fold[border])
            spike = (fs >= 0) & (fs < float(p['spike_fold']))
            m = g & rule & skin & ~frozen & (spike | offbody)
            if not m.any():
                break
            labels[m] = 0
            reason[m & offbody] = 'offbody_veto'
            reason[m & ~offbody] = 'riser_veto'
        stats['offbody_vetoed'] = int((reason == 'offbody_veto').sum())
        stats['riser_vetoed'] = int((reason == 'riser_veto').sum())
    return labels, reason, stats
