"""The app's layer builds on Colab CPU runtimes, manager side (tools/layers/COLAB.md): uploads, Colab CPU runtimes, downloads.

  layers_manager.py run [--once] [--exit-when-done] [--stop-on-exit] [--max-instances N]   the loop (single instance)
  layers_manager.py status                                                                print colab_layers_status.json
  layers_manager.py stop-instances                                                        stop every l3dc-* runtime now

Normally it is not started by hand: the `colab` service (colab_manager.py run) runs it in a thread of its own process beside the reduction
stage's manager (`start_thread`; `--no-layers` keeps it out). It takes `.codex_jobs/_batch/colab_layers_manager.lock`, so only one runs.

It IS the reduction stage's manager (reduce_manager.ReduceManager: the same loop, Drive queue, claim / requeue rules, runtime scaling, touches,
compute-unit accounting and status file layout) working on the layer jobs of layers_backend.py instead of modules:

  uploads     a job a client staged (layers_backend.submit) goes to `queue/pending/<lid>/` (inputs.tgz + job.json in ONE rclone copy, READY
              last; ~0.5 MB), the code snapshot (layers_code.py, ~2 MB) to `cache/code/<hash>.tgz` once per hash. No upload window (the task
              is `running` in the app meanwhile); the Queue setting `colab_upload_bwlimit` applies.
  runtimes    CPU high-RAM runtimes named l3dc-<n>, at most the Queue setting `colab_layer_instances` (else layers_config.json
              max_instances), for ceil(backlog / backlog_per_slot) worker slots; idle ones stop after `idle_stop_s`. NEVER a GPU runtime:
              `runtime` must be CPU-HM or CPU (anything else is refused at start).
  downloads   always (a result is ~1 MB and its task waits for it; the switch `colab_downloads` is for the big generation / reduction
              results): result.tgz is verified (sha256) and put into the job folder, state `downloaded`; the CLIENT verifies the build and
              publishes it (layers_task.py). Nothing here writes into models/.
  clients     a job whose client process is gone for `client_grace_s` (a Kill & retry, an app crash) and that no new client took over is
              withdrawn: its Drive folders are deleted and the job folder removed. Drive queue folders that belong to no job are deleted
              after `orphan_after_s`.

Gating: CONVERT_HOLD and the manual pauses (colab_manager.gate) stop uploads, runtime starts and downloads, as for the reduction stage.
"""
import argparse
import json
import shutil
import signal
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import layers_backend as lb  # noqa: E402
import layers_code  # noqa: E402
import reduce_manager  # noqa: E402
from colab_transport import TransportError  # noqa: E402
from reduce_manager import ReduceTransport, cm  # noqa: E402

CPU_RUNTIMES = ('CPU-HM', 'CPU')
TREE = ('queue/pending', 'queue/claimed', 'queue/done', 'queue/failed', 'workers')


class LayersTransport(ReduceTransport):
    """... plus `make_dir`: the queue's parent folders are made ONE AFTER THE OTHER before anything is uploaded (below)."""

    def make_dir(self, rel):
        self._rclone(['mkdir', self.path(rel)], timeout=120)

    def make_cache_dir(self, name):
        self._rclone(['mkdir', self.cache_path(name)], timeout=120)


