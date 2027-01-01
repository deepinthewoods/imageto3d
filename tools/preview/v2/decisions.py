"""Decision files of the v2 preview app (see DESIGN.md sections 3 and 6).

`models/<set>/pipeline_v2.json` is written only here: atomic (tmp + os.replace, retried on the Windows PermissionError a
reader or virus scanner can cause), under a per-set CROSS-PROCESS lock (`models/<set>/.pipeline_v2.lock`), every mutation
bumps `rev` and appends to `history`. LOD picks are mutations too: they bump the same `rev`.
`chosen_lod.json` keeps the format the old site wrote (`lod_record`); it is written into the module folder of the chosen job.
A file that exists but cannot be read (invalid UTF-8 or JSON, a wrongly shaped nested record) is NEVER replaced by defaults: every mutation of
that set is refused (HTTP 409). A set with an unresolved interrupted transaction is read-only too (409 `recovering`, guard.check_recovering).
Multi-file changes (LOD picks, both approvals, unapprove with its ready.json revocation) are ONE guard.apply_transaction each.
Nothing here moves folders or calls the pipeline tools.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import threading
import uuid

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import guard  # noqa: E402
import lod_levels  # noqa: E402  (tools/tripo_pipeline/lod_levels.py, on sys.path through guard)
from guard import AlreadyApproved, Changed, Conflict, JobMismatch, LodLocked, Recovering, RevConflict, StaleBuild, StaleChoice, Unreadable  # noqa: E402,F401

FILENAME = 'pipeline_v2.json'
LOCKNAME = '.pipeline_v2.lock'
SCHEMA = 1
HISTORY_LIMIT = 500
LOD_LEVELS = serve.LOD_LEVELS            # ('0p4', '0p2', '0p1'): the levels every module has (a module is `reduced` with them alone)
ALL_LODS = lod_levels.ALL                # + the colour levels ('0p8c', '0p4c', '0p2c', '0p1c', user 2026-11-29): what a pick / approval may name
READY = 'ready.json'
UNIT_KEY = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
SHA256 = re.compile(r'^[0-9a-f]{64}$')
MIRROR_FILE = 'mirror_choice.json'                     # <module>/mirror_choice.json: an outfit unit's Mirror choice (user 2026-11-29; outfit_mirror.py)
MIRROR_SIDES = ('left', 'right')
MIRROR_HAND_JOINS = ('mirrored', 'elbow')            # the hand joins a stored choice carries (Left only; the default wrist is no key: user 2026-11-29)
SHOE_JOINS = ('knee', 'ankle')                         # where an outfit's shoes join it (tools/layers/layers.py JOINS; user 2026-11-28)
SHOE_SOURCE = re.compile(r'^(?:own|bare|set:[A-Za-z0-9][A-Za-z0-9_.-]*)$')   # this set's shoes, barefoot, or another outfit's shoes
HAND_JOINS = ('wrist', 'elbow')                        # where an outfit's arm ends join it (tools/layers/layers.py ARM_END_SLOTS; user 2026-12-03)
HAND_CHOICE_JOINS = ('auto',) + HAND_JOINS             # a SAVED hands choice may leave the join to the builder's pick ('auto')
HAND_FROM = ('right', 'left')                          # "Arm ends from" (user 2026-12-10): both of the outfit's own arm ends from that arm (the other side's
                                                       # is its reflection, tools/layers/layers.py ARM_END_MIRRORED); no `from` key = Own, each side its own
now = guard.now


def models_dir(root: Path, set_name: str) -> Path:
    return serve.direct(root, 'models', set_name)


def set_lock(root: Path, set_name: str) -> guard.OsLock:
    """Cross-process, per-thread re-entrant lock of one set's decisions (creates models/<set>/ on first use)."""
    return guard.os_lock(models_dir(root, set_name) / LOCKNAME)


def defaults(set_name: str) -> dict:
    return {'schema': SCHEMA, 'set': set_name, 'rev': 0, 'dropped': {}, 'lod_approval': None, 'amount': {}, 'shoes': {}, 'hand_fit': {}, 'foot_fit': {},
            'hands': {}, 'hand_align': {}, 'aligned_mirror': {}, 'stitch': {}, 'decimate': {}, 'blender_edit': {}, 'aligned_approval': None,
            'auto_judge': None, 'auto_judge_pending': False, 'tags': [], 'remake_races': {}, 'experiment_tab': None, 'history': []}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


LIMB_GROUPS = ('gloves', 'boots')      # an armour set's two limb Amount groups (user 2026-12-05) ...
LEGACY_LIMBS = 'limbs'                 # ... and the one group both had before: still read (catalog.saved_amount), never written again
SIGNED_GROUPS = ('shoe_height', 'sole_level', 'shoe_pitch')  # bipolar shoe morph sliders (0 = as built; user 2026-12-13)
WIDE_GROUPS = {'shoe_pitch': (-200, 200)}  # +/-200% (+/-40 deg, linear extrapolation verified fold-free; user 2026-12-16)


def group_bounds(group: str | None) -> tuple[int, int]:
    """(min, max) slider integer range for an Amount group."""
    if group in WIDE_GROUPS:
        return WIDE_GROUPS[group]
    return (-100, 100) if group in SIGNED_GROUPS else (0, 100)


def _amount_problem(where: str, amount: object) -> str | None:
    if not isinstance(amount, dict):
        return f'{where} is not an object'
    for race, groups in amount.items():
        if not isinstance(race, str) or not isinstance(groups, dict):
            return f'{where}.{race} is not an object'
        for group, value in groups.items():
            lo, hi = group_bounds(group)
            if not isinstance(group, str) or not _is_int(value) or not lo <= value <= hi:
                return f'{where}.{race}.{group} is not an integer from {lo} to {hi}'
    return None


def shoe_choice_problem(choice: object) -> str | None:
    """Why `choice` is not a shoe choice `{"join": "knee" | "ankle", "source": "own" | "bare" | "set:<name>"}` (optionally with
    `"bare_shin": true` at the knee join with donor shoes; off = no key) (None = it is one)."""
    if not isinstance(choice, dict) or sorted(set(choice) - {'bare_shin'}) != ['join', 'source']:
        return 'is not {join, source}'
    if choice['join'] not in SHOE_JOINS:
        return f'join {choice["join"]!r} is not one of {", ".join(SHOE_JOINS)}'
    if not isinstance(choice['source'], str) or not SHOE_SOURCE.match(choice['source']):
        return f'source {choice["source"]!r} is not own, bare or set:<name>'
    if 'bare_shin' in choice:
        if choice['bare_shin'] is not True:
            return 'bare_shin must be true (off = no key)'
        if choice['join'] != 'knee' or not choice['source'].startswith('set:'):
            return 'bare_shin is only allowed at the knee join with donor shoes'
    return None


def _shoes_problem(where: str, shoes: object) -> str | None:
    """`shoes` = {race: shoe choice} (the per-race Shoes control of an outfit set in Aligned; an absent race = the automatic default)."""
    if not isinstance(shoes, dict):
        return f'{where} is not an object'
    for race, choice in shoes.items():
        problem = 'is not a race' if not isinstance(race, str) else shoe_choice_problem(choice)
        if problem:
            return f'{where}.{race} {problem}'
    return None


