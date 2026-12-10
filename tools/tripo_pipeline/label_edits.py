"""User label edits of a chosen LOD (3D tab face painting, 2026-11-27) and their transfer to the high-poly labels.

File (written by the preview app's face-paint editor): `<module>/reduced/label_edits/lod_<lv>.json` =
    {"schema": 1, "lod": "0p4", "source_glb": "reduced/lod_error_0p4.glb", "source_sha256": "<hex>", "face_count": 4618?,
     "roles": [...], "faces": {"<face index>": "<role>"}, "marks": [...], "updated_at": "..."}
FACE INDEX = the triangle's position in reduced/lod_error_<lv>.glb, primitives in file order (body_fit.Glb.prims: mesh 0, primitive 0..n,
the GLTFLoader traversal) and triangles in index-buffer order. It is NOT the row of `_colors.npz` (rows are Blender's face order; the GLB
groups them by material and the glTF exporter drops duplicate triangles). A role is a material name of the palette: `base` (bare body)
or a garment role (`primary`, `secondary`, `tertiary`, `accent`, `joint`...). Only changed faces are listed; `marks` are ignored here.

`load` validates a file against the LOD GLB it was painted on (sha256, face count, roles); `glb_roles` / `edited_roles` give the per-
triangle roles before / after the edits (what tools/layers/shell_slots.load_shell applies). `HighpolyTransfer` maps the edited LOD faces to
the high-poly mesh the wearable cut (wearcut.py) and the segment-first split (segment_first.py) label: the LOD GLB is brought into the
review frame of prep.npz (tf.review_from_native), every high-poly face near an edited LOD face takes the LOD face whose surface is closest
to its centroid (exact point-triangle distance, ties within TIE_TOL decided by normal agreement), and gets that face's edited role.
`make_override` wraps it as the `label_override` callable of wearcut.run / segment_first.process: applied to the FINAL high-poly labels
(after Potts, riser, feature pass), so unedited faces keep exactly the pipeline's own labels.

KNIFE CUTS (user request 2026-12-04; mesh_cuts.py): a file with cuts has `"schema": 2` and
    "cuts": {"version": 2, "ops": [{"a": <end>, "b": <end>, "normal"}, ...], "faces": <effective count>, "mesh_sha256": "<hex>"},
    (<end> = {"face", "corner"} a vertex | {"face", "edge", "t"} a point on an edge; version 1 files have {"face", "bary"} and still apply)
    "source_face_count": <GLB triangles>, "face_count": <EFFECTIVE triangles>
and its `faces` / `marks` / `lips` index the EFFECTIVE mesh = the GLB's triangles with the ops applied by mesh_cuts.apply (the first piece of a
cut face keeps its index, the others are appended; `parent` = the GLB face of every effective face). A piece's own role is its parent's GLB
role, so the pieces of a painted face are listed in `faces`. A file without cuts is the schema 1 file as before. `load` builds the effective
mesh (`effective`) and refuses a file whose stored `mesh_sha256` is not the mesh this code makes; `edited_roles`, `HighpolyTransfer`,
`write_edited_glb(cuts=)` and `expand_colors_npz` (the shadow's per-GLB-face arrays) all work on it, so everything built from the shadow
module has exactly the cut borders. The original LOD files are never rewritten.

REMOVE (user request 2026-12-05; mesh_remove.py is the one implementation): the pseudo-role `remove` (REMOVE) is always allowed in `faces`
(schema 1 and 2, on the effective faces of a cut file). It is the USER'S paint only: no automatic writer (label review, Clean hems, lips)
ever proposes it. Faces painted `remove` are deleted from the unit's mesh and every hole that leaves is closed with new triangles
(a region that reaches an open border of the mesh is a trim: left open). Nothing in the module folder changes; in the post-select shadow:
`removal(...)` gives the FINAL mesh (kept faces in effective order, then the fill faces; `parent` = the GLB face whose role / body part /
evidence row each face carries: a fill face copies the kept face that dominates its hole's rim by edge length), `write_edited_glb(cuts=final)`
writes it as the shadow's labelled LOD and `expand_colors_npz(final)` expands its per-GLB-face arrays (+ `filled_glb_order`, 1 = a fill
face). So the role `remove` never reaches a GLB, a sidecar array or a label array. `HighpolyTransfer` then works on that final mesh for the
labels, `removed_faces` names the high-poly faces that lie on a removed LOD face, and `remove_from_prep` deletes those from the shadow's
high-poly prep (wearcut / segment-first) with the same mesh_remove fill, so the re-cut wearable, the rigid pieces and the alignment
evidence have no such faces either.
Needs numpy + scipy (body_fit for the GLB reader).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SCHEMA = 1
SCHEMA_CUTS = 2        # a file with knife cuts (its face indices are those of the effective mesh)
REMOVE = 'remove'      # the pseudo-role of faces the user wants deleted from the mesh (mesh_remove.py); always allowed, never a material
LEVELS = ('0p4', '0p2', '0p1')
NEAR_FACTOR = 1.5      # high-poly faces within this x the longest edited LOD edge of an edited face are candidates for the transfer
TIE_TOL = .002         # review units (height 2: ~1 mm on a 1.8 m body): candidates this close to the nearest distance are decided by normals
CANDIDATES = 12        # LOD faces (by centroid) examined per high-poly face


class EditsError(ValueError):
    """An edit file that cannot be applied (unreadable, wrong schema / LOD, painted on another file, bad face or role)."""


def edits_path(module_dir, lod):
    return Path(module_dir) / 'reduced' / 'label_edits' / f'lod_{lod}.json'


def source_glb(module_dir, lod):
    return Path(module_dir) / 'reduced' / f'lod_error_{lod}.glb'


def edits_active(module_dir, lod):
    """Stdlib rule shared with the v2 app (tools/preview/v2/builds.py) and Outfit Studio: the LOD has an edit file whose `faces` is a non-empty
    object. Then everything after the LOD choice is built from the edited SHADOW module (shadow_dir), never from / into the defaults."""
    try:
        data = json.loads(edits_path(module_dir, lod).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and isinstance(data.get('faces'), dict) and bool(data['faces'])


def stage2_cleanup_path(module_dir, lod):
    return Path(module_dir) / 'post_select' / f'stage2_cleanup_lod_{lod}.json'


def stage2_cleanup_active(module_dir, lod):
    """Opt-in Stage-2 mesh cleanup (mesh_cleanup.py) on the post-select shadow of an already-approved *C LOD (never rewrites the GLB in models/)."""
    try:
        data = json.loads(stage2_cleanup_path(module_dir, lod).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get('enabled') is True


def shadow_dir(module_dir, lod):
    """The edited copy of a module for one LOD: `<project>/post_select/lod_<lod>/<set>/<job>/<race>/<module>` for a module at
    `<project>/models/<set>/<job>/<race>/<module>` (outside models/, so no catalog / finish_sets / offload scan sees it; the same last four path
    parts, so race and identity read from the path stay right)."""
    module_dir = Path(module_dir).resolve()
    return module_dir.parents[4] / 'post_select' / f'lod_{lod}' / Path(*module_dir.parts[-4:])


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as s:
        for chunk in iter(lambda: s.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def cut_ops(data):
    """The knife cut ops of a raw edit record ([] when it has none)."""
    cuts = data.get('cuts') if isinstance(data, dict) else None
    ops = cuts.get('ops') if isinstance(cuts, dict) else None
    return ops if isinstance(ops, list) else []


def glb_triangles(glb):
    """(tri (n, 3, 3), normals (n, 3, 3) | None) of a body_fit.Glb in face-index order, in the GLB's world (glTF) coordinates."""
    import numpy as np
    tri, nrm, have = [], [], True
    for k in range(len(glb.prims)):
        m = glb.prims[k]['matrix']
        p = glb.positions(k) @ m[:3, :3].T + m[:3, 3]
        t = glb.triangles(k)
        tri.append(np.asarray(p, np.float64)[t])
        n = glb.normals(k)
        if n is None:
            have = False
        elif have:
            nrm.append((np.asarray(n, np.float64) @ m[:3, :3].T)[t])
    tri = np.concatenate(tri) if tri else np.zeros((0, 3, 3))
    return tri, (np.concatenate(nrm) if have and nrm else None)


