"""Pixal3D on Google Colab as an image->3D backend for convert_job.py (backend `pixal3d_colab`; DESIGN.md).

  colab_backend.py submit <views_dir> <out_dir> [--seed-offset N]   stage the views + cameras, write the record, queue the upload
  colab_backend.py collect <out_dir>                                 0 = downloaded, 5 = not ready yet, 1 = failed
  colab_backend.py status <out_dir>                                  print colab_state.json
  colab_backend.py requeue <out_dir>                                 put a failed module back in the queue (by hand)

Same generator, args and seeds as the local backend (tools/pixal3d_pipeline/pixal3d_backend.py, whose staging and GLB
code is imported, not copied), but the generation runs on a Colab runtime: `submit` uploads the staged inputs to the
Drive queue, a worker on a runtime generates, and colab_manager.py (the `colab` service) downloads the GLB, rotates it
and marks the module `downloaded`. `collect` never waits: it only reads the module's `colab_state.json`.

Exit codes of `collect` (the contract with convert_job.py): 0 the module is `downloaded` (`glb_pixal3d.glb` is there and
the record says `exported`); 5 (NOT_READY) while it is staged / queued / generating / generated / downloading; 1 when
it failed (the message is the error) or the record is not this backend's.

Files of a module (`<out_dir>` = models/<set>/<job_id>/<race>/<module>): `pixal3d_input/`, `studio_submission.json`
(`backend: pixal3d_colab`), `colab_state.json`, then `glb_pixal3d.glb`. The manager finds the modules in flight through
`.codex_jobs/_batch/colab_jobs/<qid>.json` (one small file per queued module, written here, removed after the download).
"""
import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _path in (HERE, ROOT / 'tools' / 'pixal3d_pipeline'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import pixal3d_backend as pb  # noqa: E402  (stage, GLB helpers, write_json, sha256_file)
import colab_transport  # noqa: E402
from colab_transport import TransportError  # noqa: E402

CONFIG = HERE / 'config.json'
BACKEND = 'pixal3d_colab'
RECORD = pb.RECORD                 # studio_submission.json
DOWNLOAD = pb.DOWNLOAD             # glb_pixal3d.glb
INPUT_DIR = pb.INPUT_DIR           # pixal3d_input
STATE = 'colab_state.json'
NOT_READY = 5
WAITING = ('staged', 'queued', 'generating', 'generated', 'downloading')
STATES = WAITING + ('downloaded', 'failed')
HISTORY = 60
Stop = pb.Stop
_WRITE = threading.Lock()


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def load_config(path=CONFIG):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_json(path, data):
    """Atomic (temp + replace); retried while a reader holds the file open (Windows)."""
    with _WRITE:
        for attempt in range(20):
            try:
                return pb.write_json(path, data)
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.1)


def read_json(path, default=None):
    for attempt in range(5):
        try:
            return json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return default
        except (PermissionError, ValueError):
            time.sleep(0.05)
        except OSError:
            return default
    return default


# --------------------------------------------------------------------------- ids, state, registry

def sanitise(text):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(text))


def qid_for(out_dir, seed):
    """`<set>__<job_id>__<race>__<module>__s<seed>` from the last four folders of the module output."""
    parts = Path(out_dir).resolve().parts[-4:]
    return '__'.join(sanitise(part) for part in parts) + f'__s{int(seed)}'


def key_for(qid):
    """The pre-upload key of a qid (upload_inputs.py): `<set>__<job_id>__<race>__<module>`, the qid without its seed."""
    return re.sub(r'__s-?\d+$', '', qid)


def batch_dir(root=None):
    return Path(ROOT if root is None else root) / '.codex_jobs' / '_batch'


def registry_dir(root=None):
    return batch_dir(root) / 'colab_jobs'


def register(root, qid, out_dir, seed):
    path = registry_dir(root) / f'{qid}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {'qid': qid, 'out_dir': str(Path(out_dir).resolve()), 'seed': seed, 'registered_at': now()})


def unregister(root, qid):
    try:
        (registry_dir(root) / f'{qid}.json').unlink()
    except OSError:
        pass


def read_state(out_dir):
    data = read_json(Path(out_dir) / STATE)
    return data if isinstance(data, dict) else None


def set_state(out_dir, state, note=None, **fields):
    """Move the module to `state` (appending to its history); extra fields (error, requeues, ...) are stored as given."""
    assert state in STATES, state
    path = Path(out_dir) / STATE
    data = read_state(out_dir) or {}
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


# --------------------------------------------------------------------------- upload

