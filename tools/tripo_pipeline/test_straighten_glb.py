"""Unit tests for tools/tripo_pipeline/straighten_glb.py and Formy3D Preview v2 backend integration."""
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest

import numpy as np

TRIPO = Path(__file__).resolve().parent
ROOT = TRIPO.parents[1]
V2 = ROOT / 'tools' / 'preview' / 'v2'
HYPER3D = ROOT / 'tools' / 'hyper3d_pipeline'
for p in (str(TRIPO), str(V2), str(HYPER3D)):
    if p not in sys.path:
        sys.path.insert(0, p)

import straighten_glb as sg  # noqa: E402
import rodin_backend as rb  # noqa: E402


def _make_symmetric_humanoid_glb(yaw_deg: float = 0.0, asymmetric_boot: bool = True) -> bytes:
    """Build a valid multi-box symmetric T-pose humanoid GLB (glTF Y-up, +Z front), optionally rotated by yaw_deg."""
    verts = []
    tris = []

    def add_box(cx, cy, cz, sx, sy, sz, n=3):
        # Subdivided box so we easily clear MIN_VERTICES and have rich surface geometry
        base = len(verts)
        # 6 faces, each n x n grid
        faces = [
            ((1, 0, 0), (0, 1, 0), (0, 0, 1), sz),    # +Z
            ((-1, 0, 0), (0, 1, 0), (0, 0, -1), sz),  # -Z
            ((0, 0, -1), (0, 1, 0), (1, 0, 0), sx),   # +X
            ((0, 0, 1), (0, 1, 0), (-1, 0, 0), sx),   # -X
            ((1, 0, 0), (0, 0, -1), (0, 1, 0), sy),   # +Y
            ((1, 0, 0), (0, 0, 1), (0, -1, 0), sy),   # -Y
        ]
        ext = (sx, sy, sz)
        for u, v, w, _ in faces:
            start = len(verts)
            for j in range(n + 1):
                for i in range(n + 1):
                    fu = (i / n - 0.5) * 2.0
                    fv = (j / n - 0.5) * 2.0
                    px = cx + (u[0] * fu + v[0] * fv + w[0]) * ext[0]
                    py = cy + (u[1] * fu + v[1] * fv + w[1]) * ext[1]
                    pz = cz + (u[2] * fu + v[2] * fv + w[2]) * ext[2]
                    verts.append((px, py, pz))
            for j in range(n):
                for i in range(n):
                    a = start + j * (n + 1) + i
                    b = a + 1
                    c = a + (n + 1)
                    d = c + 1
                    tris.append((a, b, d))
                    tris.append((a, d, c))

    # Torso, head, two arms, two legs in glTF Y-up (+Z front, +X right)
    add_box(0.0, 1.15, 0.0, 0.22, 0.35, 0.12)      # torso
    add_box(0.0, 1.65, 0.02, 0.11, 0.14, 0.12)     # head
    add_box(-0.55, 1.35, 0.0, 0.33, 0.06, 0.06)    # left/right arms
    add_box(+0.55, 1.35, 0.0, 0.33, 0.06, 0.06)
    add_box(-0.14, 0.45, 0.0, 0.09, 0.40, 0.09)    # legs
    add_box(+0.14, 0.45, 0.0, 0.09, 0.40, 0.09)
    if asymmetric_boot:
        add_box(-0.14, 0.12, 0.05, 0.13, 0.12, 0.16)  # chunky one-sided right boot (should be trimmed!)

    v_arr = np.asarray(verts, dtype=np.float32)
    f_arr = np.asarray(tris, dtype=np.uint32)
    if yaw_deg:
        rad = math.radians(yaw_deg)
        c, s = math.cos(rad), math.sin(rad)
        x = c * v_arr[:, 0] + s * v_arr[:, 2]
        z = -s * v_arr[:, 0] + c * v_arr[:, 2]
        v_arr = np.column_stack((x, v_arr[:, 1], z)).astype(np.float32)

    pos_bytes = v_arr.tobytes()
    idx_bytes = f_arr.tobytes()
    uv_bytes = np.zeros((len(v_arr), 2), dtype=np.float32).tobytes()
    bin_data = pos_bytes + idx_bytes + uv_bytes
    bin_pad = (-len(bin_data)) % 4
    bin_data += b'\x00' * bin_pad

    gltf = {
        'asset': {'version': '2.0'},
        'scene': 0,
        'scenes': [{'nodes': [0]}],
        'nodes': [{'mesh': 0}],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0, 'TEXCOORD_0': 2}, 'indices': 1, 'material': 0}]}],
        'materials': [{'pbrMetallicRoughness': {'baseColorTexture': {'index': 0}}}],
        'textures': [{'source': 0}],
        'images': [{'mimeType': 'image/png', 'uri': 'data:image/png;base64,iVBORw0KGgo='}],
        'buffers': [{'byteLength': len(bin_data)}],
        'bufferViews': [
            {'buffer': 0, 'byteOffset': 0, 'byteLength': len(pos_bytes)},
            {'buffer': 0, 'byteOffset': len(pos_bytes), 'byteLength': len(idx_bytes)},
            {'buffer': 0, 'byteOffset': len(pos_bytes) + len(idx_bytes), 'byteLength': len(uv_bytes)},
        ],
        'accessors': [
            {'bufferView': 0, 'componentType': 5126, 'count': len(v_arr), 'type': 'VEC3',
             'min': v_arr.min(axis=0).tolist(), 'max': v_arr.max(axis=0).tolist()},
            {'bufferView': 1, 'componentType': 5125, 'count': f_arr.size, 'type': 'SCALAR'},
            {'bufferView': 2, 'componentType': 5126, 'count': len(v_arr), 'type': 'VEC2'},
        ],
    }
    chunk = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
    chunk += b' ' * ((-len(chunk)) % 4)
    total = 12 + 8 + len(chunk) + 8 + len(bin_data)
    return (struct.pack('<III', sg.GLB_MAGIC, 2, total)
            + struct.pack('<II', len(chunk), sg.CHUNK_JSON) + chunk
            + struct.pack('<II', len(bin_data), sg.CHUNK_BIN) + bin_data)