def effective(module_dir, lod, data=None, glb=None, verify=True):
    """The EFFECTIVE mesh of a LOD whose edit file has knife cuts, or None without cuts: {tri (m, 3, 3) world (glTF) positions, parent (m,)
    GLB face of every face, origin, bary (m, 3, 3) corners in the parent, ops, mesh_sha256, source_faces}. `data` = the raw record (default:
    the file). EditsError when an op cannot be applied, the version is not this code's, or (verify) the stored digest is another mesh's."""
    import body_fit as bf
    import mesh_cuts
    if data is None:
        data = read(module_dir, lod)
    ops = cut_ops(data)
    if not ops:
        return None
    path = edits_path(module_dir, lod)
    cuts = data['cuts']
    if cuts.get('version') not in mesh_cuts.VERSIONS:
        raise EditsError(f'{path}: cuts version {cuts.get("version")!r}, this code applies versions {mesh_cuts.VERSIONS}')
    glb = glb or bf.Glb(source_glb(module_dir, lod))
    tri, _normals = glb_triangles(glb)
    try:
        mesh = mesh_cuts.apply(tri, mesh_cuts.clean_ops(ops))
    except mesh_cuts.CutError as error:
        raise EditsError(f'{path}: {error}') from None
    digest = mesh.sha256()
    if verify and cuts.get('mesh_sha256') != digest:
        raise EditsError(f'{path}: the cuts give another mesh than the one that was painted (mesh_sha256 {str(cuts.get("mesh_sha256"))[:12]}, '
                         f'now {digest[:12]}); cut and paint it again')
    return {'tri': mesh.tri, 'parent': mesh.parent, 'origin': mesh.origin, 'bary': mesh.bary, 'ops': ops, 'mesh_sha256': digest,
            'source_faces': len(tri)}


def glb_roles(glb):
    """Material name per triangle of a body_fit.Glb, in the face-index order of the edit file ('base' where a primitive has none)."""
    names = [m.get('name') for m in glb.js.get('materials', [])]
    out = []
    for k in range(len(glb.prims)):
        mi = glb.prims[k]['def'].get('material')
        out += [names[mi] if mi is not None and mi < len(names) and names[mi] else 'base'] * len(glb.triangles(k))
    return out


def allowed_roles(module_dir, present=()):
    """Role names an edit may use: the palette's material names of the reduction (manifest `palette`), else the GLB's own, without
    `uncertain`."""
    roles = set(present)
    try:
        manifest = json.loads((Path(module_dir) / 'reduced' / 'manifest.json').read_text(encoding='utf-8-sig'))
        pal = manifest.get('palette') or {}
        garments = pal.get('garments') or pal.get('roles') or []
        for g in garments:
            roles.add(g[0] if isinstance(g, (list, tuple)) else (g.get('role') if isinstance(g, dict) else g))
        for c in pal.get('classes') or []:
            roles.add(c)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    roles.add('base')
    return sorted(r for r in roles if isinstance(r, str) and r and r not in ('uncertain', 'unusable', 'body'))


