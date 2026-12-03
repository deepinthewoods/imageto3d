"""The conversion processing stage on Colab CPU runtimes: the module side (convert_job.py and the manager use it; REDUCE.md).

When the Queue setting `reduce_location` is `colab_cpu`, convert_job.py does not run reduce_model.py / the split / the align step /
the winding step on this PC: after the backend's collect it calls `submit(out, spec)` and the module WAITS (convert_job exit 5). The
manager (reduce_manager.py, run inside the `colab` service) uploads the module's inputs to Drive (bandwidth-aware), a worker on a Colab
CPU runtime runs the SAME code (a content-hashed snapshot of tools/ + base_views data, reduce_code.py) and the manager downloads the
results into the module folder. The next convert_job run then finds reduced/manifest.json and the remote records of the split / align /
winding steps (`colab_reduce_steps.json`) and finishes the module like a local conversion.

  reduce_backend.py status <module out dir>     print colab_reduce.json
  reduce_backend.py requeue <module out dir>    put a failed module back in the queue (a new attempt id; the manager uploads it)
  reduce_backend.py forget <module out dir>     drop a failed module's remote state so the next convert_job run reduces it per the setting

Module state (`<out>/colab_reduce.json`): {rid, attempt, state, spec, code?, history[], error, requeues, gone_requeues, updated_at, timings?}
with state `staged` (convert_job handed it over; inputs not uploaded yet) -> `uploading` -> `queued` (in queue/pending) -> `processing`
(a worker claimed it) -> `processed` (results in queue/done, waiting for the download) -> `downloading` -> `downloaded` (results are in
the module folder); or `failed` (error filled). The manager finds the modules in flight through
`.codex_jobs/_batch/colab_reduce_jobs/<rid>.json` ({rid, out, registered_at}), removed once the module is downloaded and Drive is clean.
"""
import argparse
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

STATE = 'colab_reduce.json'
STEPS = 'colab_reduce_steps.json'     # written by reduce_runner.py on the runtime: the split / align / winding records + timings
LOCATIONS = ('local', 'colab_cpu')
WAITING = ('staged', 'uploading', 'queued', 'processing', 'processed', 'downloading')
STATES = WAITING + ('downloaded', 'failed')
HISTORY = 60
UNPACK = '.colab_reduce_unpack'       # extraction folder inside the module folder (moved into place entry by entry)
REPLACED = '.colab_reduce_replaced'   # local leftovers a download would overwrite are moved here, never deleted
KEEP_LOCAL = ('source.glb', STATE)    # never taken from a result archive


class Stop(Exception):
    """A module that cannot be handled (no source, wrong state, a broken result)."""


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
    """config.json (rclone remote, colab CLI, ssh key) with reduce_config.json on top (its own remote_root and session prefix)."""
    base = json.loads((HERE / 'config.json').read_text(encoding='utf-8-sig'))
    extra = json.loads((HERE / 'reduce_config.json').read_text(encoding='utf-8-sig'))
    keep = {k: base[k] for k in ('rclone', 'rclone_remote', 'colab', 'ssh_key', 'colab_python') if k in base}
    return {**keep, **{k: v for k, v in extra.items() if k != 'note'}}


def app_settings(root=None):
    data = read_json(Path(ROOT if root is None else root) / '.codex_jobs' / '_app' / 'settings.json')
    return data if isinstance(data, dict) else {}


def location(root=None):
    """The Queue setting `reduce_location` (local | colab_cpu); local when unset or unknown."""
    value = app_settings(root).get('reduce_location')
    return value if value in LOCATIONS else 'local'


# --------------------------------------------------------------------------- ids, registry, state

def sanitise(text):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(text))


def rid_for(out, attempt=1):
    """`<set>__<job_id>__<race>__<module>__r<attempt>` from the last four folders of the module output."""
    parts = Path(out).resolve().parts[-4:]
    return '__'.join(sanitise(p) for p in parts) + f'__r{int(attempt)}'


def batch_dir(root=None):
    return Path(ROOT if root is None else root) / '.codex_jobs' / '_batch'


def registry_dir(root=None):
    return batch_dir(root) / 'colab_reduce_jobs'


def staging_dir(root=None):
    return batch_dir(root) / 'colab_reduce_inputs'


def register(root, rid, out):
    write_json(registry_dir(root) / f'{rid}.json', {'rid': rid, 'out': str(Path(out).resolve()), 'registered_at': now()})


def unregister(root, rid):
    try:
        (registry_dir(root) / f'{rid}.json').unlink()
    except OSError:
        pass


def registered(root=None):
    """{rid: out Path} of every registration (unreadable ones are skipped)."""
    out = {}
    folder = registry_dir(root)
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob('*.json')):
        data = read_json(path)
        if isinstance(data, dict) and data.get('rid') and data.get('out'):
            out[data['rid']] = Path(data['out'])
    return out


def read_state(out):
    data = read_json(Path(out) / STATE)
    return data if isinstance(data, dict) else None


