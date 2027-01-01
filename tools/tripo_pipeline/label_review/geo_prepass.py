"""Geometric + Raw-RGB + Posed-Base + Inside-Surface analysis and pre-pass for character LODs.

Computes 5 clean per-face signals (all finite, zero `-3.4e38` blackouts on `leg_stretch`/`arm_stretch`)
without needing Blender:
  1. `raw_rgb_role` / `raw_rgb_weight`: Palette classification of `face_mean_source_rgb` from `_colors.npz`
     (unaffected by `wearcut`'s bare-zone `prior` overrides).
  2. `d_base` / `d_base_excess`: Signed distance outside the race's marker base mesh (`base_views/<race>/parts.npz`),
     with global + per-limb Kabsch local pose refinement so posed bare limbs (e.g. gnome arms) sit at `d_base ~= 0`
     while overhanging hems/skirts/cuffs stand cleanly outside (`d_base > thr`).
  3. `base_ndot`: `dot(face_normal, nearest_posed_base_normal)` (+1 = parallel to skin, ~0 = hem rim/lip,
     < 0 = inner garment wall facing inward toward the limb).
  4. `back_ray_garment` / `back_ray_role` / `back_ray_dist`: Short ray along `-face_normal` through thin shell
     thickness (`0.002..0.08 * H`) checking whether an opposite-facing outer garment wall sits directly behind the face.

Also provides deterministic high-precision pre-pass proposals (`propose_fixes`):
  - `release_prior_rgb`: restores garment role on `source == 'prior'` faces whose raw texture RGB clearly reads garment
    and connect to existing garment (no 4% distance cutoff; fixes shorts hems in `leg_stretch` and tall cuffs in `arm_stretch.r`).
  - `veto_offbody_skin`: reverts `source in ('off_body', 'riser')` false garment faces on smooth bare limbs whose
    raw RGB clearly reads bare skin (`base`) and sit flush with the posed base limb.
  - `inside_surface_flood`: floods unseen undersides & inner walls (facing inward/downward or backed by outer garment
    or off the posed base) from adjacent outer garment across non-concave edges, stopping at the concave crease
    (`<= -22 deg`) where the bare limb enters, using the outer shell's major garment colour.
"""
from __future__ import annotations

from collections import Counter, deque
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy.spatial import cKDTree

HERE = Path(__file__).resolve().parent
TRIPO = HERE.parent
ROOT = HERE.parents[2]
for _p in (HERE, TRIPO):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import common as C  # noqa: E402
import palette as PAL  # noqa: E402


ANCHOR_PARTS = {'head.x', 'hand.l', 'foot.l'}
SKIRT_CAVITY_PARTS = {
    'thigh_stretch.l', 'thigh_stretch.r',
    'leg_stretch.l', 'leg_stretch.r',
    'root.x', 'skirt', 'foot.l', 'foot.r',
}
LIMB_PARTS = (
    'arm_stretch.l', 'arm_stretch.r',
    'forearm_stretch.l', 'forearm_stretch.r',
    'thigh_stretch.l', 'thigh_stretch.r',
    'leg_stretch.l', 'leg_stretch.r',
)
DEFAULT_THR = 0.05


def _kabsch_rigid(src: np.ndarray, dst: np.ndarray, max_rot_deg: float = 25.0, max_trans: float = 0.25):
    """Fit rigid transform `dst ~= src @ R.T + t` with bounded rotation angle and translation."""
    sm = src.mean(0)
    dm = dst.mean(0)
    P = src - sm
    Q = dst - dm
    H = P.T @ Q
    U, _, Vt = np.linalg.svd(H)
    R = Vt.T @ U.T
    if np.linalg.det(R) < 0:
        Vt[-1, :] *= -1
        R = Vt.T @ U.T
    # Clamp rotation angle via axis-angle (Rodrigues)
    tr = float(np.clip((np.trace(R) - 1.0) * 0.5, -1.0, 1.0))
    ang = math.acos(tr)
    max_rad = math.radians(max_rot_deg)
    if ang > max_rad and ang > 1e-6:
        ax = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]], dtype=np.float64)
        ax /= max(float(np.linalg.norm(ax)), 1e-12)
        c, s = math.cos(max_rad), math.sin(max_rad)
        K = np.array([[0, -ax[2], ax[1]], [ax[2], 0, -ax[0]], [-ax[1], ax[0], 0]], dtype=np.float64)
        R = np.eye(3) + s * K + (1.0 - c) * (K @ K)
    t = dm - sm @ R.T
    tn = float(np.linalg.norm(t))
    if tn > max_trans and tn > 1e-9:
        t = t * (max_trans / tn)
    return R, t


def _load_base_mesh(race: str, root: Path = ROOT):
    p = root / 'base_views' / race / 'parts.npz'
    if not p.is_file():
        return None
    with np.load(p, allow_pickle=False) as z:
        bv = z['v'].astype(np.float64)
        bf = z['f'].astype(np.int64)
        bp = z['part'].astype(np.int64)
        bnames = [str(x) for x in z['part_names']]
    clr = None
    cp = p.with_name('clearance.json')
    if cp.is_file():
        try:
            clr = json.loads(cp.read_text(encoding='utf-8-sig'))
        except Exception:
            clr = None
    return {'v': bv, 'f': bf, 'part': bp, 'names': bnames, 'clearance': clr}


