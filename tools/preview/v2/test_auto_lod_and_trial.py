"""Unit tests for Auto LOD display default (auto_lod.py) and LOD Lab API (lod_trial.py + server.py)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import urllib.request
import urllib.error
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
for _p in (HERE.parent, HERE, ROOT / 'tools' / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import auto_lod  # noqa: E402
import lod_trial  # noqa: E402
import server  # noqa: E402
import wearcut as wc  # noqa: E402


def _manifest(wt4, wt2, n90_4=20.0):
    return {
        'levels': {
            '0p4': {'triangles': wt4 + 200, 'wearable_triangles': wt4, 'surface': {'normal_error_p90_degrees': n90_4}},
            '0p2': {'triangles': wt2 + 400, 'wearable_triangles': wt2, 'surface': {'normal_error_p90_degrees': 14.0}},
            '0p1': {'triangles': wt2 * 2, 'wearable_triangles': wt2 * 2},
        }
    }


def _colour(wt8c, wt4c, wt2c, tert_share=0.05):
    return {
        'levels': {
            '0p8c': {'triangles': wt8c + 150, 'wearable_triangles': wt8c, 'material_area_share': [0.1, 0.85, 0.0, tert_share]},
            '0p4c': {'triangles': wt4c + 200, 'wearable_triangles': wt4c, 'material_area_share': [0.1, 0.85, 0.0, tert_share]},
            '0p2c': {'triangles': wt2c + 300, 'wearable_triangles': wt2c, 'material_area_share': [0.1, 0.85, 0.0, tert_share]},
        }
    }


def test_auto_lod_prefers_clean_0p4():
    res = auto_lod.decide(_manifest(1250, 2400), _colour(800, 1500, 2900, tert_share=0.01),
                          {'mixed_share': 0.011, 'lost_trim': 0.001, 'tert_share': 0.01}, module='outfit')
    assert res['auto'] is True
    assert res['lod'] == '0p4'


def test_auto_lod_picks_0p4c_when_trim_lost_and_in_budget():
    res = auto_lod.decide(_manifest(1300, 2500), _colour(900, 1750, 3200, tert_share=0.05),
                          {'mixed_share': 0.02, 'lost_trim': 0.005, 'tert_share': 0.04}, module='body_armor')
    assert res['auto'] is True
    assert res['lod'] == '0p4c'


def test_auto_lod_drops_to_0p8c_when_0p4c_exceeds_budget():
    res = auto_lod.decide(_manifest(1600, 3100), _colour(1350, 2550, 4800, tert_share=0.14),
                          {'mixed_share': 0.042, 'lost_trim': 0.012, 'tert_share': 0.12}, module='body_armor')
    assert res['auto'] is True
    assert res['lod'] == '0p8c'


def test_auto_lod_steps_up_to_0p2_when_0p4_sparse():
    res = auto_lod.decide(_manifest(550, 1150), None,
                          {'mixed_share': 0.01, 'lost_trim': 0.0, 'tert_share': 0.0}, module='outfit')
    assert res['auto'] is True
    assert res['lod'] == '0p2'


def test_auto_lod_defaults_to_0p4c_for_smooth_cleanup_builds():
    col = {
        'params': {'simplify_mode': 'attr_qem', 'stage2_cleanup': True},
        'levels': {
            '0p4c': {'triangles': 1778, 'wearable_triangles': 1499},
            '0p2c': {'triangles': 3400, 'wearable_triangles': 2900},
        },
    }
    res = auto_lod.decide(_manifest(1500, 3000), col, {'mixed_share': 0.01, 'lost_trim': 0.0, 'tert_share': 0.05}, module='body_armor')
    assert res['auto'] is True
    assert res['lod'] == '0p4c'
    assert 'smooth attr-QEM + cleanup' in res['reason']


def test_auto_lod_falls_back_cleanly_without_metrics():
    res = auto_lod.decide(None, None, None, module='outfit', available=['0p4', '0p2', '0p1'])
    assert res['auto'] is False
    assert res['lod'] == auto_lod.DEFAULT_LOD


def test_lod_trial_http_and_stage2_cleanup_end_to_end(tmp_path):
    """Build a tiny synthetic module in tmp_path, boot a read-only preview server, and run Stage-2 cleanup via /api/v2/lod_trial."""
    mod = tmp_path / 'models' / 'demo_set' / 'job01' / 'human_male' / 'outfit'
    red = mod / 'reduced'
    red.mkdir(parents=True)

    # Create a tiny valid mesh with short-edge slivers and write lod_error_0p4.glb
    xs = np.array([0.0, 0.497, 0.50, 0.503, 1.0])
    ys = np.linspace(0.0, 1.0, 6)
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    V = np.stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)], axis=1)
    idx = lambda i, j: i * len(ys) + j
    F = []
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            F.append([idx(i, j), idx(i + 1, j), idx(i + 1, j + 1)])
            F.append([idx(i, j), idx(i + 1, j + 1), idx(i, j + 1)])
    F = np.asarray(F, np.int64)
    role = np.where(V[F].mean(1)[:, 0] < 0.5, 1, 3).astype(np.int64)
    mat_names = ['base', 'primary', 'secondary', 'tertiary', 'accent']
    mat_rgb = np.array([[0.9, 0.1, 0.1], [0.1, 0.8, 0.15], [0.12, 0.25, 0.9], [0.96, 0.86, 0.08], [0.88, 0.1, 0.86]])
    mf = {
        'module': 'outfit',
        'normalization_scale': 1.0,
        'normalization_origin_rotated': [0.0, 0.0, 0.0],
        'rotation_to_review': [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
        'palette': {'scheme': 'white_anchor_v2', 'base': {'name': 'body_red', 'hex': '#E61923'},
                    'anchors': {'kind': 'achromatic', 'hex': '#EDEDED', 'parts': ['head', 'left_hand', 'left_foot']},
                    'garments': [{'role': 'primary', 'hex': '#19D228'}, {'role': 'secondary', 'hex': '#1E41EB'},
                                 {'role': 'tertiary', 'hex': '#F5DC14'}, {'role': 'accent', 'hex': '#E119DC'}]},
        'levels': {'0p4': {'triangles': int(len(F)), 'wearable_triangles': int(len(F))}},
    }
    (red / 'manifest.json').write_text(json.dumps(mf), encoding='utf-8')
    # write GLB in Y-up glTF coords (x, z, -y) matching segment_first.to_glb
    v_glb = np.stack([V[:, 0], V[:, 2], -V[:, 1]], axis=1)
    wc.write_glb(red / 'lod_error_0p4.glb', v_glb, F, role, mat_names, mat_rgb)

    srv = server.create_server(root=tmp_path, port=0, read_only=True, run_orchestrator=False, manage_services=False, extra_hosts=[])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f'http://127.0.0.1:{srv.server_port}'
        # 1. GET list
        with urllib.request.urlopen(f'{base}/api/v2/lod_trial') as resp:
            lst = json.loads(resp.read())
        assert len(lst['sets']) == 1 and lst['sets'][0]['set'] == 'demo_set'

        # 2. GET unit
        with urllib.request.urlopen(f'{base}/api/v2/lod_trial?set=demo_set&job=job01&race=human_male&module=outfit') as resp:
            uv = json.loads(resp.read())
        assert uv['ok'] is True and len(uv['existing']) == 1

        # 3. POST cleanup_existing (works even in read_only=True mode and without prep.npz!)
        req = urllib.request.Request(
            f'{base}/api/v2/lod_trial',
            data=json.dumps({'set': 'demo_set', 'job': 'job01', 'race': 'human_male', 'module': 'outfit',
                             'methods': ['cleanup_existing']}).encode(),
            headers={'Content-Type': 'application/json', 'X-Token': srv.token},
            method='POST',
        )
        with urllib.request.urlopen(req) as resp:
            res = json.loads(resp.read())
        assert res['ok'] is True
        assert len(res['results']) == 1
        r0 = res['results'][0]
        assert r0['metrics']['triangles'] < len(F)
        assert r0['metrics']['non_manifold_edges'] == 0
        # Trial GLB is served via /files/ and source GLB in models/ is untouched!
        with urllib.request.urlopen(f"{base}{r0['url']}") as resp:
            glb_bytes = resp.read()
        assert glb_bytes[:4] == b'glTF'
    finally:
        srv.shutdown()
        srv.server_close()