def upload(out_dir, config=None, transport=None, root=None):
    """Put the staged inputs in queue/pending/<qid>/ (inputs, job.json, READY last) and mark the module `queued`. The inputs
    are copied server-side from the pre-upload (inputs/<key>/) when Drive holds exactly these files, else uploaded from here.
    Idempotent; raises TransportError when Drive cannot be reached (the module stays `staged`)."""
    config = config or load_config()
    transport = transport or colab_transport.Transport(config)
    out_dir = Path(out_dir)
    state, record = read_state(out_dir), read_json(out_dir / RECORD)
    if not state or not isinstance(record, dict) or record.get('qid') != state.get('qid'):
        raise Stop(f'{out_dir}: no {BACKEND} submission to upload')
    qid = state['qid']
    staged = out_dir / INPUT_DIR
    if not (staged / 'transforms.json').is_file():
        raise Stop(f'{staged} is missing; submit again')
    base = f'queue/pending/{qid}'
    key = key_for(qid)
    how = 'uploaded from this PC'
    if preuploaded(staged, key, transport, root):
        transport.copy_inputs(key, f'{base}/input', timeout=config.get('upload_timeout_s', 300))
        how = f'server-side copy of inputs/{key}'
    else:
        transport.upload_dir(staged, f'{base}/input', timeout=config.get('upload_timeout_s', 300))
    transport.write_text(f'{base}/job.json', json.dumps(
        {'qid': qid, 'seed': record['seed'], 'args': record['args'], 'views': record['views'], 'created_at': now(),
         'local_out': str(out_dir.resolve())}, indent=2) + '\n')
    transport.write_text(f'{base}/READY', now() + '\n')
    current = read_state(out_dir) or {}
    if current.get('qid') == qid and current.get('state') == 'staged':   # a worker may already have claimed it
        set_state(out_dir, 'queued', f'in the Drive queue ({how})')
    return qid


def preuploaded(staged, key, transport, root=None):
    """Whether Drive holds a complete pre-upload of exactly these inputs (inputs/<key>/inputs.json, written last by
    upload_inputs.py): the same file names, every PNG with the same sha256, and the same cameras (transforms.json by sha256, else
    by content: upload_inputs.py formats the JSON differently). Any doubt or error = False (the inputs are uploaded from here)."""
    try:
        text = transport.read_inputs_meta(key)
        meta = json.loads(text) if text else None
        files = meta.get('files') if isinstance(meta, dict) else None
        if not isinstance(files, dict):
            return False
        local = sorted(path.name for path in Path(staged).iterdir() if path.is_file())
        if sorted(files) != local:
            return False
        for name in local:
            if name != 'transforms.json' and (files[name] or {}).get('sha256') != pb.sha256_file(Path(staged) / name):
                return False
        ours = Path(staged) / 'transforms.json'
        if files['transforms.json'].get('sha256') == pb.sha256_file(ours):
            return True
        mirror = batch_dir(root) / 'colab_inputs' / key / 'transforms.json'      # the local copy of what upload_inputs.py sent
        if mirror.is_file() and pb.sha256_file(mirror) == files['transforms.json'].get('sha256'):
            theirs = read_json(mirror)
        else:
            theirs = json.loads(transport.read_inputs_file(key, 'transforms.json') or 'null')
        return theirs is not None and theirs == read_json(ours)
    except (TransportError, ValueError, OSError, AttributeError, KeyError):
        return False


# --------------------------------------------------------------------------- commands

def submit(views_dir, out_dir, seed_offset=0, config=None, transport=None, root=None, do_upload=True):
    """Stage, write the record (`status: submitted`) and the state (`staged`), register the module, then try the upload.
    An upload failure is not an error: the manager retries staged modules. Returns 0."""
    config = config or load_config()
    out_dir = Path(out_dir)
    record = out_dir / RECORD
    if record.exists():
        raise Stop(f'{record} already exists; collect it instead of submitting again')
    out_dir.mkdir(parents=True, exist_ok=True)
    views, note = pb.stage(views_dir, out_dir)
    seed = int(config.get('seed', 42)) + int(seed_offset)
    qid = qid_for(out_dir, seed)
    write_json(out_dir / STATE, {'qid': qid, 'state': 'staged', 'seed': seed, 'updated_at': now(), 'error': None, 'requeues': 0,
                                 'history': [{'state': 'staged', 'at': now(), 'note': 'inputs staged'}]})
    register(root, qid, out_dir, seed)
    write_json(record, {'backend': BACKEND, 'status': 'submitted', 'submitted_at': now(), 'project_id': None, 'qid': qid,
                        'views_dir': pb.portable_rel(views_dir), 'views': views, 'cameras': note, 'seed': seed,
                        'args': config['args'], 'exports': {}})
    print(f'{BACKEND}: staged {len(views)} views ({", ".join(views)}); cameras from {note}; qid {qid}', flush=True)
    if do_upload:
        try:
            upload(out_dir, config, transport, root)
            print(f'{BACKEND}: queued {qid}')
        except TransportError as error:
            print(f'{BACKEND}: upload postponed ({error}); the colab manager retries it')
    return 0


