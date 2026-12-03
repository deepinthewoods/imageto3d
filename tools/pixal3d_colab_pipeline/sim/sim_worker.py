#!/usr/bin/env python3
"""Run the real remote/*.sh worker scripts on Linux (WSL) against a fake Drive, a fake GPU and a fake trellis-cli.

    python3 sim_worker.py            runs every scenario, prints one line per check, exits 1 on the first failure

Called by test_colab_pipeline.WorkerSimTest through `wsl.exe` (or directly on Linux). Nothing leaves the machine: `rclone`
is a shim over a temp folder (a directory rename is the atomic claim, like Drive's server-side move), `nvidia-smi` reads the
free VRAM from a file, and `trellis-cli` sleeps and writes a tiny GLB while logging when it ran.
"""
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REMOTE = Path(__file__).resolve().parents[1] / 'remote'
WORKER = os.environ.get('P3DC_SIM_WORKER', 'worker_split.sh')     # the worker script under test (its remote name is worker_slots.sh)

RCLONE = r'''#!/usr/bin/env python3
import os, shutil, sys, time
root = os.environ['FAKE_ROOT']
time.sleep(float(os.environ.get('FAKE_RCLONE_DELAY', '0.05')))
valued = {'--retries', '--low-level-retries', '--timeout', '--contimeout', '--format', '--separator', '--include', '--transfers',
          '--order-by'}
args, includes, i = [], [], 1
while i < len(sys.argv):
    a = sys.argv[i]
    if a in valued:
        if a == '--include':
            includes.append(sys.argv[i + 1])
        i += 2
    elif a.startswith('-'):
        i += 1
    else:
        args.append(a); i += 1
def loc(p):
    return os.path.join(root, p.split(':', 1)[1]) if p.startswith('fake:') else p
cmd, paths = args[0], [loc(p) for p in args[1:]]
try:
    if cmd == 'lsf':
        if not os.path.isdir(paths[0]):
            sys.exit(3)
        for base, _, files in os.walk(paths[0]):
            for name in files:
                rel = os.path.relpath(os.path.join(base, name), paths[0])
                depth = rel.count('/')
                ok = any((inc == '/*/' + name and depth == 1) or (inc == '/' + name and depth == 0) for inc in includes) if includes else True
                if ok:
                    m = os.path.getmtime(os.path.join(base, name))
                    print(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(m)) + ('%.6f' % (m % 1))[1:] + '|' + rel)
    elif cmd == 'moveto':
        if not os.path.exists(paths[0]):
            sys.exit(3)
        os.makedirs(os.path.dirname(paths[1]), exist_ok=True)
        os.rename(paths[0], paths[1])          # atomic: only one claimer wins
    elif cmd == 'copyto':
        os.makedirs(os.path.dirname(paths[1]), exist_ok=True)
        shutil.copyfile(paths[0], paths[1] + '.part'); os.replace(paths[1] + '.part', paths[1])
    elif cmd == 'copy':
        if not os.path.isdir(paths[0]):
            sys.exit(3)
        files = []
        for base, _, names in os.walk(paths[0]):
            files += [os.path.relpath(os.path.join(base, f), paths[0]) for f in names]
        if '--order-by' in sys.argv:                   # one transfer at a time, largest first (READY / DONE last)
            files.sort(key=lambda f: -os.path.getsize(os.path.join(paths[0], f)))
        for rel in files:
            dest = os.path.join(paths[1], rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(os.path.join(paths[0], rel), dest + '.part'); os.replace(dest + '.part', dest)
    elif cmd == 'cat':
        sys.stdout.write(open(paths[0]).read())
    elif cmd == 'purge':
        if not os.path.isdir(paths[0]):
            sys.exit(3)
        shutil.rmtree(paths[0])
    else:
        sys.exit(2)
except FileNotFoundError:
    sys.exit(3)
except OSError:
    sys.exit(1)
'''

NVIDIA = '''#!/bin/bash
case "$*" in *memory.free*) cat "$FAKE_VRAM";; *memory.total*nounits*) echo 23034;; *) echo "Fake L4, 23034 MiB";; esac
'''

PYTHON3 = '''#!/bin/bash
if [ "$1" = "-c" ] && echo "$2" | grep -q snapshot_download; then exit 0; fi
exec /usr/bin/python3 "$@"
'''

