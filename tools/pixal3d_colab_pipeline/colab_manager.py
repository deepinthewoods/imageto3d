"""The `colab` service of the pixal3d_colab backend: submits ahead, scales Colab runtimes, downloads results (DESIGN.md).

  colab_manager.py run [--interval S] [--once]         the daemon (single instance: .codex_jobs/_batch/colab_manager.lock)
  colab_manager.py status                              print .codex_jobs/_batch/colab_status.json
  colab_manager.py download [--bwlimit 500k]           download every generated result now (whatever the setting says), then exit
  colab_manager.py upgrade-workers [--force]           hand every running runtime over to the current worker script
  colab_manager.py stop-instances                      stop every `p3dc-*` Colab session
  colab_manager.py build-cache [--kind gpu|cpu] [--runtime T] [--cache NAME]   (re)build a Drive build cache (~26 min on an L4)

Each loop of `run` (config `loop_interval_s`; slow transfers and `colab new` run in worker threads with timeouts, so one
hung rclone / colab call never freezes the loop):

  a. submit ahead    only while the Queue setting `tripo` (.codex_jobs/_app/settings.json) is `pixal3d_colab`: every
                     unconverted module of a listed, owner-agreed staged job (convert_list.pending_jobs) that has no
                     studio_submission.json and no live module lock is staged under the module lock (colab_backend.submit);
                     staged modules are uploaded to the Drive queue.
  b. remote sync     one listing of queue/ and workers/; colab_state.json follows (queued -> generating -> generated / failed).
  c. scaling         worker slots wanted = ceil((pending + claimed) / backlog_per_instance), at most max_instances runtimes,
                     GPU types tried in the order of config `gpus` (a refusal backs off that type only; README "Worker
                     slots and GPU types"); runtimes reporting another worker version are upgraded in place; up to
                     `start_parallel` starts at once (max_instances: the Queue setting `colab_max_instances`, 1-32, else config),
                     within `max_cu_per_hour` and
                     only while `balance - cu_reserve > 0`; no capacity / the account limit (412) back off; an idle or dead worker's
                     runtime is stopped and a dead worker's claims go back to pending. Only `p3dc-*` sessions are touched.
  d. downloads       oldest generated module first: download, sha256 check, rotation, glb_pixal3d.glb, record `exported`,
                     state `downloaded`, then the remote done/<qid> is removed.
  e. failures        queue/failed/<qid> -> state `failed` (an infrastructure error is requeued once).
  f. status          .codex_jobs/_batch/colab_status.json and colab_events.log.

Gating (DESIGN.md "Gating"): CONVERT_HOLD and the manual pauses (modes Pause conversions / Pause all, a manual PAUSE file)
stop submissions, uploads, instance starts and downloads, and tell the workers to claim nothing new (queue/pending/_PAUSE);
the automatic user-active pause does not (Colab does not load this PC's GPU). Sync, idle stops and the status always run.

Test / manual options of `run`: --root DIR (another checkout or a scratch folder: its own registry, lock, status), --namespace
NAME (a private queue in Drive: <remote_root>/ns/NAME), --max-instances N, --no-submit-ahead, --exit-when-done (leave once
no module is in flight), --stop-on-exit (stop this manager's `p3dc-*` sessions when leaving).
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import signal
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _path in (HERE, ROOT / 'tools' / 'pixal3d_pipeline', ROOT / 'tools' / 'tripo_pipeline'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
import pixal3d_backend as pb  # noqa: E402
import colab_backend as cb  # noqa: E402
import colab_transport  # noqa: E402
from colab_transport import TransportError, heredoc  # noqa: E402

SETTING_VALUE = 'pixal3d_colab'
IDLE_REASONS = ('user active', 'user active (views keep running)')   # = tools/preview/v2/modes.py IDLE_REASONS (the fallback gate)
PAUSE_MODES = ('pause', 'pause-conversions', 'monsters-only')
LOCK_OFFSET = 1 << 20          # the single-instance byte lock (same convention as pipeline_supervisor.py / claim_lock.py)
MISSING_TICKS = 3              # consecutive syncs a queued module may be absent from Drive before it is uploaded again
GONE_TICKS = 2                 # consecutive syncs a claim's worker may be absent before the claim goes back to pending
WORKER = 'worker_slots.sh'    # the worker's file name on a runtime (/content/p3dc/worker_slots.sh; upgrade.sh installs new/<this>)
WORKER_SOURCE = 'worker_split.sh'   # its source here: remote/worker_split.sh (slots + the GPU/CPU split). remote/worker_slots.sh and
#                                     remote/worker.sh are the earlier workers, kept only because a manager process started before
#                                     a change reads its own source file from disk at every launch / upgrade
CLI_NOTES = ('inputs staged', 'requeued by hand')   # states written by a colab_backend CLI call that uploads by itself
QID = re.compile(r'^[A-Za-z0-9_.-]+$')
# Colab reclaims a runtime whose Jupyter kernel is idle (seen 2026-11-26: every runtime driven only over `colab ssh` ended
# ~21 min after its allocation, with no kernel at all). This cell runs for ever in the runtime's kernel (the CLI gives up
# after a few silent seconds and closes its websocket; the kernel keeps executing) and prints once a minute, so the kernel
# stays `busy` with a fresh `last_activity`.
KEEPALIVE = ('import time as _p3dc_time\n'
             "print('P3DC_KEEPALIVE started', flush=True)\n"
             'while True:\n'
             '    _p3dc_time.sleep(60)\n'
             "    print('.', end='', flush=True)\n")
KEEPALIVE_MARK = 'P3DC_KEEPALIVE started'


def iso(stamp=None):
    return datetime.fromtimestamp(time.time() if stamp is None else stamp).astimezone().isoformat(timespec='seconds')


def parse_time(text):
    """Seconds since the epoch of an ISO time (the workers write UTC with `Z`); None when unreadable."""
    try:
        value = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def in_window(window, moment=None):
    """Whether the local time is inside "HH:MM-HH:MM" (may wrap midnight); None / unreadable = always."""
    match = re.fullmatch(r'\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*', str(window or ''))
    if not match:
        return True
    start, end = int(match[1]) * 60 + int(match[2]), int(match[3]) * 60 + int(match[4])
    moment = datetime.now() if moment is None else moment
    minute = moment.hour * 60 + moment.minute
    return start <= minute < end if start <= end else (minute >= start or minute < end)


# --------------------------------------------------------------------------- gate and setting

def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def app_settings(root):
    """The preview app's Queue settings (.codex_jobs/_app/settings.json); {} when absent or unreadable."""
    data = read_json(Path(root) / '.codex_jobs' / '_app' / 'settings.json')
    return data if isinstance(data, dict) else {}


def queue_setting(root):
    """The Queue setting `tripo` of the preview app (None when unset or unreadable)."""
    return app_settings(root).get('tripo')


def _fallback_manual_pause(root):
    """Without tools/preview/v2/modes.py: a pause mode, or a PAUSE file that covers conversions for a reason other than the
    user-active rule (an unreadable file counts)."""
    batch = cb.batch_dir(root)
    mode = read_json(batch / 'supervisor_mode.json')
    if (batch / 'supervisor_mode.json').exists() and (not isinstance(mode, dict) or mode.get('mode') in PAUSE_MODES):
        return f'mode {mode.get("mode") if isinstance(mode, dict) else "unreadable"}'
    if (batch / 'PAUSE').exists():
        pause = read_json(batch / 'PAUSE')
        if not isinstance(pause, dict):
            return 'unreadable PAUSE file'
        scope = pause.get('scope')
        if (not isinstance(scope, list) or 'conversions' in scope) and pause.get('reason') not in IDLE_REASONS:
            return str(pause.get('reason') or 'PAUSE file')
    return None


def gate(root):
    """Why Colab work is paused, else None: CONVERT_HOLD, or a MANUAL pause of conversions (tools/preview/v2/modes.py
    `manual_pause`: the pause modes, a manual PAUSE file, a supervisor pause that is not the idle rule). The automatic
    user-active pause is not a reason. An unreadable mode file pauses (nothing says whether conversions are paused)."""
    root = Path(root)
    hold = cb.batch_dir(root) / 'CONVERT_HOLD'
    if hold.exists():
        data = read_json(hold)
        return f'CONVERT_HOLD: {(data.get("reason") if isinstance(data, dict) else None) or "conversion hold"}'
    try:
        v2 = str(ROOT / 'tools' / 'preview' / 'v2')
        if v2 not in sys.path:
            sys.path.insert(0, v2)
        import modes  # noqa: PLC0415
        mode, pause, own = modes.pause_state(root)
        problem = modes.mode_unreadable(mode)
        if problem:
            return f'manual pause unknown: {problem}'
        manual = modes.manual_pause(root, mode, pause, own)
        return f'manual pause: {manual["reason"]}' if manual else None
    except Exception:  # noqa: BLE001  (the app's module is missing or failed: the plain reading of the files)
        reason = _fallback_manual_pause(root)
        return f'manual pause: {reason}' if reason else None


# --------------------------------------------------------------------------- single instance

def held_by(beat):
    """The qids a worker's heartbeat says it holds (slot workers list `qids`; the one-job worker has only `qid`)."""
    beat = beat or {}
    held = set(beat.get('qids') or [])
    if beat.get('qid'):
        held.add(beat['qid'])
    return held


class Corrupt(Exception):
    """A download that arrived but is not the file the worker made (sha256 mismatch)."""


class InstanceLock:
    """.codex_jobs/_batch/colab_manager.lock: the pid as text plus an OS byte lock far past it (released by the kernel when
    the holder dies), probed like the supervisor's and the view runner's lock."""

    def __init__(self, path):
        self.path, self.handle = Path(path), None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, 'a+')
        if not _try_lock(handle):
            handle.close()
            return False
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self.handle = handle
        return True

    def release(self):
        if self.handle:
            try:
                _release_lock(self.handle)
            except OSError:
                pass
            self.handle.close()
            self.handle = None

    def holder(self):
        """The pid text of a held lock, '' when nobody holds it."""
        if not self.path.exists():
            return ''
        with open(self.path, 'r+') as handle:
            if _try_lock(handle):
                _release_lock(handle)
                return ''
            handle.seek(0)
            try:
                return handle.read().strip() or '?'
            except OSError:
                return '?'


