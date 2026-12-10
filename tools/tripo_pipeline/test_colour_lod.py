"""Tests for colour_lod.py (colour-guided LODs) and the level ids of lod_levels.py. Run with the pipeline's numpy + scipy python:

    python -m unittest tools/tripo_pipeline/test_colour_lod.py

Synthetic tube (height 2, like a normalised model) with a wavy band 1 % of the height wide between two garment colours; no Blender.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import colour_lod as cl  # noqa: E402
import lod_levels  # noqa: E402
import symmetry as sym  # noqa: E402
from palette import Palette  # noqa: E402

PART_NAMES = ['spine_01.x', 'forearm_stretch.r', 'forearm_stretch.l', 'hand.r', 'hand.l']


def tube(n_around=160, n_along=200, radius=.3, height=2., centre_x=0., jitter=.3):
    """Open tube along Z, outward winding; the grid is jittered (a generated mesh has no exactly collinear vertex runs).
    Returns (v, f, face centroid z, face centroid angle)."""
    th = np.linspace(0, 2 * np.pi, n_around, endpoint=False)
    z = np.linspace(0, height, n_along + 1)
    T, Z = np.meshgrid(th, z)
    rng = np.random.default_rng(7)
    T = T + jitter * (2 * np.pi / n_around) * (rng.random(T.shape) - .5)
    Z = Z + jitter * (height / n_along) * (rng.random(Z.shape) - .5)
    v = np.stack([centre_x + radius * np.cos(T), radius * np.sin(T), Z], -1).reshape(-1, 3)
    i, j = np.meshgrid(np.arange(n_along), np.arange(n_around), indexing='ij')
    a = i * n_around + j
    b = i * n_around + (j + 1) % n_around
    c = a + n_around
    d = b + n_around
    f = np.concatenate([np.stack([a, b, d], -1).reshape(-1, 3), np.stack([a, d, c], -1).reshape(-1, 3)])
    cen = v[f].mean(1)
    return v, f, cen[:, 2], np.arctan2(cen[:, 1], cen[:, 0] - centre_x)


def banded_labels(cz, ang, band=.02):
    """base below, green (1), a wavy yellow band (3) `band` wide, green, blue (2) on top."""
    mid = 1.0 + .1 * np.sin(2 * ang)
    lab = np.ones(len(cz), np.int64)
    lab[cz < .5] = 0
    lab[(cz >= mid) & (cz < mid + band)] = 3
    lab[cz >= 1.6] = 2
    return lab


def hp_arrays(v, f, lab):
    return {'cent': v[f].mean(1), 'area': cl.tri_area(v, f), 'part': np.zeros(len(f), np.int64), 'src': np.zeros(len(f), np.int64),
            'rgb': np.tile([.2, .6, .2], (len(f), 1)), 'off_dist': np.zeros(len(f)), 'off_thr': np.ones(len(f))}


class LevelIds(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(lod_levels.ALL, ('0p4', '0p2', '0p1', '0p8c', '0p4c', '0p2c', '0p1c'))
        self.assertEqual(lod_levels.base_level('0p2c'), '0p2')
        self.assertEqual(lod_levels.fraction('0p2c'), lod_levels.fraction('0p2'))
        self.assertEqual(lod_levels.label('0p4c'), '0.4C')
        self.assertEqual(lod_levels.order(['0p1c', '0p4', '0p4c']), ['0p4', '0p4c', '0p1c'])
        self.assertEqual(lod_levels.fraction('0p8c'), .008)                  # colour-only level, no standard twin (user 2026-11-29)
        self.assertEqual(lod_levels.label('0p8c'), '0.8C')
        self.assertFalse(lod_levels.is_valid('0p8'))
        self.assertEqual(lod_levels.order(['0p4', '0p8c']), ['0p8c', '0p4'])

    def test_consumers_accept_colour_levels(self):
        import post_select
        self.assertEqual(tuple(post_select.LEVELS), lod_levels.ALL)
        sys.path.insert(0, str(HERE.parent / 'layers'))
        import build
        self.assertEqual(tuple(build.LODS), lod_levels.ALL)

    def test_fraction_lookups(self):
        import segment_first
        import wearcut
        self.assertIs(segment_first.lod_levels, lod_levels)
        self.assertIs(wearcut.lod_levels, lod_levels)

    def test_level_info_reads_colour_record(self):
        with tempfile.TemporaryDirectory() as d:
            red = Path(d)
            (red / 'manifest.json').write_text(json.dumps({'levels': {'0p2': {'triangles': 10}}}))
            (red / 'colour_lods.json').write_text(json.dumps({'levels': {'0p2c': {'triangles': 14}}}))
            self.assertEqual(lod_levels.level_info(red, '0p2')['triangles'], 10)
            self.assertEqual(lod_levels.level_info(red, '0p2c')['triangles'], 14)
            self.assertEqual(lod_levels.level_info(red, '0p4c'), {})


class CleanUp(unittest.TestCase):
    def setUp(self):
        self.v, self.f, self.cz, self.ang = tube()
        self.lab = banded_labels(self.cz, self.ang)

    def test_teeth_flip_but_bands_stay(self):
        import segment_first as sf
        pairs = sf.edge_pairs(self.f)
        area = cl.tri_area(self.v, self.f)
        lab = self.lab.copy()
        # a one-triangle tooth: a green face (two of its three neighbours yellow) just under the band
        nb = [[] for _ in range(len(self.f))]
        for a, b in pairs.tolist():
            nb[a].append(b)
            nb[b].append(a)
        green_next_to_band = [i for i in np.flatnonzero(lab == 1) if sum(lab[j] == 3 for j in nb[i]) == 1]
        tooth = green_next_to_band[0]
        other = [j for j in nb[tooth] if lab[j] == 1][0]
        lab[other] = 3                                              # now `tooth` has two yellow neighbours
        out, info = cl.flip_teeth(lab, pairs, 3)
        self.assertEqual(out[tooth], 3)
        self.assertGreater(info['faces_flipped_per_round'][0], 0)
        band_before, band_after = area[lab == 3].sum(), area[out == 3].sum()
        self.assertLess(abs(band_after - band_before) / band_before, .1)      # the 1 % band is not eaten

    def test_single_face_band_survives(self):
        import segment_first as sf
        lab = np.ones(len(self.f), np.int64)
        row = (self.cz > 1.0) & (self.cz < 1.01)                     # one grid row = a strip one quad (two triangles) wide
        lab[row] = 3
        out, _ = cl.flip_teeth(lab, sf.edge_pairs(self.f), 3)
        self.assertEqual(int((out == 3).sum()), int(row.sum()))

    def test_border_smoothing_is_bounded_and_shortens(self):
        v2, info = cl.smooth_label_borders(self.v, self.f, self.lab, 8, .5, 1.0)
        mean_edge = np.linalg.norm(self.v[self.f[:, 0]] - self.v[self.f[:, 1]], axis=1).mean()
        self.assertLessEqual(np.linalg.norm(v2 - self.v, axis=1).max(), mean_edge * (1 + 1e-9))
        self.assertLess(cl.border_length(v2, self.f, self.lab), cl.border_length(self.v, self.f, self.lab))
        n0 = np.cross(self.v[self.f[:, 1]] - self.v[self.f[:, 0]], self.v[self.f[:, 2]] - self.v[self.f[:, 0]])
        n1 = np.cross(v2[self.f[:, 1]] - v2[self.f[:, 0]], v2[self.f[:, 2]] - v2[self.f[:, 0]])
        self.assertTrue(((n0 * n1).sum(1) > 0).all())                # no triangle flipped
        self.assertGreater(info['moved_vertices'], 0)

    def test_clean_highpoly_keeps_the_band(self):
        v2, lab2, info = cl.clean_highpoly(self.v, self.f, self.lab)
        area = cl.tri_area(self.v, self.f)
        self.assertLess(abs(area[lab2 == 3].sum() - area[self.lab == 3].sum()) / area[self.lab == 3].sum(), .1)
        self.assertLess(info['border_length_pct_height']['smoothed'], info['border_length_pct_height']['labels'])


class Level(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v, cls.f, cz, ang = tube()
        cls.lab0 = banded_labels(cz, ang)
        cls.vs, cls.lab, _ = cl.clean_highpoly(cls.v, cls.f, cls.lab0)
        cls.hp = hp_arrays(cls.v, cls.f, cls.lab)
        cls.levels = {lv: cl.reduce_level(cls.vs, cls.f, cls.lab, lod_levels.fraction(lv), cls.hp, 4,
                                          {'simplify_mode': 'sections', 'stage2_cleanup': False}) for lv in ('0p4c', '0p1c')}
        cls.pal = Palette.coerce(HERE.parents[1] / 'base_views' / 'human_male')

    def test_band_preserved_and_continuous(self):
        hp_area = cl.tri_area(self.v, self.f)
        for lv, L in self.levels.items():
            a = cl.tri_area(L['V'], L['F'])
            band = a[L['role'] == 3].sum()
            self.assertLess(abs(band - hp_area[self.lab == 3].sum()) / hp_area[self.lab == 3].sum(), .25, lv)
            stats = cl.region_stats(L['F'], L['role'], {0: 'base', 1: 'primary', 2: 'secondary', 3: 'tertiary'})
            self.assertEqual(stats['tertiary']['components'], 1, lv)           # one closed ring, not fragments
            self.assertEqual(stats['primary']['components'], 2, lv)            # green below and above the band
            # every band vertex is on a border: the band is a strip between its two (shared) border polylines
            z = L['V'][np.unique(L['F'][L['role'] == 3])][:, 2]
            self.assertTrue(((z > .85) & (z < 1.15)).all(), lv)

    def test_borders_are_shared(self):
        hp = cl.mesh_checks(self.v, self.f)
        for lv, L in self.levels.items():
            checks = cl.mesh_checks(L['V'], L['F'])
            self.assertLessEqual(checks['open_edges'], hp['open_edges'], lv)   # only the tube's two open ends, simplified
            self.assertEqual(checks['non_manifold_edges'], 0, lv)
            self.assertEqual(checks['degenerate_faces'], 0, lv)
            self.assertEqual(checks['duplicate_faces'], 0, lv)

    def test_roles_exact_and_sorted(self):
        for lv, L in self.levels.items():
            self.assertTrue((np.diff(L['role']) >= 0).all(), lv)               # faces grouped by material slot, like the exporter
            self.assertEqual(sorted(np.unique(L['role']).tolist()), [0, 1, 2, 3], lv)
            self.assertGreater(L['info']['border_mixing']['own_role_area_share'], .93, lv)
            self.assertTrue(np.allclose(L['share'].sum(1), 1.), lv)
            # the role of a face is the role of the high-poly faces under its centroid
            cen = L['V'][L['F']].mean(1)
            from scipy.spatial import cKDTree
            near = self.lab[cKDTree(self.hp['cent']).query(cen)[1]]
            a = cl.tri_area(L['V'], L['F'])
            self.assertGreater(a[near == L['role']].sum() / a.sum(), .97, lv)

    def test_more_error_fewer_triangles(self):
        self.assertLess(len(self.levels['0p4c']['F']), len(self.levels['0p1c']['F']))

    def test_winding_kept(self):
        for lv, L in self.levels.items():
            V, F = L['V'], L['F']
            n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
            radial = V[F].mean(1) * [1, 1, 0]
            a = cl.tri_area(V, F)
            inward = (n * radial).sum(1) <= 0
            self.assertLess(a[inward].sum() / a.sum(), .002, lv)              # outward, as the tube was (a folded sliver at most)
            self.assertLess(L['info']['area_share_against_highpoly_normal'], .002, lv)

    def test_npz_keys(self):
        L = self.levels['0p4c']
        arrays = cl.level_arrays(L, self.pal, 'body_armor', PART_NAMES, list(cl.SOURCES))
        wv, wf, at, info = cl.wearable_from_level(L['V'], L['F'], L['role'], L['part'], L['src'], 'body_armor', PART_NAMES)
        arrays.update(cl.wearable_arrays(at, None))
        n = len(L['F'])
        for key in ('face_mean_source_rgb', 'face_area', 'material_id', 'material_palette_source_rgb', 'texture_sample_count', 'palette_scheme',
                    'palette_garment_roles', 'palette_garment_hex', 'face_role_vote_share', 'face_confidence', 'face_wear_prior', 'face_label_source',
                    'label_source_names', 'face_off_body_distance', 'face_off_body_threshold', 'body_part', 'body_part_names', 'glb_face_order',
                    'body_part_glb_order', 'wearable_face_order', 'wearable_body_part_glb_order', 'wearable_label_source_glb_order', 'wearable_method'):
            self.assertIn(key, arrays)
        for key in ('face_area', 'material_id', 'face_confidence', 'face_wear_prior', 'face_label_source', 'body_part', 'glb_face_order', 'body_part_glb_order'):
            self.assertEqual(len(arrays[key]), n, key)
        self.assertEqual(arrays['face_role_vote_share'].shape, (n, len(self.pal.roles) + 1))
        self.assertEqual(str(arrays['wearable_method']), 'colour')
        self.assertTrue((arrays['glb_face_order'] == np.arange(n)).all())
        self.assertEqual(len(arrays['wearable_face_order']), len(wf))
        # body armour: the wearable is exactly the level's garment faces, each pointing at its level row
        self.assertEqual(len(wf), int((L['role'] > 0).sum()))
        self.assertTrue((L['role'][arrays['wearable_face_order']] == at['role']).all())
        self.assertNotIn('wearable_mirrored_glb_order', arrays)
        self.assertEqual(info['pair']['status'], 'no_pair_module')


NAMES = {0: 'base', 1: 'primary', 2: 'secondary', 3: 'tertiary', 4: 'accent'}


class CrispRoles(unittest.TestCase):
    """2026-12-01 (user choice, variant A): only yellow (tertiary) and the base keep their borders; green / blue are reduced together."""

    @classmethod
    def setUpClass(cls):
        cls.v, cls.f, cz, ang = tube()
        cls.vs, cls.lab, _ = cl.clean_highpoly(cls.v, cls.f, banded_labels(cz, ang))
        cls.hp = hp_arrays(cls.v, cls.f, cls.lab)
        cls.reg, cls.info = cl.region_labels(cls.lab, NAMES)
        cls.L = cl.reduce_level(cls.vs, cls.f, cls.lab, lod_levels.fraction('0p4c'), cls.hp, 4,
                                {'simplify_mode': 'sections', 'stage2_cleanup': False}, cls.reg)

    def test_default_is_yellow_and_base(self):
        self.assertEqual(cl.PARAMS['crisp_roles'], ['tertiary'])
        self.assertEqual(self.info['crisp'], ['base', 'tertiary'])
        self.assertEqual(self.info['merged'], ['primary', 'secondary', 'accent'])
        self.assertEqual(sorted(np.unique(self.reg).tolist()), [0, 1, 3])
        self.assertTrue((self.reg[self.lab == 2] == 1).all())

    def test_merge_base_and_all(self):
        reg, info = cl.region_labels(self.lab, NAMES, {'crisp_base': False})
        self.assertEqual(sorted(np.unique(reg).tolist()), [0, 3])
        self.assertEqual(info['crisp'], ['tertiary'])
        reg, info = cl.region_labels(self.lab, NAMES, {'crisp_roles': None})
        self.assertIs(reg, self.lab)
        self.assertIsNone(info)

    def test_band_kept_and_merged_roles_voted(self):
        L = self.L
        stats = cl.region_stats(L['F'], L['role'], {0: 'base', 1: 'primary', 2: 'secondary', 3: 'tertiary'})
        self.assertEqual(stats['tertiary']['components'], 1)
        self.assertEqual(sorted(np.unique(L['role']).tolist()), [0, 1, 2, 3])     # blue comes back from the vote
        self.assertTrue((np.diff(L['role']) >= 0).all())
        self.assertIn('merged_regions', L['info'])
        from scipy.spatial import cKDTree
        cen = L['V'][L['F']].mean(1)
        near = self.lab[cKDTree(self.hp['cent']).query(cen)[1]]
        a = cl.tri_area(L['V'], L['F'])
        self.assertGreater(a[near == L['role']].sum() / a.sum(), .95)
        self.assertEqual(cl.mesh_checks(L['V'], L['F'])['non_manifold_edges'], 0)

    def test_fewer_triangles_than_all_crisp(self):
        full = cl.reduce_level(self.vs, self.f, self.lab, lod_levels.fraction('0p4c'), self.hp, 4,
                               {'simplify_mode': 'sections', 'stage2_cleanup': False})
        self.assertLessEqual(len(self.L['F']), len(full['F']))

    def test_standard_default_is_smooth_attr_qem_plus_cleanup_0p4c(self):
        self.assertEqual(cl.PARAMS['simplify_mode'], 'attr_qem')
        self.assertTrue(cl.PARAMS['stage2_cleanup'])
        self.assertEqual(cl.DEFAULT_LEVELS, ('0p4c',))
        L = cl.reduce_level(self.vs, self.f, self.lab, lod_levels.fraction('0p4c'), self.hp, 4)
        self.assertEqual(L['info']['reduction']['mode'], 'attr_qem')
        self.assertIn('stage2_cleanup', L['info'])
        self.assertEqual(cl.mesh_checks(L['V'], L['F'])['non_manifold_edges'], 0)


class ReleasePrior(unittest.TestCase):
    """2026-12-01: a garment rim the bare-zone prior forced to base (texture clearly blue) takes its role back; a far speck does not."""

    def test_rim_released_speck_kept(self):
        v, f, cz, ang = tube()
        pal = Palette.coerce(HERE.parents[1] / 'base_views' / 'human_male')
        lab = np.where(cz >= 1.0, 2, 0)                                          # blue above z = 1, base below
        rim = (cz >= .95) & (cz < 1.0)                                           # blue texture, forced base by the prior (within 4 % of the height)
        speck = (cz >= .3) & (cz < .32) & (np.abs(ang) < .1)                      # blue texture far below the garment
        rgb = np.tile([.9, .1, .14], (len(f), 1))
        rgb[lab == 2] = rgb[rim] = rgb[speck] = [.12, .25, .92]
        colors = np.repeat(rgb[:, None, :], 3, 1).astype(np.float32)
        src = np.zeros(len(f), np.int64)
        names = list(cl.SOURCES)
        src[rim | speck] = names.index('prior')
        out, info = cl.release_prior(v, f, lab, src, names, colors, np.ones(len(f), np.float32), pal)
        self.assertTrue((out[rim] == 2).all())
        self.assertTrue((out[speck] == 0).all())
        self.assertTrue((out[(cz < .95) & ~speck] == 0).all())
        self.assertEqual(info['faces'], int(rim.sum()))
        off, info = cl.release_prior(v, f, lab, src, names, colors, np.ones(len(f), np.float32), pal, {'release_prior': False})
        self.assertIs(off, lab)


class Wearable(unittest.TestCase):
    def setUp(self):
        # a "right arm" tube at x = -0.6 and a stray "left" one at x = +0.6; the mirror plane is x = 0
        v1, f1, _, _ = tube(24, 20, .1, .5, centre_x=-.6)
        v2, f2, _, _ = tube(24, 20, .1, .5, centre_x=.6)
        self.V = np.vstack([v1, v2])
        self.F = np.vstack([f1, f2 + len(v1)])
        self.right = np.r_[np.ones(len(f1), bool), np.zeros(len(f2), bool)]
        cz = self.V[self.F].mean(1)[:, 2]
        self.role = np.where(cz > .25, 1, 0)                         # glove on the upper half of both tubes
        self.part = np.where(self.right, 1, 2)                       # forearm_stretch.r / .l
        self.src = np.zeros(len(self.F), np.int64)
        self.plane = sym.Plane([1., 0., 0.], 0.)

    def test_gauntlet_is_right_plus_exact_reflection(self):
        wv, wf, at, info = cl.wearable_from_level(self.V, self.F, self.role, self.part, self.src, 'right_gauntlet_boot', PART_NAMES, self.plane)
        n_right = int(((self.role > 0) & self.right).sum())
        self.assertEqual(len(wf), 2 * n_right)
        self.assertEqual(int(at['mirrored'].sum()), n_right)
        self.assertEqual(info['pair']['status'], 'pair')
        m = at['mirrored'] > 0
        self.assertTrue((at['part'][m] == 2).all())                  # .r -> .l
        self.assertTrue((at['part'][~m] == 1).all())
        self.assertTrue((at['src'][m] == cl.SOURCES.index('mirrored')).all())
        self.assertTrue((at['row'][m] == -1).all())
        self.assertTrue((self.role[at['row'][~m]] > 0).all())
        cen = wv[wf].mean(1)
        self.assertTrue((cen[m, 0] > 0).all() and (cen[~m, 0] < 0).all())
        # reflected faces keep facing outward (winding flipped with the reflection)
        n = np.cross(wv[wf[:, 1]] - wv[wf[:, 0]], wv[wf[:, 2]] - wv[wf[:, 0]])
        axis = np.where(cen[:, 0] > 0, .6, -.6)
        radial = np.stack([cen[:, 0] - axis, cen[:, 1], np.zeros(len(cen))], 1)
        self.assertTrue(((n * radial).sum(1) > 0).all())
        arrays = cl.wearable_arrays(at, self.plane)
        self.assertEqual(int(arrays['wearable_mirrored_glb_order'].sum()), n_right)
        self.assertIn('mirror_plane_normal', arrays)

    def test_pairing_failure_keeps_the_unpaired_wearable(self):
        wv, wf, at, info = cl.wearable_from_level(self.V, self.F, self.role, self.part, self.src, 'right_gauntlet_boot', PART_NAMES, None)
        self.assertEqual(len(wf), int((self.role > 0).sum()))
        self.assertEqual(info['pair']['status'], 'failed')
        self.assertTrue(info['warnings'])
        self.assertEqual(int(at['mirrored'].sum()), 0)

    def test_outfit_without_footwear_adds_nothing(self):
        wv, wf, at, info = cl.wearable_from_level(self.V, self.F, self.role, self.part, self.src, 'outfit', PART_NAMES, self.plane, 'none')
        self.assertEqual(len(wf), int((self.role > 0).sum()))
        self.assertEqual(info['footwear'], 'none')
        self.assertFalse(info['warnings'])

    def test_no_garment_fails_plainly(self):
        with self.assertRaises(cl.Failed):
            cl.wearable_from_level(self.V, self.F, np.zeros(len(self.F), np.int64), self.part, self.src, 'body_armor', PART_NAMES)


class Files(unittest.TestCase):
    def test_stale_edits_and_derived_files(self):
        with tempfile.TemporaryDirectory() as d:
            red = Path(d) / 'reduced'
            (red / 'label_edits').mkdir(parents=True)
            (red / 'label_edits' / 'lod_0p2c.json').write_text('{"faces": {"1": "primary"}}')
            (red / 'label_edits' / 'lod_0p2.json').write_text('{"faces": {"1": "primary"}}')
            for name in ('lod_error_0p2c.glb', 'lod_error_0p2c_colors.npz', 'lod_error_0p2c__wearable.glb', 'lod_error_0p2c__wearable_aligned.glb',
                         'lod_error_0p2c__wearable_aligned_fitted.glb', 'lod_error_0p2c__tripo_body.glb', 'lod_error_0p2__wearable_aligned.glb',
                         'lod_error_0p2.glb', 'manifest.json'):
                (red / name).write_bytes(b'x')
            moved = cl.stale_edits(red, '0p2c')
            self.assertTrue(moved.is_file() and moved.parent.name == 'stale')
            self.assertFalse((red / 'label_edits' / 'lod_0p2c.json').exists())
            self.assertTrue((red / 'label_edits' / 'lod_0p2.json').exists())            # the standard level's edits are not ours
            self.assertIsNone(cl.stale_edits(red, '0p2c'))
            gone = cl.remove_derived(red, '0p2c')
            self.assertEqual(sorted(gone), ['lod_error_0p2c__tripo_body.glb', 'lod_error_0p2c__wearable_aligned.glb', 'lod_error_0p2c__wearable_aligned_fitted.glb'])
            for name in ('lod_error_0p2c.glb', 'lod_error_0p2c_colors.npz', 'lod_error_0p2c__wearable.glb', 'lod_error_0p2__wearable_aligned.glb',
                         'lod_error_0p2.glb', 'manifest.json'):
                self.assertTrue((red / name).exists(), name)

    def test_record_and_freshness(self):
        with tempfile.TemporaryDirectory() as d:
            red = Path(d)
            cl.update_record(red, lambda rec: rec['levels'].__setitem__('0p2c', {'key': 'k1', 'triangles': 5}))
            cl.update_record(red, lambda rec: rec['levels'].__setitem__('0p4c', {'key': 'k1', 'triangles': 3}))
            rec = json.loads((red / 'colour_lods.json').read_text())
            self.assertEqual(sorted(rec['levels']), ['0p2c', '0p4c'])
            self.assertFalse(cl.level_fresh(red, '0p2c', 'k1'))                         # the files are missing
            for name in ('lod_error_0p2c.glb', 'lod_error_0p2c_colors.npz', 'lod_error_0p2c__wearable.glb'):
                (red / name).write_bytes(b'x')
            self.assertTrue(cl.level_fresh(red, '0p2c', 'k1'))
            self.assertFalse(cl.level_fresh(red, '0p2c', 'k2'))                         # other inputs / parameters
            self.assertFalse([p for p in red.iterdir() if '.tmp' in p.name])

    def test_lock_is_exclusive_and_stale_locks_are_taken(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'reduced').mkdir()
            lock = Path(d) / 'reduced' / cl.LOCK_NAME
            with cl.ModuleLock(d):
                self.assertEqual(lock.read_text(), str(os.getpid()))
            self.assertFalse(lock.exists())
            lock.write_text(str(os.getppid()))                                          # a live other process
            with self.assertRaises(cl.Failed):
                with cl.ModuleLock(d):
                    pass
            lock.write_text('999999999')                                                # nobody
            with cl.ModuleLock(d):
                pass

    def test_plain_failures(self):
        with tempfile.TemporaryDirectory() as d:
            mod = Path(d) / 'set' / 'job' / 'human_male' / 'body_armor'
            (mod / 'reduced').mkdir(parents=True)
            with self.assertRaises(cl.Failed) as ctx:
                cl.run(mod, ['0p2'])
            self.assertIn('colour levels', str(ctx.exception))
            with self.assertRaises(cl.Failed) as ctx:
                cl.run(mod, ['0p2c'])
            self.assertIn('manifest.json', str(ctx.exception))
            (mod / 'reduced' / 'manifest.json').write_text('{"module": "body_armor", "levels": {}}')
            with self.assertRaises(cl.Failed) as ctx:
                cl.run(mod, ['0p2c'])
            self.assertIn('wearcut/labels.npz', str(ctx.exception))
            self.assertFalse((mod / 'reduced' / cl.LOCK_NAME).exists())
            self.assertEqual(cl.main([str(mod), '--levels', '0p2c']), 1)

    def test_legacy_params_keep_the_old_key(self):
        inputs = {'prep_sha256': 'a', 'labels_sha256': 'b', 'manifest_sha256': 'c'}
        old = {k: v for k, v in cl.PARAMS.items() if k not in cl.LEGACY_PARAMS}
        self.assertEqual(cl.inputs_key(inputs, old), cl.inputs_key(inputs, {**old, **cl.LEGACY_PARAMS}))
        self.assertNotEqual(cl.inputs_key(inputs, old), cl.inputs_key(inputs, {**old, 'crisp_roles': ['tertiary']}))

    def test_inputs_key_changes_with_inputs_and_params(self):
        inputs = {'prep_sha256': 'a', 'labels_sha256': 'b', 'manifest_sha256': 'c'}
        k = cl.inputs_key(inputs, cl.PARAMS)
        self.assertEqual(k, cl.inputs_key(dict(inputs), dict(cl.PARAMS)))
        self.assertNotEqual(k, cl.inputs_key({**inputs, 'labels_sha256': 'x'}, cl.PARAMS))
        self.assertNotEqual(k, cl.inputs_key(inputs, {**cl.PARAMS, 'teeth_rounds': 0}))


if __name__ == '__main__':
    unittest.main()
