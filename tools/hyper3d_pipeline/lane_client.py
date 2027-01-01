"""File protocol of the Hyper3D multi-tab lane (LANE.md). stdlib only: convert_job.py and convert_queue.py load this file by path
(this folder never joins their sys.path), lane.py imports it.

Under `<root>/.codex_jobs/_batch/hyper3d_lane/`:
  requests/<rid>.json   one per module that is queued for the lane or in one of its tabs
                        {rid, key, job, out, views, allow_paid, accept_preview, queued_at, by_pid, interrupted}
  lane.lock             OS byte lock held by the ONE lane process for its whole life (its pid is written at the start)
  stop                  {pid, create_time, why, time}: the named lane opens no new tab, finishes its tabs and exits
  status.json           the lane's heartbeat (slots, gate, tabs)
  events.log, lane.log  the lane's events / its stdout and stderr
Per module: `<out>/hyper3d_lane.json` = the lane's last RESULT for it, {rid, state: exported | failed, error, at}.

A module is "in the lane" exactly while its request file exists. The lane writes the result first and removes the request after it,
so a reader never sees neither. `rid` = `<set>__<job_id>__<race>__<module>` (the last four folders of the module output).

The Queue setting `hyper3d_parallel` (1 to 10, default 1 = no lane) is read from `.codex_jobs/_app/settings.json` by `parallel()`.
"""
import contextlib
import importlib.util
import json
import os
import re
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SETTING = 'hyper3d_parallel'
MAX_PARALLEL = 10
RESULT = 'hyper3d_lane.json'
STATES = ('exported', 'failed')
BACKLOG_FACTOR = 2      # the worker keeps at most BACKLOG_FACTOR x N requests outstanding (N in tabs, the rest queued behind them)


def _load_tripo(name):
    """tools/tripo_pipeline/<name>.py (stdlib-only helpers), by path under its own module name so it never shadows anything."""
    spec = importlib.util.spec_from_file_location(f'hyper3d_lane_{name}', HERE.parent / 'tripo_pipeline' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


claim_lock = _load_tripo('claim_lock')     # try_lock / release_lock: the OS byte lock
portable = _load_tripo('portable')         # pid_alive


# --------------------------------------------------------------------------- paths, json

def lane_dir(root=None):
    return Path(ROOT if root is None else root) / '.codex_jobs' / '_batch' / 'hyper3d_lane'


def requests_dir(root=None):
    return lane_dir(root) / 'requests'


def lock_path(root=None):
    return lane_dir(root) / 'lane.lock'


def stop_path(root=None):
    return lane_dir(root) / 'stop'


def status_path(root=None):
    return lane_dir(root) / 'status.json'


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path, data):
    """Atomic: a complete temp file replaces `path`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    temp.write_text(json.dumps(data, indent=2, default=str) + '\n', encoding='utf-8')
    os.replace(temp, path)


def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


# --------------------------------------------------------------------------- the setting

def parallel(root=None):
    """The Queue setting `hyper3d_parallel`: how many Hyper3D tabs may be in flight. 1 (the serial path, no lane) when the file or
    the key is missing or the value is not an integer from 1 to MAX_PARALLEL."""
    value = (read_json(Path(ROOT if root is None else root) / '.codex_jobs' / '_app' / 'settings.json') or {}).get(SETTING)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_PARALLEL:
        return 1
    return value


def backlog_cap(slots):
    return BACKLOG_FACTOR * max(1, int(slots))


# --------------------------------------------------------------------------- requests and results

def rid_for(out):
    """`<set>__<job_id>__<race>__<module>` from the last four folders of the module output."""
    parts = Path(out).resolve().parts[-4:]
    return '__'.join(re.sub(r'[^A-Za-z0-9_.-]', '_', str(p)) for p in parts)


def request_path(root, out):
    return requests_dir(root) / f'{rid_for(out)}.json'


def waiting(root, out):
    """The module is in the lane (queued or in a tab): its request file exists."""
    return request_path(root, out).exists()


def enqueue(root, out, views, key=None, job=None, allow_paid=False, accept_preview=False, **extra):
    """Queue the module output `out` for the lane (idempotent: an existing request is kept as it is). Any earlier result of the
    module is removed first, so a reader that finds no request finds the result of THIS request or none. Returns (rid, created)."""
    path = request_path(root, out)
    if path.exists():
        return path.stem, False
    clear_result(out)
    payload = {'rid': path.stem, 'key': key, 'job': job, 'out': str(Path(out).resolve()),
               'views': str(Path(views).resolve()) if views is not None else None,
               'allow_paid': bool(allow_paid), 'accept_preview': bool(accept_preview),
               'queued_at': time.time(), 'queued': stamp(), 'by_pid': os.getpid(), 'interrupted': 0}
    for k, v in extra.items():
        if v is not None:
            payload[k] = v
    write_json(path, payload)
    return path.stem, True


def pending(root=None):
    """The requests, oldest first. An unreadable file is skipped (it is being replaced, or damaged: the lane reports it)."""
    found = []
    try:
        paths = sorted(requests_dir(root).glob('*.json'))
    except OSError:
        return found
    for path in paths:
        data = read_json(path)
        if data and data.get('out'):
            found.append({**data, 'rid': path.stem, 'path': str(path)})
    return sorted(found, key=lambda r: (r.get('queued_at') or 0, r['rid']))


def pending_count(root=None):
    try:
        return sum(1 for _ in requests_dir(root).glob('*.json'))
    except OSError:
        return 0


def result(out):
    """The lane's last result for the module, {state: exported | failed, error, ...}, else None."""
    data = read_json(Path(out) / RESULT)
    return data if data and data.get('state') in STATES else None


