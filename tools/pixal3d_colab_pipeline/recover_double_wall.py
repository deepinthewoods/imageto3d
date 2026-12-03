"""Recover jobs the convert worker marked failed by the pixal3d_colab 'doubled interior shell' rule (2026-11-26/27).

A Pixal3D mesh is double-walled by design (~50%+ of the raw area is enclosed); reduce_model strips the inner layer and
`convert_job.pixal3d_regenerate_reason` judges the share left AFTER the strip. Until the fix of 2026-11-27 convert_job also
applied the Tripo rule (raw share) to pixal3d_colab modules, so every module that had been reduced, aligned and recorded was
reported as `ERROR <race>/<module>: doubled interior shell (..); pixal3d_colab has no free retry, ...` and the job ended
`converted_with_errors` with those lines in `conversion_errors` (the module_conversion entries were already written).

This script finds the affected jobs from `.codex_jobs/_batch/convert_logs/<job>.log` (runs started since --since), judges every
named module's `reduced/manifest.json` with the pixal3d rule and reports:

  fine      the interior share after the strip is under the threshold: the module counts as converted.
  broken    still enclosed after the strip: needs a regeneration (convert_job's colab path does it; NOT done here).
  other     no manifest / no module_conversion entry / unreadable: left alone and listed.

Dry run by default. With --apply, for each affected job (read-only for models/, nothing is regenerated or re-reduced):
  * the bogus error lines of the `fine` modules are removed from the job record's `conversion_errors`; a job with no error left
    and state `converted_with_errors` becomes `converted` (convert_job's own finish rule); a `recovery` note is added;
  * unless --no-reset, the fully recovered jobs' `<job>.fails` counter is reset through the preview app op `convert_reset`
    (POST /api/v2/queue, token from the `v2-token` meta tag of the app page) instead of deleting the file.

    python -X utf8 tools/pixal3d_colab_pipeline/recover_double_wall.py [--since 2026-11-26T22:40:00] [--apply] [--no-reset] [--app URL]
"""
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'tripo_pipeline'))
import convert_job  # noqa: E402

LOGS = ROOT / '.codex_jobs' / '_batch' / 'convert_logs'
LOCKS = ROOT / '.codex_jobs' / '_batch' / 'convert_locks'
STAGES = ('processing', 'completed', 'multiview_ready', 'failed')
HEADER = re.compile(r'^=== (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\b')
ERROR = re.compile(r'^ERROR (\S+): doubled interior shell \((\d+)% of the area is enclosed\); pixal3d_colab has no free retry')
BOGUS = re.compile(r'^(\S+): doubled interior shell \(\d+% of the area is enclosed\); pixal3d_colab has no free retry')


