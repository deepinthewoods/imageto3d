"""Run the conversion processing stage of ONE module on a Colab CPU runtime, with convert_job.py's own functions (REDUCE.md).

  python reduce_runner.py <job.json>

Runs inside the code snapshot (reduce_code.py) extracted at /content/r3d/code/<hash>/imageto3d/ (ROOT), on the module folder
ROOT/<job.module_rel>/ that the worker filled with source.glb and the job's inputs. The steps and their arguments are exactly what
convert_job.py runs locally (it decided them and put them in the job's `spec`): convert_job.reduce_command (reduce_model.py in
Blender), then convert_job.colour_lod_step (colour_lod.py: the colour-guided levels 0p8c / 0p4c / 0p2c / 0p1c, user 2026-11-29: always made
with the standard ones, where the reduction runs; switched by the spec's `colour_lod` {enabled, levels}, else the snapshot's config.json).
Split / align / fit / winding are not pre-processed (user, 2026-11-27; they run after the LOD is chosen). Writes
<module>/colab_reduce_steps.json = {steps: [reduce, colour_lod], colour_lod {status done|failed|skipped, levels, seconds, warnings, error?,
where: colab}, timings {reduce_s, colour_lod_s, total_s}, host {cpus, ram_gb, python, blender, max_child_rss_mb}, remote_root, code}.
Exit 0 when the reduction worked (a colour LOD failure is only recorded; convert_job then makes the levels on the PC), 1 otherwise.

Environment (set by the worker): BLENDER (the Linux Blender 5.0.1), SEGMENT_FIRST_PYTHON (the venv python, numpy + scipy + Pillow).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'tools' / 'tripo_pipeline'))


def host_info():
    info = {'cpus': os.cpu_count(), 'python': sys.version.split()[0]}
    try:
        with open('/proc/meminfo', encoding='utf-8') as handle:
            for line in handle:
                if line.startswith('MemTotal:'):
                    info['ram_gb'] = round(int(line.split()[1]) / 2**20, 1)
    except OSError:
        pass
    return info


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    job = json.loads(Path(argv[0]).read_text(encoding='utf-8'))
    spec = job['spec']
    import convert_job as cj   # noqa: E402  (ROOT of convert_job = this snapshot)
    out = ROOT / job['module_rel']
    source = out / 'source.glb'
    if not source.is_file():
        print(f'reduce_runner: {source} is missing', flush=True)
        return 1
    timings, started = {}, time.time()
    reduce = spec.get('reduce') or {}
    command = cj.reduce_command(source, out / 'reduced', separable=bool(reduce.get('separable')),
                                piece_colours=bool(reduce.get('piece_colours')), omit_views=tuple(reduce.get('omit_views') or ()),
                                wearable_method=reduce.get('wearable_method'), knee_cops=bool(reduce.get('knee_cops')),
                                feature_labels=reduce.get('feature_labels'))
    print(f'== {spec.get("key")}: reduce (Colab CPU)', flush=True)
    print('   ' + ' '.join(command), flush=True)
    run = subprocess.run(command, cwd=cj.ROOT)
    timings['reduce_s'] = round(time.time() - started, 1)
    manifest = out / 'reduced' / 'manifest.json'
    if run.returncode != 0 or not manifest.is_file():
        print(f'reduce_runner: reduce_model.py exited {run.returncode}; manifest {"present" if manifest.is_file() else "missing"}', flush=True)
        return 1
    # ONLY the reduction runs here (user, 2026-11-27): split / align / fit / winding run later on the LOD the user picks
    # ... plus the colour-guided levels (user, 2026-11-29: always made with the standard ones, in the same place). Never fails the job:
    # the record goes home in colab_reduce_steps.json and convert_job makes whatever is missing locally.
    colour_started = time.time()
    try:
        wanted = spec.get('colour_lod') if isinstance(spec.get('colour_lod'), dict) else None   # absent: a module staged by older code
        enabled, levels = cj.colour_lod_config()
        if wanted is not None:
            enabled = wanted.get('enabled', True) is not False
            levels = [lv for lv in (wanted.get('levels') or []) if cj.lod_levels.is_colour(lv)] or levels
        if enabled:
            print(f'== {spec.get("key")}: colour LODs {",".join(levels)} (Colab CPU)', flush=True)
            colour = cj.colour_lod_step(out, spec.get('module') or out.name, levels, where='colab')
            print(f'== {spec.get("key")}: colour LODs {colour.get("status")} ({colour.get("error") or ", ".join(colour.get("levels") or {})})',
                  flush=True)
        else:
            colour = {'status': 'skipped', 'why': 'switched off (--no-colour-lod or config.json colour_lod.enabled false)', 'where': 'colab'}
    except Exception as error:  # noqa: BLE001
        colour = {'status': 'failed', 'levels': {}, 'warnings': [], 'where': 'colab', 'error': f'{type(error).__name__}: {error}'[:400]}
        print(f'reduce_runner: colour LOD step failed ({colour["error"]}); the reduction is intact', flush=True)
    timings['colour_lod_s'] = round(time.time() - colour_started, 1)
    timings['total_s'] = round(time.time() - started, 1)
    blender = os.environ.get('BLENDER', '')
    try:
        import resource   # the largest descendant's peak RSS (Blender / the numpy steps), Linux KB
        peak = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024)
    except (ImportError, OSError):
        peak = None
    record = {'steps': ['reduce'] + (['colour_lod'] if colour.get('status') != 'skipped' else []), 'colour_lod': colour, 'timings': timings,
              'host': {**host_info(), 'blender': blender, 'max_child_rss_mb': peak}, 'remote_root': str(ROOT).replace('\\', '/'), 'code': job.get('code'),
              'rid': job.get('rid'), 'finished_at': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    (out / 'colab_reduce_steps.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(f'== {spec.get("key")}: done in {timings["total_s"]:.0f} s ({json.dumps(timings)})', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
