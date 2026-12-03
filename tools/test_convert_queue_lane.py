"""convert_queue.py and the Hyper3D multi-tab lane (tools/hyper3d_pipeline/LANE.md): the Queue setting `hyper3d_parallel`, the
`--hyper3d-lane` flag, when the lane is started, modules in the lane (neither free nor busy), the backlog cap, the idle loop, the
drain request on a graceful stop. Temp roots; convert_job.py, the lane and Firefox are never run.

    python -X utf8 -m pytest tools/test_convert_queue_lane.py -q
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convert_queue as cq  # noqa: E402
from test_convert_queue import Base  # noqa: E402

lane = cq.lane
SERIAL = ['--backend', 'hyper3d', '--allow-paid', '--accept-preview']


class LaneBase(Base):
    def setUp(self):
        super().setUp()
        self.spawned = []
        patches = [mock.patch.object(cq.lane, 'spawn', lambda python, root=None, env=None: self.spawned.append((python, root, env)) or 4242),
                   mock.patch.object(cq, 'hyper3d_python', lambda: 'venv-python'),
                   mock.patch.dict(cq._LANE, {'spawned': 0.0, 'problem': None})]
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])

    def setting(self, value):
        path = self.root / '.codex_jobs' / '_app' / 'settings.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'tripo': 'off', 'hyper3d_parallel': value}))

    def stage(self, modules=('outfit',), name='set_a--abc'):
        job = self.root / 'processing' / name
        job.mkdir(parents=True, exist_ok=True)
        set_id, job_id = name.split('--')
        (job / '.tripo-job.json').write_text(json.dumps({
            'set': set_id, 'job_id': job_id, 'modules': [{'race_gender': 'human_male', 'module': m} for m in modules]}))
        return job

    def out(self, module='outfit', name='set_a--abc'):
        set_id, job_id = name.split('--')
        return self.root / 'models' / set_id / job_id / 'human_male' / module

    def submission(self, module='outfit', name='set_a--abc', exported=False, backend='hyper3d'):
        out = self.out(module, name)
        out.mkdir(parents=True, exist_ok=True)
        record = {'backend': backend, 'status': 'exported' if exported else 'submitted'}
        if exported:
            record['exports'] = {'GLB': {'path': str(out / 'glb.glb')}}
        (out / 'studio_submission.json').write_text(json.dumps(record))

    def in_lane(self, module='outfit', name='set_a--abc'):
        lane.enqueue(self.root, self.out(module, name), self.root / 'views', key=f'human_male/{module}', job=name)

    def run_worker(self, *argv, jobs=None):
        """The worker with `tripo` = off (--no-tripo): every job goes to Hyper3D; the Tripo balance must never be read."""
        with mock.patch.object(cq, 'read_tripo_balance', side_effect=AssertionError('the Tripo balance was read')):
            if jobs is None:
                cq.main(['--sets', 'set_a,set_b', '--poll', '300', '--no-tripo', *argv])
            else:
                with mock.patch.object(cq, 'next_job', lambda sets, **kw: next(jobs)):
                    cq.main(['--sets', 'set_a,set_b', '--poll', '300', '--no-tripo', *argv])


class DispatchTests(LaneBase):
    def test_setting_one_is_the_serial_call_and_no_lane(self):
        for value in (None, 1):
            if value:
                self.setting(value)
            self.converts.clear()
            self.stop_on_nap(1)
            self.run_worker(jobs=iter([(self.job, True), (None, False), (None, False)]))
            self.assertEqual(self.converts, [SERIAL])                       # exactly today's arguments
        self.assertEqual(self.spawned, [])
        self.assertFalse(lane.lane_dir(self.root).exists())

    def test_above_one_the_hyper3d_call_gets_the_lane_flag(self):
        self.setting(4)
        self.code = 5
        self.stop_on_nap(1)
        self.run_worker(jobs=iter([(self.job, True), (None, False), (None, False)]))
        self.assertEqual(self.converts, [SERIAL + ['--hyper3d-lane']])
        events = self.events()
        self.assertTrue(any('WAITING set_a--abc' in l for l in events), events)                # exit 5: waiting, never a failure
        self.assertFalse(any('FAILED' in l for l in events), events)
        self.assertFalse((self.batch / 'convert_locks' / 'set_a--abc.fails').exists())

    def test_the_setting_is_read_every_loop(self):
        self.setting(3)
        jobs = iter([(self.job, True), (self.job, True), (None, False), (None, False)])

        def convert(job, args):
            self.converts.append(list(args))
            self.setting(1)                                                                    # rolled back while the worker runs
            return 5
        self.stop_on_nap(1)
        with mock.patch.object(cq, 'convert', convert):
            self.run_worker(jobs=jobs)
        self.assertEqual(self.converts, [SERIAL + ['--hyper3d-lane'], SERIAL])

    def test_an_unreadable_tripo_balance_still_holds_the_job_with_the_lane_on(self):
        """`tripo` = auto with the lane on: unknown is not zero, the job goes to no backend (and into no lane)."""
        self.setting(4)
        self.stop_on_nap(1)
        with mock.patch.object(cq, 'read_tripo_balance', lambda wait=None: (None, 'studio.mjs balance exit 2')), \
                mock.patch.object(cq, 'next_job', lambda sets, **kw: (self.job, True)):
            cq.main(['--sets', 'set_a', '--poll', '1'])
        self.assertEqual(self.converts, [])
        self.assertTrue(any('HOLD set_a--abc: Tripo balance unreadable' in l for l in self.events()), self.events())
        self.assertEqual(lane.pending(self.root), [])


class LaneServiceTests(LaneBase):
    def test_the_lane_is_started_when_modules_are_queued_and_the_gate_is_open(self):
        self.in_lane()
        self.assertEqual(cq.lane_service(3), 1)
        self.assertEqual(len(self.spawned), 1)
        python, root, env = self.spawned[0]
        self.assertEqual((python, root), ('venv-python', self.root))
        self.assertEqual(json.loads(env[cq.paid_gate.ENV])['root'], str(self.root))            # the lane's paid gate = this root's files
        self.assertEqual(cq.lane_service(3), 1)                                                # not again within LANE_RESPAWN
        self.assertEqual(len(self.spawned), 1)

    def test_no_lane_without_requests_with_setting_one_or_while_one_is_alive(self):
        self.assertEqual(cq.lane_service(3), 0)                                                # nothing queued
        self.in_lane()
        self.assertEqual(cq.lane_service(1), 1)                                                # setting 1: counted, never started
        with lane.try_lane_lock(self.root, owner=True):
            self.assertEqual(cq.lane_service(3), 1)                                            # one is alive
        self.assertEqual(self.spawned, [])

    def test_no_lane_while_the_conversion_gate_is_closed(self):
        self.in_lane()
        closers = {'CONVERT_HOLD': {'reason': 'x'}, 'CONVERT_DRAIN': {}, 'PAUSE': {'scope': ['conversions']},
                   'supervisor_pause.json': {'scope': ['conversions'], 'reason': 'user active'}, 'supervisor_mode.json': {'mode': 'pause'}}
        for name, body in closers.items():
            (self.batch / name).write_text(json.dumps(body))
            self.assertEqual(cq.lane_service(3), 1)
            self.assertEqual(self.spawned, [], name)
            (self.batch / name).unlink()
        cq.lane_service(3)
        self.assertEqual(len(self.spawned), 1)

    def test_a_failure_to_start_the_lane_never_stops_the_worker(self):
        self.in_lane()
        with mock.patch.object(cq.lane, 'spawn', side_effect=OSError('no such interpreter')):
            self.assertEqual(cq.lane_service(3), 1)
            self.assertEqual(cq.lane_service(3), 1)

    def test_a_graceful_stop_asks_the_lane_to_drain(self):
        self.stop_on_nap(1)
        with lane.try_lane_lock(self.root, owner=True):
            self.run_worker(jobs=iter([(None, False)] * 5))
            self.assertTrue(lane.stop_requested(self.root))                                    # names the lane that is alive
        self.assertTrue(any('STOP requested' in l for l in self.events()))

    def test_a_stop_without_a_lane_writes_nothing(self):
        self.stop_on_nap(1)
        self.run_worker(jobs=iter([(None, False)] * 5))
        self.assertFalse(lane.stop_path(self.root).exists())


class ModuleTests(LaneBase):
    def record(self, job):
        return json.loads((job / '.tripo-job.json').read_text())

    def test_a_module_in_the_lane_is_neither_free_nor_busy(self):
        self.setting(3)
        job = self.stage(('body_armor', 'right_gauntlet_boot'))
        self.assertEqual(cq.free_modules(job, self.record(job)), (2, 0))
        self.in_lane('body_armor')
        self.assertEqual(cq.free_modules(job, self.record(job)), (1, 0))
        self.in_lane('right_gauntlet_boot')
        self.assertEqual(cq.free_modules(job, self.record(job)), (0, 0))
        counts, why = cq.candidate(job)
        self.assertIsNone(counts)
        self.assertIn('Hyper3D lane', why)
        self.assertEqual(cq.job_eligible(self.root, job.name), (False, why))                    # the preview app's read-only view agrees
        self.assertEqual(cq.next_job({'set_a'}), (None, False))

    def test_a_module_in_a_tab_is_busy_through_its_module_lock(self):
        """The lane holds convert_job's module lock while a module is in a tab: the worker counts it as being converted."""
        self.setting(3)
        job = self.stage(('body_armor', 'right_gauntlet_boot'))
        self.in_lane('body_armor')
        lock = lane.module_lock_path(self.out('body_armor'))
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getppid()))                                      # a live process: the lane
        self.assertEqual(lock, self.root / 'models' / 'set_a' / 'abc' / '.module_locks' / 'human_male__body_armor.lock')
        self.assertEqual(cq.free_modules(job, self.record(job)), (1, 1))
        self.in_lane('right_gauntlet_boot')
        counts, why = cq.candidate(job)
        self.assertIsNone(counts)
        self.assertIn('Hyper3D lane', why)                                      # the reason names the lane, not "another worker"

    def test_a_request_nobody_serves_does_not_hide_the_module(self):
        """Setting back at 1 and no lane alive: the module is free again, so the worker runs the job and convert_job withdraws
        the request (test_convert_job_lane)."""
        self.setting(3)
        job = self.stage()
        self.in_lane()
        self.assertEqual(cq.free_modules(job, self.record(job)), (0, 0))
        self.setting(1)
        self.assertEqual(cq.free_modules(job, self.record(job)), (1, 0))
        with lane.try_lane_lock(self.root, owner=True):                                         # ... unless a lane still works
            self.assertEqual(cq.free_modules(job, self.record(job)), (0, 0))

    def test_an_exported_module_makes_the_job_a_candidate_again(self):
        self.setting(3)
        job = self.stage()
        self.in_lane()
        self.assertEqual(cq.next_job({'set_a'}), (None, False))
        self.submission(exported=True)                                                          # what the lane leaves behind
        lane.write_result(self.out(), 'exported')
        Path(lane.request_path(self.root, self.out())).unlink()
        self.assertEqual(cq.next_job({'set_a'}), (job, True))

    def test_a_full_lane_skips_jobs_that_would_only_be_queued(self):
        self.setting(2)
        fresh = self.stage(name='set_a--new')                                                   # no record yet: would only be queued
        resumed = self.stage(name='set_a--old')
        self.submission(name='set_a--old')                                                      # submitted on the serial path: lane-bound too
        self.assertTrue(cq.lane_bound(self.out(name='set_a--new')) and cq.lane_bound(self.out(name='set_a--old')))
        self.assertEqual(cq.next_job({'set_a'}, lane_full=True), (None, False))
        self.assertIn(cq.next_job({'set_a'})[0], (fresh, resumed))                              # not full: taken as usual
        ready = self.stage(name='set_a--rdy')
        self.submission(name='set_a--rdy', exported=True)                                       # exported: work for the worker now
        tripo = self.stage(name='set_a--trp')
        self.submission(name='set_a--trp', backend='tripo')                                     # another backend's module: also now
        self.assertFalse(cq.lane_bound(self.out(name='set_a--rdy')) or cq.lane_bound(self.out(name='set_a--trp')))
        candidates = {job.name: cq.candidate(job, lane_full=True)[0] for job in (fresh, resumed, ready, tripo)}
        self.assertEqual(candidates, {'set_a--new': None, 'set_a--old': None, 'set_a--rdy': (1, 0), 'set_a--trp': (1, 0)})
        for lock in (self.batch / 'convert_locks').glob('*.lock'):
            lock.unlink()
        self.assertEqual(cq.next_job({'set_a'}, lane_full=True), (ready, True))

    def test_the_worker_stops_queueing_at_twice_the_slots(self):
        self.setting(2)                                                                         # cap: 4 requests outstanding
        seen = []
        for i in range(4):
            self.in_lane(name=f'set_b--{i}')
        self.stage(name='set_a--new')

        def next_job(sets, **kw):
            seen.append(kw)
            return None, False
        self.stop_on_nap(1)
        with mock.patch.object(cq, 'next_job', next_job), \
                mock.patch.object(cq, 'read_tripo_balance', side_effect=AssertionError('the Tripo balance was read')):
            cq.main(['--sets', 'set_a', '--poll', '300', '--no-tripo'])
        self.assertEqual(seen[0], {'lane_full': True})
        Path(lane.request_path(self.root, self.out(name='set_b--0'))).unlink()                  # a tab finished: below the cap
        seen.clear()
        self.stop_on_nap(1)
        self.naps.clear()
        with mock.patch.object(cq, 'next_job', next_job), \
                mock.patch.object(cq, 'read_tripo_balance', side_effect=AssertionError('the Tripo balance was read')):
            cq.main(['--sets', 'set_a', '--poll', '300', '--no-tripo'])
        self.assertEqual(seen[0], {})                                                           # the plain call, as with setting 1

    def test_the_worker_stays_up_and_looks_often_while_modules_are_in_the_lane(self):
        self.setting(3)
        self.stage()
        self.in_lane()
        self.stop_on_nap(3)
        with mock.patch.object(cq.portable, 'process_running', lambda pattern: False):          # the view runner and every convert_job are gone
            self.run_worker()
        self.assertFalse(any('exiting' in l and 'IDLE' in l for l in self.events()), self.events())
        self.assertEqual(self.converts, [])
        self.assertEqual(set(self.naps), {cq.LANE_POLL})                                        # not --poll 300
        self.assertEqual(len(self.spawned), 1)                                                  # and it started the lane for them

    def test_without_lane_requests_the_idle_loop_is_what_it_was(self):
        self.setting(3)
        self.stop_on_nap(2)
        self.run_worker()
        self.assertEqual(set(self.naps), {300})
        self.assertEqual(self.spawned, [])


class SettingTests(unittest.TestCase):
    def test_the_queue_setting_is_validated_and_read_by_the_lane_client(self):
        v2 = Path(__file__).resolve().parent / 'preview' / 'v2'
        sys.path.insert(0, str(v2))
        import settings  # noqa: PLC0415
        import tempfile
        self.assertEqual((settings.DEFAULTS['hyper3d_parallel'], settings.INT_RANGES['hyper3d_parallel']), (1, (1, lane.MAX_PARALLEL)))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual((settings.load(root)['hyper3d_parallel'], lane.parallel(root)), (1, 1))   # shipped inert
            self.assertEqual(settings.save(root, {'hyper3d_parallel': 4})['hyper3d_parallel'], 4)
            self.assertEqual(lane.parallel(root), 4)                                                # the worker reads the same file
            for bad in (0, 11, '4', True, 2.5):
                with self.assertRaises(settings.SettingsError):
                    settings.save(root, {'hyper3d_parallel': bad})
            self.assertEqual(settings.save(root, {'hyper3d_parallel': 1})['hyper3d_parallel'], 1)
            self.assertEqual(lane.parallel(root), 1)


if __name__ == '__main__':
    unittest.main()