def _try_lock(handle):
    if os.name == 'nt':
        import msvcrt
        handle.seek(LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        finally:
            handle.seek(0)
        return True
    import fcntl
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _release_lock(handle):
    if os.name == 'nt':
        import msvcrt
        handle.seek(LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.seek(0)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_UN)


# --------------------------------------------------------------------------- remote snapshot

class Remote:
    """One listing of the Drive queue: {qid: {file names}} per folder, the heartbeat files and the pause marker."""

    def __init__(self, rows):
        self.pending, self.claimed, self.done, self.failed = {}, {}, {}, {}
        self.post, self.posting = {}, {}                           # the GPU/CPU split: generated, waiting for / in post-processing
        self.workers, self.paused, self.help, self.sizes = {}, False, False, {}   # workers: name -> modtime of its heartbeat file
        folders = {'pending': self.pending, 'claimed': self.claimed, 'done': self.done, 'failed': self.failed,
                   'post': self.post, 'posting': self.posting}
        for row in rows:
            parts = row['path'].split('/')
            if parts[0] == 'workers' and len(parts) == 2 and parts[1].endswith('.json'):
                self.workers[parts[1][:-5]] = row.get('modtime')
            elif parts[0] == 'queue' and len(parts) == 3 and parts[1:] == ['pending', '_PAUSE']:
                self.paused = True
            elif parts[0] == 'queue' and len(parts) == 3 and parts[1:] == ['post', '_HELP']:
                self.help = True
            elif parts[0] == 'queue' and len(parts) >= 4 and parts[1] in folders:
                folders[parts[1]].setdefault(parts[2], set()).add('/'.join(parts[3:]))
                self.sizes[row['path']] = row.get('size', 0)

    def ready(self):
        return {qid for qid, files in self.pending.items() if 'READY' in files}

    def finished(self):
        return {qid for qid, files in self.done.items() if 'DONE' in files}

    def errors(self):
        return {qid for qid, files in self.failed.items() if 'error.json' in files}

    def post_ready(self):
        return {qid for qid, files in self.post.items() if 'READY' in files}

    def everything(self):
        return set(self.pending) | set(self.claimed) | set(self.done) | set(self.failed) | set(self.post) | set(self.posting)


# --------------------------------------------------------------------------- the manager

class Manager:
    def __init__(self, root=None, config=None, transport=None, threads=True, submit_ahead=True, clock=time.time,
                 max_instances=None, downloads=None):
        self.root = Path(ROOT if root is None else root)
        self.config = config or cb.load_config()
        self.transport = transport or colab_transport.Transport(self.config)
        self.threads, self.allow_submit_ahead, self.clock = threads, submit_ahead, clock
        self.max_override, self.downloads_override = max_instances, downloads     # CLI overrides of the two Queue settings
        self.hb_modtime = {}               # name -> modtime of the heartbeat file last read (unchanged = not read again)
        self.batch = cb.batch_dir(self.root)
        self.status_file, self.events_file = self.batch / 'colab_status.json', self.batch / 'colab_events.log'
        self.state_file = self.batch / 'colab_manager_state.json'
        self.prefix = self.config.get('session_prefix', 'p3dc-')
        self.lock = threading.RLock()
        self.tasks = {}                    # key -> thread (or True in inline mode while it runs)
        self.events = deque(maxlen=40)
        self.once = set()                  # event keys already reported (cleared when the condition ends)
        saved = read_json(self.state_file, {}) or {}
        self.backoff = {str(k): float(v) for k, v in (saved.get('gpu_backoff') or {}).items() if isinstance(v, (int, float))}
        if not self.backoff and saved.get('capacity_backoff_until'):   # a state file of the one-GPU manager: its backoff was the L4's
            self.backoff[self.config.get('gpu', 'L4')] = float(saved['capacity_backoff_until'])
        self.measured = dict(saved.get('measured_cu_per_hour') or {})  # gpu -> CU/h measured from `colab usage` around an allocation
        self.stats = {g: dict(v) for g, v in (saved.get('gpu_stats') or {}).items() if isinstance(v, dict)}   # gpu -> {modules, busy_s}
        self.mstats = {g: dict(v) for g, v in (saved.get('module_stats') or {}).items() if isinstance(v, dict)}   # gpu -> result.json sums
        self.counted = set(saved.get('counted') or [])   # qids whose result.json is in mstats (done/ stays in Drive until downloaded)
        self.instances = dict(saved.get('instances') or {})      # name -> {started_at (epoch), gpu}
        self.heartbeats = {}               # name -> the last heartbeat read
        self.hb_seen = {}                  # name -> (heartbeat `at`, local time when it last changed)
        self.first_seen = {}               # name -> local time a session was first seen
        self.stopping = set()
        self.missing, self.gone, self.claims, self.claim_since = {}, {}, {}, {}
        self.downloads = {}                # qid -> {qid, out, total, started}
        self.download_fails = {}
        self.submit_errors = {}
        self.own_staged = set()            # qids this manager staged itself (uploaded at once)
        self.upgrades = {}                 # name -> when the current worker was last pushed to a runtime with another version
        self.keepalive = {}                # name -> {'at': when the keepalive cell was last sent, 'ok': it reported starting}
        self.booted_at = self.clock()       # adopted runtimes: their first heartbeat says whether the keepalive cell still runs
        self.touched = {}                  # name -> when this manager last opened a connection to it (colab ssh / exec)
        self.touch_ok = {}                 # name -> (when the last touch task ended, whether it worked)
        self.ping_at, self.pinged = -1e18, {}   # Colab tunnel keep-alive: last round, name -> (local time, answer)
        self.orphans = []
        self.balance = self.rate = None
        self.usage_at = 0
        self.last_remote = 0
        self.sessions = None
        self.remote = None
        self.stop_requested = False

    # ------------------------------------------------------------------ settings (the app's file first, then config.json)
    def max_instances(self):
        if self.max_override is not None:
            return max(0, int(self.max_override))
        value = app_settings(self.root).get('colab_max_instances')
        if isinstance(value, bool) or not isinstance(value, int):
            value = self.config.get('max_instances', 2)
        return max(0, min(int(value), 32))

    def downloads_enabled(self):
        if self.downloads_override is not None:
            return bool(self.downloads_override)
        value = app_settings(self.root).get('colab_downloads')
        return value if isinstance(value, bool) else bool(self.config.get('download_enabled', False))

    # ------------------------------------------------------------------ GPU types (config `gpus`, `gpu_profiles`)
    def gpus(self):
        """The GPU types to ask for, in order of preference (config `gpus`; the one-GPU config `gpu` without it)."""
        value = self.config.get('gpus')
        return [str(g) for g in value] if isinstance(value, list) and value else [self.config.get('gpu', 'L4')]

    def profile(self, gpu):
        return (self.config.get('gpu_profiles') or {}).get(gpu) or {}

    def cpu_types(self):
        """The CPU runtime types for the post queue (config `cpu_types`, in order of preference); none without the split."""
        value = self.config.get('cpu_types') if self.config.get('post_split') else None
        return [str(t) for t in value] if isinstance(value, list) else []

    def is_cpu(self, kind):
        return kind in self.cpu_types() or bool(self.profile(kind).get('cpu'))

    def cu_per_hour(self, gpu):
        """Compute units per hour of one runtime: the profile, else the rate measured at an allocation, else `gpu_cu_per_hour` for
        the primary GPU, else `unknown_cu_per_hour` (deliberately high, so the hourly budget stays safe)."""
        value = self.profile(gpu).get('cu_per_hour') or self.measured.get(gpu)
        if not value and gpu == self.config.get('gpu', 'L4'):
            value = self.config.get('gpu_cu_per_hour')
        return float(value or self.config.get('unknown_cu_per_hour', 10.0))

    def slot_setting(self, gpu=None):
        """P3DC_SLOTS for a runtime of this GPU: an int, or 'auto' (the worker decides from the GPU's VRAM, CPUs and RAM);
        0 for a CPU runtime (post slots only)."""
        gpu = gpu or self.gpus()[0]
        if self.is_cpu(gpu):
            return 0
        value = self.profile(gpu).get('worker_slots')
        if value is None:
            value = self.config.get('worker_slots', 'auto')
        return 'auto' if value == 'auto' else max(1, int(value))

    def expected_slots(self, gpu):
        """The slots a runtime of this GPU is counted with before its heartbeat says how many it has (a CPU runtime: post
        slots)."""
        if self.is_cpu(gpu):
            value = self.profile(gpu).get('post_slots')
            return max(1, int(value)) if isinstance(value, int) else max(1, int(self.profile(gpu).get('expected_slots') or 1))
        setting = self.slot_setting(gpu)
        if setting != 'auto':
            return setting
        if self.config.get('post_split'):                  # the GPU lane: one generation at a time, two on a big GPU
            return max(1, int(self.profile(gpu).get('split_expected_slots') or 1))
        return max(1, int(self.profile(gpu).get('expected_slots') or 1))

    def gpu_of(self, name):
        return (self.instances.get(name) or {}).get('gpu') or (self.heartbeats.get(name) or {}).get('gpu') or self.gpus()[0]

    def slots_of(self, name):
        """Generation slots of a GPU runtime, post slots of a CPU runtime (from its heartbeat; local post slots never count)."""
        beat = self.heartbeats.get(name) or {}
        if beat.get('slots'):
            want = ('post',) if self.is_cpu(self.gpu_of(name)) else ('gpu',)
            return len([slot for slot in beat['slots'] if (slot.get('kind') or 'gpu') in want])
        if beat and 'version' not in beat and beat.get('state') in ('idle', 'busy'):
            return 1                                       # the one-job worker
        return self.expected_slots(self.gpu_of(name))

    def set_backoff(self, gpu, seconds=None):
        with self.lock:
            seconds = self.config.get('capacity_backoff_s', 600) if seconds is None else seconds
            self.backoff[gpu] = max(self.backoff.get(gpu, 0), self.clock() + seconds)
        return self.backoff[gpu]

    def blocked_until(self, types=None):
        """When a runtime of some GPU type (or of `types`) may be asked for again; 0 while one may be asked for now."""
        now = self.clock()
        untils = [self.backoff.get(gpu, 0) for gpu in (types or self.gpus())]
        if not untils:
            return 0
        return 0 if any(until <= now for until in untils) else min(untils)

    @property
    def backoff_until(self):           # the one-GPU name, kept for callers and tests
        return self.blocked_until()

    def account(self, name, previous, beat):
        """gpu_stats: modules finished and seconds spent busy per GPU type, from two successive heartbeats of one worker."""
        if not previous or previous.get('version') != beat.get('version'):
            return                                         # a new worker: its counter starts again
        stats = self.stats.setdefault(self.gpu_of(name), {'modules': 0, 'busy_s': 0.0})
        before, after = parse_time(previous.get('at')), parse_time(beat.get('at'))
        if previous.get('state') == 'busy' and before and after and 0 < after - before < 3600:
            stats['busy_s'] = round(stats.get('busy_s', 0) + after - before, 1)
        # what this runtime type produces: a CPU runtime post-processes (posts_done), a GPU runtime generates (`generated` of a
        # split-capable worker, else jobs_done)
        field = 'posts_done' if self.is_cpu(self.gpu_of(name)) else 'generated' if 'generated' in beat else 'jobs_done'
        done = int(beat.get(field) or 0) - int(previous.get(field) or 0)
        if done > 0:
            stats['modules'] = stats.get('modules', 0) + done

    def count_results(self, remote):
        """Read the result.json of modules newly in done/ (a few per loop, in a worker thread) into the per-GPU module stats."""
        finished = remote.finished()
        with self.lock:
            self.counted &= finished | set(self.downloads)        # forget what left Drive (downloaded)
        todo = sorted(finished - self.counted)[:int(self.config.get('stats_reads_per_loop', 40))]
        if todo and not self.active('stats'):
            self.spawn('stats', self.count_task, todo)

    def count_task(self, qids):
        for qid, result in zip(qids, self.pool_map(lambda q: self.read_remote_json(f'queue/done/{q}/result.json'), qids)):
            if not result:
                continue
            gpu = result.get('gpu') or 'unknown'
            with self.lock:
                if qid in self.counted:
                    continue
                self.counted.add(qid)
                row = self.mstats.setdefault(gpu, {})
                add = lambda key, value: row.__setitem__(key, round(row.get(key, 0) + float(value or 0), 1))  # noqa: E731
                add('results', 1)
                if result.get('split'):
                    add('gpu_n', 1)
                    add('gpu_s', result.get('gpu_seconds'))
                    where = 'local' if result.get('post_where') == 'local' else \
                        'cpu' if self.is_cpu(str(result.get('post_gpu'))) else 'other_gpu'
                    add(f'post_{where}_n', 1)
                    add(f'post_{where}_s', result.get('post_seconds'))
                else:
                    add('whole_n', 1)
                    add('whole_s', result.get('seconds'))

    def gpu_stats(self):
        """Per runtime type: modules and busy seconds from the heartbeats (effective s/module, CU/module of the runtime itself)
        and, from result.json, the GPU-lane and post times (post local / spilled to a CPU runtime / taken by another GPU) and the
        CU/module including the share of CPU-runtime time for the spilled post work."""
        out = {}
        cpu_cost = sum(self.cu_per_hour(t) * float((self.stats.get(t) or {}).get('busy_s') or 0) / 3600 for t in self.stats if self.is_cpu(t))
        cpu_posts = sum(int((self.stats.get(t) or {}).get('modules') or 0) for t in self.stats if self.is_cpu(t))
        cu_per_cpu_post = cpu_cost / cpu_posts if cpu_posts else None
        mean = lambda row, key: round(row[key + '_s'] / row[key + '_n'], 1) if row.get(key + '_n') else None  # noqa: E731
        for gpu in sorted(set(self.gpus()) | set(self.cpu_types()) | set(self.stats) | set(self.mstats)):
            stats = self.stats.get(gpu) or {}
            modules, busy = int(stats.get('modules') or 0), float(stats.get('busy_s') or 0)
            each = busy / modules if modules else None
            row = self.mstats.get(gpu) or {}
            cu = self.cu_per_hour(gpu) * each / 3600 if each else None
            spilled = row.get('post_cpu_n', 0) / row['gpu_n'] if row.get('gpu_n') else 0
            entry = {'modules': modules, 'busy_s': round(busy), 'seconds_per_module': round(each, 1) if each else None,
                     'cu_per_hour': round(self.cu_per_hour(gpu), 2), 'cu_per_hour_measured': self.measured.get(gpu),
                     'cu_per_module': round(cu, 3) if cu else None}
            if not self.is_cpu(gpu) and row:
                entry.update({'results': int(row.get('results', 0)), 'whole_s': mean(row, 'whole'), 'gpu_lane_s': mean(row, 'gpu'),
                              'post_local_s': mean(row, 'post_local'), 'post_local_n': int(row.get('post_local_n', 0)),
                              'post_cpu_s': mean(row, 'post_cpu'), 'post_cpu_n': int(row.get('post_cpu_n', 0)),
                              'post_other_gpu_n': int(row.get('post_other_gpu_n', 0)),
                              'cu_per_module_total': round(cu + spilled * cu_per_cpu_post, 3) if cu and cu_per_cpu_post is not None
                              else round(cu, 3) if cu and not spilled else None})
            if self.is_cpu(gpu):
                entry['cu_per_post'] = round(cu_per_cpu_post, 4) if cu_per_cpu_post is not None else None
            out[gpu] = entry
        return out

    def pool_map(self, function, items):
        """[function(item)] for small Drive reads, a few at a time (32 heartbeats one after the other would take minutes)."""
        items = list(items)
        if not self.threads or len(items) < 2:
            return [function(item) for item in items]
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
        with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
            return list(pool.map(function, items))

    # ------------------------------------------------------------------ small helpers
    def event(self, name, detail='', once=None):
        """Append an event (status + colab_events.log). `once`: a key; the same key is not reported again until clear()."""
        if once is not None:
            if once in self.once:
                return
            self.once.add(once)
        stamp = datetime.now()
        with self.lock:
            self.events.append({'at': iso(stamp.timestamp()), 'event': name, 'detail': detail})
            try:
                self.batch.mkdir(parents=True, exist_ok=True)
                with self.events_file.open('a', encoding='utf-8') as handle:
                    handle.write(f'{stamp:%m-%d %H:%M:%S} {name} {detail}\n')
            except OSError:
                pass
        print(f'{stamp:%m-%d %H:%M:%S} {name} {detail}', flush=True)

    def clear(self, once):
        self.once.discard(once)

    def spawn(self, key, function, *args):
        """Run `function(*args)` in a worker thread unless a task with this key is running (inline when threads are off)."""
        with self.lock:
            if key in self.tasks:
                return False
            self.tasks[key] = True

        def body():
            try:
                function(*args)
            except Exception as error:  # noqa: BLE001  (a task never takes the manager down)
                self.event('ERROR', f'{key}: {type(error).__name__}: {error}')
            finally:
                with self.lock:
                    self.tasks.pop(key, None)
        if not self.threads:
            body()
            return True
        thread = threading.Thread(target=body, name=key, daemon=True)
        with self.lock:
            self.tasks[key] = thread
        thread.start()
        return True

    def active(self, prefix):
        with self.lock:
            return [key for key in self.tasks if key.startswith(prefix)]

    def save_state(self):
        with self.lock:
            data = {'capacity_backoff_until': self.blocked_until(), 'gpu_backoff': self.backoff, 'instances': self.instances,
                    'measured_cu_per_hour': self.measured, 'gpu_stats': self.stats, 'module_stats': self.mstats,
                    'counted': sorted(self.counted)}
        try:
            cb.write_json(self.state_file, data)
        except OSError:
            pass

    # ------------------------------------------------------------------ local modules in flight
    def entries(self):
        """{qid: {'out': Path, 'state': dict}} of the registered modules; a registration whose module is gone is dropped."""
        out = {}
        for path in sorted(cb.registry_dir(self.root).glob('*.json')):
            data = read_json(path)
            if not isinstance(data, dict) or not data.get('out_dir'):
                continue
            qid, folder = path.stem, Path(data['out_dir'])
            state = cb.read_state(folder)
            if state is None or state.get('qid') != qid:
                if not folder.exists() or (folder / cb.STATE).exists() or time.time() - path.stat().st_mtime > 60:
                    self.event('DROPPED', f'{qid}: its module folder no longer holds this submission; left in Drive if queued')
                    cb.unregister(self.root, qid)
                continue
            out[qid] = {'out': folder, 'state': state}
        return out

    # ------------------------------------------------------------------ a. submit ahead
    def candidates(self):
        """[(views_dir, out_dir, lock, label)] of the modules to submit: listed, owner-agreed staged jobs under MAX_TRIES
        failures (convert_list / convert_queue rules), unconverted, without a record and without a live module lock."""
        v2 = str(ROOT / 'tools' / 'preview' / 'v2')
        if v2 not in sys.path:
            sys.path.insert(0, v2)
        import convert_list  # noqa: PLC0415  (lazy: the preview app's module, which imports convert_queue for the owner check)
        import convert_job  # noqa: PLC0415   (lock_holder / claim_module: the module locks convert_job.py takes)
        out = []
        for job in convert_list.pending_jobs(self.root):
            if convert_list.fails(self.root, job['job']) >= convert_list.MAX_TRIES:
                continue
            folder = self.root / job['stage'] / job['job']
            record = convert_list._record(folder)
            if not record:
                continue
            base = self.root / 'models' / str(record.get('set', '')) / str(record.get('job_id', ''))
            for race, module in convert_list._unconverted(self.root, record):
                target, views = base / race / module, folder / race / module
                if (target / cb.RECORD).exists() or not (views / 'front.png').is_file():
                    continue
                lock = base / '.module_locks' / f'{race}__{module}.lock'
                if convert_job.lock_holder(lock):
                    continue
                out.append((views, target, lock, f'{job["job"]} {race}/{module}'))
        return out

    def submit_ahead(self):
        import convert_job  # noqa: PLC0415
        done = 0
        for views, target, lock, label in self.candidates():
            if done >= self.config.get('submit_per_loop', 4):
                break
            if label in self.submit_errors:
                continue
            if not convert_job.claim_module(lock):
                continue
            try:
                if (target / cb.RECORD).exists():      # submitted by a convert_job between the scan and the lock
                    continue
                cb.submit(views, target, config=self.config, transport=self.transport, root=self.root, do_upload=False)
                self.own_staged.add((cb.read_state(target) or {}).get('qid'))
                done += 1
                self.event('SUBMIT', label)
            except pb.Stop as error:
                self.submit_errors[label] = str(error)
                self.event('SUBMIT-ERROR', f'{label}: {error}')
            finally:
                if convert_job.lock_holder(lock) == os.getpid():
                    lock.unlink(missing_ok=True)
        return done

    def upload_task(self, qid, out):
        try:
            cb.upload(out, self.config, self.transport, self.root)
            self.event('QUEUED', f'{qid} ({((cb.read_state(out) or {}).get("history") or [{}])[-1].get("note") or ""})')
            self.clear(f'upload:{qid}')
        except TransportError as error:
            self.event('UPLOAD-RETRY', f'{qid}: {error}', once=f'upload:{qid}')
        except pb.Stop as error:
            cb.set_state(out, 'failed', 'upload impossible', error=str(error))
            self.event('FAILED', f'{qid}: {error}')

    def uploads(self, entries, remote):
        """Upload staged modules. One this manager staged goes at once; one staged by a convert_job is left to its own
        upload for `staged_retry_s` first."""
        for qid, entry in entries.items():
            state = entry['state']
            if state.get('state') != 'staged':
                continue
            if remote is not None and qid in remote.ready() | set(remote.claimed) | remote.finished():
                continue    # already up there: the sync moves the state on
            note = (state.get('history') or [{}])[-1].get('note')
            own = qid in self.own_staged or note not in CLI_NOTES    # staged by this manager (submit ahead, requeue, lost)
            age = time.time() - (parse_time(state.get('updated_at')) or 0)
            if (own or age >= self.config.get('staged_retry_s', 600)) \
                    and len(self.active('upload:')) < max(1, int(self.config.get('upload_parallel', 4))):
                self.spawn(f'upload:{qid}', self.upload_task, qid, entry['out'])

    # ------------------------------------------------------------------ b. + e. remote sync
    def snapshot(self):
        return Remote(self.transport.listing())

    def read_remote_json(self, rel):
        try:
            text = self.transport.read_text(rel)
            data = json.loads(text) if text else None
        except (TransportError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def sync(self, entries, remote):
        ready, finished, errors = remote.ready(), remote.finished(), remote.errors()
        known = set(entries)
        for qid, entry in entries.items():
            out, state = entry['out'], entry['state']
            name = state.get('state')
            if name == 'downloaded':
                self.finish_downloaded(qid, remote)
                continue
            if name == 'failed' or name == 'downloading':
                continue
            if qid in finished:
                self.missing.pop(qid, None)
                if name != 'generated':
                    entry['state'] = cb.set_state(out, 'generated', 'in queue/done, waiting for the download')
                    self.event('GENERATED', qid)
            elif qid in errors:
                self.missing.pop(qid, None)
                self.remote_failure(qid, entry)
            elif qid in remote.claimed:
                self.missing.pop(qid, None)
                if name != 'generating':
                    entry['state'] = cb.set_state(out, 'generating', 'claimed by a worker')
            elif qid in remote.post or qid in remote.posting:
                self.missing.pop(qid, None)                  # generated on a GPU, post-processing waits / runs on a CPU runtime
                if name != 'generating':
                    entry['state'] = cb.set_state(out, 'generating', 'generated; post-processing')
            elif qid in ready:
                self.missing.pop(qid, None)
                if name != 'queued':
                    entry['state'] = cb.set_state(out, 'queued', 'in queue/pending')
            elif name in ('queued', 'generating', 'generated') and qid not in remote.pending and qid not in remote.post:
                self.missing[qid] = self.missing.get(qid, 0) + 1
                if self.missing[qid] >= MISSING_TICKS:
                    self.missing.pop(qid, None)
                    entry['state'] = cb.set_state(out, 'staged', 'not found in the Drive queue; uploading again')
                    self.event('LOST', f'{qid}: not in the Drive queue any more; uploading again')
        self.orphans = sorted(remote.everything() - known)
        if self.orphans:
            self.event('ORPHANS', f'{len(self.orphans)} queue folder(s) in Drive belong to no local module (left there): '
                                  + ', '.join(self.orphans[:5]), once='orphans:' + ','.join(self.orphans))

    def remote_failure(self, qid, entry):
        out, state = entry['out'], entry['state']
        error = self.read_remote_json(f'queue/failed/{qid}/error.json') or {}
        message = str(error.get('error') or 'the worker reported a failure')
        requeues = int(state.get('requeues') or 0)
        if error.get('kind') == 'infra' and requeues < self.config.get('max_requeues', 1):
            try:
                self.transport.delete_dir(f'queue/failed/{qid}')
            except TransportError:
                return                                     # try again at the next sync
            entry['state'] = cb.set_state(out, 'staged', f'requeued after an infrastructure error: {message}', requeues=requeues + 1)
            self.event('REQUEUE', f'{qid}: {message}')
            return
        tail = ' | '.join(str(row) for row in (error.get('log_tail') or [])[-3:])
        entry['state'] = cb.set_state(out, 'failed', 'reported by the worker', error=message + (f' [{tail[-300:]}]' if tail else ''),
                                      failed_on=error.get('vm'))
        self.event('FAILED', f'{qid}: {message}')

    def finish_downloaded(self, qid, remote):
        """A downloaded module: remove what is left of it in Drive, then its registration."""
        try:
            if remote is None or qid in remote.done:
                self.transport.delete_dir(f'queue/done/{qid}')
        except TransportError as error:
            self.event('CLEANUP-RETRY', f'{qid}: {error}', once=f'cleanup:{qid}')
            return False
        self.clear(f'cleanup:{qid}')
        cb.unregister(self.root, qid)
        return True

    # ------------------------------------------------------------------ c. scaling
    def refresh_usage(self, force=False):
        if not force and self.clock() - self.usage_at < self.config.get('usage_interval_s', 120):
            return
        self.usage_at = self.clock()
        try:
            usage = self.transport.colab_usage()
            self.balance, self.rate = usage.get('balance'), usage.get('rate')
            self.clear('usage')
        except TransportError as error:
            self.balance = None
            self.event('USAGE-UNKNOWN', str(error), once='usage')

    def instance_state(self, name):
        """bootstrap | idle | busy | stopping | dead for a live session (from its heartbeat and how old that is)."""
        now = self.clock()
        if name in self.stopping:
            return 'stopping'
        if f'start:{name}' in self.tasks:
            return 'bootstrap'
        beat = self.heartbeats.get(name)
        seen = self.hb_seen.get(name)
        reference = seen[1] if seen else max(self.first_seen.get(name, now), (self.instances.get(name) or {}).get('started_at') or 0)
        if now - reference > self.config.get('dead_after_s', 600):
            return 'dead'
        if not beat:
            return 'bootstrap'
        return beat.get('state') if beat.get('state') in ('bootstrap', 'idle', 'busy', 'stopping') else 'bootstrap'

    def read_heartbeats(self, sessions, remote):
        now = self.clock()
        changed = []
        for name in sessions:
            self.first_seen.setdefault(name, now)
            modtime = remote.workers.get(name)
            if name in remote.workers and (modtime is None or self.hb_modtime.get(name) != modtime or name not in self.heartbeats):
                changed.append(name)
        beats = self.pool_map(lambda name: self.read_remote_json(f'workers/{name}.json'), changed)
        for name, beat in zip(changed, beats):
            if not beat:
                continue
            self.hb_modtime[name] = remote.workers.get(name)
            self.account(name, self.heartbeats.get(name), beat)
            self.heartbeats[name] = beat
            if name not in self.hb_seen or self.hb_seen[name][0] != beat.get('at'):
                self.hb_seen[name] = (beat.get('at'), now)
        for name in list(remote.workers):                  # heartbeat files of runtimes that no longer exist
            if name.startswith(self.prefix) and name not in sessions and f'start:{name}' not in self.tasks:
                try:
                    self.transport.delete_file(f'workers/{name}.json')
                except TransportError:
                    pass
        for name in [n for n in set(self.first_seen) | set(self.instances) if n not in sessions]:
            if f'start:{name}' not in self.tasks:
                if name in self.instances:
                    self.event('GONE', f'{name}: the session ended')
                for table in (self.first_seen, self.heartbeats, self.hb_seen, self.instances, self.hb_modtime, self.upgrades,
                              self.keepalive, self.pinged):
                    table.pop(name, None)
                self.stopping.discard(name)

    def stop_task(self, name, why):
        try:
            self.transport.colab_stop(name)
            self.event('STOP', f'{name}: {why}')
        except TransportError as error:
            self.event('STOP-FAILED', f'{name}: {error}')
            self.stopping.discard(name)

    def stop_instance(self, name, why):
        if not name.startswith(self.prefix):               # never a session this manager does not own
            return
        self.stopping.add(name)
        self.spawn(f'stop:{name}', self.stop_task, name, why)

    def usage_rate(self):
        """Colab's reported CU/h now (also refreshes the balance); None when unreadable."""
        try:
            usage = self.transport.colab_usage()
        except TransportError:
            return None
        with self.lock:
            self.balance, self.rate, self.usage_at = usage.get('balance'), usage.get('rate'), self.clock()
        return usage.get('rate')

    def start_task(self, name, gpu=None):
        config, started = self.config, self.clock()
        gpu = gpu or self.gpus()[0]
        self.event('START', f'{name}: requesting a {gpu} runtime')
        try:
            self.transport.delete_file(f'workers/{name}.json')
        except TransportError:
            pass
        # a GPU whose rate is not known yet: Colab's rate before and after this allocation (only while no other start runs)
        measure = not self.profile(gpu).get('cu_per_hour') and gpu not in self.measured and len(self.active('start:')) <= 1
        before = self.usage_rate() if measure else None
        kind, text = self.transport.colab_new(name, gpu, config.get('new_timeout_s', 420))
        if kind != 'ok':
            with self.lock:
                until = self.set_backoff(gpu)
                self.instances.pop(name, None)
            others = [g for g in self.gpus() if self.backoff.get(g, 0) <= self.clock()]
            self.event({'capacity': 'CAPACITY', 'limit': 'LIMIT'}.get(kind, 'START-FAILED'),
                       f'{name}: {text}; no more {gpu} runtimes are requested before {iso(until)}'
                       + (f' (still tried: {", ".join(others)})' if others else ''))
            if kind not in ('capacity', 'limit'):
                try:
                    self.transport.colab_stop(name)        # a half-made session must not keep costing units
                except TransportError:
                    pass
            self.save_state()
            return
        allocated = self.clock() - started
        if before is not None and len(self.active('start:')) <= 1:
            after = self.usage_rate()
            if after is not None and after - before > 0.05:
                with self.lock:
                    self.measured[gpu] = round(after - before, 2)
                self.event('RATE', f'{gpu}: {after - before:.2f} CU/h (Colab usage rate {before:.2f} -> {after:.2f} at the '
                                   f'allocation of {name})')
        try:
            script = self.launch_script(name, gpu)
            self.touch(name)
            code, text = self.transport.colab_ssh(name, script, config.get('ssh_timeout_s', 120))
            if code != 0 or 'P3DC_STARTED' not in text:
                code, text = self.transport.colab_ssh(name, script, config.get('ssh_timeout_s', 120))
            if code != 0 or 'P3DC_STARTED' not in text:
                raise TransportError(f'the worker could not be started over ssh (exit {code}): {colab_transport.tail(text)}')
        except TransportError as error:
            with self.lock:
                self.set_backoff(gpu)
                self.instances.pop(name, None)
            self.event('START-FAILED', f'{name}: {error}')
            try:
                self.transport.colab_stop(name)
            except TransportError:
                pass
            self.save_state()
            return
        with self.lock:
            self.instances[name] = {'started_at': self.clock(), 'gpu': gpu}
            self.first_seen[name] = self.clock()
            self.hb_seen.pop(name, None)
            self.heartbeats.pop(name, None)
            self.hb_modtime.pop(name, None)
        self.save_state()
        self.keepalive_task(name)
        self.event('STARTED', f'{name}: {gpu} runtime allocated in {allocated:.0f} s, worker launched after {self.clock() - started:.0f} s')

    def keepalive_task(self, name):
        """Start the keepalive cell in the runtime's kernel (see KEEPALIVE)."""
        with self.lock:
            self.keepalive[name] = {'at': self.clock(), 'ok': False}
        try:
            self.touch(name)
            code, text = self.transport.colab_exec(name, KEEPALIVE, self.config.get('keepalive_timeout_s', 150),
                                                   self.config.get('keepalive_idle_s', 20))
        except TransportError as error:
            code, text = None, str(error)
            if 'timed out' in text:
                # The CLI first runs a small setup cell; behind a cell that is already running (an earlier keepalive) it waits
                # for ever. So a timeout means the kernel is busy: counted as started. A worker's `kernel` field corrects it.
                with self.lock:
                    self.keepalive[name] = {'at': self.clock(), 'ok': True}
                self.event('KEEPALIVE', f'{name}: the kernel is already busy (colab exec waited behind a running cell)')
                return True
        if KEEPALIVE_MARK in (text or ''):
            with self.lock:
                self.keepalive[name] = {'at': self.clock(), 'ok': True}
            self.event('KEEPALIVE', f'{name}: kernel cell started')
            self.clear(f'keepalive:{name}')
            return True
        self.event('KEEPALIVE-FAILED', f'{name}: exit {code}: {colab_transport.tail(text)}', once=f'keepalive:{name}')
        return False

    def keepalives(self, names):
        """Keep a cell running in every live runtime's kernel: sent once, and again when a later heartbeat says the kernel is
        not busy (`kernel` idle / none), or when the last try failed and the worker cannot tell (an older worker).

        Never send a second cell to a kernel whose cell still runs: that `colab exec` queues behind it, hangs until it is
        killed, and the runtime then ended ~20 min later every time (21:21 -> 21:41/21:42, 22:15 -> 22:36 on 2026-11-26, both
        right after a manager restart, when this in-memory record was empty). So a runtime this manager did not start is
        adopted from its heartbeat: `kernel` busy = the cell runs; no heartbeat yet = wait (`keepalive_adopt_wait_s`)."""
        now, retry = self.clock(), self.config.get('keepalive_retry_s', 300)
        for name in names:
            if not name.startswith(self.prefix) or name in self.stopping or self.active(f'keepalive:{name}') \
                    or f'start:{name}' in self.tasks:
                continue
            record = self.keepalive.get(name)
            kernel = (self.heartbeats.get(name) or {}).get('kernel')
            seen = (self.hb_seen.get(name) or (None, 0))[1]
            if record is None and kernel == 'busy':
                with self.lock:
                    self.keepalive[name] = {'at': now, 'ok': True, 'adopted': True}
                continue
            if record is None:
                due = name in self.heartbeats or now - self.booted_at >= self.config.get('keepalive_adopt_wait_s', 300)
            elif kernel == 'busy':
                due = False
            elif kernel in ('idle', 'none'):
                due = seen > record['at'] + 30 and now - record['at'] >= retry      # a heartbeat written after the last try
            else:
                due = not record['ok'] and now - record['at'] >= retry
            if due:
                with self.lock:
                    self.keepalive[name] = {'at': now, 'ok': False}
                self.spawn(f'keepalive:{name}', self.keepalive_task, name)

    def ping(self, sessions):
        """Every `keepalive_ping_s`: Colab's tunnel keep-alive for every managed runtime (colab_keepalive.py). With the kernel
        cell alone runtimes still ended ~44-47 min after allocation; Colab's own clients send these requests."""
        names = [name for name in sessions if name.startswith(self.prefix) and name not in self.stopping]
        if not names or self.clock() - self.ping_at < self.config.get('keepalive_ping_s', 240) or self.active('ping'):
            return
        self.ping_at = self.clock()
        self.spawn('ping', self.ping_task, names)

    def touch(self, name):
        with self.lock:
            self.touched[name] = self.clock()

    def touches(self, sessions):
        """Colab reclaims a GPU runtime ~22 min after the last NEW client connection to it (colab ssh / exec), however busy its
        kernel cell and whatever the tunnel pings (2026-11-26: every death matched last ssh/exec + 22-23 min; a runtime the
        manager kept upgrading lived on). So every `touch_interval_s` (600) the manager opens a short ssh session to each
        managed runtime (`true`)."""
        interval = self.config.get('touch_interval_s', 600)
        if not interval:
            return
        now = self.clock()
        for name in sessions:
            if not name.startswith(self.prefix) or name in self.stopping or f'start:{name}' in self.tasks \
                    or self.active(f'touch:{name}') or now - self.touched.get(name, 0) < interval:
                continue
            self.touch(name)
            self.spawn(f'touch:{name}', self.touch_task, name)

    def touch_task(self, name):
        try:
            code, text = self.transport.colab_ssh(name, 'true' + chr(10), self.config.get('touch_timeout_s', 90))
        except TransportError as error:
            code, text = None, str(error)
        if code == 0:
            with self.lock:
                first = name not in self.touch_ok
                self.touch_ok[name] = (self.clock(), True)
            if first:
                self.event('TOUCH', f'{name}: ssh touch ok (then every {self.config.get("touch_interval_s", 600)} s)')
            self.clear(f'touch:{name}')
            return True
        with self.lock:
            self.touch_ok[name] = (self.clock(), False)
        with self.lock:                                    # try again at the next loop after a minute, not after a full interval
            self.touched[name] = self.clock() - self.config.get('touch_interval_s', 600) + 60
        self.event('TOUCH-FAILED', f'{name}: exit {code}: {colab_transport.tail(text)}', once=f'touch:{name}')
        return False

    def ping_task(self, names):
        try:
            answers = self.transport.colab_keepalive(names, self.config.get('keepalive_timeout_s', 150))
        except TransportError as error:
            self.event('PING-FAILED', str(error), once='ping')
            return
        self.clear('ping')
        now = self.clock()
        for name in names:
            answer = str(answers.get(name, 'error: no answer'))
            with self.lock:
                self.pinged[name] = (now, answer)
            if answer == 'ok':
                self.clear(f'ping:{name}')
            else:
                self.event('PING-FAILED', f'{name}: {answer}', once=f'ping:{name}')

    def worker_text(self):
        return (HERE / 'remote' / WORKER_SOURCE).read_text(encoding='utf-8').replace('\r\n', '\n')

    def worker_version(self, gpu=None):
        """What a worker started from the current remote/worker_slots.sh reports: sha256 of the file (12 hex) + `-s<slot setting>`
        (`-s3`, or `-sauto` when the runtime decides from its VRAM, CPUs and RAM)."""
        gpu = gpu or self.gpus()[0]
        version = f'{hashlib.sha256(self.worker_text().encode("utf-8")).hexdigest()[:12]}-s{self.slot_setting(gpu)}'
        if self.is_cpu(gpu):
            version += '-post'
        if self.config.get('post_split'):
            version += '-split'
        return version

    def slots(self):
        return self.expected_slots(self.gpus()[0])

    def worker_env(self, name, gpu=None):
        config, transport = self.config, self.transport
        gpu = gpu or self.gpu_of(name)
        env = {'P3DC_VM': name, 'P3DC_GPU': gpu, 'P3DC_QUEUE': transport.path('queue'),
               'P3DC_WORKERS': transport.path('workers'), 'P3DC_CACHE': transport.cache_path(config.get('build_cache', 'pixal3d_build.tgz')),
               'P3DC_WEIGHTS_REPO': config['weights_repo'], 'P3DC_JOB_TIMEOUT': int(config.get('job_timeout_s', 1800)),
               'P3DC_HEARTBEAT': int(config.get('heartbeat_s', 30)), 'P3DC_POLL': int(config.get('poll_s', 15)),
               'P3DC_SLOTS': self.slot_setting(gpu), 'P3DC_MIN_VRAM_MB': int(config.get('min_free_vram_mb', 8192)),
               'P3DC_SLOT_VRAM_MB': int(config.get('slot_vram_mb', 6500)), 'P3DC_SLOT_HEADROOM_MB': int(config.get('slot_headroom_mb', 2000)),
               'P3DC_MAX_SLOTS': int(config.get('max_worker_slots', 8)),
               'P3DC_GPU_SETTLE': int(config.get('gpu_settle_s', 30)), 'P3DC_PREFETCH': 1 if config.get('prefetch', True) else 0}
        if config.get('post_split'):                       # the GPU/CPU split (DESIGN.md "GPU/CPU split")
            post_slots, local_slots = self.profile(gpu).get('post_slots'), self.profile(gpu).get('local_post_slots')
            env.update({'P3DC_ROLE': 'post' if self.is_cpu(gpu) else 'gpu', 'P3DC_SPLIT': 1,
                        'P3DC_POST_CACHE': transport.cache_path(config.get('post_cache', 'pixal3d_post_cpu.tgz')),
                        'P3DC_POST_SLOTS': post_slots if isinstance(post_slots, int) else 'auto',
                        'P3DC_LOCAL_POST_SLOTS': local_slots if isinstance(local_slots, int) else 'auto',
                        'P3DC_LOCAL_QUEUE_MAX': int(config.get('local_queue_max', 1)),
                        'P3DC_SHARED_POST': 1 if config.get('gpu_takes_spilled_post', True) else 0,
                        'P3DC_TWO_LANES_MB': int(config.get('two_gpu_lanes_min_vram_mb', 40000)),
                        'P3DC_POST_TIMEOUT': int(config.get('post_timeout_s', 1800))})
        for value in env.values():
            if not re.fullmatch(r'[A-Za-z0-9_.:/@+-]+', str(value)):
                raise TransportError(f'unsafe value for the worker environment: {value!r}')
        return ''.join(f'{key}={value}\n' for key, value in env.items())

    def launch_script(self, name, gpu=None):
        """The bash script that installs the rclone config, the slot worker and its environment on a NEW runtime and starts it."""
        return ('set -e\n'
                + heredoc('/root/.config/rclone/rclone.conf', self.transport.rclone_conf(), '600')
                + heredoc('/content/p3dc/worker.env', self.worker_env(name, gpu))
                + heredoc(f'/content/p3dc/{WORKER}', self.worker_text(), '755')
                + 'cd /content/p3dc\n'
                + f'setsid nohup bash /content/p3dc/{WORKER} > /content/p3dc/worker.out 2>&1 < /dev/null &\n'
                + 'sleep 1\necho P3DC_STARTED\n')

    def upgrade_script(self, name):
        """The bash script that hands a RUNNING runtime over to the current worker (remote/upgrade.sh: the old worker finishes
        what it holds, then the new one starts; no job is lost or claimed twice)."""
        upgrade = (HERE / 'remote' / 'upgrade.sh').read_text(encoding='utf-8')
        return ('set -e\n'
                + heredoc('/root/.config/rclone/rclone.conf', self.transport.rclone_conf(), '600')
                + heredoc('/content/p3dc/new/worker.env', self.worker_env(name))
                + heredoc(f'/content/p3dc/new/{WORKER}', self.worker_text(), '755')
                + heredoc('/content/p3dc/upgrade.sh', upgrade, '755')
                + 'cd /content/p3dc\n'
                + 'setsid nohup bash /content/p3dc/upgrade.sh > /dev/null 2>&1 < /dev/null &\n'
                + 'sleep 1\necho P3DC_UPGRADE_STARTED\n')

    def upgrade_task(self, name, old):
        try:
            self.touch(name)
            code, text = self.transport.colab_ssh(name, self.upgrade_script(name), self.config.get('ssh_timeout_s', 120))
            if code != 0 or 'P3DC_UPGRADE_STARTED' not in text:
                raise TransportError(f'exit {code}: {colab_transport.tail(text)}')
            self.event('UPGRADE', f'{name}: worker {old or "(no version: the one-job worker)"} -> {self.worker_version(self.gpu_of(name))}; '
                                  'the old one finishes what it holds first')
        except TransportError as error:
            self.upgrades.pop(name, None)                  # try again at the next loop
            self.event('UPGRADE-FAILED', f'{name}: {error}', once=f'upgrade:{name}')
            return False
        self.clear(f'upgrade:{name}')
        return True

    def upgrade_workers(self, sessions):
        """Push the current worker to every live runtime whose heartbeat reports another version (once; again after
        `upgrade_retry_s` when the old version is still reported)."""
        now = self.clock()
        for name in sessions:
            beat = self.heartbeats.get(name) or {}
            if not name.startswith(self.prefix) or name in self.stopping or beat.get('state') not in ('idle', 'busy'):
                continue
            if beat.get('version') == self.worker_version(self.gpu_of(name)):
                self.upgrades.pop(name, None)
                continue
            if now - self.upgrades.get(name, -1e18) < self.config.get('upgrade_retry_s', 1800):
                continue
            self.upgrades[name] = now
            self.spawn(f'upgrade:{name}', self.upgrade_task, name, beat.get('version'))

    def next_name(self, sessions):
        used = set(sessions) | set(self.instances) | {key[6:] for key in self.active('start:')}
        used |= set(self.claims.values()) | set(self.remote.workers if self.remote else ())   # a dead worker's name is not reused while
        #                                                                                      its claim or heartbeat file is still there
        number = 1
        while f'{self.prefix}{number}' in used:
            number += 1
        return f'{self.prefix}{number}'

    def scale(self, remote, sessions, blocked):
        config, now = self.config, self.clock()
        ready, claimed = remote.ready(), set(remote.claimed)
        post_ready = remote.post_ready()
        live = []
        for name in sessions:
            state = self.instance_state(name)
            beat = self.heartbeats.get(name) or {}
            if state == 'dead':
                self.stop_instance(name, f'no heartbeat for {config.get("dead_after_s", 600)} s')
            elif state == 'stopping' and name not in self.stopping:
                self.set_backoff(self.gpu_of(name))
                self.stop_instance(name, f'the worker gave up: {beat.get("last_error") or "bootstrap failed"}')
            elif state == 'idle':
                since, at = parse_time(beat.get('since')), parse_time(beat.get('at'))
                idle_for = (at - since) if since and at else 0
                work = post_ready if self.is_cpu(self.gpu_of(name)) else ready
                if idle_for >= config.get('idle_stop_s', 300) and (blocked or not work):
                    self.stop_instance(name, f'idle for {idle_for:.0f} s')
                else:
                    live.append(name)
            elif state in ('bootstrap', 'busy'):
                live.append(name)
        starting = [key[6:] for key in self.active('start:') if key[6:] not in live]
        self.upgrade_workers(live)
        if blocked:
            return
        gpu_live = [n for n in live if not self.is_cpu(self.gpu_of(n))]
        gpu_starting = [n for n in starting if not self.is_cpu(self.gpu_of(n))]
        # capacity in slots: backlog_per_instance modules per slot; a runtime counts with the slots its heartbeat lists (before
        # that: the type's expected slots)
        gpu_plan = {'types': self.gpus(), 'live': gpu_live, 'starting': gpu_starting, 'cap': self.max_instances(),
                    'target': math.ceil((len(ready) + len(claimed)) / max(1, int(config.get('backlog_per_instance', 2)))),
                    'parallel': int(config.get('start_parallel_per_gpu', 1))}
        cpu_plan = {'types': self.cpu_types(), 'live': [n for n in live if n not in gpu_live],
                    'starting': [n for n in starting if n not in gpu_starting], 'cap': int(config.get('max_cpu_instances', 6)),
                    'target': math.ceil((len(post_ready) + len(remote.posting)) / max(1, int(config.get('post_backlog_per_slot', 2)))),
                    'parallel': int(config.get('start_parallel_per_cpu', 3))}
        plans = []
        for plan in (gpu_plan, cpu_plan):
            plan['have'] = (sum(self.slots_of(n) for n in plan['live'])
                            + sum(self.expected_slots(self.gpu_of(n)) for n in plan['starting']))
            plan['count'] = len(plan['live']) + len(plan['starting'])
            if plan['types'] and plan['have'] < plan['target'] and plan['count'] < plan['cap'] \
                    and not self.blocked_until(plan['types']):  # every type refused (no capacity / limit): ask for nothing more
                plans.append(plan)
        room = max(1, int(config.get('start_parallel', 4))) - len(starting)      # several `colab new` at once, not one per loop
        if not plans or room <= 0:
            return
        self.refresh_usage(force=self.balance is None or now - self.usage_at > 60)
        if self.balance is None:
            self.event('NO-START', 'the compute-unit balance cannot be read; no runtime is started', once='nobalance')
            return
        self.clear('nobalance')
        if self.balance - config.get('cu_reserve', 50) <= 0:
            self.event('NO-START', f'balance {self.balance} is not above the reserve {config.get("cu_reserve", 50)}', once='reserve')
            return
        self.clear('reserve')
        # hourly budget: what runs (Colab's own rate when it is higher: other sessions count too) plus what is starting, each
        # runtime at its type's rate
        limit = float(config.get('max_cu_per_hour', 80))
        budget = {'running': (max(float(self.rate or 0), sum(self.cu_per_hour(self.gpu_of(n)) for n in live))
                              + sum(self.cu_per_hour(self.gpu_of(n)) for n in starting)), 'room': room, 'started': 0}
        over_budget = []
        for plan in plans:
            self.start_types(plan, budget, limit, sessions, over_budget)
        if over_budget and not budget['started']:
            self.event('NO-START', f'{budget["running"]:.1f} CU/h in use; max_cu_per_hour {limit:g} allows no '
                                   f'{"/".join(over_budget)} runtime', once='cuhour')
        else:
            self.clear('cuhour')

    def start_types(self, plan, budget, limit, sessions, over_budget):
        """Start runtimes of plan['types'] (in order of preference; the next type only while the earlier ones are refused or
        over the budget) until plan['have'] slots reach plan['target']."""
        now = self.clock()
        for kind in plan['types']:
            if self.backoff.get(kind, 0) > self.clock():
                continue
            cost = self.cu_per_hour(kind)
            if budget['running'] + cost > limit:
                over_budget.append(kind)
                continue
            of_type = [name for name in plan['live'] if self.gpu_of(name) == kind]
            pending = [name for name in plan['starting'] if self.gpu_of(name) == kind]
            # a type with nothing running yet is probed with plan['parallel'] starts; one that runs may double
            allowed = max(plan['parallel'], len(of_type)) - len(pending)
            # Colab gives one runtime per GPU type (DESIGN.md "Account limits"): a second request only earns a LIMIT backoff
            per_type = self.profile(kind).get('max_runtimes',
                                              None if self.is_cpu(kind) else self.config.get('max_runtimes_per_gpu', 1))
            if per_type is not None:
                allowed = min(allowed, int(per_type) - len(of_type) - len(pending))
            started_here = 0
            while allowed > 0 and budget['room'] > 0 and plan['have'] < plan['target'] and plan['count'] < plan['cap'] \
                    and budget['running'] + cost <= limit:
                if self.backoff.get(kind, 0) > self.clock():  # a start of this very loop was refused (inline mode / a fast answer)
                    break
                name = self.next_name(sessions)
                with self.lock:
                    self.instances[name] = {'started_at': now, 'gpu': kind}
                self.spawn(f'start:{name}', self.start_task, name, kind)
                if self.backoff.get(kind, 0) > self.clock():  # refused at once (inline mode): it counts for nothing
                    break
                allowed, budget['room'], plan['count'] = allowed - 1, budget['room'] - 1, plan['count'] + 1
                started_here += 1
                plan['have'] += self.expected_slots(kind)
                budget['running'] += cost
                budget['started'] += 1
            if budget['running'] + cost > limit:
                over_budget.append(kind)                   # no more of this type within the hourly budget: a cheaper one may fit
                continue
            if per_type is not None and len(of_type) + len(pending) + started_here >= int(per_type):
                continue                                   # as many of this type as Colab gives: the next type may add more
            if self.backoff.get(kind, 0) <= self.clock():
                break                                      # this type is still being tried (or runs): no fallback yet

    def requeue_claims(self, entries, remote, sessions):
        """A claim whose worker is gone, never confirmed it, or works on something else goes back: claimed/ to pending/, posting/
        to post/ (the generation is kept). Within its requeue budget; then failed."""
        now, dead_after = self.clock(), self.config.get('dead_after_s', 600)
        live = {name for name in sessions if name not in self.stopping and self.instance_state(name) != 'dead'}
        live |= {key[6:] for key in self.active('start:')}
        claims = {**{qid: 'claimed' for qid in remote.claimed}, **{qid: 'posting' for qid in remote.posting}}
        for table in (self.claims, self.claim_since, self.gone):
            for qid in [q for q in table if q not in claims]:
                table.pop(qid, None)
        files_of = lambda qid: (remote.claimed if claims[qid] == 'claimed' else remote.posting).get(qid, set())  # noqa: E731
        unread = [qid for qid in claims if qid in entries and qid not in self.claims and 'claim.json' in files_of(qid)]
        for qid, claim in zip(unread, self.pool_map(lambda q: self.read_remote_json(f'queue/{claims[q]}/{q}/claim.json'), unread)):
            if (claim or {}).get('vm'):
                self.claims[qid] = claim['vm']
        post_ready = remote.post_ready()
        for qid, folder in claims.items():
            if qid not in entries:
                continue                                   # no local module: left in Drive, reported as an orphan
            if folder == 'claimed' and qid in post_ready:
                try:                                       # the generation reached the post queue; only its claim was left
                    self.transport.delete_dir(f'queue/claimed/{qid}')
                except TransportError:
                    pass
                continue
            vm = self.claims.get(qid)
            reason, lost = None, False
            if vm is None:
                if now - self.claim_since.setdefault(qid, now) > dead_after:
                    reason = 'its claim was never confirmed'
            elif vm not in live:
                self.gone[qid] = self.gone.get(qid, 0) + 1
                if self.gone[qid] >= GONE_TICKS:
                    reason = f'its worker {vm} is gone'
                    lost = True
            elif qid not in held_by(self.heartbeats.get(vm)) and self.instance_state(vm) != 'bootstrap':
                if now - self.claim_since.setdefault(qid, now) > dead_after:
                    reason = f'its worker {vm} is not working on it'
            else:
                self.gone.pop(qid, None)
                self.claim_since.pop(qid, None)
            if reason:
                self.requeue(qid, entries[qid], reason, lost=lost, folder=folder)

    def requeue(self, qid, entry, reason, lost=False, folder='claimed'):
        """Claim back to pending (post-processing: back to post), or to failed once its budget is used: `max_requeues` for a
        worker that misbehaved, `max_gone_requeues` (separate) when the runtime itself ended (an infrastructure loss)."""
        out, state = entry['out'], entry['state']
        field, limit = ('gone_requeues', self.config.get('max_gone_requeues', 5)) if lost else ('requeues', self.config.get('max_requeues', 1))
        requeues = int(state.get(field) or 0)
        back = 'post' if folder == 'posting' else 'pending'
        try:
            if requeues >= limit:
                self.transport.move(f'queue/{folder}/{qid}', f'queue/failed/{qid}')
                entry['state'] = cb.set_state(out, 'failed', reason, error=f'{reason} (after {requeues} requeue(s))')
                self.event('FAILED', f'{qid}: {reason} (after {requeues} requeue(s))')
            else:
                self.transport.delete_file(f'queue/{folder}/{qid}/claim.json')
                self.transport.move(f'queue/{folder}/{qid}', f'queue/{back}/{qid}')
                if back == 'pending':
                    entry['state'] = cb.set_state(out, 'queued', f'requeued: {reason}', **{field: requeues + 1})
                else:
                    entry['state'] = cb.set_state(out, 'generating', f'post-processing requeued: {reason}', **{field: requeues + 1})
                self.event('REQUEUE', f'{qid}: {reason}' + (' (post-processing)' if back == 'post' else '')
                           + (f' ({requeues + 1} of {limit} for lost runtimes)' if lost else ''))
        except TransportError as error:
            self.event('REQUEUE-RETRY', f'{qid}: {error}', once=f'requeue:{qid}')
            return
        self.clear(f'requeue:{qid}')
        for table in (self.claims, self.claim_since, self.gone):
            table.pop(qid, None)

    def set_remote_pause(self, remote, blocked):
        """queue/pending/_PAUSE tells the workers to claim nothing new while a hold or a manual pause is in force."""
        try:
            if blocked and not remote.paused:
                self.transport.write_text('queue/pending/_PAUSE', f'{iso()} {blocked}\n')
                remote.paused = True
            elif not blocked and remote.paused:
                self.transport.delete_file('queue/pending/_PAUSE')
                remote.paused = False
        except TransportError as error:
            self.event('PAUSE-MARKER', str(error), once='pausemarker')
            return
        self.clear('pausemarker')

    # ------------------------------------------------------------------ d. downloads
    def download_step(self, entries, blocked):
        config = self.config
        if blocked or not self.downloads_enabled() or not in_window(config.get('download_window')):
            return
        waiting = sorted((entry['state'].get('updated_at') or '', qid) for qid, entry in entries.items()
                         if entry['state'].get('state') == 'generated' and f'download:{qid}' not in self.tasks)
        for _, qid in waiting:
            if len(self.active('download:')) >= max(1, int(config.get('download_parallel', 1))):
                break
            out = entries[qid]['out']
            try:
                free = shutil.disk_usage(out).free
            except OSError:
                free = None
            if free is not None and free < config.get('min_free_gb', 10) * 2**30:
                self.event('LOW-DISK', f'{free / 2**30:.1f} GB free at {out.anchor}; downloads wait', once='lowdisk')
                return
            self.clear('lowdisk')
            self.spawn(f'download:{qid}', self.download_task, qid, out)

    def download_task(self, qid, out):
        """Download queue/done/<qid>/model.glb, verify, rotate, write glb_pixal3d.glb, record it, then remove the remote folder."""
        config = self.config
        out = Path(out)
        partial = out / 'glb_pixal3d_raw.glb.partial'
        temp = out / (cb.DOWNLOAD + '.tmp')

        def clean():
            for path in list(out.glob(partial.name + '*')) + [temp]:
                try:
                    path.unlink()
                except OSError:
                    pass
        cb.set_state(out, 'downloading', 'download started')
        started = self.clock()
        with self.lock:
            self.downloads[qid] = {'qid': qid, 'out': str(out), 'total': None, 'started': started}
        try:
            clean()
            result = self.read_remote_json(f'queue/done/{qid}/result.json')
            if not result or not result.get('sha256'):
                raise TransportError('result.json is missing or unreadable')
            self.downloads[qid]['total'] = result.get('bytes')
            self.transport.download(f'queue/done/{qid}/model.glb', partial, config.get('bwlimit'), config.get('download_timeout_s', 1800))
            digest = pb.sha256_file(partial)
            if digest != result['sha256']:
                raise Corrupt(f'sha256 mismatch (got {digest[:12]}, expected {str(result["sha256"])[:12]})')
            gltf, binary = pb.read_glb(partial)
            faces = pb.face_count(gltf)
            if faces < config.get('min_faces', 20000):
                raise pb.Stop(f'generated mesh has only {faces} faces')
            turn = config.get('rotate_y_deg', 180) % 360
            if turn == 180:
                gltf, binary = pb.rotate_y180(gltf, binary)
            elif turn != 0:
                raise pb.Stop('rotate_y_deg must be 0 or 180')
            final = out / cb.DOWNLOAD
            pb.write_glb(temp, gltf, binary)
            os.replace(temp, final)
            clean()
            record = cb.read_json(out / cb.RECORD) or {}
            record.update(status='exported', exported_at=cb.now(),
                          exports={'GLB': {'path': str(final.resolve()), 'bytes': final.stat().st_size, 'sha256': pb.sha256_file(final)}},
                          generation={'vm': result.get('vm'), 'gpu': result.get('gpu'), 'seconds': result.get('seconds'), 'faces': faces,
                                      'seed': result.get('seed', record.get('seed')), 'rotated_y_deg': turn, 'raw_sha256': digest,
                                      'raw_bytes': result.get('bytes'), 'started_at': result.get('started_at'),
                                      'finished_at': result.get('finished_at'), 'downloaded_at': cb.now(),
                                      'download_seconds': round(self.clock() - started, 1)})
            cb.write_json(out / cb.RECORD, record)
            cb.set_state(out, 'downloaded', f'{faces:,} faces, downloaded in {self.clock() - started:.0f} s')
            self.download_fails.pop(qid, None)
            self.clear(f'download:{qid}')
            self.event('DOWNLOADED', f'{qid}: {faces:,} faces, {final.stat().st_size / 1e6:.0f} MB in {self.clock() - started:.0f} s')
            self.finish_downloaded(qid, None)              # remote delete only after the verified file and the record exist
        except (TransportError, OSError) as error:     # the connection or the disk: retried for as long as it takes
            clean()
            cb.set_state(out, 'generated', f'download failed ({error}); will retry')
            self.event('DOWNLOAD-RETRY', f'{qid}: {error}', once=f'download:{qid}')
        except Corrupt as error:
            clean()
            count = self.download_fails[qid] = self.download_fails.get(qid, 0) + 1
            if count >= config.get('download_retries', 3):
                cb.set_state(out, 'failed', 'download', error=f'download failed {count} times: {error}')
                self.event('FAILED', f'{qid}: download failed {count} times: {error}')
            else:
                cb.set_state(out, 'generated', f'download failed ({error}); will retry')
                self.event('DOWNLOAD-RETRY', f'{qid}: {error}')
        except (pb.Stop, ValueError, KeyError, IndexError) as error:
            clean()
            cb.set_state(out, 'failed', 'downloaded mesh rejected', error=str(error))
            self.event('FAILED', f'{qid}: {error}')
        finally:
            with self.lock:
                self.downloads.pop(qid, None)

    def recover(self):
        """At start: a module left `downloading` by a manager that died goes back to `generated` (the download restarts)."""
        for qid, entry in self.entries().items():
            if entry['state'].get('state') == 'downloading':
                cb.set_state(entry['out'], 'generated', 'download interrupted; will restart')

    # ------------------------------------------------------------------ f. status
    def post_backlog(self):
        remote = self.remote
        if remote is None:
            return {'post': 0, 'posting': 0}
        return {'post': len(remote.post_ready()), 'posting': len(remote.posting)}

    def write_status(self, entries, blocked, setting):
        counts = {name: 0 for name in ('staged', 'queued', 'generating', 'generated', 'downloading', 'failed')}
        for entry in entries.values():
            name = entry['state'].get('state')
            if name in counts:
                counts[name] += 1
        instances = []
        for name in sorted(set(self.sessions or []) | {key[6:] for key in self.active('start:')}):
            beat = self.heartbeats.get(name) or {}
            gpu = self.gpu_of(name)
            version = self.worker_version(gpu)
            keep = self.keepalive.get(name) or {}
            instances.append({'name': name, 'gpu': gpu, 'kind': 'cpu' if self.is_cpu(gpu) else 'gpu', 'role': beat.get('role'),
                              'split': beat.get('split'), 'posts_done': beat.get('posts_done'),
                              'cu_per_hour': round(self.cu_per_hour(gpu), 2), 'vram_mb': beat.get('vram_mb'),
                              'kernel': beat.get('kernel'), 'keepalive_at': iso(keep['at']) if keep.get('at') else None,
                              'keepalive_ok': keep.get('ok'),
                              'pinged_at': iso(self.pinged[name][0]) if name in self.pinged else None,
                              'ping': self.pinged[name][1] if name in self.pinged else None,
                              'touched_at': iso(self.touch_ok[name][0]) if name in self.touch_ok else None,
                              'touch_ok': self.touch_ok[name][1] if name in self.touch_ok else None,
                              'state': self.instance_state(name), 'qid': beat.get('qid'), 'since': beat.get('since'),
                              'heartbeat_at': beat.get('at'), 'jobs_done': beat.get('jobs_done', 0), 'last_error': beat.get('last_error'),
                              'qids': sorted(held_by(beat)), 'slots': beat.get('slots') or [], 'version': beat.get('version'),
                              'upgrading': bool(beat) and beat.get('state') in ('idle', 'busy') and beat.get('version') != version})
        active = []
        with self.lock:
            downloads = list(self.downloads.values())
        for item in downloads:
            size = 0
            for path in Path(item['out']).glob('glb_pixal3d_raw.glb.partial*'):
                try:
                    size = max(size, path.stat().st_size)
                except OSError:
                    pass
            active.append({'qid': item['qid'], 'bytes': size, 'total': item['total']})
        in_flight = sum(counts[name] for name in counts if name != 'failed')
        mode = ('paused' if blocked else 'active' if in_flight or instances or active
                else 'idle' if setting == SETTING_VALUE else 'off')
        status = {'updated_at': iso(), 'pid': os.getpid(), 'mode': mode, 'paused_reason': blocked, 'setting': setting,
                  'balance': self.balance, 'rate_hourly': self.rate, 'cu_reserve': self.config.get('cu_reserve', 50),
                  'instances': instances, 'backlog': counts,
                  'downloads': {'enabled': self.downloads_enabled(), 'active': active, 'waiting': counts['generated'],
                                'window': self.config.get('download_window'),
                                'bwlimit': self.config.get('bwlimit')},
                  'capacity_backoff_until': iso(self.blocked_until()) if self.blocked_until() else None,
                  'gpus': self.gpus(), 'cpu_types': self.cpu_types(), 'post_split': bool(self.config.get('post_split')),
                  'post_backlog': self.post_backlog(), 'gpu_backoff': {gpu: iso(until) for gpu, until in sorted(self.backoff.items()) if until > self.clock()},
                  'gpu_stats': self.gpu_stats(),
                  'orphans': self.orphans, 'max_instances': self.max_instances(),
                  'max_cu_per_hour': self.config.get('max_cu_per_hour', 80),
                  'worker_version': self.worker_version(), 'worker_slots': self.slot_setting(),
                  'events': list(self.events)[-30:]}
        try:
            cb.write_json(self.status_file, status)
        except OSError:
            pass
        return status

    # ------------------------------------------------------------------ the loop
    def tick(self):
        blocked = gate(self.root)
        setting = queue_setting(self.root)
        if blocked:
            self.event('PAUSED', blocked, once=f'paused:{blocked}')
        else:
            for key in [k for k in self.once if k.startswith('paused:')]:
                self.event('RESUMED', key[7:])
                self.clear(key)
        if not blocked and setting == SETTING_VALUE and self.allow_submit_ahead:
            try:
                self.submit_ahead()
            except Exception as error:  # noqa: BLE001  (the job scan uses the app's modules; never fatal)
                self.event('SUBMIT-SCAN-ERROR', f'{type(error).__name__}: {error}', once='scan')
        entries = self.entries()
        busy = bool(entries) or bool(self.instances) or bool(self.sessions) or bool(self.tasks)
        if not busy and self.clock() - self.last_remote < self.config.get('idle_poll_s', 300):
            return self.write_status(entries, blocked, setting)      # nothing in flight: look at Drive / Colab only now and then
        self.last_remote = self.clock()
        remote = sessions = None
        try:
            remote = self.snapshot()
            self.clear('listing')
        except TransportError as error:
            self.event('DRIVE-UNREACHABLE', str(error), once='listing')
        try:
            sessions = self.transport.colab_sessions()
            self.clear('sessions')
        except TransportError as error:
            self.event('COLAB-UNREACHABLE', str(error), once='sessions')
        self.remote = remote
        if sessions is not None:
            self.sessions = sessions
        if not blocked:
            self.uploads(entries, remote)
        if remote is not None:
            self.set_remote_pause(remote, blocked)
            self.sync(entries, remote)
            if sessions is not None:
                self.read_heartbeats(sessions, remote)
                self.requeue_claims(entries, remote, sessions)
                self.scale(remote, sessions, blocked)
                self.count_results(remote)
                self.keepalives([n for n in sessions if self.instance_state(n) != 'dead'])
                self.ping(sessions)
                self.touches(sessions)
        self.refresh_usage()
        self.download_step(entries, blocked)
        self.save_state()
        return self.write_status(self.entries(), blocked, setting)

    def stop_all(self, why='stop-instances'):
        """Stop every managed (`p3dc-*`) session; returns the names."""
        names = self.transport.colab_sessions()
        for name in names:
            if not name.startswith(self.prefix):
                continue
            try:
                self.transport.colab_stop(name)
                self.event('STOP', f'{name}: {why}')
            except TransportError as error:
                self.event('STOP-FAILED', f'{name}: {error}')
        return names

    def run(self, interval=None, once=False, exit_when_done=False, stop_on_exit=False):
        interval = self.config.get('loop_interval_s', 30) if interval is None else interval
        stop_file = self.batch / 'colab_manager.stop'
        self.recover()
        self.event('MANAGER', f'started (pid {os.getpid()}, max_instances {self.max_instances()}, '
                              f'downloads {"on" if self.downloads_enabled() else "off"}, '
                              f'namespace {self.config.get("namespace") or "-"})')
        try:
            while not self.stop_requested:
                if stop_file.exists():
                    stop_file.unlink(missing_ok=True)
                    break
                try:
                    self.tick()
                except Exception as error:  # noqa: BLE001  (one bad loop never ends the service)
                    self.event('ERROR', f'loop: {type(error).__name__}: {error}')
                if once:
                    break
                if exit_when_done and not self.entries() and not self.tasks:
                    break
                end = time.time() + interval
                while time.time() < end and not self.stop_requested and not stop_file.exists():
                    time.sleep(min(1.0, max(0.0, end - time.time())))
        finally:
            for thread in [t for t in list(self.tasks.values()) if isinstance(t, threading.Thread)]:
                if thread.name.startswith(('start:', 'stop:')):   # a start left behind is a session without a worker: the next run stops it
                    thread.join(timeout=self.config.get('new_timeout_s', 420) + 2 * self.config.get('ssh_timeout_s', 120)
                                if stop_on_exit else 30)
            if stop_on_exit:
                try:
                    self.stop_all('manager exit')
                except TransportError as error:
                    self.event('STOP-FAILED', str(error))
            self.event('MANAGER', 'stopped')
            try:
                self.write_status(self.entries(), gate(self.root), queue_setting(self.root))
            except Exception:  # noqa: BLE001
                pass


    def download_all(self, interval=20):
        """`colab_manager.py download`: run only the sync and the download stage until nothing is waiting (whatever the
        download setting says; bwlimit, the window, the gate and min_free_gb apply). Starts and stops no runtime. Returns the
        qids still in flight (not generated yet, or failed)."""
        self.downloads_override = True
        self.recover()
        while not self.stop_requested:
            entries = self.entries()
            blocked = gate(self.root)
            try:
                self.sync(entries, self.snapshot())
                self.clear('listing')
            except TransportError as error:
                self.event('DRIVE-UNREACHABLE', str(error), once='listing')
            entries = self.entries()
            waiting = [q for q, e in entries.items() if e['state'].get('state') in ('generated', 'downloading')]
            if not waiting and not self.active('download:'):
                break
            if blocked:
                self.event('PAUSED', blocked, once=f'paused:{blocked}')
            self.download_step(entries, blocked)
            end = time.time() + (interval if self.threads else 0)
            while time.time() < end and not self.stop_requested:
                time.sleep(1)
        return sorted(self.entries())


# --------------------------------------------------------------------------- build cache

def build_cache(config, transport, poll=60, kind='gpu', runtime=None, cache=None):
    """Build on a fresh runtime and upload cache/<cache> + its info json (remote/build.sh). kind gpu: the CUDA trellis-cli +
    post-replay (config build_cache; needs nvcc, which Colab's CPU runtimes have too); kind cpu: post-replay without CUDA for
    the CPU runtimes of the GPU/CPU split (config post_cache). runtime: the session type (a GPU, or CPU / CPU-HM)."""
    build = config['build']
    default = config.get('post_cache', 'pixal3d_post_cpu.tgz') if kind == 'cpu' else config.get('build_cache', 'pixal3d_build.tgz')
    cache = cache or default
    gpu = runtime or ('CPU-HM' if kind == 'cpu' else config.get('gpu', 'L4'))
    name = build.get('session', 'p3dbuild-1') if kind == 'gpu' else 'p3dbuild-cpu'
    patch = (ROOT / build['patch']).read_text(encoding='utf-8')
    info = 'build_info.json' if cache == 'pixal3d_build.tgz' else cache.split('.')[0] + '_info.json'
    env = {'P3DC_REPO': build['repo'], 'P3DC_COMMIT': build['commit'], 'P3DC_ARCHS': build['cuda_archs'], 'P3DC_KIND': kind,
           'P3DC_CUDA_APT': build.get('cuda_apt', '13-0'),
           'P3DC_CACHE': transport.cache_path(cache),
           'P3DC_CACHE_INFO': transport.cache_path(info),
           'P3DC_PATCH_SHA256': hashlib.sha256(patch.replace('\r\n', '\n').encode('utf-8')).hexdigest()}
    print(f'build-cache: requesting a {gpu} runtime {name}', flush=True)
    kind, text = transport.colab_new(name, gpu, config.get('new_timeout_s', 420))
    if kind != 'ok':
        print(f'build-cache: no runtime ({kind}): {text}', file=sys.stderr)
        return 1
    try:
        script = ('set -e\n' + heredoc('/root/.config/rclone/rclone.conf', transport.rclone_conf(), '600')
                  + heredoc('/content/p3dc/build.env', ''.join(f'{key}="{value}"\n' for key, value in env.items()))
                  + heredoc('/content/p3dc/local.patch', patch)
                  + heredoc('/content/p3dc/build.sh', (HERE / 'remote' / 'build.sh').read_text(encoding='utf-8'), '755')
                  + 'cd /content/p3dc\nsetsid nohup bash /content/p3dc/build.sh > /content/p3dc/build.out 2>&1 < /dev/null &\n'
                  + 'sleep 1\necho P3DC_STARTED\n')
        code, text = transport.colab_ssh(name, script, config.get('ssh_timeout_s', 120))
        if code != 0 or 'P3DC_STARTED' not in text:
            print(f'build-cache: could not start the build (exit {code}): {colab_transport.tail(text)}', file=sys.stderr)
            return 1
        try:                                               # a build outlives Colab's idle-kernel reclaim (~21 min): keep it busy
            code, text = transport.colab_exec(name, KEEPALIVE, config.get('keepalive_timeout_s', 150), config.get('keepalive_idle_s', 20))
            print(f'build-cache: keepalive cell {"started" if KEEPALIVE_MARK in text else "not confirmed: " + colab_transport.tail(text)}',
                  flush=True)
        except TransportError as error:
            print(f'build-cache: keepalive cell not confirmed ({error})', flush=True)
        deadline, last, pinged = time.time() + build.get('timeout_s', 3600), '', 0
        while time.time() < deadline:
            time.sleep(poll)
            if time.time() - pinged >= config.get('keepalive_ping_s', 240):   # Colab's tunnel keep-alive (see Manager.ping)
                pinged = time.time()
                try:
                    transport.colab_keepalive([name])
                except TransportError as error:
                    print(f'build-cache: keep-alive failed ({error})', flush=True)
            try:
                code, text = transport.colab_ssh(name, 'tail -n 1 /content/p3dc/build.status\n', config.get('ssh_timeout_s', 120))
            except TransportError as error:
                print(f'build-cache: status check failed ({error}); trying again', flush=True)
                continue
            line = next((row.strip() for row in reversed(text.splitlines()) if re.match(r'^\d{4}-\d\d-\d\dT', row.strip())), '')
            if line and line != last:
                print(f'build-cache: {line}', flush=True)
                last = line
            if line.endswith(' DONE'):
                return 0
            if ' FAILED' in line:
                code, text = transport.colab_ssh(name, 'tail -n 30 /content/p3dc/build.log\n', config.get('ssh_timeout_s', 120))
                print(text, file=sys.stderr)
                return 1
        print('build-cache: timed out', file=sys.stderr)
        return 1
    finally:
        try:
            transport.colab_stop(name)
            print(f'build-cache: stopped {name}')
        except TransportError as error:
            print(f'build-cache: COULD NOT STOP {name} ({error}); stop it by hand: colab stop -s {name}', file=sys.stderr)


# --------------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', default=None, help='checkout (or scratch folder) whose .codex_jobs/_batch is used; default this checkout')
    parser.add_argument('--namespace', default=None, help='private Drive queue <remote_root>/ns/<NAME> (tests)')
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--interval', type=float, default=None)
    run.add_argument('--once', action='store_true')
    run.add_argument('--max-instances', type=int, default=None)
    run.add_argument('--no-submit-ahead', action='store_true')
    run.add_argument('--exit-when-done', action='store_true')
    run.add_argument('--stop-on-exit', action='store_true')
    run.add_argument('--no-reduce', action='store_true', help='do not run the Colab CPU processing stage (reduce_manager.py) in this process')
    run.add_argument('--no-layers', action='store_true', help='do not run the layer builds on Colab CPU (layers_manager.py) in this process')
    down = sub.add_parser('download', help='download every generated result now (whatever the download setting says), then exit')
    down.add_argument('--bwlimit', default=None, help='rclone --bwlimit for this run (default: config bwlimit)')
    up = sub.add_parser('upgrade-workers', help='hand every running p3dc-* runtime over to the current worker script')
    up.add_argument('--force', action='store_true', help='also runtimes that already report the current version')
    sub.add_parser('status')
    sub.add_parser('stop-instances')
    bc = sub.add_parser('build-cache', help='(re)build a Drive build cache on a fresh runtime')
    bc.add_argument('--kind', choices=('gpu', 'cpu'), default='gpu', help='gpu: CUDA trellis-cli + post-replay; cpu: post-replay only')
    bc.add_argument('--runtime', default=None, help='session type: a GPU (L4 ...) or CPU / CPU-HM (default: gpu L4, cpu CPU-HM)')
    bc.add_argument('--cache', default=None, help='cache file name in <remote_root>/cache/ (default: config build_cache / post_cache)')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    config = cb.load_config()
    if args.namespace:
        if not QID.fullmatch(args.namespace):
            parser.error('--namespace: letters, digits, _ . - only')
        config['namespace'] = args.namespace
    if args.command == 'status':
        status = read_json(cb.batch_dir(root) / 'colab_status.json')
        holder = InstanceLock(cb.batch_dir(root) / 'colab_manager.lock').holder()
        print(json.dumps({'running': bool(holder), 'manager_pid': holder or None, 'status': status}, indent=2))
        return 0
    transport = colab_transport.Transport(config)
    if args.command == 'stop-instances':
        manager = Manager(root, config, transport, threads=False)
        names = manager.stop_all()
        if not args.namespace:       # the Colab CPU processing runtimes (r3dc-*, reduce_manager.py) too
            try:
                import reduce_manager  # noqa: PLC0415
                reduce_config = reduce_manager.rb.load_config()
                stopped = reduce_manager.ReduceManager(root, reduce_config, threads=False).stop_all()
                names = list(names) + [n for n in stopped if n.startswith(reduce_config.get('session_prefix', 'r3dc-'))]
            except Exception as error:  # noqa: BLE001
                print(f'the r3dc-* processing runtimes could not be stopped: {error}', file=sys.stderr)
            try:                     # ... and the layer build runtimes (l3dc-*, layers_manager.py)
                import layers_manager  # noqa: PLC0415
                layers_config = layers_manager.lb.load_config()
                stopped = layers_manager.LayersManager(root, layers_config, threads=False).stop_all()
                names = list(names) + [n for n in stopped if n.startswith(layers_config.get('session_prefix', 'l3dc-'))]
            except Exception as error:  # noqa: BLE001
                print(f'the l3dc-* layer build runtimes could not be stopped: {error}', file=sys.stderr)
        print(f'stopped {len(names)} session(s): {", ".join(names) or "-"}')
        return 0
    if args.command == 'build-cache':
        return build_cache(config, transport, kind=args.kind, runtime=args.runtime, cache=args.cache)
    if args.command == 'upgrade-workers':
        manager = Manager(root, config, transport, threads=False, submit_ahead=False)
        pushed = 0
        for name in transport.colab_sessions():
            beat = manager.read_remote_json(f'workers/{name}.json') or {}
            if beat:
                manager.heartbeats[name] = beat                # its GPU, for the worker's environment
            wanted = manager.worker_version(manager.gpu_of(name))
            if beat.get('version') == wanted and not args.force:
                print(f'{name}: already {wanted}')
                continue
            pushed += bool(manager.upgrade_task(name, beat.get('version')))
        print(f'upgrade pushed to {pushed} runtime(s); each old worker finishes what it holds, then the current worker '
              f'({manager.worker_version()} on {manager.gpus()[0]}) starts (/content/p3dc/upgrade.log on the runtime)')
        return 0
    if args.command == 'download':
        if args.bwlimit:
            config['bwlimit'] = args.bwlimit
        if InstanceLock(cb.batch_dir(root) / 'colab_manager.lock').holder() and Manager(root, config, transport).downloads_enabled():
            print('the running colab manager already downloads (colab_downloads is on); nothing to do here', file=sys.stderr)
            return 3
        lock = InstanceLock(cb.batch_dir(root) / 'colab_download.lock')
        if not lock.acquire():
            print('another `colab_manager.py download` is running', file=sys.stderr)
            return 3
        manager = Manager(root, config, transport, submit_ahead=False, downloads=True)
        signal.signal(signal.SIGINT, lambda *_: setattr(manager, 'stop_requested', True))
        try:
            left = manager.download_all()
        finally:
            lock.release()
        print(f'download: done; {len(left)} module(s) still in flight (not generated yet, or failed)')
        return 0
    lock = InstanceLock(cb.batch_dir(root) / 'colab_manager.lock')
    if not lock.acquire():
        print(f'colab manager already running (pid {lock.holder()}); not starting another', file=sys.stderr)
        return 3
    manager = Manager(root, config, transport, submit_ahead=not args.no_submit_ahead, max_instances=args.max_instances)

    def stop(*_):
        manager.stop_requested = True
    for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (OSError, ValueError):
                pass
    reduce_thread = reduce_stop = None
    if not args.no_reduce and not args.namespace and not args.once:
        # the Colab CPU processing stage (REDUCE.md) runs in a thread of this service: its own lock, status and runtimes (r3dc-*)
        try:
            import reduce_manager  # noqa: PLC0415
            reduce_thread, reduce_stop = reduce_manager.start_thread(root)
        except Exception as error:  # noqa: BLE001
            manager.event('REDUCE-ERROR', f'the Colab CPU processing manager did not start: {type(error).__name__}: {error}')
    layers_thread = layers_stop = None
    if not args.no_layers and not args.namespace and not args.once:
        # the app's layer builds on Colab CPU (tools/layers/COLAB.md): a third manager thread, its own lock, status and runtimes (l3dc-*)
        try:
            import layers_manager  # noqa: PLC0415
            layers_thread, layers_stop = layers_manager.start_thread(root)
        except Exception as error:  # noqa: BLE001
            manager.event('LAYERS-ERROR', f'the Colab layer build manager did not start: {type(error).__name__}: {error}')
    try:
        manager.run(args.interval, args.once, args.exit_when_done, args.stop_on_exit)
    finally:
        if reduce_stop is not None:
            reduce_stop.set()
            reduce_thread.join(timeout=120)
        if layers_stop is not None:
            layers_stop.set()
            layers_thread.join(timeout=120)
        lock.release()
    return 0


if __name__ == '__main__':
    sys.exit(main())
