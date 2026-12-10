"""Unit tests for Phase 3 interactive Claude review agent (micro-patches, set_design, agent_tool, v2 prompts & apply)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import agent_tool as AT  # noqa: E402
import common as C  # noqa: E402
import judge_prompts as JP  # noqa: E402
import set_design as SD  # noqa: E402
import suspects as SU  # noqa: E402


def _find_sample_module() -> tuple[Path, str]:
    """Find any real reduced standard LOD in models/ for read-only testing."""
    for pv in sorted((ROOT / 'models').glob('*/pipeline_v2.json')):
        d = json.loads(pv.read_text(encoding='utf-8-sig'))
        units = (d.get('lod_approval') or {}).get('units') or {}
        for uk, u in units.items():
            if '/' not in uk or u.get('dropped'):
                continue
            r, m = uk.split('/', 1)
            if m != 'body_armor':
                continue
            md = pv.parent / u['job'] / r / m
            lv = u['lod']
            if (md / 'reduced' / f'lod_error_{lv}.glb').is_file() and not str(lv).endswith('c'):
                ep = md / 'reduced' / 'label_edits' / f'lod_{lv}.json'
                if ep.is_file():
                    ed = json.loads(ep.read_text(encoding='utf-8-sig'))
                    if (ed.get('cuts') or {}).get('ops'):
                        continue
                return md, lv
    raise RuntimeError('No reduced body_armor module found for testing')


def test_detect_view_roles_synthetic_png():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'front.png'
        im = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        arr = np.asarray(im).copy()
        arr[4:30, 4:60] = [25, 210, 40, 255]      # primary green
        arr[30:56, 4:60] = [30, 65, 235, 255]     # secondary blue
        arr[56:60, 4:60] = [230, 25, 35, 255]     # base red
        Image.fromarray(arr).save(p)
        res = SD.detect_view_roles([str(p)])
        assert res['active_roles'] == ['primary', 'secondary']
        assert res['view_role_shares']['primary'] > 0.4
        assert res['view_role_shares']['secondary'] > 0.4
        assert res['view_role_shares']['tertiary'] == 0.0
        assert res['view_role_shares']['accent'] == 0.0


def test_micro_patches_split_at_creases_and_cap_size():
    md, lv = _find_sample_module()
    lod = C.Lod(md, lv)
    X, aux = SU.features(lod, lod.orig, lod.orig)
    p = SU.predict(SU.load_model(), X)
    mp = SU.make_micro_patches(lod, lod.orig, p, aux, thr=0.05, crease_deg=20.0, cap=8)
    assert len(mp) > 0
    assert all(d['n_faces'] <= 8 for d in mp)


def test_agent_tool_draft_lifecycle_and_user_lock():
    md, lv = _find_sample_module()
    lod = C.Lod(md, lv)
    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / 'work'
        info = AT.cmd_init(md, lv, work, use_gnn=False, render_sheets=False)
        assert info['faces'] == lod.n
        assert (work / AT.DRAFT_FILE).is_file()

        st = AT.cmd_status(work, top=10)
        assert st['face_count'] == lod.n
        assert 'remaining_seam_rims' in st and isinstance(st['remaining_seam_rims'], list)
        sr = AT.cmd_sweep_seam_rims(work, ids=[9999])
        assert sr['op'] == 'sweep_seam_rims' and sr['painted_faces'] == 0

        draft = json.loads((work / AT.DRAFT_FILE).read_text(encoding='utf-8'))
        locked = {int(k) for k in draft.get('user_locked') or {}}
        unlocked = [i for i in range(lod.n) if i not in locked]
        assert len(unlocked) >= 5
        f0 = unlocked[0]
        alt_role = next(r for r in draft['roles'] if r != str(lod.orig[f0]))

        # Paint unlocked face
        res = AT.cmd_paint_faces(work, [f0], alt_role, reason='test paint')
        assert res['changed'] == 1
        assert f0 in res['changed_faces']

        # Locked face cannot be overwritten
        if locked:
            lf = next(iter(locked))
            r_lock = AT.cmd_paint_faces(work, [lf], alt_role, reason='should skip')
            assert lf in r_lock['skipped_user_locked']

        # Flood to crease stops within max_faces
        fl_res = AT.cmd_flood_to_crease(work, [unlocked[1]], alt_role, crease_deg=25.0, max_faces=6, reason='test flood')
        assert 1 <= fl_res['flooded_count'] <= 6

        # Revert restores original role
        rv = AT.cmd_revert_faces(work, faces=[f0], reason='test revert')
        assert rv['reverted'] == 1

        # Finalize writes valid decisions_v2.json
        fin = AT.cmd_finalize(work)
        dec_path = Path(fin['decisions_v2'])
        assert dec_path.is_file()
        dec = json.loads(dec_path.read_text(encoding='utf-8'))
        assert dec['schema'] == 2
        assert str(f0) not in dec['faces']
        assert all(int(k) not in locked for k in dec['faces'])

        # V2 prompt builder produces clean prompt referencing work dir
        prompt = JP.build_v2(work, ROOT)
        assert 'agent_tool.py' in prompt and 'render_diff' in prompt and 'finalize' in prompt

        # Fresh init clears stale decisions_v2.json, and auto_apply produces a valid non-Claude decision file
        AT.cmd_init(md, lv, work, use_gnn=False, render_sheets=False)
        assert not (work / AT.DECISIONS_V2).is_file()
        aa = AT.cmd_auto_apply(work)
        assert aa['op'] == 'auto_apply'
        assert (work / AT.DECISIONS_V2).is_file()
        dec2 = json.loads((work / AT.DECISIONS_V2).read_text(encoding='utf-8'))
        assert dec2['schema'] == 2
        assert all(int(k) not in locked for k in dec2['faces'])
