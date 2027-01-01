"""The Mirror in Aligned lane of the v2 preview app (user 2026-12-10): the fast mirror builds of tools/layers/layer_mirror.py.

A mirror build takes seconds (no fit, no fill, no cut: it mirrors the layers a unit's layer build already published), so it does NOT go
through the layer-build queue (taskqueue lane `layers`): it must never wait behind the minutes-long builds there, and it never makes them
wait either. This module is its own small lane instead: ONE worker thread per server process, one mirror build at a time, each a child
process `python tools/layers/layer_mirror.py <module>/layers --lod L --side S --snap P [--source-variant hand]` (the builder publishes
under the layer builder's publish lock of that folder, so it never races a layer build or an approval).

    request(root, module, lod, variant, choice, source_build_id, retry=False) -> 'queued' | 'building' | 'failed' | 'done'
    state(module, lod, variant, choice, source_build_id) -> {'status': 'queued' | 'building' | 'failed', 'error'} | None
    ensure_set(root, info)        the orchestrator's reconcile hook: a wanted mirror build that is missing (its source was rebuilt) is requested

The state is in memory only (a derived cache like the queue: after a restart the reconcile step requests what is missing again). A failed
build is remembered for its exact input (source build id, side, snap, the code's hash) and not started again by itself; `retry=True` (the
user picking the side again) starts it again. Only a writing server gets here: a read-only one refuses every POST and runs no orchestrator.
"""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import builds  # noqa: E402

DONE_MEMO = 120               # seconds a published build is not requested again by the reconcile hook (never a loop on a build nobody can read)
TIMEOUT = 600                 # seconds: a mirror build takes about 10; a hung child never blocks the lane for ever
ARGV = None                   # tests: a function (module, lod, variant, choice) -> argv replacing the real command
_LOCK = threading.Lock()
_JOBS: dict[tuple, dict] = {}
_QUEUE: deque = deque()
_THREAD: threading.Thread | None = None


def _key(module: Path, lod: str, variant: str | None, choice: dict, source_build_id: str | None) -> tuple:
    return (str(Path(module).resolve()), str(lod), variant or '', choice.get('side') or '', choice.get('legs') or '',
            choice.get('arms') or '', float(choice['snap']), str(source_build_id), builds.lmir().code_hash())


def default_argv(module: Path, lod: str, variant: str | None, choice: dict) -> list[str]:
    argv = [sys.executable, str(builds.LAYER_MIRROR_PY), str(Path(module) / 'layers'), '--lod', str(lod), '--snap', f"{choice['snap']:.1f}"]
    if choice.get('side'):
        argv += ['--side', choice['side']]
    else:
        if choice.get('legs'):
            argv += ['--legs', choice['legs']]
        if choice.get('arms'):
            argv += ['--arms', choice['arms']]
    return argv + (['--source-variant', variant] if variant else [])


def state(module: Path, lod: str, variant: str | None, choice: dict, source_build_id: str | None) -> dict | None:
    """What the lane knows about this exact mirror build: {'status': 'queued' | 'building' | 'failed', 'error', 'time'} or None (nothing)."""
    with _LOCK:
        job = _JOBS.get(_key(module, lod, variant, choice, source_build_id))
        return {k: job.get(k) for k in ('status', 'error', 'time')} if job and job['status'] != 'done' else None


def open_sets(root: Path) -> dict[str, tuple[int, int]]:
    """{set_name: (running, queued)} for open mirror jobs of `root` (display badge only)."""
    target = Path(root).resolve()
    out: dict[str, list[int]] = {}
    with _LOCK:
        for job in _JOBS.values():
            st = job.get('status')
            if st not in ('queued', 'building'):
                continue
            try:
                if Path(job['root']).resolve() != target:
                    continue
                rel = Path(job['module']).resolve().relative_to(target / 'models')
                sname = rel.parts[0]
            except (KeyError, ValueError, IndexError, OSError):
                continue
            cnt = out.setdefault(sname, [0, 0])
            cnt[0 if st == 'building' else 1] += 1
    return {k: (v[0], v[1]) for k, v in out.items()}