def write_result(out, state, error=None, **extra):
    write_json(Path(out) / RESULT, {'rid': rid_for(out), 'state': state, 'error': error, 'at': stamp(), **extra})


def clear_result(out):
    try:
        (Path(out) / RESULT).unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- the module lock (convert_job.py's)

def module_lock_path(out):
    """`models/<set>/<job>/.module_locks/<race>__<module>.lock` of the module output `out`: the lock convert_job.py takes while it
    converts a module (a file holding the holder's pid). The lane holds it while the module is in one of its tabs, so everything
    that asks "is this module being converted" (convert_job.claim_module, convert_queue.free_modules, the preview app's set
    actions) sees a module in a tab as busy without knowing about the lane."""
    out = Path(out)
    return out.parent.parent / '.module_locks' / f'{out.parent.name}__{out.name}.lock'


def module_lock_holder(out):
    """The live pid named by the module lock, else None (no lock, unreadable, or its holder is dead)."""
    try:
        holder = int(module_lock_path(out).read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None
    return holder if portable.pid_alive(holder) else None


def claim_module_lock(out):
    """Take the module lock for this process (= convert_job.claim_module: an atomic link of a complete temp file; a dead
    holder's lock is taken over). True when this process holds it now, False when another live process does."""
    lock = module_lock_path(out)
    lock.parent.mkdir(parents=True, exist_ok=True)
    temp = lock.with_name(f'{lock.name}.{os.getpid()}')
    temp.write_text(str(os.getpid()), encoding='utf-8')
    try:
        for _ in range(2):
            try:
                os.link(temp, lock)
                return True
            except FileExistsError:
                holder = module_lock_holder(out)
                if holder == os.getpid():
                    return True
                if holder:
                    return False
                with contextlib.suppress(OSError):
                    lock.unlink()
        return False
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def release_module_lock(out):
    """Remove the module lock when this process holds it."""
    if module_lock_holder(out) == os.getpid():
        with contextlib.suppress(OSError):
            module_lock_path(out).unlink()


# --------------------------------------------------------------------------- the lane's instance lock

@contextlib.contextmanager
def try_lane_lock(root=None, owner=False):
    """Try to take `lane.lock` without waiting; yields True while held (released on exit), False when a lane (or another probe)
    holds it. The kernel frees it when its holder dies; the file is never deleted. `owner` (the lane process only): the holder's
    pid is written at the start of the file, for lane_pid."""
    path = lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o666), 'r+b')
    try:
        if not claim_lock.try_lock(handle):
            yield False
            return
        try:
            if owner:
                handle.seek(0)
                handle.truncate()
                handle.write(f'pid {os.getpid()} since {stamp()}\n'.encode())
                handle.flush()
            yield True
        finally:
            claim_lock.release_lock(handle)
    finally:
        handle.close()


