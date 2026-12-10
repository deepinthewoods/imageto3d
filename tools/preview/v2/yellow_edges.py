"""Yellow edges: set-wide apply for the 3D view's Yellow edges slider (user request 2026-12-09).

    POST /api/v2/queue {op: "yellow_edges", set: "<S>", strength: 0..100}

Spreads yellow (`tertiary`) onto narrow perpendicular-ish edge / bevel faces of `primary`, `secondary`, and `base`
(leaving `accent`, `remove`, and hand-painted edits untouched) across every reduced unit of the set at its currently
selected LOD, using the exact same `lips_reference.yellow_edge_pass` algorithm as the browser's live preview (`lips.js`).

* Non-destructive slider semantics: each unit's saved `label_edits/lod_<lv>.json` stores `yellow_edges: {strength, faces}`.
  Re-running with a lower strength (or `0`) cleanly reverts faces previously written by `yellow_edges` (where they still
  have role `tertiary`) without touching hand-painted faces, marks, lips, or knife cuts.
* Works on both uncut GLBs and knife-cut meshes (`paint_labels.effective_mesh`).
* Blocked on approved / locked sets and trashed sets.
"""
from __future__ import annotations

from pathlib import Path
import threading

import numpy as np

import catalog
import guard
import label_review_lane
import lips_reference
import paint_labels
import serve
import set_trash

MODULES = ('body_armor', 'right_gauntlet_boot', 'outfit')
NAME = serve.NAME
_LOCK = threading.Lock()


def blocked_reason(root, info: dict | None) -> str | None:
    if info and set_trash.is_trashed(root, info.get('name', '')):
        return 'the set is in the trash'
    reason = label_review_lane.blocked_reason(info)
    return reason.replace('no reduced unit to review', 'no reduced unit') if reason else None


def _module_dir(root: Path, set_name: str, unit: dict) -> Path:
    return root / 'models' / (unit.get('model_set') or set_name) / unit['job'] / unit['race'] / unit['module']


