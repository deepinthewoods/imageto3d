"""The `label_review` task lane of the v2 preview app (user request 2026-11-27): the 3D dialog's **Queue label review** button.

One task = the whole label review of one set (tools/tripo_pipeline/label_review/full_pass.py: prepare -> Sonnet judges -> apply, for
every race at the LOD the app has selected). The lane shares the queue, the attempts, the detached wrapper (run_task.py) and the adopt /
orphan / kill machinery of the layer builds (orchestrator.py), so a running review survives an app restart; besides that:

  * ONE review at a time (LIMIT; its prepare steps start Blender renders), outside the layer pool; nothing starts while the mode is `pause`;
  * a task is queued only for an UNAPPROVED set in the 3D stage (`blocked_reason`) with no review queued or running for it, and it is
    checked again right before it starts (trashed / approved / gone since -> failed with the reason, never started). The trash cancels a
    queued review like every queued task of the set and refuses while one runs (set_trash.py);
  * no automatic retry (max_attempts 1: the judges cost money). Retry in the Queue tab runs the SAME key again with `--resume`:
    prepared folders and the decisions already written are kept, applied steps are skipped;
  * the task never approves, rejects or changes a LOD pick: full_pass.py only writes label edits through POST /api/v2/label_edits of
    this server (`app_url`), with the user's own edits winning.

Key: `label_review:<set>:<time>` (a new one per click, so a finished review never blocks the next). `args` = {judges, judge_model} and, for
a review of some units only ("Re-review changed LODs", user 2026-11-29), `units` = [{race, module, lod}] (full_pass.py --units).
Which units' selected LOD differs from the LOD their last review covered: `lod_mismatch` (item.label_review.lod_mismatch, the card badge).
The task's last stdout line is full_pass.py's verdict {"status": "ok" | "failed", "error", "summary", "totals"}.
Status for the 3D dialog: `status(root, info)` (item.label_review); the summary: GET /api/v2/label_review?id=set:<S>.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import set_trash  # noqa: E402
import settings as app_settings  # noqa: E402
import taskqueue  # noqa: E402

LANE = 'label_review'
LIMIT = 1
MAX_ATTEMPTS = 1
JUDGE_MODEL = 'sonnet'
REPO = HERE.parents[2]
FULL_PASS = REPO / 'tools' / 'tripo_pipeline' / 'label_review' / 'full_pass.py'
SUMMARY = 'label_review_run.json'
LODS_FILE = 'label_review_lods.json'     # written by full_pass.py: the LOD each unit was last reviewed at (a run's summary only covers its own units)
REVIEWED_MODULES = ('body_armor', 'outfit', 'right_gauntlet_boot')      # what full_pass.py reviews
DEFAULT_APP = 'http://127.0.0.1:8765'
TASK_ENV = {'PYTHONUTF8': '1'}
EXTERNAL_FRESH_S = 180.0         # a command-line pass counts as running while its summary was updated this recently
NAME = serve.NAME
_LOCK = threading.Lock()


def out_dir(root, set_name: str) -> Path:
    return Path(root) / '.codex_jobs' / 'label_review' / set_name


def read_summary(root, set_name: str) -> dict | None:
    try:
        data = json.loads((out_dir(root, set_name) / SUMMARY).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def reviewed_lods(root, set_name: str) -> dict | None:
    """What the set's label reviews covered, or None when there was none: {"units": {"race/module": lod | None}, "modules": {module, ...}}.
    A LOD of None = unknown (an older record without LOD information): never a mismatch. Source: label_review_lods.json (cumulative over
    the runs, also the units-only ones), else the summary of an older run (its applied / skipped body and gloves units)."""
    folder = out_dir(root, set_name)
    try:
        data = json.loads((folder / LODS_FILE).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and isinstance(data.get('units'), dict):
        units = {k: (v.get('lod') if isinstance(v, dict) and isinstance(v.get('lod'), str) and v.get('lod') else None)
                 for k, v in data['units'].items() if isinstance(k, str)}
        modules = {m for m in data.get('modules') or [] if isinstance(m, str)} | {k.split('/', 1)[1] for k in units if '/' in k}
        return {'units': units, 'modules': modules}
    summary = read_summary(root, set_name)
    if not summary or not isinstance(summary.get('units'), dict):
        return None
    units: dict = {}
    modules: set = set()
    for rec in summary['units'].values():
        if not isinstance(rec, dict) or rec.get('step') not in ('body', 'gloves') or not rec.get('race') or not rec.get('module'):
            continue
        modules.add(rec['module'])
        if (rec.get('applied') or {}).get('posted') or rec.get('skipped'):
            units[f"{rec['race']}/{rec['module']}"] = rec['lod'] if isinstance(rec.get('lod'), str) and rec.get('lod') else None
    return {'units': units, 'modules': modules} if modules else None


def lod_mismatch(root, info: dict | None) -> list[dict]:
    """The reduced units whose selected LOD is not the one their last review covered (user 2026-11-29): [{race, module, reviewed_lod,
    selected_lod}], by race and module. `reviewed_lod` None = the review ran on that module but this unit was not part of it (e.g. it
    was reduced later, or failed). A unit of a module the review never ran on, or one whose reviewed LOD is unknown, is not listed."""
    if not info:
        return []
    covered = reviewed_lods(root, info['name'])
    if not covered:
        return []
    out = []
    for u in info.get('units') or []:
        if u.get('status') != 'reduced' or not u.get('lod') or u.get('module') not in covered['modules']:
            continue
        key = f"{u['race']}/{u['module']}"
        if key in covered['units'] and covered['units'][key] is None:
            continue                                            # the LOD it was reviewed at is unknown: no claim either way
        reviewed = covered['units'].get(key)
        if reviewed != u['lod']:
            out.append({'race': u['race'], 'module': u['module'], 'reviewed_lod': reviewed, 'selected_lod': u['lod']})
    return sorted(out, key=lambda m: (m['race'], m['module']))


def tasks_of(root, set_name: str, state=None, limit: int = 20) -> list[dict]:
    """The set's label review tasks, newest first ([] when the queue cannot be read: it is a derived cache)."""
    try:
        return taskqueue.for_root(root).tasks(state=state, lane=LANE, set_name=set_name, limit=limit)
    except Exception:  # noqa: BLE001
        return []


