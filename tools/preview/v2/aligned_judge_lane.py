"""The `aligned_judge` task lane of the v2 preview app (user request 2026-12-16):
automatic Aligned visual judging (Blender Workbench lower-leg contact sheets + Gemini 4 Neon Medium).

One task = automatic judging of one set (`tools/layers/aligned_judge.py`):
  * Outfits: compares ankle vs knee on own-shoe races, swaps barefoot or malformed own shoes
    to a style-matched donor shoe from the Donor Shoe Catalog, and visually verifies the swap.
  * Armour: checks boots and flags `needs_manual_review` ONLY when genuinely malformed (never swaps).
  * Never approves any set and never overwrites a race the user manually edited.

Scheduling:
  * ONE set at a time (`LIMIT = 1`), outside the layer pool; pauses when mode == `pause`.
  * Waits while `bare` / `layers` tasks of the same set are still open (so stitch packs are ready).
  * When bulk-queued from the Aligned tab (`queue_all_unjudged`), prioritizes outfits with all own shoes
    first (priority 5), then outfits with barefoot races (priority 10) so they benefit from the newly
    judged donor catalog, then armour sets (priority 15).
  * Can also be queued right at 3D approval (`from_3d=True`, priority 2) when the 3D modal's
    `Auto judge` checkbox is on.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import builds  # noqa: E402
import serve  # noqa: E402
import set_trash  # noqa: E402
import taskqueue  # noqa: E402

LANE = 'aligned_judge'
LIMIT = 1
MAX_ATTEMPTS = 1
REPO = HERE.parents[2]
SCRIPT = REPO / 'tools' / 'layers' / 'aligned_judge.py'
DEFAULT_APP = 'http://127.0.0.1:8765'
TASK_ENV = {'PYTHONUTF8': '1'}
NAME = serve.NAME
_LOCK = threading.Lock()


def out_dir(root, set_name: str) -> Path:
    return Path(root) / '.codex_jobs' / 'aligned_judge' / set_name


def read_progress(root, set_name: str) -> dict | None:
    try:
        data = json.loads((out_dir(root, set_name) / 'progress.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_summary(root, set_name: str) -> dict | None:
    try:
        data = json.loads((out_dir(root, set_name) / 'summary.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def tasks_of(root, set_name: str, state=None, limit: int = 20) -> list[dict]:
    try:
        return taskqueue.for_root(root).tasks(state=state, lane=LANE, set_name=set_name, limit=limit)
    except Exception:  # noqa: BLE001
        return []


def open_task(root, set_name: str) -> dict | None:
    rows = tasks_of(root, set_name, taskqueue.OPEN, 1)
    return rows[0] if rows else None


def blocked_reason(info: dict | None, allow_building: bool = False) -> str | None:
    """Why `info` cannot be auto-judged, or None. `allow_building=True` permits a 3D-approved set whose layers are building."""
    if not info:
        return 'the set does not exist (or is in the trash)'
    if info.get('derive_error') or info.get('decisions_error'):
        return 'the set cannot be read: ' + str(info.get('derive_error') or info.get('decisions_error'))[:200]
    if info.get('recovering'):
        return 'an interrupted change of the set is being recovered'
    dec = info.get('decisions') or {}
    if dec.get('aligned_approval') or info.get('stage') == 'completed':
        return 'the set is already approved in Aligned (Completed)'
    if not dec.get('lod_approval'):
        return f"only for an Aligned (or 3D-approved) set (this one is in {info.get('stage')})"
    if info.get('stage') == 'aligned':
        return None
    if allow_building and info.get('stage') == '3d' and dec.get('lod_approval'):
        return None
    return f"the set is in {info.get('stage')}, not Aligned"


def waiting_on_layers(root, task: dict) -> bool:
    """True when `task` should stay queued because its set still has open `bare`/`layers` builds or hasn't reached Aligned yet."""
    set_name = task.get('set_name')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return False
    q = taskqueue.for_root(root)
    if q.count(taskqueue.OPEN, lanes=('bare', 'layers'), set_name=set_name) > 0:
        return True
    import catalog
    try:
        info = catalog.derive_one(Path(root), set_name)
    except Exception:  # noqa: BLE001
        return False
    if info and info.get('stage') == '3d' and (info.get('decisions') or {}).get('lod_approval'):
        # Layer builds haven't all published yet (e.g. reconcile is about to queue them)
        live_keys = [f"{u['race']}/{u['module']}" for u in info.get('units') or [] if u.get('status') != 'dropped']
        if live_keys and not all((info.get('builds') or {}).get(k, {}).get('status') in builds.BUILT for k in live_keys):
            return True
    return False


