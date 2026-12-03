"""convert_job.py --ignore-pause (2026-11-27): a user-requested single local pixal3d run that does not wait for the pause.

    python -X utf8 -m pytest tools/tripo_pipeline/test_convert_job_ignore_pause.py -q
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convert_job  # noqa: E402


class IgnorePause(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.batch = self.root / '.codex_jobs' / '_batch'
        self.batch.mkdir(parents=True)
        patch = mock.patch.object(convert_job, 'ROOT', self.root)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, convert_job, 'IGNORE_PAUSE', False)

    def pause(self):
        (self.batch / 'PAUSE').write_text(json.dumps({'reason': 'manual pause-conversions', 'scope': ['conversions']}))
        (self.batch / 'supervisor_mode.json').write_text(json.dumps({'mode': 'pause-conversions'}))

    def test_pause_closes_the_gate_by_default(self):
        self.pause()
        self.assertIn('PAUSE', convert_job.conversion_gate())

    def test_ignore_pause_opens_a_pause_but_never_a_hold_or_drain(self):
        self.pause()
        convert_job.IGNORE_PAUSE = True
        self.assertIsNone(convert_job.conversion_gate())
        (self.batch / 'CONVERT_HOLD').write_text(json.dumps({'reason': 'service restart'}))
        self.assertIn('CONVERT_HOLD', convert_job.conversion_gate())
        (self.batch / 'CONVERT_HOLD').unlink()
        (self.batch / 'CONVERT_DRAIN').write_text('{}')
        self.assertIn('CONVERT_DRAIN', convert_job.conversion_gate())

    def test_refused_for_every_backend_but_local_pixal3d(self):
        for argv in (['j', '--ignore-pause'], ['j', '--backend', 'tripo', '--ignore-pause'], ['j', '--backend', 'hyper3d', '--ignore-pause'],
                     ['j', '--backend', 'formy3d', '--ignore-pause'], ['j', '--backend', 'pixal3d_colab', '--ignore-pause'],
                     ['j', '--backend', 'pixal3d', '--ignore-pause', '--allow-paid']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised:
                convert_job.main(argv)
            self.assertIn('--ignore-pause', str(raised.exception))

    def test_default_is_off(self):
        convert_job.IGNORE_PAUSE = True
        with self.assertRaises(SystemExit):
            convert_job.main(['missing-job', '--backend', 'pixal3d'])   # no such job: stops after the flag is re-read as off
        self.assertFalse(convert_job.IGNORE_PAUSE)


if __name__ == '__main__':
    unittest.main()
