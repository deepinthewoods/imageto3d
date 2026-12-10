"""Phase-4 cross-race canonical coordinate mapping, consensus prior, outlier detection, and 1-to-N transfer.

Every character set has up to 11 races wearing the same outfit/armour design, and every reduced LOD
already carries `body_part_glb_order` mapped from its race's marker base (`parts.npz`). Because races
differ markedly in proportion (dwarf squat torso, orc broad shoulders, legless gnome), raw XYZ does
not match across races — instead, this module maps each face into a race-invariant **canonical body-part
coordinate**:

    (body_part_name, u_axis, v_side, w_front, normal_local)

where `(u_axis, v_side, w_front)` are the face centroid's percentile/normalized coordinates inside its
own `body_part` bounding frame (respecting anatomical left/right and front/back).

Capabilities:
1. `consensus_for_set(unit_lods)`: for every race in a set, computes the leave-one-race-out role
   distribution `prior (N, 5)` from the OTHER races of the same set, plus per-face `outlier_score`
   (1 - consensus probability of the face's current role). Feeds Phase-2 Mesh-GNN (`extra_prior`)
   and Phase-3 `agent_tool.py`.
2. `transfer_labels(src_lod, dst_lod, src_labels, ...)`: 1-race-teaches-N transfer! Projects a
   verified reference race's labels (e.g. `human_male`) onto another race as a soft unary prior,
   then snaps boundaries to the target race's own 3D concave creases via Phase-1 signed-dihedral MRF.

CLI:
    python -X utf8 tools/tripo_pipeline/cross_race.py outliers <set_id> --module body_armor [--top 20]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

import numpy as np
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, HERE / 'label_review'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import face_labels as fl  # noqa: E402
import common as C  # noqa: E402
import mesh_features as MF  # noqa: E402

CANON_ROLES = MF.CANON_ROLES
ROLE_TO_IDX = MF.ROLE_TO_IDX
N_ROLES = MF.N_ROLES


def canonical_part_coords(lod: C.Lod) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Map every face of `lod` into normalized per-body-part coordinates (glTF: +Y up, +Z front, X left-right).

    Returns `{part_name: (face_indices (M,), coords (M, 6))}` where coords are:
        [x_norm, y_norm, z_norm, nx, ny, nz]
    with `(x_norm, y_norm, z_norm)` normalized into `[-1, 1]` inside that body part's robust `[p2, p98]`
    bounding box (handling proportion differences between human, dwarf, elf, halfling, orc, gnome).
    """
    c = lod.centroid
    n = lod.normal
    by_part = defaultdict(list)
    for i, p in enumerate(lod.body_part):
        ps = str(p)
        if ps:
            by_part[ps].append(i)
    out = {}
    for ps, idxs in by_part.items():
        ids = np.asarray(idxs, dtype=np.int64)
        pts = c[ids]
        lo = np.percentile(pts, 2, axis=0)
        hi = np.percentile(pts, 98, axis=0)
        span = np.maximum(hi - lo, 1e-4)
        mid = 0.5 * (lo + hi)
        xyz_norm = np.clip(2.0 * (pts - mid) / span, -1.5, 1.5)
        coords = np.concatenate([xyz_norm, n[ids] * 0.6], axis=1).astype(np.float64)
        out[ps] = (ids, coords)
    return out


def project_between_races(src_coords: dict[str, tuple[np.ndarray, np.ndarray]], src_role_idx: np.ndarray,
                          dst_coords: dict[str, tuple[np.ndarray, np.ndarray]], dst_n: int,
                          k: int = 5, sigma: float = 0.45) -> tuple[np.ndarray, np.ndarray]:
    """Soft role projection from one race to another in canonical per-part coordinates.

    Returns `(votes (dst_n, N_ROLES), weight_sum (dst_n,))`.
    """
    votes = np.zeros((dst_n, N_ROLES), dtype=np.float64)
    wsum = np.zeros(dst_n, dtype=np.float64)
    for ps, (d_ids, d_xy) in dst_coords.items():
        if ps not in src_coords:
            continue
        s_ids, s_xy = src_coords[ps]
        if not len(s_ids):
            continue
        kk = min(k, len(s_ids))
        dists, nbrs = cKDTree(s_xy).query(d_xy, k=kk)
        if kk == 1:
            dists = dists[:, None]
            nbrs = nbrs[:, None]
        w = np.exp(-((dists / max(sigma, 1e-4)) ** 2))
        roles_nb = src_role_idx[s_ids[nbrs]]
        for j in range(kk):
            np.add.at(votes, (d_ids, roles_nb[:, j]), w[:, j])
            wsum[d_ids] += w[:, j]
    return votes, wsum


