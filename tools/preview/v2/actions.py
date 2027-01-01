"""Verbs of POST /api/v2/action and POST /api/v2/lod (DESIGN.md sections 4 and 6).

v2 owns every folder move itself (the old site's action handler in serve.py was retired in phase 6): the allowlist `ALLOWED` of (id type, verb) pairs
is the whole write surface. What the moves guarantee:

* anything that moves `approved/<set>` out of approved/ (unapprove, the withdrawal inside a legacy undo) holds the cross-process
  CLAIM LOCK of that set (tools/tripo_pipeline/claim_lock.py, the lock `workflow.py claim` holds for its whole run) without
  waiting, then refuses when `.tripo-job.json` or `.base_views` exists in the folder (a claim owns it);
* a trash move writes the origin sidecar into the folder BEFORE renaming it (removed again when the rename fails);
* a flat (several files) move first writes an intent record (guard.py), rolls back on failure and leaves the intent as a
  "Recovery" card (Complete / Roll back) when even that fails;
* a claimed set goes to the trash IN PLACE (`set:<S>` `trash` / `restore`, set_trash.py): no folder of it moves; the same intent /
  Recovery rules apply to its steps (DESIGN.md section 7);
* responses carry POSIX paths.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import builds  # noqa: E402
import catalog  # noqa: E402
import convert_list  # noqa: E402
import decimate_lane  # noqa: E402  (Decimate: the lane of the limb pieces' bakes, user 2026-12-11)
import decisions  # noqa: E402
import guard  # noqa: E402
import aligned_judge_lane  # noqa: E402  (the aligned_judge lane: automatic Aligned visual judging, user 2026-12-16)
import label_review_lane  # noqa: E402  (the label_review lane: 3D dialog, Queue label review)
import mirror_lane  # noqa: E402  (Mirror in Aligned: the lane of the fast mirror builds, user 2026-12-10)
import colour_lod_lane  # noqa: E402  (the colour_lod lane: 3D dialog, Colour LODs)
import modes  # noqa: E402
import monster_lane  # noqa: E402  (phase 5: the monster_convert lane)
import monsters_v2  # noqa: E402  (phase 5: mconcept: / monster: verbs, their own allowlist monsters_v2.ALLOWED)
import set_trash  # noqa: E402  (the set verbs `trash` / `restore`: DESIGN.md section 7)
import settings as app_settings  # noqa: E402
import taskqueue  # noqa: E402
from claim_lock import ClaimBusy, claim_lock  # noqa: E402  (tools/tripo_pipeline on sys.path through guard.py)

NAME = serve.NAME
# folder of each unclaimed stage, for the `args.to` of unapprove
STAGE_FOLDER = {'concepts': 'concepts', 'provisional': 'provisional', 'approved': 'approved', 'archive': serve.ARCHIVE}
UNAPPROVE_TO = {'approved': ('provisional', 'concepts', 'archive'), 'provisional': ('concepts', 'archive')}
UNAPPROVE_DEFAULT = {'approved': 'provisional', 'provisional': 'concepts'}
# (id type, verb) pairs the action endpoint accepts (DESIGN.md section 4); anything else is a 400, never a fallthrough
ALLOWED = frozenset({
    ('concepts', 'provisional'), ('archive', 'provisional'),
    ('concepts', 'approve'), ('archive', 'approve'), ('provisional', 'approve'), ('legacy', 'approve'), ('archlegacy', 'approve'),
    ('concepts', 'reject'), ('legacy', 'reject'),
    ('approved', 'unapprove'), ('provisional', 'unapprove'),
    ('concepts', 'archive'), ('legacy', 'archive'), ('archive', 'unarchive'), ('archlegacy', 'unarchive'),
    ('trash', 'restore'), ('trashlegacy', 'restore'),
    ('intent', 'complete'), ('intent', 'rollback'),
    ('set', 'drop_race'), ('set', 'undrop_race'), ('set', 'unapprove'), ('set', 'approve'), ('set', 'rebuild'),
    ('set', 'trash'), ('set', 'restore'),
})
SET_VERBS = ('drop_race', 'undrop_race', 'unapprove', 'approve', 'rebuild', 'trash', 'restore')
TRASH_VERBS = ('trash', 'restore')            # a claimed set to / from the trash (set_trash.py): no rev, the set's files stay in place
FLAT_TYPES = ('legacy', 'archlegacy', 'trashlegacy')
WITHDRAWN = guard.APP / 'withdrawn'
PROMOTION_MARK = '.preview-promotion.json'       # written into approved/<set>/ by a legacy approve; travels with the folder into its job when claimed
JOB_STAGES = ('processing_views', 'multiview_ready', 'processing', 'failed', 'completed', serve.HELD)
PUBLISH_WAIT = 30.0          # seconds the Aligned approval waits for a builder's publish lock (the builder holds it only to commit / adopt)
MANUAL_CHECK = ('manual check needed: this entry was recorded before promotions carried an id, so there is no proof that approved/{set} is the '
                'folder it promoted; check approved/{set} by hand (move it back or claim it), then remove the entry')


class NamespaceTaken(guard.Conflict):
    """The set id would share another set's convert-list family (phase 5 review row 3): `<set>_<race>` of an existing set, or the base of an
    existing `<id>_<race>` set. HTTP 409 code `namespace`."""
    code = 'namespace'


def check_namespace(root: Path, set_name: str) -> None:
    """Reserve the family namespace at approval (convert_list.namespace_conflict): refuse a set id that would inherit another set's
    pre-authorized family entry or pre-authorize another set."""
    problem = convert_list.namespace_conflict(root, set_name)
    if problem:
        raise NamespaceTaken(problem)


def _undo(verb: str | None, item_id: str | None, args: dict | None = None, rev: int | None = None) -> dict | None:
    if not verb or not item_id:
        return None
    undo = {'verb': verb, 'id': item_id}
    if args:
        undo['args'] = args
    if rev is not None:
        undo['rev'] = rev
    return undo


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _check(root: Path, dst: Path, result: dict) -> None:
    """workflow.py check on the moved set; a failure is only a warning (the move stands), as on the old site."""
    command = [sys.executable, str(root / 'tools' / 'tripo_pipeline' / 'workflow.py'), '--root', str(root), 'check', str(dst)]
    checked = subprocess.run(command, capture_output=True, text=True, check=False)
    if checked.returncode:
        result['warning'] = checked.stderr.strip() or checked.stdout.strip() or 'Validation failed'
    else:
        try:
            result['check'] = json.loads(checked.stdout)
        except ValueError:
            result['warning'] = 'workflow.py check printed no JSON'


def _claimed(folder: Path) -> bool:
    """A claim owns the folder once it created its job record or its base snapshot (the snapshot comes first)."""
    return (folder / '.tripo-job.json').exists() or (folder / '.base_views').exists()


@contextmanager
def _locked_claim(root: Path, set_name: str):
    """The claim lock of `set_name`, not waiting: guard.Busy (HTTP 409) while a claim is running."""
    try:
        with claim_lock(root, set_name):
            yield
    except ClaimBusy:
        raise guard.Busy(f'{set_name} is being claimed; try again when the claim is done') from None


# ------------------------------------------------------------------------------------------------------------ folder moves

def _move(root: Path, verb: str, src: Path, dst: Path, after=None, sidecar: tuple[str, dict] | None = None, log_verb: str | None = None) -> dict:
    """Rename src to dst under serve.LOCK with serve.log_action bookkeeping. `sidecar` = (file name, content) is written into the
    folder BEFORE the rename (and removed again when the rename fails); `after(result)` runs once the folder moved."""
    result: dict = {}
    log_verb = log_verb or verb
    with serve.LOCK:
        try:
            if not src.is_dir():
                raise FileNotFoundError(src)
            if dst.exists():
                raise FileExistsError(dst)
            dst.parent.mkdir(parents=True, exist_ok=True)
            written = None
            if sidecar:
                written = src / sidecar[0]
                written.write_text(json.dumps(sidecar[1]), encoding='utf-8')
            try:
                src.rename(dst)
            except BaseException:
                if written is not None:
                    try:
                        written.unlink()
                    except OSError:
                        pass
                raise
            if after:
                after(result)
            result |= {'ok': True, 'src': _rel(root, src), 'dst': _rel(root, dst)}
            serve.log_action(root, log_verb, result['src'], result['dst'], result.get('warning') or 'ok')
            return result
        except Exception as exc:
            serve.log_action(root, log_verb, _rel(root, src), _rel(root, dst), f'error: {exc}')
            raise


def hop_to_provisional(root: Path, stage: str, name: str) -> dict:
    """concepts|archive -> provisional (the old first approval hop); workflow.py check afterwards."""
    src, dst = serve.direct(root, STAGE_FOLDER[stage], name), serve.direct(root, 'provisional', name)
    if not src.is_dir():
        raise FileNotFoundError(src)
    if not serve.set_card(root, src, stage):
        raise ValueError('No per-set fronts found')
    return _move(root, 'provisional', src, dst, lambda result: _check(root, dst, result), log_verb='approve')


def direct_approve(root: Path, stage: str, name: str) -> dict:
    """concepts|archive -> approved directly: refuses when provisional/<S> or approved/<S> exists; workflow.py check afterwards."""
    src = serve.direct(root, STAGE_FOLDER[stage], name)
    dst = serve.direct(root, 'approved', name)
    if serve.direct(root, 'provisional', name).exists():
        raise FileExistsError(serve.direct(root, 'provisional', name))
    if not src.is_dir():
        raise FileNotFoundError(src)
    if not serve.set_card(root, src, stage):
        raise ValueError('No per-set fronts found')
    return _move(root, 'approve', src, dst, lambda result: _check(root, dst, result))


def provisional_approve(root: Path, name: str) -> dict:
    src, dst = serve.direct(root, 'provisional', name), serve.direct(root, 'approved', name)
    if not src.is_dir():
        raise FileNotFoundError(src)
    if not serve.set_card(root, src, 'provisional'):
        raise ValueError('No per-set fronts found')
    return _move(root, 'approve', src, dst, lambda result: _check(root, dst, result))


def unapprove_to(root: Path, stage: str, name: str, target: str | None) -> dict:
    """`unapprove` (default one step back, or `args.to`). Out of approved/ the claim lock is held without waiting and a folder a
    claim owns (`.tripo-job.json` or `.base_views`) is refused, so a live claim can never lose its folder."""
    target = target or UNAPPROVE_DEFAULT[stage]
    if target not in UNAPPROVE_TO.get(stage, ()):
        raise ValueError(f'Cannot unapprove {stage} to {target}')
    src = serve.direct(root, STAGE_FOLDER[stage], name)
    dst = serve.direct(root, STAGE_FOLDER[target], name)

    def move() -> dict:
        if not src.is_dir() or not serve.set_card(root, src, stage):
            raise FileNotFoundError(src)
        if _claimed(src):
            raise ValueError('Set has already been claimed')
        return _move(root, 'unapprove', src, dst)
    if stage == 'approved':
        with _locked_claim(root, name):
            return move()
    return move()


def reject_set(root: Path, name: str) -> dict:
    src = serve.direct(root, 'concepts', name)
    if not src.is_dir() or not serve.set_card(root, src, 'concepts'):
        raise FileNotFoundError(src)
    dst = serve.unique(root / 'trash' / 'concepts' / src.name)
    return _move(root, 'reject', src, dst, sidecar=('.preview-origin.json', {'kind': 'set', 'src': f'concepts/{src.name}'})) | {'undo_id': f'trash:{dst.name}'}


def archive_set(root: Path, verb: str, name: str) -> dict:
    to_archive = verb == 'archive'
    src = serve.direct(root, 'concepts' if to_archive else serve.ARCHIVE, name)
    dst = serve.direct(root, serve.ARCHIVE if to_archive else 'concepts', name)
    if not src.is_dir() or not serve.set_card(root, src, 'concepts' if to_archive else 'archive'):
        raise FileNotFoundError(src)
    return _move(root, verb, src, dst)


def restore_set(root: Path, name: str) -> dict:
    src = serve.direct(root, 'trash/concepts', name)
    origin = serve.read_json(src / '.preview-origin.json')
    if origin.get('kind') != 'set':
        raise ValueError('Missing origin sidecar')
    origin_dir, dest = serve.origin_split(origin.get('src'))
    return _move(root, 'restore', src, serve.direct(root, origin_dir, dest))


# -------------------------------------------------------------------------------------------------------------- flat moves

def promotion_of(folder: Path) -> str | None:
    """The promotion id a legacy approve wrote into a promoted set folder (None when there is none)."""
    value = serve.read_json(Path(folder) / PROMOTION_MARK).get('promotion_id')
    return value if isinstance(value, str) else None


def claimed_promotions(root: Path, set_name: str, promotion_id: str) -> list[str]:
    """Every job folder (`<stage>/<set>[_<suffix>]--<job>`) that carries the promotion mark `promotion_id` (a claim moved it there)."""
    found = []
    for stage in JOB_STAGES:
        parent = root / stage
        if not parent.is_dir():
            continue
        for folder in sorted(parent.iterdir()):
            prefix = folder.name.split('--')[0]
            if '--' in folder.name and (prefix == set_name or prefix.startswith(set_name + '_')) and promotion_of(folder) == promotion_id:
                found.append(f'{stage}/{folder.name}')
    return found


def claimed_promotion(root: Path, set_name: str, promotion_id: str) -> str | None:
    """The job folder (`<stage>/<set>--<job>`) a claim moved the promotion `promotion_id` of `set_name` into, if any."""
    found = claimed_promotions(root, set_name, promotion_id)
    return found[0] if found else None


def locate_promotion(root: Path, set_name: str, promotion_id: str) -> list[str]:
    """Where the promotion `promotion_id` lives now, resolved from the marks alone (never from the intent's `promoted` flag; phase 4 review
    F13): `approved/<set>` when that folder carries the mark, plus every claimed job folder that carries it."""
    places = []
    folder = root / 'approved' / set_name
    if folder.is_dir() and promotion_of(folder) == promotion_id:
        places.append(f'approved/{set_name}')
    return places + claimed_promotions(root, set_name, promotion_id)


def withdraw_approved(root: Path, set_name: str, promotion_id: str | None) -> tuple[str, Path | None]:
    """Take `approved/<set>` out of approved/ if nobody claimed it (moved to .codex_jobs/_app/withdrawn/, never deleted).
    Returns ('withdrawn', where it went), or ('absent', None) when the set is not in approved/ and nothing else holds it; a claim, or a copy that already
    moved on to another review stage, is a ValueError and changes nothing. POSITIVE EVIDENCE is required (phase 3 re-check R7): the folder must carry
    the promotion mark `promotion_id`; a folder without a mark or with another one is never withdrawn, and without a `promotion_id` (an entry recorded
    before promotions carried an id) nothing is withdrawn at all ("manual check needed")."""
    src = serve.direct(root, 'approved', set_name)
    if not promotion_id:
        raise ValueError(MANUAL_CHECK.format(set=set_name))
    with _locked_claim(root, set_name):
        if src.exists():
            if _claimed(src):
                raise ValueError(f'{set_name} has already been claimed; it cannot be withdrawn')
            found = promotion_of(src)
            if found != promotion_id:
                raise ValueError(f'approved/{set_name} is not the promotion this entry made ({"another promotion" if found else "it has no promotion mark"}); '
                                 'it was not withdrawn')
            dst = serve.unique(root / WITHDRAWN / set_name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return 'withdrawn', dst
    for stage in JOB_STAGES:
        parent = root / stage
        if parent.is_dir() and any(p.name.split('--')[0] == set_name and '--' in p.name for p in parent.iterdir()):
            raise ValueError(f'{set_name} has already been claimed ({stage}); it cannot be withdrawn')
    for folder in ('provisional', 'concepts', serve.ARCHIVE):
        if (root / folder / set_name).exists():
            raise ValueError(f'{set_name} was moved on to {folder}/; move it back or reject it there first')
    return 'absent', None


def _flat_pairs(root: Path, files: list[Path], dst_dir: Path) -> list[dict]:
    return [{'src': _rel(root, f), 'dst': _rel(root, dst_dir / f.name)} for f in files]


def _move_pairs(root: Path, pairs: list[dict]) -> None:
    for pair in pairs:
        src, dst = root / pair['src'], root / pair['dst']
        if dst.exists() and not src.exists():
            continue                                  # already moved (a resumed intent)
        if dst.exists():
            raise FileExistsError(f'Destination file already exists: {pair["dst"]}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


def _back_pairs(root: Path, pairs: list[dict]) -> None:
    for pair in pairs:
        src, dst = root / pair['src'], root / pair['dst']
        if src.exists() or not dst.exists():
            continue
        shutil.move(str(dst), str(src))


def _write_sidecar(root: Path, rec: dict) -> None:
    sidecar = rec.get('sidecar')
    if sidecar:
        path = root / sidecar['path']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sidecar['content']), encoding='utf-8')


def _rollback_flat(root: Path, rec: dict) -> None:
    """Undo an interrupted flat move: withdraw the promoted set (legacy approve; only the folder carrying THIS promotion's mark, re-check R7), put
    the files back, remove the sidecar. The promotion is located by its id in approved/ AND in every claimed job folder, whatever the intent's
    `promoted` flag says (phase 4 review F13: the supervisor may have claimed it in the crash window before the flag was saved): a claimed
    promotion is live work and is never rolled back (409; Complete it instead)."""
    approved, promotion = rec.get('approved_set'), rec.get('promotion_id')
    if approved and promotion:
        places = locate_promotion(root, approved, promotion)
        claimed = [p for p in places if not p.startswith('approved/')]
        if claimed:
            raise guard.Conflict(f'the promotion of {approved} was already claimed ({", ".join(claimed)}): it is live and cannot be rolled back; '
                                 'choose Complete instead')
        if places:
            withdraw_approved(root, approved, promotion)
    elif approved and (rec.get('promoted') or (root / 'approved' / approved).exists()):
        withdraw_approved(root, approved, promotion)          # no id: "manual check needed" (never withdraws an unproven folder)
    _back_pairs(root, rec.get('files') or [])
    sidecar = rec.get('sidecar')
    if sidecar:
        try:
            (root / sidecar['path']).unlink()
        except FileNotFoundError:
            pass


def _complete_flat(root: Path, rec: dict) -> None:
    """Finish an interrupted flat move. For a legacy approve the promotion must exist: still in approved/ (with this promotion's mark when the
    intent has an id), or already CLAIMED by the supervisor (a job folder carrying this promotion id; phase 1 review #4)."""
    if rec.get('verb') == 'approve':
        approved, promotion = rec.get('approved_set'), rec.get('promotion_id')
        if not approved:
            raise ValueError('The promotion did not finish; roll this back instead')
        if not promotion:
            # an entry from before promotions carried an id: approved/<set> cannot be proven to be its promotion (F13: never accepted by name)
            raise guard.Conflict(MANUAL_CHECK.format(set=approved))
        places = locate_promotion(root, approved, promotion)
        if not places:
            raise ValueError('The promotion did not finish; roll this back instead')
        if len(places) > 1:
            raise guard.Conflict(f'the promotion of {approved} is in several places ({", ".join(places)}): ambiguous; resolve it by hand')
    _write_sidecar(root, rec)
    _move_pairs(root, rec.get('files') or [])


def flat_move(root: Path, verb: str, files: list[Path], dst_dir: Path, sidecar: tuple[Path, dict] | None = None,
              extra: dict | None = None, before=None) -> None:
    """Move the flat files of one entry into `dst_dir` as a recoverable operation: an intent record first, the sidecar, the files
    one by one, intent deleted. On any failure everything is rolled back; if that fails too the intent stays for Recovery."""
    if any((dst_dir / f.name).exists() for f in files):
        raise FileExistsError('Destination file already exists')
    rec = {'kind': 'flat_move', 'verb': verb, 'label': f'{verb} {files[0].stem.split("__")[0] if files else ""}'.strip(),
           'files': _flat_pairs(root, files, dst_dir),
           'sidecar': {'path': _rel(root, sidecar[0]), 'content': sidecar[1]} if sidecar else None} | (extra or {})
    intent = guard.new_intent(root, rec)
    try:
        if before:
            rec |= before(rec) or {}
            guard.update_intent(root, intent, **{k: v for k, v in rec.items() if k not in ('kind',)})
        dst_dir.mkdir(parents=True, exist_ok=True)
        _write_sidecar(root, rec)
        _move_pairs(root, rec['files'])
    except BaseException:
        try:
            _rollback_flat(root, rec)
        except Exception:
            guard.abandon_intent(intent)          # the intent file stays: the Trash tab lists it as Recovery
            raise
        guard.finish_intent(root, intent)
        raise
    guard.finish_intent(root, intent)


def _flat_args(root: Path, parts: list[str], origin_dir: str) -> tuple[Path, str, list[Path]]:
    batch, key = serve.direct(root, origin_dir, parts[1]), serve.safe_name(parts[2])
    return batch, key, serve.flat_files(batch, key)


def legacy_approve(root: Path, kind: str, parts: list[str], views_only: bool = False) -> dict:
    """Promote a flat entry straight into approved/ (workflow.py promote --approve) and move its flat files to the trash with an
    origin sidecar that names the promoted set (so the undo can withdraw exactly that set). `views_only` (Approve (views only), user 2026-12-05):
    the set is marked views-only BEFORE the promotion (convert_list.mark_views_only; cleared again when the promotion fails) and the intent
    records it, so a Recovery `Complete` marks instead of listing the set."""
    origin_dir = 'concepts' if kind == 'legacy' else serve.ARCHIVE
    batch, key, files = _flat_args(root, parts, origin_dir)
    if not re.fullmatch(r'\d+_[a-z0-9][a-z0-9_-]*', key):
        raise ValueError('Invalid flat entry')
    approved_set = f'{batch.name}_{key}'               # workflow.promote's default set id
    if (root / 'approved' / approved_set).exists():
        raise FileExistsError(f'approved/{approved_set} already exists')
    set_trash.refuse_trashed(root, approved_set, 'approving a set with this id')
    check_namespace(root, approved_set)
    dst = serve.unique(root / 'trash' / 'concepts' / batch.name)
    result: dict = {}
    promotion_id = uuid.uuid4().hex

    def promote(rec: dict) -> dict:
        # the promotion id goes INTO the staging folder before workflow.py renames it into approved/ (re-check R7): a claim can never take the
        # promotion before it carries its mark, and nothing here writes into approved/ afterwards
        command = [sys.executable, str(root / 'tools' / 'tripo_pipeline' / 'workflow.py'),
                   '--root', str(root), 'promote', str(batch), key.split('_', 1)[0], '--approve', '--promotion-id', promotion_id]
        run = subprocess.run(command, capture_output=True, text=True, check=False)
        if run.returncode:
            raise ValueError(run.stderr.strip() or run.stdout.strip() or 'Promote failed')
        promoted = json.loads(run.stdout)
        result['promoted'] = promoted | ({'path': str(promoted['path']).replace('\\', '/')} if 'path' in promoted else {})
        if promoted.get('promotion_id') != promotion_id:
            raise ValueError('workflow.py promote did not record the promotion id (an older workflow.py?); the promotion is not trusted')
        sidecar = rec['sidecar']
        sidecar['content'] = sidecar['content'] | {'approved_set': promoted['set'], 'promotion_id': promotion_id}
        return {'approved_set': promoted['set'], 'sidecar': sidecar, 'promoted': True}

    sidecar = (dst / f'{key}.preview-origin.json', {'kind': 'legacy', 'src': f'{origin_dir}/{batch.name}', 'approved_set': approved_set,
                                                     'promotion_id': promotion_id})
    with serve.LOCK:
        marked = convert_list.mark_views_only(root, approved_set) if views_only else None
        try:
            flat_move(root, 'approve', files, dst, sidecar,
                      extra={'approved_set': approved_set, 'promoted': False, 'promotion_id': promotion_id} | ({'views_only': True} if views_only else {}),
                      before=promote)
        except Exception as exc:
            if views_only:
                _unmark_after_failure(root, approved_set)
            serve.log_action(root, 'approve', f'{origin_dir}/{batch.name}/{key}', None, f'error: {exc}')
            raise
        if marked:
            result['views_only'] = marked
        serve.log_action(root, 'approve', f'{origin_dir}/{batch.name}/{key}', _rel(root, dst), 'ok')
    return result | {'ok': True, 'src': f'{origin_dir}/{batch.name}/{key}', 'dst': _rel(root, dst), 'undo_id': f'trashlegacy:{dst.name}:{key}'}


def legacy_reject(root: Path, parts: list[str]) -> dict:
    batch, key, files = _flat_args(root, parts, 'concepts')
    dst = root / 'trash' / 'concepts' / batch.name
    if any((dst / p.name).exists() for p in files) or (dst / f'{key}.preview-origin.json').exists():
        dst = serve.unique(dst)
    sidecar = (dst / f'{key}.preview-origin.json', {'kind': 'legacy', 'src': f'concepts/{batch.name}'})
    with serve.LOCK:
        try:
            flat_move(root, 'reject', files, dst, sidecar)
        except Exception as exc:
            serve.log_action(root, 'reject', f'concepts/{batch.name}/{key}', None, f'error: {exc}')
            raise
        serve.log_action(root, 'reject', f'concepts/{batch.name}/{key}', _rel(root, dst), 'ok')
    return {'ok': True, 'src': f'concepts/{batch.name}/{key}', 'dst': _rel(root, dst), 'undo_id': f'trashlegacy:{dst.name}:{key}'}


def legacy_archive(root: Path, verb: str, parts: list[str]) -> dict:
    to_archive = verb == 'archive'
    origin_dir = 'concepts' if to_archive else serve.ARCHIVE
    batch, key, files = _flat_args(root, parts, origin_dir)
    dst = serve.direct(root, serve.ARCHIVE if to_archive else 'concepts', parts[1])
    with serve.LOCK:
        try:
            flat_move(root, verb, files, dst)           # refuses when any destination file exists
        except Exception as exc:
            serve.log_action(root, verb, f'{origin_dir}/{batch.name}/{key}', None, f'error: {exc}')
            raise
        serve.log_action(root, verb, f'{origin_dir}/{batch.name}/{key}', _rel(root, dst), 'ok')
    return {'ok': True, 'src': f'{origin_dir}/{batch.name}/{key}', 'dst': _rel(root, dst),
            'undo_id': f'{"archlegacy" if to_archive else "legacy"}:{parts[1]}:{key}'}


def restore_legacy(root: Path, parts: list[str]) -> dict:
    """Put a trashed flat entry back. When the entry was trashed by an approve, the exact promoted set is withdrawn from approved/
    first (same claim lock and checks as unapprove); if a claim already owns it nothing changes and the error says so."""
    batch, key = serve.direct(root, 'trash/concepts', parts[1]), serve.safe_name(parts[2])
    origin = serve.read_json(batch / f'{key}.preview-origin.json')
    if origin.get('kind') != 'legacy':
        raise ValueError('Missing origin sidecar')
    origin_dir, dest_name = serve.origin_split(origin.get('src'))
    dst = serve.direct(root, origin_dir, dest_name)
    files = serve.flat_files(batch, key)
    if any((dst / p.name).exists() for p in files):
        raise FileExistsError('Restore destination exists')
    withdrawn, kept = None, None
    with serve.LOCK:
        try:
            if isinstance(origin.get('approved_set'), str):
                promotion = origin.get('promotion_id') if isinstance(origin.get('promotion_id'), str) else None
                withdrawn, kept = withdraw_approved(root, serve.safe_name(origin['approved_set']), promotion)
            # the origin sidecar stays in the trash folder as an audit record; no files are deleted
            flat_move(root, 'restore', files, dst)
            if withdrawn == 'withdrawn' and isinstance(origin.get('approved_set'), str):
                _unmark_after_failure(root, origin['approved_set'])        # the set left approved/: it is not views-only any more
        except Exception as exc:
            if kept is not None:                       # the flat files could not be restored: put the withdrawn set back
                try:
                    kept.rename(serve.direct(root, 'approved', origin['approved_set']))
                except OSError:
                    pass
            serve.log_action(root, 'restore', _rel(root, batch / key), None, f'error: {exc}')
            raise
        serve.log_action(root, 'restore', _rel(root, batch / key), _rel(root, dst), 'ok' if not withdrawn else f'ok; {origin["approved_set"]} {withdrawn}')
    return {'ok': True, 'src': _rel(root, batch / key), 'dst': _rel(root, dst), 'withdrawn': withdrawn}


# ------------------------------------------------------------------------------------------------------------------ recovery

def resolve_intent(root: Path, intent_id: str, verb: str) -> dict:
    """Complete or roll back an interrupted change listed in the Trash tab's Recovery group."""
    serve.safe_name(intent_id)
    if intent_id in guard._ACTIVE:
        raise guard.Busy('That change is still running')
    rec = guard.read_intent(root, intent_id)
    kind = rec.get('kind')
    owner = guard.intent_set(rec)                   # also a pre-fix intent without `set` (from its decision path, re-check R12)
    result: dict = {'ok': True, 'undo': None}
    with serve.LOCK, (decisions.set_lock(root, owner) if owner and NAME.fullmatch(owner) else nullcontext()):
        if kind == 'files_tx':
            rec = guard.read_intent(root, intent_id)            # (re-read under the set lock)
            if rec.get('conflict'):
                # a manual choice: Complete keeps the files as they are now, Roll back restores the backups over the later changes
                if verb == 'rollback':
                    guard.recover_files(root, rec, force=True)
            elif verb != 'rollback':
                raise ValueError('An interrupted write can only be rolled back')
            elif guard.recover_files(root, rec) == 'conflict':
                guard.update_intent(root, intent_id, conflict=True, conflict_files=guard.recovery_plan(root, rec.get('files') or [])[1])
                raise guard.Conflict('A file of this write was changed again since; choose Complete (keep) or Roll back (restore the backups)')
        elif kind == 'flat_move':
            (_complete_flat if verb == 'complete' else _rollback_flat)(root, rec)
            if verb != 'complete' and rec.get('views_only') and rec.get('verb') == 'approve' and isinstance(rec.get('approved_set'), str):
                _unmark_after_failure(root, rec['approved_set'])          # the approval was rolled back: it is not views-only any more
        elif kind == set_trash.KIND:
            set_trash.resolve(root, rec, verb)                  # complete = finish the trash / restore, rollback = undo it (both idempotent)
        else:
            raise ValueError('This recovery entry cannot be resolved here; its file is in .codex_jobs/_app/intents/')
        guard.finish_intent(root, intent_id)
        serve.log_action(root, f'recovery_{verb}', rec.get('label'), None, 'ok')
        if kind == 'flat_move' and verb == 'complete' and rec.get('verb') == 'approve':
            # a completed legacy approval is an approval: the same idempotent convert-list update as the normal path (F13); an "Approve (views
            # only)" is marked instead (idempotent too)
            if rec.get('views_only') and isinstance(rec.get('approved_set'), str):
                result = mark_views_only_result(root, rec['approved_set'], result)
            else:
                result = add_to_convert_list(root, rec.get('approved_set'), result)
    return result


def recover_transactions(root: Path) -> list[str]:
    """Roll back interrupted multi-file writes (server start, and every orchestrator loop): each under its set's lock, and only while every file
    still holds what the transaction wrote or its old content (guard.recover_files); anything else marks the intent `conflict` (a Recovery card
    needing a manual choice; the set stays read-only). Interrupted moves stay listed as Recovery cards. Returns what was done."""
    notes = []
    for rec in guard.list_intents(root):
        if rec.get('kind') != 'files_tx' or rec.get('conflict'):
            continue
        set_name = guard.intent_set(rec)                       # (pre-fix intents: inferred from the decision path, re-check R12)
        set_name = set_name if set_name and NAME.fullmatch(set_name) else None
        try:
            with decisions.set_lock(root, set_name) if set_name else nullcontext():
                try:
                    rec = guard.read_intent(root, rec['id'])
                except FileNotFoundError:
                    continue
                outcome = guard.recover_files(root, rec)
                if outcome == 'restored':
                    guard.finish_intent(root, rec['id'])
                    notes.append(f'rolled back {rec.get("label")}')
                else:
                    guard.update_intent(root, rec['id'], conflict=True, conflict_files=guard.recovery_plan(root, rec.get('files') or [])[1])
                    notes.append(f'conflict: {rec.get("label")} was changed again since; it needs a manual choice (Trash > Recovery)')
        except guard.Busy:
            notes.append(f'{rec.get("label")}: the set is busy; recovery retries later')
        except OSError as exc:
            notes.append(f'could not roll back {rec.get("label")}: {exc}')
    if notes:
        catalog.invalidate()
    return notes


def recover_at_start(root: Path) -> list[str]:
    """Server start (single writer): recover_transactions."""
    return recover_transactions(root)


# ----------------------------------------------------------------------------------------------------------------- concepts

def concept_action(root: Path, verb: str, item_id: str, args: dict) -> dict:
    parts = item_id.split(':')
    kind = parts[0]
    name = parts[1] if len(parts) > 1 else ''
    if kind in FLAT_TYPES:
        if len(parts) != 3:
            raise ValueError('Invalid ID')
    elif len(parts) != 2:
        raise ValueError('Invalid ID')
    views_only = args.get('views_only')
    if views_only is not None and not isinstance(views_only, bool):
        raise ValueError('views_only must be true or false')
    if views_only and verb != 'approve':
        raise ValueError('views_only only applies to approve')
    if verb == 'provisional':
        result = hop_to_provisional(root, kind, name)
        return result | {'undo': _undo('unapprove', f'provisional:{name}', {'to': kind})}
    if verb == 'approve':
        # approval = the processing request (DESIGN_PHASE4.md B / H): once the set is in approved/, it goes on the convert list; the set id's
        # family namespace is reserved first (phase 5 review row 3). Approve (views only) (`args.views_only`, user 2026-12-05) is the same
        # approval except that the set is marked views-only instead (convert_list.mark_views_only): claim, fronts and views run, no conversion
        if kind in ('concepts', 'archive', 'provisional'):
            set_trash.refuse_trashed(root, name, 'approving a set with this id')     # its new job would vanish into the trashed set
            check_namespace(root, name)
        if kind in ('concepts', 'archive'):
            result = _land(root, name, views_only, lambda: direct_approve(root, kind, name))
            return result | {'undo': _undo('unapprove', f'approved:{name}', {'to': kind})}
        if kind == 'provisional':
            return _land(root, name, views_only, lambda: provisional_approve(root, name)) | {'undo': _undo('unapprove', f'approved:{name}')}
        result = legacy_approve(root, kind, parts, views_only=bool(views_only))
        if not views_only:
            result = add_to_convert_list(root, (result.get('promoted') or {}).get('set'), result)
        return result | {'undo': _undo('restore', result['undo_id'])}
    if verb == 'unapprove':
        target = args.get('to') if isinstance(args.get('to'), str) else None
        was_views_only = kind == 'approved' and convert_list.is_views_only(root, name)
        result = unapprove_to(root, kind, name, target)
        target = target or UNAPPROVE_DEFAULT[kind]
        if kind == 'approved':
            # the inverse returns the set to approved: from provisional through the second hop, from concepts / archive directly; an Unapprove
            # of a views-only set must not become an ordinary (converting) approval when undone
            back = ('approve', f'{target}:{name}', {'views_only': True} if was_views_only else None)
            result = _clear_views_only_result(root, name, result)
        else:
            back = ('provisional', f'{target}:{name}')
        return result | {'undo': _undo(*back)}
    if verb == 'reject':
        if kind == 'legacy':
            result = legacy_reject(root, parts)
        else:
            result = reject_set(root, name)
        return result | {'undo': _undo('restore', result['undo_id'])}
    if verb in ('archive', 'unarchive'):
        result = legacy_archive(root, verb, parts) if kind in FLAT_TYPES else archive_set(root, verb, name)
        back = 'unarchive' if verb == 'archive' else 'archive'
        if kind in FLAT_TYPES:
            back_id = result['undo_id']
        else:
            back_id = f'{"archive" if verb == "archive" else "concepts"}:{name}'
        return result | {'undo': _undo(back, back_id)}
    if verb == 'restore':
        result = restore_legacy(root, parts) if kind == 'trashlegacy' else restore_set(root, name)
        return result | {'undo': None}
    raise ValueError(f'Unknown verb {verb}')


def add_to_convert_list(root: Path, set_name: str | None, result: dict) -> dict:
    """After a v2 approve landed `set_name` in approved/: `convert_list.add_sets(root, [set])` (the exact family ids `<set>`, `<set>_<race>`,
    `<set>_gnome`; never a wildcard, DESIGN_PHASE4.md I.6). The move stands
    whatever happens here: a failure (or a `!` exclude that still matches the set) is a `warning` in the response."""
    notes = []
    try:
        if not isinstance(set_name, str) or not set_name:
            raise ValueError('the approved set id is unknown')
        added = convert_list.add_sets(root, [set_name])
        result['convert_list'] = added
        if added['excluded']:
            notes.append(f'{set_name} is on the convert list but excluded by {", ".join(added["excluded"][set_name])} in convert_sets.txt')
        for item in (added.get('skipped') or {}).get(set_name, []):
            notes.append(f'{item["id"]} was not added to the convert list: {item["reason"]}')
    except Exception as exc:  # noqa: BLE001  (the approval itself already happened)
        notes.append(f'convert list not updated ({type(exc).__name__}: {exc}); use Release in the Queue tab')
        result['convert_list'] = None
    if notes:
        result['warning'] = '; '.join(([result['warning']] if result.get('warning') else []) + notes)
    return result


def _unmark_after_failure(root: Path, set_name: str) -> None:
    """Best effort: take a views-only marker (and the exclude lines it added) away again after an approval that did not happen."""
    try:
        convert_list.clear_views_only(root, set_name)
    except Exception:  # noqa: BLE001  (the error being raised is the one that matters; a stale marker is cleared by the next approval)
        pass


def mark_views_only_result(root: Path, set_name: str, result: dict) -> dict:
    """The views-only twin of add_to_convert_list for an approval that already happened (a Recovery Complete): mark the set, never list it. A
    failure is a `warning` (use Release / mark again), the move stands."""
    try:
        result['views_only'] = convert_list.mark_views_only(root, set_name)
    except Exception as exc:  # noqa: BLE001
        result['views_only'] = None
        result['warning'] = '; '.join(([result['warning']] if result.get('warning') else [])
                                      + [f'{set_name} could not be marked views-only ({type(exc).__name__}: {exc}); it is NOT on the convert list'])
    return result


def _clear_views_only_result(root: Path, set_name: str, result: dict) -> dict:
    """After the set left approved/ (Unapprove, a normal Approve): end its views-only state. A failure is a `warning`; the move stands."""
    try:
        cleared = convert_list.clear_views_only(root, set_name)
        if cleared['was']:
            result['views_only_cleared'] = cleared['removed']
    except Exception as exc:  # noqa: BLE001
        result['warning'] = '; '.join(([result['warning']] if result.get('warning') else [])
                                      + [f'the views-only record of {set_name} could not be cleared ({type(exc).__name__}: {exc})'])
    return result


def _land(root: Path, set_name: str, views_only: object, move) -> dict:
    """An approval that lands `set_name` in approved/ (`move()` does the folder move and returns its result): the ordinary one puts the set on
    the convert list afterwards (a stale views-only record of an earlier approval is ended first); Approve (views only) marks it BEFORE the
    move (a failure refuses the approval, nothing moved; a failed move takes the marker away again) and never lists it."""
    if not views_only:
        result = move()
        return add_to_convert_list(root, set_name, _clear_views_only_result(root, set_name, result))
    marked = convert_list.mark_views_only(root, set_name)
    try:
        result = move()
    except BaseException:
        _unmark_after_failure(root, set_name)
        raise
    return result | {'views_only': marked, 'convert_list': None}


# ------------------------------------------------------------------------------------------------------------------ set verbs

# ------------------------------------------------------------------------------------------------ phase 3: approvals and builds

def _live_units(info: dict) -> list[dict]:
    return [u for u in info['units'] if u['status'] != 'dropped']


def _unit_key(unit: dict) -> str:
    return f'{unit["race"]}/{unit["module"]}'


def _check_writable(info: dict, rev: object) -> None:
    """Under the set lock: readable decisions and the client's rev."""
    if info['decisions_error']:
        raise decisions.Unreadable(info['decisions_error'])
    if isinstance(rev, bool) or not isinstance(rev, int) or rev != info['rev']:
        raise decisions.RevConflict(info['rev'], rev)


def _not_reduced(live: list[dict]) -> list[str]:
    return [f'{_unit_key(u)} ({u["status"].replace("_", " ")})' for u in live if u['status'] != 'reduced']


def _layer_args(root: Path, unit: dict, lod: str, glb_sha256: str) -> dict:
    return {'module_dir': str(builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])), 'lod': lod,
            'race': unit['race'], 'module': unit['module'], 'job': unit['job'], 'model_set': unit['model_set'], 'glb_sha256': glb_sha256}


