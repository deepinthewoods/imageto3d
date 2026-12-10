"""Re-stamp published layer builds after a code change that cannot have changed their output (user 2026-12-05: "I don't want everything
rebuilt when only the gloves change").

Every file of build.CODE_DEPS is part of every build's fingerprint, so an edit to one of them makes every published build stale, also the
kinds the edit does not touch. This tool gives the builds of such kinds the fingerprint of the code as it is now, AFTER proving on a sample
that the code still builds them exactly as published:

    python tools/layers/restamp.py snapshot <baseline.json> [--note TEXT]     BEFORE the code is edited: record the code's hashes
    python tools/layers/restamp.py run <baseline.json> --kinds body_armor,bare [--sample 3] [--scratch DIR] [--report FILE] [--apply]
                                       [--tol METRES] [--only FILE]

`run` (a DRY RUN unless --apply):
  1. lists every published build (models/<set>/<job>/<race>/<kind>/layers/current_<lod>.json, tools/preview/cache/layers/<race>/current_bare.json)
     and sorts it by its recorded fingerprint: `old` = the fingerprint the BASELINE code gives it now (it was current before the change),
     `new` = the fingerprint of the code as it is (already current), `other` = neither (it was stale before, or built in between: left alone).
     The fingerprints are the builder's own (build.fingerprint_module / fingerprint_bare with the baseline's code hashes in place of the
     current ones; the build source - the module or its label-edit shadow - and the Mirror choice as the app passes them).
  2. for each kind of --kinds: rebuilds `--sample` of its `old` builds (different races first) with the code as it is into a scratch folder
     (never a published folder; the same GPU / CPU path the published build recorded) and compares every slot with the published one: the
     GLB bytes (sha256), else its arrays (positions, every morph target, faces' materials and colours) within 1e-6, and the build's metrics
     (timings aside).
  3. only when EVERY sample of a kind matches: its `old` builds are re-stamped (with --apply): under the builder's publish lock the
     `fingerprint` of build.json and of the pointer becomes the new one and both get an audit entry `restamped` (a list: {from, to, time,
     baseline, note, verified: the kind's sample evidence}). Nothing else is touched: the build id (it keeps the old fingerprint's first 12
     digits in its name), the slot files and their digests stay, so approvals and ready.json that pin them stay valid. A build whose
     fingerprint moved meanwhile is skipped.
  --tol METRES (default 1e-6) is the limit of the comparison of positions, every morph target, colours and the metrics' floats (the layer GLBs
  are in metres, so 1e-6 is a micron); it is recorded in the report and in every audit entry's `verified`. Builds from another platform (the
  Colab Linux builds) differ from this PC's by float noise of a few 1e-6, so a looser --tol (1e-5, 10 microns) proves them the same.
  --only FILE (a text file: one module dir or pointer path per line, repo-relative or absolute; blank lines and '#' lines ignored) limits BOTH the
  sample and the re-stamp of the named kinds to the builds of those modules (the other builds of the kind are only counted: `not_listed`); the
  file and its entry count are recorded in the report and in the audit entries.
  Kinds not named in --kinds are only counted (`would go stale`: their `old` builds are stale now and are rebuilt by the app).

Exit code 0 when the verification passed (or nothing was to do), 1 when a sample differs (nothing is re-stamped for that kind), 2 on bad arguments.
The baseline of the 2026-12-05 change (limb_morphs.py: Glove size, Boot tops) is tools/layers/restamp_baselines/2026-12-05_limb_morphs.json.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (HERE, HERE / 'checks', ROOT / 'tools' / 'preview' / 'v2'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import build  # noqa: E402

MODULE_KINDS = build.MODULE_KINDS
KINDS = MODULE_KINDS + ('bare',)
TOL = 1e-6


def _app_builds():
    """tools/preview/v2/builds.py (the app's build source and Mirror rules), bound to this build module."""
    sys.modules.setdefault('layers_build', build)
    import builds
    return builds


def snapshot(path, note=''):
    data = {'time': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'note': note, 'fp_schema': build.FP_SCHEMA, 'code_deps': list(build.CODE_DEPS),
            'code_parts': [[k, v] for k, v in build.code_parts()]}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=1), encoding='utf-8')
    return data


