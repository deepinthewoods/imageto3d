"""Offline tests of the app's layer builds on Colab CPU (tools/layers/COLAB.md): layers_code, layers_backend, layers_manager (fake transport),
the real remote/layers_worker.py against a fake rclone + a fake runner, layers_runner.py, and the client layers_task.py (verify + publish with
build.py's own rules; the layer code is tools/layers/test_build.py's stub, so no real model, game body or GPU is needed).

    python -m pytest tools/pixal3d_colab_pipeline/test_colab_layers.py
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
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, ROOT / 'tools' / 'layers', ROOT / 'tools' / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import build  # noqa: E402
import layers_backend as lb  # noqa: E402
import layers_code  # noqa: E402
import layers_manager as lm  # noqa: E402
import layers_runner  # noqa: E402
import layers_task  # noqa: E402
import test_build as tb  # noqa: E402  (StubLayers, write_body, make_module)
from test_colab_pipeline import FakeTransport  # noqa: E402
from test_colab_reduce import FAKE_RCLONE  # noqa: E402

LOD = '0p2'


class LayersFake(FakeTransport):
    remote = 'fake:root'

    def __init__(self):
        super().__init__()
        self.prefix = 'l3dc-'
        self.cache = {}
        self.uploads = []

    def upload_dir(self, local, rel, timeout=300, bwlimit=None):
        self._check('upload_dir')
        self.uploads.append((rel, bwlimit))
        for path in Path(local).iterdir():
            self.files[f'{rel}/{path.name}'] = path.read_bytes()

    def cache_exists(self, name):
        return name in self.cache

    def make_dir(self, rel):
        self.calls.append(f'mkdir:{rel}')

    def make_cache_dir(self, name):
        self.calls.append(f'mkdir:cache/{name}')

    def upload_cache(self, local, name, timeout=900):
        self.cache[name] = Path(local).read_bytes()

    def colab_ssh(self, name, script, timeout=120):
        self.calls.append(f'ssh:{name}')
        self.ssh_log.append((name, script))
        return self.ssh_result or (0, 'L3DC_STARTED\n')

    def claim(self, rid, vm):
        self.move(f'queue/pending/{rid}', f'queue/claimed/{rid}')
        self.files[f'queue/claimed/{rid}/claim.json'] = json.dumps({'vm': vm, 'slot': 1}).encode()

    def work(self, rid, vm, data=b'result bytes'):
        """A worker: claim, build, publish."""
        self.claim(rid, vm)
        self.files[f'queue/done/{rid}/result.tgz'] = data
        self.files[f'queue/done/{rid}/result.json'] = json.dumps({'rid': rid, 'vm': vm, 'slot': 1, 'seconds': 130, 'bytes': len(data), 'status': 'ok',
                                                                   'sha256': hashlib.sha256(data).hexdigest(), 'code': 'h',
                                                                   'timings': {'total_s': 120.0, 'build_s': 119.0}, 'host': {'max_child_rss_mb': 400}}).encode()
        self.files[f'queue/done/{rid}/DONE'] = b'x'
        self.delete_dir(f'queue/claimed/{rid}')


def config(**more):
    base = lb.load_config()
    base.update({'namespace': None, 'loop_interval_s': 0, 'idle_poll_s': 0, 'usage_interval_s': 0, 'dead_after_s': 900, 'touch_interval_s': 0}, **more)
    return base


class Case(unittest.TestCase):
    """A scratch project root with one module (models/set_a/job1/human_male/right_gauntlet_boot) and test_build's stub layer code."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='clt_'))
        self.root = self.tmp / 'root'
        self.mod = tb.make_module(self.root)
        self.bases = self.tmp / 'bases'
        self.bases.mkdir()
        (self.bases / 'human_male_rig.npz').write_bytes(b'rig')
        tb.write_body(self.bases / 'human_male.npz')
        self._old = (build.BASE_CACHE, {k: sys.modules.get(k) for k in ('layers', 'body_fit', 'geodiv', 'fit_lab')})
        build.BASE_CACHE = self.bases
        build._BODY_STAMPS.clear()
        self.stub = tb.StubLayers()
        sys.modules['layers'] = self.stub
        self.out = self.mod / 'layers'
        patcher = mock.patch('builtins.print')
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        build.BASE_CACHE = self._old[0]
        for k, v in self._old[1].items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def settings(self, data):
        path = self.root / '.codex_jobs' / '_app' / 'settings.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')

    def fingerprint(self):
        return build.fingerprint_module(self.mod, LOD)

    def submit(self, **more):
        return lb.submit(self.root, self.mod, LOD, self.fingerprint(), **more)[0]

    def state(self, lid):
        return lb.read_state(lb.job_dir(self.root, lid))

    def remote_result(self, mode='ok', fingerprint=None):
        """result.tgz as a runtime makes it: the stub build of the SAME inputs in a scratch "runtime" folder, through the real layers_runner
        (its builder call replaced by an in-process build_module), packed like the worker packs it."""
        vm = self.tmp / f'vm{len(list(self.tmp.glob("vm*")))}'
        module = vm / 'm' / Path(*self.mod.parts[-4:])
        shutil.copytree(self.mod, module, ignore=shutil.ignore_patterns('layers', 'post_select'))
        self.stub.mode = mode
        job = {'rid': 'x', 'lod': LOD, 'fingerprint': fingerprint or self.fingerprint(), 'code': 'h',
               'files': {rel: lb.file_sha256(module / rel) for rel in lb.input_files(self.mod, LOD)}}
        (vm / 'job.json').write_text(json.dumps(job), encoding='utf-8')

        class Proc:
            def __init__(proc, command, **kwargs):
                res = build.build_module(module, LOD, vm / 'out', gpu=False)
                proc.stdout = [b'building...\n', (json.dumps(res, default=float) + '\n').encode()]

            def wait(proc):
                return 0
        with mock.patch.object(layers_runner.subprocess, 'Popen', Proc):
            code = layers_runner.main([str(vm / 'job.json'), str(module), str(vm / 'out'), str(vm / 'result')])
        self.stub.mode = 'ok'
        self.assertEqual(code, 0)
        archive = vm / 'result.tgz'
        with tarfile.open(archive, 'w:gz') as tar:
            for path in sorted((vm / 'result').iterdir()):
                tar.add(path, arcname=path.name)
        return archive