def read(module_dir, lod):
    """The raw edit file as a dict, or None when there is none. EditsError when it exists but is not a JSON object."""
    path = edits_path(module_dir, lod)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise EditsError(f'{path}: unreadable ({exc})') from exc
    if not isinstance(data, dict):
        raise EditsError(f'{path}: not a JSON object')
    return data


def load(module_dir, lod, glb=None):
    """Validated edits of `lod`, or None when the module has no edit file or its `faces` is empty (edits_active false).
    Returns {path, sha256, source_sha256, face_count, faces: {int: role} (only faces whose role really changes; may be empty when every listed
    face already had its role), requested, noop, roles, cuts, source_face_count}. With knife cuts (schema 2) the faces are those of the
    EFFECTIVE mesh: `cuts` = effective(...) (else None), `face_count` its triangle count, `source_face_count` the GLB's.
    EditsError: wrong schema / lod, painted on another GLB (sha256), face index out of range, face_count mismatch, unknown role, cuts that
    cannot be applied or give another mesh."""
    import body_fit as bf
    module_dir = Path(module_dir)
    data = read(module_dir, lod)
    if data is None:
        return None
    path = edits_path(module_dir, lod)
    ops = cut_ops(data)
    if data.get('schema') != (SCHEMA_CUTS if ops else SCHEMA):
        raise EditsError(f'{path}: schema {data.get("schema")!r}, expected {SCHEMA_CUTS if ops else SCHEMA}'
                         + (' (the file has knife cuts)' if ops else ''))
    if data.get('lod') not in (None, lod):
        raise EditsError(f'{path}: lod {data.get("lod")!r} in a file for {lod}')
    src = source_glb(module_dir, lod)
    if not src.is_file():
        raise EditsError(f'{path}: {src} is missing')
    want = data.get('source_sha256')
    have = file_sha256(src)
    if want != have:
        raise EditsError(f'{path}: painted on another file (source_sha256 {str(want)[:12]}, {src.name} is {have[:12]}); paint it again')
    glb = glb or bf.Glb(src)
    roles = glb_roles(glb)
    n0 = len(roles)
    cuts = effective(module_dir, lod, data, glb) if ops else None
    if cuts is not None:
        if data.get('source_face_count') not in (None, n0):
            raise EditsError(f'{path}: source_face_count {data["source_face_count"]}, {src.name} has {n0} triangles')
        roles = [roles[p] for p in cuts['parent'].tolist()]
    n = len(roles)
    if data.get('face_count') is not None and data['face_count'] != n:
        raise EditsError(f'{path}: face_count {data["face_count"]}, {src.name} has {n} triangles' + (' with its cuts' if ops else ''))
    faces = data.get('faces') or {}
    if not isinstance(faces, dict):
        raise EditsError(f'{path}: `faces` must map face index -> role')
    if not faces:
        return None
    allowed = set(allowed_roles(module_dir, set(roles))) | {REMOVE}
    out, noop = {}, 0
    for key, role in faces.items():
        try:
            i = int(key)
        except (TypeError, ValueError):
            raise EditsError(f'{path}: face index {key!r} is not an integer') from None
        if not 0 <= i < n:
            raise EditsError(f'{path}: face {i} out of range (0..{n - 1})')
        if not isinstance(role, str) or role not in allowed:
            raise EditsError(f'{path}: face {i}: unknown role {role!r} (allowed: {", ".join(sorted(allowed))})')
        if roles[i] == role:
            noop += 1
        else:
            out[i] = role
    return {'path': str(path), 'sha256': file_sha256(path), 'source_sha256': have, 'face_count': n, 'faces': out,
            'requested': len(faces), 'noop': noop, 'roles': sorted(set(out.values())), 'cuts': cuts, 'source_face_count': n0}


def edited_roles(roles, edits):
    """Per-triangle roles with the edits applied (a new list). `roles` = the GLB's own (glb_roles); with knife cuts the result is per
    EFFECTIVE face (every piece starts from its parent's role)."""
    cuts = (edits or {}).get('cuts')
    out = [roles[p] for p in cuts['parent'].tolist()] if cuts else list(roles)
    for i, role in (edits or {}).get('faces', {}).items():
        out[i] = role
    return out


def has_remove(edits):
    """The validated edits (`load`) paint at least one face `remove`."""
    return any(role == REMOVE for role in ((edits or {}).get('faces') or {}).values())


