"""Deterministic + Visual-Proposal cloth edge cleanup for 3D character LODs (user request 2026-12-16).

Addresses two recurring low-poly border artifacts discovered on hand-painted 0.2C / 0.4C meshes:
  1. Raised-section side walls: a bevel/riser strip on a raised strap, panel, collar or cuff meets
     the lower background across a sharp CONCAVE VALLEY (`<= -35 deg`) while meeting the raised
     section smoothly or across a CONVEX RIDGE. Grouping smooth bevel components (1..8 faces)
     climbs the entire raised side wall (single triangles AND multi-triangle quad bevels) onto
     the raised section's colour without ever pulling flat background faces down.
  2. Thin wrong-color slivers & jagged smooth teeth: high-aspect sliver triangles (`aspect >= 5.5`)
     or smooth single-triangle notches bounded on >= 2 edges and >= 62-65% of their perimeter by
     a single other cloth role (`primary <-> secondary`).

Guarded by structural region size (`>= 12` faces) so high-frequency bumpy textures like chain-mail
rings are never corrupted (benchmarked at 0.23% touch rate across 13 Completed outfits & armours).

Also generates softer borderline `EDGE` candidate patches (`propose_border_edge_patches`) for
Stage 2 visual verification against the High-Poly Texture by Gemini 4 Neon Medium.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from pathlib import Path

import numpy as np

ROLES = ['base', 'primary', 'secondary', 'tertiary', 'accent']


def build_mesh_graph(v: np.ndarray, f: np.ndarray):
    """Build welded manifold face adjacency with signed dihedral angles and triangle aspect ratios.

    Returns `(adj, area, aspect, h)` where `adj[fi]` is a list of `(nb_fi, edge_len, signed_deg)`:
      * `signed_deg > 0`: convex ridge
      * `signed_deg < 0`: concave valley
    """
    v = np.asarray(v, dtype=np.float64)
    f = np.asarray(f, dtype=np.int64)
    n = len(f)
    h = max(float(np.ptp(v, axis=0).max()), 1e-6) if len(v) else 1.0

    p0, p1, p2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cr = np.cross(p1 - p0, p2 - p0)
    nl = np.linalg.norm(cr, axis=1)
    area = 0.5 * nl
    nrm = cr / np.maximum(nl[:, None], 1e-20)
    cent = (p0 + p1 + p2) / 3.0

    e0 = np.linalg.norm(p1 - p0, axis=1)
    e1 = np.linalg.norm(p2 - p1, axis=1)
    e2 = np.linalg.norm(p0 - p2, axis=1)
    emax = np.maximum(np.maximum(e0, e1), e2)
    alt = 2.0 * area / np.maximum(emax, 1e-12)
    aspect = emax / np.maximum(alt, 1e-12)

    _, inv = np.unique(np.round(v / (h * 1e-5)).astype(np.int64), axis=0, return_inverse=True)
    fw = inv[f]
    rep = np.zeros((int(inv.max()) + 1, 3), dtype=np.float64)
    rep[inv] = v

    ef: dict[tuple[int, int], list[int]] = defaultdict(list)
    for fi, (a, b, c) in enumerate(fw):
        ia, ib, ic = int(a), int(b), int(c)
        for u, w in ((ia, ib), (ib, ic), (ic, ia)):
            if u != w:
                ef[(u, w) if u < w else (w, u)].append(fi)

    adj: list[list[tuple[int, float, float]]] = [[] for _ in range(n)]
    for (u, w), flist in ef.items():
        if len(flist) == 2:
            a, b = flist
            el = float(np.linalg.norm(rep[u] - rep[w]))
            ang = float(np.degrees(np.arccos(np.clip(float(np.dot(nrm[a], nrm[b])), -1.0, 1.0))))
            # dot(cent[b] - cent[a], nrm[a]) > 0 => concave valley (-ang); < 0 => convex ridge (+ang)
            sgn_a = -ang if float(np.dot(cent[b] - cent[a], nrm[a])) > 0.0 else ang
            sgn_b = -ang if float(np.dot(cent[a] - cent[b], nrm[b])) > 0.0 else ang
            adj[a].append((b, el, sgn_a))
            adj[b].append((a, el, sgn_b))

    return adj, area, aspect, h, cent


def _role_region_sizes(lab: list[str], adj) -> list[int]:
    n = len(lab)
    comp_sz = [0] * n
    vis = [False] * n
    for i in range(n):
        if vis[i]:
            continue
        r = lab[i]
        q = deque([i])
        vis[i] = True
        comp = []
        while q:
            u = q.popleft()
            comp.append(u)
            for nb, _, _ in adj[u]:
                if not vis[nb] and lab[nb] == r:
                    vis[nb] = True
                    q.append(nb)
        sz = len(comp)
        for u in comp:
            comp_sz[u] = sz
    return comp_sz


def clean_cloth_edges(labels: list[str], adj, area: np.ndarray, aspect: np.ndarray, h: float, *,
                      frozen: set[int] | None = None,
                      valley_deg: float = 35.0,
                      smooth_deg: float = 24.0,
                      max_comp_faces: int = 8,
                      min_target_region: int = 12,
                      rounds: int = 4,
                      cloth_roles: tuple[str, ...] = ('primary', 'secondary')) -> tuple[list[str], dict[int, str]]:
    """Deterministic slam-dunk cleanup of raised-section side walls, thin slivers, and smooth teeth.

    Returns `(new_labels, reasons)` where `reasons` maps changed face index -> rule name.
    """
    frozen = frozen or set()
    lab = list(labels)
    reasons: dict[int, str] = {}
    tot_a = float(area.sum()) or 1.0
    max_comp_a = tot_a * 0.010

    for _ in range(rounds):
        changed_any = False
        reg_sz = _role_region_sizes(lab, adj)

        # Pass A: Component-level raised-section side-wall climb
        vis = [False] * len(lab)
        comp_updates: dict[int, tuple[str, str]] = {}
        for s0 in range(len(lab)):
            if vis[s0] or lab[s0] not in cloth_roles:
                continue
            fr = lab[s0]
            q = deque([s0])
            vis[s0] = True
            comp = []
            while q:
                u = q.popleft()
                comp.append(u)
                for nb, _, s in adj[u]:
                    if not vis[nb] and lab[nb] == fr and abs(s) <= smooth_deg:
                        vis[nb] = True
                        q.append(nb)
            if len(comp) > max_comp_faces or float(area[comp].sum()) > max_comp_a:
                continue
            if any(u in frozen for u in comp):
                continue
            cset = set(comp)
            fr_tot = fr_val = fr_s_sum = 0.0
            to_by_role = defaultdict(lambda: [0.0, 0.0, 0.0, 0])  # [tot_len, nv_len, s*len, max_reg_sz]
            for u in comp:
                for nb, el, s in adj[u]:
                    if nb in cset:
                        continue
                    rnb = lab[nb]
                    if rnb == fr:
                        fr_tot += el
                        fr_s_sum += s * el
                        if s <= -valley_deg:
                            fr_val += el
                    elif rnb in cloth_roles:
                        rec = to_by_role[rnb]
                        rec[0] += el
                        if s >= -24.0:
                            rec[1] += el
                        rec[2] += s * el
                        rec[3] = max(rec[3], reg_sz[nb])
            if not to_by_role:
                continue
            best_to, (to_tot, to_nv, to_s_sum, to_rsz) = max(to_by_role.items(), key=lambda kv: kv[1][0])
            if to_rsz < min_target_region:
                continue
            b_tot = fr_tot + to_tot + 1e-12
            mean_s_to = to_s_sum / max(to_tot, 1e-12)
            mean_s_fr = fr_s_sum / max(fr_tot, 1e-12) if fr_tot > 0 else -90.0

            if (
                fr_tot > 0
                and (fr_val / fr_tot) >= 0.85
                and (to_nv / max(to_tot, 1e-12)) >= 0.50
                and (mean_s_to - mean_s_fr) >= 28.0
                and (to_tot / b_tot) >= 0.32
            ):
                for u in comp:
                    comp_updates[u] = (best_to, 'raised_wall')

        if comp_updates:
            for u, (to, why) in comp_updates.items():
                lab[u] = to
                if u not in reasons:
                    reasons[u] = why
            changed_any = True

        # Pass B: Slam-dunk thin wrong-color slivers & smooth jagged teeth
        tri_updates: dict[int, tuple[str, str]] = {}
        for fi in range(len(lab)):
            if fi in frozen:
                continue
            fr = lab[fi]
            if fr not in cloth_roles or area[fi] > tot_a * 0.004:
                continue
            nbs = adj[fi]
            if len(nbs) < 2:
                continue
            fr_e = [(j, el, s) for j, el, s in nbs if lab[j] == fr]
            to_by = defaultdict(list)
            for j, el, s in nbs:
                if lab[j] != fr and lab[j] in cloth_roles and reg_sz[j] >= min_target_region:
                    to_by[lab[j]].append((j, el, s))
            if not to_by:
                continue
            tot_len = sum(el for _, el, _ in nbs) + 1e-12
            to, to_e = max(to_by.items(), key=lambda kv: sum(el for _, el, _ in kv[1]))
            l_to = sum(el for _, el, _ in to_e) / tot_len
            n_fr, n_to = len(fr_e), len(to_e)

            if aspect[fi] >= 5.5 and n_to >= 2 and n_fr <= 1 and l_to >= 0.65:
                if any(s >= -24.0 for _, _, s in to_e) and not (
                    n_fr == 1 and abs(fr_e[0][2]) < 12.0 and all(s <= -25.0 for _, _, s in to_e)
                ):
                    tri_updates[fi] = (to, 'thin_sliver')
                    continue
            if n_to >= 2 and n_fr == 1 and l_to >= 0.62 and all(abs(s) <= 20.0 for _, _, s in to_e) and abs(fr_e[0][2]) <= 30.0:
                tri_updates[fi] = (to, 'smooth_tooth')
                continue

        if tri_updates:
            for u, (to, why) in tri_updates.items():
                lab[u] = to
                if u not in reasons:
                    reasons[u] = why
            changed_any = True

        # Pass C (2026-12-16): Extreme hairline slivers & fully-surrounded tiny garment specks across ALL garment roles.
        # Degenerate slivers (aspect >= 10) inside bevel creases have noisy/flipped normals, so rely on perimeter
        # domination (>= 70%, >= 2 edges) + tiny area (< 0.15% of mesh) + structural target region (>= 10 faces).
        all_garment = ('primary', 'secondary', 'tertiary', 'accent')
        reg_sz_c = _role_region_sizes(lab, adj)
        sliver_updates: dict[int, tuple[str, str]] = {}
        for fi in range(len(lab)):
            if fi in frozen:
                continue
            fr = lab[fi]
            if fr not in all_garment or area[fi] > tot_a * 0.0015:
                continue
            nbs = adj[fi]
            if len(nbs) < 2:
                continue
            n_fr = sum(1 for j, _, _ in nbs if lab[j] == fr)
            to_by = defaultdict(list)
            for j, el, s in nbs:
                if lab[j] != fr and lab[j] in all_garment and reg_sz_c[j] >= 10:
                    to_by[lab[j]].append((j, el, s))
            if not to_by:
                continue
            tot_len = sum(el for _, el, _ in nbs) + 1e-12
            to, to_e = max(to_by.items(), key=lambda kv: sum(el for _, el, _ in kv[1]))
            l_to = sum(el for _, el, _ in to_e) / tot_len
            n_to = len(to_e)
            if aspect[fi] >= 10.0 and n_to >= 2 and n_fr <= 1 and l_to >= 0.70:
                sliver_updates[fi] = (to, 'hairline_sliver')
            elif n_fr == 0 and n_to >= 3 and l_to >= 0.85 and area[fi] <= tot_a * 0.0010 and reg_sz_c[to_e[0][0]] >= 12:
                sliver_updates[fi] = (to, 'isolated_speck')

        if sliver_updates:
            for u, (to, why) in sliver_updates.items():
                lab[u] = to
                if u not in reasons:
                    reasons[u] = why
            changed_any = True

        if not changed_any:
            break
    return lab, reasons


def propose_border_edge_patches(v: np.ndarray, f: np.ndarray, labels: list[str], adj,
                                area: np.ndarray, aspect: np.ndarray, h: float, cent: np.ndarray,
                                npz_path: Path | None = None, *,
                                frozen: set[int] | None = None,
                                max_patches: int = 18,
                                cloth_roles: tuple[str, ...] = ('primary', 'secondary')) -> list[dict]:
    """Generate softer borderline cloth-edge candidate patches for Stage 2 visual verification:
      * softer raised-wall bevels (concave valley 18..35 deg or smooth to raised section)
      * moderate thin slivers (aspect 3.8..5.5, l_to >= 0.52)
      * jagged notches / coplanar flaps (`n_to >= 2, n_fr <= 1, l_to >= 0.48`)
      * strong texture-vote disagreement right on a cloth border (`v_to >= 0.45`)
    Returns patch dicts compatible with `yellow_review.py` (`kind='edge'`).
    """
    frozen = frozen or set()
    n = len(labels)
    tot_a = float(area.sum()) or 1.0
    reg_sz = _role_region_sizes(labels, adj)

    vs = None
    if npz_path is not None and Path(npz_path).is_file():
        try:
            with np.load(npz_path, allow_pickle=False) as z:
                if 'face_role_vote_share' in z.files:
                    raw = z['face_role_vote_share'].astype(np.float64)
                    if 'glb_face_order' in z.files and len(z['glb_face_order']) == n:
                        vs = raw[z['glb_face_order']]
                    elif len(raw) == n:
                        vs = raw
        except Exception:
            vs = None

    cands: dict[int, tuple[str, str, float]] = {}  # fi -> (to_role, why, score)
    for fi in range(n):
        if fi in frozen:
            continue
        fr = labels[fi]
        if fr not in cloth_roles or area[fi] > tot_a * 0.008:
            continue
        nbs = adj[fi]
        if len(nbs) < 2:
            continue
        fr_e = [(j, el, s) for j, el, s in nbs if labels[j] == fr]
        to_by = defaultdict(list)
        for j, el, s in nbs:
            if labels[j] != fr and labels[j] in cloth_roles and reg_sz[j] >= 10:
                to_by[labels[j]].append((j, el, s))
        if not to_by:
            continue
        tot_len = sum(el for _, el, _ in nbs) + 1e-12
        to, to_e = max(to_by.items(), key=lambda kv: sum(el for _, el, _ in kv[1]))
        l_to = sum(el for _, el, _ in to_e) / tot_len
        n_fr, n_to = len(fr_e), len(to_e)
        v_to = float(vs[fi, ROLES.index(to)]) if (vs is not None and vs.shape[1] > ROLES.index(to)) else 0.0

        min_s_fr = min((s for _, _, s in fr_e), default=-90.0)
        max_s_fr = max((s for _, _, s in fr_e), default=-90.0)
        mean_s_to = sum(s * el for _, el, s in to_e) / max(sum(el for _, el, _ in to_e), 1e-12)
        any_flat_to = any(abs(s) <= 25.0 for _, _, s in to_e)

        why = None
        score = 0.0
        # 1. Softer raised bevel: fr edge is concave valley <= -18 deg and to edge is smoother/convex
        if n_fr >= 1 and max_s_fr <= -18.0 and (mean_s_to - max_s_fr) >= 15.0 and l_to >= 0.35:
            why = 'soft_raised_wall'
            score = 2.0 + (-max_s_fr) / 45.0 + v_to
        # 2. Coplanar with `to`, sharply bent from `fr` (|s_fr| >= 35 deg, |s_to| <= 20 deg)
        elif n_fr >= 1 and all(abs(s) >= 35.0 for _, _, s in fr_e) and all(abs(s) <= 20.0 for _, _, s in to_e) and l_to >= 0.40:
            why = 'coplanar_flap'
            score = 1.9 + l_to + v_to
        # 3. Moderate thin sliver (aspect >= 3.8, surrounded on >= 2 edges by `to`)
        elif aspect[fi] >= 3.8 and n_to >= 2 and n_fr <= 1 and l_to >= 0.52 and any(s >= -28.0 for _, _, s in to_e):
            why = 'mod_sliver'
            score = 1.6 + min(aspect[fi], 15.0) / 10.0 + v_to
        # 4. Jagged notch (`n_to >= 2, n_fr <= 1, l_to >= 0.48`, smooth to `to`, with supporting vote or strong perimeter win)
        elif n_to >= 2 and n_fr <= 1 and l_to >= 0.48 and any_flat_to and (v_to >= 0.25 or l_to >= 0.58):
            why = 'jagged_notch'
            score = 1.4 + l_to + v_to
        # 5. Strong texture disagreement right on a cloth border (not crossing a sharp concave crease)
        elif v_to >= 0.50 and l_to >= 0.30 and any(s >= -22.0 for _, _, s in to_e):
            why = 'tex_border'
            score = 1.2 + v_to * 1.5
        if why:
            cands[fi] = (to, why, score)

    if not cands:
        return []

    # Group adjacent same-target candidate faces into compact patches (1..6 faces)
    seen: set[int] = set()
    patches: list[dict] = []
    for s0 in sorted(cands, key=lambda i: -cands[i][2]):
        if s0 in seen:
            continue
        target = cands[s0][0]
        q = deque([s0])
        seen.add(s0)
        comp = []
        while q and len(comp) < 6:
            u = q.popleft()
            comp.append(u)
            for nb, _, _ in adj[u]:
                if nb in cands and nb not in seen and cands[nb][0] == target and len(comp) + len(q) < 6:
                    seen.add(nb)
                    q.append(nb)
        whys = sorted(set(cands[x][1] for x in comp))
        best_sc = max(cands[x][2] for x in comp) + 0.15 * len(comp)
        patches.append({
            'kind': 'edge',
            'faces': sorted(comp),
            'to_role': target,
            'why': ','.join(whys),
            'center': cent[comp].mean(0),
            '_score': float(best_sc),
        })

    patches.sort(key=lambda p: -p['_score'])
    patches = patches[:max_patches]
    patches.sort(key=lambda p: (-p['center'][1], p['center'][0]))
    return patches