# ============================================================================================================== snapshot

class SnapshotTest(unittest.TestCase):
    def test_snapshot_is_stable_and_holds_every_fingerprinted_file(self):
        code, blob, names = layers_code.snapshot()
        self.assertEqual(layers_code.snapshot()[0], code)
        for rel in build.CODE_DEPS:                                   # the remote fingerprint hashes exactly these: all must be there
            self.assertIn(rel, names)
        for rel in ('tools/pixal3d_colab_pipeline/layers_runner.py', 'tools/layers/build.py'):
            self.assertIn(rel, names)
        self.assertTrue(any(n.startswith('tools/preview/cache/bases/') and n.endswith('_rig.npz') for n in names))
        self.assertFalse([n for n in names if '/test_' in n or '/archive' in n or n.endswith('.png')])
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            member = tar.extractfile('imageto3d/tools/layers/build.py')
            self.assertEqual(member.read(), (ROOT / 'tools' / 'layers' / 'build.py').read_bytes())     # byte for byte (CRLF kept)

    def test_the_extracted_snapshot_gives_the_local_code_fingerprint(self):
        code, blob, names = layers_code.snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
                tar.extractall(tmp)
            tree = Path(tmp) / 'imageto3d'
            remote = [(f'code/{rel}', build._file_hash(tree / rel)) for rel in build.CODE_DEPS]
            self.assertEqual(remote, build.code_parts())
            for path in sorted((ROOT / 'tools' / 'preview' / 'cache' / 'bases').glob('*.npz')):
                self.assertEqual(build._file_hash(tree / 'tools' / 'preview' / 'cache' / 'bases' / path.name), build._file_hash(path))


# ============================================================================================================== backend

class BackendTest(Case):
    def test_a_hand_aligned_variant_is_its_own_job(self):
        """`arm_align` (user 2026-12-10): recorded in the job's spec and job.json only when set; the variant's fingerprint gives it its own lid."""
        plain = self.submit()
        self.assertNotIn('arm_align', self.state(plain)['spec'])
        fp = build.fingerprint_module(self.mod, LOD, arm_align='hand')
        lid = lb.submit(self.root, self.mod, LOD, fp, arm_align='hand')[0]
        self.assertNotEqual(lid, plain)
        state = self.state(lid)
        self.assertEqual(state['spec']['arm_align'], 'hand')
        _folder, job = lb.stage_inputs(lb.job_dir(self.root, lid), state, 'h1', self.root)
        self.assertEqual((job['arm_align'], job['fingerprint']), ('hand', fp))

    def test_a_stitch_pack_is_its_own_job(self):
        """`stitch_pack` (user 2026-12-12): recorded in the spec and job.json only when set; the pack's fingerprint gives it its own lid."""
        plain = self.submit()
        self.assertNotIn('stitch_pack', self.state(plain)['spec'])
        fp = build.stitch_pack_fingerprint(build.fingerprint_module(self.mod, LOD))
        lid = lb.submit(self.root, self.mod, LOD, fp, stitch_pack=True)[0]
        self.assertNotEqual(lid, plain)
        state = self.state(lid)
        self.assertIs(state['spec']['stitch_pack'], True)
        _folder, job = lb.stage_inputs(lb.job_dir(self.root, lid), state, 'h1', self.root)
        self.assertEqual((job['stitch_pack'], job['fingerprint']), (True, fp))

    def test_submit_writes_the_job_and_stage_packs_the_four_inputs(self):
        lid = self.submit(mirror=None, expect_source_sha256='ab' * 32, module_path='models/x')
        self.assertTrue(lid.startswith(f'set_a__job1__human_male__right_gauntlet_boot__{LOD}__{self.fingerprint()[:12]}__r1'))
        state = self.state(lid)
        self.assertEqual((state['state'], state['client']['pid']), ('staged', os.getpid()))
        self.assertEqual(sorted(state['spec']['files']), ['fit/align.json', f'reduced/lod_error_{LOD}.glb', f'reduced/lod_error_{LOD}_colors.npz',
                                                          'reduced/manifest.json'])
        self.assertEqual(lb.registered(self.root), {lid: lb.job_dir(self.root, lid)})
        folder, job = lb.stage_inputs(lb.job_dir(self.root, lid), state, 'h1', self.root)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['inputs.tgz', 'job.json'])
        with tarfile.open(folder / 'inputs.tgz') as tar:
            self.assertEqual(sorted(tar.getnames()), sorted(state['spec']['files']))
        self.assertEqual((job['identity'], job['fingerprint'], job['code']), (['set_a', 'job1', 'human_male', 'right_gauntlet_boot'], self.fingerprint(), 'h1'))
        self.assertEqual(job['inputs_sha256'], lb.file_sha256(folder / 'inputs.tgz'))

    def test_an_input_that_changed_after_the_hand_over_is_refused(self):
        lid = self.submit()
        (self.mod / 'fit' / 'align.json').write_text('{"b": 3}', encoding='utf-8')
        with self.assertRaisesRegex(lb.Stop, 'inputs changed during build'):
            lb.stage_inputs(lb.job_dir(self.root, lid), self.state(lid), 'h1', self.root)

    def test_a_missing_input_stops_the_hand_over(self):
        (self.mod / 'reduced' / f'lod_error_{LOD}_colors.npz').unlink()
        with self.assertRaisesRegex(lb.Stop, 'missing input'):
            self.submit()

    def test_a_new_client_takes_over_the_job_of_a_dead_one_but_not_of_a_live_or_failed_one(self):
        lid = self.submit()
        self.assertEqual(lb.submit(self.root, self.mod, LOD, self.fingerprint())[0], lid.replace('__r1', '__r2'))     # its client (this process) lives
        folder = lb.job_dir(self.root, lid)
        lb.set_state(folder, 'processing', client={'pid': 999999999, 'create_time': 1.0})
        again, adopted = lb.submit(self.root, self.mod, LOD, self.fingerprint())
        self.assertEqual((again, adopted, self.state(lid)['client']['pid'], self.state(lid)['state']), (lid, True, os.getpid(), 'processing'))
        lb.set_state(folder, 'failed', error='x', client={'pid': 999999999, 'create_time': 1.0})
        self.assertFalse(lb.submit(self.root, self.mod, LOD, self.fingerprint())[1])

    def test_dispatch_needs_the_setting_the_service_and_a_live_manager(self):
        cfg = config()
        plan = lb.dispatch(self.root, {'layer_location': 'local'}, cfg)
        self.assertEqual((plan['ready'], plan['limit']), (False, 0))
        services = {'services': {'colab': True}}
        plan = lb.dispatch(self.root, {'layer_location': 'colab', 'colab_layer_instances': 2} | services, cfg)
        self.assertEqual((plan['ready'], plan['limit']), (False, 2 * 8 + 4))                 # 2 runtimes x 8 slots, a quarter ahead
        self.assertIn('has not written a status', plan['why'])
        lb.write_json(lb.status_path(self.root), {'updated_at': lm.reduce_manager.iso()})
        self.assertTrue(lb.dispatch(self.root, {'layer_location': 'auto'} | services, cfg)['ready'])
        self.assertIn('colab service is off', lb.dispatch(self.root, {'layer_location': 'auto', 'services': {'colab': False}}, cfg)['why'])
        lb.write_json(lb.status_path(self.root), {'updated_at': lm.reduce_manager.iso(), 'paused_reason': 'manual pause: Pause conversions'})
        plan = lb.dispatch(self.root, {'layer_location': 'colab'} | services, cfg)
        self.assertEqual((plan['ready'], plan['why']), (False, 'the Colab manager is paused (manual pause: Pause conversions)'))
        lb.write_json(lb.status_path(self.root), {'updated_at': lm.reduce_manager.iso(time.time() - 1000)})
        self.assertIn('not running', lb.dispatch(self.root, {'layer_location': 'colab'} | services, cfg)['why'])


