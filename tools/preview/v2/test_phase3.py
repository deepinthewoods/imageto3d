"""Tests of phase 3 of the v2 preview backend: task queue, run_task.py, orchestrator (attempt tokens, adoption, lanes, dependency, retries,
stall / kill, reconcile, queue repair, stale scan), the 3D / Aligned approvals and what they bind, Completed, amounts, rebuild, recovery,
/api/v2/layers and /api/v2/queue. Each phase 3 review finding (F1-F16, DESIGN_PHASE3.md section F) has at least one test here.

Run: python -m unittest tools/preview/v2/test_phase3.py   (temp roots only; the real root is never touched)

Builds are done by a FAKE builder (a small script that writes the same layout and last-line JSON as tools/layers/build.py and computes
the REAL fingerprint), run through the REAL detached wrapper run_task.py, so the orchestrator is tested end to end without the GPU.
Every wrapper and builder process a test starts is killed in tearDown (by the PIDs the queue and the claim files recorded).
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock
import uuid

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import actions  # noqa: E402
import builds  # noqa: E402
import catalog  # noqa: E402
import decisions  # noqa: E402
import guard  # noqa: E402
import orchestrator  # noqa: E402
import run_task  # noqa: E402
import server  # noqa: E402
import taskqueue  # noqa: E402
from test_v2 import RACES, V2Case, write_slot  # noqa: E402

try:
    import psutil
except ImportError:      # pragma: no cover
    psutil = None

FAKE = '''import hashlib, importlib.util, json, os, pathlib, struct, sys, time
args = sys.argv[1:]
ctl = pathlib.Path(args[args.index('--ctl') + 1])
cfg = json.loads(ctl.read_text()) if ctl.exists() else {}
spec = importlib.util.spec_from_file_location('layers_build', args[args.index('--build-py') + 1])
lb = importlib.util.module_from_spec(spec)
sys.modules['layers_build'] = lb
spec.loader.exec_module(lb)
lb.BASE_CACHE = pathlib.Path(args[args.index('--base-cache') + 1])
contract = lb.CONTRACT


def layer_glb(tag, morph):
    pos = struct.pack('<9f', 0, 0, 0, 1, 0, 0, 0, 1, 0)
    blob = pos + (pos if morph else b'')
    views = [{'buffer': 0, 'byteOffset': 0, 'byteLength': 36}] + ([{'buffer': 0, 'byteOffset': 36, 'byteLength': 36}] if morph else [])
    accs = [{'bufferView': i, 'componentType': 5126, 'count': 3, 'type': 'VEC3'} for i in range(len(views))]
    prim = {'attributes': {'POSITION': 0}} | ({'targets': [{'POSITION': 1}]} if morph else {})
    mesh = {'primitives': [prim]} | ({'extras': {'targetNames': ['fill']}} if morph else {})
    js = json.dumps({'asset': {'version': '2.0', 'generator': tag}, 'meshes': [mesh], 'accessors': accs, 'bufferViews': views,
                     'buffers': [{'byteLength': len(blob)}]}).encode()
    js += b' ' * (-len(js) % 4)
    body = struct.pack('<II', len(js), 0x4E4F534A) + js + struct.pack('<II', len(blob), 0x004E4942) + blob
    return struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body


if args[0] == 'bare':
    race = args[1]
    target, out = f'bare:{race}', pathlib.Path(args[args.index('--out') + 1])          # (the dispatcher always passes --out)
    fp, tag, lod = lb.fingerprint_bare(race), 'bare', None
    slots = lb.required_slots('bare', race)
    kind, ident = 'bare', 'bare:' + race
    optional, shoes, fit, foot, inside, split, hands, limb_morphs = [], None, None, None, None, None, None, None
    variant = stitch = mirror_sp = None
else:
    module = pathlib.Path(args[1]).resolve()
    lod = args[args.index('--lod') + 1]
    race, kind = module.parts[-2], module.name
    # the hand-aligned variant build (user 2026-12-10, `--arm-align hand`): its own fingerprint, tag and pointer; the control file names it
    # `<race>/<kind>#hand`
    variant = args[args.index('--arm-align') + 1] if '--arm-align' in args else None
    mirror_sp = args[args.index('--mirror') + 1] if '--mirror' in args else (lb.mirror_spec(lb.mirror_choice(module)) if kind == 'outfit' else None)
    target, out = f'{race}/{kind}' + (f'#{variant}' if variant else ''), pathlib.Path(args[args.index('--out') + 1])
    fp_kw = ({'mirror': mirror_sp} if mirror_sp else {}) | ({'arm_align': variant} if variant else {})
    fp = lb.fingerprint_module(module, lod, **fp_kw) if fp_kw else lb.fingerprint_module(module, lod)
    tag = f'{lod}__{variant}' if variant else lod
    # the stitch pack (user 2026-12-11, `--stitch-pack`): its own fingerprint (the normal one + 'stitch-pack'), tag (`<lod>__stitch`) and
    # pointer; the control file names it `<race>/<kind>#stitch`; its slots are filled in below
    stitch = '--stitch-pack' in args
    if stitch:
        target += '#stitch'
        fp, tag = hashlib.sha256(f'{fp}:stitch-pack'.encode()).hexdigest(), f'{tag}__stitch'
    ident = lb._rel(module)
    try:
        slots, may = lb.required_slots(kind, race), lb.optional_slots(kind, race)
    except ValueError:              # a made-up race of a queue test (no game body cache): the old single-layer contract, which needs none
        slots, may, contract = lb.required_slots(kind, race, 1), [], None
    # an outfit: its shoes (optional slots) unless the control file says this unit is barefoot; `shoes` = the builder's default choice
    shoes = (cfg.get('shoes') or {}).get(f'{race}/{kind}', {'join': 'ankle', 'barefoot': False, 'reason': 'a shoe (fake)'}) if may and kind == 'outfit' else None
    arm_ends = [s for s in may if s.startswith(('forearm_gen.', 'hand_gen.'))]
    mirrored_ends = [s for s in may if s.startswith(('forearm_gen_from', 'hand_gen_from'))]      # contract 4 (user 2026-12-10): built only when `hands.mirrored` names them
    may = [s for s in may if s not in mirrored_ends]
    optional = sorted(s for s in may if s not in arm_ends) if shoes and not shoes.get('barefoot') else []
    # an outfit with the hand joins (user 2026-12-03): metrics.hands and the arm-end slots (`built`: which of them, default all) only when
    # `hands` of the control file names this unit
    hands = (cfg.get('hands') or {}).get(f'{race}/{kind}') if kind == 'outfit' and contract else None
    if hands:
        optional = sorted(optional + [s for s in arm_ends if s in hands.get('built', arm_ends)] + [s for s in mirrored_ends if s in hands.get('mirrored', [])])
        hands = {k: v for k, v in hands.items() if k not in ('built', 'mirrored')}
    # a gauntlet build: the hand-fitted glove pair (Fit glove hands, user 2026-12-01) and metrics.hand_fit only when `hand_fit` of the control file names this unit
    fit = (cfg.get('hand_fit') or {}).get(f'{race}/{kind}') if kind == 'right_gauntlet_boot' and contract else None
    # ... and the foot-fitted boot pair (Fit boot feet) with metrics.foot_fit, when `foot_fit` of the control file names this unit
    foot = (cfg.get('foot_fit') or {}).get(f'{race}/{kind}') if kind == 'right_gauntlet_boot' and contract else None
    # the inside curves (metrics.inside, user 2026-12-02: the automatic Amount) when `inside` of the control file names this unit
    inside = (cfg.get('inside') or {}).get(f'{race}/{kind}')
    # the shoulder split (metrics.shoulders / inside_shoulders, user 2026-12-03) when `shoulders` of the control file names this unit:
    # {'region': {slot: stats}, 'inside': {slot: curve}}
    split = (cfg.get('shoulders') or {}).get(f'{race}/{kind}')
    # the radial morphs (metrics.glove_size / boot_top, user 2026-12-05) when `limb_morphs` of the control file names this unit:
    # {'glove_size': {slot: stats}, 'boot_top': {slot: stats (+ 'inside': curve)}}
    limb_morphs = (cfg.get('limb_morphs') or {}).get(f'{race}/{kind}')
    if fit or foot:
        optional = ((['lower_arm_handfit.l', 'lower_arm_handfit.r'] if fit and fit.get('status') == 'ok' else [])
                    + (['lower_leg_footfit.l', 'lower_leg_footfit.r'] if foot and foot.get('status') == 'ok' else []))
if stitch:
    # the pack holds only the limb pieces the normal build has, once per method (`pack_methods` of the control file: default all three)
    limbs = [s for s in slots + optional if s.startswith(('lower_arm', 'lower_leg', 'foot.'))]
    slots, optional = [], [f'{s}__{m}' for m in cfg.get('pack_methods', ['strip', 'socket', 'garment']) for s in limbs]
runs_file = ctl.parent / ('runs-' + hashlib.sha1((target + str(args[1])).encode()).hexdigest()[:10])
runs = int(runs_file.read_text()) + 1 if runs_file.exists() else 1
runs_file.write_text(str(runs))
mode = cfg.get(target, cfg.get('default', 'ok'))
mode = mode if isinstance(mode, str) else 'ok'
print('fake build', target, 'mode', mode, 'run', runs, flush=True)


def fail(error, code=1, **extra):
    print(json.dumps({'status': 'failed', 'error': error} | extra), flush=True)
    sys.exit(code)


if '--expect-source-sha256' in args:
    want = args[args.index('--expect-source-sha256') + 1]
    if hashlib.sha256((module / 'reduced' / f'lod_error_{lod}.glb').read_bytes()).hexdigest() != want:
        fail('source changed: the LOD GLB is not the one the 3D approval pinned (send the set back to 3D)')
if mode.startswith('sleep:'):
    time.sleep(float(mode.split(':')[1]))
elif mode == 'invalid':
    fail('missing input: reduced/lod_error_0p2.glb')
elif mode == 'garment':
    fail('no garment found for lower_leg.r (boot)')
elif mode == 'transient':
    fail('inputs changed during build (retry)', retryable=True)
elif mode == 'fail_once' and runs == 1:
    fail('inputs changed during build (retry)', retryable=True)
elif mode == 'crash':
    sys.exit(3)
elif mode == 'die':
    os._exit(9)
elif mode == 'silent':
    print('done, but no verdict', flush=True)
    sys.exit(0)
elif mode == 'stderr_json':
    print(json.dumps({'status': 'ok', 'build_id': 'x'}), file=sys.stderr, flush=True)
    sys.exit(0)
elif mode == 'lie':
    print(json.dumps({'status': 'ok', 'build_id': f'{tag}-nothingthere'}), flush=True)
    sys.exit(0)
build_id = f'{tag}-{fp[:12]}'
ptr_file = out / ('current_bare.json' if kind == 'bare' else f'current_{tag}.json')
if ptr_file.exists() and json.loads(ptr_file.read_text()).get('build_id') == build_id and (out / build_id / 'build.json').exists():
    print(json.dumps({'status': 'current', 'build_id': build_id}), flush=True)
    sys.exit(0)
(out / build_id).mkdir(parents=True, exist_ok=True)
entries = {}
for slot in slots + optional:
    data = layer_glb(build_id + '/' + slot, kind != 'bare')
    (out / build_id / (slot + '.glb')).write_bytes(data)
    method = slot.split('__')[1] if stitch else None
    note = {'stitch': {'method': method} | ({'no_op': 'no skin at the seam (fake)'} if slot in (cfg.get('stitch_no_op') or []) else {})} if stitch else {}
    (out / build_id / (slot + '.json')).write_text(json.dumps(({'notes': note} if note else {}) | ({'bare_under': True} if method == 'garment' else {})))
    entries[slot] = {'glb': f'{build_id}/{slot}.glb', 'json': f'{build_id}/{slot}.json', 'faces': 1, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
record = {'build_id': build_id, 'fingerprint': fp, 'lod': lod, 'status': 'ok', 'kind': kind, 'race': race, 'warnings': [],
          'metrics': {'wall_crossings_left': 0} | ({'shoes': shoes} if shoes else {}) | ({'hand_fit': fit} if fit else {}) | ({'foot_fit': foot} if foot else {})
                     | ({'inside': inside} if inside else {}) | ({'hands': hands} if hands else {})
                     | ({'shoulders': split['region'], 'inside_shoulders': split.get('inside') or {}} if split else {})
                     | (limb_morphs or {})
                     | ({'arm_fit': {'status': 'ok', 'mode': 'hand', 'sides': {'r': {'status': 'ok', 'mode': 'hand', 'hand_offset_mm': {'before': 9.3, 'after': 0.0}}}}} if variant else {})
                     | ({'stitch': {s: {'method': s.split('__')[1]} for s in entries}} if stitch else {}),
          'module': ident, 'required': slots, 'optional': optional, 'slots': entries} | ({'contract': contract} if contract else {}) \
    | ({'mirror': mirror_sp} if mirror_sp else {}) | ({'arm_align': variant} if variant else {}) | ({'stitch_pack': True} if stitch else {})
(out / build_id / 'build.json').write_text(json.dumps(record))
ptr_file.write_text(json.dumps(record))
print(json.dumps({'status': 'ok', 'build_id': build_id}), flush=True)
'''
BARE_SLOTS = ['head', 'torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r']   # (foot.*: the Barefoot option of the ankle join)
BARE3_SLOTS = BARE_SLOTS + ['hand.l', 'hand.r']                    # contract 3 (2026-12-03): + the game hands of the outfit hand joins
BARE5_SLOTS = BARE3_SLOTS + ['shin.l', 'shin.r']                   # contract 5 (2026-12-14): + shin-only bare layers (no foot) for toggleable bare shins under donor knee shoes
ARM_END_SLOTS = ['forearm_gen.l', 'forearm_gen.r', 'hand_gen.l', 'hand_gen.r']                                    # an outfit's generated arm ends
ARM_MIRROR_SLOTS = ['forearm_gen_froml.r', 'forearm_gen_fromr.l', 'hand_gen_froml.r', 'hand_gen_fromr.l']         # ... and their reflections for the other side (2026-12-10)
OUTFIT_SLOTS = ['outfit', 'outfit_above_ankle', 'outfit_above_knee']                                              # an outfit on a body with legs
SHOE_SLOTS = ['foot.l', 'foot.r', 'lower_leg.l', 'lower_leg.r']                                                   # its shoes at the ankle / knee join
HAND_FIT_SLOTS = ['lower_arm_handfit.l', 'lower_arm_handfit.r']                                                  # a gauntlet build's optional hand-fitted gloves
FOOT_FIT_SLOTS = ['lower_leg_footfit.l', 'lower_leg_footfit.r']                                                  # ... and foot-fitted boots
GAUNTLET_SLOTS = ['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r']
ARMOUR = ('body_armor', 'right_gauntlet_boot')


class Phase3Case(V2Case):
    def setUp(self):
        super().setUp()
        base = Path(self.temp.name)
        self.fake = base / 'fake_build.py'
        self.fake.write_text(FAKE)
        # Isolated checkouts omit ignored game-body caches, so the fake builder needs its own body-shape inputs.
        self.base_cache = self.root / 'tools' / 'preview' / 'cache' / 'bases'
        self.base_cache.mkdir(parents=True, exist_ok=True)
        self.old_base_cache = builds.lb().BASE_CACHE
        builds.lb().BASE_CACHE = self.base_cache
        body_parts = ('head.x', 'spine_01.x', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l',
                      'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'leg_stretch.l', 'foot.l',
                      'leg_stretch.r', 'foot.r')
        for race in RACES:
            with (self.base_cache / f'{race}.npz').open('wb') as cache:
                np.savez_compressed(cache, part=np.arange(len(body_parts), dtype=np.int64), part_names=np.array(body_parts))
        # the stitch packs (user 2026-12-11: one more automatic layer task per unit with limb pieces) are tested in test_limbs.py (STITCH_PACKS
        # = True there); everywhere else the queue holds only what the test is about
        packs, builds.STITCH_PACKS = builds.STITCH_PACKS, getattr(self, 'STITCH_PACKS', False)
        self.addCleanup(setattr, builds, 'STITCH_PACKS', packs)
        self.ctl = base / 'ctl.json'
        self.bare_dir = self.root / 'tools' / 'preview' / 'cache' / 'layers'           # the fixture root's own bare cache (re-check R13)
        self.old_bare = builds.lb().BARE_ROOT
        self.production_bare = base / 'production_bare_cache'                         # stands in for the builder's default: must stay untouched
        builds.lb().BARE_ROOT = self.production_bare
        self.old_backoff = orchestrator.BACKOFF
        orchestrator.BACKOFF = 0.0
        self.idle_value = 5.0           # present
        self.started: list[orchestrator.Orchestrator] = []
        self.extra_servers: list = []

    def tearDown(self):
        for orch in self.started + [getattr(self.server, 'orchestrator', None)]:
            if orch is not None:
                orch.stop(5)
        for extra in self.extra_servers:
            extra.server_close()
        self.kill_all()
        guard._FAULTS.clear()
        builds.lb().BARE_ROOT = self.old_bare
        builds.lb().BASE_CACHE = self.old_base_cache
        orchestrator.BACKOFF = self.old_backoff
        super().tearDown()

    def kill_all(self):
        """Every wrapper and builder this test started: the PIDs in the queue and in the claim files (each checked by its create time)."""
        if psutil is None:
            return
        pids = []
        for task in taskqueue.for_root(self.root).tasks(limit=10000):
            pids += [(task.get('pid'), task.get('pid_create')), (task.get('builder_pid'), task.get('builder_create'))]
        logs = self.root / '.codex_jobs' / '_app' / 'logs'
        for claim in logs.glob('*.claim.json') if logs.is_dir() else []:
            try:
                data = json.loads(claim.read_text())
            except ValueError:
                continue
            pids += [(data.get('wrapper_pid'), data.get('wrapper_create')), (data.get('builder_pid'), data.get('builder_create'))]
        for pid, created in pids:
            if not pid or pid == os.getpid():
                continue
            try:
                proc = psutil.Process(pid)
                if created is None or abs(proc.create_time() - created) <= 2:
                    proc.kill()
                    proc.wait(10)                    # (its log handles must be closed before the temp root is removed)
            except psutil.Error:
                pass

    # ------------------------------------------------------------------------------------------------------------ helpers
    def build_bare(self, *races, suffix='', hands=False):
        """Publish current bare builds (pointer == build.json + valid GLBs with recorded digests) of races, with the real bare fingerprint
        (contract 2: no hand layers; `hands`: contract 3 with hand.l/.r)."""
        slots = BARE3_SLOTS if hands else BARE_SLOTS
        for race in races:
            out = self.bare_dir / race
            fp = builds.fingerprint_bare(race)
            build_id = f'bare-{fp[:12]}{suffix}'
            (out / build_id).mkdir(parents=True, exist_ok=True)
            record = {'build_id': build_id, 'fingerprint': fp, 'status': 'ok', 'kind': 'bare', 'race': race, 'module': f'bare:{race}', 'lod': None,
                      'contract': 3 if hands else 2, 'required': slots, 'slots': {s: write_slot(out / build_id, build_id, s, morph=False) for s in slots}}
            (out / build_id / 'build.json').write_text(json.dumps(record))
            (out / 'current_bare.json').write_text(json.dumps(record))

    def publish_current(self, set_name, job, race, module, lod='0p2'):
        """A published build with the REAL current fingerprint (an Aligned approval refuses stale ones)."""
        return self.publish(set_name, job, race, module, lod=lod, fingerprint=builds.fingerprint_module(self.root / 'models' / set_name / job / race / module, lod))

    def module(self, job, race='human_male', module='outfit', set_name='s'):
        """models/<set>/<job>/<race>/<module> (created), the module dir a fake build runs on."""
        path = self.root / 'models' / set_name / job / race / module
        (path / 'reduced').mkdir(parents=True, exist_ok=True)
        return path

    def fake_argv(self, task):
        """The REAL dispatcher command (Orchestrator.default_argv on this root: --out included) with the fake builder in place of build.py."""
        argv = orchestrator.Orchestrator.default_argv(types.SimpleNamespace(root=self.root), task)
        # a layers task runs post_select.py (same `module` argument shape as build.py), a bare task build.py
        self.assertEqual(argv[1], str(orchestrator.POST_SELECT_PY if task['lane'] == 'layers' else orchestrator.BUILD_PY))
        return [argv[0], str(self.fake)] + argv[2:] + ['--ctl', str(self.ctl), '--build-py', str(builds.BUILD_PY),
                                                     '--base-cache', str(self.base_cache)]

    def control(self, **modes):
        self.ctl.write_text(json.dumps(modes))

    def runs(self, target, arg):
        """How many times the fake builder ran for (target, first argument)."""
        f = self.ctl.parent / ('runs-' + hashlib.sha1((target + str(arg)).encode()).hexdigest()[:10])
        return int(f.read_text()) if f.exists() else 0

    def orch(self, raw=False):
        """An orchestrator on the fixture root (not started). `raw`: no approval checks and no reconcile (tests of the bare queue mechanics)."""
        orch = orchestrator.Orchestrator(self.root, argv_for=self.fake_argv, idle=lambda: self.idle_value, scan_stale=False,
                                         require_approval=not raw, reconcile_queue=not raw)
        orch.logs.mkdir(parents=True, exist_ok=True)
        return orch

    def drive(self, orch, done, timeout=90.0):
        """tick() the orchestrator until `done()`; fails after `timeout` seconds."""
        end = time.time() + timeout
        while time.time() < end:
            orch.tick()
            if done():
                return
            time.sleep(0.15)
        self.fail('timeout: ' + json.dumps([(t['id'], t['key'], t['state'], t['error']) for t in taskqueue.for_root(self.root).tasks()], indent=0))

    def settled(self):
        return not taskqueue.for_root(self.root).open_tasks()

    def settle(self, task_id, ok=True, error=None):
        """Run a queued task through claim -> running -> finish by hand (no process)."""
        q = taskqueue.for_root(self.root)
        token = uuid.uuid4().hex
        self.assertTrue(q.claim(task_id, token, None))
        self.assertTrue(q.mark_running(task_id, token, None, None))
        self.assertTrue(q.finish(task_id, token, ok, {}, error))
        return token

    def item(self, name='s'):
        return self.get(f'/api/v2/item?id=set:{name}')[1]

    def sets_ready(self, name='s', modules=('outfit',)):
        self.full_set(name, 'j1', modules)

    def shown(self, name='s'):
        """(units, lods) the 3D confirmation shows: every live unit's job + LOD, and the never-saved cells."""
        item = self.item(name)
        live = [u for u in item['units'] if u['status'] == 'reduced']
        return ({f'{u["race"]}/{u["module"]}': {'job': u['job'], 'lod': u['lod']} for u in live},
                {f'{u["race"]}/{u["module"]}': u['lod'] for u in live if not u['lod_saved'] and u['status'] == 'reduced'})

    def approve(self, name='s', rev=0, units=None, lods=None, **extra):
        shown_units, shown_lods = self.shown(name)
        args = {'units': shown_units if units is None else units, 'lods': shown_lods if lods is None else lods} | extra
        return self.act(f'set:{name}', 'approve', rev=rev, args=args)

    def aligned_args(self, name='s', amount=None, **override):
        """What the Aligned client sends: every unit's published build id, every race's bare build id, the full amount map."""
        item = self.item(name)
        groups = ('body', 'gloves', 'boots') if item['kind'] == 'armour' else ('outfit', 'shoes')
        full = {r: {g: (item['decisions']['amount'].get(r) or {}).get(g, 0) for g in groups} for r in item['races']}
        for race, values in (amount or {}).items():
            full.setdefault(race, {}).update(values)
        args = {'builds': {k: v['build_id'] for k, v in item['builds'].items()}, 'bare': {r: v['build_id'] for r, v in item['bare_builds'].items()},
                'amount': full}
        return args | override, item['rev']

    def approve_aligned(self, name='s', amount=None, rev=None, **override):
        args, current = self.aligned_args(name, amount, **override)
        return self.act(f'set:{name}', 'approve', rev=current if rev is None else rev, args=args)

    def approve_and_build(self, name='s', modules=('outfit',)):
        self.sets_ready(name, modules)
        status, result = self.approve(name, 0)
        self.assertEqual(status, 200, result)
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 1000.0              # away: four at a time
        self.drive(orch, self.settled)
        return orch, result

    def completed_set(self, name='s'):
        orch, _ = self.approve_and_build(name)
        status, body = self.approve_aligned(name)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        return orch, body


# ======================================================================================================================== queue

class QueueTests(Phase3Case):
    def test_enqueue_is_idempotent_per_key(self):
        q = taskqueue.for_root(self.root)
        a = q.enqueue('layers', 'k1', 's', 'human_male/outfit', {'x': 1})
        self.assertEqual(q.enqueue('layers', 'k1', 's', 'human_male/outfit', {'x': 2}), a)
        self.assertEqual(q.get(a)['args'], {'x': 1})                      # unchanged
        self.assertEqual(len(q.tasks()), 1)
        self.assertTrue(q.claim(a, 'tok-a', 'log.log'))
        self.assertTrue(q.mark_running(a, 'tok-a', 123, 1.0))
        self.assertEqual(q.enqueue('layers', 'k1', 's', 'u', {}), a)
        self.assertEqual(q.get(a)['state'], 'running')                    # a running task is returned unchanged
        q.finish(a, 'tok-a', True, {'ok': 1})
        self.assertEqual(q.enqueue('layers', 'k1', 's', 'u', {}), a)
        self.assertEqual(q.get(a)['state'], 'done')                       # a done one too
        b = q.enqueue('layers', 'k2', 's', 'u', {})
        self.settle(b, ok=False, error='boom')
        self.assertEqual(q.enqueue('layers', 'k2', 's', 'u', {}), b)
        self.assertEqual(q.get(b)['state'], 'failed')                     # failed: unchanged ...
        self.assertEqual(q.enqueue('layers', 'k2', 's', 'u', {}, retry=True), b)
        self.assertEqual((q.get(b)['state'], q.get(b)['attempts'], q.get(b)['error']), ('queued', 0, None))      # ... unless retry=True
        c = q.enqueue('bare', 'k3', None, 'human_male', {})
        self.assertTrue(q.cancel(c))
        self.assertFalse(q.cancel(c))
        self.assertEqual(q.enqueue('bare', 'k3', None, 'human_male', {}), c)
        self.assertEqual(q.get(c)['state'], 'queued')                     # a cancelled task comes back with its approval
        with self.assertRaises(ValueError):
            q.enqueue('weird', 'k4', None, None, {})

    def test_api_cancel_retry_next_queued_events(self):
        q = taskqueue.for_root(self.root)
        low = q.enqueue('layers', 'low', 's', 'a', {}, priority=9)
        high = q.enqueue('layers', 'high', 's', 'b', {}, priority=1)
        bare = q.enqueue('bare', 'bare1', None, 'human_male', {}, priority=3)
        self.assertEqual([t['id'] for t in q.next_queued(('bare', 'layers'), 10)], [high, bare, low])
        self.assertEqual([t['id'] for t in q.next_queued('bare', 10)], [bare])
        self.assertTrue(q.claim(high, 'th', None))
        self.assertTrue(q.requeue(high, 'th', 'later', delay=100))
        self.assertEqual([t['id'] for t in q.next_queued(('bare', 'layers'), 10)], [bare, low])        # backoff hides it
        self.assertEqual(q.cancel_set('s'), 2)
        self.assertEqual(q.get(bare)['state'], 'queued')                  # bare tasks belong to no set
        self.assertFalse(q.retry(bare))                                   # only failed / cancelled
        self.assertTrue(q.retry(low))
        self.assertEqual({e['kind'] for e in q.events()}, {'enqueue', 'claim', 'retry', 'cancel'})
        self.assertEqual(len(q.events(after_id=q.events()[-1]['id'])), 0)
        self.assertEqual([t['key'] for t in q.tasks(state='queued', set_name='s')], ['low'])

    def test_attempts_are_claimed_only_from_queued_and_finish_once(self):
        """F6: a cancelled row is never started or restarted; a stale token cannot finish or requeue an attempt; a build finishes once."""
        q = taskqueue.for_root(self.root)
        a = q.enqueue('layers', 'ka', 's', 'u', {})
        self.assertTrue(q.cancel(a))
        self.assertFalse(q.claim(a, 't1', None))                          # cancelled: never claimed
        self.assertFalse(q.mark_running(a, 't1', 1, 1.0))                 # (the old mark_running turned cancelled into running)
        self.assertEqual(q.get(a)['state'], 'cancelled')
        b = q.enqueue('layers', 'kb', 's', 'u', {})
        self.assertTrue(q.claim(b, 'good', None))
        self.assertFalse(q.claim(b, 'second', None))                      # a second dispatcher loses
        self.assertFalse(q.finish(b, 'stale-token', True))                # a late receipt of another attempt
        self.assertFalse(q.requeue(b, 'stale-token', 'x'))
        self.assertTrue(q.mark_running(b, 'good', 5, 1.0))
        self.assertTrue(q.finish(b, 'good', True, {}))
        self.assertFalse(q.finish(b, 'good', False, None, 'again'))       # finishes once
        self.assertEqual((q.get(b)['state'], q.get(b)['attempts']), ('done', 1))

    def test_read_only_reads_never_create_the_database(self):
        other = taskqueue.TaskQueue(self.root / 'nowhere')
        self.assertEqual((other.tasks(), other.by_key('x'), other.next_queued('layers')), ([], None, []))
        self.assertFalse(other.path.exists())

    def test_wal_and_threads(self):
        q = taskqueue.for_root(self.root)
        ids = []

        def work(n):
            for i in range(10):
                ids.append(q.enqueue('layers', f'k{n}-{i}', 's', 'u', {}))
        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((len(set(ids)), len(q.tasks(limit=100))), (40, 40))
        with contextlib.closing(q._connect()) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_totals_are_sql_counts_and_the_page_is_bounded(self):
        """F16: worker and state counts come from SQL, not from the page; the page bounds are exposed."""
        q = taskqueue.for_root(self.root)
        old = q.enqueue('layers', 'old-running', 's', 'u', {})
        self.assertTrue(q.claim(old, 'tok', None))
        self.assertTrue(q.mark_running(old, 'tok', None, None))
        for i in range(30):
            q.enqueue('layers', f'newer-{i}', 's', 'u', {})
        with mock.patch.object(orchestrator, 'OPEN_PAGE', 10):
            data = orchestrator.queue_state(self.root, False)
        self.assertEqual(data['tasks'][0]['id'], old)                         # re-check R16: every active attempt first, never cut off by the page
        self.assertEqual(data['workers']['running'], 1)
        self.assertEqual((data['totals']['queued'], data['totals']['running']), (30, 1))
        self.assertEqual((data['page']['open_total'], data['page']['open_shown'], data['page']['open_limit'], data['page']['truncated']), (31, 11, 10, True))
        self.assertEqual((data['page']['active_total'], data['page']['active_shown'], data['page']['queued_total'], data['page']['queued_shown']), (1, 1, 30, 10))

    def test_a_damaged_database_never_breaks_the_site_and_is_rebuilt(self):
        """F9: corrupt queue -> state / item / queue still answer with queue_health; the orchestrator keeps the file, re-adopts the surviving
        wrapper from its claim (nothing starts twice) and re-queues the rest from the approval."""
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        self.control(default='ok', **{'human_male/outfit': 'sleep:4'})
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 5.0                                               # present: one at a time
        bare_first = [t for t in q.tasks() if t['lane'] == 'bare']
        for task in bare_first:                                             # (no bare dependency in the way)
            q.cancel(task['id'])
        self.build_bare(*RACES)
        orch.tick()
        running = q.tasks(state=('starting', 'running'))
        self.assertEqual(len(running), 1, q.tasks())
        live = running[0]
        for _ in range(100):                                                # the wrapper has claimed its token
            if orch._claim(live):
                break
            time.sleep(0.05)
        # the database is destroyed
        for suffix in ('-wal', '-shm'):
            (q.path.with_name(q.path.name + suffix)).unlink(missing_ok=True)
        q.path.write_bytes(b'this is not a database' * 50)
        q._ready = False
        status, state = self.get('/api/v2/state')
        self.assertEqual(status, 200)
        self.assertFalse(state['queue_health']['ok'])
        self.assertEqual(self.get('/api/v2/queue')[0], 200)
        self.assertEqual(self.get('/api/v2/item?id=set:s')[0], 200)          # the catalog keeps working
        out = orch.reconcile()
        self.assertEqual(out['repaired']['adopted'], 1)
        self.assertEqual(len(list(q.path.parent.glob('queue.sqlite3.corrupt-*'))), 1)
        rows = {t['key']: t for t in q.tasks()}
        self.assertEqual(rows[live['key']]['state'], 'running')              # re-adopted with its token
        self.assertEqual(rows[live['key']]['token'], live['token'])
        self.assertTrue(any(t['unit'] == 'dwarf_male/outfit' and t['state'] == 'queued' for t in rows.values()))
        self.drive(orch, self.settled)
        self.assertEqual(self.runs('human_male/outfit', live['args']['module_dir']), 1)        # never started twice
        self.assertEqual(self.item()['stage'], 'aligned')
        self.assertEqual(self.get('/api/v2/state')[1]['queue_health'], {'ok': True, 'repaired': str(next(q.path.parent.glob('queue.sqlite3.corrupt-*')))})


