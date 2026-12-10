"""The `colour_lod` task lane of the v2 preview app (user request 2026-11-29): the 3D dialog's **Colour LODs** button.

Colour-guided LODs (`0p8c`, `0p4c`, `0p2c`, `0p1c`; shown as "0.8C" / "0.4C" / "0.2C" / "0.1C") are extra levels of a unit: the same error as the standard
level, but the geometry follows the garment colour borders (tools/tripo_pipeline/colour_lod.py, ids and files in
tools/tripo_pipeline/lod_levels.py). Since 2026-11-29 every NEW conversion makes them right after the reduction (convert_job.py / the Colab
CPU runner; user decision), so this lane is for modules converted before that and for rebuilding a unit's colour levels: it runs only
when the user presses the button; the standard levels stay. One task = the colour
levels of ONE unit (set / race / module). The lane shares the queue, the attempts, the detached wrapper (run_task.py) and the adopt / orphan /
kill machinery of the layer builds (orchestrator.py), so a running task survives an app restart; besides that:

  * ONE task at a time in the whole app (LIMIT; CPU and Blender heavy), outside the layer pool; nothing starts while the mode is `pause`
    (Pause all), like the label review lane;
  * a task is queued only for a REDUCED unit of an UNAPPROVED set in the 3D stage (`blocked_reason`: not for an approved set whose LOD
    picks are frozen, not for a trashed one) with no colour task queued or running for that unit, and it is checked again right before it
    starts (trashed / approved / unit gone or converted again since -> failed with the reason, never started). The trash cancels a queued
    task like every queued task of the set and refuses while one runs (set_trash.py);
  * no automatic retry (max_attempts 1). Retry / Cancel in the Queue tab like a label review;
  * the command is `colour_lod.py <module_dir> --force` (always `--force`: the button rebuilds what is there; the generator first moves the
    paint edits of a colour level it replaces to `reduced/label_edits/stale/`). Its verdict is the last stdout line {"status": "ok" | "failed",
    "error"} + the exit code (orchestrator.classify).

Key: `colour_lod:<set>:<race>/<module>:<time>` (a new one per click, so a finished task never blocks the next). Unit column: `race/module`.
Status for the 3D dialog: `status(root, info)` -> `item.colour_lod` (summary) and each unit's `colour_lod` ({state, ...}, see `status`).
"""
from __future__ import annotations

from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import guard  # noqa: E402,F401  (puts tools/tripo_pipeline on sys.path)
import lod_levels  # noqa: E402
import set_trash  # noqa: E402
import taskqueue  # noqa: E402

LANE = 'colour_lod'
LIMIT = 1
MAX_ATTEMPTS = 1
REPO = HERE.parents[2]
COLOUR_LOD_PY = REPO / 'tools' / 'tripo_pipeline' / 'colour_lod.py'
TASK_ENV = {'PYTHONUTF8': '1'}
NAME = serve.NAME
_LOCK = threading.Lock()


def unit_key(race: str, module: str) -> str:
    return f'{race}/{module}'


def module_dir(root, unit: dict) -> Path:
    return Path(root) / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module']


def colour_levels(root, unit: dict) -> list[str]:
    """The colour levels of the unit whose GLB exists, in display order."""
    return lod_levels.present(module_dir(root, unit) / 'reduced', lod_levels.COLOUR)


def tasks_of(root, set_name: str, state=None, unit: str | None = None, limit: int = 500) -> list[dict]:
    """The set's colour tasks (of one unit when `unit` is given), newest first ([] when the queue cannot be read: it is a derived cache)."""
    try:
        return taskqueue.for_root(root).tasks(state=state, lane=LANE, set_name=set_name, unit=unit, limit=limit)
    except Exception:  # noqa: BLE001
        return []


def open_task(root, set_name: str, unit: str) -> dict | None:
    rows = tasks_of(root, set_name, taskqueue.OPEN, unit, 1)
    return rows[0] if rows else None


def set_blocked_reason(info: dict | None) -> str | None:
    """Why the set (a catalog derivation) cannot get colour LODs, or None: only an unapproved set in the 3D stage."""
    if not info:
        return 'the set does not exist (or is in the trash)'
    if info.get('derive_error') or info.get('decisions_error'):
        return 'the set cannot be read: ' + str(info.get('derive_error') or info.get('decisions_error'))[:200]
    if info.get('recovering'):
        return 'an interrupted change of the set is being recovered'
    if info.get('stage') != '3d':
        return f"only for a set in the 3D stage (this one is in {info.get('stage')})"
    if info.get('locked'):
        return 'the set is approved: its LODs are frozen (use Back to 3D first)'
    return None