def removal(module_dir, lod, edits, glb=None):
    """The FINAL mesh of a LOD whose edits paint faces `remove` (None when they paint none): the effective faces (the GLB's, or the cut
    mesh's) without the removed ones, in their order, then the triangles that close the holes (mesh_remove.remove on the mesh welded by
    position; the role per face decides which neighbour a hole's fill copies). A dict that write_edited_glb / expand_colors_npz /
    lod_mesh_review take in place of `cuts`:
      tri (m, 3, 3) world (glTF) positions; parent (m,) the GLB face every final face reads its role / sidecar row from; bary (m, 3, 3)
      corners in that parent (kept faces; a fill face has `flat` set and gets its own geometric normal); source_faces; ops; mesh_sha256;
      effective_parent (m,) the effective face (-> `faces` of the edit file); filled (m,) bool; roles [m] the role per final face (never
      `remove`); removed (effective faces,) bool; effective_faces; info (mesh_remove counts)."""
    import numpy as np
    import body_fit as bf
    import mesh_remove
    if not has_remove(edits):
        return None
    glb = glb or bf.Glb(source_glb(module_dir, lod))
    cuts = edits.get('cuts')
    roles = np.array(edited_roles(glb_roles(glb), edits), dtype=object)
    if cuts:
        tri, parent0, bary0 = np.asarray(cuts['tri'], np.float64), np.asarray(cuts['parent'], np.int64), np.asarray(cuts['bary'], np.float64)
        n0 = int(cuts['source_faces'])
    else:
        tri, _normals = glb_triangles(glb)
        n0 = len(tri)
        parent0 = np.arange(n0, dtype=np.int64)
        bary0 = np.broadcast_to(np.eye(3), (n0, 3, 3)).copy()
    removed = roles == REMOVE
    V, F = mesh_remove.weld(tri)
    res = mesh_remove.remove(V, F, removed, labels=roles.astype(str))
    out = res.V[res.F]
    keep = ~res.filled
    out[keep] = tri[res.parent[keep]]                          # the kept faces exactly as they were (not the welded representative)
    bary = bary0[res.parent]
    bary[res.filled] = np.eye(3)
    return {'tri': out, 'parent': parent0[res.parent], 'bary': bary, 'source_faces': n0, 'ops': (cuts or {}).get('ops') or [],
            'mesh_sha256': (cuts or {}).get('mesh_sha256'), 'effective_parent': res.parent, 'filled': res.filled, 'flat': res.filled,
            'roles': [str(r) for r in roles[res.parent]], 'removed': removed, 'effective_faces': len(tri),
            'info': {**res.info, 'faces': int(len(out)), 'effective_faces': int(len(tri))}}


def apply_stage2_cleanup(module_dir, lod, roles, mesh=None, glb=None):
    """Run Stage-2 constrained short-edge collapse + same-role quality flips (mesh_cleanup.py) on the shadow mesh (AFTER label edits, cuts,
    and remove paint). Returns a mesh dict compatible with write_edited_glb / expand_colors_npz (tri, parent, bary, flat, source_faces, roles, info)."""
    import numpy as np
    import body_fit as bf
    import mesh_cleanup
    import mesh_remove
    if mesh is not None:
        tri = np.asarray(mesh['tri'], np.float64)
        parent0 = np.asarray(mesh['parent'], np.int64)
        n0 = int(mesh['source_faces'])
        filled0 = np.asarray(mesh['filled'], bool) if mesh.get('filled') is not None else None
        ops = mesh.get('ops') or []
        mesh_sha = mesh.get('mesh_sha256')
    else:
        glb = glb or bf.Glb(source_glb(module_dir, lod))
        tri, _normals = glb_triangles(glb)
        n0 = len(tri)
        parent0 = np.arange(n0, dtype=np.int64)
        filled0 = None
        ops = []
        mesh_sha = None
    roles_list = [str(r) for r in roles]
    if len(tri) != len(roles_list):
        raise EditsError(f'stage2_cleanup: {len(tri)} triangles, {len(roles_list)} roles')
    uniq = sorted(set(roles_list))
    to_id = {r: i for i, r in enumerate(uniq)}
    role_ids = np.array([to_id[r] for r in roles_list], dtype=np.int64)
    V, F = mesh_remove.weld(tri)
    if len(V) == 0 or len(F) == 0:
        raise EditsError('stage2_cleanup: empty mesh')
    height = float(V[:, 1].max() - V[:, 1].min())
    if height < 1e-4:
        height = float(np.linalg.norm(V.max(0) - V.min(0))) or 2.0
    res = mesh_cleanup.cleanup_mesh(V, F, role_ids, height=height)
    if len(res.F) == 0:
        raise EditsError('stage2_cleanup: produced empty mesh')
    out_tri = res.V[res.F]
    out_parent = parent0[res.parent]
    bary = np.broadcast_to(np.eye(3), (len(res.F), 3, 3)).copy()
    out_roles = [uniq[int(r)] for r in res.role]
    out = {'tri': out_tri, 'parent': out_parent, 'bary': bary, 'flat': np.ones(len(res.F), dtype=bool),
           'source_faces': n0, 'ops': ops, 'mesh_sha256': mesh_sha, 'roles': out_roles,
           'info': {**res.info, 'faces_before': int(len(tri)), 'faces_after': int(len(res.F))}}
    if filled0 is not None:
        out['filled'] = filled0[res.parent]
    return out


def lod_mesh_review(module_dir, lod, manifest=None, glb=None, cuts=None):
    """(V, F) of the LOD GLB in the review frame of prep.npz (unwelded: each primitive's own vertices; F in face-index order). `cuts`
    (effective(...)): the EFFECTIVE mesh instead, three own vertices per face."""
    import numpy as np
    import body_fit as bf
    module_dir = Path(module_dir)
    manifest = manifest or json.loads((module_dir / 'reduced' / 'manifest.json').read_text(encoding='utf-8-sig'))
    if cuts:
        p = np.asarray(cuts['tri'], np.float64).reshape(-1, 3)
        return bf.tf.review_from_native(bf.gl_to_bl(p), manifest), np.arange(len(p), dtype=np.int64).reshape(-1, 3)
    glb = glb or bf.Glb(source_glb(module_dir, lod))
    Vs, Fs, base = [], [], 0
    for k in range(len(glb.prims)):
        m = glb.prims[k]['matrix']
        p = glb.positions(k) @ m[:3, :3].T + m[:3, 3]
        Vs.append(bf.tf.review_from_native(bf.gl_to_bl(p), manifest))
        Fs.append(glb.triangles(k) + base)
        base += len(p)
    return np.concatenate(Vs), np.concatenate(Fs).astype(np.int64)


