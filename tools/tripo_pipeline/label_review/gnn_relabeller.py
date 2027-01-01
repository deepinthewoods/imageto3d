"""Phase-2 Edge-Conditioned Mesh-GNN automatic face relabeller & calibrated uncertainty scorer.

Pure PyTorch (no torch_geometric required) using `index_add_` message passing over manifold edges
conditioned on signed dihedral angles (`mesh_features.py`). Trains on all Aligned/Completed character
units with strict GroupKFold-by-Set cross-validation (zero leakage across races of a set).

CLI:
    python -X utf8 tools/tripo_pipeline/label_review/gnn_relabeller.py train [--epochs 25] [--folds 5]
    python -X utf8 tools/tripo_pipeline/label_review/gnn_relabeller.py predict <module_dir> --lod 0p2
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import common as C  # noqa: E402
import mesh_features as MF  # noqa: E402

MODELS_DIR = HERE / 'models'


def latest_model_path() -> Path:
    for name in ('mesh_gnn_v4.pt', 'mesh_gnn_v3.pt', 'mesh_gnn_v2.pt', 'mesh_gnn_v1.pt'):
        p = MODELS_DIR / name
        if p.is_file():
            return p
    return MODELS_DIR / 'mesh_gnn_v1.pt'


DEFAULT_MODEL = latest_model_path()
CACHE_DIR = ROOT / '.codex_jobs' / 'label_review' / '_gnn_cache'
CHAR_MODULES = {'body_armor', 'right_gauntlet_boot', 'outfit'}


def resolve_device(name: str = 'auto') -> torch.device:
    if name == 'auto':
        return torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    return torch.device(name)


# --------------------------------------------------------------------------------------------------- model
class EdgeGatedLayer(nn.Module):
    """One residual 4-head edge-conditioned message-passing layer over manifold mesh edges.

    Uses a lightweight multi-head scalar edge gate `(2E, heads)` instead of a dense `(2E, hidden)` MLP,
    cutting CPU training & inference latency ~4-6x while retaining signed-dihedral directional gating.
    """

    def __init__(self, hidden: int, edge_dim: int, heads: int = 4, dropout: float = 0.1):
        super().__init__()
        assert hidden % heads == 0
        self.hidden = hidden
        self.heads = heads
        self.head_dim = hidden // heads
        self.edge_gate = nn.Sequential(
            nn.Linear(edge_dim, 16),
            nn.GELU(),
            nn.Linear(16, heads),
            nn.Sigmoid(),
        )
        self.msg_proj = nn.Linear(hidden, hidden)
        self.update = nn.Sequential(
            nn.Linear(hidden * 2, hidden),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden, hidden),
        )
        self.norm = nn.LayerNorm(hidden)

    def forward(self, h: torch.Tensor, edge_index: torch.Tensor, edge_attr: torch.Tensor,
                inv_deg: torch.Tensor | None = None) -> torch.Tensor:
        n = h.shape[0]
        if edge_index.numel() == 0:
            agg = torch.zeros_like(h)
        else:
            src, dst = edge_index[0], edge_index[1]
            gate = self.edge_gate(edge_attr)                                         # (2E, heads)
            m = self.msg_proj(h).view(n, self.heads, self.head_dim)                  # (N, heads, head_dim)
            msg = (m[src] * gate.unsqueeze(-1)).reshape(-1, self.hidden)             # (2E, hidden)
            agg = torch.zeros_like(h)
            agg.index_add_(0, dst, msg.to(agg.dtype))
            if inv_deg is None:
                deg = torch.zeros(n, 1, device=h.device, dtype=h.dtype)
                deg.index_add_(0, dst, torch.ones((dst.shape[0], 1), device=h.device, dtype=h.dtype))
                inv_deg = 1.0 / deg.clamp(min=1.0)
            agg = agg * inv_deg
        return self.norm(h + self.update(torch.cat([h, agg], dim=-1)))


class MeshColourGNN(nn.Module):
    """Residual Edge-Conditioned Mesh-GNN predicting per-face role logits over CANON_ROLES."""

    def __init__(self, in_dim: int, edge_dim: int = 6, hidden: int = 64, layers: int = 4,
                 n_roles: int = MF.N_ROLES, heads: int = 4, dropout: float = 0.1):
        super().__init__()
        self.in_dim = in_dim
        self.edge_dim = edge_dim
        self.hidden = hidden
        self.layers_count = layers
        self.n_roles = n_roles
        self.heads = heads
        self.in_proj = nn.Sequential(
            nn.Linear(in_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
        )
        self.blocks = nn.ModuleList([EdgeGatedLayer(hidden, edge_dim, heads=heads, dropout=dropout) for _ in range(layers)])
        self.head = nn.Sequential(
            nn.Linear(hidden, hidden),
            nn.GELU(),
            nn.Linear(hidden, n_roles),
        )
        # Learnable identity skip weight on current role one-hot (starts at 3.0 so initial probs favour keeping)
        self.cur_bias = nn.Parameter(torch.tensor(3.0))

    def forward(self, x: torch.Tensor, edge_index: torch.Tensor, edge_attr: torch.Tensor,
                cur_idx: torch.Tensor, valid_roles: torch.Tensor | None = None) -> torch.Tensor:
        h = self.in_proj(x)
        inv_deg = None
        if edge_index.numel() > 0:
            dst = edge_index[1]
            deg = torch.zeros(h.shape[0], 1, device=h.device, dtype=h.dtype)
            deg.index_add_(0, dst, torch.ones((dst.shape[0], 1), device=h.device, dtype=h.dtype))
            inv_deg = 1.0 / deg.clamp(min=1.0)
        for blk in self.blocks:
            h = blk(h, edge_index, edge_attr, inv_deg=inv_deg)
        logits = self.head(h)
        cur_oh = F.one_hot(cur_idx, num_classes=self.n_roles).to(logits.dtype)
        logits = logits + self.cur_bias * cur_oh
        if valid_roles is not None:
            mask = valid_roles.to(torch.bool)
            if mask.ndim == 1:
                mask = mask.unsqueeze(0).expand_as(logits)
            logits = logits.masked_fill(~mask, -1e4)
        return logits


# ------------------------------------------------------------------------------------------------- dataset
def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except Exception:
        return None


def collect_aligned_graphs(include_chain: bool = False, cache_path: Path | None = None,
                           force_rebuild: bool = False, extra_sets: list[str] | None = None) -> list[dict]:
    """Build or load cached per-unit graph dataset from all Aligned & Completed character sets (read-only),
    plus optional `extra_sets` (hand-corrected 3D sets whose reviewed LOD is read from `label_review_lods.json`)."""
    if cache_path is None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path = CACHE_DIR / ('dataset_all.pt' if include_chain else 'dataset_nochain.pt')
    if cache_path.is_file() and not force_rebuild:
        data = torch.load(cache_path, weights_only=False)
        if isinstance(data, list) and data:
            return data
    t0 = time.time()
    graphs = []
    seen_keys: set[str] = set()

    def _add_unit(set_id: str, job: str, race: str, mod: str, lod: str, mod_dir: Path):
        key = f'{set_id}/{race}/{mod}/{lod}'
        if key in seen_keys:
            return
        red_dir = mod_dir / 'reduced'
        if not (red_dir / f'lod_error_{lod}.glb').is_file():
            return
        ep = red_dir / 'label_edits' / f'lod_{lod}.json'
        ed = _read_json(ep) if ep.is_file() else None
        if ed and (ed.get('cuts') or {}).get('ops'):
            return
        try:
            L = C.Lod(mod_dir, lod)
        except Exception:
            return
        g = MF.extract_graph(L, lab=L.orig, module=mod)
        g['y'] = MF.role_indices(L.final)
        g['set'] = set_id
        g['race'] = race
        g['module'] = mod
        g['lod'] = lod
        g['key'] = key
        if 'lips_idx' not in g:
            g['lips_idx'] = g['cur_idx'].copy()
        graphs.append(g)
        seen_keys.add(key)

    for pv_path in sorted((ROOT / 'models').glob('*/pipeline_v2.json')):
        set_id = pv_path.parent.name
        if not include_chain and 'chain_mail' in set_id.lower():
            continue
        d = _read_json(pv_path)
        if not d or not d.get('lod_approval'):
            continue
        dropped = d.get('dropped') or {}
        for ukey, u in sorted((d['lod_approval'].get('units') or {}).items()):
            if '/' not in ukey:
                continue
            race, mod = ukey.split('/', 1)
            if u.get('dropped') or dropped.get(race) or mod not in CHAR_MODULES:
                continue
            job, lod = u.get('job'), u.get('lod')
            if not (job and lod):
                continue
            _add_unit(set_id, job, race, mod, lod, pv_path.parent / job / race / mod)

    for set_id in (extra_sets or []):
        sdir = ROOT / 'models' / set_id
        if not sdir.is_dir():
            continue
        lrl = _read_json(ROOT / '.codex_jobs' / 'label_review' / set_id / 'label_review_lods.json') or {}
        lods_u = lrl.get('units') or {}
        pv = _read_json(sdir / 'pipeline_v2.json') or {}
        lods_pv = pv.get('lod') or {}
        for jdir in sorted(sdir.iterdir()):
            if not jdir.is_dir():
                continue
            for rdir in sorted(jdir.iterdir()):
                if not rdir.is_dir():
                    continue
                for mdir in sorted(rdir.iterdir()):
                    if not mdir.is_dir() or mdir.name not in CHAR_MODULES:
                        continue
                    uk = f'{rdir.name}/{mdir.name}'
                    lv = (lods_u.get(uk) or {}).get('lod') or lods_pv.get(uk)
                    if lv:
                        _add_unit(set_id, jdir.name, rdir.name, mdir.name, lv, mdir)

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(graphs, cache_path)
    print(f'Built graph cache: {len(graphs)} units in {time.time() - t0:.1f}s -> {cache_path}', flush=True)
    return graphs


def _norm_stats(graphs: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """Streaming mean/std over graphs without concatenating a multi-GB array in RAM."""
    in_dim = graphs[0]['x'].shape[1]
    s1 = np.zeros(in_dim, dtype=np.float64)
    s2 = np.zeros(in_dim, dtype=np.float64)
    n_tot = 0
    for g in graphs:
        x = np.asarray(g['x'], dtype=np.float64)
        s1 += x.sum(axis=0)
        s2 += (x * x).sum(axis=0)
        n_tot += len(x)
    mu = (s1 / max(n_tot, 1)).astype(np.float32)
    var = np.maximum(s2 / max(n_tot, 1) - mu.astype(np.float64) ** 2, 0.0)
    sd = np.sqrt(var).astype(np.float32)
    sd[sd < 1e-5] = 1.0
    return mu, sd


def _to_tensors(g: dict, mu: np.ndarray, sd: np.ndarray, device: torch.device):
    x = torch.from_numpy((np.asarray(g['x'], dtype=np.float32) - mu) / sd).to(device)
    ei = torch.from_numpy(np.asarray(g['edge_index'], dtype=np.int64)).to(device)
    ea = torch.from_numpy(np.asarray(g['edge_attr'], dtype=np.float32)).to(device)
    ci = torch.from_numpy(np.asarray(g['cur_idx'], dtype=np.int64)).to(device)
    vr = torch.from_numpy(np.asarray(g['valid_roles'])).to(device)
    y = torch.from_numpy(np.asarray(g['y'], dtype=np.int64)).to(device) if 'y' in g else None
    return x, ei, ea, ci, vr, y


def _fit_one(train_graphs: list[dict], val_graphs: list[dict] | None, *, epochs: int = 22, lr_rate: float = 2e-3,
             hidden: int = 64, layers: int = 4, change_weight: float = 3.5, seed: int = 42,
             device: torch.device | None = None) -> tuple[MeshColourGNN, np.ndarray, np.ndarray]:
    torch.manual_seed(seed)
    np.random.seed(seed)
    device = device or torch.device('cpu')
    mu, sd = _norm_stats(train_graphs)
    in_dim = train_graphs[0]['x'].shape[1]
    edge_dim = train_graphs[0]['edge_attr'].shape[1]
    model = MeshColourGNN(in_dim, edge_dim=edge_dim, hidden=hidden, layers=layers).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr_rate, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(epochs, 1))

    rng = np.random.default_rng(seed)
    batch_size = 16
    use_bf16 = device.type == 'cuda' and torch.cuda.is_bf16_supported()
    # Keep compact arrays in CPU RAM and convert/transfer only 16 graphs per step (< 1.2 GB VRAM/RAM)
    for ep in range(epochs):
        model.train()
        order = rng.permutation(len(train_graphs))
        for s0 in range(0, len(order), batch_size):
            idxs = order[s0:s0 + batch_size]
            xs, eis, eas, cis, vrs, ys, cavs = [], [], [], [], [], [], []
            offset = 0
            for idx in idxs:
                g = train_graphs[idx]
                nx = g['x'].shape[0]
                xs.append((np.asarray(g['x'], dtype=np.float32) - mu) / sd)
                eis.append(np.asarray(g['edge_index'], dtype=np.int64) + offset)
                eas.append(np.asarray(g['edge_attr'], dtype=np.float32))
                cis.append(np.asarray(g['cur_idx'], dtype=np.int64))
                vr = np.asarray(g['valid_roles'])
                vrs.append(np.broadcast_to(vr[None, :], (nx, len(vr))))
                ys.append(np.asarray(g['y'], dtype=np.int64))
                cav = g.get('cavity')
                cavs.append(np.asarray(cav, dtype=bool) if cav is not None else np.zeros(nx, dtype=bool))
                offset += nx
            bx = torch.from_numpy(np.concatenate(xs, axis=0)).to(device, non_blocking=True)
            bei = torch.from_numpy(np.concatenate(eis, axis=1)).to(device, non_blocking=True)
            bea = torch.from_numpy(np.concatenate(eas, axis=0)).to(device, non_blocking=True)
            bci = torch.from_numpy(np.concatenate(cis, axis=0)).to(device, non_blocking=True)
            bvr = torch.from_numpy(np.concatenate(vrs, axis=0)).to(device, non_blocking=True)
            by = torch.from_numpy(np.concatenate(ys, axis=0)).to(device, non_blocking=True)
            bcav = torch.from_numpy(np.concatenate(cavs, axis=0)).to(device, non_blocking=True)
            with torch.amp.autocast('cuda', dtype=torch.bfloat16, enabled=use_bf16):
                logits = model(bx, bei, bea, bci, bvr)
                logits_f = logits.float()
                loss_per = F.cross_entropy(logits_f, by, reduction='none')
                # Inside covered under-skirt / crotch cavities, garment-vs-skin (`base` vs non-`base`)
                # is >98% consistent while primary-vs-secondary is an arbitrary user judgment call.
                # Keep full gradient pushing non-base vs base, while downweighting inter-garment CE 4x.
                cav_garment = bcav & (by != 0)
                if cav_garment.any():
                    log_p_c = F.log_softmax(logits_f[cav_garment], dim=-1)
                    loss_nonbase = -torch.logsumexp(log_p_c[:, 1:], dim=-1)
                    loss_per = loss_per.clone()
                    loss_per[cav_garment] = 0.25 * loss_per[cav_garment] + 0.75 * loss_nonbase
            w = torch.where(by != bci, torch.tensor(change_weight, device=device), torch.tensor(1.0, device=device))
            loss = (loss_per * w).sum() / w.sum()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
        sched.step()
    if device.type == 'cuda':
        torch.cuda.empty_cache()
    return model, mu, sd


def _fit_temperature(logits_list: list[np.ndarray], y_list: list[np.ndarray]) -> float:
    """Fit scalar temperature T > 0 minimizing NLL on out-of-fold logits."""
    L = torch.from_numpy(np.concatenate(logits_list, axis=0)).float()
    Y = torch.from_numpy(np.concatenate(y_list, axis=0)).long()
    log_t = nn.Parameter(torch.zeros(1))
    opt = torch.optim.LBFGS([log_t], lr=0.1, max_iter=40)

    def closure():
        opt.zero_grad()
        t = torch.exp(log_t).clamp(0.2, 5.0)
        loss = F.cross_entropy(L / t, Y)
        loss.backward()
        return loss
    opt.step(closure)
    return float(torch.exp(log_t).clamp(0.2, 5.0).item())


def _auc(y_bin: np.ndarray, scores: np.ndarray) -> float:
    order = np.argsort(scores, kind='mergesort')
    ranks = np.empty(len(scores), dtype=np.float64)
    ranks[order] = np.arange(1, len(scores) + 1)
    npos = float(y_bin.sum())
    nneg = float(len(y_bin) - npos)
    return float((ranks[y_bin == 1].sum() - npos * (npos + 1) / 2.0) / max(npos * nneg, 1.0))


def evaluate_oof(graphs: list[dict], oof_logits: list[np.ndarray], temp: float = 1.0) -> dict:
    """Compute honest out-of-fold precision/recall/net-error-reduction & ranking metrics."""
    y_all = np.concatenate([g['y'] for g in graphs])
    cur_all = np.concatenate([g['cur_idx'] for g in graphs])
    L_all = np.concatenate(oof_logits, axis=0) / temp
    L_all = L_all - L_all.max(axis=1, keepdims=True)
    probs = np.exp(L_all)
    probs /= probs.sum(axis=1, keepdims=True)
    pred = probs.argmax(axis=1)
    p_pred = probs[np.arange(len(pred)), pred]
    p_cur = probs[np.arange(len(cur_all)), cur_all]
    p_change = 1.0 - p_cur
    true_err = (y_all != cur_all).astype(np.int64)
    total_err = int(true_err.sum())

    # Suspect ranking metrics
    rank_auc = _auc(true_err, p_change)
    recalls = {}
    for frac in (0.02, 0.05, 0.10, 0.15, 0.20):
        hit = tot = 0
        offset = 0
        for g in graphs:
            n = len(g['y'])
            yt = (g['y'] != g['cur_idx'])
            sc = p_change[offset:offset + n]
            offset += n
            k = max(1, int(round(n * frac)))
            top = np.argsort(-sc)[:k]
            hit += int(yt[top].sum())
            tot += int(yt.sum())
        recalls[f'top_{int(frac * 100)}pct'] = round(hit / max(tot, 1), 4)

    # Auto-relabel threshold sweep
    thresholds = {}
    best_auto = None
    for thr in (0.50, 0.65, 0.75, 0.80, 0.85, 0.90, 0.93, 0.95):
        chg = (pred != cur_all) & (p_pred >= thr)
        fixed = int((chg & (pred == y_all)).sum())
        broken = int((chg & (pred != y_all) & (cur_all == y_all)).sum())
        wrong_role = int((chg & (pred != y_all) & (cur_all != y_all)).sum())
        total_chg = int(chg.sum())
        prec = fixed / max(total_chg, 1)
        rec = fixed / max(total_err, 1)
        net_red = (fixed - broken) / max(total_err, 1)
        row = {
            'changed': total_chg, 'fixed': fixed, 'broken': broken, 'wrong_role': wrong_role,
            'precision': round(prec, 4), 'recall': round(rec, 4), 'net_error_reduction': round(net_red, 4),
        }
        thresholds[f'{thr:.2f}'] = row
        if prec >= 0.92 and (best_auto is None or net_red > best_auto[1]):
            best_auto = (thr, net_red)

    # Per-module breakdown at best_auto (or 0.85)
    pick_thr = best_auto[0] if best_auto else 0.85
    by_mod = {}
    offset = 0
    mod_acc = defaultdict(Counter)
    for g in graphs:
        n = len(g['y'])
        m = g['module']
        yy = g['y']; cc = g['cur_idx']
        pr = pred[offset:offset + n]; pp = p_pred[offset:offset + n]
        offset += n
        chg = (pr != cc) & (pp >= pick_thr)
        mod_acc[m]['orig_err'] += int((yy != cc).sum())
        mod_acc[m]['changed'] += int(chg.sum())
        mod_acc[m]['fixed'] += int((chg & (pr == yy)).sum())
        mod_acc[m]['broken'] += int((chg & (pr != yy) & (cc == yy)).sum())
    for m, c in mod_acc.items():
        by_mod[m] = {
            **dict(c),
            'precision': round(c['fixed'] / max(c['changed'], 1), 4),
            'net_error_reduction': round((c['fixed'] - c['broken']) / max(c['orig_err'], 1), 4),
        }

    return {
        'units': len(graphs),
        'faces': int(len(y_all)),
        'orig_errors': total_err,
        'temperature': round(temp, 4),
        'suspect_auc': round(rank_auc, 4),
        'suspect_recall': recalls,
        'recommended_auto_threshold': pick_thr,
        'thresholds': thresholds,
        'by_module_at_auto': by_mod,
    }


def train_and_evaluate(epochs: int = 22, folds: int = 5, hidden: int = 64, layers: int = 4,
                       change_weight: float = 3.5, include_chain: bool = False,
                       force_cache: bool = False, out_path: Path = DEFAULT_MODEL,
                       dataset_path: Path | None = None, device_name: str = 'auto') -> dict:
    """Run GroupKFold-by-Set CV, calibrate temperature, train final checkpoint, and save."""
    t0 = time.time()
    device = resolve_device(device_name)
    print(f'MeshColourGNN training on device={device}', flush=True)
    if dataset_path is not None:
        graphs = torch.load(dataset_path, map_location='cpu', weights_only=False)
        print(f'Loaded {len(graphs)} graphs from {dataset_path} (in_dim={graphs[0]["x"].shape[1]})', flush=True)
    else:
        graphs = collect_aligned_graphs(include_chain=include_chain, force_rebuild=force_cache)
    sets = sorted({g['set'] for g in graphs})
    if len(sets) < 2:
        raise RuntimeError(f'Need at least 2 sets for CV, found {len(sets)}')
    k_folds = min(folds, len(sets))
    # Balance folds by total error faces per set
    set_err = {s: sum(int((g['y'] != g['cur_idx']).sum()) for g in graphs if g['set'] == s) for s in sets}
    fold_of = {}
    fold_load = [0] * k_folds
    for s in sorted(sets, key=lambda x: -set_err[x]):
        fi = int(np.argmin(fold_load))
        fold_of[s] = fi
        fold_load[fi] += set_err[s]

    oof_logits = [None] * len(graphs)
    for fi in range(k_folds):
        ft0 = time.time()
        tr_idx = [i for i, g in enumerate(graphs) if fold_of[g['set']] != fi]
        va_idx = [i for i, g in enumerate(graphs) if fold_of[g['set']] == fi]
        tr_g = [graphs[i] for i in tr_idx]
        va_g = [graphs[i] for i in va_idx]
        model, mu, sd = _fit_one(tr_g, va_g, epochs=epochs, hidden=hidden, layers=layers,
                                 change_weight=change_weight, seed=42 + fi, device=device)
        model.eval()
        with torch.no_grad():
            for i in va_idx:
                x, ei, ea, ci, vr, _ = _to_tensors(graphs[i], mu, sd, device)
                oof_logits[i] = model(x, ei, ea, ci, vr).cpu().numpy()
        print(f'Fold {fi + 1}/{k_folds}: train={len(tr_idx)} val={len(va_idx)} ({time.time() - ft0:.1f}s)', flush=True)

    temp = _fit_temperature(oof_logits, [g['y'] for g in graphs])
    cv_report = evaluate_oof(graphs, oof_logits, temp=temp)
    print('=== GROUP-BY-SET CV REPORT ===')
    print(json.dumps(cv_report, indent=2), flush=True)

    # Train final model on all graphs
    ft0 = time.time()
    final_model, mu, sd = _fit_one(graphs, None, epochs=epochs, hidden=hidden, layers=layers,
                                   change_weight=change_weight, seed=100, device=device)
    print(f'Final model trained on all {len(graphs)} units in {time.time() - ft0:.1f}s', flush=True)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ckpt = {
        'version': 'mesh-gnn-v2' if final_model.in_dim >= 100 else 'mesh-gnn-v1',
        'in_dim': final_model.in_dim,
        'edge_dim': final_model.edge_dim,
        'hidden': final_model.hidden,
        'layers': final_model.layers_count,
        'heads': final_model.heads,
        'n_roles': final_model.n_roles,
        'roles': list(MF.CANON_ROLES),
        'mu': mu,
        'sd': sd,
        'temperature': temp,
        'auto_threshold': cv_report['recommended_auto_threshold'],
        'review_threshold': 0.12,
        'state_dict': {k: v.cpu() for k, v in final_model.state_dict().items()},
        'cv_report': cv_report,
        'trained_at': time.strftime('%Y-%m-%d %H:%M'),
        'seconds': round(time.time() - t0, 1),
    }
    torch.save(ckpt, out_path)
    out_path.with_suffix('.cv.json').write_text(json.dumps(cv_report, indent=2) + '\n', encoding='utf-8')
    print(f'Saved checkpoint -> {out_path} ({ckpt["seconds"]}s total)', flush=True)
    return cv_report


# ----------------------------------------------------------------------------------------------- inference
_CACHE: dict[str, tuple[MeshColourGNN, dict]] = {}


def load_model(path: Path = DEFAULT_MODEL) -> tuple[MeshColourGNN, dict]:
    key = str(Path(path).resolve())
    if key in _CACHE:
        return _CACHE[key]
    ckpt = torch.load(path, map_location='cpu', weights_only=False)
    model = MeshColourGNN(ckpt['in_dim'], ckpt['edge_dim'], ckpt['hidden'], ckpt['layers'], ckpt['n_roles'],
                          heads=ckpt.get('heads', 4))
    model.load_state_dict(ckpt['state_dict'])
    model.eval()
    _CACHE[key] = (model, ckpt)
    return model, ckpt


def predict_lod(lod: C.Lod, lab: np.ndarray | None = None, module: str | None = None,
                model_path: Path | None = None, auto_threshold: float | None = None,
                extra_prior: np.ndarray | None = None, geo: dict | None = None,
                device_name: str = 'auto') -> dict:
    """Fast CPU/GPU inference on one LOD. Returns probabilities, per-face suspicion `1 - P(current)`,
    and high-confidence `auto_edits {face: role}`."""
    if model_path is None:
        model_path = latest_model_path()
    model, ckpt = load_model(model_path)
    device = resolve_device(device_name)
    model = model.to(device)
    g = MF.extract_graph(lod, lab=lab, module=module, extra_prior=extra_prior, geo=geo)
    in_dim = int(ckpt['in_dim'])
    if g['x'].shape[1] > in_dim:
        g = dict(g, x=g['x'][:, :in_dim])
    mu, sd = ckpt['mu'], ckpt['sd']
    temp = float(ckpt.get('temperature', 1.0))
    thr = float(ckpt.get('auto_threshold', 0.85)) if auto_threshold is None else float(auto_threshold)
    x, ei, ea, ci, vr, _ = _to_tensors(g, mu, sd, device)
    with torch.no_grad():
        logits = model(x, ei, ea, ci, vr) / temp
        probs = F.softmax(logits, dim=-1).cpu().numpy()
    cur_idx = g['cur_idx']
    pred_idx = probs.argmax(axis=1)
    p_pred = probs[np.arange(len(pred_idx)), pred_idx]
    p_cur = probs[np.arange(len(cur_idx)), cur_idx]
    p_change = 1.0 - p_cur
    roles = ckpt['roles']
    # Never blindly auto-apply on right_gauntlet_boot (0.5% base error rate; CV showed low auto precision there —
    # use GNN strictly for suspect ranking & candidate role proposals on gloves/boots).
    auto_edits = {}
    if module != 'right_gauntlet_boot':
        for i in np.flatnonzero((pred_idx != cur_idx) & (p_pred >= thr)):
            auto_edits[int(i)] = str(roles[int(pred_idx[i])])
    return {
        'probs': probs,
        'p_change': p_change,
        'pred_idx': pred_idx,
        'p_pred': p_pred,
        'cur_idx': cur_idx,
        'roles': list(roles),
        'auto_threshold': thr,
        'auto_edits': auto_edits,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    tr = sub.add_parser('train', help='Train Mesh-GNN with GroupKFold-by-Set CV')
    tr.add_argument('--epochs', type=int, default=22)
    tr.add_argument('--folds', type=int, default=5)
    tr.add_argument('--hidden', type=int, default=64)
    tr.add_argument('--layers', type=int, default=4)
    tr.add_argument('--change-weight', type=float, default=3.5)
    tr.add_argument('--include-chain', action='store_true')
    tr.add_argument('--force-cache', action='store_true')
    tr.add_argument('--dataset', help='Pre-extracted dataset .pt file (e.g. for Colab GPU training)')
    tr.add_argument('--device', default='auto', help='auto | cuda | cpu')
    tr.add_argument('--out', default=str(MODELS_DIR / 'mesh_gnn_v2.pt'))
    bd = sub.add_parser('build-dataset', help='Extract and cache the full 108-dim training dataset .pt')
    bd.add_argument('--include-chain', action='store_true')
    bd.add_argument('--extra-sets', default='', help='comma-separated hand-corrected 3D set IDs to include')
    bd.add_argument('--out', default=str(CACHE_DIR / 'dataset_v2_nochain.pt'))
    pr = sub.add_parser('predict', help='Run inference on one module LOD')
    pr.add_argument('module_dir')
    pr.add_argument('--lod', required=True)
    pr.add_argument('--model', default=str(DEFAULT_MODEL))
    pr.add_argument('--threshold', type=float)
    a = ap.parse_args(argv)
    if a.cmd == 'train':
        train_and_evaluate(a.epochs, a.folds, a.hidden, a.layers, a.change_weight,
                           a.include_chain, a.force_cache, Path(a.out),
                           dataset_path=Path(a.dataset) if a.dataset else None,
                           device_name=a.device)
    elif a.cmd == 'build-dataset':
        extras = [s.strip() for s in a.extra_sets.split(',') if s.strip()]
        graphs = collect_aligned_graphs(include_chain=a.include_chain, force_rebuild=True, extra_sets=extras)
        outp = Path(a.out)
        outp.parent.mkdir(parents=True, exist_ok=True)
        torch.save(graphs, outp)
        print(f'Saved {len(graphs)} graphs (in_dim={graphs[0]["x"].shape[1]}) -> {outp}')
    else:
        lod = C.Lod(Path(a.module_dir), a.lod)
        t0 = time.time()
        res = predict_lod(lod, model_path=Path(a.model), auto_threshold=a.threshold)
        print(json.dumps({
            'faces': lod.n,
            'auto_edits': len(res['auto_edits']),
            'uncertain_gt_0p15': int((res['p_change'] >= 0.15).sum()),
            'seconds': round(time.time() - t0, 3),
        }, indent=2))


if __name__ == '__main__':
    main()
