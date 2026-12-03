"""Light tests of the label review stage (no Blender, no models/ files).

    python -m unittest tools/tripo_pipeline/label_review/test_label_review.py
"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply as AP  # noqa: E402
import render as RD  # noqa: E402
import suspects as SU  # noqa: E402


def fan(lab):
    """Face 0 with three edge neighbours 1..3; faces 4 and 5 touch face 0 only by a vertex."""
    nb = [[(1, 1.), (2, 1.), (3, 1.)], [(0, 1.)], [(0, 1.)], [(0, 1.)], [], []]
    vnb = [{1, 2, 3, 4}, {0}, {0}, {0}, {0, 5}, {4}]
    return SimpleNamespace(nb=nb, vnb=vnb), np.array(lab, dtype=object)


class Cues(unittest.TestCase):
    def test_tooth(self):
        lod, lab = fan(['secondary', 'primary', 'primary', 'secondary', 'primary', 'primary'])
        t = SU.teeth(lab, lod)
        self.assertEqual(t.get(0), 'primary')          # 2 primary neighbours, 1 own
        lod, lab = fan(['secondary', 'primary', 'secondary', 'secondary', 'primary', 'primary'])
        self.assertNotIn(0, SU.teeth(lab, lod))        # 2 of its own colour: not a tooth

    def test_sawtooth_needs_a_neighbouring_tooth_of_the_same_boundary(self):
        lod, lab = fan(['secondary'] * 6)
        tooth = {0: 'primary', 4: 'primary'}
        self.assertEqual(SU.sawtooth(tooth, lab, lod), {0, 4})
        self.assertEqual(SU.sawtooth({0: 'primary', 4: 'tertiary'}, lab, lod), set())


def strip(labels, sources, folds=None):
    """A strip of faces 0..n-1, each sharing an edge with the next (fold angle `folds[i]` between i and i+1, signed like lips_reference)."""
    n = len(labels)
    folds = folds or [0.] * (n - 1)
    nb = [[] for _ in range(n)]
    for i in range(n - 1):
        nb[i].append((i + 1, 1.)); nb[i + 1].append((i, 1.))
    vnb = [{j for j, _ in ns} for ns in nb]
    c = np.array([[float(i), 0., 0.] for i in range(n)])
    lod = SimpleNamespace(n=n, nb=nb, vnb=vnb, P=np.array([(i, i + 1) for i in range(n - 1)]), S=np.array(folds, float), L=np.ones(n - 1),
                          area=np.ones(n), source=np.array(sources, dtype=object), centroid=c, normal=np.tile([0., 0., 1.], (n, 1)),
                          v=np.repeat(c, 3, axis=0), f=np.arange(3 * n).reshape(n, 3), body_part=np.array(['foot.r'] * n, dtype=object),
                          has_evidence=False, roles=['base', 'primary', 'secondary'], share=np.zeros((n, 3)))
    return lod, np.array(labels, dtype=object)


def aux_of(lod, lab):
    n = lod.n
    no = np.zeros(n, bool)
    aux = {'lips_changed': no, 'before': lab, 'tooth': {}, 'saw': set(), 'rare': no, 'down': no, 'side_in': no, 'rule': no, 'low_conf': no,
           'low_margin': no, 'small': no, 'off_body': no, 'lips_width': np.zeros(n), 'rule_class': SU.rule_class(lod, lab)}
    aux['skin_continues'], aux['walled_off'] = SU.skin_cues(lod, lab)
    return aux


class RuleClasses(unittest.TestCase):
    """Hem-riser faces get patches of their own (user's corrections 2026-11-29: the foot's sides between sandal straps)."""

    def test_only_garment_faces_made_by_a_rule_have_a_class(self):
        lod, lab = strip(['primary', 'primary', 'base', 'primary'], ['texture', 'riser', 'riser', 'off_body'])
        self.assertEqual(list(SU.rule_class(lod, lab)), ['', 'riser', '', 'off_body'])     # a base face has none, whatever made it

    def test_riser_faces_are_split_from_the_strap_beside_them_and_propose_skin(self):
        lod, lab = strip(['primary'] * 4, ['texture', 'texture', 'riser', 'riser'])
        aux = aux_of(lod, lab)
        p = np.array([.9, .9, .9, .9])
        one = SU.make_patches(lod, lab, p, aux, .5, by_rule=False)
        self.assertEqual([d['faces'] for d in one], [[0, 1, 2, 3]])                      # before: strap and riser faces in one patch
        two = sorted(SU.make_patches(lod, lab, p, aux, .5), key=lambda d: d['faces'])
        self.assertEqual([d['faces'] for d in two], [[0, 1], [2, 3]])
        self.assertEqual([d['rule'] for d in two], [None, 'riser'])
        self.assertEqual(two[1]['candidates'][0], 'base')                                # the texture saw skin there
        self.assertIn('riser', two[1]['reasons'])
        self.assertNotIn('riser', two[0]['reasons'])
        self.assertIn('riser', SU.REASONS)


class SkinCues(unittest.TestCase):
    """`skin_continues` = skin of the limb itself, shown to the judges as a warning; `walled_off` = a rim that creases cut off from the
    skin, computed but not shown (2026-11-29: shown, it made the judges recolour rings the user had left red)."""

    def test_a_rim_behind_a_crease_is_walled_off_and_the_limb_continues(self):
        # 60 flat skin faces, a 60 degree crease, one skin face (the rim), a 60 degree fold, the garment
        lab = ['base'] * 61 + ['primary'] * 600
        folds = [0.] * 59 + [-60., 60.] + [0.] * 599
        lod, lab = strip(lab, ['texture'] * 661, folds)
        cont, walled = SU.skin_cues(lod, lab)
        self.assertTrue(walled[60] and not cont[60])                 # 1 / 661 of the mesh, cut off by the crease
        self.assertTrue(cont[:60].all() and not walled[:60].any())   # 60 / 661 > 2% and no smooth garment neighbour
        self.assertFalse(cont[61:].any() or walled[61:].any())       # garment faces carry neither cue

    def test_skin_that_runs_smoothly_into_the_garment_is_not_called_limb_skin(self):
        lod, lab = strip(['base'] * 60 + ['primary'] * 600, ['texture'] * 660)
        cont, walled = SU.skin_cues(lod, lab)
        self.assertFalse(cont[59])                                   # flat against the garment: could be either
        self.assertTrue(cont[58])
        self.assertFalse(walled.any())

    def test_the_task_text_explains_the_cues(self):
        import inspect
        text = inspect.getsource(RD.write_task)
        for word in ('skin_continues', 'RISER_RULE', 'RIM is garment, the LIMB is skin'):
            self.assertIn(word, text)
        self.assertNotIn('walled_off', text)
        self.assertIn('Cue `riser`', RD.RISER_RULE)
        self.assertEqual(SU.RULE_CLASS_MODULES, ('outfit',))        # armour keeps its patches (measured: the split costs it candidates)
        self.assertIn('skin_continues', SU.REASONS)
        self.assertNotIn('walled_off', SU.REASONS)

    def test_only_the_warning_cue_reaches_a_patch(self):
        lab = ['base'] * 61 + ['primary'] * 600
        lod, lab = strip(lab, ['texture'] * 661, [0.] * 59 + [-60., 60.] + [0.] * 599)
        aux = aux_of(lod, lab)
        p = np.zeros(661)
        p[[10, 11, 60]] = .9
        got = {tuple(d['faces']): d['reasons'] for d in SU.make_patches(lod, lab, p, aux, .5)}
        self.assertIn('skin_continues', got[(10, 11)])
        self.assertNotIn('walled_off', got[(60,)])
        self.assertNotIn('skin_continues', got[(60,)])


class Logistic(unittest.TestCase):
    def test_fit_ranks_the_informative_feature(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(4000, len(SU.FEATURES)))
        y = (X[:, 0] + 0.3 * rng.normal(size=4000) > 1.5).astype(float)
        m = SU.fit_logistic(X, y)
        self.assertEqual(int(np.argmax(np.abs(m['coef']))), 0)
        self.assertGreater(SU.auc(y, SU.predict(m, X)), 0.95)

    def test_auc_and_ap(self):
        y = np.array([0, 0, 1, 1.])
        self.assertAlmostEqual(SU.auc(y, np.array([.1, .2, .8, .9])), 1.0)
        self.assertAlmostEqual(SU.auc(y, np.array([.9, .8, .2, .1])), 0.0)
        self.assertAlmostEqual(SU.avg_precision(y, np.array([.1, .2, .8, .9])), 1.0)


class Outline(unittest.TestCase):
    def test_halo_is_outside_the_patch(self):
        with tempfile.TemporaryDirectory() as d:
            tile = Path(d) / 'p001_close.png'
            Image.new('RGB', (40, 40), (25, 210, 40)).save(tile)
            m = Image.new('L', (40, 40), 0)
            m.paste(255, (15, 15, 25, 25))
            m.save(Path(d) / 'p001_close.mask.png')
            im = RD.outlined(tile)
            self.assertEqual(im.getpixel((20, 20)), (25, 210, 40))      # patch colour untouched
            self.assertEqual(im.getpixel((26, 20)), (255, 255, 255))    # white ring right outside
            self.assertEqual(im.getpixel((29, 20)), (0, 0, 0))          # black ring outside that
            self.assertEqual(im.getpixel((2, 2)), (25, 210, 40))


class Decide(unittest.TestCase):
    def test_keep_revert_recolour(self):
        sj = {'patches': [{'patch': 1, 'faces': [0, 1], 'lips': {'from': 'primary'}},
                          {'patch': 2, 'faces': [2], 'lips': None},
                          {'patch': 3, 'faces': [3], 'lips': {'from': 'secondary'}}]}
        basis = np.array(['tertiary', 'tertiary', 'secondary', 'primary'], dtype=object)
        before = np.array(['primary', 'accent', 'secondary', 'secondary'], dtype=object)
        dec = [{'patch': 1, 'decision': 'revert'}, {'patch': 2, 'decision': 'recolour', 'role': 'base', 'reason': 'skin'},
               {'patch': 3, 'decision': 'partial', 'role': 'primary', 'reason': 'partial: one face'}]
        out, changes = AP.decide(sj, basis, dec, before)
        self.assertEqual(list(out), ['primary', 'accent', 'base', 'primary'])     # revert is per face
        self.assertEqual(len(changes), 3)
        self.assertEqual(changes[-1]['reason'], 'skin')
        # recolouring a Lips patch to its old role is a revert
        out, _ = AP.decide(sj, basis, [{'patch': 1, 'decision': 'recolour', 'role': 'primary'}], before)
        self.assertEqual(list(out[:2]), ['primary', 'accent'])


class MarkPartial(unittest.TestCase):
    def test_partial_patches_become_marks_only_when_asked(self):
        import json
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            rd = Path(d)
            sj = {'set': 's', 'race': 'human_male', 'module': 'body_armor', 'lod': '0p2', 'job': 'j1', 'source_sha256': 'abc', 'face_count': 4,
                  'glb': 'x.glb', 'lips_applied': [], 'patches': [{'patch': 1, 'faces': [0, 1], 'lips': None}, {'patch': 2, 'faces': [2], 'lips': None}]}
            (rd / 'suspects.json').write_text(json.dumps(sj))
            labels = np.array(['primary'] * 4)
            np.savez(rd / 'face_scores.npz', labels=labels, labels_before_lips=labels)
            (rd / 'decisions.json').write_text(json.dumps([
                {'patch': 1, 'decision': 'partial', 'confidence': .6, 'reason': 'partial: one face -> tertiary'},
                {'patch': 2, 'decision': 'recolour', 'role': 'secondary', 'confidence': .9, 'reason': 'strap'}]))
            cur = {'source_sha256': 'abc', 'faces': 4, 'job': 'j1', 'locked': False, 'roles': ['base', 'primary', 'secondary'],
                   'edits': {'faces': {'1': 'base'}, 'marks': [3], 'updated_at': 't0'}}
            with mock.patch.object(AP, 'app_edits', return_value=cur),                     mock.patch.object(AP.lr, 'read_glb', return_value=(None, None, labels.astype(object))):
                body, record = AP.build(rd, None)
                self.assertEqual(body['marks'], [3])                                   # default: partial patches are only listed
                self.assertEqual(body['faces'], {'1': 'base', '2': 'secondary'})       # the user's edit kept, the recolour added
                self.assertEqual(record['partial'][0]['faces'], [0, 1])
                body, _ = AP.build(rd, None, mark_partial=True)
                self.assertEqual(body['marks'], [0, 1, 3])                             # + the faces of the partial patch
                self.assertEqual(body['base_updated_at'], 't0')


if __name__ == '__main__':
    unittest.main()