def closest_on_triangles(P, A, B, C):
    """Squared distance from points P (n,3) to triangles (A, B, C) (n,3) each (Ericson, Real-Time Collision Detection 5.1.5)."""
    import numpy as np
    ab, ac, ap = B - A, C - A, P - A
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = P - B
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = P - C
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    denom = va + vb + vc
    denom = np.where(np.abs(denom) < 1e-30, 1e-30, denom)
    v = vb / denom
    w = vc / denom
    Q = A + ab * v[:, None] + ac * w[:, None]                                  # interior
    # edge / vertex regions (later assignments win, in the order of the reference algorithm reversed)
    with np.errstate(divide='ignore', invalid='ignore'):
        bc_w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        m = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
        Q[m] = (B + (C - B) * bc_w[:, None])[m]
        ac_w = d2 / (d2 - d6)
        m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
        Q[m] = (A + ac * ac_w[:, None])[m]
        ab_v = d1 / (d1 - d3)
        m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
        Q[m] = (A + ab * ab_v[:, None])[m]
    m = (d6 >= 0) & (d5 <= d6)
    Q[m] = C[m]
    m = (d3 >= 0) & (d4 <= d3)
    Q[m] = B[m]
    m = (d1 <= 0) & (d2 <= 0)
    Q[m] = A[m]
    return ((P - Q) ** 2).sum(1)


class HighpolyTransfer:
    """The edited LOD faces of a module, ready to be mapped onto a high-poly mesh in the review frame."""

    def __init__(self, module_dir, lod, edits=None):
        import numpy as np
        import body_fit as bf
        self.module_dir, self.lod = Path(module_dir), lod
        glb = bf.Glb(source_glb(module_dir, lod))
        self.edits = edits if edits is not None else load(module_dir, lod, glb)
        cuts = (self.edits or {}).get('cuts')                 # knife cuts: the high-poly faces take the nearest EFFECTIVE face
        self.V, self.F = lod_mesh_review(module_dir, lod, glb=glb, cuts=cuts)
        self.roles_before = np.array(edited_roles(glb_roles(glb), {'cuts': cuts}), dtype=object)
        self.edited = np.zeros(len(self.F), bool)
        self.role_after = self.roles_before.copy()
        for i, role in ((self.edits or {}).get('faces') or {}).items():
            self.edited[i] = True
            self.role_after[i] = role
        # REMOVE (user 2026-12-05): the labels are transferred from the FINAL mesh (removed faces gone, holes filled: `removal`), where a
        # fill face counts as edited and has the role it copies; the mesh before the removal is kept to find the high-poly faces to delete
        self.removal = removal(module_dir, lod, self.edits, glb)
        self.removed_mesh = None
        if self.removal is not None:
            final = self.removal
            self.removed_mesh = (self.V, self.F, np.asarray(final['removed'], bool))
            parent = final['effective_parent']
            self.V, self.F = lod_mesh_review(module_dir, lod, glb=glb, cuts=final)
            self.roles_before = self.roles_before[parent]
            self.edited = self.edited[parent] | final['filled']
            self.role_after = np.array(final['roles'], dtype=object)

    def removed_faces(self, v, f):
        """The high-poly faces (indices) that lie on a LOD face painted `remove` (the nearest-face rule of map_faces, on the mesh before the
        removal); empty without such paint."""
        import numpy as np
        if self.removed_mesh is None:
            return np.zeros(0, np.int64)
        V, F, removed = self.removed_mesh
        return self.map_faces(v, f, mesh=(V, F, removed))[0]

    def map_faces(self, v, f, mesh=None):
        """(hp face indices that land on an edited LOD face, the LOD face index of each, distance in review units). `mesh` = (V, F, flagged
        faces) of another LOD mesh in the review frame (default: this transfer's mesh and its edited faces)."""
        import numpy as np
        from scipy.spatial import cKDTree
        v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
        V, F, flagged = mesh if mesh is not None else (self.V, self.F, self.edited)
        if not flagged.any() or not len(f):
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
        A, B, C = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
        cen = (A + B + C) / 3
        nrm = np.cross(B - A, C - A)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-20)
        hc = v[f].mean(1)
        hn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
        hn /= np.maximum(np.linalg.norm(hn, axis=1, keepdims=True), 1e-20)
        # candidates: hp faces near an edited LOD face (its centroid within NEAR_FACTOR x its longest edge)
        ed = np.flatnonzero(flagged)
        edge = np.max(np.stack([np.linalg.norm(B - A, axis=1), np.linalg.norm(C - B, axis=1), np.linalg.norm(A - C, axis=1)], 1), 1)
        reach = float(edge[ed].max()) * NEAR_FACTOR
        near = cKDTree(cen[ed]).query(hc, k=1, distance_upper_bound=reach)[0]
        cand = np.flatnonzero(np.isfinite(near))
        if not len(cand):
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
        k = min(CANDIDATES, len(F))
        _, nb = cKDTree(cen).query(hc[cand], k=k)
        nb = nb.reshape(len(cand), k)
        best = np.empty(len(cand), np.int64)
        best_d = np.empty(len(cand))
        for s in range(0, len(cand), 20000):
            rows = slice(s, s + 20000)
            P = np.repeat(hc[cand[rows]], k, axis=0)
            idx = nb[rows].ravel()
            d2 = closest_on_triangles(P, A[idx], B[idx], C[idx]).reshape(-1, k)
            agree = (nrm[nb[rows]] * hn[cand[rows]][:, None, :]).sum(2)                    # cos between the hp normal and each candidate
            d = np.sqrt(np.maximum(d2, 0))
            dmin = d.min(1, keepdims=True)
            score = np.where(d <= dmin + TIE_TOL, agree, -np.inf)                       # among the (nearly) closest: the best facing
            pick = score.argmax(1)
            best[rows] = nb[rows][np.arange(len(pick)), pick]
            best_d[rows] = d[np.arange(len(pick)), pick]
        on = flagged[best]
        return cand[on], best[on], best_d[on]

    def apply(self, v, f, lab, names):
        """New high-poly labels: `lab` (int per face, index into `names` = the palette material names) with the edited roles transferred.
        Returns (new labels, info)."""
        import numpy as np
        lab = np.asarray(lab)
        missing = sorted({r for r in self.role_after[self.edited]} - set(names))
        if missing:
            raise EditsError(f'edited roles {missing} are not classes of this palette ({names})')
        hp, lodf, dist = self.map_faces(v, f)
        new = lab.copy()
        idx = {n: i for i, n in enumerate(names)}
        target = np.array([idx[r] for r in self.role_after[lodf]], lab.dtype) if len(lodf) else np.zeros(0, lab.dtype)
        new[hp] = target
        changed = new != lab
        area = None
        try:
            vv = np.asarray(v, np.float64)
            ff = np.asarray(f, np.int64)
            area = np.linalg.norm(np.cross(vv[ff[:, 1]] - vv[ff[:, 0]], vv[ff[:, 2]] - vv[ff[:, 0]]), axis=1) / 2
        except Exception:  # noqa: BLE001
            pass
        lod_hit = np.unique(lodf)
        info = {'file': (self.edits or {}).get('path'), 'sha256': (self.edits or {}).get('sha256'), 'lod': self.lod,
                'lod_faces_edited': int(self.edited.sum()), 'lod_faces_reached': int(len(lod_hit)),
                **({'lod_faces_removed': int(self.removal['removed'].sum()), 'lod_fill_faces': int(self.removal['filled'].sum())}
                   if self.removal is not None else {}),
                'hp_faces_mapped': int(len(hp)), 'hp_faces_changed': int(changed.sum()),
                'hp_base_to_garment': int(((lab == 0) & (new != 0)).sum()), 'hp_garment_to_base': int(((lab != 0) & (new == 0)).sum()),
                'map_distance_p95': float(np.quantile(dist, .95)) if len(dist) else None,
                'map_distance_max': float(dist.max()) if len(dist) else None}
        if area is not None:
            info['hp_area_changed_share'] = float(area[changed].sum() / max(area.sum(), 1e-20))
        return new, info


