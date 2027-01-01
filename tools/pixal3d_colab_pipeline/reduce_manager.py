"""The Colab CPU processing stage, manager side (REDUCE.md): uploads, Colab CPU runtimes, downloads.

  reduce_manager.py run [--once] [--exit-when-done] [--stop-on-exit] [--max-instances N]   the loop (single instance)
  reduce_manager.py status                                                                print colab_reduce_status.json
  reduce_manager.py stop-instances                                                        stop every r3dc-* runtime now

Normally it is not started by hand: the `colab` service (colab_manager.py run) runs it in a thread of its own process
(`start_thread`), so the app needs no new service. Both take `.codex_jobs/_batch/colab_reduce_manager.lock`, so only one runs.

Each loop (config `loop_interval_s`; transfers, `colab new` and ssh run in worker threads):

  a. uploads     modules convert_job handed over (`colab_reduce.json` state `staged`) go to `queue/pending/<rid>/` in Drive
                 (source.glb + inputs.tgz + job.json in ONE rclone copy, READY last), the code snapshot (reduce_code.py) to
                 `cache/code/<hash>.tgz` once per hash. Only inside the upload window and at most `upload_parallel` at a time, with the
                 bandwidth limit: Queue settings `colab_upload_window` / `colab_upload_bwlimit`, else reduce_config.json.
  b. sync        queue/{pending,claimed,done,failed} -> the module states (queued -> processing -> processed / failed); a claim whose
                 worker is gone or idle goes back to pending (budgets max_requeues / max_gone_requeues).
  c. scaling     CPU runtimes (`runtime`, CPU-HM by default) named r3dc-<n>: enough worker slots for ceil((pending + claimed + uploading)
                 / backlog_per_slot), at most the Queue setting `colab_cpu_max_instances` (else config max_instances), `start_parallel`
                 at a time, never below `cu_reserve` and within `max_cu_per_hour`. Idle runtimes stop after `idle_stop_s`, silent ones after
                 `dead_after_s`, an idle runtime running an older worker is stopped (the next one starts with the current worker).
                 Every runtime gets a short `colab ssh -- true` every `touch_interval_s`.
                 BATCHING (user, 2026-11-27): while no r3dc runtime is running or starting, the first one is only started when the backlog
                 (modules waiting for a runtime: pending + uploading + queued) reaches the Queue setting `colab_cpu_min_batch` (default 8;
                 1 = no batching), OR the upstream is drained (nothing converting, no listed job waiting for conversion: reduce_upstream.py),
                 OR the oldest waiting module has waited `colab_cpu_max_wait_min` minutes (default 180; 0 = off). Runtimes already running keep
                 claiming work and further runtimes follow the per-slot formula as before. Uploads are not gated (they happen ahead, so a
                 batch starts at once). The decision (waiting / started and why) is in the status `batch` and the event log (WAIT / BATCH).
  d. downloads   processed modules, oldest first, while the Queue setting `colab_downloads` is on (the same switch as the generation
                 results), inside reduce_config `download_window`, with `bwlimit`: result.tgz is verified (sha256), unpacked into the module
                 folder (reduce_backend.install_results; the runtime's paths in .json files are mapped back to this checkout), state
                 `downloaded`, then the Drive folder is removed.
  e. status      .codex_jobs/_batch/colab_reduce_status.json + colab_reduce_events.log (timings per module, CU per module).

Gating: CONVERT_HOLD and the manual pauses (colab_manager.gate) stop uploads, starts and downloads and set queue/pending/_PAUSE (workers
claim nothing new); the automatic user-active pause does not (nothing here loads this PC). Runs whatever `reduce_location` says for
modules already handed over; the setting only decides what convert_job hands over.
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import colab_transport  # noqa: E402
import reduce_backend as rb  # noqa: E402
import reduce_code  # noqa: E402
import reduce_upstream  # noqa: E402
from colab_transport import TransportError, heredoc  # noqa: E402

GDRIVE_IO = HERE / 'remote' / 'gdrive_io.py'
WORKER = HERE / 'remote' / 'reduce_worker.py'
CPU_RUNTIMES = ('CPU-HM', 'CPU')
MISSING_TICKS = 3
GONE_TICKS = 2
STATUS = 'colab_reduce_status.json'
EVENTS = 'colab_reduce_events.log'
STATE_FILE = 'colab_reduce_manager_state.json'
LOCK_FILE = 'colab_reduce_manager.lock'


def cm():
    """colab_manager (gate, InstanceLock, Remote, in_window): imported lazily, colab_manager imports this module in its run()."""
    import colab_manager  # noqa: PLC0415
    return colab_manager


def iso(stamp=None):
    return datetime.fromtimestamp(time.time() if stamp is None else stamp).astimezone().isoformat(timespec='seconds')


def parse_time(text):
    try:
        return datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        try:
            return time.mktime(time.strptime(str(text)[:19], '%Y-%m-%dT%H:%M:%S'))
        except (TypeError, ValueError):
            return None


class ReduceTransport(colab_transport.Transport):
    """The Colab transport with a bandwidth-limited folder upload and cache helpers."""

    def upload_dir(self, local, rel, timeout=300, bwlimit=None):
        self._rclone(['copy', str(local), self.path(rel), *(['--bwlimit', str(bwlimit)] if bwlimit else [])], timeout=timeout)

    def cache_exists(self, name):
        out = self._rclone(['lsf', self.cache_path(name)], timeout=90, missing_ok=True)
        return bool(out and out.strip())

    def upload_cache(self, local, name, timeout=900):
        self._rclone(['copyto', str(local), self.cache_path(name)], timeout=timeout)


class ReduceManager:
    # What a sibling stage overrides (layers_manager.LayersManager runs the app's layer builds on the same kind of runtimes with this loop):
    rb = rb                                   # the module side: state files, registry, staging of inputs, installing results
    code = reduce_code                        # the code snapshot (`snapshot(root)` -> (hash, tgz bytes, names))
    worker_files = (GDRIVE_IO, WORKER)        # sent to the runtime (LF line ends); the LAST one is the program started there
    transport_class = None                    # the transport made when none is passed (None: ReduceTransport, defined above)
    STATUS, EVENTS, STATE_FILE, LOCK_FILE = STATUS, EVENTS, STATE_FILE, LOCK_FILE
    STOP_FILE = 'colab_reduce_manager.stop'
    default_prefix, remote_base, tag, label = 'r3dc-', '/content/r3d', 'R3DC', 'reduce'
    code_cache_dir, partial_name = 'colab_reduce_code', '.colab_reduce_result.tgz.partial'

    def __init__(self, root=None, config=None, transport=None, threads=True, clock=time.time, max_instances=None, downloads=None,
                 code_root=None):
        self.root = Path(ROOT if root is None else root)
        self.code_root = Path(ROOT if code_root is None else code_root)     # the checkout whose tools/ the runtimes run
        self.config = config or self.rb.load_config()
        self.transport = transport or (self.transport_class or ReduceTransport)(self.config)
        self.threads, self.clock = threads, clock
        self.max_override, self.downloads_override = max_instances, downloads
        self.batch = self.rb.batch_dir(self.root)
        self.status_file, self.events_file = self.batch / self.STATUS, self.batch / self.EVENTS
        self.state_file = self.batch / self.STATE_FILE
        self.prefix = self.config.get('session_prefix', self.default_prefix)
        self.lock = threading.RLock()
        self.tasks, self.events, self.once = {}, deque(maxlen=40), set()
        saved = self.rb.read_json(self.state_file, {}) or {}
        self.instances = dict(saved.get('instances') or {})     # name -> {started_at}
        self.code_uploaded = set(saved.get('code_uploaded') or [])
        self.stats = dict(saved.get('stats') or {'modules': 0, 'seconds': 0.0, 'runtime_s': 0.0, 'last': []})
        self.backoff_until = float(saved.get('backoff_until') or 0)
        self.runtime_backoff = {k: float(v) for k, v in (saved.get('runtime_backoff') or {}).items()}
        self.heartbeats, self.hb_seen, self.hb_modtime, self.first_seen = {}, {}, {}, {}
        self.stopping, self.touched, self.touch_ok = set(), {}, {}
        self.ping_at = 0.0
        self.kernel_only = set()                               # runtimes started through the kernel because ssh was refused
        self.missing, self.gone, self.claims, self.claim_since = {}, {}, {}, {}
        # runtimes Google ended soon after they started (user 2026-12-12: on a bad Colab day every new CPU runtime vanished 20-120 s after
        # it started): how many in a row (each one doubles the wait before the next start) and name -> when, so the jobs they held are put
        # back without spending their max_gone_requeues budget (their own, larger max_early_requeues)
        self.early_deaths = int(saved.get('early_deaths') or 0)
        self.runtime_early_deaths = {k: int(v) for k, v in (saved.get('runtime_early_deaths') or {}).items()}
        self.early_gone = {}
        self.uploading, self.downloading, self.download_fails = {}, {}, {}
        self.orphans, self.balance, self.rate, self.usage_at = [], None, None, 0
        self.last_remote, self.last_tick = 0, None
        self.sessions, self.remote = None, None
        self.stop_requested = False
        self.batch_state = self.batch_info()      # the last batching decision (status `batch`)
        self.wait_note = None

    # ------------------------------------------------------------------ settings
    def settings(self):
        return self.rb.app_settings(self.root)

    def max_instances(self):
        if self.max_override is not None:
            return max(0, int(self.max_override))
        value = self.settings().get('colab_cpu_max_instances')
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            return min(value, 32)
        return int(self.config.get('max_instances', 4))

    def min_batch(self):
        value = self.settings().get('colab_cpu_min_batch')
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 50:
            return value
        return max(1, int(self.config.get('min_batch', 8)))

    def max_wait_min(self):
        """Minutes the oldest waiting module may wait for a batch before a runtime starts anyway; 0 = never."""
        value = self.settings().get('colab_cpu_max_wait_min')
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return float(value)
        return max(0.0, float(self.config.get('max_wait_min', 180)))

    def downloads_enabled(self):
        if self.downloads_override is not None:
            return bool(self.downloads_override)
        value = self.settings().get('colab_downloads')
        return bool(value) if isinstance(value, bool) else bool(self.config.get('download_enabled', False))

    def upload_window(self):
        value = self.settings().get('colab_upload_window')
        return value if value else self.config.get('upload_window')

    def upload_bwlimit(self):
        value = self.settings().get('colab_upload_bwlimit')
        return value if value else self.config.get('upload_bwlimit')

    def runtimes(self):
        """Ordered candidate runtimes: primary `runtime`, optional `fallback_runtime`, plus optional `extra_runtimes` (e.g. L4)."""
        primary = self.config.get('runtime', 'CPU-HM')
        fallback = self.config.get('fallback_runtime')
        extras = [str(r) for r in (self.config.get('extra_runtimes') or []) if r]
        out = [primary]
        if fallback and fallback not in out:
            out.append(fallback)
        for rt in extras:
            if rt not in out:
                out.append(rt)
        return out

    def runtime_cap(self, runtime):
        prof = self.runtime_profile(runtime)
        if 'max_instances' in prof and prof['max_instances'] is not None:
            return max(0, int(prof['max_instances']))
        return self.max_instances()

    def is_gpu_runtime(self, runtime):
        return bool(runtime) and runtime not in CPU_RUNTIMES

    def pick_runtime(self, now=None, live_counts=None):
        """Next candidate runtime that is not backed off and below its per-runtime cap (if `live_counts` is given).
        Prefers primary (`CPU-HM`) up to its cap, falls back to `fallback_runtime` (`CPU`) ONLY when primary is backed off,
        then uses `extra_runtimes` (e.g. `L4`) simultaneously when primary/fallback slots are full."""
        now = self.clock() if now is None else now
        primary = self.config.get('runtime', 'CPU-HM')
        fallback = self.config.get('fallback_runtime')
        extras = [str(r) for r in (self.config.get('extra_runtimes') or []) if r and r not in (primary, fallback)]
        primary_blocked = float(self.runtime_backoff.get(primary) or 0) > now
        order = [primary]
        if fallback and fallback != primary and primary_blocked:
            order.append(fallback)
        order.extend(extras)
        if fallback and fallback != primary and not primary_blocked and fallback not in order:
            # Only fall back to `fallback` after extras if primary is merely at cap (not backed off) — actually keep
            # fallback strictly for when primary is backed off so CPU-HM doesn't mix with weak CPU unless needed.
            pass
        for rt in order:
            if float(self.runtime_backoff.get(rt) or 0) > now:
                continue
            if live_counts is not None and live_counts.get(rt, 0) >= self.runtime_cap(rt):
                continue
            return rt
        return None

    def all_runtimes_blocked_until(self, now=None):
        """Earliest expiry across candidate runtimes when ALL are backed off, else 0.0."""
        now = self.clock() if now is None else now
        expiries = [float(self.runtime_backoff.get(rt) or 0) for rt in self.runtimes()]
        return min(expiries) if expiries and all(t > now for t in expiries) else 0.0

    def runtime_profile(self, runtime=None):
        rt = runtime or self.pick_runtime() or self.config.get('runtime', 'CPU-HM')
        profiles = self.config.get('runtime_profiles')
        if isinstance(profiles, dict) and isinstance(profiles.get(rt), dict):
            return profiles[rt]
        return {}

    def cu_per_hour(self, runtime=None):
        prof = self.runtime_profile(runtime)
        if 'cu_per_hour' in prof:
            return float(prof['cu_per_hour'])
        rt = runtime or self.config.get('runtime', 'CPU-HM')
        if rt == 'CPU' and self.config.get('runtime', 'CPU-HM') != 'CPU':
            return 0.08
        return float(self.config.get('cu_per_hour', 0.26))

    def expected_slots(self, runtime=None):
        prof = self.runtime_profile(runtime)
        if 'expected_slots' in prof:
            return max(1, int(prof['expected_slots']))
        rt = runtime or self.config.get('runtime', 'CPU-HM')
        if rt == 'CPU' and self.config.get('runtime', 'CPU-HM') != 'CPU':
            return 1
        return max(1, int(self.config.get('expected_slots', 4)))

    # ------------------------------------------------------------------ helpers
    def event(self, name, detail='', once=None):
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
        print(f'{stamp:%m-%d %H:%M:%S} {self.label} {name} {detail}', flush=True)

    def clear(self, once):
        self.once.discard(once)

    def spawn(self, key, function, *args):
        with self.lock:
            if key in self.tasks:
                return False
            self.tasks[key] = True

        def body():
            try:
                function(*args)
            except Exception as error:  # noqa: BLE001
                self.event('ERROR', f'{key}: {type(error).__name__}: {error}')
            finally:
                with self.lock:
                    self.tasks.pop(key, None)
        if not self.threads:
            body()
            return True
        thread = threading.Thread(target=body, name=f'{self.label}-{key}', daemon=True)
        with self.lock:
            self.tasks[key] = thread
        thread.start()
        return True

    def active(self, prefix):
        with self.lock:
            return [key for key in self.tasks if key.startswith(prefix)]

    def set_state(self, out, state, note=None, **fields):
        with self.lock:
            return self.rb.set_state(out, state, note, **fields)

    def save_state(self):
        with self.lock:
            now = self.clock()
            data = {'instances': self.instances, 'code_uploaded': sorted(self.code_uploaded)[-20:], 'stats': self.stats,
                    'backoff_until': self.backoff_until, 'early_deaths': self.early_deaths,
                    'runtime_backoff': {k: v for k, v in self.runtime_backoff.items() if v > now},
                    'runtime_early_deaths': dict(self.runtime_early_deaths)}
        try:
            self.rb.write_json(self.state_file, data)
        except OSError:
            pass

    def read_remote_json(self, rel):
        try:
            text = self.transport.read_text(rel)
            data = json.loads(text) if text else None
        except (TransportError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def pool_map(self, function, items):
        items = list(items)
        if not self.threads or len(items) < 2:
            return [function(item) for item in items]
        from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
        with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
            return list(pool.map(function, items))

    # ------------------------------------------------------------------ local modules
    def entries(self):
        """{rid: {'out': Path, 'state': dict}} of the registered modules (a registration whose module no longer holds it is dropped)."""
        out = {}
        for rid, folder in self.rb.registered(self.root).items():
            state = self.rb.read_state(folder)
            if state is None or state.get('rid') != rid:
                path = self.rb.registry_dir(self.root) / f'{rid}.json'
                try:
                    old = time.time() - path.stat().st_mtime > 60
                except OSError:
                    old = True
                if not folder.exists() or old:
                    self.event('DROPPED', f'{rid}: its module folder no longer holds this hand-over; anything in Drive is left')
                    self.rb.unregister(self.root, rid)
                continue
            out[rid] = {'out': folder, 'state': state}
        return out

    # ------------------------------------------------------------------ a. uploads
    def ensure_code(self):
        """The current code snapshot in Drive (cache/code/<hash>.tgz); returns its hash."""
        code, blob, names = self.code.snapshot(self.code_root)
        if code in self.code_uploaded:
            return code
        name = f'code/{code}.tgz'
        if not self.transport.cache_exists(name):
            local = self.batch / self.code_cache_dir / f'{code}.tgz'
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(blob)
            self.transport.upload_cache(local, name, timeout=self.config.get('upload_timeout_s', 3600))
            self.event('CODE', f'snapshot {code} uploaded ({len(names)} files, {len(blob) / 1e6:.1f} MB)')
            for old in local.parent.glob('*.tgz'):
                if old != local:
                    old.unlink(missing_ok=True)
        with self.lock:
            self.code_uploaded.add(code)
        return code

    def upload_task(self, rid, out):
        started = self.clock()
        folder = None
        try:
            state = self.rb.read_state(out) or {}
            if state.get('rid') != rid or state.get('state') not in ('staged', 'uploading'):
                return
            self.set_state(out, 'uploading', 'uploading the inputs')
            code = self.ensure_code()
            folder, job = self.rb.stage_inputs(out, state, code, self.root)
            total = sum(p.stat().st_size for p in folder.iterdir())
            with self.lock:
                self.uploading[rid] = {'rid': rid, 'total': total, 'started': started}
            self.transport.delete_dir(f'queue/pending/{rid}')      # a half upload of an earlier try (never READY)
            self.transport.upload_dir(folder, f'queue/pending/{rid}', timeout=self.config.get('upload_timeout_s', 3600),
                                      bwlimit=self.upload_bwlimit())
            self.transport.write_text(f'queue/pending/{rid}/READY', self.rb.now() + '\n')
            seconds = self.clock() - started
            self.set_state(out, 'queued', f'uploaded {total / 1e6:.1f} MB in {seconds:.0f} s', code=code,
                           upload={'bytes': total, 'seconds': round(seconds, 1), 'at': self.rb.now()})
            self.event('QUEUED', f'{rid}: {total / 1e6:.1f} MB in {seconds:.0f} s (code {code})')
            self.clear(f'upload:{rid}')
        except (TransportError, OSError) as error:
            self.set_state(out, 'staged', f'upload failed ({error}); will retry')
            self.event('UPLOAD-RETRY', f'{rid}: {error}', once=f'upload:{rid}')
        except self.rb.Stop as error:
            self.set_state(out, 'failed', 'upload impossible', error=str(error))
            self.event('FAILED', f'{rid}: {error}')
        finally:
            with self.lock:
                self.uploading.pop(rid, None)
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)

    def uploads(self, entries, remote, blocked):
        if blocked or not cm().in_window(self.upload_window()):
            return
        staged = sorted((e['state'].get('updated_at') or '', rid) for rid, e in entries.items() if e['state'].get('state') == 'staged')
        for _, rid in staged:
            if remote is not None and rid in remote.ready() | set(remote.claimed) | remote.finished():
                continue
            if len(self.active('upload:')) >= max(1, int(self.config.get('upload_parallel', 1))):
                break
            self.spawn(f'upload:{rid}', self.upload_task, rid, entries[rid]['out'])

    # ------------------------------------------------------------------ b. sync
    def snapshot(self):
        return cm().Remote(self.transport.listing())

    def sync(self, entries, remote):
        ready, finished, errors = remote.ready(), remote.finished(), remote.errors()
        for rid, entry in entries.items():
            out, state = entry['out'], entry['state']
            name = state.get('state')
            if name == 'downloaded':
                self.finish_downloaded(rid, remote)
                continue
            if name in ('failed', 'downloading', 'staged', 'uploading'):
                continue
            if rid in finished:
                self.missing.pop(rid, None)
                if name != 'processed':
                    entry['state'] = self.set_state(out, 'processed', 'in queue/done, waiting for the download')
                    self.event('PROCESSED', rid)
            elif rid in errors:
                self.missing.pop(rid, None)
                self.remote_failure(rid, entry)
            elif rid in remote.claimed:
                self.missing.pop(rid, None)
                if name != 'processing':
                    entry['state'] = self.set_state(out, 'processing', 'claimed by a worker')
            elif rid in ready:
                self.missing.pop(rid, None)
                if name != 'queued':
                    entry['state'] = self.set_state(out, 'queued', 'in queue/pending')
            elif name in ('queued', 'processing', 'processed') and rid not in remote.pending:
                self.missing[rid] = self.missing.get(rid, 0) + 1
                if self.missing[rid] >= MISSING_TICKS:
                    self.missing.pop(rid, None)
                    entry['state'] = self.set_state(out, 'staged', 'not found in the Drive queue; uploading again')
                    self.event('LOST', f'{rid}: not in the Drive queue any more; uploading again')
        self.orphans = sorted(remote.everything() - set(entries))

    def remote_failure(self, rid, entry):
        out, state = entry['out'], entry['state']
        error = self.read_remote_json(f'queue/failed/{rid}/error.json') or {}
        message = str(error.get('error') or 'the worker reported a failure')
        requeues = int(state.get('requeues') or 0)
        if error.get('kind') == 'infra' and requeues < self.config.get('max_requeues', 1):
            try:
                self.transport.delete_dir(f'queue/failed/{rid}')
            except TransportError:
                return
            entry['state'] = self.set_state(out, 'staged', f'requeued after an infrastructure error: {message}', requeues=requeues + 1)
            self.event('REQUEUE', f'{rid}: {message}')
            return
        tail = str(error.get('log_tail') or '').strip().splitlines()[-3:]
        entry['state'] = self.set_state(out, 'failed', 'reported by the worker',
                                        error=message + (f' [{" | ".join(tail)[-300:]}]' if tail else ''), failed_on=error.get('vm'))
        self.event('FAILED', f'{rid}: {message}')

    def finish_downloaded(self, rid, remote):
        try:
            if remote is None or rid in remote.done:
                self.transport.delete_dir(f'queue/done/{rid}')
        except TransportError as error:
            self.event('CLEANUP-RETRY', f'{rid}: {error}', once=f'cleanup:{rid}')
            return False
        self.clear(f'cleanup:{rid}')
        self.rb.unregister(self.root, rid)
        return True

    # ------------------------------------------------------------------ c. runtimes
    def instance_state(self, name):
        now = self.clock()
        if name in self.stopping:
            return 'stopping'
        if f'start:{name}' in self.tasks:
            return 'bootstrap'
        beat = self.heartbeats.get(name)
        seen = self.hb_seen.get(name)
        reference = seen[1] if seen else max(self.first_seen.get(name, now), (self.instances.get(name) or {}).get('started_at') or 0)
        if now - reference > self.config.get('dead_after_s', 900):
            return 'dead'
        if not beat:
            return 'bootstrap'
        return beat.get('state') if beat.get('state') in ('bootstrap', 'idle', 'busy', 'stopping') else 'bootstrap'

    def read_heartbeats(self, sessions, remote):
        now = self.clock()
        changed = []
        early_s = self.config.get('early_gone_s', 180)
        for name in sessions:
            self.first_seen.setdefault(name, now)
            inst = self.instances.get(name) or {}
            if now - float(inst.get('started_at') or now) >= early_s:
                if self.early_deaths:
                    self.early_deaths = 0                           # a runtime lived past the early window: Google is keeping them again
                rt = inst.get('runtime') or self.config.get('runtime', 'CPU-HM')
                if self.runtime_early_deaths.get(rt):
                    self.runtime_early_deaths[rt] = 0
            modtime = remote.workers.get(name)
            if name in remote.workers and (modtime is None or self.hb_modtime.get(name) != modtime or name not in self.heartbeats):
                changed.append(name)
        for name, beat in zip(changed, self.pool_map(lambda n: self.read_remote_json(f'workers/{n}.json'), changed)):
            if not beat:
                continue
            self.hb_modtime[name] = remote.workers.get(name)
            self.heartbeats[name] = beat
            if name not in self.hb_seen or self.hb_seen[name][0] != beat.get('at'):
                self.hb_seen[name] = (beat.get('at'), now)
        for name in list(remote.workers):
            if name.startswith(self.prefix) and name not in sessions and f'start:{name}' not in self.tasks:
                try:
                    self.transport.delete_file(f'workers/{name}.json')
                except TransportError:
                    pass
        for name in [n for n in set(self.first_seen) | set(self.instances) if n not in sessions]:
            if f'start:{name}' not in self.tasks:
                if name in self.instances:
                    inst = self.instances.get(name) or {}
                    rt = inst.get('runtime') or self.config.get('runtime', 'CPU-HM')
                    life = now - float(inst.get('started_at') or now)
                    if life < early_s:                          # ended by Google soon after it started: wait longer before the next one
                        self.early_deaths += 1
                        self.early_gone[name] = now
                        self.runtime_early_deaths[rt] = self.runtime_early_deaths.get(rt, 0) + 1
                        candidates = self.runtimes()
                        fallback_limit = max(1, int(self.config.get('fallback_early_deaths', 2)))
                        if len(candidates) > 1 and rt == candidates[0] and self.runtime_early_deaths[rt] >= fallback_limit:
                            fb_wait = float(self.config.get('fallback_backoff_s', 1800))
                            self.runtime_backoff[rt] = max(float(self.runtime_backoff.get(rt) or 0), now + fb_wait)
                            self.runtime_early_deaths[rt] = 0
                            nxt = self.pick_runtime(now)
                            if nxt is None:
                                self.backoff_until = max(self.backoff_until, self.all_runtimes_blocked_until(now))
                                self.event('GONE', f'{name}: {rt} ended after {life:.0f} s (ended early, {self.early_deaths} in a row); '
                                           f'all runtimes backed off until {iso(self.backoff_until)}')
                            else:
                                self.event('GONE', f'{name}: {rt} ended after {life:.0f} s ({fallback_limit} early deaths in a row); '
                                           f'backing off {rt} until {iso(self.runtime_backoff[rt])}, falling back to {nxt}')
                        else:
                            wait = min(self.config.get('early_backoff_max_s', 900),
                                       self.config.get('early_backoff_s', 120) * 2 ** (self.early_deaths - 1))
                            if len(candidates) > 1:
                                self.runtime_backoff[rt] = max(float(self.runtime_backoff.get(rt) or 0), now + wait)
                                blocked = self.all_runtimes_blocked_until(now)
                                if blocked:
                                    self.backoff_until = max(self.backoff_until, blocked)
                            else:
                                self.backoff_until = max(self.backoff_until, now + wait)
                            self.event('GONE', f'{name}: the session ended after {life:.0f} s (ended early, {self.early_deaths} in a row); '
                                       f'no new {rt} runtime before {iso(self.runtime_backoff.get(rt) if len(candidates) > 1 else self.backoff_until)}')
                    else:
                        self.event('GONE', f'{name}: the session ended')
                for table in (self.first_seen, self.heartbeats, self.hb_seen, self.instances, self.hb_modtime, self.touched, self.touch_ok):
                    table.pop(name, None)
                self.stopping.discard(name)

    def worker_version(self):
        # the bytes the runtime gets: heredoc() sends the text with LF line ends (a CRLF checkout would otherwise never match)
        text = ''.join(path.read_bytes().decode('utf-8').replace('\r\n', '\n') for path in self.worker_files)
        return hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]

    def worker_config(self, name, drive_creds=None):
        config, transport = self.config, self.transport
        out = {'vm': name, 'queue': transport.path('queue'), 'workers': transport.path('workers'),
               'cache': f'{transport.remote}/cache', 'slots': config.get('worker_slots', 'auto'),
               'slot_cpus': config.get('slot_cpus', 2), 'slot_ram_gb': config.get('slot_ram_gb', 10), 'max_slots': config.get('max_slots', 6),
               'heartbeat_s': config.get('heartbeat_s', 30), 'poll_s': config.get('poll_s', 15),
               'job_timeout_s': config.get('job_timeout_s', 3600), 'blender_version': config['blender_version'],
               'blender_url': config['blender_url'], 'blender_cache': config['blender_cache'], 'pip': config.get('pip') or [],
               'apt': config.get('apt') or []}
        if drive_creds:
            out['drive_creds'] = f'{self.remote_base}/drive_creds.json'
        return out

    def launch_script(self, name):
        base, program = self.remote_base, self.worker_files[-1].name
        creds = self.transport.drive_creds_json() if hasattr(self.transport, 'drive_creds_json') else None
        auth_block = (heredoc(f'{base}/drive_creds.json', creds, '600')
                      if creds else heredoc('/root/.config/rclone/rclone.conf', self.transport.rclone_conf(), '600'))
        return (f'set -e\nmkdir -p {base}\n'
                + auth_block
                + heredoc(f'{base}/worker.json', json.dumps(self.worker_config(name, drive_creds=bool(creds)), indent=1))
                + ''.join(heredoc(f'{base}/{path.name}', path.read_text(encoding='utf-8'), '755') for path in self.worker_files)
                + f'cd {base}\n'
                + f'if [ -f worker.pid ] && kill -0 "$(cat worker.pid)" 2>/dev/null; then echo {self.tag}_RUNNING; exit 0; fi\n'
                + f'setsid nohup python3 {base}/{program} {base}/worker.json > {base}/worker.out 2>&1 < /dev/null &\n'
                + f'sleep 1\necho {self.tag}_STARTED\n')

    def start_task(self, name, runtime=None):
        started = self.clock()
        runtime = runtime or self.pick_runtime(started) or self.config.get('runtime', 'CPU-HM')
        self.event('START', f'{name}: requesting a {runtime} runtime')
        try:
            self.transport.delete_file(f'workers/{name}.json')
        except TransportError:
            pass
        kind, text = self.transport.colab_new(name, runtime, self.config.get('new_timeout_s', 420))
        if kind != 'ok':
            now = self.clock()
            until = now + self.config.get('capacity_backoff_s', 600)
            with self.lock:
                self.instances.pop(name, None)
                if len(self.runtimes()) > 1:
                    self.runtime_backoff[runtime] = max(float(self.runtime_backoff.get(runtime) or 0), until)
                    nxt = self.pick_runtime(now)
                    if nxt is None:
                        self.backoff_until = max(self.backoff_until, self.all_runtimes_blocked_until(now))
                else:
                    self.backoff_until = until
                    nxt = None
            ev_name = {'capacity': 'CAPACITY', 'limit': 'LIMIT'}.get(kind, 'START-FAILED')
            if len(self.runtimes()) > 1 and nxt is not None:
                self.event(ev_name, f'{name}: {runtime}: {text}; backing off {runtime} until {iso(until)}, falling back to {nxt}')
            else:
                self.event(ev_name, f'{name}: {text}; no new runtime before {iso(self.backoff_until)}')
            if kind not in ('capacity', 'limit'):
                try:
                    self.transport.colab_stop(name)
                except TransportError:
                    pass
            self.save_state()
            return
        allocated = self.clock() - started
        try:
            with self.lock:
                self.touched[name] = self.clock()
            script = self.launch_script(name)
            code, text = self.transport.colab_ssh(name, script, self.config.get('ssh_timeout_s', 120))
            if code != 0 or not (f'{self.tag}_STARTED' in text or f'{self.tag}_RUNNING' in text):
                code, text = self.transport.colab_ssh(name, script, self.config.get('ssh_timeout_s', 120))
            if code != 0 or not (f'{self.tag}_STARTED' in text or f'{self.tag}_RUNNING' in text):
                # ssh refused (2026-12-04: `colab ssh` answered HTTP 403 on fresh runtimes while the kernel worked): the same script through
                # the session's Jupyter kernel, a short fire-and-forget cell (the worker detaches itself)
                kernel_code, kernel_text = self.kernel_bash(name, script, self.config.get('ssh_timeout_s', 120))
                if kernel_code == 0 and (f'{self.tag}_STARTED' in kernel_text or f'{self.tag}_RUNNING' in kernel_text):
                    self.event('START-VIA-KERNEL', f'{name}: ssh failed (exit {code}: {colab_transport.tail(text, 1, 160)}); the worker was started through the kernel')
                    with self.lock:
                        self.kernel_only.add(name)
                else:
                    raise TransportError(f'the worker could not be started over ssh (exit {code}): {colab_transport.tail(text)}'
                                         f'; nor through the kernel (exit {kernel_code}): {colab_transport.tail(kernel_text, 2, 200)}')
        except TransportError as error:
            now = self.clock()
            until = now + self.config.get('capacity_backoff_s', 600)
            with self.lock:
                self.instances.pop(name, None)
                if len(self.runtimes()) > 1:
                    self.runtime_backoff[runtime] = max(float(self.runtime_backoff.get(runtime) or 0), until)
                    if self.pick_runtime(now) is None:
                        self.backoff_until = max(self.backoff_until, self.all_runtimes_blocked_until(now))
                else:
                    self.backoff_until = until
            self.event('START-FAILED', f'{name}: {runtime}: {error}')
            try:
                self.transport.colab_stop(name)
            except TransportError:
                pass
            self.save_state()
            return
        with self.lock:
            self.instances[name] = {'started_at': self.clock(), 'runtime': runtime}
            self.first_seen[name] = self.clock()
            for table in (self.hb_seen, self.heartbeats, self.hb_modtime):
                table.pop(name, None)
        if self.is_gpu_runtime(runtime):
            try:
                self.transport.colab_exec(name, cm().KEEPALIVE, timeout=60, idle=15)
            except TransportError:
                pass
        self.save_state()
        self.event('STARTED', f'{name}: {runtime} allocated in {allocated:.0f} s, worker launched after {self.clock() - started:.0f} s')

    def kernel_bash(self, name, script, timeout=120):
        """Run a bash script on the runtime through its Jupyter kernel (`colab exec`): (exit status, output). For SHORT scripts only (the
        launch script, a touch): the kernel path dies on flaky links, long work never goes through it."""
        import base64  # noqa: PLC0415
        body = base64.b64encode(script.replace('\r\n', '\n').encode('utf-8')).decode('ascii')
        cell = ('import base64, subprocess\n'
                f'_r = subprocess.run(["bash", "-s"], input=base64.b64decode("{body}").decode("utf-8"), capture_output=True, text=True)\n'
                'print(_r.stdout[-1500:])\nprint(_r.stderr[-500:])\nprint("KERNEL_BASH_EXIT", _r.returncode)\n')
        try:
            code, text = self.transport.colab_exec(name, cell, timeout=timeout, idle=min(90, int(timeout)))
        except TransportError as error:
            return None, str(error)
        return (0 if 'KERNEL_BASH_EXIT 0' in text else code or 1), text

    def stop_task(self, name, why):
        try:
            self.transport.colab_stop(name)
            self.event('STOP', f'{name}: {why}')
        except TransportError as error:
            self.event('STOP-FAILED', f'{name}: {error}')
            self.stopping.discard(name)

    def stop_instance(self, name, why):
        if not name.startswith(self.prefix):
            return
        self.stopping.add(name)
        self.spawn(f'stop:{name}', self.stop_task, name, why)

    def slots_of(self, name):
        slots = (self.heartbeats.get(name) or {}).get('slots')
        if isinstance(slots, list) and slots:
            return len(slots)
        rt = (self.instances.get(name) or {}).get('runtime')
        return self.expected_slots(rt)

    def next_name(self, sessions):
        used = set(sessions) | set(self.instances) | {key[6:] for key in self.active('start:')}
        used |= set(self.claims.values()) | set(self.remote.workers if self.remote else ())
        number = 1
        while f'{self.prefix}{number}' in used:
            number += 1
        return f'{self.prefix}{number}'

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

    def batch_info(self, **fields):
        """The status `batch` record: the batching settings plus the last decision (`waiting` True = a runtime is held back for a batch)."""
        info = {'min_batch': self.min_batch(), 'max_wait_min': self.max_wait_min(), 'backlog': 0, 'waiting': False, 'decision': None,
                'detail': None, 'oldest_wait_s': None, 'upstream': None, 'at': iso()}
        info.update(fields)
        return info

    def handed_over_at(self, entry):
        """When the module was handed to this stage (its latest `staged` history entry), else its last update; epoch seconds or None."""
        state = entry['state']
        for row in reversed(state.get('history') or []):
            if isinstance(row, dict) and row.get('state') == 'staged':
                stamp = parse_time(row.get('at'))
                if stamp:
                    return stamp
        return parse_time(state.get('updated_at'))

    def upstream(self):
        """(drained, why) of reduce_upstream.upstream; (None, why) when it cannot be told (not drained)."""
        try:
            return reduce_upstream.upstream(self.root, self.code_root)
        except Exception as error:  # noqa: BLE001
            return None, f'cannot tell: {type(error).__name__}: {error}'

    def batch_ready(self, backlog, entries):
        """May the FIRST runtime start (none is running or starting)? backlog >= colab_cpu_min_batch, or the upstream is drained, or the
        oldest module waited colab_cpu_max_wait_min. Records the decision in `batch_state` and the events (WAIT once per change, BATCH on a start)."""
        minimum, max_wait, count = self.min_batch(), self.max_wait_min(), len(backlog)
        stamps = [t for t in (self.handed_over_at(entries[rid]) for rid in backlog if rid in entries) if t]
        oldest = max(0.0, self.clock() - min(stamps)) if stamps else None
        info = self.batch_info(backlog=count, oldest_wait_s=round(oldest) if oldest is not None else None)
        why = None
        if minimum <= 1:
            why = 'batching off (colab_cpu_min_batch 1)'
        elif count >= minimum:
            why = f'backlog {count} >= {minimum}'
        elif max_wait and oldest is not None and oldest > max_wait * 60:
            why = f'oldest module waited {oldest / 60:.0f} min > {max_wait:g} min'
        else:
            drained, reason = self.upstream()
            info['upstream'] = {'drained': drained, 'why': reason}
            if drained:
                why = f'upstream drained ({reason})'
            else:
                detail = f'backlog {count} < {minimum}, upstream ' + ('busy' if drained is False else 'unknown') + f' ({reason})'
                self.batch_state = info | {'waiting': True, 'decision': 'wait', 'detail': detail}
                if detail != self.wait_note:
                    self.wait_note = detail
                    self.event('WAIT', detail)
                return False
        self.batch_state = info | {'decision': 'start', 'detail': why}
        if self.wait_note is not None and minimum > 1:
            self.event('BATCH', f'starting a runtime: {why}')
        self.wait_note = None
        return True

    def scale(self, remote, sessions, blocked, entries=None):
        config = self.config
        # the backlog: what waits or runs in Drive, plus modules uploading / just queued (the listing may predate them)
        work = remote.ready() | set(remote.claimed) | {rid for rid, e in (entries or {}).items()
                                                      if e['state'].get('state') in ('uploading', 'queued')}
        live, version = [], self.worker_version()
        for name in sessions:
            state = self.instance_state(name)
            beat = self.heartbeats.get(name) or {}
            if state == 'dead':
                self.stop_instance(name, f'no heartbeat for {config.get("dead_after_s", 900)} s')
            elif state == 'stopping' and name not in self.stopping:
                self.backoff_until = self.clock() + config.get('capacity_backoff_s', 600)
                self.stop_instance(name, f'the worker gave up: {beat.get("last_error") or "bootstrap failed"}')
            elif state == 'idle':
                since, at = parse_time(beat.get('since')), parse_time(beat.get('at'))
                idle_for = (at - since) if since and at else 0
                if beat.get('version') and beat.get('version') != version and not beat.get('rids'):
                    self.stop_instance(name, f'idle with an older worker ({beat.get("version")}; current {version})')
                elif idle_for >= config.get('idle_stop_s', 300) and (blocked or not (remote.ready() | (work - set(remote.claimed)))):
                    self.stop_instance(name, f'idle for {idle_for:.0f} s')
                else:
                    live.append(name)
            elif state in ('bootstrap', 'busy'):
                live.append(name)
        if blocked:
            self.batch_state = self.batch_info()
            return
        starting = [key[6:] for key in self.active('start:') if key[6:] not in live]
        now = self.clock()
        live_counts = {}
        for n in set(live) | set(starting):
            rt = (self.instances.get(n) or {}).get('runtime') or self.config.get('runtime', 'CPU-HM')
            live_counts[rt] = live_counts.get(rt, 0) + 1
        runtime = self.pick_runtime(now, live_counts)
        target = math.ceil(len(work | set(self.uploading)) / max(1, int(config.get('backlog_per_slot', 1))))
        have = sum(self.slots_of(n) for n in live) + sum(self.slots_of(n) for n in starting)
        count, cap = len(live) + len(starting), self.max_instances()
        backlog = work | set(self.uploading)
        self.batch_state = self.batch_info(backlog=len(backlog))
        if have >= target or count >= cap or runtime is None or self.backoff_until > now:
            return
        room = max(1, int(config.get('start_parallel', 3))) - len(starting)
        if room <= 0:
            return
        if not live and not starting and not self.batch_ready(backlog, entries or {}):
            return
        self.refresh_usage(force=self.balance is None or self.clock() - self.usage_at > 60)
        if self.balance is None:
            self.event('NO-START', 'the compute-unit balance cannot be read; no runtime is started', once='nobalance')
            return
        self.clear('nobalance')
        if self.balance - config.get('cu_reserve', 50) <= 0:
            self.event('NO-START', f'balance {self.balance} is not above the reserve {config.get("cu_reserve", 50)}', once='reserve')
            return
        self.clear('reserve')
        limit = float(config.get('max_cu_per_hour', 10))
        live_cu = sum(self.cu_per_hour((self.instances.get(n) or {}).get('runtime')) for n in set(live) | set(starting))
        for _ in range(room):
            runtime = self.pick_runtime(self.clock(), live_counts)
            if have >= target or count >= cap or runtime is None or self.backoff_until > self.clock():
                break
            per = self.cu_per_hour(runtime)
            if live_cu + per > limit:
                self.event('NO-START', f'{count} runtimes ({live_cu:.2f} CU/h) + {per} CU/h; max_cu_per_hour {limit:g} allows no more', once='cuhour')
                break
            name = self.next_name(sessions)
            with self.lock:
                self.instances[name] = {'started_at': self.clock(), 'runtime': runtime}
            self.spawn(f'start:{name}', self.start_task, name, runtime)
            live_counts[runtime] = live_counts.get(runtime, 0) + 1
            have += self.expected_slots(runtime)
            live_cu += per
            count += 1

    def requeue_claims(self, entries, remote, sessions):
        now, dead_after = self.clock(), self.config.get('dead_after_s', 900)
        live = {n for n in sessions if n not in self.stopping and self.instance_state(n) != 'dead'} | {k[6:] for k in self.active('start:')}
        claims = set(remote.claimed)
        for table in (self.claims, self.claim_since, self.gone):
            for rid in [r for r in table if r not in claims]:
                table.pop(rid, None)
        for name in [n for n, at in self.early_gone.items() if now - at > dead_after]:
            self.early_gone.pop(name, None)
        unread = [rid for rid in claims if rid in entries and rid not in self.claims and 'claim.json' in remote.claimed.get(rid, set())]
        for rid, claim in zip(unread, self.pool_map(lambda r: self.read_remote_json(f'queue/claimed/{r}/claim.json'), unread)):
            if (claim or {}).get('vm'):
                self.claims[rid] = claim['vm']
        for rid in claims:
            if rid not in entries:
                continue
            vm = self.claims.get(rid)
            reason, lost = None, False
            held = set((self.heartbeats.get(vm) or {}).get('rids') or []) if vm else set()
            if vm is None:
                if now - self.claim_since.setdefault(rid, now) > dead_after:
                    reason = 'its claim was never confirmed'
            elif vm not in live:
                self.gone[rid] = self.gone.get(rid, 0) + 1
                if self.gone[rid] >= GONE_TICKS:
                    reason, lost = f'its worker {vm} is gone', True
                    if vm in self.early_gone:                   # Google ended the runtime early: not the job's fault
                        reason, lost = f'its worker {vm} was ended early', 'early'
            elif rid not in held and self.instance_state(vm) != 'bootstrap':
                if now - self.claim_since.setdefault(rid, now) > dead_after:
                    reason = f'its worker {vm} is not working on it'
            else:
                self.gone.pop(rid, None)
                self.claim_since.pop(rid, None)
            if reason:
                self.requeue(rid, entries[rid], reason, lost)

    def requeue(self, rid, entry, reason, lost=False):
        out, state = entry['out'], entry['state']
        field, limit = ('early_requeues', self.config.get('max_early_requeues', 20)) if lost == 'early' else             ('gone_requeues', self.config.get('max_gone_requeues', 3)) if lost else ('requeues', self.config.get('max_requeues', 1))
        count = int(state.get(field) or 0)
        try:
            if count >= limit:
                self.transport.move(f'queue/claimed/{rid}', f'queue/failed/{rid}')
                entry['state'] = self.set_state(out, 'failed', reason, error=f'{reason} (after {count} requeue(s))')
                self.event('FAILED', f'{rid}: {reason} (after {count} requeue(s))')
            else:
                self.transport.delete_file(f'queue/claimed/{rid}/claim.json')
                self.transport.move(f'queue/claimed/{rid}', f'queue/pending/{rid}')
                entry['state'] = self.set_state(out, 'queued', f'requeued: {reason}', **{field: count + 1})
                self.event('REQUEUE', f'{rid}: {reason}')
        except TransportError as error:
            self.event('REQUEUE-RETRY', f'{rid}: {error}', once=f'requeue:{rid}')
            return
        self.clear(f'requeue:{rid}')
        for table in (self.claims, self.claim_since, self.gone):
            table.pop(rid, None)

    def touches(self, sessions):
        interval = self.config.get('touch_interval_s', 600)
        now = self.clock()
        for name in sessions:
            if not name.startswith(self.prefix) or name in self.stopping or f'start:{name}' in self.tasks \
                    or self.active(f'touch:{name}') or now - self.touched.get(name, 0) < interval:
                continue
            with self.lock:
                self.touched[name] = now
            self.spawn(f'touch:{name}', self.touch_task, name)

    def touch_task(self, name):
        try:
            if name in self.kernel_only:                       # a runtime whose ssh is refused: the touch is a kernel connection
                code, text = self.kernel_bash(name, 'true\n', self.config.get('touch_timeout_s', 90))
            else:
                code, text = self.transport.colab_ssh(name, 'true\n', self.config.get('touch_timeout_s', 90))
                if code != 0:                                  # (also a runtime started before a manager restart: `kernel_only` is not saved)
                    kernel_code, kernel_text = self.kernel_bash(name, 'true\n', self.config.get('touch_timeout_s', 90))
                    if kernel_code == 0:
                        code, text = 0, kernel_text
                        with self.lock:
                            self.kernel_only.add(name)
        except TransportError as error:
            code, text = None, str(error)
        with self.lock:
            self.touch_ok[name] = (self.clock(), code == 0)
            if code != 0:
                self.touched[name] = self.clock() - self.config.get('touch_interval_s', 600) + 60
        if code != 0:
            self.event('TOUCH-FAILED', f'{name}: exit {code}: {colab_transport.tail(text)}', once=f'touch:{name}')
        else:
            self.clear(f'touch:{name}')

    def ping_gpus(self, sessions):
        """Send Colab tunnel keep-alive pings for GPU reduction runtimes (e.g. L4) so they are not reclaimed at ~45 min."""
        gpu_names = [n for n in sessions if n.startswith(self.prefix) and n not in self.stopping
                     and f'start:{n}' not in self.tasks
                     and self.is_gpu_runtime((self.instances.get(n) or {}).get('runtime'))]
        if not gpu_names or self.clock() - self.ping_at < self.config.get('keepalive_ping_s', 240) or self.active('ping'):
            return
        self.ping_at = self.clock()
        self.spawn('ping', self.ping_task, gpu_names)

    def ping_task(self, names):
        try:
            self.transport.colab_keepalive(names)
            self.clear('ping')
        except TransportError as error:
            self.event('PING-FAILED', str(error), once='ping')

    def set_remote_pause(self, remote, blocked):
        try:
            if blocked and not remote.paused:
                self.transport.write_text('queue/pending/_PAUSE', f'{iso()} {blocked}\n')
                remote.paused = True
            elif not blocked and remote.paused:
                self.transport.delete_file('queue/pending/_PAUSE')
                remote.paused = False
        except TransportError as error:
            self.event('PAUSE-MARKER', str(error), once='pausemarker')

    # ------------------------------------------------------------------ d. downloads
    def download_step(self, entries, blocked):
        config = self.config
        if blocked or not self.downloads_enabled() or not cm().in_window(config.get('download_window')):
            return
        waiting = sorted((e['state'].get('updated_at') or '', rid) for rid, e in entries.items()
                         if e['state'].get('state') == 'processed' and f'download:{rid}' not in self.tasks)
        for _, rid in waiting:
            if len(self.active('download:')) >= max(1, int(config.get('download_parallel', 1))):
                break
            out = entries[rid]['out']
            try:
                free = shutil.disk_usage(out).free
            except OSError:
                free = None
            if free is not None and free < config.get('min_free_gb', 10) * 2**30:
                self.event('LOW-DISK', f'{free / 2**30:.1f} GB free at {Path(out).anchor}; downloads wait', once='lowdisk')
                return
            self.clear('lowdisk')
            self.spawn(f'download:{rid}', self.download_task, rid, out)

    def download_task(self, rid, out):
        out = Path(out)
        partial = out / self.partial_name
        self.set_state(out, 'downloading', 'download started')
        started = self.clock()
        with self.lock:
            self.downloading[rid] = {'rid': rid, 'out': str(out), 'total': None, 'started': started}
        try:
            partial.unlink(missing_ok=True)
            result = self.read_remote_json(f'queue/done/{rid}/result.json')
            if not result or not result.get('sha256'):
                raise TransportError('result.json is missing or unreadable')
            self.downloading[rid]['total'] = result.get('bytes')
            self.transport.download(f'queue/done/{rid}/result.tgz', partial, self.config.get('bwlimit'),
                                    self.config.get('download_timeout_s', 3600))
            digest = hashlib.sha256()
            with open(partial, 'rb') as handle:
                for block in iter(lambda: handle.read(1 << 20), b''):
                    digest.update(block)
            if digest.hexdigest() != result['sha256']:
                raise ValueError(f'sha256 mismatch (got {digest.hexdigest()[:12]}, expected {str(result["sha256"])[:12]})')
            names = self.rb.install_results(out, partial, result.get('remote_root'), self.root, self.config.get('result_exclude') or ())
            partial.unlink(missing_ok=True)
            seconds = self.clock() - started
            timings = result.get('timings') or {}
            self.set_state(out, 'downloaded', f'{result.get("bytes", 0) / 1e6:.1f} MB downloaded in {seconds:.0f} s',
                           result={'vm': result.get('vm'), 'slot': result.get('slot'), 'seconds': result.get('seconds'), 'timings': timings,
                                   'host': result.get('host'), 'code': result.get('code'), 'bytes': result.get('bytes'),
                                   'download_seconds': round(seconds, 1), 'installed': names, 'downloaded_at': self.rb.now()})
            with self.lock:
                self.stats['modules'] = int(self.stats.get('modules', 0)) + 1
                self.stats['seconds'] = float(self.stats.get('seconds', 0)) + float(timings.get('total_s') or result.get('seconds') or 0)
                last = list(self.stats.get('last') or [])
                last.append({'rid': rid, 'vm': result.get('vm'), 'seconds': result.get('seconds'), 'timings': timings,
                             'max_child_rss_mb': (result.get('host') or {}).get('max_child_rss_mb'), 'at': self.rb.now()})
                self.stats['last'] = last[-20:]
            self.download_fails.pop(rid, None)
            self.clear(f'download:{rid}')
            self.event('DOWNLOADED', f'{rid}: {result.get("bytes", 0) / 1e6:.1f} MB in {seconds:.0f} s; processed in '
                                     f'{timings.get("total_s")} s on {result.get("vm")}')
            self.finish_downloaded(rid, None)
            self.save_state()
            self.maybe_finalize(out)
        except (TransportError, OSError) as error:
            partial.unlink(missing_ok=True) if partial.exists() else None
            self.set_state(out, 'processed', f'download failed ({error}); will retry')
            self.event('DOWNLOAD-RETRY', f'{rid}: {error}', once=f'download:{rid}')
        except (ValueError, self.rb.Stop) as error:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            count = self.download_fails[rid] = self.download_fails.get(rid, 0) + 1
            if isinstance(error, self.rb.Stop) or count >= self.config.get('download_retries', 3):
                self.set_state(out, 'failed', 'download', error=f'result rejected: {error}')
                self.event('FAILED', f'{rid}: result rejected: {error}')
            else:
                self.set_state(out, 'processed', f'download failed ({error}); will retry')
                self.event('DOWNLOAD-RETRY', f'{rid}: {error}')
        finally:
            with self.lock:
                self.downloading.pop(rid, None)

    def maybe_finalize(self, out):
        """If every module of this module's job is now reduced, mark it converted (0 credits) and move complete sets into completed/."""
        if self.label != 'reduce' or not self.threads:
            return
        state = self.rb.read_state(out) or {}
        spec = state.get('spec') or {}
        set_name, job_id = spec.get('set'), spec.get('job_id')
        if not set_name or not job_id:
            return
        job_name = f'{set_name}--{job_id}'
        job_dir = next((self.root / stage / job_name for stage in ('processing', 'multiview_ready')
                        if (self.root / stage / job_name / '.tripo-job.json').is_file()), None)
        if job_dir is None:
            return
        rec = self.rb.read_json(job_dir / '.tripo-job.json', {}) or {}
        if str(rec.get('state') or '').startswith('converted'):
            return
        modules = rec.get('modules') or []
        if not modules:
            return
        for m in modules:
            md = self.root / 'models' / set_name / job_id / m['race_gender'] / m['module']
            if not (md / 'reduced' / 'manifest.json').is_file():
                return
        if (self.batch / 'convert_locks' / f'{job_name}.lock').exists():
            return
        self.spawn(f'finalize:{job_name}', self.finalize_task, set_name, job_name)

    def finalize_task(self, set_name, job_name):
        if (self.batch / 'convert_locks' / f'{job_name}.lock').exists():
            return
        convert_job_py = self.code_root / 'tools' / 'tripo_pipeline' / 'convert_job.py'
        finish_sets_py = self.code_root / 'tools' / 'tripo_pipeline' / 'finish_sets.py'
        if not convert_job_py.is_file():
            return
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            proc = subprocess.run([sys.executable, '-X', 'utf8', str(convert_job_py), job_name],
                                  cwd=str(self.root), capture_output=True, text=True, timeout=600, creationflags=flags)
            if proc.returncode != 0:
                tail = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()[-250:]
                self.event('FINALIZE-WARN', f'{job_name}: exit {proc.returncode}: {tail}')
                return
            self.event('FINALIZED', f'{job_name}: all modules reduced -> marked converted (0 credits)')
            if finish_sets_py.is_file():
                fproc = subprocess.run([sys.executable, '-X', 'utf8', str(finish_sets_py), '--set', set_name, '--apply'],
                                       cwd=str(self.root), capture_output=True, text=True, timeout=180, creationflags=flags)
                if fproc.returncode == 0 and 'moved' in (fproc.stdout or '').lower():
                    self.event('COMPLETED', f'{set_name}: moved to completed/ (ready for 3D tab)')
        except (subprocess.TimeoutExpired, OSError) as error:
            self.event('FINALIZE-WARN', f'{job_name}: {error}')

    def gate(self):
        """Why reductions are paused, else None: CONVERT_HOLD, Pause all (`mode pause`), unreadable mode, or an independent manual PAUSE.
        `mode pause-conversions` pauses 3D conversions only and lets already-converted reductions keep running."""
        hold = self.batch / 'CONVERT_HOLD'
        if hold.exists():
            data = self.rb.read_json(hold, {})
            return f'CONVERT_HOLD: {(data.get("reason") if isinstance(data, dict) else None) or "conversion hold"}'
        try:
            v2 = str(self.code_root / 'tools' / 'preview' / 'v2')
            if v2 not in sys.path:
                sys.path.insert(0, v2)
            import modes  # noqa: PLC0415
            mode, pause, own = modes.pause_state(self.root)
            problem = modes.mode_unreadable(mode)
            if problem:
                return f'manual pause unknown: {problem}'
            pauses = [p for p in modes.manual_pauses(self.root, mode, pause, own)
                      if not (p.get('kind') == 'mode' and mode.get('mode') in ('pause-conversions', 'monsters-only'))]
            if not pauses:
                return None
            return 'manual pause: ' + '; '.join(str(p.get('reason') or 'paused') for p in pauses)
        except Exception:  # noqa: BLE001
            mode_file = self.batch / 'supervisor_mode.json'
            if mode_file.exists():
                m = self.rb.read_json(mode_file)
                if not isinstance(m, dict) or m.get('mode') == 'pause':
                    return f'manual pause: mode {m.get("mode") if isinstance(m, dict) else "unreadable"}'
            pause_file = self.batch / 'PAUSE'
            if pause_file.exists():
                p = self.rb.read_json(pause_file)
                if not isinstance(p, dict):
                    return 'manual pause: unreadable PAUSE file'
                reason = str(p.get('reason') or 'PAUSE file')
                if reason not in ('user active', 'user active (views keep running)', 'manual pause-conversions', 'manual monsters-only'):
                    return f'manual pause: {reason}'
            return None

    def recover(self):
        for rid, entry in self.entries().items():
            name = entry['state'].get('state')
            if name == 'downloading':
                self.set_state(entry['out'], 'processed', 'download interrupted; will restart')
            elif name == 'uploading':
                self.set_state(entry['out'], 'staged', 'upload interrupted; will restart')

    # ------------------------------------------------------------------ e. status
    def account_runtime(self, sessions):
        """Runtime seconds (and per-runtime CU) of the managed sessions since the last loop."""
        now = self.clock()
        if self.last_tick is not None and sessions:
            live = [n for n in sessions if n.startswith(self.prefix)]
            dt = min(now - self.last_tick, 600)
            with self.lock:
                self.stats['runtime_s'] = float(self.stats.get('runtime_s', 0)) + len(live) * dt
                cu_add = sum(dt / 3600 * self.cu_per_hour((self.instances.get(n) or {}).get('runtime')) for n in live)
                base_cu = float(self.stats['cu_spent']) if 'cu_spent' in self.stats else (
                    (float(self.stats.get('runtime_s', 0)) - len(live) * dt) / 3600 * self.cu_per_hour())
                self.stats['cu_spent'] = base_cu + cu_add
        self.last_tick = now

    def wanted(self, setting):
        """Whether the Queue setting (`rb.location`) hands new work to this stage (the status mode `idle` rather than `off`)."""
        return setting == 'colab_cpu'

    def status(self, entries, blocked):
        counts = {name: 0 for name in self.rb.STATES if name != 'downloaded'}
        for entry in entries.values():
            name = entry['state'].get('state')
            if name in counts:
                counts[name] += 1
        instances = []
        for name in sorted(set(self.sessions or []) | {key[6:] for key in self.active('start:')}):
            beat = self.heartbeats.get(name) or {}
            inst_rt = (self.instances.get(name) or {}).get('runtime') or self.config.get('runtime', 'CPU-HM')
            instances.append({'name': name, 'gpu': inst_rt, 'kind': 'gpu' if self.is_gpu_runtime(inst_rt) else 'cpu', 'state': self.instance_state(name),
                              'qid': (beat.get('rids') or [None])[0], 'qids': beat.get('rids') or [], 'slots': beat.get('slots') or [],
                              'since': beat.get('since'), 'heartbeat_at': beat.get('at'), 'jobs_done': beat.get('jobs_done', 0),
                              'failed': beat.get('failed', 0), 'last_error': beat.get('last_error'), 'version': beat.get('version'),
                              'cpus': beat.get('cpus'), 'ram_gb': beat.get('ram_gb'), 'ram_free_gb': beat.get('ram_free_gb'),
                              'load': beat.get('load'), 'touched_at': iso(self.touch_ok[name][0]) if name in self.touch_ok else None,
                              'touch_ok': self.touch_ok[name][1] if name in self.touch_ok else None})
        with self.lock:
            uploads = [dict(u) for u in self.uploading.values()]
            downloads = [dict(d) for d in self.downloading.values()]
            stats = json.loads(json.dumps(self.stats))
        for item in downloads:
            try:
                item['bytes'] = (Path(item['out']) / self.partial_name).stat().st_size
            except OSError:
                item['bytes'] = 0
            item['qid'] = item.pop('rid')
        for item in uploads:
            item['qid'] = item.pop('rid')
            item['elapsed_s'] = round(self.clock() - item.pop('started'), 1)
        modules = int(stats.get('modules') or 0)
        cu_spent = float(stats['cu_spent']) if 'cu_spent' in stats else float(stats.get('runtime_s') or 0) / 3600 * self.cu_per_hour()
        in_flight = sum(counts[n] for n in counts if n != 'failed')
        setting = self.rb.location(self.root)
        mode = 'paused' if blocked else 'active' if in_flight or instances else 'idle' if self.wanted(setting) else 'off'
        now = self.clock()
        active_rt = self.pick_runtime(now) or self.config.get('runtime', 'CPU-HM')
        status = {'updated_at': iso(), 'pid': os.getpid(), 'mode': mode, 'paused_reason': blocked, 'setting': setting,
                  'balance': self.balance, 'rate_hourly': self.rate, 'cu_reserve': self.config.get('cu_reserve', 50),
                  'runtime': active_rt, 'cu_per_hour': self.cu_per_hour(active_rt),
                  'runtime_backoff': {k: iso(v) for k, v in self.runtime_backoff.items() if v > now},
                  'max_instances': self.max_instances(), 'max_cu_per_hour': self.config.get('max_cu_per_hour', 10),
                  'instances': instances, 'backlog': counts, 'batch': self.batch_state | {'min_batch': self.min_batch(),
                                                                                         'max_wait_min': self.max_wait_min()},
                  'uploads': {'active': uploads, 'window': self.upload_window(), 'bwlimit': self.upload_bwlimit()},
                  'downloads': {'enabled': self.downloads_enabled(), 'active': downloads, 'waiting': counts['processed'],
                                'window': self.config.get('download_window'), 'bwlimit': self.config.get('bwlimit')},
                  'stats': {'modules': modules, 'mean_s': round(float(stats.get('seconds') or 0) / modules, 1) if modules else None,
                            'runtime_h': round(float(stats.get('runtime_s') or 0) / 3600, 2), 'cu_spent': round(cu_spent, 3),
                            'cu_per_module': round(cu_spent / modules, 4) if modules else None, 'last': (stats.get('last') or [])[-10:]},
                  'backoff_until': iso(self.backoff_until) if self.backoff_until > self.clock() else None,
                  'worker_version': self.worker_version(), 'orphans': self.orphans[:50], 'events': list(self.events)[-30:]}
        try:
            self.rb.write_json(self.status_file, status)
        except OSError:
            pass
        return status

    # ------------------------------------------------------------------ the loop
    def tick(self):
        blocked = self.gate()
        if blocked:
            self.event('PAUSED', blocked, once=f'paused:{blocked}')
        else:
            for key in [k for k in self.once if k.startswith('paused:')]:
                self.event('RESUMED', key[7:])
                self.clear(key)
        entries = self.entries()
        busy = bool(entries) or bool(self.instances) or bool(self.sessions) or bool(self.tasks)
        if not busy and self.clock() - self.last_remote < self.config.get('idle_poll_s', 300):
            return self.status(entries, blocked)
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
            self.account_runtime(sessions)
        self.uploads(entries, remote, blocked)
        if remote is not None:
            self.set_remote_pause(remote, blocked)
            self.sync(entries, remote)
            if sessions is not None:
                self.read_heartbeats(sessions, remote)
                self.requeue_claims(entries, remote, sessions)
                self.scale(remote, sessions, blocked, self.entries())
                self.touches(sessions)
                self.ping_gpus(sessions)
        self.download_step(entries, blocked)
        self.save_state()
        return self.status(self.entries(), blocked)

    def stop_all(self, why='stop-instances'):
        names = self.transport.colab_sessions()
        for name in names:
            if name.startswith(self.prefix):
                try:
                    self.transport.colab_stop(name)
                    self.event('STOP', f'{name}: {why}')
                except TransportError as error:
                    self.event('STOP-FAILED', f'{name}: {error}')
        return names

    def run(self, interval=None, once=False, exit_when_done=False, stop_on_exit=False, stop_event=None):
        interval = self.config.get('loop_interval_s', 30) if interval is None else interval
        stop_file = self.batch / self.STOP_FILE
        self.recover()
        self.event('MANAGER', f'started (pid {os.getpid()}, max_instances {self.max_instances()}, namespace {self.config.get("namespace") or "-"})')

        def stopping():
            return self.stop_requested or (stop_event is not None and stop_event.is_set()) or stop_file.exists()
        try:
            while not stopping():
                try:
                    self.tick()
                except Exception as error:  # noqa: BLE001
                    self.event('ERROR', f'loop: {type(error).__name__}: {error}')
                if once:
                    break
                if exit_when_done and not self.entries() and not self.tasks:
                    break
                end = time.time() + interval
                while time.time() < end and not stopping():
                    time.sleep(min(1.0, max(0.0, end - time.time())))
        finally:
            stop_file.unlink(missing_ok=True)
            for thread in [t for t in list(self.tasks.values()) if isinstance(t, threading.Thread)]:
                if thread.name.startswith(tuple(f'{self.label}-{kind}:' for kind in ('start', 'stop', 'download', 'upload'))):
                    thread.join(timeout=60 if not stop_on_exit else self.config.get('new_timeout_s', 420) + 240)
            if stop_on_exit:
                try:
                    self.stop_all('manager exit')
                except TransportError as error:
                    self.event('STOP-FAILED', str(error))
            self.event('MANAGER', 'stopped')
            try:
                self.status(self.entries(), self.gate())
            except Exception:  # noqa: BLE001
                pass