def _classify_raw_rgb(lod: C.Lod) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (raw_rgb (n,3), raw_rgb_role (n,) object, raw_rgb_weight (n,) float32)."""
    n = lod.n
    npz = lod.module_dir / 'reduced' / f'lod_error_{lod.lod}_colors.npz'
    if not npz.is_file():
        return np.zeros((n, 3), np.float32), np.array(['none'] * n, dtype=object), np.zeros(n, np.float32)
    with np.load(npz, allow_pickle=False) as z:
        if 'face_mean_source_rgb' not in z.files or 'glb_face_order' not in z.files:
            return np.zeros((n, 3), np.float32), np.array(['none'] * n, dtype=object), np.zeros(n, np.float32)
        o = z['glb_face_order']
        if len(o) != n:
            return np.zeros((n, 3), np.float32), np.array(['none'] * n, dtype=object), np.zeros(n, np.float32)
        rgb = z['face_mean_source_rgb'][o].astype(np.float64)

    pal = None
    man_p = lod.module_dir / 'reduced' / 'manifest.json'
    if man_p.is_file():
        try:
            man = json.loads(man_p.read_text(encoding='utf-8-sig'))
            if man.get('palette'):
                pal = PAL.Palette.coerce(man['palette'])
        except Exception:
            pal = None
    if pal is None:
        pal = PAL.Palette.for_dir(lod.module_dir) if hasattr(PAL.Palette, 'for_dir') else PAL.Palette.legacy_default()

    roles = ['base'] + list(pal.roles)
    cls_id, w = pal.classify(rgb)
    r_arr = np.array([roles[int(c)] if 0 <= int(c) < len(roles) else 'none' for c in cls_id], dtype=object)
    return rgb.astype(np.float32), r_arr, np.asarray(w, dtype=np.float32)


def _signed_dist_to_tris(pts: np.ndarray, bc: np.ndarray, bn: np.ndarray, tree: cKDTree):
    _, idx = tree.query(pts, k=1)
    sdist = ((pts - bc[idx]) * bn[idx]).sum(1)
    return sdist, bn[idx], idx


def _back_ray_hits(v: np.ndarray, f: np.ndarray, cent: np.ndarray, nrm: np.ndarray,
                   h: float, fids: np.ndarray, max_dist_frac: float = 0.08) -> tuple[np.ndarray, np.ndarray]:
    """For each face index in `fids`, cast a ray along `-nrm[fi]` and find the closest hit triangle
    whose normal opposes `nrm[fi]` (`dot < -0.20`) within `[0.002 * h, max_dist_frac * h]`.
    Returns `(hit_face_id (len(fids), int64; -1 if none), hit_dist_frac (len(fids), float32))`."""
    m = len(fids)
    out_face = np.full(m, -1, dtype=np.int64)
    out_dist = np.full(m, 1.0, dtype=np.float32)
    if m == 0 or len(f) == 0:
        return out_face, out_dist

    v0 = v[f[:, 0]]
    e1 = v[f[:, 1]] - v0
    e2 = v[f[:, 2]] - v0
    eps = h * 2e-3
    max_d = h * max_dist_frac
    # Triangle AABBs for fast coarse culling
    tris = v[f]
    bmin = tris.min(1)
    bmax = tris.max(1)

    for k, fi in enumerate(fids):
        O = cent[fi]
        d = -nrm[fi]
        # Ray segment AABB [O, O + d * max_d]
        p_end = O + d * max_d
        rmin = np.minimum(O, p_end) - eps
        rmax = np.maximum(O, p_end) + eps
        cand = np.flatnonzero(
            (bmax[:, 0] >= rmin[0]) & (bmin[:, 0] <= rmax[0]) &
            (bmax[:, 1] >= rmin[1]) & (bmin[:, 1] <= rmax[1]) &
            (bmax[:, 2] >= rmin[2]) & (bmin[:, 2] <= rmax[2]) &
            ((nrm @ nrm[fi]) < -0.20)
        )
        if not len(cand):
            continue
        cand = cand[cand != fi]
        if not len(cand):
            continue
        c_e1 = e1[cand]
        c_e2 = e2[cand]
        c_v0 = v0[cand]
        pvec = np.cross(d[None, :], c_e2)
        det = (c_e1 * pvec).sum(1)
        valid = np.abs(det) > 1e-10
        if not valid.any():
            continue
        inv_det = np.where(valid, 1.0 / np.where(valid, det, 1.0), 0.0)
        tvec = O[None, :] - c_v0
        u = (tvec * pvec).sum(1) * inv_det
        ok = valid & (u >= 0.0) & (u <= 1.0)
        if not ok.any():
            continue
        qvec = np.cross(tvec, c_e1)
        vv = (qvec @ d) * inv_det
        ok &= (vv >= 0.0) & (u + vv <= 1.0)
        t = (c_e2 * qvec).sum(1) * inv_det
        ok &= (t > eps) & (t <= max_d)
        if ok.any():
            hit_c = cand[ok]
            hit_t = t[ok]
            best = int(np.argmin(hit_t))
            out_face[k] = int(hit_c[best])
            out_dist[k] = float(hit_t[best] / max(h, 1e-9))
    return out_face, out_dist


def compute_base_geometry(lod: C.Lod, *, lab: np.ndarray | None = None, race: str | None = None,
                          root: Path = ROOT, compute_back_rays: bool = True) -> dict:
    """Compute finite posed-base distance, normal alignment, raw-RGB classification, and back-ray shell thickness."""
    n = lod.n
    if race is None:
        try:
            _, _, race, _ = lod.rel()
        except Exception:
            race = None
    cur_lab = lod.orig if lab is None else lab
    raw_rgb, raw_rgb_role, raw_rgb_w = _classify_raw_rgb(lod)

    d_base = np.zeros(n, dtype=np.float32)
    d_base_centroid = np.zeros(n, dtype=np.float32)
    d_base_thr = np.full(n, DEFAULT_THR, dtype=np.float32)
    d_base_excess = np.zeros(n, dtype=np.float32)
    base_ndot = np.ones(n, dtype=np.float32)
    base_ndot_smooth = np.ones(n, dtype=np.float32)
    limb_axis_dot = np.zeros(n, dtype=np.float32)
    base_aligned = False

    base = _load_base_mesh(race, root) if race else None
    if base is not None and len(base['f']) > 0:
        bv, bf, bp, bnames = base['v'], base['f'], base['part'], base['names']
        btris = bv[bf]
        bc_all = btris.mean(1)
        bn_all = np.cross(btris[:, 1] - btris[:, 0], btris[:, 2] - btris[:, 0])
        bn_all /= np.maximum(np.linalg.norm(bn_all, axis=1, keepdims=True), 1e-20)
        btree_all = cKDTree(bc_all)

        # Convert lod.v (glTF Y-up) -> Blender Z-up normalized height=2 (same frame as parts.npz)
        vb = np.column_stack([lod.v[:, 0], -lod.v[:, 2], lod.v[:, 1]]).astype(np.float64)
        low, high = vb.min(0), vb.max(0)
        origin = (low + high) * 0.5
        origin[2] = low[2]
        vb = (vb - origin) * (2.0 / max(float(high[2] - low[2]), 1e-9))

        # Stage 1: Global trimmed scale + shift ICP on reliable bare faces
        reliable_bare = (
            (cur_lab == 'base') &
            (raw_rgb_role == 'base') &
            ~np.isin(lod.source, ['prior', 'off_body', 'riser'])
        )
        if reliable_bare.sum() < 30:
            reliable_bare = (cur_lab == 'base') & ~np.isin(lod.source, ['prior', 'off_body', 'riser'])
        if reliable_bare.sum() < 20:
            reliable_bare = (cur_lab == 'base')
        bare_idx = np.flatnonzero(reliable_bare)
        s_glob, t_glob = 1.0, np.zeros(3)
        if len(bare_idx) >= 20:
            bare_pts = vb[lod.f[bare_idx]].mean(1)
            for _ in range(10):
                p = bare_pts * s_glob + t_glob
                d_nn, idx = btree_all.query(p, k=1)
                ok = d_nn < 0.09
                if ok.sum() < 20:
                    break
                q = bc_all[idx[ok]]
                p0 = bare_pts[ok]
                pm, qm = p0.mean(0), q.mean(0)
                den = float(((p0 - pm) ** 2).sum()) + 1e-12
                s_glob = float(np.clip(((p0 - pm) * (q - qm)).sum() / den, 0.85, 1.15))
                t_glob = qm - s_glob * pm
        vb_al = vb * s_glob + t_glob

        # Face centroids & normals in aligned base space
        fc_al = vb_al[lod.f].mean(1)
        p3 = vb_al[lod.f]
        fn_al = np.cross(p3[:, 1] - p3[:, 0], p3[:, 2] - p3[:, 0])
        fn_al /= np.maximum(np.linalg.norm(fn_al, axis=1, keepdims=True), 1e-20)

        # Global distance & normal agreement first (both vertex-max and centroid + smooth k=8 normal)
        sd_c, bn_near, idx_near = _signed_dist_to_tris(fc_al, bc_all, bn_all, btree_all)
        sds = [sd_c]
        for k in range(3):
            sd_k, _, _ = _signed_dist_to_tris(vb_al[lod.f[:, k]], bc_all, bn_all, btree_all)
            sds.append(sd_k)
        sdist_max = np.maximum.reduce(sds)
        ndot_all = (fn_al * bn_near).sum(1)

        k_glob = min(8, len(bc_all))
        _, nn8 = btree_all.query(fc_al, k=k_glob)
        if k_glob == 1:
            nn8 = nn8[:, None]
        bn_sm = bn_all[nn8].mean(1)
        bn_sm /= np.maximum(np.linalg.norm(bn_sm, axis=1, keepdims=True), 1e-20)
        sdist_cent = ((fc_al - bc_all[nn8[:, 0]]) * bn_sm).sum(1)
        ndot_sm = (fn_al * bn_sm).sum(1)
        axis_dot_all = np.zeros(n, dtype=np.float64)

        # Per-part clearance threshold
        clr = base.get('clearance')
        if clr and isinstance(clr, dict):
            g_out = float(clr.get('global_outside', 0.03))
            by_p = clr.get('by_part_outside') or {}
            part_thr_tbl = np.array([max(float(by_p.get(nm, g_out)) + 0.02, 0.03) for nm in bnames], dtype=np.float64)
            thr_all = part_thr_tbl[bp[idx_near]]
        else:
            thr_all = np.full(n, DEFAULT_THR, dtype=np.float64)

        # Stage 2: Per-limb local rigid refinement (aligns posed base limb onto clearly bare limb faces!)
        # This eliminates rigid-pose false positives (e.g. gnome arms posed differently from the rest base).
        bp_str = np.array([str(x) for x in lod.body_part], dtype=object)
        bname_to_id = {nm: i for i, nm in enumerate(bnames)}
        for part_nm in LIMB_PARTS:
            pid = bname_to_id.get(part_nm)
            if pid is None:
                continue
            b_sel = np.flatnonzero(bp == pid)
            if len(b_sel) < 8:
                continue
            m_part = np.flatnonzero(bp_str == part_nm)
            if len(m_part) < 10:
                continue
            # Use clearly-bare faces on this limb (raw RGB == base & not prior-forced) to pose the base limb
            m_bare = m_part[
                (raw_rgb_role[m_part] == 'base') &
                (raw_rgb_w[m_part] >= 0.45) &
                ~np.isin(lod.source[m_part], ['prior'])
            ]
            if len(m_bare) < 10:
                continue
            # For leg_stretch, avoid letting a wide foot/ankle pull the shin if lower half is clean
            bc_p = bc_all[b_sel].copy()
            bn_p = bn_all[b_sel].copy()
            pts_m = fc_al[m_bare]
            # Iterative Kabsch moving BASE limb triangles onto generated bare limb faces
            R_acc = np.eye(3)
            t_acc = np.zeros(3)
            for _ in range(5):
                tree_p = cKDTree(bc_p)
                d_nn, nn = tree_p.query(pts_m, k=1)
                # Trim outliers (top 20% farthest points — e.g. overhanging shorts hem faces!)
                cut = max(float(np.percentile(d_nn, 80)), 0.04)
                ok = d_nn <= min(cut, 0.22)
                if ok.sum() < 10:
                    break
                R_step, t_step = _kabsch_rigid(bc_p[nn[ok]], pts_m[ok], max_rot_deg=18.0, max_trans=0.18)
                bc_p = bc_p @ R_step.T + t_step
                bn_p = bn_p @ R_step.T
                bn_p /= np.maximum(np.linalg.norm(bn_p, axis=1, keepdims=True), 1e-20)
                R_acc = R_step @ R_acc
                t_acc = t_acc @ R_step.T + t_step
            # Recompute signed distance, smooth k=8 normal, and limb principal axis alignment
            tree_p = cKDTree(bc_p)
            sc, bn_loc, _ = _signed_dist_to_tris(fc_al[m_part], bc_p, bn_p, tree_p)
            loc_sds = [sc]
            for k in range(3):
                sk, _, _ = _signed_dist_to_tris(vb_al[lod.f[m_part, k]], bc_p, bn_p, tree_p)
                loc_sds.append(sk)
            sdist_max[m_part] = np.maximum.reduce(loc_sds)
            ndot_all[m_part] = (fn_al[m_part] * bn_loc).sum(1)
            k_loc = min(8, len(bc_p))
            _, nnk = tree_p.query(fc_al[m_part], k=k_loc)
            if k_loc == 1:
                nnk = nnk[:, None]
            bn_loc_sm = bn_p[nnk].mean(1)
            bn_loc_sm /= np.maximum(np.linalg.norm(bn_loc_sm, axis=1, keepdims=True), 1e-20)
            sdist_cent[m_part] = ((fc_al[m_part] - bc_p[nnk[:, 0]]) * bn_loc_sm).sum(1)
            ndot_sm[m_part] = (fn_al[m_part] * bn_loc_sm).sum(1)
            if len(bc_p) >= 6:
                pts_c = bc_p - bc_p.mean(0)
                _, _, vt = np.linalg.svd(pts_c, full_matrices=False)
                ax = vt[0] / max(float(np.linalg.norm(vt[0])), 1e-12)
                axis_dot_all[m_part] = np.abs(fn_al[m_part] @ ax)

        d_base = np.clip(sdist_max, -0.5, 0.5).astype(np.float32)
        d_base_centroid = np.clip(sdist_cent, -0.5, 0.5).astype(np.float32)
        d_base_thr = thr_all.astype(np.float32)
        d_base_excess = (d_base - d_base_thr).astype(np.float32)
        base_ndot = np.clip(ndot_all, -1.0, 1.0).astype(np.float32)
        base_ndot_smooth = np.clip(ndot_sm, -1.0, 1.0).astype(np.float32)
        limb_axis_dot = np.clip(axis_dot_all, 0.0, 1.0).astype(np.float32)
        base_aligned = True

    # Back-ray shell thickness: check every face (fast with AABB cull: ~0.04s for 4k faces)
    back_hit_face = np.full(n, -1, dtype=np.int64)
    back_hit_dist = np.ones(n, dtype=np.float32)
    back_ray_garment = np.zeros(n, dtype=bool)
    back_ray_role = np.array(['none'] * n, dtype=object)
    if compute_back_rays and n > 0:
        # Compute on all base faces (for inside-surface detection) and all boundary faces
        target_ids = np.arange(n, dtype=np.int64)
        back_hit_face, back_hit_dist = _back_ray_hits(lod.v, lod.f, lod.centroid, lod.normal, lod.h, target_ids)
        has = back_hit_face >= 0
        if has.any():
            hf = back_hit_face[has]
            # Outer wall is garment if EITHER its current label OR its raw texture RGB is garment!
            h_lab = cur_lab[hf]
            h_rgb = raw_rgb_role[hf]
            is_g = (h_lab != 'base') | ((h_rgb != 'base') & (h_rgb != 'none') & (raw_rgb_w[hf] >= 0.45))
            back_ray_garment[has] = is_g
            chosen = np.where(h_lab != 'base', h_lab, h_rgb)
            back_ray_role[has] = np.where(is_g, chosen, 'none')

    return {
        'base_aligned': base_aligned,
        'raw_rgb': raw_rgb,
        'raw_rgb_role': raw_rgb_role,
        'raw_rgb_weight': raw_rgb_w,
        'd_base': d_base,
        'd_base_centroid': d_base_centroid,
        'd_base_thr': d_base_thr,
        'd_base_excess': d_base_excess,
        'base_ndot': base_ndot,
        'base_ndot_smooth': base_ndot_smooth,
        'limb_axis_dot': limb_axis_dot,
        'back_hit_face': back_hit_face,
        'back_hit_dist': back_hit_dist,
        'back_ray_garment': back_ray_garment,
        'back_ray_role': back_ray_role,
    }


def is_skirt_over_left_foot(fi: int, geo: dict) -> bool:
    """True when a face assigned to `foot.l` sits cleanly outside the left foot's per-race
    clearance envelope (a floor-length skirt hem / inner skirt wall draping over the foot)
    rather than on the foot or shoe surface itself."""
    if not geo.get('base_aligned'):
        return False
    d_ex = float(geo['d_base_excess'][fi])
    if d_ex > 0.005:
        return True
    if bool(geo['back_ray_garment'][fi]) and float(geo['base_ndot'][fi]) < 0.35 and d_ex > -0.025:
        return True
    return False


def skirt_cavity_mask(lod: C.Lod, geo: dict) -> np.ndarray:
    """Boolean mask (N,) of lower-body faces lying inside a covered under-skirt / inner-skirt /
    covered-crotch cavity (backed by an outer garment shell facing inward/oblique, or facing
    strongly downward beneath an overhanging skirt). Foot faces require standing outside the
    foot clearance envelope or being backed by an overhanging skirt rather than a shoe sole."""
    n = lod.n
    if n == 0 or not geo.get('base_aligned'):
        return np.zeros(n, dtype=bool)
    bp = np.array([str(x) for x in lod.body_part], dtype=object)
    in_part = np.isin(bp, list(SKIRT_CAVITY_PARTS))
    y = lod.centroid[:, 1]
    y_lo = float(lod.v[:, 1].min())
    y_hi = float(lod.v[:, 1].max())
    h_norm = (y - y_lo) / max(y_hi - y_lo, 1e-6)
    in_height = (h_norm >= 0.03) & (h_norm <= 0.58)
    back_g = np.asarray(geo['back_ray_garment'], dtype=bool)
    ndot = np.asarray(geo['base_ndot'], dtype=np.float32)
    d_ex = np.asarray(geo['d_base_excess'], dtype=np.float32)
    ny = lod.normal[:, 1]
    is_cavity = (back_g & (ndot < 0.30)) | ((ny < -0.50) & (back_g | (d_ex > 0.005)))
    is_foot = (bp == 'foot.l') | (bp == 'foot.r')
    foot_ok = (~is_foot) | (d_ex > 0.005) | (back_g & (ndot < 0.35) & (d_ex > -0.025))
    return in_part & in_height & is_cavity & foot_ok


def _signed_adj(lod: C.Lod):
    adj = [[] for _ in range(lod.n)]
    for (a, b), s, ln in zip(lod.P, lod.S, lod.L):
        ai, bi, sf, lf = int(a), int(b), float(s), float(ln)
        adj[ai].append((bi, sf, lf))
        adj[bi].append((ai, sf, lf))
    return adj


def propose_fixes(lod: C.Lod, lab: np.ndarray, geo: dict, *, module: str,
                  active_roles: set[str] | None = None,
                  locked: set[int] | None = None,
                  enable_release_prior: bool = True,
                  enable_veto_offbody: bool = True,
                  enable_inside_flood: bool = True) -> dict:
    """Run deterministic high-precision geometric + raw-RGB pre-pass rules on `lab`.
    Returns `{'edits': {fi: role}, 'by_rule': {rule: [fi, ...]}, 'labels': new_lab}`."""
    locked = locked or set()
    allowed_roles = set(lod.roles)
    if active_roles:
        allowed_garment = (set(active_roles) & allowed_roles) - {'base'}
    else:
        allowed_garment = allowed_roles - {'base'}

    out = lab.copy()
    adj = _signed_adj(lod)
    bp = np.array([str(x) for x in lod.body_part], dtype=object)
    src = np.array([str(x) for x in lod.source], dtype=object)
    rgb_r = geo['raw_rgb_role']
    rgb_w = geo['raw_rgb_weight']
    d_ex = geo['d_base_excess']
    ndot = geo['base_ndot']
    back_g = geo['back_ray_garment']
    back_r = geo['back_ray_role']

    # Never paint anchors as garment (except floor-length skirt hems hanging over `foot.l` on outfits);
    # on right_gauntlet_boot never paint left side or torso.
    def garment_forbidden(fi: int) -> bool:
        p = bp[fi]
        if p in ANCHOR_PARTS:
            if p == 'foot.l' and module == 'outfit' and is_skirt_over_left_foot(fi, geo):
                return False
            return True
        if module == 'right_gauntlet_boot':
            if p.endswith('.l') or p in ('head.x', 'neck.x', 'spine_01.x', 'root.x'):
                return True
        return False

    by_rule: dict[str, list[int]] = {'release_prior_rgb': [], 'veto_offbody_skin': [], 'inside_surface_flood': []}

    # --- Rule 1: release_prior_rgb ----------------------------------------------------------------
    # Faces forced to `base` by `prior` (e.g. shorts in leg_stretch, tall gauntlet cuffs in arm_stretch.r,
    # tall standing collars in head.x, and floor-length skirt hems/undersides draping over `foot.l`)
    # whose raw texture RGB clearly classifies as an active garment role and connect to existing garment.
    if enable_release_prior:
        cand = np.zeros(lod.n, dtype=bool)
        foot_skirt_cand = np.zeros(lod.n, dtype=bool)
        foot_rim_cand = np.zeros(lod.n, dtype=bool)
        head_collar_cand = np.zeros(lod.n, dtype=bool)
        ny_arr = lod.normal[:, 1]
        for i in range(lod.n):
            if i in locked or out[i] != 'base':
                continue
            if src[i] == 'prior' and rgb_r[i] in allowed_garment and rgb_w[i] >= 0.45:
                if not garment_forbidden(i):
                    cand[i] = True
                elif bp[i] == 'foot.l' and module == 'outfit':
                    if float(ny_arr[i]) < -0.35 and float(ndot[i]) < 0.55 and float(d_ex[i]) > -0.065:
                        # Downward-facing skirt-hem underside lip over left foot (never flush bare foot top)
                        foot_rim_cand[i] = True
                    elif rgb_w[i] >= 0.50 and float(d_ex[i]) > -0.015 and float(ndot[i]) < 0.70:
                        # Smoothly connected draping skirt hem near foot clearance edge (never flush bare foot skin)
                        foot_skirt_cand[i] = True
                elif bp[i] == 'head.x' and rgb_w[i] >= 0.65:
                    # Tall standing collar rising beside jaw/chin with unmistakably strong garment RGB
                    head_collar_cand[i] = True
        if cand.any() or foot_skirt_cand.any() or foot_rim_cand.any() or head_collar_cand.any():
            q = deque()
            in_q = set()
            for i in np.flatnonzero(cand):
                if any(out[nb] != 'base' for nb, _, _ in adj[i]):
                    q.append(int(i))
                    in_q.add(int(i))
            for i in np.flatnonzero(foot_skirt_cand):
                if any(out[nb] != 'base' and s > -28.0 for nb, s, _ in adj[i]):
                    q.append(int(i))
                    in_q.add(int(i))
            for i in np.flatnonzero(foot_rim_cand):
                if any(out[nb] != 'base' and s > -115.0 for nb, s, _ in adj[i]):
                    q.append(int(i))
                    in_q.add(int(i))
            for i in np.flatnonzero(head_collar_cand):
                if any(out[nb] != 'base' and s > -40.0 for nb, s, _ in adj[i]):
                    q.append(int(i))
                    in_q.add(int(i))
            while q:
                u = q.popleft()
                if out[u] != 'base':
                    continue
                out[u] = str(rgb_r[u])
                by_rule['release_prior_rgb'].append(u)
                for nb, s, _ in adj[u]:
                    if nb not in in_q and out[nb] == 'base':
                        if (
                            cand[nb]
                            or (foot_skirt_cand[nb] and s > -28.0)
                            or (foot_rim_cand[nb] and s > -115.0)
                            or (head_collar_cand[nb] and s > -40.0)
                        ):
                            q.append(nb)
                            in_q.add(nb)

    # --- Rule 2: veto_offbody_skin ----------------------------------------------------------------
    # Faces made garment ONLY by `off_body` or `riser` whose raw texture RGB clearly reads bare skin (`base`),
    # sit flush with the posed base limb (`d_base_excess <= 0.01`, `base_ndot >= 0.45`), and touch bare skin.
    if enable_veto_offbody and geo['base_aligned']:
        cand_v = []
        for i in range(lod.n):
            if i in locked or out[i] == 'base':
                continue
            if src[i] not in ('off_body', 'riser'):
                continue
            if rgb_r[i] != 'base' or rgb_w[i] < 0.55:
                continue
            # Must sit flush on the locally-posed base body AND face outward like skin (not an underside/riser!)
            if d_ex[i] > 0.005 or ndot[i] < 0.45:
                continue
            if back_g[i]:
                continue
            cand_v.append(i)
        # Iteratively peel only faces touching existing bare skin so we never punch holes inside a garment
        cand_set = set(cand_v)
        changed = True
        while changed and cand_set:
            changed = False
            for i in list(cand_set):
                nb_base = sum(1 for nb, s, _ in adj[i] if out[nb] == 'base' and s > -25.0)
                if nb_base >= 1:
                    out[i] = 'base'
                    by_rule['veto_offbody_skin'].append(i)
                    cand_set.remove(i)
                    changed = True

    # --- Rule 3: inside_surface_flood -------------------------------------------------------------
    # Unseen underside hem lips & inner walls facing limbs (invisible from horizontal concept cameras ->
    # Tripo bakes red). Flood from outer garment across non-concave edges (> -22 deg), STOPPING at the
    # sharp concave crease where the bare limb enters!
    if enable_inside_flood and geo['base_aligned']:
        # Compute dominant (major) garment role per body-part region for safe fallback colouring
        g_counts = Counter(str(out[i]) for i in range(lod.n) if out[i] != 'base' and out[i] in allowed_garment)
        major_role = g_counts.most_common(1)[0][0] if g_counts else 'primary'

        # Candidate inside/overhang face:
        #   - currently `base`, unlocked, not on forbidden anchor
        #   - geometrically CANNOT be bare limb skin:
        #       (a) backed by opposite-facing outer garment wall within shell thickness (`back_ray_garment`)
        #           AND NOT facing cleanly outward on the posed base (`ndot < 0.35` OR `d_ex > 0.0`), OR
        #       (b) facing strongly downward/inward (`ndot < 0.15`) AND clearly outside posed base (`d_ex > 0.0`)
        #           or `src == 'prior'`
        inside_cand = np.zeros(lod.n, dtype=bool)
        for i in range(lod.n):
            if i in locked or out[i] != 'base' or garment_forbidden(i):
                continue
            is_backed_inner = bool(back_g[i]) and (ndot[i] < 0.35 or d_ex[i] > 0.005)
            is_overhang_rim = (ndot[i] < 0.15) and (d_ex[i] > 0.005 or (src[i] == 'prior' and d_ex[i] > -0.015))
            if is_backed_inner or is_overhang_rim:
                inside_cand[i] = True

        if inside_cand.any():
            # Flood from existing garment across NON-CONCAVE edges (s > -22 deg) into connected `inside_cand`
            # Require the flooded component not to be huge (> 12% of mesh) and not to spill onto bare outward skin
            visited = set()
            q = deque()
            seed_role: dict[int, str] = {}
            for i in np.flatnonzero(inside_cand):
                # Prefer outer garment neighbour across a convex/flat edge (> -22 deg)
                g_nbs = [(out[nb], ln) for nb, s, ln in adj[i] if out[nb] != 'base' and s > -22.0]
                if g_nbs:
                    q.append(int(i))
                    visited.add(int(i))
                    # Vote by shared edge length; avoid spreading rare accents (tertiary/accent) onto broad inner walls
                    w_by_r = Counter()
                    for r_nb, ln in g_nbs:
                        w_by_r[str(r_nb)] += ln
                    best_r = w_by_r.most_common(1)[0][0]
                    if best_r in ('tertiary', 'accent') and major_role in allowed_garment:
                        best_r = major_role
                    seed_role[int(i)] = best_r

            flooded: list[tuple[int, str]] = []
            while q:
                u = q.popleft()
                # If raw_rgb_role is clearly garment, prefer raw_rgb_role; else if back_ray hits non-accent garment, use it; else seed/major
                if rgb_r[u] in allowed_garment and rgb_w[u] >= 0.45:
                    role_u = str(rgb_r[u])
                elif back_g[u] and back_r[u] in allowed_garment and back_r[u] not in ('tertiary', 'accent'):
                    role_u = str(back_r[u])
                else:
                    role_u = seed_role.get(u, major_role)
                flooded.append((u, role_u))
                for nb, s, _ in adj[u]:
                    if inside_cand[nb] and nb not in visited and s > -22.0:
                        visited.add(nb)
                        seed_role[nb] = role_u
                        q.append(nb)

            if len(flooded) <= max(300, int(0.12 * lod.n)):
                for u, r_u in flooded:
                    if out[u] == 'base':
                        out[u] = r_u
                        by_rule['inside_surface_flood'].append(u)

    edits = {i: str(out[i]) for i in range(lod.n) if i not in locked and str(out[i]) != str(lab[i])}
    return {'edits': edits, 'by_rule': by_rule, 'labels': out}


def base_component_sizes(lod: C.Lod, lab: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every face `i`: `(comp_id[i], comp_size[i])` of its connected component among `lab == 'base'`
    (`-1` and `0` for garment faces)."""
    n = lod.n
    comp_id = np.full(n, -1, dtype=np.int64)
    comp_size = np.zeros(n, dtype=np.int64)
    cid = 0
    for i in range(n):
        if lab[i] != 'base' or comp_id[i] >= 0:
            continue
        q = deque([i])
        comp_id[i] = cid
        comp = []
        while q:
            u = q.popleft()
            comp.append(u)
            for nb, _ in lod.nb[u]:
                if lab[nb] == 'base' and comp_id[nb] < 0:
                    comp_id[nb] = cid
                    q.append(nb)
        sz = len(comp)
        for u in comp:
            comp_size[u] = sz
        cid += 1
    return comp_id, comp_size