class RunTaskTests(Phase3Case):
    def test_result_is_written_atomically_also_when_the_command_cannot_start(self):
        base = Path(self.temp.name) / 'rt'
        for name, argv, expect_exit in (('ok', [sys.executable, '-c', 'import json;print("progress");print(json.dumps({"status":"ok","n":1}));print("tail")'], 0),
                                        ('fail', [sys.executable, '-c', 'import sys;print("{bad json");sys.exit(4)'], 4),
                                        ('stderr', [sys.executable, '-c', 'import json,sys;print(json.dumps({"status":"ok"}),file=sys.stderr)'], 0),
                                        ('missing', [str(base / 'no-such-program.exe')], -1)):
            spec = {'id': 1, 'attempt': 2, 'token': f'tok-{name}', 'argv': argv, 'env': {'FOO': 'bar'}, 'log': str(base / f'{name}.log'),
                    'err': str(base / f'{name}.err.log'), 'result': str(base / f'{name}.result.json'), 'claim': str(base / f'{name}.claim.json'),
                    'task': {'key': 'k'}}
            (base).mkdir(exist_ok=True)
            (base / f'{name}.task.json').write_text(json.dumps(spec))
            run = subprocess.run([sys.executable, str(HERE / 'run_task.py'), str(base / f'{name}.task.json'), '--token', f'tok-{name}'],
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads((base / f'{name}.result.json').read_text())
            self.assertEqual((result['exit'], result['token'], result['attempt']), (expect_exit, f'tok-{name}', 2))
            self.assertIsInstance(result['finished'], float)
            claim = json.loads((base / f'{name}.claim.json').read_text())
            self.assertEqual((claim['token'], claim['task'], claim['attempt']), (f'tok-{name}', {'key': 'k'}, 2))
            self.assertIsInstance(claim['wrapper_pid'], int)
            if name == 'ok':
                self.assertEqual(result['last_json'], {'status': 'ok', 'n': 1})
                self.assertIn('progress', (base / 'ok.log').read_text())
                self.assertIsInstance(claim['builder_pid'], int)
            if name == 'fail':
                self.assertIsNone(result['last_json'])
            if name == 'stderr':                                             # stderr is kept in its own log and never read as a verdict
                self.assertIsNone(result['last_json'])
                self.assertIn('"status": "ok"', (base / 'stderr.err.log').read_text())
            if name == 'missing':
                self.assertIn('start_error', result)
        self.assertEqual([p.name for p in base.glob('*.tmp')], [])
        # an unreadable task file: nothing to write a result to, a non-zero exit (the orchestrator then sees a lost task)
        (base / 'bad.task.json').write_text('{nope')
        bad = subprocess.run([sys.executable, str(HERE / 'run_task.py'), str(base / 'bad.task.json')], capture_output=True)
        self.assertNotEqual(bad.returncode, 0)

    def test_env_reaches_the_command(self):
        base = Path(self.temp.name)
        spec = {'id': 2, 'argv': [sys.executable, '-c', 'import os,json;print(json.dumps({"v":os.environ["BODY_FIT_GPU"],"u":os.environ["PYTHONUTF8"]}))'],
                'env': orchestrator.TASK_ENV, 'log': str(base / 'e.log'), 'result': str(base / 'e.result.json')}
        result = run_task.run(spec)
        self.assertEqual(result['last_json'], {'v': '1', 'u': '1'})


# ================================================================================================================ orchestrator

class PoolTests(Phase3Case):
    def test_classify_failures(self):
        c = orchestrator.classify
        self.assertEqual(c({'exit': 0, 'last_json': {'status': 'ok'}})[0], True)
        self.assertEqual(c({'exit': 0, 'last_json': {'status': 'current'}})[0], True)
        self.assertEqual(c({'exit': 0, 'last_json': None}), (False, orchestrator.NO_VERDICT, False))      # F10: exit 0 without a verdict fails
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'ok'}})[0], False)
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'missing input: x'}}), (False, 'missing input: x', False))
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'no garment found for lower_leg.r (boot)'}})[2], False)
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'inputs changed during build (retry)', 'retryable': True}})[2], True)
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'required slot lower_arm.l missing'}})[2], False)
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'source changed: x'}})[2], False)
        self.assertEqual(c({'exit': 3, 'last_json': None})[2], True)                      # a crash without a verdict is transient
        self.assertEqual(c({'exit': -1, 'last_json': None, 'start_error': 'FileNotFoundError: x'})[2], True)
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'ValueError: bad geometry'}})[2], False)    # deterministic code error
        self.assertEqual(c({'exit': 1, 'last_json': {'status': 'failed', 'error': 'PermissionError: [Errno 13] x'}})[2], True)

    def test_presence_and_pool_limits(self):
        settings = self.root / '.codex_jobs' / '_app' / 'settings.json'
        self.assertEqual(orchestrator.pool_status(self.root, 5.0, None)['limit'], 1)          # present: default 1
        self.assertEqual(orchestrator.pool_status(self.root, 299.0, None)['limit'], 1)
        self.assertEqual(orchestrator.pool_status(self.root, 300.0, None)['limit'], 4)        # away: default 4
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({'layer_workers_present': 2, 'layer_workers_away': 6, 'build_stall_minutes': 7}))
        self.assertEqual((orchestrator.pool_status(self.root, 1, None)['limit'], orchestrator.pool_status(self.root, 999, None)['limit']), (2, 6))
        self.assertEqual((orchestrator.read_settings(self.root)['build_stall_minutes'], builds.stall_minutes(self.root)), (7, 7))
        settings.write_text(json.dumps({'layer_workers_present': -3, 'layer_workers_away': 'x', 'build_stall_minutes': 0}))
        self.assertEqual((orchestrator.pool_status(self.root, 1, None)['limit'], orchestrator.pool_status(self.root, 999, None)['limit']), (1, 4))
        self.assertEqual(builds.stall_minutes(self.root), 30)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))
        self.assertEqual((orchestrator.pool_status(self.root, 1, None)['limit'], orchestrator.pool_status(self.root, 999, None)['limit']), (0, 0))
        mode.write_text(json.dumps({'mode': 'pause-conversions'}))            # only a full pause stops the layers
        self.assertEqual(orchestrator.pool_status(self.root, 999, None)['limit'], 4)

    def test_presence_file_when_fresh_else_last_input(self):
        presence = Path(self.temp.name) / 'presence.json'
        old = orchestrator.PRESENCE_FILE
        orchestrator.PRESENCE_FILE = presence
        try:
            now = time.time()
            presence.write_text(json.dumps({'updated_unix': now - 5, 'user_idle_seconds': 4000}))
            self.assertEqual(orchestrator.idle_seconds(now), 4000.0)
            presence.write_text(json.dumps({'updated_unix': now - 31, 'user_idle_seconds': 4000}))        # stale: the file is not trusted
            with unittest_mock_win(None):
                self.assertIsNone(orchestrator.idle_seconds(now))
            with unittest_mock_win(12.0):
                self.assertEqual(orchestrator.idle_seconds(now), 12.0)
            presence.write_text('{broken')
            with unittest_mock_win(7.0):
                self.assertEqual(orchestrator.idle_seconds(now), 7.0)
            with unittest_mock_win(None):
                self.assertTrue(orchestrator.pool_status(self.root, None, None)['present'])             # unknown = present
        finally:
            orchestrator.PRESENCE_FILE = old

    def test_lane_limits_present_away_and_pause(self):
        q = taskqueue.for_root(self.root)
        self.control(default='sleep:4')
        for i in range(6):
            q.enqueue('layers', f'k{i}', 's', f'human_male/outfit{i}', {'race': 'human_male', 'module_dir': str(self.module(f'j{i}')), 'lod': '0p2'})
        orch = self.orch(raw=True)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))
        self.idle_value = 5000.0
        self.assertEqual(orch.tick()['started'], 0)                                       # paused: nothing starts even when away
        mode.write_text(json.dumps({'mode': 'auto'}))
        self.idle_value = 5.0
        self.assertEqual((orch.tick()['started'], len(q.tasks(state='running'))), (1, 1))      # present: one at a time
        self.assertEqual(orch.tick()['started'], 0)
        self.idle_value = 1000.0
        self.assertEqual(orch.tick()['started'], 3)                                       # away: four at once (one already runs)
        self.assertEqual(len(q.tasks(state='running')), 4)
        self.assertEqual(len(q.tasks(state='queued')), 2)
        mode.write_text(json.dumps({'mode': 'pause'}))
        self.assertEqual(orch.tick()['started'], 0)
        self.assertEqual(len(q.tasks(state='running')), 4)                                # a pause never stops a running build
        # the pool is shared by both lanes: bare tasks count against the same limit
        self.assertEqual(orchestrator.queue_state(self.root, True)['workers']['limit'], 0)

    def test_bare_goes_first_then_the_layers_of_its_race(self):
        q = taskqueue.for_root(self.root)
        self.control(default='ok')
        self.idle_value = 1000.0
        mod = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        (mod / 'reduced').mkdir(parents=True)
        (mod / 'reduced' / 'lod_error_0p2.glb').write_bytes(b'x')
        layers = q.enqueue('layers', 'L1', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'}, priority=1)
        other = q.enqueue('layers', 'L2', 's', 'dwarf_male/outfit', {'race': 'dwarf_male', 'module_dir': str(mod.parents[1] / 'dwarf_male' / 'outfit'), 'lod': '0p2'})
        (mod.parents[1] / 'dwarf_male' / 'outfit').mkdir(parents=True)
        bare = q.enqueue('bare', 'B1', None, 'human_male', {'race': 'human_male'}, priority=3)
        orch = self.orch(raw=True)
        self.started.append(orch)
        orch.tick()
        running = {t['id'] for t in q.tasks(state='running')}
        self.assertEqual(running, {bare, other})              # the layers task of human_male waits for its bare task; dwarf_male is not blocked
        self.assertEqual(q.get(layers)['state'], 'queued')
        self.drive(orch, lambda: q.get(bare)['state'] == 'done')
        self.drive(orch, lambda: q.get(layers)['state'] in ('done', 'failed'))
        self.assertGreaterEqual(q.get(layers)['started'], q.get(bare)['started'])        # (it may start as soon as the bare build is published)
        # a current bare build releases the layers even while another bare task of the race is queued
        fresh = q.enqueue('bare', 'B2', None, 'human_male', {'race': 'human_male'})
        again = q.enqueue('layers', 'L3', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        self.control(default='sleep:3')
        self.idle_value = 5.0                                 # present: one at a time; bare B2 queued first in priority order
        orch.tick()
        self.assertEqual(q.get(fresh)['state'], 'running')
        self.idle_value = 1000.0
        orch.tick()
        self.assertEqual(q.get(again)['state'], 'running')    # bare:human_male is current, so L3 need not wait

    def test_retry_rules(self):
        q = taskqueue.for_root(self.root)
        self.idle_value = 1000.0
        mod = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        (mod / 'reduced').mkdir(parents=True)
        args = lambda name: {'race': 'human_male', 'module_dir': str(mod.parents[1] / name / 'outfit'), 'lod': '0p2'}       # noqa: E731
        modes = ('invalid', 'garment', 'transient', 'fail_once', 'crash', 'die', 'silent', 'stderr_json', 'lie')
        ids = {mode: q.enqueue('layers', f'k-{mode}', 's', f'{mode}/outfit', args(mode)) for mode in modes}
        self.control(**{f'{m}/outfit': m for m in ids})
        # the fake script reads the unit from the module dir: <set>/<job>/<race>/<module> -> target "<race>/outfit"; give it a per-mode race
        for mode in ids:
            (mod.parents[1] / mode / 'outfit').mkdir(parents=True, exist_ok=True)
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.drive(orch, self.settled, 150)
        final = {mode: q.get(i) for mode, i in ids.items()}
        self.assertEqual((final['invalid']['state'], final['invalid']['attempts']), ('failed', 1))      # invalid input: no retry
        self.assertIn('missing input', final['invalid']['error'])
        self.assertEqual((final['garment']['state'], final['garment']['attempts']), ('failed', 1))      # missing required slot: no retry
        self.assertEqual((final['transient']['state'], final['transient']['attempts']), ('failed', 3))   # 2 automatic retries
        self.assertEqual((final['fail_once']['state'], final['fail_once']['attempts']), ('done', 2))
        self.assertEqual((final['crash']['state'], final['crash']['attempts']), ('failed', 3))          # no verdict: transient
        self.assertEqual((final['die']['state'], final['die']['attempts']), ('failed', 3))              # the builder died with no output at all
        # F10: exit 0 without a verdict on STDOUT is a failure (stderr is never read as a verdict); a verdict without its publication too
        self.assertEqual((final['silent']['state'], final['silent']['attempts'], final['silent']['error']), ('failed', 1, orchestrator.NO_VERDICT))
        self.assertEqual((final['stderr_json']['state'], final['stderr_json']['error']), ('failed', orchestrator.NO_VERDICT))
        self.assertEqual(final['lie']['state'], 'failed')
        self.assertIn('not the valid publication', final['lie']['error'])
        self.assertTrue(any(e['kind'] == 'retry' for e in q.events()))

    def test_backoff_delays_the_next_attempt(self):
        orchestrator.BACKOFF = 60.0
        q = taskqueue.for_root(self.root)
        self.idle_value = 1000.0
        mod = self.root / 'models' / 's' / 'j1' / 'human_male' / 'outfit'
        (mod / 'reduced').mkdir(parents=True)
        task = q.enqueue('layers', 'kb', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        self.control(default='transient')
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.drive(orch, lambda: q.get(task)['attempts'] == 1 and q.get(task)['state'] == 'queued')
        row = q.get(task)
        self.assertGreater(row['not_before'], time.time() + 50)
        self.assertEqual(orch.tick()['started'], 0)           # waiting for the backoff
        self.assertIn('inputs changed', row['error'])

    def test_attempt_paths_are_per_attempt_and_late_receipts_are_ignored(self):
        """F5: every attempt has its own log / result / claim; a result carrying another token never finishes the current attempt."""
        q = taskqueue.for_root(self.root)
        self.idle_value = 1000.0
        mod = self.module('j1')
        task = q.enqueue('layers', 'kp', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        self.control(default='fail_once')
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.drive(orch, lambda: q.get(task)['state'] == 'done')
        logs = orch.logs
        self.assertTrue((logs / f'{task}-a1.result.json').is_file() and (logs / f'{task}-a2.result.json').is_file())
        self.assertTrue((logs / f'{task}-a1.claim.json').is_file() and (logs / f'{task}-a2.claim.json').is_file())
        first = json.loads((logs / f'{task}-a1.result.json').read_text())
        second = json.loads((logs / f'{task}-a2.result.json').read_text())
        self.assertNotEqual(first['token'], second['token'])
        # a running attempt with a stray result file of another attempt: ignored
        other = q.enqueue('layers', 'kq', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        self.control(default='sleep:3')
        orch.tick()
        row = q.get(other)
        self.assertEqual(row['state'], 'running')
        Path(orchestrator.result_path(row)).write_text(json.dumps({'token': 'someone-else', 'exit': 0, 'last_json': {'status': 'ok', 'build_id': 'x'}}))
        orch.tick()
        self.assertEqual(q.get(other)['state'], 'running')
        self.drive(orch, lambda: q.get(other)['state'] in ('done', 'failed'))
        self.assertEqual(q.get(other)['state'], 'done')

    def test_a_crash_between_commit_and_spawn_or_after_spawn_never_starts_a_build_twice(self):
        """F5: the attempt is committed before the spawn; after a crash the claim (or the token on a command line) decides."""
        q = taskqueue.for_root(self.root)
        self.idle_value = 1000.0
        mod = self.module('j1')
        self.control(default='sleep:2')

        def crash(_task):
            raise orchestrator.SimulatedCrash()
        # 1. crash AFTER the wrapper started, BEFORE its pid was recorded: the restart adopts it through its claim
        after = q.enqueue('layers', 'after', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        first = self.orch(raw=True)
        first.faults['spawned'] = crash
        with self.assertRaises(orchestrator.SimulatedCrash):
            first.tick()
        row = q.get(after)
        self.assertEqual((row['state'], row['pid'], row['attempts']), ('starting', None, 1))
        for _ in range(100):
            if first._claim(row):
                break
            time.sleep(0.05)
        second = self.orch(raw=True)
        self.started.append(second)
        self.assertEqual(second.adopt(), {'adopted': 1, 'finished': 0, 'lost': 0})
        self.assertEqual(q.get(after)['state'], 'running')
        self.drive(second, lambda: q.get(after)['state'] in ('done', 'failed'))
        self.assertEqual((q.get(after)['state'], q.get(after)['attempts']), ('done', 1))
        self.assertEqual(self.runs('human_male/outfit', str(mod)), 1)                  # started once
        # 2. a crash right after the commit (nothing spawned): no claim, no process with the token -> lost, retried once
        other_mod = self.module('j2', race='dwarf_male')
        before = q.enqueue('layers', 'before', 's', 'dwarf_male/outfit', {'race': 'dwarf_male', 'module_dir': str(other_mod), 'lod': '0p2'})
        third = self.orch(raw=True)
        third.faults['claimed'] = crash
        with self.assertRaises(orchestrator.SimulatedCrash):
            third.tick()
        self.assertEqual(q.get(before)['state'], 'starting')
        self.assertEqual(self.orch(raw=True).adopt(), {'adopted': 0, 'finished': 0, 'lost': 1})
        self.assertEqual((q.get(before)['state'], q.get(before)['attempts']), ('queued', 1))
        self.drive(second, lambda: q.get(before)['state'] in ('done', 'failed'))
        self.assertEqual((q.get(before)['state'], q.get(before)['attempts']), ('done', 2))
        self.assertEqual(self.runs('dwarf_male/outfit', str(other_mod)), 1)

    def test_adoption_checks_the_process_identity(self):
        q = taskqueue.for_root(self.root)
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        logs = self.root / '.codex_jobs' / '_app' / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        task = q.enqueue('layers', 'adopt', 's', 'human_male/outfit', {'race': 'human_male'})
        q.claim(task, 'tok-1', str(logs / f'{task}-a1.log'))
        q.mark_running(task, 'tok-1', child.pid, orchestrator.create_time(child.pid))
        fresh = self.orch(raw=True)
        self.assertEqual(fresh.adopt(), {'adopted': 1, 'finished': 0, 'lost': 0})
        self.assertEqual(q.get(task)['state'], 'running')
        # a result file of this attempt finishes it (the verdict must name the valid publication: a raw task with no module has none -> retried)
        (logs / f'{task}-a1.result.json').write_text(json.dumps({'token': 'tok-1', 'exit': 1, 'last_json': {'status': 'failed', 'error': 'missing input: x'}}))
        fresh.tick()
        self.assertEqual(q.get(task)['state'], 'failed')
        if psutil is not None:                  # a pid that is alive but is ANOTHER process (create time differs) is not adopted
            other = q.enqueue('layers', 'reused', 's', 'human_male/body_armor', {'race': 'human_male'})
            q.claim(other, 'tok-2', str(logs / f'{other}-a1.log'))
            q.mark_running(other, 'tok-2', child.pid, orchestrator.create_time(child.pid) - 1000)
            self.assertEqual(self.orch(raw=True).adopt(), {'adopted': 0, 'finished': 0, 'lost': 1})
            self.assertEqual((q.get(other)['state'], 'lost' in q.get(other)['error']), ('queued', True))      # lost -> automatic retry
        lost = q.enqueue('layers', 'dead', 's', 'dwarf_male/outfit', {'race': 'dwarf_male'}, max_attempts=1)
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        q.claim(lost, 'tok-3', str(logs / f'{lost}-a1.log'))
        q.mark_running(lost, 'tok-3', dead.pid, None)
        self.assertEqual(self.orch(raw=True).adopt()['lost'], 1)
        self.assertEqual((q.get(lost)['state'], q.get(lost)['error'].startswith('lost')), ('failed', True))

    def test_a_server_restart_keeps_a_running_build(self):
        """The wrapper is detached: dropping the orchestrator (server stop) leaves the build running; a new one finishes it."""
        q = taskqueue.for_root(self.root)
        self.idle_value = 1000.0
        mod = self.module('j1')
        self.control(default='sleep:3')
        task = q.enqueue('layers', 'keep', 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        first = self.orch(raw=True)
        first.tick()
        pid = q.get(task)['pid']
        self.assertTrue(orchestrator.pid_alive(pid))
        second = self.orch(raw=True)
        self.started.append(second)
        self.assertEqual(second.adopt()['adopted'], 1)
        self.drive(second, lambda: q.get(task)['state'] in ('done', 'failed'))
        self.assertEqual((q.get(task)['state'], q.get(task)['attempts']), ('done', 1))          # never started twice

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_a_stalled_build_is_shown_and_kill_retry_stops_builder_and_wrapper(self):
        """F10: no log growth for build_stall_minutes -> `stalled`; Kill & retry kills the builder, then the wrapper, and queues a fresh attempt."""
        settings = self.root / '.codex_jobs' / '_app' / 'settings.json'
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({'build_stall_minutes': 1}))
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        self.build_bare(*RACES)
        q = taskqueue.for_root(self.root)
        for task in q.tasks(lane='bare'):
            q.cancel(task['id'])
        self.control(default='sleep:120')
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 5.0
        orch.tick()
        row = q.tasks(state='running')[0]
        for _ in range(200):
            claim = orch._claim(row)
            if claim and claim.get('builder_pid'):
                break
            time.sleep(0.05)
        orch.tick()
        row = q.get(row['id'])
        self.assertEqual(row['builder_pid'], claim['builder_pid'])
        self.assertEqual(self.post('/api/v2/queue', {'op': 'kill_retry', 'id': row['id'], 'token': row['token']})[0], 400)          # not stalled yet
        for _ in range(200):                                                # the builder has printed its first line (then stays silent)
            if 'fake build' in Path(row['log']).read_text(errors='replace'):
                break
            time.sleep(0.05)
        time.sleep(0.3)
        old = time.time() - 300
        for path in (Path(row['log']), Path(row['log'][:-4] + '.err.log')):
            os.utime(path, (old, old))
        if True:
            row_view = next(t for t in self.get('/api/v2/queue')[1]['tasks'] if t['id'] == row['id'])
        self.assertEqual((row_view['state'], row_view['stalled']), ('stalled', True))
        unit_task = self.item()['builds'][row['unit']]['task']
        self.assertEqual(unit_task['state'], 'stalled')
        self.assertEqual(row_view['token'], row['token'])                     # the attempt the client sees
        self.assertEqual(self.post('/api/v2/queue', {'op': 'kill_retry', 'id': row['id']})[0], 400)                         # R6: token required
        status, body = self.post('/api/v2/queue', {'op': 'kill_retry', 'id': row['id'], 'token': 'another-attempt'})
        self.assertEqual((status, body['code']), (409, 'changed'))
        status, body = self.post('/api/v2/queue', {'op': 'kill_retry', 'id': row['id'], 'token': row['token']})
        self.assertEqual((status, body['kill_requested']), (200, True), body)
        builder, wrapper = psutil.Process(claim['builder_pid']), psutil.Process(row['pid'])
        self.control(default='ok')
        orch.tick()
        for proc in (builder, wrapper):
            with contextlib.suppress(psutil.Error):
                proc.wait(10)
            self.assertFalse(proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE)
        after = q.get(row['id'])
        self.assertIn('killed by the user', after['error'] or '')
        self.drive(orch, self.settled)
        self.assertEqual(q.get(row['id'])['state'], 'done')
        self.assertTrue((orch.logs / f'{row["id"]}-a2.log').is_file())


class unittest_mock_win:
    """Context manager replacing orchestrator.win_idle_seconds."""
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        self.old = orchestrator.win_idle_seconds
        orchestrator.win_idle_seconds = lambda: self.value

    def __exit__(self, *exc):
        orchestrator.win_idle_seconds = self.old


# ============================================================================================================== approvals

class ApprovalTests(Phase3Case):
    def test_approve_3d_validation_and_snapshot(self):
        self.job('s', 'j1', 'completed', (('human_male', 'outfit'), ('dwarf_male', 'outfit')), state='converted')
        self.reduce('s', 'j1', 'human_male', 'outfit', lod='0p1')                          # one saved pick, one default
        self.job('t', 'j1', 'processing', (('human_male', 'outfit'),))                     # a set that is not reduced
        status, body = self.act('set:t', 'approve', rev=0, args={'units': {'human_male/outfit': {'job': 'j1', 'lod': '0p2'}}})
        self.assertEqual(status, 400)
        self.assertIn('human_male/outfit (converting)', body['error'])
        status, body = self.approve('s', 0)                                                # dwarf_male has no reduced module yet
        self.assertEqual(status, 400)
        self.assertIn('dwarf_male/outfit (missing)', body['error'])
        self.reduce('s', 'j1', 'dwarf_male', 'outfit')
        units, lods = self.shown('s')
        self.assertEqual((units, lods), ({'human_male/outfit': {'job': 'j1', 'lod': '0p1'}, 'dwarf_male/outfit': {'job': 'j1', 'lod': '0p2'}},
                                         {'dwarf_male/outfit': '0p2'}))
        self.assertEqual(self.act('set:s', 'approve', args={'units': units})[0], 400)             # rev is required
        for bad in ({'units': 'x'}, {}, {'units': {}}, {'units': units, 'lods': {'dwarf_male/outfit': '0p9'}},
                    {'units': units | {'dwarf_male/outfit': {'job': 'j1', 'lod': '0p9'}}}, {'units': units, 'lods': {'dwarf_male/outfit': '0p4'}}):
            self.assertEqual(self.act('set:s', 'approve', rev=0, args=bad)[0], 400, bad)
        # F1: anything that differs from what the server has is a 409 `changed` with the list of changes
        for shown, why in ((units | {'human_male/outfit': {'job': 'j1', 'lod': '0p4'}}, 'lod'),            # contradicts the saved pick
                           (units | {'dwarf_male/outfit': {'job': 'other', 'lod': '0p2'}}, 'job'),
                           ({'human_male/outfit': units['human_male/outfit']}, 'missing'),
                           (units | {'elf_male/outfit': {'job': 'j1', 'lod': '0p2'}}, 'extra')):
            status, body = self.approve('s', 0, units=shown)
            self.assertEqual((status, body['code']), (409, 'changed'), why)
            self.assertTrue(body['changes'], why)
            self.assertEqual(body['item']['id'], 'set:s')
        status, body = self.approve('s', 0, lods={})                                     # the dwarf cell was shown as saved: it is not
        self.assertEqual((status, body['code']), (409, 'changed'))
        status, body = self.approve('s', 9)
        self.assertEqual((status, body['code']), (409, 'rev'))
        self.assertFalse((self.root / 'models/s/pipeline_v2.json').exists())               # nothing was written by any refusal
        self.assertFalse((self.root / 'models/s/j1/dwarf_male/outfit/chosen_lod.json').exists())
        self.assertEqual(taskqueue.for_root(self.root).tasks(), [])
        # the approval
        status, body = self.approve('s', 0)
        self.assertEqual(status, 200, body)
        self.assertEqual((body['rev'], body['stage']), (1, '3d'))
        self.assertEqual(body['undo'], {'verb': 'unapprove', 'id': 'set:s', 'args': {'to': '3d'}, 'rev': 1})
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        approval = data['lod_approval']
        self.assertEqual(sorted(approval['required_races']), ['dwarf_male', 'human_male'])
        self.assertEqual((approval['units']['human_male/outfit']['lod'], approval['units']['dwarf_male/outfit']['lod']), ('0p1', '0p2'))
        for key, unit in approval['units'].items():
            race, module = key.split('/')
            glb = self.root / 'models/s/j1' / race / module / 'reduced' / f'lod_error_{unit["lod"]}.glb'
            self.assertEqual((unit['job'], unit['glb_sha256']), ('j1', hashlib.sha256(glb.read_bytes()).hexdigest()))
        self.assertEqual(json.loads((self.root / 'models/s/j1/dwarf_male/outfit/chosen_lod.json').read_text())['lod'], '0p2')    # written with the approval
        self.assertEqual(data['history'][-1]['action'], 'approve_3d')
        tasks = taskqueue.for_root(self.root).tasks()
        sha = {k: v['glb_sha256'][:12] for k, v in approval['units'].items()}
        self.assertEqual(sorted(t['key'] for t in tasks), sorted([f'layers:s:human_male/outfit:0p1:j1:{sha["human_male/outfit"]}',
                                                                  f'layers:s:dwarf_male/outfit:0p2:j1:{sha["dwarf_male/outfit"]}',
                                                                  f'bare:human_male:{builds.body_sha12("human_male")}', f'bare:dwarf_male:{builds.body_sha12("dwarf_male")}']))
        layer = next(t for t in tasks if t['lane'] == 'layers' and t['unit'] == 'human_male/outfit')
        self.assertEqual((layer['set_name'], layer['args']['lod'], layer['args']['job'], layer['state']), ('s', '0p1', 'j1', 'queued'))
        self.assertTrue(Path(layer['args']['module_dir']).samefile(self.root / 'models/s/j1/human_male/outfit'))
        item = self.item()
        self.assertEqual((item['stage'], item['locked']), ('3d', True))
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {'human_male/outfit': 'queued', 'dwarf_male/outfit': 'queued'})
        self.assertIn('building 0/2', [b['text'] for b in item['card']['badges']])
        self.assertEqual({r: v['status'] for r, v in item['bare_builds'].items()}, {'human_male': 'queued', 'dwarf_male': 'queued'})
        self.assertEqual(self.approve('s', 1)[1].get('code'), 'approved')
        status, body = self.lod('s', 1, race='human_male', module='outfit', lod='0p4')
        self.assertEqual((status, body['code']), (409, 'locked'))
        # idempotent keys: unapprove + approve again re-uses the same tasks (cancelled ones come back)
        self.assertEqual(self.act('set:s', 'unapprove', rev=1)[0], 200)
        status, body = self.approve('s', 2)
        self.assertEqual(status, 200, body)
        self.assertEqual(len(taskqueue.for_root(self.root).tasks()), 4)

    def test_a_newer_conversion_at_the_same_rev_is_not_approved_in_place_of_the_shown_one(self):
        """F1 (the review's reproduction): the confirmation showed j1 at 0p2; a newer conversion with a saved 0p1 appears without a rev change."""
        self.full_set('s', 'j1')
        shown_units, shown_lods = self.shown('s')
        self.job('s', 'j2', 'completed', (('human_male', 'outfit'),), state='converted')
        self.reduce('s', 'j2', 'human_male', 'outfit', mtime=4_000_000_000, lod='0p1')
        self.assertEqual(self.item()['rev'], 0)
        status, body = self.approve('s', 0, units=shown_units, lods=shown_lods)
        self.assertEqual((status, body['code']), (409, 'changed'))
        self.assertTrue(any('human_male/outfit' in c and 'j2' in c for c in body['changes']), body['changes'])
        self.assertFalse((self.root / 'models/s/pipeline_v2.json').exists())

    def test_approve_refuses_pin_missing_and_wrong_stages(self):
        self.full_set('s')
        pin = {'schema': 1, 'rev': 4, 'lod_approval': {'units': {'human_male/outfit': {'job': 'gone', 'lod': '0p2'}}}}
        (self.root / 'models/s/pipeline_v2.json').write_text(json.dumps(pin))
        status, body = self.approve_aligned('s')
        self.assertEqual(status, 400)                                                     # aligned approve with a pin_missing unit
        self.assertEqual(self.act('set:nope', 'approve', rev=0)[0], 404)
        self.job('c', 'j', 'processing_views')
        status, body = self.act('set:c', 'approve', rev=0, args={'units': {'human_male/outfit': {'job': 'j', 'lod': '0p2'}}})
        self.assertEqual((status, 'views' in body['error']), (400, True))

    def test_unapprove_cancels_queued_tasks_but_not_running_ones(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        first = q.tasks(lane='layers')[0]
        self.assertTrue(q.claim(first['id'], 'tok', None))                       # pretend one build is running
        q.mark_running(first['id'], 'tok', None, None)
        status, body = self.act('set:s', 'unapprove', rev=1)
        self.assertEqual((status, body['stage'], body['cancelled']), (200, '3d', 1))        # the queued layers task; bare tasks belong to no set
        self.assertEqual(sorted(t['state'] for t in q.tasks()), ['cancelled', 'queued', 'queued', 'running'])
        item = self.item()
        self.assertEqual((item['locked'], item['decisions']['lod_approval'], item['builds']), (False, None, {}))
        self.assertEqual(self.act('set:s', 'unapprove', rev=2)[0], 400)                   # nothing left to send back
        # F6: the running build finishes once and is not re-queued for the withdrawn approval; Retry of it is refused
        orch = self.orch()
        q.finish(first['id'], 'tok', False, None, 'PermissionError: transient')
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': first['id']})[0], 400)
        # the dispatcher cancels (never starts) a queued task whose approval is gone; the reconcile step cancels the bare tasks no set needs
        orch.tick()
        self.assertEqual(sorted(t['state'] for t in q.tasks()), ['cancelled', 'cancelled', 'cancelled', 'failed'])

    def test_the_queue_is_a_derived_cache_of_the_approval(self):
        """F7 / F9: a failing queue never rolls back or blocks an approval; reconcile queues what is missing and cancels what has no approval."""
        self.sets_ready()
        with mock.patch.object(taskqueue.TaskQueue, 'enqueue', side_effect=taskqueue.QueueError('queue database: disk I/O error')):
            status, body = self.approve('s', 0)
        self.assertEqual(status, 200, body)
        self.assertIn('disk I/O error', body['queue_error'])
        self.assertTrue(self.item()['locked'])
        q = taskqueue.for_root(self.root)
        self.assertEqual(q.tasks(), [])
        orch = self.orch()
        out = orch.reconcile()
        self.assertIn('s', out['queued'])
        self.assertEqual(len(q.tasks(state='queued')), 4)
        self.assertEqual(orch.reconcile()['queued'], {})                                  # idempotent
        # the approval is withdrawn behind the server's back (a lost queue cancel): reconcile cancels the tasks
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        data['lod_approval'] = None
        (self.root / 'models/s/pipeline_v2.json').write_text(json.dumps(data))
        catalog.invalidate()
        self.assertEqual(orch.reconcile()['cancelled'], 4)

    def test_races_are_frozen_by_the_3d_approval(self):
        """F3: drop / undrop are refused while the 3D approval exists (Back to 3D first)."""
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        status, body = self.act('set:s', 'drop_race', rev=1, args={'race': 'dwarf_male'})
        self.assertEqual((status, body['code']), (409, 'approved'))
        self.assertEqual(self.act('set:s', 'unapprove', rev=1)[0], 200)
        self.assertEqual(self.act('set:s', 'drop_race', rev=2, args={'race': 'dwarf_male'})[0], 200)
        self.assertEqual(self.approve('s', 3)[0], 200)
        status, body = self.act('set:s', 'undrop_race', rev=4, args={'race': 'dwarf_male'})
        self.assertEqual((status, body['code']), (409, 'approved'))

    def test_amount_changes_and_groups(self):
        orch, _ = self.approve_and_build()
        post = lambda **b: self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 50, 'rev': self.item()['rev']} | b)     # noqa: E731
        status, body = post()
        self.assertEqual((status, body['rev'], body['amount']), (200, 2, {'human_male': {'outfit': 50}}))
        for bad in ({'group': 'body'}, {'group': 'limbs'}, {'value': -1}, {'value': 101}, {'value': 5.5}, {'value': True}, {'value': '5'}, {'race': 'elf_male'},
                    {'group': 7}):            # (value null is the reset to the automatic Amount since 2026-12-02: AutoAmountTests)
            self.assertEqual(post(**bad)[0], 400, bad)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'rev': self.item()['rev']})[0], 400)  # no value
        self.assertEqual(post(rev=0)[0], 409)
        status, body = post()                                                              # the same value: nothing written
        self.assertEqual((status, body['rev']), (200, 2))
        self.assertEqual(post(value=0)[1]['rev'], 3)                                       # 0 is allowed
        self.assertEqual(post(value=100, group='outfit', race='dwarf_male')[0], 200)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 5, 'rev': 4}, token=False)[0], 403)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:nope', 'race': 'human_male', 'group': 'outfit', 'value': 5, 'rev': 4})[0], 404)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 5})[0], 400)           # rev required

    def test_amount_needs_the_3d_approval_and_armour_groups(self):
        self.full_set('a', 'j1', ('body_armor', 'right_gauntlet_boot'))
        body = {'id': 'set:a', 'race': 'human_male', 'group': 'body', 'value': 40, 'rev': 0}
        self.assertEqual(self.post('/api/v2/amount', body)[0], 400)                        # not approved yet
        self.assertEqual(self.approve('a', 0)[0], 200)
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 1})[0], 200)
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 2, 'group': 'gloves', 'value': 25})[0], 200)
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 3, 'group': 'outfit'})[0], 400)           # armour has no `outfit`
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 3, 'group': 'limbs'})[0], 400)            # ... and no `limbs` any more (2026-12-05)
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 3, 'group': 'glove_size'})[0], 400)       # no glove with the morph target
        self.assertEqual(self.item('a')['decisions']['amount'], {'human_male': {'body': 40, 'gloves': 25}})
        self.assertEqual(self.post('/api/v2/amount', body | {'rev': 3, 'group': 'boots', 'value': 15})[0], 200)
        self.assertEqual(self.item('a')['decisions']['amount'], {'human_male': {'body': 40, 'gloves': 25, 'boots': 15}})

    # ------------------------------------------------------------------------------------------------ outfit shoes (user 2026-11-28)
    def shoes_post(self, name='s', **body):
        return self.post('/api/v2/shoes', {'id': f'set:{name}', 'race': 'human_male', 'join': 'knee', 'source': 'own', 'rev': self.item(name)['rev']} | body)

    def test_outfit_builds_carry_both_joins_the_shoes_and_the_auto_pick(self):
        self.control(shoes={'dwarf_male/outfit': {'join': 'ankle', 'barefoot': True, 'reason': 'barefoot: only 0 % of the right foot is garment'},
                            'human_male/outfit': {'join': 'knee', 'barefoot': False, 'reason': 'a boot: its colour (secondary) rises 50 % of the way up the shin'}})
        orch, _ = self.approve_and_build()
        item = self.item()
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        self.assertEqual(sorted(item['builds']['human_male/outfit']['slots']), sorted(OUTFIT_SLOTS + SHOE_SLOTS))
        self.assertEqual(sorted(item['builds']['dwarf_male/outfit']['slots']), sorted(OUTFIT_SLOTS))               # barefoot: no shoe layers
        self.assertEqual(sorted(item['bare']['human_male']), sorted(BARE5_SLOTS))                               # (contract 5: + the game hands & bare shins)
        human, dwarf = item['shoes']['human_male'], item['shoes']['dwarf_male']
        self.assertEqual(human['joins'], {'knee': {'outfit': True, 'own': True}, 'ankle': {'outfit': True, 'own': True}})
        self.assertEqual((human['auto']['join'], human['auto']['source'], human['saved'], human['choice']), ('knee', 'own', None, {'join': 'knee', 'source': 'own'}))
        self.assertIn('a boot', human['auto']['reason'])                                                       # the tooltip
        self.assertEqual(dwarf['joins'], {'knee': {'outfit': True, 'own': False}, 'ankle': {'outfit': True, 'own': False}})
        self.assertEqual((dwarf['auto']['source'], dwarf['choice']), ('bare', {'join': 'ankle', 'source': 'bare'}))
        # GET /api/v2/layers: the shoes are their own Amount group and every outfit row carries the set's shown choice
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'shoes', 'value': 30, 'rev': item['rev']})[0], 200)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 70, 'rev': self.item()['rev']})[0], 200)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's'}
        self.assertEqual(sorted(rows), sorted(OUTFIT_SLOTS + SHOE_SLOTS))
        self.assertEqual({rows[s]['amount'] for s in SHOE_SLOTS}, {30})
        self.assertEqual({rows[s]['amount'] for s in OUTFIT_SLOTS}, {70})
        self.assertEqual({json.dumps(r['shoes'], sort_keys=True) for r in rows.values()}, {json.dumps({'join': 'knee', 'source': 'own'})})
        self.assertEqual(self.item()['decisions']['amount'], {'human_male': {'shoes': 30, 'outfit': 70}})

    def test_shoes_choice_is_saved_like_an_amount(self):
        orch, _ = self.approve_and_build()
        rev = self.item()['rev']
        self.assertEqual(self.item()['shoes']['human_male']['choice'], {'join': 'ankle', 'source': 'own'})          # the fake builder's default
        status, body = self.shoes_post()
        self.assertEqual((status, body['rev'], body['shoes'], body['stage']), (200, rev + 1, {'human_male': {'join': 'knee', 'source': 'own'}}, 'aligned'))
        self.assertEqual((body['state']['saved'], body['state']['choice'], body['state']['auto']['join']),
                         ({'join': 'knee', 'source': 'own'}, {'join': 'knee', 'source': 'own'}, 'ankle'))
        status, body = self.shoes_post()                                                       # the same value: nothing written
        self.assertEqual((status, body['rev']), (200, rev + 1))
        self.assertEqual(self.shoes_post(rev=0)[0], 409)                                         # the optimistic rev, as for the amounts
        self.assertEqual(self.shoes_post(source='bare', join='ankle')[1]['shoes']['human_male'], {'join': 'ankle', 'source': 'bare'})
        for bad in ({'join': 'shin'}, {'source': 'other'}, {'source': 'set:'}, {'source': 7}, {'race': 'elf_male'}, {'race': 7}, {'source': 'set:nope'},
                    {'source': 'set:s'}, {'join': 'knee', 'source': None}):
            self.assertEqual(self.shoes_post(**bad)[0], 400, bad)
        self.assertEqual(self.post('/api/v2/shoes', {'id': 'set:s', 'race': 'human_male', 'join': 'knee', 'source': 'own'})[0], 400)          # rev required
        self.assertEqual(self.post('/api/v2/shoes', {'id': 'set:nope', 'race': 'human_male', 'join': 'knee', 'source': 'own', 'rev': 1})[0], 404)
        self.assertEqual(self.post('/api/v2/shoes', {'id': 'set:s', 'race': 'human_male', 'join': 'knee', 'source': 'own', 'rev': 1}, token=False)[0], 403)
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual((data['shoes'], data['history'][-1]['action']), ({'human_male': {'join': 'ankle', 'source': 'bare'}}, 'shoes'))
        # join null: back to the automatic default
        status, body = self.shoes_post(join=None, source=None)
        self.assertEqual((status, body['shoes'], body['state']['saved'], body['state']['choice']), (200, {}, None, {'join': 'ankle', 'source': 'own'}))
        # another outfit's shoes of the same race at the same join
        orch2, _ = self.approve_and_build('o2')
        status, body = self.shoes_post(source='set:o2')
        self.assertEqual((status, body['shoes']['human_male']), (200, {'join': 'knee', 'source': 'set:o2'}), body)
        # batch `all: true`: applies to every eligible race in ONE write & rev bump, skips barefoot when source='own'
        rev_before = self.item('s')['rev']
        status, body = self.post('/api/v2/shoes', {'id': 'set:s', 'all': True, 'join': 'ankle', 'source': 'set:o2', 'rev': rev_before})
        self.assertEqual((status, body['rev'], sorted(body['applied']), body['skipped']),
                         (200, rev_before + 1, ['dwarf_male', 'human_male'], []), body)
        self.assertEqual(body['shoes'], {'human_male': {'join': 'ankle', 'source': 'set:o2'}, 'dwarf_male': {'join': 'ankle', 'source': 'set:o2'}})
        self.assertEqual(sorted(body['states']), ['dwarf_male', 'human_male'])
        # repeating the same batch writes nothing (rev stays)
        status, body = self.post('/api/v2/shoes', {'id': 'set:s', 'all': True, 'join': 'ankle', 'source': 'set:o2', 'rev': rev_before + 1})
        self.assertEqual((status, body['rev']), (200, rev_before + 1))
        # an armour set has no shoes choice; neither has an outfit before its 3D approval
        self.full_set('a', 'j1', ('body_armor', 'right_gauntlet_boot'))
        self.assertEqual(self.approve('a', 0)[0], 200)
        self.assertEqual(self.shoes_post('a')[0], 400)
        self.full_set('u', 'j1', ('outfit',))
        self.assertEqual(self.shoes_post('u')[0], 400)

    def test_knee_join_donor_shoes_get_the_bare_lower_leg_underneath_in_ready_json(self):
        """User 2026-12-14: another outfit's knee-join shoes have NO bare leg underneath by default (so the bare foot / shin never pokes
        through); toggling `bare_shin=True` adds shin-only bare layers (`shin.l`, `shin.r` - no foot) in ready.json (`shoes.bare_under`)."""
        orch, _ = self.approve_and_build()
        orch2, _ = self.approve_and_build('o2')
        # Default OFF: no bare leg under donor knee shoes
        self.assertEqual(self.shoes_post(source='set:o2', join='knee')[0], 200)
        status, body = self.approve_aligned()
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        shoes = ready['races']['human_male']['shoes']
        self.assertEqual((shoes['join'], shoes['source']), ('knee', 'set:o2'))
        self.assertNotIn('bare_shin', shoes)
        self.assertNotIn('bare_under', shoes)
        self.assertIn('donor', shoes)
        # Toggle bare_shin ON: shin-only bare layers (no foot) written to shoes.bare_under
        status, body = self.shoes_post(source='set:o2', join='knee', bare_shin=True)
        self.assertEqual(status, 200, body)
        self.assertEqual(body['state']['choice'], {'join': 'knee', 'source': 'set:o2', 'bare_shin': True})
        status, body = self.approve_aligned()
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        shoes = ready['races']['human_male']['shoes']
        self.assertTrue(shoes['bare_shin'])
        self.assertEqual(shoes['bare_under'], ['shin.l', 'shin.r'])
        self.assertTrue(all((self.root / ready['bare']['human_male'] / f'{slot}.glb').is_file() for slot in shoes['bare_under']))
        # Toggle bare_shin OFF, or switch to ankle / own: bare_shin stripped and no bare_under
        self.assertEqual(self.shoes_post(source='set:o2', join='knee', bare_shin=False)[0], 200)
        self.assertEqual(self.item()['shoes']['human_male']['choice'], {'join': 'knee', 'source': 'set:o2'})
        self.assertEqual(self.shoes_post(source='set:o2', join='ankle', bare_shin=True)[0], 200)
        self.assertEqual(self.item()['shoes']['human_male']['choice'], {'join': 'ankle', 'source': 'set:o2'})
        # Batch all=True preserves bare_shin across races
        status, body = self.post('/api/v2/shoes', {'id': 'set:s', 'all': True, 'join': 'knee', 'source': 'set:o2', 'bare_shin': True, 'rev': self.item()['rev']})
        self.assertEqual(status, 200, body)
        self.assertEqual(body['shoes']['human_male'], {'join': 'knee', 'source': 'set:o2', 'bare_shin': True})
        self.assertEqual(body['shoes']['dwarf_male'], {'join': 'knee', 'source': 'set:o2', 'bare_shin': True})
        # Bad bare_shin type rejected
        self.assertEqual(self.shoes_post(source='set:o2', join='knee', bare_shin='yes')[0], 400)
        # own shoes / barefoot: nothing under
        self.assertEqual(self.shoes_post(source='own', join='knee', bare_shin=True)[0], 200)
        self.assertEqual(self.item()['shoes']['human_male']['choice'], {'join': 'knee', 'source': 'own'})
        self.assertEqual(self.approve_aligned()[0], 200)
        shoes = json.loads((self.root / 'models/s/ready.json').read_text())['races']['human_male']['shoes']
        self.assertNotIn('bare_under', shoes)
        # catalog.skin_filled: true / {slot: truthy} of build.json metrics.skinfill; builds from before it have none
        self.assertFalse(catalog.skin_filled({'metrics': {}}, 'lower_leg.l'))
        self.assertTrue(catalog.skin_filled({'metrics': {'skinfill': True}}, 'lower_leg.l'))
        self.assertEqual((catalog.skin_filled({'metrics': {'skinfill': {'lower_leg.l': 1}}}, 'lower_leg.l'),
                          catalog.skin_filled({'metrics': {'skinfill': {'lower_leg.l': 1}}}, 'lower_leg.r')), (True, False))

    def test_shoes_are_sent_with_approve_and_written_to_ready_json(self):
        orch, _ = self.approve_and_build()
        orch2, _ = self.approve_and_build('o2')
        self.assertEqual(self.shoes_post(source='set:o2', join='ankle')[0], 200)
        args, rev = self.aligned_args(amount={'human_male': {'shoes': 40}})
        item = self.item()
        shown = {race: state['choice'] for race, state in item['shoes'].items()}
        self.assertEqual(shown, {'human_male': {'join': 'ankle', 'source': 'set:o2'}, 'dwarf_male': {'join': 'ankle', 'source': 'own'}})
        # the races with shoes must be the displayed ones (409 changed); a choice that is not built is a 400
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'shoes': {'human_male': shown['human_male']}})
        self.assertEqual((status, body['code']), (409, 'changed'))
        for bad in ({'join': 'knee', 'source': 'set:nope'}, {'join': 'hip', 'source': 'own'}, {'join': 'knee'}):
            self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'shoes': shown | {'dwarf_male': bad}})[0], 400, bad)
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'shoes': shown | {'dwarf_male': {'join': 'knee', 'source': 'bare'}}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        human, dwarf = ready['races']['human_male'], ready['races']['dwarf_male']
        self.assertEqual(human['amount'], {'outfit': 0, 'shoes': 40})
        self.assertEqual({k: human['shoes'][k] for k in ('join', 'source', 'outfit_slot', 'slots')},
                         {'join': 'ankle', 'source': 'set:o2', 'outfit_slot': 'outfit_above_ankle', 'slots': ['foot.l', 'foot.r']})
        self.assertNotIn('bare_under', human['shoes'])                                           # the ankle join cannot leave a shin band
        donor = human['shoes']['donor']
        self.assertEqual((donor['set'], donor['job'], donor['lod'], donor['build_id']), ('o2', 'j1', '0p2', self.item('o2')['builds']['human_male/outfit']['build_id']))
        for slot, rec in donor['slots'].items():
            path = self.root / rec['glb']
            self.assertTrue(rec['glb'].startswith(f'models/o2/j1/human_male/outfit/layers/{donor["build_id"]}/{slot}'), rec['glb'])
            self.assertEqual(rec['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(dwarf['shoes'], {'join': 'knee', 'source': 'bare', 'outfit_slot': 'outfit_above_knee', 'slots': ['lower_leg.l', 'lower_leg.r']})
        self.assertTrue(all((self.root / ready['bare']['dwarf_male'] / f'{slot}.glb').is_file() for slot in dwarf['shoes']['slots']))
        self.assertIn('outfit_above_knee', dwarf['units']['outfit']['slots'])
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        want = {'human_male': {'join': 'ankle', 'source': 'set:o2'}, 'dwarf_male': {'join': 'knee', 'source': 'bare'}}
        self.assertEqual((data['aligned_approval']['shoes'], data['shoes']), (want, want))                    # frozen, and saved like the amounts
        self.assertEqual(data['aligned_approval']['amount']['human_male'], {'outfit': 0, 'shoes': 40})
        # Completed shows the approved combination; a later change is flagged until it is approved again
        item = self.item()
        self.assertEqual((item['stage'], item['decisions']['aligned_approval']['shoes']), ('completed', want))
        self.assertEqual(self.shoes_post(join='ankle', source='own')[0], 200)
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertIn('shoes changed since approval', [b['text'] for b in card['badges']])
        status, body = self.approve_aligned()                                                # no args.shoes: the saved choice, else the default
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['shoes'], want | {'human_male': {'join': 'ankle', 'source': 'own'}})
        self.assertNotIn('donor', json.loads((self.root / 'models/s/ready.json').read_text())['races']['human_male']['shoes'])

    def test_a_build_from_before_the_shoe_joins_is_the_single_outfit_layer(self):
        """Contract 1 (no `contract` key, slot map {outfit}): still a valid publication; no shoes control, the approval and ready.json as before."""
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        for race in RACES:
            record = self.publish_current('s', 'j1', race, 'outfit')
            self.assertNotIn('contract', record)
        self.build_bare(*RACES)
        item = self.item()
        self.assertEqual((item['stage'], item['shoes']), ('aligned', {}))
        self.assertEqual({k: (v['status'], sorted(v['slots'])) for k, v in item['builds'].items()}, {f'{r}/outfit': ('published', ['outfit']) for r in RACES})
        self.assertEqual(self.shoes_post()[0], 400)                                              # nothing to choose until it is rebuilt
        args, rev = self.aligned_args()
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'shoes': {'human_male': {'join': 'ankle', 'source': 'own'}}})[1]['code'], 'changed')
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'shoes': {}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertNotIn('shoes', ready['races']['human_male'])
        self.assertEqual(sorted(ready['races']['human_male']['units']['outfit']['slots']), ['outfit'])
        self.assertNotIn('shoes', json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['aligned_approval'])
        # an old pipeline_v2.json without the `shoes` key reads as "no saved choice"; a malformed one is unreadable, never replaced
        path = self.root / 'models/s/pipeline_v2.json'
        data = json.loads(path.read_text())
        del data['shoes']
        path.write_text(json.dumps(data))
        catalog.invalidate()
        self.assertEqual((self.item()['decisions']['shoes'], self.item()['error']), ({}, None))
        path.write_text(json.dumps(data | {'shoes': {'human_male': {'join': 'hip', 'source': 'own'}}}))
        catalog.invalidate()
        self.assertIn('shoes.human_male', self.item()['error'])

    def test_aligned_approve_ready_json_completed_and_unapprove(self):
        orch, _ = self.approve_and_build('a', ('body_armor', 'right_gauntlet_boot'))
        item = self.item('a')
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {f'{r}/{m}': 'published' for r in RACES for m in ('body_armor', 'right_gauntlet_boot')})
        unit = item['builds']['human_male/right_gauntlet_boot']
        self.assertEqual(sorted(unit['slots']), ['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r'])
        self.assertTrue(all(url.startswith('/files/models/a/j1/human_male/right_gauntlet_boot/layers/0p2-') for url in unit['slots'].values()))
        self.assertEqual(self.get(unit['slots']['lower_arm.l'])[0], 200)                     # the GLB is served
        self.assertEqual(sorted(item['bare']['human_male']), sorted(BARE5_SLOTS))                               # (contract 5: + the game hands & bare shins)
        self.assertEqual({r: v['status'] for r, v in item['bare_builds'].items()}, {r: 'published' for r in RACES})
        self.assertEqual(unit['task']['state'], 'done')
        self.assertEqual((unit['warnings'], unit['metrics']), ([], {'wall_crossings_left': 0}))
        rev = item['rev']
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'body', 'value': 60, 'rev': rev})[0], 200)
        # a partial amount map is a 400; a map without a race a 409 changed
        args, current = self.aligned_args('a')
        self.assertEqual(self.act('set:a', 'approve', rev=current, args=args | {'amount': {r: {'body': 5} for r in RACES}})[0], 400)
        status, body = self.act('set:a', 'approve', rev=current, args=args | {'amount': {'human_male': args['amount']['human_male']}})
        self.assertEqual((status, body['code']), (409, 'changed'))
        self.assertEqual(self.act('set:a', 'approve', rev=current, args={'amount': args['amount'], 'bare': args['bare']})[0], 400)      # builds missing
        status, body = self.approve_aligned('a', amount={'human_male': {'gloves': 30, 'boots': 20}, 'dwarf_male': {'body': 70, 'gloves': 80, 'boots': 80}})
        self.assertEqual((status, body['stage'], body['undo']['args']), (200, 'completed', {'to': 'aligned'}), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        self.assertEqual((ready['schema'], ready['set'], ready['kind'], ready['approval_id']), (1, 'a', 'armour', body['approval_id']))
        self.assertEqual(ready['races']['human_male']['amount'], {'body': 60, 'gloves': 30, 'boots': 20})
        self.assertEqual(ready['races']['dwarf_male']['amount'], {'body': 70, 'gloves': 80, 'boots': 80})
        for race in RACES:
            for module in ('body_armor', 'right_gauntlet_boot'):
                entry = ready['races'][race]['units'][module]
                self.assertEqual((entry['job'], entry['lod']), ('j1', '0p2'))
                self.assertEqual(entry['build_id'], item['builds'][f'{race}/{module}']['build_id'])
                self.assertEqual(sorted(entry['slots']), sorted(item['builds'][f'{race}/{module}']['slots']))
                for slot, rec in entry['slots'].items():
                    path = self.root / rec['glb']                                          # relative to the project root, inside its build
                    self.assertFalse(Path(rec['glb']).is_absolute())
                    self.assertTrue(path.is_file(), rec['glb'])
                    self.assertEqual(rec['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
                    self.assertTrue(rec['glb'].startswith(f'models/a/j1/{race}/{module}/layers/{entry["build_id"]}/'))
        self.assertEqual(sorted(ready['bare']), sorted(RACES))
        for race, rel in ready['bare'].items():
            self.assertEqual(Path(rel).name, builds.bare_pointer(self.root, race)['build_id'])
            self.assertFalse(Path(rel).is_absolute())
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['approval_id'], body['approval_id'])
        self.assertEqual(data['aligned_approval']['bare'], {r: builds.bare_pointer(self.root, r)['build_id'] for r in RACES})
        self.assertEqual(data['aligned_approval']['units']['human_male/body_armor']['build_id'], item['builds']['human_male/body_armor']['build_id'])
        self.assertEqual(data['amount']['human_male'], {'body': 60, 'gloves': 30, 'boots': 20})
        self.assertEqual([c['id'] for c in self.get('/api/v2/state')[1]['tabs']['completed']], ['set:a'])
        # a changed amount keeps it in Completed with the badge; approving again clears it
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'body', 'value': 10, 'rev': body['rev']})[0], 200)
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertIn('amount changed since approval', [b['text'] for b in card['badges']])
        # unapprove completed -> aligned: ready.json revoked (renamed), approval cleared, amounts kept
        status, body = self.act('set:a', 'unapprove', rev=self.item('a')['rev'])
        self.assertEqual((status, body['stage']), (200, 'aligned'))
        self.assertFalse((self.root / 'models/a/ready.json').exists())
        self.assertEqual(len(list((self.root / 'models/a').glob('ready.json.revoked-*'))), 1)
        item = self.item('a')
        self.assertEqual((item['decisions']['aligned_approval'], item['decisions']['amount']['human_male']['body']), (None, 10))
        status, body = self.approve_aligned('a')
        self.assertEqual((status, body['stage']), (200, 'completed'))
        status, body = self.act('set:a', 'unapprove', rev=body['rev'], args={'to': '3d'})
        self.assertEqual((status, body['stage'], body['revoked'].startswith('ready.json.revoked-')), (200, '3d', True))
        self.assertEqual(len(list((self.root / 'models/a').glob('ready.json.revoked-*'))), 2)
        item = self.item('a')
        self.assertEqual((item['locked'], item['decisions']['aligned_approval'], item['builds']), (False, None, {}))

    def test_aligned_approval_is_bound_to_the_displayed_builds(self):
        """F1 (the review's reproduction): the displayed build id was replaced by a -r78 recovery build at the same rev; the bare id too."""
        orch, _ = self.approve_and_build()
        args, rev = self.aligned_args()
        old = args['builds']['human_male/outfit']
        record = self.publish('s', 'j1', 'human_male', 'outfit', fingerprint=builds.fingerprint_module(self.root / 'models/s/j1/human_male/outfit', '0p2'))
        replacement = old + '-r78'
        out = self.root / 'models/s/j1/human_male/outfit/layers'
        (out / record['build_id']).rename(out / replacement)
        record = json.loads(json.dumps(record).replace(record['build_id'], replacement))
        (out / replacement / 'build.json').write_text(json.dumps(record))
        (out / 'current_0p2.json').write_text(json.dumps(record))
        self.assertEqual(self.item()['builds']['human_male/outfit']['build_id'], replacement)
        status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertEqual((status, body['code']), (409, 'changed'))
        self.assertTrue(any(old in c and replacement in c for c in body['changes']), body['changes'])
        self.assertFalse((self.root / 'models/s/ready.json').exists())
        args, rev = self.aligned_args()
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'bare': dict(args['bare'], human_male='bare-other')})
        self.assertEqual((status, body['code']), (409, 'changed'))
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args)[0], 200)

    def test_stale_builds_and_a_changed_source_are_not_certified(self):
        """F2: the Aligned approval rechecks fingerprints and the pinned GLB digest; a changed source shows `source_changed` and is never built."""
        orch, _ = self.approve_and_build()
        # a stale build (the code / inputs changed since: here, the published fingerprint is an old one)
        self.publish('s', 'j1', 'dwarf_male', 'outfit', fingerprint='0ld0ld0ld0ld')
        status, body = self.approve_aligned()
        self.assertEqual((status, body['code']), (409, 'stale'))
        self.assertTrue(any('dwarf_male/outfit' in c for c in body['changes']))
        self.publish_current('s', 'j1', 'dwarf_male', 'outfit')
        # the approved GLB is replaced by another valid LOD (the review's reproduction)
        glb = self.root / 'models/s/j1/human_male/outfit/reduced/lod_error_0p2.glb'
        glb.write_bytes(b'another lod')
        item = self.item()
        rec = item['builds']['human_male/outfit']
        self.assertEqual((rec['status'], item['stage']), ('source_changed', '3d'))
        self.assertTrue(rec['slots'])                                                     # the old layers stay viewable
        self.assertTrue(next(u for u in item['units'] if u['race'] == 'human_male')['source_changed'])
        self.assertIn('source changed 1', [b['text'] for b in item['card']['badges']])
        args = {'builds': {k: v['build_id'] for k, v in item['builds'].items()}, 'bare': {r: v['build_id'] for r, v in item['bare_builds'].items()},
                'amount': {r: {'outfit': 100} for r in RACES}}
        status, body = self.act('set:s', 'approve', rev=item['rev'], args=args)          # (the set is not in aligned any more: R15, a 409 the client reloads on)
        self.assertEqual((status, body['code']), (409, 'stale'), body)
        # a rebuild never builds it; a queued task for it fails 'source changed' at dispatch
        status, body = self.act('set:s', 'rebuild', rev=item['rev'], args={})
        self.assertEqual(body['actions']['human_male/outfit'], 'source_changed')
        q = taskqueue.for_root(self.root)
        approval = item['decisions']['lod_approval']['units']['human_male/outfit']
        unit = next(u for u in item['units'] if u['race'] == 'human_male')
        tid = q.enqueue('layers', 'forced', 's', 'human_male/outfit', actions._layer_args(self.root, unit | {'model_set': 's'}, '0p2', approval['glb_sha256']))
        orch.tick()
        self.assertEqual(q.get(tid)['state'], 'failed')
        self.assertIn('source changed', q.get(tid)['error'])
        # Back to 3D clears it
        self.assertEqual(self.act('set:s', 'unapprove', rev=item['rev'], args={'to': '3d'})[0], 200)
        self.assertFalse(self.item()['locked'])

    def test_completed_needs_every_unit_every_bare_build_and_its_ready_json(self):
        """F3: Completed = approved units == live units == 3D-approved units, every approved build and bare build still published, and ready.json
        with the approval's id; otherwise the orchestrator revokes ready.json (renamed, event logged)."""
        orch, body = self.completed_set()
        self.assertEqual(self.item()['stage'], 'completed')
        # ready.json replaced by another approval's manifest: not Completed
        ready = self.root / 'models/s/ready.json'
        saved = ready.read_bytes()
        ready.write_bytes(json.dumps(json.loads(saved) | {'approval_id': 'another'}).encode())
        self.assertEqual(self.item()['stage'], 'aligned')
        ready.write_bytes(saved)
        self.assertEqual(self.item()['stage'], 'completed')
        # the bare build of a race is republished: not Completed, and reconcile revokes the manifest
        bare_ptr = self.bare_dir / 'dwarf_male' / 'current_bare.json'
        bare_saved = bare_ptr.read_text()
        other = json.loads(bare_saved)
        old_id = other['build_id']
        other = json.loads(bare_saved.replace(old_id, old_id + '-r1'))
        (self.bare_dir / 'dwarf_male' / (old_id + '-r1')).mkdir()
        for slot in BARE_SLOTS:
            (self.bare_dir / 'dwarf_male' / (old_id + '-r1') / f'{slot}.glb').write_bytes(b'x')
        (self.bare_dir / 'dwarf_male' / (old_id + '-r1') / 'build.json').write_text(json.dumps(other))
        bare_ptr.write_text(json.dumps(other))
        item = self.item()
        self.assertEqual(item['stage'], 'aligned')
        self.assertIn('bare dwarf_male: published bare build is not the approved one', item['not_completed'])
        out = orch.reconcile()
        self.assertEqual(len(out['revoked']), 1)
        self.assertFalse(ready.exists())
        self.assertEqual(len(list(ready.parent.glob('ready.json.revoked-*'))), 1)
        self.assertTrue(any(e['kind'] == 'revoke' for e in taskqueue.for_root(self.root).events()))
        bare_ptr.write_text(bare_saved)
        self.assertEqual(self.item()['stage'], 'aligned')                                  # the manifest is gone: approve again
        self.assertEqual(self.approve_aligned()[1]['stage'], 'completed')
        # the pinned conversion of a unit disappears: pin_missing, not Completed; reconcile revokes again
        (self.root / 'models/s/j1/human_male/outfit/reduced/manifest.json').unlink()
        item = self.item()
        self.assertEqual(next(u['status'] for u in item['units'] if u['race'] == 'human_male'), 'pin_missing')
        self.assertNotEqual(item['stage'], 'completed')
        self.assertEqual(len(orch.reconcile()['revoked']), 1)
        self.assertFalse(ready.exists())

    def test_unapprove_is_one_transaction_with_the_rev_checked_first(self):
        """F7: unapprove checks the rev before renaming anything, and the decision + ready.json revocation are ONE transaction."""
        orch, body = self.completed_set()
        ready = self.root / 'models/s/ready.json'
        status, answer = self.act('set:s', 'unapprove', rev=body['rev'] - 1)
        self.assertEqual((status, answer['code']), (409, 'rev'))
        self.assertTrue(ready.is_file())                                                  # nothing renamed by a refused request
        self.assertEqual(list(ready.parent.glob('ready.json.revoked-*')), [])

        def die(path):
            raise OSError('power cut')
        guard._FAULTS['replace'] = die
        status, answer = self.act('set:s', 'unapprove', rev=body['rev'])
        guard._FAULTS.clear()
        self.assertEqual(status, 400)
        self.assertTrue(ready.is_file())                                                  # rolled back as a whole
        self.assertEqual(list(ready.parent.glob('ready.json.revoked-*')), [])
        self.assertEqual(self.item()['stage'], 'completed')
        self.assertEqual(self.act('set:s', 'unapprove', rev=body['rev'])[0], 200)

    def test_pointer_validation_is_strict(self):
        """F4: a published build must be exactly this module's, with exactly the required slots, equal to its build.json, inside its folder."""
        self.full_set('a', 'j1', ('right_gauntlet_boot',))
        self.assertEqual(self.approve('a', 0)[0], 200)
        mod = self.root / 'models/a/j1/human_male/right_gauntlet_boot'
        record = self.publish_current('a', 'j1', 'human_male', 'right_gauntlet_boot')
        status = lambda: self.item('a')['builds']['human_male/right_gauntlet_boot']['status']       # noqa: E731
        self.assertEqual(status(), 'published')
        ptr, bjson = mod / 'layers/current_0p2.json', mod / 'layers' / record['build_id'] / 'build.json'
        good = ptr.read_text()
        no_boots = dict(record, required=['lower_arm.l', 'lower_arm.r'], slots={k: v for k, v in record['slots'].items() if k.startswith('lower_arm')})
        variants = {'boots removed with their declaration': (no_boots, no_boots),
                    'foreign extra slot': (dict(record, slots=dict(record['slots'], torso={'glb': f'{record["build_id"]}/torso.glb'})),) * 2,
                    'path outside the build': (dict(record, slots=dict(record['slots'], **{'lower_arm.l': {'glb': '../../../../../../outside.glb'}})),) * 2,
                    'pointer differs from build.json': (dict(record, warnings=['copied']), record),
                    'another module (suffix only)': (dict(record, module='elsewhere/' + record['module']),) * 2,
                    'another race': (dict(record, race='dwarf_male'),) * 2}
        for why, (pointer, build_json) in variants.items():
            ptr.write_text(json.dumps(pointer))
            bjson.write_text(json.dumps(build_json))
            self.assertIn(status(), ('none', 'queued'), why)                          # not published (the approval queued a build)
        ptr.write_text(good)
        bjson.write_text(good)
        self.assertEqual(status(), 'published')
        self.assertEqual(builds.lb().required_slots('right_gauntlet_boot', 'human_male'), ['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r'])
        with self.assertRaises(ValueError):
            builds.rel_path(self.root, Path(self.temp.name).parent / 'outside.glb')