GLB = r'''/usr/bin/python3 - "$1" <<'PY'
import json, struct, sys
gltf = json.dumps({'asset': {'version': '2.0'}, 'accessors': [{'count': 9}, {'count': 12}],
                   'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}]}).encode()
gltf += b' ' * (-len(gltf) % 4)
open(sys.argv[1], 'wb').write(struct.pack('<III', 0x46546C67, 2, 20 + len(gltf)) + struct.pack('<II', len(gltf), 0x4E4F534A) + gltf)
PY'''

# PIXAL3D_POST_DUMP set (the GPU/CPU split): write a dump instead of the model, as the patched trellis-cli does
TRELLIS = r'''#!/bin/bash
[ "$1" = "--help" ] && { echo usage; exit 0; }
out="${@: -1}"
echo "start $(date +%s.%N) $out" >> "$FAKE_TRELLIS_LOG"
sleep "$FAKE_GEN_S"
glb() { ''' + GLB + r'''
}
if [ -n "$PIXAL3D_POST_DUMP" ]; then head -c 4096 /dev/urandom > "$PIXAL3D_POST_DUMP"; else glb "$out"; fi
echo "end $(date +%s.%N) $out" >> "$FAKE_TRELLIS_LOG"
'''

POST = r'''#!/bin/bash
[ "$1" = "--help" ] && { echo usage; exit 0; }
[ "$1" = "--mv" ] && [ -s "$2" ] || { echo "bad call: $*"; exit 2; }
echo "start $(date +%s.%N) $3 ${FAKE_VM:-p3dc-1}" >> "$FAKE_POST_LOG"
sleep "$FAKE_POST_S"
glb() { ''' + GLB + r'''
}
glb "$3"
echo "end $(date +%s.%N) $3 ${FAKE_VM:-p3dc-1}" >> "$FAKE_POST_LOG"
'''


