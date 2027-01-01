"""Lossless automatic yaw straightening for image-to-3D GLB meshes.

Multi-view Tripo generations (Tripo3D H3.1 on Formy3D, and ~5% of Tripo Studio H3.0 runs) can come out rigidly
rotated +12..+28 degrees around the vertical axis because our 45-degree three-quarter views sit in the Left/Right
slots. That breaks `wearcut.py` (max mirror-plane tilt 10 deg), blocks `colour_lod.py` (`0p4c`/`0p2c`), and exceeds
`align_body.py`'s +-5 deg Stage-1 rotation cap.

This module fits the vertical mirror-symmetry plane (yaw + offset, pitch = 0) directly on the GLB's world-space
surface samples and, when the fit is confident and `min_yaw_deg <= |yaw| <= max_yaw_deg`, rotates the GLB's scene
root node(s) by `-yaw` around glTF `+Y` (`+Z` in Blender) without touching the binary vertex/texture buffer.

CLI:
    python -X utf8 tools/tripo_pipeline/straighten_glb.py <in.glb> [--out <out.glb> | --in-place] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
import time
from pathlib import Path

try:
    import numpy as np
    from scipy.spatial import cKDTree
    HAVE_NUMERIC = True
except ImportError:
    np = None
    cKDTree = None
    HAVE_NUMERIC = False

GLB_MAGIC = 0x46546C67
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942

# Defaults calibrated against wearcut/plane.json across Formy3D H3.1, Tripo Studio H3.0, and Hyper3D Gen-2.5.
DEFAULT_MIN_YAW_DEG = 3.0       # models already within +-3 deg of straight are never touched
DEFAULT_MAX_YAW_DEG = 35.0      # refuse implausible angles (e.g. 90-deg misorientation or bogus fit)
DEFAULT_MAX_COST = 0.045        # trimmed mean mirror error in height=2 normalized units (< 2.25% of height)
DEFAULT_MAX_COST_RATIO = 0.80   # rotation must cut mirror error by at least 20% relative to yaw = 0
DEFAULT_TRIM = 0.80             # matches symmetry.py TRIM = 0.8 (ignores one-sided boot / gauntlet)
REF_SAMPLES = 15000
COARSE_QUERY_SAMPLES = 1000
FINE_QUERY_SAMPLES = 2500
MAX_AREA_TRIS = 200000
MIN_VERTICES = 200


# --------------------------------------------------------------------------- pure-Python lossless GLB rotation

def _quat_mul(a, b):
    """Hamilton product of two glTF [x, y, z, w] quaternions."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _rotate_vec_y(v, c, s):
    """Rotate 3D vector [x, y, z] around glTF +Y by angle with cos=c, sin=s."""
    return [c * v[0] + s * v[2], v[1], -s * v[0] + c * v[2]]


