"""Trash for CLAIMED sets (DESIGN.md section 7; user request 2026-11-27): the set verbs `trash` and `restore` of POST /api/v2/action.

A claimed set (Approved in progress, 3D, Aligned, Completed) is trashed IN PLACE: no job folder, model folder or decision file moves. The
trash is the marker `trash/sets/<set>/trashed.json`; while it exists the catalog shows the set only in the Trash tab (catalog.derive_all
keeps it out of `sets`, catalog.derive_one answers None), so no verb, LOD write, layer build or reconcile step touches it. Why in place: the
model folders hold symlinks / hard links to the offload drive and are found there by their relative path, absolute job paths are recorded
in supervisor_state.json, the queue and the task descriptors, and a daemon's pass that is already running would meet half-moved folders.

What stops the processing (existing mechanisms only; no daemon code changed):
* conversions: the exact `!<id>` lines of the set's job ids in `.codex_jobs/_batch/convert_sets.txt` (convert_list.add_excludes; an exclude
  wins over every allow pattern of tools/convert_queue.py). Only the lines THIS trash added are recorded and lifted by Restore.
* views, fronts and with them the supervisor's claims / `workflow.py ready`: the set's `views--` / `fronts--` task descriptors are WITHDRAWN
  (moved from `.codex_jobs/_batch/tasks/` to `trash/sets/<set>/tasks/`; tools/view_batch.py's own withdrawal rule: a task without its
  descriptor is never launched, and gate 1 / gate 2 of tools/pipeline_supervisor.py only act on sets that have task descriptors).
  The status files stay where they are, so Restore brings every task back in the state it had.
* layer builds: the set's queued tasks are cancelled; reconcile queues nothing for it (it is not in `derive_all()['sets']`) and
  actions.task_approved refuses a task of a trashed set.
`enforce` (every orchestrator pass) withdraws descriptors that appear later (a supervisor pass that was already running) and keeps the
exclude lines in place.

Refused (409 `active`, nothing changed) while something of the set is running that none of this can stop: a conversion (live job or module
lock), a Colab module in flight, a view / fronts Codex job (`running` / `launching`), a running layer build, a claim (409 `busy`).

Every multi-step change writes an intent first (guard.py, kind `set_trash`): a failure rolls back, a rollback that fails too (or a crash)
leaves a Recovery card in the Trash tab (Complete / Roll back; both steps are idempotent). The marker is written LAST on the way in and
retired LAST on the way out (renamed `restored-<time>.json`: the trash folder keeps its history, nothing is deleted).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import convert_list  # noqa: E402
import decisions  # noqa: E402
import guard  # noqa: E402
import progress  # noqa: E402
import taskqueue  # noqa: E402
from claim_lock import ClaimBusy, claim_lock  # noqa: E402  (tools/tripo_pipeline on sys.path through guard.py)

NAME = serve.NAME
TRASH = 'trash/sets'
MARKER = 'trashed.json'
KIND = 'set_trash'                       # the intent kind (Trash tab Recovery card: Complete / Roll back)
SCHEMA = 1
TASK_KINDS = ('views', 'fronts')         # the view-runner tasks that belong to a set (`<kind>--<job prefix>--<race>[--<module>]`)
RUNNING = ('running', 'launching')       # a Codex image job is in flight: it cannot be stopped from here
WITHDRAWN = 'task withdrawn'             # = tools/view_batch.py launch_withdrawn: the reason of a task cancelled because its descriptor was gone
COLAB_WAITING = ('failed', 'generated', 'processed', 'downloaded')    # Colab states with nothing running for the module
SETTLE = 1.5                             # seconds between the excludes and the second activity check (a worker that read the list just before)
NOTE = ('Trashed in place: no folder was moved or deleted. The job folders and models/ folders listed here stay where they are; Restore in '
        'the preview app (Trash tab) removes the exclude lines this trash added and puts the task descriptors back.')


class Trashed(guard.Conflict):
    """The set is in the trash: nothing but Restore applies to it (HTTP 409 code `trashed`)."""
    code = 'trashed'


class Active(guard.Conflict):
    """Something of the set is running that the trash cannot stop (HTTP 409 code `active`, `changes` = the reasons)."""
    code = 'active'


# ------------------------------------------------------------------------------------------------------------------ marker

def folder(root, set_name: str) -> Path:
    return serve.direct(Path(root), TRASH, set_name)


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _read_marker(path: Path, name: str) -> dict:
    """The marker's content; a marker that cannot be used is `{set, error}`: its set STAYS trashed (fail closed), Restore refuses it."""
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        return {'set': name, 'error': f'{MARKER} cannot be read ({type(exc).__name__}: {exc})'}
    if not isinstance(data, dict) or data.get('schema') != SCHEMA or data.get('set') != name:
        return {'set': name, 'error': f'{MARKER} is not a schema {SCHEMA} trash record of {name}'}
    for field in ('excludes', 'excludes_present', 'tasks', 'jobs', 'models'):
        if field in data and not _strings(data[field]):
            return {'set': name, 'error': f'{MARKER}: {field} is not a list of texts'}
    if any(not convert_list._exclude_line(line) for line in data.get('excludes') or []):
        return {'set': name, 'error': f'{MARKER}: excludes holds something that is not an exact !<set id> line'}
    return data