def hand_choice_problem(choice: object, joins: tuple = HAND_CHOICE_JOINS) -> str | None:
    """Why `choice` is not a hands choice `{"join": "auto" | "wrist" | "elbow", "game": true | false}`, optionally with `"from": "right" | "left"`
    (user 2026-12-10: the arm the outfit's own arm ends come from; Own is stored as NO key, so a choice from before the control is Own and
    compares equal to one made now) (None = it is one; `joins` = the joins allowed: a frozen approval names the shown one, wrist or elbow)."""
    if not isinstance(choice, dict) or sorted(set(choice) - {'from'}) != ['game', 'join']:
        return 'is not {join, game}'
    if 'from' in choice and choice['from'] not in HAND_FROM:
        return f'from {choice["from"]!r} is not one of {", ".join(HAND_FROM)} (own = no key)'
    if choice['join'] not in joins:
        return f'join {choice["join"]!r} is not one of {", ".join(joins)}'
    if not isinstance(choice['game'], bool):
        return 'game is not true or false'
    return None


def _hands_problem(where: str, hands: object, joins: tuple = HAND_CHOICE_JOINS) -> str | None:
    """`hands` = {race: hands choice} (the per-race Hands box of an outfit set in Aligned, user 2026-12-03; an absent race = the default:
    Game hands on, the builder's join)."""
    if not isinstance(hands, dict):
        return f'{where} is not an object'
    for race, choice in hands.items():
        problem = 'is not a race' if not isinstance(race, str) else hand_choice_problem(choice, joins)
        if problem:
            return f'{where}.{race} {problem}'
    return None


MIRROR_SIDES = ('left', 'right')
MIRROR_SNAP_MAX = 3.0                  # tools/layers/layer_mirror.py SNAP_MAX (% of the body height)


def _mirror_problem(where: str, mirror: object, build_id: bool = False) -> str | None:
    """`aligned_mirror` = {race: {side: 'left' | 'right', snap: 0..3} | {legs?: 'left' | 'right', arms?: 'left' | 'right', snap: 0..3}}
    (Mirror in Aligned of an outfit race, user 2026-12-10; partial legs/arms symmetry 2026-12-15; an absent race = not mirrored).
    `build_id`: the frozen form of `aligned_approval.mirror`, which also names the mirror build."""
    if not isinstance(mirror, dict):
        return f'{where} is not an object'
    allowed = {'side', 'legs', 'arms', 'snap', 'build_id'} if build_id else {'side', 'legs', 'arms', 'snap'}
    for race, choice in mirror.items():
        if not isinstance(race, str):
            return f'{where}.{race} is not a race'
        if not isinstance(choice, dict):
            return f'{where}.{race} is not an object'
        if set(choice) - allowed:
            return f'{where}.{race} has unknown keys'
        side, legs, arms = choice.get('side'), choice.get('legs'), choice.get('arms')
        if side is not None:
            if side not in MIRROR_SIDES:
                return f'{where}.{race} has invalid side (left / right)'
            if legs is not None or arms is not None:
                return f'{where}.{race} cannot combine whole side with legs / arms'
        else:
            if legs is None and arms is None:
                return f'{where}.{race} has no side (left / right) or legs / arms'
            if legs is not None and legs not in MIRROR_SIDES:
                return f'{where}.{race}.legs is not left / right'
            if arms is not None and arms not in MIRROR_SIDES:
                return f'{where}.{race}.arms is not left / right'
        snap = choice.get('snap')
        if isinstance(snap, bool) or not isinstance(snap, (int, float)) or not 0 <= snap <= MIRROR_SNAP_MAX:
            return f'{where}.{race}.snap is not a number from 0 to {MIRROR_SNAP_MAX}'
        if build_id and not isinstance(choice.get('build_id'), str):
            return f'{where}.{race} names no build'
    return None


STITCH_METHODS = ('strip', 'socket', 'garment')     # tools/layers/build.py STITCH_METHODS without the default 'weld' (stored as an absent race)
DECIMATE_MIN_RATIO = 0.2                           # tools/preview/web/decimate.js MIN_RATIO
DECIMATE_MAX_MM = 1000.0                           # the largest "Distance from joint" a choice may carry (None = the whole piece)


def _stitch_problem(where: str, stitch: object, build_id: bool = False) -> str | None:
    """`stitch` = {race: 'weld' | 'strip' | 'socket' | 'garment'} (the Stitch menu of a race's limb pieces in Aligned, user 2026-12-11;
    default Transition strip `'strip'` for unapproved sets since 2026-12-16, `'weld'` allowed as an explicit override). `build_id`: the frozen
    form of `aligned_approval.stitch` = {race: {method, build_id}}, which only records non-weld stitch-pack methods."""
    if not isinstance(stitch, dict):
        return f'{where} is not an object'
    allowed = STITCH_METHODS if build_id else ('weld',) + STITCH_METHODS
    for race, choice in stitch.items():
        if not isinstance(race, str):
            return f'{where}.{race} is not a race'
        method = choice.get('method') if build_id and isinstance(choice, dict) else choice
        if method not in allowed:
            return f'{where}.{race} is not one of {", ".join(allowed)}'
        if build_id and (set(choice) != {'method', 'build_id'} or not isinstance(choice['build_id'], str)):
            return f'{where}.{race} names no build'
    return None


def decimate_choice_problem(choice: object, build_id: bool = False) -> str | None:
    """Why `choice` is not a Decimate choice {ratio: 0.2 .. < 1, distance_mm: 0 .. 1000 | None (the whole piece), skin_only: bool} (None = it
    is one; ratio 1 = off is stored as an absent race). `build_id`: the frozen form, which also names the baked build."""
    if not isinstance(choice, dict) or set(choice) != ({'ratio', 'distance_mm', 'skin_only'} | ({'build_id'} if build_id else set())):
        return 'is not {ratio, distance_mm, skin_only}'
    ratio, dist = choice['ratio'], choice['distance_mm']
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not DECIMATE_MIN_RATIO <= ratio < 1:
        return f'ratio {ratio!r} is not a number from {DECIMATE_MIN_RATIO} to below 1'
    if dist is not None and (isinstance(dist, bool) or not isinstance(dist, (int, float)) or not 0 <= dist <= DECIMATE_MAX_MM):
        return f'distance_mm {dist!r} is not a number from 0 to {DECIMATE_MAX_MM:g} (or null: the whole piece)'
    if not isinstance(choice['skin_only'], bool):
        return 'skin_only is not true or false'
    if build_id and not isinstance(choice['build_id'], str):
        return 'names no build'
    return None


def _decimate_problem(where: str, decimate: object, build_id: bool = False) -> str | None:
    """`decimate` = {race: {ratio, distance_mm, skin_only}} (the Decimate bake of a race's limb pieces in Aligned, user 2026-12-11; an absent
    race = off)."""
    if not isinstance(decimate, dict):
        return f'{where} is not an object'
    for race, choice in decimate.items():
        if not isinstance(race, str):
            return f'{where}.{race} is not a race'
        problem = decimate_choice_problem(choice, build_id)
        if problem:
            return f'{where}.{race} {problem}'
    return None


