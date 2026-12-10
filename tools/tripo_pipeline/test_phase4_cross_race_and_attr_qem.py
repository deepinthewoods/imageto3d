"""Unit tests for Phase 4: cross-race canonical consensus / 1-to-N transfer and attribute-guided QEM decimation."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, HERE / 'label_review'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import common as C  # noqa: E402
import cross_race as CR  # noqa: E402
import segment_first as sf  # noqa: E402


def _load_set_races(limit: int = 4) -> dict[str, C.Lod]:
    for pv in sorted((ROOT / 'models').glob('*/pipeline_v2.json')):
        d = json.loads(pv.read_text(encoding='utf-8-sig'))
        units = (d.get('lod_approval') or {}).get('units') or {}
        lods = {}
        for uk, u in sorted(units.items()):
            if '/' not in uk or u.get('dropped'):
                continue
            race, mod = uk.split('/', 1)
            if mod != 'body_armor' or race == 'gnome_female':
                continue
            md = pv.parent / u['job'] / race / mod
            lv = u['lod']
            if (md / 'reduced' / f'lod_error_{lv}.glb').is_file() and not str(lv).endswith('c'):
                lods[race] = C.Lod(md, lv)
            if len(lods) >= limit:
                return lods
    raise RuntimeError('Could not load multi-race body_armor set')


def test_cross_race_consensus_detects_injected_outlier():
    lods = _load_set_races(4)
    races = sorted(lods)
    target = races[0]
    labels = {r: lods[r].final.copy() for r in races}

    # Inject a synthetic miscolour patch on spine faces of `target` race only
    tlod = lods[target]
    spine_faces = [i for i in range(tlod.n) if str(tlod.body_part[i]).startswith('spine') and str(labels[target][i]) == 'primary']
    assert len(spine_faces) >= 10
    corrupted = spine_faces[:15]
    for i in corrupted:
        labels[target][i] = 'accent'

    cons = CR.consensus_for_set(lods, labels_by_race=labels)
    rec = cons[target]
    corrupt_scores = rec['outlier_score'][corrupted]
    clean_scores = rec['outlier_score'][spine_faces[15:45]]
    # Corrupted faces must stand out sharply as cross-race outliers compared to clean spine faces!
    assert float(corrupt_scores.mean()) > 0.70
    assert float(corrupt_scores.mean()) > float(clean_scores.mean()) + 0.40
    # Consensus role for corrupted faces should point back to 'primary' (idx 1)
    assert (rec['consensus_role'][corrupted] == CR.ROLE_TO_IDX['primary']).mean() >= 0.75


def test_cross_race_1_to_n_transfer():
    lods = _load_set_races(2)
    r0, r1 = sorted(lods)
    res = CR.transfer_labels(lods[r0], lods[r1], src_labels=lods[r0].final)
    assert len(res['labels']) == lods[r1].n
    assert res['prior'].shape == (lods[r1].n, CR.N_ROLES)
    # Transferred labels must agree strongly with target race's own approved labels
    agree = float((res['labels'] == lods[r1].final).mean())
    assert agree > 0.85


def test_attr_qem_preserves_colour_border_on_flat_grid():
    """On a flat subdivided grid with a straight primary|secondary border down x=0.5,
    colour-blind QEM collapses across the border, whereas attribute-guided QEM keeps vertices along x=0.5."""
    nx, ny = 24, 24
    xs = np.linspace(0.0, 1.0, nx + 1)
    ys = np.linspace(0.0, 1.0, ny + 1)
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    v = np.stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)], axis=1)
    idx = lambda i, j: i * (ny + 1) + j
    faces = []
    for i in range(nx):
        for j in range(ny):
            faces.append([idx(i, j), idx(i + 1, j), idx(i + 1, j + 1)])
            faces.append([idx(i, j), idx(i + 1, j + 1), idx(i, j + 1)])
    f = np.asarray(faces, dtype=np.int64)
    cent = v[f].mean(1)
    # Two colours split cleanly at x = 0.5
    role = np.where(cent[:, 0] < 0.5, 1, 2).astype(np.int64)

    # Attribute-guided simplification on a completely flat sheet
    f_attr, _ = sf.simplify_with_role_attributes(v, f, role, n_classes=3, error=0.05, attr_weight=0.25)
    assert len(f_attr) < len(f) * 0.5
    # Check that reduced triangles do not straddle x = 0.5 (every triangle lies strictly on x <= 0.5 or x >= 0.5)
    tri_x = v[f_attr][:, :, 0]
    straddle = (tri_x.min(1) < 0.49) & (tri_x.max(1) > 0.51)
    assert int(straddle.sum()) == 0