# =============================================================================================================== recovery

class RecoveryTests(Phase3Case):
    def interrupted_amount_write(self):
        """An Aligned approval whose transaction failed mid-way AND whose rollback failed: an unresolved intent of set s."""
        orch, _ = self.approve_and_build()
        guard._FAULTS['replace'] = lambda path: (_ for _ in ()).throw(OSError('second file refused'))
        guard._FAULTS['rollback'] = lambda: (_ for _ in ()).throw(OSError('rollback refused too'))
        status, body = self.approve_aligned()
        guard._FAULTS.clear()
        self.assertEqual(status, 400, body)
        intents = guard.list_intents(self.root)
        self.assertEqual([(i['kind'], i['set']) for i in intents], [('files_tx', 's')])
        return orch, intents[0]

    def test_a_set_with_an_unresolved_intent_is_read_only_and_recovery_never_erases_a_later_decision(self):
        """F8: writes are 409 `recovering` until recovery; recovery restores only files that still hold what the transaction wrote; a file
        changed since makes the intent a `conflict` needing a manual choice."""
        orch, intent = self.interrupted_amount_write()
        item = self.item()
        self.assertTrue(item['recovering'])
        self.assertIn('recovering: read-only', [b['text'] for b in item['card']['badges']])
        status, body = self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 23, 'rev': item['rev']})
        self.assertEqual((status, body['code']), (409, 'recovering'))
        # a later decision lands in the file anyway (e.g. the legacy writer): recovery must not restore over it
        path = self.root / 'models/s/pipeline_v2.json'
        later = json.loads(path.read_text())
        later['amount'] = {'human_male': {'outfit': 23}}
        later['rev'] += 1
        path.write_text(json.dumps(later))
        notes = actions.recover_transactions(self.root)
        self.assertIn('conflict', notes[0])
        self.assertEqual(json.loads(path.read_text())['amount'], {'human_male': {'outfit': 23}})          # untouched
        card = next(c for c in self.get('/api/v2/state')[1]['tabs']['trash'] if c['kind'] == 'recovery')
        self.assertEqual(card['actions'], ['complete', 'rollback'])
        self.assertIn('conflict: choose keep or restore', [b['text'] for b in card['badges']])
        # the manual choice: keep the files as they are now
        self.assertEqual(self.act(card['id'], 'complete')[0], 200)
        self.assertEqual(guard.list_intents(self.root), [])
        self.assertEqual(json.loads(path.read_text())['amount'], {'human_male': {'outfit': 23}})
        self.assertFalse(self.item()['recovering'])

    def test_an_untouched_interrupted_write_is_recovered_by_the_orchestrator(self):
        orch, intent = self.interrupted_amount_write()
        before = {e['path']: e['before_sha256'] for e in intent['files']}
        out = orch.reconcile()
        self.assertTrue(any('rolled back' in n for n in out['recovered']), out)
        self.assertEqual(guard.list_intents(self.root), [])
        for rel, sha in before.items():
            self.assertEqual(guard.sha256_or_none(guard.read_bytes_or_none(self.root / rel)), sha)
        self.assertEqual(self.approve_aligned()[1]['stage'], 'completed')