def wanted(root, task: dict) -> tuple[bool, str | None]:
    """(may run NOW, why not) for an `aligned_judge` task."""
    import catalog
    set_name = task.get('set_name')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return False, 'the task names no set'
    if set_trash.is_trashed(root, set_name):
        return False, f'{set_name} is in the trash'
    try:
        info = catalog.derive_one(Path(root), set_name)
    except Exception as exc:  # noqa: BLE001
        return False, f'the set cannot be read ({type(exc).__name__}: {exc})'
    reason = blocked_reason(info, allow_building=False)
    return (False, reason) if reason else (True, None)


def task_argv(root: Path, task: dict, app_url: str | None = None) -> list[str]:
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    argv = [sys.executable, '-X', 'utf8', '-u', str(SCRIPT), str(task['set_name']), '--root', str(Path(root).resolve())]
    argv += ['--app', app_url or DEFAULT_APP]
    if args.get('force'):
        argv.append('--force')
    return argv


def step_of(root, task: dict) -> str | None:
    set_name = task.get('set_name')
    if not isinstance(set_name, str):
        return None
    prog = read_progress(root, set_name)
    if not prog:
        return None
    step = prog.get('step')
    detail = prog.get('detail')
    if not step:
        return None
    return f'{step}: {detail}' if detail else str(step)


def _bulk_priority(info: dict) -> int:
    """Order bulk Aligned judging: own-shoe outfits first (5), barefoot outfits second (10), armour third (15)."""
    if info.get('kind') != 'outfit':
        return 15
    shoes = info.get('shoes') or {}
    if not shoes:
        import catalog
        shoes = catalog.shoes_of_set(info)
    has_bare = any((s.get('auto') or {}).get('source') == 'bare' for s in shoes.values() if isinstance(s, dict))
    return 10 if has_bare else 5


def queue_set(root: Path, set_name: str, force: bool = False, from_3d: bool = False, priority: int | None = None) -> dict:
    """Queue one `aligned_judge` task for `set_name` (deduplicated against any open task)."""
    import catalog
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError(f'Invalid set name {set_name!r}')
    if set_trash.is_trashed(root, set_name):
        raise ValueError(f'{set_name} is in the trash')
    with _LOCK:
        info = catalog.derive_one(root, set_name)
        reason = blocked_reason(info, allow_building=from_3d)
        if reason:
            raise ValueError(f'Cannot auto-judge {set_name}: {reason}')
        existing = open_task(root, set_name)
        if existing:
            return {'ok': True, 'already_open': True, 'id': existing['id'], 'key': existing['key'], 'state': existing['state'], 'set': set_name}
        prio = priority if priority is not None else (2 if from_3d else _bulk_priority(info))
        key = f'{LANE}:{set_name}:{int(time.time() * 1000)}'
        tid, created = taskqueue.for_root(root).enqueue_once(
            LANE, key, set_name=set_name, unit=None,
            args={'force': bool(force), 'from_3d': bool(from_3d)},
            priority=prio, max_attempts=MAX_ATTEMPTS,
        )
        catalog.invalidate()
        return {'ok': True, 'already_open': not created, 'id': tid, 'key': key, 'state': 'queued', 'set': set_name, 'priority': prio}


