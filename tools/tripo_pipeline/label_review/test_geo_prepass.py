"""Unit tests for geo_prepass, 102-dim mesh_features, clearance rendering classes, and structured patches."""
from pathlib import Path
import sys
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agent_tool as AT  # noqa: E402
import geo_prepass as GP  # noqa: E402


class _FakeLod:
    """Minimal synthetic 4-face manifold strip for deterministic geo_prepass tests."""

    def __init__(self, roles, orig, source, body_part, s_deg):
        self.n = len(orig)
        self.roles = list(roles)
        self.orig = np.array(orig, dtype=object)
        self.source = np.array(source, dtype=object)
        self.body_part = np.array(body_part, dtype=object)
        # 4 triangles in a chain: (0,1), (1,2), (2,3)
        self.P = np.array([[0, 1], [1, 2], [2, 3]], dtype=np.int64)
        self.S = np.array(s_deg, dtype=np.float64)
        self.L = np.ones(3, dtype=np.float64)
        self.area = np.ones(self.n, dtype=np.float64)
        self.h = 1.0
        self.centroid = np.array([[0, i * 0.1, 0] for i in range(self.n)], dtype=np.float64)
        self.normal = np.tile([0.0, 0.0, 1.0], (self.n, 1))
        self.v = np.zeros((self.n * 3, 3), dtype=np.float64)
        self.f = np.arange(self.n * 3, dtype=np.int64).reshape(self.n, 3)
        self.nb = [[] for _ in range(self.n)]
        for (a, b), ln in zip(self.P, self.L):
            self.nb[int(a)].append((int(b), float(ln)))
            self.nb[int(b)].append((int(a), float(ln)))