def _ensure(queue: taskqueue.TaskQueue, lane: str, key: str, key_with_fp, current, retry_failed: bool, set_name: str | None, unit: str,
            args: dict, priority: int, gen: str | None = None, explicit: bool = False) -> str:
    """Make sure a task for `key` is on its way and return what happened: `queued`, `retried`, `running`, `current` (a done task whose build
    is still current and valid), `failed` (left as it is), `cancelled` (the user cancelled it for this approval: left as it is) or `waiting`.
    A done task whose build is NOT current (code or inputs changed, or the build is gone) gets a NEW key (`key_with_fp()`): the fingerprint changed,
    so the work is new. When that fingerprint key is itself done and its publication is still missing or invalid, the row gets a fresh attempt
    (phase 3 review F11: every done key is revalidated, never assumed).
    `gen` = the approval generation the work is for (layers; None for bare): a queued row is re-tagged with it, a failed row of an OLDER generation
    is retried (its failure belongs to the old approval, re-check R11). `explicit` = an Approve / Rebuild / Retry (a user action): only then is a
    row the user cancelled for this generation queued again (re-check R8); reconcile never resurrects it."""
    task = queue.by_key(key)
    if task is None:
        if key_with_fp is not None and current():              # no row (a rebuilt queue, a build published elsewhere) but nothing to do
            return 'current'
        queue.enqueue(lane, key, set_name, unit, args, priority, approval_gen=gen)
        return 'queued'
    state = task['state']
    same_gen = gen is None or task.get('approval_gen') == gen
    if state == 'queued':
        if not same_gen:
            queue.enqueue(lane, key, set_name, unit, args, priority, approval_gen=gen)        # (re-tags the waiting row)
        return 'waiting'                                       # already queued (nothing new)
    if state in taskqueue.ACTIVE:
        return 'running'
    if state == 'cancelled':
        if task.get('cancel_gen') and not explicit and (gen is None or task['cancel_gen'] == gen):
            return 'cancelled'
        queue.enqueue(lane, key, set_name, unit, args, priority, approval_gen=gen)
        return 'queued'
    if state == 'failed':
        if retry_failed or not same_gen:
            queue.retry(task['id'], approval_gen=gen)
            return 'retried'
        return 'failed'
    if current():
        return 'current'
    if key_with_fp is None:
        queue.reset_done(task['id'], 'the published build is missing or invalid: built again', approval_gen=gen)
        return 'queued'
    fp_key = key_with_fp()
    if fp_key == key:
        queue.reset_done(task['id'], 'the published build is missing or invalid: built again', approval_gen=gen)
        return 'queued'
    return _ensure(queue, lane, fp_key, None, current, retry_failed, set_name, unit, args, priority, gen, explicit)


def _bare_current(root: Path, race: str) -> bool:
    ptr = builds.bare_pointer(root, race)
    return bool(ptr) and ptr.get('fingerprint') == builds.fingerprint_bare(race)


def _ensure_bare(root: Path, race: str, retry_failed: bool, explicit: bool = False) -> str:
    return _ensure(taskqueue.for_root(root), 'bare', builds.bare_key(race), lambda: builds.bare_key(race, builds.fingerprint_bare(race)),
                   lambda: _bare_current(root, race), retry_failed, None, race, {'race': race}, 3, None, explicit)


def _ensure_layers(root: Path, set_name: str, unit: dict, approved: dict, retry_failed: bool, gen: str | None, explicit: bool = False,
                   away_only: bool = False, variant: str | None = None) -> str:
    """`_ensure` for the layer build of one approved unit. `variant` builds.HAND (user 2026-12-10): the unit's hand-aligned variant build
    instead: its own task key, fingerprint and pointer (`args.arm_align` tells the dispatcher), the same lane, priority and rules.
    `variant` builds.PACK (user 2026-12-11): the unit's stitch pack (`args.stitch_pack`), the same but at a LOWER priority
    (builds.PACK_PRIORITY: the queue starts every normal layer build first, so a pack never delays one)."""
    key, lod, job, sha = _unit_key(unit), approved['lod'], approved['job'], approved.get('glb_sha256')
    if not isinstance(sha, str) or not sha:
        return builds.NEEDS_REVIEW                             # an older pin without the source digest is never built (re-check R10)
    module = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
    cleanup = builds.cleanup_active(module, lod)
    away = away_only or builds.cleanup_away_only(module, lod)

    def current() -> bool:
        # published, the fingerprint of now, and the label edits / cleanup of now (a repaint or Stage-2 cleanup is a change the old shadow cannot see)
        return builds.build_problem(module, lod, variant=variant) is None

    def fp_key() -> str:
        fp = builds.fingerprint_module(module, lod, variant)
        return builds.layer_key(set_name, key, lod, job, sha, f's2c-{fp[:8]}' if cleanup else fp, variant=variant)

    largs = _layer_args(root, unit, lod, sha)
    if away:
        largs['away_only'] = True
    if variant == builds.HAND:
        largs['arm_align'] = variant
    elif variant == builds.PACK:                               # the stitch pack (user 2026-12-11): build.py --stitch-pack
        largs['stitch_pack'] = True
    return _ensure(taskqueue.for_root(root), 'layers', builds.layer_key(set_name, key, lod, job, sha, variant=variant),
                   fp_key, current, retry_failed,
                   set_name, key, largs, (10 if away else 5) + (builds.PACK_PRIORITY - 5 if variant == builds.PACK else 0), gen, explicit)


def task_gen(root: Path, task: dict) -> str | None:
    """The generation of the 3D approval a layers task's set has NOW (None: no approval / unreadable / a bare task)."""
    set_name = task.get('set_name')
    if task.get('lane') != 'layers' or not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return None
    try:
        return decisions.approval_gen(decisions.load(root, set_name)['lod_approval'])
    except guard.Conflict:
        return None


def task_approved(root: Path, task: dict, derived: dict | None = None) -> bool:
    """A task may (still) run: a layers task only while its set has an active 3D approval of exactly that unit (job, LOD, source digest, and the
    approval generation the row was queued for, when it carries one: re-check R11); a bare task while some approved set needs its race (phase 3
    review F6). Unreadable decisions count as not approved. A monster conversion: monster_lane.task_wanted (its frozen view list still stands,
    the variant is not approved)."""
    if task.get('lane') == monster_lane.LANE:
        return monster_lane.task_wanted(root, task)[0]
    if task.get('lane') == label_review_lane.LANE:              # an unapproved set in the 3D stage, not in the trash
        return label_review_lane.wanted(root, task)[0]
    if task.get('lane') == aligned_judge_lane.LANE:             # an unapproved Aligned set (or building from 3D), not in the trash
        return aligned_judge_lane.wanted(root, task)[0] or aligned_judge_lane.waiting_on_layers(root, task)
    if task.get('lane') == colour_lod_lane.LANE:                # a reduced unit of an unapproved set in the 3D stage, not in the trash
        return colour_lod_lane.wanted(root, task)[0]
    args = task.get('args') if isinstance(task.get('args'), dict) else {}
    if task.get('lane') == 'bare':
        race = args.get('race') or task.get('unit')
        derived = derived or catalog.derive_all(root)
        # a damaged set (F14) cannot say which races it needs: its bare work is not withdrawn because of it
        return any((info['locked'] and race in info['races']) or info.get('derive_error') for info in derived['sets'].values())
    set_name = task.get('set_name')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        return False
    if set_trash.is_trashed(root, set_name):                    # in the trash: nothing of it is built (DESIGN.md section 7)
        return False
    try:
        dec = decisions.load(root, set_name)
    except guard.Conflict:
        return False
    entry = ((dec['lod_approval'] or {}).get('units') or {}).get(task.get('unit'))
    if not isinstance(entry, dict) or task.get('unit') in (dec['dropped'] or {}):
        return False
    gen = decisions.approval_gen(dec['lod_approval'])
    if builds.task_variant(task) and not variant_wanted(dec, task):
        return False                                           # "Align arms by hand" was unticked (or the unit is mirrored now): not built
    return entry.get('job') == args.get('job') and entry.get('lod') == args.get('lod') and bool(entry.get('glb_sha256')) and \
        entry.get('glb_sha256') == args.get('glb_sha256') and task.get('approval_gen') in (None, gen)


def variant_wanted(dec: dict, task: dict) -> bool:
    """A layers task of a VARIANT build (`args.arm_align`, builds.HAND) is wanted only while its race's "Align arms by hand" is on in the set's
    decisions (user 2026-12-10) and the approved unit is an unmirrored outfit unit. The 3D approval itself is checked by the caller."""
    unit = str(task.get('unit') or '')
    race, _sep, module = unit.partition('/')
    entry = ((dec.get('lod_approval') or {}).get('units') or {}).get(unit)
    variant = builds.task_variant(task)
    if variant == builds.PACK:
        # the STITCH PACK (`args.stitch_pack`, user 2026-12-11): wanted for every approved unit that can have limb pieces, whatever the
        # races' Stitch methods are (it is built automatically)
        return builds.packs_on() and module in builds.LIMB_SLOTS and isinstance(entry, dict)
    return variant == builds.HAND and module == 'outfit' and isinstance(entry, dict) and \
        catalog.hand_align_on(dec, race)


def ensure_set_tasks(root: Path, info: dict, retry_failed: bool = False, rebuild_changed: bool = False) -> dict[str, str]:
    """Queue what an approved set still needs (idempotent; the orchestrator's reconcile step and Approve both call it): the bare task of every live
    race without a published bare build, and a layers task for every approved unit WITHOUT a valid publication and without a live / queued task.
    A failed unit is only retried when `retry_failed` (a deterministic failure must not loop); a published one (even stale) is left alone, unless
    `rebuild_changed` (the 3D Approve, user 2026-12-04): then a published unit whose inputs changed since its build (`builds.build_problem`: the
    fingerprint, or label edits repainted after Back to 3D) is built again, and an unchanged one keeps its build (no task); a unit whose pinned
    source changed is never queued (it needs Back to 3D)."""
    approved = (info['decisions']['lod_approval'] or {}).get('units') or {}
    gen = decisions.approval_gen(info['decisions']['lod_approval'])
    actions: dict[str, str] = {}
    for race in sorted({u['race'] for u in _live_units(info)}):
        if not builds.bare_pointer(root, race):
            actions[f'bare:{race}'] = _ensure_bare(root, race, retry_failed, explicit=retry_failed)
    for unit in _live_units(info):
        key = _unit_key(unit)
        if unit['status'] != 'reduced' or not isinstance(approved.get(key), dict) or info['builds'].get(key) is None:
            continue
        # every build of the unit (catalog.build_records): its normal one and, ONLY while "Align arms by hand" is on for its race (user
        # 2026-12-10), its hand-aligned variant, by the same rules (action key `<unit>#hand`)
        for variant, rec in catalog.build_records(info, key):
            name = builds.stale_key('', key, variant)[1:]
            if variant and info['builds'][key]['status'] in (builds.SOURCE_CHANGED, builds.NEEDS_REVIEW):
                continue                                       # nothing of this unit can be built: it needs Back to 3D
            if rebuild_changed and rec['status'] in builds.BUILT:
                module = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
                try:
                    changed = builds.build_problem(module, rec['lod'], variant=variant)
                except (OSError, ValueError) as exc:
                    changed = f'{type(exc).__name__}: {exc}'
                if changed:
                    actions[name] = _ensure_layers(root, info['name'], unit, approved[key], True, gen, explicit=True, variant=variant)
                continue
            if rec['status'] in builds.BUILT + (builds.SOURCE_CHANGED, builds.NEEDS_REVIEW, 'queued', 'building') or \
                    (rec['status'] in ('failed', builds.CANCELLED) and not retry_failed):
                continue
            actions[name] = _ensure_layers(root, info['name'], unit, approved[key], retry_failed, gen, explicit=retry_failed, variant=variant)
    return {k: v for k, v in actions.items() if v not in ('waiting', 'cancelled')}        # only what this call changed


def _units_arg(args: dict) -> tuple[dict[str, dict], dict[str, str]]:
    """(args.units, args.lods). `units` = {"race/module": {job, lod}} for EVERY live unit the confirmation showed; `lods` = {"race/module": lod}
    for the never-saved cells only (DESIGN_PHASE3.md E1; each equals units[key].lod)."""
    units = args.get('units')
    if not isinstance(units, dict) or not units or not all(isinstance(k, str) and isinstance(v, dict) and isinstance(v.get('job'), str)
                                                           and isinstance(v.get('lod'), str) for k, v in units.items()):
        raise ValueError('args.units is required: {"race/module": {"job", "lod"}} for EVERY unit the client displayed')
    lods = args.get('lods') if args.get('lods') is not None else {}
    if not isinstance(lods, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in lods.items()):
        raise ValueError('args.lods must map "race/module" to a LOD')
    bad = sorted({v['lod'] for v in units.values()} | set(lods.values()) - set(decisions.ALL_LODS))
    bad = [b for b in bad if b not in decisions.ALL_LODS]
    if bad:
        raise ValueError(f'Invalid LOD {bad[0]!r}')
    wrong = sorted(k for k, v in lods.items() if k in units and units[k]['lod'] != v)
    if wrong:
        raise ValueError(f'args.lods contradicts args.units for {", ".join(wrong)}')
    return units, lods


def _diff(kind: str, shown: dict, now: dict, label) -> list[str]:
    """Differences between what the client displayed and what the server has (missing, extra, changed)."""
    out = []
    for key in sorted(set(shown) | set(now)):
        if key not in shown:
            out.append(f'{kind} {key} was not displayed')
        elif key not in now:
            out.append(f'{kind} {key} is not part of the set any more')
        elif shown[key] != now[key]:
            out.append(f'{kind} {key}: {label(shown[key])} displayed, {label(now[key])} now')
    return out