def set_state(out, state, note=None, **fields):
    assert state in STATES, state
    path = Path(out) / STATE
    data = read_state(out) or {}
    data.update(fields)
    data['state'] = state
    data['updated_at'] = now()
    if state != 'failed':
        data['error'] = fields.get('error')
    history = data.setdefault('history', [])
    history.append({'state': state, 'at': data['updated_at'], 'note': note})
    del history[:-HISTORY]
    write_json(path, data)
    return data


def waiting(out):
    """True while the module is handed to Colab and not back yet (convert_queue: neither free nor busy)."""
    return ((read_state(out) or {}).get('state')) in WAITING


# --------------------------------------------------------------------------- convert_job side

def submit(out, spec, root=None):
    """Hand the module to the Colab CPU queue: write colab_reduce.json (`staged`, the spec convert_job decided) and register it. Nothing
    is uploaded here (the manager uploads within the upload window / bandwidth limit). Returns the rid."""
    out = Path(out)
    source = out / 'source.glb'
    if not source.exists():
        raise Stop(f'{source} is missing')
    if (out / 'reduced' / 'manifest.json').exists():
        raise Stop(f'{out} is already reduced')
    previous = read_state(out) or {}
    attempt = int(previous.get('attempt') or 0) + 1
    rid = rid_for(out, attempt)
    write_json(out / STATE, {'rid': rid, 'attempt': attempt, 'state': 'staged', 'spec': spec, 'updated_at': now(), 'error': None,
                             'requeues': 0, 'gone_requeues': 0,
                             'history': (previous.get('history') or [])[-20:] + [{'state': 'staged', 'at': now(), 'note': 'handed over by convert_job'}]})
    register(root, rid, out)
    return rid


def steps(out):
    """The runner record (timings, host) of a module whose Colab reduction was downloaded, else None."""
    if (read_state(out) or {}).get('state') != 'downloaded':
        return None
    data = read_json(Path(out) / STEPS)
    if not isinstance(data, dict):
        return None
    return data


# --------------------------------------------------------------------------- manager side: inputs and results

def stage_inputs(out, state, code_hash, root=None):
    """Build `.codex_jobs/_batch/colab_reduce_inputs/<rid>/` for ONE rclone copy: source.glb.gz, inputs.tgz (the
    job's frozen .base_views/<race>/ data, PNGs only when it has no transforms.json, and swatches.json beside the source if any),
    job.json. Returns (folder, job dict)."""
    root = Path(ROOT if root is None else root)
    out = Path(out)
    rid, spec = state['rid'], state['spec']
    folder = staging_dir(root) / rid
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    source = (out / 'source.glb').resolve()
    import gzip
    import hashlib
    digest, size = hashlib.sha256(), 0
    # gzip: ~35 % less to upload over this PC's slow connection (a Hyper3D GLB 39.7 -> 25.9 MB); the worker unpacks and checks the sha256
    with open(source, 'rb') as raw, gzip.open(folder / 'source.glb.gz', 'wb', compresslevel=6) as packed:
        for block in iter(lambda: raw.read(1 << 20), b''):
            digest.update(block)
            size += len(block)
            packed.write(block)
    job_folder = f'{spec["set"]}--{spec["job_id"]}'
    snapshot = None
    for stage in ('processing', 'multiview_ready', 'completed', 'failed', 'processing_views'):
        candidate = root / stage / job_folder / '.base_views' / spec['race']
        if candidate.is_dir():
            snapshot = candidate
            break
    members = []
    with tarfile.open(folder / 'inputs.tgz', 'w:gz', compresslevel=6) as tar:
        if snapshot is not None:
            has_cameras = (snapshot / 'transforms.json').is_file()
            for path in sorted(snapshot.rglob('*')):
                if path.is_file() and (not has_cameras or path.suffix.lower() != '.png'):
                    arc = f'processing/{job_folder}/.base_views/{spec["race"]}/{path.relative_to(snapshot).as_posix()}'
                    tar.add(path, arcname=arc)
                    members.append(arc)
        rel = out.resolve().relative_to(root.resolve()).as_posix() if out.resolve().is_relative_to(root.resolve()) else \
            f'models/{spec["set"]}/{spec["job_id"]}/{spec["race"]}/{spec["module"]}'
        if (out / 'swatches.json').is_file():
            tar.add(out / 'swatches.json', arcname=f'{rel}/swatches.json')
            members.append(f'{rel}/swatches.json')
    job = {'rid': rid, 'spec': spec, 'code': code_hash, 'module_rel': rel, 'snapshot': members[:200],
           'snapshot_found': snapshot is not None, 'source_bytes': size, 'source_gz_bytes': (folder / 'source.glb.gz').stat().st_size,
           'source_sha256': digest.hexdigest(), 'created_at': now(), 'local_out': str(out.resolve())}
    write_json(folder / 'job.json', job)
    return folder, job


