"""Offline tests of the pixal3d_colab backend and its manager (no Colab, no Drive: the transport is faked, the repo root is a temp folder)."""
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import colab_backend as cb  # noqa: E402
import colab_manager as cm  # noqa: E402
import colab_transport  # noqa: E402
import pixal3d_backend as pb  # noqa: E402
from colab_transport import TransportError  # noqa: E402

VIEWS = ('front', 'front_three_quarter', 'back', 'back_three_quarter')


def png(path, size=8):
    raw = b''.join(b'\0' + b'\x10\x20\x30\xff' * size for _ in range(size))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))  # noqa: E731
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def glb_bytes(faces=4):
    """A small valid GLB: `faces` triangles, float32 POSITION, uint16 indices."""
    positions = []
    for i in range(faces):
        positions += [1.0 + i, 2.0, 3.0, 4.0 + i, 5.0, 6.0, 7.0 + i, 8.0, 9.0]
    pos = struct.pack(f'<{len(positions)}f', *positions)
    idx = struct.pack(f'<{faces * 3}H', *range(faces * 3))
    idx += b'\0' * (-len(idx) % 4)
    gltf = {'asset': {'version': '2.0'}, 'buffers': [{'byteLength': len(pos) + len(idx)}],
            'bufferViews': [{'buffer': 0, 'byteOffset': 0, 'byteLength': len(pos)},
                            {'buffer': 0, 'byteOffset': len(pos), 'byteLength': faces * 6}],
            'accessors': [{'bufferView': 0, 'componentType': 5126, 'count': faces * 3, 'type': 'VEC3',
                           'min': [1.0, 2.0, 3.0], 'max': [7.0 + faces, 8.0, 9.0]},
                          {'bufferView': 1, 'componentType': 5123, 'count': faces * 3, 'type': 'SCALAR'}],
            'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}], 'nodes': [{'mesh': 0}], 'scenes': [{'nodes': [0]}]}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'm.glb'
        pb.write_glb(path, gltf, bytearray(pos + idx))
        return path.read_bytes()


def first_position(path):
    gltf, binary = pb.read_glb(path)
    return struct.unpack_from('<fff', binary, gltf['bufferViews'][0].get('byteOffset', 0))


class FakeTransport:
    """The Drive queue as a dict {relative path: bytes} and Colab as a list of session names."""

    def __init__(self):
        self.files, self.sessions, self.stopped, self.calls, self.scripts = {}, [], [], [], []
        self.ssh_log = []
        self.ssh_result = None
        self.inputs = {}               # pre-uploaded inputs: {key: {file name: bytes}} (inputs/<key>/ in Drive)
        self.balance, self.rate, self.new_result = 594.2, 0.0, ('ok', 'READY')
        self.fail = set()              # method names that raise TransportError
        self.corrupt = 0               # downloads that deliver wrong bytes
        self.break_download = 0        # downloads that leave a partial file and fail
        self.prefix = 'p3dc-'
        self.new_by_gpu = {}           # gpu -> colab_new result (else new_result)
        self.rate_by_gpu = {}          # gpu -> what an allocation adds to Colab's usage rate
        self.execs = []                # (session, code) sent with colab_exec
        self.pings = []                # session lists sent to colab_keepalive
        self.exec_result = (1, 'P3DC_KEEPALIVE started | TimeoutError: Timeout waiting for output: no message from the kernel for 20s.')

    def _check(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise TransportError(f'fake {name} failure')

    def path(self, rel):
        return f'fake:root/{rel}'

    def cache_path(self, name):
        return f'fake:root/cache/{name}'

    def listing(self):
        self._check('listing')
        return [{'path': p, 'size': len(b), 'modtime': None} for p, b in sorted(self.files.items())]

    def read_text(self, rel):
        self._check('read_text')
        return self.files[rel].decode('utf-8') if rel in self.files else None

    def write_text(self, rel, text):
        self._check('write_text')
        self.files[rel] = text.encode('utf-8')

    def upload_dir(self, local, rel, timeout=300):
        self._check('upload_dir')
        for path in Path(local).iterdir():
            self.files[f'{rel}/{path.name}'] = path.read_bytes()

    def download(self, rel, local, bwlimit=None, timeout=1800):
        self._check('download')
        data = self.files[rel]
        if self.break_download:
            self.break_download -= 1
            Path(str(local) + '.abc123.partial').write_bytes(data[:10])
            raise TransportError('fake connection lost')
        if self.corrupt:
            self.corrupt -= 1
            data = data[:-4] + b'XXXX'
        Path(local).write_bytes(data)

    def move(self, source, dest):
        self._check('move')
        moved = {p: b for p, b in self.files.items() if p.startswith(source + '/')}
        if not moved:
            raise TransportError('fake: source not found')
        for path, data in moved.items():
            del self.files[path]
            self.files[dest + path[len(source):]] = data

    def delete_dir(self, rel):
        self._check('delete_dir')
        for path in [p for p in self.files if p.startswith(rel + '/')]:
            del self.files[path]

    def delete_file(self, rel):
        self._check('delete_file')
        self.files.pop(rel, None)

    def read_inputs_meta(self, key):
        self._check('read_inputs_meta')
        data = self.inputs.get(key, {}).get('inputs.json')
        return data.decode('utf-8') if data is not None else None

    def read_inputs_file(self, key, name):
        self._check('read_inputs_file')
        data = self.inputs.get(key, {}).get(name)
        return data.decode('utf-8') if data is not None else None

    def copy_inputs(self, key, rel, timeout=300):
        self._check('copy_inputs')
        for name, data in self.inputs[key].items():
            if name != 'inputs.json':
                self.files[f'{rel}/{name}'] = data

    def preupload(self, key, folder, reformat=True):
        """What upload_inputs.py leaves in Drive for the views in `folder` (its transforms.json is formatted differently)."""
        files = {p.name: p.read_bytes() for p in Path(folder).iterdir() if p.is_file()}
        if reformat:
            files['transforms.json'] = json.dumps(json.loads(files['transforms.json']), indent=1).encode()
        meta = {'key': key, 'files': {n: {'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()} for n, b in files.items()}}
        self.inputs[key] = dict(files, **{'inputs.json': json.dumps(meta).encode()})

    def rclone_conf(self):
        return '[gdrive_colab]\ntype = drive\ntoken = SECRET-TOKEN\n'

    def colab_new(self, name, gpu, timeout=420):
        self.calls.append(f'new:{name}:{gpu}')
        result = self.new_by_gpu.get(gpu, self.new_result)
        if result[0] == 'ok':
            self.sessions.append(name)
            self.rate = (self.rate or 0) + self.rate_by_gpu.get(gpu, 0)
        return result

    def colab_ssh(self, name, script, timeout=120):
        self.calls.append(f'ssh:{name}')
        self.scripts.append(script)
        self.ssh_log.append((name, script))
        return self.ssh_result or (0, 'P3DC_STARTED\nP3DC_UPGRADE_STARTED\n')

    def ssh_calls(self):
        return [name for name, _ in self.ssh_log]

    def ssh_texts(self):
        return [script for _, script in self.ssh_log]

    def colab_keepalive(self, names, timeout=180):
        self._check('colab_keepalive')
        self.pings.append(list(names))
        return {name: ('ok' if name in self.sessions else 'gone') for name in names}

    def colab_exec(self, name, code, timeout=120, idle=20):
        self.calls.append(f'exec:{name}')
        self.execs.append((name, code))
        return self.exec_result

    def colab_stop(self, name, timeout=120):
        self._check('colab_stop')
        self.stopped.append(name)
        if name in self.sessions:
            self.sessions.remove(name)
        return True

    def colab_sessions(self, timeout=90):
        self._check('colab_sessions')
        return list(self.sessions)

    def colab_usage(self, timeout=90):
        self._check('colab_usage')
        return {'balance': self.balance, 'rate': self.rate}

    # ---- what a worker on a runtime would do
    def beat(self, vm, state, qid=None, since='2026-11-26T10:00:00Z', at='2026-11-26T10:00:30Z', **more):
        self.files[f'workers/{vm}.json'] = json.dumps({'vm': vm, 'gpu': 'L4', 'state': state, 'qid': qid, 'since': since, 'at': at,
                                                       'jobs_done': 0, 'last_error': None, **more}).encode()

    def claim(self, qid, vm):
        self.move(f'queue/pending/{qid}', f'queue/claimed/{qid}')
        self.files[f'queue/claimed/{qid}/claim.json'] = json.dumps({'vm': vm, 'gpu': 'L4', 'at': 'x'}).encode()

    def finish(self, qid, vm, data):
        self.files[f'queue/done/{qid}/model.glb'] = data
        self.files[f'queue/done/{qid}/result.json'] = json.dumps(
            {'qid': qid, 'vm': vm, 'gpu': 'L4', 'seed': 42, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'faces': 4,
             'seconds': 207.0, 'started_at': 'a', 'finished_at': 'b', 'log_tail': []}).encode()
        self.files[f'queue/done/{qid}/DONE'] = b'x'
        self.delete_dir(f'queue/claimed/{qid}')

    def error(self, qid, vm, kind, message):
        self.files[f'queue/failed/{qid}/run.log'] = b'log'
        self.files[f'queue/failed/{qid}/error.json'] = json.dumps({'qid': qid, 'vm': vm, 'kind': kind, 'error': message, 'log_tail': ['boom']}).encode()
        self.delete_dir(f'queue/claimed/{qid}')


def heredocs(script):
    """{path: text} of the files a launch / upgrade script writes on the VM."""
    import base64
    import re
    return {m.group(1): base64.b64decode(m.group(2)).decode('utf-8')
            for m in re.finditer(r"base64 -d > '([^']+)' <<'P3DC_EOF'\n(.*?)\nP3DC_EOF", script, re.S)}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name).resolve()
        (self.root / '.codex_jobs' / '_batch').mkdir(parents=True)
        self.config = dict(cb.load_config(), min_faces=1, staged_retry_s=0, idle_poll_s=0, min_free_gb=0, download_enabled=True,
                           max_instances=2, worker_slots=1, gpus=['L4'], start_parallel_per_gpu=32,   # (GpuFallbackTest: several types)
                           post_split=False, touch_interval_s=0,
                           max_runtimes_per_gpu=None)                                      # (SplitTest switches it on; TouchTest the touches)
        profiles = {gpu: dict(profile) for gpu, profile in self.config.get('gpu_profiles', {}).items()}
        for gpu in ('L4', 'A100', 'G4'):                                    # live tuning in config.json must not leak in
            profiles.setdefault(gpu, {})['worker_slots'] = None
        self.config['gpu_profiles'] = profiles
        self.fake = FakeTransport()
        self.clock = Clock()

    def tearDown(self):
        self._temp.cleanup()

    def job(self, name='setA--job1', race='dwarf_male', modules=('body_armor',), stage='processing'):
        folder = self.root / stage / name
        snap = folder / '.base_views' / race
        snap.mkdir(parents=True, exist_ok=True)
        frames = [{'name': n, 'file_path': f'{n}.png', 'transform_matrix': [[1, 0, 0, i], [0, 1, 0, 0], [0, 0, 1, 3], [0, 0, 0, 1]]}
                  for i, n in enumerate(VIEWS)]
        (snap / 'transforms.json').write_text(json.dumps({'camera_angle_x': 0.349, 'mesh_scale': 1.0, 'frames': frames}))
        for module in modules:
            (folder / race / module).mkdir(parents=True, exist_ok=True)
            for view in VIEWS:
                png(folder / race / module / f'{view}.png')
        set_id, job_id = name.split('--')
        (folder / '.tripo-job.json').write_text(json.dumps(
            {'set': set_id, 'job_id': job_id, 'state': 'views_ready', 'modules': [{'race_gender': race, 'module': m} for m in modules]}))
        return folder

    def out(self, name='setA--job1', race='dwarf_male', module='body_armor'):
        set_id, job_id = name.split('--')
        return self.root / 'models' / set_id / job_id / race / module

    def submit(self, module='body_armor', upload=True, **kw):
        folder = self.root / 'processing' / 'setA--job1'
        if not folder.exists():
            self.job(modules=('body_armor', 'right_gauntlet_boot'))
        out = self.out(module=module)
        with redirect_stdout(io.StringIO()):
            cb.submit(folder / 'dwarf_male' / module, out, config=self.config, transport=self.fake, root=self.root, do_upload=upload, **kw)
        return out, cb.read_state(out)['qid']

    def manager(self, **config):
        return cm.Manager(self.root, dict(self.config, **config), self.fake, threads=False, clock=self.clock)

    def tick(self, manager):
        with redirect_stdout(io.StringIO()):
            return manager.tick()

    def state(self, out):
        return cb.read_state(out)['state']

    def collect(self, out):
        buffer = io.StringIO()
        with redirect_stdout(buffer), redirect_stderr(buffer):
            return cb.main(['collect', str(out)])


# --------------------------------------------------------------------------- backend

class BackendTest(Base):
    def test_qid_sanitised(self):
        qid = cb.qid_for(Path('x') / 'se t' / 'job#1' / 'dwarf_male' / 'body armor(2)', 43)
        self.assertEqual(qid, 'se_t__job_1__dwarf_male__body_armor_2___s43')
        self.assertRegex(qid, r'^[A-Za-z0-9_.-]+$')
        self.assertEqual(cb.qid_for(self.out(), 42), 'setA__job1__dwarf_male__body_armor__s42')

    def test_submit_stages_records_and_queues(self):
        out, qid = self.submit(seed_offset=1)
        self.assertEqual(qid, 'setA__job1__dwarf_male__body_armor__s43')
        record = json.loads((out / cb.RECORD).read_text())
        self.assertEqual((record['backend'], record['status'], record['seed'], record['qid']), ('pixal3d_colab', 'submitted', 43, qid))
        self.assertEqual(record['args'], self.config['args'])
        self.assertEqual(record['views'], list(VIEWS))
        self.assertEqual(self.state(out), 'queued')
        base = f'queue/pending/{qid}'
        for name in [f'input/{v}.png' for v in VIEWS] + ['input/transforms.json', 'job.json', 'READY']:
            self.assertIn(f'{base}/{name}', self.fake.files)
        job = json.loads(self.fake.files[f'{base}/job.json'])
        self.assertEqual((job['qid'], job['seed'], job['args']), (qid, 43, self.config['args']))
        self.assertEqual(self.fake.calls[-1], 'write_text')                     # READY is written last
        self.assertTrue((cb.registry_dir(self.root) / f'{qid}.json').is_file())
        with self.assertRaises(pb.Stop):                                        # never a second submission over a record
            cb.submit(self.root / 'processing' / 'setA--job1' / 'dwarf_male' / 'body_armor', out, config=self.config,
                      transport=self.fake, root=self.root)

    def test_same_args_as_the_local_backend(self):
        local = json.loads((HERE.parent / 'pixal3d_pipeline' / 'config.json').read_text())
        config = cb.load_config()
        self.assertEqual(config['args'], local['args'])
        self.assertEqual((config['seed'], config['min_faces'], config['rotate_y_deg'], config['retries']),
                         (local['seed'], local['min_faces'], local['rotate_y_deg'], local['retries']))

    def test_preuploaded_inputs_are_copied_server_side(self):
        folder = self.job(modules=('body_armor', 'right_gauntlet_boot'))
        with tempfile.TemporaryDirectory() as temp:                             # what upload_inputs.py staged and sent
            pb.stage(folder / 'dwarf_male' / 'body_armor', temp)
            self.fake.preupload('setA__job1__dwarf_male__body_armor', Path(temp) / 'pixal3d_input')
        out, qid = self.submit()
        self.assertEqual(self.state(out), 'queued')
        self.assertIn('copy_inputs', self.fake.calls)
        self.assertNotIn('upload_dir', self.fake.calls)                         # nothing went up from this PC
        base = f'queue/pending/{qid}'
        self.assertEqual(sorted(p[len(base) + 1:] for p in self.fake.files if p.startswith(base)),
                         sorted([f'input/{v}.png' for v in VIEWS] + ['input/transforms.json', 'job.json', 'READY']))
        self.assertIn('server-side copy', cb.read_state(out)['history'][-1]['note'])

    def test_preupload_is_not_used_when_missing_incomplete_or_different(self):
        folder = self.job(modules=('body_armor', 'right_gauntlet_boot'))
        key = 'setA__job1__dwarf_male__body_armor'
        with tempfile.TemporaryDirectory() as temp:
            pb.stage(folder / 'dwarf_male' / 'body_armor', temp)
            staged = Path(temp) / 'pixal3d_input'
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))                    # nothing in Drive
            self.fake.preupload(key, staged)
            self.assertTrue(cb.preuploaded(staged, key, self.fake, self.root))
            marker = self.fake.inputs[key].pop('inputs.json')
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))                    # inputs.json is uploaded last
            self.fake.inputs[key]['inputs.json'] = marker
            png(staged / 'back.png', size=16)                                                     # the view was regenerated since
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))
            self.fake.preupload(key, staged)
            self.assertTrue(cb.preuploaded(staged, key, self.fake, self.root))
            data = json.loads((staged / 'transforms.json').read_text())
            data['camera_angle_x'] = 0.5                                                          # other cameras
            (staged / 'transforms.json').write_text(json.dumps(data))
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))
            (staged / 'front_three_quarter.png').unlink()                                         # another set of views
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))
            self.fake.fail.add('read_inputs_meta')
            self.assertFalse(cb.preuploaded(staged, key, self.fake, self.root))                    # an error is never a match
        self.fake.fail.clear()
        png(folder / 'dwarf_male' / 'body_armor' / 'back.png', size=8)
        self.fake.inputs[key]['front.png'] = b'other'
        meta = json.loads(self.fake.inputs[key]['inputs.json'])
        meta['files']['front.png']['sha256'] = '0' * 64
        self.fake.inputs[key]['inputs.json'] = json.dumps(meta).encode()
        out, qid = self.submit()
        self.assertIn('upload_dir', self.fake.calls)                            # fallback: uploaded from the PC
        self.assertNotIn('copy_inputs', self.fake.calls)
        self.assertEqual(self.state(out), 'queued')

    def test_resubmit_with_seed_offset_on_an_empty_out_dir(self):
        """convert_job moves a broken module aside and submits again with --seed-offset N on the now missing out dir."""
        out, qid = self.submit()
        cb.set_state(out, 'downloaded')
        aside = out.with_name('body_armor_attempt01_interior_shell')
        os.rename(out, aside)
        cb.unregister(self.root, qid)
        self.assertFalse(out.exists())
        out2, qid2 = self.submit(seed_offset=1)
        self.assertEqual(out2, out)
        self.assertEqual(qid2, 'setA__job1__dwarf_male__body_armor__s43')
        record = json.loads((out / cb.RECORD).read_text())
        self.assertEqual((record['seed'], record['status'], record['qid']), (43, 'submitted', qid2))
        self.assertEqual(self.state(out), 'queued')
        self.assertEqual(cb.key_for(qid2), cb.key_for(qid))                     # the same pre-uploaded inputs serve every seed
        self.assertEqual(cb.read_state(aside)['qid'], qid)                      # the earlier attempt is untouched
        self.assertEqual(self.collect(out), 5)

    def test_collect_failed_prints_the_remote_error(self):
        out, qid = self.submit()
        cb.set_state(out, 'failed', error='trellis-cli exited 1: CUDA out of memory')
        buffer = io.StringIO()
        with redirect_stdout(buffer), redirect_stderr(buffer):
            self.assertEqual(cb.main(['collect', str(out)]), 1)
        self.assertIn('CUDA out of memory', buffer.getvalue())

    def test_upload_failure_is_not_an_error(self):
        self.fake.fail.add('upload_dir')
        out, qid = self.submit()
        self.assertEqual(self.state(out), 'staged')
        self.assertEqual(self.collect(out), cb.NOT_READY)
        self.fake.fail.clear()
        self.tick(self.manager())                                               # the manager retries the staged module
        self.assertEqual(self.state(out), 'queued')
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)

    def test_collect_exit_codes(self):
        out, qid = self.submit()
        for name in cb.WAITING:
            cb.set_state(out, name)
            self.assertEqual(self.collect(out), 5, name)
        cb.set_state(out, 'failed', error='trellis-cli exited 1')
        self.assertEqual(self.collect(out), 1)
        (out / cb.DOWNLOAD).write_bytes(glb_bytes())
        cb.set_state(out, 'downloaded')
        self.assertEqual(self.collect(out), 0)
        record = json.loads((out / cb.RECORD).read_text())                      # idempotent: the record says exported
        self.assertEqual(record['status'], 'exported')
        self.assertEqual(record['exports']['GLB']['sha256'], pb.sha256_file(out / cb.DOWNLOAD))
        self.assertEqual(self.collect(out), 0)

    def test_collect_refuses_another_backend_and_missing_record(self):
        out = self.out()
        out.mkdir(parents=True)
        self.assertEqual(self.collect(out), 1)
        (out / cb.RECORD).write_text(json.dumps({'backend': 'pixal3d', 'status': 'submitted'}))
        self.assertEqual(self.collect(out), 1)

    def test_collect_restores_a_missing_state_file(self):
        out, qid = self.submit()
        (out / cb.STATE).unlink()
        cb.unregister(self.root, qid)
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(cb.collect(out, root=self.root), 5)
        self.assertEqual(self.state(out), 'staged')
        self.assertTrue((cb.registry_dir(self.root) / f'{qid}.json').is_file())

    def test_requeue_by_hand(self):
        out, qid = self.submit()
        cb.set_state(out, 'failed', error='x', requeues=1)
        self.fake.files[f'queue/failed/{qid}/error.json'] = b'{}'
        self.fake.delete_dir(f'queue/pending/{qid}')
        with redirect_stdout(io.StringIO()):
            cb.requeue(out, self.config, self.fake, self.root)
        state = cb.read_state(out)
        self.assertEqual((state['state'], state['requeues'], state['error']), ('queued', 0, None))
        self.assertNotIn(f'queue/failed/{qid}/error.json', self.fake.files)
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)