def find_seam_rim_patches(lod: C.Lod, lab: np.ndarray, geo: dict, *, module: str,
                          locked: set[int] | None = None, crease_deg: float = 18.0,
                          off_mm: float = 0.015) -> list[dict]:
    """Detect `base` face clusters sitting on the armor/garment side of the armor-meets-skin seam:
    perpendicular to the smooth posed base normal (`ndot_smooth <= 0.57`, i.e. angle >= 55 deg),
    or pointing along a limb cylinder axis (`limb_axis_dot >= 0.65`), or standing off the posed
    base by centroid (`d_base_centroid >= off_mm` and not flush-parallel), or backed by an outer
    garment shell; reachable from garment across non-concave edges and walled off from flush
    bare skin by >= 50% concave border.

    Returns structured component dicts with `faces`, `face_roles`, `major_role`, `body_part`,
    `angle_deg`, `d_centroid_mm`, and `axis_dot`."""
    locked = locked or set()
    adj = _signed_adj(lod)
    bp = np.array([str(x) for x in lod.body_part], dtype=object)
    d_cent = geo.get('d_base_centroid')
    if d_cent is None:
        d_cent = geo['d_base']
    ndot_sm = geo.get('base_ndot_smooth')
    if ndot_sm is None:
        ndot_sm = geo['base_ndot']
    ax_dot = geo.get('limb_axis_dot')
    if ax_dot is None:
        ax_dot = np.zeros(lod.n, dtype=np.float32)
    back_g = geo['back_ray_garment']
    rgb_r = geo['raw_rgb_role']
    rgb_w = geo['raw_rgb_weight']
    allowed_g = set(lod.roles) - {'base'}

    cand = np.zeros(lod.n, dtype=bool)
    for i in range(lod.n):
        if i in locked or lab[i] != 'base':
            continue
        p = bp[i]
        if p in ANCHOR_PARTS or p == 'foot.r':
            continue
        if module == 'right_gauntlet_boot' and (p.endswith('.l') or p in ('neck.x', 'spine_01.x', 'root.x')):
            continue
        is_perp = (ndot_sm[i] <= 0.57 and d_cent[i] >= -0.005)
        is_off = (d_cent[i] >= off_mm and ndot_sm[i] <= 0.78)
        is_ax = (p in LIMB_PARTS and ax_dot[i] >= 0.65 and ndot_sm[i] <= 0.65)
        if is_perp or is_off or is_ax or bool(back_g[i]):
            cand[i] = True
    if not cand.any():
        return []

    q = deque()
    vis: dict[int, str] = {}
    for i in np.flatnonzero(cand):
        g_nbs = [(str(lab[nb]), ln) for nb, s, ln in adj[i] if lab[nb] != 'base' and s > -crease_deg]
        if g_nbs:
            w = Counter()
            for r, ln in g_nbs:
                w[r] += ln
            vis[int(i)] = w.most_common(1)[0][0]
            q.append(int(i))
    while q:
        u = q.popleft()
        ru = vis[u]
        for nb, s, _ in adj[u]:
            if cand[nb] and nb not in vis and s > -crease_deg:
                vis[nb] = ru
                q.append(nb)

    fset = set(vis)
    seen = set()
    patches: list[dict] = []
    for s0 in sorted(fset):
        if s0 in seen:
            continue
        q2 = deque([s0])
        seen.add(s0)
        comp = []
        while q2:
            u = q2.popleft()
            comp.append(u)
            for nb, _, _ in adj[u]:
                if nb in fset and nb not in seen:
                    seen.add(nb)
                    q2.append(nb)
        if len(comp) > 120:
            continue
        c_set = set(comp)
        b_conc = b_tot = 0.0
        for x in comp:
            for nb, s, ln in adj[x]:
                if lab[nb] == 'base' and nb not in c_set:
                    b_tot += ln
                    if s <= -crease_deg:
                        b_conc += ln
        mean_nd = float(np.mean(ndot_sm[comp]))
        mean_dc = float(np.mean(d_cent[comp]))
        if (b_tot == 0.0 or (b_conc / b_tot) >= 0.50) and (mean_nd <= 0.65 or mean_dc >= 0.012):
            froles: dict[int, str] = {}
            for x in comp:
                if rgb_r[x] in allowed_g and rgb_w[x] >= 0.45:
                    froles[x] = str(rgb_r[x])
                else:
                    froles[x] = vis[x]
            ang_med = float(np.degrees(np.arccos(np.clip(np.median(ndot_sm[comp]), -1.0, 1.0))))
            dc_med = float(np.median(d_cent[comp])) * 1000.0
            ax_med = float(np.median(ax_dot[comp]))
            patches.append({
                'faces': sorted(comp),
                'face_roles': froles,
                'major_role': Counter(froles.values()).most_common(1)[0][0],
                'body_part': Counter(bp[i] for i in comp).most_common(1)[0][0],
                'angle_deg': round(ang_med, 1),
                'd_centroid_mm': round(dc_med, 1),
                'axis_dot': round(ax_med, 2),
            })
    patches.sort(key=lambda p: (-len(p['faces']), -p['angle_deg']))
    return patches