def approve_3d(root: Path, set_name: str, rev: object, args: dict) -> dict:
    """`approve` in 3d (DESIGN_PHASE3.md A, C, E), under the set lock. `args.units` = {"race/module": {job, lod}} for EVERY live unit the client
    displayed (unsaved cells included); any difference from the resolved job and the saved-or-default LOD, a missing or an extra unit is a 409
    `changed` (review F1). Then ONE transaction (the unsaved picks' chosen_lod.json + lod_approval with glb_sha256 and required_races); the
    tasks are queued afterwards, best effort: the orchestrator's reconcile step queues whatever is missing (review F7)."""
    shown, unsaved = _units_arg(args)
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['locked']:
            raise guard.AlreadyApproved(f'{set_name} is already approved in 3D; send it back first')
        live = _live_units(info)
        if info['stage'] != '3d' or not live:
            missing = _not_reduced(live)
            raise ValueError(f'{set_name} is not ready for approval: ' + (', '.join(missing) if missing else 'every race is dropped'))
        now = {_unit_key(u): {'job': u['job'], 'lod': u['lod']} for u in live}
        diffs = _diff('unit', {k: {'job': v['job'], 'lod': v['lod']} for k, v in shown.items()}, now, lambda v: f'job {v["job"]} lod {v["lod"]}')
        # the Mirror choice the client displayed (user 2026-11-29; `mirror` = the spec 'left:1.0' or null, only checked when sent)
        spec_now = {_unit_key(u): builds.lb().mirror_spec(u.get('mirror')) for u in live}
        diffs += [f'unit {k}: mirror {v["mirror"] or "none"} displayed, {spec_now[k] or "none"} now' for k, v in sorted(shown.items())
                  if 'mirror' in v and k in spec_now and v['mirror'] != spec_now[k]]
        saved = {_unit_key(u) for u in live if u['lod_saved']}
        # args.lods must name EXACTLY the never-saved units (re-check R15): a saved one, an unknown one or a missing one is a change
        diffs += [f'unit {k}: its LOD was saved meanwhile' for k in sorted(set(unsaved) & saved)]
        diffs += [f'unit {k}: shown as saved, but it has no saved LOD' for k in sorted(set(now) - saved - set(unsaved)) if k in shown]
        diffs += [f'unit {k}: in args.lods but not a unit of the set' for k in sorted(set(unsaved) - set(now))]
        if diffs:
            raise guard.Changed('the set changed since it was displayed (' + '; '.join(diffs[:6]) + '); review it again', changes=diffs)
        approved: dict[str, dict] = {}
        writes: list[tuple[str, str, str, str, str]] = []
        for unit in live:
            key, lod = _unit_key(unit), unit['lod']
            if not unit['lod_saved']:
                writes.append((unit['model_set'], unit['job'], unit['race'], unit['module'], lod))
            glb = builds.source_glb(builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module']), lod)
            if not glb.is_file():
                raise ValueError(f'{key} has no {lod} model')
            approved[key] = {'job': unit['job'], 'lod': lod, 'glb_sha256': builds.file_sha256(glb)}
            if unit.get('mirror'):                             # frozen with the LOD (user 2026-11-29); the build reads <module>/mirror_choice.json
                approved[key]['mirror'] = dict(unit['mirror'])
        want_judge = bool(args.get('auto_judge'))
        data = decisions.approve_3d(root, set_name, rev, writes, approved, info['required_races'], auto_judge=want_judge)
        queue_error = None
        built: dict[str, str] = {}
        try:
            catalog.invalidate()
            fresh = catalog.derive_one(root, set_name)
            if fresh:
                # only what changed since its published build is built again (user 2026-12-04: after Back to 3D a repainted / re-picked /
                # re-mirrored unit, or one whose code / inputs changed); an unchanged unit keeps its build, and the set's Aligned choices
                # (Amounts, Shoes, Hands, fits: pipeline_v2.json top-level keys, never cleared by Back to 3D) stay as they were
                built = ensure_set_tasks(root, fresh, retry_failed=True, rebuild_changed=True)
            if want_judge:
                aligned_judge_lane.queue_set(root, set_name, from_3d=True, priority=2)
        except Exception as exc:  # noqa: BLE001  (the approval stands; the reconcile step queues the work)
            queue_error = f'{type(exc).__name__}: {exc}'
    units_built = sorted(k for k, v in built.items() if not k.startswith('bare:') and v in ('queued', 'retried', 'running', 'waiting'))
    out = {'ok': True, 'undo': _undo('unapprove', f'set:{set_name}', {'to': '3d'}, data['rev']), 'rev': data['rev'],
           'queued': len(units_built), 'building': units_built, 'kept': len(live) - len(units_built), 'auto_judge': want_judge}
    return out | ({'queue_error': queue_error} if queue_error else {})


def _amount_arg(raw: object, kind: str, races: list[str], groups_of: dict | None = None) -> dict[str, dict[str, int]]:
    """args.amount = {race: {group: 0..100}}: the client's FULL map (every live race, every group of the kind; `groups_of` = {race: groups}
    where a race has more or fewer: the Shoulders, Glove size, Boot tops, an armour race without boots: catalog.amount_groups). Another set of
    races is a 409 `changed`; a missing / unknown group or a bad value a 400."""
    if not isinstance(raw, dict):
        raise ValueError('args.amount is required: {race: {group: 0..100}} for every race the client displayed')
    diffs = _diff('race', {r: True for r in raw}, {r: True for r in races}, str)
    if diffs:
        raise guard.Changed('the races changed since the set was displayed (' + '; '.join(diffs[:6]) + ')', changes=diffs)
    out: dict[str, dict[str, int]] = {}
    for race, values in raw.items():
        groups = (groups_of or {}).get(race) or catalog.AMOUNT_GROUPS.get(kind, ('outfit',))
        if not isinstance(values, dict) or sorted(values) != sorted(groups):
            raise ValueError(f'amount.{race}: a {kind} set has exactly the groups {", ".join(groups)}')
        out[race] = {group: _percent(value, group) for group, value in values.items()}
    return out


def _amount_to_save(root: Path, info: dict, given: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """The part of an approved amount map (`given`, every race and group, frozen whole in aligned_approval.amount and ready.json) that is SAVED
    into `amount` (user 2026-12-02, DESIGN_PHASE3.md K): a group that has a saved Amount, or whose approved value is not the automatic one the
    server shows (a slider moved but not saved yet). An unsaved group approved at its automatic value stays unsaved (auto), so its "auto" mark and
    reset stay; `amount changed since approval` compares the shown (saved, else automatic) value with the frozen one."""
    if info['kind'] == 'outfit' and any(str(s.get('choice', {}).get('source', '')).startswith('set:') for s in catalog.shoes_of_set(info).values()):
        try:                         # another set's shoes: their curve is in that set's build (catalog._derive_all does the same)
            catalog.apply_auto(info, catalog.derive_all(root)['sets'])
        except Exception:  # noqa: BLE001  (then such a value is simply saved)
            pass
    dec, auto = info['decisions'], info.get('auto_amount') or {}
    out: dict[str, dict[str, int]] = {}
    for race, groups in given.items():
        keep = {g: v for g, v in groups.items() if catalog.saved_amount(dec, race, g) is not None or v != catalog.effective_amount(dec, auto, race, g)}
        if keep:
            out[race] = keep
    return out


def _percent(value: object, group: str | None = None) -> int:
    lo, hi = decisions.group_bounds(group)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f'value must be an integer from {lo} to {hi}')
    return value


def _ids_arg(args: dict, name: str) -> dict[str, str | None]:
    raw = args.get(name)
    if not isinstance(raw, dict) or not all(isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in raw.items()):
        raise ValueError(f'args.{name} is required: the {"build" if name == "builds" else "bare build"} id the client displayed per '
                         f'{"unit" if name == "builds" else "race"} (null for none)')
    return raw


def _shoe_donor(root: Path, set_name: str, race: str, join: str, donor: str, other: dict | None = None) -> dict:
    """The published shoe pair of ANOTHER outfit set for `race` at `join` (the Shoes dropdown's `set:<name>`): {set, module (dir), lod,
    build_id}. ValueError when that set has no such published pair (same race, same join: the seams differ per race and per join)."""
    low = catalog.SHOE_JOINS[join][1]
    if other is None:
        other = catalog.derive_one(root, donor) if donor != set_name else None
    rec = catalog.source_record(other, f'{race}/outfit') if other and other['kind'] == 'outfit' and other['locked'] else None
    unit = next((u for u in other['units'] if u['race'] == race and u['module'] == 'outfit' and u['status'] == 'reduced'), None) if rec else None
    if not unit or rec['status'] not in builds.BUILT or not all(f'{low}.{side}' in rec['slots'] for side in 'lr'):
        raise ValueError(f'{donor} has no published shoes for {race} at the {join}')
    return {'set': donor, 'module': builds.module_dir(root, unit['model_set'], unit['job'], race, 'outfit'), 'job': unit['job'], 'lod': rec['lod'],
            'build_id': rec['build_id'], 'skin_filled': all(catalog.skin_filled(rec, f'{low}.{side}') for side in 'lr')}


def _shoe_choice(root: Path, set_name: str, race: str, state: dict, choice: object, donor_info: dict | None = None) -> tuple[dict, dict | None]:
    """Check one shoe choice against what is built (catalog.shoes_state): ({join, source}, the donor record | None). ValueError otherwise."""
    problem = decisions.shoe_choice_problem(choice)
    if problem:
        raise ValueError(f'shoes.{race} {problem}')
    join, source = choice['join'], choice['source']
    if not state['joins'][join]['outfit']:
        raise ValueError(f'shoes.{race}: the {join} join is not built for this race')
    if source == 'own' and not state['joins'][join]['own']:
        raise ValueError(f'shoes.{race}: this set has no shoes of its own at the {join} (barefoot, or the footwear ends above it)')
    donor = _shoe_donor(root, set_name, race, join, source.removeprefix('set:'), other=donor_info) if source.startswith('set:') else None
    out = {'join': join, 'source': source}
    if choice.get('bare_shin') is True:
        out['bare_shin'] = True
    return out, donor


def _shoes_arg(root: Path, raw: object, set_name: str, states: dict) -> dict[str, tuple[dict, dict | None]]:
    """args.shoes = {race: {join, source}} of an outfit set: the shoe choice the client displayed for every race that has shoe joins
    (catalog.shoes_of_set). Another set of races is a 409 `changed`, a choice that is not built a 400. Absent (a client from before the
    Shoes control): the saved choice, else the automatic default, is approved."""
    if raw is None:
        raw = {race: state['choice'] for race, state in states.items()}
    if not isinstance(raw, dict):
        raise ValueError('args.shoes must be {race: {join, source}} for every race with shoes')
    diffs = _diff('shoes', {r: True for r in raw}, {r: True for r in states}, str)
    if diffs:
        raise guard.Changed('the races with shoes changed since the set was displayed (' + '; '.join(diffs[:6]) + ')', changes=diffs)
    return {race: _shoe_choice(root, set_name, race, states[race], choice) for race, choice in raw.items()}


# the per-race fit checkboxes of an armour set (user 2026-12-01): key -> the words its messages use
FIT_WORDS = {'hand_fit': {'arg': 'for every race with gloves', 'name': 'hand fit', 'what': 'the glove hand fit', 'control': 'Fit glove hands',
                          'pieces': 'hand-fitted gloves', 'pair': 'hand-fitted pair', 'gloves': 'gloves', 'has': 'gloves to fit'},
             'foot_fit': {'arg': 'for every race with legs', 'name': 'foot fit', 'what': 'the boot foot fit', 'control': 'Fit boot feet',
                          'pieces': 'foot-fitted boots', 'pair': 'foot-fitted pair', 'gloves': 'boots', 'has': 'boots to fit'}}


def _fit_arg(key: str, raw: object, states: dict) -> dict[str, bool]:
    """args.hand_fit / args.foot_fit = {race: bool} of an armour set (`key`): the Fit glove hands / Fit boot feet checkbox the client displayed for
    every race with a gauntlet build (catalog.hand_fit_of_set / foot_fit_of_set: the latter only races with legs). Another set of races, or a value
    that is not the saved one, is a 409 `changed`; a value that is not true / false a 400; an ON race whose published build has no fitted pair a 409
    asking for a rebuild. Absent (a client from before the control): the saved values."""
    w = FIT_WORDS[key]
    if raw is None:
        raw = {race: state['on'] for race, state in states.items()}
    if not isinstance(raw, dict) or not all(isinstance(on, bool) for on in raw.values()):
        raise ValueError(f'args.{key} must be {{race: true | false}} {w["arg"]}')
    diffs = _diff(w['name'], raw, {race: state['on'] for race, state in states.items()}, lambda on: 'on' if on else 'off')
    if diffs:
        raise guard.Changed(f'{w["what"]} changed since the set was displayed (' + '; '.join(diffs[:6]) + '); review it again', changes=diffs)
    missing = [race for race, on in raw.items() if on and not states[race]['available']]
    if missing:
        text = [f'{w["name"]} {race}: on, but the published gauntlet build has no {w["pieces"]} ({states[race]["reason"] or "rebuild it"})' for race in missing]
        raise guard.Changed(f'{w["control"]} is on for ' + ', '.join(missing) + f' but its published {w["gloves"]} have no {w["pair"]}: rebuild the set '
                            '(or turn the option off)', changes=text)
    return dict(raw)


def _hands_text(choice: dict) -> str:
    return f"{choice.get('join')} join, {'game hands' if choice.get('game') else 'own hands'}" + (f", arm ends from the {choice['from']}" if choice.get('from') else '')


def _hands_arg(raw: object, states: dict) -> dict[str, dict]:
    """args.hands = {race: {join: wrist | elbow, game: bool[, from: right | left]}} of an outfit set: the hands choice the client displayed for every
    race whose build has the hand joins (catalog.hands_of_set, its `choice`; `from` = "Arm ends from", user 2026-12-10, absent = Own). Another set of races or another choice is a 409 `changed`, a value of the wrong form a
    400; Game hands at the wrist on a race whose bare build has no hand layers (built before the hand joins) a 409 asking for a rebuild. Absent (a
    client from before the Hands box): the shown choices."""
    shown = {race: state['choice'] for race, state in states.items()}
    if raw is None:
        raw = shown
    if not isinstance(raw, dict) or any(decisions.hand_choice_problem(c, decisions.HAND_JOINS) for c in raw.values()):
        raise ValueError('args.hands must be {race: {join: wrist | elbow, game: true | false[, from: right | left]}} for every race with the hand joins')
    diffs = _diff('hands', raw, shown, _hands_text)
    if diffs:
        raise guard.Changed('the hands changed since the set was displayed (' + '; '.join(diffs[:6]) + '); review them again', changes=diffs)
    missing = [race for race, c in raw.items() if c['game'] and c['join'] == 'wrist' and not states[race]['bare_hands']]
    if missing:
        raise guard.Changed('Game hands at the wrist need the bare hand layers, which the bare build of ' + ', '.join(missing) + ' does not have: '
                            'rebuild the bare layers (or untick Game hands)', changes=[f'hands {race}: the bare build has no hand.l / hand.r' for race in missing])
    return {race: dict(c) for race, c in raw.items()}


def _hand_align_arg(raw: object, states: dict) -> dict[str, bool]:
    """args.hand_align = {race: bool} of an outfit set: the "Align arms by hand" checkbox the client displayed for every race that has it
    (catalog.hand_align_of_set; user 2026-12-10). Another set of races or another value than the saved one is a 409 `changed`, a value that is
    not true / false a 400; an ON race whose hand-aligned build is not the one shown yet (still building, failed) a 409: the approval freezes the
    build that is shown, so it waits for that build (or the box is unticked). Absent (a client from before the control): the saved values."""
    if raw is None:
        raw = {race: state['on'] for race, state in states.items()}
    if not isinstance(raw, dict) or not all(isinstance(on, bool) for on in raw.values()):
        raise ValueError('args.hand_align must be {race: true | false} for every race with the choice')
    diffs = _diff('arm alignment', raw, {race: state['on'] for race, state in states.items()}, lambda on: 'by hand' if on else 'normal')
    if diffs:
        raise guard.Changed('"Align arms by hand" changed since the set was displayed (' + '; '.join(diffs[:6]) + '); review it again', changes=diffs)
    waiting = [race for race, on in raw.items() if on and not states[race]['shown']]
    if waiting:
        raise guard.Changed('"Align arms by hand" is on for ' + ', '.join(waiting) + ' but its hand-aligned layers are not built yet: wait for the '
                            'build (or untick the box)', changes=[f'arm alignment {race}: the hand-aligned build is {states[race]["status"] or "not built"}'
                                                                 for race in waiting])
    return dict(raw)


def _aligned_mirror_arg(raw: object, states: dict) -> dict[str, dict | None]:
    """args.mirror = {race: null | {side, snap}} of an outfit set: the Mirror in Aligned choice the client displayed for every race that has the
    control (catalog.aligned_mirror_of_set, `possible`; user 2026-12-10). Another set of races or another value than the saved one is a 409
    `changed`, a malformed value a 400; a race with a side whose mirror build is not the one shown yet (still being made, failed) a 409: the
    approval freezes the build that is shown. Absent (a client from before the control): the saved values."""
    states = {race: state for race, state in states.items() if state['possible']}
    if raw is None:
        raw = {race: state['choice'] for race, state in states.items()}
    if not isinstance(raw, dict):
        raise ValueError('args.mirror must be {race: null | {side, snap}} for every race with the choice')
    given = {}
    for race, choice in raw.items():
        if choice is not None and not isinstance(choice, dict):
            raise ValueError(f'args.mirror.{race} must be null or {{side, snap}}')
        try:
            given[race] = builds.lmir().normalise(choice.get('side'), choice.get('snap'), legs=choice.get('legs'), arms=choice.get('arms')) if choice else None
        except ValueError as exc:
            raise ValueError(f'args.mirror.{race}: {exc}') from None

    def words(choice):
        if not choice:
            return 'none'
        if choice.get('side'):
            return f"{choice['side']} (snap {choice['snap']})"
        parts = ([f"legs:{choice['legs']}"] if choice.get('legs') else []) + ([f"arms:{choice['arms']}"] if choice.get('arms') else [])
        return f"{'+'.join(parts)} (snap {choice['snap']})"
    diffs = _diff('mirror', given, {race: state['choice'] for race, state in states.items()}, words)
    if diffs:
        raise guard.Changed('the Mirror choice changed since the set was displayed (' + '; '.join(diffs[:6]) + '); review it again', changes=diffs)
    waiting = [race for race, choice in given.items() if choice and not states[race]['shown']]
    if waiting:
        raise guard.Changed('Mirror is on for ' + ', '.join(waiting) + ' but its mirrored layers are not made yet: wait for them (or set Mirror to '
                            'None)', changes=[f'mirror {race}: the mirror build is {states[race]["status"] or "not made"}' for race in waiting])
    return given


def _stitch_arg(raw: object, states: dict) -> dict[str, str | None]:
    """args.stitch = {race: 'weld' | 'strip' | 'socket' | 'garment'} of a set with limb pieces: the Stitch method the client displayed for
    every race that has the menu (catalog.stitch_of_set; user 2026-12-11). Another set of races or another method than the saved one is a
    409 `changed`, an unknown method a 400; a race with a method whose pieces are not shown yet (the unit's stitch pack is still being built,
    failed, or has no piece of that method) a 409: the approval freezes the pieces that are shown. Absent (a client from before the control): the saved methods. Returns {race: method |
    None (Current)}."""
    if raw is None:
        raw = {race: state['method'] for race, state in states.items()}
    if not isinstance(raw, dict) or not all(method in ('weld',) + builds.STITCH_METHODS for method in raw.values()):
        raise ValueError('args.stitch must be {race: weld | strip | socket | garment} for every race with the choice')
    diffs = _diff('stitch', raw, {race: state['method'] for race, state in states.items()}, str)
    if diffs:
        raise guard.Changed('the Stitch method changed since the set was displayed (' + '; '.join(diffs[:6]) + '); review it again', changes=diffs)
    waiting = [race for race, method in raw.items() if method != 'weld' and not states[race]['shown']]
    if waiting:
        raise guard.Changed('Stitch is not Current for ' + ', '.join(waiting) + ' but its pieces are not built yet: wait for the stitch pack (or '
                            'pick Current)', changes=[f'stitch {race}: the stitch pack is {states[race]["status"] or "not built"}' for race in waiting])
    return {race: (None if method == 'weld' else method) for race, method in raw.items()}


def _decimate_choice(raw: dict) -> dict | None:
    """The stored form of a Decimate request {ratio, distance_mm, skin_only}: ratio rounded to 0.01 (1 or more = off: None), the distance
    to whole mm (None = the whole piece). ValueError for anything else."""
    ratio, dist, skin = raw.get('ratio'), raw.get('distance_mm'), raw.get('skin_only')
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
        raise ValueError('ratio must be a number')
    if round(float(ratio), 2) >= 1:
        return None
    if dist is not None and (isinstance(dist, bool) or not isinstance(dist, (int, float))):
        raise ValueError('distance_mm must be a number or null (the whole piece)')
    choice = {'ratio': round(float(ratio), 2), 'distance_mm': None if dist is None else int(round(dist)), 'skin_only': skin}
    problem = decisions.decimate_choice_problem(choice)
    if problem:
        raise ValueError(problem)
    return choice


def _decimate_arg(raw: object, states: dict) -> dict[str, dict | None]:
    """args.decimate = {race: null | {ratio, distance_mm, skin_only}} of a set with limb pieces: the Decimate settings the client displayed
    for every race that has the controls (catalog.decimate_of_set; user 2026-12-11). Another set of races, or settings that are not the
    saved (= baked) ones, is a 409 `changed` ("not baked": sliders that were moved after the bake are only a preview); a malformed value a
    400; a race with a choice whose bake is not the one shown yet a 409. Absent: the saved choices."""
    if raw is None:
        raw = {race: state['choice'] for race, state in states.items()}
    if not isinstance(raw, dict):
        raise ValueError('args.decimate must be {race: null | {ratio, distance_mm, skin_only}} for every race with the choice')
    given = {}
    for race, choice in raw.items():
        if choice is not None and not isinstance(choice, dict):
            raise ValueError(f'args.decimate.{race} must be null or {{ratio, distance_mm, skin_only}}')
        try:
            given[race] = _decimate_choice(choice) if choice else None
        except ValueError as exc:
            raise ValueError(f'args.decimate.{race}: {exc}') from None

    def words(choice):
        return 'off' if not choice else f"ratio {choice['ratio']}, {'the whole piece' if choice['distance_mm'] is None else str(choice['distance_mm']) + ' mm'}" \
            f"{', skin only' if choice['skin_only'] else ''}"
    diffs = _diff('decimate', given, {race: state['choice'] for race, state in states.items()}, words)
    if diffs:
        raise guard.Changed('the Decimate settings shown are not baked (' + '; '.join(diffs[:6]) + '): bake them (or set the ratio back) and review '
                            'it again', changes=diffs)
    waiting = [race for race, choice in given.items() if choice and not states[race]['shown']]
    if waiting:
        raise guard.Changed('Decimate is on for ' + ', '.join(waiting) + ' but its bake is not made yet: wait for it (or set the ratio to 1)',
                            changes=[f'decimate {race}: the bake is {states[race]["status"] or "not made"}' for race in waiting])
    return given


def _hand_fit_arg(raw: object, states: dict) -> dict[str, bool]:
    return _fit_arg('hand_fit', raw, states)


def _foot_fit_arg(raw: object, states: dict) -> dict[str, bool]:
    return _fit_arg('foot_fit', raw, states)


def approve_aligned(root: Path, set_name: str, rev: object, args: dict) -> dict:
    """`approve` in aligned / completed (DESIGN_PHASE3.md A, D.5, E). The request carries what the client displayed: `args.builds` =
    {"race/module": build_id}, `args.bare` = {race: bare build_id}, `args.amount` (full map) and, for an outfit, `args.shoes` (the shoe choice
    per race, `_shoes_arg`; frozen into `aligned_approval.shoes` and written to ready.json as `races.<race>.shoes`) and, for an armour set, `args.hand_fit` (the Fit glove hands checkbox per race, `_hand_fit_arg`; frozen into
    `aligned_approval.hand_fit` and written as `races.<race>.hand_fit`) and `args.foot_fit` (the Fit boot feet checkbox per race with legs, `_foot_fit_arg`,
    the same way: `aligned_approval.foot_fit`, `races.<race>.foot_fit`); under the set lock they must be the published ids
    (409 `changed`, review F1). Every displayed build is then re-checked synchronously: the module and bare fingerprints are recomputed and the
    approved source GLB rehashed; a stale build or a changed source is a 409 `stale` (review F2). ONE transaction writes `aligned_approval`
    (units, bare ids, amount, a new `approval_id`) and `models/<set>/ready.json` (same approval_id; every path relative to the project root and
    checked to resolve inside its build folder, review F4)."""
    shown_builds, shown_bare = _ids_arg(args, 'builds'), _ids_arg(args, 'bare')
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['stage'] not in ('aligned', 'completed'):          # completed: approving again (new amounts) rewrites aligned_approval and ready.json
            # an Aligned payload is always answered with the Aligned conflicts (re-check R15): the client reloads on a 409, never on a 400
            moved = [k for k, rec in info['builds'].items() if rec['status'] in (builds.SOURCE_CHANGED, builds.NEEDS_REVIEW)]
            if moved:
                raise guard.StaleBuild(f'the approved LOD file of {", ".join(moved)} changed since the 3D approval; send the set back to 3D',
                                       changes=[f'{k}: {info["builds"][k]["status"].replace("_", " ")}' for k in moved])
            raise guard.Changed(f'{set_name} is in {info["stage"]} now, not in Aligned; review it again',
                                changes=[f'stage: aligned displayed, {info["stage"]} now'])
        live = _live_units(info)
        pins = [_unit_key(u) for u in live if u['status'] == 'pin_missing']
        if pins:
            raise ValueError(f'the approved conversion of {", ".join(pins)} is missing; send the set back to 3D')
        races = sorted({u['race'] for u in live}, key=catalog.race_rank)
        now_builds = {_unit_key(u): (info['builds'].get(_unit_key(u)) or {}).get('build_id') for u in live}
        snaps = info.get('bare_snaps') or {}
        bare_ptrs = {race: (snaps[race] if race in snaps else builds.bare_snapshot(root, race))[0] for race in races}
        now_bare = {race: ptr['build_id'] if ptr else None for race, ptr in bare_ptrs.items()}
        diffs = _diff('build', shown_builds, now_builds, str) + _diff('bare', shown_bare, now_bare, str)
        if diffs:
            raise guard.Changed('the layers changed since they were displayed (' + '; '.join(diffs[:6]) + '); review them again', changes=diffs)
        given = _amount_arg(args.get('amount'), info['kind'], races, {race: catalog.amount_groups(info, race, root=root) for race in races})
        shoes = _shoes_arg(root, args.get('shoes'), set_name, catalog.shoes_of_set(info))
        fit_states, foot_states = catalog.hand_fit_of_set(info), catalog.foot_fit_of_set(info)
        fit = _hand_fit_arg(args.get('hand_fit'), fit_states)
        foot = _foot_fit_arg(args.get('foot_fit'), foot_states)
        hand_states = catalog.hands_of_set(info)
        hands = _hands_arg(args.get('hands'), hand_states)
        align = _hand_align_arg(args.get('hand_align'), catalog.hand_align_of_set(info))
        mirror = _aligned_mirror_arg(args.get('mirror'), catalog.aligned_mirror_of_set(info))
        # the limb pieces' Stitch method and Decimate bake per race (user 2026-12-11): what is shown must be what is saved, built and baked
        stitch_states, decimate_states = catalog.stitch_of_set(info), catalog.decimate_of_set(info)
        stitch = _stitch_arg(args.get('stitch'), stitch_states)
        decimate = _decimate_arg(args.get('decimate'), decimate_states)
        if args.get('limbs') is not None:
            # args.limbs = {race: the id of the build the limb pieces shown come from | null}: compared like args.builds
            if not isinstance(args['limbs'], dict):
                raise ValueError('args.limbs must be {race: build id | null}')
            now_limbs = {race: (info['builds'][state['unit']].get('limbs') or {}).get('build_id') for race, state in stitch_states.items()}
            limb_diffs = _diff('limb pieces', args['limbs'], now_limbs, str)
            if limb_diffs:
                raise guard.Changed('the limb pieces changed since they were displayed (' + '; '.join(limb_diffs[:6]) + '); review them again',
                                    changes=limb_diffs)
        to_save = _amount_to_save(root, info, given)
        changed = [k for k, rec in info['builds'].items() if rec['status'] == builds.SOURCE_CHANGED]
        if changed:
            raise guard.StaleBuild(f'the approved LOD file of {", ".join(changed)} changed since the 3D approval; send the set back to 3D',
                                   changes=[f'{k}: source changed' for k in changed])
        problems = [f'{key} ({rec["status"]})' for key, rec in info['builds'].items() if rec['status'] not in builds.BUILT]
        problems += [f'{_unit_key(u)} (no build)' for u in live if _unit_key(u) not in info['builds']]
        if problems:
            raise ValueError('layer builds are not published: ' + ', '.join(problems))
        no_bare = [race for race in races if not bare_ptrs[race]]
        if no_bare:
            raise ValueError('the bare layers are not built for: ' + ', '.join(no_bare))
        approved = info['decisions']['lod_approval']['units']
        stale = []
        modules = {}
        shown_variant: dict[str, str | None] = {}
        shown_mirror: dict[str, dict | None] = {}              # Mirror in Aligned (user 2026-12-10): {side, snap, source_build_id} of a shown mirror build
        for unit in live:
            key = _unit_key(unit)
            rec = info['builds'][key]
            shown_mirror[key] = rec.get('aligned_mirror')
            want_mirror = mirror.get(unit['race']) if unit['module'] == 'outfit' else None
            if (want_mirror or None) != ({k: shown_mirror[key][k] for k in ('side', 'legs', 'arms', 'snap') if k in shown_mirror[key]} if shown_mirror[key] else None):
                stale.append(f'{key} (the layers shown are not the ones the Mirror choice asks for)')
            module = builds.module_dir(root, unit['model_set'], unit['job'], unit['race'], unit['module'])
            modules[key] = (unit, module, rec['lod'])
            shown_variant[key] = rec.get('variant')                # the build SHOWN: the hand-aligned variant where that choice is on (user 2026-12-10)
            if bool(shown_variant[key]) != bool(align.get(unit['race'])) and unit['module'] == 'outfit':
                stale.append(f'{key} (the layers shown are not the ones "Align arms by hand" asks for)')
            try:
                if builds.source_fingerprint(module, rec['lod'], shown_variant[key]) != \
                        (builds.module_snapshot(module, rec['lod'], variant=shown_variant[key])[0] or {}).get('fingerprint'):
                    stale.append(f'{key} (code or inputs changed since the build)')
                elif builds.edits_problem(module, rec['lod']):          # repainted since the build (user 2026-12-04)
                    stale.append(f'{key} ({builds.edits_problem(module, rec["lod"])})')
                if builds.mirror_choice(module) != approved[key].get('mirror'):
                    stale.append(f'{key} (the mirror choice is not the one the 3D approval froze; send the set back to 3D)')
                if builds.file_sha256(builds.source_glb(module, rec['lod'])) != approved[key].get('glb_sha256'):
                    stale.append(f'{key} (the approved LOD file changed)')
            except OSError as exc:
                stale.append(f'{key} ({exc})')
        for race, method in stitch.items():                    # the stitch pack whose pieces are shown must be current too (user 2026-12-11)
            key = stitch_states[race]['unit']
            if method and key in modules:
                try:
                    why = builds.build_problem(modules[key][1], modules[key][2], variant=builds.PACK)
                except (OSError, ValueError) as exc:
                    why = str(exc)
                if why or stitch_states[race]['status'] == 'stale':
                    stale.append(f'{key} (its stitch pack: {why or "marked stale by the stale scan"})')
        for race in races:
            if builds.lb().fingerprint_bare(race) != bare_ptrs[race].get('fingerprint'):
                stale.append(f'bare {race} (code or game body changed since the build)')
        stale = [f'{key} (marked stale by the stale scan)' for key, rec in info['builds'].items() if rec['status'] == 'stale' and
                 not any(s.startswith(key + ' ') for s in stale)] + stale
        if stale:
            raise guard.StaleBuild('stale layers cannot be approved: ' + ', '.join(stale[:8]) + '; rebuild them (or send the set back to 3D)', changes=stale)
        # Re-check R2 / R3: hold the builder's publish lock of EVERY output root the manifest names (module layers folders and bare race folders, in
        # sorted path order; the builder never takes a set lock), re-read every pointer uncached (full validation, slot bytes rehashed against the
        # recorded digests), compare with what the client displayed and write the decision + ready.json before any builder can publish again.
        roots = sorted({str(module / 'layers') for _u, module, _l in modules.values()} | {str(builds.bare_root(root) / race) for race in races})
        with ExitStack() as stack:
            for out_root in roots:
                Path(out_root).mkdir(parents=True, exist_ok=True)
                try:
                    stack.enter_context(builds.lb()._publish_lock(Path(out_root), PUBLISH_WAIT))
                except TimeoutError:
                    raise guard.Busy('a layer build of this set is being published right now; try again in a moment') from None
            changes, units, ready_units, bare_dirs, bare_slot_names = [], {}, {race: {} for race in races}, {}, {}
            fresh_fp: dict[str, str | None] = {}
            for key, (unit, module, lod) in modules.items():
                ptr, problem = builds.module_snapshot(module, lod, fresh=True, variant=shown_variant[key])
                smirror = shown_mirror[key]
                if smirror:
                    # the unit shows its MIRROR build: the layer build must still be the one it was mirrored from, and the mirror build (its
                    # own pointer, re-read and fully validated now, under the same publish lock) the one displayed
                    if not ptr or ptr['build_id'] != smirror['source_build_id']:
                        changes.append(f'build {key}: mirrored from {smirror["source_build_id"]}, the layer build is {ptr["build_id"] if ptr else "none (" + str(problem) + ")"} now')
                        continue
                    fresh_fp[key] = ptr.get('fingerprint')
                    source_mirror = ptr.get('mirror')
                    ptr, problem = builds.mirror_snapshot(module, lod, shown_variant[key], smirror, fresh=True)
                    if ptr and not builds.mirror_usable(ptr, smirror['source_build_id'], smirror):
                        ptr, problem = None, 'made from another build or with another snap'
                else:
                    fresh_fp[key] = ptr.get('fingerprint') if ptr else None
                    source_mirror = ptr.get('mirror') if ptr else None
                if not ptr or ptr['build_id'] != shown_builds.get(key):
                    changes.append(f'build {key}: {shown_builds.get(key)} displayed, {ptr["build_id"] if ptr else "none (" + str(problem) + ")"} now')
                    continue
                out_root, folder = module / 'layers', module / 'layers' / ptr['build_id']
                slots = {}
                for slot in sorted(ptr['slots']):
                    glb = builds.contained(out_root / ptr['slots'][slot]['glb'], folder)
                    slots[slot] = {'glb': builds.rel_path(root, glb), 'sha256': ptr['slots'][slot]['sha256']}     # (verified just now)
                units[key] = {'job': approved[key]['job'], 'lod': lod, 'build_id': ptr['build_id']}
                # the unit's Mirror choice (user 2026-11-29): what the 3D approval froze must be what this build was made with
                frozen = builds.lb().mirror_spec(approved[key].get('mirror'))
                if source_mirror != frozen:
                    changes.append(f'build {key}: built with mirror {source_mirror or "none"}, the approval says {frozen or "none"}')
                    continue
                ready_units[unit['race']][unit['module']] = units[key] | {'slots': slots} | ({'mirror': dict(approved[key]['mirror'])} if frozen else {}) \
                    | ({'arm_align': shown_variant[key]} if shown_variant[key] else {}) \
                    | ({'aligned_mirror': {k: smirror[k] for k in ('side', 'legs', 'arms', 'snap', 'source_build_id') if k in smirror}} if smirror else {})
                # (`arm_align`: the hand-aligned variant build; `aligned_mirror`: the Mirror in Aligned build, its id, slot files and hashes)
            # Stitch / Decimate of the limb pieces (user 2026-12-11; DESIGN_PHASE3.md X): the race's limb slots come from its unit's stitch
            # pack (the pieces of the chosen method) and / or from the bake of those pieces. Both are re-read now, under the same publish lock
            # (the pack's pointer, fully validated; the bake by its id, bytes rehashed), must be the ones displayed, and their files and
            # hashes replace the limb slots of the unit above (`limbs` names the builds); the limb under a garment-only piece is added to
            # the unit's slots as `<slot>_under`.
            ready_stitch, ready_decimate, stitch_fp = {}, {}, {}
            for race in races:
                method, baked = stitch.get(race), decimate.get(race)
                key = (stitch_states.get(race) or decimate_states.get(race) or {}).get('unit')
                if not (method or baked) or key not in units:
                    continue
                unit, module, lod = modules[key]
                entry = ready_units[race][unit['module']]
                out_root = module / 'layers'
                source_id, taken, limb_note = units[key]['build_id'], {}, {}
                if method:
                    state = stitch_states[race]
                    ptr, problem = builds.module_snapshot(module, lod, fresh=True, variant=builds.PACK)
                    if not ptr or ptr['build_id'] != state['build_id']:
                        changes.append(f'stitch {race}: {state["build_id"]} displayed, {ptr["build_id"] if ptr else "none (" + str(problem) + ")"} now')
                        continue
                    names = [slot for slot in state.get('slots') or [] if builds.pack_key(slot, method) in ptr['slots']]
                    if not names or names != list(state.get('slots') or []):
                        changes.append(f'stitch {race}: the stitch pack has other {method} pieces than the ones displayed')
                        continue
                    bad = builds.verify_bytes(out_root, ptr)
                    if bad:
                        changes.append(f'stitch {race}: {"; ".join(bad[:3])}')
                        continue
                    stitch_fp[key] = ptr.get('fingerprint')
                    unders = {slot: name for slot, name in (state.get('under') or {}).items() if builds.pack_key(slot, method, under=True) in ptr['slots']}
                    for slot in names:
                        taken[slot] = (ptr['build_id'], ptr['slots'][builds.pack_key(slot, method)])
                    for slot, name in unders.items():
                        taken[name] = (ptr['build_id'], ptr['slots'][builds.pack_key(slot, method, under=True)])
                    source_id = ptr['build_id']
                    ready_stitch[race] = {'method': method, 'build_id': ptr['build_id'], 'unit': unit['module'], 'slots': names,
                                          'bare_under': [slot for slot in state.get('bare_under') or [] if slot in names], 'under': unders}
                    limb_note['stitch'] = {'method': method, 'build_id': ptr['build_id']}
                if baked:
                    state = decimate_states[race]
                    ptr = builds.decimate_by_id(module, state['build_id'], fresh=True)
                    if not builds.decimate_usable(ptr, source_id, baked, method):
                        changes.append(f'decimate {race}: the bake {state["build_id"]} is not a valid bake of {source_id} with the settings shown')
                        continue
                    bad = builds.verify_bytes(out_root, ptr)
                    if bad:
                        changes.append(f'decimate {race}: {"; ".join(bad[:3])}')
                        continue
                    names = builds.decimate_names(ptr, method)
                    for slot, name in names:
                        taken[slot] = (ptr['build_id'], ptr['slots'][name])
                    ready_decimate[race] = dict(baked) | {'build_id': ptr['build_id'], 'source_build_id': source_id, 'unit': unit['module'],
                                                          'slots': [slot for slot, _name in names]}
                    limb_note['decimate'] = dict(baked) | {'build_id': ptr['build_id'], 'source_build_id': source_id}
                for slot, (build_id, slot_entry) in sorted(taken.items()):
                    glb = builds.contained(out_root / slot_entry['glb'], out_root / build_id)
                    entry['slots'][slot] = {'glb': builds.rel_path(root, glb), 'sha256': slot_entry['sha256'], 'build_id': build_id}
                entry['limbs'] = limb_note | {'slots': sorted(taken)}
            # Custom Blender edits (user 2026-12-25): immutable build folder `<build_id>` overriding specific slots; rehashed under publish lock.
            ready_blender_edit: dict[str, dict] = {}
            for key, be in sorted((info['decisions'].get('blender_edit') or {}).items()):
                if key not in units or not isinstance(be, dict):
                    continue
                unit, module, lod = modules[key]
                out_root = module / 'layers'
                if be.get('source_build_id') != units[key]['build_id']:
                    changes.append(f'blender_edit {key}: edited from {be.get("source_build_id")}, published build is {units[key]["build_id"]} now')
                    continue
                ptr = builds.blender_edit_by_id(module, be.get('build_id'), fresh=True)
                if not ptr:
                    changes.append(f'blender_edit {key}: custom edit build {be.get("build_id")} is missing or invalid')
                    continue
                bad = builds.verify_bytes(out_root, ptr)
                if bad:
                    changes.append(f'blender_edit {key}: {"; ".join(bad[:3])}')
                    continue
                entry = ready_units[unit['race']][unit['module']]
                applied = []
                for slot in be.get('slots') or []:
                    if slot not in ptr['slots']:
                        changes.append(f'blender_edit {key}: missing edited slot {slot}')
                        continue
                    slot_entry = ptr['slots'][slot]
                    glb = builds.contained(out_root / slot_entry['glb'], out_root / ptr['build_id'])
                    entry['slots'][slot] = {'glb': builds.rel_path(root, glb), 'sha256': slot_entry['sha256'], 'build_id': ptr['build_id']}
                    applied.append(slot)
                if applied:
                    be_rec = {'build_id': ptr['build_id'], 'slots': applied, 'source_build_id': be['source_build_id'], 'note': str(be.get('note') or '')}
                    entry['blender_edit'] = be_rec
                    ready_blender_edit[key] = be_rec
            for race in races:
                ptr, problem = builds.bare_snapshot(root, race, fresh=True)
                if not ptr or ptr['build_id'] != shown_bare.get(race):
                    changes.append(f'bare {race}: {shown_bare.get(race)} displayed, {ptr["build_id"] if ptr else "none (" + str(problem) + ")"} now')
                    continue
                if ptr.get('fingerprint') != bare_ptrs[race].get('fingerprint'):
                    changes.append(f'bare {race}: republished while approving')
                    continue
                out_root = builds.bare_root(root) / race
                bare_dirs[race] = builds.rel_path(root, builds.contained(out_root / ptr['build_id'], out_root))
                bare_slot_names[race] = set(ptr['slots'])
                if race in shoes and shoes[race][0]['source'] == 'bare':
                    low = catalog.SHOE_JOINS[shoes[race][0]['join']][1]
                    if not all(f'{low}.{side}' in ptr['slots'] for side in 'lr'):       # a bare build from before the foot layers
                        raise ValueError(f'the bare layers of {race} have no {low} layers: rebuild them')
                if race in shoes and shoes[race][0].get('bare_shin'):
                    if not all(f'shin.{side}' in ptr['slots'] for side in 'lr'):       # a bare build from before the bare shin layers (contract 5)
                        raise ValueError(f'the bare layers of {race} have no shin layers: rebuild them')
            # the shoes of every race (an outfit set): which layers of the manifest make the approved combination. Own shoes and bare feet
            # are slots of the unit / bare build above; a donor's pair is re-read now (full validation, bytes rehashed) and named in full
            ready_shoes = {}
            for race, (choice, donor) in shoes.items():
                above, low = catalog.SHOE_JOINS[choice['join']]
                entry = choice | {'outfit_slot': above, 'slots': [f'{low}.l', f'{low}.r']}
                if donor:
                    # another outfit's knee-join shoes: default is NO bare leg underneath (user 2026-12-14); when `bare_shin` is toggled on,
                    # the race's shin-only bare layers (`shin.l`, `shin.r` - no foot) go under them (`shoes.bare_under`).
                    if choice['join'] == 'knee' and choice.get('bare_shin') and all(f'shin.{side}' in bare_slot_names.get(race, ()) for side in 'lr'):
                        entry['bare_under'] = ['shin.l', 'shin.r']
                    ptr, problem = builds.module_snapshot(donor['module'], donor['lod'], fresh=True)
                    if not ptr or ptr['build_id'] != donor['build_id'] or not all(slot in ptr['slots'] for slot in entry['slots']):
                        changes.append(f'shoes {race}: the build of {donor["set"]} changed ({problem or "republished"})')
                        continue
                    folder = donor['module'] / 'layers' / ptr['build_id']
                    entry['donor'] = {'set': donor['set'], 'job': donor['job'], 'lod': donor['lod'], 'build_id': ptr['build_id'],
                                      'slots': {slot: {'glb': builds.rel_path(root, builds.contained(donor['module'] / 'layers' / ptr['slots'][slot]['glb'], folder)),
                                                       'sha256': ptr['slots'][slot]['sha256']} for slot in entry['slots']}}
                ready_shoes[race] = entry
            # Fit glove hands (user 2026-12-01): the race's own gloves are the variant pair `lower_arm_handfit.r/.l` of the gauntlet unit's slots
            # (their sha256 is in the unit's slot list above); the pair must be in the build that is approved now
            # Fit boot feet (user 2026-12-01) works the same way with the boot pair `lower_leg_footfit.r/.l`
            ready_fit, ready_foot = {}, {}
            for ready_map, chosen_fit, variants, words in ((ready_fit, fit, catalog.HAND_FIT_SLOTS, 'hand fit'), (ready_foot, foot, catalog.FOOT_FIT_SLOTS, 'foot fit')):
                for race, on in chosen_fit.items():
                    entry = {'on': on}
                    if on:
                        have = (ready_units[race].get('right_gauntlet_boot') or {}).get('slots', {})
                        if not all(variant in have for variant in variants.values()):
                            changes.append(f'{words} {race}: the approved gauntlet build has no {"hand-fitted gloves" if variants is catalog.HAND_FIT_SLOTS else "foot-fitted boots"} (rebuild it)')
                            continue
                        entry['slots'] = dict(variants)
                    ready_map[race] = entry
            # the hands of every race (an outfit with the hand joins, user 2026-12-03): the arm-end layers shown with the outfit layer, own ones
            # from the unit's slot list above, game ones from the race's bare build (both re-read under the publish locks just now)
            ready_hands = {}
            for race, choice in hands.items():
                own = (ready_units[race].get('outfit') or {}).get('slots', {})
                ptr = builds.bare_snapshot(root, race, fresh=True)[0] or {}
                pieces = catalog.hand_pieces(choice, own, ptr.get('slots') or {})
                if pieces != hand_states[race]['pieces']:
                    changes.append(f'hands {race}: the arm ends of the approved builds are not the ones displayed')
                    continue
                ready_hands[race] = choice | {'pieces': pieces}
            if changes:
                raise guard.Changed('the layers changed while approving (' + '; '.join(changes[:6]) + '); review them again', changes=changes)
            # Phase 4 review F11: the pinned source digest and the input fingerprints are validated AGAIN here, at commit, under the publish
            # locks: a LOD file (or another input) replaced while this request waited for the locks is a 409 before any manifest is written.
            late = []
            for key, (unit, module, lod) in modules.items():
                try:
                    if builds.file_sha256(builds.source_glb(module, lod)) != approved[key].get('glb_sha256'):
                        late.append(f'{key} (the approved LOD file changed while approving)')
                    elif builds.source_fingerprint(module, lod, shown_variant[key]) != fresh_fp.get(key):
                        late.append(f'{key} (the inputs changed while approving)')
                except OSError as exc:
                    late.append(f'{key} ({exc})')
            for key, fp in stitch_fp.items():                  # ... and the inputs of the stitch packs named above
                try:
                    if builds.source_fingerprint(modules[key][1], modules[key][2], builds.PACK) != fp:
                        late.append(f'{key} (the inputs of its stitch pack changed while approving)')
                except OSError as exc:
                    late.append(f'{key} ({exc})')
            for race in races:
                try:
                    if builds.lb().fingerprint_bare(race) != bare_ptrs[race].get('fingerprint'):
                        late.append(f'bare {race} (code or game body changed while approving)')
                except OSError as exc:
                    late.append(f'bare {race} ({exc})')
            if late:
                raise guard.StaleBuild('the layers became stale while approving: ' + ', '.join(late[:8]) + '; review them again', changes=late)
            stamp, approval_id = guard.now(), uuid.uuid4().hex
            frozen_mirror = {race: dict(choice) | {'build_id': units[f'{race}/outfit']['build_id']} for race, choice in mirror.items() if choice}
            ready = {'schema': 1, 'set': set_name, 'kind': info['kind'], 'approved_at': stamp, 'approval_id': approval_id,
                     'races': {race: {'amount': given[race], 'units': ready_units[race]} | ({'shoes': ready_shoes[race]} if race in ready_shoes else {})
                               | ({'hand_fit': ready_fit[race]} if race in ready_fit else {})
                               | ({'foot_fit': ready_foot[race]} if race in ready_foot else {})
                               | ({'hands': ready_hands[race]} if race in ready_hands else {})
                               # "Align arms by hand" (user 2026-12-10): true = the race's outfit unit above IS its hand-aligned variant build
                               | ({'hand_align': align[race]} if race in align else {})
                               # Mirror in Aligned (user 2026-12-10): the race's outfit unit above IS this mirror build (absent = not mirrored here)
                               | ({'mirror': frozen_mirror[race]} if race in frozen_mirror else {})
                               # Stitch / Decimate (user 2026-12-11): the limb slots of the race's unit above come from this stitch pack
                               # (its pieces of `method`) / this bake (absent = the unit's own welded, un-decimated pieces)
                               | ({'stitch': ready_stitch[race]} if race in ready_stitch else {})
                               | ({'decimate': ready_decimate[race]} if race in ready_decimate else {})
                               | ({'blender_edit': {k.split('/', 1)[1]: v for k, v in ready_blender_edit.items() if k.startswith(race + '/')}}
                                  if any(k.startswith(race + '/') for k in ready_blender_edit) else {})
                               # the amount values are SLIDER values; a radial morph slider's morph weight is value / 100 * gain (user 2026-12-06: Boot tops 2)
                               | ({'amount_gain': {g: catalog.MORPH_GAIN[g] for g in catalog.MORPH_GROUPS if g in given[race]}} if any(g in given[race] for g in catalog.MORPH_GROUPS) else {})
                               for race in races}, 'bare': bare_dirs}
            raw = decisions.ready_bytes(ready)
            chosen = {race: choice for race, (choice, _donor) in shoes.items()}
            aligned = {'time': stamp, 'approval_id': approval_id, 'units': units, 'amount': given, 'bare': {r: now_bare[r] for r in races},
                       'ready_sha256': decisions.ready_digest(raw)} | ({'shoes': chosen} if chosen else {}) | ({'hand_fit': dict(fit)} if fit else {}) | ({'foot_fit': dict(foot)} if foot else {}) \
                | ({'hands': {race: dict(c) for race, c in hands.items()}} if hands else {}) | ({'hand_align': dict(align)} if align else {}) \
                | ({'mirror': frozen_mirror} if frozen_mirror else {}) \
                | ({'stitch': {race: {'method': s['method'], 'build_id': s['build_id']} for race, s in ready_stitch.items()}} if ready_stitch else {}) \
                | ({'decimate': {race: {k: d[k] for k in builds.DECIMATE_KEYS + ('build_id',)} for race, d in ready_decimate.items()}} if ready_decimate else {}) \
                | ({'blender_edit': ready_blender_edit} if ready_blender_edit else {})
            # the fit values: what was approved IS the effective value (checked above), so only races with a saved choice are written again (an
            # unsaved race stays on its default); the frozen values are in aligned_approval
            data = decisions.approve_aligned(root, set_name, rev, aligned, to_save, decisions.models_dir(root, set_name) / decisions.READY, raw, chosen,
                                             {r: v for r, v in fit.items() if fit_states[r]['saved'] is not None},
                                             {r: v for r, v in foot.items() if foot_states[r]['saved'] is not None})
    return {'ok': True, 'undo': _undo('unapprove', f'set:{set_name}', {'to': 'aligned'}, data['rev']), 'rev': data['rev'], 'approval_id': approval_id}


def rebuild_set(root: Path, set_name: str, rev: object, args: dict) -> dict:
    """`rebuild` (optionally one `race` / `module`): failed tasks are retried; stale, unpublished or lost builds get a task with a new key (the
    fingerprint changed); a current build stays current; a unit whose pinned source changed is not built (`source_changed`: Back to 3D). The
    bare layers of the affected races are included. Writes no decision."""
    race_filter, module_filter = args.get('race'), args.get('module')
    for value in (race_filter, module_filter):
        if value is not None and not isinstance(value, str):
            raise ValueError('args.race / args.module must be text')
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        if info['decisions_error']:
            raise decisions.Unreadable(info['decisions_error'])
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D: nothing to rebuild')
        approved = info['decisions']['lod_approval']['units']
        gen = decisions.approval_gen(info['decisions']['lod_approval'])
        picked = [u for u in _live_units(info) if u['status'] == 'reduced' and isinstance(approved.get(_unit_key(u)), dict)
                  and race_filter in (None, u['race']) and module_filter in (None, u['module'])]
        if not picked:
            raise ValueError('no approved unit matches')
        actions: dict[str, str] = {}
        for race in sorted({u['race'] for u in picked}):
            actions[f'bare:{race}'] = _ensure_bare(root, race, True, explicit=True)
        for unit in picked:
            if unit.get('source_changed'):
                actions[_unit_key(unit)] = builds.SOURCE_CHANGED
                continue
            actions[_unit_key(unit)] = _ensure_layers(root, set_name, unit, approved[_unit_key(unit)], True, gen, explicit=True)
            for variant, _rec in catalog.build_records(info, _unit_key(unit)):       # + its hand-aligned variant, only while that choice is on
                if variant:
                    actions[f'{_unit_key(unit)}#{variant}'] = _ensure_layers(root, set_name, unit, approved[_unit_key(unit)], True, gen, explicit=True,
                                                                             variant=variant)
    queued = sum(1 for v in actions.values() if v in ('queued', 'retried'))
    return {'ok': True, 'undo': None, 'queued': queued, 'actions': actions}


def unapprove_set(root: Path, set_name: str, rev: object, info: dict | None, args: dict) -> dict:
    """`unapprove`: 3d (building) / aligned -> 3d clears lod_approval; completed -> aligned clears aligned_approval; any step that clears
    aligned_approval also revokes ready.json. ONE transaction (rev checked before anything is renamed; review F7). Queued tasks of the set are
    cancelled afterwards (best effort: the reconcile step cancels whatever has no matching approval); running ones finish once."""
    if info is None:       # explicit target, no fresh derivation (set_action's fast path): decisions.send_back refuses "no approval to clear"
        target = args.get('to')
        if target not in ('3d', 'aligned'):
            raise ValueError(f'Cannot send {set_name} back to {target}')
    else:
        default = {'aligned': '3d', 'completed': 'aligned'}.get(info['stage']) or ('3d' if info['locked'] else None)
        target = args.get('to') if isinstance(args.get('to'), str) else default
        if target not in ('3d', 'aligned') or default is None:
            raise ValueError(f'{set_name} is in {info["stage"]}; nothing to send back')
    data = decisions.send_back(root, set_name, rev, target)
    cancelled = 0
    if target == '3d':
        try:
            cancelled = taskqueue.for_root(root).cancel_set(set_name)
        except taskqueue.QueueError:
            pass
    return data | {'_cancelled': cancelled}


def trash_action(root: Path, verb: str, set_name: str) -> dict:
    """`trash` / `restore` of `set:<S>` (set_trash.py, DESIGN.md section 7): a claimed set of any stage goes to the Trash tab and back. Its
    files stay in place; the trash stops its processing (convert-list excludes, withdrawn view tasks, cancelled builds) and Restore lifts
    exactly that. No `rev`: nothing of the set's decisions changes. The Undo of a trash is its restore."""
    if verb == 'trash':
        return set_trash.trash(root, set_name) | {'undo': _undo('restore', f'set:{set_name}')}
    return set_trash.restore(root, set_name) | {'undo': None}


def set_action(root: Path, verb: str, set_name: str, rev: object, args: dict) -> dict:
    set_trash.refuse_trashed(root, set_name, 'changing it')    # 409 `trashed` (a trashed set is no set for derive_one)
    # Back to 3D / Back to Aligned with an explicit target skips the fresh derivation before the lock (user 2026-12-10: the button was slow):
    # send_back checks everything it needs (decisions readable, rev, an approval to clear) under the set lock, and the set exists when its
    # decisions file does. The one derivation AFTER the change (the answer's `stage`) stays.
    fast = verb == 'unapprove' and args.get('to') in ('3d', 'aligned') and decisions.path_of(root, set_name).is_file()
    info = None if fast else catalog.derive_one(root, set_name)          # the set must exist BEFORE anything is created or locked
    if not fast and not info:
        raise catalog.NotFound(f'Unknown set {set_name}')
    if rev is None:
        raise ValueError('rev is required for set verbs')
    race = args.get('race')
    extra: dict = {}
    if verb in ('drop_race', 'undrop_race'):
        if not isinstance(race, str):
            raise ValueError('args.race is required')
        if race not in info['required_races']:
            raise ValueError(f'{race} is not a required race of {set_name}')
        if verb == 'drop_race':
            meta = args.get('meta') if isinstance(args.get('meta'), dict) else None
            data = decisions.drop_race(root, set_name, race, rev, info['required_races'], str(args.get('reason') or ''), meta)
            undo = lambda new: _undo('undrop_race', f'set:{set_name}', {'race': race}, new)          # noqa: E731
        else:
            data = decisions.undrop_race(root, set_name, race, rev)
            prior = data.pop('_undropped', {}) or {}
            undo = lambda new: _undo('drop_race', f'set:{set_name}', {'race': race, 'meta': {'time': prior.get('time'), 'reason': prior.get('reason', '')}}, new)  # noqa: E731
    elif verb == 'approve':
        # route by the PAYLOAD first (re-check R15): an Aligned approval (args.builds / args.bare) always gets the Aligned checks, a 3D one
        # (args.units) the 3D checks, whatever the stage became since the client drew it; each answers a changed stage with a 409
        if 'builds' in args or 'bare' in args:
            result = approve_aligned(root, set_name, rev, args)
        elif 'units' in args or info['stage'] in ('3d', 'approved'):
            result = approve_3d(root, set_name, rev, args)
        else:
            result = approve_aligned(root, set_name, rev, args)
        return _finish_set(root, verb, set_name, result)
    elif verb == 'rebuild':
        return _finish_set(root, verb, set_name, rebuild_set(root, set_name, rev, args))
    else:     # unapprove: see unapprove_set (info is None on the fast path: the target is explicit)
        data = unapprove_set(root, set_name, rev, info, args)
        extra = {'cancelled': data.pop('_cancelled'), 'revoked': data.pop('_revoked')}
        undo = lambda new: None                                                        # noqa: E731
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    serve.log_action(root, verb, f'models/{set_name}', f'models/{set_name}/{decisions.FILENAME}', f'ok rev {data["rev"]}')
    return {'ok': True, 'undo': undo(data['rev']), 'rev': data['rev'], 'stage': fresh['stage'] if fresh else None} | extra


def _finish_set(root: Path, verb: str, set_name: str, result: dict) -> dict:
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    serve.log_action(root, verb, f'models/{set_name}', f'models/{set_name}/{decisions.FILENAME}', f'ok rev {result.get("rev", "-")}')
    return result | {'stage': fresh['stage'] if fresh else None} | ({} if 'rev' in result else {'rev': fresh['rev'] if fresh else None})


def _ensure_set_exists(root: Path, set_name: str) -> None:
    """Confirm `set_name` exists before `decisions.set_lock` creates `models/<set_name>/`. When `pipeline_v2.json` is already present the folder
    exists, so the redundant pre-lock `derive_one` is skipped."""
    if not decisions.path_of(root, set_name).is_file() and not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')


def set_amount(root: Path, data: object) -> dict:
    """POST /api/v2/amount {id: "set:S", race, group, value, rev}: save one Amount. The group must match the set's kind (outfit: `outfit` /
    `shoes`; armour: `body` / `gloves` / `boots` (user 2026-12-05; `limbs` for both before, no longer accepted); plus `shoulders` for a race whose shown main layer has the shoulder split and `glove_size` / `boot_tops` / `knee_size` for a race whose shown gloves / boots / torso have that morph target: catalog.amount_groups). Needs the 3D approval (the sliders live in Aligned). A different value bumps the rev; the stage stays (a
    Completed set shows the "amount changed since approval" badge until it is approved again). `value: null` deletes the saved Amount: the
    automatic one is shown again (user 2026-12-02, DESIGN_PHASE3.md K); nothing saved = nothing written. The answer adds `auto` = the race's
    {group: automatic Amount entry | null} (catalog.auto_amounts)."""
    if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id'].startswith('set:'):
        raise ValueError('id (set:<name>) is required')
    set_name = serve.safe_name(data['id'].removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race, group = data.get('rev'), data.get('race'), data.get('group')
    if rev is None:
        raise ValueError('rev is required')
    if 'value' not in data:
        raise ValueError('value is required (0..100, or -100..100 for signed groups, or null for the automatic Amount)')
    if not isinstance(race, str) or not isinstance(group, str):
        raise ValueError('race and group are required')
    value = None if data.get('value') is None else _percent(data.get('value'), group)
    _ensure_set_exists(root, set_name)
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if race not in info['races']:
            raise ValueError(f'{race} is not a live race of {set_name}')
        groups = catalog.amount_groups(info, race, root=root) if info['locked'] else catalog.AMOUNT_GROUPS.get(info['kind'], ('outfit',))
        if group not in groups:
            raise ValueError(f'{race} of a {info["kind"]} set has the amount groups {", ".join(groups)}, not {group!r}')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        result = decisions.set_amount(root, set_name, rev, race, group, value)
    catalog.invalidate_sets(root, [set_name])
    return {'ok': True, 'rev': result['rev'], 'amount': result['amount'], 'stage': info['stage'],
            'auto': (info.get('auto_amount') or {}).get(race)}


def set_shoes(root: Path, data: object) -> dict:
    """POST /api/v2/shoes {id: "set:S", race | all: true, join, source, rev}: save the shoe choice of one race (or every eligible race when
    `all: true`) of an OUTFIT set (user 2026-11-28): `join` knee | ankle, `source` own | bare | set:<another outfit set with published shoes of
    this race at that join>. `join: null` clears the saved choice (the automatic default is shown again). Needs the 3D approval and a build with
    shoe joins. A different value bumps the rev; the stage stays (a Completed set shows "shoes changed since approval" until it is approved again)."""
    if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id'].startswith('set:'):
        raise ValueError('id (set:<name>) is required')
    set_name = serve.safe_name(data['id'].removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race, apply_all = data.get('rev'), data.get('race'), bool(data.get('all'))
    if rev is None:
        raise ValueError('rev is required')
    if not apply_all and not isinstance(race, str):
        raise ValueError('race is required')
    bare_shin = data.get('bare_shin')
    if bare_shin is not None and not isinstance(bare_shin, bool):
        raise ValueError('bare_shin must be true or false')
    raw_choice = None if data.get('join') is None else {'join': data.get('join'), 'source': data.get('source')}
    if raw_choice is not None and bare_shin is True and raw_choice['join'] == 'knee' and isinstance(raw_choice['source'], str) and raw_choice['source'].startswith('set:'):
        raw_choice['bare_shin'] = True
    if raw_choice is not None:
        problem = decisions.shoe_choice_problem(raw_choice)
        if problem:
            raise ValueError(f'shoes {problem}')
    _ensure_set_exists(root, set_name)
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['kind'] != 'outfit':
            raise ValueError(f'a {info["kind"]} set has no shoes choice (its boots are the Boots dropdown)')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        states = catalog.shoes_of_set(info)
        shoe_amount_keys = ('shoes', catalog.BOOT_TOPS_GROUP, catalog.BOOT_TOP_FIT_GROUP) + catalog.SHOE_MORPH_GROUPS

        def _donor_shoe_amounts(dinfo: dict, r: str) -> dict[str, int | None]:
            damt = (dinfo.get('decisions') or {}).get('amount') or {}
            rg = damt.get(r) if isinstance(damt.get(r), dict) else {}
            out_a: dict[str, int | None] = {}
            for g in shoe_amount_keys:
                v = rg.get(g)
                out_a[g] = int(v) if isinstance(v, int) and not isinstance(v, bool) else None
            return out_a

        if not apply_all:
            if race not in info['races']:
                raise ValueError(f'{race} is not a live race of {set_name}')
            state = states.get(race)
            if not state:
                raise ValueError(f'{race} has no shoe joins in {set_name} (a race without legs, or a build from before the shoe joins: rebuild it)')
            choice, donor_info = None, None
            if raw_choice is not None:
                if raw_choice['source'].startswith('set:'):
                    dname = raw_choice['source'].removeprefix('set:')
                    if dname != set_name:
                        donor_info = catalog.derive_one(root, dname)
                choice, _donor = _shoe_choice(root, set_name, race, state, raw_choice, donor_info=donor_info)
            prev_source = (state.get('choice') or {}).get('source')
            amt_copy = (_donor_shoe_amounts(donor_info, race)
                        if donor_info is not None and choice is not None and choice.get('source') != prev_source else None)
            result = decisions.set_shoes(root, set_name, rev, race, choice, amount_updates=amt_copy)
            updated = dict(info, decisions=result)
            updated.pop('donor_shoe_morphs', None)
            donor_map = {donor_info['name']: donor_info} if donor_info is not None else None
            if donor_info is not None:
                updated['donor_shoe_morphs'] = {race: [g for g in catalog.SHOE_MORPH_GROUPS if catalog.shown_amount_slots(updated, race, donor_map).get(g)]}
            auto_all, _ = catalog.auto_amounts(updated, donor_map)
            catalog.invalidate_sets(root, [set_name])
            return {'ok': True, 'rev': result['rev'], 'shoes': result['shoes'], 'amount': result['amount'], 'stage': info['stage'],
                    'state': catalog.shoes_of_set(updated).get(race),
                    'amount_groups': list(catalog.amount_groups(updated, race)),
                    'auto_amount': auto_all.get(race)}
        # Batch apply to every eligible race of the set (All button, user 2026-12-13): derive donor ONCE, save in ONE atomic write.
        donor_info = None
        if raw_choice is not None and raw_choice['source'].startswith('set:'):
            donor_name = raw_choice['source'].removeprefix('set:')
            if donor_name == set_name:
                raise ValueError(f'{donor_name} cannot be its own shoe donor')
            donor_info = catalog.derive_one(root, donor_name)
            if not donor_info:
                raise ValueError(f'{donor_name} has no published shoes')
        updates: dict[str, dict | None] = {}
        amount_updates: dict[str, dict[str, int | None]] = {}
        skipped: list[str] = []
        for r in info['races']:
            state = states.get(r)
            if not state:
                continue
            if raw_choice is None:
                updates[r] = None
                continue
            try:
                choice, _donor = _shoe_choice(root, set_name, r, state, raw_choice, donor_info=donor_info)
                updates[r] = choice
                prev_source = (state.get('choice') or {}).get('source')
                if donor_info is not None and choice is not None and choice.get('source') != prev_source:
                    amount_updates[r] = _donor_shoe_amounts(donor_info, r)
            except ValueError:
                skipped.append(r)
        result = decisions.set_shoes_many(root, set_name, rev, updates, amount_updates or None) if updates else info['decisions']
        updated = dict(info, decisions=result)
        updated.pop('donor_shoe_morphs', None)
        new_states = catalog.shoes_of_set(updated)
        donor_map = {donor_info['name']: donor_info} if donor_info is not None else None
        if donor_info is not None:
            updated['donor_shoe_morphs'] = {r: [g for g in catalog.SHOE_MORPH_GROUPS if catalog.shown_amount_slots(updated, r, donor_map).get(g)]
                                            for r in updates}
        new_groups = {r: list(catalog.amount_groups(updated, r, root=root if donor_info is None else None)) for r in updates}
        auto_all, _ = catalog.auto_amounts(updated, donor_map)
    catalog.invalidate_sets(root, [set_name])
    return {'ok': True, 'rev': result['rev'], 'shoes': result['shoes'], 'amount': result['amount'], 'stage': info['stage'],
            'states': {r: new_states.get(r) for r in updates}, 'amount_groups': new_groups,
            'auto_amount': {r: auto_all.get(r) for r in updates},
            'applied': list(updates), 'skipped': skipped}


def apply_aligned_judge(root: Path, set_name: str, result: dict) -> dict:
    """Apply automatic Aligned judging results (`tools/layers/aligned_judge.py`) atomically under the set lock.
    Copies donor shoe morph amounts on donor swaps (matching `set_shoes`), never overwrites manually-edited races,
    and NEVER sets `aligned_approval`."""
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError(f'Invalid set name {set_name!r}')
    if not isinstance(result, dict):
        raise ValueError('result must be an object')
    shoe_amount_keys = ('shoes', 'boot_tops', 'boot_top_fit', *catalog.SHOE_MORPH_GROUPS)
    raw_shoes = result.get('shoes') if isinstance(result.get('shoes'), dict) else {}
    # Pre-derive any referenced donor sets outside the target set lock
    donor_infos: dict[str, dict] = {}
    for ch in raw_shoes.values():
        if isinstance(ch, dict) and isinstance(ch.get('source'), str) and ch['source'].startswith('set:'):
            dname = ch['source'].removeprefix('set:')
            if dname != set_name and dname not in donor_infos:
                dinfo = catalog.derive_one(root, dname)
                if dinfo:
                    donor_infos[dname] = dinfo

    def _donor_amts(dinfo: dict | None, race: str) -> dict[str, int | None]:
        if not dinfo:
            return {}
        ddec = dinfo.get('decisions') or {}
        damt = (ddec.get('amount') or {}).get(race)
        if not isinstance(damt, dict):
            aa = ddec.get('aligned_approval') or {}
            damt = (aa.get('amount') or {}).get(race) if isinstance(aa.get('amount'), dict) else {}
        if not isinstance(damt, dict):
            damt = {}
        out_a: dict[str, int | None] = {}
        for g in shoe_amount_keys:
            v = damt.get(g)
            out_a[g] = int(v) if isinstance(v, int) and not isinstance(v, bool) else None
        return out_a

    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        states = catalog.shoes_of_set(info)
        valid_shoes: dict[str, dict] = {}
        amount_updates: dict[str, dict[str, int | None]] = {}
        for race, ch in raw_shoes.items():
            if race not in info['races'] or race not in states:
                continue
            if not isinstance(ch, dict):
                continue
            src = ch.get('source')
            dinfo = donor_infos.get(src.removeprefix('set:')) if isinstance(src, str) and src.startswith('set:') else None
            try:
                norm_ch, _ = _shoe_choice(root, set_name, race, states[race], ch, donor_info=dinfo)
            except ValueError:
                continue
            if norm_ch is not None:
                valid_shoes[race] = norm_ch
                if dinfo is not None:
                    amount_updates[race] = _donor_amts(dinfo, race)
        judge_record = {
            'status': 'done',
            'at': result.get('at') or decisions.now(),
            'model': result.get('model') or 'gemini-4-neon-medium',
            'kind': result.get('kind') or info['kind'],
            'needs_manual_review': list(result.get('needs_manual_review') or []),
            'donor_pick': result.get('donor_pick'),
            'races': dict(result.get('races') or {}),
            'seconds': result.get('seconds'),
        }
        updated = decisions.apply_auto_judge(root, set_name, valid_shoes, amount_updates, judge_record)
    catalog.invalidate_sets(root, [set_name])
    return {'ok': True, 'rev': updated['rev'], 'applied': len(valid_shoes), 'flagged': len(judge_record['needs_manual_review'])}


def set_hands(root: Path, data: object) -> dict:
    """POST /api/v2/hands {id: "set:S", race, join, game, from, rev}: save the hands choice of one race of an OUTFIT set (user 2026-12-03, the Hands
    box): `join` auto | wrist | elbow (auto = the builder's pick), `game` true (the game's hand / forearm + hand) | false (the outfit's own fitted
    arm ends), `from` own (or absent) | right | left (user 2026-12-10, "Arm ends from": both own arm ends from that arm, the other side's its
    reflection; 400 when the published build has no reflections of that arm: rebuild it). `join: null` clears the saved choice (the default is
    shown again: Game hands, the builder's join, own arm ends). Needs the 3D approval and a
    build with the hand joins. A different value bumps the rev; the stage stays (a Completed set shows "hands changed since approval" until it
    is approved again)."""
    if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id'].startswith('set:'):
        raise ValueError('id (set:<name>) is required')
    set_name = serve.safe_name(data['id'].removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race = data.get('rev'), data.get('race')
    if rev is None:
        raise ValueError('rev is required')
    if not isinstance(race, str):
        raise ValueError('race is required')
    choice = None
    if data.get('join') is not None:
        choice = {'join': data.get('join'), 'game': data.get('game')} | ({'from': data['from']} if data.get('from') not in (None, 'own') else {})
        problem = decisions.hand_choice_problem(choice)
        if problem:
            raise ValueError(f'hands {problem}')
    _ensure_set_exists(root, set_name)
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['kind'] != 'outfit':
            raise ValueError(f'a {info["kind"]} set has no hands choice (its gloves are the Gloves dropdown)')
        if race not in info['races']:
            raise ValueError(f'{race} is not a live race of {set_name}')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        hands_map = catalog.hands_of_set(info)
        if not hands_map.get(race):
            raise ValueError(f'{race} has no hand joins in {set_name} (a build from before the hand joins: rebuild it; or a mirrored unit, whose '
                             'hand join is its Mirror choice)')
        if choice and choice.get('from') and not hands_map[race]['from_sides'].get(choice['from']):
            raise ValueError(f'the published outfit build of {race} has no arm ends mirrored from the {choice["from"]} (built before 2026-12-10, or that '
                             'arm has none: rebuild it)')
        result = decisions.set_hands(root, set_name, rev, race, choice)
        updated = dict(info, decisions=result)
    catalog.invalidate_sets(root, [set_name])
    return {'ok': True, 'rev': result['rev'], 'hands': result['hands'], 'stage': info['stage'],
            'state': catalog.hands_of_set(updated).get(race)}


def set_hand_align(root: Path, data: object) -> dict:
    """POST /api/v2/hand_align {id: "set:S" (or set: "S"), race, on, rev}: save the "Align arms by hand" checkbox of one race of an OUTFIT set
    (user 2026-12-10; default off; pipeline_v2.json `hand_align`). Needs the 3D approval and an unmirrored outfit unit on a race with arms.
    `on: true` also makes sure the unit's HAND-ALIGNED VARIANT BUILD is on its way, at once: when that build (tools/layers/build.py
    --arm-align hand, its own pointer `layers/current_<lod>__hand.json` beside the normal build) is missing or out of date, its task is queued
    in the normal layer queue (so the Queue setting Layer builds and the one-at-a-time-while-present rule apply to it like to any layer
    build); a published, current one is reused, so ticking and unticking switch without a rebuild. `on: false` saves the choice and builds
    nothing: the variant build is kept, and a queued task of it is withdrawn by the reconcile step. The same value writes nothing (the rev
    stays) but an ON still (re)queues a missing build. Like the Shoes it is not locked by the Aligned approval: the stage stays and a
    Completed set shows "arm alignment changed since approval" until it is approved again.
    Returns {ok, rev, hand_align (the saved map), build (what happened to the variant's task: queued | retried | running | waiting | current |
    None when off), stage, state (catalog.hand_align_state)}."""
    if not isinstance(data, dict):
        raise ValueError('a JSON object is required')
    raw_id = data.get('id') if isinstance(data.get('id'), str) else (f'set:{data["set"]}' if isinstance(data.get('set'), str) else None)
    if not raw_id or not raw_id.startswith('set:'):
        raise ValueError('id (set:<name>) or set is required')
    set_name = serve.safe_name(raw_id.removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race, on = data.get('rev'), data.get('race'), data.get('on')
    if rev is None:
        raise ValueError('rev is required')
    if not isinstance(race, str):
        raise ValueError('race is required')
    if not isinstance(on, bool):
        raise ValueError('on must be true or false')
    if not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')
    build = None
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['kind'] != 'outfit':
            raise ValueError(f'a {info["kind"]} set has no "Align arms by hand" choice (it is for outfit units)')
        if race not in info['races']:
            raise ValueError(f'{race} is not a live race of {set_name}')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        if not catalog.hand_align_of_set(info).get(race):
            raise ValueError(f'{race} has no "Align arms by hand" choice in {set_name} (a race without arms '
                             'has no arm fit; or its outfit unit is not approved in 3D)')
        result = decisions.set_hand_align(root, set_name, rev, race, on)
        if on:
            key = f'{race}/outfit'
            unit = next(u for u in _live_units(info) if _unit_key(u) == key)
            approved = info['decisions']['lod_approval']['units'][key]
            if not unit.get('source_changed') and not unit.get('needs_review') and unit['status'] == 'reduced':
                build = _ensure_layers(root, set_name, unit, approved, True, decisions.approval_gen(info['decisions']['lod_approval']), explicit=True,
                                       variant=builds.HAND)
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    return {'ok': True, 'rev': result['rev'], 'hand_align': result['hand_align'], 'build': build, 'stage': fresh['stage'] if fresh else None,
            'state': catalog.hand_align_of_set(fresh).get(race) if fresh else None}


def set_aligned_mirror(root: Path, data: object) -> dict:
    """POST /api/v2/aligned_mirror {id: "set:S" (or set: "S"), race, side: "none" | "left" | "right", snap (% of the height, 0..3; default
    1.0), rev}: save the Mirror in Aligned choice of one race of an OUTFIT set (user 2026-12-10; default none; pipeline_v2.json
    `aligned_mirror` = {race: {side, snap}}). Needs the 3D approval and an outfit unit that is NOT mirrored in 3D (that one is mirrored by its
    layer build: Back to 3D changes it).
    A side also makes sure the unit's MIRROR BUILD is on its way, at once: tools/layers/layer_mirror.py mirrors the layers of the build that
    is shown (seconds; its own pointer `layers/current_<lod>[__hand]__m<side>.json` beside the layer build, which is never touched), in the
    app's own small lane (mirror_lane: one at a time, NOT the layer-build queue, so it never waits behind a layer build). A published one of
    the same source build, side and snap is reused, so None / Left / Right switch at once. `none` saves the choice and makes nothing: the
    mirror builds are kept. Like the Shoes it is not locked by the Aligned approval: the stage stays and a Completed set shows "mirror changed
    since approval" until it is approved again.
    Returns {ok, rev, aligned_mirror (the saved map), build (the mirror build: current | queued | building | failed | waiting | None for
    none), stage, state (catalog.aligned_mirror_state)}."""
    if not isinstance(data, dict):
        raise ValueError('a JSON object is required')
    raw_id = data.get('id') if isinstance(data.get('id'), str) else (f'set:{data["set"]}' if isinstance(data.get('set'), str) else None)
    if not raw_id or not raw_id.startswith('set:'):
        raise ValueError('id (set:<name>) or set is required')
    set_name = serve.safe_name(raw_id.removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race = data.get('rev'), data.get('race')
    if rev is None:
        raise ValueError('rev is required')
    if not isinstance(race, str):
        raise ValueError('race is required')
    choice = builds.lmir().normalise(data.get('side'), data.get('snap'), legs=data.get('legs'), arms=data.get('arms'))        # (ValueError: a 400)
    if not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')
    build = None
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['kind'] != 'outfit':
            raise ValueError(f'a {info["kind"]} set has no Mirror in Aligned (it is for outfit units)')
        if race not in info['races']:
            raise ValueError(f'{race} is not a live race of {set_name}')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        state = catalog.aligned_mirror_of_set(info).get(race)
        if not state:
            raise ValueError(f'{race} has no approved outfit unit in {set_name}')
        if not state['possible']:
            raise ValueError(f'the outfit of {race} is mirrored in 3D already (Back to 3D changes that Mirror choice)')
        result = decisions.set_aligned_mirror(root, set_name, rev, race, choice)
        if choice:
            key = f'{race}/outfit'
            unit = next(u for u in _live_units(info) if _unit_key(u) == key)
            source = catalog.source_record(info, key) or {}
            if source.get('build_id') and source.get('status') in builds.BUILT:
                module = builds.module_dir(root, unit['model_set'], unit['job'], race, 'outfit')
                have = builds.mirror_build(module, source['lod'], source.get('variant'), choice, source['build_id'])
                if have and not builds.mirror_outdated(have, builds.pointer_at(module, source['lod'], variant=source.get('variant')), choice):
                    build = 'current'
                else:
                    build = mirror_lane.request(root, module, source['lod'], source.get('variant'), choice, source['build_id'], retry=True)
            else:
                build = 'waiting'                              # the layer build is not published yet: the reconcile step asks for the mirror build then
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    return {'ok': True, 'rev': result['rev'], 'aligned_mirror': result['aligned_mirror'], 'build': build, 'stage': fresh['stage'] if fresh else None,
            'state': catalog.aligned_mirror_of_set(fresh).get(race) if fresh else None}


def _limb_request(root: Path, data: object, what: str) -> tuple[str, object, str]:
    """(set name, rev, race) of a POST /api/v2/stitch | /api/v2/decimate body. ValueError (a 400) otherwise."""
    if not isinstance(data, dict):
        raise ValueError('a JSON object is required')
    raw_id = data.get('id') if isinstance(data.get('id'), str) else (f'set:{data["set"]}' if isinstance(data.get('set'), str) else None)
    if not raw_id or not raw_id.startswith('set:'):
        raise ValueError('id (set:<name>) or set is required')
    set_name = serve.safe_name(raw_id.removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race = data.get('rev'), data.get('race')
    if rev is None:
        raise ValueError('rev is required')
    if not isinstance(race, str):
        raise ValueError('race is required')
    if not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')
    return set_name, rev, race


def _limb_info(root: Path, set_name: str, rev: object, race: str, what: str, states_of) -> tuple[dict, dict]:
    """(the set's derivation, the race's state) for a Stitch / Decimate save, under the set lock. ValueError when the race has no limb pieces."""
    info = catalog.derive_one(root, set_name)
    if not info:
        raise catalog.NotFound(f'Unknown set {set_name}')
    _check_writable(info, rev)
    if race not in info['races']:
        raise ValueError(f'{race} is not a live race of {set_name}')
    if not info['locked']:
        raise ValueError(f'{set_name} is not approved in 3D yet')
    state = states_of(info).get(race)
    if not state:
        raise ValueError(f'{race} has no approved unit with limb pieces in {set_name} ({what} is for an armour set\'s gloves / boots and an '
                         'outfit\'s shoes)')
    return info, state


def _ensure_bake(root: Path, fresh: dict | None, key: str) -> str | None:
    """Make sure the bake a unit's saved Decimate choice asks for is on its way (decimate_lane): 'current' | 'queued' | 'building' | 'failed' |
    'waiting' (the build its limb pieces come from is not published yet: the reconcile step asks for the bake then) | None (no choice)."""
    rec = (((fresh or {}).get('limb_parts') or {}).get(key) or {}).get('decimate')
    if not rec:
        return None
    if rec['status'] == 'published':
        return 'current'
    if rec['status'] in ('waiting', 'no_limbs'):
        return 'waiting'
    return decimate_lane.request(root, Path(rec['module']), rec['race'], rec['source_build_id'], rec['bare_build_id'], rec['choice'], rec['method'],
                                 retry=True)


def set_stitch(root: Path, data: object) -> dict:
    """POST /api/v2/stitch {id: "set:S" (or set: "S"), race, method: "weld" | "strip" | "socket" | "garment", rev}: save the Stitch method
    of the LIMB PIECES of one race (user 2026-12-11; default weld = Current; pipeline_v2.json `stitch`): an armour set's gloves / boots (its
    `right_gauntlet_boot` unit), an outfit's shoes (its `outfit` unit). Needs the 3D approval.
    Nothing is built for the choice: the pieces of every method are in the unit's STITCH PACK (tools/layers/build.py --stitch-pack, pointer
    `layers/current_<lod>__stitch.json` beside the unit's normal build), which the app builds by itself for every approved unit with limb
    pieces (a low-priority `layers` task after the unit's own build is published), so the menu switches at once; the unit's own pieces stay
    shown while the pack is not published. Only a pack that is missing or failed is (re)queued here, as an explicit request. `weld` shows
    the unit's own pieces again. The same value writes nothing (the rev stays). A saved Decimate choice is baked again from the new pieces
    by itself. Not locked by the Aligned approval: the stage stays and a Completed set shows "stitch changed since approval".
    Returns {ok, rev, stitch (the saved map), build (the pack: current | queued | retried | running | waiting | None for weld or a unit
    without limb pieces), bake (the Decimate bake, `_ensure_bake`), stage, state (catalog.stitch_state), decimate (catalog.decimate_state)}."""
    set_name, rev, race = _limb_request(root, data, 'Stitch')
    method = data.get('method')
    if method not in ('weld',) + builds.STITCH_METHODS:
        raise ValueError('method must be weld, ' + ', '.join(builds.STITCH_METHODS))
    build = bake = None
    with decisions.set_lock(root, set_name):
        info, state = _limb_info(root, set_name, rev, race, 'Stitch', catalog.stitch_of_set)
        dec = info['decisions']
        frozen = catalog.stitch_frozen(dec, race)
        key = state['unit']
        pack = ((info.get('limb_parts') or {}).get(key) or {}).get('pack')
        implicit = (frozen['method'] if isinstance(frozen, dict) else 'weld') if dec.get('aligned_approval') else (catalog.STITCH_DEFAULT if (pack and builds.packs_on()) else 'weld')
        result = decisions.set_stitch(root, set_name, rev, race, None if method == implicit else method)
        if method != 'weld' and pack:
            unit = next(u for u in _live_units(info) if _unit_key(u) == key)
            approved = info['decisions']['lod_approval']['units'][key]
            if pack['status'] in builds.BUILT:
                build = 'current'
            elif not unit.get('source_changed') and not unit.get('needs_review') and unit['status'] == 'reduced':
                build = _ensure_layers(root, set_name, unit, approved, True, decisions.approval_gen(info['decisions']['lod_approval']), explicit=True,
                                       variant=builds.PACK)
        catalog.invalidate()
        fresh = catalog.derive_one(root, set_name)
        bake = _ensure_bake(root, fresh, key)
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    return {'ok': True, 'rev': result['rev'], 'stitch': result['stitch'], 'build': build, 'bake': bake, 'stage': fresh['stage'] if fresh else None,
            'state': catalog.stitch_of_set(fresh).get(race) if fresh else None, 'decimate': catalog.decimate_of_set(fresh).get(race) if fresh else None}


def set_decimate(root: Path, data: object) -> dict:
    """POST /api/v2/decimate {id: "set:S" (or set: "S"), race, ratio (0.2 .. 1; 1 = off), distance_mm (0 .. 1000 | null = the whole piece),
    skin_only, rev}: the Aligned modal's **Bake** (user 2026-12-11): save the Decimate settings of the LIMB PIECES of one race
    (pipeline_v2.json `decimate` = {race: {ratio, distance_mm, skin_only}}; ratio 1 removes the entry) AND bake them: the limb GLBs of the
    build the race's pieces come from (its unit's stitch pack when a Stitch method is chosen, else the build shown) are decimated by the code the modal previews with
    (tools/preview/web/decimate.js, run in node by decimate_lane.py: one at a time, NOT the layer-build queue) into a build folder of its
    own beside it (`<source tag>__d-<fp12>`). A bake of the same source, settings and code is reused, so going back to settings that were
    baked is instant; the un-decimated pieces stay shown until the bake is published. Needs the 3D approval. Not locked by the Aligned
    approval: the stage stays and a Completed set shows "decimate changed since approval".
    Returns {ok, rev, decimate (the saved map), bake (current | queued | building | failed | waiting | None for off), stage, state
    (catalog.decimate_state)}."""
    set_name, rev, race = _limb_request(root, data, 'Decimate')
    choice = _decimate_choice(data)                             # (ValueError: a 400)
    with decisions.set_lock(root, set_name):
        _info, state = _limb_info(root, set_name, rev, race, 'Decimate', catalog.decimate_of_set)
        result = decisions.set_decimate(root, set_name, rev, race, choice)
        catalog.invalidate()
        fresh = catalog.derive_one(root, set_name)
        bake = _ensure_bake(root, fresh, state['unit']) if choice else None
    catalog.invalidate()
    fresh = catalog.derive_one(root, set_name)
    return {'ok': True, 'rev': result['rev'], 'decimate': result['decimate'], 'bake': bake, 'stage': fresh['stage'] if fresh else None,
            'state': catalog.decimate_of_set(fresh).get(race) if fresh else None}


def set_hand_fit(root: Path, data: object) -> dict:
    """POST /api/v2/hand_fit {id: "set:S" (or set: "S"), race, on, rev}: save the Fit glove hands checkbox of one race of an ARMOUR set (user
    2026-12-01): `on` true | false. Needs the 3D approval and a set with a `right_gauntlet_boot` module; `on: true` needs the race's published gauntlet
    build to carry the hand-fitted glove pair (a build from before the feature, or one whose fit was skipped, has not: 400, rebuild it). The same
    value writes nothing (the rev stays); a different one bumps the rev. Like the Shoes choice it is not locked by the Aligned approval: the stage
    stays and a Completed set shows "glove hand fit changed since approval" until it is approved again."""
    return _set_fit(root, data, 'hand_fit')


def set_foot_fit(root: Path, data: object) -> dict:
    """POST /api/v2/foot_fit {id: "set:S" (or set: "S"), race, on, rev}: the same for the Fit boot feet checkbox (key `foot_fit`, the boot pair
    `lower_leg_footfit.r/.l`). Only a race whose game body has legs has the choice (the gnome: 400); "boot foot fit changed since approval" is the
    Completed badge."""
    return _set_fit(root, data, 'foot_fit')


def _set_fit(root: Path, data: object, key: str) -> dict:
    """The body of `set_hand_fit` / `set_foot_fit` (`key` = 'hand_fit' | 'foot_fit')."""
    w = FIT_WORDS[key]
    states = catalog.hand_fit_of_set if key == 'hand_fit' else catalog.foot_fit_of_set
    save = decisions.set_hand_fit if key == 'hand_fit' else decisions.set_foot_fit
    if not isinstance(data, dict):
        raise ValueError('a JSON object is required')
    raw_id = data.get('id') if isinstance(data.get('id'), str) else (f'set:{data["set"]}' if isinstance(data.get('set'), str) else None)
    if not raw_id or not raw_id.startswith('set:'):
        raise ValueError('id (set:<name>) or set is required')
    set_name = serve.safe_name(raw_id.removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev, race, on = data.get('rev'), data.get('race'), data.get('on')
    if rev is None:
        raise ValueError('rev is required')
    if not isinstance(race, str):
        raise ValueError('race is required')
    if not isinstance(on, bool):
        raise ValueError('on must be true or false')
    _ensure_set_exists(root, set_name)
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['kind'] != 'armour' or 'right_gauntlet_boot' not in info['modules']:
            raise ValueError(f'{set_name} has no {w["has"]} (only an armour set with a right_gauntlet_boot module has the {w["control"]} choice)')
        if race not in info['races']:
            raise ValueError(f'{race} is not a live race of {set_name}')
        if not info['locked']:
            raise ValueError(f'{set_name} is not approved in 3D yet')
        state = states(info).get(race)
        if not state:
            raise ValueError(f'{race} has no gauntlet build in {set_name}' + (' with legs' if key == 'foot_fit' else ''))
        if on and not state['available']:
            raise ValueError(f'{race}: the published gauntlet build has no {w["pieces"]} ({state["reason"] or "rebuild it"}); rebuild the set first')
        result = save(root, set_name, rev, race, on)
        updated = dict(info, decisions=result)
    catalog.invalidate_sets(root, [set_name])
    return {'ok': True, 'rev': result['rev'], key: result[key], 'stage': info['stage'],
            'state': states(updated).get(race)}


# run_now: the monster lane (phase 5); label_review: queue the label review of a set (label_review_lane.enqueue); colour_lod: queue the colour
# LODs of some units (colour_lod_lane.enqueue); clean_hems / clean_hems_undo: the 3D dialog's Clean hems and its Undo (clean_hems.py, synchronous);
# yellow_edges: set-wide apply of the 3D view's Yellow edges slider (yellow_edges.py, synchronous)
QUEUE_OPS = ('retry', 'cancel', 'kill_retry', 'rebuild_stale', 'run_now', 'label_review', 'colour_lod', 'clean_hems', 'clean_hems_undo', 'yellow_edges', 'aligned_judge', 'aligned_judge_all')
VIEW_OPS = ('convert_with_views', 'view_exclude', 'view_regenerate')      # the Approved modal's view choices (user request 2026-11-28)
PIPELINE_OPS = ('service', 'mode', 'settings', 'check_tripo', 'release', 'release_views_only', 'regenerate_failed', 'regenerate_held',
                'view_retry', 'convert_reset', 'accept_drift',
                'colab_stop_instances') + VIEW_OPS     # phase 4 (H); colab_stop_instances: the Colab backend's "Stop Colab instances" (colab_status.StopInstances)
SHA256 = re.compile(r'[0-9a-f]{64}')
DRIFT = ' colour DRIFT'
MAX_DRIFT_IMAGES = 32
MODE_VALUES = {'auto': 'views-run', 'pause-conversions': 'pause-conversions', 'monsters-only': 'monsters-only', 'pause': 'pause', 'run': 'run',
               'views-run': 'views-run', 'pause_conversions': 'pause-conversions', 'monsters_only': 'monsters-only', 'pause_all': 'pause', 'run_now': 'run'}
TASK_NAME = re.compile(r'[a-z]+(?:--[A-Za-z0-9_-]+){1,4}')
JOB_NAME = re.compile(r'[a-z0-9][a-z0-9_]*--[0-9a-f]{6,32}')


class ServicesOff(guard.Conflict):
    """The `service` op on a server started without --manage-services (HTTP 409)."""
    code = 'services_off'


def _log_op(root: Path, op: str, detail: str) -> None:
    """Every Queue-tab operation is an event of the queue's event log (best effort)."""
    try:
        taskqueue.for_root(root).event('op', f'{op}: {detail}'[:500])
    except Exception:  # noqa: BLE001
        pass


def _batch(root: Path) -> Path:
    return Path(root) / '.codex_jobs' / '_batch'


def view_retry(root: Path, name: object) -> dict:
    """op view_retry: a FAILED view-runner task goes back to `pending` with attempts 0, its `jobs` kept (the runner's own resume path: it gives
    the next job a fresh number and a resume note for the outputs already there). Anything but a failed task is refused."""
    if not isinstance(name, str) or not TASK_NAME.fullmatch(name):
        raise ValueError('name must be a view-runner task name')
    if not (_batch(root) / 'tasks' / f'{name}.json').is_file():
        raise catalog.NotFound(f'Unknown task {name}')
    path = _batch(root) / 'status' / f'{name}.json'
    try:
        status = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        raise ValueError(f'{name} is pending; only a failed task can be retried') from None
    except (OSError, ValueError) as exc:
        raise ValueError(f'the status file of {name} cannot be read: {exc}') from None
    if not isinstance(status, dict) or status.get('state') != 'failed':
        raise ValueError(f'{name} is {status.get("state") if isinstance(status, dict) else "unreadable"}; only a failed task can be retried')
    before = status.get('attempts')
    status.update(state='pending', attempts=0)
    guard.write_atomic(path, (json.dumps(status, indent=2) + '\n').encode('utf-8'))
    return {'ok': True, 'name': name, 'state': 'pending', 'attempts_before': before, 'jobs': len(status.get('jobs') or [])}


def convert_reset(root: Path, job: object) -> dict:
    """op convert_reset: delete `convert_locks/<job>.fails` (the convert worker skips a job once it failed MAX_TRIES times)."""
    if not isinstance(job, str) or not JOB_NAME.fullmatch(job):
        raise ValueError('job must be a job folder name <set>--<id>')
    path = _batch(root) / 'convert_locks' / f'{job}.fails'
    try:
        count = path.read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        raise catalog.NotFound(f'{job} has no failure count') from None
    path.unlink(missing_ok=True)
    return {'ok': True, 'job': job, 'count_before': int(count) if count.isdigit() else count}


# ------------------------------------------------------------------------------- view choices (Approved modal, user request 2026-11-28)
# The USER decides per module: convert with the views that exist (three, or front + back), take one view out ("Don't use"), or have one
# generated again ("Regenerate"). Rules = progress.view_choices (the same function draws the buttons). Mechanism, existing ones only:
# * the module's views task is WITHDRAWN the view runner's own way (tools/view_batch.py: a task without its descriptor is never launched):
#   its descriptor moves to `.codex_jobs/_batch/tasks_withdrawn/`, its status file stays (jobs history kept) and becomes `cancelled` with the
#   reason `task withdrawn: user chose ...`;
# * `views_omitted.json` (tools/tripo_pipeline/views_omitted.py, unchanged rules) names the missing views;
# * a stand-in task `views--<job prefix>--<race>--<module>-chosen<N>v` takes the withdrawn one's place: its outputs are exactly the views
#   that are used, its status is written `done` BEFORE its descriptor (the runner never sees it pending) and carries the framing record
#   (`checks`, tools/check_framing.py, what view_batch.complete records). To the supervisor's gate 2 the module is then an ordinary finished
#   module with a marker: no "views task failed" hold, the usual image / framing / colour checks, `workflow.py ready`, and the conversion
#   follows by itself. Nothing here starts a conversion or an image job.
# * Regenerate sets the view's PNG aside and puts the module's task back to `pending` (attempts 0): the runner's resume path generates only
#   the outputs that are missing and keeps the other views as references; the supervisor re-evaluates the job when the task is done again.
# A PNG that is taken out is never deleted: it moves to `<race>/.concept_notes/<module>_<view>.<excluded|regenerated>-<stamp>.png`.

TASKS_WITHDRAWN = 'tasks_withdrawn'
CHOSEN_BY = 'user (Approved tab)'
BODY_RED_NOTE = 'POSE: body_red shifted'   # = tools/pipeline_supervisor.py BODY_RED_NOTE: no hold on right_gauntlet_boot (one-sided module)
LAUNCH_SETTLE = 3.0            # seconds a `launching` task is given to become `running` or `cancelled` (the runner's launch reservation)
FRAMING_TIMEOUT = 300


class ViewsRefused(guard.Conflict):
    """A view choice the module's current state does not allow (HTTP 409 code `views`; the message is the reason)."""
    code = 'views'


def _chosen_reason(count: int) -> str:
    return f'user chose to convert with {count} views (Approved tab)'


def _framing_flags(base: Path, image: Path) -> list[str]:
    """The framing flags of one view against its base, as tools/view_batch.py `complete` records them (the `- ...` lines of
    tools/check_framing.py; [] = clean). A check that could not run is a flag of its own, so the supervisor holds instead of passing."""
    script = HERE.parents[1] / 'check_framing.py'
    try:
        run = subprocess.run([sys.executable, '-X', 'utf8', str(script), str(base), str(image)], capture_output=True, text=True,
                             encoding='utf-8', errors='replace', timeout=FRAMING_TIMEOUT, cwd=script.parents[1])
    except (OSError, subprocess.SubprocessError) as exc:
        return [f'- check_framing could not run ({type(exc).__name__}: {exc})']
    if run.returncode == 0:
        return []
    flags = [line.strip() for line in run.stdout.splitlines() if line.strip().startswith('-')]
    return flags or [f'- check_framing failed (exit {run.returncode}): ' + ' '.join((run.stderr or '').strip().splitlines()[-1:])[:200]]


def _task_status(root: Path, name: str) -> dict:
    try:
        raw = json.loads((_batch(root) / 'status' / f'{name}.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    guard.write_atomic(path, (json.dumps(data, indent=2) + '\n').encode('utf-8'))


def _module_tasks(root: Path, job_name: str, race: str, module: str) -> list[tuple[str, dict]]:
    """[(name, descriptor)] of the LIVE views tasks of one module of one job, oldest first, read fresh from `.codex_jobs/_batch/tasks/`: a
    task whose outputs lie in that module folder, or one without outputs that carries the job's prefix (progress.Facts.view_task)."""
    import progress
    folder = _batch(root) / 'tasks'
    prefix = job_name.split('--')[0]
    found = []
    try:
        names = sorted(p.name[:-5] for p in folder.iterdir() if p.name.startswith('views--') and p.name.endswith('.json'))
    except OSError:
        names = []
    for name in names:
        entry = progress.parse_name(name)
        if entry['race'] != race or entry['module'] != module:
            continue
        try:
            raw = json.loads((folder / f'{name}.json').read_text(encoding='utf-8-sig'))
            mtime = (folder / f'{name}.json').stat().st_mtime_ns
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        outputs = [str(o).replace('\\', '/') for o in raw.get('outputs') or [] if isinstance(o, str)]
        if any(f'/{job_name}/{race}/{module}/' in o for o in outputs) or (not outputs and entry['prefix'] == prefix):
            found.append((mtime, name, raw))
    return [(name, raw) for _mtime, name, raw in sorted(found, key=lambda item: (item[0], item[1]))]


def _task_views(raw: dict) -> list[str]:
    import progress
    stems = {Path(str(o).replace('\\', '/')).stem for o in raw.get('outputs') or [] if isinstance(o, str)}
    return [v for v in progress.VIEWS if v in stems]


def _view_unit(root: Path, data: dict) -> dict:
    """The module a view op names, with fresh facts (call under the set's lock): validates the request, refuses a trashed / recovering set,
    a set that is not in the Approved stage and a unit without a job. Returns {set, race, module, job, module_dir, notes, present, tasks,
    task (newest live one: (name, descriptor) | None), state, omitted, choices}."""
    import progress
    set_name, race, module = data.get('set'), data.get('race'), data.get('module')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set must be a set id')
    if not isinstance(race, str) or not NAME.fullmatch(race) or not isinstance(module, str) or module not in serve.MODULES:
        raise ValueError('race and module must name a unit of the set')
    set_trash.refuse_trashed(root, set_name, 'changing its views')
    guard.check_recovering(root, set_name)
    info = catalog.derive_one(root, set_name)
    if not info:
        raise catalog.NotFound(f'Unknown set {set_name}')
    unit = next((u for u in info['units'] if u['race'] == race and u['module'] == module), None)
    if unit is None:
        raise catalog.NotFound(f'{set_name} has no unit {race}/{module}')
    if info['stage'] != 'approved':
        raise ViewsRefused(f'{set_name} is in the {info["stage"]} stage; views can only be chosen while it is in Approved')
    job = next((j for j in info['jobs'] if j['id'] == unit['job']), None) if unit['job'] else None
    if job is None or unit['status'] in ('reduced', 'pin_missing', 'dropped', 'missing'):
        raise ViewsRefused(f'{race}/{module} of {set_name} is {unit["status"]}: there are no views to choose')
    if job['stage'] not in progress.VIEW_STAGES:
        raise ViewsRefused(f'{race}/{module} is past the views stage (its job is in {job["stage"]}/): its views cannot change any more')
    module_dir = root / job['stage'] / job['name'] / race / module
    if not module_dir.is_dir():
        raise ViewsRefused(f'{job["stage"]}/{job["name"]}/{race}/{module} does not exist (the job moved on); nothing was changed')
    present = [v for v in progress.VIEWS if (module_dir / f'{v}.png').is_file()]
    tasks = _module_tasks(root, job['name'], race, module)
    states = {name: _task_status(root, name).get('state') or 'pending' for name, _raw in tasks}
    task = tasks[-1] if tasks else None
    busy = next((s for s in states.values() if s in progress.TASK_BUSY), None)
    omitted, marker_error = progress.marker_omitted(module_dir)
    queue_views = _task_views(task[1]) if task and task[1].get('prompt') else []
    choices = progress.view_choices(job['stage'], present, busy or (states[task[0]] if task else None), bool(task), queue_views, omitted,
                                    progress.submission_reason(root, job.get('model_set'), job.get('id'), race, module))
    return {'set': set_name, 'race': race, 'module': module, 'job': job, 'module_dir': module_dir, 'notes': module_dir.parent / '.concept_notes',
            'present': present, 'tasks': tasks, 'task': task, 'states': states, 'omitted': omitted, 'marker_error': marker_error,
            'choices': choices}


def _stamp() -> str:
    return datetime.now().strftime('%Y%m%dT%H%M%S')


def _set_view_aside(ctx: dict, view: str, word: str) -> Path:
    """Move `<view>.png` out of the module folder into the race's `.concept_notes/` (kept, versioned by time; never read as a view)."""
    src = ctx['module_dir'] / f'{view}.png'
    ctx['notes'].mkdir(parents=True, exist_ok=True)
    stamp, n = _stamp(), 1
    dst = ctx['notes'] / f'{ctx["module"]}_{view}.{word}-{stamp}.png'
    while dst.exists():
        n += 1
        dst = ctx['notes'] / f'{ctx["module"]}_{view}.{word}-{stamp}-{n}.png'
    guard.replace_retry(src, dst)
    return dst


def _park_tasks(root: Path, names: list[str]) -> dict[str, Path]:
    """Withdraw live task descriptors (tasks/ -> tasks_withdrawn/; an earlier parked one of the same name is kept under a time stamp)."""
    parked = {}
    for name in names:
        src = _batch(root) / 'tasks' / f'{name}.json'
        dst = _batch(root) / TASKS_WITHDRAWN / f'{name}.json'
        if not src.is_file():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            guard.replace_retry(dst, dst.with_name(f'{name}.{_stamp()}-{uuid.uuid4().hex[:6]}.json'))
        guard.replace_retry(src, dst)
        parked[name] = dst
    return parked


def _unpark_tasks(root: Path, parked: dict[str, Path], before: dict[str, dict]) -> None:
    """Put withdrawn descriptors back (a refusal or a failure). A task the runner cancelled only because its descriptor was away for that
    moment gets the status it had before (set_trash._revive's rule)."""
    for name, path in parked.items():
        target = _batch(root) / 'tasks' / f'{name}.json'
        if path.is_file() and not target.exists():
            status = _task_status(root, name)
            if status.get('state') == 'cancelled' and str(status.get('reason') or '') == set_trash.WITHDRAWN \
                    and (before.get(name) or {}).get('state') != 'cancelled':
                status['state'] = (before.get(name) or {}).get('state') or 'pending'
                status.pop('reason', None)
                _write_json(_batch(root) / 'status' / f'{name}.json', status)
            guard.replace_retry(path, target)


def _settled_busy(root: Path, names: list[str]) -> str | None:
    """After the descriptors were withdrawn: the name of a task whose Codex job is (or may be) in flight. A `launching` reservation is given
    LAUNCH_SETTLE seconds: the runner re-reads the descriptor right before its spawn, so it ends `cancelled` (withdrawn in time) or `running`."""
    import progress
    deadline = time.monotonic() + LAUNCH_SETTLE
    while True:
        states = {name: _task_status(root, name).get('state') for name in names}
        if any(state == 'running' for state in states.values()):
            return next(name for name, state in states.items() if state == 'running')
        launching = [name for name, state in states.items() if state in progress.TASK_BUSY]
        if not launching:
            return None
        if time.monotonic() >= deadline:
            return launching[0]
        time.sleep(0.2)


def _stand_in_name(root: Path, prefix: str, race: str, module: str, count: int) -> str:
    base = f'views--{prefix}--{race}--{module}-chosen{count}v'
    name, n = base, 1
    while any((_batch(root) / sub / f'{name}.json').exists() for sub in ('tasks', 'status', TASKS_WITHDRAWN)):
        n += 1
        name = f'{base}-{n}'
    return name


def _settle_views(root: Path, ctx: dict, omitted: list[str], aside: str | None = None) -> dict:
    """Make the module a finished module of exactly the views that are used (see the section comment): withdraw its views task(s), set
    `aside` (a view the user takes out) aside, write views_omitted.json and the `done` stand-in task with the framing record. Idempotent: a
    module that is already settled this way is left alone. A failure before the marker is written puts everything back."""
    import progress
    import views_omitted
    job, race, module, module_dir = ctx['job'], ctx['race'], ctx['module'], ctx['module_dir']
    views = [v for v in ctx['present'] if v != aside]
    reason = _chosen_reason(len(views))
    tasks = ctx['tasks']
    if aside is None and sorted(ctx['omitted']) == sorted(omitted) and len(tasks) == 1 and tasks[0][1].get('chosen_views') \
            and _task_views(tasks[0][1]) == views and ctx['states'][tasks[0][0]] == 'done':
        return {'already': True, 'task': tasks[0][0], 'views': views, 'omitted': omitted, 'withdrawn': [], 'set_aside': None, 'flags': {}}
    names = [name for name, _raw in tasks]
    before = {name: _task_status(root, name) for name in names}
    parked = _park_tasks(root, names)
    moved = None
    try:
        busy = _settled_busy(root, names)
        if busy:
            raise guard.Busy(f'{busy}: {progress.BUSY_REASON}')
        if aside:
            moved = _set_view_aside(ctx, aside, 'excluded')
        frozen = root / job['stage'] / job['name'] / '.base_views' / race
        base_of = {v: (frozen / f'{v}.png' if (frozen / f'{v}.png').is_file() else root / 'base_views' / race / f'{v}.png') for v in views}
        flags = {f'{v}.png': _framing_flags(base_of[v], module_dir / f'{v}.png') for v in views}
        marker = {'omitted': omitted, 'reason': reason, 'date': datetime.now().strftime('%Y-%m-%d'), 'chosen_by': CHOSEN_BY, 'views': views}
        views_omitted.parse(marker, module_dir)                  # the unchanged rules decide; raises before anything is written
        if not module_dir.is_dir():
            raise ViewsRefused(f'{module_dir.name}: the job moved on while its views were being chosen; nothing was changed')
        _write_json(module_dir / views_omitted.MARKER, marker)
    except BaseException:
        if moved is not None and moved.is_file() and not (module_dir / f'{aside}.png').exists():
            guard.replace_retry(moved, module_dir / f'{aside}.png')
        _unpark_tasks(root, parked, before)
        raise
    # from here on the marker stands: the steps below are repeated by calling the op again (it finds no live task and writes the stand-in)
    source = tasks[-1][1] if tasks else {}
    old = {Path(str(o).replace('\\', '/')).stem: str(o) for o in source.get('outputs') or [] if isinstance(o, str)}
    outputs = [old.get(v) or (module_dir / f'{v}.png').as_posix() for v in views]
    name = _stand_in_name(root, job['name'].split('--')[0], race, module, len(views))
    note = (f'USER NOTE ({datetime.now():%Y-%m-%d}, Approved tab): this module is converted from {len(views)} views ({", ".join(views)}). Do NOT '
            f'generate {" or ".join(f"{v}.png" for v in omitted)}: views_omitted.json in the module dir lists '
            f'{"it" if len(omitted) == 1 else "them"}; leave that file as it is. The module dir must end with exactly these PNGs: '
            f'{", ".join(f"{v}.png" for v in views)}.\n\n')
    task = {'name': name, 'priority': source.get('priority', 2), 'prompt': note + source['prompt'] if source.get('prompt') else '',
            'refs': list(source.get('refs') or []), 'outputs': outputs,
            'checks': [[base_of[v].as_posix(), out] for v, out in zip(views, outputs)], 'max_attempts': source.get('max_attempts', 3),
            'chosen_views': {'views': views, 'omitted': omitted, 'reason': reason, 'date': guard.now(), 'replaces': names}}
    _write_json(_batch(root) / 'status' / f'{name}.json', {'state': 'done', 'attempts': 0, 'jobs': [], 'checks': flags, 'note': reason})
    _write_json(_batch(root) / 'tasks' / f'{name}.json', task)
    for old_name in parked:
        status = _task_status(root, old_name)
        if status.get('state') != 'cancelled' or 'state_before' not in status:
            status['state_before'] = status.get('state') or 'pending'
        status.update(state='cancelled', reason=f'{set_trash.WITHDRAWN}: {reason}', replaced_by=name)
        status.setdefault('attempts', 0)
        status.setdefault('jobs', [])
        _write_json(_batch(root) / 'status' / f'{old_name}.json', status)
    return {'already': False, 'task': name, 'views': views, 'omitted': omitted, 'withdrawn': sorted(parked),
            'set_aside': moved.relative_to(root).as_posix() if moved else None,
            # the flags gate 2 will hold on (pipeline_supervisor.real_flags; the front is not gated on its framing record)
            'flags': {k: held for k, v in flags.items() if k != 'front.png'
                      and (held := [f for f in v if not (module == 'right_gauntlet_boot' and BODY_RED_NOTE in f)])}}


def _views_result(root: Path, ctx: dict, done: dict) -> dict:
    job = ctx['job']
    result = {'ok': True, 'set': ctx['set'], 'race': ctx['race'], 'module': ctx['module'], 'job': job['name'], 'views': done['views'],
              'omitted': done['omitted'], 'already': done['already'], 'task': done['task'], 'withdrawn': done['withdrawn'],
              'set_aside': done['set_aside'], 'marker': f'{job["stage"]}/{job["name"]}/{ctx["race"]}/{ctx["module"]}/views_omitted.json',
              'flags': done['flags']}
    if done['flags']:
        result['warning'] = ('the framing check flags ' + ', '.join(sorted(done['flags'])) + ': the supervisor will hold the job on it '
                             '(Regenerate or Don\'t use that view)')
    return result


def convert_with_views(root: Path, data: dict) -> dict:
    """op convert_with_views {set, race, module}: the USER converts a module with the views it has (three: one non-front view missing; two:
    front + back) instead of waiting for a view that keeps failing. See the section comment for what is written. Refused (409 `views` with
    the reason, nothing changed) unless the set is in Approved, the unit's job is in processing_views/, the views that exist are a
    supported set and no Codex job of the module is starting or running. Safe to repeat."""
    import progress
    set_name = data.get('set')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set must be a set id')
    with decisions.set_lock(root, set_name):
        ctx = _view_unit(root, data)
        choices = ctx['choices']
        if choices['convert_with_blocked']:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]}: {choices["convert_with_blocked"]}')
        if ctx['marker_error']:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]}: {ctx["marker_error"]}')
        if len(ctx['present']) == len(progress.VIEWS):
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]} has all four views: there is nothing to choose')
        if choices['views_blocked']:                             # staged, converting or a Codex job in flight (also when already chosen)
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]}: {choices["views_blocked"]}')
        omitted, why = progress.omission_for(ctx['present'])
        if omitted is None:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]}: {why}')
        done = _settle_views(root, ctx, omitted)
    serve.log_action(root, 'convert_with_views', f'{set_name} {ctx["race"]}/{ctx["module"]}', _views_result(root, ctx, done)['marker'],
                     f'ok; {len(done["views"])} views, omitted {", ".join(done["omitted"])}' + ('; already chosen' if done['already'] else ''))
    return _views_result(root, ctx, done)