def lane_alive(root=None):
    """A lane process holds `lane.lock` right now (a probe: the lock is taken and released when it is free)."""
    path = lock_path(root)
    if not path.exists():
        return False
    try:
        handle = open(path, 'r+b')
    except OSError:
        return False
    try:
        if claim_lock.try_lock(handle):
            claim_lock.release_lock(handle)
            return False
        return True
    finally:
        handle.close()


def lane_pid(root=None):
    """The pid the lock file names (information only; lane_alive is the authority)."""
    try:
        words = lock_path(root).read_text(errors='replace').split()
        return int(words[1]) if words[:1] == ['pid'] else None
    except (OSError, ValueError, IndexError):
        return None


def active(root=None):
    """Requests are being served or will be: the setting is above 1, or a lane is alive (it finishes what it has)."""
    return parallel(root) > 1 or lane_alive(root)


def holds(root, out):
    """The worker must leave the module alone: its request exists and a lane serves (or will serve) it."""
    return waiting(root, out) and active(root)


def cancel(root, out):
    """Withdraw the module's request when NO lane is alive: done under `lane.lock`, so no lane can start and open a tab for it in
    between. True when the request is gone (or was not there); False when a lane holds the lock (the request stays)."""
    with try_lane_lock(root) as held:
        if not held:
            return False
        try:
            request_path(root, out).unlink()
        except FileNotFoundError:
            pass
        return True


# --------------------------------------------------------------------------- stop request, status, start

def request_stop(root=None, why=''):
    """Ask the lane that is alive now to drain: no new tab, its open tabs run to their end, then it exits. Names that process (the
    pid in its lock file), so a lane started later does not read it as its own. Returns the pid, None when no lane is alive."""
    if not lane_alive(root):
        return None
    pid = lane_pid(root)
    write_json(stop_path(root), {'pid': pid, 'why': why, 'time': stamp()})
    return pid


def stop_requested(root=None, pid=None):
    """The stop file names `pid` (default: this process)."""
    data = read_json(stop_path(root))
    return bool(data) and data.get('pid') == (os.getpid() if pid is None else pid)


def clear_stale_stop(root=None):
    """Remove a stop file that names another process than the lane alive now (the one it named has gone)."""
    data = read_json(stop_path(root))
    if stop_path(root).exists() and not (data and lane_alive(root) and data.get('pid') == lane_pid(root)):
        try:
            stop_path(root).unlink()
        except OSError:
            pass


def status(root=None):
    return read_json(status_path(root))


def command(python, root=None):
    return [str(python), '-X', 'utf8', '-u', str(HERE / 'lane.py'), 'run', '--root', str(Path(ROOT if root is None else root))]


def spawn(python, root=None, env=None):
    """Start the lane detached (it outlives a worker restart and finishes what it has), stdout / stderr appended to `lane.log`.
    The caller checked `lane_alive` first; a second lane would only find the lock held and leave. Returns the pid."""
    folder = lane_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW, NOT DETACHED_PROCESS: the lane gets its own hidden console that its
    # console children (witness, geckodriver, powershell) inherit instead of Windows Terminal opening tabs for each one.
    kwargs = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt'
              else {'start_new_session': True})
    with open(folder / 'lane.log', 'ab') as log:
        log.write(f'=== {stamp()} lane started by pid {os.getpid()}\n'.encode())
        log.flush()
        proc = subprocess.Popen(command(python, root), cwd=str(Path(ROOT if root is None else root)), stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, env=env, **kwargs)
    return proc.pid