def rotate_glb_y(data: bytes, degrees: float) -> bytes:
    """Apply a pure-JSON rotation around glTF +Y (`+Z` in Blender) to a binary glTF (GLB).

    Composes directly onto the active scene's root node(s) so Blender's `transform_apply` bakes it onto the mesh
    without re-encoding the binary buffer (positions, UVs, normals, textures stay bit-for-bit identical).
    """
    if not degrees or abs(degrees) < 1e-9:
        return data
    if len(data) < 20 or data[:4] != b'glTF':
        raise ValueError('not a binary glTF (GLB)')
    json_len, json_type = struct.unpack('<II', data[12:20])
    if json_type != CHUNK_JSON:
        raise ValueError('first GLB chunk is not JSON')
    gltf = json.loads(data[20:20 + json_len].decode('utf-8'))
    rest = data[20 + json_len:]
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    qy = [0.0, math.sin(rad / 2.0), 0.0, math.cos(rad / 2.0)]
    nodes = gltf.get('nodes') or []
    scenes = gltf.get('scenes') or []
    scene_idx = gltf.get('scene', 0)
    roots = list(scenes[scene_idx].get('nodes', [])) if 0 <= scene_idx < len(scenes) else list(range(len(nodes)))
    for idx in roots:
        if not (0 <= idx < len(nodes)):
            continue
        node = nodes[idx]
        if 'matrix' in node and len(node['matrix']) == 16:
            m = node['matrix']
            out = list(m)
            for col in range(4):
                x, y, z = m[col * 4], m[col * 4 + 1], m[col * 4 + 2]
                out[col * 4] = c * x + s * z
                out[col * 4 + 1] = y
                out[col * 4 + 2] = -s * x + c * z
            node['matrix'] = out
        else:
            if 'translation' in node and len(node['translation']) == 3:
                node['translation'] = _rotate_vec_y(node['translation'], c, s)
            prev = node.get('rotation', [0.0, 0.0, 0.0, 1.0])
            node['rotation'] = _quat_mul(qy, prev)
    chunk = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
    pad = (-len(chunk)) % 4
    if pad:
        chunk += b' ' * pad
    total = 12 + 8 + len(chunk) + len(rest)
    header = struct.pack('<III', GLB_MAGIC, struct.unpack('<I', data[4:8])[0], total)
    return header + struct.pack('<II', len(chunk), CHUNK_JSON) + chunk + rest


# --------------------------------------------------------------------------- glTF geometry loader (numpy)

def _parse_glb(data: bytes):
    if len(data) < 20 or data[:4] != b'glTF':
        raise ValueError('not a binary glTF (GLB)')
    json_len, json_type = struct.unpack('<II', data[12:20])
    if json_type != CHUNK_JSON or 20 + json_len > len(data):
        raise ValueError('invalid GLB JSON chunk')
    gltf = json.loads(data[20:20 + json_len].decode('utf-8'))
    bin_off = 20 + json_len
    bin_buf = b''
    while bin_off + 8 <= len(data):
        clen, ctype = struct.unpack('<II', data[bin_off:bin_off + 8])
        cstart = bin_off + 8
        cend = cstart + clen
        if cend > len(data):
            break
        if ctype == CHUNK_BIN:
            bin_buf = memoryview(data)[cstart:cend]
            break
        bin_off = cend
    return gltf, bin_buf


def _node_matrix(node):
    if 'matrix' in node and len(node['matrix']) == 16:
        # glTF stores 4x4 matrices column-major
        return np.array(node['matrix'], dtype=np.float64).reshape((4, 4)).T
    m = np.eye(4, dtype=np.float64)
    if 'scale' in node and len(node['scale']) == 3:
        sx, sy, sz = node['scale']
        m = np.diag([float(sx), float(sy), float(sz), 1.0])
    if 'rotation' in node and len(node['rotation']) == 4:
        x, y, z, w = [float(v) for v in node['rotation']]
        n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
        x, y, z, w = x / n, y / n, z / n, w / n
        r = np.array([
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0.0],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0.0],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ], dtype=np.float64)
        m = r @ m
    if 'translation' in node and len(node['translation']) == 3:
        t = np.eye(4, dtype=np.float64)
        t[:3, 3] = [float(v) for v in node['translation']]
        m = t @ m
    return m


def _read_accessor(gltf, bin_buf, acc_idx):
    acc = gltf['accessors'][acc_idx]
    if 'bufferView' not in acc or 'sparse' in acc:
        raise ValueError('unsupported sparse/empty accessor')
    bv = gltf['bufferViews'][acc['bufferView']]
    comp_map = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
    type_counts = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}
    dtype = np.dtype(comp_map[acc['componentType']]).newbyteorder('<')
    ncomp = type_counts[acc['type']]
    count = int(acc['count'])
    offset = int(bv.get('byteOffset', 0)) + int(acc.get('byteOffset', 0))
    elem_bytes = dtype.itemsize * ncomp
    stride = int(bv.get('byteStride', elem_bytes)) or elem_bytes
    if stride == elem_bytes:
        arr = np.frombuffer(bin_buf, dtype=dtype, count=count * ncomp, offset=offset)
        return arr.reshape((count, ncomp)) if ncomp > 1 else arr
    # Strided buffer view
    raw = np.frombuffer(bin_buf, dtype=np.uint8, count=(count - 1) * stride + elem_bytes, offset=offset)
    view = np.lib.stride_tricks.as_strided(raw, shape=(count, elem_bytes), strides=(stride, 1))
    arr = np.ascontiguousarray(view).view(dtype)
    return arr.reshape((count, ncomp)) if ncomp > 1 else arr.reshape((count,))


