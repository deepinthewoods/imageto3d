"""Rich per-face and per-edge geometric + texture feature extraction for the Phase-2 Mesh-GNN relabeller.

Vectorized numpy/scipy implementation (<0.15s per LOD on CPU). Face order is always GLB draw order
(matching `label_review/common.py` `Lod` and `label_edits.py`).
"""
from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import common as C  # noqa: E402
from common import lr  # noqa: E402
import geo_prepass as GP  # noqa: E402
import suspects as SU  # noqa: E402

CANON_ROLES = ('base', 'primary', 'secondary', 'tertiary', 'accent')
ROLE_TO_IDX = {r: i for i, r in enumerate(CANON_ROLES)}
N_ROLES = len(CANON_ROLES)

SOURCES = ('texture', 'symmetry', 'prior', 'neighbours', 'off_body', 'riser')
SRC_TO_IDX = {s: i for i, s in enumerate(SOURCES)}
MODULES = ('body_armor', 'outfit', 'right_gauntlet_boot')
MOD_TO_IDX = {m: i for i, m in enumerate(MODULES)}


def _part_group(name: str) -> int:
    """Map Armourforge body part name into 9 coarse anatomical groups."""
    s = str(name)
    if s.startswith('head'):
        return 0
    if s.startswith('neck'):
        return 1
    if s.startswith(('spine', 'root', 'chest', 'pelvis', 'skirt')):
        return 2
    if s.startswith('shoulder'):
        return 3
    if s.startswith('arm_stretch'):
        return 4
    if s.startswith('forearm'):
        return 5
    if s.startswith('hand'):
        return 6
    if s.startswith('thigh'):
        return 7
    if s.startswith(('leg_stretch', 'foot', 'knee')):
        return 8
    return 2


def role_indices(roles_arr) -> np.ndarray:
    """Map string role array to integer indices in CANON_ROLES (unknown -> 0)."""
    return np.array([ROLE_TO_IDX.get(str(r), 0) for r in roles_arr], dtype=np.int64)