def view_exclude(root: Path, data: dict) -> dict:
    """op view_exclude {set, race, module, view}: "Don't use" on one non-front view. Its PNG is set aside (kept in `.concept_notes/`), then
    the module is settled exactly like convert_with_views with the views that remain. Refused when what remains is not a supported set (e.g.
    excluding back while a three-quarter view is missing), on front, while a Codex job of the module runs, or once the job is staged."""
    import progress
    set_name, view = data.get('set'), data.get('view')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set must be a set id')
    if view not in progress.VIEWS:
        raise ValueError('view must be one of ' + ', '.join(progress.VIEWS))
    with decisions.set_lock(root, set_name):
        ctx = _view_unit(root, data)
        entry = ctx['choices']['view_actions'].get(view)
        if entry is None:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]} has no {view}.png: there is nothing to take out')
        if entry['exclude'] is None:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]} {view}: {entry["exclude_blocked"]}')
        if ctx['marker_error']:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]}: {ctx["marker_error"]}')
        done = _settle_views(root, ctx, entry['exclude']['omitted'], aside=view)
    result = _views_result(root, ctx, done) | {'view': view}
    serve.log_action(root, 'view_exclude', f'{set_name} {ctx["race"]}/{ctx["module"]} {view}', done['set_aside'],
                     f'ok; converts with {", ".join(done["views"])}')
    return result