class GeoPrepassTest(unittest.TestCase):
    def test_release_prior_rgb_grows_across_connected_garment_faces(self):
        lod = _FakeLod(
            roles=['base', 'primary', 'secondary'],
            orig=['primary', 'base', 'base', 'base'],
            source=['texture', 'prior', 'prior', 'prior'],
            body_part=['thigh_stretch.l', 'leg_stretch.l', 'leg_stretch.l', 'leg_stretch.l'],
            s_deg=[5.0, 5.0, 5.0],
        )
        geo = {
            'base_aligned': True,
            'raw_rgb_role': np.array(['primary', 'primary', 'secondary', 'base'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.85, 0.80, 0.9], dtype=np.float32),
            'd_base': np.array([0.04, 0.04, 0.04, 0.0], dtype=np.float32),
            'd_base_excess': np.array([0.02, 0.02, 0.02, -0.02], dtype=np.float32),
            'base_ndot': np.array([0.9, 0.9, 0.9, 0.9], dtype=np.float32),
            'back_ray_garment': np.array([False, False, False, False]),
            'back_ray_role': np.array(['none', 'none', 'none', 'none'], dtype=object),
        }
        res = GP.propose_fixes(lod, lod.orig, geo, module='body_armor')
        self.assertEqual(res['by_rule']['release_prior_rgb'], [1, 2])
        self.assertEqual(str(res['labels'][1]), 'primary')
        self.assertEqual(str(res['labels'][2]), 'secondary')
        self.assertEqual(str(res['labels'][3]), 'base')

    def test_veto_offbody_reverts_flush_bare_skin(self):
        lod = _FakeLod(
            roles=['base', 'primary'],
            orig=['base', 'primary', 'primary', 'primary'],
            source=['texture', 'off_body', 'riser', 'texture'],
            body_part=['arm_stretch.r'] * 4,
            s_deg=[5.0, 5.0, -35.0],
        )
        geo = {
            'base_aligned': True,
            'raw_rgb_role': np.array(['base', 'base', 'base', 'primary'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.85, 0.80, 0.9], dtype=np.float32),
            'd_base': np.array([0.0, 0.0, 0.0, 0.05], dtype=np.float32),
            'd_base_excess': np.array([-0.03, -0.02, -0.02, 0.03], dtype=np.float32),
            'base_ndot': np.array([0.9, 0.85, 0.80, 0.9], dtype=np.float32),
            'back_ray_garment': np.array([False, False, False, False]),
            'back_ray_role': np.array(['none'] * 4, dtype=object),
        }
        res = GP.propose_fixes(lod, lod.orig, geo, module='body_armor')
        self.assertEqual(sorted(res['by_rule']['veto_offbody_skin']), [1, 2])
        self.assertEqual(str(res['labels'][1]), 'base')
        self.assertEqual(str(res['labels'][2]), 'base')
        self.assertEqual(str(res['labels'][3]), 'primary')

    def test_inside_surface_flood_stops_at_concave_limb_crease(self):
        # Face 0 = outer green shorts; 1, 2 = inner wall backed by garment; concave -35 deg edge between 2 and 3 (bare leg)
        lod = _FakeLod(
            roles=['base', 'primary', 'tertiary'],
            orig=['primary', 'base', 'base', 'base'],
            source=['texture', 'prior', 'prior', 'texture'],
            body_part=['thigh_stretch.l', 'leg_stretch.l', 'leg_stretch.l', 'leg_stretch.l'],
            s_deg=[45.0, 10.0, -35.0],
        )
        geo = {
            'base_aligned': True,
            'raw_rgb_role': np.array(['primary', 'base', 'base', 'base'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.8, 0.8, 0.9], dtype=np.float32),
            'd_base': np.array([0.06, 0.05, 0.04, 0.0], dtype=np.float32),
            'd_base_excess': np.array([0.03, 0.02, 0.01, -0.03], dtype=np.float32),
            'base_ndot': np.array([0.9, -0.4, -0.7, 0.95], dtype=np.float32),
            'back_ray_garment': np.array([False, True, True, False]),
            'back_ray_role': np.array(['none', 'primary', 'primary', 'none'], dtype=object),
        }
        res = GP.propose_fixes(lod, lod.orig, geo, module='body_armor')
        self.assertEqual(res['by_rule']['inside_surface_flood'], [1, 2])
        self.assertEqual(str(res['labels'][1]), 'primary')
        self.assertEqual(str(res['labels'][2]), 'primary')
        self.assertEqual(str(res['labels'][3]), 'base')

    def test_clearance_classes_encoding(self):
        lod = _FakeLod(
            roles=['base', 'primary'],
            orig=['base', 'base', 'base', 'base'],
            source=['texture', 'texture', 'texture', 'prior'],
            body_part=['leg_stretch.l'] * 4,
            s_deg=[0.0, 0.0, 0.0],
        )
        geo = {
            'd_base_excess': np.array([-0.02, 0.03, 0.02, 0.02], dtype=np.float32),
            'base_ndot': np.array([0.9, 0.8, -0.5, 0.8], dtype=np.float32),
            'back_ray_garment': np.array([False, False, True, False]),
            'raw_rgb_role': np.array(['base', 'base', 'base', 'primary'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.8, 0.8, 0.9], dtype=np.float32),
        }
        cls = AT._clearance_classes(lod, lod.orig, geo)
        self.assertEqual(cls.tolist(), [0, 1, 2, 3])

    def test_detect_seam_rims_and_enclosed_red_islands(self):
        # 4-face strip: 0=primary, 1=base (off-body rim), 2=base (off-body rim), 3=base (flush skin behind -30 deg crease)
        lod = _FakeLod(
            roles=['base', 'primary', 'secondary'],
            orig=['primary', 'base', 'base', 'base'],
            source=['texture', 'neighbours', 'neighbours', 'texture'],
            body_part=['thigh_stretch.l', 'leg_stretch.l', 'leg_stretch.l', 'leg_stretch.l'],
            s_deg=[25.0, 5.0, -30.0],
        )
        geo = {
            'd_base': np.array([0.04, 0.03, 0.025, 0.0], dtype=np.float32),
            'd_base_excess': np.array([0.0, -0.02, -0.02, -0.04], dtype=np.float32),
            'base_ndot': np.array([0.9, 0.4, 0.1, 0.95], dtype=np.float32),
            'back_ray_garment': np.array([False, True, True, False]),
            'raw_rgb_role': np.array(['primary', 'base', 'base', 'base'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.7, 0.7, 0.9], dtype=np.float32),
        }
        seam = GP.detect_seam_rims(lod, lod.orig, geo, module='body_armor')
        self.assertEqual(set(seam.keys()), {1, 2})
        self.assertEqual(seam[1], 'primary')
        self.assertEqual(seam[2], 'primary')

        # Enclosed red island: 0=secondary, 1=base, 2=base, 3=secondary
        lod2 = _FakeLod(
            roles=['base', 'primary', 'secondary'],
            orig=['secondary', 'base', 'base', 'secondary'],
            source=['texture', 'neighbours', 'neighbours', 'texture'],
            body_part=['leg_stretch.r'] * 4,
            s_deg=[5.0, 5.0, 5.0],
        )
        isls = GP.find_enclosed_red_islands(lod2, lod2.orig, geo, module='right_gauntlet_boot',
                                            max_faces=10, max_area_frac=0.6)
        self.assertEqual(len(isls), 1)
        self.assertEqual(isls[0]['faces'], [1, 2])
        self.assertEqual(isls[0]['major_role'], 'secondary')

    def test_perpendicular_rim_uses_smooth_normal_centroid_and_limb_axis(self):
        # 0=primary, 1=base (perpendicular rim), 2=base (flush parallel skin), 3=base (flush parallel skin)
        lod = _FakeLod(
            roles=['base', 'primary'],
            orig=['primary', 'base', 'base', 'base'],
            source=['texture', 'neighbours', 'texture', 'texture'],
            body_part=['thigh_stretch.r'] * 4,
            s_deg=[18.0, -45.0, 2.0],
        )
        geo = {
            'd_base': np.array([0.03, 0.02, 0.02, 0.0], dtype=np.float32),
            'd_base_centroid': np.array([0.03, 0.012, 0.002, 0.0], dtype=np.float32),
            'd_base_excess': np.array([0.0, -0.02, -0.03, -0.03], dtype=np.float32),
            'base_ndot': np.array([0.9, 0.25, 0.95, 0.98], dtype=np.float32),
            'base_ndot_smooth': np.array([0.9, 0.25, 0.95, 0.98], dtype=np.float32),
            'limb_axis_dot': np.array([0.1, 0.85, 0.08, 0.05], dtype=np.float32),
            'back_ray_garment': np.array([False, False, False, False]),
            'raw_rgb_role': np.array(['primary', 'base', 'base', 'base'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.6, 0.9, 0.9], dtype=np.float32),
        }
        rims = GP.find_seam_rim_patches(lod, lod.orig, geo, module='body_armor')
        self.assertEqual(len(rims), 1)
        self.assertEqual(rims[0]['faces'], [1])
        self.assertGreater(rims[0]['angle_deg'], 70.0)
        self.assertGreater(rims[0]['axis_dot'], 0.8)

    def test_skirt_over_left_foot_allowed_while_flush_left_foot_blocked(self):
        # 0=skirt garment on leg, 1=skirt hem overhanging foot.l (d_ex=+0.08), 2=flush bare foot.l (d_ex=-0.04), 3=hand.l
        lod = _FakeLod(
            roles=['base', 'primary'],
            orig=['primary', 'base', 'base', 'base'],
            source=['texture', 'prior', 'prior', 'prior'],
            body_part=['leg_stretch.l', 'foot.l', 'foot.l', 'hand.l'],
            s_deg=[5.0, 5.0, 5.0],
        )
        geo = {
            'base_aligned': True,
            'raw_rgb_role': np.array(['primary', 'primary', 'primary', 'primary'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.9, 0.9, 0.9], dtype=np.float32),
            'd_base': np.array([0.12, 0.14, 0.01, 0.12], dtype=np.float32),
            'd_base_excess': np.array([0.07, 0.08, -0.04, 0.07], dtype=np.float32),
            'base_ndot': np.array([0.8, -0.1, 0.92, 0.8], dtype=np.float32),
            'back_ray_garment': np.array([False, True, False, False]),
            'back_ray_role': np.array(['none', 'primary', 'none', 'none'], dtype=object),
        }
        self.assertTrue(GP.is_skirt_over_left_foot(1, geo))
        self.assertFalse(GP.is_skirt_over_left_foot(2, geo))
        res = GP.propose_fixes(lod, lod.orig, geo, module='outfit')
        self.assertEqual(res['by_rule']['release_prior_rgb'], [1])
        self.assertEqual(str(res['labels'][1]), 'primary')
        self.assertEqual(str(res['labels'][2]), 'base')
        self.assertEqual(str(res['labels'][3]), 'base')

    def test_skirt_cavity_mask_and_structured_skirt_patches(self):
        # 0=flush bare leg, 1=under-skirt cavity (backed, ndot=-0.3), 2=floating skirt outer hem, 3=floating skirt outer hem
        lod = _FakeLod(
            roles=['base', 'primary', 'secondary'],
            orig=['base', 'base', 'base', 'base'],
            source=['texture', 'neighbours', 'neighbours', 'neighbours'],
            body_part=['leg_stretch.r', 'thigh_stretch.l', 'leg_stretch.l', 'leg_stretch.l'],
            s_deg=[-35.0, 10.0, 5.0],
        )
        # Set Y heights cleanly within [0.03..0.58] of total height [0..1]
        lod.v = np.array([[0.0, 0.0, 0.0], [0.0, 1.0, 0.0]] + [[0.0, 0.3, 0.0]] * (lod.n * 3 - 2), dtype=np.float64)
        lod.centroid = np.array([[0.0, 0.25, 0.0], [0.0, 0.35, 0.0], [0.0, 0.22, 0.0], [0.0, 0.20, 0.0]], dtype=np.float64)
        lod.normal = np.array([[0.0, 0.0, 1.0], [0.0, -0.7, 0.7], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        geo = {
            'base_aligned': True,
            'raw_rgb_role': np.array(['base', 'base', 'base', 'base'], dtype=object),
            'raw_rgb_weight': np.array([0.9, 0.7, 0.6, 0.6], dtype=np.float32),
            'd_base': np.array([0.005, 0.03, 0.06, 0.07], dtype=np.float32),
            'd_base_excess': np.array([-0.03, 0.01, 0.03, 0.04], dtype=np.float32),
            'base_ndot': np.array([0.95, -0.30, 0.80, 0.85], dtype=np.float32),
            'back_ray_garment': np.array([False, True, False, False]),
            'back_ray_role': np.array(['none', 'primary', 'none', 'none'], dtype=object),
        }
        cav = GP.skirt_cavity_mask(lod, geo)
        self.assertFalse(bool(cav[0]))
        self.assertTrue(bool(cav[1]))
        self.assertFalse(bool(cav[2]))

        probs = np.array([
            [0.95, 0.03, 0.02],
            [0.10, 0.80, 0.10],
            [0.08, 0.82, 0.10],
            [0.06, 0.84, 0.10],
        ], dtype=np.float32)
        p_scores = 1.0 - probs[:, 0]
        patches, covered = AT._structured_patches(
            lod, lod.orig, geo, 'outfit', None, set(), p_scores,
            probs=probs, roles_vocab=['base', 'primary', 'secondary'],
        )
        tags = {pt['source_tag']: pt['faces'] for pt in patches}
        self.assertIn('SKIRT_CAVITY', tags)
        self.assertEqual(tags['SKIRT_CAVITY'], [1])
        self.assertIn('OFFBODY_SKIRT', tags)
        self.assertEqual(tags['OFFBODY_SKIRT'], [2, 3])
        self.assertNotIn(0, covered)


if __name__ == '__main__':
    unittest.main()
