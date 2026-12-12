"""Build the layers of ONE unit on a Colab CPU runtime with this checkout's own builder (tools/layers/COLAB.md).

  python layers_runner.py <job.json> <module dir> <out root> <result dir>

Runs inside the code snapshot (layers_code.py) extracted at /content/l3d/code/<hash>/imageto3d/ (ROOT), on a module folder the worker filled
with the job's four input files (`<set>/<job>/<race>/<module>/` = the same last four path parts as on the PC: they are the build's identity).
The command is the one the PC runs after its post-select step, CPU path:

  tools/layers/build.py module <module dir> --lod <lod> --out <out root> --cpu [--expect-source-sha256 HEX] [--mirror SPEC] [--arm-align hand]

Writes <result dir>/verdict.json = {verdict (build.py's last stdout line: the build record, or its failure), timings {build_s, total_s},
host {cpus, ram_gb, python, numpy, scipy, max_child_rss_mb}, code, rid, remote_root} and, for a build that worked, <result dir>/build/ = the
published build folder (<build_id>/: the slot GLBs + JSONs, scenes/, build.json). Nothing is published anywhere else: the PC verifies the
fingerprint and every slot digest again and publishes the build itself (layers_task.py).

Exit 0 whenever the builder gave a verdict (also a failed one: the PC reports it like a local failure), 1 when it gave none.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD_PY = ROOT / 'tools' / 'layers' / 'build.py'
STALE = 'inputs changed during build (retry)'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def host_info():
    info = {'cpus': os.cpu_count(), 'python': sys.version.split()[0], 'platform': sys.platform}
    try:
        import numpy  # noqa: PLC0415
        import scipy  # noqa: PLC0415
        info.update(numpy=numpy.__version__, scipy=scipy.__version__)
    except Exception as error:  # noqa: BLE001
        info['numpy_error'] = f'{type(error).__name__}: {error}'[:200]
    try:
        with open('/proc/meminfo', encoding='utf-8') as handle:
            for line in handle:
                if line.startswith('MemTotal:'):
                    info['ram_gb'] = round(int(line.split()[1]) / 2**20, 1)
    except OSError:
        pass
    return info


def json_object(line):
    line = line.strip()
    if not line.startswith('{'):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def build_command(job, module, out_root, python=None):
    command = [python or sys.executable, '-X', 'utf8', str(BUILD_PY), 'module', str(module), '--lod', str(job['lod']), '--out', str(out_root), '--cpu']
    if job.get('expect_source_sha256'):
        command += ['--expect-source-sha256', job['expect_source_sha256']]
    if job.get('mirror'):
        command += ['--mirror', job['mirror']]
    if job.get('arm_align'):                                            # the hand-aligned variant build (user 2026-12-10)
        command += ['--arm-align', job['arm_align']]
    if job.get('stitch_pack'):                                          # the unit's stitch pack (user 2026-12-11/12: built on Colab too)
        command += ['--stitch-pack']
    return command


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    job = json.loads(Path(argv[0]).read_text(encoding='utf-8'))
    module, out_root, result = Path(argv[1]), Path(argv[2]), Path(argv[3])
    result.mkdir(parents=True, exist_ok=True)
    started = time.time()
    verdict = None
    for rel, digest in sorted((job.get('files') or {}).items()):
        if not (module / rel).is_file() or sha256(module / rel) != digest:
            verdict = {'status': 'failed', 'error': f'{STALE}: {rel} did not arrive as the PC sent it', 'retryable': True}
            break
    if verdict is None:
        command = build_command(job, module, out_root)
        print('== layers_runner: ' + ' '.join(command), flush=True)
        env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONUTF8='1', OMP_NUM_THREADS='1')
        env.pop('BODY_FIT_GPU', None)
        proc = subprocess.Popen(command, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip()
            found = json_object(line)
            if found is not None:
                verdict = found
                print(f'[verdict] status {found.get("status")} build {found.get("build_id")} {str(found.get("error") or "")[:300]}', flush=True)
            else:
                print(line, flush=True)
        code = proc.wait()
        print(f'== layers_runner: build.py exited {code}', flush=True)
    build_s = round(time.time() - started, 1)
    if verdict is None:
        print('layers_runner: the builder gave no verdict', flush=True)
        return 1
    if verdict.get('status') in ('ok', 'current'):
        build_id = str(verdict.get('build_id') or '')
        folder = out_root / build_id
        if verdict.get('fingerprint') != job.get('fingerprint'):
            # the snapshot or an input is not what the PC fingerprinted (it changed between the client's fingerprint and the upload)
            verdict = {'status': 'failed', 'retryable': True, 'error': f'{STALE}: the Colab build has fingerprint {str(verdict.get("fingerprint"))[:12]}, '
                                                                        f'the PC asked for {str(job.get("fingerprint"))[:12]}'}
        elif not build_id or not (folder / 'build.json').is_file():
            verdict = {'status': 'failed', 'retryable': True, 'error': f'the Colab build reported {build_id!r} but its folder is missing'}
        else:
            target = result / 'build' / build_id
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(folder, target)
    try:
        import resource  # noqa: PLC0415  (the builder's peak RSS, Linux KB)
        peak = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024)
    except (ImportError, OSError):
        peak = None
    verdict = {k: v for k, v in verdict.items() if k != 'out_root'}
    record = {'verdict': verdict, 'timings': {'build_s': build_s, 'total_s': round(time.time() - started, 1)},
              'host': {**host_info(), 'max_child_rss_mb': peak}, 'remote_root': str(ROOT).replace('\\', '/'), 'code': job.get('code'),
              'rid': job.get('rid'), 'finished_at': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    (result / 'verdict.json').write_text(json.dumps(record, indent=1) + '\n', encoding='utf-8')
    print(f'== layers_runner: {verdict.get("status")} in {build_s:.0f} s', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