def view_regenerate(root: Path, data: dict) -> dict:
    """op view_regenerate {set, race, module, view}: the USER wants one view generated again. Its PNG is set aside (kept in
    `.concept_notes/`) and the module's views task goes back to `pending` with attempts 0 (jobs kept): the view runner's resume path starts
    an ordinary Codex image job for the outputs that are missing only and keeps the other views as references. The supervisor clears the
    job's hold while the task is not done and evaluates the job again (framing, colours) when the new image is there. Refused while a Codex
    job of the module is starting or running, without a views task that generates the view, or once the job is staged / converting."""
    import progress
    set_name, view = data.get('set'), data.get('view')
    if not isinstance(set_name, str) or not NAME.fullmatch(set_name):
        raise ValueError('set must be a set id')
    if view not in progress.VIEWS:
        raise ValueError('view must be one of ' + ', '.join(progress.VIEWS))
    with decisions.set_lock(root, set_name):
        ctx = _view_unit(root, data)
        entry = ctx['choices']['view_actions'].get(view)
        if entry is None:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]} has no {view}.png to generate again')
        if not entry['regenerate']:
            raise ViewsRefused(f'{ctx["race"]}/{ctx["module"]} {view}: {entry["regenerate_blocked"]}')
        name, raw = ctx['task']
        path = _batch(root) / 'status' / f'{name}.json'
        moved = _set_view_aside(ctx, view, 'regenerated')
        try:
            status = _task_status(root, name)
            if status.get('state') in progress.TASK_BUSY:        # the runner reserved a launch since the check above
                raise guard.Busy(f'{name}: {progress.BUSY_REASON}')
            state_before = status.get('state') or 'pending'
            for key in ('error', 'reason', 'job', 'started'):
                status.pop(key, None)
            status.update(state='pending', attempts=0)
            status.setdefault('jobs', [])
            _write_json(path, status)
        except BaseException:
            if moved.is_file() and not (ctx['module_dir'] / f'{view}.png').exists():
                guard.replace_retry(moved, ctx['module_dir'] / f'{view}.png')
            raise
        missing = [v for v in _task_views(raw) if not (ctx['module_dir'] / f'{v}.png').is_file()]
    aside = moved.relative_to(root).as_posix()
    serve.log_action(root, 'view_regenerate', f'{set_name} {ctx["race"]}/{ctx["module"]} {view}', aside, f'ok; {name} pending')
    return {'ok': True, 'set': set_name, 'race': ctx['race'], 'module': ctx['module'], 'job': ctx['job']['name'], 'view': view, 'task': name,
            'state': 'pending', 'state_before': state_before, 'set_aside': aside, 'missing': missing}