def consensus_for_set(lods_by_race: dict[str, C.Lod], labels_by_race: dict[str, np.ndarray] | None = None,
                      k: int = 5, sigma: float = 0.45) -> dict[str, dict]:
    """Compute leave-one-race-out canonical consensus role distribution for every race in a set.

    Returns `{race: {'prior': (N, N_ROLES), 'coverage': (N,) bool, 'outlier_score': (N,) float,
                     'consensus_role': (N,) int}}`.
    """
    races = sorted(lods_by_race)
    coords = {r: canonical_part_coords(lods_by_race[r]) for r in races}
    ridx = {
        r: MF.role_indices(labels_by_race[r] if labels_by_race and r in labels_by_race else lods_by_race[r].orig)
        for r in races
    }
    out = {}
    for dst in races:
        n = lods_by_race[dst].n
        tot_votes = np.zeros((n, N_ROLES), dtype=np.float64)
        tot_w = np.zeros(n, dtype=np.float64)
        for src in races:
            if src == dst:
                continue
            v, w = project_between_races(coords[src], ridx[src], coords[dst], n, k=k, sigma=sigma)
            tot_votes += v
            tot_w += w
        cov = tot_w > 0.25
        prior = np.zeros((n, N_ROLES), dtype=np.float32)
        if cov.any():
            prior[cov] = (tot_votes[cov] / tot_w[cov, None]).astype(np.float32)
        cur = ridx[dst]
        p_cur = np.where(cov, prior[np.arange(n), cur], 1.0)
        outlier = np.where(cov, 1.0 - p_cur, 0.0).astype(np.float32)
        cons_role = np.where(cov, prior.argmax(axis=1), cur).astype(np.int64)
        out[dst] = {
            'prior': prior,
            'coverage': cov,
            'outlier_score': outlier,
            'consensus_role': cons_role,
        }
    return out


def transfer_labels(src_lod: C.Lod, dst_lod: C.Lod, src_labels: np.ndarray | None = None, *,
                    prior_weight: float = 0.55, crease_smooth: float = 0.35,
                    iters: int = 8) -> dict:
    """1-race-teaches-N transfer: project `src_lod`'s verified labels onto `dst_lod` in canonical
    body-part space and snap boundaries to `dst_lod`'s own concave creases via Phase-1 signed-dihedral MRF.

    Returns `{'labels': (N,) str array, 'changed_faces': list[int], 'prior': (N, 5)}`.
    """
    src_lab = src_lod.final if src_labels is None else np.asarray(src_labels, dtype=object)
    src_idx = MF.role_indices(src_lab)
    sc = canonical_part_coords(src_lod)
    dc = canonical_part_coords(dst_lod)
    n = dst_lod.n
    votes, wsum = project_between_races(sc, src_idx, dc, n)
    cov = wsum > 0.25
    prior = np.zeros((n, N_ROLES), dtype=np.float64)
    if cov.any():
        prior[cov] = votes[cov] / wsum[cov, None]

    # Combine dst's own texture evidence with transferred prior, then snap along signed creases
    dst_cur = MF.role_indices(dst_lod.orig)
    data = np.zeros((n, N_ROLES), dtype=np.float64)
    if dst_lod.has_evidence and dst_lod.share.ndim == 2:
        for k_i, rname in enumerate(dst_lod.roles[:dst_lod.share.shape[1]]):
            ci = ROLE_TO_IDX.get(str(rname))
            if ci is not None:
                data[:, ci] = dst_lod.confidence * dst_lod.share[:, k_i]
    else:
        data[np.arange(n), dst_cur] = 0.6

    # Restrict to roles valid on dst_lod
    valid = np.zeros(N_ROLES, bool)
    for r in dst_lod.roles:
        if r in ROLE_TO_IDX:
            valid[ROLE_TO_IDX[r]] = True
    valid[0] = True

    unary = data + np.where(cov[:, None], prior_weight * prior, 0.0)
    unary[:, ~valid] = -1e6

    P, S = dst_lod.P, dst_lod.S
    ew = fl.signed_edge_weights(S) if len(P) else np.zeros(0, float)
    lab = unary.argmax(axis=1)
    for _ in range(iters):
        score = unary.copy()
        if len(P):
            nb = np.zeros((n, N_ROLES), dtype=np.float64)
            np.add.at(nb, (P[:, 0], lab[P[:, 1]]), ew)
            np.add.at(nb, (P[:, 1], lab[P[:, 0]]), ew)
            score += crease_smooth * nb
        score[:, ~valid] = -1e6
        nxt = score.argmax(axis=1)
        if np.array_equal(nxt, lab):
            break
        lab = nxt

    out_str = np.array([CANON_ROLES[i] for i in lab], dtype=object)
    changed = [int(i) for i in np.flatnonzero(out_str != dst_lod.orig)]
    return {'labels': out_str, 'changed_faces': changed, 'prior': prior.astype(np.float32)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    ou = sub.add_parser('outliers', help='Report cross-race role outliers for a set')
    ou.add_argument('set_id')
    ou.add_argument('--module', default='body_armor')
    ou.add_argument('--top', type=int, default=15)
    a = ap.parse_args(argv)
    pv = ROOT / 'models' / a.set_id / 'pipeline_v2.json'
    d = json.loads(pv.read_text(encoding='utf-8-sig'))
    units = (d.get('lod_approval') or {}).get('units') or {}
    lods = {}
    for uk, u in units.items():
        if '/' not in uk:
            continue
        race, mod = uk.split('/', 1)
        if mod != a.module or u.get('dropped'):
            continue
        md = ROOT / 'models' / a.set_id / u['job'] / race / mod
        if (md / 'reduced' / f"lod_error_{u['lod']}.glb").is_file():
            lods[race] = C.Lod(md, u['lod'])
    cons = consensus_for_set(lods)
    summary = {}
    for r, rec in cons.items():
        summary[r] = {
            'faces': len(rec['outlier_score']),
            'outliers_gt_0p7': int((rec['outlier_score'] >= 0.7).sum()),
            'mean_outlier': round(float(rec['outlier_score'].mean()), 4),
        }
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
