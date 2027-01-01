"""Pipeline progress of the v2 preview app (DESIGN_PHASE4.md sections E, F and H). Read-only: nothing here writes a file.

    task_index(root)          the view runner's `.codex_jobs/_batch/tasks/*.json` + `status/*.json`. Cached by the two directories' mtimes
                              (the runner, the supervisor and v2's Retry replace files atomically, so every change moves a directory mtime;
                              a full rescan still happens every REFRESH_S) and per file by (mtime, size): a warm call is two stat calls.
    Facts(root, races, set_of) one snapshot for a whole catalog derivation: task index, supervisor holds, convert-list patterns,
                              `convert_locks/*.fails` counts and live job locks.
    unit_progress(...)        `progress` of one unit: views_done / views_total / views_state, fronts_state, held_reason / held_kind,
                              convert_with / convert_with_blocked / view_actions / views_omitted (view_choices: what the user may do with the
                              module's views in the Approved modal, user request 2026-11-28),
                              converting_step, colab_state / colab_step (the module's `colab_state.json`: `colab: queued` ... shown without a module lock),
                              error (DESIGN_PHASE4.md H "Approved tab progress").
    views_section / conversions_section / holds_section / status_summary / problems    GET /api/v2/queue and /api/v2/state.

Task names (tools/view_batch.py): `views--<job prefix>--<race>--<module>[-<suffix>]` (the prefix is the job folder's set id, e.g. `S`,
`S_dwarf_male`, `S_gnome`) and `fronts--<set>--<race>[-<suffix>]`; a status file absent = `pending`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
if str(HERE.parents[1] / 'tripo_pipeline') not in sys.path:
    sys.path.insert(0, str(HERE.parents[1] / 'tripo_pipeline'))
import convert_list  # noqa: E402
import views_omitted  # noqa: E402  (tools/tripo_pipeline/views_omitted.py: the rules of three- / two-view modules)

try:
    import psutil  # noqa: E402
except ImportError:      # pid checks fall back to "unknown = not alive"
    psutil = None

VIEWS = ('front', 'front_three_quarter', 'back', 'back_three_quarter')
REFRESH_S = 5.0                   # a full rescan of the task folders at least this often, whatever the directory mtimes say
LOG_TAIL_BYTES = 1500
EVENTS_TAIL = 20
CONVERT_MAX_TRIES = convert_list.MAX_TRIES    # = tools/convert_queue.py MAX_TRIES: a job with this many .fails is no longer taken (a test compares)
MONSTERS_ENV = 'IMAGETO3D_MONSTERS'          # = tools/view_batch.py MONSTERS_ENV: the monster pipeline root of `"launcher": "monsters"` tasks
_LOCK = threading.Lock()
_INDEX: dict[str, dict] = {}
_FILES: dict[tuple, tuple] = {}   # (kind, path) -> (signature, parsed) for small json files read often


# ------------------------------------------------------------------------------------------------------------------- helpers

def batch(root) -> Path:
    return Path(root) / '.codex_jobs' / '_batch'


def _mtime(path: Path) -> int | None:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def _json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


def _cached_json(kind: str, path: Path):
    """A small json file, re-read only when its (mtime, size) changed."""
    try:
        st = os.stat(path)
    except OSError:
        _FILES.pop((kind, str(path)), None)
        return None
    sig = (st.st_mtime_ns, st.st_size)
    hit = _FILES.get((kind, str(path)))
    if hit and hit[0] == sig:
        return hit[1]
    value = _json(path)
    _FILES[(kind, str(path))] = (sig, value)
    return value


def tail_text(path: Path, size: int = LOG_TAIL_BYTES) -> str:
    try:
        with open(path, 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - size))
            return handle.read().decode('utf-8', 'replace').lstrip()
    except OSError:
        return ''


def tail_lines(path: Path, n: int = EVENTS_TAIL) -> list[str]:
    return [line for line in tail_text(path, 16384).splitlines() if line.strip()][-n:]


def pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0 or psutil is None:
        return False
    try:
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def lock_holder(path: Path) -> int | None:
    """The live pid written in a convert lock file (tools/tripo_pipeline/convert_job.py `claim_module`), else None."""
    try:
        pid = int(Path(path).read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def iso_age(text, now: float) -> float | None:
    """Seconds since an ISO local timestamp (the runner's `started`)."""
    from datetime import datetime
    try:
        return round(now - datetime.fromisoformat(str(text)).timestamp(), 1)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ---------------------------------------------------------------------------------------------------------------- task index

def parse_name(name: str) -> dict:
    """{kind, prefix, race, module, suffix} of a task name (module None for a fronts task; unknown shapes keep only `kind`)."""
    parts = name.split('--')
    entry = {'kind': parts[0], 'prefix': None, 'race': None, 'module': None, 'suffix': ''}
    if parts[0] == 'views' and len(parts) == 4:
        module, _, suffix = parts[3].partition('-')
        entry.update(prefix=parts[1], race=parts[2], module=module, suffix=suffix)
    elif parts[0] == 'fronts' and len(parts) == 3:
        race, _, suffix = parts[2].partition('-')
        entry.update(prefix=parts[1], race=race, suffix=suffix)
    return entry


def _scan(folder: Path) -> dict[str, tuple]:
    """{name without .json: (mtime_ns, size)} of the `*.json` files of a folder (one directory listing; DirEntry.stat is free on Windows)."""
    out = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.endswith('.json'):
                    try:
                        if entry.is_file():
                            st = entry.stat()
                            out[entry.name[:-5]] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        continue
    except OSError:
        pass
    return out


def _status_of(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    jobs = raw.get('jobs') if isinstance(raw.get('jobs'), list) else []
    last = jobs[-1] if jobs and isinstance(jobs[-1], dict) else {}
    attempts = raw.get('attempts')
    return {'state': raw.get('state') if isinstance(raw.get('state'), str) else 'pending',
            'attempts': attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else 0,
            'jobs': len(jobs), 'job': last.get('job'), 'started': last.get('started'), 'exit': last.get('exit')}


def task_index(root) -> dict:
    """{'tasks': {name: parse_name + {mtime}}, 'status': {name: _status_of}} of `.codex_jobs/_batch` (only names with a task file)."""
    tasks_dir, status_dir = batch(root) / 'tasks', batch(root) / 'status'
    key = str(Path(root))
    with _LOCK:
        stamp = (_mtime(tasks_dir), _mtime(status_dir))
        cached = _INDEX.get(key)
        if cached and cached['stamp'] == stamp and time.monotonic() - cached['scanned'] < REFRESH_S:
            return cached['view']
        old_tasks = cached['task_sigs'] if cached else {}
        old_status = cached['status_files'] if cached else {}
        task_sigs = _scan(tasks_dir)
        old_view = cached['view']['tasks'] if cached else {}
        tasks = {name: old_view[name] if old_tasks.get(name) == sig and name in old_view else parse_name(name) | {'mtime': sig[0]}
                 for name, sig in task_sigs.items()}
        status_files, statuses = {}, {}
        for name, sig in _scan(status_dir).items():
            if name not in task_sigs:
                continue
            prev = old_status.get(name)
            parsed = prev[1] if prev and prev[0] == sig else _status_of(_json(status_dir / f'{name}.json'))
            status_files[name] = (sig, parsed)
            statuses[name] = parsed
        view = {'tasks': tasks, 'status': statuses}
        _INDEX[key] = {'stamp': stamp, 'scanned': time.monotonic(), 'task_sigs': task_sigs, 'status_files': status_files, 'view': view}
        return view


def _task_raw(root, name: str) -> dict:
    raw = _cached_json('task', batch(root) / 'tasks' / f'{name}.json')
    return raw if isinstance(raw, dict) else {}


def _output_paths(root, name: str) -> list[PurePosixPath]:
    outputs = _task_raw(root, name).get('outputs')
    return [PurePosixPath(str(o).replace('\\', '/')) for o in outputs if isinstance(o, str)] if isinstance(outputs, list) else []


def task_outputs(root, name: str) -> list[str]:
    """The view names (file stems) a task writes, from its `outputs` (Linux or Windows paths alike); cached by the file's (mtime, size)."""
    return [p.stem for p in _output_paths(root, name)]


def task_output_jobs(root, name: str) -> set[str]:
    """The job folders a views task writes into: `<...>/<job>/<race>/<module>/<view>.png` of its outputs (phase 4 review F19)."""
    return {p.parts[-4] for p in _output_paths(root, name) if len(p.parts) >= 4 and '--' in p.parts[-4]}


def monsters_root(root) -> Path:
    """`characters/monsters/aaa` beside the project (`$IMAGETO3D_MONSTERS` overrides), as tools/view_batch.py monsters_root."""
    override = os.environ.get(MONSTERS_ENV)
    return Path(override) if override else Path(root).parent / 'monsters' / 'aaa'


def launcher_root(root, name: str) -> Path:
    """The project whose `.codex_jobs/<job>/` holds a task's Codex jobs (tools/view_batch.py launcher_root): the monster pipeline for
    `"launcher": "monsters"`, this project otherwise."""
    return monsters_root(root) if _task_raw(root, name).get('launcher') == 'monsters' else Path(root)


def state_of(index: dict, name: str) -> dict:
    return index['status'].get(name) or {'state': 'pending', 'attempts': 0, 'jobs': 0, 'job': None, 'started': None, 'exit': None}


# --------------------------------------------------------------------------------------------------------------------- facts

def read_holds(root) -> dict:
    """supervisor_state.json `holds`: {key: {reasons, sig}} (key = a job folder name, a set id, or `<set>#gnome`)."""
    raw = _cached_json('supervisor_state', batch(root) / 'supervisor_state.json')
    holds = raw.get('holds') if isinstance(raw, dict) and isinstance(raw.get('holds'), dict) else {}
    return {k: v for k, v in holds.items() if isinstance(k, str) and isinstance(v, dict)}


def convert_locks(root) -> dict:
    """{'fails': {job: n > 0}, 'locks': {job: live holder pid}} of `.codex_jobs/_batch/convert_locks/`."""
    folder = batch(root) / 'convert_locks'
    fails, locks = {}, {}
    try:
        with os.scandir(folder) as entries:
            names = [e.name for e in entries]
    except OSError:
        names = []
    for name in names:
        if name.endswith('.fails'):
            raw = _cached_json('fails', folder / name)
            if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
                fails[name[:-6]] = raw
        elif name.endswith('.lock'):
            holder = lock_holder(folder / name)
            if holder:
                locks[name[:-5]] = holder
    return {'fails': fails, 'locks': locks}


def reason_scope(reason: str, races) -> list[tuple[str, str | None]]:
    """The units a hold reason names, as [(race, module | None)]: `race/module: ...`, `race: ...`, task names `...--race--module` in the text,
    or bare race names (`fronts task failed: dwarf_male, elf_female`). [] = the reason concerns every unit of what is held."""
    races = set(races)
    head = reason.split(':', 1)[0].strip()
    if '/' in head and ' ' not in head and head.split('/', 1)[0] in races:
        race, module = head.split('/', 1)
        return [(race, module)]
    if head in races:
        return [(head, None)]
    found = []
    for word in reason.replace(',', ' ').replace(';', ' ').split():
        parts = word.strip('()[]').split('--')
        if len(parts) == 4 and parts[2] in races:
            found.append((parts[2], parts[3].partition('-')[0]))
        elif len(parts) == 3 and parts[1] in races:
            found.append((parts[1], parts[2].partition('-')[0]))
        elif len(parts) == 1 and parts[0] in races:
            found.append((parts[0], None))
    return found


class Facts:
    """One snapshot of the pipeline files for a whole derivation (built once per catalog derivation; cheap when nothing changed)."""

    def __init__(self, root, races: list[str], set_of) -> None:
        self.root = Path(root)
        self.races = races
        self.index = task_index(root)
        self.views: dict[tuple, list[str]] = {}
        self.fronts: dict[tuple, list[str]] = {}
        for name, entry in self.index['tasks'].items():
            if entry['kind'] == 'views' and entry['module']:
                self.views.setdefault((set_of(entry['prefix']), entry['race'], entry['module']), []).append(name)
            elif entry['kind'] == 'fronts' and entry['race']:
                self.fronts.setdefault((set_of(entry['prefix']), entry['race']), []).append(name)
        self.holds = read_holds(root)
        self.set_holds: dict[str, list[tuple[str, list[str]]]] = {}
        for key, value in self.holds.items():
            if '--' not in key:
                base = key.split('#', 1)[0]
                self.set_holds.setdefault(set_of(base), []).append((key, [str(r) for r in value.get('reasons') or []]))
        self.patterns = convert_list.patterns(root)
        self.views_only = convert_list.read_views_only(root)       # "Approve (views only)" sets (user 2026-12-05): {set: record}
        locks = convert_locks(root)
        self.fails, self.job_locks = locks['fails'], locks['locks']
        self._status: dict[str, dict] = {}
        self._refusals: dict[tuple, str | None] = {}

    def list_status(self, prefix: str) -> dict:
        """convert_list.status of a job prefix against this derivation's patterns, computed once per prefix (every unit of a job asks; the
        list has thousands of lines). The record is shared: read it, never change it."""
        if prefix not in self._status:
            self._status[prefix] = convert_list.status(prefix, self.patterns)
        return self._status[prefix]

    def owner_refusal(self, job: dict) -> str | None:
        """convert_list.owner_refusal of a catalog job record, once per job for this derivation (it reads the namespace file each time)."""
        key = (job['name'], job.get('parent_set') or None)
        if key not in self._refusals:
            self._refusals[key] = convert_list.owner_refusal(self.root, job['name'], {'parent_set': job['parent_set']} if job.get('parent_set') else {},
                                                             self.patterns)
        return self._refusals[key]

    # ---------------------------------------------------------------------------------------------------- lookups
    def _newest(self, names: list[str], prefix: str | None) -> str | None:
        if not names:
            return None
        if prefix:
            own = [n for n in names if self.index['tasks'][n]['prefix'] == prefix]
            names = own or names
        return max(names, key=lambda n: (self.index['tasks'][n]['mtime'], n))

    def view_task(self, set_name: str, race: str, module: str, prefix: str | None, job_name: str | None = None) -> str | None:
        """The newest views task of the unit. With `job_name`, only a task whose outputs are in THAT job folder counts (review F19: another job of
        the set never lends its views), or a task without outputs of the same job prefix."""
        names = self.views.get((set_name, race, module), [])
        if job_name is None:
            return self._newest(names, prefix)
        own = [n for n in names if job_name in task_output_jobs(self.root, n)]
        if own:
            return self._newest(own, None)
        return self._newest([n for n in names if not _output_paths(self.root, n) and self.index['tasks'][n]['prefix'] == prefix], None)

    def fronts_task(self, set_name: str, race: str) -> str | None:
        return self._newest(self.fronts.get((set_name, race), []), None)

    def hold_reasons(self, set_name: str, job_name: str | None, race: str, module: str, claimed: bool) -> list[str]:
        """The supervisor hold reasons that concern this unit: job holds of its job (all reasons, or only the ones naming its race /
        module), and, for a unit not claimed yet, the set's gate-1 holds (`<set>` for the other races, `<set>#gnome` for gnomes)."""
        found: list[str] = []
        sources = []
        if job_name and job_name in self.holds:
            sources.append([str(r) for r in self.holds[job_name].get('reasons') or []])
        if not claimed:
            for key, reasons in self.set_holds.get(set_name, []):
                if key.endswith('#gnome') == race.startswith('gnome'):
                    sources.append(reasons)
        for reasons in sources:
            for reason in reasons:
                scope = reason_scope(reason, self.races)
                if not scope or any(r == race and m in (None, module) for r, m in scope):
                    found.append(reason)
        return found


# ------------------------------------------------------------------------------------------------------------- unit progress

# the module's `colab_state.json` states (tools/pixal3d_colab_pipeline/DESIGN.md) as the Approved tab / Queue tab words them; `downloaded` has no
# label: the module is an ordinary local one again (reducing / post-processing)
COLAB_LABELS = {
    'staged': 'colab: uploading inputs',
    'queued': 'colab: queued',
    'generating': 'colab: generating',
    'generated': 'colab: generated, waiting for download',
    'downloading': 'colab: downloading',
}
COLAB_DEFERRED = 'colab: generated, in Drive (download later)'     # `generated` while the Queue setting colab_downloads is off
COLAB_ERROR_CHARS = 120


def colab_label(state, downloads: bool = True) -> str | None:
    """The `colab_state.json` content of a module as its label (`colab: queued`, ... `colab: failed (<error>)`); None for `downloaded` or an
    unusable file (a missing / corrupt / partial file is no Colab module). `downloads` = the Queue setting `colab_downloads`: while it is off a
    `generated` module waits in Drive on purpose."""
    if not isinstance(state, dict) or not isinstance(state.get('state'), str) or not state['state']:
        return None
    name = state['state']
    if name == 'downloaded':
        return None
    if name == 'failed':
        error = ' '.join(str(state.get('error') or '').split())
        if len(error) > COLAB_ERROR_CHARS:
            error = error[:COLAB_ERROR_CHARS - 3] + '...'
        return f'colab: failed ({error})' if error else 'colab: failed'
    if name == 'generated' and not downloads:
        return COLAB_DEFERRED
    return COLAB_LABELS.get(name) or f'colab: {name[:40]}'


def colab_downloads(root) -> bool:
    """The Queue setting `colab_downloads` (the manager downloads finished Colab results only when it is on)."""
    import settings as app_settings
    return bool(app_settings.load(root).get('colab_downloads'))


def module_colab(root, model_set: str, job_id: str, race: str, module: str) -> dict | None:
    """{state, label} of a module that has a `colab_state.json` and is not `downloaded` yet, else None. A module whose processing stage runs
    on Colab CPU runtimes (`colab_reduce.json`, tools/pixal3d_colab_pipeline/REDUCE.md) gets its label from that file the same way."""
    folder = Path(root) / 'models' / model_set / job_id / race / module
    state = _json(folder / 'colab_state.json')
    label = colab_label(state, colab_downloads(root) if isinstance(state, dict) and state.get('state') == 'generated' else True)
    if label:
        return {'state': state['state'], 'label': label}
    reduce = _json(folder / 'colab_reduce.json')
    label = reduce_label(reduce, colab_downloads(root) if isinstance(reduce, dict) and reduce.get('state') == 'processed' else True)
    return {'state': reduce['state'], 'label': label} if label else None


# `colab_reduce.json` states as labels; `downloaded` has none (the module is local again: convert_job finishes it)
REDUCE_LABELS = {
    'staged': 'colab cpu: waiting to upload',
    'uploading': 'colab cpu: uploading',
    'queued': 'colab cpu: queued',
    'processing': 'colab cpu: processing',
    'processed': 'colab cpu: processed, waiting for download',
    'downloading': 'colab cpu: downloading',
}


def reduce_label(state, downloads: bool = True) -> str | None:
    if not isinstance(state, dict) or not isinstance(state.get('state'), str) or not state['state'] or state['state'] == 'downloaded':
        return None
    name = state['state']
    if name == 'failed':
        error = ' '.join(str(state.get('error') or '').split())
        if len(error) > COLAB_ERROR_CHARS:
            error = error[:COLAB_ERROR_CHARS - 3] + '...'
        return f'colab cpu: failed ({error})' if error else 'colab cpu: failed'
    if name == 'processed' and not downloads:
        return 'colab cpu: processed, in Drive (download later)'
    return REDUCE_LABELS.get(name) or f'colab cpu: {name[:40]}'


def module_step(root, model_set: str, job_id: str, race: str, module: str) -> str:
    """What a module being converted is doing now, from its files (convert_job.py writes module_conversion only at the end)."""
    folder = Path(root) / 'models' / model_set / job_id / race / module
    colab = module_colab(root, model_set, job_id, race, module)
    if colab:                                # waiting for / on Colab: the local files below are not the module's state
        return colab['label']
    if (folder / 'reduced' / 'manifest.json').exists():
        return 'post-processing (split / align / winding)'
    if (folder / 'reduced').is_dir():
        return 'reducing'
    submission = _json(folder / 'studio_submission.json')
    if not isinstance(submission, dict):
        return 'submitting'
    backend = str(submission.get('backend') or 'tripo')
    stage = submission.get('stage') or submission.get('status')
    if backend == 'pixal3d' and stage == 'submitted':
        stage = 'generating'                 # the submit only staged the inputs; the local GPU generation runs at collect
    return f'{backend}: {stage}' if stage else backend


def empty_progress(error: str | None = None) -> dict:
    return {'views_done': None, 'views_total': None, 'views_state': None, 'views_task': None, 'views_attempts': None,
            'fronts_state': None, 'fronts_task': None, 'held_reason': None, 'held_kind': None, 'held_detail': None,
            'converting_step': None, 'converting_pid': None, 'convert_fails': None, 'colab_state': None, 'colab_step': None, 'error': error,
            'convert_with': None, 'convert_with_blocked': None, 'view_actions': None, 'views_blocked': None, 'views_omitted': None,
            'views_only': False}


# ------------------------------------------------------------------------------------------------------------- view choices
# What the USER may do with a module's views in the Approved modal (user request 2026-11-28; actions.py ops convert_with_views, view_exclude,
# view_regenerate). The supported view sets are the ones of tools/tripo_pipeline/views_omitted.py and are not widened here.

VIEW_STAGES = ('processing_views', 'multiview_ready')          # the stages whose units carry view choices
TASK_BUSY = ('launching', 'running')                           # a Codex image job of the module is starting or running
STAGED_REASON = ('the job is already staged for conversion (multiview_ready): its views and views_omitted.json are frozen in the job record, '
                 'so they cannot change any more')
BUSY_REASON = 'a Codex image job is generating views for this module right now; try again when it has finished'


def omission_for(present) -> tuple[list[str] | None, str | None]:
    """(omitted views, None) when the views `present` are a set a module can be converted from: all four ([]), three (one non-front view
    missing) or two (front + back, both three-quarter views missing); else (None, why not). The rules of views_omitted.parse."""
    present = set(present) & set(VIEWS)
    if 'front' not in present:
        return None, 'front.png is missing: the front view is always required'
    missing = [v for v in VIEWS if v not in present]
    if len(missing) <= 1 or sorted(missing) == sorted(views_omitted.TWO_VIEW_OMITTED):
        return missing, None
    have = ', '.join(v for v in VIEWS if v in present)
    return None, (f'only {have} would be left: a module is converted from all four views, from three (one non-front view missing) or from '
                  f'two (front + back); {" and ".join(missing)} would be missing')


def marker_omitted(module_dir) -> tuple[list[str], str | None]:
    """(omitted views of the module's views_omitted.json, None), ([], None) without a marker, ([], error) for an invalid one."""
    try:
        return views_omitted.omitted_views(module_dir), None
    except (ValueError, OSError) as exc:
        return [], str(exc)


def view_choices(stage: str | None, present, task_state: str | None, has_task: bool, queue_views, omitted: list[str],
                 converting: str | None = None) -> dict:
    """The view choices of one module: {convert_with: {views, omitted} | None, convert_with_blocked: reason | None,
    view_actions: {view: {exclude: {views, omitted} | None, exclude_blocked, regenerate: bool, regenerate_blocked}},
    views_blocked: the reason that blocks every choice of the module (converting, staged, a Codex job in flight) | None}.
    `present` = the view PNGs in the module folder, `task_state` / `has_task` / `queue_views` = the module's views task (its state, whether
    it exists, the views it writes when its descriptor carries a prompt a new Codex job can be started from, else none), `omitted` = the
    views its views_omitted.json already names, `converting` = why the module's conversion has started (None = it has not). Pure: actions.py calls it again on fresh
    facts under its locks, so the buttons and the server never disagree on the rules."""
    present = [v for v in VIEWS if v in set(present)]
    common = converting or (STAGED_REASON if stage == 'multiview_ready' else None) or (BUSY_REASON if task_state in TASK_BUSY else None)
    out = {'convert_with': None, 'convert_with_blocked': None, 'view_actions': {}, 'views_blocked': common}
    missing, why = omission_for(present)
    if len(present) < len(VIEWS) and not (missing is not None and sorted(missing) == sorted(omitted)):
        if missing is None:
            out['convert_with_blocked'] = why
        elif common:
            out['convert_with_blocked'] = common
        else:
            out['convert_with'] = {'views': present, 'omitted': missing}
    for view in present:
        entry = {'exclude': None, 'exclude_blocked': None, 'regenerate': False, 'regenerate_blocked': None}
        if view == 'front':
            entry['exclude_blocked'] = 'the front view is always required'
        else:
            rest = [v for v in present if v != view]
            gone, reason = omission_for(rest)
            if gone is None:
                entry['exclude_blocked'] = f'without {view} {reason}'
            elif common:
                entry['exclude_blocked'] = common
            else:
                entry['exclude'] = {'views': rest, 'omitted': gone}
        if common:
            entry['regenerate_blocked'] = common
        elif not has_task:
            entry['regenerate_blocked'] = 'this module has no views task a new Codex job could be started from'
        elif view not in set(queue_views or ()):
            entry['regenerate_blocked'] = 'the views task of this module cannot generate this view (it has no prompt, or does not write it)'
        else:
            entry['regenerate'] = True
        out['view_actions'][view] = entry
    return out


def submission_reason(root, model_set, job_id, race: str, module: str) -> str | None:
    """Why the module's conversion counts as started (a submission record or reduced output under models/), else None."""
    if not model_set or not job_id:
        return None
    folder = Path(root) / 'models' / str(model_set) / str(job_id) / race / module
    for name in ('studio_submission.json', 'colab_state.json', 'reduced'):
        if (folder / name).exists():
            return f'the conversion of this module has already started (models/{model_set}/{job_id}/{race}/{module}/{name} exists)'
    return None


VIEW_FAILURE_CHARS = 220


def view_failure(root, st: dict) -> tuple[str | None, str | None]:
    """Why a views task failed (user 2026-11-28: show it in the Approved modal): (short reason, longer detail). From the status
    `error` view_batch.py records for invalid outputs, else the Codex job report of the last attempt (result.md: its opening line is the
    verdict, the bullets the attempts and checks), else the last line of its log (e.g. a codex CLI error)."""
    jobs = st.get('jobs')
    last = jobs[-1] if isinstance(jobs, list) and jobs else None
    job = (last.get('job') if isinstance(last, dict) else last) if last else st.get('job')
    lines = []
    if isinstance(job, str) and job and '/' not in job and '\\' not in job:
        folder = Path(root) / '.codex_jobs' / job
        for name in ('result.md', 'log.txt'):
            try:
                text = (folder / name).read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            got = [' '.join(x.split()) for x in text.splitlines() if x.strip()]
            if name == 'log.txt':
                got = got[-2:]
            if got:
                lines = got
                break
    err = ' '.join(str(st.get('error') or '').split())
    reason = err or (lines[0] if lines else None)
    detail = '\n'.join(([err] if err else []) + lines[:6]) or None
    if reason and len(reason) > VIEW_FAILURE_CHARS:
        reason = reason[:VIEW_FAILURE_CHARS - 3] + '...'
    return reason, detail


def unit_progress(root, set_name: str, unit: dict, job: dict | None, facts: Facts) -> dict:
    """`progress` of one unit (DESIGN_PHASE4.md H): views x/n from the view task, the hold that keeps it, the conversion step, the error.
    `job` = the catalog job record that gives the unit its status (None when no job carries it yet)."""
    race, module, status = unit['race'], unit['module'], unit['status']
    out = empty_progress(unit.get('error'))
    if status == 'dropped':
        return out
    out['views_only'] = set_name in facts.views_only
    images = set((job or {}).get('views', {}).get((race, module), {}) or {}) & set(VIEWS)
    prefix = job['name'].split('--')[0] if job else None
    if job is None and status not in ('reduced', 'pin_missing'):
        out.update(views_done=0, views_total=len(VIEWS))
        name = facts.fronts_task(set_name, race)
        if name:
            st = state_of(facts.index, name)
            out.update(fronts_state=st['state'], fronts_task=name)
            if st['state'] == 'failed' and not out['error']:
                out['error'] = f'fronts task failed: {name}'
    elif job is not None and job['stage'] == 'processing_views' and status not in ('reduced', 'pin_missing'):
        name = facts.view_task(set_name, race, module, prefix, job['name'])
        state, outputs = None, set()
        if name:
            st = state_of(facts.index, name)
            state = st['state']
            outputs = set(task_outputs(root, name)) & set(VIEWS)
            out.update(views_state=state, views_task=name, views_attempts=st['attempts'])
            if state == 'failed' and not out['error']:
                reason, detail = view_failure(root, st)
                out['error'] = f'views task failed after {st["attempts"]} attempt(s)' + (f': {reason}' if reason else f': {name}')
                out['views_failure'] = detail or reason
        # the views the module ends with: the task's outputs plus the views already there (a legacy task kept the concept front; a
        # two-view gnome task writes back.png only); without a task (not queued yet) all four
        needed = (outputs | images) if outputs else (set(VIEWS) | images)
        total = len(needed)
        out.update(views_total=total, views_done=total if state == 'done' else len(images & needed))
        _add_view_choices(root, out, job, race, module, images, state, name)
    else:
        total = len(images) or len(VIEWS)
        out.update(views_done=total, views_total=total)
        if job is not None and job['stage'] == 'multiview_ready' and status not in ('reduced', 'pin_missing'):
            _add_view_choices(root, out, job, race, module, images, None, None)
    # held: supervisor hold > held_conversions/ > excluded > not in the convert list
    reasons = facts.hold_reasons(set_name, job['name'] if job else None, race, module, claimed=job is not None or status != 'missing')
    stage = job['stage'] if job else None
    if reasons:
        out.update(held_kind='supervisor', held_reason='; '.join(reasons)[:400])
    elif status == 'held':
        out.update(held_kind='held_conversions', held_reason='held for review (held_conversions/)')
    elif job and stage in convert_list.STAGES and status in ('ready', 'converting'):
        info = facts.list_status(prefix)
        if set_name in facts.views_only and info['state'] != 'listed':
            # approved with "Approve (views only)": held on purpose until Release (its exclude lines belong to the marker)
            out.update(held_kind='views_only', held_reason=convert_list.VIEWS_ONLY_REASON,
                       held_detail='approved without converting; Release adds the set to the convert list')
        elif info['state'] == 'excluded':
            out.update(held_kind='excluded', held_reason='excluded', held_detail=f'excluded by {", ".join(info["exclude"])} in convert_sets.txt')
        elif info['state'] == 'unlisted':
            out.update(held_kind='convert_list', held_reason='not in convert list', held_detail='Release adds the set to convert_sets.txt')
        else:    # listed, but the worker's dispatch check of the recorded owner refuses the job (DESIGN_PHASE4.md I.10)
            refusal = facts.owner_refusal(job)
            if refusal:
                out.update(held_kind='owner', held_reason='owner not verified', held_detail=refusal)
    if job and status in ('ready', 'converting') and job['name'] in facts.job_locks:
        lock = Path(root) / 'models' / job['model_set'] / job['id'] / '.module_locks' / f'{race}__{module}.lock'
        holder = lock_holder(lock)
        if holder:
            out.update(converting_step=module_step(root, job['model_set'], job['id'], race, module), converting_pid=holder)
    if job and status not in ('reduced', 'pin_missing', 'missing'):
        # a Colab module waits without any module lock (the manager owns it): its own state, not the lock's
        colab = module_colab(root, job['model_set'], job['id'], race, module)
        if colab:
            out.update(colab_state=colab['state'], colab_step=colab['label'])
    fails = facts.fails.get(job['name']) if job else None
    if fails and status in ('ready', 'converting', 'failed'):
        out['convert_fails'] = fails
        if fails >= CONVERT_MAX_TRIES and not out['error']:      # below the limit the worker simply tries again
            out['error'] = f'conversion failed {fails} times; the convert worker no longer takes this job (Reset in the Queue tab)'
    return out


def _add_view_choices(root, out: dict, job: dict, race: str, module: str, images: set, state: str | None, name: str | None) -> None:
    """Fill `convert_with`, `convert_with_blocked`, `view_actions` and `views_omitted` of a unit whose job is in VIEW_STAGES."""
    module_dir = Path(root) / job['stage'] / job['name'] / race / module
    omitted, marker_error = marker_omitted(module_dir)
    converting = submission_reason(root, job.get('model_set'), job.get('id'), race, module)
    queue_views = task_outputs(root, name) if name and _task_raw(root, name).get('prompt') else []
    choices = view_choices(job['stage'], images, state, bool(name), queue_views, omitted, converting)
    if marker_error and choices['convert_with']:
        choices['convert_with'], choices['convert_with_blocked'] = None, marker_error
    out.update(choices, views_omitted=omitted or None)


VIEW_FILE_RE = re.compile(r'\b(front_three_quarter|back_three_quarter|front|back)\.png\b')


def held_named_views(reason: str | None) -> list[str]:
    """View names (`VIEWS` order) explicitly named as `<view>.png` in a supervisor hold reason (framing / colour drift / missing / invalid)."""
    if not reason:
        return []
    found = set(VIEW_FILE_RE.findall(str(reason)))
    return [v for v in VIEWS if v in found]


def is_task_failed_hold(reason: str | None) -> bool:
    """True when `held_reason` consists solely of `views task failed:` / `fronts task failed:` holds (no framing / colour / image hold).
    Once the failed task is retried (state `pending`), the supervisor clears this hold on its next tick; `held_unit_plan` must never
    treat that stale hold as an unnamed view-quality hold and wipe existing good views."""
    if not reason:
        return False
    parts = [part.strip() for part in str(reason).split(';') if part.strip()]
    return bool(parts) and all(part.startswith(('views task failed:', 'fronts task failed:')) for part in parts)


def held_unit_plan(p: dict | None) -> dict | None:
    """Action plan for a supervisor-held unit in `processing_views/` whose views task is not `failed` (nor running/launching).
    Returns `{'named': [...], 'aside': [...], 'reset_task': bool}` when regenerating flagged (or all, if none named) views will do work,
    else None. `views_only`, `convert_list`, `excluded`, `owner` and `held_conversions` holds are never touched."""
    if not p or p.get('held_kind') != 'supervisor':
        return None
    if is_task_failed_hold(p.get('held_reason')):
        return None
    st = p.get('views_state')
    if st in TASK_BUSY or p.get('views_blocked'):
        return None
    va = p.get('view_actions')
    if not isinstance(va, dict):       # not in VIEW_STAGES (or already reduced / before claim)
        return None
    named = held_named_views(p.get('held_reason'))
    targets = named if named else list(VIEWS)
    aside = [v for v in targets if v in va and (va[v] or {}).get('regenerate')]
    missing = [v for v in targets if v not in va]
    has_task = bool(p.get('views_task'))
    reset_task = bool(has_task and (aside or (missing and st != 'pending')))
    if not aside and not reset_task:
        return None
    return {'named': named, 'aside': aside, 'reset_task': reset_task}


def approved_bulk_summary(units: list[dict]) -> dict | None:
    """Counts of actionable failed and supervisor-held items of an Approved character set (for the Approved tab's header buttons
    "Regenerate all failed" and "Regenerate all held", user request 2026-12-26). Views-only holds are strictly excluded from held."""
    live = [u for u in units if u['status'] != 'dropped' and u['status'] not in ('reduced', 'pin_missing') and u.get('progress')]
    if not live:
        return None
    fail_tasks: set[str] = set()
    fail_jobs: set[str] = set()
    held_retry_tasks: set[str] = set()
    held_regen_units = 0
    held_regen_views = 0
    for u in live:
        p = u['progress']
        if p.get('views_state') == 'failed' and p.get('views_task'):
            fail_tasks.add(p['views_task'])
        elif p.get('fronts_state') == 'failed' and p.get('fronts_task'):
            fail_tasks.add(p['fronts_task'])
        if (p.get('convert_fails') or 0) >= CONVERT_MAX_TRIES:
            fail_jobs.add(str(u.get('folder') or u.get('job') or f'{u["race"]}/{u["module"]}'))
        if p.get('held_kind') == 'supervisor':
            if p.get('views_state') == 'failed' and p.get('views_task'):
                held_retry_tasks.add(p['views_task'])
            elif p.get('fronts_state') == 'failed' and p.get('fronts_task'):
                held_retry_tasks.add(p['fronts_task'])
            else:
                plan = held_unit_plan(p)
                if plan:
                    held_regen_units += 1
                    held_regen_views += len(plan['aside'])
    failed_total = len(fail_tasks) + len(fail_jobs)
    held_total = len(held_retry_tasks) + held_regen_units
    if not failed_total and not held_total:
        return None
    return {
        'failed': {'tasks': len(fail_tasks), 'convert_jobs': len(fail_jobs), 'total': failed_total},
        'held': {'retry_tasks': len(held_retry_tasks), 'regen_units': held_regen_units, 'regen_views': held_regen_views, 'total': held_total},
    }


def unit_views_complete(unit: dict) -> bool:
    """The unit's four views (or the ones its module converts with) are all made and nothing flags them: no views total is not complete."""
    p = unit.get('progress') or {}
    total = p.get('views_total')
    return (bool(total) and (p.get('views_done') or 0) >= total and not p.get('error') and p.get('held_kind') != 'supervisor'
            and unit['status'] in ('views', 'ready'))


def views_only_state(units: list[dict]) -> str | None:
    """None when no live unit is of a views-only set; 'waiting' while views are still being made; 'done' when every live unit's views are complete
    (Release all views-only releases exactly these sets)."""
    live = [u for u in units if u['status'] != 'dropped' and u.get('progress')]
    if not live or not any(u['progress'].get('views_only') for u in live):
        return None
    return 'done' if all(unit_views_complete(u) for u in live) else 'waiting'


def card_badges(units: list[dict]) -> list[dict]:
    """Approved-tab card badges from the live units' progress (DESIGN_PHASE4.md H): views a/b, converting n/m, held, not in convert list,
    excluded, failed. Units without progress (a fresh derive_one) are skipped."""
    live = [u for u in units if u['status'] != 'dropped' and u.get('progress')]
    if not live:
        return []
    badges = []
    n = len(live)
    views_ok = sum(1 for u in live if (u['progress']['views_done'] or 0) >= (u['progress']['views_total'] or 1))
    if views_ok < n:
        badges.append({'text': f'views {views_ok}/{n}', 'tone': 'info'})
    converting = sum(1 for u in live if u['status'] == 'converting')
    if converting:
        badges.append({'text': f'converting {converting}/{n}', 'tone': 'info'})
    colab_failed = sum(1 for u in live if u['progress'].get('colab_state') == 'failed')
    colab_waiting = sum(1 for u in live if u['progress'].get('colab_state') and u['progress']['colab_state'] != 'failed')
    if colab_waiting:
        badges.append({'text': f'colab {colab_waiting}/{n}', 'tone': 'info'})
    if colab_failed:
        badges.append({'text': f'colab failed {colab_failed}', 'tone': 'error'})
    held = sum(1 for u in live if u['progress']['held_kind'] in ('supervisor', 'held_conversions'))
    if held:
        badges.append({'text': f'held {held}', 'tone': 'warn'})
    state = views_only_state(live)
    if state:
        badges.append({'text': 'views only: done, not converted' if state == 'done' else 'views only', 'tone': 'warn' if state == 'done' else 'info'})
    if any(u['progress']['held_kind'] == 'convert_list' for u in live):
        badges.append({'text': 'not in convert list', 'tone': 'warn'})
    if any(u['progress']['held_kind'] == 'excluded' for u in live):
        badges.append({'text': 'excluded from convert list', 'tone': 'warn'})
    failed = sum(1 for u in live if u['status'] == 'failed' or (u['progress']['error'] and u['status'] not in ('reduced', 'pin_missing')))
    if failed:
        badges.append({'text': f'failed {failed}', 'tone': 'error'})
    return badges


# ------------------------------------------------------------------------------------------------------------- queue sections

def views_section(root, now: float | None = None, limit: int = 200) -> dict:
    """`views` of GET /api/v2/queue: counts by state (and by task kind), running tasks with elapsed time, failed tasks with the last job's
    log tail (Retry = op view_retry)."""
    now = time.time() if now is None else now
    index = task_index(root)
    counts: dict[str, int] = {}
    by_kind: dict[str, dict[str, int]] = {}
    running, failed = [], []
    for name in sorted(index['tasks']):
        st = state_of(index, name)
        counts[st['state']] = counts.get(st['state'], 0) + 1
        kind = index['tasks'][name]['kind']
        by_kind.setdefault(kind, {})
        by_kind[kind][st['state']] = by_kind[kind].get(st['state'], 0) + 1
        if st['state'] in ('running', 'launching'):            # launching = the runner's launch reservation (DESIGN_PHASE4.md I.5)
            running.append({'name': name, 'job': st['job'], 'started': st['started'], 'elapsed': iso_age(st['started'], now),
                            'launching': st['state'] == 'launching'})
        elif st['state'] == 'failed':
            job = st['job']
            # the job's log lives under the project that launched it (a monster-launcher task: the monster root; review F19)
            tail = (tail_text(launcher_root(root, name) / '.codex_jobs' / job / 'log.txt')
                    if isinstance(job, str) and job and '/' not in job and '\\' not in job and job not in ('.', '..') else '')
            failed.append({'name': name, 'attempts': st['attempts'], 'job': job, 'exit': st['exit'], 'log_tail': tail})
    return {'counts': counts, 'by_kind': by_kind, 'running': running[:limit], 'failed': failed[:limit], 'total': len(index['tasks']),
            'pause': views_limit_pause(root, now), 'jobs_in_processing_views': _count_job_folders(Path(root) / 'processing_views')}


# the view runner's own log (services.py `views` log_stems); the LIMIT pause lives only in the runner's memory, its log line is the one record
VIEWS_LOG_STEMS = ('views_win', 'view_batch_win8', 'view_batch_win')
LIMIT_TAIL_BYTES = 65536
_START_RE = re.compile(r'^\d{2}:\d{2}:\d{2} START ')
_LIMIT_RE = re.compile(r'^(\d{2}:\d{2}:\d{2}) LIMIT (\S+?): (.*?), paused until (\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*$')


def _count_job_folders(folder: Path) -> int:
    try:
        with os.scandir(folder) as entries:
            return sum(1 for e in entries if '--' in e.name and e.is_dir())
    except OSError:
        return 0


def views_limit_pause(root, now: float | None = None) -> dict | None:
    """The view runner's pause on a Codex usage limit, or None. tools/view_batch.py keeps `pause_until` in memory and logs
    `HH:MM:SS LIMIT <task>: <reason>, paused until YYYY-MM-DD HH:MM`; the pause counts while the newest such line's time is still ahead and
    the runner has not logged a START since (a restarted runner forgets the pause and starts jobs again). {reason, until (epoch), until_text,
    at, task, limited (LIMIT lines of the same until)}. Read-only, a tail of the runner's out log."""
    from datetime import datetime
    now = time.time() if now is None else now
    files = [batch(root) / f'{stem}.out.log' for stem in VIEWS_LOG_STEMS]
    files = [f for f in files if f.exists()]
    if not files:
        return None
    lines = tail_text(max(files, key=lambda f: f.stat().st_mtime), LIMIT_TAIL_BYTES).splitlines()
    found, limited = None, 0
    for line in lines:
        if _START_RE.match(line):
            found, limited = None, 0
            continue
        match = _LIMIT_RE.match(line.strip())
        if match:
            until_text = match.group(4)
            limited = limited + 1 if found and found['until_text'] == until_text else 1
            found = {'reason': match.group(3), 'until_text': until_text, 'at': match.group(1), 'task': match.group(2)}
    if not found:
        return None
    try:
        until = datetime.strptime(found['until_text'], '%Y-%m-%d %H:%M').timestamp()
    except ValueError:
        return None
    if until <= now:
        return None
    return {**found, 'until': until, 'limited': limited}


def _job_folder(root, job: str) -> Path | None:
    for stage in ('processing', 'multiview_ready', 'processing_views', 'completed', 'failed'):
        folder = Path(root) / stage / job
        if folder.is_dir():
            return folder
    return None


def _lock_age(path: Path, now: float) -> tuple[float | None, float | None]:
    """(started, elapsed) of a convert lock file: its mtime is when the holder claimed it (claim_module links a freshly written temp file), so
    this is how long the job / module has been held. (None, None) when the file cannot be read."""
    try:
        started = path.stat().st_mtime
    except OSError:
        return None, None
    return started, max(0.0, round(now - started, 1))


def conversions_section(root, now: float | None = None) -> dict:
    """`conversions` of GET /api/v2/queue: the job(s) a worker holds and the module(s) being converted (`started` / `elapsed`: how long the
    holder has had the lock, for the "Now running" strip), the convert_events.log tail, the jobs with failures (Reset = op convert_reset) and
    the staged jobs the worker ignores (`convert_list.held_jobs`; Release = op release)."""
    now = time.time() if now is None else now
    locks = convert_locks(root)
    current = []
    for job, holder in sorted(locks['locks'].items()):
        folder = _job_folder(root, job)
        record = _json(folder / '.tripo-job.json') if folder else None
        record = record if isinstance(record, dict) else {}
        model_set, job_id = str(record.get('set') or job.split('--')[0]), str(record.get('job_id') or job.partition('--')[2])
        module_locks = Path(root) / 'models' / model_set / job_id / '.module_locks'
        modules = []
        try:
            names = sorted(p.name for p in module_locks.glob('*.lock'))
        except OSError:
            names = []
        for name in names:
            module_holder = lock_holder(module_locks / name)
            if module_holder:
                race, _, module = name[:-5].partition('__')
                started, elapsed = _lock_age(module_locks / name, now)
                modules.append({'job': job, 'module': f'{race}/{module}', 'holder_pid': module_holder,
                                'step': module_step(root, model_set, job_id, race, module), 'started': started, 'elapsed': elapsed})
        if not modules:
            started, elapsed = _lock_age(batch(root) / 'convert_locks' / f'{job}.lock', now)
            modules = [{'job': job, 'module': None, 'holder_pid': holder, 'step': None, 'started': started, 'elapsed': elapsed}]
        current += modules
    return {'current': current, 'events_tail': tail_lines(batch(root) / 'convert_events.log'),
            'fails': [{'job': job, 'count': n, 'stuck': n >= CONVERT_MAX_TRIES} for job, n in sorted(locks['fails'].items())],
            'max_tries': CONVERT_MAX_TRIES,
            'held': convert_list.held_jobs(root),
            'excludes': [p for p in convert_list.patterns(root) if p.startswith('!')]}


LANE_FRESH_S = 90.0                # the lane rewrites status.json at least every 10 s (tools/hyper3d_pipeline/lane.py STATUS_EVERY_S)
LANE_SLOT_WAIT = 'submit: waiting for the submit slot'


def hyper3d_lane_section(root, now: float | None = None) -> dict:
    """`hyper3d_lane` of GET /api/v2/queue (the multi-tab Hyper3D lane, tools/hyper3d_pipeline/LANE.md): a cheap read of
    `.codex_jobs/_batch/hyper3d_lane/status.json` and a count of `requests/*.json`; nothing is locked or written.
    {alive, state, pid, slots, window, draining, gate, requests (files = queued + in tabs), queued, updated, age,
    tabs: [{rid, key, job, set, phase, waiting (still waits for the submit slot), hold, opened, elapsed (s since `opened`), note}]}.
    alive = the status file's pid is a live process and its heartbeat is fresh and not `stopped`; a dead lane lists no tabs."""
    now = time.time() if now is None else now
    folder = batch(root) / 'hyper3d_lane'
    status = _json(folder / 'status.json')
    status = status if isinstance(status, dict) else {}
    try:
        with os.scandir(folder / 'requests') as entries:
            requests = sum(1 for e in entries if e.name.endswith('.json'))
    except OSError:
        requests = 0
    pid = status.get('pid') if isinstance(status.get('pid'), int) and not isinstance(status.get('pid'), bool) else None
    updated = status.get('updated')
    try:
        from datetime import datetime
        age = round(now - datetime.fromisoformat(str(updated)).timestamp(), 1)
    except (TypeError, ValueError, OverflowError, OSError):
        age = None
    alive = bool(pid and pid_alive(pid) and age is not None and age <= LANE_FRESH_S and status.get('state') != 'stopped')
    tabs = []
    for tab in (status.get('tabs') if alive and isinstance(status.get('tabs'), list) else []):
        if not isinstance(tab, dict):
            continue
        job = str(tab.get('job') or '')
        phase = str(tab.get('phase') or '')
        tabs.append({'rid': tab.get('rid'), 'key': tab.get('key'), 'job': job, 'set': job.partition('--')[0] or None, 'phase': phase,
                     'waiting': phase.startswith(LANE_SLOT_WAIT), 'hold': bool(tab.get('hold')), 'opened': tab.get('opened'),
                     'elapsed': iso_age(tab.get('opened'), now), 'note': tab.get('note') or ''})
    return {'alive': alive, 'state': status.get('state'), 'pid': pid, 'slots': status.get('slots'), 'window': bool(status.get('window')),
            'draining': bool(status.get('draining')), 'gate': status.get('gate'), 'reason': status.get('reason'), 'requests': requests,
            'queued': status.get('queued'), 'updated': updated, 'age': age, 'tabs': tabs}


DRIFT = ' colour DRIFT'
_SHA: dict[str, tuple] = {}


def drift_images(reasons: list[str]) -> dict[str, set]:
    """{image file name: {race | None}} of the supervisor's colour-drift hold reasons (`<image> colour DRIFT (...)`, optionally prefixed with
    `<race>: `; pipeline_supervisor.colour_problems / front_reasons / the view gate)."""
    out: dict[str, set] = {}
    for reason in reasons:
        if DRIFT not in reason:
            continue
        head = reason.split(DRIFT, 1)[0]
        race, _sep, name = head.rpartition(': ')
        out.setdefault(name.strip(), set()).add(race.strip().split(': ')[-1] or None)
    return out


def hold_scope(root, key: str) -> list[Path]:
    """The folders a hold's images live in: the job folder for a job hold, `concepts/<set>/` for a set (gate 1) hold."""
    if '--' in key:
        return [Path(root) / stage / key for stage in ('processing_views', 'multiview_ready', 'processing')]
    return [Path(root) / 'concepts' / key.split('#', 1)[0]]


def _sha256(path: Path) -> str | None:
    """sha256 of a file, cached by (mtime, size)."""
    import hashlib
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    hit = _SHA.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None
    _SHA[str(path)] = (sig, digest)
    return digest


def drift_hold_images(root, key: str, reasons: list[str]) -> list[dict]:
    """[{path (relative, POSIX), sha256 (current bytes), race}] of the images a colour-drift hold names, found inside the hold's scope
    (`<scope>/<race>/<module>/<image>` for a job, `<scope>/<race>/<image>` for a set). The op accept_drift accepts exactly these pairs."""
    out = []
    for name, races in sorted(drift_images(reasons).items()):
        for base in hold_scope(root, key):
            if not base.is_dir():
                continue
            pattern = ('*/*/' if '--' in key else '*/') + name
            for path in sorted(base.glob(pattern)):
                race = path.relative_to(base).parts[0]
                if not path.is_file() or not any(r is None or r == race for r in races):
                    continue
                digest = _sha256(path)
                if digest:
                    out.append({'path': path.relative_to(root).as_posix(), 'sha256': digest, 'race': race})
    return out


def holds_section(root, set_of=None) -> list[dict]:
    """`holds` of GET /api/v2/queue: [{key, reasons, set, job, gnome, drift, images}] from supervisor_state.json; `images` = the drifted images
    with their current sha256 (drift holds only, else [])."""
    out = []
    for key, value in sorted(read_holds(root).items()):
        job = key if '--' in key else None
        base = key.split('--')[0].split('#', 1)[0]
        reasons = [str(r) for r in value.get('reasons') or []]
        drift = any('colour DRIFT' in r for r in reasons)
        out.append({'key': key, 'reasons': reasons, 'set': set_of(base) if set_of else base, 'job': job, 'gnome': key.endswith('#gnome'),
                    'drift': drift, 'images': drift_hold_images(root, key, reasons) if drift else []})
    return out


def problems(statuses: dict | None) -> list[str] | None:
    """The service states the header counts as problems: duplicate / held / crashed, and an enabled service that is not running without a
    stop request (an idle convert worker and a deliberately stopped service are fine)."""
    if statuses is None:
        return None
    out = []
    for name, st in sorted(statuses.items()):
        state = st.get('state')
        if state in ('duplicate', 'held', 'crashed'):
            out.append(f'{name}: {state}' + (f' ({st.get("message")})' if st.get('message') else ''))
        elif state == 'stopped' and st.get('enabled') and st.get('message') != 'stopped on request':
            out.append(f'{name}: not running')
        elif state == 'waiting' and st.get('enabled') and 'waiting for the supervisor' not in str(st.get('message')):
            out.append(f'{name}: not started ({st.get("message")})')       # an unverified look-alike, a held instance lock, unreadable settings
    return out


def status_summary(root, services_problems: list[str] | None, queue_health, scanned: bool | None = None) -> dict:
    """`state.status` (DESIGN_PHASE4.md H.1, the shape the phase 4 client reads): {mode: {mode, label, since}, paused: false | {reason, since,
    scope}, services: null (no --manage-services) | {ok, problems: [text]}, queue_health}, plus the flat copies `pause_reason` and
    `services_problems` (the first H wording). Two small file reads."""
    import modes
    mode = modes.read_mode(root)
    pause = modes.read_pause(root)
    # `managed` / `scanned` (false until the first services tick): the header can say "services scanning..." on every tab
    services_ = None if services_problems is None else {'ok': not services_problems, 'problems': list(services_problems), 'managed': True,
                                                        'scanned': bool(scanned)}
    return {'mode': mode, 'paused': pause if pause is not None else False, 'services': services_, 'queue_health': queue_health,
            'pause_reason': (pause or {}).get('reason'), 'services_problems': services_problems}
