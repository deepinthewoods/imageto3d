"""Pre-upload the Pixal3D inputs (4 view PNGs + the matching transforms.json) of every unconverted module of the convert list
to Google Drive, so the Colab queue can later copy them server-side (no PC bandwidth at submit time).

    python -X utf8 tools/pixal3d_colab_pipeline/upload_inputs.py [--dry-run] [--transfers 4] [--bwlimit 2M] [--only-eligible]

Drive layout: gdrive_colab:pixal3d_colab/inputs/<key>/{front,front_three_quarter,back,back_three_quarter}.png, transforms.json,
inputs.json  with  <key> = <set>__<job_id>__<race>__<module> (sanitised like the queue qid, without the seed).
inputs.json = {key, job, race, module, files: {name: {bytes, sha256}}, transforms_source, uploaded_at}; it is uploaded LAST
for each module, so a folder without inputs.json is incomplete. Local staging (hard links) lives in
.codex_jobs/_batch/colab_inputs/<key>/. Re-running is safe: rclone skips files already in Drive with the same size/hash.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tools' / 'pixal3d_pipeline'))
import convert_list as cl          # noqa: E402
import pixal3d_backend as pb       # noqa: E402

CONFIG = json.loads((Path(__file__).with_name('config.json')).read_text(encoding='utf-8')) if Path(__file__).with_name('config.json').is_file() else {}
REMOTE = f"{CONFIG.get('rclone_remote', 'gdrive_colab')}:{CONFIG.get('remote_root', 'pixal3d_colab')}/inputs"
STAGING = ROOT / '.codex_jobs' / '_batch' / 'colab_inputs'
VIEWS = ('front', 'front_three_quarter', 'back', 'back_three_quarter')


def key_for(set_id, job_id, race, module):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', f'{set_id}__{job_id}__{race}__{module}')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def modules(only_eligible):
    """[(job dict, race, module, views_dir)] in the worker's order (eligible jobs first)."""
    jobs = cl.pending_jobs(ROOT)
    eligible = [j['job'] for j in cl.eligible_jobs(ROOT)]
    order = {name: i for i, name in enumerate(eligible)}
    jobs.sort(key=lambda j: (order.get(j['job'], len(order)), j['job']))
    for job in jobs:
        if only_eligible and job['job'] not in order:
            continue
        record = cl._record(ROOT / job['stage'] / job['job'])
        if record is None:
            continue
        for race, module in cl._unconverted(ROOT, record):
            yield job, record, race, module, ROOT / job['stage'] / job['job'] / race / module


def stage_module(job, record, race, module, views_dir):
    key = key_for(record.get('set') or job['set'], record.get('job_id') or job['job'].split('--', 1)[1], race, module)
    dest = STAGING / key
    tpath, note = pb.find_transforms(views_dir)
    transforms = pb.select_frames(json.loads(Path(tpath).read_text(encoding='utf-8')), views_dir)
    dest.mkdir(parents=True, exist_ok=True)
    files = {}
    for frame in transforms['frames']:
        src = Path(views_dir) / frame['file_path']
        pb.check_png(src)
        target = dest / frame['file_path']
        if not (target.exists() and target.stat().st_size == src.stat().st_size and target.stat().st_mtime >= src.stat().st_mtime):
            if target.exists():
                target.unlink()
            try:
                os.link(src, target)
            except OSError:
                shutil.copy2(src, target)
        files[frame['file_path']] = {'bytes': target.stat().st_size, 'sha256': sha256(target)}
    (dest / 'transforms.json').write_text(json.dumps(transforms, indent=1), encoding='utf-8')
    files['transforms.json'] = {'bytes': (dest / 'transforms.json').stat().st_size, 'sha256': sha256(dest / 'transforms.json')}
    meta = {'key': key, 'job': job['job'], 'stage': job['stage'], 'race': race, 'module': module, 'files': files,
            'transforms_source': f'{Path(tpath).relative_to(ROOT).as_posix()} ({note})'}
    return key, dest, meta


def rclone(args, **kw):
    return subprocess.run(['rclone', *args], **kw)