def make_override(path, log=print):
    """`label_override` callable for wearcut.run / segment_first.process from an edit file path (module = path.parents[2], lod from the
    file). The callable gets ctx {v, f, lab, pal, out_dir?} and returns {'lab', 'info', 'hp_faces', 'label_old'}."""
    path = Path(path)
    module_dir = path.parents[2]
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    lod = data.get('lod') or path.stem.replace('lod_', '')
    edits = load(module_dir, lod)
    transfer = HighpolyTransfer(module_dir, lod, edits) if edits else None

    def override(ctx):
        import numpy as np
        lab = np.asarray(ctx['lab'])
        if transfer is None:
            return {'lab': lab, 'info': {'file': str(path), 'lod': lod, 'hp_faces_changed': 0, 'note': 'the edits change nothing'}}
        names = list(ctx['pal'].material_names())
        new, info = transfer.apply(ctx['v'], ctx['f'], lab, names)
        log(f'LABEL_EDITS {lod}: {info["lod_faces_edited"]} LOD faces -> {info["hp_faces_changed"]} high-poly faces changed '
            f'(base->garment {info["hp_base_to_garment"]}, garment->base {info["hp_garment_to_base"]})', flush=True)
        changed = np.flatnonzero(new != lab)
        out_dir = ctx.get('out_dir')
        if out_dir is not None:
            np.savez_compressed(Path(out_dir) / 'label_edits_hp.npz', face=changed.astype(np.int32), label_old=lab[changed].astype(np.int8),
                                label_new=new[changed].astype(np.int8), names=np.array(names))
        return {'lab': new, 'info': info}
    override.spec = f'label_edits:{lod}'
    override.lod = lod
    return override