def unit_blocked_reason(info: dict, race: str, module: str) -> str | None:
    unit = _unit_of(info, race, module)
    if unit is None:
        return f'{race} {module} is not a unit of this set'
    if unit.get('status') != 'reduced':
        return f'{race} {module} is {unit.get("status")}, not reduced'
    return None


def blocked_reason(info: dict | None, race: str | None = None, module: str | None = None) -> str | None:
    """The set's reason, else (with a unit) the unit's."""
    return set_blocked_reason(info) or (unit_blocked_reason(info, race, module) if race and module else None)


def _unit_of(info: dict, race: str, module: str) -> dict | None:
    return next((u for u in info.get('units') or [] if u.get('race') == race and u.get('module') == module), None)


def wanted(root, task: dict) -> tuple[bool, str | None]:
    """(may run, why not) of a colour task NOW: its set is not in the trash, still an unapproved set in the 3D stage, and the unit is still
    a reduced unit of the same conversion (a newer conversion of the module is another mesh: it is not made from the old one's record)."""
    import catalog
    set_name = task.get('set_name')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return False, 'the task names no set'
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    race, module = args.get('race'), args.get('module')
    if not isinstance(race, str) or not isinstance(module, str):
        return False, 'the task names no unit'
    if set_trash.is_trashed(root, set_name):
        return False, f'{set_name} is in the trash'
    try:
        info = catalog.derive_one(Path(root), set_name)
    except Exception as exc:  # noqa: BLE001  (an unreadable set is never touched)
        return False, f'the set cannot be read ({type(exc).__name__}: {exc})'
    reason = blocked_reason(info, race, module)
    if reason:
        return False, reason
    unit = _unit_of(info, race, module)
    if args.get('job') and unit['job'] != args['job']:
        return False, f'{race} {module} was converted again ({unit["job"]}, not {args["job"]})'
    folder = module_dir(root, unit)
    if not _contained(root, folder):
        return False, 'the module folder is outside models/'
    return True, None


def _contained(root, folder: Path) -> bool:
    try:
        folder.resolve(strict=False).relative_to((Path(root) / 'models').resolve(strict=False))
    except (ValueError, OSError):
        return False
    return not folder.is_symlink()


def _requested_levels(raw) -> list[str] | None:
    """Validated, deduplicated colour levels in display order, or None when omitted (use colour_lod.py default)."""
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise ValueError(f'levels must be a non-empty list of colour LOD ids {list(lod_levels.COLOUR)}')
    out: list[str] = []
    for lv in raw:
        if not isinstance(lv, str) or not lod_levels.is_colour(lv):
            raise ValueError(f'unknown colour LOD level {lv!r} (expected one of {list(lod_levels.COLOUR)})')
        if lv not in out:
            out.append(lv)
    return lod_levels.order(out)


def enqueue(root, data: dict) -> dict:
    """POST /api/v2/queue {op: "colour_lod", set: "<S>" | id: "set:<S>", units?: [{race, module}], levels?: ["0p2c", ...]}:
    queue the requested colour levels (colour_lod.py default when `levels` is absent) of the given units (the whole set's reduced units
    when `units` is absent). ValueError (400) with the reason when the set cannot get them or when no unit could be queued; a unit that
    already has a task queued / running is skipped and reported, the others are queued.
    Returns {ok, queued: [{race, module, id, key, levels?}], skipped: [{race, module, reason}], colour_lod: status}."""
    import catalog
    raw = data.get('set') if isinstance(data.get('set'), str) else data.get('id')
    set_name = raw[4:] if isinstance(raw, str) and raw.startswith('set:') else raw
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set (a set name, or id "set:<name>") is required')
    wanted_levels = _requested_levels(data.get('levels'))
    set_trash.refuse_trashed(root, set_name, 'making its colour LODs')
    with _LOCK:
        info = catalog.derive_one(Path(root), set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        reason = set_blocked_reason(info)
        if reason:
            raise ValueError(f'Colour LODs not queued: {reason}')
        wanted_units = _requested_units(info, data.get('units'))
        queue = taskqueue.for_root(root)
        queued, skipped = [], []
        stamp = time.strftime('%Y%m%dT%H%M%S')
        for unit in wanted_units:
            race, module = unit['race'], unit['module']
            ukey = unit_key(race, module)
            busy = open_task(root, set_name, ukey)
            if busy:
                skipped.append({'race': race, 'module': module,
                                'reason': f'colour LODs are already {"queued" if busy["state"] == "queued" else "running"} (task {busy["id"]})'})
                continue
            if not _contained(root, module_dir(root, unit)):
                skipped.append({'race': race, 'module': module, 'reason': 'the module folder is outside models/'})
                continue
            key = f'{LANE}:{set_name}:{ukey}:{stamp}'
            n = 1
            while queue.by_key(key):                                   # (a task of this unit finished within the same second)
                n += 1
                key = f'{LANE}:{set_name}:{ukey}:{stamp}-{n}'
            existing = colour_levels(root, unit)
            rebuild = bool(set(wanted_levels) & set(existing)) if wanted_levels else bool(existing)
            args = {'race': race, 'module': module, 'job': unit['job'], 'model_set': unit['model_set'],
                    'module_dir': str(module_dir(root, unit)), 'rebuild': rebuild}
            if wanted_levels:
                args['levels'] = wanted_levels
            away_only = bool(data.get('away_only'))
            if away_only:
                args['away_only'] = True
            task_id = queue.enqueue(LANE, key, set_name, ukey, args, priority=10 if away_only else 5, max_attempts=MAX_ATTEMPTS)
            q_entry = {'race': race, 'module': module, 'id': task_id, 'key': key}
            if wanted_levels:
                q_entry['levels'] = wanted_levels
            queued.append(q_entry)
    if not queued:
        raise ValueError('Colour LODs not queued: ' + '; '.join(f'{s["race"]} {s["module"]}: {s["reason"]}' for s in skipped))
    catalog.invalidate()
    return {'ok': True, 'queued': queued, 'skipped': skipped, 'colour_lod': status(root, catalog.derive_one(Path(root), set_name) or info)}


def _requested_units(info: dict, raw) -> list[dict]:
    """The units of the op as the set's own unit records (checked now); every reduced unit when `raw` is None."""
    if raw is None:
        out = [u for u in info.get('units') or [] if u.get('status') == 'reduced']
        if not out:
            raise ValueError('Colour LODs not queued: no reduced unit')
        return out
    if not isinstance(raw, list) or not raw:
        raise ValueError('units must be a non-empty list of {race, module}')
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get('race'), str) or not isinstance(entry.get('module'), str):
            raise ValueError('each unit needs a race and a module')
        reason = unit_blocked_reason(info, entry['race'], entry['module'])
        if reason:
            raise ValueError(f'Colour LODs not queued: {reason}')
        unit = _unit_of(info, entry['race'], entry['module'])
        if unit not in out:
            out.append(unit)
    return out


