"""Clean hems: the 3D dialog's suggestion pass for already reduced sets (user decision 2026-12-04; DESIGN_PHASE3.md section O).

New reductions apply tools/tripo_pipeline/hem_rules.py while they label (garment spikes on bare forearms / ankles / feet that the off-body
and hem-riser rules made although the texture reads skin, rule-made garment cut off from real garment, garment on an outfit's bare left
foot). Existing LODs are never relabelled (the user's paint is keyed to the GLB's sha256), so this pass proposes the SAME changes for them
as label edits:

    POST /api/v2/queue {op: "clean_hems", set: "<S>"}           -> run it now (synchronous, about a second per unit)
    POST /api/v2/queue {op: "clean_hems_undo", set: "<S>"}      -> take the last run's faces out again
    GET  /api/v2/clean_hems?id=set:<S>                          -> {clean_hems: status, summary: the last run's record}

* Every unit of the set at its SELECTED LOD (the LOD shown in the 3D dialog, `unit.lod`), modules body_armor / right_gauntlet_boot / outfit.
  Only for an unapproved set in the 3D stage (label_review_lane.blocked_reason) that is not in the trash.
* Writes only faces the saved edits do not have: a face the user (or a label review) painted is never changed, and it still counts as a
  skin / garment neighbour. The current labels are the GLB's + the saved edits.
* Through paint_labels.save (the painter's own save: GLB sha256, job, set lock, `base_updated_at` and the history copy in
  `label_edits/history/`), keeping the saved faces, marks and lips. A unit whose edits changed meanwhile is skipped with the reason.
* Skipped: a LOD with knife cuts (its faces are numbered on the cut mesh; v1 does not map the rules onto it), stale edits (painted on an
  older GLB), a colour or standard LOD whose `_colors.npz` lacks the evidence arrays or does not match the GLB's triangles.
* The record `.codex_jobs/clean_hems/<set>/clean_hems_run.json` (+ a copy per run in `runs/`): per unit the LOD, job, counts per rule and
  every face it wrote {face: {from, to, why}}, the edits stamp before / after. Undo removes exactly those faces again where they still have
  the role the pass gave them (paint made since stays), also through paint_labels.save. A face the pass wrote is an ordinary label edit:
  the painter shows it, Ctrl+Z in Paint does not reach it (it was not painted in that session), the unit's layers become stale like after
  a repaint (builds.py).
* Variant A+B of the 2026-12-04 analysis (hem_rules.DEFAULTS; config.json hem_rules overrides apply here too, except `enabled`).
Agents never run it (or its undo) on the user's behalf.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading

import catalog
import guard
import label_review_lane
import paint_labels
import serve
import set_trash

RUN_FILE = 'clean_hems_run.json'
MODULES = ('body_armor', 'right_gauntlet_boot', 'outfit')
EVIDENCE = ('glb_face_order', 'face_role_vote_share', 'face_confidence', 'face_label_source', 'label_source_names')
NAME = serve.NAME
_LOCK = threading.Lock()          # one run / undo at a time per server


def out_dir(root, set_name: str) -> Path:
    return Path(root) / '.codex_jobs' / 'clean_hems' / set_name


def read_run(root, set_name: str) -> dict | None:
    try:
        data = json.loads((out_dir(root, set_name) / RUN_FILE).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def blocked_reason(root, info: dict | None) -> str | None:
    if info and set_trash.is_trashed(root, info.get('name', '')):
        return 'the set is in the trash'
    reason = label_review_lane.blocked_reason(info)
    return reason.replace('no reduced unit to review', 'no reduced unit') if reason else None


def status(root, info: dict) -> dict:
    """`item.clean_hems`: {can_run, blocked, last: {at, totals, undone, units} | null, summary (URL)}."""
    run = read_run(root, info['name'])
    blocked = blocked_reason(root, info)
    last = None
    if run:
        last = {'at': run.get('at'), 'totals': run.get('totals'), 'undone': run.get('undone'),
                'units': [{k: u.get(k) for k in ('race', 'module', 'lod', 'status', 'reason', 'changed')} for u in run.get('units') or []]}
    can_undo = bool(run and not run.get('undone') and (run.get('totals') or {}).get('faces')) and blocked is None
    return {'can_run': blocked is None, 'blocked': blocked, 'last': last, 'can_undo': can_undo,
            'summary': '/api/v2/clean_hems?id=set:' + info['name'] if run else None}


def view(root, item_id: object) -> dict:
    set_name = item_id[4:] if isinstance(item_id, str) and item_id.startswith('set:') else None
    if not set_name or not NAME.fullmatch(set_name):
        raise ValueError('id must be set:<name>')
    info = catalog.derive_one(Path(root), set_name)
    run = read_run(root, set_name)
    if not info and run is None:
        raise catalog.NotFound(f'Unknown set {set_name}')
    return {'ok': True, 'set': set_name, 'clean_hems': status(root, info) if info else None, 'summary': run}


# ------------------------------------------------------------------------------------------------------------------ one unit

def propose(module_dir: Path, lod: str, rec: dict | None, params: dict | None = None) -> dict:
    """{status: 'proposed' | 'skipped', reason, faces: {"<i>": {from, to, why}}, changed: counts, roles, sha, face_count} for one LOD.
    `rec` = the saved edits (paint_labels.read_edits) or None. Reads only."""
    import numpy as np
    import hem_rules
    import lips_reference
    red = module_dir / 'reduced'
    glb = red / f'lod_error_{lod}.glb'
    npz = red / f'lod_error_{lod}_colors.npz'
    if not glb.is_file():
        return {'status': 'skipped', 'reason': f'{glb.name} missing'}
    sha = paint_labels.sha256_of(glb)
    if rec is not None and 'error' in rec:
        return {'status': 'skipped', 'reason': f'the saved edits are {rec["error"]}'}
    if rec is not None and rec.get('source_sha256') != sha:
        return {'status': 'skipped', 'reason': 'the saved edits were painted on an older GLB (stale)'}
    if rec is not None and paint_labels.cut_ops(rec):
        return {'status': 'skipped', 'reason': 'the LOD has knife cuts (not handled by Clean hems yet)'}
    if not npz.is_file():
        return {'status': 'skipped', 'reason': f'{npz.name} missing'}
    v, f, mats = lips_reference.read_glb(glb)
    with np.load(npz, allow_pickle=False) as z:
        missing = [k for k in EVIDENCE if k not in z.files]
        if missing:
            return {'status': 'skipped', 'reason': 'no label evidence in the colours file (' + ', '.join(missing) + ')'}
        order = np.asarray(z['glb_face_order'], np.int64)
        if len(order) != len(f):
            return {'status': 'skipped', 'reason': f'the colours file has {len(order)} faces, the GLB {len(f)}'}
        share = np.asarray(z['face_role_vote_share'], float)[order]
        conf = np.asarray(z['face_confidence'], float)[order]
        source = np.asarray(z['face_label_source'], np.int64)[order]
        source_names = [str(s) for s in z['label_source_names']]
        part_names = None
        if 'body_part_glb_order' in z.files and 'body_part_names' in z.files:
            names = [str(n) for n in z['body_part_names']]
            bp = np.asarray(z['body_part_glb_order'], np.int64)
            if len(bp) == len(f):
                part_names = np.array([names[i] if 0 <= i < len(names) else '' for i in bp], dtype=object)
        off_body_mask = None
        if 'face_off_body_distance' in z.files and 'face_off_body_threshold' in z.files:
            od = np.asarray(z['face_off_body_distance'], float)[order]
            ot = np.asarray(z['face_off_body_threshold'], float)[order]
            if len(od) == len(f) and len(ot) == len(f):
                off_body_mask = (od > ot) & (od > -1e10)
    default = [str(m).split(':')[0] for m in mats]
    faces = dict((rec or {}).get('faces') or {})
    current = list(default)
    for key, role in faces.items():
        if key.isdigit() and int(key) < len(current):
            current[int(key)] = role
    # (a face the user painted `remove`, 2026-12-05, will not be in the built mesh: it counts as no garment here, and like every edited
    #  face it is frozen, so this pass never changes it and never writes that role)
    labels = np.array([0 if r in ('base', paint_labels.REMOVE) else 1 for r in current])
    frozen = np.zeros(len(f), bool)
    frozen[[int(k) for k in faces if k.isdigit() and int(k) < len(f)]] = True
    a, b = hem_rules.weld_pairs(v, f)
    fold = hem_rules.fold_angles(hem_rules.face_normals(v, f), a, b)
    p = hem_rules.params(params)
    p['enabled'] = True                                     # config.json `enabled` is about new reductions; this pass is the user's click
    new, why, counts = hem_rules.apply(labels, source, source_names, share, conf, part_names, module_dir.name, a, b, fold, frozen, p,
                                       off_body_mask=off_body_mask)
    changed = np.flatnonzero(new != labels)
    return {'status': 'proposed', 'reason': None, 'sha': sha, 'face_count': int(len(f)),
            'faces': {str(int(i)): {'from': current[i], 'to': 'base', 'why': str(why[i])} for i in changed},
            'changed': {k: int(v_) for k, v_ in counts.items()}}


def _save(root, set_name: str, unit: dict, lod: str, rec: dict | None, faces: dict, sha: str) -> dict:
    """paint_labels.save with the saved marks / lips kept and `faces` as the new face map."""
    body = {'id': f'set:{set_name}', 'race': unit['race'], 'module': unit['module'], 'lod': lod, 'job': unit['job'], 'source_sha256': sha,
            'base_updated_at': (rec or {}).get('updated_at'), 'faces': faces, 'marks': list((rec or {}).get('marks') or [])}
    if (rec or {}).get('lips'):
        body['lips'] = rec['lips']
    if (rec or {}).get('yellow_edges'):
        ye = rec['yellow_edges']
        kept = [i for i in (ye.get('faces') or []) if isinstance(i, int) and faces.get(str(i)) == 'tertiary']
        body['yellow_edges'] = {'strength': ye.get('strength'), 'faces': kept}
    return paint_labels.save(root, body)


def _module_dir(root, set_name: str, unit: dict) -> Path:
    return Path(root) / 'models' / (unit.get('model_set') or set_name) / unit['job'] / unit['race'] / unit['module']


def _set_info(root, data: dict) -> tuple[str, dict]:
    set_name = data.get('set') or (data.get('id', '')[4:] if str(data.get('id', '')).startswith('set:') else None)
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set is required')
    info = catalog.derive_one(Path(root), set_name)
    reason = blocked_reason(root, info)
    if reason:
        raise guard.LodLocked(f'Clean hems is not available: {reason}') if info and info.get('locked') else ValueError(f'Clean hems is not available: {reason}')
    return set_name, info


def _write_run(root, set_name: str, run: dict) -> None:
    folder = out_dir(root, set_name)
    stamp = run['at'].replace(':', '').replace('+', 'p')
    data = (json.dumps(run, indent=1) + '\n').encode()
    guard.write_atomic(folder / 'runs' / f'{stamp}.json', data)
    guard.write_atomic(folder / RUN_FILE, data)


# ------------------------------------------------------------------------------------------------------------------ endpoints

def run(root, data: dict, params: dict | None = None) -> dict:
    """op clean_hems: the pass over every unit of the set at its selected LOD (module doc). Returns {ok, totals, units, clean_hems}."""
    root = Path(root)
    with _LOCK:
        set_name, info = _set_info(root, data)
        at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        rows = []
        for unit in sorted(info.get('units') or [], key=lambda u: (u['race'], u['module'])):
            if unit.get('status') != 'reduced' or unit.get('module') not in MODULES or not unit.get('lod') or not unit.get('job'):
                continue
            lod = unit['lod']
            row = {'race': unit['race'], 'module': unit['module'], 'lod': lod, 'job': unit['job'], 'status': None, 'reason': None,
                   'changed': None, 'faces': {}, 'updated_before': None, 'updated_after': None}
            try:
                module_dir = _module_dir(root, set_name, unit)
                rec = paint_labels.read_edits(paint_labels.edits_path(module_dir, lod))
                prop = propose(module_dir, lod, rec, params)
                row['reason'] = prop.get('reason')
                if prop['status'] != 'proposed':
                    row['status'] = 'skipped'
                elif not prop['faces']:
                    row.update(status='unchanged', changed=prop['changed'])
                else:
                    faces = dict((rec or {}).get('faces') or {})
                    faces.update({k: x['to'] for k, x in prop['faces'].items()})
                    saved = _save(root, set_name, unit, lod, rec, faces, prop['sha'])
                    row.update(status='applied', changed=prop['changed'], faces=prop['faces'], updated_before=(rec or {}).get('updated_at'),
                               updated_after=saved['updated_at'])
            except guard.Conflict as exc:
                row.update(status='skipped', reason=f'not saved: {exc}')
            except Exception as exc:  # noqa: BLE001  (one unreadable unit is skipped with its reason; the others still run)
                row.update(status='skipped', reason=f'{type(exc).__name__}: {exc}')
            rows.append(row)
        totals = {'units': len(rows), 'applied': sum(r['status'] == 'applied' for r in rows), 'skipped': sum(r['status'] == 'skipped' for r in rows),
                  'faces': sum(len(r['faces']) for r in rows)}
        for key in ('anchor_foot', 'orphans', 'offbody_vetoed', 'riser_vetoed'):
            totals[key] = sum((r['changed'] or {}).get(key, 0) for r in rows if r['status'] == 'applied')
        import hem_rules
        record = {'version': hem_rules.VERSION, 'set': set_name, 'at': at, 'params': {**hem_rules.params(params), 'enabled': True},
                  'totals': totals, 'undone': None, 'units': rows}
        if rows:
            _write_run(root, set_name, record)
    catalog.invalidate()
    return {'ok': True, 'set': set_name, 'totals': totals, 'units': [{k: r[k] for k in ('race', 'module', 'lod', 'status', 'reason', 'changed')}
                                                                    for r in rows],
            'clean_hems': status(root, catalog.derive_one(root, set_name) or info)}


def undo(root, data: dict) -> dict:
    """op clean_hems_undo: remove the faces of the set's last run from the edits where they still have the role the pass gave them."""
    root = Path(root)
    with _LOCK:
        set_name, info = _set_info(root, data)
        record = read_run(root, set_name)
        if not record or record.get('undone') or not (record.get('totals') or {}).get('faces'):
            raise ValueError('nothing to undo: no Clean hems run with changes, or it was undone already')
        units = {(u['race'], u['module']): u for u in info.get('units') or []}
        out = []
        for row in record.get('units') or []:
            if row.get('status') != 'applied' or not row.get('faces'):
                continue
            res = {'race': row['race'], 'module': row['module'], 'lod': row['lod'], 'removed': 0, 'kept': 0, 'status': None, 'reason': None}
            unit = units.get((row['race'], row['module']))
            try:
                if unit is None or unit.get('job') != row['job']:
                    raise ValueError('the conversion changed since the run')
                module_dir = _module_dir(root, set_name, unit)
                rec = paint_labels.read_edits(paint_labels.edits_path(module_dir, row['lod']))
                if not rec or 'error' in rec:
                    raise ValueError('the edits file is gone or unreadable')
                faces = dict(rec.get('faces') or {})
                for key, change in row['faces'].items():
                    if faces.get(key) == change.get('to'):
                        del faces[key]
                        res['removed'] += 1
                    else:
                        res['kept'] += 1                 # painted again since: the paint stays
                if res['removed']:
                    _save(root, set_name, unit, row['lod'], rec, faces, rec.get('source_sha256'))
                res['status'] = 'undone'
            except guard.Conflict as exc:
                res.update(status='skipped', reason=f'not saved: {exc}')
            except (OSError, ValueError, KeyError, TypeError) as exc:
                res.update(status='skipped', reason=f'{type(exc).__name__}: {exc}')
            out.append(res)
        record['undone'] = {'at': datetime.now(timezone.utc).isoformat(timespec='milliseconds'), 'units': out,
                            'faces': sum(r['removed'] for r in out)}
        guard.write_atomic(out_dir(root, set_name) / RUN_FILE, (json.dumps(record, indent=1) + '\n').encode())
    catalog.invalidate()
    return {'ok': True, 'set': set_name, 'undone': record['undone'], 'clean_hems': status(root, catalog.derive_one(root, set_name) or info)}


if __name__ == '__main__':
    import sys
    _here = Path(__file__).resolve().parent
    for _p in (_here.parent, _here):
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
    if len(sys.argv) < 2:
        print('usage: clean_hems.py <set_name>', file=sys.stderr)
        sys.exit(2)
    res = run(_here.parents[2], {'set': sys.argv[1]})
    print(json.dumps({'ok': res.get('ok'), 'set': res.get('set'), 'totals': res.get('totals')}), flush=True)