def collect(out_dir, config=None, root=None):
    out_dir = Path(out_dir)
    path = out_dir / RECORD
    data = read_json(path)
    if not isinstance(data, dict):
        raise Stop(f'{path} is missing or unreadable')
    if data.get('backend') != BACKEND:
        raise Stop(f'{path} belongs to backend {data.get("backend")!r}')
    state = read_state(out_dir)
    if state is None or state.get('qid') != data.get('qid'):   # the record without its state: put the module back in the queue
        qid = data.get('qid') or qid_for(out_dir, data.get('seed', 42))
        write_json(out_dir / STATE, {'qid': qid, 'state': 'staged', 'seed': data.get('seed'), 'updated_at': now(), 'error': None,
                                     'requeues': 0, 'history': [{'state': 'staged', 'at': now(), 'note': 'state file restored'}]})
        register(root, qid, out_dir, data.get('seed'))
        state = read_state(out_dir)
    name = state.get('state')
    if name == 'downloaded':
        exported = data.get('exports', {}).get('GLB')
        final = out_dir / DOWNLOAD
        if not final.is_file():
            raise Stop(f'{final} is missing although the module is marked downloaded; run `colab_backend.py requeue {out_dir}`')
        if data.get('status') != 'exported' or not exported:
            data.update(status='exported', exported_at=data.get('exported_at') or now(),
                        exports={'GLB': {'path': str(final.resolve()), 'bytes': final.stat().st_size, 'sha256': pb.sha256_file(final)}})
            write_json(path, data)
        print(f'{BACKEND}: exported {final}')
        return 0
    if name == 'failed':
        raise Stop(f'{state.get("qid")}: {state.get("error") or "generation failed"}')
    print(f'{BACKEND}: {state.get("qid")} is {name}; not ready')
    return NOT_READY


def requeue(out_dir, config=None, transport=None, root=None):
    """By hand: put a failed (or stuck) module back in the queue with the same seed. The remote failed/<qid> is removed."""
    config = config or load_config()
    out_dir = Path(out_dir)
    data, state = read_json(out_dir / RECORD), read_state(out_dir)
    if not isinstance(data, dict) or data.get('backend') != BACKEND or not state:
        raise Stop(f'{out_dir}: no {BACKEND} submission')
    if state.get('state') == 'downloaded' and (out_dir / DOWNLOAD).is_file():
        raise Stop(f'{out_dir}: already downloaded')
    qid = state['qid']
    transport = transport or colab_transport.Transport(config)
    for folder in ('failed', 'done'):
        try:
            transport.delete_dir(f'queue/{folder}/{qid}')
        except TransportError as error:
            print(f'{BACKEND}: could not remove queue/{folder}/{qid} ({error})')
    if data.get('status') != 'submitted':
        data.update(status='submitted', exports={})
        write_json(out_dir / RECORD, data)
    set_state(out_dir, 'staged', 'requeued by hand', requeues=0, error=None)
    register(root, qid, out_dir, state.get('seed'))
    try:
        upload(out_dir, config, transport, root)
        print(f'{BACKEND}: queued {qid}')
    except TransportError as error:
        print(f'{BACKEND}: upload postponed ({error}); the colab manager retries it')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    s = sub.add_parser('submit')
    s.add_argument('views_dir')
    s.add_argument('out_dir')
    s.add_argument('--seed-offset', type=int, default=0, help='added to config seed (convert_job retries a broken mesh with 1, 2, ...)')
    s.add_argument('--no-upload', action='store_true', help='stage and record only; the colab manager uploads')
    s.add_argument('--dry-run', action='store_true', help='stage and print only; no record is written, nothing is uploaded')
    for name in ('collect', 'status', 'requeue'):
        sub.add_parser(name).add_argument('out_dir')
    args = parser.parse_args(argv)
    try:
        if args.command == 'submit':
            if args.dry_run:
                Path(args.out_dir).mkdir(parents=True, exist_ok=True)
                views, note = pb.stage(args.views_dir, args.out_dir)
                print(f'{BACKEND} dry run: would generate from {views} with cameras from {note}')
                return 0
            return submit(args.views_dir, args.out_dir, args.seed_offset, do_upload=not args.no_upload)
        if args.command == 'collect':
            return collect(args.out_dir)
        if args.command == 'requeue':
            return requeue(args.out_dir)
        state = read_state(args.out_dir)
        print(json.dumps(state, indent=2))
        return 0 if state else 1
    except Stop as error:
        print(f'{BACKEND}: STOP {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