def release_set(root: Path, set_id: object) -> dict:
    """op release: `convert_list.add_sets` for a set the worker ignores (held: not in the convert list). The set id (the approval grammar,
    serve.NAME) must EXACTLY be the set of a staged job (catalog.job_set of its folder name: `S`, `S_<race>`, `S_gnome` all belong to `S`) or a
    catalog set; a prefix of other sets is not (`plate` never releases `plate_01`; phase 4 review F3). Only exact ids are written: the set's
    family ids plus the exact prefix of each of its staged jobs. An exclude that still matches is reported as a warning."""
    if not isinstance(set_id, str) or not NAME.fullmatch(set_id):
        raise ValueError('set must be a set id')
    set_trash.refuse_trashed(root, set_id, 'releasing it')
    races = serve._base_races(root)
    prefixes = sorted({job['set'] for job in convert_list.staged_jobs(root) if catalog.job_set(job['job'], races, root) == set_id})
    if not prefixes and set_id not in catalog.derive_all(root)['sets']:
        raise catalog.NotFound(f'Unknown set {set_id}')
    marked = set_id in convert_list.read_views_only(root)
    added = convert_list.add_sets(root, [set_id], extra=prefixes)
    result = {'ok': True, 'set': set_id} | added
    if marked:
        # "Approve (views only)": the set is listed now; the marker's own exclude lines (they were holding it back) go, then the record. The
        # excludes are reported again from the file as it is after that (the marker's lines must not read as "still excluded").
        try:
            cleared = convert_list.clear_views_only(root, set_id)
            result['views_only_cleared'] = cleared['removed']
        except Exception as exc:  # noqa: BLE001  (the set is listed; its exclude lines stay until the record is repaired)
            result['warning'] = (f'{set_id} was added, but its views-only record could not be cleared ({type(exc).__name__}: {exc}); '
                                 'its exclude lines still hold the conversion back')
            return result
        pats = convert_list.patterns(root)
        found = sorted({p for line in added['added'] + added['present'] for p in convert_list.excluded_by(line, pats)})
        result['excluded'] = {set_id: found} if found else {}
    if result['excluded']:
        result['warning'] = f'{set_id} is still excluded by {", ".join(result["excluded"][set_id])}: remove that line from convert_sets.txt by hand'
    return result