def _blender_edit_problem(where: str, bedit: object) -> str | None:
    """`blender_edit` = {unit_key: {build_id, slots: [str], source_build_id, note?}} (custom Blender mesh overrides, user 2026-12-25)."""
    if not isinstance(bedit, dict):
        return f'{where} is not an object'
    for key, entry in bedit.items():
        if not isinstance(key, str) or not UNIT_KEY.match(key):
            return f'{where} has invalid unit {key!r}'
        if not isinstance(entry, dict):
            return f'{where}.{key} is not an object'
        if not isinstance(entry.get('build_id'), str) or not entry['build_id']:
            return f'{where}.{key}.build_id is missing'
        if not isinstance(entry.get('source_build_id'), str) or not entry['source_build_id']:
            return f'{where}.{key}.source_build_id is missing'
        slots = entry.get('slots')
        if not isinstance(slots, list) or not slots or not all(isinstance(s, str) and s for s in slots):
            return f'{where}.{key}.slots must be a non-empty list of slot names'
        if entry.get('note') is not None and not isinstance(entry['note'], str):
            return f'{where}.{key}.note must be text'
    return None


def _tags_problem(tags: object) -> str | None:
    if not isinstance(tags, list) or not all(isinstance(t, str) and 0 < len(t) <= 64 for t in tags):
        return 'tags must be a list of short non-empty strings'
    return None


def _remake_problem(remake: object) -> str | None:
    if not isinstance(remake, dict) or not all(isinstance(r, str) and r and isinstance(why, str) for r, why in remake.items()):
        return 'remake_races must be a {race: reason} map'
    return None


def _fit_problem(where: str, fit: object) -> str | None:
    """`hand_fit` / `foot_fit` = {race: bool} (the per-race Fit glove hands / Fit boot feet checkbox of an armour set in Aligned, user 2026-12-01;
    an absent race = the default: on whenever the race's build has the fitted pair, user 2026-12-02)."""
    if not isinstance(fit, dict):
        return f'{where} is not an object'
    for race, on in fit.items():
        if not isinstance(race, str):
            return f'{where}.{race} is not a race'
        if not isinstance(on, bool):
            return f'{where}.{race} is not true or false'
    return None


def mirror_problem(choice: object) -> str | None:
    """Why `choice` is not a Mirror choice `{"side": "left" | "right", "snap": number >= 0}` (+ `"hand_join": "mirrored" | "elbow"` for Left; None =
    it is one; the builder's own outfit_mirror.normalise decides the limits, the action layer calls it before anything is written)."""
    if not isinstance(choice, dict) or sorted(choice) not in (['side', 'snap'], ['hand_join', 'side', 'snap']):
        return 'is not {side, snap[, hand_join]}'
    if choice['side'] not in MIRROR_SIDES:
        return f'side {choice["side"]!r} is not left or right'
    if 'hand_join' in choice and (choice['side'] != 'left' or choice['hand_join'] not in MIRROR_HAND_JOINS):
        return f'hand_join {choice["hand_join"]!r} is not mirrored or elbow (Left only)'
    if isinstance(choice['snap'], bool) or not isinstance(choice['snap'], (int, float)) or not 0 <= choice['snap'] <= 100:
        return f'snap {choice["snap"]!r} is not a number'
    return None


def _units_problem(where: str, units: object, fields: dict) -> str | None:
    """`units` = {"race/module": {field: kind}} with every field of `fields` (a kind of None = optional text)."""
    if not isinstance(units, dict):
        return f'{where}.units is not an object'
    for key, entry in units.items():
        if not isinstance(key, str) or not UNIT_KEY.match(key):
            return f'{where}.units has an invalid unit {key!r}'
        if not isinstance(entry, dict):
            return f'{where}.units.{key} is not an object'
        for field, required in fields.items():
            value = entry.get(field)
            if value is None and not required:
                continue
            if field == 'lod' and value not in ALL_LODS:
                return f'{where}.units.{key}.lod {value!r} is not a LOD'
            if not isinstance(value, str) or not value:
                return f'{where}.units.{key}.{field} is missing or not text'
            if field == 'glb_sha256' and not SHA256.match(value):
                return f'{where}.units.{key}.glb_sha256 is not a sha256'
        if entry.get('mirror') is not None and mirror_problem(entry['mirror']):          # the frozen Mirror choice of an outfit unit (optional)
            return f'{where}.units.{key}.mirror {mirror_problem(entry["mirror"])}'
    return None


def validate(raw: object) -> str | None:
    """Why `raw` is not a usable pipeline_v2.json (None = fine; absent keys are fine). Nested records are checked too (phase 1 review #10):
    a malformed approval must give an "unreadable" card, never break the derivation."""
    if not isinstance(raw, dict):
        return 'not a JSON object'
    if raw.get('schema', SCHEMA) != SCHEMA:
        return f'unsupported schema {raw.get("schema")!r}'
    rev = raw.get('rev', 0)
    if not _is_int(rev) or rev < 0:
        return f'invalid rev {rev!r}'
    for key, kind in (('dropped', dict), ('amount', dict), ('shoes', dict), ('hand_fit', dict), ('foot_fit', dict), ('hands', dict), ('hand_align', dict),
                      ('aligned_mirror', dict), ('stitch', dict), ('decimate', dict), ('blender_edit', dict), ('remake_races', dict),
                      ('tags', list), ('history', list)):
        if key in raw and not isinstance(raw[key], kind):
            return f'{key} is not a {kind.__name__}'
    for key in ('lod_approval', 'aligned_approval', 'auto_judge'):
        if raw.get(key) is not None and not isinstance(raw[key], dict):
            return f'{key} is not an object'
    if 'auto_judge_pending' in raw and not isinstance(raw['auto_judge_pending'], bool):
        return 'auto_judge_pending is not a bool'
    for race, meta in (raw.get('dropped') or {}).items():
        if not isinstance(race, str) or not isinstance(meta, dict):
            return f'dropped.{race} is not an object'
    if 'amount' in raw:
        problem = _amount_problem('amount', raw['amount'])
        if problem:
            return problem
    if 'shoes' in raw:
        problem = _shoes_problem('shoes', raw['shoes'])
        if problem:
            return problem
    for key in ('hand_fit', 'foot_fit', 'hand_align'):      # (`hand_align`, user 2026-12-10: {race: true} = an outfit race's "Align arms by hand")
        if key in raw:
            problem = _fit_problem(key, raw[key])
            if problem:
                return problem
    if 'hands' in raw:
        problem = _hands_problem('hands', raw['hands'])
        if problem:
            return problem
    if 'aligned_mirror' in raw:
        problem = _mirror_problem('aligned_mirror', raw['aligned_mirror'])
        if problem:
            return problem
    for key, check in (('stitch', _stitch_problem), ('decimate', _decimate_problem)):       # the limb pieces' Stitch / Decimate (user 2026-12-11)
        if key in raw:
            problem = check(key, raw[key])
            if problem:
                return problem
    if 'blender_edit' in raw:
        problem = _blender_edit_problem('blender_edit', raw['blender_edit'])
        if problem:
            return problem
    if 'tags' in raw:
        problem = _tags_problem(raw['tags'])
        if problem:
            return problem
    if 'remake_races' in raw:
        problem = _remake_problem(raw['remake_races'])
        if problem:
            return problem
    if 'experiment_tab' in raw and raw['experiment_tab'] is not None:
        if not isinstance(raw['experiment_tab'], str) or not raw['experiment_tab'].strip():
            return 'experiment_tab must be a non-empty string or null'
    lod = raw.get('lod_approval')
    if lod is not None:
        problem = _units_problem('lod_approval', lod.get('units'), {'job': True, 'lod': True, 'glb_sha256': False})
        if problem:
            return problem
        frozen = lod.get('required_races')
        if frozen is not None and (not isinstance(frozen, list) or not all(isinstance(r, str) for r in frozen)):
            return 'lod_approval.required_races is not a list of races'
        if lod.get('approval_id') is not None and not isinstance(lod['approval_id'], str):
            return 'lod_approval.approval_id is not text'
    aligned = raw.get('aligned_approval')
    if aligned is not None:
        problem = _units_problem('aligned_approval', aligned.get('units'), {'job': True, 'lod': True, 'build_id': True})
        if problem:
            return problem
        if aligned.get('amount') is not None:
            problem = _amount_problem('aligned_approval.amount', aligned['amount'])
            if problem:
                return problem
        if aligned.get('shoes') is not None:
            problem = _shoes_problem('aligned_approval.shoes', aligned['shoes'])
            if problem:
                return problem
        for key in ('hand_fit', 'foot_fit', 'hand_align'):
            if aligned.get(key) is not None:
                problem = _fit_problem(f'aligned_approval.{key}', aligned[key])
                if problem:
                    return problem
        if aligned.get('hands') is not None:
            problem = _hands_problem('aligned_approval.hands', aligned['hands'], HAND_JOINS)
            if problem:
                return problem
        if aligned.get('mirror') is not None:
            problem = _mirror_problem('aligned_approval.mirror', aligned['mirror'], build_id=True)
            if problem:
                return problem
        for key, check in (('stitch', _stitch_problem), ('decimate', _decimate_problem)):
            if aligned.get(key) is not None:
                problem = check(f'aligned_approval.{key}', aligned[key], build_id=True)
                if problem:
                    return problem
        if aligned.get('blender_edit') is not None:
            problem = _blender_edit_problem('aligned_approval.blender_edit', aligned['blender_edit'])
            if problem:
                return problem
        bare = aligned.get('bare')
        if bare is not None and (not isinstance(bare, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in bare.items())):
            return 'aligned_approval.bare is not a {race: build id} map'
        if aligned.get('approval_id') is not None and not isinstance(aligned['approval_id'], str):
            return 'aligned_approval.approval_id is not text'
        if aligned.get('ready_sha256') is not None and not (isinstance(aligned['ready_sha256'], str) and SHA256.match(aligned['ready_sha256'])):
            return 'aligned_approval.ready_sha256 is not a sha256'
    return None