def open_task(root, set_name: str) -> dict | None:
    rows = tasks_of(root, set_name, taskqueue.OPEN, 1)
    return rows[0] if rows else None


def blocked_reason(info: dict | None) -> str | None:
    """Why the set (a catalog derivation) cannot be label-reviewed, or None: only an unapproved set in the 3D stage with a reduced unit."""
    if not info:
        return 'the set does not exist (or is in the trash)'
    if info.get('derive_error') or info.get('decisions_error'):
        return 'the set cannot be read: ' + str(info.get('derive_error') or info.get('decisions_error'))[:200]
    if info.get('recovering'):
        return 'an interrupted change of the set is being recovered'
    if info.get('stage') != '3d':
        return f"only for a set in the 3D stage (this one is in {info.get('stage')})"
    if info.get('locked'):
        return 'the set is approved: its label edits are locked (use Back to 3D first)'
    if not any(u.get('status') == 'reduced' for u in info.get('units') or []):
        return 'no reduced unit to review'
    return None


def wanted(root, task: dict) -> tuple[bool, str | None]:
    """(may run, why not) of a label review task NOW: its set is not in the trash and is still an unapproved set in the 3D stage."""
    import catalog
    set_name = task.get('set_name')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return False, 'the task names no set'
    if set_trash.is_trashed(root, set_name):
        return False, f'{set_name} is in the trash'
    try:
        info = catalog.derive_one(Path(root), set_name)
    except Exception as exc:  # noqa: BLE001  (an unreadable set is never reviewed)
        return False, f'the set cannot be read ({type(exc).__name__}: {exc})'
    reason = blocked_reason(info)
    return reason is None, reason