# ============================================================================================================== manager

class ManagerTest(Case):
    def setUp(self):
        super().setUp()
        self.settings({'layer_location': 'colab', 'colab_downloads': False})
        self.fake = LayersFake()
        self.now = [time.time()]
        self.manager = lm.LayersManager(self.root, config(), self.fake, threads=False, clock=lambda: self.now[0])

    def test_full_cycle_upload_scale_build_download(self):
        lid = self.submit()
        self.manager.tick()
        self.assertEqual(self.state(lid)['state'], 'queued')
        self.assertEqual(sorted(p for p in self.fake.files if p.startswith(f'queue/pending/{lid}/')),
                         [f'queue/pending/{lid}/READY', f'queue/pending/{lid}/inputs.tgz', f'queue/pending/{lid}/job.json'])
        self.assertEqual(len(self.fake.cache), 1)                                    # the code snapshot, once
        made = [c for c in self.fake.calls if c.startswith('mkdir:')]                # the queue's parent folders: once, before any upload
        self.assertEqual(made, ['mkdir:queue/pending', 'mkdir:queue/claimed', 'mkdir:queue/done', 'mkdir:queue/failed', 'mkdir:workers', 'mkdir:cache/code'])
        self.assertLess(self.fake.calls.index('mkdir:cache/code'), self.fake.calls.index('upload_dir'))
        self.assertIn('new:l3dc-1:CPU-HM', self.fake.calls)                          # a CPU runtime, never a GPU
        script = self.fake.ssh_texts()[0]
        for text in ('/content/l3d/reduce_worker.py', '/content/l3d/layers_worker.py', 'python3 /content/l3d/layers_worker.py /content/l3d/worker.json',
                     'L3DC_STARTED'):
            self.assertIn(text, script)
        self.assertNotIn('/content/r3d', script)
        self.fake.beat('l3dc-1', 'busy', rids=[lid], slots=[{'slot': 1, 'rid': lid}])
        self.fake.work(lid, 'l3dc-1', b'the archive')
        self.manager.tick()                                                          # downloads although colab_downloads is off
        state = self.state(lid)
        self.assertEqual(state['state'], 'downloaded')
        folder = lb.job_dir(self.root, lid)
        self.assertEqual((folder / lb.RESULT).read_bytes(), b'the archive')
        self.assertEqual(state['result']['vm'], 'l3dc-1')
        self.assertTrue((folder / lb.RELEASED).exists())                              # Drive cleaned, the folder left for the client
        self.assertFalse([p for p in self.fake.files if lid in p])
        self.assertEqual(lb.registered(self.root), {})
        status = json.loads(lb.status_path(self.root).read_text(encoding='utf-8'))
        self.assertEqual((status['stats']['modules'], status['setting'], status['runtime']), (1, 'colab', 'CPU-HM'))
        self.assertTrue(lb.manager_running(self.root)[0])
        self.assertFalse(list(self.mod.glob('layers/*')))                             # the manager never writes into the module

    def test_a_runtime_whose_ssh_is_refused_is_started_and_touched_through_the_kernel(self):
        self.submit()
        self.fake.ssh_result = (255, '[colab] Forbidden (HTTP 403): the server refused this request')
        self.fake.exec_result = (0, 'L3DC_STARTED\n\nKERNEL_BASH_EXIT 0\n')
        self.manager.tick()
        self.assertEqual([name for name, _ in self.fake.execs], ['l3dc-1'])
        self.assertIn('base64.b64decode', self.fake.execs[0][1])
        self.assertIn('l3dc-1', self.manager.instances)
        self.assertNotIn('l3dc-1', self.fake.stopped)
        self.assertIn('START-VIA-KERNEL', [e['event'] for e in self.manager.events])
        self.fake.sessions.append('l3dc-1') if 'l3dc-1' not in self.fake.sessions else None
        self.now[0] += 700
        self.manager.tick()                                                          # the 10-minute touch: a kernel connection, not ssh
        self.assertEqual(len(self.fake.execs), 2)
        self.assertTrue(self.manager.touch_ok['l3dc-1'][1])
        # ... and when the kernel refuses too, the start fails as before (the runtime is stopped, a backoff follows)
        other = lm.LayersManager(self.tmp / 'root2', config(), LayersFake(), threads=False)
        other.transport.ssh_result, other.transport.exec_result = (255, 'Forbidden'), (1, 'kernel is gone')
        other.transport.sessions.append('l3dc-7')
        other.start_task('l3dc-7')
        self.assertIn('START-FAILED', [e['event'] for e in other.events])
        self.assertIn('l3dc-7', other.transport.stopped)

    def test_a_corrupt_download_is_retried_then_rejected(self):
        lid = self.submit()
        self.manager.tick()
        self.fake.work(lid, 'l3dc-1')
        self.fake.corrupt = 5
        for _ in range(4):
            self.manager.tick()
        self.assertEqual(self.state(lid)['state'], 'failed')
        self.assertIn('sha256 mismatch', self.state(lid)['error'])
        self.assertFalse((lb.job_dir(self.root, lid) / lb.RESULT).exists())

    def test_the_instance_cap_is_the_layer_setting_and_only_cpu_runtimes_are_allowed(self):
        self.settings({'layer_location': 'colab', 'colab_layer_instances': 3, 'colab_cpu_max_instances': 9})
        self.assertEqual(self.manager.max_instances(), 3)
        self.assertTrue(self.manager.downloads_enabled())
        with self.assertRaisesRegex(ValueError, 'CPU runtimes only'):
            lm.LayersManager(self.root, config(runtime='L4'), self.fake, threads=False)

    def test_a_lost_runtime_requeues_the_job_and_the_budget_ends_in_a_failure(self):
        lid = self.submit()
        self.manager.tick()
        for expected in (1, 2, 3):
            self.fake.claim(lid, 'l3dc-9')                                           # a runtime that does not exist (any more)
            self.manager.tick()
            self.manager.tick()
            self.assertEqual(self.state(lid)['gone_requeues'], expected)
            self.assertIn(f'queue/pending/{lid}/READY', self.fake.files)
        self.fake.claim(lid, 'l3dc-9')
        self.manager.tick()
        self.manager.tick()
        state = self.state(lid)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('is gone', state['error'])

    def test_a_runtime_google_ends_early_backs_off_and_does_not_spend_the_jobs_budget(self):
        """User 2026-12-12: on a bad Colab day every new runtime vanished 20-120 s after it started. Such an early end doubles the wait
        before the next start (120 s, 240 s, ...), and the job it held goes back to pending on its own early_requeues budget, never
        gone_requeues; a runtime that lives past the early window resets the count."""
        lid = self.submit()
        self.manager.tick()
        self.assertIn('l3dc-1', self.fake.sessions)
        for n, wait in ((1, 120), (2, 240)):
            self.fake.claim(lid, 'l3dc-1')
            self.now[0] += 30
            self.fake.sessions.remove('l3dc-1')
            self.manager.tick()
            self.manager.tick()
            state = self.state(lid)
            self.assertEqual((state.get('early_requeues'), state.get('gone_requeues') or 0), (n, 0))
            self.assertIn(f'queue/pending/{lid}/READY', self.fake.files)
            self.assertEqual(self.manager.early_deaths, n)
            self.assertAlmostEqual(self.manager.backoff_until, self.now[0] + wait, delta=1)
            self.assertNotIn('l3dc-1', self.fake.sessions)                                # no new runtime while it waits
            self.now[0] += wait + 1
            self.manager.tick()
            self.assertIn('l3dc-1', self.fake.sessions)                                   # then it tries again
        self.now[0] += 200                                                                # this one lives past the early window
        self.manager.tick()
        self.assertEqual(self.manager.early_deaths, 0)

    def test_a_job_without_a_verdict_fails_and_an_infra_error_is_uploaded_again(self):
        lid = self.submit()
        self.manager.tick()
        self.fake.claim(lid, 'l3dc-1')
        self.fake.files[f'queue/failed/{lid}/error.json'] = json.dumps({'kind': 'infra', 'error': 'rclone copy failed'}).encode()
        self.fake.delete_dir(f'queue/claimed/{lid}')
        self.manager.tick()
        self.assertEqual((self.state(lid)['state'], self.state(lid)['requeues']), ('staged', 1))
        self.manager.tick()
        self.fake.claim(lid, 'l3dc-1')
        self.fake.files[f'queue/failed/{lid}/error.json'] = json.dumps({'kind': 'job', 'error': 'layers_runner.py exited 1 and wrote no result',
                                                                         'log_tail': 'Traceback\nMemoryError'}).encode()
        self.fake.delete_dir(f'queue/claimed/{lid}')
        self.manager.tick()
        state = self.state(lid)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('MemoryError', state['error'])
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/failed/{lid}/')])

    def test_a_job_whose_client_is_gone_is_withdrawn_after_the_grace(self):
        lid = self.submit()
        self.manager.tick()
        lb.set_state(lb.job_dir(self.root, lid), 'queued', client={'pid': 999999999, 'create_time': 1.0})
        self.manager.tick()
        self.assertIsNotNone(self.state(lid))                                        # inside the grace: a new client may take it over
        self.now[0] += self.manager.config['client_grace_s'] + 1
        self.manager.tick()
        self.assertIsNone(self.state(lid))
        self.assertFalse([p for p in self.fake.files if lid in p])

    def test_a_staged_job_that_is_already_in_the_drive_queue_goes_on_from_there(self):
        lid = self.submit()
        self.manager.tick()
        lb.remove(self.root, lid)                                                    # its client gave up and removed the job folder ...
        self.assertEqual(self.submit(), lid)                                         # ... and the retry of the same build gets the same lid
        uploads = len(self.fake.uploads)
        self.fake.work(lid, 'l3dc-1', b'built once')
        self.manager.tick()
        self.manager.tick()
        self.assertEqual(len(self.fake.uploads), uploads)                            # not uploaded again
        self.assertEqual(self.state(lid)['state'], 'downloaded')
        self.assertEqual((lb.job_dir(self.root, lid) / lb.RESULT).read_bytes(), b'built once')

    def test_drive_folders_of_no_job_are_swept_after_a_while(self):
        self.fake.files['queue/done/ghost__r1/result.tgz'] = b'x'
        self.fake.files['queue/done/ghost__r1/DONE'] = b'x'
        lid = self.submit()
        self.manager.tick()
        self.assertIn('queue/done/ghost__r1/DONE', self.fake.files)
        self.now[0] += self.manager.config['orphan_after_s'] + 1
        self.manager.tick()
        self.assertNotIn('queue/done/ghost__r1/DONE', self.fake.files)
        self.assertIn(f'queue/pending/{lid}/READY', self.fake.files)                 # a known job is never swept

    def test_the_gate_stops_uploads_and_runtime_starts(self):
        self.submit()
        (self.root / '.codex_jobs' / '_batch').mkdir(parents=True, exist_ok=True)
        (self.root / '.codex_jobs' / '_batch' / 'CONVERT_HOLD').write_text('{"reason": "test"}')
        self.manager.tick()
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])
        self.assertFalse(self.fake.uploads)

    def test_an_input_changed_before_the_upload_fails_the_job_as_inputs_changed(self):
        lid = self.submit()
        (self.mod / 'reduced' / 'manifest.json').write_text('{"a": 2}', encoding='utf-8')
        self.manager.tick()
        state = self.state(lid)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('inputs changed during build', state['error'])