def start_thread(root=None, stop_event=None, namespace=None, cls=None):
    """Run the manager in a daemon thread of the calling process (colab_manager.py run) when no other one holds its lock. Returns
    (thread, stop_event) or (None, None)."""
    cls = cls or ReduceManager
    root = Path(ROOT if root is None else root)
    lock = cm().InstanceLock(cls.rb.batch_dir(root) / cls.LOCK_FILE)
    if not lock.acquire():
        print(f'{cls.label} manager: already running (pid {lock.holder()}); not starting it in this process', flush=True)
        return None, None
    config = cls.rb.load_config()
    if namespace:
        config['namespace'] = namespace
    stop_event = stop_event or threading.Event()
    manager = cls(root, config)

    def body():
        try:
            manager.run(stop_event=stop_event)
        finally:
            lock.release()
    thread = threading.Thread(target=body, name=f'{cls.label}-manager', daemon=True)
    thread.start()
    return thread, stop_event


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', default=None, help='checkout (or scratch folder) whose .codex_jobs/_batch is used')
    parser.add_argument('--namespace', default=None, help='private Drive queue <remote_root>/ns/<NAME> (tests, pilots)')
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--interval', type=float, default=None)
    run.add_argument('--once', action='store_true')
    run.add_argument('--max-instances', type=int, default=None)
    run.add_argument('--downloads', choices=('on', 'off'), default=None, help='override the Queue setting colab_downloads')
    run.add_argument('--exit-when-done', action='store_true')
    run.add_argument('--stop-on-exit', action='store_true')
    sub.add_parser('status')
    sub.add_parser('stop-instances')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    config = rb.load_config()
    if args.namespace:
        config['namespace'] = args.namespace
    if args.command == 'status':
        holder = cm().InstanceLock(rb.batch_dir(root) / LOCK_FILE).holder()
        print(json.dumps({'running': bool(holder), 'pid': holder or None, 'status': rb.read_json(rb.batch_dir(root) / STATUS)}, indent=2))
        return 0
    transport = ReduceTransport(config)
    if args.command == 'stop-instances':
        names = ReduceManager(root, config, transport, threads=False).stop_all()
        print(f'stopped {len([n for n in names if n.startswith(config.get("session_prefix", "r3dc-"))])} session(s)')
        return 0
    lock = cm().InstanceLock(rb.batch_dir(root) / LOCK_FILE)
    if not lock.acquire():
        print(f'reduce manager already running (pid {lock.holder()})', file=sys.stderr)
        return 3
    manager = ReduceManager(root, config, transport, max_instances=args.max_instances,
                            downloads=None if args.downloads is None else args.downloads == 'on')

    def stop(*_):
        manager.stop_requested = True
    for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (OSError, ValueError):
                pass
    try:
        manager.run(args.interval, args.once, args.exit_when_done, args.stop_on_exit)
    finally:
        lock.release()
    return 0


if __name__ == '__main__':
    sys.exit(main())