def load_glb_mesh_blender_frame(data: bytes):
    """Return (verts_f32, tris_i32) in Blender coordinates (bx = gx, by = -gz, bz = gy), world-transformed."""
    gltf, bin_buf = _parse_glb(data)
    if not bin_buf:
        raise ValueError('GLB has no BIN chunk')
    nodes = gltf.get('nodes') or []
    meshes = gltf.get('meshes') or []
    scenes = gltf.get('scenes') or []
    scene_idx = gltf.get('scene', 0)
    roots = list(scenes[scene_idx].get('nodes', [])) if 0 <= scene_idx < len(scenes) else list(range(len(nodes)))

    v_parts, f_parts = [], []
    v_offset = 0

    def walk(node_idx, parent_m):
        nonlocal v_offset
        node = nodes[node_idx]
        m = parent_m @ _node_matrix(node)
        if 'mesh' in node:
            mesh = meshes[node['mesh']]
            rot_scale = m[:3, :3].T.astype(np.float64)
            trans = m[:3, 3].astype(np.float64)
            for prim in mesh.get('primitives') or []:
                mode = prim.get('mode', 4)
                if mode != 4:  # TRIANGLES only
                    continue
                pos_idx = (prim.get('attributes') or {}).get('POSITION')
                if pos_idx is None:
                    continue
                pos = _read_accessor(gltf, bin_buf, pos_idx).astype(np.float64, copy=False)
                world = pos @ rot_scale + trans
                # glTF (+X right, +Y up, +Z front) -> Blender (+X right, -Y front, +Z up)
                bx = world[:, 0]
                by = -world[:, 2]
                bz = world[:, 1]
                v_bl = np.column_stack((bx, by, bz)).astype(np.float32)
                if 'indices' in prim:
                    idx = _read_accessor(gltf, bin_buf, prim['indices']).astype(np.int64, copy=False)
                    n_tri = len(idx) // 3
                    tris = idx[:n_tri * 3].reshape((n_tri, 3)) + v_offset
                else:
                    n_tri = len(v_bl) // 3
                    tris = np.arange(n_tri * 3, dtype=np.int64).reshape((n_tri, 3)) + v_offset
                v_parts.append(v_bl)
                f_parts.append(tris)
                v_offset += len(v_bl)
        for child in node.get('children') or []:
            walk(child, m)

    eye = np.eye(4, dtype=np.float64)
    for r in roots:
        if 0 <= r < len(nodes):
            walk(r, eye)
    if not v_parts:
        raise ValueError('GLB has no triangle mesh')
    verts = np.vstack(v_parts)
    tris = np.vstack(f_parts) if f_parts else np.zeros((0, 3), dtype=np.int64)
    return verts, tris


# --------------------------------------------------------------------------- symmetry yaw fitting