# ============================================================================================================== runner + worker

FAKE_RUNNER = r'''
import json, os, sys
job = json.load(open(sys.argv[1]))
module, out, result = sys.argv[2], sys.argv[3], sys.argv[4]
assert module.replace(os.sep, '/').endswith('/'.join(job['identity'])), module
for rel in job['files']:
    assert os.path.isfile(os.path.join(module, *rel.split('/'))), rel
assert os.path.isfile(os.path.join(os.getcwd(), 'tools', 'marker.txt'))
os.makedirs(os.path.join(result, 'build', '0p2-abc'))
open(os.path.join(result, 'build', '0p2-abc', 'build.json'), 'w').write('{}')
json.dump({'verdict': {'status': 'ok', 'build_id': '0p2-abc'}, 'timings': {'total_s': 1.0, 'build_s': 1.0}, 'host': {'cpus': 2}}, open(os.path.join(result, 'verdict.json'), 'w'))
print('fake runner done')
'''


class RunnerTest(Case):
    def test_the_command_is_the_local_builder_on_the_cpu_path(self):
        command = layers_runner.build_command({'lod': '0p4', 'expect_source_sha256': 'ab' * 32, 'mirror': 'left:1.0'}, Path('m'), Path('o'), python='py')
        self.assertEqual(command, ['py', '-X', 'utf8', str(layers_runner.BUILD_PY), 'module', 'm', '--lod', '0p4', '--out', 'o', '--cpu',
                                   '--expect-source-sha256', 'ab' * 32, '--mirror', 'left:1.0'])
        # the hand-aligned variant build (user 2026-12-10): the job's `arm_align` becomes build.py --arm-align; absent = the command it was
        command = layers_runner.build_command({'lod': '0p4', 'arm_align': 'hand'}, Path('m'), Path('o'), python='py')
        self.assertEqual(command[-2:], ['--arm-align', 'hand'])
        self.assertNotIn('--arm-align', layers_runner.build_command({'lod': '0p4'}, Path('m'), Path('o'), python='py'))
        self.assertEqual(layers_runner.build_command({'lod': '0p4', 'stitch_pack': True}, Path('m'), Path('o'), python='py')[-1], '--stitch-pack')
        self.assertNotIn('--stitch-pack', layers_runner.build_command({'lod': '0p4'}, Path('m'), Path('o'), python='py'))

    def test_a_build_of_other_inputs_or_code_is_reported_as_inputs_changed(self):
        archive = self.remote_result(fingerprint='0' * 64)
        with tarfile.open(archive) as tar:
            names = tar.getnames()
            record = json.loads(tar.extractfile('verdict.json').read())
        self.assertEqual(names, ['verdict.json'])
        self.assertEqual((record['verdict']['status'], record['verdict']['retryable']), ('failed', True))
        self.assertIn('inputs changed during build', record['verdict']['error'])

    def test_a_builder_failure_is_a_verdict_too(self):
        archive = self.remote_result(mode='drop_slot')
        with tarfile.open(archive) as tar:
            record = json.loads(tar.extractfile('verdict.json').read())
            self.assertEqual(tar.getnames(), ['verdict.json'])
        self.assertEqual(record['verdict']['status'], 'failed')
        self.assertIn('build check failed', record['verdict']['error'])


