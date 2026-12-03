"""Face label edits of a reduced LOD, painted in the 3D modal (user request 2026-11-27).

    GET  /api/v2/label_edits?id=set:S&race=R&module=M&lod=0p2   -> roles, colours, triangle counts, the GLB sha256 and the saved edits
                                                                   (+ `mirror` / `mirror_info` of an outfit unit, see MIRROR below)
    POST /api/v2/label_edits {id, race, module, lod, job, source_sha256, base_updated_at, faces: {"<i>": role}, marks: [i, ...]}

Storage (read by the post-select flow through tools/tripo_pipeline/label_edits.py, which runs split / align / fit on the chosen LOD with
these labels; this module is named paint_labels so it does not shadow that one on sys.path):
`models/<model_set>/<job>/<race>/<module>/reduced/label_edits/lod_<lv>.json` =
    {"schema": 1, "lod": "0p2", "source_glb": "reduced/lod_error_0p2.glb", "source_sha256": "<sha256 of that GLB>", "face_count": <GLB triangles>,
     "roles": [ordered role names], "faces": {"<face index>": "<role>", ...}, "marks": [face indices], "updated_at": ISO (ms),
     "face_index": "glb_draw_order", "lips": [{"strength": 50, "applied": [i, ...], "rejected": [i, ...], "at": ISO}, ...]}
* `lips` (optional, only when the painter's Lips tool was applied; user request 2026-11-27) records the user's choices on the lip proposals so the
  rule can be tuned later: one entry per "Apply lips", in order, accumulated across saves. `applied` = faces that Apply lips set and that still
  have the role it gave them when saved (a face repainted by hand later drops out), `rejected` = faces of the proposal patches the user
  excluded (Shift+click) before applying, `strength` = the slider value (0..100). Readers of the edits (label_edits.py) ignore it.
* `faces` holds only the triangles whose role differs from the GLB's own; the value is the new role. `marks` are triangles flagged for a later
  review pass (just stored). `roles` = 'base' + the palette's garment roles (the `palette_garment_roles` of lod_error_<lv>_colors.npz).
* **Face index = position in the concatenation of the GLB's primitives in FILE order** (meshes[0] primitives 0..n, then meshes[1] ...),
  each primitive's triangles in index-buffer order (the contract of tools/tripo_pipeline/label_edits.py; the client maps three.js meshes back
  to (mesh, primitive) through GLTFLoader's parser associations, so scene order never matters). Roles per face come from the primitive's
  material name. It is NOT the row of the
  `_colors.npz` arrays: npz row = `glb_face_order[face index]` (reduce_model.py writes `glb_face_order` = the review-mesh row of every GLB
  triangle; e.g. `material_id[glb_face_order]` is the per-GLB-triangle role id). Checked on a real module: the GLB primitives are grouped by
  material and `material_id[glb_face_order]` is sorted and gives the same per-primitive counts. (Only valid when len(glb_face_order) equals the
  GLB's triangle count: the glTF exporter can drop degenerate triangles.)
* MIRROR (user 2026-11-29; tools/layers/outfit_mirror.py, tools/preview/web/mirror3d.js): an outfit unit can be shown and painted mirrored
  (its Mirror choice: the anatomical-left / right half plus its reflection, the hands from the right). Nothing about this file changes
  with it: the edits stay per ORIGINAL face of the GLB, both halves keep their own paint, and a stroke on a reflected copy paints its source
  face. GET returns `mirror` (the unit's saved choice {side, snap} | null) and `mirror_info` (what the client needs to cut the GLB the way
  the layer build does, or null for another kind / missing data): {normal, offset} = the model's sagittal plane in the GLB's own (glTF)
  coordinates (signed distance = p . normal - offset), `left_sign` (the sign of the anatomical left), `per_pct` (GLB units per 1 % of the
  model's height: the centre snap), `snap_default` / `snap_max` / `snap_step`, and `parts` = base64 of one byte per face: 1 hand.r,
  2 forearm_stretch.r, 3 hand.l, 4 forearm_stretch.l, 0 anything else (null without the colours npz / numpy: the hands then stay the chosen
  side's in the preview). The client takes the hands from the right by these codes (1 shown whole and reflected, 3 not shown, with Left;
  user 2026-11-29); 2 and 4 are no longer read.
* A write is refused (409) when the GLB changed since the client loaded it (sha256), when the file changed since the client read it
  (`base_updated_at`), when the conversion is not the displayed one, or when the set is approved (locked). The previous file is kept under
  `label_edits/history/` before every overwrite; the write itself is atomic.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct
import threading
import time

import catalog
import decisions
import guard
import serve

SCHEMA = 1
FACE_INDEX = 'glb_draw_order'
POST_LIMIT = 8 * 1024 * 1024
_LOCK = threading.Lock()
_SHA: dict[str, tuple[tuple, str]] = {}
# GET only (user 2026-12-02, the 3D dialog fetches every race of a set when it opens): the set's derivation (~5,600 stat calls over the
# jobs, 0.2 s idle and seconds when the disk is busy) is reused for READ_TTL seconds unless something was written through the app since
# (catalog.invalidate). A write (save) always derives fresh and refuses what changed; with catalog.STATE_TTL = 0 nothing is reused.
READ_TTL = 5.0
_READ: dict[tuple[str, str], tuple[float, int, dict | None]] = {}
_READ_LOCKS: dict[tuple[str, str], threading.Lock] = {}


class GlbChanged(guard.Conflict):
    """The GLB the edits were painted on is not the one on disk any more."""
    code = 'glb'


# ------------------------------------------------------------------------------------------------------------------ glb

def glb_json(path: Path) -> dict:
    with open(path, 'rb') as fh:
        head = fh.read(20)
        if len(head) < 20 or head[:4] != b'glTF':
            raise ValueError(f'{path.name} is not a GLB')
        size, kind = struct.unpack('<II', head[12:20])
        if kind != 0x4E4F534A:
            raise ValueError(f'{path.name}: first chunk is not JSON')
        return json.loads(fh.read(size))


def primitives(gltf: dict) -> list[dict]:
    """[{mesh, primitive, material, faces}] in FILE order: meshes[0..] and each mesh's primitives 0..n (the face index contract shared with
    tools/tripo_pipeline/label_edits.py / body_fit.Glb). Only triangle lists are accepted."""
    accessors, materials = gltf.get('accessors') or [], gltf.get('materials') or []
    out: list[dict] = []
    for m, mesh in enumerate(gltf.get('meshes') or []):
        for k, prim in enumerate(mesh.get('primitives') or []):
            if prim.get('mode', 4) != 4:
                raise ValueError('only triangle lists can be painted')
            count = accessors[prim['indices']]['count'] if 'indices' in prim else accessors[prim['attributes']['POSITION']]['count']
            mat = prim.get('material')
            name = (materials[mat].get('name') if isinstance(mat, int) and mat < len(materials) else None) or ''
            out.append({'mesh': m, 'primitive': k, 'material': name, 'faces': int(count) // 3})
    return out


def sha256_of(path: Path) -> str:
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _SHA.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _SHA[str(path)] = (key, digest)
    return digest


def _hex(rgb) -> str:
    return '#' + ''.join(f'{max(0, min(255, round(float(c) * 255))):02X}' for c in list(rgb)[:3])


def palette_of(reduced: Path, lod: str, gltf: dict) -> tuple[list[str], dict[str, str]]:
    """(assignable roles, {role: hex}): 'base' + the npz garment roles, else the GLB's material names (without 'uncertain')."""
    colors: dict[str, str] = {}
    for mat in gltf.get('materials') or []:
        factor = ((mat.get('pbrMetallicRoughness') or {}).get('baseColorFactor'))
        if mat.get('name') and isinstance(factor, list) and len(factor) >= 3:
            colors[mat['name']] = _hex(factor)       # linear factors; only a fallback (the npz hexes are the palette's sRGB swatches)
    npz = reduced / f'lod_error_{lod}_colors.npz'
    try:
        import numpy as np
        with np.load(npz, allow_pickle=False) as z:
            roles = ['base'] + [str(r) for r in z['palette_garment_roles']]
            hexes = [str(x) for x in z['palette_garment_hex']] if 'palette_garment_hex' in z.files else []
            base = _hex(z['material_palette_source_rgb'][0]) if 'material_palette_source_rgb' in z.files else None
        if base:
            colors['base'] = base
        for role, value in zip(roles[1:], hexes):
            colors[role] = value.upper()
        for mat in gltf.get('materials') or []:          # a role the GLB has but the npz palette does not list stays assignable
            name = mat.get('name')
            if name and name not in roles and name not in ('uncertain', 'unusable', 'body'):
                roles.append(name)
        return roles, colors
    except (OSError, KeyError, ValueError, ImportError):
        names = [m.get('name') for m in gltf.get('materials') or [] if m.get('name') and m.get('name') != 'uncertain']
        if 'base' in names:
            names.remove('base')
        return ['base'] + names, colors


