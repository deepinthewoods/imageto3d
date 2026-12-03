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
Needs numpy + scipy (body_fit for the GLB reader).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SCHEMA = 1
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
    face already had its role), requested, noop, roles}.
    EditsError: wrong schema / lod, painted on another GLB (sha256), face index out of range, face_count mismatch, unknown role."""
    import body_fit as bf
    module_dir = Path(module_dir)
    data = read(module_dir, lod)
    if data is None:
        return None
    path = edits_path(module_dir, lod)
    if data.get('schema') != SCHEMA:
        raise EditsError(f'{path}: schema {data.get("schema")!r}, expected {SCHEMA}')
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
    n = len(roles)
    if data.get('face_count') is not None and data['face_count'] != n:
        raise EditsError(f'{path}: face_count {data["face_count"]}, {src.name} has {n} triangles')
    faces = data.get('faces') or {}
    if not isinstance(faces, dict):
        raise EditsError(f'{path}: `faces` must map face index -> role')
    if not faces:
        return None
    allowed = set(allowed_roles(module_dir, set(roles)))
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
            'requested': len(faces), 'noop': noop, 'roles': sorted(set(out.values()))}


def edited_roles(roles, edits):
    """Per-triangle roles with the edits applied (a new list)."""
    out = list(roles)
    for i, role in (edits or {}).get('faces', {}).items():
        out[i] = role
    return out


def lod_mesh_review(module_dir, lod, manifest=None, glb=None):
    """(V, F) of the LOD GLB in the review frame of prep.npz (unwelded: each primitive's own vertices; F in face-index order)."""
    import numpy as np
    import body_fit as bf
    module_dir = Path(module_dir)
    manifest = manifest or json.loads((module_dir / 'reduced' / 'manifest.json').read_text(encoding='utf-8-sig'))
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
        self.V, self.F = lod_mesh_review(module_dir, lod, glb=glb)
        self.roles_before = np.array(glb_roles(glb), dtype=object)
        self.edited = np.zeros(len(self.F), bool)
        self.role_after = self.roles_before.copy()
        for i, role in ((self.edits or {}).get('faces') or {}).items():
            self.edited[i] = True
            self.role_after[i] = role

    def map_faces(self, v, f):
        """(hp face indices that land on an edited LOD face, the LOD face index of each, distance in review units)."""
        import numpy as np
        from scipy.spatial import cKDTree
        v, f = np.asarray(v, np.float64), np.asarray(f, np.int64)
        if not self.edited.any() or not len(f):
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
        A, B, C = self.V[self.F[:, 0]], self.V[self.F[:, 1]], self.V[self.F[:, 2]]
        cen = (A + B + C) / 3
        nrm = np.cross(B - A, C - A)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-20)
        hc = v[f].mean(1)
        hn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
        hn /= np.maximum(np.linalg.norm(hn, axis=1, keepdims=True), 1e-20)
        # candidates: hp faces near an edited LOD face (its centroid within NEAR_FACTOR x its longest edge)
        ed = np.flatnonzero(self.edited)
        edge = np.max(np.stack([np.linalg.norm(B - A, axis=1), np.linalg.norm(C - B, axis=1), np.linalg.norm(A - C, axis=1)], 1), 1)
        reach = float(edge[ed].max()) * NEAR_FACTOR
        near = cKDTree(cen[ed]).query(hc, k=1, distance_upper_bound=reach)[0]
        cand = np.flatnonzero(np.isfinite(near))
        if not len(cand):
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0)
        k = min(CANDIDATES, len(self.F))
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
        on = self.edited[best]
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


def write_edited_glb(src, dst, roles):
    """Copy of the labelled LOD GLB `src` at `dst` with per-triangle `roles` (face-index order): one primitive per run of consecutive triangles
    with the same role, in the original order, so the triangle order (the face index, every *_glb_order array of the colours npz) is
    unchanged; each primitive gets its own POSITION (+ NORMAL) data. Materials: the source's, plus a plain one per new role name.
    Returns the number of primitives."""
    import os
    import struct
    import numpy as np
    import body_fit as bf
    glb = bf.Glb(src)
    names = [m.get('name') for m in glb.js.get('materials', [])]
    mats = [dict(m) for m in glb.js.get('materials', [])]
    tri, nrm = [], []
    for k in range(len(glb.prims)):
        m = glb.prims[k]['matrix']
        p = glb.positions(k) @ m[:3, :3].T + m[:3, 3]
        n = glb.normals(k)
        for row in glb.triangles(k):
            tri.append(p[row])
            nrm.append(n[row] @ m[:3, :3].T if n is not None else None)
    if len(tri) != len(roles):
        raise EditsError(f'{src}: {len(tri)} triangles, {len(roles)} roles')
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