class WorkerTest(Case):
    """The real remote/layers_worker.py (+ reduce_worker.py beside it, bootstrap overridden) against a fake Drive folder."""

    def test_worker_claims_builds_and_publishes(self):
        tmp = self.tmp
        drive, base, vm = tmp / 'drive', tmp / 'vmbase', tmp / 'vmfiles'
        vm.mkdir()
        for name in ('gdrive_io.py', 'reduce_worker.py', 'layers_worker.py'):       # as the manager sends them: side by side
            shutil.copy2(HERE / 'remote' / name, vm / name)
        (tmp / 'rclone.py').write_text(FAKE_RCLONE, encoding='utf-8')
        (tmp / 'runner.py').write_text(FAKE_RUNNER, encoding='utf-8')
        code = drive / 'root' / 'cache' / 'code'
        code.mkdir(parents=True)
        with tarfile.open(code / 'h1.tgz', 'w:gz') as tar:
            info = tarfile.TarInfo('imageto3d/tools/marker.txt')
            info.size = 1
            tar.addfile(info, io.BytesIO(b'x'))
        lid = self.submit()
        folder, job = lb.stage_inputs(lb.job_dir(self.root, lid), self.state(lid), 'h1', self.root)
        pend = drive / 'root' / 'queue' / 'pending' / lid
        pend.mkdir(parents=True)
        for path in folder.iterdir():
            (pend / path.name).write_bytes(path.read_bytes())
        (pend / 'READY').write_text('now')
        cfg = {'vm': 'l3dc-1', 'queue': 'fake:root/queue', 'workers': 'fake:root/workers', 'cache': 'fake:root/cache', 'slots': 1,
               'heartbeat_s': 1, 'poll_s': 1, 'job_timeout_s': 60, 'base': str(base), 'rclone': [sys.executable, str(tmp / 'rclone.py')],
               'rclone_ready': True, 'apt': [], 'python': sys.executable, 'runner': [sys.executable, str(tmp / 'runner.py')]}
        (tmp / 'worker.json').write_text(json.dumps(cfg), encoding='utf-8')
        proc = subprocess.Popen([sys.executable, str(vm / 'layers_worker.py'), str(tmp / 'worker.json')], env=dict(os.environ, FAKE_DRIVE=str(drive)),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            done = drive / 'root' / 'queue' / 'done' / lid / 'DONE'
            deadline = time.time() + 90
            while time.time() < deadline and not done.exists():
                time.sleep(0.5)
            self.assertTrue(done.exists(), (base / 'worker.log').read_text() if (base / 'worker.log').exists() else 'no log')
            result = json.loads((done.parent / 'result.json').read_text())
            data = (done.parent / 'result.tgz').read_bytes()
            self.assertEqual(result['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual((result['status'], result['build_id'], result['vm']), ('ok', '0p2-abc', 'l3dc-1'))
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                self.assertEqual(sorted(n for n in tar.getnames() if n.endswith('.json')), ['build/0p2-abc/build.json', 'verdict.json'])
            beat = json.loads((drive / 'root' / 'workers' / 'l3dc-1.json').read_text())
            manager = lm.LayersManager(self.root, config(), LayersFake(), threads=False)
            self.assertEqual(beat['version'], manager.worker_version())               # the manager's idea of the current worker = the worker's own
            claimed = drive / 'root' / 'queue' / 'claimed' / lid
            deadline = time.time() + 30
            while time.time() < deadline and claimed.exists():
                time.sleep(0.2)
            self.assertFalse(claimed.exists())
            (base / 'EXIT').write_text('x')
            proc.wait(timeout=60)
            self.assertFalse((base / 'jobs' / lid).exists())                          # the private job folder is removed
        finally:
            if proc.poll() is None:
                proc.kill()


# ============================================================================================================== the client

class ClientTest(Case):
    def job(self, expect=None):
        job, refused = layers_task.capture_job(build, self.mod, LOD, self.out, expect, None)
        self.assertIsNone(refused)
        return job

    def publish_remote(self, archive, job=None, **kw):
        job = job or self.job()
        attempt = self.out / f'.attempt-{job.tag}-{job.fp[:12]}-{os.getpid()}'
        self.out.mkdir(parents=True, exist_ok=True)
        record, built = layers_task.unpack(archive, attempt, self.tmp / 'clu')
        self.assertIsNotNone(built)
        return layers_task.commit(build, self.out, job, attempt, record, {'where': 'colab', 'vm': 'l3dc-1'})

    def pointer(self):
        return json.loads((self.out / f'current_{LOD}.json').read_text(encoding='utf-8'))

    def test_capture_gives_build_pys_own_job_and_its_early_failures(self):
        calls = self.stub.calls
        job = self.job()
        self.assertEqual((job.fp, job.kind, job.race, job.tag, job.module_path), (self.fingerprint(), 'right_gauntlet_boot', 'human_male', LOD, build._rel(self.mod)))
        self.assertEqual(self.stub.calls, calls)                                     # nothing was built
        self.assertIs(build._publish.__module__, 'build')                            # the publish step is back in place
        (self.mod / 'fit' / 'align.json').unlink()
        job, refused = layers_task.capture_job(build, self.mod, LOD, self.out, None, None)
        self.assertIsNone(job)
        self.assertIn('missing input', refused['error'])
        job, refused = layers_task.capture_job(build, self.mod, 'nope', self.out, None, None)
        self.assertEqual((job, refused['retryable']), (None, False))

    def test_a_remote_build_is_published_like_a_local_one_and_is_byte_identical(self):
        archive = self.remote_result()
        out = self.publish_remote(archive)
        self.assertEqual((out['status'], out['build_id'], out['built_on']['where']), ('ok', f'{LOD}-{self.fingerprint()[:12]}', 'colab'))
        ptr = self.pointer()
        self.assertEqual(ptr, json.loads((self.out / ptr['build_id'] / 'build.json').read_text(encoding='utf-8')))
        self.assertEqual(build.validate_build(self.out / ptr['build_id'], fp=self.fingerprint(), expect_id=ptr['build_id'], expect=self.job().expect()), [])
        self.assertEqual(ptr['module'], build._rel(self.mod))
        self.assertFalse([p.name for p in self.out.iterdir() if p.name.startswith('.attempt')])
        # the same unit built locally (another out root): the same slot bytes, and build.py itself now calls the publication current
        local = build.build_module(self.mod, LOD, self.tmp / 'local_out', gpu=False)
        self.assertEqual({k: (v['size'], v['sha256']) for k, v in ptr['slots'].items()}, {k: (v['size'], v['sha256']) for k, v in local['slots'].items()})
        calls = self.stub.calls
        again = build.build_module(self.mod, LOD, self.out, gpu=False)
        self.assertEqual((again['status'], again['build_id'], self.stub.calls), ('current', ptr['build_id'], calls))

    def test_inputs_that_changed_meanwhile_discard_the_result(self):
        archive = self.remote_result()
        job = self.job()
        (self.mod / 'reduced' / 'manifest.json').write_text('{"a": 2}', encoding='utf-8')     # e.g. a repaint / reconversion while Colab built
        out = self.publish_remote(archive, job)
        self.assertEqual((out['status'], out['retryable']), ('failed', True))
        self.assertIn('inputs changed during build', out['error'])
        self.assertFalse((self.out / f'current_{LOD}.json').exists())
        self.assertFalse([p.name for p in self.out.iterdir() if p.name.startswith(('.attempt', LOD))])

    def test_a_changed_pinned_source_is_final(self):
        archive = self.remote_result()
        job = self.job(expect=lb.file_sha256(self.mod / 'reduced' / f'lod_error_{LOD}.glb'))
        (self.mod / 'reduced' / f'lod_error_{LOD}.glb').write_bytes(b'another glb')
        out = self.publish_remote(archive, job)
        self.assertEqual((out['status'], out['retryable']), ('failed', False))
        self.assertIn('source changed', out['error'])

    def test_a_result_with_changed_bytes_or_another_fingerprint_is_rejected(self):
        archive = self.remote_result()
        job = self.job()
        attempt = self.out / '.attempt-x'
        self.out.mkdir(parents=True)
        record, built = layers_task.unpack(archive, attempt, self.tmp / 'clu')
        slot = sorted(built.glob('*.glb'))[0]
        data = slot.read_bytes()
        slot.write_bytes(data[:-8] + bytes(b ^ 0xFF for b in data[-8:]))             # a damaged file the sha256 of the archive missed
        out = layers_task.commit(build, self.out, job, attempt, record, {})
        self.assertEqual((out['status'], out['retryable']), ('failed', True))
        self.assertIn('did not pass the local check', out['error'])
        self.assertFalse((self.out / f'current_{LOD}.json').exists())
        record, built = layers_task.unpack(archive, attempt, self.tmp / 'clu')
        rec = json.loads((built / 'build.json').read_text())
        (built / 'build.json').write_text(json.dumps(rec | {'fingerprint': '1' * 64}))
        out = layers_task.commit(build, self.out, job, attempt, record, {})
        self.assertIn('does not carry the fingerprint', out['error'])
        self.assertFalse(attempt.exists())

    def test_an_identical_build_published_meanwhile_is_adopted(self):
        archive = self.remote_result()
        local = build.build_module(self.mod, LOD, self.out, gpu=False)
        out = self.publish_remote(archive)
        self.assertEqual((out['status'], out['build_id']), ('current', local['build_id']))
        self.assertNotIn('built_on', self.pointer())

    def test_a_damaged_folder_in_the_way_gives_a_recovery_id(self):
        archive = self.remote_result()
        base = f'{LOD}-{self.fingerprint()[:12]}'
        (self.out / base).mkdir(parents=True)
        (self.out / base / 'junk').write_text('x')
        out = self.publish_remote(archive)
        self.assertEqual((out['status'], out['build_id']), ('ok', f'{base}-r1'))
        ptr = self.pointer()
        self.assertTrue(all(v['glb'].startswith(f'{base}-r1/') for v in ptr['slots'].values()))
        self.assertEqual(build.validate_build(self.out / f'{base}-r1', fp=self.fingerprint(), expect_id=f'{base}-r1'), [])

    def test_unsafe_archives_are_refused(self):
        for name in ('../evil.txt', 'other/x', 'build/../../x'):
            bad = self.tmp / 'bad.tgz'
            with tarfile.open(bad, 'w:gz') as tar:
                info = tarfile.TarInfo(name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b'x'))
            with self.assertRaises(lb.Stop):
                layers_task.unpack(bad, self.out / '.attempt-y', self.tmp / 'clu')

    # ---------------------------------------------------------------- the whole task, a thread playing the manager
    def fake_post_select(self, **more):
        module = types.ModuleType('post_select')

        class StepFailed(RuntimeError):
            retryable = False
        module.StepFailed = StepFailed
        module.mirror_spec = lambda module_dir, override=None: None
        module.rel = lambda path: str(path)
        module.run = lambda module_dir, lod, force=False, expect=None: {'build_source': str(module_dir), 'result': 'current'}
        for key, value in more.items():
            setattr(module, key, value)
        return module

    def run_task(self, manager=None, **more):
        """layers_task.run with a thread in the manager's role (`manager(lid, folder)` moves the job on)."""
        lb.write_json(lb.status_path(self.root), {'updated_at': lm.reduce_manager.iso()})
        stop = threading.Event()

        def serve():
            seen = set()
            while not stop.is_set():
                for lid, folder in lb.registered(self.root).items():
                    if lid not in seen and manager is not None:
                        seen.add(lid)
                        manager(lid, folder)
                time.sleep(0.05)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            with mock.patch.dict(sys.modules, {'post_select': self.fake_post_select(**more)}), mock.patch.object(layers_task, 'POLL_S', 0.05):
                return layers_task.run(self.mod, LOD, self.out, None, self.root, self.tmp / 'status.json')
        finally:
            stop.set()
            thread.join(5)

    def deliver(self, archive, vm='l3dc-1'):
        def manager(lid, folder):
            lb.set_state(folder, 'processing', 'claimed by a worker')
            shutil.copy2(archive, folder / lb.RESULT)
            lb.set_state(folder, 'downloaded', 'downloaded', result={'vm': vm, 'code': 'h', 'bytes': archive.stat().st_size})
            lb.unregister(self.root, lid)
        return manager

    def test_the_task_hands_over_waits_publishes_and_cleans_up(self):
        out = self.run_task(self.deliver(self.remote_result()))
        self.assertEqual((out['status'], out['built_on']['vm']), ('ok', 'l3dc-1'))
        self.assertEqual(self.pointer()['build_id'], out['build_id'])
        self.assertEqual(lb.all_jobs(self.root), {})                                  # the job folder is gone
        self.assertEqual(json.loads((self.tmp / 'status.json').read_text())['state'], 'finished')
        calls = self.stub.calls
        again = self.run_task(None)                                                  # a second task of the unit: current, nothing is sent
        self.assertEqual((again['status'], self.stub.calls, lb.all_jobs(self.root)), ('current', calls, {}))

    def test_a_builder_failure_on_the_runtime_is_reported_as_the_local_failure(self):
        out = self.run_task(self.deliver(self.remote_result(mode='drop_slot')))
        self.assertEqual(out['status'], 'failed')
        self.assertIn('build check failed', out['error'])
        self.assertEqual(out['built_on']['where'], 'colab')
        self.assertFalse((self.out / f'current_{LOD}.json').exists())

    def test_a_lost_runtime_or_a_job_without_a_verdict_is_a_retryable_failure(self):
        def manager(lid, folder):
            lb.set_state(folder, 'failed', 'its worker l3dc-1 is gone', error='its worker l3dc-1 is gone (after 3 requeue(s))')
        out = self.run_task(manager)
        self.assertEqual((out['status'], out['retryable']), ('failed', True))
        self.assertIn('is gone', out['error'])
        self.assertEqual(lb.all_jobs(self.root), {})

    def test_a_post_select_failure_stops_before_anything_is_sent(self):
        def boom(module_dir, lod, force=False, expect=None):
            raise sys.modules['post_select'].StepFailed('source changed: the LOD GLB is not the one the 3D approval pinned')
        out = self.run_task(None, run=boom)
        self.assertEqual((out['status'], out['retryable']), ('failed', False))
        self.assertTrue(out['error'].startswith('post-select: source changed'))
        self.assertEqual(lb.all_jobs(self.root), {})

    def test_a_manager_that_stopped_fails_the_task_as_retryable(self):
        with mock.patch.object(layers_task, 'MANAGER_GONE_S', 0.2):
            lb.write_json(lb.status_path(self.root), {'updated_at': lm.reduce_manager.iso(time.time() - 1000)})
            with mock.patch.dict(sys.modules, {'post_select': self.fake_post_select()}), mock.patch.object(layers_task, 'POLL_S', 0.05):
                out = layers_task.run(self.mod, LOD, self.out, None, self.root)
        self.assertEqual((out['status'], out['retryable']), ('failed', True))
        self.assertIn('not running', out['error'])

    def test_the_post_select_step_is_one_client_at_a_time(self):
        lock = lb.batch_dir(self.root) / layers_task.POST_SELECT_LOCK
        order = []
        with layers_task.FileLock(lock):
            thread = threading.Thread(target=lambda: (layers_task.FileLock(lock).__enter__(), order.append('second')), daemon=True)
            thread.start()
            time.sleep(0.8)
            order.append('first')
        thread.join(10)
        self.assertEqual(order, ['first', 'second'])


if __name__ == '__main__':
    unittest.main()
