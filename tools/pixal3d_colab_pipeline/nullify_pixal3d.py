#!/usr/bin/env python3
"""Set aside every Pixal3D conversion so the modules are converted again with another backend (user, 2026-11-27).

    python -X utf8 tools/pixal3d_colab_pipeline/nullify_pixal3d.py [--apply] [--no-drive] [--no-reset] [--json PATH]

User decision 2026-11-27: the Pixal3D results are bad; go back to Hyper3D. Every module whose `studio_submission.json` says backend
`pixal3d_colab` or `pixal3d` (in a job of processing_views/, multiview_ready/, processing/, completed/, failed/ or held_conversions/)
is nullified, except the comparison copy `asian_warm_outfit_01_cantonese_labourer_samfu_localpx` (job a77b5d2da919).

Default is a dry run that only reports. `--apply`, per module (nothing is ever deleted):
  1. the whole module folder models/<set>/<job_id>/<race>/<module>/ is renamed (same disk) to
     `<module>_attemptNN_pixal3d_rejected/` beside it (convert_job.py's attempt convention: NN = existing `<module>_attempt*` + 1).
     Everything the backend, the reduction, the split, the align and the winding steps wrote goes with it (studio_submission.json,
     glb_*.glb, source.glb, colab_state.json, pixal3d_input/, reduced/, segment_first/, pieces/, fit/, wearcut/, logs, chosen_lod.json,
     and the old Hyper3D receipts set aside before the module went to Colab). `nullified.json` in the attempt folder records why,
     the backend, the job record entry it had and the job state before.
  2. the job record (.tripo-job.json, under convert_job.update_record's lock): the module's `module_conversion` entry, its
     `conversion_errors` lines and its `deferred` entry are removed and a `recovery` note is appended. A job left without any
     converted module gets the fresh-claim state `ready_for_tripo` / `pending_playwright_worker`; one that still has converted
     modules of another backend becomes `partially_converted`. A job in completed/ goes back to processing/ (its `completed`
     record is kept inside the recovery note).
  3. Colab: the local registry entries (.codex_jobs/_batch/colab_jobs/<qid>.json) of those modules move to
     .codex_jobs/_batch/colab_jobs_cancelled/; their Drive queue folders in pending/, claimed/, post/, posting/ and failed/ move to
     queue/cancelled/<qid> (`--no-drive` skips this). done/ and inputs/ stay.
  4. `convert_locks/<job>.fails` of every touched job is reset through the preview app (POST /api/v2/queue {op: convert_reset});
     `--no-reset` skips it.

Skipped (reported, never moved): a module or job whose lock a live process holds, a Colab module that is `downloading`, a module whose
folder holds a Hyper3D receipt that may have cost credits (any action but the free preview, an export, a falling balance), a
receipt of another backend, a module the job record does not list, a job folder that is not found exactly once.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'tools' / 'tripo_pipeline'))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / 'tools'))   # convert_queue (listed / owner_allows: read-only)
from convert_job import lock_holder, update_record  # noqa: E402

BACKENDS = ('pixal3d', 'pixal3d_colab')
STAGES = ('processing_views', 'multiview_ready', 'processing', 'completed', 'failed', 'held_conversions')
EXCLUDED_SETS = ('asian_warm_outfit_01_cantonese_labourer_samfu_localpx',)
EXCLUDED_JOB_IDS = ('a77b5d2da919',)
REASON = 'pixal3d results rejected by user 2026-11-27'
SLUG = 'pixal3d_rejected'
DRIVE_FOLDERS = ('pending', 'claimed', 'post', 'posting', 'failed')
BATCH = ROOT / '.codex_jobs' / '_batch'
REGISTRY = BATCH / 'colab_jobs'
REGISTRY_ARCHIVE = BATCH / 'colab_jobs_cancelled'
APP = 'http://127.0.0.1:8765'


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def job_folders():
    """{job_id: [job folder, ...]} over every stage."""
    out = {}
    for stage in STAGES:
        for path in (ROOT / stage).glob('*--*'):
            if path.is_dir():
                out.setdefault(path.name.split('--', 1)[1], []).append(path)
    return out


def hyper3d_receipt_verdict(data):
    """(ok_to_set_aside, why) of an old Hyper3D receipt: ok only when nothing paid can have happened (no action but the free
    preview, no export, no paid stage, the balance never fell)."""
    if data.get('backend') != 'hyper3d':
        return False, f'receipt of backend {data.get("backend")!r}'
    status, stage = data.get('status'), data.get('stage')
    actions = set((data.get('actions') or {}).keys())
    if data.get('exports'):
        return False, 'has exports'
    if actions - {'free_preview'}:
        return False, f'paid actions recorded: {sorted(actions - {"free_preview"})}'
    if data.get('pending_action') not in (None, 'free_preview'):
        return False, f'pending action {data.get("pending_action")!r}'
    if stage not in (None, 'new', 'geometry_preview'):
        return False, f'stage {stage!r}'
    if status not in ('not_submitted', 'preparing', 'submitted'):
        return False, f'status {status!r}'
    credits = [b.get('credits') for b in data.get('balances') or [] if isinstance(b.get('credits'), (int, float))]
    start = data.get('balance_start')
    if credits and isinstance(start, (int, float)) and min(credits) < start:
        return False, f'balance fell from {start} to {min(credits)}'
    if status == 'preparing' and data.get('submit_clicked_at'):
        return False, 'preparing with a recorded click'
    return True, ('never submitted' if status in ('not_submitted', 'preparing') else 'free preview only, never collected')


def survey():
    jobs = job_folders()
    modules, skipped = [], []
    for sub in sorted(ROOT.glob('models/*/*/*/*/studio_submission.json')):
        data = read_json(sub)
        if data is None:
            continue
        backend = data.get('backend', 'tripo')
        if backend not in BACKENDS:
            continue
        out = sub.parent
        module, race, job_id, set_id = out.name, out.parent.name, out.parent.parent.name, out.parent.parent.parent.name
        rel = out.relative_to(ROOT).as_posix()
        item = {'folder': rel, 'set': set_id, 'job_id': job_id, 'race': race, 'module': module, 'key': f'{race}/{module}',
                'backend': backend, 'status': data.get('status'), 'qids': sorted({q for q in (data.get('qid'),) if q})}
        if set_id in EXCLUDED_SETS or job_id in EXCLUDED_JOB_IDS:
            item['excluded'] = 'comparison copy (localpx)'
            skipped.append(item)
            continue
        found = jobs.get(job_id, [])
        if len(found) != 1:
            item['why'] = f'job folder found {len(found)} times: {[p.relative_to(ROOT).as_posix() for p in found]}'
            skipped.append(item)
            continue
        job = found[0]
        item['job'] = job.name
        item['stage'] = job.parent.name
        record = read_json(job / '.tripo-job.json')
        if record is None:
            item['why'] = 'job record unreadable'
            skipped.append(item)
            continue
        if (record.get('set'), record.get('job_id')) != (set_id, job_id):
            item['why'] = f'job record names {record.get("set")}/{record.get("job_id")}'
            skipped.append(item)
            continue
        if not any(e.get('race_gender') == race and e.get('module') == module for e in record.get('modules', [])):
            item['why'] = 'module not listed in the job record'
            skipped.append(item)
            continue
        entry = (record.get('module_conversion') or {}).get(item['key'])
        if entry is not None and entry.get('backend') not in BACKENDS:
            item['why'] = f'job record says backend {entry.get("backend")!r} for this module'
            skipped.append(item)
            continue
        state = read_json(out / 'colab_state.json') or {}
        if state.get('qid'):
            item['qids'] = sorted(set(item['qids']) | {state['qid']})
        item['colab_state'] = state.get('state')
        if state.get('state') == 'downloading':
            item['why'] = 'Colab download in progress'
            skipped.append(item)
            continue
        holder = lock_holder(ROOT / 'models' / set_id / job_id / '.module_locks' / f'{race}__{module}.lock')
        if holder:
            item['why'] = f'module lock held by live pid {holder}'
            skipped.append(item)
            continue
        job_holder = lock_holder(BATCH / 'convert_locks' / f'{job.name}.lock')
        if job_holder:
            item['why'] = f'job lock held by live pid {job_holder}'
            skipped.append(item)
            continue
        receipts, blocking = [], []
        for side in sorted(out.glob('studio_submission.*.json')):
            side_data = read_json(side)
            if side_data is None:
                blocking.append({'file': side.name, 'why': 'unreadable'})
                continue
            ok, why = hyper3d_receipt_verdict(side_data)
            row = {'file': side.name, 'backend': side_data.get('backend'), 'status': side_data.get('status'),
                   'stage': side_data.get('stage'), 'started_at': side_data.get('started_at'), 'model_id': side_data.get('model_id'),
                   'verdict': why}
            (receipts if ok else blocking).append(row)
        if blocking:
            item['why'] = 'receipt that may have cost credits / of another backend'
            item['receipts'] = blocking
            skipped.append(item)
            continue
        item['old_receipts'] = receipts
        item['converted'] = entry is not None
        item['reduced'] = (out / 'reduced' / 'manifest.json').exists()
        item['module_conversion'] = entry
        modules.append(item)
    return modules, skipped


def attempt_name(out):
    parent, module = out.parent, out.name
    n = len(list(parent.glob(module + '_attempt*'))) + 1
    target = parent / f'{module}_attempt{n:02d}_{SLUG}'
    while target.exists():
        n += 1
        target = parent / f'{module}_attempt{n:02d}_{SLUG}'
    return target


def set_aside(item, job_state_before):
    out = ROOT / item['folder']
    target = attempt_name(out)
    os.rename(out, target)    # same disk: a rename, nothing copied or deleted; a source.glb symlink moves as a link
    note = {'reason': REASON, 'date': now(), 'by': 'tools/pixal3d_colab_pipeline/nullify_pixal3d.py', 'backend': item['backend'],
            'module': item['key'], 'job': item['job'], 'stage': item['stage'], 'qids': item['qids'], 'colab_state': item.get('colab_state'),
            'was_reduced': item['reduced'], 'job_state_before': job_state_before, 'module_conversion_entry': item['module_conversion'],
            'old_hyper3d_receipts_set_aside': item['old_receipts'],
            'original_folder': item['folder']}
    (target / 'nullified.json').write_text(json.dumps(note, indent=2) + '\n', encoding='utf-8')
    item['moved_to'] = target.relative_to(ROOT).as_posix()


def reset_record(job, items):
    keys = [i['key'] for i in items]
    stamp = now()
    result = {}

    def change(record):
        conversion = record.setdefault('module_conversion', {})
        removed = {k: conversion.pop(k) for k in keys if k in conversion}
        errors = record.get('conversion_errors')
        dropped_errors = []
        if isinstance(errors, list):
            kept = [e for e in errors if not any(str(e).startswith(k + ':') for k in keys)]
            dropped_errors = [e for e in errors if e not in kept]
            record['conversion_errors'] = kept
        if isinstance(record.get('deferred'), dict):
            for k in keys:
                record['deferred'].pop(k, None)
            if not record['deferred']:
                del record['deferred']
        before = {'state': record.get('state'), 'conversion': record.get('conversion')}
        if not conversion:
            record['state'], record['conversion'] = 'ready_for_tripo', 'pending_playwright_worker'
        elif str(record.get('state', '')).startswith('converted'):
            record['state'] = 'partially_converted'
        completed = record.pop('completed', None)
        record.setdefault('recovery', []).append({
            'what': REASON, 'time': stamp, 'by': 'tools/pixal3d_colab_pipeline/nullify_pixal3d.py',
            'modules': keys, 'moved_to': {i['key']: i['moved_to'] for i in items},
            'removed_module_conversion': sorted(removed), 'removed_conversion_errors': dropped_errors,
            'state_before': before, **({'completed_before': completed} if completed else {}),
            'note': 'module folders set aside as <module>_attemptNN_pixal3d_rejected; to be converted again with Hyper3D'})
        result.update(before=before, after={'state': record.get('state'), 'conversion': record.get('conversion')})
    update_record(job / '.tripo-job.json', change)
    return result


def registry_moves(modules):
    """[(registry file, reason)] of local Colab registry entries that belong to the nullified modules."""
    qids = {q for m in modules for q in m['qids']}
    folders = {str((ROOT / m['folder']).resolve()).lower() for m in modules}
    out = []
    for path in sorted(REGISTRY.glob('*.json')):
        data = read_json(path) or {}
        if path.stem in qids or str(data.get('out_dir', '')).lower() in folders:
            out.append(path)
    return out


def drive_plan(modules, transport):
    """{folder: [qid]} of Drive queue entries (outside done/) that belong to the nullified modules (any seed), and the unmatched ones."""
    import colab_backend as cb
    keys = {cb.key_for(q) for m in modules for q in m['qids']}
    rows = transport.listing()
    found = {}
    for row in rows:
        parts = row['path'].split('/')
        if len(parts) >= 4 and parts[0] == 'queue':
            found.setdefault(parts[1], set()).add(parts[2])
    plan, other = {}, {}
    for folder in DRIVE_FOLDERS:
        for qid in sorted(found.get(folder, ())):
            if qid.startswith('_'):
                continue
            (plan if cb.key_for(qid) in keys else other).setdefault(folder, []).append(qid)
    return plan, other, {f: len(v) for f, v in found.items()}


def app_token():
    with urllib.request.urlopen(APP + '/', timeout=20) as response:
        page = response.read().decode('utf-8', 'replace')
    match = re.search(r'<meta name="v2-token" content="([^"]+)"', page)
    if not match:
        raise RuntimeError('no v2-token meta in the app page')
    return match.group(1)


def convert_reset(job, token):
    request = urllib.request.Request(APP + '/api/v2/queue', data=json.dumps({'op': 'convert_reset', 'job': job}).encode(),
                                     headers={'Content-Type': 'application/json', 'X-Token': token}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read().decode('utf-8', 'replace')[:300]
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode('utf-8', 'replace')[:300]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--no-drive', action='store_true')
    parser.add_argument('--no-reset', action='store_true')
    parser.add_argument('--json', type=Path)
    args = parser.parse_args(argv)
    modules, skipped = survey()
    jobs = {}
    for item in modules:
        jobs.setdefault(item['job'], []).append(item)
    report = {'apply': args.apply, 'time': now(), 'modules': len(modules),
              'by_backend': {b: sum(1 for m in modules if m['backend'] == b) for b in BACKENDS},
              'reduced': sum(1 for m in modules if m['reduced']), 'jobs': len(jobs),
              'jobs_by_stage': {}, 'skipped': skipped, 'old_hyper3d_receipts': sum(len(m['old_receipts']) for m in modules),
              'hyper3d_cost_credits': 0.5 * len(modules)}
    for name, items in jobs.items():
        report['jobs_by_stage'][items[0]['stage']] = report['jobs_by_stage'].get(items[0]['stage'], 0) + 1
    registry = registry_moves(modules)
    report['registry_entries'] = [p.name for p in registry]
    transport = None
    if not args.no_drive:
        import colab_backend as cb
        import colab_transport
        transport = colab_transport.Transport(cb.load_config())
        plan, other, counts = drive_plan(modules, transport)
        report['drive_plan'] = plan
        report['drive_other'] = other
        report['drive_counts'] = counts
    # every listed set must be picked up by the convert worker
    import convert_queue
    text = (BATCH / 'convert_sets.txt').read_text(encoding='utf-8')     # as convert_list.parse reads it
    patterns = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')]
    unlisted = sorted({j for j in jobs if not convert_queue.listed(j.split('--')[0], patterns)})
    owner = {}
    for j, items in jobs.items():
        ok, why = convert_queue.owner_allows(ROOT, j, read_json(ROOT / items[0]['stage'] / j / '.tripo-job.json'), patterns)
        if not ok:
            owner[j] = why
    report['unlisted_jobs'], report['owner_refused'] = unlisted, owner

    if args.apply:
        report['moved'], report['errors'], report['records'], report['completed_to_processing'] = [], [], {}, []
        for name, items in sorted(jobs.items()):
            job = ROOT / items[0]['stage'] / name
            state_before = (read_json(job / '.tripo-job.json') or {}).get('state')
            done = []
            for item in items:
                try:
                    set_aside(item, state_before)
                    done.append(item)
                    report['moved'].append(item['moved_to'])
                except OSError as error:
                    report['errors'].append(f'{item["folder"]}: rename failed: {error}')
            if not done:
                continue
            try:
                report['records'][name] = reset_record(job, done)
            except Exception as error:  # noqa: BLE001
                report['errors'].append(f'{name}: record update failed: {error}')
                continue
            if items[0]['stage'] == 'completed':
                target = ROOT / 'processing' / name
                if target.exists():
                    report['errors'].append(f'{name}: processing/{name} already exists; left in completed/')
                else:
                    os.rename(job, target)
                    report['completed_to_processing'].append(name)
        REGISTRY_ARCHIVE.mkdir(parents=True, exist_ok=True)
        report['registry_moved'] = []
        for path in registry:
            target = REGISTRY_ARCHIVE / path.name
            if target.exists():
                target = REGISTRY_ARCHIVE / f'{path.stem}_{int(time.time())}.json'
            os.replace(path, target)
            report['registry_moved'].append(path.name)
        if transport is not None:
            report['drive_moved'], report['drive_errors'] = [], []
            for folder, qids in report['drive_plan'].items():
                for qid in qids:
                    dest = f'queue/cancelled/{qid}' if folder == 'pending' else f'queue/cancelled/{folder}__{qid}'
                    try:
                        transport.move(f'queue/{folder}/{qid}', dest)
                        report['drive_moved'].append(f'{folder}/{qid} -> {dest}')
                    except Exception as error:  # noqa: BLE001
                        report['drive_errors'].append(f'{folder}/{qid}: {error}')
        if not args.no_reset:
            report['fails_reset'] = {}
            token = app_token()
            for name in sorted(jobs):
                if (BATCH / 'convert_locks' / f'{name}.fails').exists():
                    report['fails_reset'][name] = convert_reset(name, token)
    text = json.dumps(report, indent=2, default=str)
    if args.json:
        args.json.write_text(text + '\n', encoding='utf-8')
    summary = {k: v for k, v in report.items() if k not in ('skipped', 'moved', 'records', 'registry_entries', 'registry_moved', 'drive_moved')}
    summary['skipped'] = [{k: s.get(k) for k in ('folder', 'why', 'excluded', 'receipts')} for s in skipped]
    print(json.dumps(summary, indent=2, default=str))
    return 1 if report.get('errors') or report.get('drive_errors') else 0


if __name__ == '__main__':
    sys.exit(main())