class LayersManager(reduce_manager.ReduceManager):
    transport_class = LayersTransport
    rb = lb
    code = layers_code
    worker_files = (reduce_manager.GDRIVE_IO, reduce_manager.WORKER, HERE / 'remote' / 'layers_worker.py')
    STATUS, EVENTS, STATE_FILE, LOCK_FILE = lb.STATUS, 'colab_layers_events.log', 'colab_layers_manager_state.json', 'colab_layers_manager.lock'
    STOP_FILE = 'colab_layers_manager.stop'
    default_prefix, remote_base, tag, label = 'l3dc-', '/content/l3d', 'L3DC', 'layers'
    code_cache_dir, partial_name = 'colab_layers_code', '.result.tgz.partial'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.config.get('runtime', 'CPU-HM') not in CPU_RUNTIMES:
            raise ValueError(f'layers_config.json runtime {self.config.get("runtime")!r}: the layer builds run on CPU runtimes only {CPU_RUNTIMES}')
        self.client_gone, self.orphan_seen = {}, {}
        self.code_lock = threading.Lock()
        self.tree_ready = False

    def ensure_code(self):
        with self.code_lock:                       # several uploads at a time: the snapshot is still uploaded ONCE (Drive keeps same-name twins)
            self.ensure_tree()
            return super().ensure_code()

    def ensure_tree(self):
        """Google Drive lets two clients create the SAME folder twice (twin folders with one name). Uploads run in parallel here, and on a fresh
        Drive tree the first two each created `queue/pending`: one job's READY then landed in the other twin, a worker claimed a folder with
        READY only and could not fetch job.json (live test 2026-12-04). So the parent folders of the queue are created once, serially, before
        the first upload of this process; after that every writer only creates its own `<lid>` folder."""
        if self.tree_ready or not hasattr(self.transport, 'make_dir'):
            return
        for rel in TREE:
            self.transport.make_dir(rel)
        self.transport.make_cache_dir('code')
        self.tree_ready = True

    # ------------------------------------------------------------------ settings
    def max_instances(self):
        if self.max_override is not None:
            return max(0, int(self.max_override))
        return lb.max_instances(self.root, self.settings(), self.config)

    def min_batch(self):
        return max(1, int(self.config.get('min_batch', 1)))

    def max_wait_min(self):
        return max(0.0, float(self.config.get('max_wait_min', 0)))

    def downloads_enabled(self):
        return True if self.downloads_override is None else bool(self.downloads_override)

    def upload_window(self):
        return None

    def upload_bwlimit(self):
        value = self.settings().get('colab_upload_bwlimit')
        return value if value else self.config.get('upload_bwlimit')

    def upstream(self):
        return True, 'the app dispatches the tasks itself'

    def wanted(self, setting):
        return setting != 'local'

    def gate(self):
        return cm().gate(self.root)

    def worker_config(self, name, drive_creds=None):
        config, transport = self.config, self.transport
        out = {'vm': name, 'base': self.remote_base, 'queue': transport.path('queue'), 'workers': transport.path('workers'),
               'cache': f'{transport.remote}/cache', 'slots': config.get('worker_slots', 'auto'),
               'slot_cpus': config.get('slot_cpus', 1), 'slot_ram_gb': config.get('slot_ram_gb', 4), 'max_slots': config.get('max_slots', 8),
               'heartbeat_s': config.get('heartbeat_s', 30), 'poll_s': config.get('poll_s', 10),
               'job_timeout_s': config.get('job_timeout_s', 2400), 'pip': config.get('pip') or [], 'apt': config.get('apt') or []}
        if drive_creds:
            out['drive_creds'] = f'{self.remote_base}/drive_creds.json'
        return out

    # ------------------------------------------------------------------ jobs
    def entries(self):
        """{lid: {'out': job folder, 'state': dict}} of the jobs to look after. A job whose client is gone for `client_grace_s` is withdrawn
        first (another client of the same build takes a waiting job over before that: layers_backend.submit)."""
        now, grace = self.clock(), float(self.config.get('client_grace_s', 900))
        out = {}
        for rid, folder in self.rb.registered(self.root).items():
            state = self.rb.read_state(folder)
            if state is None or state.get('rid') != rid:
                continue
            if lb.client_alive(state):
                self.client_gone.pop(rid, None)
            elif now - self.client_gone.setdefault(rid, now) >= grace:
                self.withdraw(rid, state)
                continue
            out[rid] = {'out': folder, 'state': state}
        for rid in [r for r in self.client_gone if r not in out]:
            self.client_gone.pop(rid, None)
        return out

    def uploads(self, entries, remote, blocked):
        """A staged job whose folder is ALREADY in the Drive queue (an earlier client of the same build gave up and removed its job folder: the
        lid names the unit, the LOD and the fingerprint, so it is the same build) is not uploaded again and not left waiting: it goes on from
        where the queue has it."""
        if remote is not None:
            known = remote.ready() | set(remote.claimed) | remote.finished()
            for rid, entry in entries.items():
                if entry['state'].get('state') == 'staged' and rid in known and f'upload:{rid}' not in self.tasks:
                    entry['state'] = self.set_state(entry['out'], 'queued', 'already in the Drive queue (an earlier attempt of the same build)')
                    self.event('ADOPTED', f'{rid}: already in the Drive queue')
        super().uploads(entries, remote, blocked)

    def withdraw(self, rid, state):
        """A job nobody waits for: its Drive folders (a claimed one too: a worker that still builds it publishes an orphan, swept later) and
        its job folder go."""
        try:
            for folder in ('pending', 'claimed', 'done', 'failed'):
                self.transport.delete_dir(f'queue/{folder}/{rid}')
        except TransportError as error:
            self.event('WITHDRAW-RETRY', f'{rid}: {error}', once=f'withdraw:{rid}')
            return
        self.clear(f'withdraw:{rid}')
        self.client_gone.pop(rid, None)
        lb.remove(self.root, rid)
        self.event('WITHDRAWN', f'{rid}: its client (pid {(state.get("client") or {}).get("pid")}) is gone; state was {state.get("state")}')

    def sync(self, entries, remote):
        super().sync(entries, remote)
        self.sweep(remote)

    def sweep(self, remote):
        """Local job folders the manager released whose client is gone, and Drive queue folders of no known job (after `orphan_after_s`: a
        client that gave up while the manager was away, a worker that finished a withdrawn job)."""
        for rid, folder in lb.all_jobs(self.root).items():
            if (folder / lb.RELEASED).exists() and not lb.client_alive(lb.read_state(folder)):
                shutil.rmtree(folder, ignore_errors=True)
        now, limit = self.clock(), float(self.config.get('orphan_after_s', 3600))
        known = set(lb.all_jobs(self.root))
        orphans = (set(remote.done) | set(remote.failed) | set(remote.pending) | set(remote.claimed)) - known - {'_PAUSE'}
        for rid in [r for r in self.orphan_seen if r not in orphans]:
            self.orphan_seen.pop(rid, None)
        for rid in sorted(orphans):
            if now - self.orphan_seen.setdefault(rid, now) < limit:
                continue
            try:
                for folder in ('pending', 'claimed', 'done', 'failed'):
                    self.transport.delete_dir(f'queue/{folder}/{rid}')
                self.orphan_seen.pop(rid, None)
                self.event('SWEPT', f'{rid}: a result of no job')
            except TransportError:
                pass

    def remote_failure(self, rid, entry):
        """A job without a verdict (the worker's kind job | timeout | infra). Like the reduction stage; the failed folder in Drive is removed
        once the failure is recorded (the client reports it and the app retries the task)."""
        super().remote_failure(rid, entry)
        if (entry.get('state') or {}).get('state') == 'failed':
            try:
                self.transport.delete_dir(f'queue/failed/{rid}')
            except TransportError:
                pass


