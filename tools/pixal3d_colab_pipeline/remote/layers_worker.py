#!/usr/bin/env python3
"""The worker of the app's layer builds on a Colab CPU runtime (tools/layers/COLAB.md). Python 3 standard library only.

  python3 /content/l3d/layers_worker.py [/content/l3d/worker.json]

It is the reduction stage's worker (reduce_worker.py, sent to the runtime beside this file: the Drive queue, the claim rule, the heartbeat,
the slots, the code snapshot cache) with three parts replaced:

  bootstrap   rclone and a venv with the pinned numpy / scipy / Pillow. No Blender, no apt packages: the layer build is plain numpy / scipy.
  fetch       `queue/claimed/<lid>/` = job.json + inputs.tgz (the unit's four input files, ~0.5 MB; its sha256 is in job.json).
  run_job     the inputs go to a private module folder /content/l3d/jobs/<lid>/m/<set>/<job>/<race>/<module>/ (the last four path parts are
              the build's identity), layers_runner.py of the job's code snapshot builds into /content/l3d/jobs/<lid>/out, and
              `queue/done/<lid>/{result.tgz, result.json, run.log}` is published with ONE rclone copy, DONE last. result.tgz = verdict.json
              (the builder's verdict, timings, host) and, when the build worked, build/<build_id>/. A builder failure is a RESULT too (the PC
              reports it like a local failure); `queue/failed/<lid>/` is only for a job without a verdict (kind job | timeout | infra).

The config (worker.json) is written by layers_manager.py: reduce_worker's keys with `base` = /content/l3d. Tests run this file on Windows /
Linux with a fake `rclone` (config `rclone` may be a list) and a fake runner (config `runner`, `python` override the bootstrap).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import reduce_worker as rw  # noqa: E402  (reads the same worker.json from sys.argv[1])

CFG, BASE = rw.CFG, rw.BASE
# the version the manager compares (layers_manager.worker_version): all worker files, in the order they are sent, with LF line ends
_gd = Path(rw.__file__).resolve().parent / 'gdrive_io.py'
_vf = ([_gd] if _gd.is_file() else []) + [Path(rw.__file__), Path(__file__)]
rw.VERSION = hashlib.sha256(b''.join(p.read_bytes().replace(b'\r\n', b'\n') for p in _vf)).hexdigest()[:12]


def bootstrap():
    tools = {'blender': '-'}
    if not rw.USE_PYDRIVE and not CFG.get('rclone_ready') and not shutil.which(rw.RC[0]):
        rw.log('installing rclone')
        subprocess.run('curl -fsS https://rclone.org/install.sh | bash', shell=True, capture_output=True, timeout=600)
    tools['python'] = CFG.get('python') or rw.install_venv()
    return tools


def fetch(rid, work):
    """claimed/<rid> -> work/in, verified (job.json parses, inputs.tgz matches its sha256); retried (Drive lists late)."""
    inbox = work / 'in'
    last = None
    for attempt in range(5):
        shutil.rmtree(inbox, ignore_errors=True)
        inbox.mkdir(parents=True)
        try:
            rw.rclone('copy', rw.q(f'claimed/{rid}'), str(inbox), '--exclude', 'claim.json', timeout=900)
            job = json.loads((inbox / 'job.json').read_text(encoding='utf-8'))
            if not (inbox / 'inputs.tgz').is_file():
                raise RuntimeError('inputs.tgz missing')
            if rw.sha256(inbox / 'inputs.tgz') != job['inputs_sha256']:
                raise RuntimeError('inputs.tgz does not match job.json')
            return job
        except (RuntimeError, OSError, ValueError, KeyError) as error:
            last = error
            time.sleep(5 + 10 * attempt)
    raise RuntimeError(f'inputs could not be fetched: {last}')


def safe_members(tar):
    for member in tar.getmembers():
        name = member.name.replace('\\', '/')
        if name.startswith('/') or '..' in name.split('/') or not (member.isfile() or member.isdir()):
            raise RuntimeError(f'unsafe member in inputs.tgz: {member.name!r}')
        yield member


def run_job(slot, rid, tools):
    work = BASE / 'jobs' / rid
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    started = time.time()
    kind, error = 'infra', None
    log_path = work / 'run.log'
    try:
        job = fetch(rid, work)
        tree = rw.ensure_code(job['code'])
        module = work / 'm' / Path(*[str(p) for p in job['identity']][-4:])
        module.mkdir(parents=True)
        with tarfile.open(work / 'in' / 'inputs.tgz') as tar:
            tar.extractall(module, members=list(safe_members(tar)))
        kind = 'job'
        result_dir = work / 'result'
        env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONUTF8='1', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1')
        command = CFG.get('runner') or [tools['python'], '-X', 'utf8', str(tree / 'tools' / 'pixal3d_colab_pipeline' / 'layers_runner.py')]
        command = [*command, str(work / 'in' / 'job.json'), str(module), str(work / 'out'), str(result_dir)]
        rw.slot_set(slot, state='running', rid=rid, step='building')
        with open(log_path, 'w', encoding='utf-8') as handle:
            proc = subprocess.Popen(command, cwd=str(tree), env=env, stdout=handle, stderr=subprocess.STDOUT,
                                    start_new_session=hasattr(os, 'setsid'))
            try:
                code = proc.wait(timeout=float(CFG.get('job_timeout_s', 2400)))
            except subprocess.TimeoutExpired:
                rw.kill_group(proc)
                proc.wait()
                kind = 'timeout'
                raise RuntimeError(f'the build took longer than {CFG.get("job_timeout_s", 2400)} s')
        if code != 0 or not (result_dir / 'verdict.json').is_file():
            raise RuntimeError(f'layers_runner.py exited {code} and wrote no result')
        kind = 'infra'
        rw.slot_set(slot, step='uploading')
        record = json.loads((result_dir / 'verdict.json').read_text(encoding='utf-8'))
        out = work / 'publish'
        out.mkdir()
        with tarfile.open(out / 'result.tgz', 'w:gz', compresslevel=6) as tar:
            for path in sorted(result_dir.iterdir()):
                tar.add(path, arcname=path.name)
        shutil.copy2(log_path, out / 'run.log')
        verdict = record.get('verdict') or {}
        result = {'rid': rid, 'vm': CFG['vm'], 'slot': slot, 'version': rw.VERSION, 'code': job['code'], 'seconds': round(time.time() - started, 1),
                  'status': verdict.get('status'), 'build_id': verdict.get('build_id'), 'timings': record.get('timings'), 'host': record.get('host'),
                  'bytes': (out / 'result.tgz').stat().st_size, 'sha256': rw.sha256(out / 'result.tgz'), 'inputs_tgz_bytes': job.get('inputs_tgz_bytes'),
                  'remote_root': str(tree).replace('\\', '/'),
                  'started_at': time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(started)), 'finished_at': rw.now()}
        (out / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        rw.rclone('copy', str(out), rw.q(f'done/{rid}'), timeout=900)
        rw.rclone('rcat', rw.q(f'done/{rid}/DONE'), data=rw.now() + '\n', timeout=120)
        rw.rclone('purge', rw.q(f'claimed/{rid}'), '--drive-use-trash=false', timeout=300, ok_missing=True)
        with rw.LOCK:
            rw.STATE['jobs_done'] += 1
        rw.log(f'slot {slot}: {rid} {verdict.get("status")} in {time.time() - started:.0f} s ({result["bytes"] / 1e6:.2f} MB result)')
    except Exception as exc:  # noqa: BLE001
        error = f'{type(exc).__name__}: {exc}'
        rw.log(f'slot {slot}: {rid} failed ({kind}): {error}')
        try:
            tail = log_path.read_text(encoding='utf-8', errors='replace')[-4000:] if log_path.is_file() else traceback.format_exc()[-4000:]
            fail = work / 'fail'
            shutil.rmtree(fail, ignore_errors=True)
            fail.mkdir()
            if log_path.is_file():
                shutil.copy2(log_path, fail / 'run.log')
            (fail / 'error.json').write_text(json.dumps({'rid': rid, 'vm': CFG['vm'], 'slot': slot, 'kind': kind, 'error': error, 'at': rw.now(),
                                                         'seconds': round(time.time() - started, 1), 'log_tail': tail}, indent=2))
            rw.rclone('copy', str(fail), rw.q(f'failed/{rid}'), timeout=600)
            rw.rclone('purge', rw.q(f'claimed/{rid}'), '--drive-use-trash=false', timeout=300, ok_missing=True)
        except Exception as again:  # noqa: BLE001  (the manager requeues a claim whose worker is not working on it)
            rw.log(f'slot {slot}: could not report the failure of {rid}: {again}')
        with rw.LOCK:
            rw.STATE['failed'] += 1
            rw.STATE['last_error'] = f'{rid}: {error}'[:300]
    finally:
        shutil.rmtree(work, ignore_errors=True)


rw.bootstrap = bootstrap
rw.run_job = run_job

if __name__ == '__main__':
    rw.main()
