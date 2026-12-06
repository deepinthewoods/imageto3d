"""The Colab backend as the Queue tab shows it (`tripo` = `pixal3d_colab`; contract: tools/pixal3d_colab_pipeline/DESIGN.md).

    read(root, now=None)         the manager's `.codex_jobs/_batch/colab_status.json` normalised for display; a missing, unreadable, corrupt or
                                 partial file never raises (`file` = missing | corrupt | ok, `manager` = running | stale | not running)
    view(root, ctx, settings)    `colab` of GET /api/v2/queue: read() + whether the section is shown (the file exists or the `colab` service is
                                 enabled) + the state of the last "Stop Colab instances" run
    StopInstances                the Queue tab's "Stop Colab instances": `colab_manager.py stop-instances` as a one-shot on a worker thread (the
                                 colab service stopping never stops Colab runtimes by itself; the manager stops idle ones)

Read-only like the rest of the display code: nothing here writes a file. The file is written by tools/pixal3d_colab_pipeline/colab_manager.py every
loop (~30 s), so an `updated_at` older than STALE_AFTER_S means the manager is not running.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1]
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

STATUS_FILE = 'colab_status.json'
MANAGER_SCRIPT = 'tools/pixal3d_colab_pipeline/colab_manager.py'
STALE_AFTER_S = 120.0             # the manager loops every ~30 s: a status older than this was not written by a running manager
HEARTBEAT_STALE_S = 120.0         # a worker heartbeat (every 30 s) older than this is a stale runtime
EVENT_LIMIT = 10
BACKLOG_KEYS = ('staged', 'queued', 'generating', 'generated', 'downloading', 'failed')
STOP_TIMEOUT_S = 300
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def status_path(root) -> Path:
    return Path(root) / '.codex_jobs' / '_batch' / STATUS_FILE


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _num(value):
    return value if _number(value) else None


def _count(value) -> int:
    return int(value) if _number(value) and value >= 0 else 0


def _text(value, limit: int = 300) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value) if isinstance(value, (dict, list)) else str(value)
    return text if len(text) <= limit else text[:limit - 3] + '...'


def stamp(value) -> float | None:
    """Epoch seconds of an ISO timestamp (a trailing `Z` is UTC; a naive one is local time) or of a number; None when it is neither."""
    if _number(value):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace('Z', '+00:00')).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _age(value, now: float) -> float | None:
    at = stamp(value)
    return None if at is None else max(0.0, round(now - at, 1))


def module_of(qid) -> dict:
    """{set, module} of a queue id `<set>__<job_id>__<race>__<module>__s<seed>` (None fields for another shape)."""
    parts = qid.split('__') if isinstance(qid, str) else []
    if len(parts) >= 5:
        return {'set': parts[0], 'module': f'{parts[2]}/{parts[3]}'}
    return {'set': None, 'module': None}


def _instance(raw, now: float) -> dict | None:
    if not isinstance(raw, dict):
        return None
    age = _age(raw.get('heartbeat_at'), now)
    state = _text(raw.get('state'), 40) or 'unknown'
    qid = _text(raw.get('qid'), 200)
    return {'name': _text(raw.get('name'), 80) or '?', 'gpu': _text(raw.get('gpu'), 40), 'state': state, 'qid': qid, **module_of(qid),
            'since': _text(raw.get('since'), 40), 'heartbeat_at': _text(raw.get('heartbeat_at'), 40), 'heartbeat_age_s': age,
            'jobs_done': _count(raw.get('jobs_done')), 'last_error': _text(raw.get('last_error'), 200),
            # a runtime that is stopping is expected to be quiet; any other one without a recent heartbeat is stale (or was marked dead)
            'stale': state == 'dead' or (state != 'stopping' and (age is None or age > HEARTBEAT_STALE_S))}


def _state_counts(instances: list[dict]) -> dict:
    """{state: n} over the instances (the compact summary of a large fleet), plus `stale` when some runtimes have no heartbeat."""
    counts: dict[str, int] = {}
    for item in instances:
        counts[item['state']] = counts.get(item['state'], 0) + 1
    stale = sum(1 for item in instances if item['stale'])
    return counts | ({'stale': stale} if stale else {})


def _download(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    done, total = _num(raw.get('bytes')), _num(raw.get('total'))
    total = total if total and total > 0 else None
    return {'qid': _text(raw.get('qid'), 200), 'bytes': done, 'total': total,
            'percent': round(100 * done / total, 1) if done is not None and total else None}


def _event(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    return {'at': _text(raw.get('at'), 40), 'event': _text(raw.get('event'), 40) or '?', 'detail': _text(raw.get('detail'), 300)}


def _backlog(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {key: _count(raw.get(key)) for key in BACKLOG_KEYS}


def parse(raw, now: float) -> dict:
    """The normalised status of a parsed colab_status.json (`raw` may be anything: each field that is missing or has the wrong type is None / 0 / [])."""
    raw = raw if isinstance(raw, dict) else {}
    downloads = raw.get('downloads') if isinstance(raw.get('downloads'), dict) else {}
    instances = [i for i in (_instance(x, now) for x in raw.get('instances')) if i] if isinstance(raw.get('instances'), list) else []
    events = [e for e in (_event(x) for x in raw.get('events')) if e] if isinstance(raw.get('events'), list) else []
    until = stamp(raw.get('capacity_backoff_until'))
    return {'updated_at': _text(raw.get('updated_at'), 40), 'age_s': _age(raw.get('updated_at'), now), 'pid': raw.get('pid') if isinstance(raw.get('pid'), int) else None,
            'mode': _text(raw.get('mode'), 40), 'paused_reason': _text(raw.get('paused_reason')),
            'balance': _num(raw.get('balance')), 'rate_hourly': _num(raw.get('rate_hourly')), 'cu_reserve': _num(raw.get('cu_reserve')),
            'instances': instances, 'backlog': _backlog(raw.get('backlog')),
            'downloads': {'active': [d for d in (_download(x) for x in downloads.get('active')) if d] if isinstance(downloads.get('active'), list) else [],
                          'window': _text(downloads.get('window'), 40), 'bwlimit': _text(downloads.get('bwlimit'), 40),
                          # `enabled` false = deferred on purpose (Queue setting colab_downloads): results stay in Drive; None = an older manager
                          'enabled': downloads.get('enabled') if isinstance(downloads.get('enabled'), bool) else None,
                          'waiting': _count(downloads.get('waiting')) if _number(downloads.get('waiting')) else None},
            'setting': _text(raw.get('setting'), 40), 'max_instances': _count(raw.get('max_instances')) or None,
            'orphans': [_text(x, 200) for x in raw.get('orphans')[:50] if isinstance(x, str)] if isinstance(raw.get('orphans'), list) else [],
            'instance_states': _state_counts(instances),
            'capacity_backoff_until': _text(raw.get('capacity_backoff_until'), 40),
            'capacity_backoff_s': round(until - now) if until is not None and until > now else None,
            'events': events[-EVENT_LIMIT:]}


def read(root, now: float | None = None) -> dict:
    """`{file, error, manager, ...parse()}` of the status file. `file`: missing (never written: the manager never ran) | corrupt (unreadable or not
    a JSON object) | ok. `manager`: running (fresh `updated_at`) | stale (older than STALE_AFTER_S, or no usable time) | not running (no file)."""
    now = time.time() if now is None else now
    path = status_path(root)
    try:
        text = path.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return parse(None, now) | {'file': 'missing', 'error': None, 'manager': 'not running'}
    except OSError as exc:
        return parse(None, now) | {'file': 'corrupt', 'error': f'{path.name} cannot be read ({type(exc).__name__}: {exc})', 'manager': 'not running'}
    try:
        raw = json.loads(text)
    except ValueError as exc:
        return parse(None, now) | {'file': 'corrupt', 'error': f'{path.name} is not valid JSON ({exc}); the manager rewrites it every loop', 'manager': 'not running'}
    if not isinstance(raw, dict):
        return parse(None, now) | {'file': 'corrupt', 'error': f'{path.name} does not hold a JSON object', 'manager': 'not running'}
    out = parse(raw, now)
    return out | {'file': 'ok', 'error': None, 'manager': 'running' if out['age_s'] is not None and out['age_s'] <= STALE_AFTER_S else 'stale'}


def view(root, ctx: dict | None = None, settings: dict | None = None, now: float | None = None) -> dict:
    """`colab` of GET /api/v2/queue. `show` = the status file exists (it is written by every manager run) or the `colab` service is enabled,
    or the processing stage (`reduce`) has something to show. `reduce` = read_reduce(): the Colab CPU processing stage (REDUCE.md)."""
    status = read(root, now)
    enabled = bool(((settings or {}).get('services') or {}).get('colab'))
    stop = (ctx or {}).get('colab_stop')
    location = (settings or {}).get('reduce_location') or 'local'
    reduce = read_reduce(root, now)
    reduce |= {'show': reduce['file'] != 'missing' or location == 'colab_cpu', 'location': location,
               'max_instances_setting': (settings or {}).get('colab_cpu_max_instances')}
    # the layer builds on Colab CPU (tools/layers/COLAB.md): the same status layout, written by layers_manager.py (a thread of the colab service)
    layer_location = (settings or {}).get('layer_location') or 'local'
    layers = read_reduce(root, now, LAYERS_STATUS_FILE)
    layers |= {'show': layer_location != 'local' or bool(layers['instances']) or any(layers['backlog'].values()), 'location': layer_location,
               'max_instances_setting': (settings or {}).get('colab_layer_instances')}
    return status | {'show': status['file'] != 'missing' or enabled or reduce['show'] or layers['show'], 'service_enabled': enabled,
                     'stop': stop.view() if stop else None, 'tripo_mode': (settings or {}).get('tripo'), 'reduce': reduce, 'layers': layers}


# ------------------------------------------------------------------------------------------------------------------------ processing on Colab CPU

REDUCE_STATUS_FILE = 'colab_reduce_status.json'
LAYERS_STATUS_FILE = 'colab_layers_status.json'       # the layer builds on Colab CPU: the same layout (layers_manager.LayersManager)
REDUCE_BACKLOG_KEYS = ('staged', 'uploading', 'queued', 'processing', 'processed', 'downloading', 'failed')


def _transfer(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    done, total = _num(raw.get('bytes')), _num(raw.get('total'))
    total = total if total and total > 0 else None
    return {'qid': _text(raw.get('qid'), 200), 'bytes': done, 'total': total, 'elapsed_s': _num(raw.get('elapsed_s')),
            'percent': round(100 * done / total, 1) if done is not None and total else None}


def _reduce_instance(raw, now: float) -> dict | None:
    base = _instance(raw, now)
    if base is None:
        return None
    slots = [{'slot': s.get('slot'), 'state': _text(s.get('state'), 40), 'rid': _text(s.get('rid'), 200), 'step': _text(s.get('step'), 40),
              'since': _text(s.get('since'), 40)} for s in raw.get('slots') if isinstance(s, dict)] if isinstance(raw.get('slots'), list) else []
    return base | {'slots': slots, 'busy_slots': sum(1 for s in slots if s['rid']), 'cpus': _num(raw.get('cpus')), 'ram_gb': _num(raw.get('ram_gb')),
                   'ram_free_gb': _num(raw.get('ram_free_gb')), 'load': _num(raw.get('load')), 'failed': _count(raw.get('failed')),
                   'version': _text(raw.get('version'), 40)}


def parse_reduce(raw, now: float) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    uploads = raw.get('uploads') if isinstance(raw.get('uploads'), dict) else {}
    downloads = raw.get('downloads') if isinstance(raw.get('downloads'), dict) else {}
    stats = raw.get('stats') if isinstance(raw.get('stats'), dict) else {}
    backlog = raw.get('backlog') if isinstance(raw.get('backlog'), dict) else {}
    instances = [i for i in (_reduce_instance(x, now) for x in raw.get('instances')) if i] if isinstance(raw.get('instances'), list) else []
    events = [e for e in (_event(x) for x in raw.get('events')) if e] if isinstance(raw.get('events'), list) else []
    last = []
    for row in (stats.get('last') if isinstance(stats.get('last'), list) else [])[-10:]:
        if isinstance(row, dict):
            timings = row.get('timings') if isinstance(row.get('timings'), dict) else {}
            last.append({'qid': _text(row.get('rid'), 200), **module_of(row.get('rid')), 'vm': _text(row.get('vm'), 40),
                         'seconds': _num(row.get('seconds')), 'total_s': _num(timings.get('total_s')), 'reduce_s': _num(timings.get('reduce_s')),
                         'build_s': _num(timings.get('build_s')),
                         'split_s': _num(timings.get('split_s')), 'align_s': _num(timings.get('align_s')),
                         'winding_s': _num(timings.get('winding_s')), 'max_child_rss_mb': _num(row.get('max_child_rss_mb')),
                         'at': _text(row.get('at'), 40)})
    return {'updated_at': _text(raw.get('updated_at'), 40), 'age_s': _age(raw.get('updated_at'), now), 'mode': _text(raw.get('mode'), 40),
            'paused_reason': _text(raw.get('paused_reason')), 'setting': _text(raw.get('setting'), 40), 'runtime': _text(raw.get('runtime'), 40),
            'cu_per_hour': _num(raw.get('cu_per_hour')), 'max_instances': _count(raw.get('max_instances')) or None,
            'balance': _num(raw.get('balance')), 'instances': instances, 'instance_states': _state_counts(instances),
            'backlog': {key: _count(backlog.get(key)) for key in REDUCE_BACKLOG_KEYS},
            'uploads': {'active': [t for t in (_transfer(x) for x in uploads.get('active')) if t] if isinstance(uploads.get('active'), list) else [],
                        'window': _text(uploads.get('window'), 40), 'bwlimit': _text(uploads.get('bwlimit'), 40)},
            'downloads': {'active': [t for t in (_transfer(x) for x in downloads.get('active')) if t] if isinstance(downloads.get('active'), list) else [],
                          'enabled': downloads.get('enabled') if isinstance(downloads.get('enabled'), bool) else None,
                          'waiting': _count(downloads.get('waiting')), 'window': _text(downloads.get('window'), 40),
                          'bwlimit': _text(downloads.get('bwlimit'), 40)},
            'stats': {'modules': _count(stats.get('modules')), 'mean_s': _num(stats.get('mean_s')), 'runtime_h': _num(stats.get('runtime_h')),
                      'cu_spent': _num(stats.get('cu_spent')), 'cu_per_module': _num(stats.get('cu_per_module')), 'last': last},
            'backoff_until': _text(raw.get('backoff_until'), 40), 'events': events[-EVENT_LIMIT:], 'batch': _batch(raw.get('batch'))}


def _batch(raw) -> dict:
    """The manager's batching decision for new CPU runtimes (reduce_manager.batch_ready): `waiting` = a runtime is held back until the backlog
    reaches `min_batch`, the upstream drains or the oldest module waited `max_wait_min`; `detail` says why ("backlog 3 < 8, upstream busy ...")."""
    raw = raw if isinstance(raw, dict) else {}
    upstream = raw.get('upstream') if isinstance(raw.get('upstream'), dict) else {}
    return {'min_batch': _count(raw.get('min_batch')) or None, 'max_wait_min': _num(raw.get('max_wait_min')), 'backlog': _count(raw.get('backlog')),
            'waiting': raw.get('waiting') is True, 'decision': _text(raw.get('decision'), 20), 'detail': _text(raw.get('detail'), 300),
            'oldest_wait_s': _num(raw.get('oldest_wait_s')),
            'upstream': {'drained': upstream.get('drained') if isinstance(upstream.get('drained'), bool) else None,
                         'why': _text(upstream.get('why'), 300)}}


def read_reduce(root, now: float | None = None, name: str = REDUCE_STATUS_FILE) -> dict:
    """The processing stage's `.codex_jobs/_batch/colab_reduce_status.json` (written by reduce_manager.py, a thread of the colab service) normalised
    like read(): `file` missing | corrupt | ok, `manager` running | stale | not running. `name` = LAYERS_STATUS_FILE reads the layer build
    stage's status the same way."""
    now = time.time() if now is None else now
    path = Path(root) / '.codex_jobs' / '_batch' / name
    try:
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return parse_reduce(None, now) | {'file': 'missing', 'error': None, 'manager': 'not running'}
    except (OSError, ValueError) as exc:
        return parse_reduce(None, now) | {'file': 'corrupt', 'error': f'{path.name}: {type(exc).__name__}: {exc}'[:300], 'manager': 'not running'}
    if not isinstance(raw, dict):
        return parse_reduce(None, now) | {'file': 'corrupt', 'error': f'{path.name} does not hold a JSON object', 'manager': 'not running'}
    out = parse_reduce(raw, now)
    return out | {'file': 'ok', 'error': None, 'manager': 'running' if out['age_s'] is not None and out['age_s'] <= STALE_AFTER_S else 'stale'}