def enqueue(root, data: dict) -> dict:
    """POST /api/v2/queue {op: "label_review", set: "<S>" | id: "set:<S>", units?: [{race, module, lod}]}: queue the label review of the
    set, or of just `units` at the LODs selected now (user 2026-11-29, "Re-review changed LODs"; `lod` = what the user saw: a unit whose
    LOD changed meanwhile is refused). ValueError (400) with the reason when it is not reviewable or one is already queued / running."""
    import catalog
    raw = data.get('set') if isinstance(data.get('set'), str) else data.get('id')
    set_name = raw[4:] if isinstance(raw, str) and raw.startswith('set:') else raw
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set (a set name, or id "set:<name>") is required')
    set_trash.refuse_trashed(root, set_name, 'reviewing its labels')
    with _LOCK:
        info = catalog.derive_one(Path(root), set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        reason = blocked_reason(info)
        if reason:
            raise ValueError(f'Label review not queued: {reason}')
        units = _requested_units(info, data.get('units'))
        busy = open_task(root, set_name)
        if busy:
            raise ValueError(f'Label review not queued: one is already {"queued" if busy["state"] == "queued" else "running"} for this set '
                             f'(task {busy["id"]})')
        external = external_run(root, set_name)
        if external:
            raise ValueError(f'Label review not queued: {external}')
        key = f'{LANE}:{set_name}:{time.strftime("%Y%m%dT%H%M%S")}'
        args = {'judges': int(app_settings.load(root)['label_review_judges']), 'judge_model': JUDGE_MODEL}
        if data.get('use_claude') is False:
            args['use_claude'] = False
        if data.get('clean_hems') is True:
            args['clean_hems'] = True
        away_only = bool(data.get('away_only'))
        if away_only:
            args['away_only'] = True
        if units:
            args['units'] = units
        task_id = taskqueue.for_root(root).enqueue(LANE, key, set_name, None, args, priority=10 if away_only else 5, max_attempts=MAX_ATTEMPTS)
    catalog.invalidate()
    return {'ok': True, 'id': task_id, 'key': key, 'state': 'queued', 'label_review': status(root, info)}


def _requested_units(info: dict, raw) -> list[dict] | None:
    """The `units` of the op checked against the set now: [{race, module, lod}] (lod = the selected one), None for the whole set."""
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise ValueError('units must be a non-empty list of {race, module, lod}')
    now = {(u['race'], u['module']): u for u in info.get('units') or []}
    out: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get('race'), str) or not isinstance(entry.get('module'), str):
            raise ValueError('each unit needs a race and a module')
        key = (entry['race'], entry['module'])
        unit = now.get(key)
        if not unit or unit.get('status') != 'reduced' or not unit.get('lod'):
            raise ValueError(f'Label review not queued: {entry["race"]} {entry["module"]} is not a reduced unit of this set')
        if entry['module'] not in REVIEWED_MODULES:
            raise ValueError(f'Label review not queued: {entry["module"]} is not reviewed')
        if entry.get('lod') not in (None, unit['lod']):
            raise ValueError(f'Label review not queued: the LOD of {entry["race"]} {entry["module"]} is {unit["lod"]} now, not {entry["lod"]}: reload')
        if any(o['race'] == key[0] and o['module'] == key[1] for o in out):
            continue
        out.append({'race': key[0], 'module': key[1], 'lod': unit['lod']})
    return out


def external_run(root, set_name: str, now: float | None = None) -> str | None:
    """A pass started from the command line (no task of this lane) that still writes its summary: the reason to wait, else None."""
    summary = read_summary(root, set_name)
    if not summary or summary.get('status') != 'running':
        return None
    try:
        age = (time.time() if now is None else now) - (out_dir(root, set_name) / SUMMARY).stat().st_mtime
    except OSError:
        return None
    if age > EXTERNAL_FRESH_S or str(summary.get('run_id') or '').startswith(f'{LANE}:'):
        return None
    return f'a label review pass of this set is running from the command line ({summary.get("step") or "working"})'


def task_argv(root, task: dict, app_url: str | None = None) -> list[str]:
    """The command of a label review task: full_pass.py for its set against THIS server. `--resume --run-id <key>`: a first attempt of the key
    starts fresh (no earlier run carries that id), a Retry continues it."""
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    try:
        judges = int(args.get('judges') or 0) or int(app_settings.load(root)['label_review_judges'])
    except (TypeError, ValueError, KeyError):
        judges = 4
    argv = [sys.executable, '-X', 'utf8', str(FULL_PASS), str(task['set_name']), '--app', app_url or DEFAULT_APP, '--judges', str(judges),
            '--judge-model', str(args.get('judge_model') or JUDGE_MODEL), '--engine', 'v2', '--run-id', str(task['key']), '--resume']
    if args.get('use_claude') is False:
        argv.append('--no-claude')
    if args.get('clean_hems') is True:
        argv.append('--clean-hems')
    units = [u for u in args.get('units') or [] if isinstance(u, dict) and u.get('race') and u.get('module')]
    if units:                                  # a review of some units only: full_pass.py --units race/module:lod,...
        argv += ['--units', ','.join(f"{u['race']}/{u['module']}" + (f":{u['lod']}" if u.get('lod') else '') for u in units)]
    else:
        argv.append('--auto-lod')              # Stage 1 (2026-12-16): pick 0p4c vs 0p2c based on yellow detail
    argv.append('--yellow-stage')              # Stage 2 (2026-12-16): dedicated yellow refinement (Neon Medium, independent of Claude)
    return argv