def normalise(set_name: str, raw: object) -> dict:
    """The file content with every key present (call `validate` first: an invalid one only gives the defaults)."""
    data = defaults(set_name)
    if isinstance(raw, dict) and validate(raw) is None:
        for key in data:
            if key in raw and key not in ('schema', 'set'):
                data[key] = raw[key]
    return data


def approval_gen(lod_approval: dict | None) -> str | None:
    """The generation of a 3D approval (re-check R8 / R11): its `approval_id` (written since the re-check), else its `time` (older approvals)."""
    if not isinstance(lod_approval, dict):
        return None
    value = lod_approval.get('approval_id') or lod_approval.get('time')
    return str(value) if value else None


def path_of(root: Path, set_name: str) -> Path:
    return models_dir(root, set_name) / FILENAME


def read_raw(path: Path) -> tuple[object, str | None]:
    """(parsed JSON | None, error). Absent file = (None, None); anything unreadable = (None, reason)."""
    try:
        text = path.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return None, None
    except UnicodeDecodeError as exc:
        return None, f'{path.name} is not valid UTF-8 ({exc.reason} at byte {exc.start})'
    except OSError as exc:
        return None, f'cannot read {path.name}: {exc}'
    try:
        value = json.loads(text)
    except ValueError as exc:
        return None, f'{path.name} is not valid JSON ({exc})'
    problem = validate(value)
    return (None, f'{path.name}: {problem}') if problem else (value, None)


def interpret(set_name: str, raw: object, error: str | None) -> tuple[dict, str | None]:
    """(decisions with every key, error): defaults only when the file is absent; an error leaves defaults + the reason."""
    return normalise(set_name, raw if not error else None), error


def load(root: Path, set_name: str) -> dict:
    """Current decisions; raises Unreadable when the file exists but cannot be used (defaults only for an absent file)."""
    raw, error = read_raw(path_of(root, set_name))
    if error:
        raise Unreadable(error)
    return normalise(set_name, raw)


def dump(data: dict) -> bytes:
    return json.dumps(data, indent=1).encode('utf-8')


def atomic_write_json(path: Path, data: object, retries: int = 8) -> None:
    """Write `data` as JSON to `path` through a unique temp file; os.replace is retried when Windows refuses it for a moment."""
    guard.write_atomic(path, json.dumps(data, indent=1).encode('utf-8'))


def check_rev(data: dict, rev: object) -> None:
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool) or rev != data['rev']):
        raise RevConflict(data['rev'], rev)


def bumped(data: dict, action: str, detail: dict) -> dict:
    out = dict(data)
    out['rev'] = data['rev'] + 1
    out['history'] = (list(data['history']) + [{'time': now(), 'action': action, 'detail': detail}])[-HISTORY_LIMIT:]
    return out


def mutate(root: Path, set_name: str, rev: object, action: str, detail: dict, change) -> dict:
    """Read-modify-write of `pipeline_v2.json` under the set's cross-process lock.

    `rev` is the revision the client saw (None skips the check); `change(data)` edits the loaded dict in place (it may raise
    ValueError to refuse). Returns the written content."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        change(data)
        data = bumped(data, action, detail)
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def _not_approved(data: dict, set_name: str) -> None:
    """Race changes are only possible before the 3D approval (phase 3 review F3): the approval froze the required races."""
    if data['lod_approval']:
        raise AlreadyApproved(f'{set_name} is approved in 3D: the races are frozen; send it back to 3D first')


# ----------------------------------------------------------------------------------------------------------- set verbs

def drop_race(root: Path, set_name: str, race: str, rev: object, required: list[str], reason: str = '',
              meta: dict | None = None) -> dict:
    """Drop `race` from the set. `required` = the set's required races; `meta` restores a dropped race's earlier time / reason (undo)."""
    if race not in required:
        raise ValueError(f'{race} is not a required race of {set_name}')
    meta = meta if isinstance(meta, dict) else {}

    def change(data: dict) -> None:
        _not_approved(data, set_name)
        if race in data['dropped']:
            raise ValueError(f'{race} is already dropped from {set_name}')
        if len([r for r in required if r not in data['dropped']]) <= 1:
            raise ValueError('Cannot drop every race')
        data['dropped'][race] = {'time': str(meta.get('time') or now()), 'reason': str(meta.get('reason', reason))[:300]}
    return mutate(root, set_name, rev, 'drop_race', {'race': race, 'reason': str(meta.get('reason', reason))[:300]}, change)


def undrop_race(root: Path, set_name: str, race: str, rev: object) -> dict:
    """Require `race` again. The data's previous drop metadata is returned in `data['_undropped']` for the undo descriptor."""
    removed: dict = {}

    def change(data: dict) -> None:
        _not_approved(data, set_name)
        if race not in data['dropped']:
            raise ValueError(f'{race} is not dropped from {set_name}')
        removed.update(data['dropped'][race] if isinstance(data['dropped'][race], dict) else {})
        del data['dropped'][race]
    data = mutate(root, set_name, rev, 'undrop_race', {'race': race}, change)
    return data | {'_undropped': removed}