# --------------------------------------------------------------------------- manager: flow and downloads

class FlowTest(Base):
    def test_full_flow(self):
        out, qid = self.submit()
        manager = self.manager()
        self.tick(manager)
        self.assertIn('new:p3dc-1:L4', self.fake.calls)                         # one module -> one L4
        self.assertEqual(self.fake.sessions, ['p3dc-1'])
        script = self.fake.scripts[0]
        self.assertNotIn('SECRET-TOKEN', script)                                # the token travels base64, never as plain text
        self.assertIn('/content/p3dc/worker_slots.sh', script)
        self.assertNotIn('upgrade.sh', script)
        self.assertIn('/root/.config/rclone/rclone.conf', script)
        self.assertNotIn('\r', script)
        self.fake.beat('p3dc-1', 'busy', qid)
        self.fake.claim(qid, 'p3dc-1')
        status = self.tick(manager)
        self.assertEqual(self.state(out), 'generating')
        self.assertEqual(status['backlog']['generating'], 1)
        self.assertEqual([(i['name'], i['state'], i['qid']) for i in status['instances']], [('p3dc-1', 'busy', qid)])
        self.assertEqual(self.collect(out), 5)
        raw = glb_bytes()
        self.fake.finish(qid, 'p3dc-1', raw)
        status = self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')
        final = out / cb.DOWNLOAD
        gltf, _ = pb.read_glb(final)
        self.assertEqual(pb.face_count(gltf), 4)
        self.assertEqual(first_position(final), (-1.0, 2.0, -3.0))              # rotated 180 degrees about the up axis, once
        record = json.loads((out / cb.RECORD).read_text())
        self.assertEqual(record['status'], 'exported')
        self.assertEqual(record['exports']['GLB'], {'path': str(final.resolve()), 'bytes': final.stat().st_size, 'sha256': pb.sha256_file(final)})
        self.assertEqual((record['generation']['vm'], record['generation']['gpu'], record['generation']['seconds'], record['generation']['faces']),
                         ('p3dc-1', 'L4', 207.0, 4))
        self.assertEqual(record['generation']['raw_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/done/{qid}/')])      # removed after the verified download
        self.assertFalse((cb.registry_dir(self.root) / f'{qid}.json').exists())
        self.assertFalse(list(out.glob('*.partial*')) + list(out.glob('*.tmp')))
        self.assertEqual(self.collect(out), 0)
        events = [e['event'] for e in status['events']]
        for name in ('START', 'STARTED', 'GENERATED', 'DOWNLOADED'):
            self.assertIn(name, events)
        saved = json.loads((self.root / '.codex_jobs/_batch/colab_status.json').read_text())
        self.assertEqual(saved['pid'], os.getpid())
        self.assertIn('DOWNLOADED', (self.root / '.codex_jobs/_batch/colab_events.log').read_text())

    def ready_to_download(self):
        out, qid = self.submit()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'busy', qid)
        self.fake.claim(qid, 'p3dc-1')
        self.fake.finish(qid, 'p3dc-1', glb_bytes())
        return out, qid

    def test_downloads_are_off_by_default_and_results_stay_in_drive(self):
        self.assertIs(cb.load_config()['download_enabled'], False)
        out, qid = self.ready_to_download()
        manager = self.manager(download_enabled=False)
        for _ in range(3):
            status = self.tick(manager)
        self.assertEqual(self.state(out), 'generated')
        self.assertEqual(self.fake.calls.count('download'), 0)
        self.assertIn(f'queue/done/{qid}/model.glb', self.fake.files)
        self.assertEqual((status['downloads']['enabled'], status['downloads']['waiting']), (False, 1))
        self.assertEqual(self.collect(out), 5)

    def test_download_command_fetches_everything_waiting(self):
        out, qid = self.ready_to_download()
        out2, qid2 = self.submit(module='right_gauntlet_boot')                  # still queued: not waited for
        manager = self.manager(download_enabled=False)
        self.tick(manager)
        with redirect_stdout(io.StringIO()):
            left = manager.download_all()
        self.assertEqual(self.state(out), 'downloaded')
        self.assertEqual(left, [qid2])
        self.assertEqual(self.state(out2), 'queued')
        self.assertNotIn(f'queue/done/{qid}/model.glb', self.fake.files)

    def test_sha_mismatch_retries_and_keeps_the_remote(self):
        out, qid = self.ready_to_download()
        self.fake.corrupt = 1
        manager = self.manager()
        self.tick(manager)
        self.assertEqual(self.state(out), 'generated')
        self.assertFalse((out / cb.DOWNLOAD).exists())
        self.assertFalse(list(out.glob('*.partial*')))                          # the bad download is not kept
        self.assertIn(f'queue/done/{qid}/model.glb', self.fake.files)           # never deleted before a verified download
        self.assertEqual(json.loads((out / cb.RECORD).read_text())['status'], 'submitted')
        self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')
        self.assertEqual(first_position(out / cb.DOWNLOAD), (-1.0, 2.0, -3.0))
        self.assertNotIn(f'queue/done/{qid}/model.glb', self.fake.files)

    def test_broken_download_cleans_partial_files(self):
        out, qid = self.ready_to_download()
        self.fake.break_download = 1
        manager = self.manager()
        self.tick(manager)
        self.assertEqual(self.state(out), 'generated')
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['colab_state.json', 'pixal3d_input', 'studio_submission.json'])
        self.assertIn(f'queue/done/{qid}/DONE', self.fake.files)
        self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')

    def test_connection_errors_never_fail_the_module(self):
        out, qid = self.ready_to_download()
        self.fake.break_download = 6
        manager = self.manager(download_retries=2)
        for _ in range(6):
            self.tick(manager)
            self.assertEqual(self.state(out), 'generated')
        self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')
        self.assertEqual(len([e for e in manager.events if e['event'] == 'DOWNLOAD-RETRY']), 1)   # reported once, not every loop

    def test_download_gives_up_after_retries(self):
        out, qid = self.ready_to_download()
        self.fake.corrupt = 99
        manager = self.manager(download_retries=2)
        self.tick(manager)
        self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('sha256 mismatch', state['error'])
        self.assertEqual(self.collect(out), 1)
        self.assertIn(f'queue/done/{qid}/model.glb', self.fake.files)

    def test_remote_delete_failure_is_retried_later(self):
        out, qid = self.ready_to_download()
        manager = self.manager()
        self.fake.fail.add('delete_dir')
        self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')                         # the module is done for convert_job
        self.assertIn(f'queue/done/{qid}/DONE', self.fake.files)
        self.assertTrue((cb.registry_dir(self.root) / f'{qid}.json').exists())
        mtime = (out / cb.DOWNLOAD).stat().st_mtime_ns
        self.fake.fail.clear()
        self.tick(manager)
        self.assertNotIn(f'queue/done/{qid}/DONE', self.fake.files)
        self.assertFalse((cb.registry_dir(self.root) / f'{qid}.json').exists())
        self.assertEqual((out / cb.DOWNLOAD).stat().st_mtime_ns, mtime)         # not downloaded or rotated a second time
        self.assertEqual(self.fake.calls.count('download'), 1)

    def test_too_small_mesh_fails(self):
        out, qid = self.ready_to_download()
        self.tick(self.manager(min_faces=20000))
        self.assertEqual(self.state(out), 'failed')
        self.assertIn('only 4 faces', cb.read_state(out)['error'])
        self.assertFalse((out / cb.DOWNLOAD).exists())

    def test_interrupted_download_restarts(self):
        out, qid = self.ready_to_download()
        cb.set_state(out, 'downloading')
        (out / 'glb_pixal3d_raw.glb.partial').write_bytes(b'half')
        manager = self.manager()
        manager.recover()
        self.assertEqual(self.state(out), 'generated')
        self.tick(manager)
        self.assertEqual(self.state(out), 'downloaded')
        self.assertFalse(list(out.glob('*.partial*')))

    def test_download_window_and_oldest_first(self):
        self.assertTrue(cm.in_window(None))
        self.assertTrue(cm.in_window('01:00-06:00', datetime(2026, 11, 26, 3, 0)))
        self.assertFalse(cm.in_window('01:00-06:00', datetime(2026, 11, 26, 7, 0)))
        self.assertTrue(cm.in_window('22:00-06:00', datetime(2026, 11, 26, 23, 30)))
        self.assertTrue(cm.in_window('22:00-06:00', datetime(2026, 11, 26, 5, 59)))
        self.assertFalse(cm.in_window('22:00-06:00', datetime(2026, 11, 26, 12, 0)))
        out, qid = self.ready_to_download()
        manager = self.manager(download_window='00:00-00:00')                   # an empty window: nothing downloads
        self.tick(manager)
        self.assertEqual(self.state(out), 'generated')
        self.assertEqual(self.fake.calls.count('download'), 0)

    def test_remote_failure_job_error(self):
        out, qid = self.submit()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'busy', qid)
        self.fake.claim(qid, 'p3dc-1')
        self.fake.error(qid, 'p3dc-1', 'job', 'trellis-cli exited 1: out of memory')
        self.tick(self.manager())
        state = cb.read_state(out)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('out of memory', state['error'])
        self.assertEqual(self.collect(out), 1)

    def test_infra_failure_is_requeued_once(self):
        out, qid = self.submit()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'idle')
        manager = self.manager()
        self.fake.claim(qid, 'p3dc-1')
        self.fake.error(qid, 'p3dc-1', 'infra', 'the inputs could not be downloaded')
        self.tick(manager)
        self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual((state['state'], state['requeues']), ('queued', 1))
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)
        self.assertNotIn(f'queue/failed/{qid}/error.json', self.fake.files)
        self.fake.claim(qid, 'p3dc-1')
        self.fake.error(qid, 'p3dc-1', 'infra', 'the inputs could not be downloaded')
        self.tick(manager)
        self.assertEqual(self.state(out), 'failed')

    def test_lost_module_is_uploaded_again(self):
        out, qid = self.submit()
        manager = self.manager(max_instances=0)
        self.tick(manager)
        self.fake.delete_dir(f'queue/pending/{qid}')
        for _ in range(cm.MISSING_TICKS + 1):
            self.tick(manager)
        self.assertEqual(self.state(out), 'queued')
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)

    def test_orphans_are_left_in_drive_and_reported(self):
        self.fake.files['queue/done/other__job__race__mod__s42/DONE'] = b'x'
        self.fake.files['queue/done/other__job__race__mod__s42/model.glb'] = glb_bytes()
        status = self.tick(self.manager())
        self.assertEqual(status['orphans'], ['other__job__race__mod__s42'])
        self.assertIn('queue/done/other__job__race__mod__s42/model.glb', self.fake.files)
        self.assertEqual(self.fake.calls.count('download'), 0)

    def test_deleted_module_drops_its_registration(self):
        out, qid = self.submit()
        (out / cb.STATE).unlink()
        (out / cb.RECORD).unlink()
        os.utime(cb.registry_dir(self.root) / f'{qid}.json', (1, 1))
        status = self.tick(self.manager(max_instances=0))
        self.assertFalse((cb.registry_dir(self.root) / f'{qid}.json').exists())
        self.assertEqual(status['orphans'], [qid])                              # still in Drive, reported, untouched
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)

    def test_drive_unreachable_keeps_the_loop_alive(self):
        out, qid = self.submit()
        self.fake.fail.update({'listing', 'colab_sessions', 'colab_usage'})
        status = self.tick(self.manager())
        self.assertEqual(self.state(out), 'queued')
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])   # never a start on unknown state
        self.assertIn('DRIVE-UNREACHABLE', [e['event'] for e in status['events']])