def write_edited_glb(src, dst, roles, cuts=None):
    """Copy of the labelled LOD GLB `src` at `dst` with per-triangle `roles` (face-index order): one primitive per run of consecutive triangles
    with the same role, in the original order, so the triangle order (the face index, every *_glb_order array of the colours npz) is
    unchanged; each primitive gets its own POSITION (+ NORMAL) data. Materials: the source's, plus a plain one per new role name.
    `cuts` (effective(...), knife cuts): the EFFECTIVE mesh is written instead, `roles` per effective face, in the effective order; the
    normals of a piece's corners are interpolated from its parent's (corner barycentrics). `cuts` may also be the FINAL mesh of
    `removal(...)` (faces painted `remove` gone, holes filled; `roles` = its `roles`). Returns the number of primitives."""
    import os
    import struct
    import numpy as np
    import body_fit as bf
    glb = bf.Glb(src)
    names = [m.get('name') for m in glb.js.get('materials', [])]
    mats = [dict(m) for m in glb.js.get('materials', [])]
    tri, normals = glb_triangles(glb)
    if cuts:
        if len(tri) != cuts['source_faces']:
            raise EditsError(f'{src}: {len(tri)} triangles, the cuts were made on {cuts["source_faces"]}')
        tri = np.asarray(cuts['tri'], np.float64)
        if normals is not None:
            normals = np.einsum('fck,fkx->fcx', cuts['bary'], normals[cuts['parent']])
            normals = normals / np.maximum(np.linalg.norm(normals, axis=2, keepdims=True), 1e-20)
            flat = cuts.get('flat')                           # `removal`: a fill face has no parent normals, it gets its own (flat)
            if flat is not None and np.asarray(flat, bool).any():
                flat = np.asarray(flat, bool)
                own = np.cross(tri[flat, 1] - tri[flat, 0], tri[flat, 2] - tri[flat, 0])
                own = own / np.maximum(np.linalg.norm(own, axis=1, keepdims=True), 1e-20)
                normals[flat] = own[:, None, :]
    nrm = [None] * len(tri) if normals is None else list(normals)
    tri = list(tri)
    if len(tri) != len(roles):
        raise EditsError(f'{src}: {len(tri)} triangles, {len(roles)} roles')
    if REMOVE in set(roles):
        raise EditsError(f'{src}: the role `{REMOVE}` cannot be written to a GLB (pass the final mesh of label_edits.removal)')
    runs, start = [], 0
    for i in range(1, len(roles) + 1):
        if i == len(roles) or roles[i] != roles[start]:
            runs.append((start, i, roles[start]))
            start = i
    chunks, views, accessors, prims = [], [], [], []
    offset = [0]

    def add(buf, target):
        pad = (-len(buf)) % 4
        views.append({'buffer': 0, 'byteOffset': offset[0], 'byteLength': len(buf), 'target': target})
        chunks.append(buf + bytes(pad))
        offset[0] += len(buf) + pad
        return len(views) - 1
    for a, b, role in runs:
        if role not in names:
            names.append(role)
            mats.append({'name': role})
        P = np.ascontiguousarray(np.concatenate(tri[a:b]), np.float32)
        accessors.append({'bufferView': add(P.tobytes(), 34962), 'componentType': 5126, 'count': len(P), 'type': 'VEC3',
                          'min': P.min(0).tolist(), 'max': P.max(0).tolist()})
        attrs = {'POSITION': len(accessors) - 1}
        if all(x is not None for x in nrm[a:b]):
            N = np.ascontiguousarray(np.concatenate(nrm[a:b]), np.float32)
            accessors.append({'bufferView': add(N.tobytes(), 34962), 'componentType': 5126, 'count': len(N), 'type': 'VEC3'})
            attrs['NORMAL'] = len(accessors) - 1
        idx = np.arange(len(P), dtype=np.uint32)
        accessors.append({'bufferView': add(idx.tobytes(), 34963), 'componentType': 5125, 'count': len(idx), 'type': 'SCALAR'})
        prims.append({'attributes': attrs, 'indices': len(accessors) - 1, 'material': names.index(role)})
    js = {'asset': {'version': '2.0', 'generator': 'label_edits.write_edited_glb'}, 'scene': 0, 'scenes': [{'nodes': [0]}],
          'nodes': [{'mesh': 0, 'name': Path(src).stem}], 'meshes': [{'name': Path(src).stem, 'primitives': prims}], 'materials': mats,
          'accessors': accessors, 'bufferViews': views, 'buffers': [{'byteLength': offset[0]}]}
    text = json.dumps(js, separators=(',', ':')).encode()
    text += b' ' * (-len(text) % 4)
    blob = b''.join(chunks)
    body = struct.pack('<II', len(text), 0x4E4F534A) + text + struct.pack('<II', len(blob), 0x004E4942) + blob
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(dst) + '.tmp')
    tmp.write_bytes(struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body)
    os.replace(tmp, dst)
    return len(runs)


def expand_colors_npz(path, cuts):
    """Knife cuts: rewrite the SHADOW's copy of `lod_error_<lv>_colors.npz` at `path` for the effective mesh. The arrays that have one entry per
    GLB triangle (`glb_face_order` = the npz row of every triangle, `body_part_glb_order` and any other `*_glb_order` that is not the
    wearable's) are expanded by `parent`, so every piece reads its parent's row / part; the per-row arrays stay. `cut_parent_face` (the GLB
    face of every effective face) is added. `cuts` may be the FINAL mesh of `removal(...)`: the same expansion by its `parent`, plus
    `filled_glb_order`. EditsError when the npz does not describe the GLB the cuts were made on (a removal without cuts then leaves the
    npz alone and returns None: its per-GLB-face arrays were unusable before and stay so)."""
    import os
    import numpy as np
    path = Path(path)
    parent, n0 = np.asarray(cuts['parent'], np.int64), int(cuts['source_faces'])
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    order = arrays.get('glb_face_order')
    if (order is None or len(order) != n0) and cuts.get('filled') is not None and not cuts.get('ops'):
        # `remove` paint without knife cuts on a LOD whose sidecar does not describe its GLB (the glTF exporter dropped triangles): every
        # reader already ignores such per-GLB-face arrays by their length, so they stay as they are, unless the new face count would make
        # one of them look valid
        clash = [k for k, a in arrays.items() if (k == 'glb_face_order' or k.endswith('_glb_order')) and not k.startswith('wearable_')
                 and a.ndim >= 1 and len(a) == len(parent)]
        if clash:
            raise EditsError(f'{path}: {", ".join(clash)} do not describe the LOD GLB ({n0} triangles) but have the length of the mesh after '
                             'the removal: refused (they would be misread)')
        return None
    if order is None or len(order) != n0:
        raise EditsError(f'{path}: glb_face_order does not match the LOD GLB ({n0} triangles): the cuts cannot be applied')
    expanded = []
    for name in list(arrays):
        if name.startswith('wearable_') or not (name == 'glb_face_order' or name.endswith('_glb_order')):
            continue
        if arrays[name].ndim >= 1 and len(arrays[name]) == n0:
            arrays[name] = arrays[name][parent]
            expanded.append(name)
    arrays['cut_parent_face'] = parent
    if cuts.get('filled') is not None:                        # `removal`: 1 = a triangle that closes a hole (it reads its parent's rows)
        arrays['filled_glb_order'] = np.asarray(cuts['filled'], bool)
    tmp = Path(str(path) + f'.tmp-{os.getpid()}')
    with open(tmp, 'wb') as handle:
        np.savez_compressed(handle, **arrays)
    os.replace(tmp, path)
    return expanded


