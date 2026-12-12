#!/usr/bin/env python3
"""Post-select step: the work that follows the user's LOD choice in the preview app's 3D tab (user decisions 2026-11-27).

    python tools/tripo_pipeline/post_select.py <module_dir> --lod 0p4 [--force] [--expect-source-sha256 HEX]
    python tools/tripo_pipeline/post_select.py module <module_dir> --lod 0p4 --out <layers dir> [--expect-source-sha256 HEX] [--cpu] [--force]
                                                                                              [--mirror none|left[:snap[:hand_join]]|right[:snap]]
                                                                                              [--arm-align hand] [--stitch-pack]

A conversion now ends after reduce_model.py (three labelled LODs, the cut wearable, evidence; convert_job.py, config.json `post_reduce.defer`):
split / align / fit / winding are no longer run on every LOD. When the user approves a set in the 3D tab, the layer task of each unit runs the
second form (the v2 dispatcher's command): this step for the chosen LOD, then tools/layers/build.py on the BUILD SOURCE (its stdout passed
through, so the last stdout line is the build's result JSON as before).

DEFAULTS ARE NEVER REWRITTEN (user rule 2026-11-27). The module folder keeps what the conversion made: wearcut/prep + labels.npz, the labelled
LODs and their _colors.npz, the wearables, segment_first/ and pieces/, fit/. Two cases:

* no label edits for the LOD: the step only CREATES the level's outputs that are still missing in the module folder (a deferred conversion:
  split, align_body + body_fit, winding of the new files); a level whose outputs exist (modules converted before 2026-11-27) is `existing`.
  Build source = the module folder.
* label edits (`reduced/label_edits/lod_<lv>.json` with a non-empty `faces`, label_edits.edits_active; painted in the 3D tab): everything is
  made in the SHADOW module `<project>/post_select/lod_<lv>/<set>/<job>/<race>/<module>/` (label_edits.shadow_dir; outside models/, git-ignored,
  the same last four path parts): copies of the manifest, the LOD's _colors.npz, the default wearable and the high-poly preps; the labelled LOD
  rewritten there with the edited roles (label_edits.write_edited_glb, same triangle order; with KNIFE CUTS in the edit file, user 2026-12-04,
  the shadow's LOD is the cut EFFECTIVE mesh of mesh_cuts.py and the per-GLB-face arrays of its _colors.npz are expanded by the parent face,
  label_edits.expand_colors_npz, so the layer build and every step below get exactly the cut borders; with faces painted `remove`, user
  2026-12-05, the shadow's LOD is the FINAL mesh of label_edits.removal: those faces deleted and every hole closed by mesh_remove.py, the
  sidecar expanded the same way, and the shadow's high-poly preps lose the matching faces, label_edits.remove_from_prep); the wearable of the level cut again with the edits
  transferred to the high-poly labels (`wearcut_blender.py reedit`, wearcut.py --label-edits: the shadow's wearcut/labels.npz is the edited copy);
  segment-first / per-face split with the same edits; align_body (evidence = the shadow's prep + edited labels) + body_fit; winding. Build source
  = the shadow. Undo = clear the edits: the build source is the module folder again, nothing to re-run. A changed edit file rebuilds the shadow
  (the previous one is moved to `<project>/post_select/_superseded/<time>/`).

The pinned file (`--expect-source-sha256`, the 3D approval's digest of the DEFAULT reduced/lod_error_<lv>.glb) is checked first. Record:
`<module>/post_select/lod_<lv>.json` (key = VERSION + source sha256 + edits sha256; steps, timings, warnings, build_source, shadow), log beside
it, plus `.tripo-job.json` module_conversion.<race>/<module>.post_select.<lv>. A run with the same key whose outputs exist is `current`.
Wearable, split and winding failures are warnings; a failed alignment fails the step (the layer build needs fit/align.json).

MIRROR (user 2026-11-29): an outfit unit's Mirror choice (`<module_dir>/mirror_choice.json`, written by the 3D tab; tools/layers/
outfit_mirror.py) is passed to the layer build as `--mirror <side>:<snap>[:<hand_join>]` (`--mirror` here overrides the file: scratch builds). It is applied
ONCE, in the layer build, on the build source, i.e. AFTER the label edits; nothing this step makes (wearable, split, align, fit) is mirrored.

The last stdout line is a JSON object: {"status": "ok"|"current"|"existing", "post_select": ...} (first form) or the build's result (second
form); a failure prints {"status": "failed", "error": "post-select: ...", "retryable": bool}. Child output is echoed prefixed "[step] ".
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import label_edits  # noqa: E402
import lod_levels  # noqa: E402
import portable  # noqa: E402

VERSION = 'post-select-20261127b'
LEVELS = lod_levels.ALL            # the standard levels and the colour levels (0p4c ..., colour_lod.py)
OK_STATES = ('done', 'done_with_warnings', 'existing')
SKIP_SUFFIXES = ('__tripo_body.glb', '__tripo_body_aligned.glb')
BUILD_PY = ROOT / 'tools' / 'layers' / 'build.py'


class StepFailed(RuntimeError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


def stamp():
    return datetime.datetime.now().strftime('%Y%m%d-%H%M%S')


def rel(path):
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, indent=1, default=str) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def record_path(module_dir, lod):
    return Path(module_dir) / 'post_select' / f'lod_{lod}.json'


def cj():
    """convert_job.py as a library (split-method rules, interpreters, Blender path, record lock); imported on first use."""
    import convert_job
    return convert_job


def say(text):
    print(text, flush=True)


def run_streamed(command, log, tag, env=None):
    """Run `command` from ROOT; every output line goes to `log` and, prefixed `[tag] `, to our stdout (the app's heartbeat; a child's JSON line
    never becomes this process's verdict). RuntimeError with the log tail on a non-zero exit."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'a', encoding='utf-8', errors='replace') as handle:
        handle.write(f'--- {now_iso()} {" ".join(map(str, command))}\n')
        handle.flush()
        proc = subprocess.Popen([str(c) for c in command], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        tail = []
        for raw in proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip()
            handle.write(line + '\n')
            handle.flush()
            say(f'[{tag}] {line}')
            tail = (tail + [line])[-6:]
        code = proc.wait()
    if code != 0:
        raise RuntimeError(f'{tag} exited {code} (log {rel(log)}): {" | ".join(tail)}')
    return log


# ----------------------------------------------------------------------------------------------- module facts

def job_dir(module_dir):
    """The pipeline folder of the module's job (processing/, completed/, ...), or None."""
    import rewear
    record = rewear.job_record_path(module_dir)
    return record.parent if record else None


def job_record(module_dir):
    import rewear
    path = rewear.job_record_path(module_dir)
    return read_json(path) if path else None


def split_method(module_dir):
    """(method, why): what the conversion recorded (module_conversion.<race>/<module>.split.requested), else convert_job.choose_split_method
    from the job's records (piece_colours / separable)."""
    module_dir = Path(module_dir)
    race, module = module_dir.parent.name, module_dir.name
    if module != 'body_armor':
        return 'none', f'{module} has no rigid piece split'
    entry = ((job_record(module_dir) or {}).get('module_conversion') or {}).get(f'{race}/{module}') or {}
    split = entry.get('split') or {}
    if split.get('requested') in ('segment-first', 'per-face', 'none'):
        return split['requested'], split.get('why') or 'recorded by the conversion'
    job = job_dir(module_dir)
    if job is None:
        return 'none', 'no job record found'
    c = cj()
    return c.choose_split_method(None, module, c.job_is_piece_colours(job, race, module), c.job_is_separable(job, race, module))


def feature_spec(module_dir):
    """The feature label spec the reduction applied (manifest wearable.feature_labels.spec), else None."""
    man = read_json(Path(module_dir) / 'reduced' / 'manifest.json') or {}
    return ((man.get('wearable') or {}).get('feature_labels') or {}).get('spec')


def wearable_method(module_dir, lod):
    if lod_levels.is_colour(lod):          # a colour level's record is reduced/colour_lods.json, never the manifest
        return lod_levels.level_info(Path(module_dir) / 'reduced', lod).get('wearable_method') or 'colour'
    man = read_json(Path(module_dir) / 'reduced' / 'manifest.json') or {}
    return ((man.get('levels') or {}).get(lod) or {}).get('wearable_method') or (man.get('wearable') or {}).get('method')


def align_has_level(module_dir, lod):
    rec = read_json(Path(module_dir) / 'fit' / 'align.json') or {}
    return lod in (rec.get('levels') or {})


def split_done(module_dir, lod, method):
    if method == 'none':
        return True
    import body_fit as bf
    return bf.pieces_dir(Path(module_dir), lod) is not None


def outputs_present(module_dir, lod, method):
    """The level's outputs exist: wearable, aligned + fitted wearable, fit/align.json covering the level, the rigid pieces when split."""
    red = Path(module_dir) / 'reduced'
    files = [red / f'lod_error_{lod}__wearable.glb', red / f'lod_error_{lod}__wearable_aligned.glb',
             red / f'lod_error_{lod}__wearable_aligned_fitted.glb', Path(module_dir) / 'fit' / 'align.json']
    return all(p.is_file() for p in files) and align_has_level(module_dir, lod) and split_done(module_dir, lod, method)


def offload_root():
    try:
        cfg = json.loads((HERE / 'config.json').read_text(encoding='utf-8-sig')).get('offload') or {}
    except (OSError, ValueError):
        return None
    dest = cfg.get('dest')
    return Path(portable.local_path(dest)) if dest else None


def find_input(module_dir, name):
    """A working file of the module: in the module folder, else its copy on the offload drive (offload_models.py), else None."""
    here = Path(module_dir) / name
    if here.is_file():
        return here
    dest = offload_root()
    try:
        tail = Path(module_dir).resolve().relative_to(ROOT / 'models')
    except ValueError:
        return None
    there = dest / tail / name if dest else None
    return there if there is not None and there.is_file() else None


def build_source(module_dir, lod):
    """Where the layer build reads the module at `lod`: the shadow while edits or Stage-2 cleanup are active, else the module folder."""
    if label_edits.edits_active(module_dir, lod) or label_edits.stage2_cleanup_active(module_dir, lod):
        return label_edits.shadow_dir(module_dir, lod)
    return Path(module_dir)


# ----------------------------------------------------------------------------------------------- steps

def prepare_shadow(module_dir, shadow, lod, method, edits, log, stage2_cleanup=False):
    """Fresh shadow module: copies of what the steps read, the labelled LOD rewritten with the edited roles (and optional Stage-2 mesh cleanup). Returns the record."""
    module_dir, shadow = Path(module_dir), Path(shadow)
    rec = {'dir': rel(shadow)}
    if shadow.exists():
        aside = shadow.parents[4] / '_superseded' / stamp() / Path(*shadow.parts[-5:])     # <project>/post_select/_superseded/<time>/lod_<lv>/...
        aside.parent.mkdir(parents=True, exist_ok=True)
        os.replace(shadow, aside)
        rec['previous_moved_to'] = rel(aside)
    names = ['reduced/manifest.json', f'reduced/lod_error_{lod}_colors.npz', f'reduced/lod_error_{lod}__wearable.glb',
             'wearcut/prep/prep.npz', 'wearcut/prep/prep.json', 'wearcut/plane.json', 'wearcut/palette.json']
    if lod_levels.is_colour(lod):
        names.append(f'reduced/{lod_levels.COLOUR_RECORD}')
    if method == 'segment-first':
        names += ['segment_first/prep/prep.npz', 'segment_first/prep/prep.json', 'segment_first/palette_used.json']
    copied, offloaded, missing = [], [], []
    for name in names:
        src = find_input(module_dir, name)
        if src is None:
            missing.append(name)
            continue
        dst = shadow / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        (offloaded if Path(src).resolve() != (module_dir / name).resolve() else copied).append(name)
    if any(n.endswith('prep.npz') for n in missing):          # a prep has to be rebuilt from the high-poly mesh: the shadow needs source.glb
        src = find_input(module_dir, 'source.glb')
        if src is not None:
            shutil.copy2(Path(src).resolve(), shadow / 'source.glb')
            copied.append('source.glb')
    rec.update(copied=copied, from_offload=offloaded, missing=missing)
    for required in ('reduced/manifest.json', f'reduced/lod_error_{lod}_colors.npz'):
        if required in missing:
            raise StepFailed(f'missing input: {rel(module_dir / required)}')
    import body_fit as bf
    src = label_edits.source_glb(module_dir, lod)
    roles = label_edits.edited_roles(label_edits.glb_roles(bf.Glb(src)), edits)
    cuts = (edits or {}).get('cuts')                      # knife cuts (mesh_cuts.py): the shadow's LOD is the EFFECTIVE mesh, its sidecar expanded by parent
    effective_faces = len(roles)
    # REMOVE (user 2026-12-05; mesh_remove.py): faces painted `remove` are deleted and the holes closed: the shadow's LOD is that FINAL mesh
    # (after the cuts and the role edits), its sidecar expanded by the parent face like a cut mesh's
    try:
        final = label_edits.removal(module_dir, lod, edits) if edits else None
    except Exception as error:  # noqa: BLE001
        raise StepFailed(f'invalid input: remove paint: {type(error).__name__}: {error}') from None
    if final is not None:
        if not len(final['roles']):
            raise StepFailed('invalid input: every face of the LOD is painted `remove`: nothing would be left to build')
        roles = final['roles']
    mesh = final or cuts
    cleanup_res = None
    if stage2_cleanup:
        try:
            cleanup_res = label_edits.apply_stage2_cleanup(module_dir, lod, roles, mesh=mesh)
        except Exception as error:  # noqa: BLE001
            raise StepFailed(f'stage2_cleanup failed: {type(error).__name__}: {error}') from None
        mesh = cleanup_res
        roles = cleanup_res['roles']
        say(f'post-select {lod}: stage2 cleanup: {cleanup_res["info"]["faces_before"]} -> {cleanup_res["info"]["faces_after"]} faces '
            f'(collapsed {cleanup_res["info"].get("edges_collapsed", 0)}, flipped {cleanup_res["info"].get("edges_flipped", 0)})')
    rec['primitives'] = label_edits.write_edited_glb(src, label_edits.source_glb(shadow, lod), roles, cuts=mesh)
    if mesh:
        try:
            expanded = label_edits.expand_colors_npz(shadow / 'reduced' / f'lod_error_{lod}_colors.npz', mesh)
        except label_edits.EditsError as error:
            raise StepFailed(f'invalid input: knife cuts / remove paint / cleanup: {error}') from None
        if cuts:
            rec['cuts'] = {'ops': len(cuts['ops']), 'source_faces': int(cuts['source_faces']), 'faces': effective_faces,
                           'mesh_sha256': cuts['mesh_sha256'], 'npz_expanded': expanded}
        if cleanup_res is not None:
            rec['stage2_cleanup'] = {**cleanup_res['info'], 'npz_expanded': expanded}
    if final is not None:
        if expanded is None:
            say(f'WARNING post-select {lod}: the colours npz does not describe the LOD GLB: its per-face arrays (body parts) are not carried '
                'to the mesh after the removal (they were not usable before either)')
        rec['remove'] = {**final['info'], 'npz_expanded': expanded, 'highpoly': remove_from_preps(module_dir, shadow, lod, edits, method)}
        say(f'post-select {lod}: remove paint: {final["info"]["removed"]} faces deleted, {final["info"]["holes"]} holes closed with '
            f'{final["info"]["fill_faces"]} faces' + (f', {final["info"]["trims"]} open trims' if final['info']['trims'] else ''))
    check = label_edits.glb_roles(bf.Glb(label_edits.source_glb(shadow, lod)))
    if check != list(roles):
        raise StepFailed('the edited LOD GLB does not carry the edited roles in face order')
    rec['faces'] = len(roles)
    return rec


def remove_from_preps(module_dir, shadow, lod, edits, method):
    """REMOVE on the high-poly meshes of a fresh shadow (label_edits.remove_from_prep): its copies of wearcut/prep and, for a segment-first
    split, segment_first/prep lose the faces that lie on a removed LOD face and get the holes closed, so the re-cut wearable, the rigid
    pieces and the alignment evidence follow the paint. Returns {<prep>: info | 'no high-poly face on the removed faces' | 'missing: ...'};
    a prep that is not in the shadow (rebuilt later from source.glb) cannot be changed here: that is said LOUDLY (a warning of the step)."""
    out = {}
    transfer = None
    for name in ['wearcut/prep'] + (['segment_first/prep'] if method == 'segment-first' else []):
        prep = Path(shadow) / name
        if not (prep / 'prep.npz').is_file():
            out[name] = 'missing: the removed faces stay in what is made from this high-poly mesh'
            say(f'WARNING post-select {lod}: remove paint: {name}/prep.npz is not in the shadow: the removed faces stay in what is made from it')
            continue
        try:
            transfer = transfer or label_edits.HighpolyTransfer(module_dir, lod, edits)
            info = label_edits.remove_from_prep(prep, transfer)
        except Exception as error:  # noqa: BLE001  (the labelled LOD, which the layers are built from, is already right)
            out[name] = f'failed: {type(error).__name__}: {error}'[:300]
            say(f'WARNING post-select {lod}: remove paint: {name}: {out[name]}')
            continue
        out[name] = info or 'no high-poly face on the removed faces'
    return out


def colour_wearable_step(module_dir, work, lod, log):
    """A colour level with edits: its wearable is the EDITED level's garment faces + the module's pairing (colour_lod.py --edited-wearable,
    which also writes the shadow's wearcut/labels.npz with the edits for the alignment). Returns the step record; raises on failure."""
    run_streamed([cj().segment_first_python(), '-X', 'utf8', str(HERE / 'colour_lod.py'), str(module_dir), '--edited-wearable', str(work), '--lod', lod],
                 log, 'wearable')
    status, detail = 'failed', 'no result line'
    try:
        last = [ln for ln in Path(log).read_text(encoding='utf-8', errors='replace').splitlines() if ln.startswith('{')][-1]
        res = json.loads(last)
        status, detail = res.get('status'), res.get('error') or ''
    except (OSError, ValueError, IndexError):
        res = {}
    if status != 'ok':
        raise RuntimeError(f'colour_lod.py --edited-wearable: {status} {detail}'[:600])
    rec = res.get('wearable') or {}
    return {'status': 'done', 'recut': True, 'method': 'colour', 'seconds': rec.get('seconds'), 'label_edits': rec.get('label_edits'),
            'triangles': rec.get('triangles'), 'warnings': rec.get('warnings') or []}


def wearable_step(work, lod, edits_file, log):
    """Re-cut the level's wearable in the shadow (wearcut_blender.py reedit). Returns the step record; raises on failure."""
    blender = portable.default_blender()
    command = [blender, '-b', '--factory-startup', '-t', '3', '--python-exit-code', '1', '--python', str(HERE / 'wearcut_blender.py'), '--',
               'reedit', str(work), '--lod', lod, '--edits', str(edits_file)]
    run_streamed(command, log, 'wearable')
    man = read_json(Path(work) / 'reduced' / 'manifest.json') or {}
    rec = (man.get('label_edits') or {}).get(lod) or {}
    if rec.get('status') != 'done':
        raise RuntimeError(f'the re-cut fell back: {rec.get("fallback_reason")}')
    return {'status': 'done', 'recut': True, 'method': rec.get('method'), 'seconds': rec.get('seconds'), 'label_edits': rec.get('label_edits')}


def segment_first_step(work, lod, edits_file, spec, log):
    """segment_first at this level (prep built when missing, like convert_job.segment_first_split). Returns the output folder."""
    c = cj()
    work = Path(work)
    module = work.name
    sf = work / 'segment_first'
    prep = sf / 'prep'
    if not (prep / 'prep.npz').exists():
        manifest = read_json(work / 'reduced' / 'manifest.json') or {}
        sf.mkdir(parents=True, exist_ok=True)
        command = [c.BLENDER, '-b', '-t', '6', '--python', str(HERE / 'segment_first_prep.py'), '--', str(work / 'source.glb'), str(prep),
                   '--module', module]
        if manifest.get('cameras'):
            command += ['--cameras', manifest['cameras']]
        if manifest.get('regions'):
            command += ['--regions', manifest['regions']]
        cops = manifest.get('knee_cops') or {}
        if cops.get('enabled'):
            command += ['--knee-cops', '--knee-cop-band', str(cops['band_fraction'])]
            if cops.get('above_fraction') is not None:
                command += ['--knee-cop-above', str(cops['above_fraction'])]
        if manifest.get('omit_views'):
            command += ['--omit-views', ','.join(manifest['omit_views'])]
        if manifest.get('palette'):
            write_json(sf / 'palette_used.json', manifest['palette'])
            command += ['--palette', str(sf / 'palette_used.json')]
        run_streamed(command, log, 'split prep')
        if not (prep / 'prep.npz').exists():
            raise RuntimeError('segment_first_prep.py wrote no prep.npz')
    command = [c.segment_first_python(), str(HERE / 'segment_first.py'), str(work), str(sf), '--reduced', str(work / 'reduced'),
               '--source', str(work / 'source.glb'), '--prep-dir', str(prep), '--levels', lod]
    command += ['--feature-labels', spec] if spec else []
    command += ['--label-edits', str(edits_file)] if edits_file else []
    run_streamed(command, log, 'split')
    if not (sf / 'pieces' / 'pieces.json').exists():
        raise RuntimeError('segment_first.py wrote no pieces/pieces.json')
    return sf


def per_face_step(work, lod, log):
    c = cj()
    work = Path(work)
    try:
        python = c.segment_first_python()
    except FileNotFoundError:
        python = sys.executable
    run_streamed([python, str(HERE / 'split_pieces.py'), str(work / 'reduced'), '--module', work.name, '--rigid', 'auto', '--levels', lod],
                 log, 'split per-face')
    if not (work / 'pieces' / 'pieces.json').exists():
        raise RuntimeError('split_pieces.py wrote no pieces/pieces.json')
    return work / 'pieces'


def split_step(work, lod, method, why, edits_file, spec, log):
    """Split at this level when it is not split yet (in a fresh shadow it never is); never raises, never moves or rewrites existing outputs."""
    work = Path(work)
    rec = {'requested': method, 'method': method, 'why': why}
    if method == 'none':
        return {**rec, 'status': 'skipped'}
    if split_done(work, lod, method):
        return {**rec, 'status': 'kept', 'note': 'the level is already split'}
    for folder in (work / 'segment_first' / 'pieces', work / 'pieces'):
        if (folder / 'pieces.json').exists():
            return {**rec, 'status': 'failed', 'error': f'{rel(folder)} exists without this level: not overwritten (split it by hand)'}
    if edits_file:
        rec['label_edits'] = rel(edits_file)
    try:
        if method == 'segment-first':
            try:
                rec['outputs'] = rel(segment_first_step(work, lod, edits_file, spec, log))
                rec['status'] = 'done'
            except Exception as error:  # noqa: BLE001  the fallback, like convert_job.split_step
                rec['fallback_reason'] = f'segment-first failed: {error}'[:600]
                say(f'WARNING post-select split: {rec["fallback_reason"][:300]}; falling back to split_pieces --rigid auto')
                rec['method'], rec['status'] = 'per-face', 'fallback'
                rec['outputs'] = rel(per_face_step(work, lod, log))
        else:
            rec['outputs'] = rel(per_face_step(work, lod, log))
            rec['status'] = 'done'
    except Exception as error:  # noqa: BLE001
        rec['status'], rec['error'] = 'failed', str(error)[:600]
    return rec


def status_since(log, start, tag):
    """(status, detail) of the last `<tag> <status> ...` line written to `log` after byte offset `start`."""
    status, detail = 'failed', 'no status line'
    try:
        with open(log, 'rb') as handle:
            handle.seek(start)
            lines = handle.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return status, detail
    for line in lines:
        words = line.split(None, 2)
        if len(words) >= 2 and words[0] == tag:
            status, detail = words[1], (words[2] if len(words) > 2 else '')
    return status, detail


def align_step(work, lod, force, log):
    """align_body.py + body_fit.py --source aligned at this level. Raises StepFailed when the alignment fails."""
    c = cj()
    work = Path(work)
    python = c.segment_first_python()
    rec = {}
    log = Path(log)
    start = log.stat().st_size if log.is_file() else 0
    run_streamed([python, str(HERE / 'align_body.py'), str(work), '--levels', lod] + (['--force'] if force else []), log, 'align')
    status, detail = status_since(log, start, 'ALIGN_BODY')
    rec['align'] = {'status': status, **({'detail': detail[:300]} if detail and status not in ('done', 'fresh') else {})}
    align_json = work / 'fit' / 'align.json'
    if status not in ('done', 'fresh') or not align_json.is_file():
        raise StepFailed(f'align_body.py: {status} {detail[:300]}')
    data = read_json(align_json) or {}
    residuals = data.get('residuals') or {}
    rec['align'].update(residual_mm={'before': (residuals.get('current') or {}).get('mean_mm'), 'after': (residuals.get('stage12') or {}).get('mean_mm')},
                        warnings=len(data.get('warnings') or []))
    summary_dir = tempfile.mkdtemp(prefix='post_select_fit_')
    try:
        start = log.stat().st_size
        try:
            run_streamed([python, str(HERE / 'body_fit.py'), str(work), '--source', 'aligned', '--levels', lod,
                          '--summary', str(Path(summary_dir) / 'summary.json')] + (['--force'] if force else []), log, 'fit')
            status, detail = status_since(log, start, 'BODY_FIT')
        except RuntimeError as error:
            status, detail = 'failed', str(error)
    finally:
        shutil.rmtree(summary_dir, ignore_errors=True)
    rec['fit'] = {'status': status, **({'detail': detail[:300]} if detail and status not in ('done', 'fresh') else {})}
    fit_json = work / 'fit' / 'body_fit_aligned.json'
    if status in ('done', 'fresh', 'warnings') and fit_json.is_file():
        row = ((read_json(fit_json) or {}).get('levels') or {}).get(lod) or {}
        wear = row.get('wearable') or {}
        rec['fit']['level'] = {'poke_after_cm2': ((wear.get('push') or {}).get('poke_residual') or {}).get('area_cm2'),
                               'max_displacement_mm': (wear.get('displacement') or {}).get('max_mm')}
    rec['status'] = 'done' if status in ('done', 'fresh', 'warnings') else 'done_fit_failed'
    return rec


def level_glbs(work, lod):
    """The level's DERIVED GLBs fix_winding turns: wearables (+ aligned / fitted copies) and rigid pieces; never lod_error_<lod>.glb."""
    work = Path(work)
    out = sorted(p for p in (work / 'reduced').glob(f'lod_error_{lod}__*.glb') if not p.name.endswith(SKIP_SUFFIXES))
    for sub in ('segment_first/pieces', 'pieces'):
        d = work / sub
        if d.is_dir():
            for folder in sorted(d.glob(f'lod_{lod}*')):
                if folder.is_dir():
                    out += sorted(folder.glob('*.glb'))
    return [p for p in out if p.is_file()]


def winding_step(work, lod):
    """fix_winding.check_glb / apply_glb on the level's derived GLBs (originals kept as .prewinding); never raises."""
    rec = {'status': 'failed'}
    try:
        import fix_winding
        rep = {}
        for p in level_glbs(work, lod):
            try:
                g, masks, info = fix_winding.check_glb(p)
                if info.get('flipped'):
                    fix_winding.apply_glb(p, g, masks)
                    info['fixed'] = True
            except Exception as error:  # noqa: BLE001
                info = {'error': f'{type(error).__name__}: {error}'}
            rep[rel(p)] = info
        rec = {'status': 'done', 'glbs': len(rep), 'glbs_fixed': sum(1 for v in rep.values() if v.get('fixed')),
               'faces_fixed': sum(v.get('flipped', 0) for v in rep.values() if v.get('fixed')),
               'pieces_needing_review': sum(v.get('pieces_needing_review', 0) for v in rep.values())}
        errors = [k for k, v in rep.items() if v.get('error')]
        if errors:
            rec['errors'] = errors[:5]
    except Exception as error:  # noqa: BLE001
        rec['error'] = str(error)[:300]
    return rec


# ----------------------------------------------------------------------------------------------- the whole step

class ModuleLock:
    """<module>/post_select/.lock with our pid (exclusive create); a lock whose pid is dead is taken over."""

    def __init__(self, module_dir):
        self.path = Path(module_dir) / 'post_select' / '.lock'

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding='utf-8').strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if pid and portable.pid_alive(pid):
                    raise StepFailed(f'another post-select run (pid {pid}) is busy with this module', retryable=True) from None
                self.path.unlink(missing_ok=True)
        raise StepFailed('could not take the post-select lock (busy)', retryable=True)

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def run(module_dir, lod, force=False, expect_source_sha256=None):
    """The post-select step of one module at `lod`. Returns the record (also in <module>/post_select/lod_<lod>.json) with `result` and
    `build_source`; raises StepFailed on a failure that must stop the layer build."""
    module_dir = Path(module_dir).resolve()
    if lod not in LEVELS:
        raise StepFailed(f'invalid input: lod {lod!r} must be one of {LEVELS}')
    if not (module_dir / 'reduced' / 'manifest.json').is_file():
        raise StepFailed(f'missing input: {rel(module_dir)}/reduced/manifest.json')
    src = label_edits.source_glb(module_dir, lod)
    if not src.is_file():
        raise StepFailed(f'missing input: {rel(src)}')
    source_sha = label_edits.file_sha256(src)
    if expect_source_sha256 and source_sha != expect_source_sha256:
        raise StepFailed('source changed: the LOD GLB is not the one the 3D approval pinned (send the set back to 3D)')
    with ModuleLock(module_dir):
        return _run_locked(module_dir, lod, force, source_sha)


def _run_locked(module_dir, lod, force, source_sha):
    t0 = time.monotonic()
    path = record_path(module_dir, lod)
    prev = read_json(path)
    active = label_edits.edits_active(module_dir, lod)
    cleanup = label_edits.stage2_cleanup_active(module_dir, lod)
    shadow_mode = active or cleanup
    edits = None
    if active:
        try:
            edits = label_edits.load(module_dir, lod)
        except label_edits.EditsError as error:
            raise StepFailed(f'invalid input: label edits: {error}') from None
    work = label_edits.shadow_dir(module_dir, lod) if shadow_mode else module_dir
    method, why = split_method(module_dir)
    key = {'version': VERSION, 'source_sha256': source_sha, 'edits_sha256': edits['sha256'] if edits else None}
    if cleanup:
        key['stage2_cleanup'] = True
    if not force and prev and prev.get('status') in OK_STATES and prev.get('key') == key and outputs_present(work, lod, method):
        say(f'post-select {lod}: current ({prev.get("status")} {prev.get("finished")})')
        return {**prev, 'result': 'current', 'build_source': str(work)}
    if not shadow_mode and outputs_present(module_dir, lod, method):
        record = {'version': VERSION, 'module': rel(module_dir), 'lod': lod, 'key': key, 'status': 'existing', 'finished': now_iso(),
                  'build_source': rel(module_dir), 'note': 'no label edits and the level outputs exist: nothing was run',
                  'split': {'method': method, 'why': why}}
        write_json(path, record)
        say(f'post-select {lod}: no edits, level outputs exist: kept')
        return {**record, 'result': 'existing', 'build_source': str(module_dir)}
    log = module_dir / 'post_select' / f'lod_{lod}.log'
    edits_file = label_edits.edits_path(module_dir, lod) if active else None
    record = {'version': VERSION, 'module': rel(module_dir), 'lod': lod, 'key': key, 'status': 'running', 'started': now_iso(), 'log': rel(log),
              'build_source': rel(work), 'shadow': rel(work) if shadow_mode else None,
              'edits': ({'file': rel(edits['path']), 'sha256': edits['sha256'], 'faces': len(edits['faces']), 'roles': edits['roles'],
                         'noop_faces': edits['noop'], 'cuts': len((edits.get('cuts') or {}).get('ops') or [])} if edits else None),
              'stage2_cleanup': bool(cleanup),
              'previous': ({k: prev.get(k) for k in ('status', 'finished', 'key')} if prev else None), 'warnings': [], 'timings_s': {}}
    write_json(path, record)
    try:
        t = time.monotonic()
        if shadow_mode:
            record['step'] = 'shadow'
            write_json(path, record)
            say(f'post-select {lod}: shadow module ({len(edits["faces"]) if edits else 0} edited faces, cleanup={cleanup}) at {rel(work)}')
            record['shadow_prep'] = prepare_shadow(module_dir, work, lod, method, edits, log, stage2_cleanup=cleanup)
            for name, value in (((record['shadow_prep'].get('remove') or {}).get('highpoly')) or {}).items():
                if isinstance(value, str) and value.startswith(('missing', 'failed')):
                    record['warnings'].append(f'remove paint not applied to the high-poly mesh {name} ({value[:160]})')
            record['step'] = 'wearable'
            write_json(path, record)
            try:
                if lod_levels.is_colour(lod):
                    record['wearable'] = colour_wearable_step(module_dir, work, lod, log)
                    record['warnings'] += [f'wearable: {w}'[:300] for w in record['wearable'].pop('warnings', [])]
                elif active:
                    record['wearable'] = wearable_step(work, lod, edits_file, log)
                else:
                    record['wearable'] = {'status': 'kept', 'method': wearable_method(module_dir, lod)}
            except Exception as error:  # noqa: BLE001  the shadow keeps a copy of the default wearable
                record['wearable'] = {'status': 'failed', 'error': str(error)[:600]}
                record['warnings'].append(f'wearable re-cut failed, the default wearable is used: {str(error)[:200]}')
        else:
            record['wearable'] = {'status': 'kept', 'method': wearable_method(module_dir, lod)}
        record['timings_s']['wearable'] = round(time.monotonic() - t, 1)
        if active and wearable_method(work, lod) == 'faces':
            record['warnings'].append('the level wearable is a faces wearable (the cut fell back): it does not carry the edits')
        record['step'] = 'split'
        write_json(path, record)
        t = time.monotonic()
        record['split'] = split_step(work, lod, method, why, edits_file, feature_spec(module_dir), log)
        record['timings_s']['split'] = round(time.monotonic() - t, 1)
        if record['split']['status'] == 'failed':
            record['warnings'].append(f'split failed: {record["split"].get("error", "")[:200]}')
        elif record['split']['status'] == 'fallback':
            record['warnings'].append('segment-first failed, per-face split used')
        record['step'] = 'align'
        write_json(path, record)
        t = time.monotonic()
        record['align'] = align_step(work, lod, shadow_mode or force, log)
        record['timings_s']['align'] = round(time.monotonic() - t, 1)
        if record['align']['status'] != 'done':
            record['warnings'].append('body_fit failed (the alignment is fine)')
        record['step'] = 'winding'
        t = time.monotonic()
        record['winding'] = winding_step(work, lod)
        record['timings_s']['winding'] = round(time.monotonic() - t, 1)
        if record['winding']['status'] != 'done':
            record['warnings'].append(f'winding failed: {record["winding"].get("error", "")[:200]}')
    except StepFailed as error:
        record.update(status='failed', error=str(error), finished=now_iso(), seconds=round(time.monotonic() - t0, 1))
        write_json(path, record)
        note_in_job_record(module_dir, lod, record)
        raise
    except Exception as error:  # noqa: BLE001
        record.update(status='failed', error=f'{type(error).__name__}: {error}'[:800], finished=now_iso(), seconds=round(time.monotonic() - t0, 1))
        write_json(path, record)
        note_in_job_record(module_dir, lod, record)
        raise StepFailed(record['error']) from error
    record.pop('step', None)
    record.update(status='done_with_warnings' if record['warnings'] else 'done', finished=now_iso(), seconds=round(time.monotonic() - t0, 1))
    write_json(path, record)
    note_in_job_record(module_dir, lod, record)
    say(f'post-select {lod}: {record["status"]} in {record["seconds"]} s')
    return {**record, 'result': 'ok', 'build_source': str(work)}


def note_in_job_record(module_dir, lod, record):
    """Best effort: `.tripo-job.json` module_conversion.<race>/<module>.post_select.<lod> = brief(record), under the record's lock (convert_job
    .update_record). Only for a module that really lies in models/ (a scratch copy never writes the real job's record)."""
    try:
        import rewear
        module_dir = Path(module_dir).resolve()
        set_name, job, race, module = rewear.identity(module_dir)
        if module_dir != (ROOT / 'models' / set_name / job / race / module).resolve():
            return
        path = rewear.job_record_path(module_dir)
        if path is None:
            return
        entry = brief(record)

        def change(r):
            conv = r.setdefault('module_conversion', {}).setdefault(f'{race}/{module}', {})
            conv.setdefault('post_select', {})[lod] = entry
        cj().update_record(path, change)
    except Exception as error:  # noqa: BLE001
        say(f'WARNING post-select: the job record was not updated ({type(error).__name__}: {error})')


def mirror_spec(module_dir, override=None):
    """The `--mirror` value for the layer build of `module_dir` (the ORIGINAL module folder, also when the build source is its shadow): the
    saved choice of an outfit unit as '<side>:<snap>[:<hand_join>]', or None. An unreadable choice file fails the step (never a silently unmirrored build)."""
    layers_dir = str(ROOT / 'tools' / 'layers')
    if layers_dir not in sys.path:
        sys.path.insert(0, layers_dir)
    import outfit_mirror
    try:
        if override is not None:
            return outfit_mirror.spec(outfit_mirror.parse(override))
        if Path(module_dir).name != 'outfit':
            return None
        return outfit_mirror.spec(outfit_mirror.read_choice(module_dir, strict=True))
    except ValueError as error:
        raise StepFailed(str(error)) from error


def brief(record):
    """The record without bulky parts (for the result JSON line and the job record)."""
    return {k: record.get(k) for k in ('status', 'result', 'lod', 'edits', 'warnings', 'timings_s', 'seconds', 'error', 'build_source', 'shadow')
            if k in record}


def fail(error, lod, module_dir):
    print(json.dumps({'status': 'failed', 'error': f'post-select: {error}', 'retryable': getattr(error, 'retryable', False), 'lod': lod,
                      'module': rel(module_dir)}), flush=True)
    return 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    build = bool(argv) and argv[0] == 'module'
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('module_dir')
    ap.add_argument('--lod', required=True)
    ap.add_argument('--force', action='store_true', help='run the steps again although the record is current (defaults are still never rewritten)')
    ap.add_argument('--expect-source-sha256', help='the sha256 of the DEFAULT reduced/lod_error_<lod>.glb the 3D approval pinned')
    if build:
        ap.add_argument('--out', required=True, help='the layer output folder (build.py --out), normally <module>/layers')
        ap.add_argument('--cpu', action='store_true', help='build.py --cpu')
        ap.add_argument('--mirror', help='build.py --mirror (default: the saved choice, <module_dir>/mirror_choice.json)')
        ap.add_argument('--arm-align', dest='arm_align', help="build.py --arm-align (hand: the unit's hand-aligned variant build, user 2026-12-10)")
        ap.add_argument('--stitch-pack', dest='stitch_pack', action='store_true',
                        help="build.py --stitch-pack (the unit's stitch pack: its limb pieces with every stitch method, user 2026-12-11)")
    try:
        a = ap.parse_args(argv[1:] if build else argv)
    except SystemExit as exc:
        if exc.code:
            print(json.dumps({'status': 'failed', 'error': 'argument error: see stderr', 'retryable': False}), flush=True)
        raise
    module_dir = Path(a.module_dir)
    if not module_dir.is_dir():
        print(json.dumps({'status': 'failed', 'error': f'module dir not found: {a.module_dir}', 'retryable': False}), flush=True)
        return 1
    try:
        mirror = mirror_spec(module_dir, a.mirror) if build else None
        record = run(module_dir, a.lod, a.force, a.expect_source_sha256)
    except StepFailed as error:
        return fail(error, a.lod, module_dir)
    if not build:
        print(json.dumps({'status': record.get('result', 'ok'), 'post_select': brief(record)}, default=str), flush=True)
        return 0
    source = Path(record['build_source'])
    command = [sys.executable, str(BUILD_PY), 'module', str(source), '--lod', a.lod, '--out', a.out,
               '--expect-source-sha256', label_edits.file_sha256(label_edits.source_glb(source, a.lod))] + (['--cpu'] if a.cpu else [])
    if mirror:                                                        # the unit's Mirror choice (user 2026-11-29): applied by the layer build
        command += ['--mirror', mirror]
    if getattr(a, 'arm_align', None):                                 # the hand-aligned variant build (user 2026-12-10): its own pointer
        command += ['--arm-align', a.arm_align]
    if getattr(a, 'stitch_pack', False):                              # the unit's stitch pack (user 2026-12-11): its own pointer
        command += ['--stitch-pack']
    say(f'post-select {a.lod}: layer build from {rel(source)}' + (f' (mirror {mirror})' if mirror else ''))
    return subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL).returncode


if __name__ == '__main__':
    sys.exit(main())