# --------------------------------------------------------------------------- manager: scaling

class ScalingTest(Base):
    def queue(self, count):
        self.job(modules=tuple(f'm{i}' for i in range(count)))
        return [self.submit(module=f'm{i}') for i in range(count)]

    def starts(self):
        return [c for c in self.fake.calls if c.startswith('new:')]

    def queue_more(self, count):
        folder = self.root / 'processing' / 'setA--job1'
        record = json.loads((folder / '.tripo-job.json').read_text())
        first = len(record['modules'])
        for i in range(first, first + count):
            (folder / 'dwarf_male' / f'm{i}').mkdir()
            for view in VIEWS:
                png(folder / 'dwarf_male' / f'm{i}' / f'{view}.png')
        return [self.submit(module=f'm{i}') for i in range(first, first + count)]

    def test_backlog_to_instances(self):
        self.queue(5)
        manager = self.manager()
        self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:L4', 'new:p3dc-2:L4'])     # both in the same loop (start_parallel)
        self.fake.beat('p3dc-1', 'bootstrap')
        self.fake.beat('p3dc-2', 'bootstrap')
        self.tick(manager)
        self.tick(manager)
        self.assertEqual(len(self.starts()), 2)                                 # max_instances 2

    def test_scales_to_32_in_parallel_batches(self):
        self.queue(70)
        manager = self.manager(max_instances=32, start_parallel=8)
        counts = []
        for _ in range(6):
            self.tick(manager)
            for name in self.fake.sessions:
                self.fake.beat(name, 'bootstrap')
            counts.append(len(self.starts()))
        self.assertEqual(counts, [8, 16, 24, 32, 32, 32])
        self.assertEqual(len(set(self.fake.sessions)), 32)

    def test_max_cu_per_hour_guard(self):
        self.queue(70)
        manager = self.manager(max_instances=32, start_parallel=32, max_cu_per_hour=10)
        self.tick(manager)
        self.assertEqual(len(self.starts()), 4)                                 # 4 x 2.33 = 9.3 <= 10 < 5 x 2.33
        for name in self.fake.sessions:
            self.fake.beat(name, 'busy')
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 4)
        self.assertIn('NO-START', [e['event'] for e in status['events']])
        self.fake.rate = 9.9                                                    # Colab's own rate counts when it is higher
        fresh = self.manager(max_instances=32, start_parallel=32, max_cu_per_hour=14)
        self.tick(fresh)
        self.assertEqual(len(self.starts()), 5)                                 # (14 - 9.9) // 2.33 = 1

    def test_account_limit_keeps_what_runs(self):
        self.queue(20)
        manager = self.manager(max_instances=8, start_parallel=2)
        self.tick(manager)
        self.assertEqual(len(self.starts()), 2)
        for name in self.fake.sessions:
            self.fake.beat(name, 'busy')
        self.fake.new_result = ('limit', 'HTTP 412 too many assignments')
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 3)                                 # the refusal stops the rest of this batch too
        self.assertIn('LIMIT', [e['event'] for e in status['events']])
        self.assertEqual(self.fake.stopped, [])                                 # the two that run are kept
        self.tick(manager)
        self.assertEqual(len(self.starts()), 3)                                 # nothing more is requested during the backoff
        self.clock.now += 601
        self.fake.new_result = ('ok', 'READY')
        self.tick(manager)
        self.assertEqual(len(self.starts()), 5)

    def test_app_settings_override_config(self):
        self.queue(20)
        (self.root / '.codex_jobs/_app').mkdir()
        settings = self.root / '.codex_jobs/_app/settings.json'
        settings.write_text(json.dumps({'colab_max_instances': 3, 'colab_downloads': False}))
        manager = self.manager(start_parallel=32)
        self.assertEqual((manager.max_instances(), manager.downloads_enabled()), (3, False))
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 3)
        self.assertEqual((status['max_instances'], status['downloads']['enabled']), (3, False))
        settings.write_text(json.dumps({'colab_max_instances': 99, 'colab_downloads': True}))
        self.assertEqual((manager.max_instances(), manager.downloads_enabled()), (32, True))      # read every loop, capped at 32
        settings.write_text(json.dumps({'colab_max_instances': 'x'}))
        self.assertEqual((manager.max_instances(), manager.downloads_enabled()), (2, True))       # config.json when absent / invalid
        with mock.patch.object(colab_transport.Transport, '_colab', return_value=(1, 'HTTP 412: too many assignments')):
            self.assertEqual(colab_transport.Transport(cb.load_config()).colab_new('p3dc-1', 'L4')[0], 'limit')

    def test_small_backlog_one_instance(self):
        self.queue(2)
        manager = self.manager()
        for _ in range(3):
            self.tick(manager)
            self.fake.beat('p3dc-1', 'idle')
        self.assertEqual(self.starts(), ['new:p3dc-1:L4'])                      # ceil(2 / backlog_per_instance 2) = 1

    def test_no_backlog_no_instance(self):
        self.tick(self.manager())
        self.assertEqual(self.starts(), [])

    def test_cu_reserve(self):
        self.queue(1)
        self.fake.balance = 50.0
        manager = self.manager()
        status = self.tick(manager)
        self.assertEqual(self.starts(), [])
        self.assertIn('NO-START', [e['event'] for e in status['events']])
        self.fake.balance = 50.5
        self.clock.now += 200
        self.tick(manager)
        self.assertEqual(len(self.starts()), 1)

    def test_unknown_balance_starts_nothing(self):
        self.queue(1)
        self.fake.fail.add('colab_usage')
        self.tick(self.manager())
        self.assertEqual(self.starts(), [])

    def test_capacity_backoff(self):
        self.queue(1)
        self.fake.new_result = ('capacity', 'Service Unavailable')
        manager = self.manager()
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 1)
        self.assertIsNotNone(status['capacity_backoff_until'])
        self.assertEqual(self.fake.stopped, [])
        self.clock.now += 300
        self.tick(manager)
        self.assertEqual(len(self.starts()), 1)                                 # still backing off
        self.clock.now += 301
        self.fake.new_result = ('ok', 'READY')
        self.tick(manager)
        self.assertEqual(len(self.starts()), 2)
        saved = cm.Manager(self.root, self.config, self.fake, threads=False, clock=self.clock)   # the backoff survives a restart
        self.assertEqual((saved.backoff, saved.backoff_until), (manager.backoff, manager.backoff_until))

    def test_failed_start_stops_the_half_made_session(self):
        self.queue(1)
        self.fake.new_result = ('error', 'boom')
        self.tick(self.manager())
        self.assertEqual(self.fake.stopped, ['p3dc-1'])

    def test_idle_stop(self):
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'idle', since='2026-11-26T10:00:00Z', at='2026-11-26T10:04:00Z')
        self.tick(manager)
        self.assertEqual(self.fake.stopped, [])                                 # 240 s idle < idle_stop_s 300
        self.fake.beat('p3dc-1', 'idle', since='2026-11-26T10:00:00Z', at='2026-11-26T10:05:10Z')
        self.tick(manager)
        self.assertEqual(self.fake.stopped, ['p3dc-1'])
        self.tick(manager)
        self.assertNotIn('workers/p3dc-1.json', self.fake.files)                # its heartbeat file is cleaned up

    def test_idle_worker_with_pending_work_is_kept(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'idle', since='2026-11-26T10:00:00Z', at='2026-11-26T10:30:00Z')
        self.tick(manager)
        self.assertEqual(self.fake.stopped, [])
        self.assertEqual(self.starts(), [])                                     # and it counts as the one instance wanted

    def test_dead_worker_is_stopped_and_its_claim_requeued(self):
        (out, qid), = self.queue(1)
        manager = self.manager(max_instances=1, max_gone_requeues=1)
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'busy', qid)
        self.fake.claim(qid, 'p3dc-1')
        self.tick(manager)
        self.assertEqual(self.state(out), 'generating')
        self.clock.now += 599
        self.tick(manager)
        self.assertEqual(self.fake.stopped, [])
        self.clock.now += 2                                                     # the heartbeat has not changed for dead_after_s
        self.tick(manager)
        self.assertEqual(self.fake.stopped, ['p3dc-1'])
        self.tick(manager)
        self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual((state['state'], state.get('requeues') or 0, state['gone_requeues']), ('queued', 0, 1))   # lost runtime: own budget
        self.assertIn(f'queue/pending/{qid}/READY', self.fake.files)
        self.assertNotIn(f'queue/pending/{qid}/claim.json', self.fake.files)
        self.assertFalse([p for p in self.fake.files if p.startswith('queue/claimed/')])
        self.assertEqual(len(self.starts()), 1)                                 # a new runtime for the requeued module
        # the second worker dies too: the module fails instead of looping for ever (max_gone_requeues, 1 here)
        second = self.fake.sessions[-1]
        self.assertNotEqual(second, 'p3dc-1')                                   # the dead worker's name is not reused yet
        self.fake.claim(qid, second)
        self.fake.sessions.clear()
        for _ in range(3):
            self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual(state['state'], 'failed')
        self.assertIn('gone', state['error'])
        self.assertEqual(len(self.starts()), 2)                                 # nothing is started for a failed module

    def test_live_heartbeat_is_not_dead(self):
        (out, qid), = self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.claim(qid, 'p3dc-1')
        for minute in range(30):
            self.fake.beat('p3dc-1', 'busy', qid, at=f'2026-11-26T10:{minute:02d}:30Z')
            self.clock.now += 60
            self.tick(manager)
        self.assertEqual(self.fake.stopped, [])
        self.assertEqual(self.state(out), 'generating')

    def test_worker_that_gave_up_is_stopped(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'stopping', last_error='the build cache could not be fetched')
        status = self.tick(manager)
        self.assertEqual(self.fake.stopped, ['p3dc-1'])
        self.assertEqual(self.starts(), [])                                     # and no immediate restart loop
        self.assertIsNotNone(status['capacity_backoff_until'])

    def test_slots_count_in_the_scaling(self):
        self.queue(6)
        manager = self.manager(max_instances=8, worker_slots=3, start_parallel=8)
        self.tick(manager)
        self.assertEqual(len(self.starts()), 1)                                 # 6 modules = one runtime with 3 slots (2 rounds)
        env = heredocs(self.fake.scripts[0])['/content/p3dc/worker.env']
        self.assertIn('P3DC_SLOTS=3\n', env)
        self.assertIn('P3DC_MIN_VRAM_MB=8192\n', env)
        self.assertIn('P3DC_VM=p3dc-1\n', env)
        self.assertEqual(heredocs(self.fake.scripts[0])['/content/p3dc/worker_slots.sh'],
                         (HERE / 'remote' / cm.WORKER_SOURCE).read_text(encoding='utf-8'))
        self.fake.beat('p3dc-1', 'busy', version=manager.worker_version())
        self.queue_more(7)
        self.tick(manager)
        self.assertEqual(len(self.starts()), 3)                                 # 13 modules -> ceil(13 / 6) = 3

    def test_multi_slot_heartbeat(self):
        pairs = self.queue(3)
        qids = [qid for _, qid in pairs]
        manager = self.manager(max_instances=1, worker_slots=3)
        self.fake.sessions.append('p3dc-1')
        for qid in qids:
            self.fake.claim(qid, 'p3dc-1')
        slots = [{'slot': 1, 'state': 'generating', 'qid': qids[0], 'since': 'x'}, {'slot': 2, 'state': 'waiting_gpu', 'qid': qids[1], 'since': 'x'},
                 {'slot': 3, 'state': 'idle', 'qid': None, 'since': 'x'}]
        for minute in range(15):                                                # qids[2] is claimed but the worker never lists it
            self.fake.beat('p3dc-1', 'busy', qids[0], at=f'2026-11-26T10:{minute:02d}:30Z', qids=qids[:2], slots=slots, jobs_done=4,
                           version=manager.worker_version())
            self.clock.now += 60
            status = self.tick(manager)
        instance = status['instances'][0]
        self.assertEqual((instance['qid'], instance['qids'], instance['jobs_done'], instance['state']), (qids[0], sorted(qids[:2]), 4, 'busy'))
        self.assertEqual([s['state'] for s in instance['slots']], ['generating', 'waiting_gpu', 'idle'])
        self.assertEqual((instance['version'], instance['upgrading'], status['worker_slots']), (manager.worker_version(), False, 3))
        self.assertEqual([self.state(out) for out, _ in pairs[:2]], ['generating', 'generating'])   # held by slots 1 and 2: left alone
        self.assertEqual(self.state(pairs[2][0]), 'queued')                     # held by nobody for dead_after_s: back to pending
        self.assertIn(f'queue/pending/{qids[2]}/READY', self.fake.files)
        self.assertEqual(self.fake.stopped, [])

    def test_old_worker_is_upgraded_once(self):
        self.queue(1)
        manager = self.manager(max_instances=1)
        self.fake.sessions.append('p3dc-2')
        self.fake.beat('p3dc-2', 'busy', 'x__s42')                              # the one-job worker reports no version
        status = self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 1)
        files = heredocs(self.fake.scripts[-1])
        self.assertEqual(sorted(files), ['/content/p3dc/new/worker.env', '/content/p3dc/new/worker_slots.sh', '/content/p3dc/upgrade.sh',
                                         '/root/.config/rclone/rclone.conf'])
        self.assertIn('bash /content/p3dc/upgrade.sh', self.fake.scripts[-1])
        self.assertNotIn('nohup bash /content/p3dc/worker_slots.sh', self.fake.scripts[-1])       # upgrade.sh starts it after the handover
        self.assertTrue(status['instances'][0]['upgrading'])
        self.assertIn('UPGRADE', [e['event'] for e in status['events']])
        self.assertEqual(self.fake.stopped, [])                                 # the busy runtime is never stopped for it
        for minute in range(3):                                                 # (the old worker keeps beating while it finishes)
            self.fake.beat('p3dc-2', 'busy', 'x__s42', at=f'2026-11-26T10:{minute + 1:02d}:30Z')
            self.clock.now += 60
            self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 1)                # not pushed again while the old one finishes
        self.fake.beat('p3dc-2', 'busy', 'x__s42', at='2026-11-26T10:40:30Z')
        self.clock.now += 1800
        self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 2)                # still the old version after upgrade_retry_s
        self.fake.beat('p3dc-2', 'busy', 'x__s42', version=manager.worker_version(), at='2026-11-26T11:00:00Z')
        self.clock.now += 4000
        status = self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 2)
        self.assertFalse(status['instances'][0]['upgrading'])

    def test_upgrade_is_retried_when_the_push_fails_and_skips_bootstrapping_runtimes(self):
        manager = self.manager()
        self.fake.sessions += ['p3dc-1', 'p3dc-2']
        self.fake.beat('p3dc-1', 'bootstrap')                                   # not ready: nothing to hand over yet
        self.fake.beat('p3dc-2', 'idle')
        self.fake.ssh_result = (255, 'Already-active SSH session (HTTP 429)')
        self.tick(manager)
        self.assertEqual((self.fake.calls.count('ssh:p3dc-1'), self.fake.calls.count('ssh:p3dc-2')), (0, 1))
        self.fake.ssh_result = (0, 'P3DC_UPGRADE_STARTED')
        self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 2)
        self.tick(manager)
        self.assertEqual(self.fake.calls.count('ssh:p3dc-2'), 2)

    def test_worker_version_follows_the_script_and_the_slots(self):
        import hashlib as h
        text = (HERE / 'remote' / cm.WORKER_SOURCE).read_bytes()
        self.assertEqual(self.manager(worker_slots=3).worker_version(), h.sha256(text).hexdigest()[:12] + '-s3')
        self.assertNotEqual(self.manager(worker_slots=2).worker_version(), self.manager(worker_slots=3).worker_version())

    def test_other_sessions_are_never_touched(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions += ['manual-test', 'p3d_l4', 'p3dbuild-1']
        self.tick(manager)
        self.clock.now += 5000
        for _ in range(3):
            self.tick(manager)
        self.assertFalse([name for name in self.fake.stopped if not name.startswith('p3dc-')])
        with redirect_stdout(io.StringIO()):
            manager.stop_all()
        self.assertFalse([name for name in self.fake.stopped if not name.startswith('p3dc-')])
        self.assertEqual(sorted(self.fake.sessions), ['manual-test', 'p3d_l4', 'p3dbuild-1'])

    def test_transport_lists_only_prefixed_sessions(self):
        transport = colab_transport.Transport(cb.load_config())
        text = 'NAME        GPU  STATE\np3dc-1      L4   READY\nmanual-test T4   READY\nxp3dc-9     L4   READY\np3dc-12     L4   BUSY\n'
        with mock.patch.object(transport, '_colab', return_value=(0, text)):
            self.assertEqual(transport.colab_sessions(), ['p3dc-1', 'p3dc-12'])
        with mock.patch.object(transport, '_colab', return_value=(0, '[colab] No active sessions found on server.')):
            self.assertEqual(transport.colab_sessions(), [])
        with mock.patch.object(transport, '_colab', return_value=(0, 'Current balance: 594.20 compute units\nUsage rate: 2.33/hr\n')):
            self.assertEqual(transport.colab_usage(), {'balance': 594.2, 'rate': 2.33})
        with mock.patch.object(transport, '_colab', return_value=(1, 'Error: Service Unavailable')):
            self.assertEqual(transport.colab_new('p3dc-1', 'L4')[0], 'capacity')
        with mock.patch.object(transport, '_colab', return_value=(0, 'Session p3dc-1 READY')):
            self.assertEqual(transport.colab_new('p3dc-1', 'L4')[0], 'ok')
        with mock.patch.object(transport, '_colab', return_value=(1, 'H100 not eligible')):
            self.assertEqual(transport.colab_new('p3dc-1', 'H100')[0], 'error')

    def test_single_instance_lock(self):
        path = self.root / '.codex_jobs/_batch/colab_manager.lock'
        first, second = cm.InstanceLock(path), cm.InstanceLock(path)
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        self.assertEqual(second.holder(), str(os.getpid()))
        first.release()
        self.assertEqual(second.holder(), '')
        self.assertTrue(second.acquire())
        second.release()


class GpuFallbackTest(Base):
    """config `gpus` (L4, A100, G4, T4 in order of preference): refusals back off per GPU type, per-GPU CU/h in the hourly budget,
    a rate measured at an allocation, per-GPU slots and gpu_stats."""
    queue, starts, queue_more = ScalingTest.queue, ScalingTest.starts, ScalingTest.queue_more

    def multi(self, **config):
        config.setdefault('gpus', ['L4', 'A100', 'G4', 'T4'])
        config.setdefault('start_parallel_per_gpu', 1)
        return self.manager(**config)

    def env(self, index=-1, path='/content/p3dc/worker.env'):
        return heredocs(self.fake.scripts[index])[path]

    def gpu_beat(self, name, state, gpu, manager, **more):
        self.fake.beat(name, state, gpu=gpu, version=manager.worker_version(gpu), **more)

    def test_fallback_order_and_per_gpu_backoff(self):
        self.queue(20)
        manager = self.multi(max_instances=6)
        self.fake.new_by_gpu = {'L4': ('limit', 'Allocation refused (precondition failed)')}
        status = self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:L4', 'new:p3dc-1:A100'])  # the L4 limit does not stop the A100
        self.assertIn('P3DC_GPU=A100\n', self.env())
        self.assertEqual(list(status['gpu_backoff']), ['L4'])
        self.assertIsNone(status['capacity_backoff_until'])                    # another type can still be asked for
        self.assertIn('LIMIT', [e['event'] for e in status['events']])
        self.gpu_beat('p3dc-1', 'busy', 'A100', manager)
        self.fake.new_by_gpu.update(A100=('limit', 'precondition failed'), G4=('capacity', 'Service Unavailable'))
        status = self.tick(manager)
        self.assertEqual(self.starts()[2:], ['new:p3dc-2:A100', 'new:p3dc-2:G4', 'new:p3dc-2:T4'])
        self.assertEqual(sorted(status['gpu_backoff']), ['A100', 'G4', 'L4'])
        self.assertEqual(self.fake.stopped, [])                                 # what runs is kept
        self.gpu_beat('p3dc-2', 'bootstrap', 'T4', manager)
        status = self.tick(manager)
        self.assertEqual(self.starts()[-1], 'new:p3dc-3:T4')                    # the T4 runs: one more of it (the others back off)
        self.gpu_beat('p3dc-3', 'bootstrap', 'T4', manager)
        status = self.tick(manager)
        self.assertEqual(self.starts()[-2:], ['new:p3dc-4:T4', 'new:p3dc-5:T4'])  # two T4s run: up to two more at once
        self.assertEqual({i['name']: (i['gpu'], i['cu_per_hour']) for i in status['instances']},
                         {'p3dc-1': ('A100', 8.16), 'p3dc-2': ('T4', 1.24), 'p3dc-3': ('T4', 1.24)})   # (the sessions listed at the loop's start)
        self.clock.now += 601                                                   # every backoff is over: the L4 is tried first again
        self.fake.new_by_gpu = {}
        self.gpu_beat('p3dc-1', 'busy', 'A100', manager, at='2026-11-26T10:10:30Z')
        for name in ('p3dc-2', 'p3dc-3', 'p3dc-4', 'p3dc-5'):
            self.gpu_beat(name, 'busy', 'T4', manager, at='2026-11-26T10:10:30Z')
        self.tick(manager)
        self.assertEqual(self.starts()[-1], 'new:p3dc-6:L4')
        self.assertEqual(len(self.starts()), 9)                                 # max_instances 6

    def test_every_type_refused_backs_off_everything(self):
        self.queue(4)
        manager = self.multi()
        self.fake.new_result = ('capacity', 'Service Unavailable')
        status = self.tick(manager)
        self.assertEqual([c.split(':')[2] for c in self.starts()], ['L4', 'A100', 'G4', 'T4'])
        self.assertIsNotNone(status['capacity_backoff_until'])
        self.tick(manager)
        self.assertEqual(len(self.starts()), 4)                                 # nothing during the backoff
        saved = cm.Manager(self.root, dict(self.config, gpus=['L4', 'A100', 'G4', 'T4']), self.fake, threads=False, clock=self.clock)
        self.assertEqual(saved.backoff, manager.backoff)                        # per type, across a restart

    def test_hourly_budget_uses_each_gpus_rate(self):
        self.queue(20)
        manager = self.multi(gpus=['A100', 'T4'], max_instances=8, max_cu_per_hour=10, start_parallel_per_gpu=8)
        self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:A100', 'new:p3dc-2:T4'])  # 8.16 + 8.16 > 10; + 1.24 fits, + 1.24 more does not
        self.gpu_beat('p3dc-1', 'busy', 'A100', manager)
        self.gpu_beat('p3dc-2', 'busy', 'T4', manager)
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 2)
        self.assertTrue([e for e in status['events'] if e['event'] == 'NO-START' and 'A100/T4' in e['detail']], status['events'])

    def test_unknown_rate_is_measured_at_the_allocation(self):
        self.queue(4)
        manager = self.multi(gpus=['G4'])
        self.fake.rate_by_gpu = {'G4': 5.5}
        self.assertEqual(manager.cu_per_hour('G4'), 10.0)                       # unknown_cu_per_hour until measured
        status = self.tick(manager)
        self.assertEqual(manager.measured, {'G4': 5.5})
        self.assertIn('RATE', [e['event'] for e in status['events']])
        self.assertEqual((manager.cu_per_hour('G4'), status['gpu_stats']['G4']['cu_per_hour_measured']), (5.5, 5.5))
        saved = cm.Manager(self.root, dict(self.config, gpus=['G4']), self.fake, threads=False, clock=self.clock)
        self.assertEqual(saved.measured, {'G4': 5.5})
        self.fake.calls.clear()
        with redirect_stdout(io.StringIO()):
            manager.start_task('p3dc-9', 'G4')
        self.assertEqual(self.fake.calls.count('colab_usage'), 0)               # measured once per type, not at every start

    def test_gpu_stats_from_heartbeats(self):
        self.queue(2)
        manager = self.multi()
        manager.instances['p3dc-1'] = {'started_at': self.clock.now, 'gpu': 'A100'}
        self.fake.sessions.append('p3dc-1')
        version = manager.worker_version('A100')
        rows = [('10:00:00', 0, version), ('10:05:00', 3, version), ('10:10:00', 5, version),
                ('10:12:00', 1, 'other')]                                       # a new worker: its counter restarts, nothing is added
        for at, done, ver in rows:
            self.fake.beat('p3dc-1', 'busy', since='2026-11-26T10:00:00Z', at=f'2026-11-26T{at}Z', jobs_done=done, gpu='A100', version=ver)
            self.clock.now += 120
            status = self.tick(manager)
        stats = status['gpu_stats']['A100']
        self.assertEqual((stats['modules'], stats['busy_s'], stats['seconds_per_module']), (5, 600, 120.0))
        self.assertAlmostEqual(stats['cu_per_module'], 8.16 * 120 / 3600, places=3)
        self.assertEqual(status['instances'][0]['gpu'], 'A100')

    def test_slots_per_gpu(self):
        self.queue(12)                                                          # 12 modules = 6 slots wanted
        manager = self.multi(worker_slots='auto', max_instances=8, start_parallel_per_gpu=8)
        self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:L4', 'new:p3dc-2:L4'])    # an L4 counts as 3 slots until it says otherwise
        env = self.env()
        for line in ('P3DC_SLOTS=auto', 'P3DC_GPU=L4', 'P3DC_SLOT_VRAM_MB=6500', 'P3DC_SLOT_HEADROOM_MB=2000', 'P3DC_MAX_SLOTS=8'):
            self.assertIn(line + '\n', env)
        self.assertTrue(manager.worker_version('L4').endswith('-sauto'))
        self.assertTrue(manager.worker_version('T4').endswith('-s1'))          # the T4 profile forces one slot
        self.assertEqual((manager.expected_slots('A100'), manager.expected_slots('T4')), (5, 1))
        slots = [{'slot': 1, 'state': 'generating', 'qid': None, 'since': 'x'}, {'slot': 2, 'state': 'idle', 'qid': None, 'since': 'x'}]
        self.gpu_beat('p3dc-1', 'busy', 'L4', manager, slots=slots, vram_mb=23034)
        self.fake.beat('p3dc-2', 'bootstrap')
        status = self.tick(manager)
        self.assertEqual(self.starts()[-1], 'new:p3dc-3:L4')                    # 2 (its heartbeat) + 3 (expected) < 6
        self.assertEqual(status['instances'][0]['vram_mb'], 23034)

    def test_upgrade_keeps_the_runtimes_gpu(self):
        self.queue(1)
        manager = self.multi()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'idle', gpu='T4', at='2026-11-26T10:00:40Z')    # the one-job worker on a T4
        self.tick(manager)
        env = self.env(path='/content/p3dc/new/worker.env')
        self.assertIn('P3DC_GPU=T4\n', env)
        self.assertIn('P3DC_SLOTS=1\n', env)
        self.assertEqual(self.starts(), [])                                     # the idle runtime takes the one module

    def test_state_file_of_the_one_gpu_manager(self):
        cb.write_json(self.root / '.codex_jobs/_batch/colab_manager_state.json',
                      {'capacity_backoff_until': self.clock.now + 300, 'instances': {'p3dc-2': {'started_at': 1, 'gpu': 'L4'}}})
        manager = self.multi()
        self.assertEqual(manager.backoff, {'L4': self.clock.now + 300})         # it was the L4's limit
        self.assertEqual((manager.blocked_until(), manager.gpu_of('p3dc-2')), (0, 'L4'))
        self.assertEqual(self.manager().blocked_until(), self.clock.now + 300)  # with only the L4 configured it still blocks