def extract_graph(lod: C.Lod, lab: np.ndarray | None = None, module: str | None = None,
                  extra_prior: np.ndarray | None = None, geo: dict | None = None) -> dict:
    """Extract per-face node features `x (N, F_node)`, directed manifold edges `edge_index (2, 2E)`,
    and edge features `edge_attr (2E, F_edge)` for one LOD.

    * `lab`: current per-face role array (default: `lod.orig`).
    * `module`: module name (`body_armor`, `outfit`, `right_gauntlet_boot`); inferred from path if None.
    * `extra_prior`: optional `(N, N_ROLES)` cross-race canonical role distribution (Phase 4; zeros if None).
    """
    n = lod.n
    lab = lod.orig if lab is None else np.asarray(lab, dtype=object)
    if module is None:
        try:
            module = lod.rel()[3]
        except Exception:
            module = 'body_armor'
    cur_idx = role_indices(lab)
    cur_oh = np.eye(N_ROLES, dtype=np.float32)[cur_idx]

    # --- 1. Texture evidence aligned to CANON_ROLES (N, 5)
    tex_share = np.zeros((n, N_ROLES), dtype=np.float32)
    if lod.has_evidence and lod.share.ndim == 2:
        for k, rname in enumerate(lod.roles[:lod.share.shape[1]]):
            ci = ROLE_TO_IDX.get(str(rname))
            if ci is not None:
                tex_share[:, ci] = lod.share[:, k]
    conf = lod.confidence.astype(np.float32) if lod.has_evidence else np.ones(n, np.float32)
    own_share = tex_share[np.arange(n), cur_idx]
    other_share = tex_share.copy()
    other_share[np.arange(n), cur_idx] = -1.0
    best_other = np.maximum(other_share.max(1), 0.0)
    margin = own_share - best_other
    has_ev = np.full(n, 1.0 if lod.has_evidence else 0.0, np.float32)

    # --- 2. Label source, module, LOD kind, body part
    src_oh = np.zeros((n, len(SOURCES)), dtype=np.float32)
    for i, s in enumerate(lod.source):
        si = SRC_TO_IDX.get(str(s))
        if si is not None:
            src_oh[i, si] = 1.0
    mod_oh = np.zeros((n, len(MODULES)), dtype=np.float32)
    if module in MOD_TO_IDX:
        mod_oh[:, MOD_TO_IDX[module]] = 1.0
    is_col_lod = np.full(n, 1.0 if str(lod.lod).endswith('c') else 0.0, np.float32)

    part_oh = np.zeros((n, 9), dtype=np.float32)
    side_r = np.zeros(n, dtype=np.float32)
    side_l = np.zeros(n, dtype=np.float32)
    for i, p in enumerate(lod.body_part):
        ps = str(p)
        part_oh[i, _part_group(ps)] = 1.0
        if ps.endswith('.r'):
            side_r[i] = 1.0
        elif ps.endswith('.l'):
            side_l[i] = 1.0

    # --- 3. Prior, off-body, role rarity
    prior = lod.prior.astype(np.float32)
    off_ex = (np.clip(np.nan_to_num(lod.off_excess, nan=0.0, posinf=0.5, neginf=-0.2), -0.2, 0.5) * 10.0).astype(np.float32)
    is_base = (cur_idx == 0).astype(np.float32)
    gar_area = float(lod.area[cur_idx > 0].sum()) or 1.0
    role_area = np.bincount(cur_idx, weights=lod.area, minlength=N_ROLES) / gar_area
    role_area[0] = 1.0
    log_role_share = np.log(np.maximum(role_area[cur_idx], 1e-4)).astype(np.float32)

    # --- 4. Spatial & normal geometry
    h = float(lod.h) or 1.0
    ymin = float(lod.v[:, 1].min())
    mid_x = float(0.5 * (lod.v[:, 0].min() + lod.v[:, 0].max()))
    c = lod.centroid
    x_rel = ((c[:, 0] - mid_x) / h).astype(np.float32)
    y_norm = ((c[:, 1] - ymin) / h).astype(np.float32)
    z_norm = ((c[:, 2] - float(lod.v[:, 2].mean())) / h).astype(np.float32)
    nrm = lod.normal.astype(np.float32)
    down, side_in = SU.facing_flags(lod)

    med_area = float(np.median(lod.area)) or 1e-12
    area_rel = lod.area / med_area
    log_area = np.log(np.maximum(area_rel, 1e-3)).astype(np.float32)
    sliver = np.log(np.maximum(lod.max_edge ** 2 / np.maximum(lod.area, 1e-20) / 2.31, 1.0)).astype(np.float32)
    edge_norm = (lod.max_edge / h * 20.0).astype(np.float32)

    # --- 5. Edge topology, signed folds, teeth, boundary share, local relief
    P, S, L = lod.P, lod.S, lod.L
    pa = P[:, 0] if len(P) else np.zeros(0, np.int64)
    pb = P[:, 1] if len(P) else np.zeros(0, np.int64)
    diff = (cur_idx[pa] != cur_idx[pb]) if len(P) else np.zeros(0, bool)

    tot_len = np.zeros(n, np.float64)
    bnd_len = np.zeros(n, np.float64)
    same_cnt = np.zeros(n, np.int32)
    nb_role_cnt = np.zeros((n, N_ROLES), np.float32)
    max_conv_other = np.full(n, -1.0, np.float32)
    min_conc_same = np.full(n, 1.0, np.float32)
    min_conc_other = np.full(n, 1.0, np.float32)
    # Local 1-ring centroid average for geometric relief (positive = raised dome/ridge)
    nb_c_sum = np.zeros((n, 3), np.float64)
    nb_w_sum = np.zeros(n, np.float64)

    if len(P):
        s_norm = (S / 90.0).astype(np.float32)
        np.add.at(tot_len, pa, L)
        np.add.at(tot_len, pb, L)
        np.add.at(bnd_len, pa[diff], L[diff])
        np.add.at(bnd_len, pb[diff], L[diff])
        np.add.at(same_cnt, pa[~diff], 1)
        np.add.at(same_cnt, pb[~diff], 1)
        np.add.at(nb_role_cnt, (pa, cur_idx[pb]), 1.0)
        np.add.at(nb_role_cnt, (pb, cur_idx[pa]), 1.0)

        np.maximum.at(max_conv_other, pa[diff], s_norm[diff])
        np.maximum.at(max_conv_other, pb[diff], s_norm[diff])
        np.minimum.at(min_conc_same, pa[~diff], s_norm[~diff])
        np.minimum.at(min_conc_same, pb[~diff], s_norm[~diff])
        np.minimum.at(min_conc_other, pa[diff], s_norm[diff])
        np.minimum.at(min_conc_other, pb[diff], s_norm[diff])

        np.add.at(nb_c_sum, pa, c[pb] * L[:, None])
        np.add.at(nb_c_sum, pb, c[pa] * L[:, None])
        np.add.at(nb_w_sum, pa, L)
        np.add.at(nb_w_sum, pb, L)

    bnd_frac = (bnd_len / np.maximum(tot_len, 1e-20)).astype(np.float32)
    other_cnt = nb_role_cnt.copy()
    other_cnt[np.arange(n), cur_idx] = 0.0
    is_tooth = ((other_cnt.max(1) >= 2.0) & (same_cnt <= 1)).astype(np.float32)
    nb_c_avg = np.where(nb_w_sum[:, None] > 0, nb_c_sum / np.maximum(nb_w_sum[:, None], 1e-20), c)
    relief = (((c - nb_c_avg) * nrm).sum(1) / h * 50.0).astype(np.float32)

    # Smooth skin cues (proven strong for sleeve/trouser openings)
    skin_cont, walled_off = SU.skin_cues(lod, lab)

    # --- 6. Lips@100 structured proposal features (lets GNN learn when to keep vs reject Lips!)
    lips_lab = lr.lip_pass(lab, P, S, L, lod.area, h, **lr.strength_params(100))
    lips_idx = role_indices(lips_lab)
    lips_ch = (lips_idx != cur_idx).astype(np.float32)
    lips_oh = np.eye(N_ROLES, dtype=np.float32)[lips_idx] * lips_ch[:, None]

    # --- 7. Left-right mirror partner features (fast cKDTree)
    refl = c.copy()
    refl[:, 0] = 2.0 * mid_x - refl[:, 0]
    mdist, midx = cKDTree(c).query(refl)
    mn_agree = ((nrm * np.array([-1.0, 1.0, 1.0], np.float32)) * nrm[midx]).sum(1)
    m_valid = ((mdist / h < 0.025) & (mn_agree > 0.5)).astype(np.float32)
    m_role_oh = cur_oh[midx] * m_valid[:, None]
    m_same = ((cur_idx == cur_idx[midx]) * m_valid).astype(np.float32)
    m_tex = tex_share[midx] * m_valid[:, None]

    # --- 8. Optional cross-race canonical role prior (5) + active flag (1)
    if extra_prior is not None and extra_prior.shape == (n, N_ROLES):
        cr_prior = extra_prior.astype(np.float32)
        cr_has = np.ones(n, np.float32)
    else:
        cr_prior = np.zeros((n, N_ROLES), np.float32)
        cr_has = np.zeros(n, np.float32)

    # --- 9. Posed-base distance + raw-RGB + back-ray shell features (+17 dims -> 103 total)
    if geo is None:
        try:
            race_nm = lod.rel()[2]
        except Exception:
            race_nm = None
        geo = GP.compute_base_geometry(lod, lab=lab, race=race_nm, compute_back_rays=True)
    raw_oh = np.zeros((n, N_ROLES), dtype=np.float32)
    raw_disagree = np.zeros(n, dtype=np.float32)
    for i, r in enumerate(geo['raw_rgb_role']):
        ci = ROLE_TO_IDX.get(str(r))
        if ci is not None:
            raw_oh[i, ci] = 1.0
            if ci != cur_idx[i]:
                raw_disagree[i] = 1.0
    raw_w = np.asarray(geo['raw_rgb_weight'], dtype=np.float32)
    d_base_f = np.clip(np.asarray(geo['d_base'], dtype=np.float32), -0.2, 0.3) * 4.0
    d_ex_f = np.clip(np.asarray(geo['d_base_excess'], dtype=np.float32), -0.2, 0.3) * 8.0
    ndot_f = np.asarray(geo['base_ndot'], dtype=np.float32)
    back_g_f = np.asarray(geo['back_ray_garment'], dtype=np.float32)
    back_d_f = np.where(geo['back_hit_face'] >= 0,
                        1.0 - np.clip(np.asarray(geo['back_hit_dist'], dtype=np.float32) / 0.08, 0.0, 1.0),
                        0.0).astype(np.float32)
    back_oh = np.zeros((n, N_ROLES), dtype=np.float32)
    for i, r in enumerate(geo['back_ray_role']):
        ci = ROLE_TO_IDX.get(str(r))
        if ci is not None:
            back_oh[i, ci] = 1.0

    # --- 10. Armor-meets-body seam rim + enclosed red island + perpendicular base cues (+6 dims -> 108 total)
    _, b_csz = GP.base_component_sizes(lod, lab)
    is_encl_base = ((cur_idx == 0) & (b_csz > 0) & (b_csz <= 15)).astype(np.float32)
    log_b_csz = np.where(b_csz > 0, np.log1p(b_csz.astype(np.float32)) / 8.0, 0.0).astype(np.float32)
    seam_map = GP.detect_seam_rims(lod, lab, geo, module=module)
    is_seam_rim = np.zeros(n, dtype=np.float32)
    for fi in seam_map:
        is_seam_rim[fi] = 1.0
    d_cent_raw = geo.get('d_base_centroid')
    d_cent_f = np.clip(np.asarray(d_cent_raw if d_cent_raw is not None else geo['d_base'], dtype=np.float32), -0.2, 0.3) * 4.0
    nd_sm_raw = geo.get('base_ndot_smooth')
    ndot_sm_f = np.asarray(nd_sm_raw if nd_sm_raw is not None else geo['base_ndot'], dtype=np.float32)
    ax_raw = geo.get('limb_axis_dot')
    limb_ax_f = np.asarray(ax_raw if ax_raw is not None else np.zeros(n, np.float32), dtype=np.float32)

    # Assemble node feature matrix (N, F_node)
    x = np.concatenate([
        cur_oh,                          # 5
        tex_share,                       # 5
        conf[:, None],                   # 1
        own_share[:, None],              # 1
        best_other[:, None],             # 1
        margin[:, None],                 # 1
        has_ev[:, None],                 # 1
        src_oh,                          # 6
        mod_oh,                          # 3
        is_col_lod[:, None],             # 1
        part_oh,                         # 9
        side_r[:, None],                 # 1
        side_l[:, None],                 # 1
        prior[:, None],                  # 1
        off_ex[:, None],                 # 1
        is_base[:, None],                # 1
        log_role_share[:, None],         # 1
        x_rel[:, None],                  # 1
        np.abs(x_rel)[:, None],          # 1
        y_norm[:, None],                 # 1
        (y_norm ** 2)[:, None],          # 1
        z_norm[:, None],                 # 1
        nrm,                             # 3
        down.astype(np.float32)[:, None],      # 1
        side_in.astype(np.float32)[:, None],   # 1
        log_area[:, None],               # 1
        sliver[:, None],                 # 1
        edge_norm[:, None],              # 1
        bnd_frac[:, None],               # 1
        is_tooth[:, None],               # 1
        max_conv_other[:, None],         # 1
        min_conc_same[:, None],          # 1
        min_conc_other[:, None],         # 1
        relief[:, None],                 # 1
        skin_cont.astype(np.float32)[:, None],   # 1
        walled_off.astype(np.float32)[:, None],  # 1
        lips_ch[:, None],                # 1
        lips_oh,                         # 5
        m_valid[:, None],                # 1
        m_same[:, None],                 # 1
        m_role_oh,                       # 5
        m_tex,                           # 5
        cr_prior,                        # 5
        cr_has[:, None],                 # 1
        raw_oh,                          # 5
        raw_w[:, None],                  # 1
        raw_disagree[:, None],           # 1
        d_base_f[:, None],               # 1
        d_ex_f[:, None],                 # 1
        ndot_f[:, None],                 # 1
        back_g_f[:, None],               # 1
        back_d_f[:, None],               # 1
        back_oh,                         # 5
        is_encl_base[:, None],           # 1
        log_b_csz[:, None],              # 1
        is_seam_rim[:, None],            # 1
        d_cent_f[:, None],               # 1
        ndot_sm_f[:, None],              # 1
        limb_ax_f[:, None],              # 1
    ], axis=1).astype(np.float32)
    x = np.nan_to_num(x, nan=0.0, posinf=5.0, neginf=-5.0)

    # Directed edge index (2, 2E) and edge attributes (2E, 6)
    if len(P):
        src_e = np.concatenate([pa, pb])
        dst_e = np.concatenate([pb, pa])
        s_rep = np.concatenate([S, S]).astype(np.float32)
        l_rep = np.concatenate([L, L]).astype(np.float32) / h * 20.0
        same_rep = np.concatenate([~diff, ~diff]).astype(np.float32)
        ndot = (nrm[pa] * nrm[pb]).sum(1).astype(np.float32)
        ndot_rep = np.concatenate([ndot, ndot])
        edge_index = np.stack([src_e, dst_e], axis=0).astype(np.int64)
        edge_attr = np.stack([
            s_rep / 90.0,
            (s_rep >= 18.0).astype(np.float32),
            (s_rep <= -18.0).astype(np.float32),
            np.clip(l_rep, 0.0, 5.0),
            same_rep,
            ndot_rep,
        ], axis=1).astype(np.float32)
    else:
        edge_index = np.zeros((2, 0), dtype=np.int64)
        edge_attr = np.zeros((0, 6), dtype=np.float32)

    # Valid roles mask on this LOD (roles that exist in palette)
    valid_roles = np.zeros(N_ROLES, dtype=bool)
    for r in lod.roles:
        if r in ROLE_TO_IDX:
            valid_roles[ROLE_TO_IDX[r]] = True
    valid_roles[0] = True

    cavity = (GP.skirt_cavity_mask(lod, geo) if module == 'outfit' else np.zeros(n, dtype=bool)).astype(np.uint8)

    return {
        'x': x,
        'edge_index': edge_index,
        'edge_attr': edge_attr,
        'cur_idx': cur_idx,
        'lips_idx': lips_idx.astype(np.int64),
        'valid_roles': valid_roles,
        'area': lod.area.astype(np.float32),
        'cavity': cavity,
    }
