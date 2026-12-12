"""The app's layer builds on Colab CPU runtimes: the job side (the client layers_task.py, the manager layers_manager.py and the app's
orchestrator use it; design: tools/layers/COLAB.md).

A layer task that is sent to Colab keeps a small local client process (layers_task.py, started by the app's orchestrator like any builder). The
client runs the post-select step on this PC, then hands the BUILD over: `submit` writes a job folder
`.codex_jobs/_batch/colab_layers_jobs/<lid>/state.json` (state `staged`, the spec: the build source, the LOD, the Mirror spec, the pinned
source digest, the fingerprint and the sha256 of the four input files). The manager (a thread of the `colab` service) uploads the inputs,
runs Colab CPU runtimes, and puts the downloaded, sha256-verified `result.tgz` into the job folder (state `downloaded`). The client then
verifies and publishes the build locally (layers_task.py) and removes the folder.

    lid = <set>__<job>__<race>__<module>__<lod>__<fingerprint[:12]>__r<attempt>

Job state (`state.json`): {rid (= lid), attempt, state, spec, client {pid, create_time, at}, code?, history[], error, requeues, gone_requeues,
updated_at, result?} with the states of the reduction stage (reduce_backend.STATES): `staged` -> `uploading` -> `queued` -> `processing` ->
`processed` -> `downloading` -> `downloaded`; or `failed`. A file `RELEASED` in the folder = the manager is done with it (Drive is clean).

  layers_backend.py list             the job folders and their states
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

STATE = 'state.json'
RELEASED = 'RELEASED'
RESULT = 'result.tgz'
STATUS = 'colab_layers_status.json'
LOCATIONS = ('local', 'colab', 'auto')
WAITING = ('staged', 'uploading', 'queued', 'processing', 'processed', 'downloading')
STATES = WAITING + ('downloaded', 'failed')
HISTORY = 40
STATUS_FRESH_S = 180.0            # the manager writes its status every loop (~20 s): older than this = it is not running
INPUTS = ('fit/align.json', 'reduced/lod_error_{lod}.glb', 'reduced/lod_error_{lod}_colors.npz', 'reduced/manifest.json')   # = build.fingerprint_module


class Stop(Exception):
    """A job that cannot be handled (an input is missing or changed, a broken result)."""


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def read_json(path, default=None):
    for _ in range(5):
        try:
            return json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return default
        except (PermissionError, ValueError):
            time.sleep(0.05)
        except OSError:
            return default
    return default


def write_json(path, data):
    """Atomic (temp + replace), retried while a reader holds the file open (Windows)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    temp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    for attempt in range(40):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


def load_config():
    """config.json (rclone remote, colab CLI, ssh key) with layers_config.json on top (its own remote_root and session prefix)."""
    base = json.loads((HERE / 'config.json').read_text(encoding='utf-8-sig'))
    extra = json.loads((HERE / 'layers_config.json').read_text(encoding='utf-8-sig'))
    keep = {k: base[k] for k in ('rclone', 'rclone_remote', 'colab', 'ssh_key', 'colab_python') if k in base}
    return {**keep, **{k: v for k, v in extra.items() if k != 'note'}}


def app_settings(root=None):
    data = read_json(Path(ROOT if root is None else root) / '.codex_jobs' / '_app' / 'settings.json')
    return data if isinstance(data, dict) else {}


def location(root=None, settings=None):
    """The Queue setting `layer_location` (local | colab | auto); local when unset or unknown."""
    value = (app_settings(root) if settings is None else settings).get('layer_location')
    return value if value in LOCATIONS else 'local'


def max_instances(root=None, settings=None, config=None):
    value = (app_settings(root) if settings is None else settings).get('colab_layer_instances')
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return min(value, 32)
    return int((config or load_config()).get('max_instances', 4))


# --------------------------------------------------------------------------- ids, registry, state

def sanitise(text):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(text))


def batch_dir(root=None):
    return Path(ROOT if root is None else root) / '.codex_jobs' / '_batch'


def registry_dir(root=None):
    return batch_dir(root) / 'colab_layers_jobs'


def staging_dir(root=None):
    return batch_dir(root) / 'colab_layers_inputs'


def status_path(root=None):
    return batch_dir(root) / STATUS


def lid_prefix(identity, lod, fingerprint):
    return '__'.join(sanitise(p) for p in list(identity)[-4:]) + f'__{sanitise(lod)}__{str(fingerprint)[:12]}__r'


def job_dir(root, lid):
    return registry_dir(root) / lid


def read_state(out):
    data = read_json(Path(out) / STATE)
    return data if isinstance(data, dict) else None


