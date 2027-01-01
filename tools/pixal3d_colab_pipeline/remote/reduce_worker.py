#!/usr/bin/env python3
"""The worker of the Colab CPU processing stage, run detached on a CPU runtime (REDUCE.md). Python 3 standard library only.

  python3 /content/r3d/reduce_worker.py [/content/r3d/worker.json]

Bootstrap (once per runtime): rclone, the X/GL libraries Blender needs, Blender (the Drive cache `cache/<blender_cache>`, else the
official tarball, which is then cached in Drive for the next runtime), a venv with the pinned numpy / scipy / Pillow. Then N slots
(`slots`: an int, or auto = min(CPUs / slot_cpus, RAM GB / slot_ram_gb, max_slots)) each loop: claim the oldest-ish
`queue/pending/<rid>/` with READY (server-side move to `queue/claimed/<rid>`, then claim.json; between workers the smallest claim line
wins, Drive can let two moves succeed), fetch it, make sure the job's code snapshot is extracted (`cache/code/<hash>.tgz` ->
/content/r3d/code/<hash>/imageto3d), put source.glb + inputs.tgz into that tree, run reduce_runner.py there, and publish
`queue/done/<rid>/{result.tgz, result.json, run.log}` with ONE rclone copy, DONE last (a failure: `queue/failed/<rid>/{error.json,
run.log}`). Heartbeat `workers/<vm>.json` every `heartbeat_s`. `queue/pending/_PAUSE` = claim nothing new; /content/r3d/EXIT = finish
what is held, then leave. Never exits on its own otherwise (the manager stops idle runtimes).

The config (worker.json) is written by reduce_manager.py: {vm, queue, workers, cache, slots, slot_cpus, slot_ram_gb, max_slots, heartbeat_s,
poll_s, job_timeout_s, blender_version, blender_url, blender_cache, pip, apt, rclone}. Tests run this file on Windows / Linux with a fake
`rclone` (config `rclone` may be a list) and a fake runner (config `runner`, `python`, `blender` override the bootstrap).
"""
import hashlib
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import traceback
from pathlib import Path