def task_argv(root, task: dict) -> list[str]:
    """The command of a colour task (run from the repo root, with this server's interpreter; the verdict is its last stdout line)."""
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    argv = [sys.executable, '-X', 'utf8', str(COLOUR_LOD_PY), str(args['module_dir']), '--force']
    levels = args.get('levels')
    if isinstance(levels, list) and levels:
        argv.extend(['--levels', ','.join(levels)])
    return argv


def step_of(root, task: dict) -> str | None:
    """What the running task is doing (the Queue tab's strip): the generator reports no steps, so the unit (and requested levels)."""
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    levels = args.get('levels')
    lv_tag = f' ({", ".join(lod_levels.label(lv) for lv in levels if lod_levels.is_colour(lv))})' if isinstance(levels, list) and levels else ''
    return f'colour LODs{lv_tag}: {task.get("unit")}' if task.get('unit') else f'colour LODs{lv_tag}'


_SHOWN = {'starting': 'running', 'orphan': 'running'}


def status(root, info: dict) -> dict:
    """`item.colour_lod` of a set: {can_queue, blocked (why the button is disabled), queued, running, failed, units: {"race/module": unit status}};
    a unit status = {state: none | queued | running | done | failed | cancelled, levels: [colour levels present], task, key, step, started,
    finished, error}. `state` is the newest task of the unit; without one it is `done` when the unit has colour levels, else `none`."""
    set_name = info['name']
    newest: dict[str, dict] = {}
    for task in tasks_of(root, set_name):
        newest.setdefault(str(task.get('unit')), task)           # newest first
    units: dict = {}
    counts = {'queued': 0, 'running': 0, 'failed': 0}
    for unit in info.get('units') or []:
        if unit.get('status') != 'reduced':
            continue
        key = unit_key(unit['race'], unit['module'])
        task = newest.get(key)
        levels = colour_levels(root, unit)
        rec = {'state': 'done' if levels else 'none', 'levels': levels, 'task': None, 'key': None, 'step': None, 'started': None,
               'finished': None, 'error': None}
        if task:
            shown = _SHOWN.get(task['state'], task['state'])
            rec.update({'state': shown, 'task': task['id'], 'key': task['key'], 'started': task.get('started'), 'finished': task.get('finished'),
                        'error': str(task['error'])[-400:] if task.get('error') and shown in ('failed', 'running') else None})
            if shown == 'running':
                rec['step'] = step_of(root, task)
        if rec['state'] in counts:
            counts[rec['state']] += 1
        units[key] = rec
    blocked = set_blocked_reason(info)
    if not blocked and not units:
        blocked = 'no reduced unit'
    return {'can_queue': blocked is None, 'blocked': blocked, **counts, 'units': units}