_CACHE: dict[str, tuple] = {}


def trashed_sets(root) -> dict[str, dict]:
    """{set id: marker} of every set in the trash (`trash/sets/<set>/trashed.json`; a folder without the marker is a restored set's history).
    Cached per marker by (mtime, size). The returned records are shared: never change them."""
    parent = Path(root) / TRASH
    try:
        with os.scandir(parent) as entries:
            names = sorted(e.name for e in entries if NAME.fullmatch(e.name) and e.is_dir(follow_symlinks=False))
    except OSError:
        return {}
    out = {}
    for name in names:
        path = parent / name / MARKER
        try:
            st = path.stat()
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        hit = _CACHE.get(str(path))
        if not hit or hit[0] != sig:
            hit = _CACHE[str(path)] = (sig, _read_marker(path, name))
        out[name] = hit[1]
    return out


def is_trashed(root, set_name: object) -> bool:
    return isinstance(set_name, str) and NAME.fullmatch(set_name) is not None and (Path(root) / TRASH / set_name / MARKER).is_file()


def refuse_trashed(root, set_name: object, what: str = 'this') -> None:
    """409 `trashed` when the set id is in the trash (set verbs, and an approval that would reuse the id)."""
    if is_trashed(root, set_name):
        raise Trashed(f'{set_name} is in the trash: restore it first (Trash tab) before {what}')


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')


def _write_marker(root: Path, plan: dict, tasks: list[str], cancelled: int | None = None) -> dict:
    data = {'schema': SCHEMA, 'set': plan['set'], 'trashed_at': plan.get('trashed_at') or guard.now(), 'stage': plan.get('stage'),
            'kind': plan.get('kind'), 'excludes': list(plan.get('excludes') or []), 'excludes_present': list(plan.get('excludes_present') or []),
            'tasks': sorted(tasks), 'queue_cancelled': plan.get('queue_cancelled', 0) if cancelled is None else cancelled,
            'jobs': list(plan.get('jobs') or []), 'models': list(plan.get('models') or []), 'note': NOTE}
    path = folder(root, plan['set']) / MARKER
    guard.write_atomic(path, (json.dumps(data, indent=1) + '\n').encode('utf-8'))
    _CACHE.pop(str(path), None)                # (two writes inside one clock tick could share an mtime and a size)
    return data


# ------------------------------------------------------------------------------------------------------------------- tasks

def _tasks_dir(root) -> Path:
    return progress.batch(root) / 'tasks'


def _owner_of(root, races: list[str], cache: dict):
    import catalog  # noqa: PLC0415  (catalog imports this module)

    def owner(prefix: str) -> str:
        if prefix not in cache:
            cache[prefix] = catalog.job_set(prefix, races, Path(root))
        return cache[prefix]
    return owner