# ======================================================================================================== rebuild / stale

class RebuildTests(Phase3Case):
    def test_failed_units_show_the_error_and_rebuild_retries_them(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        self.control(default='ok', **{'human_male/outfit': 'garment'})
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 1000.0
        self.drive(orch, self.settled)
        item = self.item()
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {'human_male/outfit': 'failed', 'dwarf_male/outfit': 'published'})
        self.assertIn('no garment found', item['builds']['human_male/outfit']['error'])
        self.assertEqual(item['builds']['human_male/outfit']['task']['state'], 'failed')
        self.assertIn('no garment found', item['builds']['human_male/outfit']['task']['error'])
        self.assertEqual(item['stage'], '3d')
        self.assertIn({'text': 'build failed 1', 'tone': 'error'}, item['card']['badges'])
        self.assertEqual(orch.reconcile()['queued'], {})                                    # a deterministic failure is never re-queued by itself
        self.control(default='ok')
        status, body = self.act('set:s', 'rebuild', rev=1, args={})
        self.assertEqual(status, 200, body)
        self.assertEqual((body['actions']['human_male/outfit'], body['actions']['dwarf_male/outfit']), ('retried', 'current'))
        self.drive(orch, self.settled)
        self.assertEqual(self.item()['stage'], 'aligned')
        self.assertEqual(self.act('set:s', 'rebuild', rev=1, args={'race': 'elf_male'})[0], 400)
        self.assertEqual(self.act('set:s', 'rebuild', rev=1, args={'module': 3})[0], 400)
        status, body = self.act('set:s', 'rebuild', rev=1, args={'race': 'dwarf_male', 'module': 'outfit'})
        self.assertEqual((status, body['queued']), (200, 0), body)
        self.assertEqual(self.act('set:nope', 'rebuild', rev=1)[0], 404)

    def test_rebuild_of_an_unapproved_set_is_refused(self):
        self.sets_ready()
        self.assertEqual(self.act('set:s', 'rebuild', rev=0, args={})[0], 400)

    def test_a_missing_publication_is_repaired_every_time(self):
        """F11: a done key whose publication is missing again is revalidated and built again (the second repair used to answer `current`)."""
        orch, _ = self.approve_and_build()
        pointer = self.root / 'models/s/j1/human_male/outfit/layers/current_0p2.json'
        for round_ in (1, 2):
            pointer.unlink()
            self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'none', round_)
            status, body = self.act('set:s', 'rebuild', rev=1, args={'race': 'human_male'})
            self.assertEqual((status, body['actions']['human_male/outfit']), (200, 'queued'), (round_, body))
            self.drive(orch, self.settled)
            self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'published', round_)
        # the reconcile step does the same on its own; the shared bare build too
        pointer.unlink()
        (self.bare_dir / 'dwarf_male' / 'current_bare.json').unlink()
        self.drive(orch, lambda: self.item()['stage'] == 'aligned' and self.settled())
        self.assertTrue(builds.bare_pointer(self.root, 'dwarf_male'))

    def test_stale_scan_marks_old_builds_and_rebuild_gets_a_new_key(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        for race in RACES:
            self.publish('s', 'j1', race, 'outfit', fingerprint='0ld0ld0ld0ld')
        self.build_bare(*RACES)
        for task in taskqueue.for_root(self.root).tasks():                              # the approval's tasks ran "earlier"
            self.settle(task['id'])
        data = orchestrator.scan_stale(self.root)
        self.assertEqual(sorted(data['units']), ['s/dwarf_male/outfit', 's/human_male/outfit'])
        self.assertEqual(data['units']['s/human_male/outfit']['build_id'], '0p2-0ld0ld0ld0ld')
        self.assertEqual(data['bare'], {})
        item = self.item()
        self.assertEqual({k: v['status'] for k, v in item['builds'].items()}, {'human_male/outfit': 'stale', 'dwarf_male/outfit': 'stale'})
        self.assertEqual(item['stage'], 'aligned')                                          # stale counts as published
        self.assertIn('stale 2', [b['text'] for b in item['card']['badges']])
        orch = self.orch()
        self.started.append(orch)
        self.assertEqual(orch.reconcile()['queued'], {})                                    # stale builds are not rebuilt by themselves
        status, body = self.act('set:s', 'rebuild', rev=1, args={})
        self.assertEqual((status, body['queued']), (200, 2), body)
        q = taskqueue.for_root(self.root)
        new_keys = [t['key'] for t in q.tasks(state='queued') if t['lane'] == 'layers']
        self.assertEqual(len(new_keys), 2)
        self.assertTrue(all(k.count(':') == 6 for k in new_keys), new_keys)                  # layers:S:unit:lod:job:sha12:fp12
        self.idle_value = 1000.0
        self.drive(orch, self.settled)
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        item = self.item()
        self.assertEqual({v['status'] for v in item['builds'].values()}, {'published'})
        self.assertNotIn('0ld0ld0ld0ld', json.dumps(item['builds']))
        self.assertEqual(self.act('set:s', 'rebuild', rev=1, args={})[1]['queued'], 0)

    def test_rebuild_stale_queue_operation(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        for race in RACES:
            self.publish('s', 'j1', race, 'outfit', fingerprint='0ld0ld0ld0ld')
        self.build_bare(*RACES)
        for task in taskqueue.for_root(self.root).tasks():
            self.settle(task['id'])
        self.assertEqual(self.post('/api/v2/queue', {'op': 'rebuild_stale'})[1], {'ok': True, 'queued': 0, 'sets': []})     # nothing scanned yet
        orchestrator.scan_stale(self.root)
        status, body = self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        self.assertEqual((status, body['queued'], body['sets']), (200, 2, ['s']), body)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'rebuild_stale'})[1]['queued'], 0)          # idempotent while they are queued

    def test_a_pointer_with_the_current_fingerprint_is_not_stale(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        module = self.root / 'models/s/j1/human_male/outfit'
        fp = builds.fingerprint_module(module, '0p2')
        self.publish('s', 'j1', 'human_male', 'outfit', fingerprint=fp)
        self.publish_current('s', 'j1', 'dwarf_male', 'outfit')
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        glb = module / 'reduced/lod_error_0p2.glb'
        glb.write_bytes(b'changed glb bytes')
        self.assertEqual(list(orchestrator.scan_stale(self.root)['units']), [])            # (a changed approved source is not "stale": source_changed)
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'source_changed')
        self.assertNotEqual(builds.fingerprint_module(module, '0p2'), fp)


# ===================================================================================================================== endpoints

class EndpointTests(Phase3Case):
    def test_layers_endpoint(self):
        self.full_set('a', 'j1', ('body_armor', 'right_gauntlet_boot'))
        self.full_set('o', 'j1', ('outfit',))
        for name in ('a', 'o'):
            self.assertEqual(self.approve(name, 0)[0], 200)
        self.assertEqual(self.get('/api/v2/layers?race=human_male')[1]['layers'], [])
        for race in RACES:
            self.publish('a', 'j1', race, 'body_armor')
            self.publish('a', 'j1', race, 'right_gauntlet_boot')
        self.publish('o', 'j1', 'human_male', 'outfit')                                  # set o: dwarf_male not built, so it stays in 3d
        self.build_bare('human_male')
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'gloves', 'value': 40, 'rev': 1})[0], 200)
        status, data = self.get('/api/v2/layers?race=human_male')
        self.assertEqual(status, 200)
        self.assertEqual(data['race'], 'human_male')
        self.assertEqual(sorted(data['bare']), sorted(BARE_SLOTS))
        rows = {(r['set'], r['module'], r['slot']): r for r in data['layers']}
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[('a', 'body_armor', 'torso')]['amount'], 0)
        self.assertEqual(rows[('a', 'right_gauntlet_boot', 'lower_arm.r')]['amount'], 40)
        self.assertEqual(rows[('a', 'right_gauntlet_boot', 'lower_leg.l')]['amount'], 0)       # the boots have their own Amount (2026-12-05)
        self.assertEqual(rows[('o', 'outfit', 'outfit')]['amount'], 0)
        row = rows[('a', 'body_armor', 'torso')]
        self.assertEqual((row['stage'], row['kind'], row['title'], row['build_id']), ('aligned', 'armour', 'a', '0p2-fp0'))
        self.assertEqual(rows[('o', 'outfit', 'outfit')]['stage'], '3d')
        self.assertEqual(self.get(row['url'])[0], 200)
        dwarf = self.get('/api/v2/layers?race=dwarf_male')[1]
        self.assertEqual((dwarf['bare'], {r['set'] for r in dwarf['layers']}, len(dwarf['layers'])), ({}, {'a'}, 5))
        self.assertEqual(self.get('/api/v2/layers?race=nobody')[0], 404)
        self.assertEqual(self.get('/api/v2/layers')[0], 404)
        self.full_set('x', 'j1', ('outfit',))
        self.publish('x', 'j1', 'human_male', 'outfit')
        self.assertNotIn('x', {r['set'] for r in self.get('/api/v2/layers?race=human_male')[1]['layers']})

    def test_queue_endpoint_and_ops(self):
        q = taskqueue.for_root(self.root)
        logs = self.root / '.codex_jobs' / '_app' / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        a = q.enqueue('layers', 'ka', 's', 'human_male/outfit', {})
        (logs / f'{a}-a1.log').write_text('line one\n' * 200 + 'the last line\n')
        q.claim(a, 'tok', str(logs / f'{a}-a1.log'))
        q.mark_running(a, 'tok', 1, None)
        q.finish(a, 'tok', False, None, 'boom happened')
        b = q.enqueue('layers', 'kb', 's', 'dwarf_male/outfit', {})
        c = q.enqueue('bare', 'kc', None, 'human_male', {})
        d = q.enqueue('layers', 'kd', 's', 'dwarf_male/body_armor', {})
        self.settle(d)
        old = q.enqueue('layers', 'kold', 's', 'human_male/body_armor', {})
        self.settle(old)
        with contextlib.closing(q._connect()) as conn:
            conn.execute('UPDATE tasks SET updated=? WHERE id=?', (time.time() - 90000, old))        # finished more than 24 h ago
        status, data = self.get('/api/v2/queue')
        self.assertEqual(status, 200)
        self.assertEqual([t['id'] for t in data['tasks']], [c, b, d, a])                   # (R16: active, then queued, then recent; newest first in each)
        failed = data['tasks'][3]
        self.assertEqual((failed['state'], failed['error'], failed['set'], failed['unit'], failed['lane'], failed['attempts']), ('failed', 'boom happened', 's', 'human_male/outfit', 'layers', 1))
        self.assertTrue(failed['log_tail'].rstrip().endswith('the last line'))
        self.assertLess(len(failed['log_tail']), 1000)
        self.assertEqual(set(data['workers']), {'limit', 'running', 'present', 'mode', 'idle', 'orchestrator', 'colab'})   # (colab: layer builds on Colab, 2026-12-04)
        self.assertFalse(data['workers']['orchestrator'])
        self.assertEqual((data['totals']['done'], data['page']['recent_total'], data['queue_health']['ok']), (2, 2, True))
        # retry / cancel (a raw task without an approval cannot be retried: F6)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': a})[0], 400)
        with mock.patch.object(actions, 'task_approved', return_value=True):
            self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': a})[1]['state'], 'queued')
        self.assertEqual(q.get(a)['attempts'], 0)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'cancel', 'id': b})[1]['state'], 'cancelled')
        self.assertEqual(self.post('/api/v2/queue', {'op': 'cancel', 'id': d})[0], 400)               # done: cannot cancel
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': c})[0], 400)                # queued: cannot retry
        self.assertEqual(self.post('/api/v2/queue', {'op': 'kill_retry', 'id': c})[0], 400)           # not running / stalled
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': 999})[0], 404)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'nope', 'id': a})[0], 400)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': 'x'})[0], 400)
        self.assertEqual(self.post('/api/v2/queue', {'op': 'retry', 'id': a}, token=False)[0], 403)

    def test_allowlist_has_the_phase3_verbs_only(self):
        self.assertIn(('set', 'approve'), actions.ALLOWED)
        self.assertIn(('set', 'rebuild'), actions.ALLOWED)
        self.assertNotIn(('concepts', 'rebuild'), actions.ALLOWED)
        self.full_set('s')
        self.assertEqual(self.act('concepts:s', 'rebuild', rev=0)[0], 400)

    def test_state_serves_the_new_tabs(self):
        self.sets_ready()
        self.approve('s', 0)
        state = self.get('/api/v2/state')[1]
        self.assertEqual([c['id'] for c in state['tabs']['3d']], ['set:s'])
        self.assertIn('orchestrator', state['server'])
        self.assertIsNone(state['queue_health'])


# ================================================================================================================ server wiring

class ServerWiringTests(Phase3Case):
    def make(self, track=True, **kwargs):
        server_ = server.create_server(self.root, port=0, web=self.web, extra_hosts=[], **kwargs)
        if track:
            self.extra_servers.append(server_)
        return server_

    def test_orchestrator_only_in_the_writer_and_not_by_default(self):
        plain = server.create_server(Path(self.temp.name) / 'plain', port=0, web=self.web, extra_hosts=[])
        self.extra_servers.append(plain)
        self.assertIsNone(plain.orchestrator)
        self.assertFalse(plain.ctx.get('orchestrator'))
        self.server.shutdown()
        self.server.server_close()
        first = self.make(run_orchestrator=True)
        self.assertTrue(first.ctx['orchestrator'] and first.orchestrator.active)
        self.assertTrue(first.orchestrator.thread.is_alive())
        second = self.make(run_orchestrator=True)
        self.assertTrue(second.ctx['read_only'])
        self.assertIsNone(second.orchestrator)
        first.server_close()
        self.assertFalse(first.orchestrator is not None)
        third = self.make(run_orchestrator=True)
        self.assertTrue(third.ctx['orchestrator'])

    def test_a_held_orchestrator_lock_makes_the_server_read_only(self):
        self.server.shutdown()
        self.server.server_close()
        holder = orchestrator.FileLock(self.root / '.codex_jobs' / '_app' / 'orchestrator.lock')
        self.assertTrue(holder.acquire())
        self.addCleanup(holder.release)
        blocked = self.make(run_orchestrator=True)
        self.assertTrue(blocked.ctx['read_only'])
        self.assertIn('orchestrator lock', blocked.ctx['message'])
        self.assertIsNone(blocked.orchestrator)
        holder.release()
        blocked.server_close()
        free = self.make()
        self.assertFalse(free.ctx['read_only'])

    def test_read_only_server_refuses_the_new_posts(self):
        self.server.shutdown()
        self.server.server_close()
        ro = self.make(track=False, read_only=True)
        thread = threading.Thread(target=ro.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(ro.server_close)
        self.addCleanup(lambda: (ro.shutdown(), thread.join()))
        import http.client
        for path in ('/api/v2/amount', '/api/v2/queue', '/api/v2/action'):
            conn = http.client.HTTPConnection('127.0.0.1', ro.server_port)
            conn.request('POST', path, json.dumps({}).encode(), {'X-Token': ro.token, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            self.assertEqual(response.status, 503, path)
            conn.close()

    def test_orchestrator_thread_runs_builds_end_to_end(self):
        """The real thread (started by the server): approve over HTTP, the thread builds with the fake builder, the set reaches Aligned."""
        self.server.shutdown()
        self.server.server_close()
        self.sets_ready()
        runner_server = self.make(track=False, run_orchestrator=True)
        runner_server.orchestrator.argv_for = self.fake_argv
        runner_server.orchestrator.interval = 0.2
        runner_server.orchestrator.idle = lambda: 1000.0
        self.server = runner_server
        self.token = runner_server.token
        self.thread = threading.Thread(target=runner_server.serve_forever, daemon=True)
        self.thread.start()
        self.assertEqual(self.approve('s', 0)[0], 200)
        end = time.time() + 90
        while time.time() < end and self.item()['stage'] != 'aligned':
            time.sleep(0.3)
        item = self.item()
        self.assertEqual(item['stage'], 'aligned', {k: v['status'] for k, v in item['builds'].items()})
        self.assertTrue(self.get('/api/v2/queue')[1]['workers']['orchestrator'])
        self.assertEqual(self.approve_aligned()[1]['stage'], 'completed')


# =========================================================================================================== phase 3 re-check (R2-R16)

class RecheckTests(Phase3Case):
    """Regression tests of the phase 3 re-check findings (the reviewer's scenarios; .codex_jobs/review_v2_phase3_recheck_20261125/result.md)."""

    def logs(self):
        logs = self.root / '.codex_jobs' / '_app' / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        return logs

    def second_bare(self, race='human_male'):
        """A second valid generation (`-r1`) of a race's bare build; the pointer stays on the first. Returns (pointer file, bytes A, bytes B)."""
        ptr = self.bare_dir / race / 'current_bare.json'
        first = ptr.read_bytes()
        self.build_bare(race, suffix='-r1')
        second = ptr.read_bytes()
        ptr.write_bytes(first)
        return ptr, first, second

    # ------------------------------------------------------------------------------------------------------------------ R2
    def test_r2_one_pointer_snapshot_per_item(self):
        """The bare pointer switches between two reads of one item request: the URLs and the bare build id still come from ONE read."""
        orch, _ = self.approve_and_build()
        ptr, first, second = self.second_bare()
        first_id = json.loads(first)['build_id']
        real = builds.read_json
        switched = []

        def racing(path):
            value = real(path)
            if Path(path) == ptr and not switched:
                switched.append(True)
                ptr.write_bytes(second)                                             # republished right after the first read
            return value
        with mock.patch.object(builds, 'read_json', side_effect=racing):
            item = self.item()
        self.assertTrue(switched)
        self.assertEqual(item['bare_builds']['human_male']['build_id'], first_id)
        self.assertTrue(all(f'/{first_id}/' in url for url in item['bare']['human_male'].values()), item['bare']['human_male'])

    def test_r2_a_bare_republish_during_the_aligned_approval_is_a_409(self):
        """The bare pointer switches after the displayed ids were compared (during the fingerprint checks): the final comparison under the
        builder's publish locks sees it; 409 changed and no ready.json. While the decision is written the publish lock is held."""
        orch, _ = self.approve_and_build()
        args, rev = self.aligned_args()
        ptr, first, second = self.second_bare()
        real_fp = builds.lb().fingerprint_bare

        def racing(race):
            if race == 'human_male':
                ptr.write_bytes(second)
            return real_fp(race)
        with mock.patch.object(builds.lb(), 'fingerprint_bare', side_effect=racing):
            status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertEqual((status, body['code']), (409, 'changed'), body)
        self.assertTrue(any(c.startswith('bare human_male') for c in body['changes']), body['changes'])
        self.assertFalse((self.root / 'models/s/ready.json').exists())
        self.assertIsNone(self.item()['decisions']['aligned_approval'])
        # with the displayed ids current: the builder's publish lock of every involved output root is held while the decision is written
        args, rev = self.aligned_args()
        real_write = actions.decisions.approve_aligned
        held = []

        def probe(*a, **k):
            def other():
                for out_root in (self.bare_dir / 'human_male', self.root / 'models/s/j1/dwarf_male/outfit/layers'):
                    try:
                        with builds.lb()._publish_lock(out_root, 0.3):
                            held.append(False)
                    except TimeoutError:
                        held.append(True)
            thread = threading.Thread(target=other)
            thread.start()
            thread.join()
            return real_write(*a, **k)
        with mock.patch.object(actions.decisions, 'approve_aligned', side_effect=probe):
            status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        self.assertEqual(held, [True, True])

    # ------------------------------------------------------------------------------------------------------------------ R3
    def test_r3_a_zero_byte_slot_is_never_published_or_certified(self):
        orch, body = self.completed_set()
        args, rev = self.aligned_args()
        item = self.item()
        build_id = item['builds']['human_male/outfit']['build_id']
        ptr = json.loads((self.root / 'models/s/j1/human_male/outfit/layers/current_0p2.json').read_text())
        self.assertTrue(all(len(e['sha256']) == 64 and e['size'] > 0 for e in ptr['slots'].values()))        # the builder's digests
        (self.root / f'models/s/j1/human_male/outfit/layers/{build_id}/outfit.glb').write_bytes(b'')
        item = self.item()
        rec = item['builds']['human_male/outfit']
        self.assertEqual(rec['status'], 'damaged')
        self.assertIn('not valid', rec['error'])
        self.assertNotEqual(item['stage'], 'completed')
        self.assertIn('damaged build 1', [b['text'] for b in item['card']['badges']])
        status, answer = self.act('set:s', 'approve', rev=rev, args=args)                # the displayed (old) composition: refused
        self.assertEqual(status, 409, answer)
        out = orch.reconcile()
        self.assertEqual(len(out['revoked']), 1)
        self.assertFalse((self.root / 'models/s/ready.json').exists())
        self.assertIn('human_male/outfit', out['queued'].get('s', {}))                   # the damaged build is built again
        # a zero-byte BARE slot: the bare build is damaged as well
        bare = builds.bare_pointer(self.root, 'dwarf_male')
        (self.bare_dir / 'dwarf_male' / bare['build_id'] / 'head.glb').write_bytes(b'')
        self.assertEqual(self.item()['bare_builds']['dwarf_male']['status'], 'damaged')
        self.assertIsNone(builds.bare_pointer(self.root, 'dwarf_male'))

    # ------------------------------------------------------------------------------------------------------------------ R4
    def test_r4_a_replaced_ready_json_is_not_completed_and_is_quarantined(self):
        orch, body = self.completed_set()
        ready = self.root / 'models/s/ready.json'
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['ready_sha256'], hashlib.sha256(ready.read_bytes()).hexdigest())
        replaced = json.dumps({'approval_id': body['approval_id']}).encode()          # the reviewer's manifest: only the approval id
        ready.write_bytes(replaced)
        item = self.item()
        self.assertEqual(item['stage'], 'aligned')
        self.assertTrue(any('ready_sha256' in p for p in item['not_completed']), item['not_completed'])
        out = orch.reconcile()
        self.assertEqual((len(out['quarantined']), out['revoked']), (1, []))
        self.assertFalse(ready.exists())
        kept = list(ready.parent.glob('ready.json.quarantine-*'))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_bytes(), replaced)                                  # the bytes are kept for recovery
        self.assertTrue(any(e['kind'] == 'quarantine' for e in taskqueue.for_root(self.root).events()))

    def test_r4_an_unreadable_decision_quarantines_the_active_manifest(self):
        orch, body = self.completed_set()
        ready = self.root / 'models/s/ready.json'
        saved = ready.read_bytes()
        (self.root / 'models/s/pipeline_v2.json').write_bytes(b'{"rev": 3, broken')
        item = self.item()
        self.assertTrue(item['error'])
        self.assertNotEqual(item['stage'], 'completed')
        out = orch.reconcile()
        self.assertEqual(len(out['quarantined']), 1, out)
        self.assertFalse(ready.exists())
        self.assertEqual(next(ready.parent.glob('ready.json.quarantine-*')).read_bytes(), saved)

    # ------------------------------------------------------------------------------------------------------------------ R5
    def test_r5_a_missing_database_adopts_the_live_attempt_before_queueing_work(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        for task in q.tasks(lane='bare'):
            q.cancel(task['id'])
        self.build_bare(*RACES)
        self.control(default='ok', **{'human_male/outfit': 'sleep:4'})
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 5.0
        orch.tick()
        live = q.tasks(state=('starting', 'running'))[0]
        for _ in range(100):
            if orch._claim(live):
                break
            time.sleep(0.05)
        for suffix in ('', '-wal', '-shm'):                                             # the database is moved aside (the reviewer's step)
            f = q.path.with_name(q.path.name + suffix)
            if f.exists():
                f.rename(f.with_name(f.name + '.aside'))
        q._ready = False
        out = orch.reconcile()
        self.assertEqual(out['adopted'], 1, out)
        rows = {t['key']: t for t in q.tasks()}
        self.assertEqual((rows[live['key']]['state'], rows[live['key']]['token']), ('running', live['token']))
        self.assertEqual(rows[live['key']]['approval_gen'], live['approval_gen'])
        self.assertEqual(orch.reconcile()['adopted'], 0)                                  # once per database
        self.drive(orch, self.settled)
        self.assertEqual(self.runs('human_male/outfit', live['args']['module_dir']), 1)  # never a second build
        self.assertEqual(self.item()['stage'], 'aligned')

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_r5_an_attempt_without_a_claim_is_found_by_its_token(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', '--token', 'tok-spec'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        logs = self.logs()
        spec = {'id': 77, 'attempt': 1, 'token': 'tok-spec', 'log': str(logs / '77-a1.log'),
                'task': {'key': 'k-spec', 'lane': 'layers', 'set': 's', 'unit': 'human_male/outfit', 'args': {}, 'max_attempts': 3, 'approval_gen': 'g1'}}
        (logs / '77-a1.task.json').write_text(json.dumps(spec))
        for _ in range(100):
            if 'tok-spec' in orchestrator.token_processes():
                break
            time.sleep(0.05)
        orch = self.orch(raw=True)
        self.assertEqual(orch.adopt_claims(), 1)
        row = taskqueue.for_root(self.root).by_key('k-spec')
        self.assertEqual((row['state'], row['pid'], row['token'], row['approval_gen']), ('running', child.pid, 'tok-spec', 'g1'))

    # ------------------------------------------------------------------------------------------------------------------ R6
    def running_row(self, key, pid, token, created=None, builder=None):
        q = taskqueue.for_root(self.root)
        mod = self.module('j-' + key)
        task = q.enqueue('layers', key, 's', 'human_male/outfit', {'race': 'human_male', 'module_dir': str(mod), 'lod': '0p2'})
        log = self.logs() / f'{task}-a1.log'
        q.claim(task, token, str(log))
        q.mark_running(task, token, pid, created)
        log.write_text('started\n')
        if builder is not None:
            (self.logs() / f'{task}-a1.claim.json').write_text(json.dumps(
                {'token': token, 'attempt': 1, 'task': {'key': key}, 'wrapper_pid': pid, 'wrapper_create': created, 'builder_pid': builder.pid,
                 'builder_create': orchestrator.create_time(builder.pid), 'argv': [sys.executable, '-c', 'import time; time.sleep(60)'],
                 'claimed': time.time()}))
        return task

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_r6_a_dead_wrapper_with_a_live_builder_keeps_its_slot(self):
        builder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: (builder.kill(), builder.wait()))
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        q = taskqueue.for_root(self.root)
        task = self.running_row('orph', dead.pid, 'tok-o', builder=builder)
        waiting = q.enqueue('layers', 'next', 's', 'dwarf_male/outfit', {'race': 'dwarf_male', 'module_dir': str(self.module('j9', race='dwarf_male')), 'lod': '0p2'})
        self.control(default='ok')
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.idle_value = 5.0                                                          # one worker
        orch.tick()
        self.assertEqual(q.get(task)['state'], 'orphan')
        self.assertEqual(q.get(waiting)['state'], 'queued')                             # the slot is still taken by the orphaned builder
        self.assertEqual(q.count(taskqueue.ACTIVE), 1)
        view = next(t for t in self.get('/api/v2/queue')[1]['tasks'] if t['id'] == task)
        self.assertEqual((view['state'], view['orphan'], view['token']), ('orphan', True, 'tok-o'))
        orch.tick()
        self.assertEqual(q.get(task)['state'], 'orphan')                               # stays while the builder lives
        status, body = self.post('/api/v2/queue', {'op': 'kill_retry', 'id': task, 'token': 'tok-o'})
        self.assertEqual(status, 200, body)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))                                  # (nothing starts in this tick: the row stays visible)
        orch.tick()
        builder.wait(10)
        self.assertEqual(q.get(task)['state'], 'queued')                               # requeued only after the builder was gone
        self.assertIn('killed by the user', q.get(task)['error'])

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_r6_a_kill_that_cannot_be_verified_or_does_not_work_keeps_the_slot(self):
        q = taskqueue.for_root(self.root)
        stranger = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])          # its command line does not carry the token
        self.addCleanup(lambda: (stranger.kill(), stranger.wait()))
        task = self.running_row('unverified', stranger.pid, 'tok-u', orchestrator.create_time(stranger.pid))
        self.assertTrue(q.request_kill(task, 'tok-u'))
        self.assertFalse(q.request_kill(task, 'another-token'))
        orch = self.orch(raw=True)
        orch.tick()
        row = q.get(task)
        self.assertEqual((row['state'], row['kill_requested']), ('running', 0))
        self.assertIn('could not be verified', row['error'])
        self.assertTrue(stranger.poll() is None)                                       # not touched
        # verified, but the kill does not take effect: still not requeued
        stubborn = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'tok-s'])
        self.addCleanup(lambda: (stubborn.kill(), stubborn.wait()))
        other = self.running_row('survives', stubborn.pid, 'tok-s', orchestrator.create_time(stubborn.pid))
        self.assertTrue(q.request_kill(other, 'tok-s'))
        with mock.patch.object(orchestrator, 'KILL_WAIT', 0.2), mock.patch.object(psutil.Process, 'kill', lambda self: None):
            orch.tick()
        row = q.get(other)
        self.assertEqual(row['state'], 'running')
        self.assertIn('still running after the kill', row['error'])
        self.assertEqual(q.count(taskqueue.ACTIVE), 2)

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_post_cutover_7_kill_and_retry_signals_the_very_process_object_it_verified(self):
        """review_v2_post_cutover_20261126, blocker 7: the old code verified the pid, then opened a FRESH psutil.Process(pid) to kill
        it; a pid reused between the two got the kill. Now the object whose create time and command line were checked is the one
        that is killed, and a process that ended in between is 'gone' with nothing signalled."""
        made, verified, killed = [], [], []
        real = psutil.Process

        class Tracking(real):
            def __init__(self, pid=None):
                super().__init__(pid)
                made.append(self)

            def cmdline(self):
                verified.append(self)
                return super().cmdline()

            def kill(self):
                killed.append(self)
                return super().kill()
        victim = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'tok-k'])
        self.addCleanup(lambda: (victim.kill(), victim.wait()))
        created = orchestrator.create_time(victim.pid)
        orch = self.orch(raw=True)
        with mock.patch.object(psutil, 'Process', Tracking):
            self.assertEqual(orch._terminate(victim.pid, created, ['tok-k']), 'killed')
        self.assertEqual(len(killed), 1)
        self.assertIs(killed[0], verified[-1])                  # the SAME object: no second look-up by pid before the signal
        self.assertEqual(victim.wait(10) is not None, True)
        # the verified process ends and Windows gives its pid to another process before the signal: nothing is killed
        bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'tok-r'])
        self.addCleanup(lambda: (bystander.kill(), bystander.wait()))
        created = orchestrator.create_time(bystander.pid)

        class Reused(Tracking):
            def is_running(self):                               # psutil's answer once the pid is no longer this object's process
                return self not in verified
        del killed[:], verified[:]
        with mock.patch.object(psutil, 'Process', Reused):
            self.assertEqual(orch._terminate(bystander.pid, created, ['tok-r']), 'gone')
        self.assertEqual((killed, bystander.poll()), ([], None))
        # and an unverifiable process (wrong create time / command line) is still not touched
        self.assertEqual(orch._terminate(bystander.pid, created, ['another-token']), 'unverified')
        self.assertIsNone(orch._verified_handle(bystander.pid, None, ['tok-r']))
        self.assertIsNone(bystander.poll())

    # ------------------------------------------------------------------------------------------------------------------ R8
    def test_r8_a_manual_cancel_holds_for_the_approval_generation(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        task = next(t for t in q.tasks(lane='layers') if t['unit'] == 'human_male/outfit')
        status, body = self.post('/api/v2/queue', {'op': 'cancel', 'id': task['id']})
        self.assertEqual((status, body['state']), (200, 'cancelled'))
        orch = self.orch()
        for _ in range(2):
            orch.reconcile()
            self.assertEqual(q.get(task['id'])['state'], 'cancelled')                  # never resurrected by reconcile
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'cancelled')
        status, body = self.act('set:s', 'rebuild', rev=1, args={'race': 'human_male'})   # an explicit Rebuild queues it again
        self.assertEqual((status, body['actions']['human_male/outfit']), (200, 'queued'), body)
        self.assertEqual(q.get(task['id'])['state'], 'queued')
        self.assertEqual(self.post('/api/v2/queue', {'op': 'cancel', 'id': task['id']})[0], 200)
        self.assertEqual(self.act('set:s', 'unapprove', rev=1)[0], 200)                  # a NEW approval clears it as well
        self.assertEqual(self.approve('s', 2)[0], 200)
        self.assertEqual(q.get(task['id'])['state'], 'queued')
        self.assertIsNone(q.get(task['id'])['cancel_gen'])

    # ------------------------------------------------------------------------------------------------------------------ R10
    def test_r10_a_digestless_pin_needs_review_and_reconcile_isolates_sets(self):
        self.sets_ready('s')
        self.assertEqual(self.approve('s', 0)[0], 200)
        path = self.root / 'models/s/pipeline_v2.json'
        data = json.loads(path.read_text())
        del data['lod_approval']['units']['human_male/outfit']['glb_sha256']
        path.write_text(json.dumps(data))
        for t in taskqueue.for_root(self.root).tasks():
            taskqueue.for_root(self.root).cancel(t['id'])
        item = self.item()
        self.assertIsNone(item['error'])                                                 # an older pin is readable ...
        self.assertEqual(item['builds']['human_male/outfit']['status'], 'needs_review')   # ... and needs Back to 3D
        self.assertTrue(next(u for u in item['units'] if u['race'] == 'human_male')['needs_review'])
        self.assertIn('needs 3D review 1', [b['text'] for b in item['card']['badges']])
        self.full_set('t', 'j1')
        with mock.patch.object(taskqueue.TaskQueue, 'enqueue', side_effect=taskqueue.QueueError('disk I/O error')):
            self.assertEqual(self.approve('t', 0)[0], 200)
        orch = self.orch()
        out = orch.reconcile()
        self.assertEqual(out['errors'], [])
        self.assertIn('t', out['queued'])
        self.assertFalse(any(t['unit'] == 'human_male/outfit' and t['set_name'] == 's' and t['state'] == 'queued' for t in taskqueue.for_root(self.root).tasks()))
        self.assertEqual(self.act('set:s', 'rebuild', rev=1, args={'race': 'human_male'})[1]['actions']['human_male/outfit'], 'needs_review')
        # one set failing in reconcile never stops the others
        real = actions.ensure_set_tasks

        def broken(root, info, retry_failed=False):
            if info['name'] == 's':
                raise KeyError('glb_sha256')
            return real(root, info, retry_failed)
        for t in taskqueue.for_root(self.root).tasks(set_name='t'):
            taskqueue.for_root(self.root).cancel(t['id'])
        data['lod_approval']['units']['human_male/outfit']['glb_sha256'] = '0' * 64      # (s needs work again)
        path.write_text(json.dumps(data))
        catalog.invalidate()
        with mock.patch.object(actions, 'ensure_set_tasks', side_effect=broken):
            out = orch.reconcile()
        self.assertTrue(any(e.startswith('reconcile s:') for e in out['errors']), out)
        self.assertIn('t', out['queued'])
        # a malformed digest is an unreadable decision file
        data['lod_approval']['units']['human_male/outfit']['glb_sha256'] = 'xyz'
        path.write_text(json.dumps(data))
        self.assertIn('glb_sha256', self.item()['error'])

    # ------------------------------------------------------------------------------------------------------------------ R11
    def test_r11_an_old_attempt_never_shows_on_a_newer_approval(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        old = next(t for t in q.tasks(lane='layers') if t['unit'] == 'human_male/outfit')
        self.assertTrue(q.claim(old['id'], 'tok-old', None))
        self.assertTrue(q.mark_running(old['id'], 'tok-old', None, None))
        self.assertEqual(self.act('set:s', 'unapprove', rev=1)[0], 200)
        (self.root / 'models/s/j1/human_male/outfit/reduced/lod_error_0p2.glb').write_bytes(b'a new source')
        self.assertEqual(self.approve('s', 2)[0], 200)
        rec = self.item()['builds']['human_male/outfit']
        self.assertEqual(rec['status'], 'queued')
        self.assertNotEqual(rec['task']['id'], old['id'])
        q.finish(old['id'], 'tok-old', False, None, 'no garment found for outfit')        # the OLD attempt fails
        rec = self.item()['builds']['human_male/outfit']
        self.assertEqual((rec['status'], rec['error']), ('queued', None))
        self.assertEqual(self.orch().reconcile()['errors'], [])
        # the same digest approved again: the old generation's failure is not shown and reconcile retries it for the new approval
        new = q.get(rec['task']['id'])
        self.assertEqual(self.act('set:s', 'unapprove', rev=3)[0], 200)
        q.enqueue('layers', new['key'], 's', new['unit'], new['args'])                   # (it was cancelled by the unapprove)
        self.settle(new['id'], ok=False, error='no garment found for outfit')
        with mock.patch.object(taskqueue.TaskQueue, 'enqueue', side_effect=taskqueue.QueueError('x')), \
                mock.patch.object(taskqueue.TaskQueue, 'retry', side_effect=taskqueue.QueueError('x')):
            self.assertEqual(self.approve('s', 4)[0], 200)
        self.assertEqual(self.item()['builds']['human_male/outfit']['status'], 'none')    # the old failure belongs to the old approval
        self.orch().reconcile()
        row = q.get(new['id'])
        self.assertEqual((row['state'], row['approval_gen']), ('queued', self.item()['decisions']['lod_approval']['approval_id']))

    # ------------------------------------------------------------------------------------------------------------------ R12
    def test_r12_a_pre_fix_intent_keeps_its_set_read_only(self):
        self.sets_ready()
        self.assertEqual(self.lod('s', 0, race='human_male', module='outfit', lod='0p1')[0], 200)
        path = self.root / 'models/s/pipeline_v2.json'
        import base64
        before = path.read_bytes()
        intent = {'id': 'prefix0000000001', 'kind': 'files_tx', 'label': 'lod s (371a0c6 format)', 'created': '2026-11-20T00:00:00+00:00',
                  'files': [{'path': 'models/s/pipeline_v2.json', 'before_b64': base64.b64encode(before).decode()}]}     # no `set`, no digests
        folder = self.root / '.codex_jobs/_app/intents'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'prefix0000000001.json').write_text(json.dumps(intent))
        later = json.loads(before)
        later['rev'] += 1
        path.write_text(json.dumps(later))                                                # a later write landed meanwhile
        self.assertEqual(guard.intent_set(intent), 's')
        self.assertEqual(len(guard.set_intents(self.root, 's')), 1)
        notes = actions.recover_transactions(self.root)
        self.assertIn('conflict', notes[0])
        self.assertEqual(json.loads(path.read_text())['rev'], later['rev'])               # nothing restored over the later decision
        item = self.item()
        self.assertTrue(item['recovering'])
        status, body = self.lod('s', item['rev'], race='human_male', module='outfit', lod='0p4')
        self.assertEqual((status, body['code']), (409, 'recovering'))
        card = next(c for c in self.get('/api/v2/state')[1]['tabs']['trash'] if c['kind'] == 'recovery')
        self.assertIn('set s read-only', [b['text'] for b in card['badges']])

    # ------------------------------------------------------------------------------------------------------------------ R13
    def test_r13_bare_builds_use_the_fixture_roots_own_cache(self):
        orch = self.orch()
        bare = orch.default_argv({'lane': 'bare', 'args': {'race': 'human_male'}})
        self.assertEqual(bare[bare.index('--out') + 1], str(self.root / 'tools/preview/cache/layers/human_male'))
        mod = self.root / 'models/s/j1/human_male/outfit'
        module = orch.default_argv({'lane': 'layers', 'args': {'module_dir': str(mod), 'lod': '0p2', 'glb_sha256': 'a' * 64}})
        self.assertEqual(module[module.index('--out') + 1], str(mod / 'layers'))
        self.approve_and_build()
        self.assertTrue(builds.bare_pointer(self.root, 'human_male'))
        self.assertFalse(self.production_bare.exists())                                  # the builder's default cache was never written
        self.assertTrue(str(builds.bare_root(self.root)).startswith(str(self.root)))
        real = next(builds.REPO.glob('tools/preview/cache/layers/*/*/head.glb'), None)  # a bare GLB that exists ONLY in the real repository
        if real is not None and self.root.resolve() != builds.REPO.resolve():
            rel = real.relative_to(builds.REPO).as_posix()
            if not (self.root / rel).exists():
                self.assertEqual(self.raw('GET', '/files/' + rel)[0], 404)              # no fallback read from another root

    # ------------------------------------------------------------------------------------------------------------------ R14
    def test_r14_a_stale_bare_build_alone_is_on_the_card_and_rebuilt(self):
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        for race in RACES:
            self.publish_current('s', 'j1', race, 'outfit')
        self.build_bare(*RACES)
        for task in taskqueue.for_root(self.root).tasks():
            self.settle(task['id'])
        out = self.bare_dir / 'human_male'
        rec = json.loads((out / 'current_bare.json').read_text())
        rec['fingerprint'] = '0ld' * 21 + 'x'
        for f in (out / 'current_bare.json', out / rec['build_id'] / 'build.json'):
            f.write_text(json.dumps(rec))
        data = orchestrator.scan_stale(self.root)
        self.assertEqual((data['units'], sorted(data['bare'])), ({}, ['human_male']))
        item = self.item()
        self.assertEqual(item['bare_builds']['human_male']['status'], 'stale')
        self.assertIn('stale 1', [b['text'] for b in item['card']['badges']])
        state = self.get('/api/v2/state')[1]
        self.assertEqual(state['stale'], {'units': 0, 'bare': ['human_male'], 'sets': ['s']})
        status, body = self.post('/api/v2/queue', {'op': 'rebuild_stale'})
        self.assertEqual((status, body['queued'], body['sets']), (200, 1, ['s']), body)
        self.assertTrue(any(t['lane'] == 'bare' and t['unit'] == 'human_male' and t['state'] == 'queued' for t in taskqueue.for_root(self.root).tasks()))

    # ------------------------------------------------------------------------------------------------------------------ R15
    def test_r15_lods_keys_must_be_exactly_the_unsaved_units(self):
        self.sets_ready()
        units, lods = self.shown('s')
        status, body = self.approve('s', 0, units=units, lods=lods | {'elf_male/outfit': '0p2'})
        self.assertEqual((status, body['code']), (409, 'changed'), body)
        self.assertTrue(any('elf_male/outfit' in c for c in body['changes']))
        self.assertFalse((self.root / 'models/s/pipeline_v2.json').exists())

    def test_r15_an_aligned_payload_after_a_stage_change_is_a_409(self):
        orch, _ = self.approve_and_build()
        args, rev = self.aligned_args()
        status, body = self.act('set:s', 'unapprove', rev=rev, args={'to': '3d'})
        self.assertEqual(status, 200, body)
        status, body = self.act('set:s', 'approve', rev=body['rev'], args=args)
        self.assertEqual((status, body['code']), (409, 'changed'), body)
        self.assertIn('stage', body['changes'][0])
        # a 3D payload on a set that is already approved is the 3D conflict (409 approved), never the Aligned 400
        units, lods = self.shown('s')
        self.assertEqual(self.approve('s', body['item']['rev'], units=units, lods=lods)[0], 200)
        self.assertEqual(self.approve('s', body['item']['rev'] + 1, units=units, lods={})[1]['code'], 'approved')

    # ------------------------------------------------------------------------------------------------------------------ R16
    def test_r16_an_old_stalled_task_is_listed_before_1000_newer_open_rows(self):
        q = taskqueue.for_root(self.root)
        old = q.enqueue('layers', 'old-stalled', 's', 'human_male/outfit', {})
        log = self.logs() / f'{old}-a1.log'
        log.write_text('silent\n')
        q.claim(old, 'tok-st', str(log))
        q.mark_running(old, 'tok-st', None, None)
        past = time.time() - 4 * 3600
        os.utime(log, (past, past))
        with contextlib.closing(q._connect()) as conn:
            conn.execute('UPDATE tasks SET started=? WHERE id=?', (past, old))
            now = time.time()
            conn.execute('BEGIN')
            conn.executemany('INSERT INTO tasks(lane,key,set_name,unit,args,state,priority,attempts,max_attempts,created,updated,not_before) '
                             'VALUES (?,?,?,?,?,?,?,?,?,?,?,0)', [('layers', f'newer-{i}', 's', 'u', '{}', 'queued', 5, 0, 3, now, now) for i in range(1001)])
            conn.execute('COMMIT')
        data = orchestrator.queue_state(self.root, False)
        self.assertEqual((data['tasks'][0]['id'], data['tasks'][0]['state'], data['tasks'][0]['token']), (old, 'stalled', 'tok-st'))
        self.assertEqual(data['stalled'], 1)
        self.assertEqual((data['page']['queued_total'], data['page']['queued_shown'], data['page']['active_shown'], data['page']['truncated']),
                         (1001, orchestrator.OPEN_PAGE, 1, True))
        self.assertEqual((data['totals']['queued'], data['totals']['running']), (1001, 1))


