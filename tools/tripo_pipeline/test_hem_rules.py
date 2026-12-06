"""Tests of hem_rules.py (the off-body / riser vetoes, the orphan cap and the outfit's bare left foot; user decision 2026-12-04).

    python -X utf8 -m pytest tools/tripo_pipeline/test_hem_rules.py -q
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hem_rules as R  # noqa: E402

NAMES = ('texture', 'symmetry', 'prior', 'neighbours', 'off_body', 'riser', 'mirrored')
TEX, OFF, RIS = NAMES.index('texture'), NAMES.index('off_body'), NAMES.index('riser')
SKIN = [1.0, 0.0, 0.0]          # vote shares (base, primary, secondary)
GARM = [0.0, 1.0, 0.0]


def chain(n, folds=None):
    """Faces 0..n-1 in a row: pairs (i, i+1) with the given fold angles (default flat)."""
    a = np.arange(n - 1)
    return a, a + 1, np.zeros(n - 1) if folds is None else np.asarray(folds, float)


def run(labels, source, share, conf=None, parts=None, module='body_armor', folds=None, frozen=None, **p):
    n = len(labels)
    a, b, fold = chain(n, folds)
    conf = np.ones(n) if conf is None else np.asarray(conf, float)
    return R.apply(np.array(labels), np.array(source), NAMES, np.array(share, float), conf, parts, module, a, b, fold, frozen, p or None)


class VetoTests(unittest.TestCase):
    def test_off_body_face_reading_skin_goes_back_to_base(self):
        lab, why, st = run([1, 1, 0], [TEX, OFF, TEX], [GARM, SKIN, SKIN])
        self.assertEqual(lab.tolist(), [1, 0, 0])
        self.assertEqual(why[1], 'offbody_veto')
        self.assertEqual(st['offbody_vetoed'], 1)

    def test_off_body_face_without_clear_skin_texture_stays(self):
        for share, conf in (([.5, .5, 0], 1.), (SKIN, .5)):         # garment share too high / confidence too low
            lab, _why, _st = run([1, 1, 0], [TEX, OFF, TEX], [GARM, share, SKIN], conf=[1, conf, 1])
            self.assertEqual(lab.tolist(), [1, 1, 0])

    def test_off_body_veto_even_at_a_crease(self):
        lab, _why, _st = run([1, 1, 0], [TEX, OFF, TEX], [GARM, SKIN, SKIN], folds=[0, 80])
        self.assertEqual(lab.tolist(), [1, 0, 0])

    def test_riser_needs_a_fold_against_the_skin(self):
        flat, why, _ = run([1, 1, 0], [TEX, RIS, TEX], [GARM, SKIN, SKIN], folds=[0, 10])
        self.assertEqual(flat.tolist(), [1, 0, 0])                  # flush with the skin: a spike
        self.assertEqual(why[1], 'riser_veto')
        creased, _, st = run([1, 1, 0], [TEX, RIS, TEX], [GARM, SKIN, SKIN], folds=[0, 60])
        self.assertEqual(creased.tolist(), [1, 1, 0])               # stands at a crease: a real hem riser
        self.assertEqual(st['riser_vetoed'], 0)

    def test_spike_threshold_is_45_degrees(self):
        self.assertEqual(run([1, 1, 0], [TEX, RIS, TEX], [GARM, SKIN, SKIN], folds=[0, 44.9])[0][1], 0)
        self.assertEqual(run([1, 1, 0], [TEX, RIS, TEX], [GARM, SKIN, SKIN], folds=[0, 45.0])[0][1], 1)

    def test_rounds_walk_back_along_a_flat_spike(self):
        lab, _why, _st = run([1, 1, 1, 1, 0], [TEX, RIS, RIS, RIS, TEX], [GARM, SKIN, SKIN, SKIN, SKIN])
        self.assertEqual(lab.tolist(), [1, 0, 0, 0, 0])
        lab1, _why, _st = run([1, 1, 1, 1, 0], [TEX, RIS, RIS, RIS, TEX], [GARM, SKIN, SKIN, SKIN, SKIN], rounds=1)
        self.assertEqual(lab1.tolist(), [1, 1, 1, 0, 0])

    def test_texture_decided_garment_is_never_vetoed(self):
        lab, _why, _st = run([1, 1, 0], [TEX, TEX, TEX], [GARM, SKIN, SKIN])
        self.assertEqual(lab.tolist(), [1, 1, 0])

    def test_frozen_faces_never_change_but_count_as_neighbours(self):
        lab, _why, _st = run([1, 1, 0], [TEX, OFF, TEX], [GARM, SKIN, SKIN], frozen=[False, True, False])
        self.assertEqual(lab.tolist(), [1, 1, 0])
        # a frozen skin face still makes its rule-made neighbour a spike
        lab2, _why, _st = run([1, 1, 0], [TEX, RIS, OFF], [GARM, SKIN, SKIN], frozen=[False, False, True])
        self.assertEqual(lab2.tolist(), [1, 0, 0])


class OrphanTests(unittest.TestCase):
    def test_rule_chain_is_capped_at_orphan_hops(self):
        n = 9                                                      # core, then 8 rule faces whose texture is garment (no veto)
        lab, why, st = run([1] * n, [TEX] + [RIS] * (n - 1), [GARM] * n)
        self.assertEqual(lab.tolist(), [1] * 6 + [0] * 3)          # 5 hops kept
        self.assertEqual(st['orphans'], 3)
        self.assertEqual(set(why[6:]), {'orphan'})
        lab2, _why, _st = run([1] * n, [TEX] + [RIS] * (n - 1), [GARM] * n, orphan_hops=0)
        self.assertEqual(lab2.tolist(), [1] * n)                   # 0 = off

    def test_rule_island_without_real_garment_is_dropped(self):
        lab, why, _st = run([0, 1, 1, 0], [TEX, OFF, RIS, TEX], [SKIN, GARM, GARM, SKIN])
        self.assertEqual(lab.tolist(), [0, 0, 0, 0])
        self.assertEqual(list(why[1:3]), ['orphan', 'orphan'])


class AnchorTests(unittest.TestCase):
    PARTS = np.array(['foot.r', 'foot.l', 'leg_stretch.l'], dtype=object)

    def test_outfit_left_foot_is_base(self):
        lab, why, st = run([1, 1, 1], [TEX] * 3, [GARM] * 3, parts=self.PARTS, module='outfit')
        self.assertEqual(lab.tolist(), [1, 0, 1])
        self.assertEqual((why[1], st['anchor_foot']), ('anchor_foot', 1))

    def test_other_modules_and_frozen_faces_keep_the_left_foot(self):
        self.assertEqual(run([1, 1, 1], [TEX] * 3, [GARM] * 3, parts=self.PARTS, module='right_gauntlet_boot')[0].tolist(), [1, 1, 1])
        self.assertEqual(run([1, 1, 1], [TEX] * 3, [GARM] * 3, parts=self.PARTS, module='outfit', frozen=[False, True, False])[0].tolist(), [1, 1, 1])
        self.assertEqual(run([1, 1, 1], [TEX] * 3, [GARM] * 3, parts=None, module='outfit')[0].tolist(), [1, 1, 1])


class SwitchTests(unittest.TestCase):
    def test_disabled_changes_nothing(self):
        args = ([1, 1, 1, 0], [TEX, OFF, RIS, TEX], [GARM, SKIN, SKIN, SKIN])
        lab, why, st = run(*args, parts=np.array(['foot.l'] * 4, dtype=object), module='outfit', enabled=False)
        self.assertEqual(lab.tolist(), [1, 1, 1, 0])
        self.assertFalse(any(why))
        self.assertEqual(sum(st.values()), 0)
        lab2, _why, _st = run(*args, veto=False, anchor_foot=False)
        self.assertEqual(lab2.tolist(), [1, 1, 1, 0])

    def test_params_read_config_then_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'config.json'
            cfg.write_text(json.dumps({'hem_rules': {'enabled': False, 'spike_fold': 30, 'unknown': 1}}))
            p = R.params(config=cfg)
            self.assertEqual((p['enabled'], p['spike_fold'], 'unknown' in p), (False, 30, False))
            self.assertTrue(R.params({'enabled': True}, config=cfg)['enabled'])
            self.assertEqual(R.params(config=Path(tmp) / 'missing.json'), R.DEFAULTS)

    def test_repo_config_has_the_rules_on(self):
        self.assertTrue(R.params()['enabled'])


class GeometryTests(unittest.TestCase):
    def test_weld_pairs_and_fold_of_a_triangle_soup(self):
        # two triangles sharing the edge (0,0,0)-(1,0,0), each with its own copy of the vertices (a GLB split by material), at 90 degrees
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 0], [0, 0, 1], [1, 0, 0]], float)
        f = np.array([[0, 1, 2], [3, 4, 5]])
        a, b = R.weld_pairs(v, f)
        self.assertEqual((a.tolist(), b.tolist()), ([0], [1]))
        self.assertAlmostEqual(float(R.fold_angles(R.face_normals(v, f), a, b)[0]), 90.0, places=6)
        self.assertEqual(len(R.face_pairs(f)[0]), 0)               # without welding they share nothing


if __name__ == '__main__':
    unittest.main()