CONFIG = Path(sys.argv[1] if len(sys.argv) > 1 else '/content/r3d/worker.json')
CFG = json.loads(CONFIG.read_text(encoding='utf-8'))
BASE = Path(CFG.get('base', '/content/r3d'))
LOG = BASE / 'worker.log'
EXIT_FLAG = BASE / 'EXIT'
_GD_FILE = Path(__file__).resolve().parent / 'gdrive_io.py'
_VER_FILES = [_GD_FILE, Path(__file__)] if _GD_FILE.is_file() else [Path(__file__)]
VERSION = hashlib.sha256(b''.join(p.read_bytes().replace(b'\r\n', b'\n') for p in _VER_FILES)).hexdigest()[:12]
RC = CFG.get('rclone', 'rclone')
RC = RC if isinstance(RC, list) else [RC]
USE_PYDRIVE = bool(CFG.get('drive_creds')) and 'rclone' not in CFG
_DRIVE_CLIENT = None
_DRIVE_LOCK = threading.Lock()
RC_FLAGS = ['--low-level-retries', '10', '--timeout', '60s', '--contimeout', '20s', '-q', '--retries', '3']
LOCK = threading.RLock()
STATE = {'state': 'bootstrap', 'since': None, 'jobs_done': 0, 'failed': 0, 'last_error': None, 'slots': {}, 'stopping': False}
CODE_LOCK, JOB_LOCKS = threading.Lock(), {}


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def log(text):
    line = f'{time.strftime("%m-%d %H:%M:%S")} {text}'
    with LOCK:
        BASE.mkdir(parents=True, exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')
    print(line, flush=True)


def run(command, timeout=None, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, **kwargs)


def _drive():
    global _DRIVE_CLIENT
    with _DRIVE_LOCK:
        if _DRIVE_CLIENT is None:
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import gdrive_io  # noqa: PLC0415
            _DRIVE_CLIENT = gdrive_io.DriveClient(CFG['drive_creds'])
        return _DRIVE_CLIENT


def rclone(*args, timeout=600, data=None, ok_missing=False, tries=3):
    """stdout of a Drive operation (pure-Python Drive v3 API on Colab, or rclone CLI in offline tests); RuntimeError on failure."""
    if USE_PYDRIVE:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import gdrive_io  # noqa: PLC0415
        last = ''
        for attempt in range(tries):
            try:
                return _drive().run_command(args, timeout=timeout, data=data)
            except gdrive_io.NotFoundError as exc:
                if ok_missing:
                    return None
                last = str(exc)
                break
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[-300:]
                if attempt + 1 < tries:
                    time.sleep(2 + 3 * attempt)
        raise RuntimeError(f'drive {args[0]} failed: {last}')
    last = ''
    for attempt in range(tries):
        try:
            proc = subprocess.run([*RC, *args, *RC_FLAGS], input=data, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            last = f'timeout after {timeout} s'
            continue
        if proc.returncode == 0:
            return proc.stdout
        last = (proc.stderr or proc.stdout).strip()[-300:]
        if ok_missing and (proc.returncode in (3, 4) or 'not found' in last.lower()):
            return None
        time.sleep(2 + 3 * attempt)
    raise RuntimeError(f'rclone {args[0]} failed: {last}')


def q(rel):
    return f'{CFG["queue"]}/{rel}'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def meminfo():
    out = {}
    try:
        with open('/proc/meminfo', encoding='utf-8') as handle:
            for line in handle:
                key, value = line.split(':', 1)
                out[key] = int(value.split()[0]) / 2**20       # GB
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------- bootstrap

def bootstrap():
    """Tools on this runtime; returns {blender, python}. Overrides in the config (tests) skip the matching step."""
    tools = {}
    if not USE_PYDRIVE and not CFG.get('rclone_ready') and not shutil.which(RC[0]):
        log('installing rclone')
        subprocess.run('curl -fsS https://rclone.org/install.sh | bash', shell=True, capture_output=True, timeout=600)
    if CFG.get('apt'):
        log('apt: ' + ' '.join(CFG['apt']))
        subprocess.run(['bash', '-c', 'export DEBIAN_FRONTEND=noninteractive; (apt-get install -y -q ' + ' '.join(CFG['apt'])
                        + ' || (apt-get update -q && apt-get install -y -q ' + ' '.join(CFG['apt']) + '))'],
                       capture_output=True, timeout=900)
    tools['blender'] = CFG.get('blender') or install_blender()
    tools['python'] = CFG.get('python') or install_venv()
    return tools


def install_blender():
    version, name = CFG['blender_version'], CFG['blender_cache']
    folder = BASE / 'blender' / name.replace('.tar.xz', '')
    exe = folder / 'blender'
    if exe.is_file():
        return str(exe)
    archive = BASE / name
    started = time.time()
    got = None
    try:
        got = rclone('copyto', f'{CFG["cache"]}/{name}', str(archive), timeout=1800, ok_missing=True, tries=2)
    except RuntimeError as error:
        log(f'blender cache unreadable ({error})')
    fresh = got is None or not archive.is_file()
    if fresh:
        log(f'downloading Blender {version} from {CFG["blender_url"]}')
        proc = subprocess.run(['curl', '-fsSL', '-o', str(archive), CFG['blender_url']], capture_output=True, text=True, timeout=1800)
        if proc.returncode != 0:
            raise RuntimeError(f'Blender download failed: {proc.stderr[-300:]}')
    log(f'Blender archive ready in {time.time() - started:.0f} s ({archive.stat().st_size / 1e6:.0f} MB); extracting')
    (BASE / 'blender').mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(['tar', '-xJf', str(archive), '-C', str(BASE / 'blender')], capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0 or not exe.is_file():
        raise RuntimeError(f'Blender extraction failed: {proc.stderr[-300:]}')
    if fresh:       # cache it for the next runtime (temp name first: a reader never sees half an archive)
        try:
            temp = f'{CFG["cache"]}/{name}.{CFG["vm"]}.partial'
            rclone('copyto', str(archive), temp, timeout=1800)
            rclone('moveto', temp, f'{CFG["cache"]}/{name}', timeout=600)
            log('Blender archive cached in Drive')
        except RuntimeError as error:
            log(f'could not cache the Blender archive: {error}')
    archive.unlink(missing_ok=True)
    text = run([str(exe), '-b', '--version'], timeout=300).stdout
    if version not in text:
        raise RuntimeError(f'Blender says {text.strip()[:120]!r}, expected {version}')
    log(f'Blender {version} installed in {time.time() - started:.0f} s')
    return str(exe)


def install_venv():
    venv = BASE / 'venv'
    python = venv / 'bin' / 'python'
    marker = venv / 'r3d_pip.json'
    wanted = sorted(CFG.get('pip') or [])
    if python.is_file() and marker.is_file() and json.loads(marker.read_text()) == wanted:
        return str(python)
    started = time.time()
    if not python.is_file():
        proc = run([sys.executable, '-m', 'venv', str(venv)], timeout=600)
        if proc.returncode != 0:
            run([sys.executable, '-m', 'pip', 'install', '-q', 'virtualenv'], timeout=600)
            proc = run([sys.executable, '-m', 'virtualenv', str(venv)], timeout=600)
            if proc.returncode != 0:
                raise RuntimeError(f'venv failed: {proc.stderr[-300:]}')
    proc = run([str(python), '-m', 'pip', 'install', '-q', '--disable-pip-version-check', *wanted], timeout=1800)
    if proc.returncode != 0:
        raise RuntimeError(f'pip install failed: {proc.stderr[-400:]}')
    check = run([str(python), '-c', 'import numpy, scipy, PIL; print(numpy.__version__, scipy.__version__, PIL.__version__)'], timeout=300)
    if check.returncode != 0:
        raise RuntimeError(f'venv check failed: {check.stderr[-300:]}')
    marker.write_text(json.dumps(wanted))
    log(f'venv ready in {time.time() - started:.0f} s: {check.stdout.strip()}')
    return str(python)


# --------------------------------------------------------------------------- heartbeat

def heartbeat_loop():
    while True:
        try:
            write_heartbeat()
        except Exception as error:  # noqa: BLE001
            log(f'heartbeat failed: {error}')
        time.sleep(float(CFG.get('heartbeat_s', 30)))


def write_heartbeat():
    with LOCK:
        slots = [dict(v, slot=k) for k, v in sorted(STATE['slots'].items())]
        busy = [s for s in slots if s.get('rid')]
        state = STATE['state']
        if state not in ('bootstrap', 'stopping'):
            state = 'busy' if busy else 'idle'
            if state != STATE.get('last_state'):
                STATE['since'] = now()
            STATE['last_state'] = state
        mem = meminfo()
        beat = {'vm': CFG['vm'], 'kind': 'reduce', 'state': state, 'since': STATE['since'], 'at': now(), 'version': VERSION,
                'jobs_done': STATE['jobs_done'], 'failed': STATE['failed'], 'last_error': STATE['last_error'],
                'rids': [s['rid'] for s in busy], 'slots': slots, 'cpus': os.cpu_count(),
                'ram_gb': round(mem.get('MemTotal', 0), 1), 'ram_free_gb': round(mem.get('MemAvailable', 0), 1),
                'load': round(os.getloadavg()[0], 2) if hasattr(os, 'getloadavg') else None, 'exiting': EXIT_FLAG.exists()}
    rclone('rcat', f'{CFG["workers"]}/{CFG["vm"]}.json', data=json.dumps(beat), timeout=120, tries=2)


def slot_set(slot, **fields):
    with LOCK:
        entry = STATE['slots'].setdefault(slot, {'state': 'idle', 'rid': None, 'since': now()})
        if fields.get('state') and fields['state'] != entry.get('state'):
            entry['since'] = now()
        entry.update(fields)


# --------------------------------------------------------------------------- claim

def pending():
    """(ready rids sorted by READY time, paused)."""
    out = rclone('lsjson', '-R', '--files-only', '--no-mimetype', q('pending'), '--include', '/*/READY', '--include', '/_PAUSE',
                 timeout=180, ok_missing=True, tries=2)
    rows = json.loads(out or '[]') if out is not None else []
    paused = any(r['Path'] == '_PAUSE' for r in rows)
    ready = sorted((r.get('ModTime', ''), r['Path'].split('/')[0]) for r in rows if r['Path'].endswith('/READY'))
    return [rid for _, rid in ready], paused


CLAIMING = set()


def claim(slot):
    """A rid this slot now owns, else None."""
    try:
        ready, paused = pending()
    except (RuntimeError, ValueError) as error:
        log(f'slot {slot}: listing failed ({error})')
        return None
    if paused or not ready:
        return None
    with LOCK:
        choices = [rid for rid in ready[:8] if rid not in CLAIMING]
        if not choices:
            return None
        rid = random.choice(choices)
        CLAIMING.add(rid)
    try:
        try:
            rclone('moveto', q(f'pending/{rid}'), q(f'claimed/{rid}'), timeout=300, tries=1)
        except RuntimeError:
            return None
        line = json.dumps({'vm': CFG['vm'], 'slot': slot, 'at': now(), 'nonce': random.randrange(1 << 30)}, sort_keys=True)
        rclone('rcat', q(f'claimed/{rid}/claim.json'), data=line + '\n', timeout=120)
        time.sleep(3)
        text = rclone('cat', q(f'claimed/{rid}/claim.json'), timeout=120, ok_missing=True) or ''
        lines = sorted(row.strip() for row in text.splitlines() if '"vm"' in row)
        if lines and lines[0] != line:
            log(f'slot {slot}: lost the claim of {rid} to {lines[0][:120]}')
            return None
        return rid
    except RuntimeError as error:
        log(f'slot {slot}: claim of {rid} failed ({error})')
        return None
    finally:
        with LOCK:
            CLAIMING.discard(rid)


# --------------------------------------------------------------------------- one job

def ensure_code(code):
    """/content/r3d/code/<hash>/imageto3d (extracted once per runtime)."""
    root = BASE / 'code' / code
    tree = root / 'imageto3d'
    with CODE_LOCK:
        if (root / '.complete').is_file():
            return tree
        temp = BASE / 'code' / f'{code}.tmp'
        shutil.rmtree(temp, ignore_errors=True)
        temp.mkdir(parents=True)
        archive = temp / 'code.tgz'
        rclone('copyto', f'{CFG["cache"]}/code/{code}.tgz', str(archive), timeout=900)
        with tarfile.open(archive) as tar:
            tar.extractall(temp)
        archive.unlink()
        shutil.rmtree(root, ignore_errors=True)
        os.replace(temp, root)
        (root / '.complete').write_text(now())
        log(f'code snapshot {code} extracted')
        return tree


def job_lock(name):
    with LOCK:
        return JOB_LOCKS.setdefault(name, threading.Lock())


def fetch(rid, work):
    """claimed/<rid> -> work/in, verified (job.json parses, source.glb matches its sha256); retried (Drive lists late)."""
    inbox = work / 'in'
    last = None
    for attempt in range(5):
        shutil.rmtree(inbox, ignore_errors=True)
        inbox.mkdir(parents=True)
        try:
            rclone('copy', q(f'claimed/{rid}'), str(inbox), '--exclude', 'claim.json', timeout=1800)
            job = json.loads((inbox / 'job.json').read_text(encoding='utf-8'))
            if not (inbox / 'inputs.tgz').is_file():
                raise RuntimeError('inputs.tgz missing')
            if (inbox / 'source.glb.gz').is_file():
                import gzip
                with gzip.open(inbox / 'source.glb.gz', 'rb') as packed, open(inbox / 'source.glb', 'wb') as raw:
                    shutil.copyfileobj(packed, raw, 1 << 20)
                (inbox / 'source.glb.gz').unlink()
            if sha256(inbox / 'source.glb') != job['source_sha256']:
                raise RuntimeError('source.glb does not match job.json')
            return job
        except (RuntimeError, OSError, ValueError, KeyError) as error:
            last = error
            time.sleep(5 + 10 * attempt)
    raise RuntimeError(f'inputs could not be fetched: {last}')


def kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        proc.kill()


def run_job(slot, rid, tools):
    work = BASE / 'jobs' / rid
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    started = time.time()
    kind, error, job, module = 'infra', None, None, None
    log_path = work / 'run.log'
    try:
        job = fetch(rid, work)
        tree = ensure_code(job['code'])
        module = tree / job['module_rel']
        with job_lock(job['module_rel'].rsplit('/', 2)[0]):
            if module.exists():
                shutil.rmtree(module, ignore_errors=True)
            module.mkdir(parents=True)
            with tarfile.open(work / 'in' / 'inputs.tgz') as tar:
                members = [m for m in tar.getmembers() if not (tree / m.name).exists() or m.name.endswith('swatches.json')]
                tar.extractall(tree, members=members)
            os.replace(work / 'in' / 'source.glb', module / 'source.glb')
        kind = 'job'
        env = dict(os.environ, BLENDER=tools['blender'], SEGMENT_FIRST_PYTHON=tools['python'], PYTHONUNBUFFERED='1')
        command = CFG.get('runner') or [tools['python'], str(tree / 'tools' / 'pixal3d_colab_pipeline' / 'reduce_runner.py')]
        command = [*command, str(work / 'in' / 'job.json')]
        slot_set(slot, state='running', rid=rid, step='processing')
        with open(log_path, 'w', encoding='utf-8') as handle:
            proc = subprocess.Popen(command, cwd=str(tree), env=env, stdout=handle, stderr=subprocess.STDOUT,
                                    start_new_session=hasattr(os, 'setsid'))
            try:
                code = proc.wait(timeout=float(CFG.get('job_timeout_s', 3600)))
            except subprocess.TimeoutExpired:
                kill_group(proc)
                proc.wait()
                kind = 'timeout'
                raise RuntimeError(f'processing took longer than {CFG.get("job_timeout_s", 3600)} s')
        if code != 0:
            raise RuntimeError(f'reduce_runner.py exited {code}')
        kind = 'infra'
        slot_set(slot, step='uploading')
        out = work / 'out'
        out.mkdir()
        with tarfile.open(out / 'result.tgz', 'w:gz', compresslevel=6) as tar:
            for path in sorted(module.iterdir()):
                if path.name != 'source.glb':
                    tar.add(path, arcname=path.name)
        steps = json.loads((module / 'colab_reduce_steps.json').read_text(encoding='utf-8'))
        shutil.copy2(log_path, out / 'run.log')
        result = {'rid': rid, 'vm': CFG['vm'], 'slot': slot, 'version': VERSION, 'code': job['code'], 'seconds': round(time.time() - started, 1),
                  'timings': steps.get('timings'), 'host': steps.get('host'), 'bytes': (out / 'result.tgz').stat().st_size,
                  'sha256': sha256(out / 'result.tgz'), 'remote_root': str(tree).replace('\\', '/'),
                  'started_at': time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(started)), 'finished_at': now()}
        (out / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        rclone('copy', str(out), q(f'done/{rid}'), timeout=1800)
        rclone('rcat', q(f'done/{rid}/DONE'), data=now() + '\n', timeout=120)
        rclone('purge', q(f'claimed/{rid}'), '--drive-use-trash=false', timeout=300, ok_missing=True)
        with LOCK:
            STATE['jobs_done'] += 1
        log(f'slot {slot}: {rid} done in {time.time() - started:.0f} s ({result["bytes"] / 1e6:.1f} MB result)')
    except Exception as exc:  # noqa: BLE001
        error = f'{type(exc).__name__}: {exc}'
        log(f'slot {slot}: {rid} failed ({kind}): {error}')
        try:
            tail = log_path.read_text(encoding='utf-8', errors='replace')[-4000:] if log_path.is_file() else traceback.format_exc()[-4000:]
            fail = work / 'fail'
            shutil.rmtree(fail, ignore_errors=True)
            fail.mkdir()
            if log_path.is_file():
                shutil.copy2(log_path, fail / 'run.log')
            (fail / 'error.json').write_text(json.dumps({'rid': rid, 'vm': CFG['vm'], 'slot': slot, 'kind': kind, 'error': error, 'at': now(),
                                                         'seconds': round(time.time() - started, 1), 'log_tail': tail}, indent=2))
            rclone('copy', str(fail), q(f'failed/{rid}'), timeout=600)
            rclone('purge', q(f'claimed/{rid}'), '--drive-use-trash=false', timeout=300, ok_missing=True)
        except Exception as again:  # noqa: BLE001  (the manager requeues a claim whose worker is not working on it)
            log(f'slot {slot}: could not report the failure of {rid}: {again}')
        with LOCK:
            STATE['failed'] += 1
            STATE['last_error'] = f'{rid}: {error}'[:300]
    finally:
        if module is not None:
            shutil.rmtree(module, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)


def slot_loop(slot, tools):
    slot_set(slot, state='idle', rid=None, step=None)
    while not EXIT_FLAG.exists():
        mem = meminfo().get('MemAvailable')
        if mem is not None and mem < float(CFG.get('slot_ram_gb', 10)) * 0.6:
            time.sleep(float(CFG.get('poll_s', 15)))
            continue
        slot_set(slot, state='claiming')
        rid = claim(slot)
        if not rid:
            slot_set(slot, state='idle', rid=None, step=None)
            time.sleep(float(CFG.get('poll_s', 15)) * (0.5 + random.random()))
            continue
        slot_set(slot, state='running', rid=rid, step='fetching')
        run_job(slot, rid, tools)
        slot_set(slot, state='idle', rid=None, step=None)
    slot_set(slot, state='exited', rid=None, step=None)


def slot_count():
    value = CFG.get('slots', 'auto')
    if isinstance(value, int) and value > 0:
        return value
    cpus = os.cpu_count() or 2
    ram = meminfo().get('MemTotal', 12)
    return max(1, min(cpus // int(CFG.get('slot_cpus', 2)), int(ram // float(CFG.get('slot_ram_gb', 10))), int(CFG.get('max_slots', 6))))


def main():
    pid_file = BASE / 'worker.pid'
    BASE.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))
    log(f'reduce worker {VERSION} starting on {CFG["vm"]} ({os.cpu_count()} CPUs, {meminfo().get("MemTotal", 0):.0f} GB)')
    threading.Thread(target=heartbeat_loop, name='heartbeat', daemon=True).start()
    tools = None
    for attempt in range(3):
        try:
            tools = bootstrap()
            break
        except Exception as error:  # noqa: BLE001
            with LOCK:
                STATE['last_error'] = f'bootstrap: {type(error).__name__}: {error}'[:300]
            log(f'bootstrap failed (try {attempt + 1}): {error}')
            time.sleep(10)
    if tools is None:
        with LOCK:
            STATE['state'] = 'stopping'
        write_heartbeat()
        log('bootstrap failed 3 times; idle until the manager stops this runtime')
        while True:
            time.sleep(60)
    n = slot_count()
    with LOCK:
        STATE['state'], STATE['since'] = 'idle', now()
        STATE['last_error'] = None
    log(f'bootstrap done: blender {tools["blender"]}, python {tools["python"]}; {n} slots')
    threads = [threading.Thread(target=slot_loop, args=(slot, tools), name=f'slot{slot}', daemon=True) for slot in range(1, n + 1)]
    for thread in threads:
        thread.start()
        time.sleep(2)
    for thread in threads:
        thread.join()
    with LOCK:
        STATE['state'] = 'stopping'
    write_heartbeat()
    log('EXIT flag: every slot finished; leaving')


if __name__ == '__main__':
    main()