# ============================================================================================ phase 4 review (findings 11 and 12)

class Phase4ReviewTests(Phase3Case):
    logs = RecheckTests.logs
    running_row = RecheckTests.running_row

    # ------------------------------------------------------------------------------------------------------------------ F11
    def test_f11_a_source_replaced_while_waiting_for_the_publish_locks_is_a_409(self):
        """The reviewer replaced the pinned LOD at lock acquisition and got 200 + an active ready.json. The digest and the input fingerprints
        are validated again at commit, under the locks: 409 stale, no manifest, no decision."""
        self.approve_and_build()
        args, rev = self.aligned_args()
        lod = self.root / 'models/s/j1/human_male/outfit/reduced/lod_error_0p2.glb'
        real = builds.lb()._publish_lock
        replaced = []

        @contextlib.contextmanager
        def racing(out_root, wait):
            with real(out_root, wait):
                if not replaced:
                    replaced.append(True)
                    lod.write_bytes(b'another mesh written while the approval waited')
                yield
        with mock.patch.object(builds.lb(), '_publish_lock', side_effect=racing):
            status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertTrue(replaced)
        self.assertEqual((status, body['code']), (409, 'stale'), body)
        self.assertIn('while approving', body['error'])
        self.assertFalse((self.root / 'models/s/ready.json').exists())
        self.assertIsNone(self.item()['decisions']['aligned_approval'])

    def test_f11_a_changed_input_fingerprint_at_commit_is_a_409(self):
        self.approve_and_build()
        args, rev = self.aligned_args()
        real_fp = builds.lb().fingerprint_module
        calls = []

        def drifting(module, lod):
            calls.append(module)
            value = real_fp(module, lod)
            return value if len(calls) <= 2 else value + '-changed'        # the checks before the locks pass, the commit check sees new inputs
        with mock.patch.object(builds.lb(), 'fingerprint_module', side_effect=drifting):
            status, body = self.act('set:s', 'approve', rev=rev, args=args)
        self.assertEqual((status, body['code']), (409, 'stale'), body)
        self.assertTrue(any('inputs changed while approving' in c for c in body['changes']), body['changes'])
        self.assertFalse((self.root / 'models/s/ready.json').exists())

    # ------------------------------------------------------------------------------------------------------------------ F12
    def test_f12_a_replaced_database_with_other_rows_still_merges_the_live_attempt(self):
        """R5 remainder: the replacement database already holds an unrelated row AND a queued copy of the running key before reconcile. The
        live attempt is merged by its identity, never started a second time."""
        self.sets_ready()
        self.assertEqual(self.approve('s', 0)[0], 200)
        q = taskqueue.for_root(self.root)
        for task in q.tasks(lane='bare'):
            q.cancel(task['id'])
        self.build_bare(*RACES)
        self.control(default='ok', **{'human_male/outfit': 'sleep:4'})
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 5.0
        orch.tick()
        live = q.tasks(state=('starting', 'running'))[0]
        for _ in range(100):
            if orch._claim(live):
                break
            time.sleep(0.05)
        for suffix in ('', '-wal', '-shm'):
            f = q.path.with_name(q.path.name + suffix)
            if f.exists():
                f.rename(f.with_name(f.name + '.aside'))
        q._ready = False
        q.enqueue('layers', 'an-unrelated-row', 's', 'dwarf_male/outfit', {})                     # the reviewer's extra row
        q.enqueue('layers', live['key'], live['set_name'], live['unit'], live['args'], approval_gen=live['approval_gen'])   # a queued copy
        out = orch.reconcile()
        self.assertEqual(out['adopted'], 1, out)
        row = q.by_key(live['key'])
        self.assertEqual((row['state'], row['token']), ('running', live['token']))
        self.drive(orch, self.settled)
        self.assertEqual(self.runs('human_male/outfit', live['args']['module_dir']), 1)          # never a second build

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_f12_a_failure_receipt_with_a_live_builder_keeps_the_slot(self):
        """R6 remainder: a token-matching failure receipt (written before the builder exited, e.g. after a log I/O error) never frees the slot
        while the recorded builder lives."""
        builder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: (builder.kill(), builder.wait()))
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        q = taskqueue.for_root(self.root)
        task = self.running_row('receipt', dead.pid, 'tok-r', builder=builder)
        orchestrator.result_path(q.get(task)).write_text(json.dumps(
            {'token': 'tok-r', 'attempt': 1, 'exit': -1, 'last_json': None, 'finished': time.time(), 'start_error': 'OSError: no space left',
             'builder_pid': builder.pid, 'builder_create': orchestrator.create_time(builder.pid), 'builder_exited': None}))
        waiting = q.enqueue('layers', 'next', 's', 'dwarf_male/outfit', {'race': 'dwarf_male', 'module_dir': str(self.module('j9', race='dwarf_male')),
                                                                         'lod': '0p2'})
        self.control(default='ok')
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.idle_value = 5.0                                                          # one worker
        orch.tick()
        self.assertEqual(q.get(task)['state'], 'orphan')
        self.assertEqual(q.get(waiting)['state'], 'queued')                            # the slot stays taken
        orch.tick()
        self.assertEqual(q.get(task)['state'], 'orphan')
        # an older wrapper's receipt without the builder fields: the claim's builder decides
        row = q.get(task)
        self.assertTrue(orch._receipt_builder_alive(row, {'token': 'tok-r', 'exit': -1, 'start_error': 'x'}, time.time()))
        self.assertFalse(orch._receipt_builder_alive(row, {'token': 'tok-r', 'exit': 0}, time.time()))
        builder.kill()
        builder.wait(10)
        orch.tick()
        self.assertNotIn(q.get(task)['state'], taskqueue.ACTIVE)                       # settled once the builder is gone

    def test_f12_the_wrapper_writes_its_receipt_only_after_the_builder_exited(self):
        base = Path(self.temp.name) / 'rt12'
        base.mkdir()
        code = 'import json,time\nfor i in range(50): print("line", i, flush=True)\ntime.sleep(0.5)\nprint(json.dumps({"status": "ok"}), flush=True)'
        spec = {'id': 3, 'attempt': 1, 'token': 'tok-io', 'argv': [sys.executable, '-c', code], 'log': str(base / 'io.log'),
                'result': str(base / 'io.result.json'), 'claim': str(base / 'io.claim.json'), 'task': {'key': 'k'}}
        real = run_task._json_object
        failed = []

        def flaky(line):
            if not failed:
                failed.append(True)
                raise OSError('the log disk went away')
            return real(line)
        with mock.patch.object(run_task, '_json_object', side_effect=flaky):
            result = run_task.run(spec)
        self.assertIn('log disk went away', result['log_error'])
        self.assertEqual((result['exit'], result['builder_exited'], result['last_json']), (0, True, {'status': 'ok'}))
        self.assertFalse(orchestrator.pid_alive(result['builder_pid']) and
                         orchestrator.create_time(result['builder_pid']) == result['builder_create'])
        claim = json.loads((base / 'io.claim.json').read_text())
        self.assertEqual(claim['builder_pid'], result['builder_pid'])

    # ------------------------------------------------------------------------------------------- phase 5 review, row 12
    def early_receipt(self, key, token):
        """A running attempt whose wrapper died after writing a failure receipt while its builder still runs: (task id, builder Popen)."""
        builder = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(lambda: (builder.kill(), builder.wait()))
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        q = taskqueue.for_root(self.root)
        task = self.running_row(key, dead.pid, token, builder=builder)
        orchestrator.result_path(q.get(task)).write_text(json.dumps(
            {'token': token, 'attempt': 1, 'exit': -1, 'last_json': None, 'finished': time.time(), 'start_error': 'OSError: no space left',
             'builder_pid': builder.pid, 'builder_create': orchestrator.create_time(builder.pid), 'builder_exited': None}))
        return task, builder

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_row12_a_verified_orphan_with_an_early_receipt_honours_kill_and_retry(self):
        q = taskqueue.for_root(self.root)
        task, builder = self.early_receipt('receipt-kill', 'tok-k')
        orch = self.orch(raw=True)
        self.started.append(orch)
        self.idle_value = 5.0
        orch.tick()
        self.assertEqual(q.get(task)['state'], 'orphan')
        status, body = self.post('/api/v2/queue', {'op': 'kill_retry', 'id': task, 'token': 'tok-k'})
        self.assertEqual(status, 200, body)
        mode = self.root / '.codex_jobs' / '_batch' / 'supervisor_mode.json'
        mode.parent.mkdir(parents=True, exist_ok=True)
        mode.write_text(json.dumps({'mode': 'pause'}))                                 # (nothing starts in this tick: the row stays visible)
        orch.tick()
        builder.wait(10)                                                               # the builder the receipt names was killed
        self.assertEqual(q.get(task)['state'], 'queued')
        self.assertIn('killed by the user', q.get(task)['error'])

    @unittest.skipIf(psutil is None, 'needs psutil')
    def test_row12_repair_adopts_an_early_receipt_whose_builder_survives(self):
        """The rebuilt queue applies the intact queue's liveness rule: a receipt whose builder still runs is adopted as orphan (its slot
        stays taken), never skipped."""
        q = taskqueue.for_root(self.root)
        task, builder = self.early_receipt('receipt-repair', 'tok-rp')
        row = q.get(task)
        logs = self.logs()
        claim_file = logs / f'{task}-a1.claim.json'
        claim = json.loads(claim_file.read_text())
        full = {'key': 'receipt-repair', 'lane': 'layers', 'set': 's', 'unit': 'human_male/outfit', 'args': row['args'], 'max_attempts': 3}
        claim_file.write_text(json.dumps(claim | {'task': full}))
        (logs / f'{task}-a1.task.json').write_text(json.dumps({'id': task, 'attempt': 1, 'token': 'tok-rp', 'log': row['log'], 'task': full}))
        orch = self.orch(raw=True)
        out = orch.repair_queue()                                                      # the damaged-database path
        self.assertEqual(out['adopted'], 1, out)
        adopted = q.by_key('receipt-repair')
        self.assertEqual((adopted['state'], adopted['token'], adopted['builder_pid']), ('orphan', 'tok-rp', builder.pid))
        self.assertEqual(q.count(taskqueue.ACTIVE), 1)                                 # the slot is taken
        orch.tick()
        self.assertEqual(q.by_key('receipt-repair')['state'], 'orphan')
        builder.kill()
        builder.wait(10)
        orch.tick()
        self.assertNotIn(q.by_key('receipt-repair')['state'], taskqueue.ACTIVE)       # settled from its receipt once the builder is gone
        # a receipt whose builder is gone is still skipped by a rebuild
        self.assertEqual(orch.repair_queue()['adopted'], 0)


# ======================================================================================================================== Fit glove hands

class HandFitTests(Phase3Case):
    """The per-race Fit glove hands checkbox of an armour set in Aligned (user 2026-12-01; DESIGN_PHASE3.md section I): saved like the Shoes choice
    (pipeline_v2.json `hand_fit`, an explicit true / false; absent = on whenever the build has the pair, user 2026-12-02), frozen by the Aligned
    approval (`aligned_approval.hand_fit`, ready.json `races.<race>.hand_fit`).
    The builder (tools/layers) publishes the optional slot pair `lower_arm_handfit.l/.r` of a gauntlet build; until its optional_slots names them
    the tests make the app's contract check allow them (a no-op once the builder does)."""
    FIT = {'status': 'ok', 'reason': None, 'angle_deg': 12.5, 'capped': False, 'tip_offset_mm': 3.0, 'centre_offset_mm_before': 9.0,
           'centre_offset_mm_after': 2.0, 'stations': 5}

    def setUp(self):
        super().setUp()
        lb = builds.lb()
        real = lb.optional_slots

        def optional_slots(kind, race, contract=lb.CONTRACT):
            out = list(real(kind, race, contract))
            return out + [s for s in HAND_FIT_SLOTS if s not in out] if kind == 'right_gauntlet_boot' and contract >= 2 else out
        patch = mock.patch.object(lb, 'optional_slots', optional_slots)
        patch.start()
        self.addCleanup(patch.stop)

    def item(self, name='a'):                                                                        # (these tests work on the armour set `a`)
        return super().item(name)

    def armour(self, name='a', human=True, dwarf=None):
        """An armour set built through the fake builder: human_male with the hand-fitted pair (`human`: its metrics.hand_fit, or None for a build
        without it), dwarf_male as `dwarf` says (None: no pair, no metric)."""
        fit = {}
        if human:
            fit['human_male/right_gauntlet_boot'] = human if isinstance(human, dict) else self.FIT
        if dwarf:
            fit['dwarf_male/right_gauntlet_boot'] = dwarf
        self.control(hand_fit=fit)
        orch, _ = self.approve_and_build(name, ARMOUR)
        item = self.item(name)
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return orch

    def fit_post(self, name='a', **body):
        return self.post('/api/v2/hand_fit', {'id': f'set:{name}', 'race': 'human_male', 'on': True, 'rev': self.item(name)['rev']} | body)

    def approve_fit(self, name='a', fit=None, **override):
        args, rev = self.aligned_args(name)
        if fit is not None:
            args['hand_fit'] = fit
        return self.act(f'set:{name}', 'approve', rev=rev, args=args | override)

    def test_a_build_with_the_pair_offers_the_checkbox_and_the_layers_are_marked_as_variants(self):
        self.armour(dwarf={'status': 'skipped', 'reason': 'the hand is already aligned (fake)'})
        item = self.item('a')
        human, dwarf = item['hand_fit']['human_male'], item['hand_fit']['dwarf_male']
        self.assertEqual(sorted(item['builds']['human_male/right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS + HAND_FIT_SLOTS))
        self.assertEqual(sorted(item['builds']['dwarf_male/right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS))          # skipped: no pair
        # on by default (user 2026-12-02) where the build has the pair: nothing is saved
        self.assertEqual((human['on'], human['saved'], human['frozen'], human['available'], human['status'], human['angle_deg'], human['capped']),
                         (True, None, None, True, 'ok', 12.5, False))
        self.assertEqual(human['slots'], {'lower_arm.r': 'lower_arm_handfit.r', 'lower_arm.l': 'lower_arm_handfit.l'})
        self.assertEqual((dwarf['on'], dwarf['saved'], dwarf['available'], dwarf['status'], dwarf['reason'], dwarf['slots']),
                         (False, None, False, 'skipped', 'the hand is already aligned (fake)', {}))
        # an outfit set has no such control; neither has a set before its 3D approval
        self.assertEqual(self.item('a')['shoes'], {})
        self.sets_ready('o')
        self.assertEqual(self.item('o')['hand_fit'], {})
        # GET /api/v2/layers lists the pair as VARIANTS of lower_arm.l/.r (Amount group gloves), never as glove sets of their own
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'gloves', 'value': 35, 'rev': item['rev']})[0], 200)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'a'}
        self.assertEqual(sorted(rows), sorted(['torso'] + GAUNTLET_SLOTS + HAND_FIT_SLOTS))
        self.assertEqual({s: rows[s]['variant_of'] for s in HAND_FIT_SLOTS}, {'lower_arm_handfit.l': 'lower_arm.l', 'lower_arm_handfit.r': 'lower_arm.r'})
        self.assertTrue(all('variant_of' not in rows[s] for s in ['torso'] + GAUNTLET_SLOTS))
        self.assertEqual({rows[s]['amount'] for s in HAND_FIT_SLOTS + ['lower_arm.l', 'lower_arm.r']}, {35})
        self.assertEqual((catalog.slot_group('armour', 'lower_arm_handfit.r'), catalog.slot_group('armour', 'lower_arm_handfit.l')), ('gloves', 'gloves'))

    def test_the_choice_is_saved_like_the_shoes(self):
        self.armour()
        rev = self.item()['rev']
        status, body = self.fit_post()
        self.assertEqual((status, body['rev'], body['hand_fit'], body['stage']), (200, rev + 1, {'human_male': True}, 'aligned'))
        self.assertEqual((body['state']['on'], body['state']['available'], body['state']['angle_deg']), (True, True, 12.5))
        self.assertEqual(self.item()['hand_fit']['human_male']['on'], True)
        status, body = self.fit_post()                                                           # the same value: nothing written
        self.assertEqual((status, body['rev']), (200, rev + 1))
        self.assertEqual(self.fit_post(rev=0)[0], 409)                                           # the optimistic rev, as for the amounts
        status, body = self.fit_post(on=False)
        self.assertEqual((status, body['rev'], body['hand_fit']), (200, rev + 2, {'human_male': False}))   # off = an explicit false (absent = on)
        self.assertEqual((body['state']['on'], body['state']['saved']), (False, False))
        status, body = self.fit_post(on=False)
        self.assertEqual((status, body['rev']), (200, rev + 2))                                  # off again: nothing written
        self.assertEqual(self.fit_post()[0], 200)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['hand_fit'], data['history'][-1]['action'], data['history'][-1]['detail']), ({'human_male': True}, 'hand_fit', {'race': 'human_male', 'on': True}))
        for bad in ({'on': 'yes'}, {'on': 1}, {'on': None}, {'race': 7}, {'race': 'elf_male'}):
            self.assertEqual(self.fit_post(**bad)[0], 400, bad)
        self.assertEqual(self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'human_male', 'on': True})[0], 400)          # rev required
        self.assertEqual(self.post('/api/v2/hand_fit', {'id': 'set:nope', 'race': 'human_male', 'on': True, 'rev': 1})[0], 404)
        self.assertEqual(self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'human_male', 'on': True, 'rev': 1}, token=False)[0], 403)
        self.assertEqual(self.post('/api/v2/hand_fit', {'race': 'human_male', 'on': True, 'rev': 1})[0], 400)                 # no set
        # `set` (the plain name) is accepted for `id`
        self.assertEqual(self.post('/api/v2/hand_fit', {'set': 'a', 'race': 'human_male', 'on': False, 'rev': self.item()['rev']})[1]['hand_fit'], {'human_male': False})

    def test_refused_for_an_outfit_before_the_3d_approval_and_without_the_pair(self):
        self.armour()
        # a build without the pair (the dwarf's): ON is refused with the reason, OFF is fine
        status, body = self.fit_post(race='dwarf_male')
        self.assertEqual(status, 400)
        self.assertIn('rebuild', body['error'])
        self.assertEqual(self.fit_post(race='dwarf_male', on=False)[0], 200)
        self.assertEqual(self.item()['hand_fit']['dwarf_male']['reason'], 'rebuild to get the hand-fitted gloves')
        # an outfit set has no gloves to fit
        self.approve_and_build('o')
        self.assertEqual(self.fit_post('o')[0], 400)
        # nor has an armour set before its 3D approval
        self.full_set('u', 'j1', ARMOUR)
        self.assertEqual(self.fit_post('u')[0], 400)
        self.assertEqual(self.item('u')['hand_fit'], {})

    def test_approve_sends_it_and_ready_json_and_the_approval_record_it(self):
        self.armour()
        self.assertEqual(self.fit_post()[0], 200)
        args, rev = self.aligned_args('a')
        item = self.item()
        # the displayed value must be the saved one, for every race with gloves (409 changed); a value that is not true / false is a 400
        for wrong in ({'human_male': False, 'dwarf_male': False}, {'human_male': True}, {'human_male': True, 'dwarf_male': False, 'elf_male': False}):
            status, body = self.act('set:a', 'approve', rev=rev, args=args | {'hand_fit': wrong})
            self.assertEqual((status, body['code']), (409, 'changed'), wrong)
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'hand_fit': {'human_male': 'on', 'dwarf_male': False}})[0], 400)
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'hand_fit': [True]})[0], 400)
        self.assertEqual(self.item()['stage'], 'aligned')
        status, body = self.act('set:a', 'approve', rev=rev, args=args | {'hand_fit': {'human_male': True, 'dwarf_male': False}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        human, dwarf = ready['races']['human_male'], ready['races']['dwarf_male']
        self.assertEqual(human['hand_fit'], {'on': True, 'slots': {'lower_arm.r': 'lower_arm_handfit.r', 'lower_arm.l': 'lower_arm_handfit.l'}})
        self.assertEqual(dwarf['hand_fit'], {'on': False})
        # the variant slots are in the unit's slot list with their digests (the plain gloves stay: the app and the exporter pick by `hand_fit`)
        slots = human['units']['right_gauntlet_boot']['slots']
        self.assertEqual(sorted(slots), sorted(GAUNTLET_SLOTS + HAND_FIT_SLOTS))
        for slot in HAND_FIT_SLOTS:
            self.assertEqual(slots[slot]['sha256'], hashlib.sha256((self.root / slots[slot]['glb']).read_bytes()).hexdigest())
        self.assertEqual(sorted(dwarf['units']['right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS))
        self.assertNotIn('hand_fit', human['units']['body_armor'])
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['hand_fit'], data['hand_fit']), ({'human_male': True, 'dwarf_male': False}, {'human_male': True}))
        self.assertEqual(self.item()['hand_fit']['human_male']['frozen'], True)
        self.assertEqual(self.item()['hand_fit']['dwarf_male']['frozen'], False)

    def test_approve_without_the_argument_uses_the_saved_value_and_changes_are_flagged_in_completed(self):
        self.armour()
        status, body = self.approve_aligned('a')            # a client from before the control: the effective values (nothing saved: on where built)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['hand_fit'], data['hand_fit']), ({'human_male': True, 'dwarf_male': False}, {}))   # (the default stays unsaved)
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['hand_fit']['on'], True)
        card = lambda: self.get('/api/v2/state')[1]['tabs']['completed'][0]                          # noqa: E731
        self.assertNotIn('glove hand fit changed since approval', [b['text'] for b in card()['badges']])
        # like the shoes and the Amount, the choice is not locked by the approval: a later change is flagged until it is approved again
        self.assertEqual(self.fit_post(on=False)[0], 200)
        self.assertIn('glove hand fit changed since approval', [b['text'] for b in card()['badges']])
        item = self.item()
        self.assertEqual((item['stage'], item['hand_fit']['human_male']['on'], item['hand_fit']['human_male']['frozen']), ('completed', False, True))
        status, body = self.approve_aligned('a')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['hand_fit'], {'on': False})
        self.assertNotIn('glove hand fit changed since approval', [b['text'] for b in card()['badges']])
        self.assertEqual(self.item()['hand_fit']['human_male']['frozen'], False)
        self.assertEqual(json.loads((self.root / 'models/a/pipeline_v2.json').read_text())['hand_fit'], {'human_male': False})

    def test_a_saved_on_whose_build_lost_the_pair_cannot_be_approved(self):
        self.armour()
        self.assertEqual(self.fit_post()[0], 200)
        # the gauntlet build is rebuilt without the pair (a build from before the feature: no pair, no metric)
        key = 'human_male/right_gauntlet_boot'
        module = self.root / 'models/a/j1/human_male/right_gauntlet_boot'
        for pointer in (module / 'layers').glob('current_*.json'):
            pointer.unlink()
        self.publish_current('a', 'j1', 'human_male', 'right_gauntlet_boot')
        self.build_bare('human_male', 'dwarf_male')
        catalog.invalidate()
        item = self.item()
        self.assertEqual(sorted(item['builds'][key]['slots']), sorted(['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r']))
        state = item['hand_fit']['human_male']
        self.assertEqual((state['on'], state['available'], state['reason']), (True, False, 'rebuild to get the hand-fitted gloves'))
        status, body = self.approve_fit('a')                                                         # no args.hand_fit: the saved (on) value
        self.assertEqual((status, body['code']), (409, 'changed'), body)
        self.assertIn('rebuild', body['error'])
        self.assertEqual(self.item()['stage'], 'aligned')
        # an UNSAVED race whose build has no pair is simply off (the default needs the pair)
        status, body = self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'dwarf_male', 'on': False, 'rev': self.item()['rev']})
        self.assertEqual(self.item()['hand_fit']['dwarf_male']['on'], False)
        self.assertEqual(self.fit_post(on=False)[0], 200)                                           # untick: approvable again
        status, body = self.approve_fit('a')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['hand_fit'], {'on': False})

    def test_an_outfit_set_is_unaffected(self):
        self.completed_set('o')
        ready = json.loads((self.root / 'models/o/ready.json').read_text())
        self.assertTrue(all('hand_fit' not in race for race in ready['races'].values()))
        data = json.loads((self.root / 'models/o/pipeline_v2.json').read_text())
        self.assertEqual((data['hand_fit'], 'hand_fit' in data['aligned_approval']), ({}, False))
        self.assertEqual(self.approve_fit('o', fit={'human_male': False})[0], 409)                  # an outfit set has no races with gloves

    def test_the_decisions_file_validates_hand_fit(self):
        self.armour()
        path = self.root / 'models/a/pipeline_v2.json'
        data = json.loads(path.read_text())
        del data['hand_fit']
        path.write_text(json.dumps(data))                                                            # an older file without the key: nothing saved
        catalog.invalidate()
        self.assertEqual((self.item()['decisions']['hand_fit'], self.item()['error']), ({}, None))
        for bad in ({'human_male': 'yes'}, {'human_male': 1}, [True]):
            path.write_text(json.dumps(data | {'hand_fit': bad}))
            catalog.invalidate()
            self.assertIn('hand_fit', self.item()['error'], bad)
        path.write_text(json.dumps(data | {'hand_fit': {'human_male': True}}))
        catalog.invalidate()
        self.assertEqual((self.item()['error'], self.item()['hand_fit']['human_male']['on']), (None, True))
        path.write_text(json.dumps(data | {'hand_fit': {'human_male': False}}))                     # an explicit off (2026-12-02)
        catalog.invalidate()
        self.assertEqual((self.item()['error'], self.item()['hand_fit']['human_male']['on'], self.item()['hand_fit']['human_male']['saved']), (None, False, False))


