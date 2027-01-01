"""The Decimate lane of the v2 preview app (user 2026-12-11; DESIGN_PHASE3.md section X): the bakes of a race's limb pieces.

The Aligned modal previews Decimate live in the browser with tools/preview/web/decimate.js; **Bake** makes the same meshes on disk: this
module runs THE SAME code in node (tools/preview/v2/decimate_bake.mjs) on the published limb GLBs of one build and publishes the result
as a build folder of its own beside it. A bake takes seconds, so, like the Mirror in Aligned lane (mirror_lane.py), it does NOT go
through the layer-build queue: ONE worker thread per server process, one bake at a time.

    request(root, module, race, source_build_id, bare_build_id, choice, method=None, retry=False) -> 'queued' | 'building' | 'failed' | 'done'
    state(module, source_build_id, bare_build_id, choice, method=None) -> {'status': 'queued' | 'building' | 'failed', 'error', 'time'} | None
    ensure_set(root, info)       the orchestrator's reconcile hook: a wanted bake that is missing (its source was rebuilt) is requested
    bake(root, module, race, source_build_id, bare_build_id, choice, method=None) -> error text | None      (one bake, synchronously)

THE BAKE (`bake`). Source = the build the race's limb pieces come from (catalog `_decimate_record`): the unit's stitch pack when a Stitch
method is chosen (`method`: only that method's pieces `<slot>__<method>` are decimated), else the build shown (its normal build, its
hand-aligned variant, or its Mirror in Aligned build). The result is `<module>/layers/<source tag>__d-<fp12>/` (builds.decimate_id; fp =
sha256 of the source build id + fingerprint, the race's bare build id, the choice, the method and the decimate code), in the source's format:
  * every LIMB piece's GLB (builds.decimate_names) decimated with the choice; its ring = the cap of the race's bare slot
    (decimate.bareSlotFor), read from the bare build `bare_build_id`;
  * every other slot's GLB and every slot JSON: the source's (a hard link where the file system allows it, else a copy; the limb
    slots' JSONs get `faces` and a `decimate` note);
  * build.json = the source's with the new id / fingerprint / time, every slot entry's paths, the limb slots' `faces` / `size` /
    `sha256`, and `decimate` = {ratio, distance_mm, skin_only, method, source_build_id, source_fingerprint, bare_build_id, code, slots:
    {slot name in the source: stats}}.
It is validated with the builder's own `validate_build` (every GLB parsed whole, digests) and renamed into place under the builder's
publish lock of that folder, so it never races a layer build, a mirror build or an approval; `current_<source tag>__d.json` then names
it (information only: a bake is found by its id). Nothing of the source build is ever changed.

The state is in memory only (a derived cache: after a restart the reconcile step requests what is missing again). A failed bake is
remembered for its exact input and not started again by itself; `retry=True` (the user clicking Bake again) starts it again.
"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import builds  # noqa: E402

DONE_MEMO = 120               # seconds a published bake is not requested again by the reconcile hook (never a loop on a bake nobody can read)
TIMEOUT = 600                 # seconds: a bake takes a few; a hung child never blocks the lane for ever
RUN = None                    # tests: a function (job dict) -> result dict replacing the node child process
_LOCK = threading.Lock()
_JOBS: dict[tuple, dict] = {}
_QUEUE: deque = deque()
_THREAD: threading.Thread | None = None


def _key(module: Path, source_build_id: str | None, bare_build_id: str | None, choice: dict, method: str | None = None) -> tuple:
    return (str(Path(module).resolve()), str(source_build_id), str(bare_build_id), json.dumps(builds.decimate_choice(choice), sort_keys=True),
            builds.decimate_code_hash(), method)


def state(module: Path, source_build_id: str | None, bare_build_id: str | None, choice: dict, method: str | None = None) -> dict | None:
    """What the lane knows about this exact bake: {'status': 'queued' | 'building' | 'failed', 'error', 'time'} or None (nothing)."""
    with _LOCK:
        job = _JOBS.get(_key(module, source_build_id, bare_build_id, choice, method))
        return {k: job.get(k) for k in ('status', 'error', 'time')} if job and job['status'] != 'done' else None


def open_sets(root: Path) -> dict[str, tuple[int, int]]:
    """{set_name: (running, queued)} for open decimate jobs of `root` (display badge only)."""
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


def request(root: Path, module: Path, race: str, source_build_id: str | None, bare_build_id: str | None, choice: dict, method: str | None = None,
            retry: bool = False) -> str:
    """Make sure this bake is on its way. Returns its lane status. A failed one is only started again with `retry`."""
    global _THREAD
    key = _key(module, source_build_id, bare_build_id, choice, method)
    with _LOCK:
        job = _JOBS.get(key)
        if job and job['status'] == 'done' and time.time() - job['time'] > DONE_MEMO:
            job = None                                              # (published a while ago and missing again: bake it again)
        if job and (job['status'] in ('queued', 'building') or not retry):
            return job['status']
        _JOBS[key] = {'status': 'queued', 'error': None, 'time': time.time(), 'root': Path(root), 'module': Path(module), 'race': str(race),
                      'source': source_build_id, 'bare': bare_build_id, 'choice': builds.decimate_choice(choice), 'method': method}
        _QUEUE.append(key)
        if _THREAD is None or not _THREAD.is_alive():
            _THREAD = threading.Thread(target=_work, name='decimate-lane', daemon=True)
            _THREAD.start()
    return 'queued'


def _node(job: dict, folder: Path) -> dict:
    """Run decimate_bake.mjs on `job`; its result dict ({'status': 'ok', 'slots'} | {'status': 'failed', 'error'})."""
    if RUN is not None:
        return RUN(job)
    node = shutil.which('node')
    if not node:
        return {'status': 'failed', 'error': 'node is not on the PATH (the bake runs tools/preview/web/decimate.js in node)'}
    job_file = folder / 'job.json'
    job_file.write_text(json.dumps(job), encoding='utf-8')
    try:
        done = subprocess.run([node, str(builds.DECIMATE_BAKE_MJS), str(job_file)], capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=TIMEOUT, cwd=str(builds.REPO), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        return {'status': 'failed', 'error': f'the bake did not finish in {TIMEOUT} s'}
    except OSError as exc:
        return {'status': 'failed', 'error': f'the bake could not start: {exc}'}
    finally:
        try:
            job_file.unlink()
        except OSError:
            pass
    for line in reversed((done.stdout or '').strip().splitlines()):
        try:
            result = json.loads(line)
        except ValueError:
            continue
        if isinstance(result, dict):
            return result
    return {'status': 'failed', 'error': ('the bake failed: ' + ((done.stderr or done.stdout or '').strip()[-500:] or f'exit code {done.returncode}'))}


def _link(src: Path, dst: Path) -> None:
    """`dst` = the same file as `src`: a hard link, else (another volume, a file system without them) a copy."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def bake(root: Path, module: Path, race: str, source_build_id: str | None, bare_build_id: str | None, choice: dict, method: str | None = None) -> str | None:
    """Bake the limb pieces of the build `source_build_id` of module folder `module` (a stitch pack: its pieces of `method`) with `choice`
    (module doc). Returns the error text, or None when the bake is published (or already was)."""
    build = builds.lb()
    module, out_root = Path(module), Path(module) / 'layers'
    choice = builds.decimate_choice(choice)
    source = builds.build_json(module, source_build_id)
    if not source or builds.pointer_problem(out_root, source, builds.build_expect(source), fresh=True):
        return f'the build {source_build_id} is not a valid publication (rebuilt meanwhile?)'
    bare = builds.bare_pointer(root, race, fresh=True)
    if not bare or bare.get('build_id') != bare_build_id:
        return f'the bare layers of {race} are not the build {bare_build_id} any more'
    pack = source.get('stitch_pack') is True
    names = builds.decimate_names(source, method)
    if not names or (method is not None) != pack:
        return 'this build has no limb pieces' + (f' of the {method} stitch' if method else '')
    fingerprint = builds.decimate_fingerprint(source, bare_build_id, choice, method)
    build_id = builds.decimate_id(source, bare_build_id, choice, method)
    if builds.decimate_usable(builds.decimate_by_id(module, build_id, fresh=True), source_build_id, choice, method):
        return None
    src_dir, bare_dir = out_root / source_build_id, builds.bare_root(root) / race / bare_build_id
    attempt = out_root / f'.attempt-{build_id}-{os.getpid()}'
    shutil.rmtree(attempt, ignore_errors=True)                       # (our own leftover of an earlier run of this pid)
    attempt.mkdir(parents=True)
    published = None
    try:
        own = {name: slot for slot, name in names}
        job = choice | {'slots': [{'slot': name, 'src': str(src_dir / f'{name}.glb'), 'dst': str(attempt / f'{name}.glb'),
                                   'bare': str(bare_dir / f'{_bare_slot(slot)}.glb')} for slot, name in names]}
        result = _node(job, attempt)
        if not isinstance(result, dict) or result.get('status') != 'ok' or not isinstance(result.get('slots'), dict):
            return str((result or {}).get('error') or 'the bake gave no result')[:600]
        slots = {}
        for name, entry in sorted((source.get('slots') or {}).items()):
            glb, note = attempt / f'{name}.glb', builds.read_json(src_dir / f'{name}.json')
            new = dict(entry) | {'glb': f'{build_id}/{name}.glb'} | ({'json': f'{build_id}/{name}.json'} if 'json' in entry else {})
            if name in own:
                problems, info = build.check_glb(glb, need_morph=True)
                if problems:
                    return f'the decimated {name} is not a valid layer: {"; ".join(problems)}'[:600]
                new |= {'faces': info['faces'], 'size': glb.stat().st_size, 'sha256': builds.file_sha256(glb)}
                note = dict(note or {}) | {'faces': info['faces'], 'decimate': choice | {'source_build_id': source_build_id} | dict(result['slots'].get(name) or {})}
                (attempt / f'{name}.json').write_text(json.dumps(note, indent=1), encoding='utf-8')
            else:
                _link(src_dir / f'{name}.glb', glb)
                _link(src_dir / f'{name}.json', attempt / f'{name}.json')
            slots[name] = new
        record = dict(source) | {
            'build_id': build_id, 'fingerprint': fingerprint, 'time': build._now(), 'slots': slots,
            'decimate': choice | {'method': method, 'source_build_id': source_build_id, 'source_fingerprint': source.get('fingerprint'),
                                  'bare_build_id': bare_build_id, 'code': builds.decimate_code_hash(),
                                  'slots': {name: result['slots'].get(name) for name in own}}}
        build._write_json_atomic(attempt / 'build.json', record)
        if not pack:                                                 # (a pack's own contract is the app's: checked below, in place)
            problems = build.validate_build(attempt, fp=fingerprint, expect_id=build_id, expect=builds.build_expect(source), name=build_id)
            if problems:
                return ('the bake is not a valid build: ' + '; '.join(problems[:3]))[:600]
        with build._publish_lock(out_root, 120.0):
            if builds.pointer_problem(out_root, builds.build_json(module, source_build_id), builds.build_expect(source), fresh=True):
                return f'the build {source_build_id} changed while it was baked'
            final = out_root / build_id
            if final.exists():                                       # the same bake, damaged (a valid one was returned above): made again
                shutil.rmtree(final)
            build._rename_dir(attempt, final)
            published = final
            problem = builds.pointer_problem(out_root, record, builds.build_expect(source), fresh=True)
            if problem:
                shutil.rmtree(final, ignore_errors=True)             # (our own folder, never shown: nothing names it yet)
                return f'the bake is not a valid build: {problem}'[:600]
            build._write_json_atomic(out_root / builds.decimate_pointer_name(source), record)
        return None
    except (OSError, ValueError, TimeoutError) as exc:
        if published is not None and builds.pointer_problem(out_root, builds.build_json(module, build_id), builds.build_expect(source), fresh=True):
            shutil.rmtree(published, ignore_errors=True)
        return f'{type(exc).__name__}: {exc}'[:600]
    finally:
        shutil.rmtree(attempt, ignore_errors=True)