def _parse_strength(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('strength must be a number in 0..100')
    s = int(round(float(value)))
    if not 0 <= s <= 100:
        raise ValueError(f'strength must be in 0..100 (got {value!r})')
    return s


def _mesh_and_orig(glb: Path, sha: str, ops: list) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(v, f, orig_roles) of the GLB or its effective knife-cut mesh."""
    v0, f0, orig0 = lips_reference.read_glb(glb)
    if not ops:
        return v0, f0, orig0
    mesh = paint_labels.effective_mesh(glb, sha, ops)
    tri = np.asarray(mesh.tri, dtype=np.float64)        # (n, 3, 3)
    n = len(tri)
    v = tri.reshape(-1, 3)
    f = np.arange(n * 3, dtype=np.int64).reshape(n, 3)
    orig = orig0[np.asarray(mesh.parent, dtype=np.int64)]
    return v, f, orig


def compute_unit(module_dir: Path, lod: str, rec: dict | None, strength: int) -> dict:
    """Compute the new `faces` map and `yellow_edges` record for one unit + LOD. Reads only."""
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    if not glb.is_file():
        return {'status': 'skipped', 'reason': f'{glb.name} missing'}
    sha = paint_labels.sha256_of(glb)
    if rec is not None and 'error' in rec:
        return {'status': 'skipped', 'reason': f'the saved edits are {rec["error"]}'}
    if rec is not None and rec.get('source_sha256') != sha:
        return {'status': 'skipped', 'reason': 'the saved edits were painted on an older GLB (stale)'}

    gltf = paint_labels.glb_json(glb)
    roles, _colors = paint_labels.palette_of(module_dir / 'reduced', lod, gltf)
    if lips_reference.YELLOW_EDGE_TARGET not in roles:
        return {'status': 'skipped', 'reason': 'no yellow (tertiary) role in palette'}

    ops = paint_labels.cut_ops(rec) if rec else []
    v, f, orig = _mesh_and_orig(glb, sha, ops)
    n = len(f)

    old_faces = dict((rec or {}).get('faces') or {})
    old_ye = (rec or {}).get('yellow_edges') if isinstance((rec or {}).get('yellow_edges'), dict) else None
    prev_ye_set = {
        int(i) for i in ((old_ye or {}).get('faces') or [])
        if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n and old_faces.get(str(i)) == lips_reference.YELLOW_EDGE_TARGET
    }

    # Base edits = everything NOT owned by the previous yellow_edges run (hand edits, label review, Clean hems).
    base_faces = {k: role for k, role in old_faces.items() if not (k.isdigit() and int(k) in prev_ye_set)}
    base_labels = np.array(orig, dtype=object, copy=True)
    frozen = np.zeros(n, dtype=bool)
    for k, role in base_faces.items():
        if k.isdigit():
            idx = int(k)
            if 0 <= idx < n:
                base_labels[idx] = role
                frozen[idx] = True

    if strength > 0:
        P, S, L, area, h = lips_reference.prep(v, f)
        nrm = lips_reference.face_normals(v, f)
        _new_lab, changed = lips_reference.yellow_edge_pass(base_labels, P, S, L, area, h, strength, nrm=nrm, frozen=frozen)
    else:
        changed = []

    new_faces = dict(base_faces)
    applied: list[int] = []
    for idx in changed:
        if orig[idx] != lips_reference.YELLOW_EDGE_TARGET:
            new_faces[str(idx)] = lips_reference.YELLOW_EDGE_TARGET
            applied.append(int(idx))

    new_ye = {'strength': strength, 'faces': applied} if strength > 0 else None
    dirty = (new_faces != old_faces) or (new_ye != old_ye)
    return {
        'status': 'ready',
        'dirty': dirty,
        'sha': sha,
        'face_count': n,
        'ops': ops,
        'faces': new_faces,
        'yellow_edges': new_ye,
        'applied': len(applied),
    }


def apply_all(root, data: dict) -> dict:
    """POST /api/v2/queue {op: 'yellow_edges', set, strength}: apply the Yellow edges slider to every reduced unit of the set."""
    root = Path(root)
    strength = _parse_strength(data.get('strength'))
    set_name = data.get('set') or (data.get('id', '')[4:] if str(data.get('id', '')).startswith('set:') else None)
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set is required')

    with _LOCK:
        info = catalog.derive_one(root, set_name)
        reason = blocked_reason(root, info)
        if reason:
            raise (guard.LodLocked(f'Yellow edges is not available: {reason}')
                   if info and info.get('locked') else ValueError(f'Yellow edges is not available: {reason}'))

        rows = []
        for unit in sorted(info.get('units') or [], key=lambda u: (u['race'], u['module'])):
            if unit.get('status') != 'reduced' or unit.get('module') not in MODULES or not unit.get('lod') or not unit.get('job'):
                continue
            lod = unit['lod']
            row = {'race': unit['race'], 'module': unit['module'], 'lod': lod, 'job': unit['job'],
                   'status': None, 'reason': None, 'faces': 0}
            try:
                module_dir = _module_dir(root, set_name, unit)
                rec = paint_labels.read_edits(paint_labels.edits_path(module_dir, lod))
                prop = compute_unit(module_dir, lod, rec, strength)
                if prop['status'] != 'ready':
                    row.update(status='skipped', reason=prop.get('reason'))
                elif not prop['dirty']:
                    row.update(status='unchanged', faces=prop['applied'])
                else:
                    body = {
                        'id': f'set:{set_name}',
                        'race': unit['race'],
                        'module': unit['module'],
                        'lod': lod,
                        'job': unit['job'],
                        'source_sha256': prop['sha'],
                        'face_count': prop['face_count'],
                        'base_updated_at': (rec or {}).get('updated_at'),
                        'faces': prop['faces'],
                        'marks': list((rec or {}).get('marks') or []),
                        'yellow_edges': prop['yellow_edges'],
                        'cuts': prop['ops'],
                    }
                    if (rec or {}).get('lips'):
                        body['lips'] = rec['lips']
                    paint_labels.save(root, body, _resolved=(info, unit, module_dir, lod), _invalidate=False)
                    row.update(status='applied', faces=prop['applied'])
            except guard.Conflict as exc:
                row.update(status='skipped', reason=f'not saved: {exc}')
            except Exception as exc:  # noqa: BLE001
                row.update(status='skipped', reason=f'{type(exc).__name__}: {exc}')
            rows.append(row)

        totals = {
            'units': len(rows),
            'applied': sum(r['status'] == 'applied' for r in rows),
            'unchanged': sum(r['status'] == 'unchanged' for r in rows),
            'skipped': sum(r['status'] == 'skipped' for r in rows),
            'faces': sum(r['faces'] for r in rows if r['status'] in ('applied', 'unchanged')),
        }
    catalog.invalidate()
    return {'ok': True, 'set': set_name, 'strength': strength, 'totals': totals, 'units': rows}