def remap_strings(value, remote_root, local_root):
    """Every string of a parsed JSON value with the runtime's tree root replaced by this checkout's (a whole path also gets this OS's
    separators)."""
    if isinstance(value, dict):
        return {k: remap_strings(v, remote_root, local_root) for k, v in value.items()}
    if isinstance(value, list):
        return [remap_strings(v, remote_root, local_root) for v in value]
    if isinstance(value, str) and remote_root and remote_root in value:
        if value.startswith(remote_root + '/') and ' ' not in value[len(remote_root):]:
            return str(Path(local_root).joinpath(*value[len(remote_root) + 1:].split('/')))
        if value == remote_root:
            return str(local_root)
        return value.replace(remote_root, str(local_root))
    return value


def install_results(out, archive, remote_root, root=None, exclude=()):
    """Unpack a result archive (paths relative to the module folder) into the module folder: extract into .codex_jobs/_batch/cru/<hash>
    (same volume, short path; else <out>/.colab_reduce_unpack),
    rewrite the runtime's absolute paths in every .json to this checkout, then move each top-level entry into place (`reduced/` LAST,
    so reduced/manifest.json appears only when everything else is there). A local entry in the way is moved to .colab_reduce_replaced/.
    Returns the list of top-level names installed."""
    root = Path(ROOT if root is None else root)
    out = Path(out)
    # extracted on the same volume but under a SHORT path (Windows MAX_PATH: module folders are deep, segment_first/pieces deeper)
    import hashlib
    unpack = batch_dir(root) / 'cru' / hashlib.sha256(str(out.resolve()).encode('utf-8')).hexdigest()[:10]
    if os.path.splitdrive(str(unpack.resolve()))[0].lower() != os.path.splitdrive(str(out.resolve()))[0].lower():
        unpack = out / UNPACK
    if unpack.exists():
        shutil.rmtree(unpack, ignore_errors=True)
    unpack.mkdir(parents=True)
    with tarfile.open(archive, 'r:*') as tar:
        members = []
        for member in tar.getmembers():
            name = member.name.lstrip('./')
            parts = name.split('/')
            if not name or member.issym() or member.islnk() or '..' in parts or name.startswith('/') or ':' in parts[0]:
                raise Stop(f'unsafe entry in the result archive: {member.name!r}')
            if parts[0] in KEEP_LOCAL or parts[0] in (UNPACK, REPLACED) or any(name == e or name.startswith(e.rstrip('/') + '/') for e in exclude):
                continue
            members.append(member)
        tar.extractall(unpack, members=members)
    for path in unpack.rglob('*.json'):
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        mapped = remap_strings(data, remote_root, root)
        if mapped != data:
            path.write_text(json.dumps(mapped, indent=2) + '\n', encoding='utf-8')
    names = sorted(p.name for p in unpack.iterdir())
    if 'reduced' not in names or not (unpack / 'reduced' / 'manifest.json').is_file():
        raise Stop('the result has no reduced/manifest.json')
    stamp = time.strftime('%Y%m%d_%H%M%S')
    for name in [n for n in names if n != 'reduced'] + ['reduced']:
        target = out / name
        if target.exists() or target.is_symlink():
            aside = out / REPLACED / stamp / name
            aside.parent.mkdir(parents=True, exist_ok=True)
            os.replace(target, aside)
        os.replace(unpack / name, target)
    shutil.rmtree(unpack, ignore_errors=True)
    return names


# --------------------------------------------------------------------------- CLI

def requeue(out, root=None):
    """A failed module back in the queue: a new attempt (new rid), staged again; the old Drive folders are left to the manager."""
    out = Path(out)
    state = read_state(out)
    if not state:
        raise Stop(f'{out}: no {STATE}')
    if state.get('state') != 'failed':
        raise Stop(f'{out}: state is {state.get("state")}, not failed')
    unregister(root, state['rid'])
    rid = submit(out, state['spec'], root)
    print(f'requeued as {rid}')
    return 0


def forget(out, root=None):
    out = Path(out)
    state = read_state(out)
    if not state:
        raise Stop(f'{out}: no {STATE}')
    if state.get('state') in WAITING:
        raise Stop(f'{out}: state is {state.get("state")}; only a failed module can be forgotten')
    unregister(root, state['rid'])
    aside = out / f'{STATE}.forgotten_{time.strftime("%Y%m%d_%H%M%S")}'
    os.replace(out / STATE, aside)
    print(f'moved {STATE} to {aside.name}')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('status', 'requeue', 'forget'):
        sub.add_parser(name).add_argument('out_dir')
    args = parser.parse_args(argv)
    try:
        if args.command == 'requeue':
            return requeue(args.out_dir)
        if args.command == 'forget':
            return forget(args.out_dir)
        state = read_state(args.out_dir)
        print(json.dumps(state, indent=2))
        return 0 if state else 1
    except Stop as error:
        print(f'reduce_backend: STOP {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
