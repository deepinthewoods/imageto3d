#!/usr/bin/env python3
"""One layer task of the preview app built on a Colab CPU runtime: the local client (tools/layers/COLAB.md).

    python tools/pixal3d_colab_pipeline/layers_task.py module <module_dir> --lod 0p2 --out <layers dir> [--expect-source-sha256 HEX]
                                                             [--status-file FILE] [--root DIR] [--mirror SPEC] [--arm-align hand]

The same command shape, stdout contract and exit codes as tools/tripo_pipeline/post_select.py `module` (the layer lane's local command): the
app's orchestrator starts it through run_task.py, the LAST stdout line is the build's result JSON, exit 0 for `ok` / `current`. What differs
is where the CPU time goes:

  1. POST-SELECT, on this PC (post_select.run: for 94 % of the queued units it is `current` / `existing` and takes no time; a unit whose step
     has work to do - new label edits, a deferred conversion - runs it here, one client at a time: `colab_layers_post_select.lock`).
  2. The build's identity is made exactly as a local build makes it (build.build_module up to its publish step): module checks, the pinned
     source digest, the Mirror spec, the fingerprint. A valid published build with that fingerprint is returned as `current` at once.
  3. THE BUILD is handed to Colab (layers_backend.submit; the manager thread of the `colab` service uploads the four input files, a worker
     runs tools/layers/build.py --cpu from the code snapshot and the manager downloads the sha256-verified result into the job folder).
     This process only waits (a line in the log every few minutes; `--status-file` = {lid, state, vm, note} for the Queue tab).
  4. PUBLISH, on this PC, with build.py's own rules under its publish lock: the pinned source digest and the fingerprint are recomputed
     from the local files (changed meanwhile: the result is discarded, `inputs changed during build (retry)`), an identical valid build that
     appeared meanwhile is adopted, the Colab build must carry the same fingerprint, its folder is validated like any attempt (every slot of
     the kind, every GLB parsed whole, size + sha256 of each slot = the digests the runtime recorded), then it is renamed into
     `<layers>/<build_id>/` and `current_<lod>.json` is replaced atomically. The record is the runtime's build.json plus `built_on`.

Failures: the builder's own failure on the runtime is printed as it is (the app classifies it like a local one: a missing slot is final,
`inputs changed` is retried); a job without a verdict, a lost runtime, an unusable result or a manager that stopped is a retryable failure
(the app requeues the task: 2 automatic retries, 60 s apart).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, ROOT / 'tools' / 'layers', ROOT / 'tools' / 'tripo_pipeline'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import layers_backend as lb  # noqa: E402

POLL_S = 2.0
HEARTBEAT_S = 240.0                 # a line in the log at least this often (the app's stall rule watches the log grow)
MANAGER_GONE_S = 900.0              # the manager's status this stale while the job waits: give up (retryable)
POST_SELECT_LOCK = 'colab_layers_post_select.lock'


def say(text):
    print(text, flush=True)


def emit(result, code=None):
    """The verdict: one JSON object as the LAST stdout line. Exit 0 for ok / current."""
    print(json.dumps(result, default=str), flush=True)
    return (0 if result.get('status') in ('ok', 'current') else 1) if code is None else code


def failure(error, retryable=True, **extra):
    return {'status': 'failed', 'error': str(error), 'retryable': bool(retryable), **extra}


class FileLock:
    """An exclusive OS byte lock on a file (released by the OS when the holder dies); `wait` polls with a heartbeat line."""

    def __init__(self, path):
        self.path, self.handle = Path(path), None

    def _try(self):
        handle = open(self.path, 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt  # noqa: PLC0415
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # noqa: PLC0415
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        waited, told = 0.0, 0.0
        while not self._try():
            time.sleep(0.5)
            waited += 0.5
            if waited - told >= HEARTBEAT_S:
                told = waited
                say(f'colab layers: waiting {waited:.0f} s for the post-select step of another unit')
        return self

    def __exit__(self, *exc):
        handle, self.handle = self.handle, None
        if handle:
            try:
                if os.name == 'nt':
                    import msvcrt  # noqa: PLC0415
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # noqa: PLC0415
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()


# ----------------------------------------------------------------------------------------------- the build's identity

def capture_job(build, source, lod, out_root, expect, mirror, arm_align=None, stitch_pack=False):
    """(job, None) = build.py's own job object for this build (race, kind, fingerprint and the way to recompute it, the source check), made by
    build.build_module itself with its publish step replaced; or (None, failure record) when build_module refused the inputs."""
    caught = []
    original = build._publish
    build._publish = lambda root, job: caught.append(job) or {'status': '_captured'}
    try:
        answer = build.build_module(source, lod, out_root=out_root, gpu=False, expect_source_sha256=expect, mirror=mirror,
                                    **({'arm_align': arm_align} if arm_align else {}), **({'stitch_pack': True} if stitch_pack else {}))
    except ValueError as error:
        return None, failure(f'invalid input: {error}', retryable=False)
    finally:
        build._publish = original
    if not caught:
        return None, answer
    return caught[0], None


def published(build, out_root, job):
    """Under the publish lock: the failure record when the inputs are not the job's any more, else a valid published build with the job's
    fingerprint as `current`, else None (build.py's own reuse step)."""
    with build._publish_lock(out_root):
        failed = build._inputs_problem(out_root, job)
        if failed is not None:
            return failed
        return build._current(out_root, job) or build._adopt(out_root, job)


# ----------------------------------------------------------------------------------------------- waiting for Colab

def write_status(path, **fields):
    if path:
        with contextlib.suppress(OSError):
            lb.write_json(path, {**fields, 'at': lb.now()})


def wait_for(root, lid, status_file=None, poll=POLL_S, clock=time.time, sleep=time.sleep):
    """Block until the job is `downloaded` or `failed` (or the manager is gone). Returns the final state dict; None = the job folder vanished."""
    folder = lb.job_dir(root, lid)
    last, told, stale_since = None, clock(), None
    while True:
        state = lb.read_state(folder)
        if state is None:
            return None
        name = state.get('state')
        note = ((state.get('history') or [{}])[-1] or {}).get('note') or ''
        if (name, note) != last:
            last, told = (name, note), clock()
            say(f'colab layers: {name}' + (f' ({note})' if note else ''))
            write_status(status_file, lid=lid, state=name, note=note, vm=(state.get('result') or {}).get('vm'))
        if name in ('downloaded', 'failed'):
            return state
        now = clock()
        if now - told >= HEARTBEAT_S:
            told = now
            say(f'colab layers: still {name}')
        running, why = lb.manager_running(root)
        if running:
            stale_since = None
        else:
            stale_since = stale_since or now
            if now - stale_since >= MANAGER_GONE_S:
                state['state'], state['error'] = 'failed', f'{why}; the job waited {now - stale_since:.0f} s'
                return state
        sleep(poll)


# ----------------------------------------------------------------------------------------------- the result

def unpack(archive, attempt, scratch=None):
    """result.tgz -> (the runner's record, the build folder moved to `attempt` or None). Refuses anything but plain files inside
    `verdict.json` / `build/<one id>/...`. Extracted under `scratch` (a SHORT path: module folders are deep, Windows MAX_PATH), then moved."""
    attempt = Path(attempt)
    temp = Path(scratch) if scratch else attempt.with_name(attempt.name + '.unpack')
    shutil.rmtree(temp, ignore_errors=True)
    temp.mkdir(parents=True)
    try:
        with tarfile.open(archive, 'r:*') as tar:
            members = []
            for member in tar.getmembers():
                name = member.name.replace('\\', '/')
                parts = name.split('/')
                if name.startswith('/') or '..' in parts or ':' in name or not (member.isfile() or member.isdir()):
                    raise lb.Stop(f'unsafe member in the result archive: {member.name!r}')
                if name != 'verdict.json' and parts[0] != 'build':
                    raise lb.Stop(f'unexpected member in the result archive: {member.name!r}')
                members.append(member)
            tar.extractall(temp, members=members)
        record = lb.read_json(temp / 'verdict.json')
        if not isinstance(record, dict) or not isinstance(record.get('verdict'), dict):
            raise lb.Stop('the result archive has no verdict')
        folders = [p for p in (temp / 'build').iterdir() if p.is_dir()] if (temp / 'build').is_dir() else []
        if record['verdict'].get('status') in ('ok', 'current'):
            if len(folders) != 1 or folders[0].name != record['verdict'].get('build_id'):
                raise lb.Stop('the result archive does not hold exactly the build its verdict names')
            shutil.rmtree(attempt, ignore_errors=True)
            shutil.move(str(folders[0]), str(attempt))
            return record, attempt
        return record, None
    except (tarfile.TarError, OSError) as error:
        raise lb.Stop(f'the result archive is unreadable: {type(error).__name__}: {error}') from None
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def commit(build, out_root, job, attempt, record, built_on):
    """build.py's `_commit` for a build that was made elsewhere: under the publish lock recheck the inputs, adopt an identical winner, else
    validate the attempt against the job (fingerprint, kind / race / module / LOD, every slot's bytes) and publish it. Returns the result."""
    out_root, attempt = Path(out_root), Path(attempt)
    seconds = (record.get('verdict') or {}).get('seconds')
    with build._publish_lock(out_root):
        build._clean_abandoned(out_root, keep=attempt)
        failed = build._inputs_problem(out_root, job, seconds)
        if failed is not None:
            shutil.rmtree(attempt, ignore_errors=True)
            return failed
        got = build._adopt(out_root, job)
        if got is not None:
            shutil.rmtree(attempt, ignore_errors=True)
            return got
        rec = lb.read_json(attempt / 'build.json')
        if not isinstance(rec, dict) or rec.get('fingerprint') != job.fp:
            shutil.rmtree(attempt, ignore_errors=True)
            return failure('inputs changed during build (retry): the Colab build does not carry the fingerprint of the local inputs', lod=job.lod,
                           module=job.module_path)
        remote_id = rec.get('build_id')
        build_id = build._free_id(out_root, job.base_id)
        slots = rec.get('slots') if isinstance(rec.get('slots'), dict) else {}
        for name, entry in slots.items():                       # the slot paths name the published folder (a recovery id '-r<n>' here)
            if isinstance(entry, dict):
                for key in ('glb', 'json'):
                    if entry.get(key) == f'{remote_id}/{name}.{key}':
                        entry[key] = f'{build_id}/{name}.{key}'
        rec.update(build_id=build_id, module=job.module_path, built_on=built_on)
        for path in attempt.glob('*.json'):                     # the slot records name the module folder: the runtime's private path -> ours
            data = lb.read_json(path)
            if path.name != 'build.json' and isinstance(data, dict) and isinstance(data.get('module'), str) and data['module'] != job.module_path:
                data['module'] = job.module_path
                path.write_text(json.dumps(data, indent=1), encoding='utf-8')
        build._write_json_atomic(attempt / 'build.json', rec)
        problems = build.validate_build(attempt, fp=job.fp, expect_id=build_id, expect=job.expect(), name=build_id)
        if problems:
            shutil.rmtree(attempt, ignore_errors=True)
            return failure('the Colab build did not pass the local check (retry): ' + '; '.join(problems)[:600], lod=job.lod, module=job.module_path)
        build._rename_dir(attempt, out_root / build_id)
        build._write_json_atomic(build._pointer(out_root, job.tag), rec)
        failure_file = out_root / build.failure_name(job.tag)        # (a variant build has its own: last_failure__hand.json)
        last = build._read_json(failure_file)
        if isinstance(last, dict) and last.get('lod') == job.lod and last.get('module') == job.module_path:
            with contextlib.suppress(OSError):
                failure_file.unlink()
        return dict(rec, out_root=str(out_root))


# ----------------------------------------------------------------------------------------------- the task

def run(module_dir, lod, out_root, expect=None, root=None, status_file=None, mirror_override=None, force_post_select=False, arm_align=None,
        stitch_pack=False):
    """The whole task; returns the result dict (never raises for an expected failure). `arm_align` 'hand' = the unit's hand-aligned variant
    build (user 2026-12-10; build.py --arm-align: its own fingerprint, pointer and lid). `stitch_pack` True = the unit's stitch pack
    (user 2026-12-12; build.py --stitch-pack: its own fingerprint, pointer and lid)."""
    import post_select  # noqa: PLC0415
    import label_edits  # noqa: PLC0415
    import build  # noqa: PLC0415
    root = Path(ROOT if root is None else root)
    module_dir, out_root = Path(module_dir), Path(out_root)
    if not module_dir.is_dir():
        return failure(f'module dir not found: {module_dir}', retryable=False)
    # 1. the post-select step, here, one unit at a time
    write_status(status_file, state='post-select', note='on this PC')
    try:
        mirror = post_select.mirror_spec(module_dir, mirror_override)
        with FileLock(lb.batch_dir(root) / POST_SELECT_LOCK):
            record = post_select.run(module_dir, lod, force_post_select, expect)
    except post_select.StepFailed as error:
        return failure(f'post-select: {error}', retryable=getattr(error, 'retryable', False), lod=lod, module=post_select.rel(module_dir))
    source = Path(record['build_source'])
    source_sha = label_edits.file_sha256(label_edits.source_glb(source, lod))
    # 2. the build's identity, as build.py makes it
    job, refused = capture_job(build, source, lod, out_root, source_sha, mirror, arm_align, stitch_pack)
    if job is None:
        return refused
    try:
        out_root.mkdir(parents=True, exist_ok=True)
        got = published(build, out_root, job)
    except (OSError, TimeoutError) as error:
        return failure(f'cannot set up the output folder: {type(error).__name__}: {error}')
    if got is not None:
        return got
    # 3. the build, on Colab
    say(f'colab layers: layer build of {post_select.rel(source)} at {lod}' + (f' (mirror {mirror})' if mirror else '') +
        (f' (arm align {job.arm_align})' if job.arm_align else '') + (' (stitch pack)' if job.pack else '') + f', fingerprint {job.fp[:12]}')
    try:
        lid, adopted = lb.submit(root, source, lod, job.fp, mirror, source_sha, job.module_path, **({'arm_align': job.arm_align} if job.arm_align else {}),
                               **({'stitch_pack': True} if job.pack else {}))
    except lb.Stop as error:
        return failure(str(error), retryable=False)
    say(f'colab layers: job {lid}' + (' (taken over from an earlier attempt)' if adopted else ''))
    started = time.time()
    state = wait_for(root, lid, status_file)
    folder = lb.job_dir(root, lid)
    try:
        if state is None:
            return failure('lost: the Colab job folder vanished (retry)')
        if state.get('state') != 'downloaded':
            return failure(f'colab: {state.get("error") or "the job failed without a reason"} (retry)', lid=lid)
        # 4. verify and publish, here
        result = state.get('result') or {}
        attempt = out_root / f'.attempt-{job.tag}-{job.fp[:12]}-{os.getpid()}'
        try:
            record, built = unpack(folder / lb.RESULT, attempt, lb.batch_dir(root) / 'clu' / str(os.getpid()))
        except lb.Stop as error:
            return failure(f'colab: {error} (retry)', lid=lid)
        verdict = record['verdict']
        if built is None:                                       # the builder failed on the runtime: its own verdict, as a local one
            say(f'colab layers: the build failed on {result.get("vm")}: {str(verdict.get("error"))[:300]}')
            return {**verdict, 'status': 'failed', 'built_on': {'where': 'colab', 'vm': result.get('vm'), 'lid': lid}}
        built_on = {'where': 'colab', 'vm': result.get('vm'), 'lid': lid, 'code': result.get('code'), 'host': record.get('host'),
                    'build_s': (record.get('timings') or {}).get('build_s'), 'waited_s': round(time.time() - started, 1),
                    'result_bytes': result.get('bytes')}
        try:
            out = commit(build, out_root, job, attempt, record, built_on)
        except (OSError, TimeoutError, RuntimeError) as error:
            shutil.rmtree(attempt, ignore_errors=True)
            return failure(f'the Colab build could not be published (retry): {type(error).__name__}: {error}', lid=lid)
        say(f'colab layers: {out.get("status")} {out.get("build_id") or ""} (built in {built_on["build_s"]} s on {built_on["vm"]}, '
            f'{built_on["waited_s"]} s since the hand-over)')
        return out
    finally:
        if state is None or state.get('state') in ('downloaded', 'failed'):
            lb.remove(root, lid)                               # the manager already cleaned Drive (or sweeps what is left)
        write_status(status_file, lid=lid, state='finished')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['module']:
        argv = argv[1:]
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('module_dir')
    ap.add_argument('--lod', required=True)
    ap.add_argument('--out', required=True, help='the layer output folder, normally <module>/layers')
    ap.add_argument('--expect-source-sha256', help='the sha256 of the DEFAULT reduced/lod_error_<lod>.glb the 3D approval pinned')
    ap.add_argument('--status-file', help='a small JSON file kept up to date with the Colab state (the Queue tab shows it)')
    ap.add_argument('--root', help='the project root whose .codex_jobs/_batch holds the Colab job folders (default: this checkout)')
    ap.add_argument('--mirror', help='override the saved Mirror choice (scratch builds)')
    ap.add_argument('--arm-align', dest='arm_align', help="hand: the unit's hand-aligned variant build (build.py --arm-align)")
    ap.add_argument('--stitch-pack', dest='stitch_pack', action='store_true', help="the unit's stitch pack (build.py --stitch-pack)")
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        if exc.code:
            print(json.dumps({'status': 'failed', 'error': 'argument error: see stderr', 'retryable': False}), flush=True)
        raise
    try:
        result = run(a.module_dir, a.lod, a.out, a.expect_source_sha256, a.root, a.status_file, a.mirror, arm_align=a.arm_align, stitch_pack=a.stitch_pack)
    except Exception as error:  # noqa: BLE001  (the verdict is printed on every path)
        import traceback  # noqa: PLC0415
        result = failure(f'colab client: {type(error).__name__}: {error}', traceback=traceback.format_exc()[-2000:])
    return emit(result)


if __name__ == '__main__':
    sys.exit(main())
