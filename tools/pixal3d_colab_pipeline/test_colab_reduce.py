"""Offline tests of the Colab CPU processing stage (REDUCE.md): reduce_code, reduce_backend, reduce_manager (fake transport), the real
remote/reduce_worker.py against a fake rclone + a fake runner, and convert_job / convert_queue's hand-over rules.

    python -m pytest tools/pixal3d_colab_pipeline/test_colab_reduce.py
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, ROOT / 'tools', ROOT / 'tools' / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import reduce_backend as rb  # noqa: E402
import reduce_code  # noqa: E402
import reduce_manager as rm  # noqa: E402
from test_colab_pipeline import FakeTransport  # noqa: E402

SET, JOB, RACE, MODULE = 'demo_set_01', 'abc123def456', 'human_male', 'outfit'


def make_root(tmp):
    """A checkout-shaped scratch root with one collected module (source.glb) and its job's frozen base-view snapshot."""
    root = Path(tmp)
    out = root / 'models' / SET / JOB / RACE / MODULE
    out.mkdir(parents=True)
    (out / 'source.glb').write_bytes(b'glTF' + os.urandom(2000))
    snap = root / 'processing' / f'{SET}--{JOB}' / '.base_views' / RACE
    snap.mkdir(parents=True)
    (snap / 'transforms.json').write_text('{"frames": []}', encoding='utf-8')
    (snap / 'palette.json').write_text('{"scheme": "white_anchor_v2"}', encoding='utf-8')
    (snap / 'front.png').write_bytes(b'\x89PNG fake')
    return root, out


def spec():
    return {'key': f'{RACE}/{MODULE}', 'set': SET, 'job_id': JOB, 'race': RACE, 'module': MODULE, 'backend': 'hyper3d',
            'split': {'method': 'none', 'why': 'outfit has no rigid piece split'}, 'feature_labels': None, 'no_align': None,
            'reduce': {'separable': False, 'piece_colours': False, 'omit_views': [], 'wearable_method': None, 'knee_cops': False,
                       'feature_labels': None}}


def result_archive(remote_root):
    """What a worker publishes: the module folder's outputs (reduced/ with a manifest that names runtime paths, the step records)."""
    buffer = io.BytesIO()
    files = {
        'reduced/manifest.json': json.dumps({'cameras': f'{remote_root}/processing/{SET}--{JOB}/.base_views/{RACE}/transforms.json',
                                             'note': f'job snapshot {remote_root}/processing', 'levels': {'0p4': {'triangles': 10}}}),
        'reduced/lod_error_0p4.glb': 'GLB',
        'align_step.json': json.dumps({'status': 'done'}),
        'colab_reduce_steps.json': json.dumps({'split': {'status': 'skipped'}, 'align': {'status': 'done'}, 'winding': {'status': 'done'},
                                               'timings': {'total_s': 300.0, 'reduce_s': 200.0}, 'rid': 'x', 'remote_root': remote_root}),
    }
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        for name, text in files.items():
            data = text.encode('utf-8')
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class ReduceFake(FakeTransport):
    remote = 'fake:root'

    def __init__(self):
        super().__init__()
        self.prefix = 'r3dc-'
        self.cache = {}
        self.uploads = []

    def upload_dir(self, local, rel, timeout=300, bwlimit=None):
        self._check('upload_dir')
        self.uploads.append((rel, bwlimit))
        for path in Path(local).iterdir():
            self.files[f'{rel}/{path.name}'] = path.read_bytes()

    def cache_exists(self, name):
        return name in self.cache

    def upload_cache(self, local, name, timeout=900):
        self.cache[name] = Path(local).read_bytes()

    def colab_ssh(self, name, script, timeout=120):
        self.calls.append(f'ssh:{name}')
        self.ssh_log.append((name, script))
        return self.ssh_result or (0, 'R3DC_STARTED\n')

    def work(self, rid, vm, remote_root='/content/r3d/code/h/imageto3d'):
        """A worker: claim, process, publish."""
        self.claim(rid, vm)
        data = result_archive(remote_root)
        self.files[f'queue/done/{rid}/result.tgz'] = data
        self.files[f'queue/done/{rid}/result.json'] = json.dumps({'rid': rid, 'vm': vm, 'slot': 1, 'seconds': 310, 'bytes': len(data),
                                                                   'sha256': hashlib.sha256(data).hexdigest(), 'remote_root': remote_root,
                                                                   'timings': {'total_s': 300.0}, 'host': {'max_child_rss_mb': 4000}}).encode()
        self.files[f'queue/done/{rid}/DONE'] = b'x'
        self.delete_dir(f'queue/claimed/{rid}')

    def claim(self, rid, vm):
        self.move(f'queue/pending/{rid}', f'queue/claimed/{rid}')
        self.files[f'queue/claimed/{rid}/claim.json'] = json.dumps({'vm': vm, 'slot': 1}).encode()


def config(**more):
    base = rb.load_config()
    base.update({'namespace': None, 'loop_interval_s': 0, 'idle_poll_s': 0, 'usage_interval_s': 0, 'dead_after_s': 900,
                 'touch_interval_s': 0}, **more)
    return base