PREP_FACE_ARRAYS = ('colors', 'part', 'cos', 'source_tri', 'off_dist', 'off_thr', 'base_agree')     # per high-poly face (wearcut / segment-first prep)


def clean_face_mask(f, mask, rounds=3):
    """A face mask transferred to a dense mesh by nearest-face lookup has a ragged rim (single faces on the wrong side, chips cut loose).
    Tidied before the removal: `rounds` majority passes over the edge neighbours (a face with at least two neighbours on the other side
    joins them), then every kept piece the removal would cut loose from its surface (not the largest kept piece of its connected
    component, and smaller than the removed area in faces) is removed too. Returns the new mask."""
    import numpy as np
    from scipy import sparse
    from scipy.sparse import csgraph
    f = np.asarray(f, np.int64)
    mask = np.asarray(mask, bool).copy()
    n = len(f)
    e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(n), 3)
    key = e[:, 0] * (int(f.max()) + 1) + e[:, 1]
    order = np.argsort(key, kind='stable')
    k, o = key[order], owner[order]
    same = k[1:] == k[:-1]
    pa, pb = o[:-1][same], o[1:][same]
    for _ in range(rounds):
        on = np.bincount(pa, weights=mask[pb], minlength=n) + np.bincount(pb, weights=mask[pa], minlength=n)
        deg = np.bincount(pa, minlength=n) + np.bincount(pb, minlength=n)
        new = np.where(mask, ~((deg - on) >= 2), on >= 2)
        if np.array_equal(new, mask):
            break
        mask = new
    if mask.any() and not mask.all():
        def components(sel):
            g = sparse.coo_matrix((np.ones(int(sel.sum())), (pa[sel], pb[sel])), shape=(n, n))
            return csgraph.connected_components(g, directed=False)[1]
        whole = components(np.ones(len(pa), bool))
        kept = components(~mask[pa] & ~mask[pb])
        size = np.bincount(kept[~mask], minlength=int(kept.max()) + 1)
        largest = np.zeros(int(whole.max()) + 1, np.int64)
        np.maximum.at(largest, whole[~mask], size[kept[~mask]])
        loose = ~mask & (size[kept] < largest[whole]) & (size[kept] < int(mask.sum()))
        mask |= loose
    return mask


def remove_from_prep(prep_dir, transfer):
    """REMOVE on the high-poly mesh of a SHADOW prep (`<shadow>/wearcut/prep` or `<shadow>/segment_first/prep`; never a module's own):
    the faces of prep.npz that lie on a LOD face painted `remove` (`transfer.removed_faces`) are deleted and the holes closed with
    mesh_remove.remove (the fill copies the neighbour with the most rim length); every per-face array is carried by the parent face, the
    vertices are compacted (a fan's new vertex is appended), and `remove_parent` (the ORIGINAL prep face of every face) + `remove_filled` are
    added so a reader of per-face data of the original prep (the module's wearcut/labels.npz) can follow. prep.json gets the counts.
    Returns the info dict, or None when the prep has no such faces (nothing is written). EditsError for a prep that was already rewritten."""
    import os
    import numpy as np
    import mesh_remove
    prep_dir = Path(prep_dir)
    path = prep_dir / 'prep.npz'
    with np.load(path, allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    if 'remove_parent' in arrays:
        raise EditsError(f'{path}: the removal was already applied to this prep')
    v, f = arrays['v'].astype(np.float64), arrays['f'].astype(np.int64)
    gone = transfer.removed_faces(v, f)
    if not len(gone):
        return None
    mask = np.zeros(len(f), bool)
    mask[gone] = True
    mask = clean_face_mask(f, mask)
    if not mask.any():
        return None
    res = mesh_remove.remove(v, f, mask)
    nf, nv = len(f), len(v)
    for name in list(arrays):
        a = arrays[name]
        if name in ('v', 'f') or a.ndim < 1:
            continue
        if name in PREP_FACE_ARRAYS or (len(a) == nf and nf != nv):
            if len(a) != nf:
                raise EditsError(f'{path}: array {name!r} has {len(a)} rows, the mesh {nf} faces')
            arrays[name] = a[res.parent]
        elif len(a) == nv and name != 'part_names':
            arrays[name] = a[res.vsrc]
    arrays['v'] = res.V.astype(arrays['v'].dtype)
    arrays['f'] = res.F.astype(arrays['f'].dtype)
    arrays['remove_parent'] = res.parent.astype(np.int32)
    arrays['remove_filled'] = res.filled
    tmp = Path(str(path) + f'.tmp-{os.getpid()}')
    with open(tmp, 'wb') as handle:
        np.savez_compressed(handle, **arrays)
    os.replace(tmp, path)
    info = {**res.info, 'faces_before': int(nf), 'faces': int(len(res.F))}
    meta_path = prep_dir / 'prep.json'
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8-sig'))
        if isinstance(meta, dict):
            if 'faces' in meta:
                meta['faces'] = int(len(res.F))
            meta['remove'] = info
            meta_path.write_text(json.dumps(meta, indent=2, default=float) + '\n', encoding='utf-8')
    except (OSError, ValueError):
        pass
    return info