def step_of(root, task: dict) -> str | None:
    """What the running task is doing ("preparing 3/11 (body: orc_male)", "judging 2/8", "applying", "pads: judging 1/2"), from its summary."""
    summary = read_summary(root, str(task.get('set_name')))
    if not summary or summary.get('run_id') != task.get('key'):
        return None
    step = summary.get('step')
    return str(step)[:120] if isinstance(step, str) and step else None


def summary_url(set_name: str) -> str:
    return '/api/v2/label_review?id=' + quote(f'set:{set_name}', safe=':')


def status(root, info: dict, now: float | None = None) -> dict:
    """`item.label_review` of a set: {state: null | queued | running | done | failed | cancelled, task, key, step, started, finished, error,
    totals, summary (URL, when a summary file exists), can_queue, blocked (why the button is disabled)}. `state` is the newest task of the
    lane; without one, a finished summary of a command-line pass is shown (`source: "cli"`)."""
    now = time.time() if now is None else now
    set_name = info['name']
    rows = tasks_of(root, set_name, limit=1)
    task = rows[0] if rows else None
    summary = read_summary(root, set_name)
    out = {'state': None, 'task': None, 'key': None, 'step': None, 'started': None, 'finished': None, 'error': None, 'totals': None,
           'summary': summary_url(set_name) if summary else None, 'source': None}
    mine = bool(task and summary and summary.get('run_id') == task['key'])
    if task:
        shown = {'starting': 'running', 'orphan': 'running'}.get(task['state'], task['state'])
        out.update({'state': shown, 'task': task['id'], 'key': task['key'], 'started': task.get('started'), 'finished': task.get('finished'),
                    'error': str(task['error'])[-400:] if task.get('error') and shown in ('failed', 'running') else None, 'source': 'queue'})
        if mine:
            out['step'] = summary.get('step') if shown == 'running' else None
            out['totals'] = summary.get('totals') or None
    elif summary and summary.get('status') in ('done', 'failed'):
        failures = summary.get('failures') if isinstance(summary.get('failures'), list) else []
        out.update({'state': summary['status'], 'finished': _unix(summary.get('finished')), 'totals': summary.get('totals') or None,
                    'error': '; '.join(map(str, failures[:3]))[:400] or None, 'source': 'cli'})
    blocked = blocked_reason(info)
    if not blocked and task and task['state'] in taskqueue.OPEN:
        blocked = 'a label review is queued for this set' if task['state'] == 'queued' else \
            f'a label review is running for this set ({out["step"] or "starting"})'
    if not blocked:
        blocked = external_run(root, set_name, now)
    out['blocked'] = blocked
    out['can_queue'] = blocked is None
    # (user 2026-11-29) units whose LOD changed since their review: "Re-review changed LODs". The dialog recomputes the list from
    # `reviewed_lods` ({"race/module": LOD | null = unknown}) + `reviewed_modules` when the user picks another LOD (no reload needed).
    out['lod_mismatch'] = lod_mismatch(root, info)
    covered = reviewed_lods(root, set_name)
    out['reviewed_lods'] = covered['units'] if covered else {}
    out['reviewed_modules'] = sorted(covered['modules']) if covered else []
    return out


def _unix(iso) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return None


def view(root, item_id: object) -> dict:
    """GET /api/v2/label_review?id=set:<S>: the lane status of the set and its summary file (label_review_run.json) as it is."""
    import catalog
    set_name = item_id[4:] if isinstance(item_id, str) and item_id.startswith('set:') else None
    if not set_name or not NAME.fullmatch(set_name):
        raise ValueError('id must be set:<name>')
    info = catalog.derive_one(Path(root), set_name)
    if not info and read_summary(root, set_name) is None:
        raise catalog.NotFound(f'Unknown set {set_name}')
    return {'ok': True, 'set': set_name, 'label_review': status(root, info) if info else None, 'summary': read_summary(root, set_name)}