def start_thread(root=None, stop_event=None, namespace=None):
    """Run the layers manager in a daemon thread of the calling process (colab_manager.py run). (thread, stop_event) or (None, None)."""
    return reduce_manager.start_thread(root, stop_event, namespace, cls=LayersManager)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', default=None, help='checkout (or scratch folder) whose .codex_jobs/_batch is used')
    parser.add_argument('--namespace', default=None, help='private Drive queue <remote_root>/ns/<NAME> (tests, pilots)')
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--interval', type=float, default=None)
    run.add_argument('--once', action='store_true')
    run.add_argument('--max-instances', type=int, default=None)
    run.add_argument('--exit-when-done', action='store_true')
    run.add_argument('--stop-on-exit', action='store_true')
    sub.add_parser('status')
    sub.add_parser('stop-instances')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else ROOT
    config = lb.load_config()
    if args.namespace:
        config['namespace'] = args.namespace
    if args.command == 'status':
        holder = cm().InstanceLock(lb.batch_dir(root) / LayersManager.LOCK_FILE).holder()
        print(json.dumps({'running': bool(holder), 'pid': holder or None, 'status': lb.read_json(lb.status_path(root))}, indent=2))
        return 0
    transport = LayersTransport(config)
    if args.command == 'stop-instances':
        names = LayersManager(root, config, transport, threads=False).stop_all()
        print(f'stopped {len([n for n in names if n.startswith(config.get("session_prefix", "l3dc-"))])} session(s)')
        return 0
    lock = cm().InstanceLock(lb.batch_dir(root) / LayersManager.LOCK_FILE)
    if not lock.acquire():
        print(f'layers manager already running (pid {lock.holder()})', file=sys.stderr)
        return 3
    manager = LayersManager(root, config, transport, max_instances=args.max_instances)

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