def queue_all_unjudged(root: Path, sets: list[str] | None = None) -> dict:
    """Queue `aligned_judge` for every unjudged, unapproved Aligned set (ordered: own-shoe outfits -> barefoot outfits -> armour)."""
    import catalog
    if sets is not None and (not isinstance(sets, list) or not all(isinstance(s, str) and NAME.fullmatch(s) for s in sets)):
        raise ValueError('sets must be a list of set ids')
    derived = catalog.derive_all(root)['sets']
    wanted_names = sorted(derived) if sets is None else sorted(set(sets))
    queued, skipped, failed = [], {}, {}
    # Compute priority order up front
    eligible = []
    for name in wanted_names:
        info = derived.get(name)
        if info is None:
            skipped[name] = 'unknown set'
            continue
        reason = blocked_reason(info, allow_building=False)
        if reason:
            skipped[name] = reason
            continue
        dec = info.get('decisions') or {}
        aj = dec.get('auto_judge') if isinstance(dec.get('auto_judge'), dict) else {}
        if aj.get('status') == 'done':
            skipped[name] = 'already judged'
            continue
        if open_task(root, name):
            skipped[name] = 'already queued or running'
            continue
        eligible.append((_bulk_priority(info), name))

    eligible.sort()
    q = taskqueue.for_root(root)
    base_ms = int(time.time() * 1000)
    with _LOCK:
        for idx, (prio, name) in enumerate(eligible):
            try:
                if open_task(root, name):
                    skipped[name] = 'already queued or running'
                    continue
                key = f'{LANE}:{name}:{base_ms + idx}'
                tid, created = q.enqueue_once(
                    LANE, key, set_name=name, unit=None,
                    args={'force': False, 'from_3d': False},
                    priority=prio, max_attempts=MAX_ATTEMPTS,
                )
                if created:
                    queued.append({'set': name, 'id': tid, 'priority': prio})
                else:
                    skipped[name] = 'already queued or running'
            except Exception as exc:  # noqa: BLE001
                failed[name] = f'{type(exc).__name__}: {exc}'
    if queued:
        catalog.invalidate()
    return {'ok': True, 'queued': queued, 'skipped': skipped, 'failed': failed}


def status(root: Path, info: dict | None) -> dict | None:
    """UI status for `item.aligned_judge` and card badges."""
    if not info:
        return None
    name = info['name']
    dec = info.get('decisions') or {}
    aj = dec.get('auto_judge') if isinstance(dec.get('auto_judge'), dict) else None
    pending_flag = bool(dec.get('auto_judge_pending'))
    task = open_task(root, name)
    if not task:
        recent = tasks_of(root, name, limit=1)
        last_task = recent[0] if recent else None
    else:
        last_task = task

    state = None
    if task:
        state = 'running' if task['state'] in taskqueue.ACTIVE else 'queued'
    elif aj and aj.get('status') == 'done':
        state = 'done'
    elif pending_flag and not dec.get('aligned_approval'):
        state = 'queued'
    elif last_task and last_task['state'] == 'failed':
        state = 'failed'

    flagged = list(aj.get('needs_manual_review') or []) if aj else []
    return {
        'state': state,
        'done': bool(aj and aj.get('status') == 'done'),
        'pending': state in ('queued', 'running'),
        'auto_judge_pending': pending_flag,
        'step': step_of(root, task) if task and task['state'] in taskqueue.ACTIVE else None,
        'task_id': task['id'] if task else (last_task['id'] if last_task else None),
        'error': last_task.get('error') if (state == 'failed' and last_task) else None,
        'at': aj.get('at') if aj else None,
        'model': aj.get('model') if aj else None,
        'needs_manual_review': flagged,
        'races': aj.get('races') if aj else None,
        'applied_races': aj.get('applied_races') if aj else [],
    }