def _sample_surface(verts, tris, n_samples, rng):
    """Area-weighted uniform surface sampling (fast float32 cross products; subsamples >200k tris cleanly)."""
    if len(tris) == 0:
        idx = rng.integers(0, len(verts), size=n_samples)
        return verts[idx].astype(np.float64)
    if len(tris) > MAX_AREA_TRIS:
        pick = rng.integers(0, len(tris), size=MAX_AREA_TRIS)
        tris_sub = tris[pick]
    else:
        tris_sub = tris
    a = verts[tris_sub[:, 0]]
    e1 = verts[tris_sub[:, 1]] - a
    e2 = verts[tris_sub[:, 2]] - a
    cross = np.cross(e1, e2)
    areas = 0.5 * np.sqrt(np.einsum('ij,ij->i', cross, cross))
    total = float(areas.sum(dtype=np.float64))
    if total <= 1e-12:
        idx = rng.integers(0, len(verts), size=n_samples)
        return verts[idx].astype(np.float64)
    cdf = np.cumsum(areas, dtype=np.float64)
    cdf /= cdf[-1]
    u = rng.random(n_samples)
    tri_ids = np.searchsorted(cdf, u, side='right')
    tri_ids = np.minimum(tri_ids, len(tris_sub) - 1)
    r1 = np.sqrt(rng.random(n_samples))
    r2 = rng.random(n_samples)
    w0 = (1.0 - r1)[:, None]
    w1 = (r1 * (1.0 - r2))[:, None]
    w2 = (r1 * r2)[:, None]
    p0 = verts[tris_sub[tri_ids, 0]].astype(np.float64)
    p1 = verts[tris_sub[tri_ids, 1]].astype(np.float64)
    p2 = verts[tris_sub[tri_ids, 2]].astype(np.float64)
    return w0 * p0 + w1 * p1 + w2 * p2