class SnapshotTest(unittest.TestCase):
    def test_snapshot_is_stable_and_holds_the_chain(self):
        code1, blob1, names = reduce_code.snapshot(ROOT)
        code2, blob2, _ = reduce_code.snapshot(ROOT)
        self.assertEqual((code1, blob1), (code2, blob2))
        for rel in ('tools/tripo_pipeline/convert_job.py', 'tools/tripo_pipeline/reduce_model.py', 'tools/tripo_pipeline/config.json',
                    # the colour LOD step runs on the runtime too (2026-11-29): the generator, its Blender side and what they import
                    'tools/tripo_pipeline/colour_lod.py', 'tools/tripo_pipeline/colour_lod_blender.py', 'tools/tripo_pipeline/lod_levels.py',
                    'tools/tripo_pipeline/segment_first.py', 'tools/tripo_pipeline/wearcut.py', 'tools/tripo_pipeline/wearcut_rules.py',
                    'tools/tripo_pipeline/wearcut_blender.py', 'tools/tripo_pipeline/symmetry.py', 'tools/tripo_pipeline/seam_metrics.py',
                    'tools/tripo_pipeline/fix_winding.py', 'tools/tripo_pipeline/body_fit.py', 'tools/tripo_pipeline/portable.py',
                    'tools/lowpoly/lib/libmeshoptimizer.so', 'tools/paid_gate.py', 'tools/pixal3d_colab_pipeline/reduce_runner.py',
                    'tools/outfit_studio/core/transform.py', 'base_views/human_male/parts.npz', 'tools/preview/cache/bases/human_male.npz'):
            self.assertIn(rel, names)
        self.assertFalse([n for n in names if n.endswith('.png') or '/test_' in n or 'archive' in n])
        with tarfile.open(fileobj=io.BytesIO(blob1)) as tar:
            self.assertTrue(all(m.name.startswith('imageto3d/') for m in tar.getmembers()))


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.out = make_root(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_submit_registers_and_stages_inputs(self):
        rid = rb.submit(self.out, spec(), self.root)
        self.assertEqual(rid, f'{SET}__{JOB}__{RACE}__{MODULE}__r1')
        self.assertEqual(rb.read_state(self.out)['state'], 'staged')
        self.assertEqual(list(rb.registered(self.root)), [rid])
        self.assertTrue(rb.waiting(self.out))
        folder, job = rb.stage_inputs(self.out, rb.read_state(self.out), 'codehash', self.root)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['inputs.tgz', 'job.json', 'source.glb.gz'])
        self.assertEqual(job['module_rel'], f'models/{SET}/{JOB}/{RACE}/{MODULE}')
        self.assertEqual(job['source_sha256'], hashlib.sha256((self.out / 'source.glb').read_bytes()).hexdigest())
        with tarfile.open(folder / 'inputs.tgz') as tar:
            names = tar.getnames()
        self.assertIn(f'processing/{SET}--{JOB}/.base_views/{RACE}/transforms.json', names)
        self.assertFalse([n for n in names if n.endswith('.png')])          # cameras exist: the PNGs are not needed

    def test_install_maps_paths_moves_reduced_last_and_keeps_local_leftovers(self):
        (self.out / 'reduced').mkdir()
        (self.out / 'reduced' / 'partial.txt').write_text('an interrupted local run')
        archive = Path(self.tmp.name) / 'r.tgz'
        remote_root = '/content/r3d/code/h/imageto3d'
        archive.write_bytes(result_archive(remote_root))
        names = rb.install_results(self.out, archive, remote_root, self.root)
        self.assertEqual(names, ['align_step.json', 'colab_reduce_steps.json', 'reduced'])
        manifest = json.loads((self.out / 'reduced' / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(manifest['cameras']), self.root / 'processing' / f'{SET}--{JOB}' / '.base_views' / RACE / 'transforms.json')
        self.assertNotIn('/content/', manifest['note'])
        aside = list((self.out / rb.REPLACED).glob('*/reduced/partial.txt'))
        self.assertEqual(len(aside), 1)
        self.assertTrue((self.out / 'source.glb').is_file())
        self.assertFalse((self.out / rb.UNPACK).exists())

    def test_install_refuses_unsafe_archives(self):
        archive = Path(self.tmp.name) / 'bad.tgz'
        with tarfile.open(archive, 'w:gz') as tar:
            info = tarfile.TarInfo('../escape.txt')
            info.size = 1
            tar.addfile(info, io.BytesIO(b'x'))
        with self.assertRaises(rb.Stop):
            rb.install_results(self.out, archive, '/x', self.root)

    def test_steps_only_after_download_and_requeue_of_a_failure(self):
        rb.submit(self.out, spec(), self.root)
        (self.out / rb.STEPS).write_text(json.dumps({'split': {}, 'align': {}, 'winding': {}}))
        self.assertIsNone(rb.steps(self.out))
        rb.set_state(self.out, 'downloaded')
        self.assertEqual(rb.steps(self.out)['align'], {})
        rb.set_state(self.out, 'failed', error='boom')
        with mock.patch('builtins.print'):
            rb.requeue(self.out, self.root)
        state = rb.read_state(self.out)
        self.assertEqual((state['state'], state['rid'], state['attempt']), ('staged', f'{SET}__{JOB}__{RACE}__{MODULE}__r2', 2))
        self.assertEqual(list(rb.registered(self.root)), [state['rid']])


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.out = make_root(self.tmp.name)
        self.settings({'colab_downloads': True, 'reduce_location': 'colab_cpu'})
        self.fake = ReduceFake()
        self.manager = rm.ReduceManager(self.root, config(), self.fake, threads=False)
        patcher = mock.patch('builtins.print')
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, data):
        path = self.root / '.codex_jobs' / '_app' / 'settings.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')

    def test_full_cycle_upload_scale_process_download(self):
        rid = rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        state = rb.read_state(self.out)
        self.assertEqual(state['state'], 'queued')
        self.assertIn(f'queue/pending/{rid}/READY', self.fake.files)
        self.assertIn(f'queue/pending/{rid}/source.glb.gz', self.fake.files)
        self.assertEqual(len(self.fake.cache), 1)                       # the code snapshot, once
        self.assertIn('new:r3dc-1:CPU-HM', self.fake.calls)              # a CPU runtime for the backlog
        script = self.fake.ssh_texts()[0]
        self.assertIn('/content/r3d/reduce_worker.py', script)
        self.assertNotIn('SECRET-TOKEN', ' '.join(self.fake.calls))
        self.fake.beat('r3dc-1', 'busy', rids=[rid], slots=[{'slot': 1, 'rid': rid}])
        self.fake.work(rid, 'r3dc-1')
        self.manager.tick()
        state = rb.read_state(self.out)
        self.assertEqual(state['state'], 'downloaded')
        self.assertTrue((self.out / 'reduced' / 'manifest.json').is_file())
        self.assertEqual(rb.steps(self.out)['align']['status'], 'done')
        self.manager.tick()                                              # Drive cleaned, registration removed
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/done/{rid}/')])
        self.assertEqual(rb.registered(self.root), {})
        status = json.loads((self.root / '.codex_jobs' / '_batch' / rm.STATUS).read_text(encoding='utf-8'))
        self.assertEqual(status['stats']['modules'], 1)
        self.assertEqual(status['setting'], 'colab_cpu')

    def test_upload_window_and_bwlimit_settings(self):
        rb.submit(self.out, spec(), self.root)
        self.settings({'colab_downloads': True, 'colab_upload_window': '00:00-00:01', 'colab_upload_bwlimit': '500k'})
        with mock.patch.object(rm.cm(), 'in_window', return_value=False):
            self.manager.tick()
        self.assertEqual(rb.read_state(self.out)['state'], 'staged')
        with mock.patch.object(rm.cm(), 'in_window', return_value=True):
            self.manager.tick()
        self.assertEqual(self.fake.uploads[-1][1], '500k')

    def test_downloads_wait_while_the_setting_is_off(self):
        rid = rb.submit(self.out, spec(), self.root)
        self.settings({'colab_downloads': False})
        self.manager.tick()
        self.fake.work(rid, 'r3dc-1')
        self.manager.tick()
        self.assertEqual(rb.read_state(self.out)['state'], 'processed')
        self.assertFalse((self.out / 'reduced').exists())

    def test_a_gone_worker_claim_is_requeued_and_a_job_failure_fails_the_module(self):
        rid = rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.fake.claim(rid, 'r3dc-9')                                   # a runtime that does not exist
        self.manager.tick()
        self.manager.tick()
        self.assertIn(f'queue/pending/{rid}/READY', self.fake.files)
        self.assertEqual(rb.read_state(self.out)['gone_requeues'], 1)
        self.fake.claim(rid, 'r3dc-1')
        self.fake.files[f'queue/failed/{rid}/error.json'] = json.dumps({'kind': 'job', 'error': 'reduce_runner.py exited 1',
                                                                         'log_tail': 'Traceback\nValueError: boom'}).encode()
        self.fake.delete_dir(f'queue/claimed/{rid}')
        self.manager.tick()
        state = rb.read_state(self.out)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('boom', state['error'])

    def test_gate_stops_uploads_and_starts_and_sets_the_pause_marker(self):
        rb.submit(self.out, spec(), self.root)
        (self.root / '.codex_jobs' / '_batch' / 'CONVERT_HOLD').write_text('{"reason": "test"}')
        self.manager.tick()
        self.assertEqual(rb.read_state(self.out)['state'], 'staged')
        self.assertIn('queue/pending/_PAUSE', self.fake.files)
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])

    def test_pause_conversions_allows_reductions_while_pause_all_blocks(self):
        batch = self.root / '.codex_jobs' / '_batch'
        batch.mkdir(parents=True, exist_ok=True)
        # Mode pause-conversions with supervisor's mirrored PAUSE: 3D conversions stay paused (cm.gate), reductions run!
        (batch / 'supervisor_mode.json').write_text(json.dumps({'mode': 'pause-conversions'}), encoding='utf-8')
        pause_bytes = (json.dumps({'reason': 'manual pause-conversions', 'scope': ['conversions']}) + '\n').encode('utf-8')
        (batch / 'PAUSE').write_bytes(pause_bytes)
        (batch / 'supervisor_pause.json').write_text(json.dumps({
            'reason': 'manual pause-conversions', 'scope': ['conversions'],
            'mirror': hashlib.sha256(pause_bytes).hexdigest(),
        }), encoding='utf-8')
        self.assertIsNotNone(rm.cm().gate(self.root))
        self.assertIsNone(self.manager.gate())
        # Mode pause ("Pause all") blocks reductions too.
        (batch / 'supervisor_mode.json').write_text(json.dumps({'mode': 'pause'}), encoding='utf-8')
        self.assertIsNotNone(self.manager.gate())
        # Independent manual PAUSE file (not mirrored) blocks reductions even in pause-conversions.
        (batch / 'supervisor_mode.json').write_text(json.dumps({'mode': 'pause-conversions'}), encoding='utf-8')
        (batch / 'PAUSE').write_text(json.dumps({'reason': 'maintenance', 'scope': ['conversions']}), encoding='utf-8')
        self.assertIn('maintenance', self.manager.gate() or '')

    def test_idle_runtime_is_stopped_and_cap_and_balance_are_respected(self):
        self.fake.sessions.append('r3dc-1')
        self.fake.beat('r3dc-1', 'idle', since='2026-11-27T10:00:00Z', at='2026-11-27T10:10:00Z',
                       version=self.manager.worker_version(), slots=[{'slot': 1}])
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()                                              # work queued: the idle runtime is kept
        self.assertNotIn('r3dc-1', self.fake.stopped)
        self.settings({'colab_cpu_max_instances': 1, 'colab_downloads': True})
        self.assertEqual(self.manager.max_instances(), 1)
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])   # one runtime = the cap
        self.fake.claim(rb.read_state(self.out)['rid'], 'r3dc-1')
        self.fake.delete_dir('queue/pending/' + rb.read_state(self.out)['rid'])
        self.manager.tick()
        self.assertIn('r3dc-1', self.fake.stopped)                       # idle 600 s and nothing ready