def set_tasks(root, set_name: str) -> list[str]:
    """The names of the set's view-runner task descriptors (`views--` / `fronts--` of its job ids: `<set>`, `<set>_<race>`, `<set>_gnome`, as
    catalog.job_set maps them), read fresh from `.codex_jobs/_batch/tasks/`."""
    try:
        with os.scandir(_tasks_dir(root)) as entries:
            names = sorted(e.name[:-5] for e in entries if e.name.endswith('.json'))
    except OSError:
        return []
    owner = _owner_of(root, serve._base_races(Path(root)), {})
    out = []
    for name in names:
        entry = progress.parse_name(name)
        if entry['kind'] in TASK_KINDS and entry['prefix'] and NAME.fullmatch(entry['prefix']) and owner(entry['prefix']) == set_name:
            out.append(name)
    return out


def _status(root, name: str) -> dict:
    """The runner's status record of a task, read fresh ({} when absent or unreadable: a task without one is `pending`)."""
    try:
        raw = json.loads((progress.batch(root) / 'status' / f'{name}.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _set_aside(root: Path, set_name: str, path: Path) -> str:
    """Keep a file that is in the way under `trash/sets/<set>/superseded/<time>/` (never deleted). Returns where it went."""
    dst = folder(root, set_name) / 'superseded' / _stamp() / path.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    guard.replace_retry(path, dst)
    return dst.relative_to(root).as_posix()


def _withdraw(root: Path, set_name: str, names: list[str]) -> list[str]:
    """Move the descriptors `names` into the set's trash folder (idempotent: one that is already there, or gone, is skipped)."""
    held = folder(root, set_name) / 'tasks'
    moved = []
    for name in names:
        src, dst = _tasks_dir(root) / f'{name}.json', held / f'{name}.json'
        if not src.is_file():
            continue
        held.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            _set_aside(root, set_name, dst)             # a leftover of an earlier trash: kept, never overwritten
        guard.replace_retry(src, dst)
        moved.append(name)
    return moved


def held_tasks(root, set_name: str) -> list[str]:
    """The descriptors in the set's trash folder (the folder is the truth, not the marker's list)."""
    try:
        return sorted(p.stem for p in (folder(root, set_name) / 'tasks').glob('*.json') if p.is_file())
    except OSError:
        return []


def _revive(root, name: str) -> None:
    """A task the runner cancelled only because its descriptor was withdrawn while it was about to launch is `pending` again. Called while
    the descriptor is still out of tasks/ (the runner never touches the status of a task it does not see)."""
    path = progress.batch(root) / 'status' / f'{name}.json'
    status = _status(root, name)
    if status.get('state') == 'cancelled' and status.get('reason') == WITHDRAWN:
        status['state'] = 'pending'
        status.pop('reason', None)
        guard.write_atomic(path, (json.dumps(status, indent=2) + '\n').encode('utf-8'))


def _put_back(root: Path, set_name: str) -> tuple[list[str], list[str]]:
    """Every descriptor of the set's trash folder goes back to tasks/. One whose name was created again meanwhile is kept under superseded/
    instead (the newer one stays). Returns (restored names, superseded paths)."""
    restored, superseded = [], []
    for name in held_tasks(root, set_name):
        src, dst = folder(root, set_name) / 'tasks' / f'{name}.json', _tasks_dir(root) / f'{name}.json'
        if dst.exists():
            superseded.append(_set_aside(root, set_name, src))
            continue
        _revive(root, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        guard.replace_retry(src, dst)
        restored.append(name)
    return restored, superseded


def _cancel_queued(root: Path, set_name: str) -> int:
    """Cancel the set's QUEUED layer builds (no `cancel_gen`: after a Restore the reconcile step queues what is missing again)."""
    try:
        queue = taskqueue.for_root(root)
        return sum(1 for task in queue.tasks(state='queued', set_name=set_name, limit=5000)
                   if queue.cancel(task['id'], f'set {set_name} moved to the trash'))
    except Exception:  # noqa: BLE001  (a damaged queue: reconcile cancels what has no approved set anyway)
        return 0


# ---------------------------------------------------------------------------------------------------------------- activity

def _holder(lock: Path) -> int | None:
    """The live pid a convert lock file names (without psutil any pid counts as alive: the conservative answer)."""
    try:
        pid = int(lock.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    return pid if convert_list._holder_alive(lock) else None


def activity(root, info: dict, names: list[str]) -> list[str]:
    """Why the set cannot be trashed right now: what is RUNNING for it that an exclude line or a withdrawn descriptor does not stop. [] = quiet."""
    root = Path(root)
    reasons = []
    batch = progress.batch(root)
    for job in info.get('jobs') or []:
        pid = _holder(batch / 'convert_locks' / f'{job["name"]}.lock')
        if pid:
            reasons.append(f'the convert worker (pid {pid}) is converting {job["name"]}')
        if not NAME.fullmatch(str(job.get('model_set') or '')) or not NAME.fullmatch(str(job.get('id') or '')):
            continue
        locks = root / 'models' / job['model_set'] / job['id'] / '.module_locks'
        try:
            found = sorted(locks.glob('*.lock'))
        except OSError:
            found = []
        for lock in found:
            pid = _holder(lock)
            if pid:
                reasons.append(f'{lock.stem.replace("__", "/")} of {job["name"]} is being converted (pid {pid})')
        for race, module in job.get('modules') or []:
            try:
                colab = progress.module_colab(root, job['model_set'], job['id'], race, module)
            except Exception:  # noqa: BLE001  (an unreadable Colab state file is no proof of a running module)
                colab = None
            if colab and colab['state'] not in COLAB_WAITING:
                reasons.append(f'{race}/{module} of {job["name"]} is on Colab ({colab["label"]})')
    for name in names:
        status = _status(root, name)
        if status.get('state') in RUNNING:
            jobs = status.get('jobs') if isinstance(status.get('jobs'), list) else []
            last = jobs[-1].get('job') if jobs and isinstance(jobs[-1], dict) else status.get('job')
            reasons.append(f'the view runner is generating {name}' + (f' (Codex job {last})' if last else ''))
    try:
        for task in taskqueue.for_root(root).tasks(state=taskqueue.ACTIVE, set_name=info['name'], limit=1000):
            reasons.append(f'the label review of the set is running (task {task["id"]})' if task.get('lane') == 'label_review' else
                           f'the colour LODs of {task.get("unit")} are being made (task {task["id"]})' if task.get('lane') == 'colour_lod' else
                           f'the layer build of {task.get("unit")} is running (task {task["id"]})')
    except Exception:  # noqa: BLE001  (a damaged queue has no running row to show; the orchestrator repairs it)
        pass
    return reasons


def unfinished(root, info: dict) -> list[str]:
    """Modules of the set with a submission record (`studio_submission.json`, every backend writes it) and no reduced model: a conversion
    that was paid for / submitted and is waiting to be collected or reduced. Nothing runs for them, so they do not refuse the trash; the
    answer names them (`warning`), because they are only finished after a Restore."""
    root = Path(root)
    out = []
    for job in info.get('jobs') or []:
        if not NAME.fullmatch(str(job.get('model_set') or '')) or not NAME.fullmatch(str(job.get('id') or '')):
            continue
        for race, module in job.get('modules') or []:
            module_dir = root / 'models' / job['model_set'] / job['id'] / race / module
            if (module_dir / 'reduced' / 'manifest.json').exists() or not (module_dir / 'studio_submission.json').is_file():
                continue
            try:
                record = json.loads((module_dir / 'studio_submission.json').read_text(encoding='utf-8-sig'))
            except (OSError, ValueError):
                record = None
            backend = record.get('backend') if isinstance(record, dict) and isinstance(record.get('backend'), str) else 'tripo'
            out.append(f'{race}/{module} of {job["name"]} ({backend})')
    return out


def _refusal(set_name: str, reasons: list[str]) -> Active:
    return Active(f'{set_name} cannot be moved to the trash right now: ' + '; '.join(reasons[:6]) + ('; ...' if len(reasons) > 6 else '') +
                  '. Nothing was changed. Try again when it has finished (Queue tab: Pause conversions / Pause all keeps new work from starting).',
                  changes=reasons)


@contextmanager
def _claim(root: Path, set_name: str):
    """The set's claim lock, not waiting (409 `busy` while `workflow.py claim` runs for it; the supervisor holds it across a gate-1 claim)."""
    try:
        with claim_lock(root, set_name):
            yield
    except ClaimBusy:
        raise guard.Busy(f'{set_name} is being claimed; try again when the claim is done') from None


# -------------------------------------------------------------------------------------------------------------------- plan

def exclude_ids(root, set_name: str, jobs: list[dict]) -> list[str]:
    """The exact job ids to exclude: the set id, the prefix of every job folder the catalog gives the set, and the family ids
    (`<set>_<race>`, `<set>_gnome`) that are the set's own: never one that is a set of its own (a concept-stage folder, a recorded set, another
    set's recorded family id), so the trash of S can never stop another set."""
    import catalog  # noqa: PLC0415
    root = Path(root)
    races = serve._base_races(root)
    ids = [set_name]
    independent = convert_list.independent_sets(root)
    for fid in convert_list.family_ids(root, set_name, races)[1:]:
        if fid not in independent and catalog.job_set(fid, races, root) == set_name and fid not in ids:
            ids.append(fid)
    for job in jobs:
        prefix = str(job.get('name') or '').split('--')[0]
        if NAME.fullmatch(prefix) and prefix not in ids:
            ids.append(prefix)
    return ids


def _plan(root: Path, info: dict) -> dict:
    import catalog  # noqa: PLC0415
    set_name = info['name']
    wanted = convert_list.exclude_lines(exclude_ids(root, set_name, info.get('jobs') or []))
    present = convert_list.lines_present(root, wanted)
    return {'set': set_name, 'trashed_at': guard.now(), 'stage': info.get('stage'), 'kind': info.get('kind'),
            'excludes': [line for line in wanted if line not in present], 'excludes_present': present,
            'jobs': sorted(job['rel'] for job in info.get('jobs') or []),
            'models': [f'models/{name}' for name in catalog.model_sets(set_name, info.get('jobs') or [])
                       if (root / 'models' / name).is_dir()]}


def _check_plan(plan: object, set_name: object) -> dict:
    if not isinstance(plan, dict) or not isinstance(set_name, str) or not NAME.fullmatch(set_name) or plan.get('set') != set_name \
            or not _strings(plan.get('excludes') or []) or any(not convert_list._exclude_line(line) for line in plan.get('excludes') or []):
        raise ValueError('this trash record is not usable; its file is in .codex_jobs/_app/intents/')
    return plan


# --------------------------------------------------------------------------------------------------------------- the two steps

def _to_trash(root: Path, plan: dict) -> dict:
    """Stop the set and mark it (idempotent): excludes, withdrawn descriptors, cancelled queued builds, the marker LAST."""
    set_name = plan['set']
    convert_list.add_excludes(root, [line[1:] for line in plan.get('excludes') or []])
    moved = _withdraw(root, set_name, set_tasks(root, set_name))
    cancelled = _cancel_queued(root, set_name)
    marker = _write_marker(root, plan, held_tasks(root, set_name), cancelled)
    return {'excludes': marker['excludes'], 'tasks_withdrawn': len(marker['tasks']), 'moved_now': len(moved), 'queue_cancelled': cancelled}


def _to_live(root: Path, plan: dict) -> dict:
    """Bring the set back (idempotent): descriptors, the exclude lines this trash added, the marker retired LAST."""
    set_name = plan['set']
    restored, superseded = _put_back(root, set_name)
    removed = convert_list.remove_excludes(root, list(plan.get('excludes') or []))
    marker = folder(root, set_name) / MARKER
    retired = None
    if marker.is_file():
        target = marker.with_name(f'restored-{_stamp()}.json')
        guard.replace_retry(marker, target)
        retired = target.relative_to(root).as_posix()
    _CACHE.pop(str(marker), None)
    return {'tasks_restored': len(restored), 'superseded': superseded, 'excludes_removed': removed, 'record': retired}


# -------------------------------------------------------------------------------------------------------------------- verbs

def trash(root, set_name: str) -> dict:
    """`trash` of `set:<S>` (any claimed stage). See the module docstring; refused with 409 `active` while something of the set runs."""
    import catalog  # noqa: PLC0415
    root = Path(root)
    if is_trashed(root, set_name):
        raise Trashed(f'{set_name} is already in the trash')
    if not catalog.derive_one(root, set_name):                    # the set must exist BEFORE anything is created or locked
        raise catalog.NotFound(f'Unknown set {set_name}')
    with serve.LOCK, decisions.set_lock(root, set_name), _claim(root, set_name):
        guard.check_recovering(root, set_name)
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        busy = activity(root, info, set_tasks(root, set_name))
        if busy:
            raise _refusal(set_name, busy)
        plan = _plan(root, info)
        intent = guard.new_intent(root, {'kind': KIND, 'verb': 'trash', 'label': f'trash {set_name}', 'set': set_name, 'plan': plan})
        try:
            convert_list.add_excludes(root, [line[1:] for line in plan['excludes']])     # from here on the worker starts no job of the set
            if SETTLE > 0 and any(job['stage'] in convert_list.STAGES for job in info['jobs']):
                time.sleep(SETTLE)                 # a worker that read the list just before the excludes has written its job lock by now
            busy = activity(root, info, set_tasks(root, set_name))
            if busy:
                raise _refusal(set_name, busy)
            done = _to_trash(root, plan)
        except BaseException:
            try:
                _to_live(root, plan)
            except Exception:
                guard.abandon_intent(intent)       # the intent file stays: the Trash tab lists it as Recovery
                raise
            guard.finish_intent(root, intent)
            raise
        guard.finish_intent(root, intent)
    waiting = unfinished(root, info)
    serve.log_action(root, 'trash', f'set {set_name} ({plan["stage"]})', f'{TRASH}/{set_name}/{MARKER}',
                     f'ok; excludes {len(done["excludes"])}, tasks withdrawn {done["tasks_withdrawn"]}, builds cancelled {done["queue_cancelled"]}'
                     + (f'; submitted, not finished: {", ".join(waiting)}' if waiting else ''))
    result = {'ok': True, 'set': set_name, 'stage': 'trash', 'stage_before': plan['stage'], 'record': f'{TRASH}/{set_name}/{MARKER}'} | done
    if waiting:
        result['warning'] = (f'{len(waiting)} conversion(s) of this set were submitted and are not finished ({", ".join(waiting[:4])}'
                             + ('; ...' if len(waiting) > 4 else '') + '): they are only collected and reduced after a Restore')
    return result


def restore(root, set_name: str) -> dict:
    """`restore` of a trashed `set:<S>`: descriptors back, this trash's exclude lines removed, the marker retired. The set shows again in the
    stage its files give it (the one it had, unless something outside the app changed meanwhile)."""
    import catalog  # noqa: PLC0415
    root = Path(root)
    marker = trashed_sets(root).get(set_name)
    if marker is None:
        raise catalog.NotFound(f'{set_name} is not in the trash')
    if marker.get('error'):
        raise ValueError(f'{TRASH}/{set_name}/{marker["error"]}; repair that file by hand (nothing was changed)')
    with serve.LOCK, decisions.set_lock(root, set_name), _claim(root, set_name):
        guard.check_recovering(root, set_name)
        marker = trashed_sets(root).get(set_name)
        if marker is None or marker.get('error'):
            raise catalog.NotFound(f'{set_name} is not in the trash')
        plan = dict(marker)
        intent = guard.new_intent(root, {'kind': KIND, 'verb': 'restore', 'label': f'restore {set_name}', 'set': set_name, 'plan': plan})
        try:
            done = _to_live(root, plan)
        except BaseException:
            try:
                _to_trash(root, plan)
            except Exception:
                guard.abandon_intent(intent)
                raise
            guard.finish_intent(root, intent)
            raise
        guard.finish_intent(root, intent)
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    stage = fresh['stage'] if fresh else None
    notes = []
    if done['superseded']:
        notes.append(f'{len(done["superseded"])} task descriptor(s) were created again while the set was in the trash; the old ones are kept in '
                     f'{TRASH}/{set_name}/superseded/')
    patterns = convert_list.patterns(root)
    still = sorted({p for line in list(plan.get('excludes') or []) + list(plan.get('excludes_present') or [])
                    for p in convert_list.excluded_by(line[1:], patterns)})
    if still:
        notes.append(f'still excluded from conversion by {", ".join(still)} in convert_sets.txt (those lines were not added by the trash)')
    if stage and plan.get('stage') and stage != plan['stage']:
        notes.append(f'it was in {plan["stage"]} when it was trashed and is in {stage} now')
    serve.log_action(root, 'restore', f'{TRASH}/{set_name}', f'set {set_name} ({stage})', 'ok' + (f'; {"; ".join(notes)}' if notes else ''))
    result = {'ok': True, 'set': set_name, 'stage': stage, 'stage_before': plan.get('stage')} | done
    return result | ({'warning': '; '.join(notes)} if notes else {})


def resolve(root, rec: dict, verb: str) -> None:
    """Recovery of an interrupted trash / restore (actions.resolve_intent, under serve.LOCK and the set's lock): `complete` finishes what the
    intent started, `rollback` undoes it. Ending in the trash is refused while something of the set runs (as the verb itself)."""
    import catalog  # noqa: PLC0415
    root = Path(root)
    set_name = rec.get('set')
    plan = _check_plan(rec.get('plan'), set_name)
    into_trash = (rec.get('verb') == 'trash') == (verb == 'complete')
    with _claim(root, set_name):
        if into_trash:
            info = catalog.derive_one(root, set_name, include_trashed=True)
            busy = activity(root, info, set_tasks(root, set_name)) if info else []
            if busy:
                raise _refusal(set_name, busy)
            _to_trash(root, plan)
        else:
            _to_live(root, plan)


# ------------------------------------------------------------------------------------------------------------------ enforce

def enforce(root) -> dict:
    """Keep every trashed set stopped (each orchestrator pass; cheap when the trash is empty): withdraw task descriptors of the set that
    appeared since (a supervisor pass that was already running when it was trashed, a retried `add-views`) unless their Codex job is in
    flight, and put back any exclude line of the set that is missing (the recorded ones, plus the id of a job folder that is new). What it
    adds is recorded in the marker, so Restore lifts it. Sets with an unresolved intent or an unreadable marker are left alone.
    Returns {"withdrawn": {set: [task]}, "excluded": {set: [line]}, "errors": [text]}."""
    root = Path(root)
    out: dict = {'withdrawn': {}, 'excluded': {}, 'errors': []}
    marked = trashed_sets(root)
    if not marked:
        return out
    import catalog  # noqa: PLC0415
    index = progress.task_index(root)
    owner = _owner_of(root, serve._base_races(root), {})
    by_set: dict[str, list[str]] = {}
    for name, entry in index['tasks'].items():
        if entry['kind'] in TASK_KINDS and entry['prefix'] and NAME.fullmatch(entry['prefix']):
            whose = owner(entry['prefix'])
            if whose in marked:
                by_set.setdefault(whose, []).append(name)
    derived = catalog.derive_all(root).get('trashed') or {}
    for set_name, marker in sorted(marked.items()):
        if marker.get('error'):
            continue
        try:
            info = (derived.get(set_name) or {}).get('info') or {}
            wanted = list(marker.get('excludes') or []) + list(marker.get('excludes_present') or [])
            for job in info.get('jobs') or []:
                prefix = str(job.get('name') or '').split('--')[0]
                if NAME.fullmatch(prefix) and f'!{prefix}' not in wanted:
                    wanted.append(f'!{prefix}')
            present = convert_list.lines_present(root, wanted)
            missing = [line for line in wanted if line not in present]
            names = sorted(n for n in by_set.get(set_name, []) if _status(root, n).get('state') not in RUNNING)
            if not missing and not names:
                continue
            with serve.LOCK:
                current = trashed_sets(root).get(set_name)
                if current is None or current.get('error') or guard.set_intents(root, set_name):
                    continue                                    # restored meanwhile, or a trash / restore of it is unresolved
                plan = dict(current)
                if missing:
                    added = convert_list.add_excludes(root, [line[1:] for line in missing])['added']
                    plan['excludes'] = list(plan.get('excludes') or []) + [line for line in added if line not in (plan.get('excludes') or [])]
                    plan['excludes_present'] = [line for line in plan.get('excludes_present') or [] if line not in added]
                    if added:
                        out['excluded'][set_name] = added
                moved = _withdraw(root, set_name, [n for n in names if _status(root, n).get('state') not in RUNNING])
                if moved:
                    out['withdrawn'][set_name] = moved
                if moved or out['excluded'].get(set_name):
                    _write_marker(root, plan, held_tasks(root, set_name))
        except Exception as exc:  # noqa: BLE001  (one set never stops the others, nor the orchestrator pass)
            out['errors'].append(f'trash {set_name}: {type(exc).__name__}: {exc}')
    return out