def measure_yaw(data: bytes, *, trim: float = DEFAULT_TRIM,
                min_yaw_deg: float = DEFAULT_MIN_YAW_DEG,
                max_yaw_deg: float = DEFAULT_MAX_YAW_DEG,
                max_cost: float = DEFAULT_MAX_COST,
                max_cost_ratio: float = DEFAULT_MAX_COST_RATIO) -> dict:
    """Measure the mirror-plane yaw (degrees, Blender +Z / glTF +Y) of a GLB mesh.

    Returns a dict with:
      yaw_deg          fitted mirror plane yaw (positive = CCW from above, same sign as symmetry.py)
      rotate_deg       angle to pass to rotate_glb_y() to straighten (-yaw_deg when applied, else 0.0)
      should_rotate    bool (all safety guards passed)
      reason           human-readable status / guard outcome
      cost_zero        trimmed mirror error at yaw = 0 (height = 2 normalized units)
      cost_best        trimmed mirror error at fitted yaw
      cost_ratio       cost_best / cost_zero
      seconds          elapsed time
    """
    if not HAVE_NUMERIC:
        raise RuntimeError('straighten_glb.measure_yaw requires numpy and scipy')
    t0 = time.monotonic()
    verts, tris = load_glb_mesh_blender_frame(data)
    if len(verts) < MIN_VERTICES or len(tris) < 100:
        return {'yaw_deg': 0.0, 'rotate_deg': 0.0, 'should_rotate': False,
                'reason': f'too few vertices/triangles ({len(verts)}v/{len(tris)}f)',
                'vertices': len(verts), 'triangles': len(tris), 'seconds': round(time.monotonic() - t0, 3)}
    low = verts.min(axis=0).astype(np.float64)
    high = verts.max(axis=0).astype(np.float64)
    height = float(high[2] - low[2])
    if height <= 1e-6:
        return {'yaw_deg': 0.0, 'rotate_deg': 0.0, 'should_rotate': False,
                'reason': 'degenerate height', 'seconds': round(time.monotonic() - t0, 3)}
    origin = 0.5 * (low + high)
    origin[2] = low[2]
    scale = 2.0 / height
    verts_norm = ((verts.astype(np.float64) - origin) * scale).astype(np.float32)

    rng = np.random.default_rng(20261226)
    ref_pts = _sample_surface(verts_norm, tris, REF_SAMPLES, rng)
    q_fine = _sample_surface(verts_norm, tris, FINE_QUERY_SAMPLES, rng)
    q_coarse = q_fine[:COARSE_QUERY_SAMPLES]
    tree = cKDTree(ref_pts)
    k_coarse = max(1, int(trim * len(q_coarse)))
    k_fine = max(1, int(trim * len(q_fine)))

    def eval_cost(yaw_rad: float, d: float, pts=q_fine, k=k_fine) -> float:
        nx, ny = math.cos(yaw_rad), math.sin(yaw_rad)
        signed = pts[:, 0] * nx + pts[:, 1] * ny - d
        reflected = pts.copy()
        reflected[:, 0] -= 2.0 * signed * nx
        reflected[:, 1] -= 2.0 * signed * ny
        dists, _ = tree.query(reflected, workers=1)
        return float(np.partition(dists, k - 1)[:k].mean())

    def best_d_for_yaw(yaw_rad: float, offsets=(-0.03, 0.0, 0.03), pts=q_coarse, k=k_coarse):
        nx, ny = math.cos(yaw_rad), math.sin(yaw_rad)
        med = float(np.median(pts[:, 0] * nx + pts[:, 1] * ny))
        best_c, best_d = float('inf'), med
        for off in offsets:
            d = med + float(off)
            c = eval_cost(yaw_rad, d, pts, k)
            if c < best_c:
                best_c, best_d = c, d
        return best_c, best_d

    # Baseline at yaw = 0 (fine query points, refined over offset d only)
    cost_zero, d_zero = best_d_for_yaw(0.0, offsets=np.arange(-0.08, 0.081, 0.02), pts=q_fine, k=k_fine)
    step_d = 0.01
    while step_d >= 5e-4:
        improved = False
        for sgn in (1.0, -1.0):
            c = eval_cost(0.0, d_zero + sgn * step_d)
            if c < cost_zero - 1e-9:
                cost_zero, d_zero, improved = c, d_zero + sgn * step_d, True
                break
        if not improved:
            step_d *= 0.5

    # Coarse scan over [-max_yaw_deg - 5, +max_yaw_deg + 5] every 3.0 deg so out-of-range tilts are detected honestly
    scan_limit = max_yaw_deg + 5.0
    best_coarse = (float('inf'), 0.0, d_zero)
    for deg in np.arange(-scan_limit, scan_limit + 1e-9, 3.0):
        rad = math.radians(float(deg))
        c, d = best_d_for_yaw(rad)
        if c < best_coarse[0]:
            best_coarse = (c, rad, d)

    # Coordinate pattern refinement on fine points around both the best coarse start and yaw = 0
    coarse_fine_c = eval_cost(best_coarse[1], best_coarse[2])
    candidates = []
    for c0, y0, d0 in ((coarse_fine_c, best_coarse[1], best_coarse[2]), (cost_zero, 0.0, d_zero)):
        yaw_r, d_val, cur = y0, d0, c0
        steps = [math.radians(1.5), 0.01]
        for _ in range(50):
            improved = False
            for idx in (0, 1):
                for sgn in (1.0, -1.0):
                    nyaw = yaw_r + (sgn * steps[0] if idx == 0 else 0.0)
                    nd = d_val + (sgn * steps[1] if idx == 1 else 0.0)
                    c = eval_cost(nyaw, nd)
                    if c < cur - 1e-9:
                        cur, yaw_r, d_val, improved = c, nyaw, nd, True
                        break
            if not improved:
                steps[0] *= 0.5
                steps[1] *= 0.5
                if steps[0] < math.radians(0.05) and steps[1] < 5e-4:
                    break
        candidates.append((cur, yaw_r, d_val))

    cost_best, yaw_best_rad, d_best = min(candidates, key=lambda item: item[0])
    yaw_deg = math.degrees(yaw_best_rad)
    ratio = cost_best / max(cost_zero, 1e-12)

    should_rotate = False
    if abs(yaw_deg) < min_yaw_deg:
        reason = f'already straight ({yaw_deg:+.2f} deg < {min_yaw_deg} deg)'
    elif abs(yaw_deg) > max_yaw_deg:
        reason = f'fitted yaw {yaw_deg:+.2f} deg exceeds max_yaw_deg ({max_yaw_deg} deg); refused'
    elif cost_best > max_cost:
        reason = f'mirror error {cost_best:.4f} exceeds max_cost ({max_cost}); fit not trusted'
    elif ratio > max_cost_ratio:
        reason = f'insufficient improvement (ratio {ratio:.2f} > {max_cost_ratio}); skipped'
    else:
        should_rotate = True
        reason = f'straighten by {-yaw_deg:+.2f} deg (cost {cost_zero:.4f} -> {cost_best:.4f}, ratio {ratio:.2f})'

    return {
        'yaw_deg': round(yaw_deg, 3),
        'offset': round(d_best, 5),
        'rotate_deg': round(-yaw_deg, 3) if should_rotate else 0.0,
        'should_rotate': should_rotate,
        'reason': reason,
        'cost_zero': round(cost_zero, 5),
        'cost_best': round(cost_best, 5),
        'cost_ratio': round(ratio, 4),
        'vertices': int(len(verts)),
        'triangles': int(len(tris)),
        'seconds': round(time.monotonic() - t0, 3),
    }