class StraightenGlbTests(unittest.TestCase):
    def test_straightens_positive_18_deg_yaw_with_asymmetric_boot(self):
        raw = _make_symmetric_humanoid_glb(yaw_deg=18.0, asymmetric_boot=True)
        out, info = sg.straighten_bytes(raw)
        self.assertTrue(info['applied'], info)
        self.assertAlmostEqual(info['yaw_deg'], 18.0, delta=0.6)
        self.assertAlmostEqual(info['rotate_deg'], -18.0, delta=0.6)
        after = sg.measure_yaw(out)
        self.assertLess(abs(after['yaw_deg']), 0.6, after)
        self.assertFalse(after['should_rotate'])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'straight.glb'
            p.write_bytes(out)
            self.assertEqual(rb.inspect_glb(p)['problems'], [])

    def test_leaves_straight_mesh_untouched(self):
        raw = _make_symmetric_humanoid_glb(yaw_deg=1.0, asymmetric_boot=True)
        out, info = sg.straighten_bytes(raw)
        self.assertFalse(info['applied'])
        self.assertEqual(out, raw)

    def test_handles_invalid_bytes_safely(self):
        out, info = sg.straighten_bytes(b'not a glb')
        self.assertFalse(info['applied'])
        self.assertEqual(out, b'not a glb')

    def test_in_place_breaks_hard_link_without_modifying_original(self):
        raw = _make_symmetric_humanoid_glb(yaw_deg=16.0)
        with tempfile.TemporaryDirectory() as td:
            orig = Path(td) / 'glb_raw.glb'
            link = Path(td) / 'source.glb'
            orig.write_bytes(raw)
            os.link(orig, link)
            info = sg.straighten_file(link)
            self.assertTrue(info['applied'])
            self.assertEqual(orig.read_bytes(), raw)  # raw download untouched!
            self.assertNotEqual(link.read_bytes(), raw)
            self.assertLess(abs(sg.measure_yaw(link.read_bytes())['yaw_deg']), 0.6)


class Formy3dV2IntegrationTests(unittest.TestCase):
    def test_settings_services_credits_and_estimate_support_formy3d(self):
        import credits
        import run_estimate
        import services
        import settings
        self.assertIn('formy3d', settings.TRIPO_MODES)
        self.assertEqual(settings.validate({'tripo': 'formy3d'}), {'tripo': 'formy3d'})
        self.assertEqual(services.CONVERT_TRIPO_FLAGS['formy3d'], ['--backend', 'formy3d'])
        cfg = {**settings.defaults(), 'tripo': 'formy3d'}
        cmd = services.SERVICES['convert'].command(cfg)
        self.assertEqual(services.backend_flags(cmd), ['--backend', 'formy3d'])
        self.assertTrue(services._tripo_differs(services.SERVICES['convert'], cfg,
                                                services.SERVICES['convert'].command({**cfg, 'tripo': 'auto'})))
        self.assertIn('Formy3D', credits.TRIPO_TEXTS['formy3d'])
        scan = {'computed_at': '2026-12-26T19:00:00+00:00',
                'ready': {'jobs': 2, 'modules': 5}, 'coming': {'jobs': 1, 'modules': 3},
                'monsters': {'queued': 0, 'failed_retryable': 0}, 'errors': [],
                'costs': {'tripo': 25, 'hyper3d': 0.5, 'formy3d': 100.0, 'monster': 1.0, 'pixal3d_seconds': 270}}
        est = run_estimate.build(scan, {'mode': 'formy3d'}, {})
        self.assertEqual(est['tripo_mode'], 'formy3d')
        self.assertEqual(est['ready']['formy3d_credits'], 500.0)
        self.assertEqual(est['total']['formy3d_modules'], 8)
        self.assertEqual(est['total']['formy3d_credits'], 800.0)
        self.assertEqual(est['total']['credits'], 800.0)


if __name__ == '__main__':
    unittest.main()