# --------------------------------------------------------------------------------------------------------------- mirror

MIRROR_PARTS = {'hand.r': 1, 'forearm_stretch.r': 2, 'hand.l': 3, 'forearm_stretch.l': 4}


def mirror_info(module_dir: Path, lod: str, faces: int) -> dict | None:
    """What the 3D modal needs to show an OUTFIT unit mirrored the way the layer build cuts it (module doc, MIRROR); None when it cannot be
    worked out (another kind, no manifest, a rotated review frame without numpy). The plane is outfit_mirror.plane_review (the review space of
    reduced/manifest.json) taken back to the GLB: review x = scale * (blender(p) . inv(R)[:, 0] - origin_x), blender(x, y, z) = gl(x, -z, y)."""
    if module_dir.name != 'outfit':
        return None
    import builds
    builds.lb()                                                  # (puts tools/layers on sys.path)
    import outfit_mirror
    try:
        man = json.loads((module_dir / 'reduced' / 'manifest.json').read_text(encoding='utf-8-sig'))
        scale = float(man['normalization_scale'])
        origin = [float(v) for v in (man.get('normalization_origin_rotated') or [0, 0, 0])]
        rot = man.get('rotation_to_review') or [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
        if all(abs(float(rot[i][j]) - (1.0 if i == j else 0.0)) < 1e-9 for i in range(3) for j in range(3)):
            nb = [1.0, 0.0, 0.0]
        else:
            import numpy as np
            nb = [float(v) for v in np.linalg.inv(np.asarray(rot, float))[:, 0]]
        if not scale > 0:
            return None
        px, source = outfit_mirror.plane_review(man)
    except (OSError, ValueError, KeyError, TypeError, IndexError, ImportError):
        return None
    info = {'normal': [nb[0], nb[2], -nb[1]], 'offset': origin[0] + px / scale, 'per_pct': 0.02 / scale,
            'left_sign': outfit_mirror.left_sign_review(man), 'plane': source, 'snap_default': outfit_mirror.SNAP_DEFAULT,
            'snap_max': outfit_mirror.SNAP_MAX, 'snap_step': outfit_mirror.SNAP_STEP, 'parts': None}
    try:
        import numpy as np
        with np.load(module_dir / 'reduced' / f'lod_error_{lod}_colors.npz', allow_pickle=False) as z:
            order, names = np.asarray(z['body_part_glb_order'], np.int64), [str(n) for n in z['body_part_names']]
        if len(order) == faces:
            lut = np.array([MIRROR_PARTS.get(n, 0) for n in names] + [0], np.uint8)
            info['parts'] = base64.b64encode(lut[np.where((order >= 0) & (order < len(names)), order, len(names))].tobytes()).decode('ascii')
    except (OSError, KeyError, ValueError, ImportError):
        pass
    return info


# ---------------------------------------------------------------------------------------------------------------- units

def _unit(root: Path, data: dict, fresh: bool | str) -> tuple[dict, dict, Path, str]:
    """(set info, unit, module dir, lod) for {id: 'set:S', race, module, lod}; 404 for an unknown set / unit."""
    item_id = data.get('id')
    if not isinstance(item_id, str) or not item_id.startswith('set:'):
        raise ValueError('id must be a set id (set:<name>)')
    set_name = serve.safe_name(item_id.removeprefix('set:'))
    lod = data.get('lod')
    if lod not in decisions.ALL_LODS:
        raise ValueError('Invalid LOD')
    race, module = data.get('race'), data.get('module')
    if not isinstance(race, str) or not isinstance(module, str):
        raise ValueError('race and module are required')
    serve.safe_name(race)
    serve.safe_name(module)
    info = (_derive_read(root, set_name) if fresh == 'read' else catalog.derive_one(root, set_name) if fresh
            else catalog.derive_all(root)['sets'].get(set_name))
    if not info:
        raise catalog.NotFound(f'Unknown set {set_name}')
    if info.get('kind') == 'legacy':
        raise ValueError('a legacy batch has no reduced units')
    unit = next((u for u in info['units'] if u['race'] == race and u['module'] == module), None)
    if unit is None:
        raise catalog.NotFound(f'Unknown unit {race}/{module}')
    if unit['status'] != 'reduced':
        raise ValueError(f'{race}/{module} is {unit["status"]}, not reduced')
    module_dir = root / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module']
    if not guard_contained(module_dir, root / 'models'):
        raise ValueError('module path outside models/')
    return info, unit, module_dir, lod


def _derive_read(root: Path, set_name: str) -> dict | None:
    """catalog.derive_one for a GET, shared for READ_TTL seconds (see READ_TTL); concurrent GETs of one set wait for one derivation."""
    if not catalog.STATE_TTL > 0 or not READ_TTL > 0:
        return catalog.derive_one(root, set_name)
    key = (str(root), set_name)

    def hit() -> tuple[bool, dict | None]:
        entry = _READ.get(key)
        ok = entry is not None and entry[1] == catalog._GEN[0] and time.monotonic() - entry[0] < READ_TTL
        return ok, (entry[2] if ok else None)

    ok, info = hit()
    if ok:
        return info
    with _READ_LOCKS.setdefault(key, threading.Lock()):
        ok, info = hit()
        if ok:
            return info
        gen = catalog._GEN[0]
        info = catalog.derive_one(root, set_name)
        _READ[key] = (time.monotonic(), gen, info)
        return info


def guard_contained(path: Path, base: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(base.resolve(strict=True))
    except (ValueError, OSError):
        return False
    return True


def edits_path(module_dir: Path, lod: str) -> Path:
    return module_dir / 'reduced' / 'label_edits' / f'lod_{lod}.json'


def read_edits(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return {'error': f'unreadable: {exc}'}
    return value if isinstance(value, dict) else {'error': 'not an object'}


def summary(module_dir: Path) -> dict:
    """{lod: {faces, marks, updated_at}} of the saved edits of a module (for the 3D modal / item); unreadable files count as errors."""
    out = {}
    for lod in decisions.ALL_LODS:
        rec = read_edits(edits_path(module_dir, lod))
        if rec is None:
            continue
        if 'error' in rec:
            out[lod] = {'error': rec['error']}
            continue
        out[lod] = {'faces': len(rec.get('faces') or {}), 'marks': len(rec.get('marks') or []), 'updated_at': rec.get('updated_at'),
                    'source_sha256': rec.get('source_sha256')}
    return out


# ------------------------------------------------------------------------------------------------------------ endpoints

def get(root: Path, query: dict) -> dict:
    data = {k: (v[0] if isinstance(v, list) else v) for k, v in query.items()}
    info, unit, module_dir, lod = _unit(root, data, fresh='read')   # one set (~0.15 s; shared for READ_TTL s), not the whole catalog
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    if not glb.is_file():
        raise catalog.NotFound(f'{glb.name} missing')
    gltf = glb_json(glb)
    prims = primitives(gltf)
    roles, colors = palette_of(module_dir / 'reduced', lod, gltf)
    sha = sha256_of(glb)
    rec = read_edits(edits_path(module_dir, lod))
    stale = bool(rec and 'error' not in rec and rec.get('source_sha256') != sha)
    return {'ok': True, 'set': info['name'], 'race': unit['race'], 'module': unit['module'], 'job': unit['job'], 'lod': lod,
            'source_glb': f'reduced/{glb.name}', 'source_sha256': sha, 'faces': sum(p['faces'] for p in prims), 'primitives': prims,
            'roles': roles, 'colors': colors, 'locked': bool(info.get('locked')), 'face_index': FACE_INDEX,
            'mirror': unit.get('mirror'), 'mirror_info': mirror_info(module_dir, lod, sum(p['faces'] for p in prims)),
            'edits': rec, 'stale': stale, 'path': edits_path(module_dir, lod).relative_to(root).as_posix()}


def _faces(value: object, n: int, roles: list[str]) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError('faces must be an object {"<face index>": role}')
    out: dict[int, str] = {}
    for key, role in value.items():
        if not isinstance(key, str) or not key.isdigit() or (len(key) > 1 and key[0] == '0'):
            raise ValueError(f'bad face index {key!r}')
        i = int(key)
        if i >= n:
            raise ValueError(f'face index {i} out of range (the GLB has {n} triangles)')
        if role not in roles:
            raise ValueError(f'unknown role {role!r} (roles: {", ".join(roles)})')
        out[i] = role
    return {str(i): out[i] for i in sorted(out)}


def _marks(value: object, n: int) -> list[int]:
    if not isinstance(value, list):
        raise ValueError('marks must be a list of face indices')
    out = set()
    for i in value:
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < n:
            raise ValueError(f'bad mark {i!r} (the GLB has {n} triangles)')
        out.add(i)
    return sorted(out)


LIPS_LIMIT = 2000           # entries kept in one file


def _lips(value: object, n: int) -> list[dict] | None:
    """The optional `lips` record (see the module doc); None when absent / empty."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError('lips must be a list of {strength, applied, rejected, at}')
    if len(value) > LIPS_LIMIT:
        raise ValueError(f'lips: at most {LIPS_LIMIT} entries')
    out = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError('lips entries must be objects')
        strength = entry.get('strength')
        if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not 0 <= strength <= 100:
            raise ValueError(f'lips: bad strength {strength!r} (0..100)')
        clean = {'strength': strength}
        for key in ('applied', 'rejected'):
            faces = entry.get(key, [])
            if not isinstance(faces, list) or len(faces) > n:
                raise ValueError(f'lips: {key} must be a list of at most {n} face indices')
            seen = set()
            for i in faces:
                if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < n:
                    raise ValueError(f'lips: bad {key} face {i!r} (the GLB has {n} triangles)')
                seen.add(i)
            clean[key] = sorted(seen)
        at = entry.get('at')
        if at is not None:
            if not isinstance(at, str) or len(at) > 40:
                raise ValueError('lips: at must be an ISO time string')
            clean['at'] = at
        out.append(clean)
    return out or None


def save(root: Path, data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError('body must be an object')
    info, unit, module_dir, lod = _unit(root, data, fresh=True)
    if data.get('job') != unit['job']:
        raise guard.JobMismatch(f'{unit["race"]}/{unit["module"]}: the conversion changed ({data.get("job")!r} displayed, {unit["job"]!r} now); reload')
    if info.get('locked'):
        raise guard.LodLocked('the set is approved: send it back to 3D before editing its labels')
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    if not glb.is_file():
        raise catalog.NotFound(f'{glb.name} missing')
    gltf = glb_json(glb)
    n = sum(p['faces'] for p in primitives(gltf))
    roles, _colors = palette_of(module_dir / 'reduced', lod, gltf)
    if data.get('face_count') is not None and data.get('face_count') != n:
        raise GlbChanged(f'{glb.name} has {n} triangles, the edits were painted on {data.get("face_count")!r}; reload')
    faces = _faces(data.get('faces', {}), n, roles)
    marks = _marks(data.get('marks', []), n)
    lips = _lips(data.get('lips'), n)
    target = edits_path(module_dir, lod)
    with _LOCK:
        sha = sha256_of(glb)
        if data.get('source_sha256') != sha:
            raise GlbChanged(f'{glb.name} changed since it was loaded (sha256 {str(data.get("source_sha256"))[:12]} shown, {sha[:12]} now); reload')
        old = guard.read_bytes_or_none(target)
        old_rec = read_edits(target) if old is not None else None
        current = (old_rec or {}).get('updated_at') if old_rec and 'error' not in old_rec else None
        if old is not None and data.get('base_updated_at') != current:
            raise guard.Changed(f'the label edits were saved elsewhere since they were loaded ({current}); reload')
        if old is None and data.get('base_updated_at') not in (None, ''):
            raise guard.Changed('the label edits were removed since they were loaded; reload')
        stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')   # ms: two quick saves keep distinct stamps (the base check)
        if stamp == current:
            raise guard.Busy('saved twice in one millisecond; try again')
        rec = {'schema': SCHEMA, 'lod': lod, 'source_glb': f'reduced/{glb.name}', 'source_sha256': sha, 'face_count': n, 'roles': roles, 'faces': faces,
               'marks': marks, 'updated_at': stamp, 'face_index': FACE_INDEX}
        if lips:
            rec['lips'] = lips
        if old is not None:
            history = target.parent / 'history'
            safe_stamp = str(current or 'unknown').replace(':', '').replace('+', 'p')
            dest = history / f'lod_{lod}.{safe_stamp}.json'
            k = 1
            while dest.exists():
                dest = history / f'lod_{lod}.{safe_stamp}.{k}.json'
                k += 1
            guard.write_atomic(dest, old)
        guard.write_atomic(target, (json.dumps(rec, indent=1) + '\n').encode())
    catalog.invalidate()
    return {'ok': True, 'updated_at': stamp, 'faces': len(faces), 'marks': len(marks), 'lips': len(lips or []), 'source_sha256': sha,
            'path': target.relative_to(root).as_posix()}