def straighten_bytes(data: bytes, **kwargs):
    """Return (possibly_rotated_bytes, info_dict). Never raises on invalid/tiny GLBs."""
    try:
        info = measure_yaw(data, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return data, {'yaw_deg': 0.0, 'rotate_deg': 0.0, 'should_rotate': False, 'applied': False, 'reason': f'skipped ({exc})'}
    if info.get('should_rotate') and abs(info.get('rotate_deg', 0.0)) >= 1e-6:
        try:
            rotated = rotate_glb_y(data, info['rotate_deg'])
            info['applied'] = True
            return rotated, info
        except Exception as exc:  # noqa: BLE001
            info['should_rotate'] = False
            info['applied'] = False
            info['reason'] = f'rotate failed ({exc})'
            return data, info
    info['applied'] = False
    return data, info


def straighten_file(src, dst=None, *, dry_run: bool = False, **kwargs) -> dict:
    """Measure and optionally straighten a GLB file.

    - If `dst` is None: modifies `src` atomically in-place (breaks any hard link cleanly via temp file + os.replace!).
    - If `dst` is given: writes `dst` only if `should_rotate` is True (or copies if `dst != src`? Caller handles copy/link).
    """
    src = Path(src)
    data = src.read_bytes()
    out_bytes, info = straighten_bytes(data, **kwargs)
    info['source'] = str(src)
    if dry_run or not info.get('applied'):
        return info
    target = Path(dst) if dst is not None else src
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f'{target.name}.{os.getpid()}.tmp')
    tmp.write_bytes(out_bytes)
    os.replace(tmp, target)
    info['written'] = str(target)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description='Losslessly straighten a yaw-tilted GLB around glTF +Y.')
    ap.add_argument('glb', help='Input GLB path')
    ap.add_argument('--out', help='Write straightened GLB here (only when rotation is applied)')
    ap.add_argument('--in-place', action='store_true', help='Replace input GLB atomically when rotation is applied')
    ap.add_argument('--dry-run', action='store_true', help='Measure only; write nothing')
    ap.add_argument('--min-yaw', type=float, default=DEFAULT_MIN_YAW_DEG)
    ap.add_argument('--max-yaw', type=float, default=DEFAULT_MAX_YAW_DEG)
    ap.add_argument('--json', action='store_true', help='Print machine-readable JSON result')
    a = ap.parse_args(argv)
    dry = a.dry_run or (not a.in_place and not a.out)
    info = straighten_file(a.glb, dst=a.out if not a.in_place else None, dry_run=dry,
                           min_yaw_deg=a.min_yaw, max_yaw_deg=a.max_yaw)
    if a.json:
        print(json.dumps(info))
    else:
        print(f'{Path(a.glb).name}: yaw={info.get("yaw_deg", 0):+.2f} deg -> {info.get("reason")} ({info.get("seconds", 0)}s)')


if __name__ == '__main__':
    main()