OTHER_JOB = 'fedcba654321'


class BatchTest(unittest.TestCase):
    """Batching of NEW CPU runtimes (reduce_manager.batch_ready, reduce_upstream): colab_cpu_min_batch / colab_cpu_max_wait_min / drained."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.out = make_root(self.tmp.name)
        self.settings({})
        self.fake = ReduceFake()
        self.manager = rm.ReduceManager(self.root, config(), self.fake, threads=False)
        patcher = mock.patch('builtins.print')
        patcher.start()
        self.addCleanup(patcher.stop)
        # the job of make_root's module: its only module is handed to Colab, so it holds nothing upstream
        self.record(f'processing/{SET}--{JOB}', JOB, [MODULE])
        self.sets([SET])

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, data):
        path = self.root / '.codex_jobs' / '_app' / 'settings.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'colab_downloads': True, 'reduce_location': 'colab_cpu', **data}), encoding='utf-8')

    def sets(self, names):
        path = self.root / '.codex_jobs' / '_batch' / 'convert_sets.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# the convert list\n' + '\n'.join(names) + '\n', encoding='utf-8')

    def record(self, folder, job_id, modules, **more):
        path = self.root / folder / '.tripo-job.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'set': SET, 'job_id': job_id, 'modules': [{'race_gender': RACE, 'module': m} for m in modules],
                                    'module_conversion': {}, **more}), encoding='utf-8')

    def busy_upstream(self):
        """A listed job in multiview_ready/ whose module is not converted and not handed to Colab: more work is coming."""
        self.record(f'multiview_ready/{SET}--{OTHER_JOB}', OTHER_JOB, ['body_armor'])

    def extra_module(self, name):
        out = self.root / 'models' / SET / JOB / RACE / name
        out.mkdir(parents=True)
        (out / 'source.glb').write_bytes(b'glTF' + os.urandom(100))
        rb.submit(out, spec(), self.root)
        return out

    def new_runtimes(self):
        return [c for c in self.fake.calls if c.startswith('new:')]

    def status(self):
        return json.loads((self.root / '.codex_jobs' / '_batch' / rm.STATUS).read_text(encoding='utf-8'))

    def test_below_the_batch_size_with_work_upstream_no_runtime_starts(self):
        self.busy_upstream()
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.assertEqual(rb.read_state(self.out)['state'], 'queued')           # uploads still happen ahead
        self.assertEqual(self.new_runtimes(), [])
        batch = self.status()['batch']
        self.assertTrue(batch['waiting'])
        self.assertEqual((batch['backlog'], batch['min_batch'], batch['decision']), (1, 8, 'wait'))
        self.assertIs(batch['upstream']['drained'], False)
        self.assertIn('backlog 1 < 8, upstream busy', batch['detail'])
        waits = [e for e in self.manager.events if e['event'] == 'WAIT']
        self.assertEqual(len(waits), 1)
        self.manager.tick()
        self.assertEqual(len([e for e in self.manager.events if e['event'] == 'WAIT']), 1)   # the same note is not repeated
        self.assertEqual(self.new_runtimes(), [])

    def test_the_batch_size_starts_a_runtime(self):
        self.busy_upstream()
        self.settings({'colab_cpu_min_batch': 2})
        rb.submit(self.out, spec(), self.root)
        self.extra_module('body_armor')
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-1:CPU-HM'])
        batch = self.status()['batch']
        self.assertEqual((batch['waiting'], batch['decision'], batch['detail']), (False, 'start', 'backlog 2 >= 2'))

    def test_a_drained_upstream_starts_a_runtime_for_a_small_backlog(self):
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-1:CPU-HM'])
        batch = self.status()['batch']
        self.assertEqual(batch['decision'], 'start')
        self.assertIs(batch['upstream']['drained'], True)

    def test_waiting_ends_when_the_upstream_drains(self):
        self.busy_upstream()
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), [])
        shutil.rmtree(self.root / 'multiview_ready' / f'{SET}--{OTHER_JOB}')      # the job was converted / moved on
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-1:CPU-HM'])
        self.assertEqual([e['event'] for e in self.manager.events if e['event'] in ('WAIT', 'BATCH')], ['WAIT', 'BATCH'])

    def test_what_counts_as_upstream(self):
        import reduce_upstream as up
        rb.submit(self.out, spec(), self.root)
        self.assertEqual(up.upstream(self.root)[0], True)
        self.record(f'multiview_ready/{SET}--{OTHER_JOB}', OTHER_JOB, ['body_armor'])
        self.assertEqual(up.upstream(self.root)[0], False)
        self.sets([f'{SET}', f'!{SET}'])                                          # excluded from the convert list: not ours to wait for
        self.assertEqual(up.upstream(self.root)[0], True)
        self.sets(['other_set'])
        self.assertEqual(up.upstream(self.root)[0], True)
        self.sets([SET])
        (self.root / '.codex_jobs' / '_batch' / 'convert_locks').mkdir(parents=True, exist_ok=True)
        (self.root / '.codex_jobs' / '_batch' / 'convert_locks' / f'{SET}--{OTHER_JOB}.fails').write_text('3')
        self.assertEqual(up.upstream(self.root)[0], True)                         # failed out: never retried
        (self.root / 'multiview_ready' / f'{SET}--{OTHER_JOB}' / '.tripo-job.json').write_text('{ broken', encoding='utf-8')
        (self.root / '.codex_jobs' / '_batch' / 'convert_locks' / f'{SET}--{OTHER_JOB}.fails').unlink()
        drained, why = up.upstream(self.root)
        self.assertIsNone(drained)                                                # cannot tell = not drained
        self.assertIn('cannot tell', why)
        shutil.rmtree(self.root / 'multiview_ready' / f'{SET}--{OTHER_JOB}')
        (self.root / 'processing_views' / f'{SET}--{OTHER_JOB}').mkdir(parents=True)
        self.assertIn('views are being generated', up.upstream(self.root)[1])
        (self.root / 'processing_views' / f'{SET}--{OTHER_JOB}').rmdir()
        lock = self.root / 'models' / SET / JOB / '.module_locks' / f'{RACE}__{MODULE}.lock'
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getpid()), encoding='utf-8')
        self.assertIn('being converted', up.upstream(self.root)[1])               # a live module lock = a conversion is running
        lock.write_text('999999999', encoding='utf-8')                            # a dead holder's lock is stale
        self.assertEqual(up.upstream(self.root)[0], True)

    def test_an_unreadable_convert_list_is_not_drained(self):
        import reduce_upstream as up
        self.busy_upstream()
        with mock.patch.object(Path, 'read_text', side_effect=PermissionError('locked')):
            drained, why = up.upstream(self.root)
        self.assertIsNone(drained)
        self.assertIn('cannot tell', why)

    def test_the_longest_wait_starts_a_runtime_anyway(self):
        self.busy_upstream()
        self.settings({'colab_cpu_max_wait_min': 60})
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), [])
        self.manager.clock = lambda: time.time() + 2 * 3600                       # the module has waited two hours
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-1:CPU-HM'])
        self.assertIn('waited', self.status()['batch']['detail'])

    def test_a_longest_wait_of_zero_never_forces_a_runtime(self):
        self.busy_upstream()
        self.settings({'colab_cpu_max_wait_min': 0})
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.manager.clock = lambda: time.time() + 30 * 24 * 3600
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), [])
        self.assertTrue(self.status()['batch']['waiting'])

    def test_a_batch_size_of_one_is_the_old_behaviour(self):
        self.busy_upstream()
        self.settings({'colab_cpu_min_batch': 1})
        rb.submit(self.out, spec(), self.root)
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-1:CPU-HM'])
        self.assertEqual(self.status()['batch']['detail'], 'batching off (colab_cpu_min_batch 1)')

    def test_a_running_runtime_keeps_the_per_slot_formula_and_its_work(self):
        self.busy_upstream()
        self.settings({'colab_cpu_max_instances': 2})
        self.fake.sessions.append('r3dc-1')
        self.fake.beat('r3dc-1', 'busy', since='2026-11-27T10:00:00Z', at='2026-11-27T10:10:00Z', version=self.manager.worker_version(),
                       slots=[{'slot': 1}])
        rb.submit(self.out, spec(), self.root)
        self.extra_module('body_armor')
        self.manager.tick()
        self.assertEqual(self.new_runtimes(), ['new:r3dc-2:L4'])                   # 2 modules > 1 slot (CPU-HM at cap 1 -> simultaneous L4)
        self.assertFalse(self.status()['batch']['waiting'])
        self.assertFalse([e for e in self.manager.events if e['event'] == 'WAIT'])

    def test_the_settings_fall_back_to_the_config_defaults(self):
        self.assertEqual((self.manager.min_batch(), self.manager.max_wait_min()), (8, 180.0))
        self.settings({'colab_cpu_min_batch': 99, 'colab_cpu_max_wait_min': -5})   # out of range: the defaults
        self.assertEqual((self.manager.min_batch(), self.manager.max_wait_min()), (8, 180.0))
        self.settings({'colab_cpu_min_batch': 3, 'colab_cpu_max_wait_min': 0})
        self.assertEqual((self.manager.min_batch(), self.manager.max_wait_min()), (3, 0.0))


class HandoverTest(unittest.TestCase):
    """convert_job.colab_reduce_handover and convert_queue.free_modules."""

    def setUp(self):
        import convert_job
        self.cj = convert_job
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.out = make_root(self.tmp.name)
        patcher = mock.patch.object(convert_job, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        quiet = mock.patch('builtins.print')
        quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, location):
        path = self.root / '.codex_jobs' / '_app' / 'settings.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'reduce_location': location}), encoding='utf-8')

    def test_local_setting_reduces_here(self):
        self.settings('local')
        self.assertIsNone(self.cj.colab_reduce_handover('k', self.out, spec()))
        self.assertIsNone(rb.read_state(self.out))

    def test_colab_setting_hands_over_and_waits(self):
        self.settings('colab_cpu')
        with mock.patch.object(rb, 'ROOT', self.root):
            with self.assertRaises(self.cj.ColabNotReady) as caught:
                self.cj.colab_reduce_handover('k', self.out, spec())
        self.assertTrue(str(caught.exception.args[0]).startswith('waiting'))
        self.assertEqual(rb.read_state(self.out)['state'], 'staged')
        self.assertEqual(len(rb.registered(self.root)), 1)
        self.settings('local')                       # once handed over it stays on Colab
        with self.assertRaises(self.cj.ColabNotReady):
            self.cj.colab_reduce_handover('k', self.out, spec())

    def test_failure_stops_on_colab_and_falls_back_when_local(self):
        rb.submit(self.out, spec(), self.root)
        rb.set_state(self.out, 'failed', error='boom')
        self.settings('colab_cpu')
        with self.assertRaises(SystemExit):
            self.cj.colab_reduce_handover('k', self.out, spec())
        self.settings('local')
        self.assertIsNone(self.cj.colab_reduce_handover('k', self.out, spec()))

    def test_queue_counts_a_waiting_module_as_neither_free_nor_busy(self):
        import convert_queue
        record = {'set': SET, 'job_id': JOB, 'modules': [{'race_gender': RACE, 'module': MODULE}], 'module_conversion': {}}
        self.assertEqual(convert_queue.free_modules(None, record, self.root), (1, 0))
        rb.submit(self.out, spec(), self.root)
        self.assertEqual(convert_queue.free_modules(None, record, self.root), (0, 0))
        self.assertTrue(convert_queue.reduce_pending(self.root))
        rb.set_state(self.out, 'downloaded')
        self.assertEqual(convert_queue.free_modules(None, record, self.root), (1, 0))

    def test_reduce_command_is_the_local_command(self):
        command = self.cj.reduce_command(Path('s.glb'), Path('r'), piece_colours=True, knee_cops=True, omit_views=('back',))
        self.assertEqual(command[1:8], ['-b', '-t', '6', '--python', str(self.cj.TOOLS / 'reduce_model.py'), '--', 's.glb'])
        self.assertEqual(command[9:], ['--adaptive-hue', 'on', '--omit-views', 'back', '--knee-cops'])


class RunnerTest(unittest.TestCase):
    """reduce_runner.main with a fake reduction: the colour LOD step runs after it and its record goes into colab_reduce_steps.json."""

    def setUp(self):
        import convert_job
        import reduce_runner
        self.cj, self.rr = convert_job, reduce_runner
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.out = make_root(self.tmp.name)
        self.calls = []
        for patcher in (mock.patch.object(reduce_runner, 'ROOT', self.root), mock.patch.object(reduce_runner.subprocess, 'run', self.fake_reduce),
                        mock.patch('builtins.print')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_reduce(self, command, **kwargs):
        self.assertTrue(any('reduce_model.py' in str(c) for c in command), command)
        self.calls.append('reduce')
        (self.out / 'reduced').mkdir(exist_ok=True)
        (self.out / 'reduced' / 'manifest.json').write_text('{"levels": {}}', encoding='utf-8')
        return mock.Mock(returncode=0)

    def run_job(self, colour_spec='absent', step=None):
        job = {'rid': 'r1', 'spec': spec(), 'code': 'h', 'module_rel': f'models/{SET}/{JOB}/{RACE}/{MODULE}'}
        if colour_spec != 'absent':
            job['spec']['colour_lod'] = colour_spec
        path = Path(self.tmp.name) / 'job.json'
        path.write_text(json.dumps(job), encoding='utf-8')

        def colour(out, module, levels=None, where='local'):
            self.calls.append(('colour', Path(out), module, list(levels), where))
            return {'status': 'done', 'levels': {lv: {'triangles': 1} for lv in levels}, 'seconds': 1.0, 'warnings': [], 'where': where}
        with mock.patch.object(self.cj, 'colour_lod_step', step or colour):
            code = self.rr.main([str(path)])
        return code, json.loads((self.out / rb.STEPS).read_text(encoding='utf-8'))

    def test_the_colour_levels_follow_the_reduction_and_are_recorded(self):
        code, steps = self.run_job({'enabled': True, 'levels': ['0p4c', '0p2c']})
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, ['reduce', ('colour', self.out, MODULE, ['0p4c', '0p2c'], 'colab')])
        self.assertEqual(steps['steps'], ['reduce', 'colour_lod'])
        self.assertEqual((steps['colour_lod']['status'], steps['colour_lod']['where']), ('done', 'colab'))
        self.assertIn('colour_lod_s', steps['timings'])

    def test_a_spec_of_older_code_follows_the_snapshot_config(self):
        code, steps = self.run_job()                        # no `colour_lod` in the spec: config.json of the snapshot (on, 0p4c and 0p2c)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[1][3], ['0p4c', '0p2c'])

    def test_switched_off_and_a_failure_never_fail_the_job(self):
        code, steps = self.run_job({'enabled': False, 'levels': ['0p4c']})
        self.assertEqual((code, self.calls, steps['steps'], steps['colour_lod']['status']), (0, ['reduce'], ['reduce'], 'skipped'))

        def boom(*a, **k):
            raise RuntimeError('no scipy here')
        code, steps = self.run_job({'enabled': True, 'levels': ['0p4c']}, step=boom)
        self.assertEqual((code, steps['colour_lod']['status'], steps['colour_lod']['where']), (0, 'failed', 'colab'))
        self.assertIn('no scipy here', steps['colour_lod']['error'])
        self.assertEqual(steps['steps'], ['reduce', 'colour_lod'])

    def test_the_download_brings_the_colour_levels_home(self):
        """The worker packs the whole module folder (but source.glb): the colour files and colour_lods.json install with reduced/."""
        remote_root = '/content/r3d/code/h/imageto3d'
        buffer = io.BytesIO()
        files = {'reduced/manifest.json': json.dumps({'cameras': f'{remote_root}/processing/x', 'levels': {}}),
                 'reduced/colour_lods.json': json.dumps({'levels': {'0p4c': {'triangles': 9}}, 'module': f'models/{SET}/{JOB}/{RACE}/{MODULE}'}),
                 'reduced/lod_error_0p4c.glb': 'G', 'reduced/lod_error_0p4c_colors.npz': 'N', 'reduced/lod_error_0p4c__wearable.glb': 'W',
                 'colour_lod_step.log': 'log', 'wearcut/labels.npz': 'L',
                 'colab_reduce_steps.json': json.dumps({'steps': ['reduce', 'colour_lod'], 'colour_lod': {'status': 'done', 'where': 'colab'},
                                                        'timings': {}, 'rid': 'r1'})}
        with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text.encode()))
        archive = Path(self.tmp.name) / 'r.tgz'
        archive.write_bytes(buffer.getvalue())
        names = rb.install_results(self.out, archive, remote_root, self.root, rb.load_config().get('result_exclude') or ())
        self.assertEqual(names, ['colab_reduce_steps.json', 'colour_lod_step.log', 'reduced', 'wearcut'])
        for name in ('colour_lods.json', 'lod_error_0p4c.glb', 'lod_error_0p4c_colors.npz', 'lod_error_0p4c__wearable.glb'):
            self.assertTrue((self.out / 'reduced' / name).is_file(), name)
        rb.set_state(self.out, 'downloaded')
        self.assertEqual(rb.steps(self.out)['colour_lod'], {'status': 'done', 'where': 'colab'})
        self.assertEqual(self.cj.colour_lod_missing(self.out, ['0p4c', '0p2c']), ['0p2c'])


FAKE_RCLONE = r'''
import json, os, shutil, sys, time
root = os.environ['FAKE_DRIVE']
valued = {'--low-level-retries', '--timeout', '--contimeout', '--retries', '--include', '--exclude', '--bwlimit'}
args, includes, excludes, i = [], [], [], 1
while i < len(sys.argv):
    a = sys.argv[i]
    if a in valued:
        (includes if a == '--include' else excludes if a == '--exclude' else []).append(sys.argv[i + 1]); i += 2
    elif a.startswith('-'):
        i += 1
    else:
        args.append(a); i += 1
loc = lambda p: os.path.join(root, p.split(':', 1)[1]) if p.startswith('fake:') else p
cmd, paths = args[0], [loc(p) for p in args[1:]]
if cmd == 'lsjson':
    rows = []
    if os.path.isdir(paths[0]):
        for base, _, files in os.walk(paths[0]):
            for name in files:
                rel = os.path.relpath(os.path.join(base, name), paths[0]).replace(os.sep, '/')
                if not includes or any((inc == '/*/' + name and rel.count('/') == 1) or inc == '/' + rel for inc in includes):
                    rows.append({'Path': rel, 'ModTime': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(os.path.getmtime(os.path.join(base, name))))})
    print(json.dumps(rows))
elif cmd == 'moveto':
    if not os.path.exists(paths[0]):
        sys.exit(3)
    os.makedirs(os.path.dirname(paths[1]), exist_ok=True)
    os.rename(paths[0], paths[1])
elif cmd == 'rcat':
    os.makedirs(os.path.dirname(paths[0]), exist_ok=True)
    open(paths[0], 'w').write(sys.stdin.read())
elif cmd == 'cat':
    if not os.path.exists(paths[0]):
        sys.exit(3)
    sys.stdout.write(open(paths[0]).read())
elif cmd in ('copy', 'copyto'):
    if not os.path.exists(paths[0]):
        sys.exit(3)
    if os.path.isdir(paths[0]):
        for base, _, files in os.walk(paths[0]):
            for name in files:
                if name in [e.strip('/') for e in excludes]:
                    continue
                rel = os.path.relpath(os.path.join(base, name), paths[0])
                os.makedirs(os.path.dirname(os.path.join(paths[1], rel)), exist_ok=True)
                shutil.copy2(os.path.join(base, name), os.path.join(paths[1], rel))
    else:
        os.makedirs(os.path.dirname(paths[1]) or '.', exist_ok=True)
        shutil.copy2(paths[0], paths[1])
elif cmd == 'purge':
    shutil.rmtree(paths[0], ignore_errors=True)
else:
    sys.exit(9)
'''

FAKE_RUNNER = r'''
import json, os, sys
job = json.load(open(sys.argv[1]))
out = os.path.join(os.getcwd(), *job['module_rel'].split('/'))
assert os.path.isfile(os.path.join(out, 'source.glb'))
assert os.path.isfile(os.path.join(os.getcwd(), 'tools', 'marker.txt'))
os.makedirs(os.path.join(out, 'reduced'), exist_ok=True)
json.dump({'levels': {}, 'cameras': os.getcwd().replace(os.sep, '/') + '/processing/x'}, open(os.path.join(out, 'reduced', 'manifest.json'), 'w'))
json.dump({'split': {}, 'align': {}, 'winding': {}, 'timings': {'total_s': 1.0}, 'host': {}}, open(os.path.join(out, 'colab_reduce_steps.json'), 'w'))
print('fake runner done')
'''


class WorkerTest(unittest.TestCase):
    """The real remote/reduce_worker.py (bootstrap overridden) against a fake Drive folder."""

    def test_worker_claims_runs_and_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            drive, base = tmp / 'drive', tmp / 'vm'
            (tmp / 'rclone.py').write_text(FAKE_RCLONE, encoding='utf-8')
            (tmp / 'runner.py').write_text(FAKE_RUNNER, encoding='utf-8')
            code = drive / 'root' / 'cache' / 'code'
            code.mkdir(parents=True)
            with tarfile.open(code / 'h1.tgz', 'w:gz') as tar:
                info = tarfile.TarInfo('imageto3d/tools/marker.txt')
                info.size = 1
                tar.addfile(info, io.BytesIO(b'x'))
            root, out = make_root(tmp / 'local')
            rb.submit(out, spec(), root)
            folder, job = rb.stage_inputs(out, rb.read_state(out), 'h1', root)
            rid = job['rid']
            pend = drive / 'root' / 'queue' / 'pending' / rid
            pend.mkdir(parents=True)
            for path in folder.iterdir():
                (pend / path.name).write_bytes(path.read_bytes())
            (pend / 'READY').write_text('now')
            cfg = {'vm': 'r3dc-1', 'queue': 'fake:root/queue', 'workers': 'fake:root/workers', 'cache': 'fake:root/cache', 'slots': 1,
                   'heartbeat_s': 1, 'poll_s': 1, 'job_timeout_s': 60, 'base': str(base), 'rclone': [sys.executable, str(tmp / 'rclone.py')],
                   'rclone_ready': True, 'apt': [], 'blender': 'blender', 'python': sys.executable,
                   'runner': [sys.executable, str(tmp / 'runner.py')]}
            (tmp / 'worker.json').write_text(json.dumps(cfg), encoding='utf-8')
            env = dict(os.environ, FAKE_DRIVE=str(drive))
            proc = subprocess.Popen([sys.executable, str(HERE / 'remote' / 'reduce_worker.py'), str(tmp / 'worker.json')], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                done = drive / 'root' / 'queue' / 'done' / rid / 'DONE'
                deadline = time.time() + 90
                while time.time() < deadline and not done.exists():
                    time.sleep(0.5)
                self.assertTrue(done.exists(), (base / 'worker.log').read_text() if (base / 'worker.log').exists() else 'no log')
                result = json.loads((done.parent / 'result.json').read_text())
                data = (done.parent / 'result.tgz').read_bytes()
                self.assertEqual(result['sha256'], hashlib.sha256(data).hexdigest())
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    names = tar.getnames()
                self.assertIn('reduced/manifest.json', names)
                self.assertNotIn('source.glb', names)
                claimed = drive / 'root' / 'queue' / 'claimed' / rid
                deadline = time.time() + 30                       # the claim is removed right after DONE
                while time.time() < deadline and claimed.exists():
                    time.sleep(0.2)
                self.assertFalse(claimed.exists())
                beat = json.loads((drive / 'root' / 'workers' / 'r3dc-1.json').read_text())
                self.assertEqual(beat['vm'], 'r3dc-1')
                (base / 'EXIT').write_text('x')
                proc.wait(timeout=60)
                archive = tmp / 'r.tgz'
                archive.write_bytes(data)
                rb.install_results(out, archive, result['remote_root'], root)
                manifest = json.loads((out / 'reduced' / 'manifest.json').read_text())
                self.assertTrue(str(manifest['cameras']).startswith(str(root)))
            finally:
                if proc.poll() is None:
                    proc.kill()


class RuntimeFallbackTest(unittest.TestCase):
    """Automatic CPU-HM -> CPU fallback when CPU-HM hits capacity or repeated early deaths."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root, self.out = make_root(self.tmp.name)
        settings = self.root / '.codex_jobs' / '_app' / 'settings.json'
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({'colab_downloads': True, 'reduce_location': 'colab_cpu', 'colab_cpu_min_batch': 1}), encoding='utf-8')
        self.now = [1_798_000_000.0]
        self.fake = ReduceFake()
        self.manager = rm.ReduceManager(self.root, config(start_parallel=1), self.fake, threads=False, clock=lambda: self.now[0])
        patcher = mock.patch('builtins.print')
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_capacity_on_high_mem_falls_back_to_standard_cpu_immediately(self):
        rb.submit(self.out, spec(), self.root)
        orig_new = self.fake.colab_new

        def new_with_hm_capacity(name, gpu, timeout=420):
            if gpu == 'CPU-HM':
                self.fake.calls.append(f'new:{name}:{gpu}')
                return 'capacity', 'Service Unavailable'
            return orig_new(name, gpu, timeout)

        self.fake.colab_new = new_with_hm_capacity
        self.manager.tick()
        self.assertEqual([c for c in self.fake.calls if c.startswith('new:')], ['new:r3dc-1:CPU-HM'])
        self.assertEqual(self.manager.pick_runtime(self.now[0]), 'CPU')
        self.assertLessEqual(self.manager.backoff_until, self.now[0])       # fallback is NOT globally blocked
        self.manager.tick()
        self.assertEqual([c for c in self.fake.calls if c.startswith('new:')], ['new:r3dc-1:CPU-HM', 'new:r3dc-1:CPU'])
        self.assertEqual(self.manager.instances['r3dc-1']['runtime'], 'CPU')
        self.manager.tick()                                                 # next tick observes the live session in status['instances']
        status = json.loads((self.root / '.codex_jobs' / '_batch' / rm.STATUS).read_text(encoding='utf-8'))
        self.assertEqual((status['runtime'], status['cu_per_hour']), ('CPU', 0.08))
        self.assertIn('CPU-HM', status['runtime_backoff'])
        self.assertEqual(status['instances'][0]['gpu'], 'CPU')
        # Once CPU-HM backoff expires, primary runtime is preferred again.
        self.now[0] += 700
        self.assertEqual(self.manager.pick_runtime(self.now[0]), 'CPU-HM')

    def test_repeated_early_deaths_on_high_mem_fall_back_to_standard_cpu(self):
        rid = rb.submit(self.out, spec(), self.root)
        # 1st early death on CPU-HM backs off CPU-HM (120s) and immediately launches fallback CPU on the same tick.
        self.manager.tick()
        self.assertEqual(self.manager.instances['r3dc-1']['runtime'], 'CPU-HM')
        self.fake.claim(rid, 'r3dc-1')
        self.now[0] += 40
        self.fake.sessions.remove('r3dc-1')
        self.manager.tick()
        self.assertEqual(self.manager.pick_runtime(self.now[0]), 'CPU')
        self.assertAlmostEqual(self.manager.runtime_backoff['CPU-HM'], self.now[0] + 120, delta=2)
        fb_name = next(iter(self.manager.instances))
        self.assertEqual(self.manager.instances[fb_name]['runtime'], 'CPU')
        # Stop the fallback cleanly, advance past CPU-HM's 120s backoff, and let the next tick retry CPU-HM.
        self.fake.sessions.remove(fb_name)
        self.manager.instances.pop(fb_name, None)
        self.now[0] += 130
        self.assertEqual(self.manager.pick_runtime(self.now[0]), 'CPU-HM')
        self.manager.tick()
        hm2 = next(n for n, info in self.manager.instances.items() if info['runtime'] == 'CPU-HM')
        self.fake.claim(rid, hm2)
        self.now[0] += 40
        self.fake.sessions.remove(hm2)
        self.manager.tick()
        self.assertEqual(self.manager.pick_runtime(self.now[0]), 'CPU')
        self.assertAlmostEqual(self.manager.runtime_backoff['CPU-HM'], self.now[0] + 1800, delta=2)
        fb2 = next(n for n, info in self.manager.instances.items() if info['runtime'] == 'CPU')
        # Surviving past early_gone_s resets early_deaths.
        self.now[0] += 200
        self.manager.tick()
        self.assertIn(fb2, self.manager.instances)
        self.assertEqual(self.manager.early_deaths, 0)

    def test_both_runtimes_at_capacity_backs_off_globally(self):
        rb.submit(self.out, spec(), self.root)
        self.fake.colab_new = lambda name, gpu, timeout=420: (self.fake.calls.append(f'new:{name}:{gpu}') or ('capacity', 'Service Unavailable'))
        self.manager.tick()
        self.manager.tick()
        self.manager.tick()
        self.assertEqual([c for c in self.fake.calls if c.startswith('new:')],
                         ['new:r3dc-1:CPU-HM', 'new:r3dc-1:CPU', 'new:r3dc-1:L4'])
        self.assertIsNone(self.manager.pick_runtime(self.now[0]))
        self.assertGreater(self.manager.backoff_until, self.now[0])

    def test_simultaneous_cpu_hm_and_l4_scaling_and_keepalive(self):
        self.manager = rm.ReduceManager(self.root, config(start_parallel=2, upload_parallel=6), self.fake, threads=False,
                                        clock=lambda: self.now[0])
        rb.submit(self.out, spec(), self.root)
        for idx in range(5):
            extra = self.root / 'models' / SET / JOB / RACE / f'mod_{idx}'
            extra.mkdir(parents=True)
            (extra / 'source.glb').write_bytes(b'glTF' + os.urandom(100))
            rb.submit(extra, spec(), self.root)
        self.manager.tick()
        self.assertEqual([c for c in self.fake.calls if c.startswith('new:')], ['new:r3dc-1:CPU-HM', 'new:r3dc-2:L4'])
        self.assertEqual([s for s, _ in self.fake.execs], ['r3dc-2'])
        self.now[0] += 250
        self.manager.tick()
        self.assertEqual(self.fake.pings, [['r3dc-2']])
        status = json.loads((self.root / '.codex_jobs' / '_batch' / rm.STATUS).read_text(encoding='utf-8'))
        by_name = {i['name']: (i['gpu'], i['kind']) for i in status['instances']}
        self.assertEqual(by_name, {'r3dc-1': ('CPU-HM', 'cpu'), 'r3dc-2': ('L4', 'gpu')})
        # Early death on L4 backs off L4 only, never CPU-HM.
        self.manager.instances['r3dc-2']['started_at'] = self.now[0] - 40
        self.fake.sessions.remove('r3dc-2')
        self.manager.tick()
        self.assertGreater(self.manager.runtime_backoff.get('L4', 0), self.now[0])
        self.assertLessEqual(self.manager.runtime_backoff.get('CPU-HM', 0), self.now[0])
        self.assertLessEqual(self.manager.backoff_until, self.now[0])

    def test_launch_script_uses_drive_creds_without_rclone_conf(self):
        self.fake.drive_creds_json = lambda: json.dumps({'client_id': 'cid', 'client_secret': 'csec', 'refresh_token': 'rtok'})
        script = self.manager.launch_script('r3dc-1')
        self.assertIn('/content/r3d/drive_creds.json', script)
        self.assertIn('/content/r3d/gdrive_io.py', script)
        self.assertNotIn('/root/.config/rclone/rclone.conf', script)
        cfg = self.manager.worker_config('r3dc-1', drive_creds=True)
        self.assertEqual(cfg['drive_creds'], '/content/r3d/drive_creds.json')


if __name__ == '__main__':
    unittest.main()