def load_baseline(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    parts = data.get('code_parts')
    if not isinstance(parts, list) or not parts or not all(isinstance(p, list) and len(p) == 2 for p in parts):
        raise ValueError(f'{path}: no code_parts list')
    if data.get('fp_schema') != build.FP_SCHEMA:
        raise ValueError(f"{path}: fingerprint schema {data.get('fp_schema')} is not the builder's {build.FP_SCHEMA} (what a fingerprint covers changed)")
    return data


def published(root=ROOT, bare_root=None):
    """Every pointer of a published build under `root`: [{kind, race, lod, out_root, pointer, module (the module dir, None for bare),
    arm_align (None, or 'hand' for a hand-aligned variant build `current_<lod>__hand.json`, user 2026-12-10: a build of its own with its own
    fingerprint, sampled and re-stamped like any other of its kind)}]."""
    root = Path(root)
    out = []
    models = root / 'models'
    if models.is_dir():
        for ptr in sorted(models.glob('*/*/*/*/layers/current_*.json')):
            module = ptr.parent.parent
            if module.name in MODULE_KINDS:
                lod, _sep, variant = ptr.stem[len('current_'):].partition(build.VARIANT_SEP)
                if variant and variant not in build.ARM_ALIGN:
                    continue                                          # not a pointer this builder writes
                out.append({'kind': module.name, 'race': module.parent.name, 'lod': lod, 'out_root': ptr.parent, 'pointer': ptr,
                            'module': module, 'arm_align': variant or None})
    bare_root = Path(bare_root) if bare_root else root / 'tools' / 'preview' / 'cache' / 'layers'
    if bare_root.is_dir():
        for ptr in sorted(bare_root.glob('*/current_bare.json')):
            out.append({'kind': 'bare', 'race': ptr.parent.name, 'lod': None, 'out_root': ptr.parent, 'pointer': ptr, 'module': None, 'arm_align': None})
    return out


def fingerprints(entry, code):
    """(old, new, source dir, mirror spec) of a published build: its fingerprint with the baseline's code hashes and with the code as it is."""
    if entry['kind'] == 'bare':
        return build.fingerprint_bare(entry['race'], code=code), build.fingerprint_bare(entry['race']), None, None
    b = _app_builds()
    module, lod = Path(entry['module']), entry['lod']
    source = b.build_source(module, lod)
    spec = b.mirror_spec(module)
    variant = {'arm_align': entry['arm_align']} if entry.get('arm_align') else {}          # (a hand-aligned variant build: its own fingerprint)
    return build.fingerprint_module(source, lod, spec, code=code, **variant), build.fingerprint_module(source, lod, spec, **variant), source, spec


def classify(entries, code):
    """Adds to every entry: record (the pointer's content), state ('old' | 'new' | 'other' | 'invalid'), old_fp, new_fp, source, mirror."""
    for e in entries:
        rec = build._read_json(e['pointer'])
        e['record'] = rec
        if not isinstance(rec, dict) or rec.get('status') != 'ok' or not isinstance(rec.get('build_id'), str) or rec.get('kind') != e['kind'] or rec.get('arm_align') != e.get('arm_align') \
                or build._read_json(Path(e['out_root']) / rec['build_id'] / 'build.json') != rec:
            e['state'] = 'invalid'
            continue
        try:
            e['old_fp'], e['new_fp'], e['source'], e['mirror'] = fingerprints(e, code)
        except (OSError, ValueError) as error:
            e['state'], e['error'] = 'invalid', f'{type(error).__name__}: {error}'
            continue
        fp = rec.get('fingerprint')
        e['state'] = 'new' if fp == e['new_fp'] else 'old' if fp == e['old_fp'] else 'other'
    return entries


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def compare_glb(ref, new, tol=TOL):
    """Problems ([] = the two layer GLBs hold the same mesh): the morph target names, then positions, every target and the faces' materials /
    colours in file order, within `tol`."""
    import glbread2
    import numpy as np
    info_a, info_b = build.check_glb(ref)[1], build.check_glb(new)[1]
    if info_a['targets'] != info_b['targets']:
        return [f"morph targets {info_a['targets']} vs {info_b['targets']}"]
    Va, Fa, Ma, Ca = glbread2.read(ref, colours=True)
    Vb, Fb, Mb, Cb = glbread2.read(new, colours=True)
    if Va.shape != Vb.shape or Fa.shape != Fb.shape:
        return [f'{len(Fa)} faces / {len(Va)} vertices vs {len(Fb)} / {len(Vb)}']
    problems = []
    if not (Fa == Fb).all():
        problems.append('faces differ')
    if float(np.abs(Va - Vb).max()) > tol:
        problems.append(f'positions differ by {float(np.abs(Va - Vb).max()):.3g}')
    if list(Ma) != list(Mb) or float(np.abs(Ca - Cb).max()) > tol:
        problems.append('materials / colours differ')
    for name in info_a['targets']:
        d = float(np.abs(glbread2.read(ref, morph=name)[0] - glbread2.read(new, morph=name)[0]).max())
        if d > tol:
            problems.append(f'morph {name} differs by {d:.3g}')
    return problems


def compare_build(pub_dir, new_dir, tol=TOL, new_metrics=(), accept_contract=False):
    """{'ok', 'slots': {slot: 'bytes' | 'arrays' | [problems]}, 'metrics': [differences], 'problems'} of a rebuilt build against the published one."""
    pub, new = build._read_json(Path(pub_dir) / 'build.json'), build._read_json(Path(new_dir) / 'build.json')
    out = {'ok': False, 'slots': {}, 'metrics': [], 'problems': []}
    if not isinstance(pub, dict) or not isinstance(new, dict):
        out['problems'].append('build.json missing')
        return out
    if sorted(pub.get('slots') or {}) != sorted(new.get('slots') or {}):
        out['problems'].append(f"slots {sorted(pub.get('slots') or {})} vs {sorted(new.get('slots') or {})}")
        return out
    for key in ('required', 'optional', 'contract', 'kind', 'race', 'lod', 'mirror', 'arm_align', 'warnings'):
        if key == 'contract' and accept_contract and pub.get(key) in build.CONTRACTS and new.get(key) == build.CONTRACT:
            out.setdefault('contract_accepted', f'{pub.get(key)!r} -> {new.get(key)!r}')   # `--accept-contract`: a contract bump that adds slots only
            continue                                                                      # other kinds have (2026-12-10: 3 -> 4); the build keeps its own
        if pub.get(key) != new.get(key):
            out['problems'].append(f'{key}: {pub.get(key)!r} vs {new.get(key)!r}')
    for slot in sorted(pub['slots']):
        a, b = Path(pub_dir) / f'{slot}.glb', Path(new_dir) / f'{slot}.glb'
        if _sha256(a) == _sha256(b):
            out['slots'][slot] = 'bytes'
            continue
        bad = compare_glb(a, b, tol)
        out['slots'][slot] = bad or 'arrays'
        out['problems'] += [f'{slot}: {p}' for p in bad]
    out['metrics'] = build._json_diff(pub.get('metrics'), new.get('metrics'), tol=tol)
    # the back-face check's rendered pixel counts (`metrics.backfaces.*.*_px*`) are a raster diagnostic that varies by a few pixels between the
    # GPU and CPU rasteriser on the SAME geometry (2026-12-05: gnome body armour 42 vs 44 px, arrays identical): reported, never a failure
    out['raster_metrics'] = [d for d in out['metrics'] if d.startswith('/backfaces/') and '_px' in d]
    # a metric the code change ADDS (`--new-metric NAME`, e.g. yaw_fix 2026-12-06) is only in the new build: reported, never a failure
    out['new_metrics'] = [d for d in out['metrics'] if any(d.startswith(f'/{k}') and 'only in new' in d for k in new_metrics)]
    out['problems'] += [f'metrics{d}' for d in out['metrics'] if d not in out['raster_metrics'] and d not in out['new_metrics']][:8]
    out['ok'] = not out['problems']
    return out


def pick_sample(entries, n):
    """`n` of the entries, a different race each while there are races left (deterministic: by race, then path)."""
    by_race = {}
    for e in sorted(entries, key=lambda e: str(e['pointer'])):
        by_race.setdefault(e['race'], []).append(e)
    out = []
    while len(out) < n and any(by_race.values()):
        for race in sorted(by_race):
            if by_race[race] and len(out) < n:
                out.append(by_race[race].pop(0))
    return out


def rebuild(entry, scratch):
    """Build the entry again with the code as it is into `scratch` (a fresh process, like the app's layer lane); returns (result, build dir | None)."""
    rec = entry['record']
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, '-X', 'utf8', str(HERE / 'build.py')]
    if entry['kind'] == 'bare':
        cmd += ['bare', entry['race']]
    else:
        cmd += ['module', str(entry['source']), '--lod', entry['lod']] + (['--mirror', entry['mirror']] if entry['mirror'] else []) +             (['--arm-align', entry['arm_align']] if entry.get('arm_align') else [])
    cmd += ['--out', str(scratch), '--force'] + ([] if rec.get('gpu') else ['--cpu'])
    run = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    try:
        res = json.loads(run.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {'status': 'failed', 'error': (run.stderr or run.stdout or 'no output')[-600:]}, None
    return res, (scratch / res['build_id'] if res.get('status') == 'ok' else None)


def verify(kind, entries, n, scratch_root, log=print, tol=TOL, new_metrics=(), accept_contract=False):
    """Rebuild a sample of `entries` (the `old` builds of one kind) and compare: {'ok', 'samples': [{module, race, lod, build_id, seconds, ok,
    slots, problems}]}. No `old` build: ok with no samples (nothing to re-stamp either)."""
    out = {'ok': True, 'samples': []}
    for i, e in enumerate(pick_sample(entries, n)):
        rec = e['record']
        name = build._rel(e['module']) if e['module'] else f"bare:{e['race']}"
        t0 = time.monotonic()
        res, new_dir = rebuild(e, Path(scratch_root) / f'{kind}_{i}')
        row = {'module': name, 'race': e['race'], 'lod': e['lod'], 'build_id': rec['build_id'], 'gpu': bool(rec.get('gpu')),
               'seconds': round(time.monotonic() - t0, 1)}
        if new_dir is None:
            row.update({'ok': False, 'problems': [f"rebuild failed: {res.get('error')}"]})
        elif res.get('fingerprint') != e['new_fp']:
            row.update({'ok': False, 'problems': ['the rebuild has another fingerprint than the one that would be stamped (inputs or code changed meanwhile)']})
        else:
            cmp_ = compare_build(Path(e['out_root']) / rec['build_id'], new_dir, tol, new_metrics, accept_contract)
            row.update({'ok': cmp_['ok'], 'slots': cmp_['slots'], 'problems': cmp_['problems']})
        out['samples'].append(row)
        out['ok'] = out['ok'] and row['ok']
        log(f"  sample {kind} {name} {e['lod'] or ''}: {'same' if row['ok'] else 'DIFFERENT: ' + '; '.join(row['problems'][:3])} ({row['seconds']} s)")
    return out


def load_only(path, root=ROOT):
    """The module dirs (resolved) named by an --only file: a line is a module dir or a pointer path (`<module>/layers/current_<lod>.json`), absolute
    or relative to `root`; blank and '#' lines are skipped."""
    out = set()
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        p = Path(line)
        p = (p if p.is_absolute() else Path(root) / p).resolve()
        if p.suffix == '.json' and p.parent.name == 'layers':
            p = p.parent.parent
        out.add(p)
    return out


def restamp(entry, baseline_name, note, evidence):
    """Give one `old` build the new fingerprint (see the module doc). Returns 'restamped' or why it was skipped."""
    out_root = Path(entry['out_root'])
    with build._publish_lock(out_root):
        rec = build._read_json(entry['pointer'])
        if not isinstance(rec, dict) or rec != entry['record']:
            return 'skipped: the pointer changed'
        folder = out_root / rec['build_id']
        if build._read_json(folder / 'build.json') != rec:
            return 'skipped: the pointer is not its build.json'
        old, new = fingerprints(entry, entry['_code'])[:2]
        if rec.get('fingerprint') != old or old != entry['old_fp'] or new != entry['new_fp']:
            return 'skipped: the fingerprint moved'
        stamped = dict(rec, fingerprint=new)
        stamped['restamped'] = list(rec.get('restamped') or []) + [{'from': old, 'to': new, 'time': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                                                                     'baseline': baseline_name, 'note': note, 'verified': evidence}]
        build._write_json_atomic(folder / 'build.json', stamped)
        build._write_json_atomic(entry['pointer'], stamped)
    return 'restamped'


def run(baseline_path, kinds, sample=3, scratch=None, apply=False, root=ROOT, bare_root=None, log=print, tol=TOL, only=None, new_metrics=(),
        accept_contract=False):
    """The `run` command; returns the report dict (see the module doc)."""
    baseline = load_baseline(baseline_path)
    code = baseline['code_parts']
    entries = classify(published(root, bare_root), code)
    report = {'baseline': str(baseline_path), 'note': baseline.get('note'), 'applied': bool(apply), 'tol': tol, 'kinds': {},
              'time': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    only_modules = load_only(only, root) if only else None
    if only:
        report['only'] = {'file': str(only), 'count': len(only_modules)}
    if [list(p) for p in build.code_parts()] == [list(p) for p in code]:
        log('the code is the baseline: nothing changed, nothing to do')
    import tempfile
    scratch_root = Path(scratch) if scratch else Path(tempfile.mkdtemp(prefix='restamp_'))
    ok = True
    for kind in KINDS:
        mine = [e for e in entries if e['kind'] == kind]
        counts = {s: sum(1 for e in mine if e['state'] == s) for s in ('old', 'new', 'other', 'invalid')}
        row = {'published': len(mine), **counts, 'restamp': kind in kinds}
        old = [e for e in mine if e['state'] == 'old']
        if kind not in kinds:
            row['goes_stale'] = counts['old']
            log(f"{kind}: {len(mine)} published; {counts['old']} were current and are stale now (rebuilt by the app), {counts['other']} were stale already, "
                f"{counts['new']} current")
        else:
            log(f"{kind}: {len(mine)} published; {counts['old']} current under the baseline code, {counts['new']} current already, {counts['other']} stale before "
                f"(left alone), {counts['invalid']} invalid")
            if only_modules is not None:
                listed = [e for e in old if e['module'] is not None and Path(e['module']).resolve() in only_modules]
                row['not_listed'] = len(old) - len(listed)
                log(f"{kind}: --only {Path(only).name}: {len(listed)} of the {len(old)} current builds are listed, {row['not_listed']} are only counted")
                old = listed
            row['verification'] = verify(kind, old, sample, scratch_root, log, tol, new_metrics, accept_contract) if old else {'ok': True, 'samples': []}
            if not row['verification']['ok']:
                ok = False
                row['restamped'] = 0
                log(f'{kind}: a sample differs: NOTHING is re-stamped for this kind')
            elif apply:
                evidence = {'tol': tol, 'samples': [{k: s[k] for k in ('module', 'lod', 'build_id', 'slots')} for s in row['verification']['samples']]}
                if only_modules is not None:
                    evidence['only'] = {'file': Path(only).name, 'count': len(only_modules)}
                results = []
                for e in old:
                    e['_code'] = code
                    results.append(restamp(e, Path(baseline_path).name, baseline.get('note') or '', evidence))
                row['restamped'] = results.count('restamped')
                row['skipped'] = sorted({r for r in results if r != 'restamped'})
                log(f"{kind}: re-stamped {row['restamped']} of {len(old)}" + (f" ({'; '.join(row['skipped'])})" if row['skipped'] else ''))
            else:
                row['would_restamp'] = len(old)
                log(f'{kind}: would re-stamp {len(old)} builds (dry run: --apply writes)')
        report['kinds'][kind] = row
    report['ok'] = ok
    report['scratch'] = str(scratch_root)
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('snapshot')
    a.add_argument('baseline')
    a.add_argument('--note', default='')
    b = sub.add_parser('run')
    b.add_argument('baseline')
    b.add_argument('--kinds', required=True, help=f"comma-separated kinds whose output the change cannot have changed ({', '.join(KINDS)})")
    b.add_argument('--sample', type=int, default=3)
    b.add_argument('--scratch')
    b.add_argument('--report')
    b.add_argument('--apply', action='store_true')
    b.add_argument('--new-metric', action='append', default=[], help='a metrics key the code change adds (only in the new build): not a difference')
    b.add_argument('--tol', type=float, default=TOL, help='limit in metres of the position / morph / colour / metric comparison (default 1e-6)')
    b.add_argument('--only', help='text file of module dirs or pointer paths: sample and re-stamp only the builds of those modules')
    b.add_argument('--accept-contract', action='store_true', help='a published build of an older contract the builder still accepts is not a '
                   'difference when the rebuild has the current contract (a contract bump that only adds slots of other kinds)')
    args = ap.parse_args(argv)
    if args.cmd == 'snapshot':
        data = snapshot(args.baseline, args.note)
        print(f"{args.baseline}: {len(data['code_parts'])} code files recorded")
        return 0
    kinds = [k for k in args.kinds.split(',') if k]
    bad = [k for k in kinds if k not in KINDS]
    if bad or not kinds or args.sample < 1 or not args.tol > 0 or (args.only and not Path(args.only).is_file()):
        print(f"unknown kind(s) {bad}: one or more of {', '.join(KINDS)}; --sample at least 1; --tol above 0; --only an existing file", file=sys.stderr)
        return 2
    report = run(args.baseline, kinds, args.sample, args.scratch, args.apply, tol=args.tol, only=args.only, new_metrics=tuple(args.new_metric),
                 accept_contract=args.accept_contract)
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=1, default=str), encoding='utf-8')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