def revoked_name(folder: Path, kind: str = 'revoked') -> Path:
    """A free `ready.json.<kind>-<time>[-n]` path in `folder` (`revoked` / `quarantine`; such manifests are never deleted)."""
    stamp = now().replace(':', '').replace('+0000', '').replace('+00:00', '')
    revoked = folder / f'{READY}.{kind}-{stamp}'
    n = 2
    while revoked.exists():
        revoked = folder / f'{READY}.{kind}-{stamp}-{n}'
        n += 1
    return revoked


def revoke_plan(root: Path, set_name: str, kind: str = 'revoked') -> tuple[list[tuple[Path, bytes | None]], Path | None]:
    """The transaction steps that revoke `models/<set>/ready.json` (renamed = its bytes written to a revoked name, then deleted)."""
    ready = models_dir(root, set_name) / READY
    old = guard.read_bytes_or_none(ready)
    if old is None:
        return [], None
    revoked = revoked_name(ready.parent, kind)
    return [(revoked, old), (ready, None)], revoked


def ready_bytes(ready: dict) -> bytes:
    """The exact bytes of a ready.json (the Aligned approval stores their sha256 as `ready_sha256`, re-check R4)."""
    return json.dumps(ready, indent=1).encode('utf-8')


def ready_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def send_back(root: Path, set_name: str, rev: object, target: str) -> dict:
    """`unapprove` of a set: `3d` clears lod_approval and aligned_approval, `aligned` clears aligned_approval only. ONE transaction with the
    ready.json revocation, and the rev is checked BEFORE anything is renamed (phase 3 review F7). Returns the decisions + `_revoked` (name | None)."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if target == '3d':
            if not data['lod_approval']:
                raise ValueError(f'{set_name} has no LOD approval to clear')
            data['lod_approval'] = None
            data['aligned_approval'] = None
            data['auto_judge_pending'] = False
        elif target == 'aligned':
            if not data['aligned_approval']:
                raise ValueError(f'{set_name} has no aligned approval to clear')
            data['aligned_approval'] = None
        else:
            raise ValueError(f'Cannot send {set_name} back to {target}')
        steps, revoked = revoke_plan(root, set_name)
        data = bumped(data, 'unapprove', {'to': target} | ({'revoked': revoked.name} if revoked else {}))
        guard.apply_transaction(root, f'unapprove {set_name}', steps + [(path_of(root, set_name), dump(data))], set_name)
        return data | {'_revoked': revoked.name if revoked else None}


def revoke_ready(root: Path, set_name: str, reason: str, kind: str = 'revoked') -> str | None:
    """Revoke ready.json alone (the orchestrator, when the approval it certifies no longer holds): renamed to `ready.json.revoked-<time>`, or with
    `kind='quarantine'` to `ready.json.quarantine-<time>` (a manifest that cannot be verified any more: unreadable decisions, bytes that are not
    the approved ones; re-check R4). The bytes are kept. Call under the set lock."""
    steps, revoked = revoke_plan(root, set_name, kind)
    if not steps:
        return None
    guard.apply_transaction(root, f'{"quarantine" if kind == "quarantine" else "revoke"} ready {set_name}: {reason}'[:200], steps, set_name)
    return revoked.name


# ------------------------------------------------------------------------------------------------------ chosen_lod.json

def module_dir(root: Path, set_name: str, job: str, race: str, module: str) -> Path:
    folder = models_dir(root, set_name)
    for part in (job, race, module):
        folder = folder / serve.safe_name(part)
    return folder


def read_chosen(folder: Path) -> str | None:
    lod = serve.read_json(folder / serve.LOD_CHOICE).get('lod')
    return lod if lod in ALL_LODS else None


def lod_record(lod: str) -> dict:
    """The chosen_lod.json record (the format the retired old site wrote; the outfit exporter reads it)."""
    return {'lod': lod, 'reduced': f'reduced/lod_error_{lod}.glb', 'wearable': f'reduced/lod_error_{lod}__wearable.glb',
            'updated': datetime.now(timezone.utc).isoformat()}


def write_lods(root: Path, set_name: str, rev: object, writes: list[tuple[str, str, str, str, str | None]], action: str = 'lod',
               expect_rev: bool = True) -> dict:
    """Write `chosen_lod.json` for [(model_set, job, race, module, lod | None)] and bump the set's rev, all-or-nothing.

    Under the set lock: the pipeline_v2.json must be readable and at `rev`; every folder must exist and (for a pick) hold that
    level's GLB, else nothing is written. The chosen_lod files and the bumped pipeline_v2.json are replaced as ONE transaction
    (guard.apply_transaction: backups, an intent file, rollback on any error, recovery after a crash).
    Returns {"previous": {"race/module": lod | None}, "rev": new rev}."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['lod_approval']:
            raise LodLocked('approved; send it back to 3D first')
        plan: list[tuple[Path, bytes | None]] = []
        previous: dict[str, str | None] = {}
        for model_set, job, race, module, lod in writes:
            if lod is not None and lod not in ALL_LODS:
                raise ValueError(f'Invalid LOD {lod!r}')
            folder = module_dir(root, model_set, job, race, module)
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f'Model folder not found: {race}/{module} (job {job})')
            if lod is not None and not (folder / 'reduced' / f'lod_error_{lod}.glb').is_file():
                raise ValueError(f'{race}/{module} has no {lod} model')
            previous[f'{race}/{module}'] = read_chosen(folder)
            plan.append((folder / serve.LOD_CHOICE, None if lod is None else json.dumps(lod_record(lod), indent=1).encode('utf-8')))
        data = bumped(data, action, {'units': {f'{w[2]}/{w[3]}': w[4] for w in writes}})
        plan.append((path_of(root, set_name), dump(data)))
        guard.apply_transaction(root, f'{action} {set_name}', plan, set_name)
        return {'previous': previous, 'rev': data['rev']}


def read_mirror(folder: Path) -> dict | None:
    """The Mirror choice stored in a module folder ({'side', 'snap'} + 'hand_join' when Left has the mirrored / elbow join; the default wrist is
    no key), or None (no file / unreadable / not a choice)."""
    raw = serve.read_json(folder / MIRROR_FILE)
    choice = {'side': raw.get('mirror'), 'snap': raw.get('snap')}
    if choice['side'] == 'left' and raw.get('hand_join') in MIRROR_HAND_JOINS:
        choice['hand_join'] = raw['hand_join']
    return None if mirror_problem(choice) else choice


def write_mirror(root: Path, set_name: str, rev: object, model_set: str, job: str, race: str, module: str, choice: dict | None) -> dict:
    """Save the Mirror choice of ONE outfit unit (user 2026-11-29): `<module>/mirror_choice.json` = {"mirror": side, "snap": %, "hand_join" (Left only), "updated"}, or the
    file removed for `choice` None, and the set's rev bumped, as ONE transaction (the pattern of the LOD picks: the choice is a build input like
    chosen_lod.json's LOD, so it lives beside it). Refused (409) at another rev, and once the set is approved in 3D: the choice is frozen with the
    LODs. The same value writes nothing (the rev stays). Returns {"previous": choice | None, "rev": rev, "mirror": choice | None}."""
    if choice is not None and mirror_problem(choice):
        raise ValueError(f'mirror {mirror_problem(choice)}')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['lod_approval']:
            raise LodLocked('approved; send it back to 3D first')
        folder = module_dir(root, model_set, job, race, module)
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f'Model folder not found: {race}/{module} (job {job})')
        previous = read_mirror(folder)
        if previous == choice and (choice is not None or not (folder / MIRROR_FILE).exists()):
            return {'previous': previous, 'rev': data['rev'], 'mirror': choice}
        record = None if choice is None else json.dumps({'mirror': choice['side'], 'snap': choice['snap'],
                                                         **({'hand_join': choice.get('hand_join', 'wrist')} if choice['side'] == 'left' else {}),
                                                         'updated': datetime.now(timezone.utc).isoformat()}, indent=1).encode('utf-8')
        data = bumped(data, 'mirror', {'unit': f'{race}/{module}', 'mirror': choice})
        guard.apply_transaction(root, f'mirror {set_name}', [(folder / MIRROR_FILE, record), (path_of(root, set_name), dump(data))], set_name)
        return {'previous': previous, 'rev': data['rev'], 'mirror': choice}