# ------------------------------------------------------------------------------------------------------------------------ stop instances

def _run_stop(root) -> tuple[int, str, str]:
    """`colab_manager.py stop-instances` (stops every `p3dc-*` Colab session; the manager's own sessions only)."""
    script = Path(root) / MANAGER_SCRIPT
    if not script.is_file():
        return 127, '', f'{MANAGER_SCRIPT} does not exist yet'
    run = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(script), 'stop-instances'], cwd=str(root), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         encoding='utf-8', errors='replace', timeout=STOP_TIMEOUT_S, creationflags=NO_WINDOW)
    return run.returncode, run.stdout or '', run.stderr or ''


class StopInstances:
    """The Queue tab's "Stop Colab instances": one run of `colab_manager.py stop-instances` on a worker thread. A second request while one runs is
    refused ({ok: false, status: busy}); the outcome is `view()['last']` and a queue event. `run` is injectable (tests never start a process)."""

    def __init__(self, root, run=None) -> None:
        self.root = Path(root)
        self.run = run or _run_stop
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.last: dict | None = None
        self.started: float | None = None
        self.finished: float | None = None

    def request(self) -> dict:
        with self.lock:
            if self.thread and self.thread.is_alive():
                return {'ok': False, 'status': 'busy', 'message': 'stopping the Colab instances is already in progress'}
            self.started, self.finished = time.time(), None
            self.thread = threading.Thread(target=self._work, name='colab-stop', daemon=True)
            self.thread.start()
        return {'ok': True, 'status': 'running', 'pending': True}

    def _work(self) -> None:
        try:
            code, out, err = self.run(self.root)
            tail = ' '.join((out.strip() or err.strip()).split())[-300:]
            self.last = ({'status': 'ok', 'message': tail or 'the Colab instances were stopped'} if code == 0
                         else {'status': 'error', 'exit': code, 'message': tail or f'colab_manager.py stop-instances exited with {code}'})
        except Exception as exc:  # noqa: BLE001  (the one-shot never takes the server down)
            self.last = {'status': 'error', 'message': f'{type(exc).__name__}: {exc}'[:300]}
        self.last['at'] = time.time()
        self.finished = self.last['at']
        try:
            import taskqueue
            taskqueue.for_root(self.root).event('op', f'colab_stop_instances: {self.last["status"]} {self.last["message"]}'[:500])
        except Exception:  # noqa: BLE001
            pass

    def view(self) -> dict:
        return {'running': bool(self.thread and self.thread.is_alive()), 'started': self.started, 'finished': self.finished, 'last': self.last}