def release_views_only(root: Path, sets: object = None) -> dict:
    """op release_views_only {sets?: [set id]}: Release every views-only set whose views are complete (progress.views_only_state == 'done': every live
    unit has all its views, nothing flags them), through release_set one by one. `sets` = the ones the client listed in its confirmation: only
    those that are still views-only and complete are released (a set that finished meanwhile waits for the next click). Returns {ok, released:
    [set], skipped: {set: why}, failed: {set: error}}."""
    import progress
    if sets is not None and (not isinstance(sets, list) or not all(isinstance(x, str) and NAME.fullmatch(x) for x in sets)):
        raise ValueError('sets must be a list of set ids')
    marked = convert_list.read_views_only(root)
    wanted = sorted(marked) if sets is None else sorted(set(sets))
    catalog.invalidate()
    derived = catalog.derive_all(root)['sets']
    released, skipped, failed = [], {}, {}
    for name in wanted:
        if name not in marked:
            skipped[name] = 'not a views-only set (any more)'
            continue
        info = derived.get(name)
        if info is None:
            skipped[name] = 'not claimed yet, or in the trash'
        elif info.get('recovering') or info.get('derive_error'):
            skipped[name] = 'the set is being recovered or damaged'
        elif progress.views_only_state(info['units']) != 'done':
            skipped[name] = 'its views are not complete yet'
        else:
            try:
                release_set(root, name)
                released.append(name)
            except Exception as exc:  # noqa: BLE001  (one set's refusal never stops the others)
                failed[name] = f'{type(exc).__name__}: {exc}'
    return {'ok': True, 'released': released, 'skipped': skipped, 'failed': failed}


def _requeue_colab_reduce_if_failed(root: Path, info: dict, job: dict) -> list[str]:
    """If `reduce_location` is `colab_cpu`, requeue any live non-reduced unit on `job` whose `colab_reduce.json` is `failed`
    (pure local JSON + registry write; prevents convert_job from immediately re-failing on the same remote failure)."""
    requeued = []
    model_set, job_id = job.get('model_set'), job.get('id')
    if not model_set or not job_id:
        return requeued
    candidates = []
    for u in info['units']:
        if u['status'] in ('dropped', 'reduced', 'pin_missing') or u.get('job') != job_id:
            continue
        out_dir = root / 'models' / str(model_set) / str(job_id) / u['race'] / u['module']
        state_file = out_dir / 'colab_reduce.json'
        if not state_file.is_file():
            continue
        try:
            raw = json.loads(state_file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict) and raw.get('state') == 'failed':
            candidates.append((u, out_dir))
    if not candidates:
        return requeued
    colab_dir = str(HERE.parents[1] / 'pixal3d_colab_pipeline')
    if colab_dir not in sys.path:
        sys.path.insert(0, colab_dir)
    import reduce_backend  # noqa: PLC0415
    if reduce_backend.location(root) != 'colab_cpu':
        return requeued
    for u, out_dir in candidates:
        reduce_backend.requeue(out_dir, root)
        requeued.append(f'{job["name"]}/{u["race"]}/{u["module"]}')
    return requeued


def regenerate_failed(root: Path, sets: object = None) -> dict:
    """op regenerate_failed {sets?: [set id]}: on Approved character sets, retry every failed views/fronts task (view_retry -> pending,
    attempts 0, keeping existing views so only missing views are generated) AND reset every failed 3D conversion job whose .fails reached
    CONVERT_MAX_TRIES (requeueing failed Colab CPU reductions locally when reduce_location=colab_cpu, then deleting .fails)."""
    import progress
    if sets is not None and (not isinstance(sets, list) or not all(isinstance(x, str) and NAME.fullmatch(x) for x in sets)):
        raise ValueError('sets must be a list of set ids')
    catalog.invalidate()
    derived = catalog.derive_all(root)['sets']
    wanted = sorted(n for n, info in derived.items() if info['stage'] == 'approved') if sets is None else sorted(set(sets))
    acted_sets, tasks_retried, jobs_reset, colab_requeued = [], [], [], []
    seen_tasks: set[str] = set()
    seen_jobs: set[str] = set()
    skipped, failed = {}, {}
    for name in wanted:
        info = derived.get(name)
        if info is None:
            skipped[name] = 'not claimed yet, or in the trash'
            continue
        if info['stage'] != 'approved':
            skipped[name] = f'in {info["stage"]} stage, not Approved'
            continue
        if info.get('recovering') or info.get('decisions_error'):
            skipped[name] = 'the set is being recovered or damaged'
            continue
        live = [u for u in info['units'] if u['status'] not in ('dropped', 'reduced', 'pin_missing') and u.get('progress')]
        jobs_by_id = {j['id']: j for j in info['jobs']}
        set_tasks: list[str] = []
        set_jobs: list[dict] = []
        for u in live:
            p = u['progress']
            if p.get('views_state') == 'failed' and p.get('views_task') and p['views_task'] not in seen_tasks and p['views_task'] not in set_tasks:
                set_tasks.append(p['views_task'])
            elif p.get('fronts_state') == 'failed' and p.get('fronts_task') and p['fronts_task'] not in seen_tasks and p['fronts_task'] not in set_tasks:
                set_tasks.append(p['fronts_task'])
            if (p.get('convert_fails') or 0) >= progress.CONVERT_MAX_TRIES:
                job = jobs_by_id.get(u.get('job'))
                if job and job['name'] not in seen_jobs and all(j['name'] != job['name'] for j in set_jobs):
                    set_jobs.append(job)
        if not set_tasks and not set_jobs:
            skipped[name] = 'nothing failed to retry'
            continue
        set_acted = False
        set_errors = []
        with decisions.set_lock(root, name):
            for tname in set_tasks:
                try:
                    view_retry(root, tname)
                    seen_tasks.add(tname)
                    tasks_retried.append(tname)
                    set_acted = True
                except Exception as exc:  # noqa: BLE001
                    set_errors.append(f'{tname}: {exc}')
            for job in set_jobs:
                try:
                    colab_requeued.extend(_requeue_colab_reduce_if_failed(root, info, job))
                    convert_reset(root, job['name'])
                    seen_jobs.add(job['name'])
                    jobs_reset.append(job['name'])
                    set_acted = True
                except Exception as exc:  # noqa: BLE001
                    set_errors.append(f'{job["name"]}: {exc}')
        if set_acted:
            acted_sets.append(name)
            serve.log_action(root, 'regenerate_failed', name, '-',
                             f'ok; tasks={len(set_tasks)} jobs={len(set_jobs)}')
        if set_errors:
            failed[name] = '; '.join(set_errors)[:300]
    return {'ok': True, 'sets': acted_sets, 'tasks_retried': tasks_retried, 'jobs_reset': jobs_reset,
            'colab_requeued': colab_requeued, 'skipped': skipped, 'failed': failed}


def _regenerate_held_unit(root: Path, set_name: str, race: str, module: str, held_reason: str | None) -> dict | None:
    """Under `decisions.set_lock(root, set_name)`: set aside flagged views (or all present views if `held_reason` names no specific
    `<view>.png`) of a supervisor-held unit in `processing_views/` and reset its views task to `pending` (attempts 0). Returns None when
    nothing needs changing (e.g. already pending with no flagged views left on disk)."""
    import progress
    if progress.is_task_failed_hold(held_reason):
        return None
    ctx = _view_unit(root, {'set': set_name, 'race': race, 'module': module})
    if ctx['job']['stage'] != 'processing_views' or ctx['choices'].get('views_blocked'):
        return None
    if not ctx['task']:
        return None
    name, raw = ctx['task']
    if not raw.get('prompt'):
        return None
    status = _task_status(root, name)
    cur_state = status.get('state') or 'pending'
    if cur_state in progress.TASK_BUSY:
        raise guard.Busy(f'{name}: {progress.BUSY_REASON}')
    named = progress.held_named_views(held_reason)
    targets = named if named else list(progress.VIEWS)
    to_aside = [v for v in targets if v in ctx['present'] and (ctx['choices']['view_actions'].get(v) or {}).get('regenerate')]
    missing = [v for v in targets if v not in ctx['present']]
    needs_reset = bool(to_aside or (missing and cur_state != 'pending'))
    if not to_aside and not needs_reset:
        return None
    moved: list[tuple[str, Path]] = []
    path = _batch(root) / 'status' / f'{name}.json'
    try:
        for view in to_aside:
            moved.append((view, _set_view_aside(ctx, view, 'regenerated')))
        fresh = _task_status(root, name)
        if fresh.get('state') in progress.TASK_BUSY:
            raise guard.Busy(f'{name}: {progress.BUSY_REASON}')
        for key in ('error', 'reason', 'job', 'started'):
            fresh.pop(key, None)
        fresh.update(state='pending', attempts=0)
        fresh.setdefault('jobs', [])
        _write_json(path, fresh)
    except BaseException:
        for view, dst in reversed(moved):
            src = ctx['module_dir'] / f'{view}.png'
            if dst.is_file() and not src.exists():
                guard.replace_retry(dst, src)
        raise
    aside_rels = [dst.relative_to(root).as_posix() for _v, dst in moved]
    serve.log_action(root, 'regenerate_held', f'{set_name} {race}/{module}', ', '.join(aside_rels) or '-',
                     f'ok; {name} pending, aside={[v for v, _d in moved]}')
    return {'unit': f'{set_name}/{race}/{module}', 'task': name, 'views': [v for v, _d in moved]}


def regenerate_held(root: Path, sets: object = None) -> dict:
    """op regenerate_held {sets?: [set id]}: on Approved character sets, regenerate every supervisor-held unit (excluding `views_only`,
    `convert_list`, `excluded` and `owner` holds). Failed view/front tasks are retried (missing views only); framing / colour-drift holds set
    aside only the named `<view>.png` files (or all present views if the hold names none) and put the module's views task back to `pending`."""
    import progress
    if sets is not None and (not isinstance(sets, list) or not all(isinstance(x, str) and NAME.fullmatch(x) for x in sets)):
        raise ValueError('sets must be a list of set ids')
    catalog.invalidate()
    derived = catalog.derive_all(root)['sets']
    wanted = sorted(n for n, info in derived.items() if info['stage'] == 'approved') if sets is None else sorted(set(sets))
    acted_sets, tasks_retried, units_regenerated = [], [], []
    views_set_aside = 0
    seen_tasks: set[str] = set()
    skipped, failed = {}, {}
    for name in wanted:
        info = derived.get(name)
        if info is None:
            skipped[name] = 'not claimed yet, or in the trash'
            continue
        if info['stage'] != 'approved':
            skipped[name] = f'in {info["stage"]} stage, not Approved'
            continue
        if info.get('recovering') or info.get('decisions_error'):
            skipped[name] = 'the set is being recovered or damaged'
            continue
        live = [u for u in info['units'] if u['status'] not in ('dropped', 'reduced', 'pin_missing') and u.get('progress')]
        retry_tasks: list[str] = []
        regen_units: list[tuple[str, str, str | None]] = []
        for u in live:
            p = u['progress']
            if p.get('held_kind') != 'supervisor':
                continue
            if p.get('views_state') == 'failed' and p.get('views_task'):
                if p['views_task'] not in seen_tasks and p['views_task'] not in retry_tasks:
                    retry_tasks.append(p['views_task'])
            elif p.get('fronts_state') == 'failed' and p.get('fronts_task'):
                if p['fronts_task'] not in seen_tasks and p['fronts_task'] not in retry_tasks:
                    retry_tasks.append(p['fronts_task'])
            elif progress.held_unit_plan(p):
                regen_units.append((u['race'], u['module'], p.get('held_reason')))
        if not retry_tasks and not regen_units:
            skipped[name] = 'no supervisor-held views to regenerate'
            continue
        set_acted = False
        set_errors = []
        with decisions.set_lock(root, name):
            for tname in retry_tasks:
                try:
                    view_retry(root, tname)
                    seen_tasks.add(tname)
                    tasks_retried.append(tname)
                    set_acted = True
                except Exception as exc:  # noqa: BLE001
                    set_errors.append(f'{tname}: {exc}')
            for race, module, reason in regen_units:
                try:
                    done = _regenerate_held_unit(root, name, race, module, reason)
                    if done:
                        units_regenerated.append(done['unit'])
                        views_set_aside += len(done['views'])
                        set_acted = True
                except Exception as exc:  # noqa: BLE001
                    set_errors.append(f'{race}/{module}: {exc}')
        if set_acted:
            acted_sets.append(name)
        elif not set_errors:
            skipped[name] = 'already queued or nothing left to regenerate'
        if set_errors:
            failed[name] = '; '.join(set_errors)[:300]
    return {'ok': True, 'sets': acted_sets, 'tasks_retried': tasks_retried, 'units_regenerated': units_regenerated,
            'views_set_aside': views_set_aside, 'skipped': skipped, 'failed': failed}


def drift_images(reasons: list[str]) -> dict:
    """progress.drift_images (kept here for callers of the first version)."""
    import progress
    return progress.drift_images(reasons)


def accept_drift(root: Path, key: object, images: object, note: object = None) -> dict:
    """op accept_drift {key, images: [{path, sha256}], note?}: the Accept of a colour-drift hold (DESIGN_PHASE4.md E.5, review F18). Hash-bound
    exactly like `pipeline_supervisor.py accept-drift`: each image must be one the hold `key` (supervisor_state.json `holds`) names as drifted,
    inside the hold's scope (`processing_views/<job>/` for a job hold, `concepts/<set>/` for a set hold), and its CURRENT bytes must have the
    sha256 the client reviewed (409 `changed` otherwise). The digests are appended to `.codex_jobs/_batch/advance.json` `accepted_drift`
    ({sha256, image, note, date}, the supervisor's own format); the supervisor re-opens the hold at its next pass (its gate signature includes
    the accepted digests). Nothing else in advance.json changes."""
    import hashlib
    import progress
    holds = progress.read_holds(root)
    if not isinstance(key, str) or not key or key not in holds:
        raise catalog.NotFound(f'no supervisor hold {key!r}')
    reasons = [str(r) for r in holds[key].get('reasons') or []]
    if not progress.drift_images(reasons):
        raise ValueError(f'the hold {key} has no colour drift to accept')
    if not isinstance(images, list) or not images or len(images) > MAX_DRIFT_IMAGES:
        raise ValueError(f'images must be a list of 1 to {MAX_DRIFT_IMAGES} {{path, sha256}} entries')
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise ValueError('note must be text (at most 300 characters)')
    # the same pairs GET /api/v2/queue `holds[].images` lists: the drifted images inside the hold's scope, with their CURRENT digests
    current = {item['path']: item['sha256'] for item in progress.drift_hold_images(root, key, reasons)}
    checked, changed = [], []
    for entry in images:
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str) or not isinstance(entry.get('sha256'), str) \
                or not SHA256.fullmatch(entry['sha256']):
            raise ValueError('each image needs a path and its lowercase hex sha256')
        rel = entry['path'].replace('\\', '/')
        if rel not in current:
            raise ValueError(f'{rel} is not an image the hold {key} names as colour drift (inside its scope)')
        digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()       # never the cached digest: the bytes as they are now
        if digest != entry['sha256']:
            changed.append(f'{rel}: reviewed {entry["sha256"][:12]}, now {digest[:12]}')
        checked.append({'path': rel, 'sha256': digest})
    if changed:
        raise guard.Changed('an image changed since it was reviewed (' + '; '.join(changed[:4]) + '); review it again', changes=changed)
    advance = _batch(root) / 'advance.json'
    text = note or 'colour drift reviewed and accepted in the preview app (hash-bound)'
    accepted, already = [], []
    with guard.os_lock(_batch(root) / 'advance.lock'):
        for _attempt in range(3):
            try:
                data = json.loads(advance.read_text(encoding='utf-8-sig')) if advance.exists() else {}
            except (OSError, ValueError) as exc:
                raise ValueError(f'advance.json cannot be read ({exc}); nothing was accepted') from None
            if not isinstance(data, dict):
                raise ValueError('advance.json does not hold an object; nothing was accepted')
            entries = data.setdefault('accepted_drift', [])
            if not isinstance(entries, list):
                raise ValueError('advance.json accepted_drift is not a list; nothing was accepted')
            have = {e.get('sha256') for e in entries if isinstance(e, dict)}
            accepted, already = [], []
            for item in checked:
                if item['sha256'] in have:
                    already.append(item)
                    continue
                entries.append({'sha256': item['sha256'], 'image': item['path'], 'note': text, 'date': guard.now()})
                have.add(item['sha256'])
                accepted.append(item)
            if accepted:
                guard.write_atomic(advance, (json.dumps(data, indent=2) + '\n').encode('utf-8'))
            try:     # the supervisor rewrites advance.json without a lock (auto-waiver): make sure our digests survived
                now_have = {e.get('sha256') for e in json.loads(advance.read_text(encoding='utf-8-sig')).get('accepted_drift', [])
                            if isinstance(e, dict)}
            except (OSError, ValueError, AttributeError):
                now_have = set()
            if all(item['sha256'] in now_have for item in checked):
                break
        else:
            raise guard.Busy('advance.json was rewritten while accepting; try again')
    serve.log_action(root, 'accept_drift', f'hold {key}', '.codex_jobs/_batch/advance.json', f'ok {len(accepted)} image(s)')
    return {'ok': True, 'key': key, 'accepted': accepted, 'already': already, 'advance': '.codex_jobs/_batch/advance.json'}