def markers_only():
    """Write inputs.json for every staged module whose files are complete in Drive (sizes match), skipping finished ones."""
    listing = rclone(['lsjson', REMOTE, '-R', '--files-only', '--no-mimetype', '--no-modtime'], capture_output=True, text=True)
    if listing.returncode:
        print(f'rclone lsjson failed: {listing.stderr[-300:]}', flush=True)
        return listing.returncode
    remote = {e['Path']: e['Size'] for e in json.loads(listing.stdout or '[]')}
    todo = []
    for job, record, race, module, views_dir in modules(False):
        try:
            key, dest, meta = stage_module(job, record, race, module, views_dir)
        except Exception as error:
            print(f'SKIP {job["job"]}/{race}/{module}: {error}', flush=True)
            continue
        if f'{key}/inputs.json' in remote:
            continue
        if all(remote.get(f'{key}/{name}') == info['bytes'] for name, info in meta['files'].items() if name != 'transforms.json') \
                and f'{key}/transforms.json' in remote:
            meta['uploaded_at'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
            (dest / 'inputs.json').write_text(json.dumps(meta, indent=1), encoding='utf-8')
            todo.append(key)
    print(f'{len(todo)} modules complete in Drive without a marker', flush=True)
    if not todo:
        return 0
    markers = STAGING / '_markers_partial.txt'
    markers.write_text('\n'.join(f'{k}/inputs.json' for k in todo), encoding='utf-8')
    run = rclone(['copy', str(STAGING), REMOTE, '--files-from', str(markers), '--transfers', '4', '--retries', '10', '-q'])
    print(f'markers uploaded: {len(todo)} (rclone exit {run.returncode})', flush=True)
    return run.returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--only-eligible', action='store_true')
    ap.add_argument('--transfers', type=int, default=4)
    ap.add_argument('--bwlimit', default=None)
    ap.add_argument('--markers-only', action='store_true',
                    help='only upload inputs.json for modules whose files are all in Drive with the right sizes (safe while an upload runs)')
    args = ap.parse_args(argv)
    if args.markers_only:
        return markers_only()
    STAGING.mkdir(parents=True, exist_ok=True)
    staged = []
    for job, record, race, module, views_dir in modules(args.only_eligible):
        try:
            staged.append(stage_module(job, record, race, module, views_dir))
        except Exception as error:     # one broken module must not stop the batch
            print(f'SKIP {job["job"]}/{race}/{module}: {error}', flush=True)
    total = sum(f['bytes'] for _, _, m in staged for f in m['files'].values())
    print(f'{len(staged)} modules staged, {total / 1e6:.1f} MB -> {REMOTE}', flush=True)
    if args.dry_run:
        return 0
    have = set(rclone(['lsf', REMOTE, '--dirs-only', '-R', '--max-depth', '1'], capture_output=True, text=True).stdout.split())
    done_marker = set(line.split('/')[0] for line in rclone(['lsf', REMOTE, '-R', '--include', 'inputs.json'],
                                                             capture_output=True, text=True).stdout.split())
    extra = ['--transfers', str(args.transfers), '--checkers', '8', '--retries', '10', '--low-level-retries', '20',
             '--timeout', '120s', '--stats', '60s', '--stats-one-line', '-v']
    if args.bwlimit:
        extra += ['--bwlimit', args.bwlimit]
    # one rclone call for all images (parallel transfers), then the per-module inputs.json markers
    todo = [k for k, _, _ in staged if k not in done_marker]
    print(f'{len(staged) - len(todo)} already complete in Drive, uploading {len(todo)}', flush=True)
    if todo:
        listfile = STAGING / '_files.txt'
        listfile.write_text('\n'.join(f'{k}/{name}' for k, _, m in staged if k in todo for name in m['files']), encoding='utf-8')
        run = rclone(['copy', str(STAGING), REMOTE, '--files-from', str(listfile), *extra])
        if run.returncode:
            print(f'rclone copy exited {run.returncode}; re-run to resume', flush=True)
            return run.returncode
        for key, dest, meta in staged:
            if key not in todo:
                continue
            meta['uploaded_at'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
            (dest / 'inputs.json').write_text(json.dumps(meta, indent=1), encoding='utf-8')
        markers = STAGING / '_markers.txt'
        markers.write_text('\n'.join(f'{k}/inputs.json' for k in todo), encoding='utf-8')
        run = rclone(['copy', str(STAGING), REMOTE, '--files-from', str(markers), *extra])
        if run.returncode:
            print(f'rclone copy (markers) exited {run.returncode}; re-run to resume', flush=True)
            return run.returncode
    print(f'DONE {len(staged)} modules in {REMOTE}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