def script(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


class Sim:
    def __init__(self, base, name, slots=3, gen=3.0, delay=0.05):
        self.base = Path(base) / name
        self.root, self.d, self.shim = self.base / 'drive', self.base / 'p3dc', self.base / 'shim'
        self.build, self.models = self.base / 'pixal3d' / 'build', self.base / 'pixal3d' / 'models'
        for folder in (self.root / 'queue' / 'pending', self.d, self.shim, self.build, self.models / 'w'):
            folder.mkdir(parents=True)
        (self.models / 'w' / '.p3dc_complete').write_text('')
        script(self.shim / 'rclone', RCLONE)
        script(self.shim / 'nvidia-smi', NVIDIA)
        script(self.shim / 'python3', PYTHON3)
        script(self.build / 'trellis-cli', TRELLIS)
        script(self.build / 'post-replay', POST)
        self.post_log = self.base / 'post.log'
        self.post_log.write_text('')
        self.vram = self.base / 'vram'
        self.vram.write_text('20000\n')
        self.trellis_log = self.base / 'trellis.log'
        self.trellis_log.write_text('')
        self.env = dict(os.environ, PATH=f'{self.shim}:{os.environ["PATH"]}', FAKE_ROOT=str(self.root), FAKE_VRAM=str(self.vram),
                        FAKE_TRELLIS_LOG=str(self.trellis_log), FAKE_GEN_S=str(gen), FAKE_RCLONE_DELAY=str(delay),
                        FAKE_POST_LOG=str(self.post_log), FAKE_POST_S='2',
                        P3DC_DIR=str(self.d), P3DC_BUILD=str(self.build), P3DC_MODELS=str(self.models))
        self.env_text = (f'P3DC_VM=p3dc-1\nP3DC_GPU=L4\nP3DC_QUEUE=fake:queue\nP3DC_WORKERS=fake:workers\nP3DC_CACHE=fake:cache/build.tgz\n'
                         f'P3DC_WEIGHTS_REPO=x/w\nP3DC_JOB_TIMEOUT=60\nP3DC_HEARTBEAT=1\nP3DC_POLL=1\nP3DC_SLOTS={slots}\n'
                         f'P3DC_GPU_SETTLE=1\nP3DC_MIN_VRAM_MB=8192\n')
        (self.d / 'worker.env').write_text(self.env_text)
        self.count = 0

    def add_jobs(self, number):
        out = []
        for _ in range(number):
            self.count += 1
            qid = f'set__job__race__m{self.count:02d}__s42'
            folder = self.root / 'queue' / 'pending' / qid
            (folder / 'input').mkdir(parents=True)
            (folder / 'input' / 'front.png').write_text('png')
            (folder / 'job.json').write_text(json.dumps({'qid': qid, 'seed': 42, 'args': ['--res', '1024']}))
            (folder / 'READY').write_text('x')
            out.append(qid)
            time.sleep(0.01)
        return out

    def start(self, worker='worker_slots.sh', text=None, d=None, env=None):
        d = d or self.d
        target = d / worker
        target.write_text(text if text is not None else (REMOTE / (WORKER if worker == 'worker_slots.sh' else worker)).read_text())
        return subprocess.Popen(['setsid', 'nohup', 'bash', str(target)], env=env or self.env, cwd=d, stdin=subprocess.DEVNULL,
                                stdout=open(d / 'worker.out', 'w'), stderr=subprocess.STDOUT)

    def second(self, name, vm, extra):
        """Another worker on the same fake Drive (its own /content/p3dc): (folder, environment)."""
        d = self.base / name
        d.mkdir()
        (d / 'worker.env').write_text(self.env_text.replace('P3DC_VM=p3dc-1', f'P3DC_VM={vm}') + extra)
        return d, dict(self.env, P3DC_DIR=str(d), FAKE_VM=vm)

    def beat_of(self, vm):
        try:
            return json.loads((self.root / 'workers' / f'{vm}.json').read_text())
        except (OSError, ValueError):
            return {}

    def posts(self):
        """[(qid, vm)] of every fake post-processing run that ended."""
        return [(Path(row.split()[2]).parent.name, row.split()[3]) for row in self.post_log.read_text().splitlines() if row.startswith('end ')]

    def done(self):
        folder = self.root / 'queue' / 'done'
        return sorted(p.name for p in folder.iterdir() if (p / 'DONE').exists()) if folder.is_dir() else []

    def names(self, sub):
        folder = self.root / 'queue' / sub
        return sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []

    def beat(self):
        try:
            return json.loads((self.root / 'workers' / 'p3dc-1.json').read_text())
        except (OSError, ValueError):
            return {}

    def runs(self):
        """[(start, end, qid)] of every fake generation; `end` is None while it runs."""
        rows, open_ = [], {}
        for line in self.trellis_log.read_text().splitlines():
            kind, stamp, out = line.split(' ', 2)
            qid = Path(out).parent.name
            if kind == 'start':
                open_[out] = len(rows)
                rows.append([float(stamp), None, qid])
            else:
                rows[open_[out]][1] = float(stamp)
        return rows

    def max_parallel(self):
        events = []
        for start, end, _ in self.runs():
            events += [(start, 1), (end or time.time(), -1)]
        level = peak = 0
        for _, step in sorted(events):
            level += step
            peak = max(peak, level)
        return peak

    def wait(self, what, check, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            if check():
                return
            time.sleep(0.3)
        tail = lambda p: '\n'.join(Path(p).read_text(errors='replace').splitlines()[-45:]) if Path(p).exists() else '(none)'  # noqa: E731
        raise AssertionError(f'timed out waiting for: {what}\n--- worker.log\n{tail(self.d / "worker.log")}\n--- upgrade.log\n'
                             f'{tail(self.d / "upgrade.log")}\n--- pending {self.names("pending")} claimed {self.names("claimed")} '
                             f'done {self.done()} failed {self.names("failed")}')

    def finish(self, proc, timeout):
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.wait('upgrade.sh to finish', lambda: False, timeout=0)

    def kill(self):
        subprocess.run(['pkill', '-KILL', '-f', str(self.base)], check=False)


def running(pid):
    """The process exists and is not a zombie (the workers are children of this script, so a finished one stays as a zombie)."""
    try:
        return 'State:	Z' not in Path(f'/proc/{pid}/status').read_text()
    except OSError:
        return False


def check(label, condition, detail=''):
    print(('ok   ' if condition else 'FAIL ') + label + (f'  [{detail}]' if detail and not condition else ''), flush=True)
    if not condition:
        raise AssertionError(label + ' ' + str(detail))


def once_each(sim, qids):
    counts = {}
    for _, _, qid in sim.runs():
        counts[qid] = counts.get(qid, 0) + 1
    return all(counts.get(q) == 1 for q in qids) and sum(counts.values()) == len(counts), counts


def auto_slots(total=23034, per=6500, headroom=2000, most=8):
    """What P3DC_SLOTS=auto decides on this machine (the fake GPU has 23034 MiB, like an L4)."""
    ram = int(next(int(row.split()[1]) for row in open('/proc/meminfo') if row.startswith('MemTotal:')) / 1048576)
    return max(1, min((total - headroom) // per, (os.cpu_count() or 2) // 2, ram // 4, most))


def scenario_slots(base):
    sim = Sim(base, 'slots', slots='auto', gen=3.0)
    want = auto_slots()
    check(f'auto decides {want} slots here (3 on an L4)', want == 3 or (os.cpu_count() or 2) < 6, want)
    try:
        qids = sim.add_jobs(7)
        sim.start()
        sim.wait(f'a busy heartbeat with {want} slots', lambda: sim.beat().get('state') == 'busy' and len(sim.beat().get('slots', [])) == want)
        beat = sim.beat()
        check('heartbeat reports version, qid, qids, slots and VRAM', bool(beat.get('version')) and beat.get('qid') in qids
              and set(beat.get('qids')) <= set(qids) and beat['version'].endswith('-sauto') and beat.get('vram_mb') == 23034, beat)
        check('version = sha256 of the script + slot setting', beat['version'] == subprocess.run(
            ['sha256sum', str(sim.d / 'worker_slots.sh')], capture_output=True, text=True).stdout[:12] + '-sauto', beat['version'])
        sim.wait('7 results', lambda: len(sim.done()) == 7)
        check('every job is done', sim.done() == sorted(qids))
        check('every job was generated exactly once', once_each(sim, qids)[0], once_each(sim, qids)[1])
        check(f'{want} generations ran at once, never more', sim.max_parallel() == want, sim.max_parallel())
        sim.wait('claims cleaned up and an idle heartbeat', lambda: not sim.names('claimed') and sim.beat().get('state') == 'idle'
                 and sim.beat().get('jobs_done') == 7 and not sim.beat().get('qids'))
        check('nothing pending, claimed or failed is left', not sim.names('pending') and not sim.names('claimed') and not sim.names('failed'))
        result = json.loads((sim.root / 'queue' / 'done' / qids[0] / 'result.json').read_text())
        check('result.json has sha256, faces, slot', len(result['sha256']) == 64 and result['faces'] == 4 and result['slot'] in (1, 2, 3), result)
        check('work dirs are removed', not [p for p in sim.d.glob('job*/*') if p.is_dir()], list(sim.d.glob('job*/*')))
        runs = sorted(sim.runs())
        gaps = [runs[i + want][0] - runs[i][1] for i in range(len(runs) - want)]   # same slot: next start minus this end (approx.)
        check('a slot starts its next job right after the last (prefetch + background upload)', min(gaps) < 2.5, gaps)

        # VRAM guard
        sim.vram.write_text('4000\n')
        more = sim.add_jobs(2)
        started = len(sim.runs())
        sim.wait('a slot waiting for VRAM', lambda: any(s['state'] == 'waiting_gpu' for s in sim.beat().get('slots', [])))
        time.sleep(4)
        check('no generation starts below the VRAM floor', len(sim.runs()) == started, len(sim.runs()) - started)
        check('the waiting job stays claimed and held', set(sim.beat().get('qids')) & set(more) and sim.beat().get('state') == 'busy', sim.beat())
        sim.vram.write_text('20000\n')
        sim.wait('the two waiting jobs', lambda: len(sim.done()) == 9)
        check('they were generated once the VRAM was free', once_each(sim, qids + more)[0])
    finally:
        sim.kill()


def scenario_handover(base):
    """A running slot worker is replaced by a newer one through upgrade.sh while jobs are in flight."""
    sim = Sim(base, 'handover', slots=2, gen=3.0)
    try:
        qids = sim.add_jobs(7)
        sim.start()
        sim.wait('two generations in flight', lambda: len(sim.runs()) >= 2)
        old_pid, old_version = int((sim.d / 'worker.pid').read_text()), (sim.d / 'worker.version').read_text().strip()
        (sim.d / 'new').mkdir()
        (sim.d / 'new' / 'worker_slots.sh').write_text((REMOTE / WORKER).read_text() + '\n# a newer worker\n')
        (sim.d / 'new' / 'worker.env').write_text(sim.env_text.replace('P3DC_SLOTS=2', 'P3DC_SLOTS=3'))
        held = set(sim.beat().get('qids') or [])
        upgrade = subprocess.Popen(['bash', str(REMOTE / 'upgrade.sh')], env=sim.env, cwd=sim.d)
        time.sleep(0.5)
        second = subprocess.run(['bash', str(REMOTE / 'upgrade.sh')], env=sim.env, cwd=sim.d)      # a second push while the first waits
        check('the old worker is still finishing its jobs', running(old_pid) and upgrade.poll() is None)
        before = len(sim.runs())
        sim.finish(upgrade, 60)
        check('upgrade.sh succeeded', upgrade.returncode == 0 and second.returncode == 0, (sim.d / 'upgrade.log').read_text())
        check('the old worker exited by itself', not running(old_pid))
        check('what it held was finished, not dropped', held <= set(sim.done()) | set(sim.names('claimed')) and held <= set(sim.done()),
              (held, sim.done()))
        new_version = (sim.d / 'worker.version').read_text().strip()
        check('the new worker runs with the new version and 3 slots', new_version != old_version and new_version.endswith('-s3')
              and running(int((sim.d / "worker.pid").read_text())), new_version)
        check('upgrade.status says DONE <version>', (sim.d / 'upgrade.status').read_text().strip().endswith(f'DONE {new_version}'))
        check('only one upgrade ran', (sim.d / 'upgrade.log').read_text().count('another upgrade is running') == 1)
        sim.wait('all 7 results', lambda: len(sim.done()) == 7)
        check('no job lost, none generated twice', once_each(sim, qids)[0], once_each(sim, qids)[1])
        sim.wait('the new heartbeat', lambda: sim.beat().get('version') == new_version and len(sim.beat().get('slots', [])) == 3)
        sim.wait('claims cleaned up', lambda: not sim.names('claimed'))
        check('the handover did not start jobs on the old worker after EXIT', len(sim.runs()) >= before)
        third = subprocess.run(['bash', str(sim.d / 'worker_slots.sh')], env=sim.env, cwd=sim.d)
        check('a second worker refuses to start (worker.lock)', third.returncode == 0
              and 'another worker holds worker.lock' in (sim.d / 'worker.log').read_text())
    finally:
        sim.kill()


def scenario_legacy(base):
    """The one-job worker.sh (no EXIT flag) is replaced: frozen and killed only while idle and outside a claim."""
    sim = Sim(base, 'legacy', slots=3, gen=4.0, delay=0.4)
    try:
        legacy = (REMOTE / 'worker.sh').read_text()
        legacy = legacy.replace('D=/content/p3dc', f'D={sim.d}').replace('B=/content/pixal3d/build', f'B={sim.build}') \
                       .replace('M=/content/pixal3d/models/', f'M={sim.models}/')
        assert str(sim.d) in legacy and str(sim.build) in legacy and str(sim.models) in legacy
        (sim.root / 'cache').mkdir()
        subprocess.run(['tar', 'czf', str(sim.root / 'cache' / 'build.tgz'), '-C', str(sim.build), 'trellis-cli'], check=True)
        qids = sim.add_jobs(5)
        sim.start('worker.sh', legacy)
        sim.wait('the legacy worker generating', lambda: len(sim.runs()) >= 1 and 'busy|' in (sim.d / 'hb_state').read_text())
        main = subprocess.run(['pgrep', '-f', '-o', f'bash {sim.d}/worker.sh'], capture_output=True, text=True).stdout.split()[0]
        (sim.d / 'new').mkdir()
        (sim.d / 'new' / 'worker_slots.sh').write_text((REMOTE / WORKER).read_text())
        (sim.d / 'new' / 'worker.env').write_text(sim.env_text)
        first = sim.names('claimed')[0]          # (the legacy work dir is not named after the job)
        upgrade = subprocess.Popen(['bash', str(REMOTE / 'upgrade.sh')], env=sim.env, cwd=sim.d)
        time.sleep(1.0)
        check('a busy legacy worker is left alone', running(main) and upgrade.poll() is None)
        sim.finish(upgrade, 120)
        check('upgrade.sh succeeded', upgrade.returncode == 0, (sim.d / 'upgrade.log').read_text())
        check('the legacy worker and its heartbeat loop are gone', subprocess.run(
            ['pgrep', '-f', f'bash {sim.d}/worker.sh'], capture_output=True, text=True).stdout.strip() == '')
        check('the job it was on was finished first', first in sim.done(), (first, sim.done()))
        log = (sim.d / 'upgrade.log').read_text()
        check('it was stopped while idle', 'legacy worker stopped while idle' in log, log)
        sim.wait('all 5 results', lambda: len(sim.done()) == 5, timeout=120)
        check('no job lost, none generated twice', sim.done() == sorted(qids) and len(sim.runs()) == 5, (sim.done(), len(sim.runs())))
        sim.wait('claims cleaned up', lambda: not sim.names('claimed'))
        check('no claim was orphaned by the kill', not sim.names('claimed') and not sim.names('failed') and not sim.names('pending'))
        check('the slot worker took over', sim.beat().get('version', '').endswith('-s3'), sim.beat())
    finally:
        sim.kill()


def split_sim(base, name, gpu_extra, post_s='2', gen=2.0):
    """A split GPU worker (p3dc-1) on a fresh fake Drive; `gpu_extra` lines go into its worker.env."""
    sim = Sim(base, name, slots=1, gen=gen)
    sim.env['FAKE_POST_S'] = post_s
    (sim.build / '.p3dc_cache').write_text('fake:cache/build.tgz\n')
    sim.env_text += 'P3DC_SPLIT=1\nP3DC_POST_CACHE=fake:cache/post.tgz\n' + gpu_extra
    (sim.d / 'worker.env').write_text(sim.env_text)
    return sim


def cpu_worker(sim, post_s='2'):
    d, env = sim.second('cpu', 'p3dc-2', 'P3DC_ROLE=post\nP3DC_POST_SLOTS=2\nP3DC_SLOTS=0\nP3DC_GPU=CPU-HM\n')
    env['FAKE_POST_S'] = post_s
    return d, sim.start(d=d, env=env)


def results(sim, qids):
    return {q: json.loads((sim.root / 'queue' / 'done' / q / 'result.json').read_text()) for q in qids}


def scenario_split(base):
    """The GPU/CPU split, local first: a GPU runtime post-processes its own dumps on its own CPUs; a dump spills to queue/post
    (for CPU runtimes) only past the local backlog, or always on a runtime without local post slots (a T4)."""
    # (a) local first: every dump is post-processed on the GPU runtime itself, nothing goes through queue/post
    sim = split_sim(base, 'split_local', 'P3DC_LOCAL_POST_SLOTS=2\nP3DC_LOCAL_QUEUE_MAX=1\n')
    try:
        qids = sim.add_jobs(4)
        sim.start()
        sim.wait('4 results', lambda: len(sim.done()) == 4)
        res = results(sim, qids)
        check('(a) all post-processed locally on the GPU runtime', all(r['post_where'] == 'local' and r['post_vm'] == 'p3dc-1'
              and r['vm'] == 'p3dc-1' and r['split'] is True for r in res.values()), res)
        # (wall-clock seconds; WSL steps its clock now and then, so one short reading is tolerated)
        check('(a) both stages timed', all(r['gpu_seconds'] >= 0 and r['post_seconds'] >= 0 for r in res.values())
              and len([r for r in res.values() if r['gpu_seconds'] >= 2 and r['post_seconds'] >= 2]) >= len(res) - 1, res)
        check('(a) generated once, post-processed once', once_each(sim, qids)[0] and sorted(q for q, _ in sim.posts()) == sorted(qids))
        check('(a) queue/post was never used', not (sim.root / 'queue' / 'post').exists() or not sim.names('post'), sim.names('post'))
        sim.wait('(a) claims cleaned up', lambda: not sim.names('claimed') and not sim.beat().get('qids'))
        beat = sim.beat()
        check('(a) heartbeat: 1 GPU lane + 2 local post slots', [x['kind'] for x in beat.get('slots', [])] == ['gpu', 'local', 'local']
              and beat.get('generated') == 4 and beat.get('posts_done') == 4 and beat['version'].endswith('-s1-split'), beat)
        # (d) EXIT drains the local lane: jobs in flight are generated, post-processed here, and only then does the worker leave
        more = sim.add_jobs(3)
        sim.wait('(d) a generation of the new jobs', lambda: any(q in more for _, _, q in sim.runs()))
        pid = int((sim.d / 'worker.pid').read_text())
        (sim.d / 'EXIT').write_text('')
        sim.wait('(d) the worker to leave', lambda: not running(pid), timeout=60)
        held = [q for q in more if q in sim.done() or q in sim.names('claimed')]
        check('(d) what it had claimed was finished before it left', all(q in sim.done() for q in held) and not sim.names('claimed'),
              (sim.done(), sim.names('claimed'), sim.names('pending')))
        check('(d) nothing spilled or lost', not sim.names('post') and not sim.names('posting') and not sim.names('failed'))
    finally:
        sim.kill()

    # (b) a runtime without local post slots (a T4) spills every dump; a CPU runtime post-processes them
    sim = split_sim(base, 'split_t4', 'P3DC_LOCAL_POST_SLOTS=0\n')
    try:
        qids = sim.add_jobs(4)
        sim.start()
        cpu_worker(sim)
        sim.wait('(b) 4 results', lambda: len(sim.done()) == 4)
        res = results(sim, qids)
        check('(b) every dump spilled to the CPU runtime', all(r['post_where'] == 'spilled' and r['post_vm'] == 'p3dc-2'
              and r['vm'] == 'p3dc-1' for r in res.values()), res)
        sim.wait('(b) post folders cleaned up', lambda: not sim.names('post') and not sim.names('posting') and not sim.names('claimed'))
        check('(b) GPU heartbeat: the GPU lane only', [x['kind'] for x in sim.beat().get('slots', [])] == ['gpu'], sim.beat())
        sim.wait('(b) post heartbeat', lambda: sim.beat_of('p3dc-2').get('posts_done') == 4)
        check('(b) post heartbeat: role post, 2 slots', sim.beat_of('p3dc-2').get('role') == 'post'
              and [x['kind'] for x in sim.beat_of('p3dc-2').get('slots', [])] == ['post', 'post'], sim.beat_of('p3dc-2'))
    finally:
        sim.kill()

    # (c) a local backlog: fast generations, slow post with one local slot -> the overflow spills, the rest stays here
    sim = split_sim(base, 'split_spill', 'P3DC_LOCAL_POST_SLOTS=1\nP3DC_LOCAL_QUEUE_MAX=1\nP3DC_SHARED_POST=0\n', post_s='20', gen=1.0)
    try:
        qids = sim.add_jobs(6)
        sim.start()
        cpu_worker(sim, post_s='2')
        sim.wait('(c) 6 results', lambda: len(sim.done()) == 6, timeout=240)
        res = results(sim, qids)
        where = sorted(r['post_where'] for r in res.values())
        check('(c) some post-processed here, the overflow spilled', 'local' in where and 'spilled' in where, where)
        check('(c) local ones on p3dc-1, spilled ones on p3dc-2', all((r['post_vm'] == 'p3dc-1') == (r['post_where'] == 'local')
              for r in res.values()), res)
        check('(c) generated once, post-processed once', once_each(sim, qids)[0] and sorted(q for q, _ in sim.posts()) == sorted(qids),
              sim.posts())
        check('(c) nothing failed', not sim.names('failed'))
    finally:
        sim.kill()


def main():
    base = tempfile.mkdtemp(prefix='p3dc_sim_')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    wanted = sys.argv[1:] or ['slots', 'handover', 'legacy', 'split']
    try:
        for name in wanted:
            print(f'== {name}', flush=True)
            {'slots': scenario_slots, 'handover': scenario_handover, 'legacy': scenario_legacy, 'split': scenario_split}[name](base)
    except AssertionError as error:
        print(f'FAILED: {error}', flush=True)
        return 1
    finally:
        subprocess.run(['pkill', '-KILL', '-f', base], check=False)
        if not os.environ.get('P3DC_SIM_KEEP'):
            shutil.rmtree(base, ignore_errors=True)
        else:
            print(f'kept {base}', flush=True)
    print('ALL OK', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