def _restart_convert_for_tripo(root: Path, manager, before: str, after: str) -> dict | None:
    """A saved change of the `tripo` setting only reaches a convert worker at its next start (its backend flags are part of its command line), so
    a RUNNING worker gets the Queue tab's own graceful Restart: `manager.request('convert', 'restart')` (queued and executed on the services
    thread; `services.stop` waits for the in-flight job and never kills it, the replacement starts with the new flags). Nothing happens when the
    setting did not change, the convert service is disabled or not running (a stopped worker, stopped by the user or idle, starts with the new
    flags anyway), or its command line already has the flags (`command_differs` false). Returns {request, message} or None."""
    if before == after:
        return None
    settings = app_settings.load(root)
    if not settings['services'].get('convert', True):
        return None
    svc = manager.services
    status = svc.status_one(root, svc.SERVICES['convert'], settings)
    if status['state'] != 'running' or status.get('command_differs') is False:
        return None
    try:
        requested = manager.request('convert', 'restart')
    except guard.Busy as exc:             # a restart / stop is already queued: its start reads the settings saved now
        return {'request': None, 'message': f'convert worker: {exc}; it starts with the new backend setting'}
    return {'request': requested.get('request'),
            'message': f'tripo {before} -> {after}: the convert worker restarts to apply it (after its running job)'}


def pipeline_op(root: Path, data: dict, ctx: dict | None) -> dict:
    """The phase 4 operations of POST /api/v2/queue (DESIGN_PHASE4.md H). `ctx` = the server context: `services` (the ServiceManager, only with
    --manage-services) and `tripo` (the balance-check runner). Each is logged as a queue event."""
    ctx = ctx or {}
    op = data['op']
    if op == 'service':
        manager = ctx.get('services')
        if manager is None:
            raise ServicesOff('service management is off (start the server with --manage-services)')
        result = manager.request(data.get('name'), data.get('action'))
        detail = f'{data.get("action")} {data.get("name")} (request {result.get("request")})'
    elif op == 'mode':
        mode = data.get('mode')
        if mode not in MODE_VALUES:
            raise ValueError('mode must be auto, pause-conversions, monsters-only, pause or run')
        result = {'ok': True, 'mode': modes.write_mode(root, MODE_VALUES[mode])}
        detail = f'{mode} -> {result["mode"]["mode"]}'
    elif op == 'settings':
        before = app_settings.load(root)['tripo']
        result = {'ok': True, 'settings': app_settings.save(root, data.get('patch'))}     # SettingsError (400 with its problems) on a bad patch
        detail = json.dumps(data.get('patch'))[:300]
        manager = ctx.get('services')
        if manager is not None:
            restart = _restart_convert_for_tripo(root, manager, before, result['settings']['tripo'])
            if restart:
                result['convert_restart'] = restart
                detail += f'; {restart["message"]}'
            manager.wake()                    # an enabled / disabled service is acted on now, not at the next 30 s tick
    elif op == 'check_tripo':
        checker = ctx.get('tripo')
        if checker is None:
            raise ValueError('the balance check is not available on this server')
        result = checker.request()
        detail = result['status'] + (f': {result["message"]}' if result.get('message') else '')
    elif op == 'colab_stop_instances':
        if (ctx or {}).get('read_only'):
            raise guard.ReadOnly('this server is read-only; use the writer server to stop the Colab instances')
        stopper = ctx.get('colab_stop')
        if stopper is None:
            raise ValueError('stopping Colab instances is not available on this server')
        result = stopper.request()
        detail = result['status'] + (f': {result["message"]}' if result.get('message') else '')
    elif op == 'release':
        result = release_set(root, data.get('set'))
        detail = f'{data.get("set")}: added {result["added"]}'
    elif op == 'release_views_only':
        result = release_views_only(root, data.get('sets'))
        detail = f'released {len(result["released"])}: {", ".join(result["released"])}; skipped {len(result["skipped"])}; failed {len(result["failed"])}'
    elif op == 'regenerate_failed':
        result = regenerate_failed(root, data.get('sets'))
        detail = (f'sets {len(result["sets"])}, tasks {len(result["tasks_retried"])}, jobs {len(result["jobs_reset"])}'
                  + (f', colab_requeued {len(result["colab_requeued"])}' if result['colab_requeued'] else '')
                  + f'; skipped {len(result["skipped"])}; failed {len(result["failed"])}')
    elif op == 'regenerate_held':
        result = regenerate_held(root, data.get('sets'))
        detail = (f'sets {len(result["sets"])}, tasks {len(result["tasks_retried"])}, units {len(result["units_regenerated"])} '
                  f'({result["views_set_aside"]} views set aside); skipped {len(result["skipped"])}; failed {len(result["failed"])}')
    elif op == 'view_retry':
        result = view_retry(root, data.get('name'))
        detail = str(data.get('name'))
    elif op in VIEW_OPS:
        result = {'convert_with_views': convert_with_views, 'view_exclude': view_exclude, 'view_regenerate': view_regenerate}[op](root, data)
        detail = (f'{result["set"]} {result["race"]}/{result["module"]}'
                  + (f' {result["view"]}' if result.get('view') else '')
                  + (f': {result["task"]} pending, missing {result["missing"]}' if op == 'view_regenerate'
                     else f': {len(result["views"])} views, omitted {result["omitted"]}' + (' (already)' if result.get('already') else '')))
    elif op == 'accept_drift':
        result = accept_drift(root, data.get('key'), data.get('images'), data.get('note'))
        detail = f'{data.get("key")}: accepted {len(result["accepted"])} image(s), {len(result["already"])} already accepted'
    else:
        result = convert_reset(root, data.get('job'))
        detail = f'{data.get("job")} (was {result["count_before"]})'
    _log_op(root, op, detail)
    catalog.invalidate()
    return result


def rebuild_stale(root: Path) -> dict:
    """POST /api/v2/queue {op: "rebuild_stale"}: for every set in 3d / aligned / completed with a 3D approval, queue the rebuild of every stale
    published layer build (a new fingerprint key) and of the stale bare builds of its races (DESIGN_PHASE3.md E4). Returns {queued, sets}."""
    derived = catalog.derive_all(root)
    queued, sets = 0, []
    for name, info in sorted(derived['sets'].items()):
        if not info['locked'] or info['stage'] not in ('3d', 'aligned', 'completed') or info['decisions_error'] or info.get('recovering'):
            continue
        # (every build of a unit counts: catalog.build_records = the normal one + the hand-aligned variant only where that choice is on)
        units = [u for u in _live_units(info) if any(rec.get('status') == 'stale' for _v, rec in catalog.build_records(info, _unit_key(u)))]
        # a stale bare build counts on its own (re-check R14): the stale scan's entry must still name the published bare build
        races = sorted(race for race, rec in (info.get('bare_builds') or {}).items() if rec['status'] == 'stale')
        if not units and not races:
            continue
        with decisions.set_lock(root, name):
            fresh = catalog.derive_one(root, name)
            if not fresh or not fresh['locked']:
                continue
            approved = fresh['decisions']['lod_approval']['units']
            gen = decisions.approval_gen(fresh['decisions']['lod_approval'])
            got = [_ensure_bare(root, race, True, explicit=True) for race in races]
            for unit in _live_units(fresh):
                key = _unit_key(unit)
                for variant, rec in catalog.build_records(fresh, key):
                    if rec.get('status') == 'stale' and isinstance(approved.get(key), dict):
                        got.append(_ensure_layers(root, name, unit, approved[key], True, gen, explicit=True, variant=variant))
        n = sum(1 for g in got if g in ('queued', 'retried'))
        if n:
            queued += n
            sets.append(name)
    catalog.invalidate()
    return {'ok': True, 'queued': queued, 'sets': sets}


def queue_op(root: Path, data: object, ctx: dict | None = None) -> dict:
    """POST /api/v2/queue {op: "retry" | "cancel" | "kill", id}: Retry puts a failed / cancelled task back in the queue (fresh attempts), only
    while its approval is still active (a withdrawn set's task is refused, review F6); Cancel stops a QUEUED one; Kill (& retry) flags a
    starting / running one (e.g. stalled): the orchestrator kills its builder, then its wrapper (each by PID after a command-line and
    create-time check) and queues a fresh attempt (review F10). Phase 4 adds PIPELINE_OPS (`pipeline_op`, DESIGN_PHASE4.md H)."""
    if not isinstance(data, dict) or data.get('op') not in QUEUE_OPS + PIPELINE_OPS:
        raise ValueError('op must be one of ' + ', '.join(QUEUE_OPS + PIPELINE_OPS))
    if data['op'] in PIPELINE_OPS:
        return pipeline_op(root, data, ctx)
    if data['op'] == 'rebuild_stale':
        return rebuild_stale(root)
    if data['op'] == 'label_review':
        # the 3D dialog's "Queue label review" (label_review_lane.py): one task = prepare -> Sonnet judges -> apply for the whole set
        result = label_review_lane.enqueue(root, data)
        _log_op(root, 'label_review', f'task {result["id"]} {result["key"]}')
        return result
    if data['op'] == 'aligned_judge':
        # Aligned modal / single-set automatic judging (aligned_judge_lane.py)
        raw_id = data.get('id') or data.get('set')
        if not isinstance(raw_id, str) or not raw_id:
            raise ValueError('id (set:<name>) is required')
        sname = raw_id.removeprefix('set:')
        result = aligned_judge_lane.queue_set(root, sname, force=bool(data.get('force')))
        _log_op(root, 'aligned_judge', f'task {result["id"]} {result["key"]}')
        return result
    if data['op'] == 'aligned_judge_all':
        # Aligned tab header button: queue automatic judging for all unjudged Aligned sets (own-shoe outfits first, then barefoot, then armour)
        result = aligned_judge_lane.queue_all_unjudged(root, data.get('sets'))
        _log_op(root, 'aligned_judge_all', f'queued {len(result["queued"])} set(s)')
        return result
    if data['op'] in ('clean_hems', 'clean_hems_undo'):
        # the 3D dialog's "Clean hems" (clean_hems.py): label edits on the faces nobody painted, at the selected LODs; runs at once
        import clean_hems
        result = (clean_hems.run if data['op'] == 'clean_hems' else clean_hems.undo)(root, data)
        faces = result['totals']['faces'] if data['op'] == 'clean_hems' else result['undone']['faces']
        _log_op(root, data['op'], f'{result["set"]}: {faces} faces')
        return result
    if data['op'] == 'yellow_edges':
        # the 3D dialog's Yellow edges "All" button (yellow_edges.py): spreads yellow onto perpendicular-ish edge faces across the set
        import yellow_edges
        result = yellow_edges.apply_all(root, data)
        _log_op(root, 'yellow_edges', f'{result["set"]} strength={result["strength"]}: {result["totals"]["faces"]} faces')
        return result
    if data['op'] == 'colour_lod':
        # the 3D dialog's "Colour LODs" (colour_lod_lane.py): one task per unit = colour_lod.py <module_dir> --force (0.8C / 0.4C / 0.2C / 0.1C)
        result = colour_lod_lane.enqueue(root, data)
        _log_op(root, 'colour_lod', ', '.join(f'task {q["id"]} {q["key"]}' for q in result['queued']))
        return result
    if data['op'] == 'run_now':
        # a monster conversion (recheck findings 4, 5): the task is the one the client displayed (`key` + `generation`, `id` a hint);
        # overrides the idle gate; while paused by hand 409 `confirm` = the server's challenge (`pause_id` + `pauses`: the exact pauses
        # in force, ids and reasons) until the client sends confirm: true + that pause_id while those pauses are still the ones in
        # force; 409 `unreadable` while supervisor_mode.json cannot be read (final-live review)
        result = monster_lane.run_now(root, data.get('id'), data.get('confirm') is True, data.get('key'), data.get('generation'),
                                      data.get('pause_id'), data.get('conversion_seq'))
        _log_op(root, 'run_now', f'task {result.get("id")} {result.get("key")}' + (' (override pause)' if result.get('override_pause') else ''))
        catalog.invalidate()
        return result
    task_id = data.get('id')
    queue = taskqueue.for_root(root)
    key = data.get('key')
    monster_row = None
    if isinstance(key, str) and key.startswith(f'{monster_lane.LANE}:') and data['op'] in ('retry', 'cancel'):
        # recheck finding 4: a monster row is addressed by the key + frozen generation the client displayed; the row number is a hint only
        monster_row = monster_lane.resolve_task(root, task_id, key, data.get('generation'))
        task_id = monster_row['id']
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        raise ValueError('id (a task number) is required')
    task = monster_row or queue.get(task_id)
    if task is None:
        raise catalog.NotFound(f'Unknown task {task_id}')
    op = data['op']
    if task['lane'] == monster_lane.LANE and monster_row is None and op in ('retry', 'cancel'):
        raise ValueError('key and generation are required for a monster conversion task: the task the client displayed (a row number '
                         'alone does not identify it)')
    if key is not None and task['key'] != key:                 # any lane: the row is not the task the client displayed any more
        raise guard.Changed(f'task {task_id} is not the task you were shown any more; reload the queue', changes=[f'task {task_id}'])
    gen = task_gen(root, task)
    if op == 'retry' and task['lane'] == label_review_lane.LANE and task['state'] in ('failed', 'cancelled'):
        ok, why = label_review_lane.wanted(root, task)          # its own wording (there is no approval behind this lane)
        other = label_review_lane.open_task(root, str(task.get('set_name')))
        if not ok or other:
            raise ValueError(f'task {task_id} cannot be retried: ' + (why if not ok else f'a label review is already {other["state"]} for this set '
                                                                                         f'(task {other["id"]})'))
    if op == 'retry' and task['lane'] == aligned_judge_lane.LANE and task['state'] in ('failed', 'cancelled'):
        ok, why = aligned_judge_lane.wanted(root, task)
        waiting = aligned_judge_lane.waiting_on_layers(root, task)
        other = aligned_judge_lane.open_task(root, str(task.get('set_name')))
        if (not ok and not waiting) or other:
            raise ValueError(f'task {task_id} cannot be retried: ' + (why if (not ok and not waiting) else f'automatic judging is already {other["state"]} for this set (task {other["id"]})'))
    if op == 'retry' and task['lane'] == colour_lod_lane.LANE and task['state'] in ('failed', 'cancelled'):
        ok, why = colour_lod_lane.wanted(root, task)            # its own wording (there is no approval behind this lane)
        other = colour_lod_lane.open_task(root, str(task.get('set_name')), str(task.get('unit')))
        if not ok or other:
            raise ValueError(f'task {task_id} cannot be retried: ' + (why if not ok else f'colour LODs are already {other["state"]} for this unit '
                                                                                         f'(task {other["id"]})'))
    if op == 'retry':
        if task['state'] in ('failed', 'cancelled') and (not task_approved(root, task) or
                                                        (task['lane'] == 'layers' and task.get('approval_gen') not in (None, gen))):
            raise ValueError(f'task {task_id} belongs to an approval that was withdrawn or changed; approve the set again instead')
        if task['lane'] == monster_lane.LANE:
            # monster (phase 5 review F4): the generation's persisted disposition is cleared first, Run now and its override are dropped
            # post-cut-over blocker 4: bound to the disposition revision the client displayed (`conversion_seq`; 409 `changed` when a
            # newer outcome was recorded since); a Retry that loses the queue transition puts the disposition back
            done = monster_lane.retry_task(root, task, data.get('conversion_seq'))
        else:
            done = queue.retry(task_id, approval_gen=gen if task['lane'] == 'layers' else None)
    elif op == 'cancel':
        # a MANUAL cancel holds for the current approval generation: reconcile never queues it again (re-check R8)
        if task['lane'] == monster_lane.LANE:
            # monster (phase 5 review F4): `cancelled` is persisted in the variant's views.json first, so a rebuilt queue never revives it
            # last-check new blocker: `task` may be stale by now (a repeated Cancel, a rebuilt queue); cancel_task acts on the row as it
            # is NOW and answers True only when no runnable row of the generation is left (409 `changed` when the state moved on)
            done = monster_lane.cancel_task(root, task, 'manual')
        else:
            done = queue.cancel(task_id, 'manual', manual_gen=(gen or 'manual') if task['lane'] == 'layers' else 'manual')
    else:
        import time
        token = data.get('token')
        if not isinstance(token, str) or not token:
            raise ValueError('token is required: the attempt (queue row `token`) the client saw; Kill & retry acts on that attempt only')
        if task.get('token') != token:
            raise guard.Changed(f'task {task_id} runs another attempt now; reload the queue', changes=[f'task {task_id}: attempt changed'])
        if task['state'] != 'orphan' and not builds.is_stalled(task, time.time(), builds.stall_minutes(root)):
            raise ValueError(f'task {task_id} is not stalled; Kill & retry is only for a build whose output stopped (or an orphaned builder)')
        done = queue.request_kill(task_id, token)
    if monster_row is not None:
        # a monster row is identified by its key (a rebuilt queue renumbers): the answer reports the row as it is NOW, and a Cancel
        # NEVER reports success while a runnable row of that generation exists (last-check review, new blocker)
        now_row = queue.by_key(monster_row['key'])
        if not done:
            raise ValueError(f'task {task_id} is {now_row["state"] if now_row else "gone"}; ' +
                             {'retry': 'only a failed or cancelled task can be retried', 'cancel': 'only a queued task can be cancelled'}[op])
        if op == 'cancel' and now_row is not None and now_row['state'] in taskqueue.OPEN:
            raise guard.Changed(f'the conversion is {now_row["state"]} again; reload and look again', changes=['task'])
        catalog.invalidate()
        if now_row is None:                                     # (cancelled durably; the rebuilt queue has not restored the row yet)
            return {'ok': True, 'id': task_id, 'state': 'cancelled' if op == 'cancel' else 'queued', 'kill_requested': False}
        return {'ok': True, 'id': now_row['id'], 'state': now_row['state'], 'kill_requested': bool(now_row.get('kill_requested'))}
    if not done:
        state = queue.get(task_id)['state']
        raise ValueError(f'task {task_id} is {state}; ' + {'retry': 'only a failed or cancelled task can be retried',
                                                          'cancel': 'only a queued task can be cancelled',
                                                          'kill_retry': 'only a starting, running or orphaned task can be killed'}[op])
    catalog.invalidate()
    row = queue.get(task_id)
    return {'ok': True, 'id': task_id, 'state': row['state'], 'kill_requested': bool(row.get('kill_requested'))}


def perform(root: Path, data: object) -> dict:
    """POST /api/v2/action body {"id", "verb", "rev"?, "args"?}."""
    if not isinstance(data, dict):
        raise ValueError('body must be an object')
    item_id, verb = data.get('id'), data.get('verb')
    args = data.get('args') if isinstance(data.get('args'), dict) else {}
    if not isinstance(item_id, str) or not isinstance(verb, str):
        raise ValueError('id and verb are required')
    if monsters_v2.handles(item_id):
        # mconcept:<Folder>/<codexN> and monster:<Monster>/<variant> (names with spaces and a slash): their own allowlist
        # monsters_v2.ALLOWED, checked before anything is read; they invalidate the catalog themselves
        return monsters_v2.perform(root, data)
    parts = item_id.split(':')
    if not all(NAME.fullmatch(p) for p in parts):
        raise ValueError('Invalid ID')
    if (parts[0], verb) not in ALLOWED:
        raise ValueError(f'The {verb} verb does not exist for {parts[0]} items')
    try:
        if parts[0] == 'set':
            if len(parts) != 2:
                raise ValueError('Invalid ID')
            if verb in TRASH_VERBS:
                return trash_action(root, verb, parts[1])
            return set_action(root, verb, parts[1], data.get('rev'), args)
        if parts[0] == 'intent':
            if len(parts) != 2:
                raise ValueError('Invalid ID')
            return resolve_intent(root, parts[1], verb)
        return concept_action(root, verb, item_id, args)
    finally:
        catalog.invalidate()


# ------------------------------------------------------------------------------------------------------------------ LOD

def set_mirror(root: Path, data: object) -> dict:
    """POST /api/v2/mirror {id: "set:S", race, module, job, rev, mirror: "none" | "left" | "right", snap?: % of the height, hand_join?: "wrist" |
    "elbow" | "mirrored"}: the Mirror choice of ONE outfit unit (user 2026-11-29; tools/layers/outfit_mirror.py): its final outfit is that
    anatomical half plus the reflection, the shoes from the right; `snap` = the centre snap distance (default / limits: outfit_mirror.SNAP_DEFAULT /
    SNAP_MAX); `hand_join` (Left only, default wrist; ignored with Right) = where the right hand piece is stitched in (wrist ring, elbow ring) or
    "mirrored" = the left half's own hand. Same rules as a LOD
    pick: a stale rev, another conversion than the displayed one, or an approved set is a 409; a different value bumps the set's rev."""
    if not isinstance(data, dict) or not isinstance(data.get('id'), str) or not data['id'].startswith('set:'):
        raise ValueError('id (set:<name>) is required')
    set_name = serve.safe_name(data['id'].removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev = data.get('rev')
    if rev is None:
        raise ValueError('rev is required')
    builds.lb()                                                # (puts tools/layers on sys.path)
    import outfit_mirror
    choice = outfit_mirror.normalise(data.get('mirror'), data.get('snap'), data.get('hand_join'))
    if not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        _check_writable(info, rev)
        if info['locked']:
            raise decisions.LodLocked('approved; send it back to 3D first')
        key = f'{data.get("race")}/{data.get("module")}'
        unit = next((u for u in info['units'] if _unit_key(u) == key), None)
        if unit is None:
            raise ValueError(f'Unknown unit {key}')
        if unit['module'] != 'outfit':
            raise ValueError(f'{key}: only outfit units can be mirrored')
        if unit['status'] != 'reduced':
            raise ValueError(f'{key} is {unit["status"]}, not reduced')
        if data.get('job') != unit['job']:
            raise decisions.JobMismatch(f'{key}: the conversion changed ({data.get("job")!r} displayed, {unit["job"]!r} now); reload')
        result = decisions.write_mirror(root, set_name, rev, unit['model_set'], unit['job'], unit['race'], unit['module'], choice)
    catalog.invalidate()
    return {'ok': True, 'rev': result['rev'], 'mirror': result['mirror'], 'previous': result['previous']}


def _jobs_of(data: dict, wanted: dict) -> dict:
    """{"race/module": job} the client displayed; one `job` for a single write, `jobs` for all / restore."""
    if isinstance(data.get('jobs'), dict):
        jobs = data['jobs']
    elif isinstance(data.get('job'), str) and len(wanted) == 1:
        jobs = {next(iter(wanted)): data['job']}
    else:
        raise ValueError('job (or jobs) is required: the conversion the client displayed')
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in jobs.items()):
        raise ValueError('jobs must map "race/module" to a job id')
    return jobs


def set_lod(root: Path, data: object) -> dict:
    """POST /api/v2/lod. Single {"id","race","module","lod","job","rev"}; all {"id","lod","all":true,"jobs":{key: job},"rev"};
    restore {"id","units":{"race/module": lod|null},"jobs":{key: job},"rev"}. A stale rev, a different conversion than the displayed
    one, or an approved set is a 409; every successful write bumps the set's rev."""
    if not isinstance(data, dict) or not isinstance(data.get('id'), str):
        raise ValueError('id is required')
    item_id = data['id']
    if item_id.startswith('monster:'):
        result = decisions.write_monster_lod(root, item_id, data.get('lod'))
        catalog.invalidate()
        return result
    if not item_id.startswith('set:'):
        raise ValueError('LOD needs a set or monster id')
    set_name = serve.safe_name(item_id.removeprefix('set:'))
    set_trash.refuse_trashed(root, set_name, 'changing it')
    rev = data.get('rev')
    if rev is None:
        raise ValueError('rev is required')
    if not catalog.derive_one(root, set_name):
        raise catalog.NotFound(f'Unknown set {set_name}')
    with decisions.set_lock(root, set_name):
        info = catalog.derive_one(root, set_name)
        if not info:
            raise catalog.NotFound(f'Unknown set {set_name}')
        if info['decisions_error']:
            raise decisions.Unreadable(info['decisions_error'])
        if isinstance(rev, bool) or rev != info['rev']:
            raise decisions.RevConflict(info['rev'], rev)
        if info['locked']:
            raise decisions.LodLocked('approved; send it back to 3D first')
        units = {f'{u["race"]}/{u["module"]}': u for u in info['units']}
        wanted: dict[str, str | None] = {}
        if isinstance(data.get('units'), dict):
            for key, lod in data['units'].items():
                if key not in units:
                    raise ValueError(f'Unknown unit {key}')
                wanted[key] = lod
        elif data.get('all') is True:
            if data.get('lod') not in decisions.ALL_LODS:
                raise ValueError('Invalid LOD')
            wanted = {key: data['lod'] for key, u in units.items() if u['status'] == 'reduced'}
            if not wanted:
                raise ValueError('The set has no reduced unit')
        else:
            key = f'{data.get("race")}/{data.get("module")}'
            if key not in units:
                raise ValueError(f'Unknown unit {key}')
            wanted[key] = data.get('lod')
            if wanted[key] not in decisions.ALL_LODS:
                raise ValueError('Invalid LOD')
        jobs = _jobs_of(data, wanted)
        writes = []
        for key, lod in wanted.items():
            unit = units[key]
            if unit['status'] != 'reduced':
                raise ValueError(f'{key} is {unit["status"]}, not reduced')
            if jobs.get(key) != unit['job']:
                raise decisions.JobMismatch(f'{key}: the conversion changed ({jobs.get(key)!r} displayed, {unit["job"]!r} now); reload')
            writes.append((unit['model_set'], unit['job'], unit['race'], unit['module'], lod))
        result = decisions.write_lods(root, set_name, rev, writes)       # validates every unit first; all-or-nothing; bumps rev
    catalog.invalidate()
    return {'ok': True, 'written': len(writes), 'previous': result['previous'], 'rev': result['rev']}