class KeepaliveTest(Base):
    """Colab reclaims a runtime whose kernel is idle (~21 min with workers driven over ssh only): the manager keeps a cell
    running in each runtime's kernel and requeues the claims of a runtime that ended on their own budget."""
    queue = ScalingTest.queue

    def execs(self, name):
        return [code for vm, code in self.fake.execs if vm == name]

    def test_keepalive_cell_is_started_with_the_worker(self):
        self.queue(1)
        status = self.tick(self.manager())
        self.assertEqual(self.execs('p3dc-1'), [cm.KEEPALIVE])
        self.assertIn('while True', cm.KEEPALIVE)
        self.assertIn('KEEPALIVE', [e['event'] for e in status['events']])
        self.assertLess(self.fake.calls.index('ssh:p3dc-1'), self.fake.calls.index('exec:p3dc-1'))   # after the worker launch

    def test_keepalive_is_sent_again_only_when_the_kernel_is_not_busy(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')                                    # a runtime from before (no keepalive yet)
        self.fake.beat('p3dc-1', 'busy', at='2026-11-26T10:00:30Z', version=manager.worker_version())
        self.tick(manager)
        self.assertEqual(len(self.execs('p3dc-1')), 1)
        for minute in range(1, 8):                                              # the kernel stays busy: nothing more
            self.fake.beat('p3dc-1', 'busy', at=f'2026-11-26T10:{minute:02d}:30Z', kernel='busy', version=manager.worker_version())
            self.clock.now += 60
            status = self.tick(manager)
        self.assertEqual(len(self.execs('p3dc-1')), 1)
        self.assertEqual((status['instances'][0]['kernel'], status['instances'][0]['keepalive_ok']), ('busy', True))
        self.fake.beat('p3dc-1', 'busy', at='2026-11-26T10:09:30Z', kernel='none', version=manager.worker_version())   # kernel restarted
        self.clock.now += 60
        self.tick(manager)
        self.assertEqual(len(self.execs('p3dc-1')), 2)
        self.tick(manager)                                                      # the same heartbeat again: not resent at once
        self.assertEqual(len(self.execs('p3dc-1')), 2)

    def test_one_runtime_per_gpu_type(self):
        """Colab refuses a second runtime of a GPU type that runs (DESIGN.md "Account limits"): the manager goes on to the next
        type instead of asking again."""
        self.queue(8)
        manager = self.manager(max_runtimes_per_gpu=1, gpus=['L4', 'T4'], max_instances=4, start_parallel_per_gpu=4)
        self.tick(manager)
        self.assertEqual([c for c in self.fake.calls if c.startswith('new:')], ['new:p3dc-1:L4', 'new:p3dc-2:T4'])

    def test_restarted_manager_adopts_a_running_keepalive(self):
        """A second cell behind the running one ended the runtime ~20 min later (2026-11-26, after every manager restart):
        an adopted runtime whose heartbeat says the kernel is busy gets no new cell."""
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'busy', at='2026-11-26T10:00:30Z', kernel='busy', version=manager.worker_version())
        for _ in range(10):
            self.clock.now += 60
            self.tick(manager)
        self.assertEqual(self.execs('p3dc-1'), [])
        self.assertTrue(manager.keepalive['p3dc-1']['ok'])

    def test_adopted_runtime_waits_for_its_first_heartbeat(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')                                    # no heartbeat readable yet
        self.tick(manager)
        self.assertEqual(self.execs('p3dc-1'), [])
        self.fake.beat('p3dc-1', 'busy', at='2026-11-26T10:00:30Z', kernel='busy', version=manager.worker_version())
        self.clock.now += 60
        self.tick(manager)
        self.assertEqual(self.execs('p3dc-1'), [])

    def test_runtimes_are_touched_every_interval(self):
        """Colab ends a GPU runtime ~22 min after the last new connection (ssh / exec): a short ssh every touch_interval_s."""
        self.queue(1)
        manager = self.manager(touch_interval_s=600)
        self.fake.sessions.append('p3dc-1')
        minute = [0]

        def beat():
            minute[0] += 1
            self.fake.beat('p3dc-1', 'busy', at=f'2026-11-26T10:{minute[0]:02d}:30Z', kernel='busy', version=manager.worker_version())

        touches = lambda: [c for c, sc in zip(self.fake.ssh_calls(), self.fake.ssh_texts()) if c == 'p3dc-1' and sc.strip() == 'true']  # noqa: E731
        beat()
        status = self.tick(manager)
        self.assertEqual(len(touches()), 1)                                    # adopted: touched at once
        status = self.tick(manager)
        self.assertEqual(status['instances'][0]['touch_ok'], True)
        self.assertIsNotNone(status['instances'][0]['touched_at'])
        self.assertIn('TOUCH', [e['event'] for e in status['events']])
        for _ in range(9):
            self.clock.now += 60
            beat()
            self.tick(manager)
        self.assertEqual(len(touches()), 1)
        self.clock.now += 60
        beat()
        self.tick(manager)
        self.assertEqual(len(touches()), 2)                                    # 10 min later

    def test_failed_keepalive_is_retried(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions.append('p3dc-1')
        self.fake.exec_result = (1, 'Connection was lost')
        for minute in range(7):                                                 # an older worker: no `kernel` in its heartbeat
            self.fake.beat('p3dc-1', 'busy', at=f'2026-11-26T10:{minute:02d}:30Z', version=manager.worker_version())
            self.clock.now += 60
            status = self.tick(manager)
        self.assertEqual(len(self.execs('p3dc-1')), 2)                          # at once, then after keepalive_retry_s (300)
        self.assertEqual([e['event'] for e in status['events']].count('KEEPALIVE-FAILED'), 1)      # reported once
        self.fake.exec_result = (1, 'P3DC_KEEPALIVE started')
        for minute in range(7, 20):
            self.fake.beat('p3dc-1', 'busy', at=f'2026-11-26T10:{minute:02d}:30Z', version=manager.worker_version())
            self.clock.now += 60
            self.tick(manager)
        self.assertEqual(len(self.execs('p3dc-1')), 3)                          # it worked: not sent again

    def test_tunnel_keepalive_ping(self):
        self.queue(1)
        manager = self.manager()
        self.fake.sessions += ['p3dc-1', 'manual-test']
        for minute in range(10):
            self.fake.beat('p3dc-1', 'busy', at=f'2026-11-26T10:{minute:02d}:30Z', kernel='busy', version=manager.worker_version())
            self.clock.now += 60
            status = self.tick(manager)
        self.assertEqual(self.fake.pings, [['p3dc-1'], ['p3dc-1'], ['p3dc-1']])   # at once, then every keepalive_ping_s (240)
        self.assertEqual({i['name']: i['ping'] for i in status['instances']}['p3dc-1'], 'ok')
        self.fake.fail.add('colab_keepalive')
        self.clock.now += 300
        status = self.tick(manager)
        self.assertIn('PING-FAILED', [e['event'] for e in status['events']])   # reported, never fatal

    def test_lost_runtime_has_its_own_requeue_budget(self):
        (out, qid), = self.queue(1)
        manager = self.manager(max_instances=0)                                 # (no new runtimes in this test)
        for round_ in range(5):
            vm = f'p3dc-{round_ + 1}'
            self.fake.claim(qid, vm)
            for _ in range(3):
                self.tick(manager)
            state = cb.read_state(out)
            self.assertEqual((state['state'], state.get('gone_requeues')), ('queued', round_ + 1), round_)
        self.fake.claim(qid, 'p3dc-9')
        for _ in range(3):
            self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual(state['state'], 'failed')                              # after max_gone_requeues (5)
        self.assertIn('is gone (after 5 requeue(s))', state['error'])


class SplitTest(Base):
    """The GPU/CPU split: GPU runtimes hand post dumps to queue/post, CPU runtimes (CPU-HM) post-process them (DESIGN.md)."""
    queue, starts = ScalingTest.queue, ScalingTest.starts

    def split(self, **config):
        config.setdefault('post_split', True)
        config.setdefault('cpu_types', ['CPU-HM'])
        config.setdefault('start_parallel_per_cpu', 3)
        return self.manager(**config)

    def dump(self, qid, vm='p3dc-1'):
        """What a generation slot does with a split job: post/<qid>/{post.dump.zst, job.json, gpu.json, READY}, claim removed."""
        for name in ('post.dump.zst', 'job.json', 'gpu.json', 'READY'):
            self.fake.files[f'queue/post/{qid}/{name}'] = b'x'
        self.fake.delete_dir(f'queue/claimed/{qid}')

    def post_claim(self, qid, vm):
        self.fake.move(f'queue/post/{qid}', f'queue/posting/{qid}')
        self.fake.files[f'queue/posting/{qid}/claim.json'] = json.dumps({'vm': vm, 'gpu': 'CPU-HM', 'slot': 1, 'at': 'x'}).encode()

    def test_remote_listing_with_post_folders(self):
        rows = [{'path': p} for p in ('queue/post/a__s42/READY', 'queue/post/b__s42/gpu.json', 'queue/posting/c__s42/claim.json',
                                      'queue/post/_HELP')]
        remote = cm.Remote(rows)
        self.assertEqual((remote.post_ready(), set(remote.posting), remote.help), ({'a__s42'}, {'c__s42'}, True))
        self.assertEqual(remote.everything(), {'a__s42', 'b__s42', 'c__s42'})

    def test_post_stage_is_generating_and_never_lost(self):
        (out, qid), = self.queue(1)
        manager = self.split(max_instances=0)
        self.fake.claim(qid, 'p3dc-1')
        self.dump(qid)
        for _ in range(4):                                                      # (MISSING_TICKS would re-upload a lost module)
            self.tick(manager)
        self.assertEqual(self.state(out), 'generating')
        self.assertNotIn(f'queue/pending/{qid}/READY', self.fake.files)
        self.post_claim(qid, 'p3dc-2')
        self.tick(manager)
        self.assertEqual(self.state(out), 'generating')
        self.fake.finish(qid, 'p3dc-1', glb_bytes())
        self.fake.delete_dir(f'queue/posting/{qid}')
        self.tick(manager)
        self.assertIn(self.state(out), ('generated', 'downloaded'))            # done/ exactly as a whole run writes it

    def test_post_claim_of_a_lost_runtime_goes_back_to_post(self):
        (out, qid), = self.queue(1)
        manager = self.split(max_instances=0, max_cpu_instances=0)
        self.fake.claim(qid, 'p3dc-1')
        self.dump(qid)
        self.post_claim(qid, 'p3dc-7')                                          # p3dc-7 is not a live session
        for _ in range(3):
            self.tick(manager)
        state = cb.read_state(out)
        self.assertEqual((state['state'], state['gone_requeues']), ('generating', 1))
        self.assertIn(f'queue/post/{qid}/READY', self.fake.files)               # the generation is kept: only the post stage again
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/posting/{qid}/')])
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/pending/{qid}/')])

    def test_claim_left_behind_by_a_finished_generation_is_removed(self):
        (out, qid), = self.queue(1)
        manager = self.split(max_instances=0, max_cpu_instances=0)
        self.fake.claim(qid, 'p3dc-7')
        for name in ('post.dump.zst', 'job.json', 'gpu.json', 'READY'):        # the dump arrived, the claim purge did not
            self.fake.files[f'queue/post/{qid}/{name}'] = b'x'
        for _ in range(3):
            self.tick(manager)
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/claimed/{qid}/')])
        self.assertIn(f'queue/post/{qid}/READY', self.fake.files)
        self.assertFalse([p for p in self.fake.files if p.startswith(f'queue/pending/{qid}/')])
        self.assertEqual(cb.read_state(out).get('gone_requeues'), None)

    def test_cpu_runtimes_follow_the_post_backlog(self):
        pairs = self.queue(6)
        manager = self.split(max_instances=0)                                   # (no GPU runtimes in this test)
        for _, qid in pairs:
            self.dump(qid)
        status = self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:CPU-HM'])                 # 6 / post_backlog_per_slot 2 = 3 slots; a CPU-HM has 7
        env = heredocs(self.fake.scripts[0])['/content/p3dc/worker.env']
        for line in ('P3DC_ROLE=post', 'P3DC_SPLIT=1', 'P3DC_SLOTS=0', 'P3DC_POST_SLOTS=auto', 'P3DC_GPU=CPU-HM',
                     'P3DC_POST_CACHE=fake:root/cache/pixal3d_post_cpu.tgz'):
            self.assertIn(line + '\n', env)
        self.assertTrue(manager.worker_version('CPU-HM').endswith('-s0-post-split'))
        self.assertTrue(manager.worker_version('L4').endswith('-split'))
        self.assertEqual(status['post_backlog'], {'post': 6, 'posting': 0})
        self.assertNotIn('queue/post/_HELP', self.fake.files)                   # local first: no help marker any more
        for line in ('P3DC_LOCAL_POST_SLOTS=auto', 'P3DC_LOCAL_QUEUE_MAX=1', 'P3DC_SHARED_POST=1', 'P3DC_TWO_LANES_MB=40000'):
            self.assertIn(line + '\n', env)
        slots = [{'slot': i, 'kind': 'post', 'state': 'posting' if i == 1 else 'idle', 'qid': pairs[0][1] if i == 1 else None,
                  'since': 'x'} for i in range(1, 8)]                           # it decided 7 post slots
        self.fake.beat('p3dc-1', 'busy', gpu='CPU-HM', role='post', version=manager.worker_version('CPU-HM'), slots=slots, kernel='busy')
        self.queue_more = ScalingTest.queue_more.__get__(self)
        more = self.queue_more(16)                                              # GPU work waits too: the CPU runtime suffices
        status = self.tick(manager)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual({(i['name'], i['gpu'], i['kind']) for i in status['instances']}, {('p3dc-1', 'CPU-HM', 'cpu')})
        for _, qid in more:                                                     # 22 post items = 11 slots wanted: a second CPU runtime
            self.dump(qid)
        status = self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-1:CPU-HM', 'new:p3dc-2:CPU-HM'])

    def test_gpu_capacity_counts_only_generation_slots(self):
        self.queue(8)                                                           # 8 modules = 4 slots wanted
        manager = self.split(max_instances=4, worker_slots=2, start_parallel_per_gpu=4, max_cpu_instances=0)
        self.fake.sessions.append('p3dc-1')
        slots = [{'slot': 1, 'kind': 'gpu', 'state': 'generating'}, {'slot': 2, 'kind': 'gpu', 'state': 'idle'},
                 {'slot': 3, 'kind': 'local', 'state': 'idle'}]
        self.fake.beat('p3dc-1', 'busy', version=manager.worker_version('L4'), slots=slots, kernel='busy')
        self.tick(manager)
        self.assertEqual(self.starts(), ['new:p3dc-2:L4'])                      # 2 generation slots + 2 expected = 4 (local post: not)

    def test_gpu_stats_split_post_local_and_spilled(self):
        manager = self.split(max_instances=0, max_cpu_instances=0, gpus=['L4', 'T4'])
        results = {'l1': {'gpu': 'L4', 'split': True, 'gpu_seconds': 100, 'post_seconds': 240, 'post_where': 'local', 'post_gpu': 'L4'},
                   'l2': {'gpu': 'L4', 'split': True, 'gpu_seconds': 110, 'post_seconds': 260, 'post_where': 'local', 'post_gpu': 'L4'},
                   't1': {'gpu': 'T4', 'split': True, 'gpu_seconds': 400, 'post_seconds': 300, 'post_where': 'spilled', 'post_gpu': 'CPU-HM'},
                   'w1': {'gpu': 'T4', 'seconds': 600}}
        for qid, result in results.items():
            self.fake.files[f'queue/done/{qid}/result.json'] = json.dumps(result).encode()
            self.fake.files[f'queue/done/{qid}/DONE'] = b'x'
        self.tick(manager)
        self.tick(manager)                                                      # counted once, however many ticks
        manager.stats = {'L4': {'modules': 2, 'busy_s': 220}, 'T4': {'modules': 2, 'busy_s': 1000},
                         'CPU-HM': {'modules': 4, 'busy_s': 3600}}              # CPU-HM: 0.26 CU / 4 posts = 0.065 CU per post
        stats = manager.gpu_stats()
        l4, t4 = stats['L4'], stats['T4']
        self.assertEqual((l4['results'], l4['gpu_lane_s'], l4['post_local_s'], l4['post_local_n'], l4['post_cpu_n']), (2, 105, 250, 2, 0))
        self.assertAlmostEqual(l4['cu_per_module_total'], l4['cu_per_module'], places=3)   # nothing spilled: no CPU share
        self.assertEqual((t4['gpu_lane_s'], t4['post_cpu_s'], t4['post_cpu_n'], t4['whole_s']), (400, 300, 1, 600))
        self.assertEqual(stats['CPU-HM']['cu_per_post'], 0.065)
        self.assertAlmostEqual(t4['cu_per_module_total'], round(1.24 * 500 / 3600 + 1.0 * 0.065, 3), places=3)
        self.assertEqual(manager.mstats['L4']['results'], 2)

    def test_idle_cpu_runtime_is_stopped_only_without_post_work(self):
        (out, qid), = self.queue(1)
        manager = self.split(max_instances=0)
        self.fake.sessions.append('p3dc-3')
        manager.instances['p3dc-3'] = {'started_at': self.clock.now, 'gpu': 'CPU-HM'}
        self.fake.beat('p3dc-3', 'idle', since='2026-11-26T10:00:00Z', at='2026-11-26T10:30:00Z', gpu='CPU-HM', kernel='busy')
        self.dump(qid)
        self.tick(manager)
        self.assertEqual(self.fake.stopped, [])                                 # post work waits: kept (pending GPU work does not count)
        self.fake.delete_dir(f'queue/post/{qid}')
        self.tick(manager)
        self.assertEqual(self.fake.stopped, ['p3dc-3'])

    def test_cpu_shapes_on_the_colab_cli(self):
        transport = colab_transport.Transport(cb.load_config())
        with mock.patch.object(transport, '_colab', return_value=(0, 'Session p3dc-1 READY')) as call:
            transport.colab_new('p3dc-1', 'CPU-HM')
            transport.colab_new('p3dc-2', 'CPU')
            transport.colab_new('p3dc-3', 'A100')
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         [['new', '-s', 'p3dc-1', '--high-mem'], ['new', '-s', 'p3dc-2'], ['new', '-s', 'p3dc-3', '--gpu', 'A100']])

    def test_split_off_changes_nothing(self):
        self.queue(4)
        manager = self.manager()
        self.tick(manager)
        env = heredocs(self.fake.scripts[0])['/content/p3dc/worker.env']
        self.assertNotIn('P3DC_ROLE', env)
        self.assertEqual(manager.cpu_types(), [])
        self.assertFalse(manager.worker_version().endswith('-split'))


# --------------------------------------------------------------------------- manager: gating and submit ahead

class GateTest(Base):
    def batch(self, name, data):
        path = self.root / '.codex_jobs' / '_batch' / name
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        return path

    def test_convert_hold_stops_submissions_starts_and_downloads(self):
        out, qid = self.submit(upload=False)
        out2, qid2 = self.submit(module='right_gauntlet_boot')
        self.fake.sessions.append('p3dc-9')
        self.fake.beat('p3dc-9', 'busy', qid2)
        self.fake.claim(qid2, 'p3dc-9')
        self.fake.finish(qid2, 'p3dc-9', glb_bytes())
        self.fake.sessions.remove('p3dc-9')
        hold = self.batch('CONVERT_HOLD', {'reason': 'supervisor restarting'})
        manager = self.manager()
        status = self.tick(manager)
        self.assertEqual((status['mode'], status['paused_reason']), ('paused', 'CONVERT_HOLD: supervisor restarting'))
        self.assertEqual(self.state(out), 'staged')                             # no upload
        self.assertEqual(self.state(out2), 'generated')                         # sync still runs, the download waits
        self.assertEqual(self.fake.calls.count('download'), 0)
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])
        self.assertIn('queue/pending/_PAUSE', self.fake.files)                  # the workers claim nothing new
        hold.unlink()
        status = self.tick(manager)
        self.assertNotIn('queue/pending/_PAUSE', self.fake.files)
        self.assertEqual(self.state(out), 'queued')
        self.assertEqual(self.state(out2), 'downloaded')
        self.assertEqual(status['paused_reason'], None)
        self.tick(manager)
        self.assertTrue([c for c in self.fake.calls if c.startswith('new:')])

    def test_idle_worker_is_stopped_while_paused_even_with_pending_work(self):
        self.submit()
        self.batch('CONVERT_HOLD', {})
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'idle', since='2026-11-26T10:00:00Z', at='2026-11-26T10:06:00Z')
        self.tick(self.manager())
        self.assertEqual(self.fake.stopped, ['p3dc-1'])

    def test_manual_pause_modes_block(self):
        for mode in ('pause-conversions', 'pause'):
            path = self.batch('supervisor_mode.json', {'mode': mode, 'since': '2026-11-26T10:00:00'})
            self.assertIn('manual pause', cm.gate(self.root) or '', mode)
            path.unlink()
        for mode in ('views-run', 'run', 'auto'):
            path = self.batch('supervisor_mode.json', {'mode': mode})
            self.assertIsNone(cm.gate(self.root), mode)
            path.unlink()
        self.batch('supervisor_mode.json', b'not json')
        self.assertIsNotNone(cm.gate(self.root))                                # unreadable: nothing says conversions may run

    def test_user_active_pause_does_not_block(self):
        self.batch('supervisor_mode.json', {'mode': 'views-run'})
        pause = json.dumps({'since': '2026-11-26T10:00:00', 'reason': 'user active (views keep running)', 'scope': ['conversions']}).encode()
        self.batch('PAUSE', pause)
        self.batch('supervisor_pause.json', {'since': '2026-11-26T10:00:00', 'reason': 'user active (views keep running)',
                                             'scope': ['conversions'], 'pid': 1, 'mirror': hashlib.sha256(pause).hexdigest()})
        self.assertIsNone(cm.gate(self.root))
        out, qid = self.submit(upload=False)
        manager = self.manager()
        self.tick(manager)
        self.assertEqual(self.state(out), 'queued')
        self.tick(manager)
        self.assertTrue([c for c in self.fake.calls if c.startswith('new:')])   # Colab does not load this PC's GPU

    def test_manual_pause_file_blocks(self):
        self.batch('PAUSE', {'since': 'x', 'reason': 'maintenance', 'scope': ['conversions', 'views']})
        self.assertIn('maintenance', cm.gate(self.root))
        out, qid = self.submit()
        self.tick(self.manager())
        self.assertFalse([c for c in self.fake.calls if c.startswith('new:')])

    def test_fallback_gate_without_the_app_module(self):
        self.batch('PAUSE', {'reason': 'user active', 'scope': ['conversions', 'views']})
        self.assertIsNone(cm._fallback_manual_pause(self.root))
        self.batch('PAUSE', {'reason': 'manual pause', 'scope': ['conversions']})
        self.assertEqual(cm._fallback_manual_pause(self.root), 'manual pause')
        self.batch('PAUSE', {'reason': 'manual pause', 'scope': ['views']})
        self.assertIsNone(cm._fallback_manual_pause(self.root))
        self.batch('supervisor_mode.json', {'mode': 'pause'})
        self.assertEqual(cm._fallback_manual_pause(self.root), 'mode pause')