def set_state(out, state, note=None, **fields):
    assert state in STATES, state
    out = Path(out)
    data = read_state(out) or {}
    if not data:                                                # the client removed the folder: never recreated half
        return {'rid': None, 'state': 'failed', 'gone': True, 'error': 'the job folder is gone (its client gave up)'}
    data.update(fields)
    data['state'] = state
    data['updated_at'] = now()
    if state != 'failed':
        data['error'] = fields.get('error')
    history = data.setdefault('history', [])
    history.append({'state': state, 'at': data['updated_at'], 'note': note})
    del history[:-HISTORY]
    write_json(out / STATE, data)
    return data


def registered(root=None):
    """{lid: job folder} of every job the manager still has to look after (no RELEASED marker)."""
    out = {}
    folder = registry_dir(root)
    if not folder.is_dir():
        return out
    for path in sorted(folder.iterdir()):
        if path.is_dir() and (path / STATE).is_file() and not (path / RELEASED).exists():
            out[path.name] = path
    return out


def all_jobs(root=None):
    """{lid: job folder} of every job folder, released ones included."""
    folder = registry_dir(root)
    return {p.name: p for p in sorted(folder.iterdir()) if p.is_dir() and (p / STATE).is_file()} if folder.is_dir() else {}


def unregister(root, rid):
    """The manager is done with the job (its Drive folders are gone): mark the folder; the client (or the manager's sweep) removes it."""
    folder = job_dir(root, rid)
    try:
        if folder.is_dir():
            (folder / RELEASED).write_text(now() + '\n', encoding='utf-8')
    except OSError:
        pass


def remove(root, rid):
    shutil.rmtree(job_dir(root, rid), ignore_errors=True)


# --------------------------------------------------------------------------- the client's process

def me():
    """{pid, create_time, at} of this process (the client that owns a job)."""
    created = None
    try:
        import psutil  # noqa: PLC0415
        created = psutil.Process(os.getpid()).create_time()
    except Exception:  # noqa: BLE001
        pass
    return {'pid': os.getpid(), 'create_time': created, 'at': now()}


def client_alive(state):
    """Whether the client process that owns the job still runs (True when it cannot be told: the folder is then kept)."""
    client = (state or {}).get('client') or {}
    pid = client.get('pid')
    if not pid:
        return False
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return True
    try:
        proc = psutil.Process(int(pid))
        created = client.get('create_time')
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE and (created is None or abs(proc.create_time() - float(created)) <= 2.0)
    except (psutil.Error, ValueError, TypeError):
        return False


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def input_files(source, lod):
    """{relative name: sha256} of the files of the build source the layer build reads (the module part of build.fingerprint_module). Stop when
    one is missing."""
    source = Path(source)
    out = {}
    for pattern in INPUTS:
        rel = pattern.format(lod=lod)
        if not (source / rel).is_file():
            raise Stop(f'missing input: {source / rel}')
        out[rel] = file_sha256(source / rel)
    return out


def submit(root, source, lod, fingerprint, mirror=None, expect_source_sha256=None, module_path=None, arm_align=None, stitch_pack=False):
    """Hand one layer build to the Colab queue, or take over the job an earlier client of the SAME build left behind (same identity, LOD and
    fingerprint, its client gone, not failed): nothing is built twice after a Kill & retry or an app restart. Returns (lid, adopted).
    `arm_align` ('hand', user 2026-12-10): the hand-aligned variant build (build.py --arm-align); it has its own fingerprint, so its own lid.
    `stitch_pack` (user 2026-12-12): the unit's stitch pack (build.py --stitch-pack); its own fingerprint too, so its own lid."""
    source = Path(source).resolve()
    identity = list(source.parts[-4:])
    prefix = lid_prefix(identity, lod, fingerprint)
    attempt = 0
    for lid, folder in all_jobs(root).items():
        if not lid.startswith(prefix):
            continue
        tail = lid[len(prefix):]
        attempt = max(attempt, int(tail) if tail.isdigit() else 0)
        state = read_state(folder) or {}
        usable = state.get('state') in WAITING or (state.get('state') == 'downloaded' and (folder / RESULT).is_file())
        if usable and not client_alive(state) and (state.get('spec') or {}).get('fingerprint') == fingerprint:
            set_state(folder, state['state'], f'taken over by client {os.getpid()}', client=me())
            return lid, True
    lid = f'{prefix}{attempt + 1}'
    spec = {'source': str(source), 'identity': identity, 'lod': lod, 'mirror': mirror, 'expect_source_sha256': expect_source_sha256,
            'fingerprint': fingerprint, 'module': module_path, 'files': input_files(source, lod)} | ({'arm_align': arm_align} if arm_align else {}) \
        | ({'stitch_pack': True} if stitch_pack else {})
    write_json(job_dir(root, lid) / STATE, {'rid': lid, 'attempt': attempt + 1, 'state': 'staged', 'spec': spec, 'client': me(), 'updated_at': now(),
                                            'error': None, 'requeues': 0, 'gone_requeues': 0,
                                            'history': [{'state': 'staged', 'at': now(), 'note': f'handed over by client {os.getpid()}'}]})
    return lid, False