def _bare_slot(slot: str) -> str:
    """decimate.js bareSlotFor for a limb slot: the bare slot whose cap is the piece's joint ring (`lower_leg_footfit.r` -> `lower_leg.r`)."""
    stem, _sep, side = slot.partition('.')
    for tail in ('_handfit', '_footfit'):
        stem = stem.removesuffix(tail)
    return f'{stem}.{side}' if side else stem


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
            error = bake(job['root'], job['module'], job['race'], job['source'], job['bare'], job['choice'], job.get('method'))
        except Exception as exc:  # noqa: BLE001  (the lane never dies of one bake)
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
    """The reconcile hook: request every bake of the set that is wanted (the race's Decimate choice is saved), whose source build is
    published, and that is not there (never baked, or its source build / the bare build / the decimate code changed since). Failed ones are
    left alone. Returns the unit keys requested."""
    out = []
    for key, part in sorted((info.get('limb_parts') or {}).items()):
        rec = part.get('decimate')
        if not rec or rec['status'] != 'none' or not rec.get('source_build_id') or not rec.get('bare_build_id'):
            continue
        if request(root, Path(rec['module']), rec['race'], rec['source_build_id'], rec['bare_build_id'], rec['choice'], rec.get('method')) == 'queued':
            out.append(key)
    return out