def request(root: Path, module: Path, lod: str, variant: str | None, choice: dict, source_build_id: str | None, retry: bool = False) -> str:
    """Make sure this mirror build is on its way. Returns its lane status. A failed one is only started again with `retry`."""
    global _THREAD
    key = _key(module, lod, variant, choice, source_build_id)
    with _LOCK:
        job = _JOBS.get(key)
        if job and job['status'] == 'done' and time.time() - job['time'] > DONE_MEMO:
            job = None                                              # (published a while ago and missing again: make it again)
        if job and (job['status'] in ('queued', 'building') or not retry):
            return job['status']
        _JOBS[key] = {'status': 'queued', 'error': None, 'time': time.time(), 'root': Path(root), 'module': Path(module), 'lod': str(lod),
                      'variant': variant, 'choice': dict(choice)}
        _QUEUE.append(key)
        if _THREAD is None or not _THREAD.is_alive():
            _THREAD = threading.Thread(target=_work, name='mirror-lane', daemon=True)
            _THREAD.start()
    return 'queued'


def _run(job: dict) -> str | None:
    """Run one mirror build; the error text, None when it published (or was current)."""
    argv = (ARGV or default_argv)(job['module'], job['lod'], job['variant'], job['choice'])
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=TIMEOUT, cwd=str(builds.REPO),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        return f'the mirror build did not finish in {TIMEOUT} s'
    except OSError as exc:
        return f'the mirror build could not start: {exc}'
    result = None
    for line in reversed((done.stdout or '').strip().splitlines()):
        try:
            result = json.loads(line)
            break
        except ValueError:
            continue
    if isinstance(result, dict) and result.get('status') in ('ok', 'current'):
        return None
    if isinstance(result, dict) and result.get('error'):
        return str(result['error'])[:600]
    return ('the mirror build failed: ' + ((done.stderr or done.stdout or '').strip()[-500:] or f'exit code {done.returncode}'))[:600]


def _work() -> None:
    global _THREAD
    while True:
        with _LOCK:
            if not _QUEUE:
                _THREAD = None
                return
            key = _QUEUE.popleft()
            job = _JOBS.get(key)
            if not job or job['status'] != 'queued':
                continue
            job['status'] = 'building'
        try:
            error = _run(job)
        except Exception as exc:  # noqa: BLE001  (the lane never dies of one build)
            error = f'{type(exc).__name__}: {exc}'
        with _LOCK:
            if error:
                job.update({'status': 'failed', 'error': error, 'time': time.time()})
            else:
                job.update({'status': 'done', 'error': None, 'time': time.time()})
        try:
            import catalog
            catalog.invalidate()
        except Exception:  # noqa: BLE001
            pass


def idle() -> bool:
    """Nothing queued or building (tests wait for this)."""
    with _LOCK:
        return not _QUEUE and not any(job['status'] in ('queued', 'building') for job in _JOBS.values())


def reset() -> None:
    """Forget every finished / failed job (tests)."""
    with _LOCK:
        for key in [k for k, job in _JOBS.items() if job['status'] in ('failed', 'done')]:
            del _JOBS[key]


def ensure_set(root: Path, info: dict) -> list[str]:
    """The reconcile hook: request every mirror build of the set that is wanted (the race's Mirror in Aligned is on), whose source build is
    published, and that is not there (never made, or its source build was rebuilt since) or was made by older mirror code and is not the
    build an Aligned approval froze. Failed ones are left alone. Returns the unit keys requested."""
    out = []
    for key, part in sorted((info.get('mirror_parts') or {}).items()):
        mirror = part['mirror']
        if mirror['status'] not in ('none', 'outdated') or not part['source'].get('build_id') or part['source']['status'] not in builds.BUILT:
            continue
        if request(root, mirror['module'], mirror['lod'], mirror['variant'], mirror['choice'], part['source']['build_id']) == 'queued':
            out.append(key)
    return out