class SubmitAheadTest(Base):
    def setUp(self):
        super().setUp()
        self.job(modules=('body_armor', 'right_gauntlet_boot'))
        self.job(name='setB--job7', modules=('outfit',), stage='multiview_ready')
        self.job(name='unlisted--job2', modules=('outfit',))
        (self.root / '.codex_jobs/_batch/convert_sets.txt').write_text('setA\nsetB\n')
        (self.root / '.codex_jobs/_app').mkdir()
        self.setting('pixal3d_colab')

    def setting(self, value):
        (self.root / '.codex_jobs/_app/settings.json').write_text(json.dumps({'tripo': value} if value else {}))

    def test_submits_listed_jobs_in_colab_mode(self):
        manager = self.manager(max_instances=0)
        status = self.tick(manager)
        self.assertEqual(self.state(self.out()), 'queued')
        self.assertEqual(self.state(self.out(module='right_gauntlet_boot')), 'queued')
        self.assertEqual(self.state(self.out('setB--job7', module='outfit')), 'queued')
        self.assertFalse(self.out('unlisted--job2', module='outfit').exists())  # not in the convert list
        self.assertEqual(status['backlog']['queued'], 3)
        self.assertEqual(status['setting'], 'pixal3d_colab')
        self.assertFalse(list((self.root / 'models').rglob('*.lock')))          # module locks are released
        before = dict(self.fake.files)
        self.tick(manager)                                                      # nothing is submitted twice
        self.assertEqual(sorted(before), sorted(self.fake.files))

    def test_not_in_another_mode_but_sync_and_downloads_run(self):
        out, qid = self.submit()
        self.fake.sessions.append('p3dc-1')
        self.fake.beat('p3dc-1', 'busy', qid)
        self.fake.claim(qid, 'p3dc-1')
        self.fake.finish(qid, 'p3dc-1', glb_bytes())
        for value in ('pixal3d', 'auto', 'off', None):
            self.setting(value)
            manager = self.manager()
            self.tick(manager)
            self.assertFalse(self.out(module='right_gauntlet_boot').exists(), value)
            self.assertFalse(self.out('setB--job7', module='outfit').exists(), value)
        self.assertEqual(self.state(out), 'downloaded')

    def test_not_while_paused(self):
        (self.root / '.codex_jobs/_batch/CONVERT_HOLD').write_text('{}')
        self.tick(self.manager())
        self.assertFalse(self.out().exists())

    def test_excluded_and_failed_jobs_are_skipped(self):
        (self.root / '.codex_jobs/_batch/convert_sets.txt').write_text('setA\nsetB\n!setB\n')
        locks = self.root / '.codex_jobs/_batch/convert_locks'
        locks.mkdir()
        (locks / 'setA--job1.fails').write_text('3')
        self.tick(self.manager(max_instances=0))
        self.assertFalse(self.out().exists())
        self.assertFalse(self.out('setB--job7', module='outfit').exists())

    def test_converted_and_submitted_modules_are_skipped(self):
        done = self.out()
        (done / 'reduced').mkdir(parents=True)
        (done / 'reduced' / 'manifest.json').write_text('{}')
        record = self.root / 'processing/setA--job1/.tripo-job.json'
        data = json.loads(record.read_text())
        data['module_conversion'] = {'dwarf_male/body_armor': {}}
        record.write_text(json.dumps(data))
        other = self.out(module='right_gauntlet_boot')
        other.mkdir(parents=True)
        (other / cb.RECORD).write_text(json.dumps({'backend': 'tripo', 'status': 'submitted'}))
        self.tick(self.manager(max_instances=0))
        self.assertFalse((done / cb.STATE).exists())
        self.assertEqual(json.loads((other / cb.RECORD).read_text())['backend'], 'tripo')   # another backend's submission is left alone
        self.assertFalse((other / cb.STATE).exists())

    def test_live_module_lock_is_respected_and_a_dead_one_taken_over(self):
        locks = self.root / 'models/setA/job1/.module_locks'
        locks.mkdir(parents=True)
        (locks / 'dwarf_male__body_armor.lock').write_text(str(os.getppid()))    # a live convert_job owns this module
        (locks / 'dwarf_male__right_gauntlet_boot.lock').write_text('999999999')  # a dead holder
        manager = self.manager(max_instances=0)
        self.tick(manager)
        self.assertFalse((self.out() / cb.RECORD).exists())
        self.assertTrue((locks / 'dwarf_male__body_armor.lock').exists())
        self.assertEqual(self.state(self.out(module='right_gauntlet_boot')), 'queued')
        self.assertFalse((locks / 'dwarf_male__right_gauntlet_boot.lock').exists())
        (locks / 'dwarf_male__body_armor.lock').unlink()
        self.tick(manager)
        self.assertEqual(self.state(self.out()), 'queued')

    def test_lock_race_with_a_convert_job(self):
        """A convert_job takes the module lock between the scan and the manager's claim: the manager leaves the module alone."""
        import convert_job
        manager = self.manager(max_instances=0)
        real = convert_job.claim_module

        def lose(lock):
            if lock.name == 'dwarf_male__body_armor.lock':
                lock.parent.mkdir(parents=True, exist_ok=True)
                lock.write_text(str(os.getppid()))
            return real(lock)
        with mock.patch.object(convert_job, 'claim_module', side_effect=lose):
            self.tick(manager)
        self.assertFalse((self.out() / cb.RECORD).exists())
        self.assertEqual((self.root / 'models/setA/job1/.module_locks/dwarf_male__body_armor.lock').read_text(), str(os.getppid()))
        self.assertEqual(self.state(self.out(module='right_gauntlet_boot')), 'queued')

    def test_bad_inputs_are_reported_once_and_do_not_block_the_rest(self):
        (self.root / 'processing/setA--job1/dwarf_male/body_armor/back.png').write_bytes(b'not a png')
        manager = self.manager(max_instances=0)
        status = self.tick(manager)
        self.tick(manager)
        events = [e for e in manager.events if e['event'] == 'SUBMIT-ERROR']
        self.assertEqual(len(events), 1)
        self.assertFalse((self.out() / cb.RECORD).exists())
        self.assertEqual(status['backlog']['queued'], 2)