def detect_seam_rims(lod: C.Lod, lab: np.ndarray, geo: dict, *, module: str,
                     locked: set[int] | None = None, crease_deg: float = 18.0,
                     off_mm: float = 0.015) -> dict[int, str]:
    """Convenience flat `{face_id: role}` map wrapper around `find_seam_rim_patches`."""
    out: dict[int, str] = {}
    for pt in find_seam_rim_patches(lod, lab, geo, module=module, locked=locked,
                                    crease_deg=crease_deg, off_mm=off_mm):
        out.update(pt['face_roles'])
    return out


def find_enclosed_red_islands(lod: C.Lod, lab: np.ndarray, geo: dict, *, module: str,
                              max_faces: int = 20, max_area_frac: float = 0.012,
                              locked: set[int] | None = None,
                              probs: np.ndarray | None = None,
                              roles_vocab: list[str] | None = None,
                              open_sandals: bool = False) -> list[dict]:
    """Find isolated `base` islands completely enclosed by garment (excluding head/hand.l/foot.l anchors
    and `foot.r` on open sandals). For each island face, picks the best garment role from:
    raw texture RGB (if garment) -> GNN garment argmax (if provided) -> edge-length weighted garment neighbours."""
    locked = locked or set()
    allowed_g = set(lod.roles) - {'base'}
    bp = np.array([str(x) for x in lod.body_part], dtype=object)
    rgb_r = geo['raw_rgb_role']
    rgb_w = geo['raw_rgb_weight']
    tot_area = float(lod.area.sum()) or 1.0
    comp_id, comp_size = base_component_sizes(lod, lab)

    by_cid: dict[int, list[int]] = {}
    for i in range(lod.n):
        cid = int(comp_id[i])
        if cid >= 0 and comp_size[i] <= max_faces:
            by_cid.setdefault(cid, []).append(i)

    islands = []
    for cid, comp in sorted(by_cid.items(), key=lambda kv: -len(kv[1])):
        comp = [i for i in comp if i not in locked]
        if not comp:
            continue
        if float(lod.area[comp].sum()) / tot_area > max_area_frac:
            continue
        parts = {bp[i] for i in comp}
        if parts & (ANCHOR_PARTS - {'foot.l'}):
            continue
        if 'foot.l' in parts:
            if module != 'outfit' or not all(is_skirt_over_left_foot(i, geo) for i in comp if bp[i] == 'foot.l'):
                continue
        if open_sandals and 'foot.r' in parts:
            continue
        if module == 'right_gauntlet_boot' and any(p.endswith('.l') or p in ('neck.x', 'spine_01.x', 'root.x') for p in parts):
            continue
        # Must be completely surrounded by garment; weight garment neighbour votes by edge length
        # AND surface smoothness (smooth/convex edges weight 1.0, sharp concave grooves weight 0.15)
        adj = _signed_adj(lod)
        g_votes = Counter()
        for x in comp:
            for nb, s, ln in adj[x]:
                if lab[nb] != 'base' and str(lab[nb]) in allowed_g:
                    sw = 1.0 if s > -20.0 else 0.15
                    g_votes[str(lab[nb])] += float(ln) * sw
        if not g_votes:
            continue
        maj_nb = g_votes.most_common(1)[0][0]
        # Iterative smooth flood from garment border inward across the island so interior faces
        # inherit the smooth band colour rather than a single global majority
        face_roles: dict[int, str] = {}
        for x in comp:
            if rgb_r[x] in allowed_g and rgb_w[x] >= 0.45:
                face_roles[x] = str(rgb_r[x])
        for _ in range(max_faces):
            rem = [x for x in comp if x not in face_roles]
            if not rem:
                break
            progressed = False
            for x in rem:
                loc_v = Counter()
                for nb, s, ln in adj[x]:
                    rn = face_roles.get(nb) if nb in face_roles else (str(lab[nb]) if lab[nb] != 'base' else None)
                    if rn and rn in allowed_g:
                        sw = 1.0 if s > -20.0 else 0.15
                        loc_v[rn] += float(ln) * sw
                if loc_v:
                    face_roles[x] = loc_v.most_common(1)[0][0]
                    progressed = True
            if not progressed:
                for x in rem:
                    face_roles[x] = maj_nb
                break
        islands.append({
            'faces': sorted(comp),
            'face_roles': face_roles,
            'major_role': Counter(face_roles.values()).most_common(1)[0][0],
            'body_part': Counter(bp[i] for i in comp).most_common(1)[0][0],
        })
    return islands