# ------------------------------------------------------------------------------------------------------- phase 3 approvals

def approve_3d(root: Path, set_name: str, rev: object, writes: list[tuple[str, str, str, str, str]], units: dict, required_races: list[str],
               auto_judge: bool = False) -> dict:
    """The 3D approval, ONE transaction: the unsaved LOD picks (`writes` = [(model_set, job, race, module, lod)] -> chosen_lod.json) and
    pipeline_v2.json with `lod_approval = {time, units, required_races}` (`units` = {"race/module": {job, lod, glb_sha256}}, an outfit unit
    with a Mirror choice also `mirror: {side, snap}`: the choice is frozen with the LOD, user 2026-11-29), rev bumped.
    Refused (409) when the file is at another rev or the set is already approved."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['lod_approval']:
            raise AlreadyApproved(f'{set_name} is already approved in 3D; send it back first')
        plan: list[tuple[Path, bytes | None]] = []
        for key, entry in units.items():
            if not isinstance(entry.get('glb_sha256'), str) or not SHA256.match(entry['glb_sha256']):
                raise ValueError(f'{key}: a 3D approval pins the source digest (glb_sha256) of every unit')
        for model_set, job, race, module, lod in writes:
            if lod not in ALL_LODS:
                raise ValueError(f'Invalid LOD {lod!r}')
            folder = module_dir(root, model_set, job, race, module)
            if folder.is_symlink() or not (folder / 'reduced' / f'lod_error_{lod}.glb').is_file():
                raise ValueError(f'{race}/{module} has no {lod} model')
            plan.append((folder / serve.LOD_CHOICE, json.dumps(lod_record(lod), indent=1).encode('utf-8')))
        data['lod_approval'] = {'time': now(), 'approval_id': uuid.uuid4().hex, 'units': units, 'required_races': list(required_races)}
        data['auto_judge_pending'] = bool(auto_judge)
        data = bumped(data, 'approve_3d', {'units': {k: v['lod'] for k, v in units.items()}, 'picked': len(writes), 'auto_judge': bool(auto_judge)})
        plan.append((path_of(root, set_name), dump(data)))
        guard.apply_transaction(root, f'approve_3d {set_name}', plan, set_name)
        return data


def approve_aligned(root: Path, set_name: str, rev: object, aligned: dict, amount: dict, ready_path: Path, ready: bytes,
                    shoes: dict | None = None, hand_fit: dict | None = None, foot_fit: dict | None = None) -> dict:
    """The Aligned approval, ONE transaction: pipeline_v2.json (`aligned_approval` with its `approval_id` and `ready_sha256` = the sha256 of `ready`,
    `amount` merged per race, `shoes` (an outfit's approved shoe choice per race) saved per race, `hand_fit` / `foot_fit` (an armour set's approved Fit glove hands / Fit boot feet
    per race) saved per race, rev bumped), `ready.json` (exactly the bytes
    `ready`, carrying the same `approval_id`) and, when an older ready.json exists, its revoked copy."""
    if aligned.get('ready_sha256') != ready_digest(ready):
        raise ValueError('aligned_approval.ready_sha256 is not the digest of the ready.json written with it')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if not data['lod_approval']:
            raise ValueError(f'{set_name} has no 3D approval')
        data['aligned_approval'] = aligned
        merged = {race: dict(groups) for race, groups in data['amount'].items() if isinstance(groups, dict)}
        for race, groups in amount.items():
            merged.setdefault(race, {}).update(groups)
            if any(g in groups for g in LIMB_GROUPS):                # the approval saved the split values: the `limbs` one from before is spent
                merged[race].pop(LEGACY_LIMBS, None)
        data['amount'] = merged
        if shoes:
            data['shoes'] = {r: dict(c) for r, c in data['shoes'].items() if isinstance(c, dict)} | {r: dict(c) for r, c in shoes.items()}
        if hand_fit:
            data['hand_fit'] = _fit_saved(data['hand_fit'] | dict(hand_fit))
        if foot_fit:
            data['foot_fit'] = _fit_saved(data['foot_fit'] | dict(foot_fit))
        data = bumped(data, 'approve_aligned', {'units': {k: v['build_id'] for k, v in aligned['units'].items()}, 'approval_id': aligned.get('approval_id')})
        steps, _revoked = revoke_plan(root, set_name)
        steps = [s for s in steps if s[0] != ready_path]                     # the old manifest is kept as a revoked copy, then replaced
        guard.apply_transaction(root, f'approve_aligned {set_name}', steps + [(path_of(root, set_name), dump(data)), (ready_path, ready)], set_name)
        return data


def set_amount(root: Path, set_name: str, rev: object, race: str, group: str, value: int | None) -> dict:
    """Save one Amount (0..100) of a race; `value` None deletes the saved one (back to the automatic Amount, user 2026-12-02). The same value
    (None: nothing saved) writes nothing (the rev stays). Returns the decisions.
    `gloves` / `boots` (user 2026-12-05: one Amount each; `limbs` for both before): a race that still has a `limbs` value from before the
    split gets it written as the OTHER group's value (unless that has one) and `limbs` removed, so saving or resetting one of the two never
    moves the other."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        groups = data['amount'].get(race)
        legacy = groups.get(LEGACY_LIMBS) if isinstance(groups, dict) and group in LIMB_GROUPS else None
        if (groups.get(group) if isinstance(groups, dict) else None) == value and legacy is None:
            return data
        data['amount'] = {r: dict(g) for r, g in data['amount'].items() if isinstance(g, dict)}
        if legacy is not None:
            other = LIMB_GROUPS[1 - LIMB_GROUPS.index(group)]
            data['amount'][race].setdefault(other, legacy)
            del data['amount'][race][LEGACY_LIMBS]
        if value is None:
            data['amount'][race].pop(group, None)
            if not data['amount'][race]:
                del data['amount'][race]
        else:
            data['amount'].setdefault(race, {})[group] = value
        data = bumped(data, 'amount', {'race': race, 'group': group, 'value': value})
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_hands(root: Path, set_name: str, rev: object, race: str, choice: dict | None) -> dict:
    """Save the hands choice of a race ({join: auto | wrist | elbow, game: bool} + optionally from: right | left, user 2026-12-10; None = back
    to the default: Game hands on, the builder's join, own arm ends; user 2026-12-03). The same value writes nothing (the rev stays). Returns the decisions."""
    if choice is not None:
        problem = hand_choice_problem(choice)
        if problem:
            raise ValueError(f'hands {problem}')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['hands'].get(race) == choice:
            return data
        data['hands'] = {r: dict(c) for r, c in data['hands'].items() if isinstance(c, dict)}
        if choice is None:
            del data['hands'][race]
        else:
            data['hands'][race] = dict(choice)
        data = bumped(data, 'hands', {'race': race, 'choice': choice})
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_shoes(root: Path, set_name: str, rev: object, race: str, choice: dict | None,
              amount_updates: dict[str, int | None] | None = None) -> dict:
    """Save the shoe choice of a race ({join, source}; None = back to the automatic default), and optionally update its shoe amount/morph
    settings in the same atomic write. The same values write nothing (the rev stays). Returns the decisions."""
    return set_shoes_many(root, set_name, rev, {race: choice},
                          {race: amount_updates} if amount_updates is not None else None)


