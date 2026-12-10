"""Unit tests for Stage-2 mesh cleanup (Rec B), smooth asymmetric attr-QEM (Rec A), and budget-guided QEM (Rec C)."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import mesh_cleanup as mc  # noqa: E402
import segment_first as sf  # noqa: E402


def _make_uv_sphere(nu=36, nv=24, r=0.8):
    """Closed manifold UV sphere (height ~ 1.6, centered at 0) with a yellow equatorial band."""
    verts = [[0.0, 0.0, r]]  # north pole = 0
    for iv in range(1, nv):
        phi = math.pi * iv / nv
        for iu in range(nu):
            theta = 2.0 * math.pi * iu / nu
            verts.append([r * math.sin(phi) * math.cos(theta), r * math.sin(phi) * math.sin(theta), r * math.cos(phi)])
    verts.append([0.0, 0.0, -r])  # south pole = last
    south = len(verts) - 1
    faces = []
    # Top cap
    for iu in range(nu):
        a = 1 + iu
        b = 1 + (iu + 1) % nu
        faces.append([0, a, b])
    # Middle rings
    for iv in range(nv - 2):
        r0 = 1 + iv * nu
        r1 = 1 + (iv + 1) * nu
        for iu in range(nu):
            jn = (iu + 1) % nu
            faces.append([r0 + iu, r1 + iu, r1 + jn])
            faces.append([r0 + iu, r1 + jn, r0 + jn])
    # Bottom cap
    last_ring = 1 + (nv - 2) * nu
    for iu in range(nu):
        a = last_ring + iu
        b = last_ring + (iu + 1) % nu
        faces.append([south, b, a])
    V = np.asarray(verts, np.float64)
    F = np.asarray(faces, np.int64)
    cz = V[F].mean(1)[:, 2]
    # role 0 = base (z < -0.5), 1 = primary, 3 = tertiary yellow band (-0.08 <= z <= 0.08)
    role = np.where(cz < -0.5, 0, np.where(np.abs(cz) <= 0.08, 3, 1)).astype(np.int64)
    return V, F, role


def test_cleanup_removes_tiny_slivers_and_preserves_role_border_and_manifoldness():
    """Insert a dense strip of tiny/skinny triangles on a 2-role flat quad mesh; Stage-2 cleanup removes them cleanly."""
    # Grid with a very thin column right next to x=0.5 (creating short edges & slivers)
    xs = np.array([0.0, 0.25, 0.497, 0.50, 0.503, 0.75, 1.0])
    ys = np.linspace(0.0, 1.0, 9)
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    V = np.stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)], axis=1)
    idx = lambda i, j: i * len(ys) + j
    faces = []
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            faces.append([idx(i, j), idx(i + 1, j), idx(i + 1, j + 1)])
            faces.append([idx(i, j), idx(i + 1, j + 1), idx(i, j + 1)])
    F = np.asarray(faces, np.int64)
    role = np.where(V[F].mean(1)[:, 0] < 0.5, 1, 3).astype(np.int64)

    res = mc.cleanup_mesh(V, F, role=role, height=2.0, min_edge_frac=0.005)
    b, a = res.info['before'], res.info['after']
    assert a['triangles'] < b['triangles']
    assert a['short_edges'] < b['short_edges']
    assert a['non_manifold_edges'] == 0
    assert a['degenerate_faces'] == 0
    # Role boundary at x=0.5 must remain completely un-straddled
    tri_x = res.V[res.F][:, :, 0]
    straddle = (tri_x.min(1) < 0.495) & (tri_x.max(1) > 0.505)
    assert int(straddle.sum()) == 0
    # Parent mapping matches output roles exactly
    assert np.array_equal(role[res.parent], res.role)


def test_cleanup_glb_refuses_in_place_overwrite(tmp_path):
    p = tmp_path / 'a.glb'
    p.write_bytes(b'stub')
    with pytest.raises(ValueError, match='overwrite'):
        mc.cleanup_glb(p, p, tmp_path / 'manifest.json')


def test_smooth_attr_qem_and_budget_guided_hit_target_band():
    V, F, role = _make_uv_sphere(nu=64, nv=40, r=0.9)
    role_names = ['base', 'primary', 'secondary', 'tertiary']
    # Smooth asymmetric attr-QEM (no ridge)
    rw = sf.asymmetric_role_weights(role_names, 0.012, base_mult=1.2, trim_mult=4.5)
    F_attr, _ = sf.simplify_with_role_attributes(V, F, role, 4, 0.012, role_weights=rw, ridge_mult=0.0)
    assert 100 < len(F_attr) < len(F) * 0.5
    q_attr = mc.mesh_quality_metrics(V, F_attr)
    assert q_attr['non_manifold_edges'] == 0

    # Budget-guided smooth attr-QEM: request 400..700 wearable triangles
    F_bud, info = sf.simplify_budget_guided(V, F, role, 4, role_names, target_wear=(400, 700), err_bounds=(0.001, 0.05))
    assert info['mode'] == 'budget_qem'
    assert 350 <= info['est_wearable_tris'] <= 750
    assert 1 <= info['iterations'] <= 5
    q_bud = mc.mesh_quality_metrics(V, F_bud)
    assert q_bud['non_manifold_edges'] == 0