# --------------------------------------------------------------------------- manager side: inputs and results

def stage_inputs(out, state, code_hash, root=None):
    """Build `.codex_jobs/_batch/colab_layers_inputs/<lid>/` for ONE rclone copy: inputs.tgz (the four input files, paths relative to the module
    folder; each must still have the sha256 the client fingerprinted) and job.json. Returns (folder, job dict). Stop when an input changed."""
    root = Path(ROOT if root is None else root)
    rid, spec = state['rid'], state['spec']
    source = Path(spec['source'])
    folder = staging_dir(root) / rid
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    size = 0
    with tarfile.open(folder / 'inputs.tgz', 'w:gz', compresslevel=6) as tar:
        for rel, digest in sorted(spec['files'].items()):
            path = source / rel
            if not path.is_file() or file_sha256(path) != digest:
                raise Stop(f'inputs changed during build (retry): {rel} is not the file the client fingerprinted')
            size += path.stat().st_size
            tar.add(path, arcname=rel)
    job = {'rid': rid, 'kind': 'layers', 'code': code_hash, 'identity': spec['identity'], 'lod': spec['lod'], 'mirror': spec.get('mirror'),
           'expect_source_sha256': spec.get('expect_source_sha256'), 'fingerprint': spec['fingerprint'], 'files': spec['files'],
           'inputs_bytes': size, 'inputs_tgz_bytes': (folder / 'inputs.tgz').stat().st_size, 'inputs_sha256': file_sha256(folder / 'inputs.tgz'),
           'created_at': now()} | ({'arm_align': spec['arm_align']} if spec.get('arm_align') else {}) \
        | ({'stitch_pack': True} if spec.get('stitch_pack') else {})
    write_json(folder / 'job.json', job)
    return folder, job


def install_results(out, archive, remote_root=None, root=None, exclude=()):
    """The downloaded, sha256-verified result archive becomes `<job folder>/result.tgz`; the CLIENT unpacks, verifies and publishes it
    (layers_task.py: nothing reaches models/ from here). Returns the names installed."""
    out = Path(out)
    if not (out / STATE).is_file():
        raise Stop('the job folder is gone (its client gave up)')
    os.replace(archive, out / RESULT)
    return [RESULT]


# --------------------------------------------------------------------------- the orchestrator's view

def manager_running(root=None, now_s=None):
    """(running, why): the layers manager wrote its status file in the last STATUS_FRESH_S seconds."""
    data = read_json(status_path(root))
    if not isinstance(data, dict):
        return False, 'the Colab layers manager has not written a status (restart the colab service once after the update)'
    try:
        from datetime import datetime  # noqa: PLC0415
        age = (time.time() if now_s is None else now_s) - datetime.fromisoformat(str(data.get('updated_at'))).timestamp()
    except (TypeError, ValueError):
        return False, 'the Colab layers manager status has no time'
    if age > STATUS_FRESH_S:
        return False, f'the Colab layers manager is not running (its status is {age:.0f} s old)'
    return True, data.get('paused_reason') or ''


def dispatch(root=None, settings=None, config=None, now_s=None):
    """What the orchestrator needs to send layer tasks to Colab: {location, limit, ready, why}. `limit` = how many Colab clients may run at
    once: runtimes x slots, plus `dispatch_ahead` of that so uploads stay ahead of free slots. `ready` False (with `why`) while nothing may
    be dispatched: location local, the colab service switched off in the settings, no live manager, or a paused one."""
    settings = app_settings(root) if settings is None else settings
    where = location(root, settings)
    out = {'location': where, 'limit': 0, 'ready': False, 'why': ''}
    if where == 'local':
        out['why'] = 'layer_location is local'
        return out
    try:
        config = config or load_config()
    except (OSError, ValueError) as error:
        out['why'] = f'layers_config.json is unreadable ({error})'
        return out
    slots = max(1, int(config.get('expected_slots', 8)))
    out['limit'] = int(-(-max_instances(root, settings, config) * slots * (1.0 + float(config.get('dispatch_ahead', 0.25))) // 1))
    services = settings.get('services') if isinstance(settings.get('services'), dict) else {}
    if services.get('colab') is not True:
        out['why'] = 'the colab service is off (Queue settings)'
        return out
    running, why = manager_running(root, now_s)
    if not running:
        out['why'] = why
        return out
    if why:                                       # CONVERT_HOLD / a manual pause: the manager uploads and starts nothing, so nothing is sent
        out['why'] = f'the Colab manager is paused ({why})'
        return out
    out['ready'] = True
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] != ['list']:
        print(__doc__)
        return 2
    for lid, folder in all_jobs().items():
        state = read_state(folder) or {}
        print(f'{state.get("state", "?"):11} {"released " if (folder / RELEASED).exists() else ""}{lid}  client {((state.get("client") or {}).get("pid"))}'
              f'{"" if client_alive(state) else " (gone)"}  {state.get("error") or ""}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