def set_shoes_many(root: Path, set_name: str, rev: object, updates: dict[str, dict | None],
                   amount_updates: dict[str, dict[str, int | None]] | None = None) -> dict:
    """Save shoe choices (and optional per-race shoe amount/morph updates) for one or more races in a single atomic write and rev bump.
    Unchanged races write nothing (if nothing changed, the rev stays). Returns the decisions."""
    for race, choice in updates.items():
        if choice is not None:
            problem = shoe_choice_problem(choice)
            if problem:
                raise ValueError(f'shoes {problem}')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        changed = {race: choice for race, choice in updates.items() if data['shoes'].get(race) != choice}
        amt_changed: dict[str, dict[str, int | None]] = {}
        for race, groups in (amount_updates or {}).items():
            cur_g = data['amount'].get(race) if isinstance(data['amount'].get(race), dict) else {}
            diff = {g: v for g, v in groups.items() if cur_g.get(g) != v}
            if diff:
                amt_changed[race] = diff
        if not changed and not amt_changed:
            return data
        data['shoes'] = {r: dict(c) for r, c in data['shoes'].items() if isinstance(c, dict)}
        for race, choice in changed.items():
            if choice is None:
                data['shoes'].pop(race, None)
            else:
                data['shoes'][race] = dict(choice)
        if amt_changed:
            data['amount'] = {r: dict(g) for r, g in data['amount'].items() if isinstance(g, dict)}
            for race, diff in amt_changed.items():
                groups = dict(data['amount'].get(race) or {})
                for g, v in diff.items():
                    if v is None:
                        groups.pop(g, None)
                    else:
                        groups[g] = int(v)
                if groups:
                    data['amount'][race] = groups
                else:
                    data['amount'].pop(race, None)
        if len(changed) == 1:
            only_race, only_choice = next(iter(changed.items()))
            detail = {'race': only_race, 'choice': only_choice}
        else:
            detail = {'races': sorted(changed or amt_changed), 'choices': changed}
        if amt_changed:
            detail['copied_amount'] = amt_changed
        data = bumped(data, 'shoes', detail)
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def _fit_saved(fit: dict) -> dict:
    """The stored form of a Fit glove hands / Fit boot feet map: the races with a saved choice, true or false (user 2026-12-02: an absent race is
    the default, on whenever its build has the fitted pair; before that only ON races were stored and absent meant off)."""
    return {race: on for race, on in fit.items() if isinstance(on, bool)}


def _set_fit(root: Path, set_name: str, rev: object, key: str, race: str, on: bool) -> dict:
    """Save one per-race fit checkbox (`key` = 'hand_fit' | 'foot_fit') as an explicit true / false. The same SAVED value writes nothing (the rev
    stays); an absent race (the default) gets the value written."""
    if not isinstance(on, bool):
        raise ValueError(f'{key} on must be true or false')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data[key].get(race) is on:
            return data
        data[key] = _fit_saved(data[key] | {race: on})
        data = bumped(data, key, {'race': race, 'on': on})
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_hand_align(root: Path, set_name: str, rev: object, race: str, on: bool) -> dict:
    """Save the "Align arms by hand" checkbox of an outfit race (user 2026-12-10; default off): pipeline_v2.json `hand_align` = {race: true}, an
    OFF race is simply absent. The same value writes nothing (the rev stays). Returns the decisions."""
    if not isinstance(on, bool):
        raise ValueError('hand_align on must be true or false')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if (data['hand_align'].get(race) is True) is on:
            return data
        chosen = {r: True for r, v in data['hand_align'].items() if v is True and r != race}
        if on:
            chosen[race] = True
        data['hand_align'] = chosen
        data = bumped(data, 'hand_align', {'race': race, 'on': on})
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_aligned_mirror(root: Path, set_name: str, rev: object, race: str, choice: dict | None) -> dict:
    """Save the Mirror in Aligned choice of an outfit race (user 2026-12-10; default none): pipeline_v2.json `aligned_mirror` = {race: {side,
    snap}}, a race that is not mirrored is simply absent. `choice` = None or {side, snap} (already normalised). The same value writes nothing
    (the rev stays). Returns the decisions."""
    if choice is not None and _mirror_problem('aligned_mirror', {race: choice}):
        raise ValueError(_mirror_problem('aligned_mirror', {race: choice}))
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['aligned_mirror'].get(race) == choice:
            return data
        chosen = {r: dict(c) for r, c in data['aligned_mirror'].items() if r != race}
        if choice is not None:
            chosen[race] = {k: choice[k] for k in ('side', 'legs', 'arms', 'snap') if k in choice}
        data['aligned_mirror'] = chosen
        hist = {'race': race, 'side': choice.get('side') if choice else None, 'snap': choice.get('snap') if choice else None}
        if choice and choice.get('legs'):
            hist['legs'] = choice['legs']
        if choice and choice.get('arms'):
            hist['arms'] = choice['arms']
        data = bumped(data, 'aligned_mirror', hist)
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_stitch(root: Path, set_name: str, rev: object, race: str, method: str | None) -> dict:
    """Save the Stitch method of a race's limb pieces (user 2026-12-11; default Transition strip `'strip'` for unapproved sets since 2026-12-16):
    pipeline_v2.json `stitch` = {race: 'weld' | 'strip' | 'socket' | 'garment'}, `None` removes the override (back to default). The same value
    writes nothing (the rev stays). Returns the decisions."""
    if method is not None and method not in ('weld',) + STITCH_METHODS:
        raise ValueError(f'stitch method must be one of weld, {", ".join(STITCH_METHODS)}')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['stitch'].get(race) == method:
            return data
        chosen = {r: m for r, m in data['stitch'].items() if r != race}
        if method is not None:
            chosen[race] = method
        data['stitch'] = chosen
        data = bumped(data, 'stitch', {'race': race, 'method': method or 'weld'})
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_decimate(root: Path, set_name: str, rev: object, race: str, choice: dict | None) -> dict:
    """Save the Decimate choice of a race's limb pieces (user 2026-12-11; default off): pipeline_v2.json `decimate` = {race: {ratio,
    distance_mm, skin_only}}, a race without a bake is simply absent (`choice` None). The same value writes nothing (the rev stays). Returns
    the decisions."""
    if choice is not None and decimate_choice_problem(choice):
        raise ValueError(f'decimate {decimate_choice_problem(choice)}')
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        check_rev(data, rev)
        if data['decimate'].get(race) == choice:
            return data
        chosen = {r: dict(c) for r, c in data['decimate'].items() if r != race}
        if choice is not None:
            chosen[race] = {k: choice[k] for k in ('ratio', 'distance_mm', 'skin_only')}
        data['decimate'] = chosen
        data = bumped(data, 'decimate', {'race': race} | (dict(chosen[race]) if choice is not None else {'ratio': 1}))
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