# ======================================================================================================================== Fit boot feet

class FootFitTests(Phase3Case):
    """The per-race Fit boot feet checkbox of an armour set in Aligned (user 2026-12-01; DESIGN_PHASE3.md section J): the boot counterpart of Fit glove
    hands, saved like it (pipeline_v2.json `foot_fit`), frozen by the Aligned approval (`aligned_approval.foot_fit`, ready.json `races.<race>.foot_fit`).
    The builder publishes the optional slot pair `lower_leg_footfit.l/.r` of a gauntlet build on a race with legs."""
    FIT = {'status': 'ok', 'reason': None, 'yaw_deg': -4.5, 'along_mm': -12.0, 'across_mm': 5.0, 'up_mm': 3.0, 'stretch': 1.1, 'capped': ['stretch'],
           'foot_out_pct': {'before': 34.0, 'after': 12.0}}

    def item(self, name='a'):                                                                        # (these tests work on the armour set `a`)
        return super().item(name)

    def armour(self, name='a', human=True, dwarf=None, hand=None):
        """An armour set built through the fake builder: human_male with the foot-fitted pair (`human`: its metrics.foot_fit, or None for a build
        without it), dwarf_male as `dwarf` says (None: no pair, no metric); `hand` = the human's glove fit metrics (None: no glove pair)."""
        foot = {}
        if human:
            foot['human_male/right_gauntlet_boot'] = human if isinstance(human, dict) else self.FIT
        if dwarf:
            foot['dwarf_male/right_gauntlet_boot'] = dwarf
        self.control(foot_fit=foot, **({'hand_fit': {'human_male/right_gauntlet_boot': hand}} if hand else {}))
        orch, _ = self.approve_and_build(name, ARMOUR)
        item = self.item(name)
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return orch

    def fit_post(self, name='a', **body):
        return self.post('/api/v2/foot_fit', {'id': f'set:{name}', 'race': 'human_male', 'on': True, 'rev': self.item(name)['rev']} | body)

    def approve_fit(self, name='a', fit=None, **override):
        args, rev = self.aligned_args(name)
        if fit is not None:
            args['foot_fit'] = fit
        return self.act(f'set:{name}', 'approve', rev=rev, args=args | override)

    def test_a_build_with_the_pair_offers_the_checkbox_and_the_layers_are_marked_as_variants(self):
        self.armour(dwarf={'status': 'skipped', 'reason': 'already fits: the fit would gain 0.10 mm (need 0.3)'})
        item = self.item('a')
        human, dwarf = item['foot_fit']['human_male'], item['foot_fit']['dwarf_male']
        self.assertEqual(sorted(item['builds']['human_male/right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS + FOOT_FIT_SLOTS))
        self.assertEqual(sorted(item['builds']['dwarf_male/right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS))          # skipped: no pair
        self.assertEqual((human['on'], human['saved'], human['frozen'], human['available'], human['status']), (True, None, None, True, 'ok'))   # on by default
        self.assertEqual((human['yaw_deg'], human['shift_mm'], human['stretch'], human['capped'], human['foot_out_pct']),
                         (-4.5, 13.0, 1.1, ['stretch'], {'before': 34.0, 'after': 12.0}))
        self.assertEqual(human['slots'], {'lower_leg.r': 'lower_leg_footfit.r', 'lower_leg.l': 'lower_leg_footfit.l'})
        self.assertEqual((dwarf['on'], dwarf['available'], dwarf['status'], dwarf['reason'], dwarf['slots']),
                         (False, False, 'skipped', 'already fits: the fit would gain 0.10 mm (need 0.3)', {}))
        self.assertEqual((dwarf['yaw_deg'], dwarf['shift_mm'], dwarf['stretch'], dwarf['capped'], dwarf['foot_out_pct']), (None, None, None, None, None))
        # the glove control is separate: this build has no glove pair
        self.assertFalse(item['hand_fit']['human_male']['available'])
        # an outfit set has no such control; neither has a set before its 3D approval
        self.sets_ready('o')
        self.assertEqual(self.item('o')['foot_fit'], {})
        # GET /api/v2/layers lists the pair as VARIANTS of lower_leg.l/.r (Amount group boots), never as boot sets of their own
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'boots', 'value': 35, 'rev': item['rev']})[0], 200)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'a'}
        self.assertEqual(sorted(rows), sorted(['torso'] + GAUNTLET_SLOTS + FOOT_FIT_SLOTS))
        self.assertEqual({s: rows[s]['variant_of'] for s in FOOT_FIT_SLOTS}, {'lower_leg_footfit.l': 'lower_leg.l', 'lower_leg_footfit.r': 'lower_leg.r'})
        self.assertTrue(all('variant_of' not in rows[s] for s in ['torso'] + GAUNTLET_SLOTS))
        self.assertEqual({rows[s]['amount'] for s in FOOT_FIT_SLOTS + ['lower_leg.l', 'lower_leg.r']}, {35})
        self.assertEqual((catalog.slot_group('armour', 'lower_leg_footfit.r'), catalog.slot_group('armour', 'lower_leg_footfit.l')), ('boots', 'boots'))

    def test_the_glove_pair_and_the_boot_pair_are_independent(self):
        self.armour(hand={'status': 'ok', 'reason': None, 'angle_deg': 12.5, 'capped': False})
        item = self.item('a')
        self.assertEqual(sorted(item['builds']['human_male/right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS + HAND_FIT_SLOTS + FOOT_FIT_SLOTS))
        self.assertEqual((item['hand_fit']['human_male']['available'], item['foot_fit']['human_male']['available']), (True, True))
        self.assertEqual(self.fit_post(on=False)[0], 200)
        self.assertEqual((self.item()['hand_fit']['human_male']['on'], self.item()['foot_fit']['human_male']['on']), (True, False))
        self.assertEqual(self.fit_post()[0], 200)
        status, body = self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'human_male', 'on': True, 'rev': self.item()['rev']})
        self.assertEqual((status, body['hand_fit']), (200, {'human_male': True}))
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['hand_fit'], data['foot_fit']), ({'human_male': True}, {'human_male': True}))
        status, body = self.approve_aligned('a')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        human = json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']
        self.assertEqual(human['hand_fit']['slots'], {'lower_arm.r': 'lower_arm_handfit.r', 'lower_arm.l': 'lower_arm_handfit.l'})
        self.assertEqual(human['foot_fit']['slots'], {'lower_leg.r': 'lower_leg_footfit.r', 'lower_leg.l': 'lower_leg_footfit.l'})
        self.assertEqual(sorted(human['units']['right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS + HAND_FIT_SLOTS + FOOT_FIT_SLOTS))

    def test_the_choice_is_saved_like_the_shoes(self):
        self.armour()
        rev = self.item()['rev']
        status, body = self.fit_post()
        self.assertEqual((status, body['rev'], body['foot_fit'], body['stage']), (200, rev + 1, {'human_male': True}, 'aligned'))
        self.assertEqual((body['state']['on'], body['state']['available'], body['state']['yaw_deg']), (True, True, -4.5))
        self.assertEqual(self.item()['foot_fit']['human_male']['on'], True)
        self.assertEqual(self.item()['hand_fit']['human_male']['on'], False)                          # the glove choice is not touched
        status, body = self.fit_post()                                                           # the same value: nothing written
        self.assertEqual((status, body['rev']), (200, rev + 1))
        self.assertEqual(self.fit_post(rev=0)[0], 409)                                           # the optimistic rev, as for the amounts
        status, body = self.fit_post(on=False)
        self.assertEqual((status, body['rev'], body['foot_fit']), (200, rev + 2, {'human_male': False}))   # off = an explicit false (absent = on)
        status, body = self.fit_post(on=False)
        self.assertEqual((status, body['rev']), (200, rev + 2))                                  # off again: nothing written
        self.assertEqual(self.fit_post()[0], 200)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['foot_fit'], data['hand_fit'], data['history'][-1]['action'], data['history'][-1]['detail']),
                         ({'human_male': True}, {}, 'foot_fit', {'race': 'human_male', 'on': True}))
        for bad in ({'on': 'yes'}, {'on': 1}, {'on': None}, {'race': 7}, {'race': 'elf_male'}):
            self.assertEqual(self.fit_post(**bad)[0], 400, bad)
        self.assertEqual(self.post('/api/v2/foot_fit', {'id': 'set:a', 'race': 'human_male', 'on': True})[0], 400)          # rev required
        self.assertEqual(self.post('/api/v2/foot_fit', {'id': 'set:nope', 'race': 'human_male', 'on': True, 'rev': 1})[0], 404)
        self.assertEqual(self.post('/api/v2/foot_fit', {'id': 'set:a', 'race': 'human_male', 'on': True, 'rev': 1}, token=False)[0], 403)
        self.assertEqual(self.post('/api/v2/foot_fit', {'race': 'human_male', 'on': True, 'rev': 1})[0], 400)                 # no set
        # `set` (the plain name) is accepted for `id`
        self.assertEqual(self.post('/api/v2/foot_fit', {'set': 'a', 'race': 'human_male', 'on': False, 'rev': self.item()['rev']})[1]['foot_fit'], {'human_male': False})

    def test_refused_for_an_outfit_before_the_3d_approval_without_the_pair_and_without_legs(self):
        self.armour()
        # a build without the pair (the dwarf's): ON is refused with the reason, OFF is fine
        status, body = self.fit_post(race='dwarf_male')
        self.assertEqual(status, 400)
        self.assertIn('rebuild', body['error'])
        self.assertEqual(self.fit_post(race='dwarf_male', on=False)[0], 200)
        self.assertEqual(self.item()['foot_fit']['dwarf_male']['reason'], 'rebuild to get the foot-fitted boots')
        # a race whose game body has no legs has no control at all (the gnome): no entry, 400 for either value
        with mock.patch.object(catalog, '_race_has_legs', lambda race: race != 'dwarf_male'):
            catalog.invalidate()
            self.assertEqual(sorted(self.item()['foot_fit']), ['human_male'])
            self.assertEqual(sorted(self.item()['hand_fit']), ['dwarf_male', 'human_male'])          # (the gloves are not about legs)
            for on in (True, False):
                status, body = self.fit_post(race='dwarf_male', on=on)
                self.assertEqual((status, 'legs' in body['error']), (400, True), body)
        catalog.invalidate()
        # an outfit set has no boots to fit
        self.approve_and_build('o')
        self.assertEqual(self.fit_post('o')[0], 400)
        # nor has an armour set before its 3D approval
        self.full_set('u', 'j1', ARMOUR)
        self.assertEqual(self.fit_post('u')[0], 400)
        self.assertEqual(self.item('u')['foot_fit'], {})

    def test_approve_sends_it_and_ready_json_and_the_approval_record_it(self):
        self.armour()
        self.assertEqual(self.fit_post()[0], 200)
        args, rev = self.aligned_args('a')
        # the displayed value must be the saved one, for every race with legs (409 changed); a value that is not true / false is a 400
        for wrong in ({'human_male': False, 'dwarf_male': False}, {'human_male': True}, {'human_male': True, 'dwarf_male': False, 'elf_male': False}):
            status, body = self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': wrong})
            self.assertEqual((status, body['code']), (409, 'changed'), wrong)
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': {'human_male': 'on', 'dwarf_male': False}})[0], 400)
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': [True]})[0], 400)
        self.assertEqual(self.item()['stage'], 'aligned')
        status, body = self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': {'human_male': True, 'dwarf_male': False}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        human, dwarf = ready['races']['human_male'], ready['races']['dwarf_male']
        self.assertEqual(human['foot_fit'], {'on': True, 'slots': {'lower_leg.r': 'lower_leg_footfit.r', 'lower_leg.l': 'lower_leg_footfit.l'}})
        self.assertEqual(dwarf['foot_fit'], {'on': False})
        # the variant slots are in the unit's slot list with their digests (the plain boots stay: the app and the exporter pick by `foot_fit`)
        slots = human['units']['right_gauntlet_boot']['slots']
        self.assertEqual(sorted(slots), sorted(GAUNTLET_SLOTS + FOOT_FIT_SLOTS))
        for slot in FOOT_FIT_SLOTS:
            self.assertEqual(slots[slot]['sha256'], hashlib.sha256((self.root / slots[slot]['glb']).read_bytes()).hexdigest())
        self.assertEqual(sorted(dwarf['units']['right_gauntlet_boot']['slots']), sorted(GAUNTLET_SLOTS))
        self.assertNotIn('foot_fit', human['units']['body_armor'])
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['foot_fit'], data['foot_fit']), ({'human_male': True, 'dwarf_male': False}, {'human_male': True}))
        self.assertEqual(self.item()['foot_fit']['human_male']['frozen'], True)
        self.assertEqual(self.item()['foot_fit']['dwarf_male']['frozen'], False)

    def test_a_race_without_legs_is_not_part_of_the_approval(self):
        self.armour()
        with mock.patch.object(catalog, '_race_has_legs', lambda race: race != 'dwarf_male'):
            catalog.invalidate()
            args, rev = self.aligned_args('a')
            self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': {'human_male': True, 'dwarf_male': False}})[0], 409)
            self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': {'human_male': False}})[0], 409)   # (the default is on)
            status, body = self.act('set:a', 'approve', rev=rev, args=args | {'foot_fit': {'human_male': True}})
            self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
            ready = json.loads((self.root / 'models/a/ready.json').read_text())
            self.assertEqual((ready['races']['human_male']['foot_fit']['on'], 'foot_fit' in ready['races']['dwarf_male']), (True, False))
            data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
            self.assertEqual((data['aligned_approval']['foot_fit'], data['foot_fit']), ({'human_male': True}, {}))
        catalog.invalidate()

    def test_approve_without_the_argument_uses_the_saved_value_and_changes_are_flagged_in_completed(self):
        self.armour()
        status, body = self.approve_aligned('a')            # a client from before the control: the effective values (nothing saved: on where built)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['foot_fit'], data['foot_fit']), ({'human_male': True, 'dwarf_male': False}, {}))
        card = lambda: self.get('/api/v2/state')[1]['tabs']['completed'][0]                          # noqa: E731
        self.assertNotIn('boot foot fit changed since approval', [b['text'] for b in card()['badges']])
        # like the shoes and the Amount, the choice is not locked by the approval: a later change is flagged until it is approved again
        self.assertEqual(self.fit_post(on=False)[0], 200)
        badges = [b['text'] for b in card()['badges']]
        self.assertIn('boot foot fit changed since approval', badges)
        self.assertNotIn('glove hand fit changed since approval', badges)
        item = self.item()
        self.assertEqual((item['stage'], item['foot_fit']['human_male']['on'], item['foot_fit']['human_male']['frozen']), ('completed', False, True))
        status, body = self.approve_aligned('a')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['foot_fit'], {'on': False})
        self.assertNotIn('boot foot fit changed since approval', [b['text'] for b in card()['badges']])
        self.assertEqual(self.item()['foot_fit']['human_male']['frozen'], False)

    def test_a_saved_on_whose_build_lost_the_pair_cannot_be_approved(self):
        self.armour()
        self.assertEqual(self.fit_post()[0], 200)
        # the gauntlet build is rebuilt without the pair (a build from before the feature: no pair, no metric)
        key = 'human_male/right_gauntlet_boot'
        module = self.root / 'models/a/j1/human_male/right_gauntlet_boot'
        for pointer in (module / 'layers').glob('current_*.json'):
            pointer.unlink()
        self.publish_current('a', 'j1', 'human_male', 'right_gauntlet_boot')
        self.build_bare('human_male', 'dwarf_male')
        catalog.invalidate()
        item = self.item()
        self.assertEqual(sorted(item['builds'][key]['slots']), sorted(['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r']))
        state = item['foot_fit']['human_male']
        self.assertEqual((state['on'], state['available'], state['reason']), (True, False, 'rebuild to get the foot-fitted boots'))
        status, body = self.approve_fit('a')                                                         # no args.foot_fit: the saved (on) value
        self.assertEqual((status, body['code']), (409, 'changed'), body)
        self.assertIn('rebuild', body['error'])
        self.assertEqual(self.item()['stage'], 'aligned')
        self.assertEqual(self.fit_post(on=False)[0], 200)                                           # untick: approvable again
        status, body = self.approve_fit('a')
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['foot_fit'], {'on': False})

    def test_an_outfit_set_is_unaffected(self):
        self.completed_set('o')
        ready = json.loads((self.root / 'models/o/ready.json').read_text())
        self.assertTrue(all('foot_fit' not in race for race in ready['races'].values()))
        data = json.loads((self.root / 'models/o/pipeline_v2.json').read_text())
        self.assertEqual((data['foot_fit'], 'foot_fit' in data['aligned_approval']), ({}, False))
        self.assertEqual(self.approve_fit('o', fit={'human_male': False})[0], 409)                  # an outfit set has no races with boots to fit

    def test_the_decisions_file_validates_foot_fit(self):
        self.armour()
        path = self.root / 'models/a/pipeline_v2.json'
        data = json.loads(path.read_text())
        del data['foot_fit']
        path.write_text(json.dumps(data))                                                            # an older file without the key: nothing saved
        catalog.invalidate()
        self.assertEqual((self.item()['decisions']['foot_fit'], self.item()['error']), ({}, None))
        for bad in ({'human_male': 'yes'}, {'human_male': 1}, [True]):
            path.write_text(json.dumps(data | {'foot_fit': bad}))
            catalog.invalidate()
            self.assertIn('foot_fit', self.item()['error'], bad)
        path.write_text(json.dumps(data | {'foot_fit': {'human_male': True}}))
        catalog.invalidate()
        self.assertEqual((self.item()['error'], self.item()['foot_fit']['human_male']['on']), (None, True))


# ======================================================================================================================== automatic Amount

def inside_metric(first, area=100.0, p90=12.0, steps=21):
    """A slot's inside metric (layers.inside_curve) whose share falls linearly from `first` at Amount 0 to 0 at Amount 100, the same at every depth."""
    curve = [round(max(0.0, first * (1 - i / (steps - 1))), 4) for i in range(steps)]
    return {'depth_mm': 5, 'curve': curve, 'curves': {str(d): curve for d in (0, 2, 5, 10, 15, 20, 30)}, 'p90_mm': [p90] * steps,
            'garment_cm2': area, 'samples': 1500}


class AutoAmountTests(Phase3Case):
    """The automatic Amount and the worst-fit-first order (user 2026-12-02; DESIGN_PHASE3.md section K): the builds' inside curves (`metrics.inside`)
    give an automatic Amount per race and group that is shown while nothing is saved; a saved Amount wins and `value: null` resets it; Approve freezes the
    displayed value; `card.fit` orders the Aligned tab. The rule's constants are fixed here (AUTO_DEPTH_MM 10, AUTO_SHARE 0.05) so the numbers are exact."""

    def setUp(self):
        super().setUp()
        for name, value in (('AUTO_DEPTH_MM', 10), ('AUTO_SHARE', 0.05), ('SHOES_DEPTH_MM', 10), ('SHOES_SHARE', 0.05), ('FROM_FLOOR', True)):
            patch = mock.patch.object(catalog.auto_amount, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    # human_male: torso 0.30 -> first <= 0.05 at t = 0.85 (85); gloves 0.10 -> 0.5 (50); boots 0.20 -> 0.75 (75); the hand-fitted gloves 0.25 -> 0.80 (80)
    ARMOUR_INSIDE = {'human_male/body_armor': {'torso': inside_metric(0.30, area=300.0)},
                     'human_male/right_gauntlet_boot': {'lower_arm.l': inside_metric(0.10), 'lower_arm.r': inside_metric(0.10),
                                                        'lower_leg.l': inside_metric(0.20), 'lower_leg.r': inside_metric(0.20),
                                                        'lower_arm_handfit.l': inside_metric(0.25), 'lower_arm_handfit.r': inside_metric(0.25)}}

    def item(self, name='a'):                                                                        # (the armour tests work on the set `a`)
        return super().item(name)

    def armour(self, name='a', hand=True):
        self.control(inside=self.ARMOUR_INSIDE, **({'hand_fit': {'human_male/right_gauntlet_boot': HandFitTests.FIT}} if hand else {}))
        self.approve_and_build(name, ARMOUR)
        item = self.item(name)
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return item

    def amount_post(self, name='a', **body):
        return self.post('/api/v2/amount', {'id': f'set:{name}', 'race': 'human_male', 'group': 'body', 'value': 70, 'rev': self.item(name)['rev']} | body)

    def rows(self, name='a'):
        return {r['slot']: r['amount'] for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == name}

    def test_the_slot_rule(self):
        aa = catalog.auto_amount
        self.assertEqual(aa.slot_auto(inside_metric(0.30)), 85)
        self.assertEqual(aa.slot_auto(inside_metric(0.04)), 0)                        # already fine at Amount 0
        self.assertEqual(aa.slot_auto(inside_metric(0.0)), 0)
        stuck = inside_metric(0.30)
        stuck['curves'] = {k: [0.3] * 21 for k in stuck['curves']}
        self.assertEqual(aa.slot_auto(stuck), 0)                                      # FROM_FLOOR: what the slider never moves out does not count
        floor = inside_metric(0.30)
        floor['curves'] = {k: [round(0.3 - 0.2 * i / 20, 4) for i in range(21)] for k in floor['curves']}     # 0.30 -> 0.10
        self.assertEqual(aa.slot_auto(floor), 75)                                     # 0.2 * (1 - t) <= 0.05 above the floor of 0.10
        with mock.patch.object(aa, 'FROM_FLOOR', False):
            self.assertEqual(aa.slot_auto(stuck), 100)                                # never below the share: all the way
            self.assertEqual(aa.slot_auto(floor), 100)
        self.assertIsNone(aa.slot_auto({}))                                           # an old build: no curve
        self.assertIsNone(aa.slot_auto({'curves': {'5': [0.1] * 21}}))                 # not the rule's depth
        self.assertEqual(aa.slot_auto(inside_metric(0.30), share=0.2), 35)             # (0.3 * (1 - 0.35) = 0.195)
        self.assertEqual(aa.group_auto({'a': inside_metric(0.1, area=100), 'b': inside_metric(0.3, area=300)}, ['a', 'b']),
                         {'value': 85, 'share_at_0': 0.25, 'p90_at_0': 12.0, 'from_slot': 'b'})
        self.assertIsNone(aa.group_auto({'a': inside_metric(0.1)}, ['a', 'b']))
        self.assertEqual(aa.race_score([inside_metric(0.1, area=100), inside_metric(0.3, area=300)]), 0.25)
        # the review score counts the share ABOVE each curve's floor (what the slider can fix), like the auto Amount; raw = the plain share at 0
        self.assertEqual((aa.race_score([stuck]), aa.race_score([stuck], raw=True)), (0.0, 0.3))          # 30 % inside at every Amount: nothing to fix
        self.assertEqual(aa.race_score([floor, stuck], raw=False), 0.1)
        self.assertEqual(aa.race_score([floor, stuck], raw=True), 0.3)
        # boot_top_fallback: estimates slider value when knee-high boot cuff had inside=None on a bare thigh
        fb = aa.boot_top_fallback({'lower_leg.r': {'status': 'ok', 'inside_before': 10, 'deepest_before_mm': 19.3, 'move_mm_max': 28.9}}, ['lower_leg.r'], gain=2)
        self.assertEqual(fb['value'], 45)
        self.assertIsNone(aa.boot_top_fallback({'lower_leg.r': {'status': 'ok', 'inside_before': 0, 'deepest_before_mm': 0.0, 'move_mm_max': 20.0}}, ['lower_leg.r'], gain=2))
        with mock.patch.object(aa, 'FROM_FLOOR', False):
            self.assertEqual(aa.race_score([floor]), 0.3)

    def test_the_slot_rule_with_a_morph_gain(self):
        """Boot tops (user 2026-12-06): the curve is along morph weight 0..1 and the slider has gain 2 (weight = value / 100 * 2), so the automatic value
        is the rule's weight divided by the gain, rounded up to ROUND_TO; a curve that never gets there ends at weight 1 = slider 50."""
        aa = catalog.auto_amount
        self.assertEqual(catalog.MORPH_GAIN, {'glove_size': 1, 'hand_shape': 1, 'boot_tops': 2, 'boot_top_fit': 2, 'knee_size': 1, 'shoe_fit': 1, 'shoe_height': 1, 'toe_point': 1, 'sole_level': 1, 'shoe_pitch': 1})
        self.assertEqual(aa.slot_auto(inside_metric(0.30), gain=1), aa.slot_auto(inside_metric(0.30)))           # gain 1 = unchanged
        self.assertEqual(aa.slot_auto(inside_metric(0.30), gain=2), 45)               # weight 0.85 -> 42.5 -> 45
        self.assertEqual(aa.slot_auto(inside_metric(0.50), gain=2), 45)               # weight 0.90 -> 45
        self.assertEqual(aa.slot_auto(inside_metric(0.04), gain=2), 0)
        stuck = inside_metric(0.30)
        stuck['curves'] = {k: [0.3] * 21 for k in stuck['curves']}
        floor = inside_metric(0.30)
        floor['curves'] = {k: [round(0.3 - 0.2 * i / 20, 4) for i in range(21)] for k in floor['curves']}
        with mock.patch.object(aa, 'FROM_FLOOR', False):
            self.assertEqual(aa.slot_auto(stuck, gain=2), 50)                         # never satisfied along weight 0..1: the end of the curve
        self.assertEqual(aa.slot_auto(floor, gain=2), 40)                             # weight 0.75 -> 37.5 -> 40
        self.assertEqual(aa.group_auto({'a': inside_metric(0.1, area=100), 'b': inside_metric(0.3, area=300)}, ['a', 'b'], gain=2),
                         {'value': 45, 'share_at_0': 0.25, 'p90_at_0': 12.0, 'from_slot': 'b'})
        self.assertIsNone(aa.slot_auto({}, gain=2))

    def test_the_auto_amount_is_exposed_and_used_while_nothing_is_saved(self):
        item = self.armour()
        auto = item['auto_amount']
        # Fit glove hands is on by default: the gloves group is measured on the hand-fitted gloves; the boots have their own value (2026-12-05)
        self.assertEqual(auto['human_male']['body'], {'value': 85, 'share_at_0': 0.3, 'p90_at_0': 12.0, 'from_slot': 'torso'})
        self.assertEqual((auto['human_male']['gloves']['value'], auto['human_male']['gloves']['from_slot']), (80, 'lower_arm_handfit.r'))
        self.assertEqual((auto['human_male']['boots']['value'], auto['human_male']['boots']['from_slot']), (75, 'lower_leg.r'))
        self.assertEqual(auto['dwarf_male'], {'body': None, 'gloves': None, 'boots': None})              # a build without curves: rebuild for auto
        self.assertEqual(item['auto_rule'], {'depth_mm': 10, 'share': 0.05})
        self.assertEqual(item['fit_scores']['dwarf_male'], {'score': None, 'raw': None, 'auto': None})
        # the race's badness: the area-weighted share at Amount 0 over every shown slot (torso 300 cm2 at 0.30, four 100 cm2 limbs at 0.25 / 0.20)
        score = round((300 * 0.3 + 2 * 100 * 0.25 + 2 * 100 * 0.2) / 700, 4)                       # (these curves reach 0: no floor, raw = score)
        self.assertEqual(item['fit_scores']['human_male'], {'score': score, 'raw': score, 'auto': 85})
        # GET /api/v2/layers and the card use the shown (automatic) value
        rows = self.rows()
        self.assertEqual((rows['torso'], rows['lower_arm.r'], rows['lower_arm_handfit.r']), (85, 80, 80))
        card = next(c for c in self.get('/api/v2/state')[1]['tabs']['aligned'] if c['name'] == 'a')
        self.assertEqual((card['fit']['race'], card['fit']['auto']), ('human_male', 85))
        self.assertIn(f'inside {round(card["fit"]["score"] * 100)}% · auto 85', [b['text'] for b in card['badges']])
        # with the hand fit off, the plain gloves count again
        status, _ = self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'human_male', 'on': False, 'rev': self.item()['rev']})
        self.assertEqual(status, 200)
        gloves = self.item()['auto_amount']['human_male']['gloves']
        self.assertLess(gloves['value'], 80)
        self.assertTrue(gloves['from_slot'] in ('lower_arm.r', 'lower_arm.l'), gloves)

    def test_a_saved_amount_wins_and_null_resets_it_to_auto(self):
        self.armour()
        rev = self.item()['rev']
        status, body = self.amount_post()
        self.assertEqual((status, body['rev'], body['amount']['human_male']), (200, rev + 1, {'body': 70}))
        self.assertEqual(body['auto']['body']['value'], 85)
        self.assertEqual(self.rows()['torso'], 70)
        status, body = self.amount_post(value=None)
        self.assertEqual((status, body['rev'], body['amount']), (200, rev + 2, {}))           # deleted: the automatic value is shown again
        self.assertEqual(self.rows()['torso'], 85)
        status, body = self.amount_post(value=None)
        self.assertEqual((status, body['rev']), (200, rev + 2))                                # nothing saved: nothing written
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['amount'], data['history'][-1]['action'], data['history'][-1]['detail']),
                         ({}, 'amount', {'race': 'human_male', 'group': 'body', 'value': None}))
        for bad in ('70', 101, -1, True, 7.5):
            self.assertEqual(self.amount_post(value=bad)[0], 400, bad)
        self.assertEqual(self.amount_post(value=None, rev=0)[0], 409)

    def test_approve_freezes_the_displayed_auto_value(self):
        self.armour()
        # what the client shows: the automatic values (85 / 80) for the human, the default 0 for the dwarf (no curves)
        shown = {'human_male': {'body': 85, 'gloves': 80, 'boots': 75}, 'dwarf_male': {'body': 0, 'gloves': 0, 'boots': 0}}
        status, body = self.approve_aligned('a', amount=shown)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        self.assertEqual({r: ready['races'][r]['amount'] for r in ('human_male', 'dwarf_male')}, shown)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['amount'], data['amount']), (shown, {}))   # frozen whole; the auto values stay unsaved (auto)
        card = lambda: next(c for c in self.get('/api/v2/state')[1]['tabs']['completed'] if c['name'] == 'a')    # noqa: E731
        self.assertNotIn('amount changed since approval', [b['text'] for b in card()['badges']])
        # a saved change is flagged; back to auto (= the frozen value) clears the flag again
        self.assertEqual(self.amount_post(value=60)[0], 200)
        self.assertIn('amount changed since approval', [b['text'] for b in card()['badges']])
        self.assertEqual(self.amount_post(value=None)[0], 200)
        self.assertNotIn('amount changed since approval', [b['text'] for b in card()['badges']])
        # a displayed value that is not the automatic one (a slider moved but not saved yet) is approved AND saved
        status, body = self.approve_aligned('a', amount={'human_male': {'body': 55, 'gloves': 80, 'boots': 75}, 'dwarf_male': {'body': 0, 'gloves': 0, 'boots': 0}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['amount']['human_male'], data['amount']), ({'body': 55, 'gloves': 80, 'boots': 75}, {'human_male': {'body': 55}}))
        self.assertEqual(json.loads((self.root / 'models/a/ready.json').read_text())['races']['human_male']['amount'], {'body': 55, 'gloves': 80, 'boots': 75})

    def test_an_outfit_measures_the_layer_above_the_join_and_its_own_shoes(self):
        self.control(inside={'human_male/outfit': {'outfit': inside_metric(0.5), 'outfit_above_ankle': inside_metric(0.2), 'outfit_above_knee': inside_metric(0.6),
                                                   'foot.l': inside_metric(0.1), 'foot.r': inside_metric(0.1),
                                                   'lower_leg.l': inside_metric(0.3), 'lower_leg.r': inside_metric(0.3)}})
        self.approve_and_build('o')
        auto = self.item('o')['auto_amount']['human_male']
        self.assertEqual((auto['outfit']['value'], auto['outfit']['from_slot'], auto['shoes']['value']), (75, 'outfit_above_ankle', 50))    # the ankle join
        rev = self.item('o')['rev']
        self.assertEqual(self.post('/api/v2/shoes', {'id': 'set:o', 'race': 'human_male', 'join': 'knee', 'source': 'own', 'rev': rev})[0], 200)
        auto = self.item('o')['auto_amount']['human_male']
        self.assertEqual((auto['outfit']['value'], auto['shoes']['value'], auto['shoes']['from_slot']), (95, 85, 'lower_leg.l'))
        rev = self.item('o')['rev']
        self.assertEqual(self.post('/api/v2/shoes', {'id': 'set:o', 'race': 'human_male', 'join': 'knee', 'source': 'bare', 'rev': rev})[0], 200)
        self.assertEqual(self.item('o')['auto_amount']['human_male']['shoes'], catalog.BAREFOOT)                 # barefoot: nothing to fit

    def test_the_worst_race_orders_the_sets(self):
        info = {'fit_scores': {'human_male': {'score': 0.1, 'auto': 40}, 'dwarf_male': {'score': 0.3, 'auto': 90}, 'elf_male': {'score': None, 'auto': None}}}
        self.assertEqual(catalog.fit_summary(info), {'score': 0.3, 'race': 'dwarf_male', 'auto': 90,
                                                     'races': {'human_male': {'score': 0.1, 'auto': 40}, 'dwarf_male': {'score': 0.3, 'auto': 90}}})
        self.assertIsNone(catalog.fit_summary({'fit_scores': {'human_male': {'score': None, 'auto': None}}}))
        self.assertIsNone(catalog.fit_summary({}))



