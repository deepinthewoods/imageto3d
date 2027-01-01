"""Cards and item details of the v2 preview app (DESIGN.md sections 2 and 4). Read-only.

Everything is derived from the folders the pipeline already writes; nothing here moves or writes files. The slow scans reuse
serve.py's mtime-validated result cache (`serve._memo` / `serve._listing`), and a short TTL cache over the assembled state keeps
bursts of requests (several open tabs) cheap.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import auto_amount  # noqa: E402  (the automatic Amount and the worst-fit-first order, DESIGN_PHASE3.md K)
import auto_lod  # noqa: E402  (automatic LOD display default for the 3D tab, 2026-12-06)
import builds  # noqa: E402
import convert_list  # noqa: E402
import decimate_lane  # noqa: E402  (Decimate: the lane of the limb pieces' bakes, user 2026-12-11)
import decisions  # noqa: E402
import guard  # noqa: E402
import lod_levels  # noqa: E402  (tools/tripo_pipeline/lod_levels.py, on sys.path through guard)
import mirror_lane  # noqa: E402  (Mirror in Aligned: the lane of the fast mirror builds, user 2026-12-10)
import monsters_v2  # noqa: E402  (phase 5: monster concept and variant cards / items)
import progress  # noqa: E402
import set_trash  # noqa: E402  (claimed sets in the trash: DESIGN.md section 7)
import taskqueue  # noqa: E402

monsters = serve.monsters
NAME = serve.NAME
TABS = ('concepts', 'provisional', 'approved', '3d', 'aligned', 'completed', 'experiment_a', 'review', 'archive', 'trash')
JOB_STAGES = ('processing_views', 'multiview_ready', 'processing', 'failed', 'completed', serve.HELD)
FOLDER_STATUS = {'processing_views': 'views', 'multiview_ready': 'ready', 'processing': 'converting', serve.HELD: 'held', 'failed': 'failed'}
STATUS_ORDER = ('converting', 'ready', 'views', 'held', 'failed', 'missing')     # best first, after `dropped` and `reduced`
UNIT_STATUSES = ('reduced', 'dropped', 'pin_missing') + STATUS_ORDER
LODS = serve.LOD_LEVELS          # the levels every module has: a unit is `reduced` only when all of them exist (colour levels are extras, made at conversion since 2026-11-29 but never required, lod_levels.COLOUR)
DEFAULT_LOD = '0p2'              # shown (not saved) when a module has no chosen_lod.json: the level 124 of 133 existing picks use
RACE_PREF = ('human_male', 'human_female')
MODULE_RANK = {m: i for i, m in enumerate(serve.MODULES)}
ARMOUR_MODULES = ('body_armor', 'right_gauntlet_boot')
STATE_TTL = 5.0                  # seconds the assembled state / derivation is reused (0 disables); mutations invalidate it
# The derivation of every set (`derive_all`) is reused longer (user 2026-12-12: one takes ~11 s of CPU with ~600 stitch packs; with a 1 s window
# every 10 s card poll and every orchestrator pass derived everything again and starved the Aligned modal's requests). Every mutation of the app
# (catalog.invalidate: saves, finished / started builds, the app's lanes) still ends it at once; only changes made outside the app (the
# supervisor, the view runner, the convert worker) show up to DERIVE_TTL later. Used only while STATE_TTL > 0 (0 disables every reuse).
DERIVE_TTL = 90.0
LAYER_POOL = ('bare', 'layers')  # the lanes of the layer pool (orchestrator.LAYER_LANES): started in the order of taskqueue.next_queued (priority, id)
POOL = ThreadPoolExecutor(max_workers=6)     # outer tasks only; the inner per-set scans use serve.POOL
DERIVE_POOL = ThreadPoolExecutor(max_workers=8)  # parallel per-set derivation inside _derive_all (separate from POOL to avoid deadlock)
_GEN = [0]
_FULL_GEN = [0]
_DIRTY_LOCK = threading.Lock()
_DIRTY: dict[str, set[str]] = {}
_DERIVE_FULL_GEN: dict[str, int] = {}
_LOCKS: dict[str, threading.Lock] = {}
_CACHE: dict[tuple, tuple[float, int, object]] = {}

CONCEPT_ACTIONS = {'concepts': ['provisional', 'approve', 'reject'], 'provisional': ['approve', 'unapprove'], 'approved': ['unapprove'],
                   'archive': ['approve', 'unarchive'], 'trash': ['restore']}
LEGACY_ACTIONS = {'concepts': ['approve', 'reject'], 'archive': ['approve', 'unarchive'], 'trash': ['restore']}


def invalidate() -> None:
    """Drop the TTL caches (called after every mutation)."""
    with _DIRTY_LOCK:
        _GEN[0] += 1
        _FULL_GEN[0] += 1
        _DIRTY.clear()


def invalidate_sets(root: Path, set_names) -> None:
    """Drop the short TTL caches (state, layers, queue views) and mark only `set_names` dirty in the cached full derivation so the next
    `derive_all` refreshes just those sets instead of re-deriving every set. An empty list or any None/non-string entry (e.g. a bare build,
    which affects every set) falls back to a full `invalidate()`."""
    raw = list(set_names)
    if not raw or any(not isinstance(n, str) or not n for n in raw):
        invalidate()
        return
    with _DIRTY_LOCK:
        _GEN[0] += 1
        _DIRTY.setdefault(str(root), set()).update(raw)


def _ttl(kind: str) -> float:
    """Seconds a cached `kind` is reused (0 = never): DERIVE_TTL for the derivation of every set, else STATE_TTL; 0 whenever STATE_TTL is."""
    return 0.0 if not STATE_TTL > 0 else DERIVE_TTL if kind == 'derive' else STATE_TTL


def _cached(kind: str, root: Path, build):
    key = (kind, str(root))
    ttl = _ttl(kind)
    hit = _CACHE.get(key)
    if hit and ttl > 0 and hit[1] == _GEN[0] and time.monotonic() - hit[0] < ttl:
        return hit[2]
    with _LOCKS.setdefault(kind, threading.Lock()):     # one lock per kind: the state build waits for the derivation on another thread
        hit = _CACHE.get(key)
        if hit and ttl > 0 and hit[1] == _GEN[0] and time.monotonic() - hit[0] < ttl:
            return hit[2]
        gen = _GEN[0]
        value = build()
        _CACHE[key] = (time.monotonic(), gen, value)
        return value


def _peek(kind: str, root: Path):
    """The value `_cached(kind, root, ...)` would return WITHOUT building (still inside the TTL window, no mutation since), else None. Never
    waits for a build running on another thread."""
    hit = _CACHE.get((kind, str(root)))
    ttl = _ttl(kind)
    if hit and ttl > 0 and hit[1] == _GEN[0] and time.monotonic() - hit[0] < ttl:
        return hit[2]
    return None


def pretty(name: str) -> str:
    return name.replace('_', ' ')


def race_rank(race: str) -> tuple:
    return (RACE_PREF.index(race) if race in RACE_PREF else len(RACE_PREF), race)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------------------------------------------------- job scan

WARN_FLAGS = (('needs_manual_review', 'needs manual review'), ('manual_review', 'needs manual review'),
              ('free_retries_exhausted', 'free retries exhausted'))


def _short(value: object, limit: int = 200) -> str:
    text = ' '.join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + '...'


def _entry_warnings(entry: dict) -> tuple[list[str], list[str]]:
    """(warnings, levels needing review) a job record keeps about one converted module."""
    warnings = []
    for key, text in WARN_FLAGS:
        if entry.get(key) and text not in warnings:
            warnings.append(text)
    if isinstance(entry.get('input_warning'), dict):
        missing = entry['input_warning'].get('missing_input')
        warnings.append('input views incomplete' + (f' (missing {missing})' if missing else ''))
    for key in ('warnings', 'review_warnings'):
        if isinstance(entry.get(key), list):
            warnings += [_short(w) for w in entry[key] if isinstance(w, str)]
    raw = entry.get('levels_needing_review')
    levels = sorted((lv for lv in raw if lv in lod_levels.ALL), reverse=True) if isinstance(raw, list) else []
    return warnings, levels


def _job_scan(folder: Path, deps: dict) -> dict:
    """What the derivation needs from one job folder (race-independent, so it can be memoised by folder mtimes)."""
    _record, views = serve._job_views(folder, deps)       # lists the folder tree into `deps`; its own record read is cp1252, so read again
    record = read_json(folder / '.tripo-job.json')
    top = serve._listing(str(folder), deps) or {}
    retired = '.pixal3d-job.json' in top and '.tripo-job.json' not in top       # a retired Pixal3D job: inventoried, never work
    problems = []                                   # record fields of the wrong type: ignored, reported (phase 4 review F14)
    for field, kind in (('modules', list), ('conversion_errors', list), ('module_conversion', dict)):
        if field in record and record[field] is not None and not isinstance(record[field], kind):
            problems.append(f'.tripo-job.json: {field} is a {type(record[field]).__name__}, not a {kind.__name__}; ignored')
    modules = []
    for entry in record.get('modules') if isinstance(record.get('modules'), list) else []:
        if isinstance(entry, dict) and isinstance(entry.get('race_gender'), str) and isinstance(entry.get('module'), str):
            modules.append((entry['race_gender'], entry['module']))
    by_view = {(v['name'], v['module']): v['images'] for v in views}
    if not modules:
        modules = sorted(by_view)
    errors = {}
    for text in record.get('conversion_errors') if isinstance(record.get('conversion_errors'), list) else []:
        if isinstance(text, str) and ': ' in text:
            key, _, message = text.partition(': ')
            errors[key] = message
    conversion = record.get('module_conversion') if isinstance(record.get('module_conversion'), dict) else {}
    backends, warnings, review_levels = {}, {}, {}
    for key, entry in conversion.items():
        if isinstance(entry, dict):
            if entry.get('error'):
                errors.setdefault(key, str(entry['error'])[:300])
            if entry.get('backend'):
                backends[key] = entry['backend']
            found, levels = _entry_warnings(entry)
            if found:
                warnings[key] = found
            if levels:
                review_levels[key] = levels
    return {'record_set': record.get('set') if isinstance(record.get('set'), str) and NAME.fullmatch(record['set']) else None,
            'parent_set': record.get('parent_set') if isinstance(record.get('parent_set'), str) and NAME.fullmatch(record['parent_set']) else None,
            'job_id': record.get('job_id') if isinstance(record.get('job_id'), str) and NAME.fullmatch(record['job_id']) else None,
            'state': record.get('state') if isinstance(record.get('state'), str) else None, 'conversion': record.get('conversion'),
            'retired': retired, 'modules': sorted(set(modules)), 'views': by_view, 'errors': errors, 'backends': backends,
            'warnings': warnings, 'review_levels': review_levels, 'converted': sorted(conversion), 'problems': problems, 'scan_error': None}


def _broken_job(error: str) -> dict:
    """What a job folder whose scan failed contributes (F14): nothing but the error, so the set is shown as damaged."""
    return {'record_set': None, 'parent_set': None, 'job_id': None, 'state': None, 'conversion': None, 'retired': False, 'modules': [], 'views': {}, 'errors': {},
            'backends': {}, 'warnings': {}, 'review_levels': {}, 'converted': [], 'problems': [], 'scan_error': error}


def job_set(name: str, races: list[str], root: Path | None = None, parent: str | None = None, namespace: dict | None = None) -> str:
    """Set id of a job folder name. A RECORDED owner wins (phase 5 review row 3): the job record's `parent_set` (`parent`), else, with `root`,
    convert_list.owner_of (set_namespace.json: an id approved / released as a set of its own is its own set, an id written as a family id
    belongs to the set it was written for). Without a record: `serve._job_set` (a trailing `_<race>` belongs to the base set) plus the
    documented gnome family suffix `_gnome` (tools/tripo_pipeline/finish_sets.py `set_of`; other family suffixes could be part of a real set
    name). `namespace` = convert_list.read_namespace(root) read ONCE by the caller (a derivation asks for thousands of ids, and each
    owner_of call stats the file): the same answer as owner_of gives from it."""
    if isinstance(parent, str) and NAME.fullmatch(parent):
        return parent
    if root is not None:
        prefix = name.split('--')[0]
        if namespace is not None:
            owner = prefix if prefix in namespace['sets'] else namespace['families'].get(prefix)
        else:
            owner = convert_list.owner_of(root, prefix)
        if owner:
            return owner
    base = serve._job_set(name, races)
    if base == name.split('--')[0]:
        for family in sorted({r.rsplit('_', 1)[0] for r in races if r.startswith('gnome') and '_' in r}, key=len, reverse=True):
            if base.endswith('_' + family) and len(base) > len(family) + 1:
                return base[:-len(family) - 1]
    return base


def scan_jobs(root: Path, races: list[str], namespace: dict | None = None) -> tuple[dict[str, list[dict]], list[dict]]:
    """({set id: [job]}, [retired job]) over every job folder (processing_views, multiview_ready, processing, failed, completed,
    held_conversions). A folder with a `.pixal3d-job.json` and no `.tripo-job.json` is a retired Pixal3D job: inventoried, never work."""
    result: dict[str, list[dict]] = {}
    retired: list[dict] = []
    seen = set()
    for stage in JOB_STAGES:
        parent = root / stage
        for name in sorted(n for n, is_dir in (serve._listing(str(parent)) or {}).items() if is_dir and not n.startswith('.') and '--' in n):
            folder = parent / name
            seen.add(str(folder))
            try:
                info = serve._memo('v2job', root, folder, lambda deps, f=folder: _job_scan(f, deps))
            except Exception as exc:  # noqa: BLE001  (one damaged job never stops the scan of the others, F14)
                info = _broken_job(f'{stage}/{name}: scan failed ({type(exc).__name__}: {exc})')
            set_name = job_set(name, races, root, info.get('parent_set'), namespace)
            job_id = info['job_id'] or name.partition('--')[2]
            job = info | {'name': name, 'stage': stage, 'rel': f'{stage}/{name}', 'id': job_id, 'set': set_name,
                          'model_set': info['record_set'] or name.split('--')[0]}
            (retired if info['retired'] else result.setdefault(set_name, [])).append(job)
    serve._prune('v2job', root, seen)
    return result, retired


def model_sets(set_name: str, jobs: list[dict]) -> list[str]:
    """The models/ folders of a set card: its own name (the decisions) and the physical model dir of every job record
    (a `<set>_<race>--<id>` job's record says `set: <set>_<race>`, and the converter wrote models/<set>_<race>/<id>/...)."""
    return sorted({set_name} | {job['model_set'] for job in jobs if NAME.fullmatch(job['model_set'])})


def fronts_index(root: Path, races: list[str], namespace: dict | None = None) -> dict[str, dict[str, str]]:
    """{set id: {race: front task state}} of the supervisor's `fronts--<set>--<race>` tasks (status file = state, absent = pending).
    A race with several tasks counts as `failed` only when every one of them failed. Reads progress.task_index (cached by the task / status
    folders' mtimes: a warm call costs two stat calls instead of one per status file)."""
    index = progress.task_index(root)
    out: dict[str, dict[str, str]] = {}
    for name in sorted(index['tasks']):
        parts = name.split('--') if name.startswith('fronts--') else []
        if len(parts) != 3 or parts[2] not in races:
            continue
        state = progress.state_of(index, name)['state']
        entry = out.setdefault(job_set(parts[1], races, root, namespace=namespace), {})
        if parts[2] not in entry or entry[parts[2]] == 'failed':
            entry[parts[2]] = state
    return out


# ------------------------------------------------------------------------------------------------------------ model scan

def _models_scan(root: Path, model_set: str, races: list[str], deps: dict) -> dict:
    """{'jobs': {job_id: {race: {module: {reduced, mtime, lod, set}}}}, 'decisions': raw pipeline_v2.json | None, 'decisions_error'} of models/<model_set>."""
    base = f'{root}/models/{model_set}'
    top = serve._listing(base, deps) or {}
    jobs: dict[str, dict] = {}
    for job_id in sorted(n for n, is_dir in top.items() if is_dir and not n.startswith('.') and NAME.fullmatch(n)):
        listing = serve._listing(f'{base}/{job_id}', deps) or {}
        for race in sorted(n for n, is_dir in listing.items() if is_dir and n in races):
            for module, is_dir in sorted((serve._listing(f'{base}/{job_id}/{race}', deps) or {}).items()):
                if not is_dir or module.startswith('.') or not NAME.fullmatch(module):
                    continue
                path = f'{base}/{job_id}/{race}/{module}'
                top_files = serve._listing(path, deps) or {}
                reduced = serve._listing(f'{path}/reduced', deps) if top_files.get('reduced') else None
                complete = bool(reduced) and reduced.get('manifest.json') is False and (
                    all(reduced.get(f'lod_error_{lv}.glb') is False for lv in LODS)
                    or all(reduced.get(f'lod_error_{lv}.glb') is False for lv in ('0p4c', '0p2c'))
                )
                lod = None
                if top_files.get(serve.LOD_CHOICE) is False:
                    serve._stamp(f'{path}/{serve.LOD_CHOICE}', deps)         # rewritten in place by the LOD picker
                    lod = decisions.read_chosen(Path(path))
                mirror = None
                if module == 'outfit' and top_files.get(decisions.MIRROR_FILE) is False:
                    serve._stamp(f'{path}/{decisions.MIRROR_FILE}', deps)    # rewritten in place by the 3D tab's Mirror control
                    mirror = builds.mirror_choice(Path(path))                # (the builder's own reader: what a build would use)
                entry = {'reduced': complete, 'lod': lod, 'mtime': 0, 'set': model_set, 'mirror': mirror}
                if complete:
                    entry['mtime'] = serve._stamp(f'{path}/reduced/manifest.json', deps) or 0
                jobs.setdefault(job_id, {}).setdefault(race, {})[module] = entry
    raw, error = None, None
    if top.get(decisions.FILENAME) is False:
        serve._stamp(f'{base}/{decisions.FILENAME}', deps)
        raw, error = decisions.read_raw(Path(f'{base}/{decisions.FILENAME}'))
    ready = None
    if top.get(decisions.READY) is False:
        serve._stamp(f'{base}/{decisions.READY}', deps)
        ready = ready_facts(Path(f'{base}/{decisions.READY}'))
    return {'jobs': jobs, 'decisions': raw, 'decisions_error': error, 'ready': ready}


def ready_facts(path: Path) -> dict:
    """{approval_id, sha256, valid} of a models/<set>/ready.json: the sha256 of its exact bytes (the Aligned approval stores it as `ready_sha256`,
    re-check R4) and whether it parses as an object carrying an approval_id."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return {'approval_id': None, 'sha256': None, 'valid': False}
    try:
        value = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError):
        value = None
    approval_id = value.get('approval_id') if isinstance(value, dict) and isinstance(value.get('approval_id'), str) else None
    return {'approval_id': approval_id, 'sha256': hashlib.sha256(raw).hexdigest(), 'valid': approval_id is not None}


def scan_models(root: Path, races: list[str], plan: dict[str, list[str]]) -> dict[str, dict]:
    """{set id: {'jobs': merged over its model dirs, 'decisions', 'decisions_error'}}; `plan` = {set id: [models/ folder names]} (model_sets())."""
    def one(model_set: str) -> dict:
        try:
            return serve._memo('v2models', root, root / 'models' / model_set, lambda deps: _models_scan(root, model_set, races, deps))
        except Exception as exc:  # noqa: BLE001  (isolated per model folder, F14: its set is shown damaged)
            return {'jobs': {}, 'decisions': None, 'decisions_error': None, 'ready': None,
                    'scan_error': f'models/{model_set}: scan failed ({type(exc).__name__}: {exc})'}
    wanted = sorted({ms for sets in plan.values() for ms in sets})
    scanned = dict(zip(wanted, serve.POOL.map(one, wanted)))
    out = {}
    for set_name, sets in plan.items():
        merged: dict = {}
        for ms in sets:
            for job_id, by_race in scanned[ms]['jobs'].items():
                merged.setdefault(job_id, {}).update(by_race)
        own = scanned.get(set_name) or {'decisions': None, 'decisions_error': None}
        errors = [scanned[ms]['scan_error'] for ms in sets if scanned[ms].get('scan_error')]
        out[set_name] = {'jobs': merged, 'decisions': own['decisions'], 'decisions_error': own['decisions_error'], 'ready': own.get('ready'),
                         'scan_error': '; '.join(errors) or None}
    return out


# ------------------------------------------------------------------------------------------------------------ derivation

def _kind_of(modules: list[str]) -> str:
    if any(m in ARMOUR_MODULES for m in modules):
        return 'armour'
    return 'outfit' if 'outfit' in modules else 'legacy'


def _job_status(job: dict, key: str) -> str:
    """The status one job gives a unit it carries and did not reduce."""
    if job['stage'] == 'completed':
        return 'failed' if key in job['errors'] else 'missing'
    if key in job['errors']:
        return 'failed'
    return FOLDER_STATUS[job['stage']]


def required_races(jobs: list[dict], fronts: dict, dec: dict, races: list[str]) -> list[str]:
    """Races a set needs: those in any of its job records (claimed) plus those with a still-planned fronts task (state not `failed`).
    A race never claimed and without a live fronts task is not required (shown as info). Once the 3D approval froze
    `required_races` into `lod_approval`, that list wins (a base added later cannot send a reviewed set back)."""
    frozen = (dec['lod_approval'] or {}).get('required_races')
    if isinstance(frozen, list) and all(isinstance(r, str) for r in frozen) and frozen:
        return sorted(frozen, key=race_rank)
    wanted = {race for job in jobs for race, _module in job['modules']}
    wanted |= {race for race, state in (fronts or {}).items() if state != 'failed'}
    return [race for race in races if race in wanted] + sorted(r for r in wanted if r not in races)


# `shoes`: an outfit's shoes have their own Amount (user 2026-11-28), whichever join and whichever set they come from
# Armour: the gloves and the boots each have their own Amount (user 2026-12-05; DESIGN_PHASE3.md S; one group `limbs` for both before). A race
# without legs (the gnome) has no `boots` group (`amount_groups`). A `limbs` value saved or approved before the split counts for both
# (`saved_amount`); the first save of either writes both and drops it (decisions.set_amount).
AMOUNT_GROUPS = {'armour': ('body', 'gloves', 'boots'), 'outfit': ('outfit', 'shoes'), 'legacy': ('outfit',)}
LIMB_GROUPS = ('gloves', 'boots')
LEGACY_LIMBS = 'limbs'
# The radial morph sliders (user 2026-12-05; tools/layers/limb_morphs.py, DESIGN_PHASE3.md S): amount group -> the morph target / build.json
# `metrics` key of the slots that have it. `glove_size` ("Glove size": the armour gloves slimmer across the arm, 0 = as built, no automatic
# value) and `boot_tops` ("Boot tops": the boot shaft above the knee flared out of the thigh; armour boots and an outfit's own knee-join
# shoes; automatic value from the slot's own inside curve). A race has the group only while a shown slot has the target (`amount_groups`);
# an approval from before them has no value: 0, the shape as built (`frozen_amount`).
# `knee_size` ("Knee size", user 2026-12-05; DESIGN_PHASE3.md T): the knee cops of a plate set with knee cops scaled about the knee joints
# (the body armour's torso layer, target `knee_cop`); 0 = as built, no automatic value; only while the shown torso has the target.
GLOVE_SIZE_GROUP, HAND_SHAPE_GROUP, BOOT_TOPS_GROUP, BOOT_TOP_FIT_GROUP, KNEE_SIZE_GROUP = 'glove_size', 'hand_shape', 'boot_tops', 'boot_top_fit', 'knee_size'
SHOE_FIT_GROUP, SHOE_HEIGHT_GROUP, TOE_POINT_GROUP, SOLE_LEVEL_GROUP, SHOE_PITCH_GROUP = 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch'
SHOE_MORPH_GROUPS = (SHOE_FIT_GROUP, SHOE_HEIGHT_GROUP, TOE_POINT_GROUP, SOLE_LEVEL_GROUP, SHOE_PITCH_GROUP)
AUTO_MORPH_GROUPS = (GLOVE_SIZE_GROUP, HAND_SHAPE_GROUP) + SHOE_MORPH_GROUPS
MORPH_GROUPS = {GLOVE_SIZE_GROUP: 'glove_size', HAND_SHAPE_GROUP: 'hand_shape', BOOT_TOPS_GROUP: 'boot_top', BOOT_TOP_FIT_GROUP: 'boot_top_fit', KNEE_SIZE_GROUP: 'knee_cop',
                SHOE_FIT_GROUP: 'shoe_fit', SHOE_HEIGHT_GROUP: 'shoe_height', TOE_POINT_GROUP: 'toe_point', SOLE_LEVEL_GROUP: 'sole_level', SHOE_PITCH_GROUP: 'shoe_pitch'}
# Slider value 0..100 -> morph weight = value / 100 * gain (user 2026-12-06: Boot tops has twice the range, app-side, no layer rebuild: 100 = weight 2,
# 50 = the old 100; user 2026-12-19: Boot top fit also uses gain 2 so 50 = cleared, 100 = 2x). Mirrors MORPH_GAIN in web/amount_groups.js; ready.json records it as `amount_gain` (values stay the SLIDER values).
MORPH_GAIN = {GLOVE_SIZE_GROUP: 1, HAND_SHAPE_GROUP: 1, BOOT_TOPS_GROUP: 2, BOOT_TOP_FIT_GROUP: 2, KNEE_SIZE_GROUP: 1,
              SHOE_FIT_GROUP: 1, SHOE_HEIGHT_GROUP: 1, TOE_POINT_GROUP: 1, SOLE_LEVEL_GROUP: 1, SHOE_PITCH_GROUP: 1}
SLOT_GROUP = {'torso': 'body', 'lower_arm.l': 'gloves', 'lower_arm.r': 'gloves', 'lower_leg.l': 'boots', 'lower_leg.r': 'boots', 'outfit': 'outfit',
              # the glove pair bent onto the game hand (user 2026-12-01, `Fit glove hands`): the same Amount as the plain gloves
              'lower_arm_handfit.l': 'gloves', 'lower_arm_handfit.r': 'gloves',
              # ... and the boot pair moved onto the game foot (`Fit boot feet`)
              'lower_leg_footfit.l': 'boots', 'lower_leg_footfit.r': 'boots'}
# the optional glove variant slots of an armour `right_gauntlet_boot` build -> the plain slot each replaces when the race's Fit glove hands is on
HAND_FIT_SLOTS = {'lower_arm.r': 'lower_arm_handfit.r', 'lower_arm.l': 'lower_arm_handfit.l'}
# ... and the boot variant slots (only a race with legs has them) -> the plain slot each replaces when the race's Fit boot feet is on
FOOT_FIT_SLOTS = {'lower_leg.r': 'lower_leg_footfit.r', 'lower_leg.l': 'lower_leg_footfit.l'}
VARIANT_SLOTS = HAND_FIT_SLOTS | FOOT_FIT_SLOTS      # (plain slot -> variant slot; every variant name is unique)
# The Shoulders slider (user 2026-12-03; DESIGN_PHASE3.md L): a race whose SHOWN main layer (an outfit's outfit / outfit_above_* layer, an armour's
# torso) was built with the second morph target 'fill_shoulders' (tools/layers/layers.py SHOULDER_SPLIT_RACES: the gnome) has one more amount group,
# 'shoulders', for the shoulder + neck region; every other race keeps exactly the groups of AMOUNT_GROUPS (`amount_groups`). An approval from before
# the split has no 'shoulders' value: the region then moved with the main group, so that value counts as the frozen one (`frozen_amount`).
SHOULDER_GROUP = 'shoulders'
SHOULDER_MAIN = {'outfit': 'outfit', 'legacy': 'outfit', 'armour': 'body'}
DEFAULT_AMOUNT = 0          # an unsaved Amount starts at 0 (user 2026-11-28; was 100), the same default as aligned.js
# join -> (the outfit layer above it, the limb slot of the shoes below it): tools/layers/layers.py ABOVE / BELOW
SHOE_JOINS = {'knee': ('outfit_above_knee', 'lower_leg'), 'ankle': ('outfit_above_ankle', 'foot')}
# The outfit hand joins (user 2026-12-03; tools/layers/layers.py ARM_END_SLOTS, DESIGN_PHASE3.md M): an outfit build whose `metrics.hands.active`
# is true ends its outfit layers at the game body's elbow rings; the arm ends shown with them come from the Hands box per race (`hand_pieces`)
FOREARM_GEN, HAND_GEN = ('forearm_gen.r', 'forearm_gen.l'), ('hand_gen.r', 'hand_gen.l')
ARM_END_SLOTS = FOREARM_GEN + HAND_GEN
HAND_JOINS = decisions.HAND_JOINS
# "Arm ends from" (user 2026-12-10; tools/layers/layers.py ARM_END_MIRRORED, build contract 4): the arm ends of the OTHER side, each the reflection
# of an arm end. from -> {side worn on: (forearm slot, hand slot)}; the side the choice names keeps its own forearm_gen / hand_gen
ARM_END_FROM = {'right': {'l': ('forearm_gen_fromr.l', 'hand_gen_fromr.l')}, 'left': {'r': ('forearm_gen_froml.r', 'hand_gen_froml.r')}}
ARM_END_MIRROR_SLOTS = tuple(slot for sides in ARM_END_FROM.values() for pair in sides.values() for slot in pair)


def saved_amount(dec: dict, race: str, group: str) -> int | None:
    """The SAVED Amount of a race and group (pipeline_v2.json `amount`), or None when none is saved (the automatic value is shown). `gloves` /
    `boots` without a value of their own take a `limbs` value from before the split (also in a frozen approval map)."""
    groups = dec['amount'].get(race)
    value = groups.get(group) if isinstance(groups, dict) else None
    if value is None and group in LIMB_GROUPS and isinstance(groups, dict):
        value = groups.get(LEGACY_LIMBS)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def amount_of(dec: dict, race: str, group: str) -> int:
    """The saved Amount, else DEFAULT_AMOUNT (no automatic value: used for the frozen approval maps, which always hold every group)."""
    value = saved_amount(dec, race, group)
    return DEFAULT_AMOUNT if value is None else value


def auto_value(auto: dict | None, race: str, group: str) -> int | None:
    """The automatic Amount of a race and group from `auto_amounts` (None: no inside curve, an old build)."""
    entry = ((auto or {}).get(race) or {}).get(group)
    return entry['value'] if isinstance(entry, dict) and isinstance(entry.get('value'), int) else None


def effective_amount(dec: dict, auto: dict | None, race: str, group: str) -> int:
    """The Amount the app shows and uses (user 2026-12-02): the saved one, else the automatic one (`auto_amounts`), else DEFAULT_AMOUNT."""
    value = saved_amount(dec, race, group)
    if value is None:
        value = auto_value(auto, race, group)
    return DEFAULT_AMOUNT if value is None else value


def frozen_amount(frozen: dict, race: str, group: str, kind: str) -> int:
    """The Amount of a race and group in a FROZEN approval map ({'amount': {race: {group: value}}}): `amount_of`, except that a 'shoulders'
    value the approval does not have (approved before the shoulder split) is the approved value of the kind's main group (SHOULDER_MAIN)."""
    if group == SHOULDER_GROUP and saved_amount(frozen, race, group) is None:
        return amount_of(frozen, race, SHOULDER_MAIN.get(kind, 'outfit'))
    return amount_of(frozen, race, group)


def slot_group(kind: str, slot: str) -> str:
    """The Amount group of a layer slot of a set of `kind`: an outfit's lower_leg.* / foot.* are its shoes, every other outfit slot `outfit`."""
    if kind == 'outfit':
        return 'shoes' if slot.startswith(('lower_leg.', 'foot.')) else 'outfit'
    return SLOT_GROUP.get(slot, 'outfit')


def shoes_state(dec: dict, race: str, rec: dict | None) -> dict | None:
    """`item.shoes[race]` of an outfit unit's build record (builds.unit_build), or None when the build has no shoe joins: a race without
    legs (the gnome) or a build from before 2026-11-28 (contract 1: the single full `outfit` layer is shown, as before, until it is rebuilt).
      joins     {join: {"outfit": the outfit-above-join layer exists, "own": this set's own shoe pair exists at that join}}
      auto      {join, source, reason}: the builder's default (layers.pick_shoes: `metrics.shoes`), `own` or `bare` (barefoot)
      saved     the user's choice in pipeline_v2.json `shoes` ({join, source}), or None
      choice    what is shown: `saved` when its join is built, else `auto`; `own` without own shoes at that join becomes `bare`
    A donor (`set:<name>`) is resolved by the client from GET /api/v2/layers and by actions.approve_aligned when it is approved."""
    slots = rec.get('slots') if rec and rec.get('status') in builds.BUILT else None
    if not slots:
        return None
    joins = {join: {'outfit': above in slots, 'own': f'{low}.l' in slots and f'{low}.r' in slots} for join, (above, low) in SHOE_JOINS.items()}
    built = [join for join in ('ankle', 'knee') if joins[join]['outfit']]
    if not built:
        return None
    measured = (rec.get('metrics') or {}).get('shoes')
    measured = measured if isinstance(measured, dict) else {}
    join = measured.get('join') if measured.get('join') in built else built[0]
    auto = {'join': join, 'source': 'own' if joins[join]['own'] and not measured.get('barefoot') else 'bare',
            'reason': str(measured.get('reason') or '')[:300] or None}
    saved = dec['shoes'].get(race)
    saved = dict(saved) if isinstance(saved, dict) and decisions.shoe_choice_problem(saved) is None else None
    choice = dict(saved) if saved and saved['join'] in built else {'join': auto['join'], 'source': auto['source']}
    if choice['source'] == 'own' and not joins[choice['join']]['own']:
        choice['source'] = 'bare'
    if choice.get('bare_shin') and (choice['join'] != 'knee' or not choice['source'].startswith('set:')):
        choice.pop('bare_shin', None)
    return {'joins': joins, 'auto': auto, 'saved': saved, 'choice': choice}


def skin_filled(rec: dict | None, slot: str) -> bool:
    """Does this build say the game skin already bridges the shin in `slot` (a knee / ankle shoe slot)? The layer builder's `skinfill` (user
    2026-12-10; build.json `metrics.skinfill`: true, or {slot: truthy}). Builds made before it have no such key: the composition then draws the race's
    bare lower leg under another outfit's knee-join shoes (aligned.js, mix.js, ready.json `shoes.bare_under`). build.json carries no per-slot
    ring_edges_joined (it stays in the layer notes), so this flag is the only data-driven switch."""
    value = ((rec or {}).get('metrics') or {}).get('skinfill')
    return bool(value.get(slot)) if isinstance(value, dict) else bool(value)


def hand_pieces(choice: dict, own: set | dict, bare: set | dict) -> list[list[str]]:
    """[[slot, 'own' | 'bare'], ...]: the arm-end layers shown with an outfit layer that ends at the elbows (`choice` = {join, game[, from]}; `own`
    = the unit build's slots, `bare` = the race's bare build's slots), per side right then left:
      Game hands, wrist   own forearm_gen.<s> (when built: a long sleeve can leave none) + bare hand.<s> (own hand_gen.<s> when the bare build
                          has no hand layers: built before the hand joins)
      Game hands, elbow   bare lower_arm.<s> (the game forearm + hand)
      own hands           own forearm_gen.<s> (when built) + own hand_gen.<s> (bare hand.<s> when it was not built)
    `from` right | left (user 2026-12-10, "Arm ends from"; absent = Own): the OTHER side's own pieces are the reflections of that arm's
    (ARM_END_FROM: from right, the left arm shows forearm_gen_fromr.l / hand_gen_fromr.l), still source 'own' (slots of the same unit build).
    The client (aligned.js handPieces) applies the same rule."""
    out = []
    mirrored = ARM_END_FROM.get(choice.get('from'), {})
    for s in 'rl':
        fore, hand = mirrored.get(s, (f'forearm_gen.{s}', f'hand_gen.{s}'))
        if choice.get('game') and choice.get('join') == 'elbow':
            if f'lower_arm.{s}' in bare:
                out.append([f'lower_arm.{s}', 'bare'])
            continue
        if fore in own:
            out.append([fore, 'own'])
        if choice.get('game') and f'hand.{s}' in bare:
            out.append([f'hand.{s}', 'bare'])
        elif hand in own:
            out.append([hand, 'own'])
        elif f'hand.{s}' in bare:
            out.append([f'hand.{s}', 'bare'])
    return out


def hands_state(dec: dict, race: str, rec: dict | None, bare_slots: set | dict | None = None) -> dict | None:
    """`item.hands[race]` of an outfit unit's build record (builds.unit_build; user 2026-12-03, the Hands box), or None when the build has no
    hand joins (`metrics.hands.active` is not true: a build from before 2026-12-03 shows its single layer with its own hands, a mirrored unit
    keeps its Mirror hand join, a body without arms):
      auto       {join, game: true, reason}: the builder's pick (layers.pick_hands: `metrics.hands`), Game hands on
      saved      the user's choice in pipeline_v2.json `hands` ({join: auto | wrist | elbow, game[, from: right | left]}), or None
      choice     what is shown: {join: wrist | elbow, game} (the saved one; its join 'auto' and an unsaved race take the builder's join, an
                 unsaved race Game hands on), with `from` only when it is saved and the build has that arm's reflections (else Own: no key)
      frozen     the choice the Aligned approval froze (None before it)
      own        {slot: true} of the arm-end slots the build has (forearm_gen.r/.l, hand_gen.r/.l and, built since 2026-12-10, their reflections)
      from_sides {right, left: bool}: the build has reflections of that arm's ends ("Arm ends from" offers it; both false = no control)
      bare_hands the race's bare build has hand.l/.r (built since the hand joins)
      pieces     hand_pieces(choice, own, bare_slots): the arm-end layers shown"""
    slots = rec.get('slots') if rec and rec.get('status') in builds.BUILT and isinstance(rec.get('slots'), dict) else None
    measured = ((rec or {}).get('metrics') or {}).get('hands') if slots else None
    if not isinstance(measured, dict) or measured.get('active') is not True:
        return None
    bare = set(bare_slots or ())
    join = measured.get('join') if measured.get('join') in HAND_JOINS else 'wrist'
    auto = {'join': join, 'game': True, 'reason': str(measured.get('reason') or '')[:300] or None}
    saved = dec['hands'].get(race)
    saved = dict(saved) if isinstance(saved, dict) and decisions.hand_choice_problem(saved) is None else None
    choice = {'join': join if not saved or saved['join'] == 'auto' else saved['join'], 'game': True if not saved else saved['game']}
    from_sides = {side: any(slot in slots for pair in sides.values() for slot in pair) for side, sides in ARM_END_FROM.items()}
    if saved and from_sides.get(saved.get('from')):
        choice['from'] = saved['from']
    approval = dec['aligned_approval']
    frozen = (approval.get('hands') or {}).get(race) if approval and isinstance(approval.get('hands'), dict) else None
    own = {slot: True for slot in ARM_END_SLOTS + ARM_END_MIRROR_SLOTS if slot in slots}
    return {'auto': auto, 'saved': saved, 'choice': choice, 'frozen': dict(frozen) if isinstance(frozen, dict) else None, 'own': own,
            'from_sides': from_sides, 'bare_hands': all(f'hand.{s}' in bare for s in 'lr'), 'pieces': hand_pieces(choice, own, bare)}


def _bare_slots(info: dict, race: str) -> set:
    """The slots of the race's published bare build in this derivation (empty when there is none)."""
    snap = (info.get('bare_snaps') or {}).get(race)
    ptr = snap[0] if snap else None
    return set(ptr.get('slots') or {}) if isinstance(ptr, dict) else set()


def hands_of_set(info: dict) -> dict:
    """`{race: hands_state}` of an outfit set (empty for every other kind and before the 3D approval; a race whose build has no hand joins has no entry)."""
    if info.get('kind') != 'outfit' or not info.get('locked'):
        return {}
    out = {}
    for race in info['races']:
        state = hands_state(info['decisions'], race, info['builds'].get(f'{race}/outfit'), _bare_slots(info, race))
        if state:
            out[race] = state
    return out


def shoes_of_set(info: dict) -> dict:
    """`{race: shoes_state}` of an outfit set (empty for every other kind and before the 3D approval)."""
    if info.get('kind') != 'outfit' or not info.get('locked'):
        return {}
    out = {}
    for race in info['races']:
        state = shoes_state(info['decisions'], race, info['builds'].get(f'{race}/outfit'))
        if state:
            out[race] = state
    return out


def _number(value: object) -> float | int | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _fit_state(key: str, variants: dict, what: str, dec: dict, race: str, rec: dict | None) -> tuple[dict, dict]:
    """The part of a Fit glove hands / Fit boot feet state both share (`key` = 'hand_fit' | 'foot_fit', `variants` = {plain slot: variant slot},
    `what` = 'gloves' | 'boots'): returns (state, the build's `metrics.<key>` as a dict):
      on         the EFFECTIVE checkbox (user 2026-12-02: on by default): the saved value (pipeline_v2.json `<key>`, true / false), else
                 `available` (a race with no saved choice uses the fitted pair whenever its build has it)
      saved      the saved value (true / false), or None when nothing is saved (the default)
      frozen     the value the Aligned approval froze (None before it, or when it froze none for this race)
      available  the published build has the variant pair (a build from before the feature, or one whose fit was skipped, has not)
      status / reason   from the build's `metrics.<key>` ('ok' | 'skipped' | None for a build without the metric)"""
    ok = bool(rec) and rec.get('status') in builds.BUILT
    slots = rec.get('slots') if ok and isinstance(rec.get('slots'), dict) else {}
    measured = ((rec or {}).get('metrics') or {}).get(key)
    measured = measured if isinstance(measured, dict) else {}
    approval = dec['aligned_approval']
    frozen = approval.get(key) if approval and isinstance(approval.get(key), dict) else {}
    available = bool(slots) and all(variant in slots for variant in variants.values())
    reason = measured.get('reason')
    if not available and not reason:
        reason = f'rebuild to get the {"hand" if key == "hand_fit" else "foot"}-fitted {what}' if ok else 'the gauntlet build is not published'
    saved = dec[key].get(race)
    saved = saved if isinstance(saved, bool) else None
    state = {'on': saved if saved is not None else available, 'saved': saved, 'frozen': frozen.get(race) if isinstance(frozen.get(race), bool) else None,
             'available': available, 'status': measured.get('status') if measured.get('status') in ('ok', 'skipped') else None,
             'reason': str(reason)[:300] if reason else None}
    return state, measured


def _auto_hand_fit(measured: dict, available: bool) -> bool:
    """Automatic default for Fit glove hands (user 2026-12-14): on when the hand-fitted pair exists and actually lands cleanly on the game hand;
    off when the rotation hit its 25 deg cap, left > 18 mm residual centre offset, or moved the hand further off than before (e.g. bulky orc
    gauntlets where the wrist bend misses the fist; 40/40 on the user's saved choices)."""
    if not available:
        return False
    if measured.get('capped') is True:
        return False
    after = _number(measured.get('centre_offset_mm_after'))
    before = _number(measured.get('centre_offset_mm_before'))
    if after is not None and after > 18.0:
        return False
    if after is not None and before is not None and after > before + 0.5:
        return False
    return True


def hand_fit_state(dec: dict, race: str, rec: dict | None) -> dict:
    """`item.hand_fit[race]` of an armour set's `right_gauntlet_boot` build record (builds.unit_build; user 2026-12-01, Fit glove hands): the
    `_fit_state` fields for the glove pair `lower_arm_handfit.r/.l`, from the build's `metrics.hand_fit` also angle_deg / capped, and
    slots = {plain slot: variant slot} the own gloves are taken from when it is on and available. Default (user 2026-12-14): `_auto_hand_fit`."""
    state, measured = _fit_state('hand_fit', HAND_FIT_SLOTS, 'gloves', dec, race, rec)
    auto_on = _auto_hand_fit(measured, state['available'])
    if state['saved'] is None:
        state['on'] = auto_on
    capped = measured.get('capped')
    return state | {'auto': auto_on, 'angle_deg': _number(measured.get('angle_deg')), 'capped': capped if isinstance(capped, bool) else None,
                    'slots': dict(HAND_FIT_SLOTS) if state['available'] else {}}


def foot_fit_state(dec: dict, race: str, rec: dict | None) -> dict:
    """`item.foot_fit[race]` of an armour set's `right_gauntlet_boot` build record (user 2026-12-01, Fit boot feet): the `_fit_state` fields for
    the boot pair `lower_leg_footfit.r/.l` and slots (as hand_fit_state), and from the build's `metrics.foot_fit` a short summary for the tooltip:
    yaw_deg (the turn about the ankle), shift_mm (the move along + across the foot), stretch (the lengthening factor), capped (the limits the fit
    hit, a list of names) and foot_out_pct = {before, after} (the share of the game foot outside the boot)."""
    state, measured = _fit_state('foot_fit', FOOT_FIT_SLOTS, 'boots', dec, race, rec)
    along, across = _number(measured.get('along_mm')), _number(measured.get('across_mm'))
    capped, out = measured.get('capped'), measured.get('foot_out_pct')
    return state | {'yaw_deg': _number(measured.get('yaw_deg')),
                    'shift_mm': round(math.hypot(along, across), 1) if along is not None and across is not None else None,
                    'stretch': _number(measured.get('stretch')),
                    'capped': [str(c) for c in capped] if isinstance(capped, list) else None,
                    'foot_out_pct': {k: _number(out.get(k)) for k in ('before', 'after')} if isinstance(out, dict) else None,
                    'slots': dict(FOOT_FIT_SLOTS) if state['available'] else {}}


def _race_has_legs(race: str) -> bool:
    """The race's game body has both lower legs (the boot foot fit exists only there; the gnome has none). False for a race with no body cache."""
    try:
        return len(builds.lb().body_leg_sides(race)) == 2
    except (ValueError, OSError):
        return False


def hand_fit_of_set(info: dict) -> dict:
    """`{race: hand_fit_state}` of an armour set with a `right_gauntlet_boot` module (empty for every other set and before the 3D approval)."""
    if info.get('kind') != 'armour' or not info.get('locked') or 'right_gauntlet_boot' not in info.get('modules', []):
        return {}
    return {race: hand_fit_state(info['decisions'], race, info['builds'].get(f'{race}/right_gauntlet_boot')) for race in info['races']
            if f'{race}/right_gauntlet_boot' in info['builds']}


def foot_fit_of_set(info: dict) -> dict:
    """`{race: foot_fit_state}` like `hand_fit_of_set`, only for the races whose game body has legs (a race without them has no boots to fit and no entry)."""
    if info.get('kind') != 'armour' or not info.get('locked') or 'right_gauntlet_boot' not in info.get('modules', []):
        return {}
    return {race: foot_fit_state(info['decisions'], race, info['builds'].get(f'{race}/right_gauntlet_boot')) for race in info['races']
            if f'{race}/right_gauntlet_boot' in info['builds'] and _race_has_legs(race)}


def _race_has_arms(race: str) -> bool:
    """The race's game body has both whole arms (upper arm, forearm, hand): the outfit hand joins and the arm fit exist only there."""
    try:
        return len(builds.lb().body_arm_sides(race)) == 2
    except (ValueError, OSError):
        return False


def hand_align_on(dec: dict, race: str) -> bool:
    """The SAVED "Align arms by hand" choice of a race (pipeline_v2.json `hand_align` = {race: true}; user 2026-12-10, default off)."""
    return dec.get('hand_align', {}).get(race) is True


def hand_align_frozen(dec: dict, race: str) -> bool | None:
    """The choice the Aligned approval froze for a race (`aligned_approval.hand_align`): None without an approval; False for an approval that
    names no value for the race (made before 2026-12-10, or the race had no such choice then: it approved the normal build)."""
    approval = dec.get('aligned_approval')
    if not approval:
        return None
    frozen = approval.get('hand_align') if isinstance(approval.get('hand_align'), dict) else {}
    return frozen.get(race) is True


def hand_align_possible(unit: dict, approved: dict | None) -> bool:
    """An approved unit can have the hand-aligned variant build: an `outfit` module (unmirrored or 3D-mirrored), a race with both arms."""
    return unit.get('module') == 'outfit' and isinstance(approved, dict) and _race_has_arms(unit['race'])


def build_records(info: dict, key: str) -> list[tuple[str | None, dict]]:
    """[(variant, build record)] of an approved unit: its normal build (variant None) and, only while the race's "Align arms by hand" is
    on, its hand-aligned variant build (builds.HAND). `info['builds'][key]` is the one of them that is SHOWN (`_unit_builds`); the rebuild and
    stale logic works on every record of this list, so a variant build is never built, rebuilt or reported for a race whose choice is off."""
    parts = (info.get('build_parts') or {}).get(key)
    if parts:
        out = [(None, parts['normal']), (builds.HAND, parts[builds.HAND])]
    else:
        rec = source_record(info, key)
        out = [(None, rec)] if rec else []
    # + the unit's STITCH PACK (user 2026-12-11; `_unit_builds`, limb_parts): every unit whose layer build has limb pieces, whatever the
    # races' Stitch methods are (it is built automatically, so the menu switches at once)
    pack = ((info.get('limb_parts') or {}).get(key) or {}).get('pack')
    return out + ([(builds.PACK, pack)] if pack else [])


# ------------------------------------------------------------------------------------------------ Mirror in Aligned (user 2026-12-10)

def source_record(info: dict, key: str) -> dict | None:
    """The record of the unit's LAYER BUILD that is shown (its normal build, or its hand-aligned variant): `info['builds'][key]`, except
    where a Mirror in Aligned build is shown instead (`_unit_builds`): then the build it was mirrored from. Everything that is about the layer
    builder's own publication (rebuilds, the stale scan, a shoe donor's pointer) reads this one."""
    part = (info.get('mirror_parts') or {}).get(key)
    if part:
        return part['source']
    limb = (info.get('limb_parts') or {}).get(key)         # (a unit whose limb pieces are stitched / baked: the record before that overlay)
    return limb['base'] if limb else (info.get('builds') or {}).get(key)


def aligned_mirror_choice(dec: dict, race: str) -> dict | None:
    """The SAVED Mirror in Aligned choice of a race (pipeline_v2.json `aligned_mirror` = {race: {side?, legs?, arms?, snap}}), None = not mirrored."""
    choice = dec.get('aligned_mirror', {}).get(race)
    if not isinstance(choice, dict):
        return None
    return {k: choice[k] for k in ('side', 'legs', 'arms', 'snap') if k in choice}


def aligned_mirror_frozen(dec: dict, race: str) -> dict | bool | None:
    """What the Aligned approval froze for a race (`aligned_approval.mirror`): None without an approval; False = it approved the unmirrored
    build (also every approval from before 2026-12-10); else {side, snap, build_id} (the mirror build it names)."""
    approval = dec.get('aligned_approval')
    if not approval:
        return None
    frozen = approval.get('mirror') if isinstance(approval.get('mirror'), dict) else {}
    return dict(frozen[race]) if isinstance(frozen.get(race), dict) else False


def aligned_mirror_possible(unit: dict, approved: dict | None) -> bool:
    """An approved unit can be mirrored in Aligned: an `outfit` module that is NOT mirrored in 3D (that one is mirrored by its layer build)."""
    return unit.get('module') == 'outfit' and isinstance(approved, dict) and not approved.get('mirror')


def _mirror_record(root: Path, unit: dict, source: dict, choice: dict, frozen: object) -> dict:
    """The state of the mirror build of the shown layer build `source` with `choice`:
      status   published (it is there) | outdated (there, made by older mirror code: shown, made again by the lane) | queued | building |
               failed (the lane's) | none (not made yet: the lane makes it) | waiting (the source layer build is not published)
    A build the Aligned approval froze is never `outdated` (it is not replaced under an approval)."""
    mod = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
    lod, variant = source.get('lod'), source.get('variant')
    rec = {'status': 'none', 'build_id': None, 'slots': {}, 'warnings': [], 'metrics': {}, 'error': None, 'module': str(mod), 'lod': lod,
           'variant': variant, 'choice': dict(choice)}
    if not source.get('build_id') or source['status'] not in builds.BUILT:
        return rec | {'status': 'waiting'}
    try:
        ptr = builds.mirror_build(mod, lod, variant, choice, source['build_id'])
        if ptr:
            outdated = builds.mirror_outdated(ptr, builds.pointer_at(mod, lod, variant=variant), choice) and \
                not (isinstance(frozen, dict) and frozen.get('build_id') == ptr['build_id'])
            rec |= {'status': 'outdated' if outdated else 'published', 'build_id': ptr['build_id'], 'slots': builds.slot_urls(root, mod / 'layers', ptr),
                    'warnings': [str(w) for w in ptr.get('warnings') or []], 'metrics': ptr.get('metrics') if isinstance(ptr.get('metrics'), dict) else {}}
        job = mirror_lane.state(mod, lod, variant, choice, source['build_id'])
        if job and (not ptr or job['status'] != 'failed'):
            rec |= {'status': job['status'] if not ptr else rec['status'], 'error': job.get('error')}
    except (OSError, ValueError) as exc:
        rec |= {'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'[:300]}
    return rec


def aligned_mirror_state(info: dict, race: str) -> dict | None:
    """`item.aligned_mirror[race]` of an outfit set (user 2026-12-10, the Aligned modal's per-race Mirror control), or None when the race has no
    approved outfit unit:
      possible   false = the unit is mirrored in 3D (`in_3d` = that choice): the control is read-only ("Mirrored in 3D")
      choice     the saved choice {side, snap} | None (pipeline_v2.json `aligned_mirror`)
      shown      the layers shown ARE the mirror build of the choice (the unmirrored build is shown until it is published)
      status     of the mirror build while a side is chosen: published | outdated | queued | building | failed | none | waiting; None without
      build_id   the mirror build's id (when published), `source_build_id` the layer build it mirrors
      error      of a failed mirror build
      frozen     what the Aligned approval froze: None (no approval) | False (unmirrored) | {side, snap, build_id}
      snap_default / snap_max / snap_step   the centre snap slider (% of the body height)"""
    key = f'{race}/outfit'
    unit = next((u for u in info['units'] if u['race'] == race and u['module'] == 'outfit'), None)
    approved = ((info['decisions']['lod_approval'] or {}).get('units') or {}).get(key)
    if not unit or key not in info['builds'] or not isinstance(approved, dict):
        return None
    lm = builds.lmir()
    dec = info['decisions']
    state = {'possible': True, 'in_3d': None, 'choice': None, 'shown': False, 'status': None, 'build_id': None,
             'source_build_id': (source_record(info, key) or {}).get('build_id'), 'error': None, 'frozen': aligned_mirror_frozen(dec, race),
             'snap_default': lm.SNAP_DEFAULT, 'snap_max': lm.SNAP_MAX, 'snap_step': lm.SNAP_STEP}
    if not aligned_mirror_possible(unit, approved):
        return state | {'possible': False, 'in_3d': approved.get('mirror'), 'frozen': None}
    part = (info.get('mirror_parts') or {}).get(key)
    if not part:
        return state
    mrec = part['mirror']
    return state | {'choice': dict(mrec['choice']), 'shown': bool(info['builds'][key].get('aligned_mirror')), 'status': mrec['status'],
                    'build_id': mrec.get('build_id'), 'error': mrec.get('error')}


def aligned_mirror_of_set(info: dict) -> dict:
    """`{race: aligned_mirror_state}` of an outfit set (empty for every other kind and before the 3D approval)."""
    if info.get('kind') != 'outfit' or not info.get('locked'):
        return {}
    out = {}
    for race in info['races']:
        state = aligned_mirror_state(info, race)
        if state:
            out[race] = state
    return out


def _aligned_mirror_changed(dec: dict, races: list[str]) -> bool:
    """The saved Mirror in Aligned choice differs from what the Aligned approval froze (side or snap; an approval without one froze none)."""
    for race in races:
        frozen = aligned_mirror_frozen(dec, race)
        if frozen is None:
            continue
        was = {k: frozen[k] for k in ('side', 'legs', 'arms', 'snap') if k in frozen} if frozen else None
        if was != aligned_mirror_choice(dec, race):
            return True
    return False


def hand_align_state(info: dict, race: str) -> dict | None:
    """`item.hand_align[race]` of an outfit set (user 2026-12-10, the Hands box's "Align arms by hand" checkbox; default off), or None when the
    race's outfit unit cannot have the variant (mirrored, no arms, not approved in 3D):
      on         the saved choice (pipeline_v2.json `hand_align`)
      shown      the layers shown ARE the hand-aligned build (on, and that build is published; the normal one is shown until then)
      status     of the hand-aligned build while on: published | stale | queued | building | failed | cancelled | damaged | none; None while off
      build_id   the hand-aligned build's id (when published), `normal_build_id` the normal build's
      error, task, queue   of the hand-aligned build's task (as in a unit's build record)
      frozen     the value the Aligned approval froze (None before it)
      arm_fit    {side: {mode, hand_offset_mm, label_hand_offset_mm, hand_fallback}} of the hand-aligned build (its `metrics.arm_fit`)"""
    key = f'{race}/outfit'
    unit = next((u for u in info['units'] if u['race'] == race and u['module'] == 'outfit'), None)
    approved = ((info['decisions']['lod_approval'] or {}).get('units') or {}).get(key)
    if not unit or key not in info['builds'] or not hand_align_possible(unit, approved):
        return None
    dec = info['decisions']
    on = hand_align_on(dec, race)
    parts = (info.get('build_parts') or {}).get(key)
    state = {'on': on, 'shown': False, 'status': None, 'build_id': None, 'normal_build_id': (source_record(info, key) or {}).get('build_id'), 'error': None,
             'task': None, 'queue': None, 'frozen': hand_align_frozen(dec, race), 'arm_fit': None}
    if not on or not parts:
        return state
    vrec, normal = parts[builds.HAND], parts['normal']
    sides = ((vrec.get('metrics') or {}).get('arm_fit') or {}).get('sides')
    return state | {'shown': info['builds'][key].get('variant') == builds.HAND, 'status': vrec['status'], 'build_id': vrec.get('build_id'),
                    'normal_build_id': normal.get('build_id'), 'error': vrec.get('error'), 'task': vrec.get('task'), 'queue': vrec.get('queue'),
                    'arm_fit': {s: {k: n.get(k) for k in ('mode', 'hand_offset_mm', 'label_hand_offset_mm', 'hand_fallback', 'status') if n.get(k) is not None}
                                for s, n in sides.items() if isinstance(n, dict)} if isinstance(sides, dict) else None}


def hand_align_of_set(info: dict) -> dict:
    """`{race: hand_align_state}` of an outfit set (empty for every other kind and before the 3D approval; no entry for a race that cannot have it)."""
    if info.get('kind') != 'outfit' or not info.get('locked'):
        return {}
    out = {}
    for race in info['races']:
        state = hand_align_state(info, race)
        if state:
            out[race] = state
    return out


# --------------------------------------------------------------------------- Stitch and Decimate of the limb pieces (user 2026-12-11)
# DESIGN_PHASE3.md section X. Per race, for the LIMB PIECES only (builds.LIMB_SLOTS: an armour set's gloves / boots, an outfit's shoes):
#   Stitch    Current (weld) | strip | socket | garment: the limb slots come from the unit's STITCH PACK (builds.PACK: one extra build per
#             unit with limb pieces, made automatically, holding the pieces of all three methods), so the menu switches at once
#   Decimate  {ratio, distance_mm, skin_only}: the limb slots come from the BAKE of the pieces they would come from otherwise
# Order: layer build (normal / hand-aligned) -> Mirror in Aligned -> Stitch (limb slots only) -> Decimate bake (limb slots only). The record
# of the unit stays its layer build's (status, build id, task: what gets rebuilt); only `slots` of the limb slots change, and `limbs` says
# where they come from.

LIMB_MODULE = {'armour': 'right_gauntlet_boot', 'outfit': 'outfit'}      # the module of a set kind that holds the limb pieces


STITCH_DEFAULT = 'strip'       # default Stitch method for unapproved sets with limb pieces (user 2026-12-16: Transition strip)


def stitch_choice(dec: dict, race: str, default: bool = True) -> str | None:
    """The effective Stitch method of a race (`'strip' | 'socket' | 'garment'`, or `None` for Current/weld):
      - an explicit saved value in `pipeline_v2.json` `stitch` always wins (`'weld'` -> `None`),
      - otherwise a Completed set keeps what `aligned_approval` froze (`None` for older weld approvals),
      - otherwise an unapproved set defaults to `STITCH_DEFAULT` (`'strip'`) when `default` and stitch packs are enabled."""
    saved = dec.get('stitch', {}).get(race)
    if saved == 'weld':
        return None
    if saved in builds.STITCH_METHODS:
        return saved
    if dec.get('aligned_approval'):
        frozen = stitch_frozen(dec, race)
        return frozen['method'] if isinstance(frozen, dict) else None
    return STITCH_DEFAULT if (default and builds.packs_on()) else None


def stitch_frozen(dec: dict, race: str) -> dict | bool | None:
    """What the Aligned approval froze for a race's Stitch: None without an approval, False = Current (also an approval from before
    2026-12-11), else {method, build_id} (the stitch pack the limb pieces come from)."""
    approval = dec.get('aligned_approval')
    if not approval:
        return None
    frozen = approval.get('stitch') if isinstance(approval.get('stitch'), dict) else {}
    return dict(frozen[race]) if isinstance(frozen.get(race), dict) else False


def decimate_choice(dec: dict, race: str) -> dict | None:
    """The SAVED Decimate choice of a race (pipeline_v2.json `decimate` = {race: {ratio, distance_mm, skin_only}}), None = off."""
    choice = dec.get('decimate', {}).get(race)
    return builds.decimate_choice(choice) if isinstance(choice, dict) else None


def decimate_frozen(dec: dict, race: str) -> dict | bool | None:
    """What the Aligned approval froze for a race's Decimate: None without an approval, False = off, else {ratio, distance_mm, skin_only,
    build_id} (the bake)."""
    approval = dec.get('aligned_approval')
    if not approval:
        return None
    frozen = approval.get('decimate') if isinstance(approval.get('decimate'), dict) else {}
    return dict(frozen[race]) if isinstance(frozen.get(race), dict) else False


def limbs_possible(unit: dict, approved: dict | None) -> bool:
    """An approved unit can have limb pieces to stitch / decimate: an armour `right_gauntlet_boot` unit or an `outfit` unit."""
    return unit.get('module') in builds.LIMB_SLOTS and isinstance(approved, dict)


def _stitch_notes(root: Path, unit: dict, pack: dict, method: str, names: list[str]) -> tuple[list[str], dict, dict]:
    """(bare_under, under, no_op) of the limb slots `names` of `method` in a published stitch pack, from its slot JSONs
    (`<slot>__<method>.json`), its slot map and `metrics.stitch`:
      bare_under  the slots built as garment only (slot JSON `bare_under: true`): something must be drawn under them
      under       {slot: `<slot>_under`}: the pack has the limb under that piece (`<slot>__<method>_under`); a `bare_under` slot without one
                  gets the race's bare limb slot
      no_op       {slot: text}: why the method changed nothing for that piece (`notes.stitch.no_op`)"""
    folder = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module']) / 'layers' / str(pack.get('build_id'))
    made = (pack.get('metrics') or {}).get('stitch')
    made = made if isinstance(made, dict) else {}
    bare_under, under, no_op = [], {}, {}
    for slot in names:
        key = builds.pack_key(slot, method)
        data = builds.read_json(folder / f'{key}.json') or {}
        metric = made.get(key) if isinstance(made.get(key), dict) else {}
        if data.get('bare_under') is True or metric.get('method') == 'garment':
            bare_under.append(slot)
        if builds.pack_key(slot, method, under=True) in (pack.get('slots') or {}):
            under[slot] = f'{slot}{builds.UNDER}'
        notes = data.get('notes') if isinstance(data.get('notes'), dict) else {}
        note = notes.get('stitch') if isinstance(notes.get('stitch'), dict) else {}
        why = note.get('no_op') or metric.get('no_op')
        if why:
            no_op[slot] = str(why)[:300]
    return bare_under, under, no_op


def _with_stitch(root: Path, unit: dict, shown: dict, pack: dict, method: str) -> dict:
    """The shown record of a unit with the `method` pieces of its published stitch pack (and their under-limb pieces, as slots
    `<slot>_under`) in place of its own limb slots; `shown` itself while either is not published or the pack has no piece of that method."""
    if shown['status'] not in builds.BUILT or pack['status'] not in builds.BUILT:
        return shown
    names = [slot for slot in builds.limb_slots(unit['module'], shown['slots']) if builds.pack_key(slot, method) in pack['slots']]
    if not names:
        return shown
    bare_under, under, no_op = _stitch_notes(root, unit, pack, method, names)
    slots = dict(shown['slots']) | {slot: pack['slots'][builds.pack_key(slot, method)] for slot in names} \
        | {name: pack['slots'][builds.pack_key(slot, method, under=True)] for slot, name in under.items()}
    return shown | {'slots': slots,
                    'limbs': {'build_id': pack['build_id'], 'slots': names, 'stitch': {'method': method, 'build_id': pack['build_id']},
                              'decimate': None, 'bare_under': bare_under, 'under': under, 'no_op': no_op,
                              'base_slots': {slot: shown['slots'][slot] for slot in names}}}


def _decimate_record(root: Path, unit: dict, shown: dict, bare_build_id: str | None, choice: dict, frozen: object) -> dict:
    """The state of the Decimate bake of the limb pieces shown (`shown` = the unit's record after Mirror / Stitch) with `choice`:
      status   published | queued | building | failed (the lane's) | none (not baked yet: the lane bakes it) | waiting (the build the
               limb pieces come from, or the race's bare build, is not published) | no_limbs (that build has no limb piece)
      method   the Stitch method of the pieces (None = the unit's own): the bake's source is then the stitch pack
    The bake the Aligned approval froze stays `published` although newer decimate code would give another id (never replaced under an
    approval)."""
    mod = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
    stitched = (shown.get('limbs') or {}).get('stitch')
    method = stitched['method'] if stitched else None
    source_id = stitched['build_id'] if stitched else shown.get('build_id')
    rec = {'status': 'none', 'build_id': None, 'slots': {}, 'stats': {}, 'error': None, 'module': str(mod), 'race': unit['race'], 'choice': dict(choice),
           'method': method, 'source_build_id': source_id, 'bare_build_id': bare_build_id, 'source_slots': {}}
    if shown['status'] not in builds.BUILT or not source_id or not bare_build_id:
        return rec | {'status': 'waiting'}
    try:
        source = builds.build_json(mod, source_id)
        if not source:
            return rec | {'status': 'waiting'}
        names = [(slot, key) for slot, key in builds.decimate_names(source, method) if slot in shown['slots']]
        if not names:
            return rec | {'status': 'no_limbs'}
        rec['source_slots'] = {slot: shown['slots'][slot] for slot, _key in names}
        ptr = builds.decimate_build(mod, source, bare_build_id, choice, method)
        if not ptr and isinstance(frozen, dict) and builds.decimate_choice(frozen) == builds.decimate_choice(choice):
            old = builds.decimate_by_id(mod, frozen.get('build_id'))
            ptr = old if builds.decimate_usable(old, source_id, choice, method) else None
        if ptr:
            made = ptr['decimate'].get('slots')
            made = made if isinstance(made, dict) else {}
            urls = builds.slot_urls(root, mod / 'layers', ptr)
            rec |= {'status': 'published', 'build_id': ptr['build_id'], 'stats': {slot: made.get(key) for slot, key in names},
                    'slots': {slot: urls[key] for slot, key in names if key in urls}}
        else:
            job = decimate_lane.state(mod, source_id, bare_build_id, choice, method)
            if job:
                rec |= {'status': job['status'], 'error': job.get('error')}
    except (OSError, ValueError) as exc:
        rec |= {'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'[:300]}
    return rec


def _with_decimate(unit: dict, shown: dict, drec: dict) -> dict:
    """The shown record of a unit with its limb slots taken from the published bake `drec`; `shown` itself while there is none."""
    if not drec.get('build_id') or shown['status'] not in builds.BUILT:
        return shown
    names = sorted(drec['slots'], key=builds.LIMB_SLOTS[unit['module']].index)
    limbs = shown.get('limbs') or {'slots': names, 'stitch': None, 'bare_under': [], 'under': {}, 'no_op': {},
                                    'base_slots': {slot: shown['slots'][slot] for slot in names}}
    return shown | {'slots': dict(shown['slots']) | drec['slots'],
                    'limbs': limbs | {'build_id': drec['build_id'],
                                      'decimate': dict(drec['choice']) | {'build_id': drec['build_id'], 'source_build_id': drec['source_build_id']}}}


def _limb_unit(info: dict, race: str) -> tuple[str, dict | None, dict | None]:
    """(key, unit, the 3D approval's entry) of the unit of a race that holds the set's limb pieces."""
    module = LIMB_MODULE.get(info.get('kind'))
    key = f'{race}/{module}'
    unit = next((u for u in info['units'] if u['race'] == race and u['module'] == module), None)
    return key, unit, ((info['decisions']['lod_approval'] or {}).get('units') or {}).get(key)


def stitch_state(info: dict, race: str) -> dict | None:
    """`item.stitch[race]` (user 2026-12-11, the Aligned modal's Stitch menu of the race's limb pieces), or None when the race has no approved
    unit with limb pieces:
      unit       the unit key (`<race>/right_gauntlet_boot` | `<race>/outfit`)
      method     the saved method: weld (Current, the default) | strip | socket | garment;  methods = all four, in menu order
      available  the methods that can be shown NOW: weld + the ones the unit's published stitch pack has pieces of
      shown      the limb pieces shown ARE the saved method's (the unit's own welded pieces are shown until the pack is published)
      status     of the unit's stitch pack: published | stale | queued | building | failed | cancelled | damaged | none; None when the
                 unit's layer build has no limb piece (nothing to stitch: a gnome's outfit) or is not published yet
      build_id   the pack's id (when published);  error, task, queue: of its task (as in a unit's build record)
      slots      the limb slots shown from it;  bare_under: the ones built as garment only;  under: {slot: its under-limb slot}
      no_op      {slot: why the method changed nothing for that piece}
      frozen     what the Aligned approval froze: None (no approval) | False (Current) | {method, build_id}"""
    key, unit, approved = _limb_unit(info, race)
    if not unit or key not in info['builds'] or not limbs_possible(unit, approved):
        return None
    dec = info['decisions']
    pack = ((info.get('limb_parts') or {}).get(key) or {}).get('pack')
    method = stitch_choice(dec, race, default=bool(pack))
    state = {'unit': key, 'method': method or 'weld', 'methods': ['weld'] + list(builds.STITCH_METHODS), 'available': ['weld'], 'shown': False,
             'status': None, 'build_id': None, 'error': None, 'task': None, 'queue': None, 'slots': [], 'bare_under': [], 'under': {}, 'no_op': {},
             'frozen': stitch_frozen(dec, race)}
    if not pack:
        return state
    built = pack['status'] in builds.BUILT
    state |= {'status': pack['status'], 'build_id': pack.get('build_id'), 'error': pack.get('error'), 'task': pack.get('task'), 'queue': pack.get('queue'),
              'available': ['weld'] + (list(builds.pack_methods(unit['module'], pack['slots'])) if built else [])}
    limbs = info['builds'][key].get('limbs') or {}
    if method and isinstance(limbs.get('stitch'), dict) and limbs['stitch'].get('method') == method:
        state |= {'shown': True} | {k: limbs.get(k) for k in ('slots', 'bare_under', 'under', 'no_op')}
    return state


def decimate_state(info: dict, race: str) -> dict | None:
    """`item.decimate[race]` (user 2026-12-11, the Aligned modal's Decimate controls of the race's limb pieces), or None when the race has no
    approved unit with limb pieces:
      unit          the unit key
      choice        the saved (= baked, or being baked) choice {ratio, distance_mm, skin_only} | None (off)
      shown         the limb pieces shown ARE the bake of the choice
      status        of the bake while a choice is saved: published | queued | building | failed | none | waiting | no_limbs; None when off
      build_id      the bake's id (when published), `source_build_id` the build its pieces were decimated from
      stats         {slot: {facesBefore, facesAfter}} of the bake
      error         of a failed bake
      source_slots  {slot: url}: the limb pieces BEFORE Decimate (what the modal's live preview decimates)
      skin_only_default   the Skin only default of the unit's kind (off for armour gloves / boots, on for an outfit's shoes)
      min_ratio     the ratio slider's lower end (decimate.js MIN_RATIO)
      frozen        what the Aligned approval froze: None (no approval) | False (off) | {ratio, distance_mm, skin_only, build_id}"""
    key, unit, approved = _limb_unit(info, race)
    if not unit or key not in info['builds'] or not limbs_possible(unit, approved):
        return None
    dec = info['decisions']
    rec = info['builds'][key]
    part = (info.get('limb_parts') or {}).get(key) or {}
    drec = part.get('decimate')
    ok = rec['status'] in builds.BUILT
    state = {'unit': key, 'choice': None, 'shown': False, 'status': None, 'build_id': None, 'error': None, 'stats': {},
             'source_build_id': ((rec.get('limbs') or {}).get('build_id') or rec.get('build_id')) if ok else None,
             'source_slots': {slot: rec['slots'][slot] for slot in builds.limb_slots(unit['module'], rec['slots'])} if ok else {},
             'skin_only_default': unit['module'] == 'outfit', 'min_ratio': decisions.DECIMATE_MIN_RATIO, 'frozen': decimate_frozen(dec, race)}
    if not drec:
        return state
    return state | {'choice': dict(drec['choice']), 'shown': bool((rec.get('limbs') or {}).get('decimate')), 'status': drec['status'],
                    'build_id': drec.get('build_id'), 'error': drec.get('error'), 'stats': drec.get('stats') or {},
                    'source_build_id': drec.get('source_build_id'), 'source_slots': drec.get('source_slots') or {}}


def _limb_states(info: dict, state_of) -> dict:
    if info.get('kind') not in LIMB_MODULE or not info.get('locked'):
        return {}
    out = {}
    for race in info['races']:
        state = state_of(info, race)
        if state:
            out[race] = state
    return out


def stitch_of_set(info: dict) -> dict:
    """`{race: stitch_state}` of a set with limb pieces (empty before the 3D approval; no entry for a race without such a unit)."""
    return _limb_states(info, stitch_state)


def _safe_stitch_same(root: Path, info: dict) -> dict:
    """stitch_same, never failing the item (a damaged slot JSON only loses the hint)."""
    try:
        return stitch_same(root, info)
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def stitch_same(root: Path, info: dict) -> dict:
    """`item.stitch_same` (user 2026-12-12: "the stitch types just look the same"): {race: {method: [pieces it changes nothing on, pieces]}} for
    every Stitch method of a race's published stitch pack, from the pack's slot JSONs (`notes.stitch.no_op`, _stitch_notes), so the menu can
    say which methods would show the same pieces as Current. Only for the item of one set (never in the derivation of every set: it reads the
    slot JSONs of every method). A race without a published pack has no entry."""
    out = {}
    for race in info.get('races') or []:
        key, unit, _approved = _limb_unit(info, race)
        part = (info.get('limb_parts') or {}).get(key) or {}
        pack, base = part.get('pack'), part.get('base') or (info.get('builds') or {}).get(key)
        if not unit or not pack or not base or pack.get('status') not in builds.BUILT or base.get('status') not in builds.BUILT:
            continue
        per = {}
        for method in builds.pack_methods(unit['module'], pack.get('slots') or {}):
            names = [slot for slot in builds.limb_slots(unit['module'], base.get('slots') or {}) if builds.pack_key(slot, method) in pack['slots']]
            if names:
                per[method] = [len(_stitch_notes(root, unit, pack, method, names)[2]), len(names)]
        if per:
            out[race] = per
    return out


def decimate_of_set(info: dict) -> dict:
    """`{race: decimate_state}`, like `stitch_of_set`."""
    return _limb_states(info, decimate_state)


def _limbs_changed(dec: dict, races: list[str]) -> tuple[bool, bool]:
    """(the saved Stitch method, the saved Decimate choice) differs from what the Aligned approval froze, for any of `races`."""
    stitch = decimate = False
    for race in races:
        frozen = stitch_frozen(dec, race)
        if frozen is not None and (frozen['method'] if frozen else None) != stitch_choice(dec, race):
            stitch = True
        frozen = decimate_frozen(dec, race)
        if frozen is not None and (builds.decimate_choice(frozen) if frozen else None) != decimate_choice(dec, race):
            decimate = True
    return stitch, decimate


def limbs_problems(root: Path, units: list[dict], dec: dict) -> list[str]:
    """Why the limb builds the Aligned approval froze do not hold any more (empty = they do; part of the Completed rule): a frozen stitch
    pack must still be THE published stitch pack of its unit, and a frozen bake must still be a valid publication baked from the build the
    approval's limb pieces come from (the frozen pack's pieces of the frozen method, else the unit's approved build)."""
    approval = dec.get('aligned_approval') or {}
    pinned = (dec.get('lod_approval') or {}).get('units') or {}
    approved = approval.get('units') if isinstance(approval.get('units'), dict) else {}
    out = []
    for word in ('stitch', 'decimate'):
        frozen_map = approval.get(word) if isinstance(approval.get(word), dict) else {}
        for race, frozen in sorted(frozen_map.items()):
            unit = next((u for u in units if u['race'] == race and u['module'] in builds.LIMB_SLOTS and f'{race}/{u["module"]}' in approved), None)
            key = f'{race}/{unit["module"]}' if unit else None
            if not unit or unit['status'] != 'reduced' or not isinstance(pinned.get(key), dict) or not isinstance(frozen, dict):
                out.append(f'{word} {race}: no approved unit with limb pieces')
                continue
            mod = builds.module_dir(root, unit['model_set'], unit['job'], race, unit['module'])
            try:
                if word == 'stitch':
                    ptr = builds.pointer_at(mod, pinned[key]['lod'], variant=builds.PACK)
                    if not ptr or ptr['build_id'] != frozen.get('build_id'):
                        out.append(f'stitch {race}: the published stitch pack is not the approved one')
                else:
                    stitched = (approval.get('stitch') or {}).get(race) if isinstance(approval.get('stitch'), dict) else None
                    stitched = stitched if isinstance(stitched, dict) else None
                    source = stitched['build_id'] if stitched else (approved.get(key) or {}).get('build_id')
                    if not builds.decimate_usable(builds.decimate_by_id(mod, frozen.get('build_id')), source, frozen, stitched['method'] if stitched else None):
                        out.append(f'decimate {race}: the approved bake is gone or was baked from another build')
            except (OSError, ValueError) as exc:
                out.append(f'{word} {race}: {type(exc).__name__}: {exc}'[:200])
    for key, frozen in sorted((approval.get('blender_edit') or {}).items()):
        unit = next((u for u in units if f'{u["race"]}/{u["module"]}' == key and key in approved), None)
        if not unit or unit['status'] != 'reduced' or not isinstance(frozen, dict):
            out.append(f'blender_edit {key}: no approved unit')
            continue
        mod = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
        try:
            ptr = builds.blender_edit_by_id(mod, frozen.get('build_id'))
            if not ptr or frozen.get('source_build_id') != (approved.get(key) or {}).get('build_id') or not all(s in ptr['slots'] for s in (frozen.get('slots') or [])):
                out.append(f'blender_edit {key}: the approved custom Blender edit build is missing or invalid')
        except (OSError, ValueError) as exc:
            out.append(f'blender_edit {key}: {type(exc).__name__}: {exc}'[:200])
    return out


def _has_boots(info: dict, race: str) -> bool:
    """An armour race has the `boots` Amount group: its published gauntlet build has boot layers, else (not built yet) its game body has legs
    (an unreadable body cache counts as legs: every race but the gnome has them)."""
    rec = (info.get('builds') or {}).get(f'{race}/right_gauntlet_boot')
    if rec and rec.get('status') in builds.BUILT and isinstance(rec.get('slots'), dict) and rec['slots']:
        return any(slot.startswith('lower_leg') for slot in rec['slots'])
    try:
        return len(builds.lb().body_leg_sides(race)) == 2
    except (ValueError, OSError):
        return True


def _limb_morph(rec: dict | None, group: str) -> dict:
    """{slot: stats} of the slots of a published build whose GLB has the morph target of amount group `group` (MORPH_GROUPS: build.json
    `metrics.glove_size` / `metrics.boot_top` / `metrics.knee_cop`); {} for any other build (a build from before 2026-12-05)."""
    if not rec or rec.get('status') not in builds.BUILT:
        return {}
    made = (rec.get('metrics') or {}).get(MORPH_GROUPS[group])
    return {slot: st for slot, st in made.items() if isinstance(st, dict) and slot in (rec.get('slots') or {})} if isinstance(made, dict) else {}


def _boot_tops(rec: dict | None, slots: list[str]) -> tuple | None:
    """The `boot_tops` entry of `shown_amount_slots` for the shown boot / knee-shoe slots `slots` of build `rec`: ({slot: the slot's Boot tops
    inside curve}, [the slots that have the target]), or None when none has it. Also carries `_meta` and `_bare_thigh` for fallback when
    a knee-high boot cuff had `inside: null` on a bare thigh."""
    made = _limb_morph(rec, BOOT_TOPS_GROUP)
    have = [slot for slot in slots if slot in made]
    if not have:
        return None
    curves = {slot: made[slot].get('inside') for slot in have}
    thigh = (((rec or {}).get('metrics') or {}).get('shoes') or {}).get('evidence', {}).get('thigh')
    bare_thigh = isinstance(thigh, dict) and float(thigh.get('skin') or 0.0) >= 0.5
    return (curves, have, made, bare_thigh)


def _shoulder_split(rec: dict | None) -> tuple[set, dict]:
    """(the slots of a published build whose GLB has the 'fill_shoulders' target: build.json `metrics.shoulders`, their Shoulders inside curves:
    `metrics.inside_shoulders`) - (set(), {}) for any other build (another race, a build from before 2026-12-03)."""
    if not rec or rec.get('status') not in builds.BUILT:
        return set(), {}
    metrics = rec.get('metrics') or {}
    split = metrics.get('shoulders')
    curves = metrics.get('inside_shoulders')
    return (set(split) if isinstance(split, dict) else set()), (curves if isinstance(curves, dict) else {})


def _inside(rec: dict | None) -> dict | None:
    """`metrics.inside` ({slot: inside metric}, layers.inside_curve) of a published build record, {} for a build without it, None unbuilt."""
    if not rec or rec.get('status') not in builds.BUILT or not isinstance(rec.get('slots'), dict):
        return None
    inside = (rec.get('metrics') or {}).get('inside')
    return inside if isinstance(inside, dict) else {}


BAREFOOT = {'value': 0, 'share_at_0': 0.0, 'p90_at_0': 0.0, 'from_slot': None, 'barefoot': True}


def shown_amount_slots(info: dict, race: str, sets: dict | None = None) -> dict:
    """{group: ({slot: inside metric}, [slots]) | 'bare' | None}: the layer slots race `race` of a set shows in each Amount group in Aligned,
    with the inside metrics of the build they come from. Armour: body = the torso; gloves = both gloves, boots = both boots (only a race whose
    build has them: the gnome has no key `boots`), the hand-fitted / foot-fitted variants where the race's EFFECTIVE Fit glove hands / Fit
    boot feet is on. Outfit: outfit = the layer above the
    shown shoe join (or the single `outfit` layer: no joins); shoes = the own pair at that join, a donor's pair (`sets` = the derived sets, to
    find the donor's build; without it None), 'bare' for barefoot, None without shoe joins. None = nothing to measure.
    A race whose shown main layer has the shoulder split also gets `shoulders` = ({slot: Shoulders inside metric}, [slots]) (the slot's entry is
    missing when the build recorded no Shoulders curve: group_auto then gives None); without the split the key is absent.
    The radial morph sliders (MORPH_GROUPS) are keys only while a shown slot has the target: `knee_size` = ({}, ['torso']) (a plate set
    with knee cops; no automatic value), `glove_size` = ({}, [glove slots]) (no automatic
    value), `boot_tops` = ({slot: its Boot tops inside curve}, [boot slots]) for armour boots and for an outfit's OWN knee-join shoes (another
    set's shoes keep that set's own value: `layers_for_race`)."""
    dec, kind, blds = info['decisions'], info['kind'], info['builds']
    out: dict = {group: None for group in AMOUNT_GROUPS.get(kind, ('outfit',)) if group != 'boots' or _has_boots(info, race)}
    if kind == 'armour':
        rec = blds.get(f'{race}/body_armor')
        metrics = _inside(rec)
        if metrics is not None and 'torso' in rec['slots']:
            out['body'] = (metrics, ['torso'])
            split, curves = _shoulder_split(rec)
            if 'torso' in split:
                out[SHOULDER_GROUP] = (curves, ['torso'])
            if 'torso' in _limb_morph(rec, KNEE_SIZE_GROUP):
                out[KNEE_SIZE_GROUP] = ({}, ['torso'])
        rec = blds.get(f'{race}/right_gauntlet_boot')
        metrics = _inside(rec)
        if metrics is not None:
            hand = hand_fit_state(dec, race, rec)
            foot = foot_fit_state(dec, race, rec) if any(s.startswith('lower_leg.') for s in rec['slots']) and _race_has_legs(race) else None
            slots = []
            for plain in ('lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l'):
                if plain not in rec['slots']:
                    continue
                state = hand if plain in HAND_FIT_SLOTS else foot
                variant = VARIANT_SLOTS[plain]
                slots.append(variant if state and state['on'] and state['available'] and variant in rec['slots'] else plain)
            for group, limb in (('gloves', 'lower_arm'), ('boots', 'lower_leg')):
                mine = [slot for slot in slots if slot.startswith(limb)]
                if mine:
                    out[group] = (metrics, mine)
            for grp in (GLOVE_SIZE_GROUP, HAND_SHAPE_GROUP):
                lm_rec = _limb_morph(rec, grp)
                matched = [slot for slot in slots if slot in lm_rec]
                if matched:
                    out[grp] = (lm_rec, matched)
            boot_slots = [slot for slot in slots if slot.startswith('lower_leg')]
            tops = _boot_tops(rec, boot_slots)
            if tops:
                out[BOOT_TOPS_GROUP] = tops
            btf_rec = _limb_morph(rec, BOOT_TOP_FIT_GROUP)
            btf_matched = [slot for slot in boot_slots if slot in btf_rec]
            if btf_matched:
                out[BOOT_TOP_FIT_GROUP] = ({}, btf_matched)
            for grp in SHOE_MORPH_GROUPS:
                lm_rec = _limb_morph(rec, grp)
                matched = [slot for slot in boot_slots if slot in lm_rec]
                if matched:
                    out[grp] = (lm_rec, matched)
    elif kind == 'outfit':
        rec = blds.get(f'{race}/outfit')
        metrics = _inside(rec)
        if metrics is None:
            return out
        state = shoes_state(dec, race, rec)
        split, curves = _shoulder_split(rec)
        hands = hands_state(dec, race, rec, _bare_slots(info, race))
        arm_ends = [slot for slot, source in (hands or {}).get('pieces', []) if source == 'own']   # the outfit's own arm ends go with its Amount
        if not state:
            if 'outfit' in rec['slots']:
                out['outfit'] = (metrics, ['outfit'] + arm_ends)
                if 'outfit' in split:
                    out[SHOULDER_GROUP] = (curves, ['outfit'])
            return out
        above, low = SHOE_JOINS[state['choice']['join']]
        out['outfit'] = (metrics, [above] + arm_ends)
        if above in split:
            out[SHOULDER_GROUP] = (curves, [above])
        source = state['choice']['source']
        pair = [f'{low}.l', f'{low}.r']
        if source == 'own':
            out['shoes'] = (metrics, pair)
            tops = _boot_tops(rec, pair) if low == 'lower_leg' else None      # (the ankle join's shoes and bare feet have no boot top)
            if tops:
                out[BOOT_TOPS_GROUP] = tops
            if low == 'lower_leg':
                btf_rec = _limb_morph(rec, BOOT_TOP_FIT_GROUP)
                btf_matched = [slot for slot in pair if slot in btf_rec]
                if btf_matched:
                    out[BOOT_TOP_FIT_GROUP] = ({}, btf_matched)
            for grp in SHOE_MORPH_GROUPS:
                lm_rec = _limb_morph(rec, grp)
                matched = [slot for slot in pair if slot in lm_rec]
                if matched:
                    out[grp] = (lm_rec, matched)
        elif source == 'bare':
            out['shoes'] = 'bare'
        elif sets is not None:
            donor = sets.get(source.removeprefix('set:'))
            drec = (donor.get('builds') or {}).get(f'{race}/outfit') if donor and donor.get('kind') == 'outfit' else None
            dmetrics = _inside(drec)
            if dmetrics is not None and all(slot in drec['slots'] for slot in pair):
                out['shoes'] = (dmetrics, pair)
                for grp in SHOE_MORPH_GROUPS:
                    lm_rec = _limb_morph(drec, grp)
                    matched = [slot for slot in pair if slot in lm_rec]
                    if matched:
                        out[grp] = (lm_rec, matched)
    return out


def amount_groups(info: dict, race: str, root: Path | None = None) -> tuple:
    """The Amount groups race `race` of a derived set has: AMOUNT_GROUPS of the kind (an armour race without legs has no `boots`), plus
    SHOULDER_GROUP when its shown main layer has the shoulder split and the radial morph groups (MORPH_GROUPS) a shown slot has the target of
    (`shown_amount_slots`, including shoe morphs of a donor outfit when the race borrows another outfit's shoes)."""
    groups = tuple(g for g in AMOUNT_GROUPS.get(info['kind'], ('outfit',)) if g != 'boots' or _has_boots(info, race))
    try:
        shown = shown_amount_slots(info, race)
    except (KeyError, TypeError):
        return groups
    extra = set(g for g in (SHOULDER_GROUP, *MORPH_GROUPS) if shown.get(g))
    if info.get('kind') == 'outfit':
        dmap = info.get('donor_shoe_morphs')
        if isinstance(dmap, dict):
            extra.update(dmap.get(race) or ())
        elif root is not None:
            rec = (info.get('builds') or {}).get(f'{race}/outfit')
            state = shoes_state(info['decisions'], race, rec) if rec else None
            src = (state or {}).get('choice', {}).get('source', '')
            if isinstance(src, str) and src.startswith('set:'):
                donor = derive_one(root, src.removeprefix('set:'))
                if donor:
                    dshown = shown_amount_slots(info, race, {donor['name']: donor})
                    extra.update(g for g in SHOE_MORPH_GROUPS if dshown.get(g))
    return groups + tuple(g for g in (SHOULDER_GROUP, *MORPH_GROUPS) if g in extra)


def auto_amounts(info: dict, sets: dict | None = None) -> tuple[dict, dict]:
    """(`auto` = {race: {group: {value, share_at_0, p90_at_0, from_slot} | None}}, `scores` = {race: {score, raw, auto}}) of a locked set's live
    races (auto_amount.group_auto / race_score over `shown_amount_slots`). An entry is None when a shown slot has no inside curve (a build
    from before 2026-12-02: rebuild) or nothing is shown (barefoot is {value: 0, barefoot: true}); a race's `score` is None when one of its shown
    slots has no curve. `auto` in `scores` = the largest automatic Amount of the race."""
    if not info.get('locked') or info.get('derive_error'):
        return {}, {}
    auto, scores = {}, {}
    for race in info['races']:
        groups, metrics_all, complete = {}, [], True
        for group, shown in shown_amount_slots(info, race, sets).items():
            if shown == 'bare':
                groups[group] = dict(BAREFOOT)
                continue
            if group in AUTO_MORPH_GROUPS:
                vals, first_slot = [], None
                for slot in (shown[1] if shown else ()):
                    rec_m = (shown[0] or {}).get(slot)
                    if isinstance(rec_m, dict) and isinstance(rec_m.get('auto'), int) and not isinstance(rec_m.get('auto'), bool):
                        vals.append(rec_m['auto'])
                        if first_slot is None:
                            first_slot = slot
                groups[group] = {'value': int(round(sum(vals) / len(vals))), 'from_slot': first_slot, 'geometric': True} if vals else None
                continue
            depth = auto_amount.BOOT_TOPS_DEPTH_MM if group == BOOT_TOPS_GROUP else auto_amount.SHOES_DEPTH_MM if group == 'shoes' else None
            share = auto_amount.BOOT_TOPS_SHARE if group == BOOT_TOPS_GROUP else auto_amount.SHOES_SHARE if group == 'shoes' else None
            # Boot tops: the curve is along morph weight 0..1, the slider has gain 2: the auto value is in slider units (MORPH_GAIN)
            entry = auto_amount.group_auto(shown[0], shown[1], depth=depth, share=share, gain=MORPH_GAIN.get(group, 1)) if shown else None
            if entry is None and group == BOOT_TOPS_GROUP and shown and len(shown) >= 4 and shown[3]:
                entry = auto_amount.boot_top_fallback(shown[2], shown[1], gain=MORPH_GAIN.get(group, 1))
            groups[group] = entry
            if group in MORPH_GROUPS:                # Glove size / Knee size / Boot tops / Shoe morphs: none is part of the fit score
                continue
            if entry is None:
                # no shoes to measure is fine, and so is a shoulder region without a curve (its garment under 1 cm2); an unmeasured slot (or no
                # outfit / armour) is not
                if (shown or group != 'shoes') and group != SHOULDER_GROUP:
                    complete = False
                continue
            metrics_all += [shown[0][slot] for slot in shown[1]]
        auto[race] = groups
        score = auto_amount.race_score(metrics_all) if complete and metrics_all else None                 # above the floors: what the slider fixes
        raw = auto_amount.race_score(metrics_all, raw=True) if complete and metrics_all else None        # the plain share at Amount 0
        values = [e['value'] for g, e in groups.items() if isinstance(e, dict) and g not in MORPH_GROUPS]
        scores[race] = {'score': score, 'raw': raw, 'auto': max(values) if values and score is not None else None}
    return auto, scores


def apply_auto(info: dict, sets: dict | None = None) -> dict:
    """Set `auto_amount`, `fit_scores` and the "changed since approval" flags of a derived set (in place; also returns it). `sets` (the other
    derived sets) resolves another set's shoes in an outfit's `shoes` group."""
    auto, scores = auto_amounts(info, sets)
    live = [u['race'] for u in info['units'] if u['status'] != 'dropped']
    info['auto_amount'], info['fit_scores'] = auto, scores
    if sets is not None and info.get('kind') == 'outfit':
        info['donor_shoe_morphs'] = {r: [g for g in SHOE_MORPH_GROUPS if g in (auto.get(r) or {})] for r in info['races']}
    groups = {race: amount_groups(info, race) for race in live} if info.get('locked') and not info.get('derive_error') else None
    info['amount_changed'] = _amount_changed(info['decisions'], info['kind'], live, auto, groups)
    if info['kind'] == 'armour':
        info['hand_fit_changed'] = _fit_changed(info['decisions'], 'hand_fit', hand_fit_of_set(info))
        info['foot_fit_changed'] = _fit_changed(info['decisions'], 'foot_fit', foot_fit_of_set(info))
    if info['kind'] == 'outfit':
        info['hands_changed'] = _hands_changed(info['decisions'], hands_of_set(info))
    return info


def layer_queue(root: Path) -> dict[int, dict]:
    """`{task id: {state: queued | running, position, of, after_bare}}` of every open task of the layer pool (`bare` + `layers`), from ONE queue
    query per TTL window (cached like the derivation, dropped by `invalidate`; user 2026-12-04). `position` (1-based, queued only) is the order the
    orchestrator starts them in (`taskqueue.next_queued`: priority, then id; both lanes share the pool); `of` = how many are queued. `after_bare`:
    a layers task whose race still has an open bare task waits for it (orchestrator._start_queued) whatever its position."""
    return _cached('layerq', root, lambda: _layer_queue(root))


def _layer_queue(root: Path) -> dict[int, dict]:
    try:                     # a damaged queue never breaks the catalog
        rows = [t for t in taskqueue.for_root(root).open_tasks() if t['lane'] in LAYER_POOL]
    except Exception:  # noqa: BLE001
        return {}
    queued = [t for t in rows if t['state'] == 'queued']                      # (open_tasks is ordered priority, id)
    open_bare = {t['unit'] for t in rows if t['lane'] == 'bare'}
    out = {t['id']: {'state': 'running', 'position': None, 'of': len(queued), 'after_bare': False} for t in rows if t['state'] != 'queued'}
    for position, task in enumerate(queued, 1):
        race = (task.get('args') or {}).get('race') if task['lane'] == 'layers' else None
        out[task['id']] = {'state': 'queued', 'position': position, 'of': len(queued), 'after_bare': bool(race and race in open_bare)}
    return out


def attach_queue(rec: dict, queue: dict[int, dict]) -> dict:
    """`rec['queue']` (a unit's build record or a bare build record): the state / position of its open task in the layer queue; absent without one."""
    task = rec.get('task')
    found = queue.get(task['id']) if task and task.get('state') in ('queued', 'running', 'stalled', 'orphan') else None
    if found:
        rec['queue'] = dict(found)
    return rec


def rebuild_summary(unit_builds: dict[str, dict], bare_state: dict[str, dict]) -> dict | None:
    """`item.rebuild` (user 2026-12-04, the Aligned card tag): the stale layer builds (units and bare races) of the set that have an open task.
    {total: unit builds of the set (+ its stale bare builds), current: published ones, waiting: stale with a queued task, running: stale with a running task, position: the best
    queue position of a waiting one}; None when nothing is being rebuilt."""
    # (a bare build counts only while it is itself stale: the denominator is the set's unit builds, plus the bare builds being rebuilt)
    records = list(unit_builds.values()) + [rec for rec in bare_state.values() if rec.get('status') == 'stale']
    mine = [rec['queue'] for rec in records if rec.get('status') == 'stale' and rec.get('queue')]
    if not mine:
        return None
    positions = [q['position'] for q in mine if q['state'] == 'queued' and q.get('position')]
    return {'total': len(records), 'current': sum(1 for rec in records if rec.get('status') == 'published'),
            'waiting': sum(1 for q in mine if q['state'] == 'queued'), 'running': sum(1 for q in mine if q['state'] == 'running'),
            'position': min(positions) if positions else None}


TASK_LIMIT = 2000                # the newest tasks a derivation reads per set (layers) and of the bare lane


class Shared:
    """What ONE derivation reads once for all the sets it derives, instead of once per set (a derivation of every set asked the queue 110
    times and validated the same 11 bare publications for each of 55 approved sets): the layer tasks, the bare tasks and the bare pointer
    snapshot of each race. Everything is read on first use; the rows are `brief` (no `result`: nothing here uses it).
    `whole`: the derivation of every set (`_derive_all`): ONE query gives the layer tasks of all sets (per set the newest TASK_LIMIT, newest
    first: exactly the rows the per-set query gives); without it each set is asked for on its own (a single-set derivation).
    A damaged queue never breaks the catalog (its health is in /api/v2/state): the tasks are then empty."""

    def __init__(self, root: Path, whole: bool = False) -> None:
        self.root, self.whole = Path(root), whole
        self._layers: dict[str | None, list[dict]] | None = None
        self._bare: dict[str | None, list[dict]] | None = None
        self._snaps: dict[str, tuple] = {}

    def layer_tasks(self, set_name: str) -> list[dict]:
        """The set's tasks of the `layers` lane (any state), newest first."""
        if not self.whole:
            try:
                return taskqueue.for_root(self.root).tasks(lane='layers', set_name=set_name, limit=TASK_LIMIT, brief=True)
            except Exception:  # noqa: BLE001
                return []
        if self._layers is None:
            by_set: dict[str | None, list[dict]] = {}
            try:
                for task in taskqueue.for_root(self.root).tasks(lane='layers', limit=None, brief=True):
                    rows = by_set.setdefault(task['set_name'], [])
                    if len(rows) < TASK_LIMIT:
                        rows.append(task)
            except Exception:  # noqa: BLE001
                by_set = {}
            self._layers = by_set
        return self._layers.get(set_name, [])

    def bare_tasks(self, race: str) -> list[dict]:
        """The race's tasks among the newest TASK_LIMIT of the `bare` lane, newest first."""
        if self._bare is None:
            by_race: dict[str | None, list[dict]] = {}
            try:
                for task in taskqueue.for_root(self.root).tasks(lane='bare', limit=TASK_LIMIT, brief=True):
                    by_race.setdefault(task['unit'], []).append(task)
            except Exception:  # noqa: BLE001  (a damaged queue never breaks the item)
                by_race = {}
            self._bare = by_race
        return self._bare.get(race, [])

    def bare_snapshot(self, race: str) -> tuple:
        """ONE pointer read per race for the whole derivation (re-check R2): (pointer | None, problem)."""
        if race not in self._snaps:
            self._snaps[race] = builds.bare_snapshot(self.root, race)
        return self._snaps[race]


def _unit_builds(root: Path, set_name: str, units: list[dict], dec: dict, queue: dict | None = None, parts: dict | None = None,
                 mirrors: dict | None = None, shared: Shared | None = None, limbs: dict | None = None) -> dict[str, dict]:
    """`{"race/module": build record}` of the approved units of a set (empty without a 3D approval; see builds.unit_build: only the tasks of the
    CURRENT approval generation count, re-check R11). pin_missing and dropped units have none: they cannot be built.
    HAND-ALIGNED ARMS (user 2026-12-10): an outfit unit whose race has "Align arms by hand" on (`hand_align_on`, `hand_align_possible`) has
    TWO builds, the normal one and the variant (builds.HAND, its own pointer). Both records go into `parts[key]` = {'normal': rec, 'hand':
    rec}; the record returned for the unit is the one SHOWN: the variant's once both are published (every layer of the unit then comes
    from it: slots, metrics, build id), the normal one until then. A race whose choice is off has one record, exactly as before, and its
    variant pointer is not even read.
    MIRROR IN ALIGNED (user 2026-12-10): an outfit unit that is not mirrored in 3D and whose race has a Mirror in Aligned choice
    (`aligned_mirror_choice`) also has the fast MIRROR BUILD of the layer build shown (tools/layers/layer_mirror.py; `_mirror_record`). Both go
    into `mirrors[key]` = {'source': the layer build's record, 'mirror': the mirror build's state}; once the mirror build is published the
    record returned for the unit is the source's with the mirror build's id, slots, warnings and metrics and `aligned_mirror` = {side, snap,
    source_build_id} (status, task and stale reason stay the layer build's: that is what gets rebuilt), the source record until then.
    STITCH / DECIMATE (user 2026-12-11; the section "Stitch and Decimate of the limb pieces" above): a unit whose layer build has limb
    pieces also has its STITCH PACK (builds.PACK: read for every such unit, whatever the choices: it is built automatically). A race with a
    Stitch method other than Current and / or a Decimate choice gets, AFTER the two steps above, the limb slots of that method from the pack
    (`_with_stitch`) and then of the bake of those pieces (`_with_decimate`), each once it is published. `limbs[key]` = {'base': the record
    before this step, 'pack': the pack's build record | None (no limb piece / not built yet), 'decimate': the bake's state | None}. The
    record of a race with neither choice is exactly what it was."""
    gen = decisions.approval_gen(dec['lod_approval'])
    approved = (dec['lod_approval'] or {}).get('units')
    if not isinstance(approved, dict):
        return {}
    by_unit: dict[str, list[dict]] = {}
    # (the queue is a derived cache: a damaged database must never break the catalog; Shared.layer_tasks gives [] then)
    for task in (shared or Shared(root)).layer_tasks(set_name):
        by_unit.setdefault(task['unit'], []).append(task)
    stale = builds.stale_state(root)['units']
    now = time.time()
    stall = builds.stall_minutes(root)
    queue = queue if queue is not None else layer_queue(root)
    out = {}
    for unit in units:
        key = f'{unit["race"]}/{unit["module"]}'
        if unit['status'] == 'reduced' and isinstance(approved.get(key), dict):
            out[key] = attach_queue(builds.unit_build(root, set_name, key, unit, approved[key], by_unit.get(key, []), stale, now, stall, gen), queue)
            if hand_align_on(dec, unit['race']) and hand_align_possible(unit, approved[key]):
                variant = attach_queue(builds.unit_build(root, set_name, key, unit, approved[key], by_unit.get(key, []), stale, now, stall, gen,
                                                         variant=builds.HAND), queue)
                if parts is not None:
                    parts[key] = {'normal': out[key], builds.HAND: variant}
                if variant['status'] in builds.BUILT and out[key]['status'] in builds.BUILT:
                    out[key] = variant
            choice = aligned_mirror_choice(dec, unit['race'])
            if choice and aligned_mirror_possible(unit, approved[key]):
                source = out[key]
                mrec = _mirror_record(root, unit, source, choice, aligned_mirror_frozen(dec, unit['race']))
                if mirrors is not None:
                    mirrors[key] = {'source': source, 'mirror': mrec}
                if mrec['build_id'] and source['status'] in builds.BUILT:
                    out[key] = source | {'build_id': mrec['build_id'], 'slots': mrec['slots'], 'warnings': mrec['warnings'], 'metrics': mrec['metrics'],
                                         'aligned_mirror': dict(choice) | {'source_build_id': source['build_id']}}
            if limbs_possible(unit, approved[key]):
                pieces = builds.packs_on() and out[key]['status'] in builds.BUILT and bool(builds.limb_slots(unit['module'], out[key]['slots']))
                method, baked = stitch_choice(dec, unit['race'], default=pieces), decimate_choice(dec, unit['race'])
                if pieces or method or baked:
                    part = {'base': out[key], 'pack': None, 'decimate': None}
                    shown = out[key]
                    if pieces:
                        part['pack'] = attach_queue(builds.unit_build(root, set_name, key, unit, approved[key], by_unit.get(key, []), stale, now, stall, gen,
                                                                      variant=builds.PACK), queue)
                        if method:
                            shown = _with_stitch(root, unit, shown, part['pack'], method)
                    if baked:
                        bare = (shared.bare_snapshot(unit['race']) if shared else builds.bare_snapshot(root, unit['race']))[0]
                        part['decimate'] = _decimate_record(root, unit, shown, bare['build_id'] if bare else None, baked, decimate_frozen(dec, unit['race']))
                        shown = _with_decimate(unit, shown, part['decimate'])
                    if limbs is not None:
                        limbs[key] = part
                    out[key] = shown
            be = (dec.get('blender_edit') or {}).get(key)
            if isinstance(be, dict) and out[key]['status'] in builds.BUILT and be.get('source_build_id') == out[key].get('build_id'):
                mod = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
                ptr = builds.blender_edit_by_id(mod, be.get('build_id'))
                if ptr:
                    burls = builds.slot_urls(root, mod / 'layers', ptr)
                    applied = [s for s in (be.get('slots') or []) if s in burls]
                    if applied:
                        slots = dict(out[key]['slots']) | {s: burls[s] for s in applied}
                        new_rec = out[key] | {'slots': slots,
                                              'blender_edit': {'build_id': ptr['build_id'], 'slots': applied,
                                                               'source_build_id': be['source_build_id'], 'note': str(be.get('note') or '')}}
                        if isinstance(new_rec.get('limbs'), dict) and isinstance(new_rec['limbs'].get('base_slots'), dict):
                            bs = dict(new_rec['limbs']['base_slots'])
                            for s in applied:
                                if s in bs:
                                    bs[s] = burls[s]
                            new_rec['limbs'] = dict(new_rec['limbs']) | {'base_slots': bs}
                        out[key] = new_rec
    return out


def bare_snapshots(root: Path, races: list[str]) -> dict[str, tuple]:
    """ONE pointer read per race for a whole derivation (re-check R2): {race: (pointer | None, problem)}."""
    return {race: builds.bare_snapshot(root, race) for race in races}


def bare_builds(root: Path, races: list[str], snaps: dict[str, tuple] | None = None, queue: dict | None = None,
                shared: Shared | None = None) -> dict[str, dict]:
    """`item.bare_builds` = {race: builds.bare_build(...)} (status, build_id, task) of the live races of an approved set, from `snaps`.
    `shared`: the derivation's one read of the bare tasks (else they are read here)."""
    snaps = snaps if snaps is not None else bare_snapshots(root, races)
    shared = shared or Shared(root)
    stale = builds.stale_state(root)['bare']
    now, stall = time.time(), builds.stall_minutes(root)
    queue = queue if queue is not None else layer_queue(root)
    return {race: attach_queue(builds.bare_build(race, snaps[race], shared.bare_tasks(race), stale, now, stall), queue) for race in races}


def completed_problems(dec: dict, live_keys: list[str], unit_builds: dict[str, dict], races: list[str], ready: dict | None,
                       bare_snaps: dict[str, tuple] | None = None, root: Path | None = None, approved_rec=None) -> list[str]:
    """Why the Aligned approval does not hold any more (empty = Completed; phase 3 review F3): the approved unit set must be the live required
    unit set (frozen required races) and the 3D-approved set, every approved build id must be the published (fully validated, slot digests
    included: re-check R3) one, every approved bare build must still be the published bare build of its race, and models/<set>/ready.json must
    exist, parse, carry the approval's `approval_id` AND have exactly the bytes whose sha256 the approval stored (`ready_sha256`, re-check R4)."""
    approval, pinned = dec['aligned_approval'] or {}, (dec['lod_approval'] or {}).get('units') or {}
    approved = approval.get('units') if isinstance(approval.get('units'), dict) else {}
    out = []
    live = set(live_keys)
    if set(approved) != live:
        out.append('approved units differ from the live units')
    if set(pinned) != live:
        out.append('3D-approved units differ from the live units')
    for key in sorted(live):
        # `approved_rec(key)` (user 2026-12-10): the record of the build the approval's "Align arms by hand" choice names (`_approved_record`);
        # without it the shown record, as before
        rec, entry = (approved_rec(key) if approved_rec else unit_builds.get(key)), approved.get(key)
        if not rec or rec['status'] not in builds.BUILT:
            out.append(f'{key}: no published build')
        elif not isinstance(entry, dict) or entry.get('build_id') != rec['build_id']:
            out.append(f'{key}: published build is not the approved one')
    bare = approval.get('bare') if isinstance(approval.get('bare'), dict) else {}
    for race in races:
        ptr = (bare_snaps[race] if bare_snaps is not None and race in bare_snaps else builds.bare_snapshot(root, race))[0]
        if not ptr or bare.get(race) != ptr['build_id']:
            out.append(f'bare {race}: published bare build is not the approved one')
    approval_id = approval.get('approval_id')
    if not approval_id or not ready or ready.get('approval_id') != approval_id:
        out.append('ready.json is missing or belongs to another approval')
    elif not ready.get('valid') or not approval.get('ready_sha256') or ready.get('sha256') != approval.get('ready_sha256'):
        out.append('ready.json is not the manifest this approval wrote (its bytes differ from ready_sha256)')
    return out


def _approved_record(root: Path, set_name: str, key: str, units: list[dict], dec: dict, unit_builds: dict, build_parts: dict,
                     mirror_parts: dict | None = None, limb_parts: dict | None = None) -> dict | None:
    """The build record the Aligned approval names for unit `key`: where the approval froze "Align arms by hand" ON
    for an outfit unit, the hand-aligned variant build, whatever the saved choice is now (off: that record is read here, read-only: nothing
    is queued for a race whose choice is off); where it froze it OFF, the normal build; else the shown record."""
    race, module = key.split('/', 1)
    # the LAYER build shown (never a mirror build's record; for a unit whose limb pieces are stitched / baked the record before that overlay:
    # its status and build id are the same, `limbs_problems` checks the limb builds)
    shown = (mirror_parts or {}).get(key, {}).get('source') or (limb_parts or {}).get(key, {}).get('base') or unit_builds.get(key)
    unit = next((u for u in units if u['race'] == race and u['module'] == module), None)
    approved = ((dec['lod_approval'] or {}).get('units') or {}).get(key)
    frozen = hand_align_frozen(dec, race) if module == 'outfit' else None
    parts = build_parts.get(key)
    if frozen is None:
        base = shown
    elif parts:
        base = parts[builds.HAND] if frozen else parts['normal']
    elif not frozen:
        base = shown
    elif not unit or unit['status'] != 'reduced' or not hand_align_possible(unit, approved):
        return None
    else:
        base = builds.unit_build(root, set_name, key, unit, approved, [], builds.stale_state(root)['units'], time.time(), builds.STALL_DEFAULT,
                                 decisions.approval_gen(dec['lod_approval']), variant=builds.HAND)
    # MIRROR IN ALIGNED (user 2026-12-10): where the approval froze a mirror build, THAT build (by its id: its folder must still be a valid
    # publication mirrored from the layer build above), whatever the saved choice is now; where it froze none, the layer build itself
    mirror = aligned_mirror_frozen(dec, race) if module == 'outfit' else None
    if not mirror or not base or base['status'] not in builds.BUILT:
        return base
    if not unit or not aligned_mirror_possible(unit, approved):
        return base | {'status': 'none', 'build_id': None}
    ptr = builds.mirror_by_id(builds.module_dir(root, unit['model_set'], unit['job'], race, module), base.get('lod'), base.get('variant'), mirror.get('build_id'))
    if not ptr or not builds.mirror_usable(ptr, base.get('build_id'), mirror):
        return base | {'status': 'none', 'build_id': None}
    return base | {'build_id': ptr['build_id']}


def _hand_align_changed(dec: dict, races: list[str]) -> bool:
    """The saved "Align arms by hand" choice differs from the one the Aligned approval froze (an approval without a value froze the normal build)."""
    return any(hand_align_frozen(dec, race) is not None and hand_align_frozen(dec, race) != hand_align_on(dec, race) for race in races)


def _shoes_changed(dec: dict, races: list[str]) -> bool:
    """A saved shoe choice differs from the one the Aligned approval froze (only races whose choice was approved and is saved now)."""
    approval = dec['aligned_approval']
    frozen = approval.get('shoes') if approval and isinstance(approval.get('shoes'), dict) else {}
    return any(race in frozen and race in dec['shoes'] and dec['shoes'][race] != frozen[race] for race in races)


def _fit_changed(dec: dict, key: str, states: dict) -> bool:
    """The EFFECTIVE Fit glove hands / Fit boot feet value (`key` = 'hand_fit' | 'foot_fit'; `states` = hand_fit_of_set / foot_fit_of_set: the
    saved value, else on when the build has the pair) differs from the one the Aligned approval froze (only races whose value was frozen)."""
    approval = dec['aligned_approval']
    frozen = approval.get(key) if approval and isinstance(approval.get(key), dict) else {}
    return any(race in states and states[race]['on'] != frozen[race] for race in frozen)


def _hands_changed(dec: dict, states: dict) -> bool:
    """The hands choice SHOWN now (hands_state `choice`: the saved one, else the default) differs from the one the Aligned approval froze (only
    races whose choice was frozen and whose build still has the hand joins)."""
    approval = dec['aligned_approval']
    frozen = approval.get('hands') if approval and isinstance(approval.get('hands'), dict) else {}
    return any(race in states and states[race]['choice'] != frozen[race] for race in frozen)


def _approved_before(frozen: dict, race: str, group: str) -> bool:
    """The approval `frozen` was made before amount group `group` existed for this race: a radial morph group it has no value of (approved
    before 2026-12-05, or before a rebuild gave the slot the target), or `gloves` / `boots` approved as the one `limbs` value. While nobody
    saved a value for such a group since, its AUTOMATIC value is not a change of the approved set (`_amount_changed`): the approved shape is
    the one as built / the one `limbs` gave, and the automatic values of the split groups are new numbers (each limb's own curve; `limbs` was
    the larger of the two)."""
    own = frozen['amount'].get(race)
    own = own if isinstance(own, dict) else {}
    if group in MORPH_GROUPS:
        return own.get(group) is None
    return group in LIMB_GROUPS and own.get(group) is None and own.get(LEGACY_LIMBS) is not None


def _amount_changed(dec: dict, kind: str, races: list[str], auto: dict | None = None, groups: dict | None = None) -> bool:
    """The Amount shown now (the saved one, else the automatic one: `effective_amount`) differs from the one the Aligned approval froze (races x
    groups of the set's kind; `groups` = {race: groups} when a race has more, the Shoulders: `amount_groups`; `frozen_amount` for an approval
    from before them)."""
    approval = dec['aligned_approval']
    if not approval:
        return False
    frozen = {'amount': approval.get('amount') if isinstance(approval.get('amount'), dict) else {}}
    return any(effective_amount(dec, auto, race, group) != frozen_amount(frozen, race, group, kind)
               for race in races for group in ((groups or {}).get(race) or AMOUNT_GROUPS.get(kind, ('outfit',)))
               if not (_approved_before(frozen, race, group) and saved_amount(dec, race, group) is None))


def derive_set(root: Path, set_name: str, jobs: list[dict], models: dict, races: list[str], fronts: dict | None = None,
               intents: list[dict] | None = None, facts: progress.Facts | None = None, compute_auto_lod: bool = True,
               shared: Shared | None = None) -> dict:
    """The units, stage and decisions of one claimed set (DESIGN.md section 2). `intents` = the unresolved guard intents (read-only marker).
    `facts` (progress.Facts of the whole derivation) adds `unit["progress"]` (DESIGN_PHASE4.md H); derive_one leaves it None.
    `shared` (Shared): the queue rows and bare snapshots a derivation of several sets reads once; without it they are read for this set."""
    shared = shared or Shared(root)
    dec, dec_error = decisions.interpret(set_name, (models or {}).get('decisions'), (models or {}).get('decisions_error'))
    model_jobs = (models or {}).get('jobs', {})
    modules = sorted({m for job in jobs for _race, m in job['modules']}, key=lambda m: (MODULE_RANK.get(m, 99), m))
    job_by_id = {job['id']: job for job in jobs}
    pinned = (dec['lod_approval'] or {}).get('units') or {}
    required = required_races(jobs, fronts or {}, dec, races)
    units = []
    for race in required:
        for module in modules:
            key = f'{race}/{module}'
            carriers = [job for job in jobs if (race, module) in job['modules']]
            reduced = {jid: rm[race][module] for jid, rm in model_jobs.items() if race in rm and module in rm[race] and rm[race][module]['reduced']}
            unit = {'race': race, 'module': module, 'job': None, 'jobs': sorted({j['id'] for j in carriers} | set(reduced)),
                    'folder': None, 'lod': None, 'lod_saved': False, 'mirror': None, 'error': None, 'backend': None, 'model_set': None,
                    'warnings': [], 'review_levels': []}
            pin = (pinned.get(key) or {}).get('job') if isinstance(pinned.get(key), dict) else None
            if race in dec['dropped']:
                unit['status'] = 'dropped'
            elif pin and pin not in reduced:
                # the approved conversion is gone or incomplete: never substitute another mesh; the set can only be sent back to 3D
                unit |= {'status': 'pin_missing', 'job': pin, 'error': f'the approved conversion {pin} is missing or incomplete'}
                if pin in job_by_id:
                    unit['folder'] = job_by_id[pin]['rel']
            elif reduced:
                chosen = pin if pin else max(reduced, key=lambda j: (reduced[j]['mtime'], j))
                entry = reduced[chosen]
                alod = None
                if compute_auto_lod and not pin:
                    mod_path = root / 'models' / entry['set'] / chosen / race / module
                    alod = auto_lod.pick_for_unit(mod_path, module)
                default_lv = alod['lod'] if (alod and alod.get('auto')) else DEFAULT_LOD
                unit |= {'status': 'reduced', 'job': chosen, 'lod': entry['lod'] or default_lv, 'lod_saved': entry['lod'] is not None,
                         'auto_lod': alod if (alod and alod.get('auto')) else None,
                         'model_set': entry['set'], 'multi': sorted(reduced) if len(reduced) > 1 else None, 'frozen': False,
                         'mirror': entry.get('mirror')}
                if pin:
                    # a 3D-approved unit shows the FROZEN LOD of the approval, never the mutable chosen_lod.json (phase 1 review #12)
                    unit |= {'lod': pinned[key]['lod'], 'lod_saved': True, 'frozen': True}
                    # ... and the frozen Mirror choice (user 2026-11-29); `mirror_file` = what the module folder says now (what a build
                    # would use): the Aligned approval refuses when the two differ
                    unit |= {'mirror': pinned[key].get('mirror'), 'mirror_file': entry.get('mirror')}
                if chosen in job_by_id:
                    record = job_by_id[chosen]
                    unit['folder'] = record['rel']
                    unit['backend'] = record['backends'].get(key)
                    unit['warnings'] = list(record['warnings'].get(key, []))
                    unit['review_levels'] = list(record['review_levels'].get(key, []))
                    if key in record['errors']:
                        unit['warnings'].insert(0, record['errors'][key])
            else:
                best = None
                for job in carriers:
                    status = _job_status(job, key)
                    if best is None or STATUS_ORDER.index(status) < STATUS_ORDER.index(best[0]):
                        best = (status, job)
                if best:
                    unit |= {'status': best[0], 'job': best[1]['id'], 'folder': best[1]['rel'], 'error': best[1]['errors'].get(key)}
                else:
                    unit['status'] = 'missing'
            units.append(unit)
    for unit in units:
        job = job_by_id.get(unit['job']) if unit['job'] else None
        unit['progress'] = progress.unit_progress(root, set_name, unit, job, facts) if facts is not None else None
        if job and job.get('problems'):
            unit['warnings'] = list(unit['warnings']) + [p for p in job['problems'] if p not in unit['warnings']]
    live = [u for u in units if u['status'] != 'dropped']
    blocking = [u for u in live if u['status'] not in ('reduced', 'pin_missing')]
    kind = _kind_of(modules)
    queue = layer_queue(root) if dec['lod_approval'] else {}          # ONE queue read for the units and the bare builds of this set
    build_parts: dict[str, dict] = {}                                 # the units with two builds ("Align arms by hand" on): {key: {normal, hand}}
    mirror_parts: dict[str, dict] = {}                                # the units with a Mirror in Aligned choice: {key: {source, mirror}}
    limb_parts: dict[str, dict] = {}                                  # the units whose limb pieces are stitched / baked: {key: {base, stitch, decimate}}
    unit_builds = _unit_builds(root, set_name, units, dec, queue, build_parts, mirror_parts, shared, limb_parts)
    for unit in units:
        rec = unit_builds.get(f'{unit["race"]}/{unit["module"]}')
        unit['source_changed'] = bool(rec and rec['status'] == builds.SOURCE_CHANGED)
        unit['needs_review'] = bool(rec and rec['status'] == builds.NEEDS_REVIEW)
    counts = builds.counts(unit_builds)
    live_races = [r for r in required if r not in dec['dropped']]
    snaps = {race: shared.bare_snapshot(race) for race in live_races} if dec['lod_approval'] else {}
    bare_state = bare_builds(root, live_races, snaps, queue, shared) if dec['lod_approval'] else {}
    counts['stale_bare'] = sum(1 for rec in bare_state.values() if rec['status'] == 'stale')
    rebuild = rebuild_summary(unit_builds, bare_state)
    not_completed = []
    if live and not blocking:
        stage = '3d'
        if dec['lod_approval'] and counts['built'] >= counts['total']:          # rule 3: every approved unit's layer build is published (or stale)
            stage = 'aligned'
            if dec['aligned_approval']:
                not_completed = completed_problems(dec, [f'{u["race"]}/{u["module"]}' for u in live], unit_builds, live_races,
                                                   (models or {}).get('ready'), snaps, root,
                                                   lambda key: _approved_record(root, set_name, key, units, dec, unit_builds, build_parts, mirror_parts,
                                                                                limb_parts))
                not_completed = not_completed + limbs_problems(root, units, dec)      # the frozen stitch variant builds and bakes (user 2026-12-11)
                if not not_completed:
                    stage = 'completed'
    else:
        stage = 'approved'
    not_converted = [{'race': r, 'reason': 'fronts failed' if (fronts or {}).get(r) == 'failed' else 'never claimed'}
                     for r in races if r not in required]
    recovering = [rec for rec in (intents or []) if guard.intent_set(rec) == set_name]
    info = {'name': set_name, 'kind': kind, 'modules': modules, 'stage': stage, 'units': units,
            'builds': unit_builds, 'build_parts': build_parts, 'mirror_parts': mirror_parts, 'limb_parts': limb_parts, 'build_counts': counts, 'rebuild': rebuild, 'bare_snaps': snaps, 'bare_builds': bare_state, 'amount_changed': False,
            # (only the races whose unit has the checkbox: a saved value of a unit that was mirrored since is not a choice any more)
            'hand_align_changed': kind == 'outfit' and _hand_align_changed(dec, [u['race'] for u in live if hand_align_possible(
                u, ((dec['lod_approval'] or {}).get('units') or {}).get(f'{u["race"]}/{u["module"]}'))]),
            'aligned_mirror_changed': kind == 'outfit' and _aligned_mirror_changed(dec, [u['race'] for u in live if aligned_mirror_possible(
                u, ((dec['lod_approval'] or {}).get('units') or {}).get(f'{u["race"]}/{u["module"]}'))]),
            'shoes_changed': kind == 'outfit' and _shoes_changed(dec, [u['race'] for u in live]),
            'stitch_changed': _limbs_changed(dec, sorted({u['race'] for u in live}))[0],
            'decimate_changed': _limbs_changed(dec, sorted({u['race'] for u in live}))[1],
            'hand_fit_changed': False, 'foot_fit_changed': False, 'hands_changed': False,        # (apply_auto: they need the effective fit values)
            'decisions': dec, 'decisions_error': dec_error, 'rev': dec['rev'], 'jobs': jobs,
            'required_races': required, 'not_converted': not_converted, 'locked': bool(dec['lod_approval']),
            'races': live_races, 'ready': (models or {}).get('ready'), 'not_completed': not_completed,
            'recovering': [{'id': rec['id'], 'label': rec.get('label'), 'conflict': bool(rec.get('conflict'))} for rec in recovering]}
    return apply_auto(info)          # auto_amount, fit_scores and the changed flags (another set's shoes: _derive_all applies it again)


def _refresh_dirty_sets(root: Path, cached: dict, dirty: set[str]) -> dict | None:
    """Incrementally re-derive only `dirty` sets (plus any newly added / trash-toggled sets) on top of a recent `_derive_all` snapshot.
    Returns None when a full derivation is needed (races changed, or too many sets dirty)."""
    races = serve._base_races(root)
    if races != cached.get('races'):
        return None
    namespace = convert_list.read_namespace(root)
    jobs, retired = scan_jobs(root, races, namespace)
    prev_sets = cached.get('sets') or {}
    prev_trashed = cached.get('trashed') or {}
    marked = set_trash.trashed_sets(root)
    known = set(prev_sets) | set(prev_trashed)
    trash_changed = set(marked) ^ set(prev_trashed)
    added = set(jobs) - known
    removed = known - set(jobs)
    to_refresh = set(dirty) | added | trash_changed
    if len(to_refresh) > 30:
        return None
    sets = dict(prev_sets)
    trashed = dict(prev_trashed)
    for name in removed:
        sets.pop(name, None)
        trashed.pop(name, None)
    live_refresh = sorted(to_refresh & set(jobs))
    if live_refresh:
        models = scan_models(root, races, {name: model_sets(name, jobs[name]) for name in live_refresh})
        fronts = fronts_index(root, races, namespace)
        intents = guard.list_intents(root)
        facts = progress.Facts(root, races, lambda prefix: job_set(prefix, races, root, namespace=namespace))
        shared = Shared(root)
        for name in live_refresh:
            info = _derive_or_damaged(root, name, jobs[name], models.get(name), races, fronts.get(name), intents, facts, compute_auto_lod=False,
                                      shared=shared)
            if name in marked:
                sets.pop(name, None)
                trashed[name] = {'marker': marked[name], 'info': info}
            else:
                trashed.pop(name, None)
                sets[name] = info
    for name in sorted(to_refresh - set(jobs)):
        sets.pop(name, None)
        if name in marked:
            trashed[name] = {'marker': marked[name], 'info': None}
        else:
            trashed.pop(name, None)
    # Cross-set pass (`apply_auto`): re-apply to refreshed outfits AND any outfit borrowing shoes from a refreshed/removed set.
    affected = set(to_refresh) | removed
    donor_tags = {f'set:{n}' for n in affected}
    for name, info in list(sets.items()):
        if info.get('kind') != 'outfit' or not info.get('locked') or info.get('derive_error'):
            continue
        borrows = any(isinstance(c, dict) and c.get('source') in donor_tags for c in (info['decisions'].get('shoes') or {}).values())
        if name in to_refresh or borrows:
            target = info if name in live_refresh else dict(info)
            try:
                apply_auto(target, sets)
            except Exception:  # noqa: BLE001
                pass
            sets[name] = target
    return {'races': races, 'sets': sets, 'retired': retired, 'trashed': trashed}


def derive_all(root: Path) -> dict:
    key = ('derive', str(root))
    root_key = str(root)
    ttl = _ttl('derive')
    hit = _CACHE.get(key)
    if hit and ttl > 0 and hit[1] == _GEN[0] and time.monotonic() - hit[0] < ttl:
        return hit[2]
    with _LOCKS.setdefault('derive', threading.Lock()):
        hit = _CACHE.get(key)
        if hit and ttl > 0 and hit[1] == _GEN[0] and time.monotonic() - hit[0] < ttl:
            return hit[2]
        with _DIRTY_LOCK:
            gen, full_gen = _GEN[0], _FULL_GEN[0]
            dirty = _DIRTY.pop(root_key, set())
        if hit and ttl > 0 and _DERIVE_FULL_GEN.get(root_key) == full_gen and time.monotonic() - hit[0] < ttl:
            if not dirty:
                _CACHE[key] = (hit[0], gen, hit[2])
                return hit[2]
            value = _refresh_dirty_sets(root, hit[2], dirty)
            if value is not None:
                _CACHE[key] = (hit[0], gen, value)
                return value
        value = _derive_all(root)
        _DERIVE_FULL_GEN[root_key] = full_gen
        _CACHE[key] = (time.monotonic(), gen, value)
        return value


def _scan_errors(jobs: list[dict], models: dict | None) -> list[str]:
    return [job['scan_error'] for job in jobs if job.get('scan_error')] + ([models['scan_error']] if (models or {}).get('scan_error') else [])


def damaged_set(set_name: str, jobs: list[dict], models: dict | None, error: str) -> dict:
    """The info of a set whose scan or derivation failed (phase 4 review F14): visible (Approved tab, with the error as a badge), READ-ONLY
    (`decisions_error` is set, so every write refuses) and skipped by the orchestrator's reconcile (`derive_error`: no task is queued or
    cancelled and no ready.json is revoked on the strength of a broken derivation)."""
    try:
        dec, _dec_error = decisions.interpret(set_name, (models or {}).get('decisions'), (models or {}).get('decisions_error'))
    except Exception:  # noqa: BLE001
        dec, _dec_error = decisions.interpret(set_name, None, None)
    return {'name': set_name, 'kind': 'legacy', 'modules': [], 'stage': 'approved', 'units': [], 'builds': {}, 'build_counts': {}, 'rebuild': None,
            'bare_snaps': {}, 'bare_builds': {}, 'amount_changed': False, 'auto_amount': {}, 'fit_scores': {}, 'decisions': dec, 'decisions_error': f'the set could not be derived: {error}',
            'derive_error': error, 'rev': dec['rev'], 'jobs': jobs, 'required_races': [], 'not_converted': [], 'locked': bool(dec['lod_approval']),
            'races': [], 'ready': (models or {}).get('ready'), 'not_completed': [], 'recovering': []}


def _derive_or_damaged(root: Path, set_name: str, jobs: list[dict], models: dict | None, races: list[str], fronts: dict | None,
                       intents: list[dict], facts=None, compute_auto_lod: bool = True, shared: Shared | None = None) -> dict:
    """derive_set, isolated per set (F14): a scan error of one of its jobs / model folders or an exception of the derivation gives the damaged
    set (with its error) instead of breaking the derivation of every set."""
    errors = _scan_errors(jobs, models)
    if errors:
        return damaged_set(set_name, jobs, models, '; '.join(errors)[:500])
    try:
        return derive_set(root, set_name, jobs, models, races, fronts, intents, facts, compute_auto_lod=compute_auto_lod, shared=shared)
    except Exception as exc:  # noqa: BLE001
        return damaged_set(set_name, jobs, models, f'{type(exc).__name__}: {exc}'[:500])


def _derive_all(root: Path) -> dict:
    builds.load_valid_cache(root)
    races = serve._base_races(root)
    namespace = convert_list.read_namespace(root)        # ONE read for the thousands of job_set calls of this derivation
    jobs, retired = scan_jobs(root, races, namespace)
    models = scan_models(root, races, {name: model_sets(name, jobs[name]) for name in sorted(jobs)})
    fronts = fronts_index(root, races, namespace)
    intents = guard.list_intents(root)
    facts = progress.Facts(root, races, lambda prefix: job_set(prefix, races, root, namespace=namespace))
    shared = Shared(root, whole=True)                    # ONE read of the queue lanes and of each race's bare pointer for all the sets
    names = sorted(jobs)
    # Prime bare snapshots once before fanning out across DERIVE_POOL threads
    for race in races:
        shared.bare_snapshot(race)
    def _one(name: str):
        return name, _derive_or_damaged(root, name, jobs[name], models.get(name), races, fronts.get(name), intents, facts,
                                        compute_auto_lod=False, shared=shared)
    sets = dict(DERIVE_POOL.map(_one, names))
    builds.flush_valid_cache(root)
    # sets in the trash (DESIGN.md section 7) are NOT in `sets`: nothing that walks the sets (cards of the stage tabs, reconcile, Mix / donor
    # layers, rebuild stale) sees them. `trashed` = {set: {marker, info | None}} for the Trash tab and for set_trash.enforce.
    for info in sets.values():        # an outfit showing another set's shoes: its `shoes` auto Amount is that set's curve (DESIGN_PHASE3.md K)
        if info.get('kind') == 'outfit' and info.get('locked') and not info.get('derive_error'):
            try:
                apply_auto(info, sets)
            except Exception:  # noqa: BLE001  (display only: the values derive_set computed stay)
                pass
    marked = set_trash.trashed_sets(root)
    trashed = {name: {'marker': marker, 'info': sets.pop(name, None)} for name, marker in marked.items()}
    return {'races': races, 'sets': sets, 'retired': retired, 'trashed': trashed}


class _OtherSets:
    """The `sets` argument of apply_auto for a single-set derivation (`derive_shown`): `get(name)` derives that other set only when it is
    asked for (an outfit showing another set's shoes asks for the donor), exactly as `_derive_all` derived it."""

    def __init__(self, derive, known: dict) -> None:
        self._derive, self._known = derive, dict(known)

    def get(self, name, default=None):
        if name not in self._known:
            self._known[name] = self._derive(name)
        found = self._known[name]
        return default if found is None else found


def derive_shown(root: Path, set_name: str) -> tuple[dict | None, dict | None]:
    """(info | None, trash marker | None) of ONE set, exactly the entry `_derive_all` gives it (`sets[name]`, or `trashed[name]` = {marker,
    info} when the marker is not None) without deriving the other ~200 sets: the same scans (memoised by folder mtimes), fronts, intents and
    progress facts, then `_derive_or_damaged` of this set alone, and the cross-set pass of an outfit showing another set's shoes with only
    that donor set derived. For READS of one item (GET /api/v2/item); a write checks against `derive_one`. Not cached."""
    races = serve._base_races(root)
    namespace = convert_list.read_namespace(root)
    jobs, _retired = scan_jobs(root, races, namespace)
    marker = set_trash.trashed_sets(root).get(set_name)
    if set_name not in jobs:
        return None, marker
    fronts = fronts_index(root, races, namespace)
    intents = guard.list_intents(root)
    facts = progress.Facts(root, races, lambda prefix: job_set(prefix, races, root, namespace=namespace))
    shared = Shared(root)

    def one(name: str) -> dict | None:
        if name not in jobs:
            return None
        models = scan_models(root, races, {name: model_sets(name, jobs[name])})
        return _derive_or_damaged(root, name, jobs[name], models.get(name), races, fronts.get(name), intents, facts, compute_auto_lod=False,
                                  shared=shared)
    info = one(set_name)
    if info.get('kind') == 'outfit' and info.get('locked') and not info.get('derive_error'):
        try:
            apply_auto(info, _OtherSets(one, {set_name: info}))
        except Exception:  # noqa: BLE001  (display only: the values derive_set computed stay)
            pass
    return info, marker


def derive_one(root: Path, set_name: str, include_trashed: bool = False) -> dict | None:
    """One set, derived fresh from the folders (no TTL cache): what a write must check against, under the set's lock (a damaged set comes back
    as damaged_set: read-only). A set in the trash is None (every verb, LOD / Amount write and reconcile step then leaves it alone) unless
    `include_trashed` (set_trash's own recovery)."""
    if not include_trashed and set_trash.is_trashed(root, set_name):
        return None
    races = serve._base_races(root)
    namespace = convert_list.read_namespace(root)
    jobs, _retired = scan_jobs(root, races, namespace)
    if set_name not in jobs:
        return None
    models = scan_models(root, races, {set_name: model_sets(set_name, jobs[set_name])})
    return _derive_or_damaged(root, set_name, jobs[set_name], models[set_name], races, fronts_index(root, races, namespace).get(set_name),
                              guard.list_intents(root))


# ------------------------------------------------------------------------------------------------------------------ cards

def _unit_rank(unit: dict) -> tuple:
    return (race_rank(unit['race']), MODULE_RANK.get(unit['module'], 99))


def _unit_glb(root: Path, unit: dict) -> Path | None:
    if unit['status'] != 'reduced':
        return None
    return root / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module'] / 'reduced' / f'lod_error_{unit["lod"]}.glb'


def _first_front(info: dict) -> str | None:
    best = None
    for job in info['jobs']:
        for (race, module), images in job['views'].items():
            if images.get('front'):
                rank = (race_rank(race), MODULE_RANK.get(module, 99), job['stage'] != 'completed')
                if best is None or rank < best[0]:
                    best = (rank, images['front'])
    return best[1] if best else None


def _counts(units: list[dict]) -> dict:
    counts = {s: 0 for s in UNIT_STATUSES}
    for unit in units:
        counts[unit['status']] += 1
    return counts


def _alert_units(units: list[dict]) -> int:
    """Units whose job record carries a warning other than the (very common) per-level review list."""
    return sum(1 for u in units if u['warnings'])


def label_review_badge(root: Path, name: str, mismatch: list | None = None) -> dict | None:
    """Card badge for the set's label review (user request 2026-11-28): read from the run summary the label review writes
    (.codex_jobs/label_review/<set>/label_review_run.json, full_pass.py), else an older hand-run pass (an applied.json). Cheap: files only.
    `mismatch` (label_review_lane.lod_mismatch): units whose selected LOD is not the one their review covered; a finished review then says
    so instead of "label reviewed" (user 2026-11-29)."""
    folder = Path(root) / '.codex_jobs' / 'label_review' / name
    try:
        summary = json.loads((folder / 'label_review_run.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        summary = None
    status = summary.get('status') if isinstance(summary, dict) else None
    if mismatch and status in ('done', None):
        return {'text': 'label review: LOD changed', 'tone': 'warn'}
    if status == 'done':
        return {'text': 'label reviewed', 'tone': 'ok'}
    if status == 'failed':
        return {'text': 'label review failed', 'tone': 'error'}
    if status in ('running', 'preparing', 'judging', 'applying'):
        return {'text': 'label review running', 'tone': 'info'}
    if folder.is_dir() and (any(folder.glob('*/*/*/lod_*/applied.json')) or (folder / 'gloves_boots' / 'applied.json').is_file()):
        return {'text': 'label reviewed', 'tone': 'ok'}
    return None


def rebuild_badge(rebuild: dict) -> dict:
    """The card tag of a set whose stale layer builds are being rebuilt: `rebuilding: 9 of 12 current` (+ `, 1 running`) while one runs, else
    `rebuild queued: 9 of 12 current` (+ `, first at #N` = the queue position of its first queued build)."""
    done = f'{rebuild["current"]} of {rebuild["total"]} current'
    if rebuild['running']:
        return {'text': f'rebuilding: {done}, {rebuild["running"]} running' + (f', {rebuild["waiting"]} queued' if rebuild['waiting'] else ''), 'tone': 'info'}
    return {'text': f'rebuild queued: {done}' + (f', first at #{rebuild["position"]}' if rebuild.get('position') else ''), 'tone': 'info'}


LANE_LABELS = {
    'layers': 'layer builds',
    'colour_lod': 'Request LODs',
    'label_review': 'label review',
    'aligned_judge': 'auto judging',
    'monster_convert': 'monster conversion',
    'mirror': 'mirror build',
    'decimate': 'decimate bake',
    'views': 'views/fronts',
    'conversion': 'conversion',
    'colab': 'Colab reduction',
}


def _pending_processing_index(root: Path) -> dict[str, dict]:
    """{card_id: {running, queued, lanes: set[str]}} across all open background processing of `root`:
    SQLite queue tasks (`layers`, `colour_lod`, `label_review`, `monster_convert`), in-process `mirror_lane` & `decimate_lane` jobs,
    and pending/running batch view/front tasks in `.codex_jobs/_batch/tasks/`. Cached per TTL window and cleared by `invalidate`."""
    def _build() -> dict[str, dict]:
        out: dict[str, dict] = {}

        def add(cid: str, lane: str, running: int = 0, queued: int = 0) -> None:
            if not cid or (running <= 0 and queued <= 0):
                return
            rec = out.setdefault(cid, {'running': 0, 'queued': 0, 'lanes': set()})
            rec['running'] += running
            rec['queued'] += queued
            rec['lanes'].add(lane)

        try:
            q = taskqueue.for_root(root)
            if q.path.is_file():
                for row in q.tasks(state=taskqueue.OPEN, limit=10000):
                    sname = row.get('set_name')
                    lane = str(row.get('lane') or '')
                    if not sname or lane == 'bare':
                        continue
                    cid = sname if (lane == 'monster_convert' or str(sname).startswith('monster:')) else f'set:{sname}'
                    if row.get('state') == 'queued':
                        add(cid, lane, queued=1)
                    else:
                        add(cid, lane, running=1)
        except Exception:  # noqa: BLE001  (display badge only)
            pass

        for lane_name, mod in (('mirror', mirror_lane), ('decimate', decimate_lane)):
            try:
                for sname, (run_n, q_n) in mod.open_sets(root).items():
                    add(f'set:{sname}', lane_name, running=run_n, queued=q_n)
            except Exception:  # noqa: BLE001
                pass

        try:
            idx = progress.task_index(root)
            statuses = idx.get('status') or {}
            for tname, entry in (idx.get('tasks') or {}).items():
                st = (statuses.get(tname) or {}).get('state') or 'pending'
                if st not in ('pending', 'running'):
                    continue
                prefix = entry.get('prefix')
                if not prefix:
                    continue
                # Match both claimed (`set:<name>`) and unclaimed (`concept:<name>`) character cards by set prefix
                for cid in (f'set:{prefix}', f'name:{prefix}'):
                    if st == 'running':
                        add(cid, 'views', running=1)
                    else:
                        add(cid, 'views', queued=1)
        except Exception:  # noqa: BLE001
            pass

        return out

    return _cached('pending_processing', root, _build)


def _pending_badge(entry: dict | None, extra_running: int = 0, extra_queued: int = 0, extra_lanes: set[str] | None = None) -> dict | None:
    """The 'pending processing' badge (user request 2026-12-13) with a hover tooltip summarizing active/queued lanes, or None."""
    running = (entry['running'] if entry else 0) + extra_running
    queued = (entry['queued'] if entry else 0) + extra_queued
    if running <= 0 and queued <= 0:
        return None
    lanes = set(entry['lanes']) if entry else set()
    if extra_lanes:
        lanes |= extra_lanes
    parts = []
    if running:
        parts.append(f'{running} running')
    if queued:
        parts.append(f'{queued} queued')
    lane_text = ', '.join(LANE_LABELS.get(l, l) for l in sorted(lanes))
    title = 'Pending processing: ' + ', '.join(parts) + (f' ({lane_text})' if lane_text else '')
    return {'text': 'pending processing', 'tone': 'warn', 'title': title}


def _insert_pending_badge(badges: list[dict], badge_obj: dict | None) -> None:
    """Insert `pending processing` near the front of `badges`, right after any leading `error` badges so damaged-card ordering stays intact."""
    if not badge_obj or any(b.get('text') == 'pending processing' for b in badges):
        return
    pos = 0
    while pos < len(badges) and badges[pos].get('tone') == 'error':
        pos += 1
    badges.insert(pos, badge_obj)


def _unit_pipeline_pending(units: list[dict]) -> tuple[int, int, set[str]]:
    """Extra active/queued counts from unit pipeline progress (conversions, Colab reductions, live views/fronts) for a character set."""
    running = queued = 0
    lanes: set[str] = set()
    for u in units:
        if u.get('status') == 'dropped':
            continue
        prog = u.get('progress') or {}
        if u.get('status') == 'converting' or prog.get('converting_step'):
            running += 1
            lanes.add('conversion')
        cs = prog.get('colab_state')
        if cs in ('processing', 'uploading', 'downloading'):
            running += 1
            lanes.add('colab')
        elif cs in ('staged', 'queued', 'processed'):
            queued += 1
            lanes.add('colab')
        for key in ('views_state', 'fronts_state'):
            vs = prog.get(key)
            if vs == 'running':
                running += 1
                lanes.add('views')
            elif vs == 'pending':
                queued += 1
                lanes.add('views')
    return running, queued, lanes


def set_card(root: Path, info: dict) -> dict:
    name, stage, units = info['name'], info['stage'], info['units']
    live = [u for u in units if u['status'] != 'dropped']
    counts = _counts(units)
    badges = []
    thumbnail = model = kind = None
    if info.get('derive_error'):
        badges.append({'text': f'damaged: {info["derive_error"][:160]}', 'tone': 'error'})
    elif info['decisions_error']:
        badges.append({'text': 'decisions unreadable', 'tone': 'error'})
    if info.get('recovering'):
        badges.append({'text': 'recovering: read-only', 'tone': 'error'})
    if stage == 'approved':
        badges.append({'text': f'reduced {counts["reduced"]}/{len(live)}', 'tone': 'info'})
        plain = (('converting', 'info'), ('ready', 'info'), ('views', 'info'), ('held', 'warn'), ('failed', 'error'), ('missing', 'warn'),
                 ('pin_missing', 'error'))
        if any(u.get('progress') for u in live):
            # with unit progress (DESIGN_PHASE4.md H) views / converting / held / failed come as `views a/b`, `converting n/m`, `held n`,
            # `not in convert list`, `excluded from convert list`, `failed n`; the plain status counts stay for the rest
            badges += progress.card_badges(units)
            plain = (('ready', 'info'), ('missing', 'warn'), ('pin_missing', 'error'))
        for status, tone in plain:
            if counts[status]:
                badges.append({'text': f'{status.replace("_", " ")} {counts[status]}', 'tone': tone})
    else:
        saved = sum(u['lod_saved'] for u in live)
        badges.append({'text': f'LOD picked {saved}/{len(live)}', 'tone': 'ok' if saved == len(live) else 'info'})
        if counts['pin_missing']:
            badges.append({'text': f'approved conversion missing {counts["pin_missing"]}', 'tone': 'error'})
        if any(u.get('multi') for u in live):
            badges.append({'text': 'several conversions', 'tone': 'warn'})
        first = min((u for u in live if u['status'] == 'reduced'), key=_unit_rank, default=None)
        glb = _unit_glb(root, first) if first else None
        if glb:
            model = serve.rel_url(root, glb)
            thumbnail = serve.fresh_thumb(root, glb)
            kind = 'render' if thumbnail else None
    counts = info.get('build_counts') or {}
    if info['decisions']['lod_approval'] and counts.get('total'):
        if stage == '3d':
            if counts['building']:
                badges.append({'text': f'building {counts["built"]}/{counts["total"]}', 'tone': 'info'})
            if counts['failed']:
                badges.append({'text': f'build failed {counts["failed"]}', 'tone': 'error'})
            if counts['none']:
                badges.append({'text': f'not built {counts["none"]}', 'tone': 'warn'})
        if counts.get('source_changed'):
            badges.append({'text': f'source changed {counts["source_changed"]}', 'tone': 'error'})
        if counts.get('needs_review'):
            badges.append({'text': f'needs 3D review {counts["needs_review"]}', 'tone': 'error'})
        if counts.get('damaged'):
            badges.append({'text': f'damaged build {counts["damaged"]}', 'tone': 'error'})
    if info['decisions']['lod_approval']:
        rebuild = info.get('rebuild')
        # stale bare layers count too (re-check R14); the ones with a queued / running rebuild are in the "rebuilding" tag instead
        stale_n = counts.get('stale', 0) + counts.get('stale_bare', 0) - ((rebuild['waiting'] + rebuild['running']) if rebuild else 0)
        if stale_n > 0:
            badges.append({'text': f'stale {stale_n}', 'tone': 'warn'})
        if rebuild:
            badges.append(rebuild_badge(rebuild))
    fit = fit_summary(info)
    if fit and stage == 'aligned':
        badges.append({'text': f'inside {round(fit["score"] * 100)}% · auto {fit["auto"]}', 'tone': 'warn' if fit['auto'] >= 50 else 'info'})
    if info.get('amount_changed'):
        badges.append({'text': 'amount changed since approval', 'tone': 'warn'})
    if info.get('shoes_changed'):
        badges.append({'text': 'shoes changed since approval', 'tone': 'warn'})
    if info.get('hand_fit_changed'):
        badges.append({'text': 'glove hand fit changed since approval', 'tone': 'warn'})
    if info.get('foot_fit_changed'):
        badges.append({'text': 'boot foot fit changed since approval', 'tone': 'warn'})
    if info.get('hands_changed'):
        badges.append({'text': 'hands changed since approval', 'tone': 'warn'})
    if info.get('hand_align_changed'):
        badges.append({'text': 'arm alignment changed since approval', 'tone': 'warn'})
    if info.get('aligned_mirror_changed'):
        badges.append({'text': 'mirror changed since approval', 'tone': 'warn'})
    if info.get('stitch_changed'):
        badges.append({'text': 'stitch changed since approval', 'tone': 'warn'})
    if info.get('decimate_changed'):
        badges.append({'text': 'decimate changed since approval', 'tone': 'warn'})
    alerts = _alert_units(live)
    if alerts:
        badges.append({'text': f'warnings {alerts}', 'tone': 'warn'})
    if info['decisions']['dropped']:
        badges.append({'text': 'dropped: ' + ', '.join(sorted(info['decisions']['dropped'])), 'tone': 'warn'})
    if stage != 'approved':
        try:
            import label_review_lane
            mismatch = label_review_lane.lod_mismatch(root, info)
        except Exception:  # noqa: BLE001  (display only)
            mismatch = []
        lr = label_review_badge(root, name, mismatch)
        if lr:
            badges.append(lr)
    if stage in ('aligned', 'completed'):
        aj = info['decisions'].get('auto_judge') if isinstance(info['decisions'].get('auto_judge'), dict) else None
        if aj and aj.get('status') == 'done':
            races_j = aj.get('races') or {}
            own_n = sum(1 for v in races_j.values() if isinstance(v, dict) and v.get('action') == 'own')
            donor_n = sum(1 for v in races_j.values() if isinstance(v, dict) and v.get('action') == 'donor')
            parts_j = []
            if own_n:
                parts_j.append(f'{own_n} own')
            if donor_n:
                parts_j.append(f'{donor_n} donor')
            if info['kind'] == 'armour':
                parts_j.append(f'{len(races_j)} boots checked')
            j_tip = f'Auto judged ({aj.get("model") or "Neon"})' + (': ' + ', '.join(parts_j) if parts_j else '')
            badges.append({'text': 'judged', 'tone': 'ok', 'title': j_tip})
            flagged = aj.get('needs_manual_review') or []
            if flagged and stage == 'aligned':
                f_tip = 'Needs manual review: ' + '; '.join(f'{x.get("race")}: {x.get("reason")}' for x in flagged[:6] if isinstance(x, dict))
                badges.append({'text': 'needs manual review', 'tone': 'warn', 'title': f_tip[:400]})
        bedits = info['decisions'].get('blender_edit') if isinstance(info['decisions'].get('blender_edit'), dict) else {}
        if bedits:
            b_tip = 'Blender edited: ' + '; '.join(f'{k}: {(v.get("note") or ", ".join(v.get("slots") or []))[:80]}' for k, v in sorted(bedits.items())[:8])
            badges.append({'text': f'blender edited ({len(bedits)})', 'tone': 'info', 'title': b_tip[:400]})
        remakes = info['decisions'].get('remake_races') if isinstance(info['decisions'].get('remake_races'), dict) else {}
        if remakes:
            r_tip = 'Flagged for remake: ' + '; '.join(f'{r}: {why[:80]}' for r, why in sorted(remakes.items())[:8])
            badges.append({'text': f'needs remake ({len(remakes)})', 'tone': 'error', 'title': r_tip[:400]})
        for tag in (info['decisions'].get('tags') or []):
            if isinstance(tag, str) and tag:
                badges.append({'text': tag, 'tone': 'ok' if tag.startswith('ai-batch') else 'info'})
    if not thumbnail:
        thumbnail = _first_front(info)
        kind = 'fallback' if thumbnail and model else None      # a model exists: the client renders the real thumbnail over it
    views_only = progress.views_only_state(units) if stage == 'approved' else None
    p_idx = _pending_processing_index(root)
    p_entry = p_idx.get(f'set:{name}')
    p_run, p_q, p_lanes = _unit_pipeline_pending(live) if stage == 'approved' else (0, 0, set())
    if p_entry and 'views' in p_entry['lanes'] and 'views' in p_lanes:
        # avoid double-counting views already tallied via task_index
        p_lanes = p_lanes - {'views'}
    _insert_pending_badge(badges, _pending_badge(p_entry, p_run, p_q, p_lanes))
    aj_dec = info['decisions'].get('auto_judge') if isinstance(info['decisions'].get('auto_judge'), dict) else None
    aj_card = {
        'done': bool(aj_dec and aj_dec.get('status') == 'done'),
        'pending': bool((p_entry and 'aligned_judge' in p_entry['lanes']) or (info['decisions'].get('auto_judge_pending') and stage == 'aligned')),
        'needs_review': len((aj_dec or {}).get('needs_manual_review') or []),
    } if stage == 'aligned' else None
    return {'id': f'set:{name}', 'type': 'character', 'kind': info['kind'], 'name': name, 'title': pretty(name), 'stage': stage,
            'thumbnail': thumbnail, 'thumbnail_kind': kind, 'model': model, 'races': info['races'], 'badges': badges,
            'actions': [] if info.get('recovering') else ['trash'],        # every claimed stage: move the set to the trash (DESIGN.md 7)
            'progress': {race: {u['module']: card_progress(u) for u in units if u['race'] == race} for race in sorted({u['race'] for u in units})}
            if stage == 'approved' else None,
            # "Approve (views only)" (user 2026-12-05): None, or {state: 'waiting' (views still being made) | 'done' (every live unit's views are
            # complete: what Release all views-only releases)}
            'views_only': {'state': views_only} if views_only else None,
            # Approved tab bulk buttons (user 2026-12-26): actionable failed (view/front tasks + maxed-out convert jobs) and supervisor-held units
            'approved_bulk': progress.approved_bulk_summary(units) if stage == 'approved' and not info.get('recovering') and not info.get('decisions_error') else None,
            # the set's LODs are approved (labels are view only): the 3D cards then have no Multi-paint button (user request 2026-12-11)
            'locked': bool(info.get('locked') or info['decisions']['lod_approval']),
            'aligned_judge': aj_card,
            'fit': fit}                     # the worst race's inside share at Amount 0 (the Aligned tab's Worst fit first order), or null


def fit_summary(info: dict) -> dict | None:
    """`card.fit` = {score, race, auto, races: {race: {score, auto}}} of a locked set: `score` / `race` / `auto` of its WORST race (the largest
    share of garment inside the body at Amount 0 above the curves' floors, auto_amount.race_score; `raw` per race is the plain share), or None when no race has a score (old builds)."""
    scores = {race: v for race, v in (info.get('fit_scores') or {}).items() if isinstance(v, dict) and v.get('score') is not None}
    if not scores:
        return None
    worst = max(scores, key=lambda race: (scores[race]['score'], race))
    return {'score': scores[worst]['score'], 'race': worst, 'auto': scores[worst]['auto'], 'races': scores}


def card_progress(unit: dict) -> dict | str:
    """`card.progress[race][module]` (DESIGN_PHASE4.md H.1): the unit's progress record {status, views_done, views_total, held_reason,
    converting_step, error}; just the status text when the derivation carried no progress (a fresh single-set derivation)."""
    p = unit.get('progress')
    if not p:
        return unit['status']
    out = {'status': unit['status'], 'views_done': p['views_done'], 'views_total': p['views_total'], 'held_reason': p['held_reason'],
           'converting_step': p['converting_step'], 'colab_state': p.get('colab_state'), 'colab_step': p.get('colab_step'), 'error': p['error']}
    if p.get('views_only'):          # "Approve (views only)" (user 2026-12-05): only these units carry the two extra keys (the shape of every other one is unchanged)
        out |= {'views_only': True, 'held_kind': p.get('held_kind')}
    return out


def _concept_kind(raw: dict) -> str:
    if raw.get('kind') == 'legacy':
        return 'legacy'
    modules = {m for race in raw.get('races', []) for m in race.get('images', {})}
    return 'armour' if modules & set(ARMOUR_MODULES) else 'outfit'


VIEW_FILES = ('front.png', 'front_three_quarter.png', 'back.png', 'back_three_quarter.png')
EXTRA_VIEW_FILES = ('front_three_quarter.png', 'back.png', 'back_three_quarter.png')


def provisional_views_badge(root: Path, set_name: str) -> dict:
    """Provisional-tab card badge showing whether views have been generated for `set_name`:
    `views generated` (all 4 views exist for every found module), `views a/b` (partial), or `no views`."""
    done = total = 0
    # 1. Check multi-view subfolders directly under provisional/<set_name>/<race>/<module>/
    pdir = root / 'provisional' / set_name
    if pdir.is_dir():
        try:
            for race_dir in pdir.iterdir():
                if not race_dir.is_dir() or race_dir.name.startswith('.'):
                    continue
                for mod_dir in race_dir.iterdir():
                    if not mod_dir.is_dir() or mod_dir.name.startswith('.'):
                        continue
                    present = sum(1 for v in VIEW_FILES if (mod_dir / v).is_file())
                    if present:
                        done += present
                        total += len(VIEW_FILES)
                # Also check flat extra view files `<module>_back.png` etc. if any exist beside fronts
                if total == 0:
                    extra = [p for p in race_dir.iterdir() if p.is_file() and p.name.endswith(
                        ('_front_three_quarter.png', '_back.png', '_back_three_quarter.png'))]
                    if extra:
                        done += len(extra)
                        total += max(len(extra), len(EXTRA_VIEW_FILES))
        except OSError:
            pass
    # 2. Check any existing pipeline job folder for this set (e.g., views generated before unapprove)
    if total == 0:
        for stage in JOB_STAGES:
            sroot = root / stage
            if not sroot.is_dir():
                continue
            try:
                for jdir in sroot.iterdir():
                    if not jdir.is_dir():
                        continue
                    prefix = jdir.name.split('--', 1)[0]
                    if prefix != set_name and not prefix.startswith(set_name + '_'):
                        continue
                    for race_dir in jdir.iterdir():
                        if not race_dir.is_dir() or race_dir.name.startswith('.'):
                            continue
                        for mod_dir in race_dir.iterdir():
                            if not mod_dir.is_dir() or mod_dir.name.startswith('.'):
                                continue
                            done += sum(1 for v in VIEW_FILES if (mod_dir / v).is_file())
                            total += len(VIEW_FILES)
            except OSError:
                continue
    if total > 0 and done >= total:
        return {'text': 'views generated', 'tone': 'ok'}
    if done > 0:
        return {'text': f'views {done}/{total}', 'tone': 'info'}
    return {'text': 'no views', 'tone': ''}


def concept_card(raw: dict, tab: str) -> dict:
    """Card of a serve.py concept-stage entry (set or flat legacy entry)."""
    races = raw.get('races') or []
    legacy = raw.get('kind') == 'legacy'
    best = None
    for race in races:
        for module, url in (race.get('images') or {}).items():
            rank = (race_rank(race['name']), MODULE_RANK.get(module, 99))
            if url and (best is None or rank < best[0]):
                best = (rank, url)
    badges = []
    if raw.get('incomplete'):
        badges.append({'text': 'incomplete', 'tone': 'warn'})
    if raw.get('origin'):
        badges.append({'text': f'from {raw["origin"]}', 'tone': 'info'})
    if tab == 'approved':
        badges.append({'text': 'waiting to be claimed', 'tone': 'info'})
    actions = (LEGACY_ACTIONS if legacy else CONCEPT_ACTIONS).get(tab, [])
    return {'id': raw['id'], 'type': 'character', 'kind': _concept_kind(raw), 'name': raw['name'], 'title': pretty(raw['name']), 'stage': tab,
            'thumbnail': best[1] if best else None, 'thumbnail_kind': None, 'model': None, 'races': sorted(r['name'] for r in races), 'badges': badges,
            'actions': list(actions), 'progress': None}


RECOVERY_KINDS = {'flat_move': 'interrupted move', 'files_tx': 'interrupted write', 'unreadable': 'unreadable record',
                  set_trash.KIND: 'interrupted trash / restore'}


def recovery_card(rec: dict) -> dict:
    """A Trash-tab card for an interrupted multi-step change (guard.py intents). Moves: Complete / Roll back. Writes: Roll back; a write whose
    files were changed again since (`conflict`) needs a manual choice: Complete = keep the files as they are now, Roll back = restore the backups."""
    kind = rec.get('kind')
    conflict = bool(rec.get('conflict'))
    actions = ['complete', 'rollback'] if kind in ('flat_move', set_trash.KIND) or conflict else ['rollback']
    badges = [{'text': RECOVERY_KINDS.get(kind, str(kind)), 'tone': 'warn'}, {'text': str(rec.get('created') or '')[:19], 'tone': 'info'}]
    if conflict:
        badges.insert(0, {'text': 'conflict: choose keep or restore', 'tone': 'error'})
    owner = guard.intent_set(rec)
    if owner:
        badges.append({'text': f'set {owner} read-only', 'tone': 'warn'})
    return {'id': f'intent:{rec["id"]}', 'type': 'character', 'kind': 'recovery', 'name': rec['id'],
            'title': f'Recovery: {rec.get("label") or RECOVERY_KINDS.get(kind, kind)}', 'stage': 'trash', 'thumbnail': None, 'thumbnail_kind': None,
            'model': None, 'races': [], 'badges': badges, 'actions': actions, 'progress': None}


STAGE_LABELS = {'approved': 'Approved', '3d': '3D', 'aligned': 'Aligned', 'completed': 'Completed', 'experiment_a': 'Experiment A'}


def trashed_card(root: Path, name: str, entry: dict) -> dict:
    """Trash-tab card of a claimed set in the trash (`derive_all()['trashed']` entry: its marker and, while its job folders exist, its
    derivation). The id stays `set:<name>`; the only verb is `restore` (none while the marker cannot be read). No model is offered, so the
    client never renders (and writes) a thumbnail for a trashed set."""
    marker, info = entry.get('marker') or {}, entry.get('info')
    stage = marker.get('stage') or (info or {}).get('stage')
    badges = [{'text': f'trashed from {STAGE_LABELS.get(stage, stage or "?")}', 'tone': 'info'}]
    if marker.get('trashed_at'):
        badges.append({'text': str(marker['trashed_at'])[:19], 'tone': 'info'})
    if marker.get('error'):
        badges.insert(0, {'text': 'trash record unreadable', 'tone': 'error'})
    if info is None:
        badges.append({'text': 'no job folder found', 'tone': 'warn'})
    elif info.get('recovering'):
        badges.append({'text': 'recovering: read-only', 'tone': 'error'})
    card = set_card(root, info) if info else {'id': f'set:{name}', 'type': 'character', 'kind': marker.get('kind') or 'legacy', 'name': name,
                                              'title': pretty(name), 'thumbnail': None, 'thumbnail_kind': None, 'races': []}
    render = card.get('thumbnail_kind') == 'render'
    return card | {'stage': 'trash', 'badges': badges, 'model': None, 'progress': None, 'thumbnail_kind': 'render' if render else None,
                   'actions': [] if marker.get('error') or (info or {}).get('recovering') else ['restore']}


def trashed_item(root: Path, name: str, entry: dict) -> dict:
    """Item of a trashed set for the Trash tab's dialog (the concept dialog's shape): the front view of every race / module, and the
    trash record (when, from which stage, what stays in place, what Restore lifts) as the details."""
    marker, info = entry.get('marker') or {}, entry.get('info')
    fronts: dict[str, dict[str, str]] = {}
    for job in (info or {}).get('jobs') or []:
        for (race, module), images in job['views'].items():
            if images.get('front'):
                fronts.setdefault(race, {}).setdefault(module, images['front'])
    facts = {'trashed_at': marker.get('trashed_at'), 'from_stage': marker.get('stage'), 'job_folders': marker.get('jobs'),
             'model_folders': marker.get('models'), 'exclude_lines_added': marker.get('excludes'),
             'exclude_lines_already_there': marker.get('excludes_present'), 'tasks_withdrawn': len(marker.get('tasks') or []),
             'record': f'{set_trash.TRASH}/{name}/{set_trash.MARKER}', 'error': marker.get('error'), 'note': marker.get('note')}
    facts = {k: v for k, v in facts.items() if v not in (None, '', [])}
    races = [{'name': race, 'images': {m: fronts[race][m] for m in sorted(fronts[race], key=lambda m: (MODULE_RANK.get(m, 99), m))}, 'info': {}}
             for race in sorted(fronts, key=race_rank)] or [{'name': 'trash', 'images': {}, 'info': {}}]
    races[0]['info'] = {'trash': facts}
    return trashed_card(root, name, entry) | {'detail': {'races': races}}


def review_card(raw: dict) -> dict:
    modules = {e.get('module') for e in raw.get('entries', [])}
    model = next((p['model'] for p in raw.get('previews', []) if p.get('model')), None)
    return {'id': raw['id'], 'type': 'character', 'kind': 'armour' if modules & set(ARMOUR_MODULES) else 'outfit', 'name': raw['name'],
            'title': raw['name'], 'stage': 'review', 'thumbnail': raw.get('thumbnail'), 'thumbnail_kind': None, 'model': model,
            'races': sorted((raw.get('previews_by_race') or {})), 'badges': [], 'actions': [], 'progress': None}


def _by_name(cards: list[dict]) -> list[dict]:
    return sorted(cards, key=lambda c: (c['name'], c['id']))


def state(root: Path) -> dict:
    return _cached('state', root, lambda: _build_state(root))


def _build_state(root: Path) -> dict:
    stages = ('concepts', 'provisional', 'approved')
    futures = {
        'derived': POOL.submit(derive_all, root),
        'concepts': {s: POOL.submit(serve.concepts, root, s) for s in stages},
        'archive': POOL.submit(serve.concepts, root, 'archive'),
        'trash': POOL.submit(serve.trash_cards, root),
        'review': POOL.submit(serve.review_cards, root),
        'monsters': POOL.submit(monsters_v2.state_cards, root),     # phase 5: {tab: [card]} of concepts and variants
    }
    derived = futures['derived'].result()
    tabs: dict[str, list[dict]] = {tab: [] for tab in TABS}
    trashed = derived.get('trashed') or {}
    claimed = set(derived['sets']) | set(trashed)           # leftover race fronts of a trashed set are no concept card either
    for stage in stages:
        tabs[stage] = [concept_card(c, stage) for c in futures['concepts'][stage].result() if c['name'] not in claimed or c['kind'] == 'legacy']
    for card in tabs['provisional']:
        if card.get('kind') != 'legacy':
            card['badges'].append(provisional_views_badge(root, card['name']))
    views_only = convert_list.read_views_only(root)
    for card in tabs['approved']:          # approved with "Approve (views only)", not claimed yet: the claim is still to come
        if card['name'] in views_only:
            card['badges'].append({'text': 'views only', 'tone': 'info'})
    tabs['archive'] = [concept_card(c, 'archive') for c in futures['archive'].result()]
    tabs['trash'] = [concept_card(c, 'trash') for c in futures['trash'].result()] + [recovery_card(rec) for rec in guard.list_intents(root)]
    tabs['trash'] += [trashed_card(root, name, entry) for name, entry in trashed.items()]
    tabs['review'] = [review_card(c) for c in futures['review'].result()]
    for info in derived['sets'].values():
        exp_tab = (info.get('decisions') or {}).get('experiment_tab')
        dest = exp_tab if exp_tab in tabs else info['stage']
        tabs[dest].append(set_card(root, info))
    for tab, cards in futures['monsters'].result().items():
        tabs[tab].extend(cards)
    p_idx = _pending_processing_index(root)
    for tab, cards in tabs.items():
        for card in cards:
            cid = str(card.get('id') or '')
            if cid.startswith('set:') and tab != 'trash':
                continue                                               # set_card already applied it
            entry = p_idx.get(cid) or p_idx.get(f'name:{card.get("name")}')
            extra_q = 1 if (tab == 'approved' and card.get('type') == 'character' and not cid.startswith('set:') and card.get('name') not in views_only) else 0
            extra_lanes = {'views'} if extra_q else set()
            _insert_pending_badge(card['badges'], _pending_badge(entry, 0, extra_q, extra_lanes))
    return {'races': derived['races'], 'tabs': {tab: _by_name(cards) for tab, cards in tabs.items()}, 'queue': None, 'credits': None, 'paused': None,
            'stale': stale_summary(derived)}


def stale_summary(derived: dict) -> dict:
    """`state.stale` (re-check R14): what the Queue's Rebuild stale would rebuild: {units: n, bare: [race], sets: [set]} over the approved sets
    in 3d / aligned / completed (stale published units, and the stale bare builds of their live races)."""
    units, bare, sets = 0, set(), []
    for name, info in sorted(derived['sets'].items()):
        if not info['locked'] or info['stage'] not in ('3d', 'aligned', 'completed'):
            continue
        n = (info.get('build_counts') or {}).get('stale', 0)
        races = {race for race, rec in (info.get('bare_builds') or {}).items() if rec['status'] == 'stale'}
        if n or races:
            units += n
            bare |= races
            sets.append(name)
    return {'units': units, 'bare': sorted(bare), 'sets': sets}


# ------------------------------------------------------------------------------------------------------------------- item

class NotFound(Exception):
    pass


def _colour_lod_method(entry: dict) -> str | None:
    """'old' for legacy per-region `sections` colour LODs, 'new' for smooth attr_qem + Stage-2 cleanup colour LODs, None when unknown."""
    if not isinstance(entry, dict) or not entry:
        return None
    if entry.get('simplify_mode') == 'sections' or (isinstance(entry.get('sections'), dict) and entry['sections']):
        return 'old'
    return 'new'


def _lods_of(root: Path, unit: dict) -> dict:
    """{lod: {url, faces, method?}} of the unit: the standard levels always, the colour levels (`0p4c` ...) only where their GLB exists (extras, never required,
    made at conversion since 2026-11-29 or by the colour_lod lane; faces and method from reduced/colour_lods.json)."""
    module = root / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module']
    reduced = module / 'reduced'
    standard = read_json(reduced / 'manifest.json').get('levels') or {}
    colour_lvs = (lod_levels.colour_record(reduced).get('levels') or {})
    out = {}
    for lv in lod_levels.ALL:
        if lod_levels.is_colour(lv):
            if not (reduced / f'lod_error_{lv}.glb').is_file():
                continue
            entry = colour_lvs.get(lv) if isinstance(colour_lvs.get(lv), dict) else {}
            faces = entry.get('triangles') if isinstance(entry.get('triangles'), int) else entry.get('faces')
            rec = {'url': serve.rel_url(root, reduced / f'lod_error_{lv}.glb'), 'faces': faces if isinstance(faces, int) else None}
            method = _colour_lod_method(entry)
            if method:
                rec['method'] = method
            out[lv] = rec
        else:
            entry = standard.get(lv) if isinstance(standard.get(lv), dict) else {}
            faces = entry.get('triangles') if isinstance(entry.get('triangles'), int) else entry.get('faces')
            out[lv] = {'url': serve.rel_url(root, reduced / f'lod_error_{lv}.glb'), 'faces': faces if isinstance(faces, int) else None}
    return out


def _label_edits(root: Path, unit: dict) -> dict:
    """{lod: {faces, marks, updated_at, source_sha256}} of the face label edits painted in the 3D modal (paint_labels.py)."""
    import paint_labels
    try:
        return paint_labels.summary(root / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module'])
    except OSError:
        return {}


def _label_review(root: Path, info: dict) -> dict | None:
    """`item.label_review`: the state of the set's label review task and whether one can be queued (label_review_lane.status)."""
    import label_review_lane
    try:
        return label_review_lane.status(root, info)
    except Exception:  # noqa: BLE001  (display only: the queue is a derived cache)
        return None


def _aligned_judge(root: Path, info: dict) -> dict | None:
    """`item.aligned_judge`: status of automatic Aligned judging (aligned_judge_lane.status)."""
    import aligned_judge_lane
    try:
        return aligned_judge_lane.status(root, info)
    except Exception:  # noqa: BLE001
        return None


def _clean_hems(root: Path, info: dict) -> dict | None:
    """`item.clean_hems`: whether the 3D dialog's Clean hems can run and its last run (clean_hems.status)."""
    import clean_hems
    try:
        return clean_hems.status(root, info)
    except Exception:  # noqa: BLE001  (display only)
        return None


def _colour_lod(root: Path, info: dict) -> dict | None:
    """`item.colour_lod`: the colour LOD tasks of the set's units and whether they can be queued (colour_lod_lane.status)."""
    import colour_lod_lane
    try:
        return colour_lod_lane.status(root, info)
    except Exception:  # noqa: BLE001  (display only: the queue is a derived cache)
        return None


def backup_dir_for_set(root: Path, set_name: str) -> Path | None:
    """Newest backup folder under `backups/` whose `snapshot/models/<set_name>/pipeline_v2.json` exists."""
    broot = Path(root) / 'backups'
    if not broot.is_dir():
        return None
    for entry in sorted(broot.iterdir(), key=lambda p: p.name, reverse=True):
        if entry.is_dir() and (entry / 'snapshot' / 'models' / set_name / decisions.FILENAME).is_file():
            return entry
    return None


def _stamp_url(root: Path, url: str) -> str:
    """Append `?v=<mtime_ns>` to a `/files/` URL so in-place external edits to Experiment A GLBs bypass cached bytes."""
    if not isinstance(url, str) or not url.startswith('/files/') or '?' in url:
        return url
    rel = unquote(url.removeprefix('/files/'))
    try:
        st = os.stat(Path(root) / rel)
    except OSError:
        return url
    return f'{url}?v={st.st_mtime_ns:x}-{st.st_size:x}'


def _stamp_builds(root: Path, item_builds: dict) -> dict:
    out = {}
    for key, rec in (item_builds or {}).items():
        if not isinstance(rec, dict) or not isinstance(rec.get('slots'), dict):
            out[key] = rec
            continue
        stamped = dict(rec)
        stamped['slots'] = {s: _stamp_url(root, u) for s, u in rec['slots'].items()}
        if isinstance(rec.get('limbs'), dict) and isinstance(rec['limbs'].get('base_slots'), dict):
            limbs = dict(rec['limbs'])
            limbs['base_slots'] = {s: _stamp_url(root, u) for s, u in limbs['base_slots'].items()}
            stamped['limbs'] = limbs
        out[key] = stamped
    return out


def set_item(root: Path, set_name: str) -> dict:
    """GET /api/v2/item of a set. From the derivation of every set while one is cached (`derive_all` inside its TTL window); otherwise only
    THIS set is derived (`derive_shown`: the same answer; a full derivation takes many seconds and every dialog asks for one item)."""
    derived = _peek('derive', root)
    if derived is not None:
        info = derived['sets'].get(set_name)
        entry = None if info else (derived.get('trashed') or {}).get(set_name)
    else:
        info, marker = derive_shown(root, set_name)
        entry = {'marker': marker, 'info': info} if marker is not None else None
        info = None if entry else info
    if not info:
        if entry:
            return trashed_item(root, set_name, entry)
        raise NotFound(f'Unknown set {set_name}')
    return set_item_of(root, info)


def set_item_backup(root: Path, set_name: str) -> dict:
    """GET /api/v2/item?id=set:<name>&backup=1: read-only backup snapshot of an Experiment A set for before/after comparison."""
    bdir = backup_dir_for_set(root, set_name)
    if bdir is None:
        raise NotFound(f'No backup found for set {set_name}')
    derived = _peek('derive', root)
    info = derived['sets'].get(set_name) if derived is not None else derive_shown(root, set_name)[0]
    if not info:
        raise NotFound(f'Unknown set {set_name}')
    b_models = bdir / 'snapshot' / 'models' / set_name
    raw_dec = json.loads((b_models / decisions.FILENAME).read_text(encoding='utf-8-sig'))
    b_dec = decisions.defaults(set_name) | (raw_dec if isinstance(raw_dec, dict) else {})
    approved = (b_dec.get('lod_approval') or {}).get('units') or {}
    b_builds: dict[str, dict] = {}
    for unit in info['units']:
        key = f'{unit["race"]}/{unit["module"]}'
        appr = approved.get(key)
        if not isinstance(appr, dict) or not appr.get('lod'):
            continue
        lod = appr['lod']
        b_layers = b_models / unit['job'] / unit['race'] / unit['module'] / 'layers'
        ptr = builds.read_json(b_layers / f'current_{lod}.json')
        if not isinstance(ptr, dict) or not ptr.get('build_id') or not isinstance(ptr.get('slots'), dict):
            continue
        slots = builds.slot_urls(root, b_layers, ptr)
        rec: dict = {
            'status': 'published', 'build_id': ptr['build_id'], 'lod': lod, 'slots': slots,
            'warnings': list(ptr.get('warnings') or []), 'metrics': dict(ptr.get('metrics') or {}),
        }
        # Apply backup stitch method if saved in the backup snapshot's pipeline_v2.json
        method = stitch_choice(b_dec, unit['race'], default=False)
        if method and method != 'weld':
            pack = builds.read_json(b_layers / f'current_{lod}__stitch.json')
            if isinstance(pack, dict) and isinstance(pack.get('slots'), dict):
                pack_urls = builds.slot_urls(root, b_layers, pack)
                base_slots, bare_under, under_map = {}, [], {}
                for sl in builds.limb_slots(unit['module'], slots):
                    pk_key = f'{sl}__{method}'
                    if pk_key in pack_urls:
                        base_slots[sl] = slots[sl]
                        slots[sl] = pack_urls[pk_key]
                        if method == 'garment':
                            bare_under.append(sl)
                            uk = f'{pk_key}_under'
                            if uk in pack_urls:
                                slots[uk] = pack_urls[uk]
                                under_map[sl] = uk
                if base_slots:
                    rec['slots'] = slots
                    rec['limbs'] = {'method': method, 'build_id': pack.get('build_id'), 'base_slots': base_slots,
                                    'bare_under': bare_under, 'under': under_map}
        # Apply backup blender_edit if saved in the backup snapshot
        be = (b_dec.get('blender_edit') or {}).get(key)
        if isinstance(be, dict) and be.get('source_build_id') == rec['build_id'] and be.get('build_id'):
            bptr = builds.read_json(b_layers / str(be['build_id']) / 'build.json')
            if isinstance(bptr, dict) and isinstance(bptr.get('slots'), dict):
                burls = builds.slot_urls(root, b_layers, bptr)
                applied = [s for s in (be.get('slots') or []) if s in burls]
                if applied:
                    rec['slots'] = dict(rec['slots']) | {s: burls[s] for s in applied}
                    rec['blender_edit'] = {'build_id': bptr['build_id'], 'slots': applied,
                                           'source_build_id': be['source_build_id'], 'note': str(be.get('note') or '')}
        b_builds[key] = rec
    b_info = dict(info, decisions=b_dec, rev=int(b_dec.get('rev') or 0), builds=b_builds,
                  limbs={}, hand_align_parts={}, aligned_mirrors={}, locked=bool(b_dec.get('lod_approval')))
    apply_auto(b_info)
    out = set_item_of(root, b_info, is_backup=True, backup_dir=bdir)
    out['is_backup'] = True
    return out


def set_item_of(root: Path, info: dict, *, is_backup: bool = False, backup_dir: Path | None = None) -> dict:
    set_name = info['name']
    jobs = {job['id']: job for job in info['jobs']}
    colour = _colour_lod(root, info)
    units = []
    for unit in info['units']:
        job = jobs.get(unit['job'])
        views = {}
        if job:
            views = job['views'].get((unit['race'], unit['module']), {})
        alod = unit.get('auto_lod')
        lod_val = unit['lod']
        if unit['status'] == 'reduced' and alod is None and unit.get('model_set') and unit.get('job'):
            mod_path = root / 'models' / unit['model_set'] / unit['job'] / unit['race'] / unit['module']
            picked = auto_lod.pick_for_unit(mod_path, unit['module'])
            if picked.get('auto'):
                alod = picked
                if not unit['lod_saved'] and not unit.get('frozen'):
                    lod_val = picked['lod']
        units.append({'race': unit['race'], 'module': unit['module'], 'status': unit['status'], 'job': unit['job'], 'jobs': unit['jobs'],
                      'folder': unit['folder'], 'views': views,
                      'lods': _lods_of(root, unit) if unit['status'] == 'reduced' else {},
                      'lod': lod_val, 'lod_saved': unit['lod_saved'], 'auto_lod': alod, 'frozen': bool(unit.get('frozen')),
                      'mirror': unit.get('mirror'),          # an outfit unit's Mirror choice {side, snap} | null (user 2026-11-29)
                      'source_changed': bool(unit.get('source_changed')), 'needs_review': bool(unit.get('needs_review')),
                      'error': unit['error'], 'backend': unit['backend'],
                      'model_set': unit['model_set'], 'warnings': unit['warnings'], 'review_levels': unit['review_levels'],
                      'progress': unit.get('progress'),
                      'label_edits': _label_edits(root, unit) if unit['status'] == 'reduced' else {},
                      # colour-guided LODs (0p4c ...; the button's lane): {state: none | queued | running | done | failed | cancelled, levels, error, ...}
                      'colour_lod': ((colour or {}).get('units') or {}).get(f'{unit["race"]}/{unit["module"]}')})
    card = set_card(root, info)
    snaps = info.get('bare_snaps') or {}
    # the bare URLs and the bare build ids come from the SAME pointer read of this derivation (re-check R2)
    bare = {race: builds.slot_urls(root, builds.bare_root(root) / race, snaps[race][0]) for race in info['races'] if race in snaps} if info['locked'] else {}
    bare_state = (info.get('bare_builds') or {}) if info['locked'] else {}
    is_exp = bool((info.get('decisions') or {}).get('experiment_tab'))
    bdir = backup_dir if backup_dir is not None else (backup_dir_for_set(root, set_name) if is_exp else None)
    shown_builds = _stamp_builds(root, info['builds']) if (is_exp and not is_backup) else info['builds']
    return {'id': f'set:{set_name}', 'name': set_name, 'kind': info['kind'], 'stage': info['stage'], 'rev': info['rev'],
            'races': info['races'], 'required_races': info['required_races'], 'not_converted': info['not_converted'],
            'modules': info['modules'], 'locked': info['locked'], 'error': info['decisions_error'], 'units': units,
            'decisions': info['decisions'], 'builds': shown_builds, 'bare': bare, 'bare_builds': bare_state,
            'backup': {'available': True, 'name': bdir.name, 'label': 'Backup (before)'} if bdir is not None else None,
            'is_backup': bool(is_backup),
            'rebuild': info.get('rebuild') if info['locked'] else None,      # {total, current, waiting, running, position} while stale layers are rebuilt
            'not_completed': info.get('not_completed') or [], 'recovering': info.get('recovering') or [], 'card': card,
            'shoes': shoes_of_set(info),                             # an outfit's Shoes control per race (shoes_state)
            'hand_fit': hand_fit_of_set(info),                       # an armour set's Fit glove hands checkbox per race (hand_fit_state)
            'foot_fit': foot_fit_of_set(info),                       # ... and its Fit boot feet checkbox per race with legs (foot_fit_state)
            'hands': hands_of_set(info),                             # an outfit's Hands box per race (hands_state; only builds with the hand joins)
            'hand_align': hand_align_of_set(info),                   # ... and its "Align arms by hand" checkbox per race (hand_align_state; user 2026-12-10)
            'aligned_mirror': aligned_mirror_of_set(info),           # ... and its Mirror in Aligned control per race (aligned_mirror_state; user 2026-12-10)
            'stitch': stitch_of_set(info),                           # the limb pieces' Stitch menu per race (stitch_state; user 2026-12-11)
            'stitch_same': _safe_stitch_same(root, info),            # per method: on how many limb pieces it changes nothing (user 2026-12-12)
            'decimate': decimate_of_set(info),                       # ... and their Decimate controls per race (decimate_state)
            # the automatic Amount per race and group ({value, share_at_0, p90_at_0, from_slot} | null = rebuild for auto) and the review order's
            # badness per race ({score, auto}); DESIGN_PHASE3.md K. {} before the 3D approval
            'auto_amount': info.get('auto_amount') or {},
            'fit_scores': info.get('fit_scores') or {},
            # the Amount groups per race (AMOUNT_GROUPS of the kind, + 'shoulders' where the shown main layer has the shoulder split, DESIGN_PHASE3 L,
            # + 'glove_size' / 'boot_tops' where a shown glove / boot has that morph target, DESIGN_PHASE3 S; + 'knee_size' where the torso has
            # 'knee_cop', T)
            'amount_groups': {race: list(amount_groups(info, race)) for race in info['races']} if info['locked'] and not info.get('derive_error') else {},
            'auto_rule': {'depth_mm': auto_amount.AUTO_DEPTH_MM, 'share': auto_amount.AUTO_SHARE},
            'label_review': _label_review(root, info),
            'aligned_judge': _aligned_judge(root, info),
            'clean_hems': _clean_hems(root, info),
            'colour_lod': {k: v for k, v in colour.items() if k != 'units'} if colour else None}


def layers_for_race(root: Path, race: str) -> dict:
    """GET /api/v2/layers?race=R: the bare layers of the race and every published build of it in sets in 3d / aligned / completed
    (`amount` = the set's shown Amount of the group of the slot, `slot_group`: torso -> body, lower_arm* -> gloves, lower_leg* -> boots, an outfit's layers -> outfit and
    its shoes (lower_leg.* / foot.*) -> shoes: the saved one, else the automatic one, else 0, `effective_amount`). The layers of an outfit with shoe joins also carry `shoes` = the set's shown shoe
    choice of this race, `{join, source}` (shoes_state `choice`): what the Mix tab composes for it."""
    derived = derive_all(root)
    if race not in derived['races']:
        raise NotFound(f'Unknown race {race}')
    layers = []
    for name, info in sorted(derived['sets'].items()):
        if info['stage'] not in ('3d', 'aligned', 'completed') or not info['locked']:
            continue
        title = pretty(name)
        for key, rec in sorted(info['builds'].items()):
            unit_race, module = key.split('/', 1)
            if unit_race != race or rec['status'] not in builds.BUILT:
                continue
            state = shoes_state(info['decisions'], race, rec) if info['kind'] == 'outfit' and module == 'outfit' else None
            hands = hands_state(info['decisions'], race, rec, _bare_slots(info, race)) if info['kind'] == 'outfit' and module == 'outfit' else None
            split = _shoulder_split(rec)[0]
            morphs = {group: _limb_morph(rec, group) for group in MORPH_GROUPS}
            limbs = rec.get('limbs') or {}                           # the unit's limb pieces are stitched / baked (user 2026-12-11)
            unders = set((limbs.get('under') or {}).values())
            for slot, url in sorted(rec['slots'].items()):
                if slot in unders:
                    continue                                         # (an under-limb slot is not a piece of its own: `under_url` of its limb slot)
                layers.append({'set': name, 'title': title, 'kind': info['kind'], 'module': module, 'slot': slot, 'url': url, 'stage': info['stage'],
                               'build_id': rec['build_id'], 'amount': effective_amount(info['decisions'], info.get('auto_amount'), race, slot_group(info['kind'], slot))}
                              # the game skin already bridges the shin in this shoe slot: no bare lower leg is needed under it (skin_filled)
                              | ({'skinfill': True} if skin_filled(rec, slot) else {})
                              # a limb piece that is not the unit's own welded one: `base_url` = that one (what another outfit's Shoes dropdown
                              # takes: a donor's shoes are always its welded, un-decimated pair); a garment-only piece needs something under
                              # it: `under_url` (the build's own under-limb slot) or, with `bare_under` alone, the race's bare limb slot
                              | ({'base_url': limbs['base_slots'][slot]} if slot in (limbs.get('base_slots') or {}) else {})
                              | (({'bare_under': True} | ({'under_url': rec['slots'][limbs['under'][slot]]} if slot in (limbs.get('under') or {}) else {}))
                                 if slot in (limbs.get('bare_under') or []) else {})
                              | ({'shoes': state['choice']} if state else {})
                              # an outfit with the hand joins (user 2026-12-03): its shown hands choice and the arm-end layers that go with it
                              | ({'hands': hands['choice'] | {'pieces': hands['pieces']}} if hands else {})
                              # a layer with the 'fill_shoulders' target (the shoulder split, DESIGN_PHASE3 L): the set's Shoulders Amount of this race
                              | ({'amount_shoulders': effective_amount(info['decisions'], info.get('auto_amount'), race, SHOULDER_GROUP)} if slot in split else {})
                              # a glove with the 'glove_size' target / a boot or knee-join shoe with 'boot_top' (DESIGN_PHASE3 S) / a torso with
                              # 'knee_cop' (T): the set's value of that group
                              | {f'amount_{group}': effective_amount(info['decisions'], info.get('auto_amount'), race, group) for group in MORPH_GROUPS if slot in morphs[group]}
                              # the hand-fitted glove pair is a VARIANT of lower_arm.l/.r (Fit glove hands) and the foot-fitted boot pair one of lower_leg.l/.r
                              # (Fit boot feet), never a glove / boot set of their own: Mix keeps the plain slots
                              | ({'variant_of': next(plain for plain, variant in VARIANT_SLOTS.items() if variant == slot)} if slot in VARIANT_SLOTS.values() else {}))
    return {'race': race, 'bare': builds.bare_slots(root, race), 'layers': layers}


def _concept_raw(root: Path, item_id: str) -> dict:
    parts = item_id.split(':')
    if not all(NAME.fullmatch(p) for p in parts):
        raise ValueError('Invalid ID')
    kind = parts[0]
    if len(parts) == 2 and kind in ('concepts', 'provisional', 'approved', 'archive', 'trash'):
        folder = {'trash': 'trash/concepts', 'archive': serve.ARCHIVE}.get(kind, kind)
        path = serve.direct(root, folder, parts[1])
        raw = serve.set_card(root, path, kind) if path.is_dir() else None
        if not raw:
            raise NotFound(f'Unknown {kind} set {parts[1]}')
        return raw | ({'origin': read_json(path / '.preview-origin.json').get('src')} if kind == 'trash' else {})
    if len(parts) == 3 and kind in ('legacy', 'archlegacy', 'trashlegacy'):
        tab = {'legacy': 'concepts', 'archlegacy': 'archive', 'trashlegacy': 'trash'}[kind]
        source = serve.trash_cards(root) if tab == 'trash' else serve.concepts(root, tab)
        for raw in source:
            if raw['id'] == item_id:
                return raw
    raise NotFound(f'Unknown item {item_id}')


def item_backup(root: Path, item_id: str) -> dict:
    if not isinstance(item_id, str) or not item_id.startswith('set:'):
        raise NotFound('Backup comparison is only available for sets')
    return set_item_backup(root, serve.safe_name(item_id.removeprefix('set:')))


def item(root: Path, item_id: str) -> dict:
    if not isinstance(item_id, str) or not item_id:
        raise ValueError('Missing id')
    if item_id.startswith('set:'):
        return set_item(root, serve.safe_name(item_id.removeprefix('set:')))
    if item_id.startswith(('monster:', 'mconcept:')):
        return monsters_v2.item(root, item_id)                   # unknown ids: monsters_v2.not_found = NotFound (404)
    if item_id.startswith('intent:'):
        intent_id = item_id.removeprefix('intent:')
        try:
            rec = guard.read_intent(root, serve.safe_name(intent_id)) | {'id': intent_id}
        except FileNotFoundError as exc:
            raise NotFound(str(exc)) from None
        card = recovery_card(rec)
        files = rec.get('files') or []
        facts = {'kind': rec.get('kind'), 'label': rec.get('label'), 'created': rec.get('created'), 'files': len(files),
                 'verb': rec.get('verb'), 'approved_set': rec.get('approved_set'), 'set': rec.get('set'), 'conflict': rec.get('conflict'),
                 'conflict_files': rec.get('conflict_files')}
        facts = {k: v for k, v in facts.items() if v not in (None, '')}
        return card | {'detail': {'races': [{'name': 'recovery', 'images': {}, 'info': {'intent': facts}}]}}
    if item_id.startswith('review:'):
        for raw in serve.review_cards(root):
            if raw['id'] == item_id:
                return raw | {'stage': 'review', 'card': review_card(raw)}
        raise NotFound(f'Unknown review list {item_id}')
    raw = _concept_raw(root, item_id)
    tab = item_id.split(':')[0]
    tab = {'legacy': 'concepts', 'archlegacy': 'archive', 'trashlegacy': 'trash'}.get(tab, tab)
    card = concept_card(raw, tab)
    return card | {'detail': {'races': raw.get('races', [])}}