def set_hand_fit(root: Path, set_name: str, rev: object, race: str, on: bool) -> dict:
    """Save the Fit glove hands checkbox of a race (user 2026-12-01). The same saved value writes nothing (the rev stays). Returns the decisions."""
    return _set_fit(root, set_name, rev, 'hand_fit', race, on)


def set_foot_fit(root: Path, set_name: str, rev: object, race: str, on: bool) -> dict:
    """Save the Fit boot feet checkbox of a race (user 2026-12-01), exactly like `set_hand_fit` (key `foot_fit`)."""
    return _set_fit(root, set_name, rev, 'foot_fit', race, on)


def set_tags(root: Path, set_name: str, rev: object, tags: list[str]) -> dict:
    """Save custom card tags (e.g. 'ai-batch-1') on a set."""
    clean = list(dict.fromkeys(str(t).strip()[:64] for t in tags if str(t).strip()))
    def change(data: dict) -> None:
        data['tags'] = clean
    return mutate(root, set_name, rev, 'tags', {'tags': clean}, change)


def set_experiment_tab(root: Path, set_name: str, rev: object, tab: str | None) -> dict:
    """Assign (or clear with None) an experiment tab override (e.g. 'experiment_a') on a set."""
    clean = str(tab).strip() if tab is not None and str(tab).strip() else None
    def change(data: dict) -> None:
        data['experiment_tab'] = clean
    return mutate(root, set_name, rev, 'experiment_tab', {'tab': clean}, change)


def set_remake_races(root: Path, set_name: str, rev: object, remake_races: dict[str, str]) -> dict:
    """Save per-race remake flags {race: reason} on a set (empty dict clears)."""
    clean = {str(r): str(why)[:400] for r, why in remake_races.items() if str(r).strip()}
    def change(data: dict) -> None:
        data['remake_races'] = clean
    return mutate(root, set_name, rev, 'remake_races', {'races': sorted(clean)}, change)


def set_blender_edit(root: Path, set_name: str, rev: object, unit_key: str, entry: dict | None) -> dict:
    """Save or clear a custom Blender edit build entry for one unit (`race/module`)."""
    if not isinstance(unit_key, str) or not UNIT_KEY.match(unit_key):
        raise ValueError(f'invalid unit key {unit_key!r}')
    if entry is not None:
        prob = _blender_edit_problem('blender_edit', {unit_key: entry})
        if prob:
            raise ValueError(prob)
    def change(data: dict) -> None:
        cur = {k: dict(v) for k, v in (data.get('blender_edit') or {}).items() if k != unit_key}
        if entry is not None:
            cur[unit_key] = dict(entry)
        data['blender_edit'] = cur
    return mutate(root, set_name, rev, 'blender_edit', {'unit': unit_key, 'build_id': entry['build_id'] if entry else None}, change)


def apply_auto_judge(root: Path, set_name: str, shoes_updates: dict[str, dict],
                     amount_updates: dict[str, dict[str, int | None]],
                     judge_record: dict) -> dict:
    """Atomically apply automatic Aligned judging results under the set lock (user request 2026-12-16).
    Never overwrites races already saved manually by the user (unless previously written by `auto_judge`),
    and NEVER sets `aligned_approval`."""
    with set_lock(root, set_name):
        guard.check_recovering(root, set_name)
        data = load(root, set_name)
        if not data['lod_approval']:
            raise ValueError(f'{set_name} has no 3D approval')
        if data['aligned_approval']:
            raise AlreadyApproved(f'{set_name} is already approved in Aligned (Completed)')
        prev_aj = data.get('auto_judge') if isinstance(data.get('auto_judge'), dict) else {}
        prev_applied = set(prev_aj.get('applied_races') or [])
        written_races: list[str] = []
        for race, choice in shoes_updates.items():
            if race in data['shoes'] and race not in prev_applied:
                continue  # user manually saved this race meanwhile -> preserve user choice
            problem = shoe_choice_problem(choice)
            if problem:
                raise ValueError(f'shoes.{race} {problem}')
            data['shoes'][race] = dict(choice)
            written_races.append(race)
            amts = amount_updates.get(race)
            if amts:
                cur_a = dict(data['amount'].get(race) or {})
                for grp, val in amts.items():
                    if val is None:
                        cur_a.pop(grp, None)
                    else:
                        lo, hi = group_bounds(grp)
                        if _is_int(val) and lo <= val <= hi:
                            cur_a[grp] = val
                if cur_a:
                    data['amount'][race] = cur_a
                else:
                    data['amount'].pop(race, None)
        rec = dict(judge_record)
        rec['applied_races'] = sorted(set(written_races) | (prev_applied & set(data['shoes'])))
        data['auto_judge'] = rec
        data['auto_judge_pending'] = False
        data = bumped(data, 'auto_judge', {
            'applied': len(written_races),
            'flagged': len(rec.get('needs_manual_review') or []),
            'model': rec.get('model'),
        })
        guard.write_atomic(path_of(root, set_name), dump(data))
        return data


# --------------------------------------------------------------------------------------------------------------- monsters

def monster_folder(root: Path, monster_id: str) -> Path:
    """models folder of `monster:<Monster>/<variant>` (the same check monsters.write_choice makes)."""
    m = serve.monsters
    if not isinstance(monster_id, str) or not monster_id.startswith('monster:'):
        raise ValueError('Invalid monster id')
    monster, _, variant = monster_id.removeprefix('monster:').partition('/')
    base = m.monsters_root(root)
    if monster not in m._dirs(base / 'pipeline') or variant not in m._dirs(base / 'pipeline' / monster / 'models'):
        raise ValueError('Monster model folder not found')
    return base / 'pipeline' / monster / 'models' / variant


def write_monster_lod(root: Path, monster_id: str, lod: object) -> dict:
    """Monster LOD pick: same record as monsters.write_choice, but under a per-variant cross-process lock, a unique temp file and the
    Windows replace retry. An approved monster keeps its level (LodLocked). chosen_lod.json is read strictly (guard.Unreadable)."""
    m = serve.monsters
    if lod not in m.LOD_LEVELS:
        raise ValueError('Invalid LOD')
    folder = monster_folder(root, monster_id)
    import monsters_v2                                         # (lazy: monsters_v2 never imports decisions)
    monsters_v2.contained(m.monsters_root(root), folder / LOCKNAME, folder / m.CHOICE, folder / 'reduced' / f'lod_error_{lod}.glb')
    with guard.os_lock(folder / LOCKNAME):
        # STRICT reads (recheck finding 11): a malformed chosen_lod.json or reconvert journal is 409 `unreadable` and stays as it is
        # (the tolerant legacy reader treated it as empty and this write then replaced it)
        monsters_v2.read_reconvert_journal(folder)
        record = monsters_v2.read_choice(folder)
        if record.get('approved') is True:
            raise LodLocked('approved; send it back to 3D first')
        if not (folder / 'reduced' / f'lod_error_{lod}.glb').is_file():
            raise ValueError('That LOD has no file')
        record |= {'lod': lod, 'reduced': f'reduced/lod_error_{lod}.glb', 'updated': datetime.now(timezone.utc).isoformat()}
        guard.write_atomic(folder / m.CHOICE, json.dumps(record, indent=1).encode('utf-8'))
    return {'ok': True, 'lod': lod, 'approved': False}