class ShoulderAmountTests(Phase3Case):
    """The Shoulders slider (user 2026-12-03; DESIGN_PHASE3.md L): a race whose shown outfit / torso layer has the 'fill_shoulders' target
    (build.json metrics.shoulders[slot]) gets the amount group 'shoulders' with its own automatic value (metrics.inside_shoulders), save / reset,
    approval into ready.json and the "amount changed" flag; every other race keeps exactly its kind's groups."""

    def setUp(self):
        super().setUp()
        for name, value in (('AUTO_DEPTH_MM', 10), ('AUTO_SHARE', 0.05), ('SHOES_DEPTH_MM', 10), ('SHOES_SHARE', 0.05), ('FROM_FLOOR', True)):
            patch = mock.patch.object(catalog.auto_amount, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    REGION = {'target': 'fill_shoulders', 'w_mean': 0.3, 'folds': {'left': 0}}
    OUTFIT_INSIDE = {slot: inside_metric(0.2) for slot in ('outfit', 'outfit_above_ankle', 'outfit_above_knee', 'foot.l', 'foot.r', 'lower_leg.l', 'lower_leg.r')}

    def outfit(self, name='o', curve=True):
        # human_male has the split on every outfit layer (as the builder writes it for a split race); dwarf_male has none
        split = {'region': {s: self.REGION for s in ('outfit', 'outfit_above_ankle', 'outfit_above_knee')},
                 'inside': {s: inside_metric(0.4, area=50.0) for s in ('outfit', 'outfit_above_ankle', 'outfit_above_knee')} if curve else {}}
        self.control(inside={'human_male/outfit': self.OUTFIT_INSIDE, 'dwarf_male/outfit': self.OUTFIT_INSIDE}, shoulders={'human_male/outfit': split})
        self.approve_and_build(name)
        item = self.item(name)
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return item

    def post_amount(self, name='o', **body):
        return self.post('/api/v2/amount', {'id': f'set:{name}', 'race': 'human_male', 'group': 'shoulders', 'value': 30, 'rev': self.item(name)['rev']} | body)

    def test_the_group_is_there_only_with_the_target(self):
        item = self.outfit()
        self.assertEqual(item['amount_groups'], {'human_male': ['outfit', 'shoes', 'shoulders'], 'dwarf_male': ['outfit', 'shoes']})
        auto = item['auto_amount']
        self.assertEqual(auto['human_male']['shoulders'], {'value': 90, 'share_at_0': 0.4, 'p90_at_0': 12.0, 'from_slot': 'outfit_above_ankle'})
        self.assertEqual(auto['human_male']['outfit']['value'], 75)                       # (the rest's own curve: 0.2 -> 75)
        self.assertNotIn('shoulders', auto['dwarf_male'])
        # the review score counts the region's curve too (area-weighted with the rest and the shoes: 50 cm2 at 0.4, 3 x 100 cm2 at 0.2)
        self.assertEqual(item['fit_scores']['human_male']['score'], round((50 * 0.4 + 3 * 100 * 0.2) / 350, 4))
        self.assertEqual(item['fit_scores']['dwarf_male']['score'], 0.2)
        # GET /api/v2/layers: the split layers carry the race's Shoulders Amount (Mix moves them with its one slider; the viewer's default)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'o'}
        self.assertEqual((rows['outfit_above_ankle']['amount'], rows['outfit_above_ankle']['amount_shoulders']), (75, 90))
        self.assertNotIn('amount_shoulders', rows['foot.l'])
        self.assertNotIn('amount_shoulders', next(r for r in self.get('/api/v2/layers?race=dwarf_male')[1]['layers'] if r['slot'] == 'outfit_above_ankle'))

    def test_a_split_without_a_curve_has_the_slider_but_no_auto_value(self):
        item = self.outfit(curve=False)
        self.assertEqual(item['amount_groups']['human_male'], ['outfit', 'shoes', 'shoulders'])
        self.assertIsNone(item['auto_amount']['human_male']['shoulders'])
        self.assertIsNotNone(item['fit_scores']['human_male']['score'])                  # (a missing region curve does not void the score)

    def test_save_reset_and_the_other_races(self):
        self.outfit()
        rev = self.item('o')['rev']
        status, body = self.post_amount()
        self.assertEqual((status, body['rev'], body['amount']['human_male']), (200, rev + 1, {'shoulders': 30}))
        self.assertEqual(body['auto']['shoulders']['value'], 90)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'o'}
        self.assertEqual(rows['outfit_above_ankle']['amount_shoulders'], 30)
        status, body = self.post_amount(value=None)
        self.assertEqual((status, body['amount']), (200, {}))
        self.assertEqual(self.post_amount(race='dwarf_male')[0], 400)                    # no split: no such group for that race
        self.assertEqual(self.post_amount(group='elbows')[0], 400)

    def test_approve_freezes_the_shoulders_into_ready_json(self):
        self.outfit()
        # a map without the human's shoulders (an old client) is refused; the dwarf may not send one
        status, body = self.approve_aligned('o', amount={'human_male': {'outfit': 75, 'shoes': 0}})
        self.assertEqual(status, 400, body)
        status, body = self.approve_aligned('o', amount={'human_male': {'outfit': 75, 'shoes': 0, 'shoulders': 90}, 'dwarf_male': {'shoulders': 50}})
        self.assertEqual(status, 400, body)
        status, body = self.approve_aligned('o', amount={'human_male': {'outfit': 75, 'shoes': 0, 'shoulders': 40}, 'dwarf_male': {'outfit': 75, 'shoes': 0}})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/o/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['amount'], {'outfit': 75, 'shoes': 0, 'shoulders': 40})
        self.assertEqual(ready['races']['dwarf_male']['amount'], {'outfit': 75, 'shoes': 0})
        data = json.loads((self.root / 'models/o/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['amount']['human_male'], {'outfit': 75, 'shoes': 0, 'shoulders': 40})
        self.assertEqual(data['amount']['human_male']['shoulders'], 40)                 # (not the automatic 90: saved too)
        card = lambda: next(c for c in self.get('/api/v2/state')[1]['tabs']['completed'] if c['name'] == 'o')    # noqa: E731
        self.assertNotIn('amount changed since approval', [b['text'] for b in card()['badges']])
        self.assertEqual(self.post_amount(value=55)[0], 200)
        self.assertIn('amount changed since approval', [b['text'] for b in card()['badges']])

    def test_an_approval_from_before_the_split_counts_the_main_value(self):
        frozen = {'amount': {'gnome_female': {'outfit': 60}}}
        self.assertEqual(catalog.frozen_amount(frozen, 'gnome_female', 'shoulders', 'outfit'), 60)
        self.assertEqual(catalog.frozen_amount({'amount': {'gnome_female': {'body': 35, 'limbs': 0}}}, 'gnome_female', 'shoulders', 'armour'), 35)
        self.assertEqual(catalog.frozen_amount({'amount': {'gnome_female': {'outfit': 60, 'shoulders': 20}}}, 'gnome_female', 'shoulders', 'outfit'), 20)
        dec = {'aligned_approval': {'amount': {'gnome_female': {'outfit': 60}}}, 'amount': {'gnome_female': {'outfit': 60}}}
        # unsaved shoulders show the auto value 90 != the frozen 60: changed; saved at 60: not changed
        self.assertTrue(catalog._amount_changed(dec, 'outfit', ['gnome_female'], {'gnome_female': {'shoulders': {'value': 90}}},
                                                {'gnome_female': ('outfit', 'shoes', 'shoulders')}))
        dec['amount']['gnome_female']['shoulders'] = 60
        self.assertFalse(catalog._amount_changed(dec, 'outfit', ['gnome_female'], {'gnome_female': {'shoulders': {'value': 90}}},
                                                 {'gnome_female': ('outfit', 'shoes', 'shoulders')}))

    def test_an_armour_torso_with_the_split(self):
        self.control(inside={'human_male/body_armor': {'torso': inside_metric(0.30, area=300.0)},
                             'human_male/right_gauntlet_boot': {s: inside_metric(0.1) for s in ('lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r')}},
                     shoulders={'human_male/body_armor': {'region': {'torso': self.REGION}, 'inside': {'torso': inside_metric(0.1, area=100.0)}}})
        self.approve_and_build('a', ('body_armor', 'right_gauntlet_boot'))
        item = self.item('a')
        self.assertEqual(item['amount_groups'], {'human_male': ['body', 'gloves', 'boots', 'shoulders'], 'dwarf_male': ['body', 'gloves', 'boots']})
        self.assertEqual((item['auto_amount']['human_male']['shoulders']['value'], item['auto_amount']['human_male']['body']['value']), (50, 85))
        status, body = self.post('/api/v2/amount', {'id': 'set:a', 'race': 'human_male', 'group': 'shoulders', 'value': 20, 'rev': item['rev']})
        self.assertEqual(status, 200, body)


LIMB_STATS = {'status': 'ok', 'moved': 40, 'move_mm_max': 30.0}


class LimbAmountTests(Phase3Case):
    """Gloves and boots have their own Amounts, and the radial morph sliders (user 2026-12-05; DESIGN_PHASE3.md S): the armour groups are
    `body`, `gloves`, `boots` (no `boots` for a race without boot layers); a `limbs` value saved or approved before the split counts for both
    until one is saved (then both are written and `limbs` is dropped); `glove_size` / `boot_tops` exist only while a shown glove / boot has the
    morph target (build.json metrics.glove_size / boot_top), `boot_tops` with an automatic value from its own curve, and an approval from before
    them is not "changed" by them."""

    def setUp(self):
        super().setUp()
        for name, value in (('AUTO_DEPTH_MM', 10), ('AUTO_SHARE', 0.05), ('SHOES_DEPTH_MM', 10), ('SHOES_SHARE', 0.05), ('FROM_FLOOR', True),
                            ('BOOT_TOPS_DEPTH_MM', 2), ('BOOT_TOPS_SHARE', 0.05)):
            patch = mock.patch.object(catalog.auto_amount, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    INSIDE = AutoAmountTests.ARMOUR_INSIDE
    STATS = LIMB_STATS
    # human_male: the plain gloves and the hand-fitted ones have 'glove_size'; the boots have 'boot_top' (curve 0.5 -> first <= 0.05 at 90)
    MORPHS = {'human_male/right_gauntlet_boot': {
        'glove_size': dict.fromkeys(('lower_arm.l', 'lower_arm.r', 'lower_arm_handfit.l', 'lower_arm_handfit.r'), LIMB_STATS),
        'boot_top': dict.fromkeys(('lower_leg.l', 'lower_leg.r'), LIMB_STATS | {'inside': inside_metric(0.5, area=40.0)})}}

    def item(self, name='a'):
        return super().item(name)

    def armour(self, morphs=True, hand=False):
        self.control(inside=self.INSIDE, **({'limb_morphs': self.MORPHS} if morphs else {}),
                     **({'hand_fit': {'human_male/right_gauntlet_boot': HandFitTests.FIT}} if hand else {}))
        self.approve_and_build('a', ARMOUR)
        item = self.item()
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return item

    def post_amount(self, group, value, race='human_male'):
        return self.post('/api/v2/amount', {'id': 'set:a', 'race': race, 'group': group, 'value': value, 'rev': self.item()['rev']})

    def write_decisions(self, change):
        path = self.root / 'models/a/pipeline_v2.json'
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))
        catalog.invalidate()

    def rows(self, race='human_male'):
        return {r['slot']: r for r in self.get(f'/api/v2/layers?race={race}')[1]['layers'] if r['set'] == 'a'}

    def test_the_groups_and_their_own_automatic_values(self):
        item = self.armour(morphs=False)
        self.assertEqual(item['amount_groups'], {r: ['body', 'gloves', 'boots'] for r in RACES})
        auto = item['auto_amount']['human_male']
        self.assertEqual({g: (e['value'], e['from_slot']) for g, e in auto.items()},
                         {'body': (85, 'torso'), 'gloves': (50, 'lower_arm.r'), 'boots': (75, 'lower_leg.r')})
        self.assertEqual(catalog.AMOUNT_GROUPS['armour'], ('body', 'gloves', 'boots'))
        self.assertEqual([catalog.slot_group('armour', s) for s in GAUNTLET_SLOTS], ['gloves', 'gloves', 'boots', 'boots'])
        # each is saved on its own; the layer list carries each slot's own value
        self.assertEqual(self.post_amount('gloves', 20)[0], 200)
        self.assertEqual(self.post_amount('boots', 60)[0], 200)
        self.assertEqual(self.item()['decisions']['amount'], {'human_male': {'gloves': 20, 'boots': 60}})
        rows = self.rows()
        self.assertEqual([rows[s]['amount'] for s in GAUNTLET_SLOTS], [20, 20, 60, 60])
        self.assertEqual(self.post_amount('limbs', 5)[0], 400)

    def test_a_race_without_boot_layers_has_no_boots_group(self):
        info = {'kind': 'armour', 'decisions': decisions.defaults('a'), 'races': ['gnome_female'], 'locked': True,
                'builds': {'gnome_female/right_gauntlet_boot': {'status': 'published', 'slots': {'lower_arm.l': 'u', 'lower_arm.r': 'u'},
                                                               'metrics': {'inside': {s: inside_metric(0.1) for s in ('lower_arm.l', 'lower_arm.r')}}}}}
        self.assertEqual(catalog.amount_groups(info, 'gnome_female'), ('body', 'gloves'))
        shown = catalog.shown_amount_slots(info, 'gnome_female')
        self.assertEqual((sorted(shown), shown['gloves'][1]), (['body', 'gloves'], ['lower_arm.r', 'lower_arm.l']))
        self.assertEqual(sorted(_amount_groups_arg(info, 'gnome_female', {'body': 1, 'gloves': 2})), ['body', 'gloves'])
        with self.assertRaises(ValueError):
            _amount_groups_arg(info, 'gnome_female', {'body': 1, 'gloves': 2, 'boots': 3})

    def test_a_saved_limbs_value_counts_for_both_until_one_is_saved(self):
        self.armour(morphs=False)
        self.write_decisions(lambda d: d.update(amount={'human_male': {'body': 40, 'limbs': 25}, 'dwarf_male': {'limbs': 10}}))
        item = self.item()
        self.assertEqual(catalog.saved_amount(item['decisions'], 'human_male', 'gloves'), 25)
        self.assertEqual(catalog.saved_amount(item['decisions'], 'human_male', 'boots'), 25)
        self.assertIsNone(catalog.saved_amount(item['decisions'], 'human_male', 'glove_size'))
        self.assertEqual([self.rows()[s]['amount'] for s in GAUNTLET_SLOTS], [25, 25, 25, 25])       # shown as before the split
        # saving one writes both and drops `limbs`: the other does not move
        status, body = self.post_amount('gloves', 60)
        self.assertEqual((status, body['amount']), (200, {'human_male': {'body': 40, 'gloves': 60, 'boots': 25}, 'dwarf_male': {'limbs': 10}}))
        self.assertEqual([self.rows()[s]['amount'] for s in GAUNTLET_SLOTS], [60, 60, 25, 25])
        # resetting one to auto keeps the old value for the other
        status, body = self.post_amount('boots', None, race='dwarf_male')
        self.assertEqual((status, body['amount']['dwarf_male']), (200, {'gloves': 10}))
        # saving the value it already shows still splits it (nothing is lost when `limbs` goes)
        self.write_decisions(lambda d: d.update(amount={'human_male': {'limbs': 25}}))
        status, body = self.post_amount('boots', 25)
        self.assertEqual((status, body['amount']), (200, {'human_male': {'gloves': 25, 'boots': 25}}))

    def test_an_approval_with_limbs_keeps_loading_and_approve_writes_the_new_form(self):
        self.armour(morphs=False)
        frozen = {'amount': {'human_male': {'body': 60, 'limbs': 30}}}
        self.assertEqual([catalog.frozen_amount(frozen, 'human_male', g, 'armour') for g in ('body', 'gloves', 'boots', 'glove_size', 'boot_tops')], [60, 30, 30, 0, 0])
        groups = {'human_male': ('body', 'gloves', 'boots')}
        dec = {'aligned_approval': frozen, 'amount': {'human_male': {'body': 60, 'limbs': 30}}}
        self.assertFalse(catalog._amount_changed(dec, 'armour', ['human_male'], {}, groups))            # the same values as approved
        # nothing saved for the limbs: `limbs` was approved at its automatic value (the larger of the two); the split groups' own automatic
        # values (50 / 75) are not a change of the approved set
        auto = {'human_male': {'body': {'value': 60}, 'gloves': {'value': 50}, 'boots': {'value': 75}}}
        unsaved = {'aligned_approval': {'amount': {'human_male': {'body': 60, 'limbs': 75}}}, 'amount': {}}
        self.assertFalse(catalog._amount_changed(unsaved, 'armour', ['human_male'], auto, groups))
        unsaved['amount'] = {'human_male': {'boots': 40}}
        self.assertTrue(catalog._amount_changed(unsaved, 'armour', ['human_male'], auto, groups))
        dec['amount']['human_male'] = {'body': 60, 'gloves': 30, 'boots': 45}
        self.assertTrue(catalog._amount_changed(dec, 'armour', ['human_male'], {}, groups))
        # a saved `limbs` value is approved as gloves + boots, and the saved map loses it
        self.write_decisions(lambda d: d.update(amount={'human_male': {'body': 40, 'limbs': 25}}))
        shown = {'human_male': {'body': 40, 'gloves': 25, 'boots': 25}, 'dwarf_male': {'body': 0, 'gloves': 0, 'boots': 0}}
        status, body = self.approve_aligned('a', amount=shown)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        self.assertEqual({r: ready['races'][r]['amount'] for r in RACES}, shown)
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual((data['aligned_approval']['amount'], data['amount']), (shown, {'human_male': {'body': 40, 'gloves': 25, 'boots': 25}}))
        # the old form is refused on approve (the client sends the groups the server lists)
        self.assertEqual(self.act('set:a', 'unapprove', rev=self.item()['rev'], args={'to': 'aligned'})[0], 200)
        args, rev = self.aligned_args('a')
        args['amount'] = {r: {'body': 0, 'limbs': 0} for r in RACES}
        self.assertEqual(self.act('set:a', 'approve', rev=rev, args=args)[0], 400)

    def test_the_morph_sliders_exist_only_with_the_target(self):
        item = self.armour()
        self.assertEqual(item['amount_groups'], {'human_male': ['body', 'gloves', 'boots', 'glove_size', 'boot_tops'], 'dwarf_male': ['body', 'gloves', 'boots']})
        auto = item['auto_amount']['human_male']
        self.assertIsNone(auto['glove_size'])                                              # no automatic value: 0 = as built
        self.assertEqual((auto['boot_tops']['value'], auto['boot_tops']['share_at_0'], auto['boot_tops']['from_slot']), (45, 0.5, 'lower_leg.r'))   # weight 0.9 / gain 2
        self.assertNotIn('glove_size', item['auto_amount']['dwarf_male'])
        # neither is part of the fit score or the race's largest automatic Amount
        self.assertEqual(item['fit_scores']['human_male'], {'score': round((300 * 0.3 + 200 * 0.1 + 200 * 0.2) / 700, 4),
                                                            'raw': round((300 * 0.3 + 200 * 0.1 + 200 * 0.2) / 700, 4), 'auto': 85})
        rows = self.rows()
        self.assertEqual((rows['lower_arm.r']['amount_glove_size'], rows['lower_leg.r']['amount_boot_tops']), (0, 45))
        self.assertNotIn('amount_glove_size', rows['lower_leg.r'])
        self.assertNotIn('amount_boot_tops', rows['lower_arm.r'])
        self.assertNotIn('amount_glove_size', rows['torso'])
        self.assertNotIn('amount_glove_size', self.rows('dwarf_male')['lower_arm.r'])
        # saved / reset like every Amount
        status, body = self.post_amount('glove_size', 70)
        self.assertEqual((status, body['amount']), (200, {'human_male': {'glove_size': 70}}))
        self.assertEqual(self.post_amount('boot_tops', 30)[0], 200)
        rows = self.rows()
        self.assertEqual((rows['lower_arm.l']['amount_glove_size'], rows['lower_leg.l']['amount_boot_tops']), (70, 30))
        status, body = self.post_amount('boot_tops', None)
        self.assertEqual((status, body['amount'], body['auto']['boot_tops']['value']), (200, {'human_male': {'glove_size': 70}}, 45))
        self.assertEqual(self.post_amount('glove_size', 10, race='dwarf_male')[0], 400)     # a race whose gloves have no target
        self.assertEqual(self.post_amount('glove_size', 101)[0], 400)

    def test_knee_size_exists_only_with_the_knee_cop_target(self):
        """Knee size (user 2026-12-05; DESIGN_PHASE3.md T): the amount group `knee_size` of a race whose body armour torso has the morph target
        `knee_cop` (build.json metrics.knee_cop.torso: a plate set with knee cops); no automatic value, saved / reset / frozen like Slim gloves."""
        cop = {'status': 'ok', 'scale': 1.4, 'moved': 120}
        self.control(inside=self.INSIDE, limb_morphs=self.MORPHS | {'human_male/body_armor': {'knee_cop': {'torso': cop}}})
        self.approve_and_build('a', ARMOUR)
        item = self.item()
        self.assertEqual(item['amount_groups'], {'human_male': ['body', 'gloves', 'boots', 'glove_size', 'boot_tops', 'knee_size'], 'dwarf_male': ['body', 'gloves', 'boots']})
        self.assertIsNone(item['auto_amount']['human_male']['knee_size'])                  # no automatic value: 0 = as built
        self.assertNotIn('knee_size', item['auto_amount']['dwarf_male'])
        self.assertEqual(item['fit_scores']['human_male']['auto'], 85)                     # not part of the fit score
        rows = self.rows()
        self.assertEqual(rows['torso']['amount_knee_size'], 0)
        self.assertNotIn('amount_knee_size', rows['lower_leg.r'])
        self.assertNotIn('amount_knee_size', self.rows('dwarf_male')['torso'])
        status, body = self.post_amount('knee_size', 60)
        self.assertEqual((status, body['amount']), (200, {'human_male': {'knee_size': 60}}))
        self.assertEqual(self.rows()['torso']['amount_knee_size'], 60)
        self.assertEqual(self.post_amount('knee_size', 10, race='dwarf_male')[0], 400)      # a race whose torso has no knee cops
        # Approve freezes it into ready.json with the other Amounts
        base = {r: {g: (self.item()['auto_amount'][r][g] or {}).get('value', 0) for g in ('body', 'gloves', 'boots')} for r in RACES}
        shown = base['human_male'] | {'glove_size': 0, 'boot_tops': 45, 'knee_size': 60}
        self.assertEqual(self.approve_aligned('a', amount={'human_male': base['human_male'] | {'glove_size': 0, 'boot_tops': 45}, 'dwarf_male': base['dwarf_male']})[0], 400)
        status, body = self.approve_aligned('a', amount={'human_male': shown, 'dwarf_male': base['dwarf_male']})
        self.assertEqual(status, 200, body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['amount']['knee_size'], 60)
        self.assertNotIn('knee_size', ready['races']['dwarf_male']['amount'])
        status, body = self.post_amount('knee_size', None)                                  # reset: back to 0, nothing saved
        self.assertEqual((status, body['amount']), (200, {}))
        self.assertEqual(self.rows()['torso']['amount_knee_size'], 0)

    def test_the_hand_fitted_gloves_need_the_target_themselves(self):
        morphs = {'human_male/right_gauntlet_boot': {'glove_size': {s: self.STATS for s in ('lower_arm.l', 'lower_arm.r')}}}
        self.control(inside=self.INSIDE, limb_morphs=morphs, hand_fit={'human_male/right_gauntlet_boot': HandFitTests.FIT})
        self.approve_and_build('a', ARMOUR)
        self.assertEqual(self.item()['amount_groups']['human_male'], ['body', 'gloves', 'boots'])   # Fit glove hands is on: the shown pair has none
        status, _ = self.post('/api/v2/hand_fit', {'id': 'set:a', 'race': 'human_male', 'on': False, 'rev': self.item()['rev']})
        self.assertEqual(status, 200)
        self.assertEqual(self.item()['amount_groups']['human_male'], ['body', 'gloves', 'boots', 'glove_size'])

    def test_approve_freezes_them_and_an_older_approval_is_not_changed_by_them(self):
        self.armour()
        # a map without the human's morph groups (an old client) is refused; the dwarf may not send them
        base = {'human_male': {'body': 85, 'gloves': 50, 'boots': 75}, 'dwarf_male': {'body': 0, 'gloves': 0, 'boots': 0}}
        self.assertEqual(self.approve_aligned('a', amount=base)[0], 400)
        shown = {'human_male': base['human_male'] | {'glove_size': 0, 'boot_tops': 45}, 'dwarf_male': base['dwarf_male']}
        self.assertEqual(self.approve_aligned('a', amount={'human_male': shown['human_male'], 'dwarf_male': base['dwarf_male'] | {'glove_size': 5}})[0], 400)
        status, body = self.approve_aligned('a', amount={'human_male': shown['human_male'] | {'glove_size': 40}, 'dwarf_male': base['dwarf_male']})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/a/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['amount'], {'body': 85, 'gloves': 50, 'boots': 75, 'glove_size': 40, 'boot_tops': 45})
        # the values are slider values; ready.json records each radial morph slider's gain (weight = value / 100 * gain, user 2026-12-06)
        self.assertEqual(ready['races']['human_male']['amount_gain'], {'glove_size': 1, 'boot_tops': 2})
        self.assertEqual(ready['races']['dwarf_male']['amount'], {'body': 0, 'gloves': 0, 'boots': 0})
        self.assertNotIn('amount_gain', ready['races']['dwarf_male'])
        data = json.loads((self.root / 'models/a/pipeline_v2.json').read_text())
        self.assertEqual(data['amount'], {'human_male': {'glove_size': 40}})                # the moved slider is saved; the automatic ones stay auto
        card = lambda: next(c for c in self.get('/api/v2/state')[1]['tabs']['completed'] if c['name'] == 'a')    # noqa: E731
        self.assertNotIn('amount changed since approval', [b['text'] for b in card()['badges']])
        self.assertEqual(self.post_amount('glove_size', 55)[0], 200)
        self.assertIn('amount changed since approval', [b['text'] for b in card()['badges']])
        # an approval from before the sliders (no values for them): the automatic Boot tops value is not a change, a saved one is
        def older(d):
            d['amount'] = {}
            d['aligned_approval']['amount'] = {'human_male': {'body': 85, 'limbs': 50}, 'dwarf_male': {'body': 0, 'limbs': 0}}
        self.write_decisions(older)
        dec = self.item()['decisions']
        groups = {'human_male': ('body', 'gloves', 'glove_size', 'boot_tops')}
        auto = {'human_male': {'body': {'value': 85}, 'gloves': {'value': 50}, 'glove_size': None, 'boot_tops': {'value': 45}}}
        self.assertFalse(catalog._amount_changed(dec, 'armour', ['human_male'], auto, groups))
        dec['amount'] = {'human_male': {'boot_tops': 20}}
        self.assertTrue(catalog._amount_changed(dec, 'armour', ['human_male'], auto, groups))

    def test_an_outfits_own_knee_shoes_have_boot_tops(self):
        shoe = {s: inside_metric(0.2) for s in ('outfit', 'outfit_above_ankle', 'outfit_above_knee', 'foot.l', 'foot.r', 'lower_leg.l', 'lower_leg.r')}
        tops = {'boot_top': {s: self.STATS | {'inside': inside_metric(0.5, area=40.0)} for s in ('lower_leg.l', 'lower_leg.r')}}
        self.control(inside={'human_male/outfit': shoe, 'dwarf_male/outfit': shoe}, limb_morphs={'human_male/outfit': tops})
        self.approve_and_build('o')
        item = super().item('o')
        join = item['shoes']['human_male']['choice']['join']
        post = lambda **b: self.post('/api/v2/shoes', {'id': 'set:o', 'race': 'human_male', 'rev': super(LimbAmountTests, self).item('o')['rev']} | b)   # noqa: E731
        if join != 'knee' or item['shoes']['human_male']['choice']['source'] != 'own':
            self.assertEqual(post(join='knee', source='own')[0], 200)
        item = super().item('o')
        self.assertEqual(item['amount_groups'], {'human_male': ['outfit', 'shoes', 'boot_tops'], 'dwarf_male': ['outfit', 'shoes']})
        self.assertEqual(item['auto_amount']['human_male']['boot_tops']['value'], 45)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'o'}
        self.assertEqual(rows['lower_leg.r']['amount_boot_tops'], 45)
        self.assertNotIn('amount_boot_tops', rows['foot.r'])
        # the ankle join and barefoot have no boot top: no slider
        self.assertEqual(post(join='ankle', source='own')[0], 200)
        self.assertEqual(super().item('o')['amount_groups']['human_male'], ['outfit', 'shoes'])
        self.assertEqual(post(join='knee', source='bare')[0], 200)
        self.assertEqual(super().item('o')['amount_groups']['human_male'], ['outfit', 'shoes'])

    def test_boot_top_fit_is_no_auto_with_gain_2_on_boots_and_knee_shoes(self):
        """Boot top fit (user 2026-12-19): localized above-knee clearance morph, NO_AUTO (0 = as built), gain 2 (50 = cleared, 100 = 2x)."""
        shoe = {s: inside_metric(0.2) for s in ('outfit', 'outfit_above_ankle', 'outfit_above_knee', 'foot.l', 'foot.r', 'lower_leg.l', 'lower_leg.r')}
        btf = {'boot_top_fit': {s: self.STATS for s in ('lower_leg.l', 'lower_leg.r')}}
        self.control(inside={'human_male/outfit': shoe, 'dwarf_male/outfit': shoe}, limb_morphs={'human_male/outfit': btf})
        self.approve_and_build('o')
        item = super().item('o')
        post = lambda **b: self.post('/api/v2/shoes', {'id': 'set:o', 'race': 'human_male', 'rev': super(LimbAmountTests, self).item('o')['rev']} | b)   # noqa: E731
        if item['shoes']['human_male']['choice']['join'] != 'knee' or item['shoes']['human_male']['choice']['source'] != 'own':
            self.assertEqual(post(join='knee', source='own')[0], 200)
        item = super().item('o')
        self.assertEqual(item['amount_groups'], {'human_male': ['outfit', 'shoes', 'boot_top_fit'], 'dwarf_male': ['outfit', 'shoes']})
        self.assertIsNone(item['auto_amount']['human_male']['boot_top_fit'])
        self.assertNotIn('boot_top_fit', item['auto_amount']['dwarf_male'])
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'o'}
        self.assertEqual(rows['lower_leg.r']['amount_boot_top_fit'], 0)
        self.assertNotIn('amount_boot_top_fit', rows['foot.r'])
        status, body = self.post('/api/v2/amount', {'id': 'set:o', 'race': 'human_male', 'group': 'boot_top_fit', 'value': 50, 'rev': super().item('o')['rev']})
        self.assertEqual((status, body['amount']), (200, {'human_male': {'boot_top_fit': 50}}))
        rows2 = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 'o'}
        self.assertEqual(rows2['lower_leg.r']['amount_boot_top_fit'], 50)
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:o', 'race': 'dwarf_male', 'group': 'boot_top_fit', 'value': 20, 'rev': super().item('o')['rev']})[0], 400)


def _amount_groups_arg(info, race, values):
    """actions._amount_arg of one race with the groups catalog.amount_groups gives it."""
    return actions._amount_arg({race: values}, info['kind'], [race], {race: catalog.amount_groups(info, race)})[race]