class RemoteFilesTest(unittest.TestCase):
    def test_worker_scripts_are_lf_and_parse(self):
        for name in ('worker.sh', 'worker_slots.sh', 'worker_split.sh', 'upgrade.sh', 'build.sh'):
            data = (HERE / 'remote' / name).read_bytes()
            self.assertNotIn(b'\r', data, name)
            self.assertFalse(data.startswith(b'\xef\xbb\xbf'), name)
            self.assertTrue(data.startswith(b'#!/bin/bash\n'), name)

    def test_remote_listing_parse(self):
        rows = [{'path': p} for p in ('queue/pending/a__s42/READY', 'queue/pending/a__s42/input/front.png', 'queue/pending/b__s42/job.json',
                                      'queue/pending/_PAUSE', 'queue/claimed/c__s42/claim.json', 'queue/done/d__s42/model.glb',
                                      'queue/done/e__s42/DONE', 'queue/failed/f__s42/run.log', 'queue/failed/g__s42/error.json',
                                      'workers/p3dc-1.json', 'cache/pixal3d_build.tgz')]
        remote = cm.Remote(rows)
        self.assertEqual(remote.ready(), {'a__s42'})                            # a folder without READY is ignored
        self.assertEqual(remote.finished(), {'e__s42'})                         # ... and one without DONE
        self.assertEqual(remote.errors(), {'g__s42'})
        self.assertEqual(set(remote.claimed), {'c__s42'})
        self.assertEqual(set(remote.workers), {'p3dc-1'})
        self.assertTrue(remote.paused)

    def test_heredoc_round_trip(self):
        import base64
        text = 'line one\r\nline "two" $HOME `x`\n'
        script = colab_transport.heredoc('/content/p3dc/x.sh', text, '755')
        body = script.split("<<'P3DC_EOF'\n")[1].split('\nP3DC_EOF')[0]
        self.assertEqual(base64.b64decode(body).decode(), text.replace('\r\n', '\n'))
        self.assertIn("chmod 755 '/content/p3dc/x.sh'", script)


