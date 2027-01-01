"""Offline regressions for aligned-judge mesh availability and incomplete model output."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / 'preview' / 'v2'))
import aligned_judge as judge  # noqa: E402
import aligned_judge_lane as lane  # noqa: E402


def mesh():
    return (np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=np.float32),
            np.array([[0, 1, 2]], dtype=np.int32), np.array([0], dtype=np.int32))


class AlignedJudgeRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / 'judge'
        self.out.mkdir()

    def test_missing_upper_glb_returns_none_for_own_and_full_outfit(self):
        unit = {'job': 'job', 'lod': '0p4'}
        cases = (
            ('own', {'outfit_above_ankle': {'glb': 'missing.glb'}}),
            ('full', {'outfit': {'glb': 'missing.glb'}}),
            ('full', {'outfit_above_ankle': {'glb': 'missing.glb'}}),
        )
        for method, slots in cases:
            with self.subTest(method=method, slots=slots), \
                    mock.patch.object(judge, '_load_unit_layers', return_value=(self.root, {'slots': slots}, None)), \
                    mock.patch.object(judge, 'slot_auto_weights'), \
                    mock.patch.object(judge, 'glb_to_blender_mesh') as load_mesh:
                if method == 'own':
                    result = judge.compose_outfit_mesh(self.root, 'set', unit, 'human_male', 'ankle')
                else:
                    result = judge.compose_full_outfit_mesh(self.root, 'set', unit, 'human_male')
                self.assertIsNone(result)
                load_mesh.assert_not_called()

    def run_single_own_join(self, predictions):
        pv2 = {'lod_approval': {'units': {'human_male/outfit': {'job': 'job', 'lod': '0p4'}}}}
        current = {'slots': {'outfit_above_ankle': {}, 'foot.l': {}, 'foot.r': {}},
                   'metrics': {'shoes': {'barefoot': False}}}
        camera = mock.Mock(return_value=(None, None, None))
        with mock.patch.object(judge, '_load_unit_layers', return_value=(self.root, current, None)), \
                mock.patch.object(judge, 'compose_outfit_mesh', return_value=mesh()) as compose, \
                mock.patch.object(judge, '_lower_leg_camera', camera), \
                mock.patch.object(judge, '_make_tiles', return_value=[{'out': str(self.out / 'tile.png')}]), \
                mock.patch.object(judge, '_run_blender'), \
                mock.patch.object(judge, '_stitch_ab_sheet'), \
                mock.patch.object(judge, '_write_progress'), \
                mock.patch.object(judge, '_judge_batches', return_value=predictions):
            result = judge.judge_outfit(self.root, 'set', pv2, self.out)
        compose.assert_called_once()
        self.assertEqual(compose.call_args.args[4], 'ankle')
        self.assertEqual(camera.call_args.args[0], [compose.return_value])
        return result

    def test_single_available_own_join_is_kept_as_own(self):
        result = self.run_single_own_join({'human_male': {'pick': 'A', 'quality': 'good'}})
        self.assertEqual(result['shoes'], {'human_male': {'join': 'ankle', 'source': 'own'}})
        self.assertEqual(result['needs_manual_review'], [])

    def test_own_missing_prediction_is_manual(self):
        result = self.run_single_own_join({})
        self.assertEqual(result['shoes'], {})
        self.assertEqual(result['needs_manual_review'][0]['race'], 'human_male')
        self.assertEqual(result['races']['human_male']['action'], 'flagged')

    def test_missing_primary_donor_selection_fails_closed(self):
        pv2 = {'lod_approval': {'units': {'human_male/outfit': {'job': 'job', 'lod': '0p4'}}}}
        current = {'slots': {}, 'metrics': {'shoes': {'barefoot': True}}}
        donors = [{'set': 'donor', 'job': 'donor-job', 'lod': '0p4', 'donor_id': 'D1',
                   'title': 'Synthetic donor', 'is_boot': False, 'stage': 'completed'}]
        with mock.patch.object(judge, '_load_unit_layers', return_value=(self.root, current, None)), \
                mock.patch.object(judge, 'ensure_donor_catalog', return_value=(donors, self.root / 'catalog.png')), \
                mock.patch.object(judge, 'compose_full_outfit_mesh', return_value=None), \
                mock.patch.object(judge, '_write_progress'), \
                mock.patch.object(judge, '_run_agy_json', return_value={}):
            with self.assertRaisesRegex(RuntimeError, 'valid primary_donor'):
                judge.judge_outfit(self.root, 'set', pv2, self.out)

    def test_donor_verification_missing_prediction_is_manual(self):
        units = {'human_male/outfit': {'job': 'job', 'lod': '0p4'}}
        current = {'slots': {'outfit_above_ankle': {}, 'foot.l': {}, 'foot.r': {}},
                   'metrics': {'shoes': {'joins': ['ankle']}}}
        donor = {'set': 'donor', 'job': 'donor-job', 'lod': '0p4', 'donor_id': 'D1', 'amounts': {},
                 'races': {'human_male': {'job': 'donor-job', 'lod': '0p4', 'amounts': {}, 'joins': ['ankle']}}}
        with mock.patch.object(judge, '_load_unit_layers', return_value=(self.root, current, None)), \
                mock.patch.object(judge, 'compose_outfit_mesh', return_value=mesh()), \
                mock.patch.object(judge, '_lower_leg_camera', return_value=(None, None, None)), \
                mock.patch.object(judge, '_make_tiles', return_value=[{'out': str(self.out / 'tile.png')}]), \
                mock.patch.object(judge, '_run_blender'), \
                mock.patch.object(judge, '_stitch_ab_sheet'), \
                mock.patch.object(judge, '_judge_batches', return_value={}):
            result = judge._render_and_verify_donors(
                self.root, 'set', units, {'human_male': donor}, self.out, 'donor', judge.random.Random(0))
        self.assertEqual(result['human_male']['verdict'], 'needs_manual_review')

    def test_lane_command_does_not_pass_an_unused_app_url(self):
        argv = lane.task_argv(self.root, {'set_name': 'synthetic_set', 'args': {}})
        self.assertIn('--root', argv)
        self.assertNotIn('--app', argv)

    def test_armour_missing_prediction_is_manual(self):
        pv2 = {'lod_approval': {'units': {'human_male/right_gauntlet_boot': {'job': 'job', 'lod': '0p4'}}}}
        with mock.patch.object(judge, 'compose_armour_boot_mesh', return_value=mesh()), \
                mock.patch.object(judge, '_lower_leg_camera', return_value=(None, None, None)), \
                mock.patch.object(judge, '_make_tiles', return_value=[{'out': str(self.out / 'tile.png')}]), \
                mock.patch.object(judge, '_run_blender'), \
                mock.patch.object(judge, '_stitch_ab_sheet'), \
                mock.patch.object(judge, '_write_progress'), \
                mock.patch.object(judge, '_judge_batches', return_value={}):
            result = judge.judge_armour(self.root, 'set', pv2, self.out)
        self.assertEqual(result['needs_manual_review'][0]['race'], 'human_male')
        self.assertEqual(result['races']['human_male']['action'], 'flagged')


if __name__ == '__main__':
    unittest.main()