def option(argv, name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


def affected_modules(log, since):
    """{module key} named by the bogus error in a run of the log that started at or after `since` (ISO string)."""
    keys, active = set(), False
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        head = HEADER.match(line)
        if head:
            active = head.group(1) >= since
        elif active:
            match = ERROR.match(line)
            if match:
                keys.add(match.group(1))
    return keys


def find_job(name):
    for stage in STAGES:
        path = ROOT / stage / name
        if (path / '.tripo-job.json').is_file():
            return stage, path
    return None, None


def judge_module(record, key):
    entry = (record.get('module_conversion') or {}).get(key)
    race, module = key.split('/', 1)
    manifest_path = ROOT / 'models' / record['set'] / record['job_id'] / race / module / 'reduced' / 'manifest.json'
    if not manifest_path.is_file():
        return 'other', 'no reduced/manifest.json', None
    if entry is None:
        return 'other', 'no module_conversion entry in the job record', None
    try:
        info = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as error:
        return 'other', f'manifest unreadable ({error})', None
    interior = info.get('interior') or {}
    after = (interior.get('after_strip') or {}).get('interior_area_share')
    raw = interior.get('interior_area_share')
    reason = convert_job.pixal3d_regenerate_reason(info)
    detail = {'raw': raw, 'after_strip': after, 'stripped': interior.get('stripped'), 'threshold': interior.get('threshold')}
    return ('broken' if reason else 'fine'), (reason or {}).get('text', ''), detail


def reset_fails(app, job):
    page = urllib.request.urlopen(app + '/', timeout=15).read().decode('utf-8', 'replace')
    token = re.search(r'<meta name="v2-token" content="([^"]*)"', page).group(1)
    request = urllib.request.Request(app + '/api/v2/queue', data=json.dumps({'op': 'convert_reset', 'job': job}).encode(),
                                     headers={'X-Token': token, 'Content-Type': 'application/json'}, method='POST')
    try:
        return json.loads(urllib.request.urlopen(request, timeout=15).read().decode())
    except urllib.error.HTTPError as error:
        return {'ok': False, 'status': error.code, 'body': error.read().decode('utf-8', 'replace')[:200]}


def main(argv):
    since = option(argv, '--since', '2026-11-26T22:40:00')
    apply, app = '--apply' in argv, option(argv, '--app', 'http://127.0.0.1:8765')
    jobs, totals = [], {'fine': 0, 'broken': 0, 'other': 0}
    for log in sorted(LOGS.glob('*.log')):
        keys = affected_modules(log, since)
        if not keys:
            continue
        name = log.stem
        stage, path = find_job(name)
        if path is None:
            jobs.append({'job': name, 'stage': None, 'modules': {k: ('other', 'job folder not found', None) for k in keys}})
            totals['other'] += len(keys)
            continue
        record = json.loads((path / '.tripo-job.json').read_text(encoding='utf-8-sig'))
        modules = {k: judge_module(record, k) for k in sorted(keys)}
        for verdict, _, _ in modules.values():
            totals[verdict] += 1
        fails_path = LOCKS / f'{name}.fails'
        jobs.append({'job': name, 'stage': stage, 'path': path, 'state': record.get('state'), 'errors': record.get('conversion_errors', []),
                     'recorded': sorted((record.get('module_conversion') or {})), 'fails': fails_path.read_text().strip() if fails_path.exists() else None,
                     'modules': modules})
    print(f'since {since}: {len(jobs)} job(s) with the bogus error; modules fine {totals["fine"]}, truly broken {totals["broken"]}, other {totals["other"]}')
    recovered, partly, resets = [], [], []
    for job in jobs:
        verdicts = {v for v, _, _ in job['modules'].values()}
        label = 'RECOVERABLE' if verdicts == {'fine'} else 'MIXED/NEEDS WORK'
        print(f'\n{label} {job["job"]} [{job["stage"]}] state={job.get("state")} fails={job.get("fails")} '
              f'errors={len(job.get("errors", []))} recorded={len(job.get("recorded", []))}')
        for key, (verdict, text, detail) in job['modules'].items():
            extra = f' raw {detail["raw"]:.1%} -> after strip {detail["after_strip"]:.1%} (threshold {detail["threshold"]})' if detail and detail['raw'] is not None and detail['after_strip'] is not None else ''
            print(f'   {verdict:6s} {key}{extra}{" " + text if text else ""}')
        if not apply or job['stage'] is None:
            continue
        fine = {k for k, (v, _, _) in job['modules'].items() if v == 'fine'}
        if not fine:
            continue
        left_over = {}

        def change(record, fine=fine, left_over=left_over):
            kept = []
            for line in record.get('conversion_errors', []):
                match = BOGUS.match(line)
                if match and match.group(1) in fine:
                    continue
                kept.append(line)
            record['conversion_errors'] = kept   # convert_job leaves [] on a clean job
            if not kept and record.get('state') == 'converted_with_errors':
                record['state'] = 'converted'
            record.setdefault('recovery', []).append({'what': 'pixal3d_colab double-wall rule', 'fine_modules': sorted(fine),
                                                      'note': 'bogus raw-share errors removed (judged after the interior strip)'})
            left_over['errors'] = kept
            left_over['state'] = record.get('state')

        convert_job.update_record(job['path'] / '.tripo-job.json', change)
        print(f'   -> record updated: state={left_over["state"]}, errors left {len(left_over["errors"])}')
        (recovered if not left_over['errors'] else partly).append(job['job'])
    if apply:
        for name in recovered:
            if (LOCKS / f'{name}.fails').exists():
                try:
                    result = reset_fails(app, name)
                except Exception as error:   # the app is not reachable: nothing is deleted behind its back
                    result = {'ok': False, 'error': str(error)}
                resets.append((name, result))
                print(f'   convert_reset {name}: {result}')
        print(f'\napplied: {len(recovered)} job(s) fully recovered, {len(partly)} job(s) with remaining errors, {len(resets)} fails reset')
    else:
        print('\ndry run: nothing changed (use --apply)')


if __name__ == '__main__':
    main(sys.argv[1:])
