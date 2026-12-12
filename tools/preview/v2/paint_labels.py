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
* KNIFE CUTS (user request 2026-12-04; tools/tripo_pipeline/mesh_cuts.py is the one implementation, label_edits.py has the file contract):
  the painter's Knife adds edges across faces so a colour border can follow the line the user wants. The cut ops are saved in the SAME
  file: `"schema": 2`, `"cuts": {"version": 2, "ops": [{"a": <end>, "b": <end>, "normal"}, ...], "faces": <effective triangles>,
  "mesh_sha256"}` (an <end> is a vertex `{"face", "corner"}` or a point on an edge `{"face", "edge", "t"}`: never inside a triangle, user
  2026-12-04; ops of version 1, `{"face", "bary"}`, are still applied as they were), `"source_face_count"` (the GLB's triangles) and `"face_count"` = the EFFECTIVE count; `faces` / `marks` / `lips`
  then index the effective mesh (the first piece of a cut face keeps its index, the others are appended; a piece's own role is its parent's).
  A file without cuts is the schema 1 file above, byte for byte the old contract. The LOD GLB is never rewritten.
    POST /api/v2/cut_mesh {id, race, module, lod, job?, source_sha256?, cuts: [ops]}  -> the effective mesh of those ops, nothing is written
      (allowed on a read-only server): {faces, source_faces, mesh_sha256, version, parent / origin (base64 int32 per face: the GLB face, the
      face it was split from), edge_flags (base64 uint8, bit k = edge k -> k+1 was made by a cut), positions (base64 float32, faces x 9, the
      GLB's world coordinates)}. A cut that cannot be made is a 400 with the reason.
    POST /api/v2/label_edits with `cuts: [ops]` saves them with the edits (`[]` removes them); the face indices are checked against the
      effective mesh. A save WITHOUT the `cuts` key on a file that has cuts (painted on the current GLB) is refused (409 `cuts`): a writer that
      addresses the GLB's own faces (the label review scripts) can neither wipe the cuts nor mis-index the paint.
    GET returns `faces` / `primitives` of the GLB as before, plus `effective_faces` and `knife` = {version, available, reason}.
* REMOVE (user request 2026-12-05; tools/tripo_pipeline/mesh_remove.py is the one implementation, label_edits.py has the contract): the
  pseudo-role `remove` (REMOVE) may be painted on any face like a role (`"faces": {"<i>": "remove"}`, cut meshes included). It is not a
  material and not in `roles` (the assignable palette roles every automatic writer picks from: the label review, Clean hems and the lips never
  propose it); GET names it as `remove_role` and gives its swatch in `colors`. The painted faces are deleted from the unit's mesh in the
  post-select shadow and every hole is closed there; the LOD GLB is never rewritten and the painter only hides them ("Hide removed").
* REGIONS (user request 2026-12-11; tools/preview/web/multipaint.js): GET also returns `regions` (see `regions()` below): where the body
  regions of this LOD are (pivot, framing box and radius per region, the anatomical right), for the Multi-paint view's region keys; from
  the LOD's own body parts, else a sibling LOD's (`source_lod`), else the base's landmarks (`source: "landmarks"`); null when unknown.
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
SCHEMA_CUTS = 2             # a file with knife cuts (tools/tripo_pipeline/label_edits.SCHEMA_CUTS)
REMOVE = 'remove'           # the pseudo-role of faces to delete from the mesh (tools/tripo_pipeline/label_edits.REMOVE): the user's paint only
REMOVE_HEX = '#2B2B2B'      # its swatch: dark grey, clearly not a garment colour
CUT_CACHE_SIZE = 24         # effective meshes kept (every commit of the painter asks for the ops so far + one)
_CUT_LOCK = threading.Lock()
_CUT_CACHE: dict[tuple[str, str], object] = {}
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


class CutsPresent(guard.Conflict):
    """The saved edits have knife cuts (their face numbers are the effective mesh's) and the write does not say which cuts it was made on."""
    code = 'cuts'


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


# ---------------------------------------------------------------------------------------------------------------- knife

def cut_ops(rec: object) -> list:
    """The knife cut ops of an edits record ([] without)."""
    cuts = rec.get('cuts') if isinstance(rec, dict) else None
    ops = cuts.get('ops') if isinstance(cuts, dict) else None
    return ops if isinstance(ops, list) else []


def traversal_order(gltf: dict) -> list[tuple[int, int]]:
    """(mesh, primitive) in the order body_fit.Glb numbers the faces (scene nodes depth first): the pipeline's readers of the edits."""
    nodes = gltf.get('nodes') or []
    scenes = gltf.get('scenes') or []
    roots = scenes[gltf.get('scene', 0)].get('nodes', []) if scenes else list(range(len(nodes)))
    out: list[tuple[int, int]] = []

    def visit(i: int, depth: int) -> None:
        node = nodes[i]
        if 'mesh' in node:
            out.extend((node['mesh'], k) for k in range(len(gltf['meshes'][node['mesh']].get('primitives') or [])))
        if depth < 64:
            for child in node.get('children', []):
                visit(child, depth + 1)
    for r in roots:
        visit(r, 0)
    return out


def knife_info(gltf: dict, prims: list[dict]) -> dict:
    """{version, available, reason}: the Knife needs the pipeline's mesh code (numpy) and a GLB whose FILE order is the order the pipeline
    reads it in (always so for the reduction's one-mesh LODs)."""
    try:
        import mesh_cuts
        version = mesh_cuts.VERSION
    except ImportError as exc:
        return {'version': None, 'available': False, 'reason': f'the cut code is not available ({exc})'}
    try:
        same = traversal_order(gltf) == [(p['mesh'], p['primitive']) for p in prims]
    except (KeyError, IndexError, TypeError, AttributeError):
        same = False
    return {'version': version, 'available': same, 'reason': None if same else 'the GLB has several nodes / meshes in another order than its file'}


def effective_mesh(glb: Path, sha: str, ops: object):
    """The mesh_cuts.CutMesh of `glb` (sha256 `sha`) after `ops`, cached; the ops before the last one are usually cached already (the painter
    adds one cut at a time), so a commit applies one op. mesh_cuts.CutError (a ValueError: 400) names the op that cannot be applied."""
    import mesh_cuts
    ops = mesh_cuts.clean_ops(ops)

    def key_of(count: int) -> tuple[str, str]:
        text = json.dumps(ops[:count], sort_keys=True, separators=(',', ':'))
        return sha, hashlib.sha256(text.encode()).hexdigest()

    def cached(key):
        with _CUT_LOCK:
            hit = _CUT_CACHE.pop(key, None)
            if hit is not None:
                _CUT_CACHE[key] = hit                              # (most recently used last)
            return hit

    def keep(key, mesh) -> None:
        with _CUT_LOCK:
            _CUT_CACHE[key] = mesh
            while len(_CUT_CACHE) > CUT_CACHE_SIZE:
                _CUT_CACHE.pop(next(iter(_CUT_CACHE)))

    mesh = cached(key_of(len(ops)))
    if mesh is not None:
        return mesh
    start = len(ops)
    while start > 0 and mesh is None:
        start -= 1
        mesh = cached(key_of(start))
    if mesh is None:
        import body_fit
        import label_edits as pipeline_edits
        tri, _normals = pipeline_edits.glb_triangles(body_fit.Glb(glb))
        mesh = mesh_cuts.CutMesh(tri)
        keep(key_of(0), mesh)
        start = 0
    for k in range(start, len(ops)):
        mesh = mesh.copy()                                         # cached meshes are never changed
        try:
            mesh.cut(ops[k])
        except mesh_cuts.CutError as error:
            raise mesh_cuts.CutError(f'cut {k + 1}: {error}') from None
        keep(key_of(k + 1), mesh)
    return mesh


def _b64(array, dtype: str) -> str:
    import numpy as np
    return base64.b64encode(np.ascontiguousarray(array, dtype).tobytes()).decode('ascii')


def cut_mesh(root: Path, data: object) -> dict:
    """POST /api/v2/cut_mesh: the effective mesh of the unit's LOD after `cuts` (module doc, KNIFE CUTS). Computes only; nothing is written."""
    if not isinstance(data, dict):
        raise ValueError('body must be an object')
    _info, unit, module_dir, lod = _unit(root, data, fresh='read')
    if data.get('job') not in (None, unit['job']):
        raise guard.JobMismatch(f'{unit["race"]}/{unit["module"]}: the conversion changed ({data.get("job")!r} displayed, {unit["job"]!r} now); reload')
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    if not glb.is_file():
        raise catalog.NotFound(f'{glb.name} missing')
    sha = sha256_of(glb)
    if data.get('source_sha256') not in (None, sha):
        raise GlbChanged(f'{glb.name} changed since it was loaded (sha256 {str(data.get("source_sha256"))[:12]} shown, {sha[:12]} now); reload')
    gltf = glb_json(glb)
    knife = knife_info(gltf, primitives(gltf))
    if not knife['available']:
        raise ValueError(f'this LOD cannot be cut: {knife["reason"]}')
    import mesh_cuts
    mesh = effective_mesh(glb, sha, data.get('cuts'))
    return {'ok': True, 'version': mesh_cuts.VERSION, 'source_sha256': sha, 'source_faces': int(mesh.n0), 'faces': int(len(mesh.F)), 'cuts': int(mesh.ops),
            'mesh_sha256': mesh.sha256(), 'parent': _b64(mesh.parent, '<i4'), 'origin': _b64(mesh.origin, '<i4'),
            'edge_flags': _b64(mesh.edge_flags(), 'u1'), 'positions': _b64(mesh.tri, '<f4')}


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


# -------------------------------------------------------------------------------------------------------------- regions

# Multi-paint (user request 2026-12-11; tools/preview/web/multipaint.js, DESIGN_PHASE3.md section W): where the body regions of a LOD are,
# so six panes can jump to "the right wrist" of six different models at once. Worked out here, on the GLB's own triangles (the painter's
# scene coordinates: label_edits.glb_triangles, the positions POST /api/v2/cut_mesh sends) and the per-GLB-face body parts of the colours npz.
REGION_CACHE_SIZE = 512
_REGION_LOCK = threading.Lock()
_REGION_CACHE: dict[str, tuple[tuple, tuple]] = {}
REGION_MIN_FACES = 3        # a part with fewer faces is not there (a stray face of the transfer)
REGION_KEYS = ('neck', 'upper_arm_r', 'wrist_r', 'upper_arm_l', 'wrist_l', 'foot_r', 'leg_r', 'foot_l', 'leg_l', 'pelvis', 'whole')


def _entry(centre, radius, pts, height: float, must=()) -> dict:
    """One region: the pivot `center`, a framing `radius` and `box` = [[lo], [hi]], the extent of the points to frame (1 .. 99 %, the pivot
    included): the client fits what the box looks like from its view direction into the pane."""
    import numpy as np
    centre = np.asarray(centre, float)
    radius = min(max(float(radius), height * 0.04), height * 0.75)
    if len(pts) >= 3:
        lo, hi = np.percentile(pts, [1, 99], axis=0)
        lo, hi = np.minimum(lo, centre), np.maximum(hi, centre)
    else:
        lo, hi = centre - radius, centre + radius
    for point in must:
        lo, hi = np.minimum(lo, point), np.maximum(hi, point)
    r6 = lambda v: [round(float(x), 6) for x in v]  # noqa: E731
    return {'center': r6(centre), 'radius': round(radius, 6), 'box': [r6(lo), r6(hi)]}


def _regions(tri, order, names: list[str]) -> dict | None:
    """The regions of triangles `tri` (n, 3, 3) whose body part is `names[order[i]]` (module doc of `regions`)."""
    import numpy as np
    if not len(tri):
        return None
    index = {n: i for i, n in enumerate(names)}
    allv = tri.reshape(-1, 3)
    lo, hi = allv.min(0), allv.max(0)
    height = float(hi[1] - lo[1]) or 1.0
    up = np.array([0.0, 1.0, 0.0])
    none = np.zeros((0, 3))

    def verts(*parts):
        ids = [index[p] for p in parts if p in index]
        mask = np.isin(order, ids) if ids else np.zeros(len(order), bool)
        return tri[mask].reshape(-1, 3) if int(mask.sum()) >= REGION_MIN_FACES else none

    def box_centre(pts):                                   # robust: the middle of the 4 .. 96 % box, not a centroid (uneven face sizes)
        a, b = np.percentile(pts, [4, 96], axis=0)
        return (a + b) / 2

    def reach(pts, centre, pct=96):                        # how far the points go from `centre` (a few stray vertices ignored)
        return float(np.percentile(np.linalg.norm(pts - centre, axis=1), pct)) if len(pts) else 0.0

    def within(pts, centre, dist):
        """The part of a neighbouring part to frame with a region: its points at most `dist` from `centre`, and the point `dist` along
        the way to its middle (a low-poly limb may have no vertex that near), never further than the part goes."""
        if not len(pts):
            return pts
        away = np.linalg.norm(pts - centre, axis=1)
        mid = box_centre(pts) - centre
        length = float(np.linalg.norm(mid))
        step = centre + mid / length * min(dist, float(away.max())) if length > 1e-9 else centre
        must.append(step)                                  # (always inside the box, whatever the percentiles cut)
        return pts[away <= dist]

    def border(a, b):
        """The vertices faces of part set `a` share with faces of part set `b` (welded by position), else the tenth of a's vertices
        nearest to b's box centre; None when either is missing."""
        va, vb = verts(*a), verts(*b)
        if not len(va) or not len(vb):
            return None
        eps = height * 1e-5
        keys = {tuple(k) for k in np.round(vb / eps).astype(np.int64).tolist()}
        shared = np.array([tuple(k) in keys for k in np.round(va / eps).astype(np.int64).tolist()])
        if int(shared.sum()) >= 2:
            return va[shared]
        d = np.linalg.norm(va - box_centre(vb), axis=1)
        return va[np.argsort(d)[:max(3, len(va) // 10)]]

    must: list = []                                        # points the next entry's box has to hold (within)

    def entry(centre, radius, pts):
        made = _entry(centre, radius, pts, height, must)
        must.clear()
        return made

    out: dict[str, dict] = {}
    # anatomical right: from the data (the centroid of every *.r part that has an *.l twin, minus the twins'), never a fixed world axis
    rs, ls = [], []
    for name in names:
        if name.endswith('.r') and name[:-2] + '.l' in index:
            a, b = verts(name), verts(name[:-2] + '.l')
            if len(a) and len(b):
                rs.append(box_centre(a))
                ls.append(box_centre(b))
    right = None
    if rs:
        d = np.mean(rs, axis=0) - np.mean(ls, axis=0)
        d = d - up * float(d @ up)
        if float(np.linalg.norm(d)) > height * 1e-3:
            right = d / np.linalg.norm(d)
    right_source = 'parts'
    if right is None:
        right, right_source = np.array([-1.0, 0.0, 0.0]), 'default'    # the reduction's facing: front +z, so the right is -x

    neck, head = verts('neck.x'), verts('head.x')
    if len(neck):
        c = box_centre(neck)
        low_head = head[head[:, 1] <= np.median(head[:, 1])] if len(head) else head     # neck + the lower half of the head
        out['neck'] = entry(c, max(reach(neck, c), reach(low_head, c)) * 1.05, np.concatenate([neck, low_head]))
    elif len(head):
        edge = border(('head.x',), ('spine_01.x', 'shoulder.l', 'shoulder.r'))
        c = box_centre(edge) if edge is not None else np.array([box_centre(head)[0], np.percentile(head[:, 1], 4), box_centre(head)[2]])
        out['neck'] = entry(c, reach(head, c, 50) * 1.05, head[head[:, 1] <= np.median(head[:, 1])])
    for side in ('r', 'l'):
        arm = verts(f'arm_stretch.{side}')
        if len(arm):
            c = box_centre(arm)
            own = reach(arm, c)
            join = verts(f'arm_stretch.{side}', f'shoulder.{side}')          # with the shoulder join, but never the whole torso
            r = min(reach(join, c), own * 1.5) * 1.1
            out[f'upper_arm_{side}'] = entry(c, r, np.concatenate([arm, within(join, c, own * 1.5)]))
        hand = verts(f'hand.{side}')
        if len(hand):
            edge = border((f'hand.{side}',), (f'forearm_stretch.{side}',))
            c = box_centre(edge) if edge is not None else box_centre(hand)
            # the hand and the same length of forearm: a ball of the hand's own reach about the wrist
            r = reach(hand, c)
            out[f'wrist_{side}'] = entry(c, r * 1.15, np.concatenate([hand, within(verts(f'forearm_stretch.{side}'), c, r)]))
        foot = verts(f'foot.{side}')
        if len(foot):
            c = box_centre(foot)
            out[f'foot_{side}'] = entry(c, reach(foot, c) * 1.2, foot)
        shin, thigh, cop = verts(f'leg_stretch.{side}'), verts(f'thigh_stretch.{side}'), verts(f'knee_cop.{side}')
        if len(shin) or len(thigh):
            if len(cop):
                c = box_centre(cop)
            else:
                edge = border((f'leg_stretch.{side}',), (f'thigh_stretch.{side}',))
                if edge is not None:
                    c = box_centre(edge)
                elif len(shin):                             # no thigh: the top of the shin
                    c = box_centre(shin)
                    c[1] = np.percentile(shin[:, 1], 96)
                else:                                       # no shin: the bottom of the thigh
                    c = box_centre(thigh)
                    c[1] = np.percentile(thigh[:, 1], 4)
            # ankle .. mid-thigh: the shin's reach below the knee (the same distance up the thigh), else half the thigh's
            r = reach(shin, c) if len(shin) else reach(thigh, c) * 0.5
            out[f'leg_{side}'] = entry(c, r * 1.08, np.concatenate([shin, cop, within(thigh, c, r)]))
    root = verts('root.x')
    if len(root):
        a, b = np.percentile(root, [4, 96], axis=0)
        c = (a + b) / 2
        c[1] = a[1] + (b[1] - a[1]) * 0.3                   # towards the crotch: the view is from below
        out['pelvis'] = entry(c, reach(root, c, 90), root)
    out['whole'] = _whole(lo, hi)
    return {'right': [round(float(v), 6) for v in right], 'right_source': right_source, 'up': [0.0, 1.0, 0.0],
            'height': round(height, 6), 'source': 'parts', 'keys': out}


def _whole(lo, hi) -> dict:
    """The whole model's region (the painter's own "frame all": the box and its bounding sphere)."""
    import numpy as np
    r6 = lambda v: [round(float(x), 6) for x in v]  # noqa: E731
    return {'center': r6((lo + hi) / 2), 'radius': round(float(np.linalg.norm(hi - lo) / 2), 6), 'box': [r6(lo), r6(hi)]}


def _landmark_regions(landmarks: dict, lo, hi) -> dict | None:
    """The geometric estimate (regions `source: "landmarks"`): the T-pose landmarks of base_views/<race>/regions.json (normalised frame:
    bbox centre X / Y, feet Z = 0, height 2, anatomical left = +X, front = -Y) put on a GLB whose box is lo .. hi, assuming the reduction's
    frame (up +y, front +z, so the anatomical right is -x): GLB = (cx + s X, lo.y + s Z, cz - s Y) with s = height / 2. Only as good as the
    garment leaves the body's box alone. A base without legs (the gnome: ankle at the ground, knee just above it) gets no leg / foot keys."""
    import numpy as np
    try:
        band = [float(v) for v in landmarks['arm_band_z']]
        wrist, elbow, shoulder = (float(landmarks[k]) for k in ('wrist_x', 'elbow_x', 'shoulder_x'))
        neck, crotch, knee, ankle = (float(landmarks[k]) for k in ('neck_z', 'crotch_z', 'knee_z', 'ankle_z'))
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    height = float(hi[1] - lo[1]) or 1.0
    s = height / 2
    cx, cz = (lo[0] + hi[0]) / 2, (lo[2] + hi[2]) / 2
    to_glb = lambda x, y, z: np.array([cx + s * x, lo[1] + s * z, cz - s * y])  # noqa: E731

    def entry(centre, a, b):                               # a, b: opposite corners of the framed box (normalised)
        pa, pb = to_glb(*a), to_glb(*b)
        c = to_glb(*centre)
        corners = np.array([[x, y, z] for x in (pa[0], pb[0]) for y in (pa[1], pb[1]) for z in (pa[2], pb[2])])
        e = _entry(c, float(np.max(np.linalg.norm(corners - c, axis=1))), np.zeros((0, 3)), height)
        blo, bhi = np.minimum(np.minimum(pa, pb), c), np.maximum(np.maximum(pa, pb), c)
        e['box'] = [[round(float(v), 6) for v in blo], [round(float(v), 6) for v in bhi]]
        return e

    out: dict[str, dict] = {}
    head = max(2.0 - neck, 0.1)
    out['neck'] = entry((0, 0, neck), (-0.45 * head, -0.45 * head, neck - 0.25 * head), (0.45 * head, 0.45 * head, neck + 0.5 * head))
    arm_z, arm_h = (band[0] + band[1]) / 2, max(abs(band[1] - band[0]), 0.08)
    reach_x = max(abs(lo[0] - cx), abs(hi[0] - cx)) / s                            # how far the model goes sideways
    hand = min(max(reach_x - wrist, 0.12), 0.35)
    legs = ankle > 0.03 and knee - ankle > 0.12
    leg_x, foot_x, shin = 1.0 * shoulder, 1.3 * shoulder, knee - ankle      # (no landmark says where the legs are sideways: wide boxes)
    for side, sx in (('r', -1.0), ('l', 1.0)):
        out[f'upper_arm_{side}'] = entry((sx * (shoulder + elbow) / 2, 0, arm_z), (sx * (shoulder - 0.08), -arm_h, band[0] - 0.08), (sx * elbow, arm_h, band[1] + 0.08))
        out[f'wrist_{side}'] = entry((sx * wrist, 0, arm_z), (sx * (wrist - hand), -arm_h, arm_z - arm_h), (sx * (wrist + hand), arm_h, arm_z + arm_h))
        if legs:
            out[f'foot_{side}'] = entry((sx * foot_x, -0.04, ankle / 2), (sx * foot_x - 0.2, -0.28, 0.0), (sx * foot_x + 0.2, 0.16, ankle * 1.4))
            out[f'leg_{side}'] = entry((sx * leg_x, 0, knee), (sx * leg_x - 0.2, -0.17, ankle), (sx * leg_x + 0.2, 0.17, knee + shin))
    out['pelvis'] = entry((0, 0, crotch + 0.05), (-1.3 * shoulder, -0.22, crotch - 0.1), (1.3 * shoulder, 0.22, crotch + 0.3))
    out['whole'] = _whole(lo, hi)
    return {'right': [-1.0, 0.0, 0.0], 'right_source': 'default', 'up': [0.0, 1.0, 0.0], 'height': round(height, 6),
            'source': 'landmarks', 'keys': out}


def _lod_regions(module_dir: Path, lod: str) -> tuple[dict | None, tuple | None]:
    """(the regions of this LOD from ITS OWN body parts | None, its box (lo, hi) | None), cached per (GLB, npz) file stamp. None regions:
    no colours npz / no parts in it / the npz is not this GLB's (the glTF exporter dropped degenerate triangles: about 6 % of the LODs)."""
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    npz = module_dir / 'reduced' / f'lod_error_{lod}_colors.npz'
    try:
        a = glb.stat()
    except OSError:
        return None, None
    try:
        b = npz.stat()
        stamp = (a.st_mtime_ns, a.st_size, b.st_mtime_ns, b.st_size)
    except OSError:
        stamp = (a.st_mtime_ns, a.st_size, None, None)
    with _REGION_LOCK:
        hit = _REGION_CACHE.get(str(glb))
        if hit and hit[0] == stamp:
            return hit[1]
    out, box = None, None
    try:
        import numpy as np
        import body_fit
        import label_edits as pipeline_edits
        tri, _normals = pipeline_edits.glb_triangles(body_fit.Glb(glb))
        tri = np.asarray(tri, np.float64)
        if len(tri):
            flat = tri.reshape(-1, 3)
            box = (flat.min(0), flat.max(0))
            with np.load(npz, allow_pickle=False) as z:
                order, names = np.asarray(z['body_part_glb_order'], np.int64), [str(n) for n in z['body_part_names']]
            if len(order) == len(tri):
                out = _regions(tri, order, names)
    except Exception:  # noqa: BLE001  (display data only: the painter works without it)
        out = None
    with _REGION_LOCK:
        _REGION_CACHE[str(glb)] = (stamp, (out, box))
        while len(_REGION_CACHE) > REGION_CACHE_SIZE:
            _REGION_CACHE.pop(next(iter(_REGION_CACHE)))
    return out, box


def sibling_lods(lod: str) -> list[str]:
    """The other LOD ids in the order their regions stand in for `lod`'s: the standard levels by nearness of density (0p4 -> 0p2, 0p1),
    then the colour levels the same way (the denser one first when two are as near)."""
    import math
    density = lambda lv: float(lv.rstrip('c').replace('p', '.'))  # noqa: E731
    try:
        mine = math.log(density(lod))
        others = [lv for lv in decisions.ALL_LODS if lv != lod]
        return sorted(others, key=lambda lv: (lv.endswith('c'), round(abs(math.log(density(lv)) - mine), 6), -density(lv)))
    except ValueError:
        return []


def regions(module_dir: Path, lod: str, faces: int | None = None, root: Path | None = None) -> dict | None:
    """Body regions of a LOD for the Multi-paint view's region keys (user request 2026-12-11), in the GLB's world (glTF) coordinates = the
    painter's scene: {right (unit vector towards the anatomical right, horizontal), right_source ('parts' | 'default'), up, height,
    source ('parts' | 'landmarks'), source_lod, keys: {<region>: {center [x, y, z] (the pivot), radius (a ball about it that frames the
    region), box [[lo], [hi]] (the extent to frame)}}} with the regions of REGION_KEYS the model has (a gnome has no legs: no foot_* /
    leg_*; `whole` is always there). Regions are only points in space and every LOD of a unit is the same source mesh in the same frame, so:
    1. the LOD's own body parts (`body_part_glb_order` of its colours npz, per GLB triangle, so knife cuts change nothing): source_lod = lod;
    2. its npz is not this GLB's (face count; `faces` = the caller's count of the GLB): the first sibling LOD of the unit (sibling_lods)
       whose own parts are usable: source_lod = that level, `whole` stays this LOD's own box;
    3. no sibling either: the estimate from the base's landmarks (`root`/base_views/<race>/regions.json; _landmark_regions),
       source = 'landmarks', source_lod = None.
    None when nothing can be worked out (no GLB, no numpy / pipeline GLB reader, no landmarks)."""
    own, box = _lod_regions(module_dir, lod)
    if box is None:
        return None
    if own is not None and faces is not None and not _faces_match(module_dir, lod, faces):
        own = None
    if own is not None:
        return {**own, 'source_lod': lod}
    for other in sibling_lods(lod):
        found, _box = _lod_regions(module_dir, other)
        if found is not None:
            return {**found, 'keys': {**found['keys'], 'whole': _whole(*box)}, 'source_lod': other}
    race = module_dir.parent.name
    base = (root if root is not None else module_dir.parents[4]) / 'base_views' / race / 'regions.json'
    try:
        landmarks = json.loads(base.read_text(encoding='utf-8-sig'))['landmarks']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    out = _landmark_regions(landmarks, *box) if isinstance(landmarks, dict) else None
    return {**out, 'source_lod': None} if out else None


def _faces_match(module_dir: Path, lod: str, faces: int) -> bool:
    """Does the GLB of this LOD have `faces` triangles (the count the caller read)? A mismatch means the files changed under the cache."""
    try:
        return sum(p['faces'] for p in primitives(glb_json(module_dir / 'reduced' / f'lod_error_{lod}.glb'))) == faces
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return False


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
        entry = {'faces': len(rec.get('faces') or {}), 'marks': len(rec.get('marks') or []), 'updated_at': rec.get('updated_at'),
                 'source_sha256': rec.get('source_sha256'), 'cuts': len(cut_ops(rec))}
        ye = rec.get('yellow_edges')
        if isinstance(ye, dict) and isinstance(ye.get('strength'), (int, float)) and not isinstance(ye.get('strength'), bool):
            entry['yellow_edges'] = int(round(ye['strength']))
        out[lod] = entry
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
    faces = sum(p['faces'] for p in prims)
    cuts = rec.get('cuts') if rec and 'error' not in rec and not stale and cut_ops(rec) else None
    effective = cuts.get('faces') if isinstance(cuts, dict) and isinstance(cuts.get('faces'), int) else faces
    return {'ok': True, 'set': info['name'], 'race': unit['race'], 'module': unit['module'], 'job': unit['job'], 'lod': lod,
            'source_glb': f'reduced/{glb.name}', 'source_sha256': sha, 'faces': faces, 'primitives': prims,
            'effective_faces': effective, 'knife': knife_info(gltf, prims),
            'roles': roles, 'colors': {**colors, REMOVE: REMOVE_HEX}, 'remove_role': REMOVE, 'locked': bool(info.get('locked')),
            'face_index': FACE_INDEX,
            'mirror': unit.get('mirror'), 'mirror_info': mirror_info(module_dir, lod, sum(p['faces'] for p in prims)),
            'regions': regions(module_dir, lod, faces, root),      # Multi-paint's region keys (user 2026-12-11); None when not known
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


def _yellow_edges(value: object, n: int) -> dict | None:
    """The optional `yellow_edges` record ({strength: 0..100, faces: [int, ...]} of the 3D view's Yellow edges slider); None when absent / 0."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('yellow_edges must be an object {strength, faces}')
    strength = value.get('strength')
    if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not 0 <= strength <= 100:
        raise ValueError(f'yellow_edges: bad strength {strength!r} (0..100)')
    s = int(round(float(strength)))
    if s <= 0:
        return None
    faces = value.get('faces', [])
    if not isinstance(faces, list) or len(faces) > n:
        raise ValueError(f'yellow_edges: faces must be a list of at most {n} face indices')
    seen = set()
    for i in faces:
        if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < n:
            raise ValueError(f'yellow_edges: bad face {i!r} (the GLB has {n} triangles)')
        seen.add(i)
    return {'strength': s, 'faces': sorted(seen)}


def save(root: Path, data: object, *, _resolved: tuple[dict, dict, Path, str] | None = None, _invalidate: bool = True) -> dict:
    if not isinstance(data, dict):
        raise ValueError('body must be an object')
    info, unit, module_dir, lod = _resolved if _resolved is not None else _unit(root, data, fresh=True)
    if data.get('job') != unit['job']:
        raise guard.JobMismatch(f'{unit["race"]}/{unit["module"]}: the conversion changed ({data.get("job")!r} displayed, {unit["job"]!r} now); reload')
    if info.get('locked'):
        raise guard.LodLocked('the set is approved: send it back to 3D before editing its labels')
    glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'
    if not glb.is_file():
        raise catalog.NotFound(f'{glb.name} missing')
    gltf = glb_json(glb)
    n = n0 = sum(p['faces'] for p in primitives(gltf))
    roles, _colors = palette_of(module_dir / 'reduced', lod, gltf)
    # knife cuts: the face indices are those of the effective mesh of the cuts sent with the edits (module doc, KNIFE CUTS)
    prior = read_edits(edits_path(module_dir, lod))
    ops, cut_record = [], None
    if 'cuts' not in data:
        if cut_ops(prior) and prior.get('source_sha256') == sha256_of(glb):
            raise CutsPresent(f'{unit["race"]}/{unit["module"]} {lod} has knife cuts: its saved faces are numbered on the cut mesh, and this save '
                              'does not say which cuts it was made on (only the painter can save it)')
    else:
        import mesh_cuts
        ops = mesh_cuts.clean_ops(data.get('cuts'))
        if ops:
            knife = knife_info(gltf, primitives(gltf))
            if not knife['available']:
                raise ValueError(f'this LOD cannot be cut: {knife["reason"]}')
            mesh = effective_mesh(glb, sha256_of(glb), ops)
            n = int(len(mesh.F))
            cut_record = {'version': mesh_cuts.VERSION, 'ops': ops, 'faces': n, 'mesh_sha256': mesh.sha256()}
    if data.get('face_count') is not None and data.get('face_count') != n:
        raise GlbChanged(f'{glb.name} has {n} triangles, the edits were painted on {data.get("face_count")!r}; reload')
    faces = _faces(data.get('faces', {}), n, roles + [REMOVE])        # (`remove`: always paintable, never one of the file's `roles`)
    marks = _marks(data.get('marks', []), n)
    lips = _lips(data.get('lips'), n)
    if 'yellow_edges' in data:
        yellow_edges = _yellow_edges(data.get('yellow_edges'), n)
    elif isinstance(prior, dict) and 'error' not in prior and prior.get('source_sha256') == sha256_of(glb) and isinstance(prior.get('yellow_edges'), dict):
        # an external writer (label review, studs, etc.) that does not know about yellow_edges preserves the slider record for faces still tertiary
        prev_ye = prior['yellow_edges']
        kept = [i for i in (prev_ye.get('faces') or []) if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n and faces.get(str(i)) == 'tertiary']
        try:
            yellow_edges = _yellow_edges({'strength': prev_ye.get('strength'), 'faces': kept}, n)
        except ValueError:
            yellow_edges = None
    else:
        yellow_edges = None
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
        if yellow_edges:
            rec['yellow_edges'] = yellow_edges
        if cut_record:
            rec.update(schema=SCHEMA_CUTS, source_face_count=n0, cuts=cut_record)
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
    if _invalidate:
        catalog.invalidate()
    return {'ok': True, 'updated_at': stamp, 'faces': len(faces), 'marks': len(marks), 'lips': len(lips or []),
            'yellow_edges': yellow_edges['strength'] if yellow_edges else 0, 'source_sha256': sha,
            'cuts': len(ops), 'face_count': n, 'path': target.relative_to(root).as_posix()}