class HandsTests(Phase3Case):
    """The per-race Hands box of an outfit set in Aligned (user 2026-12-03; DESIGN_PHASE3.md section M): an outfit build with the hand joins
    (`metrics.hands.active`) ends its outfit layers at the elbows; the shown arm ends are the game ones (bare hand.r/.l with the own forearms at
    the wrist, bare lower_arm.r/.l at the elbow) or the outfit's own (forearm_gen / hand_gen). Saved like the Shoes choice (pipeline_v2.json
    `hands`, POST /api/v2/hands), frozen by the Aligned approval (`aligned_approval.hands`, ready.json `races.<race>.hands`)."""
    HANDS = {'active': True, 'join': 'wrist', 'reason': 'garment on the forearms (fake)'}

    def outfit(self, name='s', human=None, dwarf=False):
        hands = {'human_male/outfit': human or self.HANDS}
        if dwarf:
            hands['dwarf_male/outfit'] = dwarf
        self.control(hands=hands)
        orch, _ = self.approve_and_build(name)
        item = self.item(name)
        self.assertEqual(item['stage'], 'aligned', {k: (v['status'], v['error']) for k, v in item['builds'].items()})
        return orch

    def hands_post(self, name='s', **body):
        return self.post('/api/v2/hands', {'id': f'set:{name}', 'race': 'human_male', 'join': 'elbow', 'game': True, 'rev': self.item(name)['rev']} | body)

    def test_a_build_with_the_hand_joins_offers_the_box(self):
        self.outfit()
        item = self.item()
        self.assertEqual(sorted(item['builds']['human_male/outfit']['slots']), sorted(OUTFIT_SLOTS + SHOE_SLOTS + ARM_END_SLOTS))
        self.assertEqual(sorted(item['builds']['dwarf_male/outfit']['slots']), sorted(OUTFIT_SLOTS + SHOE_SLOTS))     # a build without the metric
        self.assertEqual(sorted(item['bare']['human_male']), sorted(BARE3_SLOTS))
        human = item['hands']['human_male']
        self.assertNotIn('dwarf_male', item['hands'])                                                    # no hand joins: its own hands as before
        self.assertEqual((human['auto'], human['saved'], human['choice'], human['frozen'], human['bare_hands']),
                         ({'join': 'wrist', 'game': True, 'reason': 'garment on the forearms (fake)'}, None, {'join': 'wrist', 'game': True}, None, True))
        self.assertEqual(human['own'], {s: True for s in ARM_END_SLOTS})
        self.assertEqual(human['pieces'], [['forearm_gen.r', 'own'], ['hand.r', 'bare'], ['forearm_gen.l', 'own'], ['hand.l', 'bare']])
        # GET /api/v2/layers: the outfit rows carry the shown choice and its pieces; the arm ends move with the outfit's Amount
        self.assertEqual(self.post('/api/v2/amount', {'id': 'set:s', 'race': 'human_male', 'group': 'outfit', 'value': 60, 'rev': item['rev']})[0], 200)
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's'}
        self.assertEqual({rows[s]['amount'] for s in ARM_END_SLOTS + OUTFIT_SLOTS}, {60})
        self.assertEqual(rows['outfit']['hands'], {'join': 'wrist', 'game': True, 'pieces': human['pieces']})
        self.assertEqual(catalog.slot_group('outfit', 'forearm_gen.r'), 'outfit')
        # the pieces of every choice (the client's aligned.js handPieces is the same rule)
        own, bare = set(ARM_END_SLOTS), set(BARE3_SLOTS)
        self.assertEqual(catalog.hand_pieces({'join': 'elbow', 'game': True}, own, bare), [['lower_arm.r', 'bare'], ['lower_arm.l', 'bare']])
        self.assertEqual(catalog.hand_pieces({'join': 'elbow', 'game': False}, own, bare),
                         [['forearm_gen.r', 'own'], ['hand_gen.r', 'own'], ['forearm_gen.l', 'own'], ['hand_gen.l', 'own']])
        self.assertEqual(catalog.hand_pieces({'join': 'wrist', 'game': True}, {'forearm_gen.l'}, set(BARE_SLOTS)),          # a long right sleeve, old bare
                         [['forearm_gen.l', 'own']])
        self.assertEqual(catalog.hand_pieces({'join': 'wrist', 'game': False}, {'hand_gen.r'}, bare), [['hand_gen.r', 'own'], ['hand.l', 'bare']])

    def test_the_auto_amount_measures_the_shown_own_arm_ends(self):
        curves = {'outfit': inside_metric(0.5), 'outfit_above_ankle': inside_metric(0.2), 'outfit_above_knee': inside_metric(0.2),
                  'foot.l': inside_metric(0.1), 'foot.r': inside_metric(0.1), 'lower_leg.l': inside_metric(0.1), 'lower_leg.r': inside_metric(0.1),
                  'forearm_gen.l': inside_metric(0.1), 'forearm_gen.r': inside_metric(0.1), 'hand_gen.l': inside_metric(0.6), 'hand_gen.r': inside_metric(0.6)}
        self.control(hands={'human_male/outfit': self.HANDS}, inside={'human_male/outfit': curves})
        self.approve_and_build()
        info = catalog.derive_one(self.root, 's')
        self.assertEqual(catalog.shown_amount_slots(info, 'human_male')['outfit'][1], ['outfit_above_ankle', 'forearm_gen.r', 'forearm_gen.l'])
        before = self.item()['auto_amount']['human_male']['outfit']['value']
        self.assertEqual(self.hands_post(join='auto', game=False)[0], 200)                                     # own hands: hand_gen is measured too
        info = catalog.derive_one(self.root, 's')
        self.assertEqual(catalog.shown_amount_slots(info, 'human_male')['outfit'][1],
                         ['outfit_above_ankle', 'forearm_gen.r', 'hand_gen.r', 'forearm_gen.l', 'hand_gen.l'])
        after = self.item()['auto_amount']['human_male']['outfit']
        self.assertIn(after['from_slot'], ('hand_gen.r', 'hand_gen.l'))
        self.assertGreater(after['value'], before)

    def test_the_choice_is_saved_like_the_shoes(self):
        self.outfit()
        rev = self.item()['rev']
        status, body = self.hands_post()
        self.assertEqual((status, body['rev'], body['hands'], body['stage']), (200, rev + 1, {'human_male': {'join': 'elbow', 'game': True}}, 'aligned'))
        self.assertEqual((body['state']['saved'], body['state']['choice'], body['state']['pieces']),
                         ({'join': 'elbow', 'game': True}, {'join': 'elbow', 'game': True}, [['lower_arm.r', 'bare'], ['lower_arm.l', 'bare']]))
        self.assertEqual(self.hands_post()[1]['rev'], rev + 1)                                         # the same value: nothing written
        self.assertEqual(self.hands_post(rev=0)[0], 409)
        status, body = self.hands_post(join='auto', game=False)                                        # Auto join, own hands
        self.assertEqual((status, body['state']['choice']), (200, {'join': 'wrist', 'game': False}))
        for bad in ({'join': 'shoulder'}, {'game': 'yes'}, {'game': None}, {'race': 'dwarf_male'}, {'race': 7}, {'race': 'elf_male'}):
            self.assertEqual(self.hands_post(**bad)[0], 400, bad)
        self.assertEqual(self.post('/api/v2/hands', {'id': 'set:s', 'race': 'human_male', 'join': 'elbow', 'game': True})[0], 400)       # rev required
        self.assertEqual(self.post('/api/v2/hands', {'id': 'set:nope', 'race': 'human_male', 'join': 'elbow', 'game': True, 'rev': 1})[0], 404)
        self.assertEqual(self.post('/api/v2/hands', {'id': 'set:s', 'race': 'human_male', 'join': 'elbow', 'game': True, 'rev': 1}, token=False)[0], 403)
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual((data['hands'], data['history'][-1]['action']), ({'human_male': {'join': 'auto', 'game': False}}, 'hands'))
        status, body = self.hands_post(join=None)                                                     # back to the default
        self.assertEqual((status, body['hands'], body['state']['saved'], body['state']['choice']), (200, {}, None, {'join': 'wrist', 'game': True}))
        # an armour set has no hands choice; neither has an outfit before its 3D approval
        self.full_set('a', 'j1', ARMOUR)
        self.assertEqual(self.approve('a', 0)[0], 200)
        self.assertEqual(self.hands_post('a')[0], 400)
        self.full_set('u', 'j1', ('outfit',))
        self.assertEqual(self.hands_post('u')[0], 400)

    def test_the_hands_are_sent_with_approve_and_written_to_ready_json(self):
        self.outfit(human={'active': True, 'join': 'elbow', 'reason': 'bare forearms (fake)', 'built': ['forearm_gen.l', 'hand_gen.l', 'hand_gen.r']})
        self.assertEqual(self.hands_post(join='wrist', game=False)[0], 200)
        args, rev = self.aligned_args()
        shown = {'human_male': {'join': 'wrist', 'game': False}}
        for bad in ({'human_male': {'join': 'elbow', 'game': True}}, {}, shown | {'dwarf_male': {'join': 'wrist', 'game': True}}):
            self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'hands': bad})[1].get('code'), 'changed', bad)
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'hands': {'human_male': {'join': 'auto', 'game': False}}})[0], 400)
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'hands': shown})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['hands'], {'join': 'wrist', 'game': False,          # (no right forearm of its own: a long sleeve)
                                                                  'pieces': [['hand_gen.r', 'own'], ['forearm_gen.l', 'own'], ['hand_gen.l', 'own']]})
        self.assertNotIn('hands', ready['races']['dwarf_male'])
        self.assertTrue(all(s in ready['races']['human_male']['units']['outfit']['slots'] for s in ('hand_gen.r', 'forearm_gen.l', 'hand_gen.l')))
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['hands'], shown)
        # Completed: a later change is flagged until it is approved again; no args.hands = the shown choice
        self.assertEqual(self.hands_post(join='elbow', game=True)[0], 200)
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertIn('hands changed since approval', [b['text'] for b in card['badges']])
        self.assertEqual(self.item()['hands']['human_male']['frozen'], shown['human_male'])
        status, body = self.approve_aligned()
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['hands']['pieces'], [['lower_arm.r', 'bare'], ['lower_arm.l', 'bare']])
        self.assertTrue(all((self.root / ready['bare']['human_male'] / f'{s}.glb').is_file() for s in ('lower_arm.l', 'lower_arm.r')))
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertNotIn('hands changed since approval', [b['text'] for b in card['badges']])

    def test_arm_ends_from_the_right_or_the_left(self):
        """Arm ends from (user 2026-12-10): a build with the reflections of the arm ends offers Own / Right / Left; the choice is saved with the
        hands choice as `from` (Own = no key), changes the own pieces of the OTHER side to that arm's reflections, and is frozen by Approve."""
        own, bare = set(ARM_END_SLOTS + ARM_MIRROR_SLOTS), set(BARE3_SLOTS)
        pieces = catalog.hand_pieces
        self.assertEqual(pieces({'join': 'wrist', 'game': True}, own, bare), [['forearm_gen.r', 'own'], ['hand.r', 'bare'], ['forearm_gen.l', 'own'], ['hand.l', 'bare']])
        self.assertEqual(pieces({'join': 'wrist', 'game': True, 'from': 'right'}, own, bare),
                         [['forearm_gen.r', 'own'], ['hand.r', 'bare'], ['forearm_gen_fromr.l', 'own'], ['hand.l', 'bare']])
        self.assertEqual(pieces({'join': 'wrist', 'game': True, 'from': 'left'}, own, bare),
                         [['forearm_gen_froml.r', 'own'], ['hand.r', 'bare'], ['forearm_gen.l', 'own'], ['hand.l', 'bare']])
        self.assertEqual(pieces({'join': 'wrist', 'game': False, 'from': 'right'}, own, bare),
                         [['forearm_gen.r', 'own'], ['hand_gen.r', 'own'], ['forearm_gen_fromr.l', 'own'], ['hand_gen_fromr.l', 'own']])
        self.assertEqual(pieces({'join': 'elbow', 'game': False, 'from': 'left'}, own, bare),
                         [['forearm_gen_froml.r', 'own'], ['hand_gen_froml.r', 'own'], ['forearm_gen.l', 'own'], ['hand_gen.l', 'own']])
        self.assertEqual(pieces({'join': 'elbow', 'game': True, 'from': 'right'}, own, bare), [['lower_arm.r', 'bare'], ['lower_arm.l', 'bare']])   # the game forearms: no own arm ends
        # the right forearm has nothing of its own, so neither has its reflection: the left arm shows no forearm piece (never its own beside a mirrored hand)
        self.assertEqual(pieces({'join': 'wrist', 'game': False, 'from': 'right'}, own - {'forearm_gen.r', 'forearm_gen_fromr.l'}, bare),
                         [['hand_gen.r', 'own'], ['hand_gen_fromr.l', 'own']])
        self.assertIsNone(decisions.hand_choice_problem({'join': 'auto', 'game': True, 'from': 'left'}))
        for bad in ({'join': 'wrist', 'game': True, 'from': 'own'}, {'join': 'wrist', 'game': True, 'from': 'both'}, {'join': 'wrist', 'game': True, 'side': 'left'}):
            self.assertIsNotNone(decisions.hand_choice_problem(bad), bad)
        # a build with the right arm's reflections only
        self.outfit(human=self.HANDS | {'mirrored': ['forearm_gen_fromr.l', 'hand_gen_fromr.l']})
        human = self.item()['hands']['human_male']
        self.assertEqual((human['from_sides'], human['choice']), ({'right': True, 'left': False}, {'join': 'wrist', 'game': True}))
        self.assertEqual(human['own'], {s: True for s in ARM_END_SLOTS + ['forearm_gen_fromr.l', 'hand_gen_fromr.l']})
        rev = self.item()['rev']
        self.assertEqual(self.hands_post(join='wrist', **{'from': 'left'})[0], 400)                      # no reflections of the left arm in this build
        self.assertEqual(self.hands_post(join='wrist', **{'from': 'nowhere'})[0], 400)
        self.assertEqual(self.item()['rev'], rev)
        status, body = self.hands_post(join='auto', **{'from': 'right'})
        self.assertEqual((status, body['hands']), (200, {'human_male': {'join': 'auto', 'game': True, 'from': 'right'}}))
        self.assertEqual((body['state']['choice'], body['state']['pieces']),
                         ({'join': 'wrist', 'game': True, 'from': 'right'}, [['forearm_gen.r', 'own'], ['hand.r', 'bare'], ['forearm_gen_fromr.l', 'own'], ['hand.l', 'bare']]))
        rows = {r['slot']: r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's'}
        self.assertEqual(rows['outfit']['hands']['pieces'], body['state']['pieces'])                     # Mix composes the same pieces
        self.assertIn('forearm_gen_fromr.l', rows)
        self.assertEqual(self.hands_post(join='auto', **{'from': 'own'})[1]['hands'], {'human_male': {'join': 'auto', 'game': True}})   # Own = no key
        self.assertEqual(self.hands_post(join='wrist', game=False, **{'from': 'right'})[0], 200)
        args, rev = self.aligned_args()
        shown = {'human_male': {'join': 'wrist', 'game': False, 'from': 'right'}}
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'hands': {'human_male': {'join': 'wrist', 'game': False}}})[1].get('code'), 'changed')
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'hands': shown})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual(ready['races']['human_male']['hands'], {'join': 'wrist', 'game': False, 'from': 'right', 'pieces': [
            ['forearm_gen.r', 'own'], ['hand_gen.r', 'own'], ['forearm_gen_fromr.l', 'own'], ['hand_gen_fromr.l', 'own']]})
        self.assertTrue(all(s in ready['races']['human_male']['units']['outfit']['slots'] for s in ('forearm_gen_fromr.l', 'hand_gen_fromr.l')))
        self.assertEqual(json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['aligned_approval']['hands'], shown)
        self.assertEqual(self.hands_post(join='wrist', game=False)[0], 200)                              # back to Own: a change since the approval
        self.assertIn('hands changed since approval', [b['text'] for b in self.get('/api/v2/state')[1]['tabs']['completed'][0]['badges']])

    def test_game_hands_at_the_wrist_need_the_bare_hand_layers(self):
        self.outfit()
        self.build_bare('human_male', 'dwarf_male', suffix='-r1')                               # a bare build from before the hand joins (contract 2)
        state = self.item()['hands']['human_male']
        self.assertEqual((state['bare_hands'], state['pieces']),
                         (False, [['forearm_gen.r', 'own'], ['hand_gen.r', 'own'], ['forearm_gen.l', 'own'], ['hand_gen.l', 'own']]))
        status, body = self.approve_aligned()
        self.assertEqual((status, body.get('code')), (409, 'changed'), body)
        self.assertIn('bare hand layers', body['error'])
        self.assertEqual(self.hands_post(join='elbow', game=True)[0], 200)                     # the elbow uses the bare lower arms: fine
        status, body = self.approve_aligned()
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)

    def test_the_decisions_file_validates_hands(self):
        good = {'schema': 1, 'hands': {'human_male': {'join': 'auto', 'game': True}}}
        self.assertIsNone(decisions.validate(good))
        for bad in ({'hands': []}, {'hands': {'human_male': {'join': 'auto'}}}, {'hands': {'human_male': {'join': 'hip', 'game': True}}},
                    {'hands': {'human_male': {'join': 'wrist', 'game': 1}}},
                    {'aligned_approval': {'units': {}, 'hands': {'human_male': {'join': 'auto', 'game': True}}}}):
            self.assertIsNotNone(decisions.validate({'schema': 1} | bad), bad)
        self.assertEqual(decisions.defaults('s')['hands'], {})


class HandAlignTests(Phase3Case):
    """"Align arms by hand" (user 2026-12-10): a per-race checkbox of an unmirrored outfit unit, default off (pipeline_v2.json `hand_align`,
    POST /api/v2/hand_align). The first tick queues the unit's HAND-ALIGNED VARIANT layer build (build.py --arm-align hand: its own task key,
    fingerprint and pointer `current_<lod>__hand.json` beside the normal build, which is never replaced); the normal build is shown until
    the variant is published, then every layer of the unit comes from the variant; unticking shows the normal build again and builds nothing.
    The variant is rebuilt / reported stale only while the choice is on; Approve freezes the choice and the exact build shown."""
    HANDS = {'active': True, 'join': 'wrist', 'reason': 'garment on the forearms (fake)'}
    KEY = 'human_male/outfit'

    def outfit(self, name='s'):
        self.control(hands={self.KEY: self.HANDS})
        orch, _ = self.approve_and_build(name)
        self.assertEqual(self.item(name)['stage'], 'aligned')
        return orch

    def align_post(self, name='s', **body):
        return self.post('/api/v2/hand_align', {'id': f'set:{name}', 'race': 'human_male', 'on': True, 'rev': self.item(name)['rev']} | body)

    def layer_tasks(self, variant=True):
        return [t for t in taskqueue.for_root(self.root).tasks(limit=1000) if t['lane'] == 'layers' and (builds.task_variant(t) == builds.HAND) is variant]

    def test_fingerprint_key_and_pointer_are_separate(self):
        self.outfit()
        module = self.root / 'models/s/j1/human_male/outfit'
        plain, hand = builds.fingerprint_module(module, '0p2'), builds.fingerprint_module(module, '0p2', builds.HAND)
        self.assertNotEqual(plain, hand)
        self.assertEqual(hand, builds.lb().fingerprint_module(builds.build_source(module, '0p2'), '0p2', arm_align='hand'))
        self.assertEqual((builds.pointer_name('0p2'), builds.pointer_name('0p2', builds.HAND)), ('current_0p2.json', 'current_0p2__hand.json'))
        self.assertNotEqual(builds.layer_key('s', self.KEY, '0p2', 'j1', 'ab' * 32), builds.layer_key('s', self.KEY, '0p2', 'j1', 'ab' * 32, variant=builds.HAND))
        self.assertEqual((builds.stale_key('s', self.KEY), builds.stale_key('s', self.KEY, builds.HAND)), ('s/human_male/outfit', 's/human_male/outfit#hand'))
        self.assertIsNone(builds.pointer_at(module, '0p2', variant=builds.HAND))               # nothing built: the normal pointer is not read for it
        self.assertIsNotNone(builds.pointer_at(module, '0p2'))
        self.assertTrue(builds.variant_possible('outfit'))
        self.assertFalse(builds.variant_possible('right_gauntlet_boot'))

    def test_off_by_default_and_the_first_tick_queues_the_variant_build(self):
        orch = self.outfit()
        item = self.item()
        state = item['hand_align']['human_male']
        self.assertEqual((state['on'], state['shown'], state['status'], state['frozen']), (False, False, None, None))
        self.assertEqual(self.layer_tasks(), [])                                               # off: no variant task, no variant build
        normal = item['builds'][self.KEY]['build_id']
        self.assertFalse((self.root / 'models/s/j1/human_male/outfit/layers/current_0p2__hand.json').exists())
        rev = item['rev']
        # refused: a bad value, a race without the unit, a stale rev (nothing written, nothing queued)
        self.assertEqual(self.align_post(on='yes')[0], 400)
        self.assertEqual(self.align_post(race='elf_male')[0], 400)
        self.assertEqual(self.align_post(rev=rev + 5)[0], 409)
        self.assertEqual((self.item()['rev'], self.layer_tasks()), (rev, []))
        # the first tick: saved, and the variant build is queued AT ONCE in the normal layer queue
        status, body = self.align_post()
        self.assertEqual((status, body['hand_align'], body['build'], body['rev']), (200, {'human_male': True}, 'queued', rev + 1), body)
        tasks = self.layer_tasks()
        self.assertEqual([(t['state'], t['unit'], t['args']['arm_align'], t['args']['lod']) for t in tasks], [('queued', self.KEY, 'hand', '0p2')])
        self.assertIn('0p2__hand', tasks[0]['key'])
        self.assertEqual(json.loads((self.root / 'models/s/pipeline_v2.json').read_text())['hand_align'], {'human_male': True})
        argv = orchestrator.Orchestrator.default_argv(types.SimpleNamespace(root=self.root), tasks[0])
        self.assertEqual(argv[argv.index('--arm-align') + 1], 'hand')
        # meanwhile: the NORMAL build is shown, the set stays in Aligned, the state says the variant is on its way
        item = self.item()
        state = item['hand_align']['human_male']
        self.assertEqual((item['stage'], item['builds'][self.KEY]['build_id'], item['builds'][self.KEY].get('variant')), ('aligned', normal, None))
        self.assertEqual((state['on'], state['shown'], state['status'], state['normal_build_id']), (True, False, 'queued', normal))
        self.assertEqual(self.align_post()[1]['build'], 'waiting')                             # the same value again: nothing new
        self.assertEqual((self.item()['rev'], len(self.layer_tasks())), (rev + 1, 1))
        # Approve waits for the build that is shown to be the one the box asks for
        args, arev = self.aligned_args()
        status, body = self.act('set:s', 'approve', rev=arev, args=args | {'hand_align': {'human_male': True}})
        self.assertEqual((status, body.get('code')), (409, 'changed'), body)
        self.assertEqual(self.item()['stage'], 'aligned')
        # built: its own pointer beside the normal one; every layer of the unit now comes from the variant build
        self.drive(orch, self.settled)
        layers = self.root / 'models/s/j1/human_male/outfit/layers'
        self.assertEqual(json.loads((layers / 'current_0p2.json').read_text())['build_id'], normal)
        hand_id = json.loads((layers / 'current_0p2__hand.json').read_text())['build_id']
        self.assertTrue(hand_id.startswith('0p2__hand-'), hand_id)
        item = self.item()
        rec, state = item['builds'][self.KEY], item['hand_align']['human_male']
        self.assertEqual((rec['build_id'], rec['variant'], rec['status']), (hand_id, 'hand', 'published'))
        self.assertTrue(all(url.split('/')[-2] == hand_id for url in rec['slots'].values()), rec['slots'])
        self.assertEqual((state['shown'], state['status'], state['build_id'], state['arm_fit']['r']['mode']), (True, 'published', hand_id, 'hand'))
        self.assertEqual(sorted(rec['slots']), sorted(OUTFIT_SLOTS + SHOE_SLOTS + ARM_END_SLOTS))   # the Hands box works on it like on the normal build
        self.assertEqual(item['hands']['human_male']['choice'], {'join': 'wrist', 'game': True})
        rows = [r for r in self.get('/api/v2/layers?race=human_male')[1]['layers'] if r['set'] == 's']
        self.assertEqual({r['build_id'] for r in rows}, {hand_id})                             # Mix follows
        self.assertEqual(item['builds']['dwarf_male/outfit'].get('variant'), None)             # the other race is untouched
        # unticked: the normal build at once, nothing built; ticked again: the variant at once, nothing built
        runs = self.runs('human_male/outfit#hand', self.root / 'models/s/j1/human_male/outfit')
        status, body = self.align_post(on=False)
        self.assertEqual((status, body['hand_align'], body['build']), (200, {}, None), body)
        self.assertEqual(self.item()['builds'][self.KEY]['build_id'], normal)
        self.assertTrue((layers / 'current_0p2__hand.json').is_file())                         # the variant build is kept
        status, body = self.align_post(on=True)
        self.assertEqual((status, body['build']), (200, 'current'), body)
        self.assertEqual(self.item()['builds'][self.KEY]['build_id'], hand_id)
        self.assertTrue(self.settled())
        self.assertEqual(self.runs('human_male/outfit#hand', self.root / 'models/s/j1/human_male/outfit'), runs)

    def test_refused_where_there_is_no_such_choice(self):
        self.full_set('a', 'j1', ARMOUR)
        self.assertEqual(self.approve('a', 0)[0], 200)
        status, body = self.align_post('a')
        self.assertEqual(status, 400, body)
        self.assertIn('outfit', body['error'])
        self.assertEqual(self.item('a')['hand_align'], {})
        self.sets_ready('n')                                                                   # not approved in 3D yet
        self.assertEqual(self.align_post('n')[0], 400)
        self.assertEqual(self.layer_tasks(), [])

    def test_an_unticked_box_withdraws_a_queued_variant_build(self):
        orch = self.outfit()
        self.assertEqual(self.align_post()[1]['build'], 'queued')
        self.assertEqual(self.align_post(on=False)[0], 200)
        orch.reconcile()
        self.assertEqual([t['state'] for t in self.layer_tasks()], ['cancelled'])
        self.assertEqual(self.item()['hand_align']['human_male']['status'], None)
        self.assertEqual(self.align_post()[1]['build'], 'queued')                              # ticked again: queued again
        self.assertEqual([t['state'] for t in self.layer_tasks()], ['queued'])

    def test_stale_and_rebuild_only_while_the_choice_is_on(self):
        orch = self.outfit()
        self.assertEqual(self.align_post()[0], 200)
        self.drive(orch, self.settled)
        module = self.root / 'models/s/j1/human_male/outfit'
        ptr = module / 'layers' / 'current_0p2__hand.json'
        record = json.loads(ptr.read_text())
        # an out-of-date variant pointer (older layer code): reported under its own key while the choice is on ...
        old_id = '0p2__hand-0ld0ld0ld0ld'
        (module / 'layers' / record['build_id']).rename(module / 'layers' / old_id)
        old = json.loads(json.dumps(record | {'fingerprint': '0ld0ld0ld0ld'}).replace(record['build_id'], old_id))
        ptr.write_text(json.dumps(old))
        (module / 'layers' / old_id / 'build.json').write_text(json.dumps(old))
        catalog.invalidate()
        data = orchestrator.scan_stale(self.root)
        self.assertEqual(sorted(data['units']), ['s/human_male/outfit#hand'])
        item = self.item()
        self.assertEqual((item['builds'][self.KEY]['status'], item['hand_align']['human_male']['status']), ('stale', 'stale'))
        # ... and never for a race whose choice is off: no stale report, no rebuild, the normal build is simply shown
        self.assertEqual(self.align_post(on=False)[0], 200)
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        item = self.item()
        self.assertEqual((item['builds'][self.KEY]['status'], item['builds'][self.KEY].get('variant')), ('published', None))
        self.assertNotIn('stale', ' '.join(b['text'] for b in item['card']['badges']))
        self.assertEqual(self.post('/api/v2/queue', {'op': 'rebuild_stale'})[1]['queued'], 0)
        self.assertEqual(self.act('set:s', 'rebuild', rev=item['rev'], args={})[1]['queued'], 0)   # Rebuild: the normal builds are current, the variant is not its business
        self.assertEqual([t['state'] for t in self.layer_tasks()], ['done'])                   # (the variant's old task: nothing new)
        # on again: the stale variant is shown as stale and Rebuild stale rebuilds exactly it
        status, body = self.align_post(on=True)
        self.assertEqual((status, body['build']), (200, 'queued'), body)                       # (out of date: built again at once)
        self.drive(orch, self.settled)
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        item = self.item()
        self.assertEqual((item['builds'][self.KEY]['variant'], item['builds'][self.KEY]['status']), ('hand', 'published'))
        self.assertEqual(item['builds'][self.KEY]['build_id'], record['build_id'])

    def test_a_missing_variant_is_never_stale_or_built_for_an_off_race(self):
        orch = self.outfit()
        self.assertEqual(orchestrator.scan_stale(self.root)['units'], {})
        self.assertEqual(orch.reconcile()['queued'], {})
        self.assertFalse(orch._needs_work(catalog.derive_one(self.root, 's')))
        self.assertEqual(self.layer_tasks(), [])
        # on with a lost queue row (the variant is wanted and not there): the reconcile step queues it again
        self.assertEqual(self.align_post()[0], 200)
        import sqlite3
        db = sqlite3.connect(str(taskqueue.for_root(self.root).path), timeout=20, isolation_level=None)
        db.execute('DELETE FROM tasks WHERE id = ?', (self.layer_tasks()[0]['id'],))
        db.close()
        catalog.invalidate()
        self.assertTrue(orch._needs_work(catalog.derive_one(self.root, 's')))
        orch.reconcile()
        self.assertEqual([t['state'] for t in self.layer_tasks()], ['queued'])

    def test_approve_freezes_the_variant_build_into_ready_json(self):
        orch = self.outfit()
        self.assertEqual(self.align_post()[0], 200)
        self.drive(orch, self.settled)
        item = self.item()
        hand_id = item['builds'][self.KEY]['build_id']
        normal = item['hand_align']['human_male']['normal_build_id']
        args, rev = self.aligned_args()
        self.assertEqual(args['builds'][self.KEY], hand_id)
        shown = {'human_male': True, 'dwarf_male': False}
        self.assertEqual(sorted(item['hand_align']), sorted(shown))
        for bad in ({'human_male': False, 'dwarf_male': False}, {'human_male': True}):
            self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'hand_align': bad})[1].get('code'), 'changed', bad)
        self.assertEqual(self.act('set:s', 'approve', rev=rev, args=args | {'hand_align': {'human_male': 'yes', 'dwarf_male': False}})[0], 400)
        status, body = self.act('set:s', 'approve', rev=rev, args=args | {'hand_align': shown})
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        human = ready['races']['human_male']
        unit = human['units']['outfit']
        self.assertEqual((human['hand_align'], unit['build_id'], unit['arm_align']), (True, hand_id, 'hand'))
        self.assertTrue(all(f'/{hand_id}/' in f'/{entry["glb"]}' for entry in unit['slots'].values()), unit['slots'])
        for entry in unit['slots'].values():                                                   # the variant's own files, with their hashes
            self.assertEqual(hashlib.sha256((self.root / entry['glb']).read_bytes()).hexdigest(), entry['sha256'])
        self.assertEqual(ready['races']['dwarf_male']['hand_align'], False)
        self.assertNotIn('arm_align', ready['races']['dwarf_male']['units']['outfit'])
        data = json.loads((self.root / 'models/s/pipeline_v2.json').read_text())
        self.assertEqual(data['aligned_approval']['hand_align'], shown)
        self.assertEqual(self.item()['hand_align']['human_male']['frozen'], True)
        # Completed keeps certifying the frozen build; a later change of the box is flagged until it is approved again
        self.assertEqual(self.align_post(on=False)[0], 200)
        item = self.item()
        self.assertEqual((item['stage'], item['builds'][self.KEY]['build_id']), ('completed', normal))
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertIn('arm alignment changed since approval', [b['text'] for b in card['badges']])
        status, body = self.approve_aligned()                                                  # (no args.hand_align: the shown values)
        self.assertEqual((status, body.get('stage')), (200, 'completed'), body)
        ready = json.loads((self.root / 'models/s/ready.json').read_text())
        self.assertEqual((ready['races']['human_male']['hand_align'], ready['races']['human_male']['units']['outfit']['build_id']), (False, normal))
        self.assertNotIn('arm_align', ready['races']['human_male']['units']['outfit'])
        card = self.get('/api/v2/state')[1]['tabs']['completed'][0]
        self.assertNotIn('arm alignment changed since approval', [b['text'] for b in card['badges']])

    def test_mirrored_outfit_supports_hand_align(self):
        self.sets_ready('m')
        # Set 3D mirror choice on human_male/outfit before 3D approval
        status, body = self.post('/api/v2/mirror', {'id': 'set:m', 'race': 'human_male', 'module': 'outfit',
                                                    'job': 'j1', 'mirror': 'left', 'snap': 1.0, 'hand_join': 'mirrored', 'rev': 0})
        self.assertEqual(status, 200, body)
        units = {f"{u['race']}/{u['module']}": {'job': u['job'], 'lod': u['lod'], 'mirror': 'left:1.0:mirrored' if u['race'] == 'human_male' else None}
                 for u in self.item('m')['units']}
        lods = {k: v['lod'] for k, v in units.items()}
        self.assertEqual(self.approve('m', 1, units=units, lods=lods)[0], 200)
        orch = self.orch()
        self.started.append(orch)
        self.idle_value = 1000.0
        self.drive(orch, self.settled)
        item = self.item('m')
        self.assertEqual(item['stage'], 'aligned')
        self.assertIn('human_male', item['hand_align'])
        self.assertFalse(item['hand_align']['human_male']['on'])
        normal_id = item['builds'][self.KEY]['build_id']
        self.assertIsNotNone(normal_id)
        # Tick Align arms by hand on the 3D-mirrored outfit
        status, body = self.align_post('m', on=True)
        self.assertEqual((status, body['build']), (200, 'queued'), body)
        self.drive(orch, self.settled)
        item = self.item('m')
        hand_id = item['builds'][self.KEY]['build_id']
        self.assertTrue(hand_id.startswith('0p2__hand-'), hand_id)
        self.assertNotEqual(hand_id, normal_id)
        self.assertTrue(item['hand_align']['human_male']['shown'])
        bjson = json.loads((self.root / 'models/m/j1/human_male/outfit/layers' / hand_id / 'build.json').read_text())
        self.assertEqual((bjson.get('mirror'), bjson.get('arm_align')), ('left:1.0:mirrored', 'hand'))

    def test_donor_shoe_settings_copied_on_switch(self):
        # Build two outfits with shoe morphs: donor 'd' with custom shoe settings, recipient 'r' with old shoe settings
        sm = {g: {s: {'status': 'ok', 'auto': 10} for s in ('foot.l', 'foot.r')}
              for g in ('shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch')}
        self.control(limb_morphs={'human_male/outfit': sm})
        self.approve_and_build('d')
        self.approve_and_build('r')
        # Set shoe settings on donor 'd' for human_male
        rev_d = self.item('d')['rev']
        for grp, val in (('shoes', 35), ('shoe_fit', 42), ('sole_level', -25), ('shoe_pitch', 15)):
            st, res = self.post('/api/v2/amount', {'id': 'set:d', 'race': 'human_male', 'group': grp, 'value': val, 'rev': rev_d})
            self.assertEqual(st, 200, res)
            rev_d = res['rev']
        # Set old shoe settings on recipient 'r' (including shoe_height which donor left on Auto)
        rev_r = self.item('r')['rev']
        for grp, val in (('shoes', 80), ('shoe_fit', 90), ('shoe_height', -80)):
            st, res = self.post('/api/v2/amount', {'id': 'set:r', 'race': 'human_male', 'group': grp, 'value': val, 'rev': rev_r})
            self.assertEqual(st, 200, res)
            rev_r = res['rev']
        # Switch recipient 'r' human_male shoes to donor 'set:d'
        st, res = self.post('/api/v2/shoes', {'id': 'set:r', 'race': 'human_male', 'join': 'ankle', 'source': 'set:d', 'rev': rev_r})
        self.assertEqual(st, 200, res)
        hm_amt = res['amount'].get('human_male') or {}
        self.assertEqual(hm_amt.get('shoes'), 35)
        self.assertEqual(hm_amt.get('shoe_fit'), 42)
        self.assertEqual(hm_amt.get('sole_level'), -25)
        self.assertEqual(hm_amt.get('shoe_pitch'), 15)
        self.assertNotIn('shoe_height', hm_amt)   # cleared because donor left shoe_height on Auto!

    def test_the_decisions_file_validates_hand_align(self):
        self.assertEqual(decisions.defaults('s')['hand_align'], {})
        self.assertIsNone(decisions.validate({'schema': 1, 'hand_align': {'human_male': True}}))
        for bad in ({'hand_align': {'human_male': 'yes'}}, {'hand_align': ['human_male']}, {'aligned_approval': {'units': {}, 'hand_align': {'human_male': 1}}}):
            self.assertIsNotNone(decisions.validate({'schema': 1} | bad), bad)


if __name__ == '__main__':
    unittest.main()
