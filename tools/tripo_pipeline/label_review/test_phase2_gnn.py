"""Unit tests for Phase 2 Mesh-GNN feature extractor, forward/backward pass, and checkpoint round-trip."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))

import common as C  # noqa: E402
import gnn_relabeller as GR  # noqa: E402
import mesh_features as MF  # noqa: E402


def _sample_lod() -> tuple[C.Lod, str]:
    for pv in sorted((ROOT / 'models').glob('*/pipeline_v2.json')):
        d = json.loads(pv.read_text(encoding='utf-8-sig'))
        for uk, u in (d.get('lod_approval') or {}).get('units', {}).items():
            if '/' not in uk or u.get('dropped'):
                continue
            r, m = uk.split('/', 1)
            if m != 'body_armor':
                continue
            md = pv.parent / u['job'] / r / m
            lv = u['lod']
            if (md / 'reduced' / f'lod_error_{lv}.glb').is_file() and not str(lv).endswith('c'):
                return C.Lod(md, lv), m
    raise RuntimeError('No sample LOD found')


def test_mesh_features_finite_and_shapes():
    lod, mod = _sample_lod()
    g = MF.extract_graph(lod, lab=lod.orig, module=mod)
    assert g['x'].shape[0] == lod.n
    assert g['x'].shape[1] >= 70
    assert np.isfinite(g['x']).all()
    assert g['edge_index'].shape[0] == 2
    assert g['edge_attr'].shape == (g['edge_index'].shape[1], 6)
    assert np.isfinite(g['edge_attr']).all()
    assert g['cur_idx'].shape == (lod.n,)
    assert g['valid_roles'].shape == (MF.N_ROLES,)


def test_gnn_forward_backward_and_checkpoint_inference():
    lod, mod = _sample_lod()
    g = MF.extract_graph(lod, lab=lod.orig, module=mod)
    in_dim = g['x'].shape[1]
    model = GR.MeshColourGNN(in_dim, edge_dim=6, hidden=32, layers=2, heads=4)
    x = torch.from_numpy(g['x'])
    ei = torch.from_numpy(g['edge_index'])
    ea = torch.from_numpy(g['edge_attr'])
    ci = torch.from_numpy(g['cur_idx'])
    vr = torch.from_numpy(g['valid_roles'])

    logits = model(x, ei, ea, ci, vr)
    assert logits.shape == (lod.n, MF.N_ROLES)
    assert torch.isfinite(logits).all()
    # Invalid roles (if any) must be heavily masked
    if (~g['valid_roles']).any():
        assert float(logits[:, ~g['valid_roles']].max()) < -1000.0
    loss = logits.sum()
    loss.backward()
    assert model.cur_bias.grad is not None

    # Save and run predict_lod round-trip
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'test_gnn.pt'
        torch.save({
            'version': 'test', 'in_dim': in_dim, 'edge_dim': 6, 'hidden': 32, 'layers': 2, 'heads': 4,
            'n_roles': MF.N_ROLES, 'roles': list(MF.CANON_ROLES),
            'mu': np.zeros(in_dim, np.float32), 'sd': np.ones(in_dim, np.float32),
            'temperature': 1.0, 'auto_threshold': 0.9, 'state_dict': model.state_dict(),
        }, p)
        pred = GR.predict_lod(lod, lab=lod.orig, module=mod, model_path=p)
        assert pred['probs'].shape == (lod.n, MF.N_ROLES)
        assert np.allclose(pred['probs'].sum(axis=1), 1.0, atol=1e-4)
        assert pred['p_change'].shape == (lod.n,)