class WorkerSimTest(unittest.TestCase):
    """The real remote/worker_slots.sh, upgrade.sh and the legacy worker.sh, run on Linux (WSL here) against a fake Drive, GPU and
    trellis-cli (sim/sim_worker.py): slots, the VRAM guard, and both handovers. Skipped without a Linux to run them on
    (or with P3DC_SKIP_SIM=1); takes about two minutes."""

    def run_sim(self, *scenarios):
        import shutil
        import subprocess
        sim = HERE / 'sim' / 'sim_worker.py'
        if os.environ.get('P3DC_SKIP_SIM') == '1':
            self.skipTest('P3DC_SKIP_SIM=1')
        if os.name == 'nt':
            distro = json.loads((HERE.parent / 'pixal3d_pipeline' / 'config.json').read_text()).get('wsl_distro', 'Ubuntu-24.04')
            if not shutil.which('wsl.exe'):
                self.skipTest('no WSL')
            drive, rest = str(sim.resolve())[0].lower(), str(sim.resolve())[3:].replace('\\', '/')
            command = ['wsl.exe', '-d', distro, '--exec', 'python3', '-u', f'/mnt/{drive}/{rest}', *scenarios]
            probe = subprocess.run(['wsl.exe', '-d', distro, '--exec', 'bash', '-c', 'command -v flock setsid python3 pkill >/dev/null'],
                                   capture_output=True, timeout=60)
            if probe.returncode != 0:
                self.skipTest(f'WSL distro {distro} is not usable')
        else:
            command = [sys.executable, '-u', str(sim), *scenarios]
        run = subprocess.run(command, capture_output=True, timeout=600, env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        output = (run.stdout + run.stderr).decode('utf-8', 'replace').replace('\x00', '')
        self.assertEqual(run.returncode, 0, output)
        self.assertIn('ALL OK', output)
        self.assertNotIn('FAIL', output)

    def test_slots_and_vram_guard(self):
        self.run_sim('slots')

    def test_handover_between_slot_workers(self):
        self.run_sim('handover')

    def test_handover_from_the_legacy_worker(self):
        self.run_sim('legacy')

    def test_gpu_cpu_split_local_first(self):
        self.run_sim('split')


if __name__ == '__main__':
    unittest.main()
