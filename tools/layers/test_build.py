"""Tests of tools/layers/build.py (fingerprint, required slots, validation / damaged-build recovery, locked publication with concurrent processes,
inputs changed during a build, invalid races, the CLI's JSON on every failure path, in-process cache reset, parity) with a stub in place of layers.py,
plus a few real-code checks run in subprocesses (the fingerprint dependency closure, the role tie-break under several PYTHONHASHSEEDs, pickle-free loads,
the back-face fix on synthetic meshes, the coherent Amount fill and both FILL_MODEs on a sphere body).

    python tools/layers/test_build.py          (or: python -m unittest tools/layers/test_build.py -v)

No real model, game body or GPU is needed: `layers` is replaced by a stub that writes small but complete GLBs.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402

ROLE_RGB = {'skin': (0.86, 0.67, 0.53), 'primary': (0.098, 0.824, 0.157), 'secondary': (0.118, 0.255, 0.922), 'accent': (0.882, 0.098, 0.863)}


def write_glb(path, faces=10, morph=True, names=None, rgb=None, tris=None, trunc_bin=False, targets=('fill',)):
    """A complete GLB the way shell_slots.glb_bytes writes it (flat, one primitive per material, POSITION + NORMAL, morph target 'fill'); `names` one
    'role:prov' per face (default primary:tripo), `rgb` {role: colour}; `tris` (faces, 3, 3) positions (default a deterministic strip)."""
    if tris is None:
        base = np.arange(faces, dtype=np.float32)[:, None, None] * 0.1
        tris = base + np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], np.float32)[None] * 0.05
    tris = np.asarray(tris, np.float32)
    faces = len(tris)
    names = list(names or ['primary:tripo'] * faces)
    blob, views, accs, prims, mats = bytearray(), [], [], [], []

    def add(arr):
        arr = np.asarray(arr, np.float32)
        off = len(blob)
        blob.extend(arr.tobytes())
        blob.extend(b'\0' * (-len(blob) % 4))
        views.append({'buffer': 0, 'byteOffset': off, 'byteLength': arr.nbytes, 'target': 34962})
        accs.append({'bufferView': len(views) - 1, 'componentType': 5126, 'count': len(arr), 'type': 'VEC3'})
        return len(accs) - 1
    for nm in sorted(set(names)):
        sel = np.array([n == nm for n in names])
        T0 = tris[sel].reshape(-1, 3)
        prim = {'attributes': {'POSITION': add(T0), 'NORMAL': add(np.tile([0, 1, 0], (len(T0), 1)))}, 'material': len(mats)}
        if morph:
            prim['targets'] = [{'POSITION': add(np.full_like(T0, 0.01)), 'NORMAL': add(np.zeros_like(T0))} for _ in targets]
        prims.append(prim)
        role = nm.split(':')[0]
        col = (rgb or {}).get(role) or ROLE_RGB.get(role, (.5, .5, .5))
        mats.append({'name': nm, 'doubleSided': True, 'pbrMetallicRoughness': {'baseColorFactor': [*col, 1.], 'metallicFactor': 0., 'roughnessFactor': .9}})
    mesh = {'name': 'shell', 'primitives': prims}
    if morph:
        mesh['weights'] = [0.] * len(targets)
        mesh['extras'] = {'targetNames': list(targets)}
    js = {'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': [{'mesh': 0, 'name': 'shell'}], 'meshes': [mesh], 'materials': mats,
          'accessors': accs, 'bufferViews': views, 'buffers': [{'byteLength': len(blob)}]}
    text = json.dumps(js, separators=(',', ':')).encode()
    text += b' ' * (-len(text) % 4)
    body = struct.pack('<II', len(text), 0x4E4F534A) + text + struct.pack('<II', len(blob), 0x004E4942) + bytes(blob)
    data = struct.pack('<4sII', b'glTF', 2, 12 + len(body)) + body
    if trunc_bin:                                                   # cut inside the binary chunk, lengths fixed up so only the buffers are short
        data = data[:20 + len(text) + 8 + 16]
        data = data[:8] + struct.pack('<I', len(data)) + data[12:]
    Path(path).write_bytes(data)


class StubLayers:
    """Stands in for layers.py: module_layers(mod, lod, out_dir) / bare_layers(race, out_dir) with a configurable behaviour."""

    def __init__(self):
        self.calls = 0
        self.mode = 'ok'
        self.module = 'right_gauntlet_boot'
        self.expected = ['lower_arm.r', 'lower_arm.l']
        self.optional = []                 # an outfit's shoes: built unless skipped, never required
        self.shoes = None                  # layers.pick_shoes of an outfit
        self.hand_fit = None               # a gauntlet module's geodiv.fit_glove_hand notes
        self.foot_fit = None               # ... and its geodiv.fit_boot_foot notes
        self.hands = None                  # an outfit's hand joins (layers.pick_hands + pieces, user 2026-12-03)
        self.arm_fit = None                # ... and its arm fit (geodiv.fit_outfit_arms)
        self.inside = None                 # every slot's layers.inside_curve metric (user 2026-12-02), None = a layer code without it
        self.shoulders = None              # the shoulder split of the FIRST expected slot (user 2026-12-03): {'region': stats, 'inside': metric}
        self.bare = ('head', 'torso', 'lower_arm.l', 'lower_arm.r', 'hand.l', 'hand.r')    # (contract 3: the game hands)
        self.skipped = {}
        self.hook = None
        self.delay = 0.0
        self._LAYER_BODY = {}
        self.mirror_seen = []              # per call: the `mirror` argument, or 'not passed' (an unmirrored build passes none)
        self.arm_align_seen = []           # per call: the `arm_align` argument, or 'not passed' (only the hand-aligned variant build passes one)
        self.stitch_seen = []              # per call: the `stitch` argument, or 'not passed' (only a build with another method than weld passes one)

    def module_layers(self, mod, lod, out_dir, mirror='not passed', arm_align='not passed', stitch='not passed'):
        self.calls += 1
        self.mirror_seen.append(mirror)
        self.arm_align_seen.append(arm_align)
        self.stitch_seen.append(stitch)
        out = Path(out_dir)
        if self.hook:
            self.hook()
        if self.delay:
            time.sleep(self.delay)
        if self.mode == 'raise':
            (out / 'half.glb').write_bytes(b'x')
            raise RuntimeError('boom')
        slots = {}
        for k in self.expected + self.optional:
            if k in self.skipped or (self.mode == 'drop_slot' and k == self.expected[-1]):
                continue
            split = self.shoulders is not None and k == self.expected[0]
            write_glb(out / f'{k}.glb', 10, morph=self.mode != 'no_morph', targets=('fill', 'fill_shoulders') if split else ('fill',))
            (out / f'{k}.json').write_text('{}', encoding='utf-8')
            slots[k] = {'faces': 10, 'warnings': ['w'] if k == self.expected[0] else [], 'wall_crossings_left': [0, 1], 'boundary_edges': 0,
                        'ring_vertices': 9, 'ring_vertices_expected': 6, 'ring_original_merged': 1, 'ring_line_vertices': 4,
                        'inside': dict(self.inside, slot=k) if self.inside else None}
            if split:                                              # (what layers._slot_metrics adds for a split slot)
                slots[k].update({'shoulders': self.shoulders['region'], 'inside_shoulders': self.shoulders['inside']})
            if stitch != 'not passed':                             # (what layers._slot_metrics adds for a limb piece built with another method)
                slots[k]['stitch'] = {'method': stitch, 'constants': {}, 'counts': {'strip_faces': 3}}
        res = {'race': Path(mod).parts[-2], 'set': 's', 'job': 'j', 'module': self.module, 'module_path': 'x', 'lod': lod, 'slots': slots,
               'skipped': dict(self.skipped), 'expected': list(self.expected), 'optional': list(self.optional), 'shoes': self.shoes,
               'load': {'source_lod': lod}}
        if self.hand_fit is not None:
            res['hand_fit'] = self.hand_fit
        if self.foot_fit is not None:
            res['foot_fit'] = self.foot_fit
        if self.hands is not None:
            res['hands'] = self.hands
        if self.arm_fit is not None:
            res['arm_fit'] = self.arm_fit
        if stitch != 'not passed':
            res['stitch'] = stitch
        if isinstance(mirror, dict):
            res['mirror'] = {'side': mirror['side'], 'snap': mirror['snap'], 'notes': {'open_edges': 0},
                             'hand_join': (mirror.get('hand_join') or 'wrist') if mirror['side'] == 'left' else None}   # (what layers.module_layers records)
        return res

    def bare_layers(self, race, out_dir):
        self.calls += 1
        out = Path(out_dir)
        if self.delay:
            time.sleep(self.delay)
        slots = {}
        for k in self.bare:
            write_glb(out / f'{k}.glb', 3, morph=False, names=['skin:game'] * 3)
            (out / f'{k}.json').write_text('{}', encoding='utf-8')
            slots[k] = {'faces': 3, 'warnings': [], 'wall_crossings_left': None, 'boundary_edges': 0}
        return {'race': race, 'set': 'bare', 'module': 'bare', 'slots': slots, 'skipped': {}, 'expected': list(slots), 'load': {}}


BODY_PARTS = ('head.x', 'spine_01.x', 'forearm_stretch.l', 'hand.l', 'forearm_stretch.r', 'hand.r', 'leg_stretch.l', 'foot.l', 'leg_stretch.r', 'foot.r')


def write_body(path, legs=False, salt='', compressed=False):
    """A small game body cache npz (part / part_names like tools/preview/cache/bases/<race>.npz): with or without lower-leg faces. The fake
    human_male of these tests is LEGLESS by default (two gloves, like the stub's default result); tests that need legs pass legs=True."""
    part = np.array([0, 1, 2, 3, 4, 5] + ([6, 7, 8, 9] if legs else []), dtype=np.int64)
    with open(path, 'wb') as f:
        (np.savez_compressed if compressed else np.savez)(f, part=part, part_names=np.array(BODY_PARTS),
                                                          salt=np.array([len(salt)] + [ord(c) for c in salt], dtype=np.int32))


def make_module(root, set_name='set_a', job='job1', race='human_male', kind='right_gauntlet_boot'):
    mod = root / 'models' / set_name / job / race / kind
    (mod / 'reduced').mkdir(parents=True)
    (mod / 'fit').mkdir()
    for lod in build.LODS:
        (mod / 'reduced' / f'lod_error_{lod}.glb').write_bytes(f'glb {lod}'.encode())
    (mod / 'reduced' / 'lod_error_0p2_colors.npz').write_bytes(b'npz')
    (mod / 'reduced' / 'manifest.json').write_text('{"a": 1}', encoding='utf-8')
    (mod / 'fit' / 'align.json').write_text('{"b": 2}', encoding='utf-8')
    return mod


def worker(cfg):
    """Subprocess entry (python test_build.py --worker '<json>'): build with the stub and print the result."""
    build.BASE_CACHE = Path(cfg['bases'])
    stub = StubLayers()
    stub.delay = cfg.get('delay', 0.0)
    stub.expected = cfg.get('expected', stub.expected)
    sys.modules['layers'] = stub
    if cfg.get('bare'):
        res = build.build_bare(cfg['race'], cfg['out'], gpu=False)
    else:
        res = build.build_module(cfg['mod'], cfg['lod'], cfg['out'], gpu=False)
    print(json.dumps(res, default=float), flush=True)


def last_json(text):
    return json.loads(text.strip().splitlines()[-1])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='layers_test_'))
        self.mod = make_module(self.tmp)
        self.bases = self.tmp / 'bases'
        self.bases.mkdir()
        for n in ('human_male_rig.npz', 'gnome_female_rig.npz'):
            (self.bases / n).write_bytes(n.encode())
        for race in ('human_male', 'gnome_female'):
            write_body(self.bases / f'{race}.npz')
        self._old = (build.BASE_CACHE, build.BARE_ROOT, {k: sys.modules.get(k) for k in ('layers', 'body_fit', 'geodiv', 'fit_lab')}, os.environ.get('BODY_FIT_GPU'))
        build.BASE_CACHE = self.bases
        build.BARE_ROOT = self.tmp / 'bare_cache'
        build._BODY_STAMPS.clear()
        self.stub = StubLayers()
        sys.modules['layers'] = self.stub
        self.out = self.tmp / 'out'

    def tearDown(self):
        build.BASE_CACHE, build.BARE_ROOT = self._old[0], self._old[1]
        for k, v in self._old[2].items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        if self._old[3] is None:
            os.environ.pop('BODY_FIT_GPU', None)
        else:
            os.environ['BODY_FIT_GPU'] = self._old[3]
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, lod='0p2', **kw):
        return build.build_module(self.mod, lod, self.out, gpu=False, **kw)

    def pointer(self, tag='0p2'):
        return json.loads((self.out / f'current_{tag}.json').read_text(encoding='utf-8'))

    def attempts(self):
        return [p.name for p in self.out.iterdir() if p.name.startswith('.attempt')]

    def spawn(self, **cfg):
        cfg.setdefault('bases', str(self.bases))
        cfg.setdefault('mod', str(self.mod))
        cfg.setdefault('out', str(self.out))
        cfg.setdefault('lod', '0p2')
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker', json.dumps(cfg)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class FingerprintTest(Base):
    def test_stable_and_sensitive(self):
        a = build.fingerprint_module(self.mod, '0p2')
        self.assertEqual(a, build.fingerprint_module(self.mod, '0p2'))
        self.assertEqual(len(a), 64)
        self.assertNotEqual(a, build.fingerprint_module(self.mod, '0p4'))                 # the lod string + its files
        (self.mod / 'fit' / 'align.json').write_text('{"b": 3}', encoding='utf-8')
        b = build.fingerprint_module(self.mod, '0p2')
        self.assertNotEqual(a, b)
        (self.bases / 'human_male_rig.npz').write_bytes(b'other')
        self.assertNotEqual(b, build.fingerprint_module(self.mod, '0p2'))                 # the body cache
        c = build.fingerprint_module(self.mod, '0p2')
        (self.mod / 'reduced' / 'lod_error_0p2_colors.npz').unlink()                       # an optional file: its absence is part of the hash
        self.assertNotEqual(c, build.fingerprint_module(self.mod, '0p2'))

    def test_bound_to_module_identity_and_kind(self):
        a = build.fingerprint_module(self.mod, '0p2')
        other_job = make_module(self.tmp / 'x', job='job2')                                 # byte-identical inputs, another pinned job
        other_kind = make_module(self.tmp / 'y', kind='outfit')
        other_set = make_module(self.tmp / 'z', set_name='set_b')
        fps = {a, build.fingerprint_module(other_job, '0p2'), build.fingerprint_module(other_kind, '0p2'), build.fingerprint_module(other_set, '0p2')}
        self.assertEqual(len(fps), 4)
        r1 = self.build()
        r2 = build.build_module(other_job, '0p2', self.out, gpu=False)                      # the same explicit out_root: not the first module's build
        self.assertEqual(r1['status'], 'ok')
        self.assertEqual(r2['status'], 'ok', r2.get('error'))
        self.assertNotEqual(r1['build_id'], r2['build_id'])

    def test_code_dependencies_are_hashed(self):
        names = [k for k, _ in build.code_parts()]
        for n in ('tools/layers/layers.py', 'tools/layers/geodiv.py', 'tools/layers/shell_slots.py', 'tools/layers/pieces.py', 'tools/layers/build.py',
                  'tools/tripo_pipeline/body_fit.py', 'tools/tripo_pipeline/align_body.py', 'tools/tripo_pipeline/fit_lab.py', 'tools/tripo_pipeline/gpu_geometry.py',
                  'tools/outfit_studio/core/transform.py'):
            self.assertIn(f'code/{n}', names)
        self.assertTrue(all(h != 'absent' for _, h in build.code_parts()), 'a code file the fingerprint covers is missing')
        old = build.CODE_DEPS, build.ROOT
        try:
            fake = self.tmp / 'repo'
            (fake / 'a').mkdir(parents=True)
            (fake / 'a' / 'transform.py').write_text('x = 1\n', encoding='utf-8')
            build.CODE_DEPS, build.ROOT = ('a/transform.py',), fake
            f1 = build.fingerprint_module(self.mod, '0p2')
            (fake / 'a' / 'transform.py').write_text('x = 2\n', encoding='utf-8')            # editing the transform changes the fingerprint
            self.assertNotEqual(f1, build.fingerprint_module(self.mod, '0p2'))
        finally:
            build.CODE_DEPS, build.ROOT = old

    def test_line_endings_ignored(self):
        p = self.tmp / 'x.py'
        p.write_bytes(b'a = 1\nb = 2\n')
        h1 = build._file_hash(p)
        p.write_bytes(b'a = 1\r\nb = 2\r\n')
        self.assertEqual(h1, build._file_hash(p))
        self.assertEqual(build._file_hash(self.tmp / 'nope.py'), 'absent')

    def test_dependency_closure(self):
        """Every repo-local file the build path imports (sys.modules, and files loaded by spec_from_file_location such as the transform and the GPU module)
        is in CODE_DEPS."""
        code = r'''
import importlib.util, json, sys
from pathlib import Path
logged = []
orig = importlib.util.spec_from_file_location
def spy(name, location=None, *a, **k):
    logged.append(str(location))
    return orig(name, location, *a, **k)
importlib.util.spec_from_file_location = spy
sys.path.insert(0, sys.argv[1])
import build, layers, geodiv, pieces, shell_slots, backfaces
try:
    sys.modules['body_fit']._gpu()
except Exception:
    pass
root = Path(sys.argv[1]).parents[1].resolve()
files = {getattr(m, '__file__', None) for m in list(sys.modules.values())} | set(logged)
rel = set()
for f in files:
    if not f:
        continue
    try:
        rel.add(Path(f).resolve().relative_to(root).as_posix())
    except ValueError:
        pass
print(json.dumps(sorted(rel)))
'''
        p = subprocess.run([sys.executable, '-c', code, str(HERE)], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        local = [f for f in last_json(p.stdout) if not f.startswith('tools/layers/test_build') and f.endswith('.py')]
        self.assertIn('tools/layers/layers.py', local)
        self.assertIn('tools/tripo_pipeline/gpu_geometry.py', local)
        self.assertIn('tools/outfit_studio/core/transform.py', local)
        missing = sorted(set(local) - set(build.CODE_DEPS))
        self.assertEqual(missing, [], f'repo-local files imported by the build but not in build.CODE_DEPS: {missing}')


class ArgumentsTest(Base):
    def test_lod_validation(self):
        for bad in ('0p3', '', None, '0.2'):
            with self.assertRaises(ValueError):
                build.build_module(self.mod, bad, self.out)
        with self.assertRaises(ValueError):
            build.build_module(self.tmp / 'no_such_module', '0p2', self.out)
        self.assertEqual(self.stub.calls, 0)

    def test_missing_lod_glb_fails_cleanly_with_previous_build(self):
        ok = self.build('0p1')
        self.assertEqual(ok['status'], 'ok', ok.get('error'))
        (self.mod / 'reduced' / 'lod_error_0p1.glb').unlink()
        r = build.build_module(self.mod, '0p1', self.out, gpu=False)
        self.assertEqual(r['status'], 'failed')
        self.assertIn('lod_error_0p1.glb', r['error'])
        self.assertEqual(r['previous_build'], ok['build_id'])
        self.assertTrue((self.out / 'last_failure.json').is_file())
        self.assertEqual(self.pointer('0p1')['build_id'], ok['build_id'])
        self.assertEqual(self.stub.calls, 1)

    def test_unknown_module_kind(self):
        mod = make_module(self.tmp / 'k', kind='shield')
        r = build.build_module(mod, '0p2', self.out, gpu=False)
        self.assertEqual(r['status'], 'failed')
        self.assertIn('unknown module', r['error'])

    def test_invalid_bare_race_writes_nothing(self):
        before = sorted(p.name for p in self.tmp.iterdir())
        for bad in ('../escape', '..', '/abs/path', 'C:/evil', 'a/b', 'a\\b', '', 'Human_Male', 'nobody', None, 5, 'human_male/../x'):
            r = build.build_bare(bad, gpu=False)                                              # default destination: BARE_ROOT/<race>
            self.assertEqual(r['status'], 'failed', bad)
            self.assertIsNone(r['out_root'], bad)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), before)                   # no bare_cache folder, nothing outside
        self.assertFalse(build.BARE_ROOT.exists())
        r = build.build_bare('nobody', self.out / 'explicit', gpu=False)                       # an explicit --out is not created either
        self.assertEqual(r['status'], 'failed')
        self.assertFalse((self.out / 'explicit').exists())
        self.assertEqual(self.stub.calls, 0)


class PublishTest(Base):
    def test_publish_current_rebuild_and_per_lod_pointers(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        bid = r['build_id']
        self.assertTrue(bid.startswith('0p2-') and len(bid) == 4 + 12)
        self.assertEqual(sorted(r['slots']), ['lower_arm.l', 'lower_arm.r'])
        self.assertEqual(r['required'], ['lower_arm.r', 'lower_arm.l'])
        self.assertEqual(r['slots']['lower_arm.r']['glb'], f'{bid}/lower_arm.r.glb')
        self.assertTrue((self.out / r['slots']['lower_arm.r']['glb']).is_file())
        self.assertEqual(r['warnings'], ['lower_arm.r: w'])
        self.assertEqual(r['metrics']['wall_crossings_left'], 1)
        self.assertEqual(r['metrics']['ring_vertices_merged'], {'lower_arm.l': 1, 'lower_arm.r': 1})     # originals merged: never negative
        self.assertEqual(r['metrics']['ring_vertices_inserted'], {'lower_arm.l': 4, 'lower_arm.r': 4})   # inserted ring-line vertices: a separate count
        self.assertFalse(r['gpu'])
        self.assertEqual(self.pointer()['build_id'], bid)
        self.assertFalse((self.out / 'current.json').exists())
        self.assertEqual(json.loads((self.out / bid / 'build.json').read_text(encoding='utf-8'))['build_id'], bid)
        self.assertEqual(self.attempts(), [])
        r2 = self.build()                                                                      # same fingerprint: nothing is built
        self.assertEqual((r2['status'], r2['build_id'], self.stub.calls), ('current', bid, 1))
        r4 = self.build('0p4')                                                                 # another LOD: its own pointer, the 0p2 one stays
        self.assertEqual(r4['status'], 'ok')
        self.assertEqual((self.pointer('0p2')['build_id'], self.pointer('0p4')['build_id']), (bid, r4['build_id']))
        (self.mod / 'fit' / 'align.json').write_text('{"b": 9}', encoding='utf-8')            # an input changes: a new build, the old one stays
        r3 = self.build()
        self.assertEqual(r3['status'], 'ok')
        self.assertNotEqual(r3['build_id'], bid)
        self.assertTrue((self.out / bid).is_dir() and (self.out / r3['build_id']).is_dir())
        self.assertEqual(self.pointer()['build_id'], r3['build_id'])

    def test_failure_keeps_previous_build(self):
        r = self.build()
        before = (self.out / 'current_0p2.json').read_text(encoding='utf-8')
        (self.mod / 'fit' / 'align.json').write_text('{"b": 5}', encoding='utf-8')
        self.stub.mode = 'raise'
        f = self.build()
        self.assertEqual(f['status'], 'failed')
        self.assertIn('boom', f['error'])
        self.assertIn('RuntimeError', f['traceback'])
        self.assertEqual(f['previous_build'], r['build_id'])
        self.assertEqual((self.out / 'current_0p2.json').read_text(encoding='utf-8'), before)
        self.assertTrue((self.out / r['build_id'] / 'lower_arm.r.glb').is_file())
        self.assertEqual(self.attempts(), [])
        self.assertEqual(json.loads((self.out / 'last_failure.json').read_text(encoding='utf-8'))['status'], 'failed')
        self.assertEqual(sorted(p.name for p in self.out.iterdir() if p.is_dir()), [r['build_id']])      # the failed build left no folder
        self.stub.mode = 'ok'                                                                  # the next success clears last_failure.json
        self.assertEqual(self.build()['status'], 'ok')
        self.assertFalse((self.out / 'last_failure.json').exists())

    def test_other_lod_success_keeps_failure_record(self):
        self.stub.mode = 'raise'
        self.assertEqual(self.build('0p2')['status'], 'failed')
        self.stub.mode = 'ok'
        self.assertEqual(self.build('0p4')['status'], 'ok')
        self.assertTrue((self.out / 'last_failure.json').is_file())                           # it belongs to 0p2
        self.assertEqual(self.build('0p2')['status'], 'ok')
        self.assertFalse((self.out / 'last_failure.json').exists())

    def test_default_out_root_is_module_layers(self):
        r = build.build_module(self.mod, '0p4', gpu=False)
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertTrue((self.mod / 'layers' / 'current_0p4.json').is_file())
        self.assertTrue((self.mod / 'layers' / r['build_id'] / 'lower_arm.r.glb').is_file())

    def test_bare_build(self):
        r = build.build_bare('human_male', self.out / 'bare', gpu=False)
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertTrue(r['build_id'].startswith('bare-'))
        self.assertEqual(sorted(r['slots']), ['hand.l', 'hand.r', 'head', 'lower_arm.l', 'lower_arm.r', 'torso'])  # bare layers have no 'fill' morph and need none
        self.assertTrue((self.out / 'bare' / 'current_bare.json').is_file())
        self.assertEqual(build.build_bare('human_male', self.out / 'bare', gpu=False)['status'], 'current')
        write_body(self.bases / 'human_male.npz', salt='new body')
        r2 = build.build_bare('human_male', self.out / 'bare', gpu=False)
        self.assertEqual(r2['status'], 'ok')
        self.assertNotEqual(r2['build_id'], r['build_id'])

    def test_force_builds_again_and_never_touches_the_old_build(self):
        r = self.build()
        glb = self.out / r['build_id'] / 'lower_arm.r.glb'
        stamp = glb.stat().st_mtime_ns
        f = self.build(force=True)
        self.assertEqual(f['status'], 'ok')
        self.assertEqual((self.stub.calls, f['build_id']), (2, r['build_id'] + '-r1'))
        self.assertEqual(glb.stat().st_mtime_ns, stamp)
        self.assertEqual(self.pointer()['build_id'], f['build_id'])
        self.assertEqual(self.build()['status'], 'current')                                   # (the pointer's build is valid and has this fingerprint)

    def test_unwritable_output_path_is_a_structured_failure(self):
        self.out.write_text('i am a file', encoding='utf-8')
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('output folder', r['error'])

    def test_abandoned_attempts_are_cleaned_under_the_lock(self):
        self.out.mkdir()
        old_dead = self.out / '.attempt-0p2-aaaaaaaaaaaa-99999999'
        old_live = self.out / f'.attempt-0p2-bbbbbbbbbbbb-{os.getpid()}'
        young_dead = self.out / '.attempt-0p2-cccccccccccc-99999998'
        for p in (old_dead, old_live, young_dead):
            p.mkdir()
            (p / 'x.glb').write_bytes(b'x')
        t = time.time() - 2 * 3600
        for p in (old_dead, old_live):
            os.utime(p, (t, t))
        self.assertEqual(self.build()['status'], 'ok')
        left = set(self.attempts())
        self.assertEqual(left, {old_live.name, young_dead.name})                                # only the old one with no live pid went

    def test_in_process_cache_reset_follows_the_body_cache(self):
        stub_bf = types.ModuleType('body_fit')
        stub_bf._BODIES = {'human_male': 'old', 'gnome_female': 'g'}
        stub_gd = types.ModuleType('geodiv')
        stub_gd._GAME_BODY = {('human_male', 100.0): 'sub', ('gnome_female', 100.0): 'gsub'}
        stub_fl = types.ModuleType('fit_lab')
        stub_fl._PLANES = {'human_male': 'plane', 'gnome_female': 'gp'}
        self.stub._LAYER_BODY = {'human_male': 'lb', 'gnome_female': 'glb'}
        sys.modules.update({'body_fit': stub_bf, 'geodiv': stub_gd, 'fit_lab': stub_fl})
        self.assertEqual(self.build()['status'], 'ok')                                         # first build of the race: stale entries of it are dropped
        self.assertEqual((stub_bf._BODIES, stub_fl._PLANES, self.stub._LAYER_BODY), ({'gnome_female': 'g'}, {'gnome_female': 'gp'}, {'gnome_female': 'glb'}))
        self.assertEqual(stub_gd._GAME_BODY, {('gnome_female', 100.0): 'gsub'})
        stub_bf._BODIES['human_male'] = 'fresh'                                                # the same body cache: the in-memory body is kept
        (self.mod / 'fit' / 'align.json').write_text('{"b": 4}', encoding='utf-8')
        self.assertEqual(self.build()['status'], 'ok')
        self.assertEqual(stub_bf._BODIES['human_male'], 'fresh')
        write_body(self.bases / 'human_male.npz', salt='a different body cache (size and mtime change)')
        stub_gd._GAME_BODY[('human_male', 100.0)] = 'sub2'
        self.assertEqual(self.build()['status'], 'ok')                                         # the body cache changed: every cache of the race is dropped
        self.assertNotIn('human_male', stub_bf._BODIES)
        self.assertNotIn(('human_male', 100.0), stub_gd._GAME_BODY)
        self.assertIn('gnome_female', stub_bf._BODIES)

    def test_gpu_switch(self):
        build._gpu_configure(True)
        self.assertEqual(os.environ.get('BODY_FIT_GPU'), '1')
        build._gpu_configure(False)
        self.assertNotIn('BODY_FIT_GPU', os.environ)
        self.assertFalse(build._gpu_used(False))


class RequiredSlotsTest(Base):
    def setUp(self):
        super().setUp()
        write_body(self.bases / 'human_male.npz', legs=True)                                    # these humans have legs: boots are required

    def test_one_glove_human_fails(self):
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        self.stub.skipped = {'lower_arm.l': 'no garment in this slot'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('no garment found for lower_arm.l (glove)', r['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())

    def test_missing_boot_fails_with_a_clear_message(self):
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        self.stub.skipped = {'lower_leg.r': 'no garment in this slot', 'lower_leg.l': 'no garment in this slot'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('no garment found for lower_leg.r (boot)', r['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())

    def test_human_full_set_publishes_and_gnome_two_gloves_publish(self):
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        r = self.build()
        self.assertEqual((r['status'], len(r['slots'])), ('ok', 4), r.get('error'))
        self.assertEqual(r['required'], self.stub.expected)
        gmod = make_module(self.tmp / 'g', race='gnome_female')
        self.stub.expected = ['lower_arm.r', 'lower_arm.l']                                    # layers.slots(): the gnome body has no leg slots
        g = build.build_module(gmod, '0p2', self.out / 'gnome', gpu=False)
        self.assertEqual((g['status'], sorted(g['slots'])), ('ok', ['lower_arm.l', 'lower_arm.r']), g.get('error'))
        # a human result WITHOUT its boots (both boots and their declaration gone) is not the human contract: refused
        hmod = make_module(self.tmp / 'h', race='human_male')
        h = build.build_module(hmod, '0p2', self.out / 'human2', gpu=False)
        self.assertEqual(h['status'], 'failed')
        self.assertIn('lower_leg', h['error'])

    def test_required_slots_come_from_the_game_body(self):
        self.assertEqual(build.required_slots('right_gauntlet_boot', 'human_male'), ['lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r'])
        self.assertEqual(build.required_slots('right_gauntlet_boot', 'gnome_female'), ['lower_arm.l', 'lower_arm.r'])
        self.assertEqual(build.required_slots('bare', 'gnome_female'), ['head', 'torso', 'lower_arm.l', 'lower_arm.r', 'hand.l', 'hand.r'])
        self.assertEqual(build.required_slots('bare', 'gnome_female', contract=2), ['head', 'torso', 'lower_arm.l', 'lower_arm.r'])   # before the hand joins
        self.assertEqual((build.required_slots('outfit', 'gnome_female'), build.required_slots('body_armor', 'x')), (['outfit'], ['torso']))
        write_body(self.bases / 'gnome_female.npz', legs=True, compressed=True)                 # the stdlib reader also reads a compressed npz
        self.assertEqual(build.required_slots('bare', 'gnome_female')[-8:], ['lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r', 'hand.l', 'hand.r', 'shin.l', 'shin.r'])
        self.assertEqual(build.required_slots('bare', 'gnome_female', contract=4)[-6:], ['lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r', 'hand.l', 'hand.r'])   # before the bare shins
        self.assertEqual(build.required_slots('bare', 'gnome_female', contract=1)[-2:], ['lower_leg.l', 'lower_leg.r'])   # builds before the feet
        for bad in (('nope', 'human_male'), ('bare', 'Bad Race'), ('bare', 'elf_female')):
            with self.assertRaises(ValueError):
                build.required_slots(*bad)
        (self.bases / 'elf_female.npz').write_bytes(b'not a zip')
        with self.assertRaises(ValueError):
            build.required_slots('bare', 'elf_female')
        # the stdlib .npy reader agrees with numpy on the real repo caches (read only, when they exist)
        real = build.ROOT / 'tools' / 'preview' / 'cache' / 'bases'
        for race in ('human_male', 'gnome_female'):
            if (real / f'{race}.npz').is_file():
                z = np.load(real / f'{race}.npz', allow_pickle=False)
                legs = {str(n) for n in z['part_names'][np.unique(z['part'])]} & {'leg_stretch.l', 'foot.l', 'leg_stretch.r', 'foot.r'}
                old = build.BASE_CACHE
                build.BASE_CACHE = real
                try:
                    self.assertEqual(bool(build.body_leg_sides(race)), bool(legs), race)
                finally:
                    build.BASE_CACHE = old

    def test_stored_build_without_boots_or_with_foreign_slots_is_invalid(self):
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        d = self.out / r['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        # both boots and their declaration removed: the stored manifest still follows the generic kind contract, but not the human's
        cut = dict(rec, required=['lower_arm.r', 'lower_arm.l'], slots={k: v for k, v in rec['slots'].items() if k.startswith('lower_arm')})
        (d / 'build.json').write_text(json.dumps(cut), encoding='utf-8')
        self.assertTrue(any('lower_leg' in p for p in build.validate_build(d)))
        # an extra (foreign) slot in the map, or a slot path outside the build folder
        bid = r['build_id']
        for damaged in (dict(rec, slots=dict(rec['slots'], torso={'glb': f'{bid}/torso.glb', 'faces': 10})),
                        dict(rec, slots=dict(rec['slots'], **{'lower_arm.l': dict(rec['slots']['lower_arm.l'], glb='../elsewhere/lower_arm.l.glb')}))):
            (d / 'build.json').write_text(json.dumps(damaged), encoding='utf-8')
            self.assertTrue(build.validate_build(d), damaged['slots'])
        (d / 'build.json').write_text(json.dumps(rec), encoding='utf-8')
        self.assertEqual(build.validate_build(d), [])
        self.assertTrue(build.validate_build(d, expect={'race': 'gnome_female'}))           # another module identity
        # the publish path checks the same: the boot-less build.json is not 'current', it is rebuilt under a fresh id
        (d / 'build.json').write_text(json.dumps(cut), encoding='utf-8')
        (self.out / 'current_0p2.json').write_text(json.dumps(cut), encoding='utf-8')
        r2 = self.build()
        self.assertEqual((r2['status'], r2['build_id']), ('ok', bid + '-r1'), r2.get('error'))

    def test_contract_per_module_kind(self):
        self.assertEqual(build._required_problems('outfit', ['outfit']), [])
        self.assertEqual(build._required_problems('body_armor', ['torso']), [])
        self.assertTrue(build._required_problems('body_armor', ['outfit']))
        self.assertTrue(build._required_problems('right_gauntlet_boot', ['lower_arm.r']))                  # both gloves are required
        self.assertTrue(build._required_problems('right_gauntlet_boot', ['lower_arm.r', 'lower_arm.l', 'lower_leg.r']))   # legs both or neither
        self.assertEqual(build._required_problems('right_gauntlet_boot', ['lower_arm.r', 'lower_arm.l']), [])
        self.assertTrue(build._required_problems('outfit', []))
        stub_expected = ['torso']
        self.stub.module, self.stub.expected = 'outfit', stub_expected                          # a result for the wrong kind is rejected
        r = self.build()
        self.assertEqual(r['status'], 'failed')

    def test_incomplete_builds_are_rejected(self):
        self.stub.mode = 'drop_slot'
        f = self.build()
        self.assertEqual(f['status'], 'failed')
        self.assertIn('lower_arm.l', f['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())
        self.stub.mode = 'no_morph'
        f = self.build()
        self.assertEqual(f['status'], 'failed')
        self.assertIn("morph target 'fill'", f['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())
        self.stub.mode = 'ok'
        self.stub.skipped = {k: 'no garment in this slot' for k in self.stub.expected}         # nothing built at all is a failure
        self.assertEqual(self.build()['status'], 'failed')


ABOVE = ['outfit_above_knee', 'outfit_above_ankle']
SHOE_SLOTS = ['lower_leg.r', 'lower_leg.l', 'foot.r', 'foot.l']
HANDFIT = ['lower_arm_handfit.r', 'lower_arm_handfit.l']
HAND_FIT_OK = {'status': 'ok', 'angle_deg': 7.5, 'capped': False, 'tip_offset_mm': 21.0, 'centre_offset_mm_before': 8.0, 'centre_offset_mm_after': 2.0,
               'stations': 8}
FOOTFIT = ['lower_leg_footfit.r', 'lower_leg_footfit.l']
FOOT_FIT_OK = {'status': 'ok', 'yaw_deg': -4.5, 'across_mm': 12.0, 'along_mm': -8.0, 'up_mm': 2.0, 'stretch': 1.1, 'capped': [],
               'foot_out_pct': {'before': 34.0, 'after': 12.0}}
PICK = {'join': 'ankle', 'barefoot': False, 'shaft': 0.1, 'reason': 'a shoe', 'evidence': {'foot_garment': 0.9}}


class GloveHandFitTest(Base):
    """The hand-fitted gloves of a gauntlet module (lower_arm_handfit.r/.l): an OPTIONAL pair beside the normal gloves, same contract 2."""

    def setUp(self):
        super().setUp()
        write_body(self.bases / 'human_male.npz', legs=True)
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        self.stub.optional = list(HANDFIT)
        self.stub.hand_fit = dict(HAND_FIT_OK)

    def test_build_with_the_pair_validates_and_records_the_fit(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual((r['contract'], r['required'], r['optional']), (build.CONTRACT, self.stub.expected, sorted(HANDFIT)))
        self.assertEqual(sorted(r['slots']), sorted(self.stub.expected + HANDFIT))
        self.assertEqual(r['metrics']['hand_fit'], HAND_FIT_OK)
        self.assertEqual(r['metrics']['mirrored_from_right'], ['lower_arm.l', 'lower_arm_handfit.l', 'lower_leg.l'])
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        self.assertEqual(self.build()['status'], 'current')

    def test_build_without_the_pair_validates(self):
        self.stub.skipped = {k: 'hand fit skipped' for k in HANDFIT}
        self.stub.hand_fit = {'status': 'skipped', 'reason': 'only 2 of 8 hand stations have enough surface'}
        r = self.build()
        self.assertEqual((r['status'], r['optional'], sorted(r['slots'])), ('ok', [], sorted(self.stub.expected)), r.get('error'))
        self.assertEqual(r['metrics']['hand_fit']['status'], 'skipped')
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        self.stub.optional, self.stub.hand_fit = [], None                    # (a builder that does not know the pair at all)
        self.assertEqual(self.build(force=True)['status'], 'ok')

    def test_a_lone_half_is_rejected(self):
        self.stub.skipped = {'lower_arm_handfit.l': 'x'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('lower_arm_handfit.r built without its pair lower_arm_handfit.l', r['error'])
        self.assertIn('glove (hand fitted)', r['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())

    def test_a_stored_record_with_one_half_is_invalid(self):
        r = self.build()
        d = self.out / r['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        self.assertEqual(build.contract_problems(rec), [])
        self.assertTrue(build.contract_problems(dict(rec, optional=['lower_arm_handfit.r'])))
        self.assertTrue(build.contract_problems(dict(rec, optional=['lower_arm_handfit.r', 'lower_arm_handfit.l', 'foot.r', 'foot.l'])))   # a shoe is not a glove's
        self.assertTrue(build.contract_problems(dict(rec, contract=1, optional=list(HANDFIT))))                                           # contract 1 has no pair
        self.assertEqual(build.contract_problems(dict(rec, optional=[], slots={k: v for k, v in rec['slots'].items() if 'handfit' not in k})), [])

    def test_other_kinds_do_not_take_the_pair(self):
        self.stub.module, self.stub.expected, self.stub.optional, self.stub.hand_fit = 'body_armor', ['torso'], list(HANDFIT), None
        self.assertEqual(self.build()['status'], 'failed')                  # an armour build with the glove pair is not valid


class InsideCurveTest(Base):
    """build.json `metrics.inside` = every slot's inside curve (layers.inside_curve, user 2026-12-02: the app's automatic Amount)."""

    def test_the_curves_are_recorded_per_slot(self):
        self.stub.inside = {'depth_mm': 5, 'curve': [0.5, 0.0], 'curves': {'5': [0.5, 0.0]}, 'p90_mm': [9.0, 0.0], 'garment_cm2': 12.0, 'samples': 10}
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual(sorted(r['metrics']['inside']), sorted(self.stub.expected))
        self.assertEqual(r['metrics']['inside']['lower_arm.l'], dict(self.stub.inside, slot='lower_arm.l'))
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])

    def test_a_layer_code_without_the_curve_records_none(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertNotIn('inside', r['metrics'])
        self.assertNotIn('shoulders', r['metrics'])
        self.assertNotIn('inside_shoulders', r['metrics'])

    def test_the_shoulder_split_is_recorded_per_slot(self):
        """The shoulder split (user 2026-12-03): a slot whose GLB has the second target 'fill_shoulders' records its region stats under
        metrics.shoulders and the Shoulders curve under metrics.inside_shoulders; the build validates (only 'fill' is required)."""
        self.stub.inside = {'depth_mm': 5, 'curve': [0.5, 0.0], 'curves': {'5': [0.5, 0.0]}, 'p90_mm': [9.0, 0.0], 'garment_cm2': 12.0, 'samples': 10}
        region = {'target': 'fill_shoulders', 'w_mean': 0.3, 'folds': {'left': 0}}
        curve = {'depth_mm': 5, 'curve': [0.9, 0.1], 'curves': {'5': [0.9, 0.1]}, 'p90_mm': [20.0, 1.0], 'garment_cm2': 4.0, 'samples': 10}
        self.stub.shoulders = {'region': region, 'inside': curve}
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        first = self.stub.expected[0]
        self.assertEqual(r['metrics']['shoulders'], {first: region})
        self.assertEqual(r['metrics']['inside_shoulders'], {first: curve})
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        problems, info = build.check_glb(self.out / r['build_id'] / f'{first}.glb', need_morph=True)
        self.assertEqual((problems, info['targets']), ([], ['fill', 'fill_shoulders']))


class BootFootFitTest(Base):
    """The foot-fitted boots of a gauntlet module (lower_leg_footfit.r/.l, user 2026-12-01): an OPTIONAL pair beside the normal boots, same contract 2,
    only on a race whose game body has legs."""

    def setUp(self):
        super().setUp()
        write_body(self.bases / 'human_male.npz', legs=True)
        self.stub.expected = ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']
        self.stub.optional = list(FOOTFIT)
        self.stub.foot_fit = dict(FOOT_FIT_OK)

    def test_build_with_the_pair_validates_and_records_the_fit(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual((r['contract'], r['required'], r['optional']), (build.CONTRACT, self.stub.expected, sorted(FOOTFIT)))
        self.assertEqual(sorted(r['slots']), sorted(self.stub.expected + FOOTFIT))
        self.assertEqual(r['metrics']['foot_fit'], FOOT_FIT_OK)
        self.assertNotIn('hand_fit', r['metrics'])
        self.assertEqual(r['metrics']['mirrored_from_right'], ['lower_arm.l', 'lower_leg.l', 'lower_leg_footfit.l'])        # .l = the mirrored right one
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        self.assertEqual(self.build()['status'], 'current')

    def test_both_pairs_together(self):
        self.stub.optional = list(HANDFIT) + list(FOOTFIT)
        self.stub.hand_fit = dict(HAND_FIT_OK)
        r = self.build()
        self.assertEqual((r['status'], r['optional'], sorted(r['slots'])), ('ok', sorted(HANDFIT + FOOTFIT), sorted(self.stub.expected + HANDFIT + FOOTFIT)), r.get('error'))
        self.assertEqual((r['metrics']['hand_fit'], r['metrics']['foot_fit']), (HAND_FIT_OK, FOOT_FIT_OK))
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])

    def test_build_without_the_pair_validates(self):
        self.stub.skipped = {k: 'foot fit skipped' for k in FOOTFIT}
        self.stub.foot_fit = {'status': 'skipped', 'reason': 'already fits: the fit would gain 0.10 mm (need 0.3)'}
        r = self.build()
        self.assertEqual((r['status'], r['optional'], sorted(r['slots'])), ('ok', [], sorted(self.stub.expected)), r.get('error'))
        self.assertEqual(r['metrics']['foot_fit']['status'], 'skipped')
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        self.stub.optional, self.stub.foot_fit = [], None                    # (a builder that does not know the pair at all)
        self.assertEqual(self.build(force=True)['status'], 'ok')

    def test_a_lone_half_is_rejected(self):
        self.stub.skipped = {'lower_leg_footfit.l': 'x'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('lower_leg_footfit.r built without its pair lower_leg_footfit.l', r['error'])
        self.assertIn('boot (foot fitted)', r['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())

    def test_a_stored_record_with_one_half_or_a_wrong_pair_is_invalid(self):
        r = self.build()
        d = self.out / r['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        self.assertEqual(build.contract_problems(rec), [])
        self.assertTrue(build.contract_problems(dict(rec, optional=['lower_leg_footfit.r'])))
        self.assertTrue(build.contract_problems(dict(rec, optional=['lower_leg_footfit.r', 'lower_leg_footfit.l', 'foot.r', 'foot.l'])))     # a shoe is not a boot's
        self.assertTrue(build.contract_problems(dict(rec, contract=1, optional=list(FOOTFIT))))                                            # contract 1 has no pair
        self.assertEqual(build.contract_problems(dict(rec, optional=[], slots={k: v for k, v in rec['slots'].items() if 'footfit' not in k})), [])

    def test_a_race_without_legs_has_no_foot_pair(self):
        self.assertEqual(build.optional_slots('right_gauntlet_boot', 'human_male'), HANDFIT + FOOTFIT)
        self.assertEqual(build.optional_slots('right_gauntlet_boot', 'gnome_female'), HANDFIT)           # (the fake gnome of these tests has no legs)
        mod = make_module(self.tmp / 'g', race='gnome_female')
        self.stub.expected, self.stub.optional = ['lower_arm.r', 'lower_arm.l'], list(FOOTFIT)
        r = build.build_module(mod, '0p2', self.out, gpu=False)
        self.assertEqual(r['status'], 'failed', r)                                                         # a foot pair on a legless body is not valid
        self.stub.optional, self.stub.foot_fit = [], None
        r = build.build_module(mod, '0p2', self.out, gpu=False, force=True)
        self.assertEqual((r['status'], r['optional'], sorted(r['slots'])), ('ok', [], ['lower_arm.l', 'lower_arm.r']), r.get('error'))
        self.assertNotIn('foot_fit', r['metrics'])

    def test_other_kinds_do_not_take_the_pair(self):
        self.stub.module, self.stub.expected, self.stub.optional, self.stub.foot_fit = 'body_armor', ['torso'], list(FOOTFIT), None
        self.assertEqual(self.build()['status'], 'failed')                  # an armour build with the boot pair is not valid


class OutfitShoesTest(Base):
    """The shoe joins of an outfit (user 2026-11-28): the outfit above the knee and above the ankle are REQUIRED on a body with legs, the
    shoe pairs below them OPTIONAL; builds from before (contract 1) stay valid."""

    def setUp(self):
        super().setUp()
        write_body(self.bases / 'human_male.npz', legs=True)
        self.mod = make_module(self.tmp / 'o', kind='outfit')
        self.stub.module, self.stub.expected, self.stub.optional, self.stub.shoes = 'outfit', ['outfit'] + ABOVE, list(SHOE_SLOTS), dict(PICK)

    def test_contract_lists(self):
        self.assertEqual(build.required_slots('outfit', 'human_male'), ['outfit'] + ABOVE)
        self.assertEqual(sorted(build.optional_slots('outfit', 'human_male')), sorted(SHOE_SLOTS))
        self.assertEqual((build.required_slots('outfit', 'gnome_female'), build.optional_slots('outfit', 'gnome_female')), (['outfit'], []))   # no legs
        self.assertEqual((build.required_slots('outfit', 'human_male', contract=1), build.optional_slots('outfit', 'human_male', contract=1)), (['outfit'], []))
        self.assertEqual(build.optional_slots('right_gauntlet_boot', 'human_male'), HANDFIT + FOOTFIT)       # the hand-fitted gloves (a pair, any race) + the foot-fitted boots (legs)
        self.assertEqual(build.optional_slots('right_gauntlet_boot', 'gnome_female'), HANDFIT)
        self.assertEqual(build.optional_slots('right_gauntlet_boot', 'human_male', contract=1), [])
        self.assertEqual(build.optional_slots('body_armor', 'human_male'), [])
        self.assertEqual(build.required_slots('bare', 'human_male'), ['head', 'torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r', 'hand.l', 'hand.r', 'shin.l', 'shin.r'])
        self.assertEqual(build.required_slots('bare', 'human_male', contract=2), ['head', 'torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r'])
        self.assertEqual(build.body_foot_sides('human_male'), ('l', 'r'))
        self.assertEqual(build.body_foot_sides('gnome_female'), ())
        with self.assertRaises(ValueError):
            build.required_slots('outfit', 'human_male', contract=6)

    def test_both_joins_and_the_mirrored_shoes_are_published(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual((r['contract'], r['required'], r['optional']), (build.CONTRACT, ['outfit'] + ABOVE, sorted(SHOE_SLOTS)))
        self.assertEqual(sorted(r['slots']), sorted(['outfit'] + ABOVE + SHOE_SLOTS))
        self.assertEqual(r['metrics']['mirrored_from_right'], ['foot.l', 'lower_leg.l'])      # the left shoes are the mirrored right ones
        self.assertEqual(r['metrics']['shoes'], PICK)                                        # the default choice + its evidence, for the UI
        for k in SHOE_SLOTS + ABOVE:
            self.assertTrue((self.out / r['build_id'] / f'{k}.glb').is_file(), k)
            self.assertEqual(len(r['slots'][k]['sha256']), 64)
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])
        self.assertEqual(self.build()['status'], 'current')

    def test_a_barefoot_outfit_publishes_without_shoes(self):
        self.stub.skipped = {k: 'no garment in this slot' for k in SHOE_SLOTS}
        self.stub.shoes = {'join': 'ankle', 'barefoot': True, 'reason': 'barefoot'}
        r = self.build()
        self.assertEqual((r['status'], r['optional'], sorted(r['slots'])), ('ok', [], sorted(['outfit'] + ABOVE)), r.get('error'))
        self.assertTrue(r['metrics']['shoes']['barefoot'])
        self.assertEqual(sorted(r['metrics']['skipped']), sorted(SHOE_SLOTS))
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])

    def test_shoes_at_one_join_only(self):
        self.stub.skipped = {k: 'no garment in this slot' for k in ('lower_leg.r', 'lower_leg.l')}
        r = self.build()
        self.assertEqual((r['status'], r['optional']), ('ok', ['foot.l', 'foot.r']), r.get('error'))

    def test_a_shoe_without_its_pair_or_a_missing_join_fails(self):
        self.stub.skipped = {'foot.l': 'no garment in this slot'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('foot.r built without its pair foot.l', r['error'])
        self.stub.skipped = {'outfit_above_ankle': 'no garment in this slot'}
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('no garment found for outfit_above_ankle (outfit above the ankle)', r['error'])
        self.stub.skipped, self.stub.expected = {}, ['outfit']                                 # the old single layer is not this body's contract
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('outfit_above', r['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())

    def test_a_stored_record_is_checked_against_its_own_contract(self):
        r = self.build()
        d = self.out / r['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        for why, damaged in (('one shoe of a pair', dict(rec, optional=['foot.r', 'lower_leg.l', 'lower_leg.r'])),
                             ('a foreign optional slot', dict(rec, optional=rec['optional'] + ['torso'])),
                             ('a slot that is not listed', dict(rec, optional=['foot.l', 'foot.r'])),
                             ('an unknown contract', dict(rec, contract=7)),
                             ('contract 1 with the join layers', {k: v for k, v in rec.items() if k != 'contract'})):
            (d / 'build.json').write_text(json.dumps(damaged), encoding='utf-8')
            self.assertTrue(build.validate_build(d), why)
        (d / 'build.json').write_text(json.dumps(rec), encoding='utf-8')
        self.assertEqual(build.validate_build(d), [])

    def test_a_build_from_before_the_shoe_joins_stays_valid(self):
        """Contract 1 (no `contract` key): the single `outfit` layer. Sets approved before 2026-11-28 keep loading; only a rebuild changes them."""
        self.stub.expected, self.stub.optional, self.stub.shoes = ['outfit'], [], None
        old_required = build.required_slots
        build.required_slots = lambda kind, race, contract=1: old_required(kind, race, 1)      # build it the way the old code did
        try:
            r = self.build()
        finally:
            build.required_slots = old_required
        self.assertEqual(r['status'], 'ok', r.get('error'))
        d = self.out / r['build_id']
        legacy = {k: v for k, v in json.loads((d / 'build.json').read_text(encoding='utf-8')).items() if k not in ('contract', 'optional')}
        (d / 'build.json').write_text(json.dumps(legacy), encoding='utf-8')
        self.assertEqual(build.contract_problems(legacy), [])
        self.assertEqual(build.validate_build(d), [])
        self.assertTrue(build.validate_build(d, expect={'kind': 'body_armor'}))

    def test_bare_layers_with_feet(self):
        self.stub.bare = ('head', 'torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'hand.l', 'hand.r', 'shin.l', 'shin.r', 'foot.l', 'foot.r')
        r = build.build_bare('human_male', self.out / 'bare', gpu=False)
        self.assertEqual((r['status'], r['contract'], sorted(r['slots'])), ('ok', build.CONTRACT, sorted(self.stub.bare)), r.get('error'))
        self.stub.bare = self.stub.bare[:10]                                                   # the feet are part of the contract now
        r2 = build.build_bare('human_male', self.out / 'bare2', gpu=False)
        self.assertEqual(r2['status'], 'failed')
        self.assertIn('foot', r2['error'])


ARM_END = ['forearm_gen.r', 'forearm_gen.l', 'hand_gen.r', 'hand_gen.l']
ARM_MIRROR = ['forearm_gen_fromr.l', 'hand_gen_fromr.l', 'forearm_gen_froml.r', 'hand_gen_froml.r']    # contract 4 (user 2026-12-10): the arm ends of the other side
HANDS = {'active': True, 'join': 'wrist', 'reason': 'garment on the forearms (stub)', 'pieces': {k: 'built' for k in ARM_END}}


def write_arm_body(path, legs=True):
    """A game body cache WITH upper arms (arm_stretch.l/.r): the outfit hand joins need the whole arm."""
    names = BODY_PARTS + ('arm_stretch.l', 'arm_stretch.r')
    part = np.array([0, 1, 2, 3, 4, 5] + ([6, 7, 8, 9] if legs else []) + [10, 11], dtype=np.int64)
    with open(path, 'wb') as f:
        np.savez(f, part=part, part_names=np.array(names))


class HandJoinsTest(Base):
    """The outfit hand joins (user 2026-12-03, contract 3): the generated arm ends forearm_gen.r/.l and hand_gen.r/.l are OPTIONAL slots of an
    outfit on a body with whole arms, each on its own (no pair rule: a long sleeve leaves one forearm with nothing of its own); the bare layers
    gain hand.l/.r; contract 2 builds stay valid."""

    def setUp(self):
        super().setUp()
        write_arm_body(self.bases / 'human_male.npz')
        self.mod = make_module(self.tmp / 'o', kind='outfit')
        self.stub.module, self.stub.expected, self.stub.optional, self.stub.shoes = 'outfit', ['outfit'] + ABOVE, list(SHOE_SLOTS) + ARM_END, dict(PICK)
        self.stub.hands = dict(HANDS)
        self.stub.arm_fit = {'status': 'ok', 'sides': {'r': {'status': 'ok', 'hand_offset_mm': {'before': 40.0, 'after': 0.1}}}}

    def test_contract_lists(self):
        self.assertEqual(sorted(build.optional_slots('outfit', 'human_male')), sorted(SHOE_SLOTS + ARM_END + ARM_MIRROR))
        self.assertEqual(sorted(build.optional_slots('outfit', 'human_male', contract=3)), sorted(SHOE_SLOTS + ARM_END))
        self.assertEqual(sorted(build.optional_slots('outfit', 'human_male', contract=2)), sorted(SHOE_SLOTS))
        self.assertEqual(build.optional_slots('outfit', 'gnome_female'), [])                  # (the stub gnome body has no upper arms)
        self.assertEqual(build.body_arm_sides('human_male'), ('l', 'r'))
        self.assertEqual(build.body_arm_sides('gnome_female'), ())
        self.assertEqual(build.required_slots('bare', 'human_male')[-4:], ['hand.l', 'hand.r', 'shin.l', 'shin.r'])

    def test_the_arm_ends_are_published_with_the_metrics(self):
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual((r['contract'], r['optional']), (build.CONTRACT, sorted(SHOE_SLOTS + ARM_END)))
        self.assertEqual(r['metrics']['mirrored_from_right'], ['foot.l', 'lower_leg.l'])      # the arm ends are each side's own: never mirrored
        self.assertNotIn('mirrored_from_left', r['metrics'])
        self.assertEqual((r['metrics']['hands'], r['metrics']['arm_fit']), (HANDS, self.stub.arm_fit))
        self.assertEqual(build.validate_build(self.out / r['build_id']), [])

    def test_the_mirrored_arm_ends_are_optional_slots_each_on_its_own(self):
        """Contract 4 (user 2026-12-10): the reflections of the arm ends for the other side are optional slots without a pair rule; the ones made
        from the right arm are listed as mirrored_from_right, the ones made from the left as mirrored_from_left; a contract-3 record (a build
        from before) stays valid and cannot carry them."""
        self.stub.optional = list(SHOE_SLOTS) + ARM_END + ARM_MIRROR
        self.stub.skipped = {'forearm_gen_froml.r': 'no garment in this slot'}                  # (the left forearm has nothing of its own)
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        built = [k for k in ARM_MIRROR if k != 'forearm_gen_froml.r']
        self.assertEqual((r['contract'], r['optional']), (build.CONTRACT, sorted(SHOE_SLOTS + ARM_END + built)))
        self.assertEqual(r['metrics']['mirrored_from_right'], ['foot.l', 'forearm_gen_fromr.l', 'hand_gen_fromr.l', 'lower_leg.l'])
        self.assertEqual(r['metrics']['mirrored_from_left'], ['hand_gen_froml.r'])
        d = self.out / r['build_id']
        self.assertEqual(build.validate_build(d), [])
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        self.assertTrue(build.contract_problems(dict(rec, contract=3)))                      # contract 3 has no mirrored arm ends
        old = dict(rec, contract=3, optional=[k for k in rec['optional'] if k not in ARM_MIRROR])
        old['slots'] = {k: v for k, v in rec['slots'].items() if k not in ARM_MIRROR}
        self.assertEqual(build.contract_problems(old), [])                                     # a contract-3 build stays valid

    def test_one_forearm_without_its_twin_publishes(self):
        self.stub.skipped = {'forearm_gen.r': 'no garment in this slot'}
        r = self.build()
        self.assertEqual(r['status'], 'ok', r.get('error'))
        self.assertEqual(r['optional'], sorted(SHOE_SLOTS + ['forearm_gen.l', 'hand_gen.l', 'hand_gen.r']))
        d = self.out / r['build_id']
        self.assertEqual(build.validate_build(d), [])
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        self.assertTrue(build.contract_problems(dict(rec, contract=2)))                      # contract 2 has no arm ends
        self.assertTrue(build.contract_problems(dict(rec, optional=rec['optional'] + ['hand.r'])))   # the bare hands are no module slot

    def test_bare_layers_with_hands(self):
        self.stub.bare = ('head', 'torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r', 'shin.l', 'shin.r', 'hand.l', 'hand.r')
        r = build.build_bare('human_male', self.out / 'bare', gpu=False)
        self.assertEqual((r['status'], r['contract']), ('ok', build.CONTRACT), r.get('error'))
        d = self.out / 'bare' / r['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        old = dict(rec, contract=2, required=[k for k in rec['required'] if not k.startswith(('hand.', 'shin.'))])
        old['slots'] = {k: v for k, v in rec['slots'].items() if not k.startswith(('hand.', 'shin.'))}
        self.assertEqual(build.contract_problems(old), [])                                     # a contract-2 bare build stays valid
        old4 = dict(rec, contract=4, required=[k for k in rec['required'] if not k.startswith('shin.')])
        old4['slots'] = {k: v for k, v in rec['slots'].items() if not k.startswith('shin.')}
        self.assertEqual(build.contract_problems(old4), [])                                    # a contract-4 bare build stays valid
        self.stub.bare = self.stub.bare[:10]
        r2 = build.build_bare('human_male', self.out / 'bare2', gpu=False)
        self.assertEqual(r2['status'], 'failed')
        self.assertIn('hand', r2['error'])


class RecoveryTest(Base):
    def damage_and_rebuild(self, damage):
        r = self.build()
        d = self.out / r['build_id']
        before = sorted((p.name, p.stat().st_size) for p in d.iterdir() if p.is_file())
        damage(d)
        damaged = sorted((p.name, p.stat().st_size) for p in d.iterdir() if p.is_file())
        r2 = self.build()
        self.assertEqual(r2['status'], 'ok', r2.get('error'))                                    # rebuilt, not reused
        self.assertEqual(r2['build_id'], r['build_id'] + '-r1')                                  # under a fresh id: the damaged folder is not rewritten
        self.assertEqual(sorted((p.name, p.stat().st_size) for p in d.iterdir() if p.is_file()), damaged)
        self.assertEqual(self.pointer()['build_id'], r2['build_id'])
        self.assertEqual(build.validate_build(self.out / r2['build_id'], expect_id=r2['build_id']), [])
        self.assertEqual(self.build()['status'], 'current')
        self.assertEqual(self.build()['build_id'], r2['build_id'])
        return before, r, r2

    def test_missing_slot_json(self):
        self.damage_and_rebuild(lambda d: (d / 'lower_arm.l.json').unlink())

    def test_missing_glb(self):
        self.damage_and_rebuild(lambda d: (d / 'lower_arm.r.glb').unlink())

    def test_empty_slot_map(self):
        def damage(d):
            rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
            rec['slots'] = {}
            (d / 'build.json').write_text(json.dumps(rec), encoding='utf-8')
            ptr = self.out / 'current_0p2.json'
            ptr.write_text(json.dumps(rec), encoding='utf-8')
        self.damage_and_rebuild(damage)

    def test_glb_truncated_before_its_binary_data(self):
        def damage(d):
            write_glb(d / 'lower_arm.l.glb', 10, trunc_bin=True)
        self.damage_and_rebuild(damage)

    def test_glb_with_wrong_length_field(self):
        def damage(d):
            b = (d / 'lower_arm.l.glb').read_bytes()
            (d / 'lower_arm.l.glb').write_bytes(b[:-40])
        self.damage_and_rebuild(damage)

    def test_missing_build_json(self):
        self.damage_and_rebuild(lambda d: (d / 'build.json').unlink())

    def test_second_recovery_gets_the_next_id(self):
        before, r, r2 = self.damage_and_rebuild(lambda d: (d / 'lower_arm.l.json').unlink())
        (self.out / r2['build_id'] / 'lower_arm.r.json').unlink()
        r3 = self.build()
        self.assertEqual((r3['status'], r3['build_id']), ('ok', r['build_id'] + '-r2'))

    def test_valid_existing_folder_is_republished_from_its_own_build_json(self):
        r = self.build()
        (self.out / 'current_0p2.json').unlink()                                                # the pointer is lost (crash after the rename)
        calls = self.stub.calls
        r2 = self.build()
        self.assertEqual((r2['status'], r2['build_id'], self.stub.calls), ('current', r['build_id'], calls))   # adopted from build.json, nothing built
        self.assertEqual(self.pointer()['build_id'], r['build_id'])
        self.assertEqual(self.pointer()['time'], r['time'])                                    # the retained build.json, not new metadata
        self.assertEqual(self.attempts(), [])

    def test_damaged_pointer_is_repaired_from_build_json(self):
        r = self.build()
        ptr = self.out / 'current_0p2.json'
        good = json.loads(ptr.read_text(encoding='utf-8'))
        for damaged in (dict(good, slots={}), dict(good, required=['lower_arm.r']), dict(good, warnings=['copied from elsewhere'])):
            ptr.write_text(json.dumps(damaged), encoding='utf-8')
            calls = self.stub.calls
            r2 = self.build()
            self.assertEqual((r2['status'], r2['build_id'], self.stub.calls), ('current', r['build_id'], calls), damaged)
            self.assertEqual(json.loads(ptr.read_text(encoding='utf-8')), good)              # the pointer is the build's own build.json again

    def test_expected_source_digest(self):
        glb = self.mod / 'reduced' / 'lod_error_0p2.glb'
        sha = build._sha256(glb)
        with self.assertRaises(ValueError):
            build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256='xyz')
        f = build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256='0' * 64)
        self.assertEqual(f['status'], 'failed')
        self.assertIn('source changed', f['error'])
        self.assertFalse(f.get('retryable'))
        self.assertEqual(self.stub.calls, 0)
        self.assertFalse((self.out / 'current_0p2.json').exists())
        # the file changes WHILE the build runs: refused under the publish lock, nothing published
        self.stub.hook = lambda: glb.write_bytes(b'another approved LOD')
        f = build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256=sha)
        self.assertEqual(f['status'], 'failed')
        self.assertIn('source changed', f['error'])
        self.assertFalse((self.out / 'current_0p2.json').exists())
        self.assertEqual(self.attempts(), [])
        self.stub.hook = None
        ok = build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256=build._sha256(glb))
        self.assertEqual(ok['status'], 'ok', ok.get('error'))
        self.assertEqual(build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256=build._sha256(glb))['status'], 'current')

    def test_slot_digests_are_recorded_and_a_zero_byte_slot_is_invalid(self):
        """Re-check R3: build.json (= the pointer) records size + sha256 per slot GLB; a slot truncated to zero bytes (or a build without digests)
        is invalid, never 'current', and the next build publishes a fresh -r1 generation."""
        r = self.build()
        for k, entry in r['slots'].items():
            g = self.out / r['build_id'] / f'{k}.glb'
            self.assertEqual((entry['size'], entry['sha256']), (g.stat().st_size, build._sha256(g)))
        self.assertEqual(self.pointer(), json.loads((self.out / r['build_id'] / 'build.json').read_text(encoding='utf-8')))
        (self.out / r['build_id'] / 'lower_arm.l.glb').write_bytes(b'')
        self.assertTrue(any('lower_arm.l' in p and 'size 0' in p for p in build.validate_build(self.out / r['build_id'])))
        r2 = self.build()
        self.assertEqual((r2['status'], r2['build_id']), ('ok', r['build_id'] + '-r1'))
        # a build from before the digests were recorded: invalid as well (rebuilt, never adopted)
        d = self.out / r2['build_id']
        rec = json.loads((d / 'build.json').read_text(encoding='utf-8'))
        for entry in rec['slots'].values():
            entry.pop('sha256')
            entry.pop('size')
        (d / 'build.json').write_text(json.dumps(rec), encoding='utf-8')
        (self.out / 'current_0p2.json').write_text(json.dumps(rec), encoding='utf-8')
        self.assertTrue(any('no recorded size / sha256' in p for p in build.validate_build(d)))
        self.assertEqual(build.validate_build(d, digests=False), [])
        self.assertEqual(self.build()['build_id'], r['build_id'] + '-r2')

    def test_damaged_pointer_naming_a_valid_newer_generation_is_repaired_to_it(self):
        """Re-check R9: the generation the damaged pointer names is tried first; a repair never rewinds to the older base id."""
        r = self.build()
        r2 = self.build(force=True)                                                          # a valid second generation of the same fingerprint
        self.assertEqual(r2['build_id'], r['build_id'] + '-r1')
        ptr = self.out / 'current_0p2.json'
        good = json.loads(ptr.read_text(encoding='utf-8'))
        self.assertEqual(good['build_id'], r2['build_id'])
        ptr.write_text(json.dumps(dict(good, warnings=['damaged copy'])), encoding='utf-8')
        calls = self.stub.calls
        r3 = self.build()
        self.assertEqual((r3['status'], r3['build_id'], self.stub.calls), ('current', r2['build_id'], calls))
        self.assertEqual(json.loads(ptr.read_text(encoding='utf-8')), good)
        # a pointer naming nothing usable: the NEWEST valid generation, not the oldest
        ptr.write_text('{broken', encoding='utf-8')
        self.assertEqual(self.build()['build_id'], r2['build_id'])

    def test_a_source_change_during_pointer_repair_is_refused(self):
        """Re-check R9 (the reviewer's reproduction): the source is checked, then changes before the fingerprint is taken; a published build of the
        NEW source exists and the pointer is damaged. The repair rechecks the digest under the publish lock: 'source changed', nothing adopted."""
        glb = self.mod / 'reduced' / 'lod_error_0p2.glb'
        source_a = glb.read_bytes()
        sha_a = build._sha256(glb)
        self.assertEqual(self.build()['status'], 'ok')
        glb.write_bytes(b'source B')
        r_b = self.build()
        self.assertEqual(r_b['status'], 'ok')
        ptr = self.out / 'current_0p2.json'
        ptr.write_text('{"damaged": true}', encoding='utf-8')
        glb.write_bytes(source_a)
        real_fp = build.fingerprint_module

        def racing_fp(module_dir, lod):
            glb.write_bytes(b'source B')                                                    # the source changes right after the first check
            return real_fp(module_dir, lod)
        build.fingerprint_module = racing_fp
        try:
            calls = self.stub.calls
            res = build.build_module(self.mod, '0p2', self.out, gpu=False, expect_source_sha256=sha_a)
        finally:
            build.fingerprint_module = real_fp
        self.assertEqual(res['status'], 'failed')
        self.assertIn('source changed', res['error'])
        self.assertEqual(self.stub.calls, calls)
        self.assertEqual(ptr.read_text(encoding='utf-8'), '{"damaged": true}')                # nothing was adopted / repaired

    def test_glb_checker(self):
        good = self.tmp / 'g.glb'
        write_glb(good, 6)
        self.assertEqual(build.check_glb(good, True)[0], [])
        self.assertEqual(build.check_glb(good, True)[1]['faces'], 6)
        self.assertEqual(build.check_glb(self.tmp / 'nope.glb')[0][0][:10], 'unreadable')
        write_glb(good, 6, morph=False)
        self.assertIn("no morph target 'fill'", build.check_glb(good, True)[0])
        self.assertEqual(build.check_glb(good, False)[0], [])
        for cut in (5, 19, 30, 200):
            good.write_bytes(good.read_bytes()[:cut])
            self.assertTrue(build.check_glb(good)[0])
            write_glb(good, 6, morph=False)
        write_glb(good, 6, trunc_bin=True)
        self.assertTrue(build.check_glb(good)[0])


class ConcurrencyTest(Base):
    def run_workers(self, *cfgs):
        procs = [self.spawn(**c) for c in cfgs]
        outs = [p.communicate(timeout=240) for p in procs]
        for p, (o, e) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, e[-1500:])
        return [last_json(o) for o, _ in outs]

    def test_different_lods_publish_independently(self):
        a, b = self.run_workers({'lod': '0p2', 'delay': 1.0}, {'lod': '0p4', 'delay': 0.2})
        self.assertEqual((a['status'], b['status']), ('ok', 'ok'), (a.get('error'), b.get('error')))
        self.assertEqual((self.pointer('0p2')['build_id'], self.pointer('0p4')['build_id']), (a['build_id'], b['build_id']))
        self.assertFalse((self.out / 'last_failure.json').exists())
        self.assertEqual(self.attempts(), [])

    def test_same_lod_same_inputs_one_build_one_adopter(self):
        a, b = self.run_workers({'delay': 1.0}, {'delay': 1.0})
        self.assertEqual(sorted((a['status'], b['status'])), ['current', 'ok'], (a.get('error'), b.get('error')))
        self.assertEqual(a['build_id'], b['build_id'])
        self.assertEqual([p.name for p in self.out.iterdir() if p.is_dir()], [a['build_id']])
        self.assertFalse((self.out / 'last_failure.json').exists())                          # the loser did not record a failure
        self.assertEqual(self.pointer()['build_id'], a['build_id'])
        self.assertEqual(self.attempts(), [])

    def test_older_worker_cannot_replace_the_newer_selection(self):
        slow = self.spawn(delay=3.0)                                                          # starts with the old inputs ...
        for _ in range(300):                                                                  # (wait until it is building: its fingerprint is taken)
            if self.out.is_dir() and self.attempts():
                break
            time.sleep(0.1)
        (self.mod / 'fit' / 'align.json').write_text('{"b": "newer"}', encoding='utf-8')     # ... the inputs change ...
        fast = self.spawn(delay=0.0)                                                          # ... a newer worker publishes first
        fo, fe = fast.communicate(timeout=240)
        so, se = slow.communicate(timeout=240)
        f, s = last_json(fo), last_json(so)
        self.assertEqual(f['status'], 'ok', fe[-800:])
        self.assertEqual(s['status'], 'failed', se[-800:])
        self.assertIn('inputs changed during build', s['error'])
        self.assertTrue(s.get('retryable'))
        self.assertEqual(self.pointer()['build_id'], f['build_id'])                           # the pointer is the winner's, untouched by the loser
        self.assertFalse((self.out / 'last_failure.json').exists())                          # and so is the failure record
        self.assertEqual([p.name for p in self.out.iterdir() if p.is_dir()], [f['build_id']])
        self.assertEqual(self.attempts(), [])

    def test_inputs_changed_during_the_build_in_process(self):
        before = self.build()
        (self.mod / 'fit' / 'align.json').write_text('{"b": 11}', encoding='utf-8')
        ptr_before = (self.out / 'current_0p2.json').read_text(encoding='utf-8')
        self.stub.hook = lambda: (self.mod / 'fit' / 'align.json').write_text('{"b": 12}', encoding='utf-8')
        r = self.build()
        self.assertEqual(r['status'], 'failed')
        self.assertIn('inputs changed during build', r['error'])
        self.assertTrue(r['retryable'])
        self.assertEqual(r['previous_build'], before['build_id'])
        self.assertEqual((self.out / 'current_0p2.json').read_text(encoding='utf-8'), ptr_before)
        self.assertFalse((self.out / 'last_failure.json').exists())
        self.assertEqual(self.attempts(), [])
        self.stub.hook = None
        self.assertEqual(self.build()['status'], 'ok')                                         # retrying works

    def test_publish_lock_is_exclusive_across_processes(self):
        self.out.mkdir()
        code = ('import sys,time; sys.path.insert(0, sys.argv[1]); import build; from pathlib import Path\n'
                'with build._publish_lock(Path(sys.argv[2])):\n    print("held", flush=True); time.sleep(2.0)\n')
        p = subprocess.Popen([sys.executable, '-c', code, str(HERE), str(self.out)], stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            with build._publish_lock(self.out, timeout=0.5):
                pass
        self.assertGreater(time.monotonic() - t0, 0.4)
        p.wait(timeout=30)
        p.stdout.close()
        with build._publish_lock(self.out, timeout=5.0):                                       # released when the holder ended
            pass


class MirrorTest(Base):
    """The Mirror choice of an outfit unit (user 2026-11-29): part of the fingerprint and the build id, passed to the layer code, recorded;
    without a choice NOTHING changes (same fingerprint, the layer code is called exactly as before, no `mirror` key)."""

    def setUp(self):
        super().setUp()
        self.mod = make_module(self.tmp, set_name='set_o', kind='outfit')
        self.stub.module = 'outfit'
        self.stub.expected = ['outfit']                               # (the fake human_male has no legs: one layer)

    def test_fingerprint(self):
        plain = build.fingerprint_module(self.mod, '0p2')
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', None), plain)
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', 'none'), plain)        # None / 'none': the fingerprint it always had
        left = build.fingerprint_module(self.mod, '0p2', 'left:1.0')
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', {'side': 'left', 'snap': 1.0}), left)
        self.assertEqual(len({plain, left, build.fingerprint_module(self.mod, '0p2', 'right:1.0'),
                              build.fingerprint_module(self.mod, '0p2', 'left:0.5')}), 4)   # side and snap are both part of it
        self.assertEqual(build.mirror_spec('left'), 'left:1.0')                             # the default snap
        self.assertIsNone(build.mirror_spec(None))
        for bad in ('up', 'left:9', 'left:x'):
            with self.assertRaises(ValueError):
                build.mirror_spec(bad)

    def test_unmirrored_build_is_what_it_was(self):
        res = self.build()
        self.assertEqual(res['status'], 'ok', res)
        self.assertEqual(self.stub.mirror_seen, ['not passed'])                             # layers.module_layers(mod, lod, out) as before
        self.assertNotIn('mirror', res)
        self.assertNotIn('mirror', res['metrics'])
        self.assertEqual(res['fingerprint'], build.fingerprint_module(self.mod, '0p2'))
        self.assertEqual(self.build(mirror='none')['status'], 'current')                    # 'none' is the same build

    def test_hand_join_is_part_of_the_spec_and_the_build(self):
        """The hand join of Left (user 2026-11-29): 'left:1.0' = wrist (existing choices keep their spec, fingerprint and build id), 'left:1.0:elbow' /
        ':mirrored' are other builds; Right has none (the join is ignored, it is the same build)."""
        fp = lambda spec: build.fingerprint_module(self.mod, '0p2', spec)   # noqa: E731
        self.assertEqual(fp('left:1.0:wrist'), fp('left:1.0'))
        self.assertEqual(fp({'side': 'left', 'snap': 1.0, 'hand_join': 'wrist'}), fp('left:1.0'))
        self.assertEqual(fp({'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'}), fp('left:1.0:elbow'))
        self.assertEqual(len({fp('left:1.0'), fp('left:1.0:elbow'), fp('left:1.0:mirrored'), fp('right:1.0')}), 4)
        self.assertEqual(fp('right:1.0:elbow'), fp('right:1.0'))
        self.assertEqual((build.mirror_spec('left:1.0:elbow'), build.mirror_spec('left::mirrored'), build.mirror_spec('left:1.0:wrist')),
                         ('left:1.0:elbow', 'left:1.0:mirrored', 'left:1.0'))
        with self.assertRaises(ValueError):
            build.mirror_spec('left:1.0:knee')
        wrist = self.build(mirror='left:1.0')
        elbow = self.build(mirror='left:1.0:elbow')
        self.assertEqual((elbow['status'], elbow['mirror']), ('ok', 'left:1.0:elbow'))
        self.assertEqual(self.stub.mirror_seen[-1], {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})
        self.assertEqual(elbow['metrics']['mirror']['hand_join'], 'elbow')
        self.assertNotEqual(elbow['build_id'], wrist['build_id'])
        self.assertEqual(self.build(mirror='left:1.0:mirrored')['mirror'], 'left:1.0:mirrored')
        self.assertEqual(self.build(mirror='left:1.0')['status'], 'current')              # the wrist build is adopted again
        right = self.build(mirror='right:1.0')
        self.assertIsNone(right['metrics']['mirror']['hand_join'])                         # Right: no hand join
        self.assertEqual(self.build(mirror='right:1.0:elbow')['status'], 'current')        # (ignored: the same build)
        (self.mod / 'mirror_choice.json').write_text(json.dumps({'mirror': 'left', 'snap': 1.0, 'hand_join': 'elbow'}))
        self.assertEqual(build.mirror_choice(self.mod), {'side': 'left', 'snap': 1.0, 'hand_join': 'elbow'})
        self.assertEqual(build.mirror_spec(build.mirror_choice(self.mod)), 'left:1.0:elbow')

    def test_mirrored_build_is_another_build(self):
        plain = self.build()
        res = self.build(mirror='left:0.5')
        self.assertEqual(res['status'], 'ok', res)
        self.assertEqual(self.stub.mirror_seen[-1], {'side': 'left', 'snap': 0.5})
        self.assertEqual((res['mirror'], res['metrics']['mirror']['side'], res['metrics']['mirror']['snap']), ('left:0.5', 'left', 0.5))
        self.assertNotEqual(res['build_id'], plain['build_id'])
        self.assertEqual(res['fingerprint'], build.fingerprint_module(self.mod, '0p2', 'left:0.5'))
        self.assertEqual(build.validate_build(self.out / res['build_id'], fp=res['fingerprint']), [])
        self.assertEqual(json.loads((self.out / 'current_0p2.json').read_text())['build_id'], res['build_id'])
        self.assertTrue((self.out / plain['build_id'] / 'build.json').is_file())           # the unmirrored build is never touched
        self.assertEqual(self.build(mirror='left:0.5')['status'], 'current')
        calls = self.stub.calls
        self.assertEqual(self.build(mirror={'side': 'left', 'snap': 0.5})['status'], 'current')
        self.assertEqual(self.stub.calls, calls)
        other = self.build(mirror='right:0.5')                                              # another side: built again
        self.assertEqual((other['status'], other['mirror']), ('ok', 'right:0.5'))
        self.assertNotEqual(other['build_id'], res['build_id'])
        back = self.build()                                                                 # back to None: the first build is adopted again
        self.assertEqual((back['status'], back['build_id']), ('current', plain['build_id']))

    def test_only_outfits_and_good_specs(self):
        armour = make_module(self.tmp, set_name='set_a2')
        self.stub.module, self.stub.expected = 'right_gauntlet_boot', ['lower_arm.r', 'lower_arm.l']
        res = build.build_module(armour, '0p2', self.tmp / 'out2', gpu=False, mirror='left')
        self.assertEqual(res['status'], 'failed')
        self.assertIn('outfit modules only', res['error'])
        self.assertEqual(self.stub.calls, 0)
        with self.assertRaises(ValueError):
            self.build(mirror='sideways')

    def test_saved_choice_of_a_module_folder(self):
        self.assertIsNone(build.mirror_choice(self.mod))
        (self.mod / 'mirror_choice.json').write_text(json.dumps({'mirror': 'right', 'snap': 1.5}))
        self.assertEqual(build.mirror_choice(self.mod), {'side': 'right', 'snap': 1.5})
        self.assertEqual(build.mirror_spec(build.mirror_choice(self.mod)), 'right:1.5')
        armour = make_module(self.tmp, set_name='set_a3')
        (armour / 'mirror_choice.json').write_text(json.dumps({'mirror': 'right', 'snap': 1.5}))
        self.assertIsNone(build.mirror_choice(armour))                                      # only outfits have the choice

    def test_cli(self):
        cli = CliTest.run_cli
        code, res, p = cli(self, 'module', str(self.mod), '--lod', '0p2', '--out', str(self.out), '--cpu', '--mirror', 'sideways')
        self.assertEqual((code, res['status']), (1, 'failed'), p.stderr[-300:])
        self.assertIn('mirror must be none, left or right', res['error'])


class ArmAlignTest(Base):
    """The hand-aligned variant build of an unmirrored outfit unit (user 2026-12-10, `arm_align='hand'`): its own fingerprint, build id,
    pointer and failure file BESIDE the unit's normal build, which it never replaces or touches; without the option nothing changes."""

    def setUp(self):
        super().setUp()
        self.mod = make_module(self.tmp, set_name='set_o', kind='outfit')
        self.stub.module = 'outfit'
        self.stub.expected = ['outfit']

    def test_fingerprint_and_names(self):
        plain = build.fingerprint_module(self.mod, '0p2')
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', arm_align=None), plain)
        self.assertEqual(build.fingerprint_module(self.mod, '0p2', arm_align='none'), plain)   # no option: the fingerprint it always had
        hand = build.fingerprint_module(self.mod, '0p2', arm_align='hand')
        self.assertNotEqual(hand, plain)
        self.assertEqual((build.variant_tag('0p2'), build.variant_tag('0p2', 'hand')), ('0p2', '0p2__hand'))
        self.assertEqual((build.pointer_name('0p2'), build.pointer_name('0p2__hand')), ('current_0p2.json', 'current_0p2__hand.json'))
        self.assertEqual((build.failure_name('0p2'), build.failure_name('0p2__hand')), ('last_failure.json', 'last_failure__hand.json'))
        self.assertIsNone(build.arm_align_spec(None))
        with self.assertRaises(ValueError):
            build.arm_align_spec('wrist')
        with self.assertRaises(ValueError):
            self.build(arm_align='wrist')

    def test_the_variant_is_published_beside_the_normal_build(self):
        plain = self.build()
        self.assertEqual((plain['status'], self.stub.arm_align_seen), ('ok', ['not passed']))  # the layer code is called exactly as before
        self.assertNotIn('arm_align', plain)
        normal_pointer = (self.out / 'current_0p2.json').read_bytes()
        res = self.build(arm_align='hand')
        self.assertEqual((res['status'], res['arm_align']), ('ok', 'hand'), res)
        self.assertEqual(self.stub.arm_align_seen[-1], 'hand')
        self.assertEqual(self.stub.mirror_seen[-1], 'not passed')
        self.assertTrue(res['build_id'].startswith('0p2__hand-'), res['build_id'])
        self.assertEqual(res['fingerprint'], build.fingerprint_module(self.mod, '0p2', arm_align='hand'))
        self.assertEqual(build.validate_build(self.out / res['build_id'], fp=res['fingerprint']), [])
        # its own pointer; the normal one is byte for byte what it was, and its build folder is still there
        self.assertEqual(self.pointer('0p2__hand')['build_id'], res['build_id'])
        self.assertEqual(self.pointer('0p2__hand')['arm_align'], 'hand')
        self.assertEqual((self.out / 'current_0p2.json').read_bytes(), normal_pointer)
        self.assertTrue((self.out / plain['build_id'] / 'build.json').is_file())
        self.assertNotIn('arm_align', json.loads((self.out / plain['build_id'] / 'build.json').read_text(encoding='utf-8')))
        # each is current on its own: nothing is built again in either order
        calls = self.stub.calls
        self.assertEqual(self.build(arm_align='hand')['status'], 'current')
        self.assertEqual((self.build()['status'], self.build()['build_id']), ('current', plain['build_id']))
        self.assertEqual(self.stub.calls, calls)
        # a forced normal build leaves the variant alone, and the other way round
        again = self.build(force=True)
        self.assertEqual(again['status'], 'ok')
        self.assertEqual(self.pointer('0p2__hand')['build_id'], res['build_id'])

    def test_a_failed_variant_never_touches_the_normal_build(self):
        plain = self.build()
        self.stub.mode = 'raise'
        res = self.build(arm_align='hand')
        self.assertEqual(res['status'], 'failed')
        self.assertFalse((self.out / 'current_0p2__hand.json').exists())
        self.assertTrue((self.out / 'last_failure__hand.json').is_file())                       # its own failure file
        self.assertFalse((self.out / 'last_failure.json').exists())
        self.assertEqual(self.pointer()['build_id'], plain['build_id'])
        self.stub.mode = 'ok'
        self.assertEqual(self.build(arm_align='hand')['status'], 'ok')
        self.assertFalse((self.out / 'last_failure__hand.json').exists())                       # (cleared by the success, like last_failure.json)

    def test_outfit_only_and_works_with_mirror(self):
        armour = make_module(self.tmp, set_name='set_a2')
        self.stub.module, self.stub.expected = 'right_gauntlet_boot', ['lower_arm.r', 'lower_arm.l']
        res = build.build_module(armour, '0p2', self.tmp / 'out2', gpu=False, arm_align='hand')
        self.assertEqual(res['status'], 'failed')
        self.assertIn('outfit modules only', res['error'])
        self.assertEqual(self.stub.calls, 0)
        # Mirrored outfits support arm_align='hand' beside their normal mirrored build
        self.stub.module, self.stub.expected = 'outfit', ['outfit']
        plain_m = self.build(mirror='left:1.0:mirrored')
        self.assertEqual(plain_m['status'], 'ok', plain_m)
        hand_m = self.build(arm_align='hand', mirror='left:1.0:mirrored')
        self.assertEqual((hand_m['status'], hand_m['arm_align'], hand_m['mirror']), ('ok', 'hand', 'left:1.0:mirrored'), hand_m)
        self.assertEqual(self.stub.arm_align_seen[-1], 'hand')
        self.assertEqual(self.stub.mirror_seen[-1]['side'], 'left')
        self.assertEqual(hand_m['fingerprint'], build.fingerprint_module(self.mod, '0p2', mirror='left:1.0:mirrored', arm_align='hand'))
        self.assertNotEqual(hand_m['fingerprint'], plain_m['fingerprint'])
        self.assertEqual(self.pointer('0p2__hand')['build_id'], hand_m['build_id'])
        self.assertEqual(self.pointer('0p2')['build_id'], plain_m['build_id'])

    def test_cli(self):
        cli = CliTest.run_cli
        code, res, p = cli(self, 'module', str(self.mod), '--lod', '0p2', '--out', str(self.out), '--cpu', '--arm-align', 'wrist')
        self.assertEqual((code, res['status']), (1, 'failed'), p.stderr[-300:])
        self.assertIn('arm_align must be one of', res['error'])


class StitchTest(Base):
    """The stitch method of the limb pieces (user 2026-12-11, `stitch=`): 'weld' / None is the build exactly as before (the same fingerprint,
    the layer code called without the argument, no `stitch` in the record); another method has its own fingerprint and is recorded."""

    def test_fingerprint(self):
        plain = build.fingerprint_module(self.mod, '0p2')
        for same in (None, 'weld', 'none', ''):
            self.assertEqual(build.fingerprint_module(self.mod, '0p2', stitch=same), plain)
        fps = {m: build.fingerprint_module(self.mod, '0p2', stitch=m) for m in ('strip', 'socket', 'garment')}
        self.assertEqual(len({plain, *fps.values()}), 4)
        self.assertEqual(build.STITCH_METHODS, ('weld', 'strip', 'socket', 'garment'))
        self.assertIsNone(build.stitch_spec('weld'))
        with self.assertRaises(ValueError):
            build.stitch_spec('glue')
        with self.assertRaises(ValueError):
            self.build(stitch='glue')

    def test_weld_is_the_build_as_before_and_a_method_is_recorded(self):
        plain = self.build()
        again = self.build(stitch='weld', force=True)
        self.assertEqual((plain['status'], again['status'], self.stub.stitch_seen), ('ok', 'ok', ['not passed', 'not passed']))
        self.assertEqual(again['fingerprint'], plain['fingerprint'])
        self.assertNotIn('stitch', plain)
        self.assertNotIn('stitch', plain['metrics'])
        out2 = self.tmp / 'scratch'
        res = build.build_module(self.mod, '0p2', out2, gpu=False, stitch='strip')
        self.assertEqual((res['status'], res['stitch'], self.stub.stitch_seen[-1]), ('ok', 'strip', 'strip'), res)
        self.assertEqual(res['fingerprint'], build.fingerprint_module(self.mod, '0p2', stitch='strip'))
        self.assertNotEqual(res['fingerprint'], plain['fingerprint'])
        self.assertEqual(sorted(res['metrics']['stitch']), ['lower_arm.l', 'lower_arm.r'])
        self.assertEqual(res['metrics']['stitch']['lower_arm.r']['method'], 'strip')
        self.assertEqual(build.validate_build(out2 / res['build_id'], fp=res['fingerprint']), [])
        self.assertEqual(build.build_module(self.mod, '0p2', out2, gpu=False, stitch='strip')['status'], 'current')

    def test_not_for_body_armour(self):
        armour = make_module(self.tmp, set_name='set_b', kind='body_armor')
        self.stub.module, self.stub.expected = 'body_armor', ['torso']
        res = build.build_module(armour, '0p2', self.tmp / 'out2', gpu=False, stitch='socket')
        self.assertEqual(res['status'], 'failed')
        self.assertIn('limb pieces only', res['error'])
        self.assertEqual(self.stub.calls, 0)

    def test_cli(self):
        cli = CliTest.run_cli
        code, res, p = cli(self, 'module', str(self.mod), '--lod', '0p2', '--out', str(self.out), '--cpu', '--stitch', 'glue')
        self.assertEqual((code, res['status']), (1, 'failed'), p.stderr[-300:])
        self.assertIn('stitch must be one of', res['error'])


class CliTest(Base):
    def run_cli(self, *args):
        p = subprocess.run([sys.executable, str(HERE / 'build.py'), *args], capture_output=True, text=True, cwd=str(self.tmp), timeout=120)
        return p.returncode, (last_json(p.stdout) if p.stdout.strip() else None), p

    def assertFailed(self, args, text=None):
        code, res, p = self.run_cli(*args)
        self.assertEqual(code, 1, (args, p.stdout, p.stderr[-500:]))
        self.assertIsNotNone(res, (args, p.stderr[-500:]))
        self.assertEqual(res['status'], 'failed')
        if text:
            self.assertIn(text, res['error'])
        return res

    def test_help_from_any_cwd(self):
        p = subprocess.run([sys.executable, str(HERE / 'build.py'), '--help'], capture_output=True, text=True, cwd=str(self.tmp))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('module', p.stdout)

    def test_every_failure_path_prints_json_and_exits_1(self):
        self.assertFailed([], 'argument error')                                                       # no sub-command
        self.assertFailed(['module'], 'argument error')                                              # missing arguments
        self.assertFailed(['module', str(self.mod), '--lod', '0p3'], 'argument error')              # invalid lod
        self.assertFailed(['bare'], 'argument error')
        self.assertFailed(['parity'], 'argument error')
        self.assertFailed(['nonsense'], 'argument error')
        self.assertFailed(['module', str(self.tmp / 'missing'), '--lod', '0p2'], 'module dir not found')
        self.assertFailed(['bare', '../escape'], 'invalid race')
        self.assertFailed(['bare', 'nobody'], 'missing game body cache')
        self.assertFailed(['module', str(self.mod), '--lod', '0p2', '--expect-source-sha256', 'nothex'], 'expect_source_sha256')
        occupied = self.tmp / 'occupied'
        occupied.write_text('x', encoding='utf-8')
        res = self.assertFailed(['module', str(self.mod), '--lod', '0p2', '--out', str(occupied)])    # the output path is a file (also: no game body cache here)
        self.assertTrue(res['error'])
        self.assertFailed(['parity', str(self.tmp / 'r'), 'set', str(self.tmp / 'n')], 'reference folder not found')

    def test_failure_names_the_previous_build(self):
        r = self.build('0p2')
        self.assertEqual(r['status'], 'ok')
        (self.mod / 'reduced' / 'lod_error_0p2.glb').unlink()
        res = self.assertFailed(['module', str(self.mod), '--lod', '0p2', '--out', str(self.out)], 'lod_error_0p2.glb')
        self.assertEqual(res['previous_build'], r['build_id'])

    def test_occupied_output_path_with_valid_inputs(self):
        (self.tmp / 'rootdir').mkdir()
        occupied = self.tmp / 'occ2'
        occupied.write_text('x', encoding='utf-8')
        mod = self.mod
        code = ('import sys, json; sys.path.insert(0, sys.argv[1]); import build, test_build; from pathlib import Path\n'
                'build.BASE_CACHE = Path(sys.argv[2]); sys.modules["layers"] = test_build.StubLayers()\n'
                'sys.exit(build.main(["module", sys.argv[3], "--lod", "0p2", "--out", sys.argv[4], "--cpu"]))')
        p = subprocess.run([sys.executable, '-c', code, str(HERE), str(self.bases), str(mod), str(occupied)], capture_output=True, text=True, cwd=str(self.tmp), timeout=120)
        self.assertEqual(p.returncode, 1, p.stderr[-800:])
        res = last_json(p.stdout)
        self.assertEqual(res['status'], 'failed')
        self.assertIn('output folder', res['error'])


class ParityTest(Base):
    def setUp(self):
        super().setUp()
        self.ref = self.tmp / 'ref'
        self.ref.mkdir()
        self.stub.expected = ['lower_arm.r', 'lower_arm.l']

    def prepare(self):
        """A published stub build and a matching reference folder (<slot>__<set>.glb / .json)."""
        r = self.build()
        self.assertEqual(r['status'], 'ok')
        for k in r['slots']:
            shutil.copy(self.out / r['build_id'] / f'{k}.glb', self.ref / f'{k}__s.glb')
            (self.ref / f'{k}__s.json').write_text(json.dumps({'notes': {'a': 1.0}, 'mirrored_from_right': k.endswith('.l')}), encoding='utf-8')
            (self.out / r['build_id'] / f'{k}.json').write_text(json.dumps({'notes': {'a': 1.0}, 'mirrored_from_right': k.endswith('.l')}), encoding='utf-8')
        return r

    def test_identical_passes(self):
        r = self.prepare()
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual((p['status'], p['problems']), ('ok', []))
        self.assertEqual(sorted(p['slots']), ['lower_arm.l', 'lower_arm.r'])
        s = p['slots']['lower_arm.r']
        self.assertEqual((s['faces_matched'], s['tie_break_faces'], s['role_diff_faces'], s['colour_diff_faces']), (True, 0, 0, 0))
        self.assertEqual(max(s['w0_max_mm'], s['w1_max_mm']), 0.0)
        self.assertEqual(build.parity(self.ref, 's', self.out / r['build_id'])['status'], 'ok')   # a build folder works too

    def test_missing_inputs_fail(self):
        self.prepare()
        for args in ((self.ref, 's', self.tmp / 'nowhere'), (self.tmp / 'noref', 's', self.out), (self.ref, 's', self.tmp)):
            p = build.parity(*args)
            self.assertEqual(p['status'], 'failed', args)
            self.assertTrue(p['problems'])
        (self.ref / 'lower_arm.l__s.glb').unlink()                                                # a required slot without reference
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['status'], 'failed')
        self.assertTrue(any('lower_arm.l' in x for x in p['problems']))

    def test_missing_and_extra_slots_fail(self):
        r = self.prepare()
        (self.out / r['build_id'] / 'lower_arm.l.glb').unlink()
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['status'], 'failed')
        self.assertTrue(any('not in the build' in x for x in p['problems']))
        write_glb(self.out / r['build_id'] / 'lower_leg.r.glb', 3)
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertTrue(any('lower_leg.r is in the build but not in the reference' in x for x in p['problems']))

    def test_reversed_winding_fails(self):
        r = self.prepare()
        rev = self.out / r['build_id'] / 'lower_arm.r.glb'
        V, F, M = build._read_glb(rev)
        tris = V[F][:, ::-1]                                                                      # corner order reversed: same corners, other winding
        tris_gl = np.stack([tris[..., 0], tris[..., 2], -tris[..., 1]], axis=-1)                 # back to glTF Y-up
        write_glb(rev, tris=tris_gl, names=list(M))
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['status'], 'failed')
        self.assertFalse(p['slots']['lower_arm.r']['faces_matched'])

    def test_changed_colours_fail(self):
        r = self.prepare()
        g = self.out / r['build_id'] / 'lower_arm.r.glb'
        V, F, M = build._read_glb(g)
        tris_gl = np.stack([V[F][..., 0], V[F][..., 2], -V[F][..., 1]], axis=-1)
        write_glb(g, tris=tris_gl, names=list(M), rgb={'primary': (1.0, 1.0, 1.0)})               # same names, other colour value
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['status'], 'failed')
        self.assertEqual(p['slots']['lower_arm.r']['colour_diff_faces'], 10)
        self.assertTrue(p['slots']['lower_arm.r']['roles_equal'])

    def test_tie_break_is_reported_separately_and_bounded(self):
        r = self.prepare()
        g = self.out / r['build_id'] / 'lower_arm.r.glb'
        V, F, M = build._read_glb(g)
        tris_gl = np.stack([V[F][..., 0], V[F][..., 2], -V[F][..., 1]], axis=-1)
        names = list(M)
        names[3] = 'accent:tripo'                                                                  # a garment-role vote that went the other way
        write_glb(g, tris=tris_gl, names=names)
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['tie_break'], {'lower_arm.r': 1})
        self.assertEqual((p['slots']['lower_arm.r']['role_diff_faces'], p['slots']['lower_arm.r']['colour_diff_faces']), (0, 0))
        self.assertEqual(p['status'], 'ok', p['problems'])
        names[4] = 'skin:tripo'                                                                    # skin <-> garment is a real difference
        write_glb(g, tris=tris_gl, names=names)
        p = build.parity(self.ref, 's', self.out, lod='0p2')
        self.assertEqual(p['status'], 'failed')
        self.assertEqual(p['slots']['lower_arm.r']['role_diff_faces'], 1)


class RealCodeTest(unittest.TestCase):
    """Checks of the real layer code, each in a subprocess (importing it loads body_fit / scipy; the stub tests must not see it)."""

    def run_py(self, code, env=None, timeout=300):
        e = dict(os.environ, **(env or {}))
        p = subprocess.run([sys.executable, '-c', code, str(HERE)], capture_output=True, text=True, env=e, timeout=timeout)
        self.assertEqual(p.returncode, 0, p.stderr[-2500:])
        return last_json(p.stdout)

    def test_inside_curve_on_concentric_spheres(self):
        """layers.inside_curve: a garment sphere 50 mm inside a sphere body whose Amount 100 lies 20 mm outside it (the radius grows 70 mm along
        the slider): the share more than D mm inside is 1 until 50 - 70 t <= D, then 0 (monotone), skin faces are not counted, no garment = None."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from scipy.spatial import ConvexHull
import layers as L
import geodiv as gd
n = 600
i = np.arange(n) + 0.5
phi, th = np.arccos(1 - 2 * i / n), np.pi * (1 + 5 ** 0.5) * i
U = np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)
F = ConvexHull(U).simplices
F = np.where((np.einsum('ij,ij->i', np.cross(U[F[:, 1]] - U[F[:, 0]], U[F[:, 2]] - U[F[:, 0]]), U[F].mean(1)) < 0)[:, None], F[:, [0, 2, 1]], F)
body = gd.bf.Body(U * 0.3 + [0, 0, 1], F, np.zeros(len(F), int), ['spine_01.x'])
class Lay:
    def __init__(self, V, F, role):
        self.V, self.F, self.role = V, F, role
role = np.array(['primary'] * len(F), dtype='<U10')
role[: len(F) // 4] = 'skin'
lay = Lay(U * 0.25 + [0, 0, 1], F, role)
res = L.inside_curve(lay, U * 0.32 + [0, 0, 1], body, gd)
none = L.inside_curve(Lay(lay.V, F, np.array(['skin'] * len(F))), None, body, gd)
print(json.dumps({'res': res, 'none': none}))
'''
        out = self.run_py(code)
        res = out['res']
        self.assertIsNone(out['none'])
        self.assertEqual((res['depth_mm'], len(res['curve']), res['samples']), (5, 21, 1500))
        self.assertEqual(res['curve'], res['curves']['5'])
        self.assertTrue(all(a >= b for a, b in zip(res['curve'], res['curve'][1:])), res['curve'])            # monotone
        for depth, edge in ((5, 45 / 70), (30, 20 / 70), (0, 50 / 70)):
            curve = res['curves'][str(depth)]
            for k, share in enumerate(curve):
                t = k / 20
                if t < edge - 0.04:
                    self.assertGreater(share, 0.95, (depth, t, curve))
                elif t > edge + 0.04:
                    self.assertLess(share, 0.05, (depth, t, curve))
        self.assertTrue(40 < res['p90_mm'][0] <= 50.5, res['p90_mm'])
        self.assertEqual(res['p90_mm'][-1], 0.0)                                                              # Amount 100: none inside
        self.assertAlmostEqual(res['garment_cm2'], 4 * np.pi * 25 ** 2 * 0.75, delta=4 * np.pi * 25 ** 2 * 0.1)   # (3/4 of the faces)

    def test_arm_fit_on_a_synthetic_arm(self):
        """geodiv.fit_outfit_arms on a synthetic T-posed body (a tube from hand to hand: torso, upper arms, forearms, hands): the generated right
        arm is turned 15 degrees down about the shoulder and 10 % short. After the fit the generated hand's area centre is on the game hand's (and
        the elbow on the game elbow), the torso away from the shoulder and the whole left arm (already in place) keep their exact coordinates, and
        no face turns over."""
        code = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
from shell_slots import Mesh
names = ['spine_01.x', 'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l']
xs = np.linspace(-0.9, 0.9, 73)                       # 25 mm rings
k = 12
ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
V = np.concatenate([np.stack([np.full(k, x), 0.05 * np.cos(ang), 1.4 + 0.05 * np.sin(ang)], 1) for x in xs])
F = []
for i in range(len(xs) - 1):
    for j in range(k):
        a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
        F += [(a, c, b), (b, c, d)]
F = np.array(F)
def part_of(x):
    s = 0 if x > 0 else 3
    ax = abs(x)
    return 0 if ax < 0.2 else s + 1 if ax < 0.5 else s + 2 if ax < 0.75 else s + 3
part = np.array([part_of(x) for x in V[F].mean(1)[:, 0]])
body = types.SimpleNamespace(V=V, F=F, part=part, part_names=names, H=1.0)
rig = {'arm_stretch.r': np.array([0.2, 0., 1.4]), 'arm_stretch.l': np.array([-0.2, 0., 1.4])}
W = V.copy()
r = W[:, 0] > 0.2
J0 = np.array([0.2, 0., 1.4])
t = np.radians(-15)
R = np.array([[np.cos(t), 0, -np.sin(t)], [0, 1, 0], [np.sin(t), 0, np.cos(t)]])
W[r] = J0 + ((W[r] - J0) * [0.9, 1, 1]) @ R.T
m = Mesh(W, F, ['skin'] * len(F), part, 'tripo')
before = m.V.copy()
notes = gd.fit_outfit_arms(m, body, rig)
hand = part == 3
c = lambda X, f: gd._area_centroid(X, F[f])
ab = lambda X: gd._joint(types.SimpleNamespace(V=X, F=F, part=part), set(F[part == 1].ravel()), set(F[part == 2].ravel()))
n0 = np.cross(before[F[:, 1]] - before[F[:, 0]], before[F[:, 2]] - before[F[:, 0]])
n1 = np.cross(m.V[F[:, 1]] - m.V[F[:, 0]], m.V[F[:, 2]] - m.V[F[:, 0]])
far = V[:, 0] < 0.12
print(json.dumps({'status': notes['status'], 'r': notes['sides']['r']['status'], 'l': notes['sides']['l']['status'],
                  'hand_before_mm': float(np.linalg.norm(c(before, hand) - c(V, hand)) * 1000), 'hand_after_mm': float(np.linalg.norm(c(m.V, hand) - c(V, hand)) * 1000),
                  'elbow_after_mm': float(np.linalg.norm(ab(m.V) - ab(V)) * 1000), 'far_same': bool((m.V[far] == before[far]).all()),
                  'turned': int(((n0 * n1).sum(1) < 0).sum()), 'upper': notes['sides']['r']['upper'], 'fore': notes['sides']['r']['fore'],
                  'reported': notes['sides']['r']['hand_offset_mm']}))
'''
        out = self.run_py(code)
        self.assertEqual((out['status'], out['r']), ('ok', 'ok'), out)
        self.assertEqual(out['l'], 'skipped')                                                   # already in place: not touched
        self.assertGreater(out['hand_before_mm'], 80)
        self.assertLess(out['hand_after_mm'], 2.0, out)
        self.assertLess(out['elbow_after_mm'], 6.0, out)
        self.assertTrue(out['far_same'])
        self.assertEqual(out['turned'], 0)
        self.assertAlmostEqual(out['upper']['angle_deg'], 15.0, delta=1.0)
        self.assertLess(out['reported']['after'], 2.0)

    def test_arm_fit_by_the_visible_hand(self):
        """geodiv.fit_outfit_arms(anchor='hand') (user 2026-12-10): the generated right arm is turned 15 degrees down and carries a WIDE SLEEVE
        END whose faces are labelled hand (a garment tube hanging below the hand). The normal fit puts the centre of everything labelled hand
        on the game hand, which leaves the bare hand off it; the hand anchor puts the bare hand there. An arm whose hand has no bare skin falls
        back to the normal fit for that side, with the reason, and gives exactly the normal fit's coordinates."""
        code = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
from shell_slots import Mesh
names = ['spine_01.x', 'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l']
k = 12
ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
def tube(xs, radius, dz=0.0):
    V = np.concatenate([np.stack([np.full(k, x), radius * np.cos(ang), 1.4 + dz + radius * np.sin(ang)], 1) for x in xs])
    F = []
    for i in range(len(xs) - 1):
        for j in range(k):
            a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
            F += [(a, c, b), (b, c, d)]
    return V, np.array(F)
def part_of(x):
    s = 0 if x > 0 else 3
    ax = abs(x)
    return 0 if ax < 0.2 else s + 1 if ax < 0.5 else s + 2 if ax < 0.75 else s + 3
V, F = tube(np.linspace(-0.9, 0.9, 73), 0.05)
part = np.array([part_of(x) for x in V[F].mean(1)[:, 0]])
body = types.SimpleNamespace(V=V, F=F, part=part, part_names=names, H=1.0)
rig = {'arm_stretch.r': np.array([0.2, 0., 1.4]), 'arm_stretch.l': np.array([-0.2, 0., 1.4])}
SV, SF = tube(np.linspace(0.6, 0.85, 11), 0.12, dz=-0.06)          # the sleeve end: a wide tube hanging below the forearm and half the hand
spart = np.array([part_of(x) for x in SV[SF].mean(1)[:, 0]])
J0 = np.array([0.2, 0., 1.4])
t = np.radians(-15)
R = np.array([[np.cos(t), 0, -np.sin(t)], [0, 1, 0], [np.sin(t), 0, np.cos(t)]])
def module(bare=True):
    W = np.r_[V, SV]
    r = W[:, 0] > 0.2
    W[r] = J0 + (W[r] - J0) @ R.T
    role = np.array(['skin'] * len(F) + ['primary'] * len(SF), object)
    if not bare:
        role[:len(F)][part == 3] = 'primary'                       # a glove: no bare skin on the right hand
    return Mesh(W, np.r_[F, SF + len(V)], list(role), np.r_[part, spart], 'tripo')
hand = np.flatnonzero(part == 3)
c = lambda X: gd._area_centroid(X, F[hand])
off = lambda X: float(np.linalg.norm(c(X) - c(V)) * 1000)
out = {}
for name, kw, bare in (('label', {}, True), ('hand', {'anchor': 'hand'}, True), ('glove_label', {}, False), ('glove_hand', {'anchor': 'hand'}, False)):
    m = module(bare)
    before = m.V.copy()
    notes = gd.fit_outfit_arms(m, body, rig, **kw)
    n0 = np.cross(before[m.F[:, 1]] - before[m.F[:, 0]], before[m.F[:, 2]] - before[m.F[:, 0]])
    n1 = np.cross(m.V[m.F[:, 1]] - m.V[m.F[:, 0]], m.V[m.F[:, 2]] - m.V[m.F[:, 0]])
    out[name] = {'status': notes['status'], 'mode': notes.get('mode'), 'side': {k_: v for k_, v in notes['sides']['r'].items() if k_ != 'hand_skin'},
                 'before_mm': off(before), 'after_mm': off(m.V), 'turned': int(((n0 * n1).sum(1) < 0).sum()), 'V': m.V.round(9).tolist()}
out['same_fallback'] = out['glove_label'].pop('V') == out['glove_hand'].pop('V')
out['label'].pop('V'); out['hand'].pop('V')
print(json.dumps(out, default=float))
'''
        out = self.run_py(code)
        lab, hand = out['label'], out['hand']
        self.assertEqual((lab['status'], hand['status']), ('ok', 'ok'), out)
        self.assertIsNone(lab['mode'])                                                          # the normal fit's notes are what they were
        self.assertNotIn('mode', lab['side'])
        self.assertGreater(lab['before_mm'], 80)
        self.assertGreater(lab['after_mm'], 15, lab)                                            # the labelled hand is on the game hand, the bare one is not
        self.assertEqual((hand['mode'], hand['side']['mode']), ('hand', 'hand'))
        self.assertLess(hand['after_mm'], 3.0, hand)                                            # the bare hand is on the game hand
        self.assertLess(hand['side']['hand_offset_mm']['after'], 2.0)
        self.assertGreater(hand['side']['label_hand_offset_mm']['after'], 10)
        self.assertEqual(hand['turned'], 0)
        for key in ('upper', 'fore'):                                                           # the same caps as the normal fit
            self.assertLessEqual(hand['side'][key]['angle_deg'], 35.0)
            self.assertTrue(0.8 <= hand['side'][key]['stretch'] <= 1.25, hand['side'][key])
        glove = out['glove_hand']
        self.assertEqual(glove['side']['mode'], 'label')
        self.assertIn('bare skin', glove['side']['hand_fallback'])
        self.assertTrue(out['same_fallback'])                                                   # exactly the normal fit for that side

    def test_a_hem_next_to_a_seam_is_split_at_the_ring(self):
        """layers.select_layer, HEM_SPLIT (2026-12-05, the see-through gap at the knee): a garment tube on the thigh whose hem ends 15 mm above
        the knee ring (inside SEAM_SNAP_MM), bare skin below it. The hem's vertices are the layer's own garment on the slot's side, so they are
        not ON the seam: the skin faces hanging from the hem across the ring are split at the ring and give seam edges all round. Without the
        rule those faces are dropped whole (no skin, no seam edge: the layer ends at the hem). Garment the layer does not keep changes nothing."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
def tube(zs, r, n=12, caps=False):
    V = [[r * np.cos(2 * np.pi * j / n), r * np.sin(2 * np.pi * j / n), z] for z in zs for j in range(n)]
    F = []
    for i in range(len(zs) - 1):
        for j in range(n):
            a, b, c, d = i * n + j, i * n + (j + 1) % n, (i + 1) * n + j, (i + 1) * n + (j + 1) % n
            F += [(a, b, c), (b, d, c)]
    if caps:
        t, b = len(V), len(V) + 1
        V += [[0, 0, zs[0]], [0, 0, zs[-1]]]
        F += [(t, (j + 1) % n, j) for j in range(n)] + [(b, (len(zs) - 1) * n + j, (len(zs) - 1) * n + (j + 1) % n) for j in range(n)]
    return np.array(V, float), np.array(F)
bz = np.round(np.linspace(0.5, -0.5, 21), 6)                       # the leg: thigh above z = 0, shin below; the knee ring at z = 0
BV, BF = tube(bz, 0.06, caps=True)
body = gd.bf.Body(BV, BF, (BV[BF].mean(1)[:, 2] < 0).astype(int), ['thigh_stretch.r', 'leg_stretch.r'])
rings = L.rings_of(body, [0], gd)
zs = [0.4, 0.3, 0.2, 0.1, 0.015, -0.1, -0.2, -0.3]                 # the module: garment down to the hem at 15 mm, skin below
V, F = tube(zs, 0.065)
role = np.where(V[F].mean(1)[:, 2] > 0.015, 'primary', 'skin')
m = Mesh(V, F, role, (V[F].mean(1)[:, 2] < 0).astype(int), 'tripo')
out = {'rings': len(rings), 'ring_vertices': int(len(rings[0]['P']))}
for tag, on, kept in (('new', True, role != 'skin'), ('old', False, role != 'skin'), ('other_new', True, np.zeros(len(F), bool)), ('other_old', False, np.zeros(len(F), bool))):
    L.HEM_SPLIT = on
    lay, seam, notes = L.select_layer(m, [0], rings, body, gd, garment=kept)
    skin = lay.role == 'skin'
    out[tag] = {'faces_split': notes['faces_split'], 'seam_edges': notes['seam_edges'], 'skin_faces': int(skin.sum()), 'garment_faces': int((~skin).sum()),
                'zmin_mm': float(lay.V[:, 2].min() * 1000) if len(lay.V) else None, 'faces': lay.F.tolist() if tag.startswith('other') else None}
    if tag == 'new':
        snapped, sn = L.snap_to_rings(lay, seam, rings, gd, body)
        snapped = gd.compact(snapped)
        out['joined'] = L._joined(snapped, rings[0])
        out['folded'] = sn['faces_folded']
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual((out['rings'], out['ring_vertices']), (1, 12))
        self.assertEqual((out['old']['skin_faces'], out['old']['seam_edges'], out['old']['faces_split']), (0, 0, 0), out['old'])     # the gap
        self.assertAlmostEqual(out['old']['zmin_mm'], 15.0, places=3)
        self.assertEqual((out['new']['faces_split'], out['new']['seam_edges'], out['new']['garment_faces']), (24, 24, out['old']['garment_faces']), out['new'])   # (every quad's diagonal crosses the ring too)
        self.assertGreaterEqual(out['new']['skin_faces'], 24)
        self.assertLess(abs(out['new']['zmin_mm']), 1.0)                                         # cut at the ring, nothing below it
        self.assertEqual((out['joined'], out['folded']), ('12/12', 0))
        self.assertEqual(out['other_new'], out['other_old'])                                     # garment another layer takes: as before

    def test_the_plane_cut_slides_a_near_vertex_onto_the_plane(self):
        """layers.cut_at_plane, ELBOW_CUT_SNAP_FRAC (2026-12-10): a vertex 5 mm before the plane on 40 mm edges (outside the 3 mm snap) left
        crossings 5 mm from it: sliver triangles along the cut. With the relative snap it slides along its crossing edge onto the plane (no
        new vertex there), the mesh stays welded with the same area, and the shortest edge at the cut is no longer the 5 mm one. A vertex further
        from the plane than `max_snap`, or a slide that would turn a face over, is left to the split."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
from shell_slots import Mesh
xs = np.array([-0.04, 0.035, 0.075, 0.115])                         # the plane is x = 0.04: the column at 0.035 is 5 mm before it
ys = np.arange(6) * 0.04
V = np.array([[x, y, 0.] for x in xs for y in ys])
n = len(ys)
F = []
for i in range(len(xs) - 1):
    for j in range(n - 1):
        a, b, c, d = i * n + j, i * n + j + 1, (i + 1) * n + j, (i + 1) * n + j + 1
        F += [(a, c, b), (b, c, d)]
F = np.array(F)
m = Mesh(V, F, ['primary'] * len(F), [0] * len(F), 'tripo')
c, nrm = np.array([0.04, 0, 0]), np.array([1., 0, 0])
sel = np.ones(len(F), bool)
def facts(args):
    m2, parent, sv, nt = L.cut_at_plane(m, sel, c, nrm, 0.003, *args)
    e = np.unique(np.sort(np.concatenate([m2.F[:, [0, 1]], m2.F[:, [1, 2]], m2.F[:, [2, 0]]]), 1), axis=0)
    ln = np.linalg.norm(m2.V[e[:, 0]] - m2.V[e[:, 1]], axis=1)
    eu, cnt = np.unique(np.sort(np.concatenate([m2.F[:, [0, 1]], m2.F[:, [1, 2]], m2.F[:, [2, 0]]]), 1), axis=0, return_counts=True)
    rim = eu[cnt == 1]
    nn = np.cross(m2.V[m2.F[:, 1]] - m2.V[m2.F[:, 0]], m2.V[m2.F[:, 2]] - m2.V[m2.F[:, 0]])[:, 2]
    side = sv[m2.F]
    return {'notes': nt, 'faces': int(len(m2.F)), 'vertices': int(len(m2.V)), 'min_edge_mm': float(ln.min() * 1000), 'area': float(m2.tri_area().sum()),
            'open': round(float(np.linalg.norm(m2.V[rim[:, 0]] - m2.V[rim[:, 1]], axis=1).sum()), 9), 'turned': int((nn * nn[0] <= 0).sum()), 'on_plane': int((np.abs(m2.V[:, 0] - 0.04) < 1e-12).sum()),
            'straddle': int(((side.max(1) > 1e-12) & (side.min(1) < -1e-12)).sum())}
print(json.dumps({'old': facts(()), 'new': facts((0.25, 0.010)), 'short_reach': facts((0.25, 0.004)), 'area0': float(m.tri_area().sum()),
                  'open0': round(2 * float(xs[-1] - xs[0]) + 2 * float(ys[-1]), 9)}))
'''
        out = self.run_py(code)
        old, new = out['old'], out['new']
        self.assertEqual((old['notes']['snapped'], old['notes'].get('slid', 0)), (0, 0))
        self.assertGreater(old['notes']['edges_split'], 0)
        self.assertLess(old['min_edge_mm'], 5.01)                                                 # the sliver: 5 mm beside 40 mm edges
        self.assertEqual((new['notes']['slid'], new['notes']['edges_split'], new['on_plane']), (6, 0, 6), new)   # the whole column, no new vertex
        self.assertEqual((new['faces'], new['vertices']), (30, 24))
        self.assertGreater(new['min_edge_mm'], 34.9)                                              # (the slid column's 40 mm edges are 35 mm now)
        for r in (old, new, out['short_reach']):
            self.assertAlmostEqual(r['area'], out['area0'], places=12)
            self.assertEqual((r['open'], r['turned'], r['straddle']), (out['open0'], 0, 0), r)   # welded: the only open edges are the sheet's outline
        self.assertEqual(out['short_reach']['notes']['slid'], 0)                                  # 5 mm from the plane, the reach 4 mm: split as before
        self.assertEqual(out['short_reach']['faces'], old['faces'])

    def test_end_caps_are_triangulated_in_the_rim_plane(self):
        """layers.add_end_caps, END_CAP_MESH (2026-12-10): the open end of a flat (elliptic) garment tube with an uneven rim is closed by a
        triangulation in the rim's plane instead of the fan to its centre: the opening is closed (every rim edge two faces, wound against each
        other), the cap's faces take the role of the rim's faces, any extra point moves with the rim along the Amount, and the cap has fewer
        sliver triangles than the fan. An opening that is not one simple loop (two loops meeting at a vertex) keeps the fan; so does everything
        with the switch off. Two layers with the same rim, wound opposite ways, get the same cap."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
t = np.sort(np.r_[np.linspace(0, 2 * np.pi, 16, endpoint=False), [0.02, 0.05, 3.0, 3.03]])        # an uneven rim: four vertices crowd two spots
k = len(t)
def tube(zs, flip=False):
    V = np.array([[0.09 * np.cos(a), 0.02 * np.sin(a), z] for z in zs for a in t])
    F = []
    for i in range(len(zs) - 1):
        for j in range(k):
            a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
            F += [(a, b, c), (b, d, c)]
    F = np.array(F)
    return V, (F[:, [0, 2, 1]] if flip else F)
def facts(lay, U, on):
    L.END_CAP_MESH = on
    m, U2, nt = L.add_end_caps(lay, U, set(), gd)
    cap = m.prov == 'endcap'
    d = np.concatenate([m.F[:, [0, 1]], m.F[:, [1, 2]], m.F[:, [2, 0]]])
    und = np.sort(d, 1)
    _, inv, cnt = np.unique(und, axis=0, return_inverse=True, return_counts=True)
    net = np.bincount(inv.ravel(), weights=np.where(d[:, 0] < d[:, 1], 1., -1.))
    T = m.V[m.F[cap]]
    def ang(p, q, r):
        u, v = q - p, r - p
        return np.degrees(np.arctan2(np.linalg.norm(np.cross(u, v), axis=1), (u * v).sum(1)))
    amin = np.minimum(np.minimum(ang(T[:, 0], T[:, 1], T[:, 2]), ang(T[:, 1], T[:, 2], T[:, 0])), ang(T[:, 2], T[:, 0], T[:, 1]))
    new = np.arange(len(lay.V), len(m.V))
    return {'notes': nt, 'cap_faces': int(cap.sum()), 'open': int((cnt == 1).sum()), 'not_two': int((cnt != 2).sum()), 'unpaired': int((net != 0).sum()),
            'roles': sorted(set(m.role[cap].tolist())), 'slivers': int((amin < 5).sum()), 'extra': int(len(new)),
            'extra_follow_mm': float(np.abs((U2 - m.V)[new] - [0, 0, 0.01]).max() * 1000) if len(new) else 0.,
            'cap_z': sorted(set(np.round(m.V[np.unique(m.F[cap])][:, 2], 9).tolist())),
            'tris': sorted(tuple(sorted(tuple(np.round(m.V[v], 7).tolist()) for v in f)) for f in m.F[cap])}
V, F = tube([0.0, 0.05, 0.1])
lay = Mesh(V, F, ['primary'] * len(F), [0] * len(F), 'tripo')
U = V + [0, 0, 0.01]
out = {'mesh': facts(lay, U, True), 'fan': facts(lay, U, False), 'rim': k}
V2, F2 = tube([0.0, 0.05, 0.1], flip=True)                          # the same rims, the faces wound the other way (the other side of a border)
same = facts(Mesh(V2[::-1].copy(), (len(V2) - 1 - F2), ['primary'] * len(F2), [0] * len(F2), 'tripo'), U[::-1].copy(), True)
out['same_cap'] = same['tris'] == out['mesh']['tris']
out['flipped_closed'] = [same['open'], same['unpaired']]
# two square loops that share one vertex: one opening, not one simple loop
sq = lambda o: [(o[0], o[1]), (o[0] + .1, o[1]), (o[0] + .1, o[1] + .1), (o[0], o[1] + .1)]   # noqa: E731
P = np.array([(x, y, z) for z in (0., .1) for x, y in sq((0, 0)) + sq((.1, .1))[1:]])
idx = [[0, 1, 2, 3], [2, 4, 5, 6]]
Fq = []
for loop in idx:
    for i in range(4):
        a, b = loop[i], loop[(i + 1) % 4]
        Fq += [(a, b, a + 7), (b, b + 7, a + 7)]
lay2 = Mesh(P, np.array(Fq), ['primary'] * len(Fq), [0] * len(Fq), 'tripo')
r = facts(lay2, P.copy(), True)
out['touching'] = {'notes': r['notes'], 'cap_faces': r['cap_faces']}
for key in ('mesh', 'fan'):
    out[key].pop('tris')
print(json.dumps(out))
'''
        out = self.run_py(code)
        mesh, fan, k = out['mesh'], out['fan'], out['rim']
        self.assertEqual((fan['notes']['capped'], fan['notes'].get('meshed', 0), fan['cap_faces'], fan['extra']), (2, 0, 2 * k, 2), fan['notes'])
        self.assertEqual((mesh['notes']['capped'], mesh['notes']['meshed']), (2, 2), mesh['notes'])
        self.assertIn(mesh['cap_faces'], (2 * (k - 2), 2 * k))                                    # the rim alone, or with its centre
        self.assertEqual(mesh['extra'], (mesh['cap_faces'] - 2 * (k - 2)) // 2)
        for r in (mesh, fan):
            self.assertEqual((r['open'], r['not_two'], r['unpaired'], r['roles']), (0, 0, 0, ['primary']), r)   # closed, consistently wound
            self.assertEqual(r['cap_z'], [0.0, 0.1])                                              # flat caps in the rims' planes
            self.assertLess(r['extra_follow_mm'], 1e-9)                                           # an extra point moves with its rim
        self.assertLess(mesh['slivers'], fan['slivers'], (mesh['slivers'], fan['slivers']))
        self.assertTrue(out['same_cap'])
        self.assertEqual(out['flipped_closed'], [0, 0])
        self.assertEqual((out['touching']['notes']['capped'], out['touching']['notes'].get('meshed', 0)), (2, 0), out['touching'])   # top and bottom: fans

    def test_an_end_cap_at_the_neck_is_skin(self):
        """layers.add_end_caps, NECK_END_CAP_SKIN (2026-12-11): a garment tube (a high collar) whose top rim lies at a neck ring is closed in skin
        (both the fan and the meshed cap); its bottom rim, far from the ring, keeps the garment's colour; with the switch off both are garment."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
t = np.linspace(0, 2 * np.pi, 12, endpoint=False)
zs = [0.0, 0.2, 0.4]
V = np.array([[0.06 * np.cos(a), 0.06 * np.sin(a), z] for z in zs for a in t])
k = len(t)
F = []
for i in range(len(zs) - 1):
    for j in range(k):
        a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
        F += [(a, b, c), (b, d, c)]
F = np.array(F)
lay = Mesh(V, F, ['accent'] * len(F), [0] * len(F), 'tripo')
neck = {'c': np.array([0., 0., 0.42]), 'r': 0.05, 'a': np.array([0., 0., -1.])}
out = {}
for skin in (True, False):
    for mesh in (True, False):
        L.NECK_END_CAP_SKIN, L.END_CAP_MESH = skin, mesh
        m, _, nt = L.add_end_caps(lay, None, set(), gd, necks=[neck])
        cap = m.prov == 'endcap'
        z = m.V[m.F[cap]].mean(1)[:, 2]
        out[f'{skin}_{mesh}'] = {'top': sorted(set(m.role[cap][z > 0.3].tolist())), 'bottom': sorted(set(m.role[cap][z < 0.1].tolist())),
                                 'neck_skin': nt.get('neck_skin', 0)}
print(json.dumps(out))
'''
        out = self.run_py(code)
        for mesh in ('True', 'False'):
            self.assertEqual(out[f'True_{mesh}'], {'top': ['skin'], 'bottom': ['accent'], 'neck_skin': 1}, out)
            self.assertEqual(out[f'False_{mesh}'], {'top': ['accent'], 'bottom': ['accent'], 'neck_skin': 0}, out)

    STITCH_SETUP = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
def tube(zs, r, n=12, caps=False, ph=0.):
    V = [[r * np.cos(2 * np.pi * j / n + ph), r * np.sin(2 * np.pi * j / n + ph), z] for z in zs for j in range(n)]
    F = []
    for i in range(len(zs) - 1):
        for j in range(n):
            a, b, c, d = i * n + j, i * n + (j + 1) % n, (i + 1) * n + j, (i + 1) * n + (j + 1) % n
            F += [(a, b, c), (b, d, c)]
    if caps:
        t, b = len(V), len(V) + 1
        V += [[0, 0, zs[0]], [0, 0, zs[-1]]]
        F += [(t, (j + 1) % n, j) for j in range(n)] + [(b, (len(zs) - 1) * n + j, (len(zs) - 1) * n + (j + 1) % n) for j in range(n)]
    return np.array(V, float), np.array(F)
def edges(F):                                                       # (open edges, edges with more than two faces, two-face edges wound alike)
    d = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    _, inv, cnt = np.unique(np.sort(d, 1), axis=0, return_inverse=True, return_counts=True)
    net = np.bincount(inv.ravel(), weights=np.where(d[:, 0] < d[:, 1], 1., -1.))
    return [int((cnt == 1).sum()), int((cnt > 2).sum()), int(((net != 0) & (cnt == 2)).sum())]
key = lambda P: {tuple(x) for x in np.round(np.asarray(P) * 1e7).astype(np.int64)}
bz = np.round(np.linspace(0.5, -0.5, 21), 6)                       # the leg: thigh above z = 0, shin below
BV, BF = tube(bz, 0.06, caps=True)
body = gd.bf.Body(BV, BF, (BV[BF].mean(1)[:, 2] < 0).astype(int), ['thigh_stretch.r', 'leg_stretch.r'])
rings = L.rings_of(body, [1], gd)                                   # the shin's slot: the knee ring, 12 vertices at z = 0
R = rings[0]
mz = np.round(np.arange(0.1, -0.5001, -0.02), 6)                    # the module: 16 round, rows 20 mm apart, 2 mm outside the body
MV, MF = tube(mz, 0.062, n=16, ph=0.1)
zc = MV[MF].mean(1)[:, 2]
def module(hem):                                                    # skin above z = hem, a boot (primary) below
    return Mesh(MV, MF, np.where(zc < hem, 'primary', 'skin'), [1] * len(MF), 'tripo')
"""

    def test_stitch_strip_joins_the_cut_to_the_ring_vertices(self):
        """layers.select_layer(cut_mm) + strip_to_rings (stitch 'strip', user 2026-12-11): the skin of a 16-sided leg is cut 30 mm inside the slot
        (not at the ring, nothing snapped onto it) and a strip of skin triangles (prov 'strip') joins the cut to the knee ring's own 12 vertices:
        the only vertices the strip adds are the ring's, no vertex of the layer moves, the ring is joined all round with one face per ring edge,
        the strip is wound like the layer, and it has exactly one triangle per border edge and per ring edge. A boot whose hem is nearer the
        ring than the cut: no skin is left and the strip runs from the ring to the hem. A border on half the leg only: an open arc, joined to
        the ring vertices between its ends. A cut whose crossing is within a quarter of an edge of a vertex slides that vertex (no new one)."""
        code = self.STITCH_SETUP + r"""
def facts(m, keep=None):
    lay, seam, nt = L.select_layer(m, [1], rings, body, gd, garment=m.role != 'skin', cut_mm=L.STRIP_BACK_MM)
    if keep is not None:
        seam = [h for h in seam if keep(lay.V[h[0]]) and keep(lay.V[h[1]])]
    out, sn = L.strip_to_rings(lay, seam, rings, gd)
    c = gd.compact(out)
    st = c.prov == 'strip'
    skin = (c.role == 'skin') & ~st
    return {'sel': nt, 'border': len(seam), 'notes': sn, 'strip_faces': int(st.sum()), 'new_vertices': len(key(c.V) - key(lay.V)),
            'new_are_ring': key(c.V) - key(lay.V) <= key(R['P']), 'layer_unmoved': bool((out.V[:len(lay.V)] == lay.V).all() and (out.F[:len(lay.F)] == lay.F).all()),
            'joined': L._joined(c, R), 'ring_use': sorted({sum(u) for u in L._ring_edge_use(c, R) if u is not None}), 'edges': edges(c.F),
            'skin_zmax': round(float(c.V[c.F[skin]][..., 2].max()), 6) if skin.any() else None, 'roles': sorted(set(c.role[st].tolist())),
            'strip_z': sorted(set(np.round(c.V[np.unique(c.F[st])][:, 2], 6).tolist()))}
out = {'far': facts(module(-0.2)), 'near': facts(module(-0.02)), 'arc': facts(module(-0.2), keep=lambda p: p[0] > 0.01)}
m = module(-0.2)
m.V = m.V.copy()
m.V[:, 2] += 0.007                                                  # rows at ..., -0.013, -0.033, ...: the cut (z = -0.03) is 3 mm from a row of 20 mm edges
out['slid'] = facts(m)
print(json.dumps(out))
"""
        out = self.run_py(code)
        far, near, arc, slid = out['far'], out['near'], out['arc'], out['slid']
        self.assertEqual((far['sel']['vertices_added'], far['sel']['cut_slid'], far['border']), (32, 0, 32), far['sel'])   # every crossing a new vertex
        self.assertEqual((far['strip_faces'], far['new_vertices'], far['new_are_ring'], far['layer_unmoved']), (32 + 12, 12, True, True), far)
        self.assertEqual((far['joined'], far['ring_use'], far['roles']), ('12/12', [1], ['skin']), far)
        self.assertEqual(far['edges'], [12 + 16, 0, 0])                                           # open: the ring and the far end of the leg only
        self.assertEqual((far['skin_zmax'], far['strip_z']), (-0.03, [-0.03, 0.0]))               # the skin starts 30 mm in; the strip spans exactly that
        self.assertGreater(far['notes']['strip_min_angle_deg'], 10.0)
        self.assertEqual((near['sel']['vertices_added'], near['border'], near['skin_zmax']), (0, 16, None), near)   # the hem is nearer: no skin kept
        self.assertEqual((near['strip_faces'], near['new_vertices'], near['joined'], near['strip_z']), (16 + 12, 12, '12/12', [-0.02, 0.0]), near)
        # Covered leg (garment-to-garment cut with zero skin at the ring, user 2026-12-20): strip must NOT create a fake skin band
        cov_code = self.STITCH_SETUP + r"""
m = module(-0.2)
m.role = np.full(len(m.F), 'primary')
lay, seam, nt = L.select_layer(m, [1], rings, body, gd, garment=m.V[m.F].mean(1)[:, 2] < 0.0, cut_mm=L.STRIP_BACK_MM)
out, sn = L.strip_to_rings(lay, seam, rings, gd)
print(json.dumps({'border': len(seam), 'strip_faces': sn['strip_faces'], 'skin_faces': int((out.role == 'skin').sum())}))
"""
        cov = self.run_py(cov_code)
        self.assertEqual((cov['border'], cov['strip_faces'], cov['skin_faces']), (0, 0, 0), cov)
        self.assertEqual((arc['notes']['rings'][0]['arcs'], arc['notes']['rings'][0]['loops']), (1, 0), arc['notes'])
        self.assertNotEqual(arc['joined'], '12/12')
        self.assertTrue(arc['new_are_ring'] and arc['layer_unmoved'])
        self.assertEqual(arc['strip_faces'], arc['border'] + int(arc['joined'].split('/')[0]))   # one triangle per border edge and per ring edge
        self.assertEqual(arc['edges'][1:], [0, 0])
        self.assertEqual((slid['sel']['cut_slid'], slid['sel']['vertices_added']), (16, 0), slid['sel'])   # the row slides onto the cut: no new vertex
        self.assertEqual((slid['joined'], slid['edges'][1:]), ('12/12', [0, 0]))

    def test_stitch_lip_adds_one_row_that_keeps_the_rim_move(self):
        """layers.add_end_caps(lip=) (stitch 'socket' / 'garment'): each open end of a garment tube gets ONE row of new vertices LIP_THICK_MM
        towards the axis and LIP_DEPTH_MM into the garment, the rim joined to it in the rim's role (prov 'lip') and the row closed in skin
        (prov 'lip'); the layer is closed and consistently wound; the row (and a lid centre) has exactly its rim's Amount move. A game body
        nearer than the lip is thick: the inward move is shortened so the row stays LIP_CLEAR_MM off it. A skin rim, a small opening and the
        call without `lip` keep the flat end cap (bytes of the old result)."""
        code = self.STITCH_SETUP + r"""
V, F = tube([0.0, -0.05, -0.1], 0.08, n=16)
U = V + [0.01, 0.002, 0.003]
class Cyl:                                                          # a game body: a cylinder round the z axis
    def __init__(self, r):
        self.r = r
    def measure(self, P):
        return {'d': np.linalg.norm(np.asarray(P)[:, :2], axis=1) - self.r}
def facts(role='primary', lip=None, scale=1.):
    lay = Mesh(V * [scale, scale, 1], F, [role] * len(F), [0] * len(F), 'tripo')
    m, U2, nt = L.add_end_caps(lay, U * [scale, scale, 1], set(), gd, **({'lip': lip} if lip is not None else {}))
    fl = nt.pop('_follow', [])
    new = np.arange(len(V), len(m.V))
    lp = m.prov == 'lip'
    rows = [v for v, src, w in fl if len(src) == 1]
    D = U2 - m.V
    return {'notes': nt, 'provs': sorted(set(zip(m.role.tolist(), m.prov.tolist()))), 'new': int(len(new)), 'rows': len(rows), 'lip_faces': int(lp.sum()),
            'edges': edges(m.F), 'row_r': sorted(set(np.round(np.linalg.norm(m.V[rows][:, :2], axis=1), 6).tolist())),
            'row_z': sorted(set(np.round(m.V[rows][:, 2], 6).tolist())),
            'delta_err': float(max(np.abs(D[v] - np.asarray(w) @ D[src]).max() for v, src, w in fl)) if fl else None,
            'row_delta_err': float(np.abs(D[rows] - [0.01 * scale, 0.002 * scale, 0.003]).max()) if rows else None,
            'follow_all_new': sorted(v for v, _, _ in fl) == new.tolist(),
            'bytes': [m.V.tobytes().hex()[:64], m.F.tobytes().hex()[:64], len(m.F)]}
axis = np.array([[0, 0, 0.3], [0, 0, -0.4]])
out = {'rim': facts(lip={}), 'bone': facts(lip={'axis': axis, 'body': Cyl(0.05)}), 'tight': facts(lip={'axis': axis, 'body': Cyl(0.075)}),
       'skin': facts(role='skin', lip={}), 'small': facts(lip={}, scale=0.1), 'off': facts(), 'k': 16}
L2 = L.add_end_caps(Mesh(V, F, ['primary'] * len(F), [0] * len(F), 'tripo'), U, set(), gd)
out['off_same'] = bool(out['off']['bytes'] == [L2[0].V.tobytes().hex()[:64], L2[0].F.tobytes().hex()[:64], len(L2[0].F)])
print(json.dumps(out))
"""
        out = self.run_py(code)
        k = out['k']
        for name in ('rim', 'bone'):
            r = out[name]
            self.assertEqual((r['notes']['lips'], r['notes']['lip_faces'], r['rows']), (2, 2 * 2 * k, 2 * k), r['notes'])   # one row per rim
            self.assertIn(r['new'], (2 * k, 2 * k + 2))                                       # ... and at most the lid's centre
            self.assertEqual(r['provs'], [['primary', 'lip'], ['primary', 'tripo'], ['skin', 'lip']], r['provs'])
            self.assertEqual(r['edges'], [0, 0, 0])                                           # closed, consistently wound
            self.assertEqual((r['row_r'], r['row_z']), ([0.072], [-0.088, -0.012]), r)        # 8 mm in, 12 mm into the garment
            self.assertLess(r['delta_err'], 1e-12)
            self.assertLess(r['row_delta_err'], 1e-12)
            self.assertTrue(r['follow_all_new'])
        self.assertEqual((out['rim']['notes']['lip_rims'][0]['axis'], out['bone']['notes']['lip_rims'][0]['axis']), ('rim', 'bone'))
        tight = out['tight']                                                                  # the body 5 mm inside the rim: 3 mm of lip, 2 mm clear
        self.assertEqual((tight['row_r'], tight['notes']['lip_rims'][0]['shortened'], tight['edges']), ([0.077], k, [0, 0, 0]), tight)
        for name in ('skin', 'small', 'off'):
            r = out[name]
            self.assertEqual((r['lip_faces'], r['notes'].get('lips', 0), r['notes']['capped'], r['edges']), (0, 0, 2, [0, 0, 0]), r)
        self.assertEqual((out['skin']['notes']['lips_skipped'], out['small']['notes']['lips_skipped']), (['not a garment rim'] * 2, ['a small opening'] * 2))
        self.assertNotIn('lips_skipped', out['off']['notes'])
        self.assertTrue(out['off_same'])

    def test_stitch_plug_is_a_static_skirt_past_the_ring(self):
        """layers.add_plugs (stitch 'socket'): a skin tube joined to the knee ring gets, in place of the ring cap, one row PLUG_DEPTH_MM past
        the ring (away from the slot) and PLUG_INSET_MM inside it, joined to the ring and closed: skin, prov 'plug', the same at every Amount,
        the ring edges then have two faces wound against each other (whichever way the layer is wound). With a game body thinner than the ring
        past it, the row is tucked until it lies PLUG_UNDER_MM inside the body AND no plug face leaves the body (`_plug_fit`: dense samples of
        every plug face are under the surface); a body so thin past the ring that no plug stays inside keeps the ring cap (fallback 'cap')."""
        code = self.STITCH_SETUP + r"""
SV, SF = tube([0.0, -0.05, -0.1], 0.06)
class Taper:                                                       # the ring (60 mm) on its surface, `r1` thick from `z1` past the ring on
    def __init__(self, r1, z1):
        self.r1, self.z1 = r1, z1
    def measure(self, P):
        P = np.asarray(P)
        return {'d': np.linalg.norm(P[:, :2], axis=1) - (0.06 + (self.r1 - 0.06) * np.clip(P[:, 2] / self.z1, 0, 1))}
G = L._bary_grid(12)
def facts(flip=False, body_=None):
    lay = Mesh(SV, SF[:, [0, 2, 1]] if flip else SF, ['skin'] * len(SF), [1] * len(SF), 'tripo')
    m, U2, nt = L.add_plugs(lay, SV + [0, 0.01, 0], [R], gd, body_)
    pl = m.prov == 'plug'
    new = np.arange(len(SV), len(m.V))
    row = new[(np.abs(m.V[new][:, 2] - 0.03) < 1e-9) & (np.linalg.norm(m.V[new][:, :2], axis=1) > 0.01)]   # (without the end's centre)
    outside = None
    if body_ is not None and pl.any():                              # every plug face, sampled: nothing outside the body (the ring itself is on it)
        outside = float(body_.measure(np.einsum('sk,fkc->fsc', G, m.V[m.F[pl]]).reshape(-1, 3))['d'].max() * 1000)
    return {'notes': nt, 'plug_faces': int(pl.sum()), 'new': int(len(new)), 'row': int(len(row)), 'roles': sorted(set(m.role[pl].tolist())), 'edges': edges(m.F),
            'outside_mm': outside, 'cap_faces': int((m.prov == 'cap').sum()),
            'static_mm': float(np.abs(U2[new] - m.V[new]).max() * 1000), 'old_move_kept': bool((U2[:len(SV)] == SV + [0, 0.01, 0]).all()),
            'row_r': sorted(set(np.round(np.linalg.norm(m.V[row][:, :2], axis=1), 6).tolist())), 'ring_use': sorted({tuple(u) for u in L._ring_edge_use(m, R)})}
print(json.dumps({'plain': facts(), 'flipped': facts(True), 'thin': facts(body_=Taper(0.045, 0.03)), 'steep': facts(body_=Taper(0.032, 0.012)),
                  'pinched': facts(body_=Taper(0.015, 0.003))}))
"""
        out = self.run_py(code)
        for name in ('plain', 'flipped'):
            r = out[name]
            self.assertEqual((r['row'], r['roles'], r['static_mm'], r['old_move_kept']), (12, ['skin'], 0.0, True), r)   # one row, static
            self.assertIn(r['new'], (12, 13))                                                 # ... and at most the end's centre
            self.assertEqual(r['plug_faces'], 2 * 12 + (12 if r['new'] == 13 else 10))
            self.assertEqual(r['edges'], [12, 0, 0])                                          # only the tube's far end is open
            self.assertEqual((r['row_r'], r['ring_use']), ([0.055], [[1, 1]]), r)             # 5 mm inside the ring's radius
        thin = out['thin']                                                                    # the body 45 mm thick past the ring: the row at least 2 mm inside it
        self.assertEqual((thin['notes'][0]['tucked'], thin['edges']), (12, [12, 0, 0]), thin)
        self.assertLess(thin['row_r'][-1], 0.0431)
        self.assertGreater(thin['row_r'][0], 0.0385)
        self.assertLessEqual(thin['outside_mm'], 1e-6, thin)                                  # ... and no plug face outside it anywhere
        steep = out['steep']                                                                  # 32 mm thick from 12 mm past the ring: further in / shorter
        self.assertEqual((steep['edges'], steep['cap_faces']), ([12, 0, 0], 0), steep)
        self.assertGreater(steep['plug_faces'], 0)
        self.assertLessEqual(steep['outside_mm'], 1e-6, steep)
        self.assertLess(steep['row_r'][-1] if steep['row_r'] else 0.0, 0.0431, steep)
        pinched = out['pinched']                                                              # 15 mm thick right past the ring: no plug fits, the ring cap
        self.assertEqual((pinched['plug_faces'], pinched['cap_faces'], pinched['edges'][:2]), (0, 12, [12, 0]), pinched)   # (add_caps' own winding rule)
        self.assertEqual(pinched['notes'][0]['fallback'], 'cap', pinched['notes'])
        self.assertIn('leave the game body', pinched['notes'][0]['reason'])

    def test_stitch_strip_merges_short_border_edges_and_avoids_thin_triangles(self):
        """layers._strip_merge: a border edge of the strip shorter than STRIP_MIN_EDGE_MM is merged away (one end snapped onto the other, existing
        vertex: no vertex moves but the one that goes, the edge's face goes with it, the border stays one chain of open edges), and so is the
        shortest edge of a thin skin face at the border (the wedge a cut leaves); an edge between two GARMENT vertices stays. layers._zipper: of
        all the ways to join two polylines it minimizes total squared cross-edge length (checked against every possible strip of small random cases,
        and on a wide close circular ring it connects each vertex straight across instead of twisting)."""
        code = self.STITCH_SETUP + r"""
import itertools
def sheet(xs, role):                                                # two rows of vertices (y = 0 the border, y = 0.02), triangles between
    n = len(xs)
    V = np.array([[x, 0., 0.] for x in xs] + [[x, 0.02, 0.] for x in xs])
    F = []
    for i in range(n - 1):
        F += [(i, i + 1, n + i), (i + 1, n + i + 1, n + i)]
    return Mesh(V, np.array(F), [role] * len(F), [1] * len(F), 'tripo'), [(i, i + 1, 0, 2 * i) for i in range(n - 1)]
def merge(role):
    lay, seam = sheet([0., 0.02, 0.021, 0.04, 0.06], role)
    out, seam2, merged = L._strip_merge(lay, seam, gd)
    ln = [float(np.linalg.norm(out.V[a] - out.V[b])) * 1000 for a, b, _, _ in seam2]
    ch = [(a, b) for a, b, _, _ in seam2]
    return {'merged': merged, 'faces': len(out.F), 'unmoved': bool((out.V == lay.V).all()), 'border': len(seam2), 'shortest_mm': round(min(ln), 3),
            'chain': all(ch[i][1] == ch[i + 1][0] for i in range(len(ch) - 1)), 'edges': edges(gd.compact(out).F),
            'owners_ok': all({a, b} <= set(out.F[f].tolist()) for a, b, _, f in seam2),
            'thinnest_deg': float(L._tri_min_angle(out.V[out.F[:, 0]], out.V[out.F[:, 1]], out.V[out.F[:, 2]]).min())}
def zip_case(seed):
    rng = np.random.default_rng(seed)
    n, k = 4, 4
    C = np.stack([np.sort(rng.uniform(0, 0.1, n + 1)), np.full(n + 1, 0.03) + rng.uniform(-0.01, 0.01, n + 1), np.zeros(n + 1)], 1)
    Rr = np.stack([np.sort(rng.uniform(0, 0.1, k + 1)), np.zeros(k + 1), np.zeros(k + 1)], 1)
    C[:, 2] += 1.0; Rr[:, 2] += 1.0                                 # (away from the 'axis': every triangle faces the same way)
    def esq(steps):
        return sum(float(((C[i + 1] - Rr[j]) ** 2).sum()) if kind == 'c' else float(((C[i] - Rr[j + 1]) ** 2).sum()) for kind, i, j in steps)
    steps, _ = L._zipper(C, Rr, np.array([0.05, 0., 0.]), np.array([1., 0., 0.]), 1.)
    best = None
    for order in set(itertools.permutations('c' * n + 'r' * k)):
        i = j = 0
        st = []
        for ch in order:
            st.append((ch, i, j))
            i, j = (i + 1, j) if ch == 'c' else (i, j + 1)
        best = esq(st) if best is None else min(best, esq(st))
    return [round(esq(steps), 9), round(best, 9), len(steps)]
# wide close circular ring (dwarf knee geometry): must connect straight across, never twist across the leg
ang = np.linspace(0, -2 * np.pi, 9)                                  # clockwise halfedges below the ring -> outward normals (orient = +1)
Cc = np.c_[0.12 * np.cos(ang), 0.12 * np.sin(ang), np.zeros(9)]
Rc = np.c_[0.145 * np.cos(ang), 0.145 * np.sin(ang), np.full(9, 0.025)]
csteps, _ = L._zipper(Cc, Rc, np.array([0., 0., 0.025]), np.array([0., 0., -1.]), 1.)
max_cross_mm = max(float(np.linalg.norm(Cc[i + 1] - Rc[j])) if k_ == 'c' else float(np.linalg.norm(Cc[i] - Rc[j + 1])) for k_, i, j in csteps) * 1000
print(json.dumps({'skin': merge('skin'), 'garment': merge('primary'), 'zip': [zip_case(s) for s in range(12)], 'ring_max_cross_mm': round(max_cross_mm, 1)}))
"""
        out = self.run_py(code)
        sk, ga = out['skin'], out['garment']
        self.assertEqual((sk['merged'], sk['faces'], sk['border'], sk['unmoved'], sk['chain'], sk['owners_ok']), (2, 6, 3, True, True, True), sk)   # the 1 mm border
        self.assertGreater(sk['thinnest_deg'], 8.0)                                           # edge, then the wedge it left on the row behind it
        self.assertGreaterEqual(sk['shortest_mm'], 3.0)
        self.assertEqual(sk['edges'][1:], [0, 0])
        self.assertEqual((ga['merged'], ga['faces'], ga['border'], ga['shortest_mm']), (0, 8, 4, 1.0), ga)   # the garment's own hem edge stays
        for got, best, steps in out['zip']:
            self.assertAlmostEqual(got, best, places=7, msg=out['zip'])
            self.assertEqual(steps, 8)
        self.assertLess(out['ring_max_cross_mm'], 120.0)                                      # straight across (~35 mm) + quad diagonal (~110 mm), never 200+ mm twist

    def test_stitch_garment_under_limb_lies_inside_the_garment(self):
        """layers.under_limb (the 'garment' stitch, user 2026-12-11): the under-limb of a boot thinner than the game leg is the bare shin itself
        (the same vertices and faces as the game body's slot with its ring cap, nothing new) with every vertex under the boot moved towards the
        bone line until it is UNDER_CLEAR_MM inside the boot at Amount 0; the knee ring's vertices and the vertices past the boot's ends do not
        move, and samples of the faces wholly under the boot are inside it too."""
        code = self.STITCH_SETUP + r"""
GV, GF = tube(np.round(np.arange(-0.12, -0.3801, -0.02), 6), 0.045, n=16, ph=0.1)       # the boot: 15 mm INSIDE the leg, z -0.12 .. -0.38
lay = Mesh(GV, GF, ['primary'] * len(GF), [1] * len(GF), 'tripo')
axis = np.array([[0., 0., 0.], [0., 0., -0.5]])
bare = gd.game_faces(body, [1])
bare, _, _ = L.add_caps(bare, None, rings, gd)
u, nt = L.under_limb(lay, body, gd, [1], axis)
moved = np.linalg.norm(u.V - bare.V, axis=1)
z, r = bare.V[:, 2], np.linalg.norm(u.V[:, :2], axis=1)
used = np.zeros(len(u.V), bool); used[u.F.ravel()] = True
mid = used & (z < -0.13) & (z > -0.37)
def boot_r(P):                                                      # the boot's radius in the direction of each point (a 16-gon)
    a = (np.arctan2(P[:, 1], P[:, 0]) - 0.1) % (2 * np.pi / 16) - np.pi / 16
    return 0.045 * np.cos(np.pi / 16) / np.cos(a)
ff = u.F[mid[u.F].all(1)]
S = np.einsum('sk,fkc->fsc', L._bary_grid(8), u.V[ff]).reshape(-1, 3)
print(json.dumps({'notes': nt, 'same_faces': bool((u.F == bare.F).all()), 'same_count': len(u.V) == len(bare.V), 'roles': sorted(set(u.role.tolist())),
                  'ring_move': float(moved[used & (np.abs(z) < 1e-9)].max()), 'outside_move': float(moved[used & ((z > -0.11) | (z < -0.39))].max()),
                  'mid': int(mid.sum()), 'mid_moved': int((moved[mid] > 1e-6).sum()),
                  'clear_min_mm': float((boot_r(u.V[mid]) - r[mid]).min() * 1000), 'clear_max_mm': float((boot_r(u.V[mid]) - r[mid]).max() * 1000),
                  'samples': len(S), 'sample_clear_min_mm': float((boot_r(S) - np.linalg.norm(S[:, :2], axis=1)).min() * 1000)}))
"""
        out = self.run_py(code)
        nt = out['notes']
        self.assertTrue(out['same_faces'] and out['same_count'], out)                         # the bare limb's own mesh: no new vertex, no new face
        self.assertEqual(out['roles'], ['skin'])
        self.assertEqual((out['ring_move'], out['outside_move']), (0.0, 0.0), out)            # the ring and everything past the boot's ends stay
        self.assertEqual((out['mid'], out['mid_moved'], nt['moved'], nt['left']), (60, 60, 60, 0), out)   # 5 rows of 12 under the boot
        self.assertGreaterEqual(out['clear_min_mm'], 2.0 - 1e-6, out)                         # 2 mm inside the boot ...
        self.assertLess(out['clear_max_mm'], 6.0, out)                                        # ... and not much more
        self.assertGreater(out['samples'], 100)
        self.assertGreater(out['sample_clear_min_mm'], 0.0, out)                              # the faces between them too
        self.assertEqual((nt['ring_vertices'], nt['clear_mm']), (12 + 1, 2.0), nt)            # (the ring's 12 and the cap's centre are fixed)

    def test_stitch_pack_memo_reuses_only_identical_layers(self):
        """layers._memo (a stitch pack, `module_layers(stitch=(...))`): outside a pack every call is made; inside one the result for exactly
        the same layer and inputs is reused (a deep copy: no arrays shared), and any difference in the layer or the other inputs is a new call."""
        code = self.STITCH_SETUP + r"""
lay = module(-0.2)
calls = []
def fill(l, k):
    calls.append(k)
    return l.V + k, {'k': k}
out = {}
L._memo('amount', fill, lay, (1.0,), lay, 1.0); L._memo('amount', fill, lay, (1.0,), lay, 1.0)
out['outside'] = len(calls)
L._PACK_MEMO[0] = {}
a = L._memo('amount', fill, lay, (1.0,), lay, 1.0)
b = L._memo('amount', fill, lay, (1.0,), lay, 1.0)
b[0][0, 0] = 99.; b[1]['k'] = -1
c = L._memo('amount', fill, lay, (1.0,), lay, 1.0)
out['same'] = [len(calls) - out['outside'], bool((a[0] == c[0]).all()), c[1]['k'], a[0] is c[0]]
L._memo('amount', fill, lay, (2.0,), lay, 2.0)
L._memo('inside', fill, lay, (1.0,), lay, 1.0)
lay2 = module(-0.2); lay2.V = lay2.V.copy(); lay2.V[0, 0] += 1e-9
L._memo('amount', fill, lay2, (1.0,), lay2, 1.0)
out['different'] = len(calls) - out['outside']
L._PACK_MEMO[0] = None
print(json.dumps(out))
"""
        out = self.run_py(code)
        self.assertEqual(out, {'outside': 2, 'same': [1, True, 1.0, False], 'different': 4}, out)

    def test_stitch_garment_keeps_no_skin_and_pins_nothing(self):
        """layers.build_layer(stitch='garment'): the layer of a boot is its garment faces only (no generated skin, no ring vertex, no cap, no seam
        band), its open top is closed by a lip, the record says so (notes.stitch: method, constants, counts) and nothing is pinned at the ring:
        the vertices of the boot top right under the knee ring move with the Amount fill. The same module welded keeps its skin, joins the ring
        and holds the vertices at the ring still."""
        code = self.STITCH_SETUP + r"""
gz = np.round(np.arange(-0.01, -0.5001, -0.02), 6)                  # the boot: its top 10 mm under the knee ring, 15 mm INSIDE the body
GV, GF = tube(gz, 0.045, n=16, ph=0.1)
sz = np.round(np.arange(0.1, -0.0101, -0.02), 6)                    # the thigh's skin down to the boot top, joined to it by a ring of faces
SV, SF = tube(np.r_[sz, [-0.01]], 0.062, n=16, ph=0.1)
SV[-16:] = GV[:16]
m = Mesh(np.r_[GV, SV], np.r_[GF, SF + len(GV)], ['primary'] * len(GF) + ['skin'] * len(SF), [1] * (len(GF) + len(SF)), 'tripo')
m = gd.compact(m)
def facts(stitch):
    lay, U1, rec = L.build_layer(m, [1], body, gd, garment=m.role != 'skin', **({'stitch': stitch} if stitch else {}))
    fl = rec.pop('_follow', None)
    top = np.flatnonzero((np.abs(lay.V[:, 2] + 0.01) < 1e-6) & (np.linalg.norm(lay.V[:, :2], axis=1) < 0.046))   # the boot top's own vertices
    ringv = key(lay.V) & key(R['P'])
    json.dumps(rec, default=float)                                  # the record is what the slot JSON gets
    return {'roles': sorted(set(zip(lay.role.tolist(), lay.prov.tolist()))), 'skin_faces': int(((lay.role == 'skin') & (lay.prov != 'lip')).sum()),
            'ring_vertices': len(ringv), 'rec_ring_vertices': rec['ring_vertices'], 'stitch': rec.get('stitch'), 'follow': fl is not None,
            'top_move_mm': round(float(np.linalg.norm((U1 - lay.V)[top], axis=1).min() * 1000), 2) if len(top) else None,
            'max_move_mm': round(float(np.linalg.norm(U1 - lay.V, axis=1).max() * 1000), 2), 'edges': edges(lay.F[lay.prov != 'backing']),
            'lips': rec['end_caps'].get('lips', 0), 'caps': len(rec['neck_caps']), 'band': sorted(rec['band'])}
print(json.dumps({'garment': facts('garment'), 'weld': facts(None)}, default=float))
"""
        out = self.run_py(code, timeout=600)
        g, w = out['garment'], out['weld']
        self.assertEqual((g['skin_faces'], g['ring_vertices'], g['rec_ring_vertices'], g['caps'], g['band']), (0, 0, 0, 0, []), g)
        self.assertEqual(g['roles'], [['primary', 'lip'], ['primary', 'tripo'], ['skin', 'lip']], g['roles'])
        self.assertEqual((g['stitch']['method'], g['stitch']['counts']['skin_faces'], g['stitch']['counts']['ring_vertices_pinned'], g['follow']),
                         ('garment', 0, 0, True), g['stitch'])
        self.assertEqual(g['stitch']['constants']['lip_depth_mm'], 12.0)
        self.assertGreaterEqual(g['lips'], 1)
        self.assertGreater(g['stitch']['counts']['lip_faces'], 0)
        self.assertEqual(g['edges'][0], 0)                                                    # closed by the lips
        self.assertGreater(g['top_move_mm'], 10.0)                                            # 15 mm inside the body, 10 mm from the ring: lifted freely
        self.assertGreater(w['skin_faces'], 0)
        self.assertEqual((w['ring_vertices'], w['stitch'], w['follow']), (12, None, False), w)
        self.assertLess(w['top_move_mm'], g['top_move_mm'] / 2)                               # welded: held back near the pinned ring

    def test_the_seam_move_is_spread_over_the_layer(self):
        """layers.snap_to_rings, SEAM_SPREAD_MM (2026-12-10): a skin tube with 16 vertices round, rows 10 mm apart, cut at a ring of 12: the
        seam vertices move along the ring onto its vertices. With the two follow rows (the switch off) only the first two rows follow and the third
        stays; with the spread the move fades smoothly over the reach (every row moves less than the one before, nothing beyond it). Both
        join the ring all round without a turned face, and a held vertex stays where it is."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
def tube(zs, r, n, caps=False, turn=0.):
    V = [[r * np.cos(2 * np.pi * j / n + turn), r * np.sin(2 * np.pi * j / n + turn), z] for z in zs for j in range(n)]
    F = []
    for i in range(len(zs) - 1):
        for j in range(n):
            a, b, c, d = i * n + j, i * n + (j + 1) % n, (i + 1) * n + j, (i + 1) * n + (j + 1) % n
            F += [(a, b, c), (b, d, c)]
    if caps:
        t, b = len(V), len(V) + 1
        V += [[0, 0, zs[0]], [0, 0, zs[-1]]]
        F += [(t, (j + 1) % n, j) for j in range(n)] + [(b, (len(zs) - 1) * n + j, (len(zs) - 1) * n + (j + 1) % n) for j in range(n)]
    return np.array(V, float), np.array(F)
BV, BF = tube(np.round(np.linspace(0.5, -0.5, 21), 6), 0.06, 12, caps=True)
body = gd.bf.Body(BV, BF, (BV[BF].mean(1)[:, 2] < 0).astype(int), ['thigh_stretch.r', 'leg_stretch.r'])
rings = L.rings_of(body, [0], gd)
zs = np.round(np.arange(0.2, -0.0401, -0.01), 6)                    # rows every 10 mm; the seam is z = 0
V, F = tube(zs, 0.06, 16, turn=0.1)
m = Mesh(V, F, ['skin'] * len(F), (V[F].mean(1)[:, 2] < 0).astype(int), 'tripo')
lay, seam, notes = L.select_layer(m, [0], rings, body, gd)
row = np.round(lay.V[:, 2] * 100).astype(int)                        # the row of each vertex, in cm above the seam
out = {'seam_edges': notes['seam_edges']}
hold = (row == 2) & (lay.V[:, 0] > 0.055)                            # for the last run: a few vertices of the second row are held
for tag, mm, hd in (('rows', 0., None), ('spread', 50., None), ('held', 50., hold)):
    L.SEAM_SPREAD_MM = mm
    sn, nt = L.snap_to_rings(lay, seam, rings, gd, body, hold=hd)
    mv = np.linalg.norm(sn.V[:len(lay.V)] - lay.V, axis=1) * 1000
    out[tag] = {'joined': L._joined(gd.compact(sn), rings[0]), 'folded': nt['faces_folded'], 'max_move_mm': nt['max_move_mm'],
                'row_mean_mm': [float(mv[row == r].mean()) for r in range(1, 13)], 'seam_rows': sorted(set(row[np.unique(np.array([e[:2] for e in seam]))].tolist())), 'held_mm': float(mv[hd].max()) if hd is not None else None}
print(json.dumps(out))
'''
        out = self.run_py(code)
        rows, spread = out['rows']['row_mean_mm'], out['spread']['row_mean_mm']
        for tag in ('rows', 'spread', 'held'):
            self.assertEqual((out[tag]['joined'], out[tag]['folded']), ('12/12', 0), out[tag])
            self.assertGreater(out[tag]['max_move_mm'], 5.0)
        self.assertGreater(rows[1], 0.1)                                                          # the two follow rows ...
        self.assertEqual(rows[2:], [0.0] * 10)                                                    # ... and nothing after them
        self.assertTrue(all(a > b for a, b in zip(spread[:4], spread[1:5])), spread)              # fading row by row
        self.assertGreater(spread[2], 0.1)
        self.assertGreater(spread[0], rows[0])
        self.assertEqual(spread[6:], [0.0] * 6)                                                   # nothing beyond the reach (2.5 seam edges: 59 mm)
        self.assertEqual(out['held']['held_mm'], 0.0)

    def test_the_skin_bridge_joins_a_floating_shoe_to_its_ring(self):
        """layers.skin_bridge (user 2026-12-10: a blank band of shin under swapped outfit shoes): a shoe layer that is only a garment tube low
        on the shin (no generated skin, 0/12 knee ring edges) gets the game body's shin faces from the ring down to the shoe's collar, plus one
        overlap row tucked 4 mm into the body under the collar (and, where the module's own trousers lie inside the body, that much deeper): skin, prov 'skinfill', the same at every Amount, the ring joined 12/12, nothing
        further down (the layer covers it). A ring the garment crosses all round, a ring already joined and a ring that is no knee / ankle ring
        are left alone; ring edges the layer already has a face on never get a second one."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
def tube(zs, r, n=12, caps=False):
    V = [[r * np.cos(2 * np.pi * j / n), r * np.sin(2 * np.pi * j / n), z] for z in zs for j in range(n)]
    F = []
    for i in range(len(zs) - 1):
        for j in range(n):
            a, b, c, d = i * n + j, i * n + (j + 1) % n, (i + 1) * n + j, (i + 1) * n + (j + 1) % n
            F += [(a, b, c), (b, d, c)]
    if caps:
        t, b = len(V), len(V) + 1
        V += [[0, 0, zs[0]], [0, 0, zs[-1]]]
        F += [(t, (j + 1) % n, j) for j in range(n)] + [(b, (len(zs) - 1) * n + j, (len(zs) - 1) * n + (j + 1) % n) for j in range(n)]
    return np.array(V, float), np.array(F)
bz = np.round(np.linspace(0.5, -0.5, 21), 6)                       # the leg: thigh above z = 0, shin below; rows every 50 mm
BV, BF = tube(bz, 0.06, caps=True)
body = gd.bf.Body(BV, BF, (BV[BF].mean(1)[:, 2] < 0).astype(int), ['thigh_stretch.r', 'leg_stretch.r'])
rings = L.rings_of(body, [1], gd)                                   # the shin's slot: the knee ring
def shoe(z_top, z_bottom=-0.5):
    V, F = tube(np.round(np.linspace(z_top, z_bottom, 5), 6), 0.07)
    return Mesh(V, F, ['primary'] * len(F), [1] * len(F), 'tripo')
def facts(lay, joined='0/12', legs=(1,), U=None, under=None):
    U = lay.V.copy() if U is None else U
    out, U2, nt = L.skin_bridge(lay, U, body, [1], rings, [joined], list(legs), gd, under=under)
    if not nt.get('faces'):
        return {'notes': nt, 'faces_added': int(len(out.F) - len(lay.F))}
    sk = out.prov == 'skinfill'
    vs = np.unique(out.F[sk])
    rad = np.linalg.norm(out.V[vs][:, :2], axis=1)
    z = out.V[vs][:, 2]
    return {'notes': nt, 'faces_added': int(sk.sum()), 'roles': sorted(set(out.role[sk].tolist())), 'parts': sorted(set(out.part[sk].tolist())),
            'joined': L._joined(out, rings[0]), 'zmin': float(z.min()), 'zmax': float(z.max()),
            'tucked_z': sorted(set(np.round(z[rad < 0.0599], 6).tolist())), 'tuck_mm': sorted(set(np.round((0.06 - rad[rad < 0.0599]) * 1000, 3).tolist())),
            'static': float(np.abs(U2[vs] - out.V[vs]).max()), 'old_unchanged': bool((out.F[:len(lay.F)] == lay.F).all() and (out.V[:len(lay.V)] == lay.V).all()),
            'outward': bool((np.cross(out.V[out.F[sk][:, 1]] - out.V[out.F[sk][:, 0]], out.V[out.F[sk][:, 2]] - out.V[out.F[sk][:, 0]]) * out.V[out.F[sk]].mean(1) * [1, 1, 0]).sum(1).min() > 0)}
res = {'low_shoe': facts(shoe(-0.31)), 'over_the_ring': facts(shoe(0.1)), 'already_joined': facts(shoe(-0.31), joined='12/12'),
       'not_a_leg_ring': facts(shoe(-0.31), legs=(7,))}
TV, TF = tube([-0.02, -0.2], 0.05)                                 # the module's trousers (another layer's), 10 mm inside the game shin
res['under_trousers'] = facts(shoe(-0.31), under=(TV, TF))
# a layer that already has skin on half the ring's edges
SV, SF = tube([0.0, -0.05], 0.06)
half = np.flatnonzero(SV[SF].mean(1)[:, 0] > 0)
lay = shoe(-0.31)
both = Mesh(np.r_[lay.V, SV], np.r_[lay.F, SF[half] + len(lay.V)], np.r_[lay.role, ['skin'] * len(half)], np.r_[lay.part, [1] * len(half)], 'tripo')
j0 = L._joined(both, rings[0])
r = facts(both, joined=j0)
res['half_joined'] = {'before': j0, 'joined': r.get('joined'), 'use': sorted({sum(u) for u in L._ring_edge_use(L.skin_bridge(both, both.V.copy(), body, [1], rings, [j0], [1], gd)[0], rings[0])})}
print(json.dumps(res))
'''
        out = self.run_py(code)
        low = out['low_shoe']
        self.assertEqual((low['joined'], low['roles'], low['parts']), ('12/12', ['skin'], [1]), low)
        self.assertEqual((low['notes']['faces'], low['notes']['overlap_faces']), (6 * 24, 24), low['notes'])   # 0 to -300 mm bare, one row under the collar
        self.assertEqual((low['zmax'], low['zmin']), (0.0, -0.35))
        self.assertEqual(low['tucked_z'], [-0.35])                                               # only the row under the shoe is tucked
        self.assertEqual(len(low['tuck_mm']), 1)
        self.assertAlmostEqual(low['tuck_mm'][0], 4.0, delta=0.2)                                 # (along the vertex normal of a 12-sided tube)
        self.assertEqual((low['static'], low['old_unchanged'], low['outward']), (0.0, True, True))
        under = out['under_trousers']                                                            # rows -50 .. -200 lie under the trousers too
        self.assertEqual((under['joined'], under['tucked_z']), ('12/12', [-0.35, -0.2, -0.15, -0.1, -0.05]), under)
        self.assertGreater(min(under['tuck_mm'][:-1] if under['tuck_mm'][-1] < 5 else under['tuck_mm']), 3.5)
        self.assertGreater(max(under['tuck_mm']), 13.0)                                           # 10 mm of trousers + the 4 mm tuck
        self.assertLess(max(under['tuck_mm']), 15.5)
        for key in ('over_the_ring', 'already_joined', 'not_a_leg_ring'):
            self.assertEqual(out[key]['faces_added'], 0, out[key])
        self.assertEqual(out['over_the_ring']['notes']['rings']['0']['strip_covered'], out['over_the_ring']['notes']['rings']['0']['strip_faces'])
        self.assertEqual(out['already_joined']['notes']['rings']['0']['status'], 'joined')
        self.assertEqual((out['over_the_ring']['notes']['rings']['0']['status'], out['not_a_leg_ring']['notes']['rings']), ('covered', {}))
        half = out['half_joined']
        self.assertNotEqual(half['before'], '12/12')
        self.assertEqual(half['joined'], '12/12', half)
        self.assertEqual(half['use'], [1], half)                                            # one face on every ring edge, never two

    def test_arm_garment_and_the_hand_pick(self):
        """layers.arm_garment on a synthetic arm: a cuff mostly on the right forearm goes with forearm_gen.r, a ring on the left hand with
        hand_gen.l, a sleeve mostly on the upper arm stays with the outfit; layers.pick_hands: the elbow for two bare forearms, else the wrist."""
        code = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
names = ['spine_01.x', 'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l']
xs = np.linspace(-0.9, 0.9, 73)
k = 12
ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
V = np.concatenate([np.stack([np.full(k, x), 0.05 * np.cos(ang), 1.4 + 0.05 * np.sin(ang)], 1) for x in xs])
F = []
for i in range(len(xs) - 1):
    for j in range(k):
        a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
        F += [(a, c, b), (b, c, d)]
F = np.array(F)
X = V[F].mean(1)[:, 0]
part = np.array([0 if abs(x) < 0.2 else (0 if x > 0 else 3) + (1 if abs(x) < 0.5 else 2 if abs(x) < 0.75 else 3) for x in X])
body = types.SimpleNamespace(V=V, F=F, part=part, part_names=names, H=1.0)
role = np.array(['skin'] * len(F), dtype='<U10')
role[(X > 0.3) & (X < 0.51)] = 'primary'          # a sleeve: 0.2 on the upper arm, 0.01 on the forearm (under SLEEVE_SPLIT_MIN: stays whole)
role[(X > 0.62) & (X < 0.7)] = 'secondary'        # a cuff on the right forearm
role[(X < -0.8) & (X > -0.85)] = 'accent'         # a ring on the left hand
role[(X < -0.25) & (X > -0.7)] = 'tertiary'      # a full sleeve on the left: 0.25 on the upper arm, 0.2 on the forearm (44 %: under JOIN_WHOLE)
m = Mesh(V, F, role, part, 'tripo')
code, notes = L.arm_garment(m, body, gd)
got = {r: sorted(set(code[role == r].tolist())) for r in ('primary', 'secondary', 'accent', 'skin')}
sl = role == 'tertiary'
split = {'upper': sorted(set(code[sl & (np.isin(part, [4]))].tolist())), 'fore': sorted(set(code[sl & (part == 5)].tolist()))}
ev = lambda a, b: {s: {'forearm_skin': v} for s, v in (('r', a), ('l', b))}
print(json.dumps({'codes': got, 'split': split, 'notes': notes, 'pick': [L.pick_hands(ev(0.95, 0.9))['join'], L.pick_hands(ev(0.95, 0.5))['join'],
                                                          L.pick_hands(ev(None, 1.0))['join'], L.pick_hands(None)],
                  'evidence': L.hand_evidence(m, body, gd)['r']['forearm_skin']}))
'''
        out = self.run_py(code)
        self.assertEqual(out['codes'], {'primary': [0], 'secondary': [1], 'accent': [4], 'skin': [-1]}, out['notes'])
        self.assertEqual(out['split'], {'upper': [0], 'fore': [2]}, out['notes'])           # a sleeve across the elbow is cut there, whatever its share
        self.assertEqual(out['notes']['sleeves_split'], {'r': 0, 'l': 1})
        self.assertEqual(out['pick'], ['elbow', 'wrist', 'wrist', None])
        self.assertTrue(0.55 < out['evidence'] < 0.75, out['evidence'])          # (sleeve end + cuff on over a third of the forearm)

    def test_arm_garment_cuffs_rings_and_body_sleeves(self):
        """layers.arm_garment (user 2026-12-10): a cuff across the wrist stays with the forearm on BOTH sides whatever its hand share (44 % / 56 %:
        the old rule sent the second to hand_gen); a ring 90 % on the hand goes with hand_gen; a left / right pair is decided from the mean of its
        two hand shares (75 % / 86 %: both hand_gen with the mirror plane, one each without); a divided sleeve's faces past the wrist go to
        forearm_gen; the sleeves of a robe that is one piece with the body are divided at the elbows (BODY_SLEEVE_SPLIT), a few stray forearm
        faces are not."""
        code = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
names = ['spine_01.x', 'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l']
xs = np.round(np.linspace(-0.9, 0.9, 73), 6)      # 25 mm segments: spine |x| < 0.2, upper arm to 0.5, forearm to 0.75, hand to 0.9; right = x > 0
k = 12
ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
V = np.concatenate([np.stack([np.full(k, x), 0.05 * np.cos(ang), 1.4 + 0.05 * np.sin(ang)], 1) for x in xs])
F = []
for i in range(len(xs) - 1):
    for j in range(k):
        a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
        F += [(a, c, b), (b, c, d)]
F = np.array(F)
X = V[F].mean(1)[:, 0]
J = np.arange(len(F)) % (2 * k)                   # the face's place round its segment (0..23, neighbours in order)
part = np.array([0 if abs(x) < 0.2 else (0 if x > 0 else 3) + (1 if abs(x) < 0.5 else 2 if abs(x) < 0.75 else 3) for x in X])
body = types.SimpleNamespace(V=V, F=F, part=part, part_names=names, H=1.0)
def run(paint, x0=0.0):
    role = np.array(['skin'] * len(F), dtype='<U10')
    paint(role)
    code, notes = L.arm_garment(Mesh(V, F, role, part, 'tripo'), body, gd, x0)
    by = lambda sel: sorted(set(code[sel].tolist()))
    return role, by, notes
out = {}
def cuffs(role):
    role[(X > 0.625) & (X < 0.85)] = 'tertiary'   # right: 5 segments on the forearm, 4 on the hand (44 % on the hand)
    role[(X < -0.65) & (X > -0.875)] = 'tertiary' # left: 4 on the forearm, 5 on the hand (56 %)
role, by, notes = run(cuffs)
out['cuffs'] = {'r': by((role == 'tertiary') & (X > 0)), 'l': by((role == 'tertiary') & (X < 0)), 'pairs': notes['hand_pairs'],
                'shares': sorted(p['hand_share'] for p in notes['arm_pieces'])}
role, by, notes = run(cuffs, None)
out['cuffs_unpaired'] = {'r': by((role == 'tertiary') & (X > 0)), 'l': by((role == 'tertiary') & (X < 0)), 'shares': sorted(p['hand_share'] for p in notes['arm_pieces'])}
def ring(role):
    role[(X > 0.75) & (X < 0.825)] = 'accent'                       # 3 segments on the right hand (72 faces) ...
    role[(X > 0.725) & (X < 0.75) & (J < 8)] = 'accent'             # ... + 8 faces on the forearm: 90 % on the hand
role, by, notes = run(ring)
out['ring'] = {'codes': by(role == 'accent'), 'share': notes['arm_pieces'][0]['hand_share'], 'hand_gen.r': notes['hand_gen.r']}
def pair(role):
    role[(X > 0.725) & (X < 0.825)] = 'accent'                      # right: 1 forearm segment + 3 hand segments (75 %)
    role[(X < -0.75) & (X > -0.825)] = 'accent'                     # left: 12 forearm faces + 3 hand segments (86 %)
    role[(X < -0.725) & (X > -0.75) & (J < 12)] = 'accent'
role, by, notes = run(pair)
out['pair'] = {'r': by((role == 'accent') & (X > 0)), 'l': by((role == 'accent') & (X < 0)), 'pairs': notes['hand_pairs']}
role, by, notes = run(pair, None)
out['pair_unpaired'] = {'r': by((role == 'accent') & (X > 0)), 'l': by((role == 'accent') & (X < 0)), 'pairs': notes['hand_pairs']}
def sleeve(role):
    role[(X > 0.3) & (X < 0.8)] = 'secondary'                       # a right sleeve from the upper arm to past the wrist
role, by, notes = run(sleeve)
out['sleeve'] = {'upper': by((role == 'secondary') & (part == 1)), 'fore': by((role == 'secondary') & (part == 2)), 'hand': by((role == 'secondary') & (part == 3)),
                 'split': notes['sleeves_split']}
def robe(role):
    role[(X > -0.7) & (X < 0.8)] = 'primary'                        # one piece: the body, both upper arms, both forearms, the right one past the wrist
res = {}
for on in (True, False):
    L.BODY_SLEEVE_SPLIT = on
    role, by, notes = run(robe)
    g = role == 'primary'
    res[on] = {'body': by(g & np.isin(part, [0, 1, 4])), 'fore_r': by(g & (part == 2)), 'hand_r': by(g & (part == 3)), 'fore_l': by(g & (part == 5)),
               'split': notes['body_sleeves_split'], 'sleeves': notes['sleeves_split'], 'cm2': notes['garment_cm2']}
L.BODY_SLEEVE_SPLIT = True
out['robe'], out['robe_off'] = res[True], res[False]
def stray(role):
    role[(X > -0.5) & (X < 0.5)] = 'primary'                        # a tunic to the elbows ...
    role[(X > 0.5) & (X < 0.525) & (J < 12)] = 'primary'            # ... + half a segment of forearm faces (5 % of the forearm): stays whole
role, by, notes = run(stray)
out['stray'] = {'codes': by(role == 'primary'), 'split': notes['body_sleeves_split']}
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual((out['cuffs']['r'], out['cuffs']['l'], out['cuffs']['pairs']), ([1], [2], 1), out['cuffs'])     # both with the forearm
        self.assertEqual(out['cuffs']['shares'], [0.5, 0.5])                                                             # (the pair's mean)
        self.assertEqual((out['cuffs_unpaired']['r'], out['cuffs_unpaired']['l']), ([1], [2]), out['cuffs_unpaired'])     # ... also each on its own share
        self.assertEqual(out['cuffs_unpaired']['shares'], [0.444, 0.556])
        self.assertEqual((out['ring']['codes'], out['ring']['share'], out['ring']['hand_gen.r']), ([3], 0.9, 1), out['ring'])
        self.assertEqual((out['pair']['r'], out['pair']['l'], out['pair']['pairs']), ([3], [4], 1), out['pair'])         # decided together
        self.assertEqual((out['pair_unpaired']['r'], out['pair_unpaired']['l'], out['pair_unpaired']['pairs']), ([1], [4], 0), out['pair_unpaired'])
        self.assertEqual(out['sleeve'], {'upper': [0], 'fore': [1], 'hand': [1], 'split': {'r': 1, 'l': 0}})             # past the wrist: still the forearm's
        self.assertEqual({k: out['robe'][k] for k in ('body', 'fore_r', 'hand_r', 'fore_l', 'split', 'sleeves')},
                         {'body': [0], 'fore_r': [1], 'hand_r': [1], 'fore_l': [2], 'split': {'r': 1, 'l': 1}, 'sleeves': {'r': 0, 'l': 0}}, out['robe'])
        self.assertGreater(out['robe']['cm2']['forearm_gen.r'], out['robe']['cm2']['forearm_gen.l'])
        self.assertEqual({k: out['robe_off'][k] for k in ('body', 'fore_r', 'hand_r', 'fore_l', 'split')},
                         {'body': [0], 'fore_r': [0], 'hand_r': [0], 'fore_l': [0], 'split': {'r': 0, 'l': 0}}, out['robe_off'])
        self.assertEqual(out['stray'], {'codes': [0], 'split': {'r': 0, 'l': 0}})

    def test_sleeves_are_cut_on_the_elbow_plane_and_share_one_move(self):
        """layers.elbow_cut / ElbowSeam (user 2026-12-10): a divided sleeve is cut on the plane of the game body's elbow ring (new vertices on the
        plane, the mesh stays welded, no area lost), the outfit's part and forearm_gen share the border's vertices, and after ElbowSeam the border
        has the recorded layer's Amount move in the following layer (vertices far from it keep their own); a mirrored forearm's border lies on the
        other arm's border line at Amount 0 and 100."""
        code = r'''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
from shell_slots import Mesh
names = ['spine_01.x', 'arm_stretch.r', 'forearm_stretch.r', 'hand.r', 'arm_stretch.l', 'forearm_stretch.l', 'hand.l']
k = 12
ang = np.linspace(0, 2 * np.pi, k, endpoint=False)
def tube(xs, radius):
    V = np.concatenate([np.stack([np.full(k, x), radius(x) * np.cos(ang), 1.4 + radius(x) * np.sin(ang)], 1) for x in xs])
    F = []
    for i in range(len(xs) - 1):
        for j in range(k):
            a, b, c, d = i * k + j, i * k + (j + 1) % k, (i + 1) * k + j, (i + 1) * k + (j + 1) % k
            F += [(a, c, b), (b, c, d)]
    return V, np.array(F)
def parts(V, F):
    X = V[F].mean(1)[:, 0]
    return X, np.array([0 if abs(x) < 0.2 else (0 if x > 0 else 3) + (1 if abs(x) < 0.5 else 2 if abs(x) < 0.75 else 3) for x in X])
BV, BF = tube(np.round(np.linspace(-0.9, 0.9, 73), 6), lambda x: 0.04)      # the game body: elbow rings at x = +-0.5, right = x > 0
body = types.SimpleNamespace(V=BV, F=BF, part=parts(BV, BF)[1], part_names=names, H=1.0)
planes = L.elbow_planes(body, gd)
V, F = tube(np.round(np.linspace(-0.89, 0.91, 73), 6), lambda x: 0.05 if x > 0 else 0.06)   # the module: rings 10 mm off the body's, the left arm thicker
X, part = parts(V, F)
role = np.array(['skin'] * len(F), dtype='<U10')
role[(np.abs(X) > 0.3) & (np.abs(X) < 0.7)] = 'primary'                    # a sleeve on each arm, across the elbow
m = Mesh(V, F, role, part, 'tripo')
detail = {}
code, notes = L.arm_garment(m, body, gd, 0.0, detail)
def open_edges(Fx):
    e = np.sort(np.concatenate([Fx[:, [0, 1]], Fx[:, [1, 2]], Fx[:, [2, 0]]]), 1)
    return int((np.unique(e, axis=0, return_counts=True)[1] == 1).sum())
m2, code2, borders, cn = L.elbow_cut(m, code, detail['divided'], body, gd)
g = m2.role != 'skin'
cx = m2.V[m2.F].mean(1)[:, 0]
out = {'planes': {s: [round(float(planes[s][0][0]), 6), round(float(planes[s][1][0]), 6)] for s in 'rl'}, 'split': notes['sleeves_split'], 'cut': cn,
       'open': [open_edges(m.F), open_edges(m2.F)], 'area': [float(m.tri_area().sum()), float(m2.tri_area().sum())],
       'garment_area': [float(m.tri_area()[role != 'skin'].sum()), float(m2.tri_area()[g].sum())],
       'border_x': {s: sorted(set(np.round(borders[s]['P'][:, 0], 9).tolist())) for s in 'rl'},
       'codes': {'r_before': sorted(set(code2[g & (cx > 0) & (cx < 0.5)].tolist())), 'r_beyond': sorted(set(code2[g & (cx > 0.5)].tolist())),
                 'l_before': sorted(set(code2[g & (cx < 0) & (cx > -0.5)].tolist())), 'l_beyond': sorted(set(code2[g & (cx < -0.5)].tolist()))}}
# two layers with different Amount moves: the outfit part of the sleeves, and the right forearm part
seam = L.ElbowSeam(borders, 0.0)
def layer(mesh, mask):
    lay = gd.compact(mesh.subset(mask))
    return lay
lo = layer(m2, code2 == 0)
Uo = lo.V + [0, 0, 0.01]
out['record'] = seam.apply('outfit', lo, Uo, gd)['sides']['r']['found']
lf = layer(m2, code2 == 1)
Uf = lf.V + [0, 0, 0.03]
nt = seam.apply('forearm_gen.r', lf, Uf, gd)
on = np.abs(lf.V[:, 0] - 0.5) < 1e-9
far = lf.V[:, 0] > 0.5 + L.ELBOW_SEAM_BLEND_MM / 1000 + 0.03
out['follow'] = {'found': nt['sides']['r']['found'], 'border_dz_mm': sorted(set(np.round((Uf - lf.V)[on, 2] * 1000, 6).tolist())),
                 'far_dz_mm': sorted(set(np.round((Uf - lf.V)[far, 2] * 1000, 6).tolist())), 'border': int(on.sum()),
                 'between': bool((((Uf - lf.V)[~on & ~far, 2] > 0.01 - 1e-9) & ((Uf - lf.V)[~on & ~far, 2] < 0.03 + 1e-9)).all())}
out['hold'] = [len(seam.hold('forearm_gen.r')), seam.hold('hand_gen.r') is None, round(float(seam.hold('forearm_gen_froml.r')[:, 0].min()), 6)]
# the left forearm part mirrored onto the right arm: radius 60 mm against the right sleeve's 50 mm
ml = gd.mirror_mesh(m2, 0.0, body)
lm = layer(ml, code2 == 2)
Um = lm.V + [0, 0, 0.03]
nm = seam.apply('forearm_gen_froml.r', lm, Um, gd)
Q, E, D = borders['r']['P'], borders['r']['E'], seam.D['r']
def to_line(P, Qx):
    A, B = Qx[E[:, 0]], Qx[E[:, 1]]
    t = np.clip(((P[:, None] - A[None]) * (B - A)[None]).sum(2) / ((B - A) ** 2).sum(1)[None], 0, 1)
    return float(np.linalg.norm(A[None] + t[..., None] * (B - A)[None] - P[:, None], axis=2).min(1).max())
bm = np.abs(lm.V[:, 0] - 0.5) < 1e-9
out['mirror'] = {'found': nm['sides']['r']['found'], 'to_line_mm_max': nm['sides']['r']['to_line_mm_max'], 'border': int(bm.sum()),
                 'a0_mm': to_line(lm.V[bm], Q) * 1000, 'a100_mm': to_line(Um[bm], Q + D) * 1000}
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual(out['planes'], {'r': [0.5, 1.0], 'l': [-0.5, -1.0]})                    # through the ring, towards the hand
        self.assertEqual(out['split'], {'r': 1, 'l': 1})
        self.assertEqual((out['cut']['r']['edges_split'], out['cut']['r']['border_vertices'], out['cut']['r']['border_edges']), (24, 24, 24), out['cut'])
        self.assertEqual(out['open'][0], out['open'][1])                                          # still welded: only the tube's two ends are open
        self.assertAlmostEqual(out['area'][0], out['area'][1], places=9)
        self.assertAlmostEqual(out['garment_area'][0], out['garment_area'][1], places=9)
        self.assertEqual(out['border_x'], {'r': [0.5], 'l': [-0.5]})                             # a straight border on the plane
        self.assertEqual(out['codes'], {'r_before': [0], 'r_beyond': [1], 'l_before': [0], 'l_beyond': [2]})
        self.assertEqual((out['record'], out['follow']['found'], out['follow']['border']), (24, 24, 24))
        self.assertEqual(out['follow']['border_dz_mm'], [10.0])                                   # the recorded layer's move, not its own 30 mm
        self.assertEqual(out['follow']['far_dz_mm'], [30.0])
        self.assertTrue(out['follow']['between'])
        self.assertEqual(out['hold'], [24, True, 0.5])
        self.assertEqual((out['mirror']['found'], out['mirror']['border']), (24, 24))
        self.assertGreater(out['mirror']['to_line_mm_max'], 9.0)                                  # 60 mm against 50 mm: it was moved onto the line
        self.assertLess(out['mirror']['a0_mm'], 1e-6)
        self.assertLess(out['mirror']['a100_mm'], 1e-6)

    def test_shoulder_split_on_synthetic_meshes(self):
        """The shoulder split (user 2026-12-03, layers.SHOULDER_SPLIT_RACES): on a sphere body with a head cap, two arm patches and a spine, a
        garment sphere inside it moved out radially: w is in [0, 1], 1 over the middle of the top (spine above the armpit, head), 0 low on the torso, and smooth
        over the garment (no edge step over 0.35); no face turns for any mix of the sliders; the weighted inside curves exist. The split GLB has
        the targets ['fill', 'fill_shoulders'] whose deltas add up to the single 'fill' delta (positions and normals) and scale with (1 - w) / w.
        An open tube through fix_backfaces: `vsrc` maps every backing vertex to the vertex it backs, and the backing faces carry both targets
        (each the original's share within 0.05 mm). A layer without the split: glb_bytes is byte-identical to the code before the split (a
        fixed mesh's sha256) with the single target 'fill'."""
        code = r'''
import hashlib, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[1] + '/checks')
import numpy as np
from scipy.spatial import ConvexHull
import layers as L
import geodiv as gd
import backfaces as B
import glbread2
from shell_slots import Mesh, glb_bytes
def sphere(n):
    i = np.arange(n) + 0.5
    phi, th = np.arccos(1 - 2 * i / n), np.pi * (1 + 5 ** 0.5) * i
    U = np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)
    F = ConvexHull(U).simplices
    F = np.where((np.einsum('ij,ij->i', np.cross(U[F[:, 1]] - U[F[:, 0]], U[F[:, 2]] - U[F[:, 0]]), U[F].mean(1)) < 0)[:, None], F[:, [0, 2, 1]], F)
    return U, F
U, F = sphere(900)
BV = U * 0.3 + [0, 0, 0.6]
C = BV[F].mean(1)
names = ['spine_01.x', 'arm_stretch.l', 'arm_stretch.r', 'head.x', 'hand.l']
part = np.zeros(len(F), int)
part[(C[:, 2] > 0.66) & (C[:, 0] > 0.15)] = 1
part[(C[:, 2] > 0.66) & (C[:, 0] < -0.15)] = 2
part[C[:, 2] > 0.85] = 3
part[(C[:, 2] < 0.45) & (C[:, 0] > 0.2)] = 4
body = gd.bf.Body(BV, F, part, names)
body._race = 'no_such_race'                       # no rig file: the arm axis from the geometry
GU, GF = sphere(600)
lay = Mesh(GU * 0.26 + [0, 0, 0.6], GF, 'primary', 0, 'tripo')
U1 = GU * 0.32 + [0, 0, 0.6]
w, notes = L.shoulder_split(lay, U1, body, gd)
E = np.unique(np.sort(np.concatenate([GF[:, [0, 1]], GF[:, [1, 2]], GF[:, [2, 0]]]), axis=1), axis=0)
out = {'w': [float(w.min()), float(w.max())], 'top': float(w[(lay.V[:, 2] > 0.75) & (np.abs(lay.V[:, 0]) < 0.08)].min()), 'low': float(w[lay.V[:, 2] < 0.42].max()),
       'step': float(np.abs(w[E[:, 0]] - w[E[:, 1]]).max()), 'folds': notes['folds'], 'armpit': notes['armpit_z_mm'], 'arm_from': notes['arm_axis_from'],
       'target': notes['target']}
rest = L.inside_curve(lay, U1, body, gd, weight=1 - w)
sh = L.inside_curve(lay, U1, body, gd, weight=w)
out['curves'] = [rest['curve'][0], rest['curve'][-1], sh['curve'][0], sh['curve'][-1], rest['garment_cm2'] + sh['garment_cm2'],
                 L.inside_curve(lay, U1, body, gd)['garment_cm2']]
d = Path(tempfile.mkdtemp())
(d / 'one.glb').write_bytes(glb_bytes(lay, U1))
(d / 'two.glb').write_bytes(glb_bytes(lay, U1, split=('fill_shoulders', w)))
V0 = glbread2.read(d / 'one.glb')[0]
D1 = glbread2.read(d / 'one.glb', morph='fill')[0] - V0
Dr = glbread2.read(d / 'two.glb', morph='fill')[0] - V0
Ds = glbread2.read(d / 'two.glb', morph='fill_shoulders')[0] - V0
wc = w[GF].reshape(-1)                            # per corner (the GLB is unindexed, one primitive here)
js = lambda p: json.loads(p.read_bytes()[20:20 + int.from_bytes(p.read_bytes()[12:16], 'little')])
b = (d / 'two.glb').read_bytes()
j2 = js(d / 'two.glb')
acc = j2['meshes'][0]['primitives'][0]['targets']
binoff = 20 + int.from_bytes(b[12:16], 'little') + 8
def arr(i):
    a = j2['accessors'][i]; v = j2['bufferViews'][a['bufferView']]
    return np.frombuffer(b, np.float32, a['count'] * 3, binoff + v.get('byteOffset', 0)).reshape(-1, 3)
b1 = (d / 'one.glb').read_bytes(); j1 = js(d / 'one.glb'); off1 = 20 + int.from_bytes(b1[12:16], 'little') + 8
a1 = j1['accessors'][j1['meshes'][0]['primitives'][0]['targets'][0]['NORMAL']]; v1 = j1['bufferViews'][a1['bufferView']]
N1 = np.frombuffer(b1, np.float32, a1['count'] * 3, off1 + v1.get('byteOffset', 0)).reshape(-1, 3)
out['glb'] = {'names': j2['meshes'][0]['extras']['targetNames'], 'names_one': j1['meshes'][0]['extras']['targetNames'],
              'sum_mm': float(np.abs(Dr + Ds - D1).max() * 1000), 'scale_mm': float(np.abs(Ds - D1 * wc[:, None]).max() * 1000),
              'normal_sum': float(np.abs(arr(acc[0]['NORMAL']) + arr(acc[1]['NORMAL']) - N1).max())}
# backing faces: an open tube, a plain shift, w by height
m, zs = 16, np.linspace(.5, 1., 6)
ang = np.arange(m) * 2 * np.pi / m
TV = np.array([[.1 * np.cos(a), .1 * np.sin(a), z] for z in zs for a in ang])
TF = np.array([f for i in range(len(zs) - 1) for j in range(m)
               for f in ([i * m + j, i * m + (j + 1) % m, (i + 1) * m + (j + 1) % m], [i * m + j, (i + 1) * m + (j + 1) % m, (i + 1) * m + j])])
shift = np.array([0.02, 0, 0.01])
class Occ:
    V = np.array([[5., 5, 5], [5.01, 5, 5], [5, 5.01, 5], [5, 5, 5.01]])
    F = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
tw = (TV[:, 2] - 0.5) / 0.5
l2, u2, n = B.fix_backfaces(Mesh(TV, TF, 'primary', 0, 'tripo'), TV + shift, Occ())
w2 = tw[l2.vsrc]
back = l2.F[len(TF):].ravel()
(d / 'tube.glb').write_bytes(glb_bytes(l2, u2, split=('fill_shoulders', w2)))
V0 = glbread2.read(d / 'tube.glb')[0]
Mat = glbread2.read(d / 'tube.glb')[2]
Tr = glbread2.read(d / 'tube.glb', morph='fill')[0] - V0
Ts = glbread2.read(d / 'tube.glb', morph='fill_shoulders')[0] - V0
sel = np.repeat(np.array([str(x).endswith(':backing') for x in Mat]), 3)   # (per face -> per corner: the GLB is unindexed)
sg = shift                                        # (glbread2 returns builder Z-up positions)
# per face corner in GLB order: faces of each material in order; read back the corner weights the same way
order = []
for role, prov in sorted(set(zip(l2.role.tolist(), l2.prov.tolist()))):
    order += np.flatnonzero((l2.role == role) & (l2.prov == prov)).tolist()
CW = w2[l2.F[order]].reshape(-1)
out['tube'] = {'backing': int(n['backing_faces']), 'vsrc_len': int(len(l2.vsrc)) == len(l2.V),
               'vsrc_back_same': bool(np.abs(l2.V[len(TV):] - TV[l2.vsrc[len(TV):]]).max() < 0.001),
               'rest_mm': float(np.abs(Tr[sel] - (1 - CW[sel])[:, None] * sg).max() * 1000),
               'sh_mm': float(np.abs(Ts[sel] - CW[sel][:, None] * sg).max() * 1000),
               'sum_mm': float(np.abs(Tr + Ts - sg).max() * 1000)}
# no split: the bytes of the code before 2026-12-03 (sha256 computed with that code)
rng = np.random.default_rng(3)
V = rng.random((40, 3)); F2 = rng.integers(0, 40, (60, 3)); F2 = F2[(F2[:, 0] != F2[:, 1]) & (F2[:, 1] != F2[:, 2]) & (F2[:, 0] != F2[:, 2])]
role = np.where(np.arange(len(F2)) % 3 == 0, 'skin', 'primary'); prov = np.where(np.arange(len(F2)) % 4 == 0, 'backing', 'tripo')
out['golden'] = hashlib.sha256(glb_bytes(Mesh(V, F2, role, 0, prov), V + rng.random((40, 3)) * 0.05)).hexdigest()
out['races'] = list(L.SHOULDER_SPLIT_RACES)
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual(out['races'], ['gnome_female'])
        self.assertEqual(out['target'], 'fill_shoulders')
        self.assertTrue(0.0 <= out['w'][0] and out['w'][1] <= 1.0, out)
        self.assertGreater(out['top'], 0.7, out)                                             # (the arm patches beside it pull the smoothed weight down a little)
        self.assertLess(out['low'], 0.05, out)
        self.assertLess(out['step'], 0.35, out)
        self.assertEqual(out['folds']['left'], 0, out)
        self.assertEqual(out['folds']['left_extremes'], {'a1_b0': 0, 'a0_b1': 0}, out)
        self.assertEqual(set(out['arm_from'].values()), {'geometry'})
        self.assertTrue(600 < out['armpit'] < 720, out)
        self.assertGreater(out['curves'][0], 0.9, out)                                        # the garment 40 mm inside: all of it at 0 ...
        self.assertGreater(out['curves'][2], 0.9, out)
        self.assertLess(out['curves'][1] + out['curves'][3], 0.02, out)                       # ... none at 100 (20 mm outside)
        self.assertAlmostEqual(out['curves'][4], out['curves'][5], delta=out['curves'][5] * 0.01)   # the weighted areas add up to the whole
        g = out['glb']
        self.assertEqual((g['names'], g['names_one']), (['fill', 'fill_shoulders'], ['fill']))
        self.assertLess(g['sum_mm'], 0.001, g)
        self.assertLess(g['scale_mm'], 0.001, g)
        self.assertLess(g['normal_sum'], 1e-5, g)
        t = out['tube']
        self.assertGreater(t['backing'], 0, t)
        self.assertTrue(t['vsrc_len'] and t['vsrc_back_same'], t)
        self.assertLess(t['rest_mm'], 0.05, t)
        self.assertLess(t['sh_mm'], 0.05, t)
        self.assertLess(t['sum_mm'], 0.05, t)
        self.assertEqual(out['golden'], 'd900ab9277e407f8403f1c5abbd9e5243da7e6ed0c1c222b3dbc029b85d99708')

    def test_backfaces_on_synthetic_meshes(self):
        """backfaces.fix_backfaces (user 2026-12-02): an inside-out closed cube is turned over whole; a single face wound against its neighbours
        on an outward cube is flipped back; an open tube seen down its ends gets backing faces (reversed winding, BACKING_MM behind, prov
        'backing', appended, the 'fill' delta of their originals, a GLB with material 'primary:backing' that build.check_glb accepts); a closed
        outward mesh changes in nothing."""
        code = r'''
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import numpy as np
from scipy.spatial import ConvexHull
import backfaces as B
import build
from shell_slots import Mesh, glb_bytes
class Body:                                       # a small closed tetrahedron far from everything: the occluder
    V = np.array([[5., 5, 5], [5.01, 5, 5], [5, 5.01, 5], [5, 5, 5.01]])
    F = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
def outward(V, F):
    c = V.mean(0)
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    return np.where(((n * (V[F].mean(1) - c)).sum(1) < 0)[:, None], F[:, ::-1], F)
def cube(s=0.2):
    V = np.array([[x, y, z] for x in (-s, s) for y in (-s, s) for z in (1 - s, 1 + s)], float)
    return V, outward(V, ConvexHull(V).simplices)
def agree(V, F):                                  # every welded edge used once each way
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    return len({tuple(e) for e in E.tolist()}) == len(E)
out = {}
V, F = cube()
lay, U1 = Mesh(V, F[:, ::-1], 'primary', 0, 'tripo'), V * 1.1
l2, u2, n = B.fix_backfaces(lay, U1, Body())
out['cube_inside_out'] = [n['components_flipped'], n['faces_flipped'], n['backing_faces'], bool((l2.F == F).all()), n['back_px_before']['0'] > 0, n['back_px_after']['0']]
Fx = F.copy()
Fx[3] = Fx[3, ::-1]
l2, u2, n = B.fix_backfaces(Mesh(V, Fx, 'primary', 0, 'tripo'), U1, Body())
out['cube_one_face'] = [n['components_flipped'], n['faces_flipped'], n['backing_faces'], bool((l2.F == F).all()), agree(V, l2.F)]
k = np.arange(400) + .5
phi, th = np.arccos(1 - 2 * k / 400), np.pi * (1 + 5 ** .5) * k
S = np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1) * .3 + [0, 0, 1]
FS = outward(S, ConvexHull(S).simplices)
lay = Mesh(S, FS, 'primary', 0, 'tripo')
l2, u2, n = B.fix_backfaces(lay, S * 1.05, Body())
out['sphere'] = [n['components_flipped'], n['faces_flipped'], n['backing_faces'], bool((l2.F == FS).all()), bool((l2.V == S).all()), bool((u2 == S * 1.05).all()), n['back_px_before']]
m, zs = 16, np.linspace(.5, 1., 6)
ang = np.arange(m) * 2 * np.pi / m
TV = np.array([[.1 * np.cos(a), .1 * np.sin(a), z] for z in zs for a in ang])
TF = np.array([f for i in range(len(zs) - 1) for j in range(m)
               for f in ([i * m + j, i * m + (j + 1) % m, (i + 1) * m + (j + 1) % m], [i * m + j, (i + 1) * m + (j + 1) % m, (i + 1) * m + j])])
TU = TV + [0.02, 0, 0.01]                         # the 'fill' delta: a plain shift
lay = Mesh(TV, TF, 'primary', 0, 'tripo')
l2, u2, n = B.fix_backfaces(lay, TU, Body(), measure_after=True)
nb = n['backing_faces']
orig, back = l2.F[:len(TF)], l2.F[len(TF):]
NO = np.cross(TV[TF[:, 1]] - TV[TF[:, 0]], TV[TF[:, 2]] - TV[TF[:, 0]])
NO /= np.linalg.norm(NO, axis=1, keepdims=True)
Cb = l2.V[back].mean(1)
from scipy.spatial import cKDTree
d, i = cKDTree(TV[TF].mean(1)).query(Cb)
offs = ((Cb - TV[TF[i]].mean(1)) * NO[i]).sum(1) * 1000
NB = np.cross(l2.V[back[:, 1]] - l2.V[back[:, 0]], l2.V[back[:, 2]] - l2.V[back[:, 0]])
delta = (u2 - l2.V)[back.ravel()] - np.array([0.02, 0, 0.01])
p = Path(tempfile.mkdtemp()) / 'tube.glb'
p.write_bytes(glb_bytes(l2, u2))
problems, info = build.check_glb(p, need_morph=True)
js = json.loads(p.read_bytes()[20:20 + int.from_bytes(p.read_bytes()[12:16], 'little')])
out['tube'] = {'backing': nb, 'faces': len(l2.F), 'orig_same': bool((orig == TF).all()), 'prov': sorted(set(l2.prov[len(TF):].tolist())),
               'prov_orig': sorted(set(l2.prov[:len(TF)].tolist())), 'role': sorted(set(l2.role[len(TF):].tolist())),
               'offset_mm': [float(offs.min()), float(offs.max())], 'reversed': float(((NB * NO[i]).sum(1) < 0).mean()),
               'delta_mm': float(np.abs(delta).max() * 1000), 'glb_problems': problems, 'glb_faces': info['faces'],
               'materials': sorted(mm['name'] for mm in js['materials']), 'before': n['back_px_before'], 'after': n['back_px_after_measured']}
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual(out['cube_inside_out'][:4], [1, 0, 0, True], out)             # turned over whole, nothing else
        self.assertTrue(out['cube_inside_out'][4])
        self.assertEqual(out['cube_inside_out'][5], 0)
        self.assertEqual(out['cube_one_face'], [0, 1, 0, True, True], out)
        self.assertEqual(out['sphere'][:6], [0, 0, 0, True, True, True], out)          # a closed outward mesh: untouched
        self.assertEqual(out['sphere'][6], {'0': 0, '50': 0, '100': 0})
        t = out['tube']
        self.assertEqual(t['backing'], 160, t)                                            # an open tube's inside shows down both ends: all of it
        self.assertEqual(t['faces'], 320)
        self.assertTrue(t['orig_same'])
        self.assertEqual((t['prov'], t['prov_orig'], t['role']), (['backing'], ['tripo'], ['primary']))
        self.assertTrue(-0.51 < t['offset_mm'][0] <= t['offset_mm'][1] < -0.3, t['offset_mm'])   # behind the original, ~BACKING_MM
        self.assertEqual(t['reversed'], 1.0)
        self.assertLess(t['delta_mm'], 0.05, t)                                           # the original's 'fill' delta (a shift: exact)
        self.assertEqual((t['glb_problems'], t['glb_faces']), ([], 320))
        self.assertEqual(t['materials'], ['primary:backing', 'primary:tripo'])
        for a in ('0', '50', '100'):
            self.assertLess(t['after'][a], t['before'][a] * 0.05, t)

    def test_coherent_fill_on_a_sphere_body(self):
        """geodiv.coherent_fill (the Amount fill since 2026-12-02): a garment sphere 30 mm inside a sphere body (no creases: nothing is allowed to
        stay in) ends with every vertex and every face sample at least the margin outside it (within 1-1.5 mm); a small 'button' patch (accent,
        8 mm outside the panel) is a rider and keeps its offset to the panel under it within 3 mm; pinned ring vertices do not move and the rest
        still clears; no info value is a string (amount_morph reads one as a failed group). layers.amount_morph in both FILL_MODEs: 'coherent'
        has no inflate / face push and runs the averaging fold guard, 'legacy' runs inflate + fill_grouped + face push without it; another mode
        is a ValueError."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from scipy.spatial import ConvexHull
import geodiv as gd
import layers as L
from shell_slots import Mesh
def fib(n):
    k = np.arange(n) + .5
    phi, th = np.arccos(1 - 2 * k / n), np.pi * (1 + 5 ** .5) * k
    U = np.stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)], 1)
    F = ConvexHull(U).simplices
    n_ = np.cross(U[F[:, 1]] - U[F[:, 0]], U[F[:, 2]] - U[F[:, 0]])
    return U, np.where(((n_ * U[F].mean(1)).sum(1) < 0)[:, None], F[:, ::-1], F)
C = np.array([0., 0., 1.])
U, F = fib(600)
body = gd.bf.Body(U * .3 + C, F, np.zeros(len(F), int), ['spine_01.x'])
GU, GF = fib(400)
def shell(r):                                     # a garment sphere r inside the body + a small 'button' (accent) 8 mm outside it at +x
    V = GU * r + C
    ang = np.arange(6) * np.pi / 3
    c0 = C + np.array([r + .008, 0., 0.])
    P = np.r_[[c0], [c0 + .02 * np.array([0., np.cos(a), np.sin(a)]) for a in ang]]
    BF = np.array([[0, 1 + i, 1 + (i + 1) % 6] for i in range(6)]) + len(V)
    BF = np.where(((np.cross(P[BF[:, 1] - len(V)] - P[BF[:, 0] - len(V)], P[BF[:, 2] - len(V)] - P[BF[:, 0] - len(V)]))[:, 0] < 0)[:, None], BF[:, ::-1], BF)
    role = np.array(['primary'] * len(GF) + ['accent'] * 6)
    return Mesh(np.r_[V, P], np.r_[GF, BF], role, 0, 'tripo'), np.arange(len(V), len(V) + 7)
out = {}
m, btn = shell(.27)
margin = .005
U1, info = gd.coherent_fill(m, body, margin, ring_v=[])
d1 = body.measure(U1[:len(GU)])['d']
T = U1[GF]
dS = body.measure(np.einsum('kj,fjd->fkd', gd.FILL_FACE_SAMPLES, T).reshape(-1, 3))['d']
out['clear'] = [float((d1 >= margin - 1e-3).mean()), float(d1.min() * 1000), float((dS >= margin - 1e-3).mean()), float(dS.min() * 1000)]
out['strings'] = [k for k, v in info.items() if isinstance(v, str)]
out['riders'] = info.get('riders')
r0 = np.linalg.norm(m.V[btn] - C, axis=1) - .27                  # the button's offset from the panel before ...
pan = np.linalg.norm(U1[:len(GU)] - C, axis=1)
near = np.argsort(np.linalg.norm(GU * .27 + C - m.V[btn[0]], axis=1))[:6]
r1 = np.linalg.norm(U1[btn] - C, axis=1) - pan[near].mean()       # ... and after (the panel's moved radius under it)
out['button_offset_mm'] = [float(r0[0] * 1000), float(r1[0] * 1000), float(np.abs(r1 - r0).max() * 1000)]
out['moved_mm'] = [float(np.linalg.norm(U1 - m.V, axis=1).min() * 1000), float(np.linalg.norm(U1 - m.V, axis=1).max() * 1000)]
ring = np.flatnonzero(GU[:, 2] < -.9)                             # pinned: a 'ring' at the bottom
U2, info2 = gd.coherent_fill(m, body, margin, ring_v=ring)
out['pinned_still'] = bool(np.array_equal(U2[ring], m.V[ring]))
far = np.flatnonzero(GU[:, 2] > .5)
out['far_clear'] = float((body.measure(U2[far])['d'] >= margin - 1e-3).mean())
out['no_garment'] = gd.coherent_fill(Mesh(m.V, m.F, 'skin', 0, 'tripo'), body, margin)[1]
# the whole Amount morph in both modes (rings=(), no slot: the morph of a layer with no seams)
res = {}
for mode in ('coherent', 'legacy'):
    L.FILL_MODE = mode
    lay, _ = shell(.25)
    U3, notes = L.amount_morph(lay, body, np.zeros(0, np.int64), gd)
    d3 = body.measure(U3[:len(GU)])['d']
    res[mode] = {'clear': float((d3 >= 0).mean()), 'fill_keys': sorted(notes['fill']), 'mode': notes['fill_mode'],
                 'inflate': 'inflate' in notes, 'face_push': 'face_push' in notes, 'average': 'average' in notes['fold_guard'],
                 'warnings': notes.get('warnings', [])}
L.FILL_MODE = 'nonsense'
try:
    L.amount_morph(shell(.25)[0], body, np.zeros(0, np.int64), gd)
    res['bad_mode'] = 'no error'
except ValueError as e:
    res['bad_mode'] = 'ValueError'
out['morph'] = res
print(json.dumps(out))
'''
        out = self.run_py(code)
        c = out['clear']
        self.assertEqual((c[0], c[2]), (1.0, 1.0), out)                                    # every vertex and face sample clears ...
        self.assertGreater(c[1], 4.0, out)                                                 # ... by the 5 mm margin (- 1 mm)
        self.assertGreater(c[3], 3.5, out)
        self.assertTrue(30 < out['moved_mm'][0] <= out['moved_mm'][1] < 50, out['moved_mm'])   # one coherent move: 30 mm + margin, all round
        self.assertEqual(out['strings'], [])
        self.assertEqual(out['no_garment'], {'no_garment': True})
        self.assertEqual(out['riders']['riders_vertices'], 7, out['riders'])
        self.assertAlmostEqual(out['button_offset_mm'][0], 8.0, places=3)
        self.assertLess(out['button_offset_mm'][2], 3.0, out['button_offset_mm'])        # the button stays on its panel
        self.assertTrue(out['pinned_still'])
        self.assertEqual(out['far_clear'], 1.0)
        co, lg = out['morph']['coherent'], out['morph']['legacy']
        self.assertEqual((co['mode'], co['inflate'], co['face_push'], co['average'], co['warnings']), ('coherent', False, False, True, []), co)
        self.assertIn('passes', co['fill_keys'])
        self.assertEqual(co['clear'], 1.0)
        self.assertEqual((lg['mode'], lg['inflate'], lg['face_push'], lg['average'], lg['warnings']), ('legacy', True, True, False, []), lg)
        self.assertEqual(lg['fill_keys'], ['core'])
        self.assertGreater(lg['clear'], 0.95, lg)
        self.assertEqual(out['morph']['bad_mode'], 'ValueError')

    def test_patch_fold_guard_leaves_no_stuck_vertex(self):
        """The strict fold guards' fallback (PATCH_FOLD_GUARD, 2026-12-04): a 15 x 15 sheet lifted 100 mm (ramped in from a pinned 'ring' column)
        with one vertex kicked so its faces turn over. The old fallback (PATCH_FOLD_GUARD False, or FILL_MODE 'legacy'; rounds=1 = its last,
        zeroing round) leaves that vertex at its Amount 0 place while its neighbours move 100 mm; the patch fallback leaves no such vertex in
        fold_guard and slider_fold_guard, nothing turns, the ring stays pinned. With a forced `turning`: a face that untwists only when its
        corner moves less is fixed by the smooth bump (scaled by 0.5, not zeroed); a face that never untwists is left turned and reported."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
from shell_slots import Mesh
n = 15
xs = np.linspace(0, .28, n)
X, Y = np.meshgrid(xs, xs)
V = np.c_[X.ravel(), Y.ravel(), np.zeros(n * n)]
F = np.array([f for i in range(n - 1) for j in range(n - 1) for a in [i * n + j] for f in ([a, a + 1, a + n + 1], [a, a + n + 1, a + n])])
ring = np.flatnonzero(X.ravel() == 0)
c = 7 * n + 7
E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
def D0():
    D = np.zeros_like(V)
    D[:, 2] = .1 * np.clip(X.ravel() / .06, 0, 1)
    D[c] += (.1, .1, -.2)
    return D
def stats(U):
    mv = np.linalg.norm(U - V, axis=1) * 1000
    s, k = np.zeros(len(V)), np.zeros(len(V))
    for a, b in ((0, 1), (1, 0)):
        np.add.at(s, E[:, a], mv[E[:, b]])
        np.add.at(k, E[:, a], 1)
    free = np.ones(len(V), bool)
    free[ring] = False
    n0 = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n1 = np.cross(U[F[:, 1]] - U[F[:, 0]], U[F[:, 2]] - U[F[:, 0]])
    return {'stuck': int(((mv < 1) & (s / k > 15) & free).sum()), 'centre_mm': float(mv[c]), 'ring_mm': float(mv[ring].max()),
            'turned': int(((n0 * n1).sum(1) <= 0).sum())}
m = Mesh(V, F, np.ones(len(F), np.int64), np.zeros(len(F), np.int64), 'tripo')
out = {}
for tag, patch, mode in (('old', False, 'coherent'), ('legacy', True, 'legacy'), ('new', True, 'coherent')):
    L.PATCH_FOLD_GUARD, L.FILL_MODE = patch, mode
    r = {}
    for fn, call in (('fold', lambda U: L._fold_guard_halve(m, U, rounds=1)), ('slider', lambda U: L.slider_fold_guard(m, U, rounds=1)),
                     ('fold_guard', lambda U: L.fold_guard(m, U))):
        U = V + D0()
        notes = call(U)
        r[fn] = dict(stats(U), patch='patch' in notes)
    out[tag] = r
L.PATCH_FOLD_GUARD, L.FILL_MODE = True, 'coherent'
D = D0()
D[c] = (0., 0., .1)                                               # a smooth 100 mm lift; one face counts as turned while its corner c
f0 = int(np.flatnonzero((F == c).any(1))[0])                      # moves more than 60 mm (the harmonic fill cannot change that: its
def forced(Dx):                                                   # neighbours move 100 mm too), and one face that never untwists
    b = np.zeros(len(F), bool)
    b[f0] = np.linalg.norm(Dx[c]) > .06
    b[-1] = True
    return b
notes = L.patch_fold_guard(V, F, D, forced)
U = V + D
mv = np.linalg.norm(D, axis=1) * 1000
out['forced'] = dict(stats(U), notes=notes, centre=float(mv[c]), last_corners=[float(x) for x in mv[F[-1]]])
print(json.dumps(out))
'''
        out = self.run_py(code)
        for tag in ('old', 'legacy'):                                  # the old fallback: the kicked vertex is zeroed
            for fn in ('fold', 'slider'):
                self.assertGreaterEqual(out[tag][fn]['stuck'], 1, (tag, fn, out[tag][fn]))
                self.assertLess(out[tag][fn]['centre_mm'], 1.0, (tag, fn, out[tag][fn]))
                self.assertFalse(out[tag][fn]['patch'])
        for fn in ('fold', 'slider', 'fold_guard'):                     # the patch fallback: nothing stuck, nothing turned, the ring pinned
            r = out['new'][fn]
            self.assertEqual((r['stuck'], r['turned'], r['ring_mm']), (0, 0, 0.0), (fn, r))
            self.assertGreater(r['centre_mm'], 80.0 if fn != 'fold_guard' else 30.0, (fn, r))   # (fold_guard averages first: a mean move)
        self.assertTrue(out['new']['fold']['patch'] and out['new']['slider']['patch'])
        fz = out['forced']
        self.assertEqual((fz['notes']['faces'], fz['notes']['left'], fz['notes']['shrink']), (2, 1, 0.5), fz)   # the bump 0.5 untwists f0 ...
        self.assertAlmostEqual(fz['centre'], 50.0, delta=0.5)                                # ... scaled, not zeroed
        self.assertTrue(all(x >= 49.5 for x in fz['last_corners']), fz)                      # the face that never untwists: left, never zeroed
        self.assertEqual((fz['stuck'], fz['ring_mm']), (0, 0.0), fz)

    def test_role_tie_break_is_hash_seed_independent(self):
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
res = {}
for name, a, b in (('custom', 'quinary', 'lining'), ('standard', 'primary', 'accent'), ('standard2', 'accent', 'primary'), ('mixed', 'lining', 'secondary')):
    # f0: a skin face far from the body, touching one face of role a and one of role b -> a tie decided by the tie-break
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [-1, 0, 0], [0, -1, 0]], float)
    F = np.array([[0, 1, 2], [1, 3, 2], [0, 2, 4]])
    m = gd.Mesh(V, F, ['skin', a, b], [0, 0, 0], 'tripo')
    class B:
        def measure(self, P):
            return {'d': np.full(len(P), 1.0)}
    n = gd.relabel_off_body_skin(m, B(), iters=1)
    res[name] = [n, str(m.role[0])]
res['pick'] = [gd.pick_role(['quinary', 'lining']), gd.pick_role(['lining', 'quinary']), gd.pick_role(['primary', 'accent']), gd.pick_role(['x', 'x', 'primary'])]
print(json.dumps(res))
'''
        outs = []
        for seed in ('0', '1', '2', '3', '4', '5'):
            outs.append(self.run_py(code, {'PYTHONHASHSEED': seed}))
        self.assertTrue(all(o == outs[0] for o in outs), outs)
        self.assertEqual(outs[0]['custom'], [1, 'lining'])                       # lexical fallback for roles with no canonical place
        self.assertEqual(outs[0]['standard'], [1, 'primary'])                    # the canonical priority
        self.assertEqual(outs[0]['standard2'], [1, 'primary'])
        self.assertEqual(outs[0]['mixed'], [1, 'secondary'])                     # a canonical role beats a custom one
        self.assertEqual(outs[0]['pick'], ['lining', 'lining', 'primary', 'x'])

    def test_fit_glove_hand_on_synthetic_arms(self):
        """geodiv.fit_glove_hand: a game arm (upper arm | forearm | hand, an octagonal tube along +x, wrist at the origin, hand 0.2 long) and a glove
        that is the same tube turned 10 degrees about the wrist: the turn is recovered within 1 degree and the glove goes back onto the hand; vertices
        on the forearm side of the wrist and far from it stay exactly where they were; a glove only over the fingertips (too few stations) is skipped."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
PN = ['arm_stretch.r', 'forearm_stretch.r', 'hand.r']
class Body:
    part_names = PN
def tube(xs, cut, r=0.04, n=8):
    """Rings at xs (shared by the faces on both sides); part = how many of the `cut` positions the segment starts at or past (0 arm, 1 forearm, 2 hand)."""
    th = np.arange(n) * 2 * np.pi / n
    V = np.array([[x, r * np.cos(t), r * np.sin(t)] for x in xs for t in th])
    F, part = [], []
    for k in range(len(xs) - 1):
        for i in range(n):
            a, b = k * n + i, k * n + (i + 1) % n
            F += [[a, b, b + n], [a, b + n, a + n]]
            part += [sum(xs[k] >= c - 1e-9 for c in cut)] * 2
    return V, np.array(F), np.array(part)
def rot_z(V, deg):
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    return V @ np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]])
xs = [-0.6, -0.3, -0.15, 0.0] + [round(0.02 * i, 3) for i in range(1, 11)]
V, F, part = tube(xs, (-0.3, 0.0))
body = Body()
body.V, body.F, body.part = V, F, part
def glove(x0, deg=10.0):
    gx = [x for x in xs if x >= x0]
    gV, gF, gp = tube(gx, (-0.3, 0.0))
    far = np.array([[-0.5, 0.2, 0.], [-0.45, 0.2, 0.], [-0.5, 0.25, 0.]])             # a piece of the module on the upper arm, far from the hand
    far2 = np.array([[0.1, 1.0, 0.], [0.12, 1.0, 0.], [0.1, 1.05, 0.]])                # past the wrist along the arm, but 1 m off it
    V2 = np.vstack([rot_z(gV, deg), far, far2])
    F2 = np.vstack([gF, len(gV) + np.array([[0, 1, 2]]), len(gV) + 3 + np.array([[0, 1, 2]])])
    m = gd.Mesh(V2, F2, ['primary'] * len(F2), np.r_[gp, 0, 0], 'tripo')
    return m, len(gV)
out = {}
m, ng = glove(-0.15)
V0 = m.V.copy()
out['notes'] = gd.fit_glove_hand(m, body, 'r')
ring = np.arange(ng - 8, ng)                                                              # the fingertip ring of the glove
want = np.array([[0.2, 0.04 * np.cos(t), 0.04 * np.sin(t)] for t in np.arange(8) * 2 * np.pi / 8])
out['tip_err_mm'] = float(np.abs(m.V[ring] - want).max() * 1000)
out['tip_err_before_mm'] = float(np.abs(V0[ring] - want).max() * 1000)
out['far_unmoved'] = bool(np.array_equal(m.V[ng:], V0[ng:]))
back = np.flatnonzero(V0[:ng, 0] < -0.1)                                                  # the forearm side of the wrist (weight 0)
out['forearm_side_unmoved'] = bool(np.array_equal(m.V[back], V0[back]))
m2, _ = glove(0.14)                                                                       # a glove only over the fingers (from 0.14): 3 stations have glove on them
V2 = m2.V.copy()
n2 = gd.fit_glove_hand(m2, body, 'r')
out['short'] = [n2['status'], bool(n2.get('reason')), bool(np.array_equal(m2.V, V2))]
m3, _ = glove(-0.15, 40.0)                                                                # a 40 degree pose is capped at HAND_FIT_MAX_DEG
n3 = gd.fit_glove_hand(m3, body, 'r')
out['capped'] = [n3['status'], n3['capped'], n3['angle_deg']]
b2 = Body()
b2.V, b2.F, b2.part, b2.part_names = V, F, part, ['arm_stretch.r', 'forearm_stretch.r']       # no hand part
out['no_hand'] = gd.fit_glove_hand(glove(-0.15)[0], b2, 'r')['status']
m4, _ = glove(-0.15, 0.0)                                                                 # already on the hand: nothing to turn
out['aligned'] = gd.fit_glove_hand(m4, body, 'r')['angle_deg']
print(json.dumps(out))
'''
        out = self.run_py(code)
        n = out['notes']
        self.assertEqual(n['status'], 'ok')
        self.assertAlmostEqual(n['angle_deg'], 10.0, delta=1.0)
        self.assertFalse(n['capped'])
        self.assertGreaterEqual(n['stations'], 4)
        self.assertLess(n['centre_offset_mm_after'], n['centre_offset_mm_before'] / 5)
        self.assertGreater(out['tip_err_before_mm'], 25.0)                                    # 0.2 m x sin 10 degrees = 35 mm off before ...
        self.assertLess(out['tip_err_mm'], 4.0)                                               # ... within 1 degree (3.5 mm at the tip) after
        self.assertTrue(out['far_unmoved'])
        self.assertTrue(out['forearm_side_unmoved'])
        self.assertEqual(out['short'][0], 'skipped')
        self.assertTrue(out['short'][1] and out['short'][2])
        self.assertEqual(out['capped'], ['ok', True, 25.0])
        self.assertEqual(out['no_hand'], 'skipped')
        self.assertLess(out['aligned'], 0.5)

    def test_fit_boot_foot_on_synthetic_feet(self):
        """geodiv.fit_boot_foot: a game leg (a closed solid: thigh | shin | foot box, ankle ring 60 mm up, the foot 300 mm long) and a boot that is a
        slightly fatter copy of it, moved 30 mm forward and 15 mm sideways and turned 8 degrees about the ankle: the foot corners of the boot come back
        onto the game foot (within 5 mm, 60 mm off before), the turn is recovered within 1 degree; vertices above the blend (and a piece far away)
        stay exactly where they were; a boot already on the foot is skipped ('already fits'); a 40 degree turn is capped at FOOT_FIT_MAX_DEG; a body
        without a foot is skipped."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
ZF = 0.06
LEVELS = [ZF, 0.12, 0.18, 0.24, 0.30, 0.36, 0.42]
CORN = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], float)
def column(grow=0.0):
    g = grow
    foot_x, foot_y, shin = (-0.06 - g, 0.24 + g), 0.05 + g, 0.04 + g
    V = []
    outer0 = [len(V) + i for i in range(4)]
    V += [[foot_x[0] if cx < 0 else foot_x[1], cy * foot_y, 0.0 - g] for cx, cy in CORN]
    outer1 = [len(V) + i for i in range(4)]
    V += [[foot_x[0] if cx < 0 else foot_x[1], cy * foot_y, ZF + g] for cx, cy in CORN]
    rings = []
    for z in LEVELS:
        rings.append([len(V) + i for i in range(4)])
        V += [[cx * shin, cy * shin, z + (g if z == ZF else 0.0)] for cx, cy in CORN]
    F, P = [], []
    def quad(a, b, c, d, part):
        F.extend([[a, b, c], [a, c, d]])
        P.extend([part, part])
    F.extend([[outer0[0], outer0[2], outer0[1]], [outer0[0], outer0[3], outer0[2]]])
    P.extend([1, 1])
    for i in range(4):
        j = (i + 1) % 4
        quad(outer0[i], outer0[j], outer1[j], outer1[i], 1)
        quad(outer1[i], outer1[j], rings[0][j], rings[0][i], 1)
    for k in range(len(LEVELS) - 1):
        part = 0 if LEVELS[k] < 0.24 - 1e-9 else 2
        for i in range(4):
            j = (i + 1) % 4
            quad(rings[k][i], rings[k][j], rings[k + 1][j], rings[k + 1][i], part)
    top = rings[-1]
    F.extend([[top[0], top[1], top[2]], [top[0], top[2], top[3]]])
    P.extend([2, 2])
    return np.array(V), np.array(F), np.array(P)
def turn(V, deg, about):
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    return (V - about) @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]).T + about
class Body:
    part_names = ['leg_stretch.r', 'foot.r', 'thigh_stretch.r']
body = Body()
body.V, body.F, body.part = column()
A = np.array([0.0, 0.0, ZF])
def module(dx, dy, yaw, grow=0.004):
    V, F, _ = column(grow)
    V = turn(V, yaw, A) + np.array([dx, dy, 0.0])
    far = np.array([[1.0, 1.0, 0.0], [1.02, 1.0, 0.0], [1.0, 1.02, 0.0]])
    return gd.Mesh(np.vstack([V, far]), np.vstack([F, len(V) + np.array([[0, 1, 2]])]), ['primary'] * (len(F) + 1), np.zeros(len(F) + 1, int), 'tripo'), len(V)
ref = column(0.004)[0]
out = {}
m, nv = module(0.03, 0.015, 8.0)
V0 = m.V.copy()
out['notes'] = gd.fit_boot_foot(m, body, 'r')
out['corner_err_mm'] = float(np.linalg.norm(m.V[:8] - ref[:8], axis=1).max() * 1000)
out['corner_err_before_mm'] = float(np.linalg.norm(V0[:8] - ref[:8], axis=1).min() * 1000)
top = V0[:nv, 2] > ZF + gd.FOOT_FIT_BLEND * 0.18 + 1e-9               # above the blend: weight 0
out['top_unmoved'] = [int(top.sum()) > 0, bool(np.array_equal(m.V[:nv][top], V0[:nv][top]))]
out['far_unmoved'] = bool(np.array_equal(m.V[nv:], V0[nv:]))
m2, _ = module(0.0, 0.0, 0.0)
V2 = m2.V.copy()
n2 = gd.fit_boot_foot(m2, body, 'r')
out['aligned'] = [n2['status'], n2.get('reason', ''), bool(np.array_equal(m2.V, V2))]
m3, _ = module(0.0, 0.0, 40.0)
n3 = gd.fit_boot_foot(m3, body, 'r')
out['capped'] = [n3['status'], 'yaw' in n3['capped'], n3['yaw_deg']]
b2 = Body()
b2.V, b2.F, b2.part, b2.part_names = body.V, body.F, np.where(body.part == 1, 0, body.part), ['leg_stretch.r', 'thigh_stretch.r', 'x']      # no foot part
out['no_foot'] = gd.fit_boot_foot(module(0.03, 0.0, 0.0)[0], b2, 'r')['status']
print(json.dumps(out, default=float))
'''
        out = self.run_py(code)
        n = out['notes']
        self.assertEqual(n['status'], 'ok')
        self.assertAlmostEqual(n['yaw_deg'], -8.0, delta=1.0)
        self.assertEqual(n['capped'], [])
        self.assertGreater(n['along_mm'], -60.0)
        self.assertLess(n['along_mm'], -25.0)
        self.assertLess(n['across_mm'], -5.0)
        self.assertGreater(out['corner_err_before_mm'], 15.0)                                  # the boot is 20-60 mm off the game foot before ...
        self.assertLess(out['corner_err_mm'], 5.0)                                             # ... on it after (the 3 mm lift of a sunk sole included)
        self.assertLess(n['foot_out_pct']['after'], n['foot_out_pct']['before'] / 5)
        self.assertLess(n['foot_out_pct']['after'], 5.0)
        self.assertEqual(out['top_unmoved'], [True, True])
        self.assertTrue(out['far_unmoved'])
        self.assertEqual(out['aligned'][0], 'skipped')
        self.assertIn('already fits', out['aligned'][1])
        self.assertTrue(out['aligned'][2])
        self.assertEqual(out['capped'], ['ok', True, -20.0])
        self.assertEqual(out['no_foot'], 'skipped')

    def test_centre_limb_pieces_shin_lean(self):
        """geodiv.centre_limb_pieces, mode 'shift' with CENTRE_SHIN_LEAN (user 2026-12-05): a game leg (square column along z: foot box | shin
        0.06-0.24 | thigh) and a boot that is a fatter column reaching above the knee, its shaft turned 8 degrees about the ankle (the boot top
        ends up ~40 mm off the leg) and the whole boot 12 mm off. Plain 'shift' leaves the shaft leaning; with the lean every row of the shaft from
        the middle station up is coaxial with the game leg, the foot is EXACTLY where the plain shift puts it, and a separate piece stays. A lean
        under CENTRE_LEAN_MIN_DEG, a shaft whose section centres are not on a line (zigzag), a boot the leg is not through anyway (nothing
        gained, CENTRE_LEAN_MIN_GAIN_MM) and CENTRE_SHIN_LEAN off give exactly the plain shift; a 30 degree lean is capped at CENTRE_LEAN_MAX_DEG. The forearm of a glove is never leaned."""
        code = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
ZF, ZK = 0.06, 0.24
CORN = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], float)
def column(levels, grow=0.0, top=True):
    g = grow
    foot_x, foot_y, shin = (-0.06 - g, 0.24 + g), 0.05 + g, 0.04 + g
    V = []
    outer0 = [len(V) + i for i in range(4)]
    V += [[foot_x[0] if cx < 0 else foot_x[1], cy * foot_y, 0.0 - g] for cx, cy in CORN]
    outer1 = [len(V) + i for i in range(4)]
    V += [[foot_x[0] if cx < 0 else foot_x[1], cy * foot_y, ZF + g] for cx, cy in CORN]
    rings = []
    for z in levels:
        rings.append([len(V) + i for i in range(4)])
        V += [[cx * shin, cy * shin, z + (g if z == ZF else 0.0)] for cx, cy in CORN]
    F, P = [], []
    def quad(a, b, c, d, part):
        F.extend([[a, b, c], [a, c, d]])
        P.extend([part, part])
    F.extend([[outer0[0], outer0[2], outer0[1]], [outer0[0], outer0[3], outer0[2]]])
    P.extend([1, 1])
    for i in range(4):
        j = (i + 1) % 4
        quad(outer0[i], outer0[j], outer1[j], outer1[i], 1)
        quad(outer1[i], outer1[j], rings[0][j], rings[0][i], 1)
    for k in range(len(levels) - 1):
        part = 0 if levels[k] < ZK - 1e-9 else 2
        for i in range(4):
            j = (i + 1) % 4
            quad(rings[k][i], rings[k][j], rings[k + 1][j], rings[k + 1][i], part)
    if top:
        t = rings[-1]
        F.extend([[t[0], t[1], t[2]], [t[0], t[2], t[3]]])
        P.extend([2, 2])
    return np.array(V), np.array(F), np.array(P)
class Body:
    part_names = ['leg_stretch.r', 'foot.r', 'thigh_stretch.r']
    def measure(self, P):                                                # parts by height; the signed distance to a round leg of radius 55 mm
        return {'part': np.where(P[:, 2] < ZF, 1, np.where(P[:, 2] < ZK, 0, 2)), 'd': np.linalg.norm(P[:, :2], axis=1) - 0.055}
body = Body()
body.V, body.F, body.part = column([ZF, 0.12, 0.18, 0.24, 0.30, 0.36, 0.42])
A = np.array([0.0, 0.0, ZF])
LV = [round(ZF + 0.02 * i, 3) for i in range(13)]                       # the boot: rows every 20 mm up to 0.30 (60 mm above the knee)
SH = np.array([0.012, 0.005, 0.0])
def module(lean, zig=0.0, grow=0.004):
    V, F, _ = column(LV, grow, top=False)
    shaft = np.arange(len(V)) >= 8
    c, s = np.cos(np.radians(lean)), np.sin(np.radians(lean))
    V[shaft] = (V[shaft] - A) @ np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]) + A        # the top goes towards -x (behind the leg)
    for k in range(len(LV)):
        V[8 + 4 * k:12 + 4 * k, 1] += zig * (-1) ** k
    V = V + SH
    far = np.array([[1.0, 1.0, 0.6], [1.02, 1.0, 0.6], [1.0, 1.02, 0.6]])                   # a separate piece of the module on the thigh
    return gd.Mesh(np.vstack([V, far]), np.vstack([F, len(V) + np.array([[0, 1, 2]])]), ['primary'] * (len(F) + 1), np.zeros(len(F) + 1, int), 'tripo'), len(V)
def run(lean, on=True, zig=0.0, grow=0.004):
    gd.CENTRE_SHIN_LEAN = on
    m, nv = module(lean, zig, grow)
    V0 = m.V.copy()
    notes = gd.centre_limb_pieces(m, body, 'r')
    return m.V, V0, nv, notes
def rows_off_axis(V, V0):
    # per row of the shaft: [its lowest original z, the distance of its centre from the game leg's axis in mm]
    return [[float(V0[8 + 4 * k:12 + 4 * k, 2].min()), float(np.linalg.norm(V[8 + 4 * k:12 + 4 * k, :2].mean(0)) * 1000)] for k in range(len(LV))]
out = {'on': gd.CENTRE_SHIN_LEAN, 'min_max': [gd.CENTRE_LEAN_MIN_DEG, gd.CENTRE_LEAN_MAX_DEG]}
Vs, V0, nv, ns = run(8.0, on=False)
Vl, _, _, nl = run(8.0)
out['shift'] = {'notes': ns['shin'], 'rows': rows_off_axis(Vs, V0)}
out['lean'] = {'notes': nl['shin'], 'rows': rows_off_axis(Vl, V0),
               'foot_same': bool(np.array_equal(Vl[:8], Vs[:8])), 'foot_moved_mm': float(np.linalg.norm(Vs[:8] - V0[:8], axis=1).max() * 1000),
               'ankle_row_same': bool(np.array_equal(Vl[8:12], Vs[8:12])),
               'far_unmoved': bool(np.array_equal(Vl[nv:], V0[nv:])), 'changed_mm': float(np.linalg.norm(Vl - Vs, axis=1).max() * 1000)}
for name, kw in (('small', {'lean': 1.0}), ('zigzag', {'lean': 8.0, 'zig': 0.08}), ('wide', {'lean': 8.0, 'grow': 0.06})):
    Va, _, _, _ = run(on=False, **kw)
    Vb, _, _, nb = run(**kw)
    out[name] = {'lean': nb['shin']['lean'], 'same': bool(np.array_equal(Va, Vb))}
Vc, V0c, _, nc = run(30.0)
out['capped'] = nc['shin']['lean']
print(json.dumps(out, default=float))
"""
        out = self.run_py(code)
        self.assertTrue(out['on'])                                                             # the default (user 2026-12-05)
        self.assertNotIn('lean', out['shift']['notes'])
        ln = out['lean']['notes']['lean']
        self.assertEqual((ln['status'], ln.get('capped'), ln['stations']), ('ok', False, 7), ln)
        self.assertAlmostEqual(ln['deg'], 8.0, delta=0.05)
        self.assertAlmostEqual(ln['applied_deg'], 8.0, delta=0.05)
        self.assertLess(max(ln['fit_rms_mm']), 0.01)
        self.assertEqual(out['lean']['notes']['translation_mm'], out['shift']['notes']['translation_mm'])   # the shift itself is unchanged
        top_shift = [d for z, d in out['shift']['rows'] if z > 0.25]
        self.assertGreater(min(top_shift), 10.0)                                               # plain shift: the boot top stays 10+ mm off the leg
        upper = [d for z, d in out['lean']['rows'] if z > 0.16]                                # from the middle station (z 0.15) up, the top included
        self.assertGreater(len(upper), 6)
        self.assertLess(max(upper), 1e-3)                                                      # ... on the game leg's axis
        self.assertTrue(out['lean']['foot_same'])                                              # the foot: exactly the plain shift
        self.assertTrue(out['lean']['ankle_row_same'])
        self.assertGreater(out['lean']['foot_moved_mm'], 5.0)
        self.assertTrue(out['lean']['far_unmoved'])
        self.assertGreater(out['lean']['changed_mm'], 10.0)
        self.assertGreater(ln['vertices']['full'], 0)
        self.assertGreater(ln['vertices']['blend'], 0)
        self.assertGreaterEqual(ln['vertices']['foot'], 8)
        self.assertEqual((out['small']['lean']['status'], out['small']['same']), ('skipped', True))
        self.assertIn('under', out['small']['lean']['reason'])
        self.assertEqual((out['zigzag']['lean']['status'], out['zigzag']['same']), ('skipped', True))
        self.assertIn('straight line', out['zigzag']['lean']['reason'])
        self.assertEqual((out['wide']['lean']['status'], out['wide']['same']), ('skipped', True))   # a boot so wide that the leg is inside it anyway
        self.assertIn('further inside', out['wide']['lean']['reason'])
        self.assertEqual(out['wide']['lean']['inside_mm'], [0.0, 0.0])
        self.assertGreater(ln['inside_mm'][0], ln['inside_mm'][1] + 0.5)                       # the leaning boot: the leg was through its top
        self.assertEqual(ln['inside_mm'][1], 0.0)
        self.assertEqual((out['capped']['status'], out['capped']['capped'], out['capped']['applied_deg']), ('ok', True, out['min_max'][1]))

    def test_centre_limb_pieces_modes(self):
        """geodiv.centre_limb_pieces under each CENTRE_MODE: a game arm (octagonal tube along +x: upper arm | forearm | hand) and a glove that is a
        wider tube turned 5 degrees about the mid forearm and moved 20 / 10 mm across it. Section centres of both lie on their axes, so the fitted
        offset is exactly linear. 'shear' (the default) moves every vertex by minus the glove axis' offset at its own (clipped) position: the piece
        is deformed; 'rigid' and 'shift' keep every pairwise distance, 'rigid' puts the glove coaxial with the arm, 'shift' moves it by the offset
        at the middle station; 'none' moves nothing. A separate piece on the upper arm never moves."""
        code = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import geodiv as gd
PN = ['arm_stretch.r', 'forearm_stretch.r', 'hand.r']
def tube(xs, cut, r, n=8):
    th = np.arange(n) * 2 * np.pi / n
    V = np.array([[x, r * np.cos(t), r * np.sin(t)] for x in xs for t in th])
    F, part = [], []
    for k in range(len(xs) - 1):
        for i in range(n):
            a, b = k * n + i, k * n + (i + 1) % n
            F += [[a, b, b + n], [a, b + n, a + n]]
            part += [sum(xs[k] >= c - 1e-9 for c in cut)] * 2
    return V, np.array(F), np.array(part)
class Body:
    part_names = PN
    def measure(self, P):
        return {'part': (P[:, 0] >= -0.3).astype(int) + (P[:, 0] >= 0.0).astype(int)}
body = Body()
body.V, body.F, body.part = tube([-0.6, -0.3, -0.15, 0.0, 0.1, 0.2], (-0.3, 0.0), 0.04)
DEG, SH, Q = 5.0, np.array([0., 0.02, 0.01]), np.array([-0.15, 0., 0.])
def module():
    gV, gF, gp = tube([round(-0.28 + 0.04 * i, 3) for i in range(13)], (-0.3, 0.0), 0.05)     # -0.28 .. 0.2: forearm + hand
    c, s = np.cos(np.radians(DEG)), np.sin(np.radians(DEG))
    gV = (gV - Q) @ np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]]) + Q + SH
    far = np.array([[-0.5, 0.2, 0.], [-0.45, 0.2, 0.], [-0.5, 0.25, 0.]])                    # a separate piece of the module on the upper arm
    return gd.Mesh(np.vstack([gV, far]), np.vstack([gF, len(gV) + np.array([[0, 1, 2]])]), ['primary'] * (len(gF) + 1), np.r_[gp, 0], 'tripo'), len(gV)
def pdist(V):
    return np.linalg.norm(V[:, None] - V[None], axis=2)
out = {'default': gd.CENTRE_MODE}
for mode in gd.CENTRE_MODES:
    gd.CENTRE_MODE = mode
    m, ng = module()
    V0 = m.V.copy()
    notes = gd.centre_limb_pieces(m, body, 'r')
    D = m.V - V0
    r = {'notes': notes, 'far_unmoved': bool(np.array_equal(D[ng:], 0 * D[ng:])), 'moved_mm': float(np.abs(D[:ng]).max() * 1000),
         'pairwise_change_mm': float(np.abs(pdist(m.V[:ng]) - pdist(V0[:ng])).max() * 1000),
         'off_axis_mm': float(np.abs(np.linalg.norm(m.V[:ng, 1:], axis=1) - 0.05).max() * 1000)}
    # the glove axis at x: y = tan(DEG) (x - Qx) + SHy, z = SHz; stations at x = -0.24 .. -0.06
    xc = np.clip(V0[:ng, 0], -0.24, -0.06)
    want = np.c_[0 * xc, -(np.tan(np.radians(DEG)) * (xc - Q[0]) + SH[1]), 0 * xc - SH[2]]
    r['shear_err_mm'] = float(np.abs(D[:ng] - want).max() * 1000)
    r['shift_err_mm'] = float(np.abs(D[:ng] - np.array([0., -SH[1], -SH[2]])).max() * 1000)
    out[mode] = r
gd.CENTRE_MODE = 'wrong'
try:
    gd.centre_limb_pieces(module()[0], body, 'r')
    out['bad_mode'] = 'no error'
except ValueError:
    out['bad_mode'] = 'ValueError'
print(json.dumps(out))
"""
        out = self.run_py(code)
        self.assertEqual(out['default'], 'shift')                                             # the default since 2026-12-02 (user, centring survey)
        for mode in ('shear', 'rigid', 'shift', 'none'):
            self.assertTrue(out[mode]['far_unmoved'], mode)
        sh, rg, sf, no = (out[k] for k in ('shear', 'rigid', 'shift', 'none'))
        self.assertLess(sh['shear_err_mm'], 1e-6)                                             # 'shear': exactly the per-vertex fitted offset, as before
        self.assertGreater(sh['pairwise_change_mm'], 1.0)                                     # ... which deforms the piece
        self.assertEqual(sh['notes']['forearm']['mode'], 'shear')
        self.assertLess(rg['pairwise_change_mm'], 1e-6)                                       # 'rigid': no deformation ...
        self.assertLess(rg['off_axis_mm'], 1e-3)                                              # ... and the glove (hand included) is coaxial with the arm
        self.assertAlmostEqual(rg['notes']['forearm']['rotation_deg'], 5.0, delta=0.01)
        self.assertFalse(rg['notes']['forearm']['rotation_capped'])
        self.assertLess(sf['pairwise_change_mm'], 1e-6)                                       # 'shift': one translation, the offset at the middle station
        self.assertLess(sf['shift_err_mm'], 1e-6)
        self.assertEqual(sf['notes']['forearm']['translation_mm'], [0.0, -20.0, -10.0])
        self.assertEqual(no['notes'], {'mode': 'none'})
        self.assertEqual(no['moved_mm'], 0.0)
        self.assertEqual(out['bad_mode'], 'ValueError')

    def test_shoe_pick_on_synthetic_cases(self):
        """layers.pick_shoes: barefoot / ankle / knee from the measured evidence (no model needed)."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import layers as L
N = L.SHOE_SLICES
skin = {'skin': 1.0, 'roles': {}}
def col(role, share=1.0):
    return {'skin': round(1 - share, 3), 'roles': {role: share}}
def ev(foot, foot_role, shin, thigh):
    return {'foot_garment': foot, 'foot_roles': {foot_role: 1.0} if foot_role else {}, 'shin': shin, 'thigh': thigh}
cases = {
    'barefoot': ev(0.0, None, [skin] * N, skin),
    'hem_on_the_foot': ev(0.2, 'primary', [col('primary')] * N, col('primary')),
    'shoe_bare_shin': ev(1.0, 'secondary', [col('secondary')] + [skin] * (N - 1), skin),
    'shoe_under_trousers': ev(1.0, 'secondary', [col('primary')] * N, col('primary')),
    'boot_to_mid_shin': ev(1.0, 'secondary', [col('secondary')] * 5 + [skin] * (N - 5), skin),
    'boot_under_a_hem': ev(1.0, 'secondary', [col('secondary')] * 4 + [col('primary')] * (N - 4), col('primary')),
    'boot_to_the_knee': ev(1.0, 'secondary', [col('secondary')] * N, col('primary')),
    'boot_to_the_knee_bare_thigh': ev(1.0, 'secondary', [col('secondary')] * N, skin),
    'footed_leggings': ev(1.0, 'primary', [col('primary')] * N, col('primary')),
    'low_cuff': ev(1.0, 'secondary', [col('secondary')] * 2 + [skin] * (N - 2), skin),
    'mixed_slice_is_not_shaft': ev(1.0, 'secondary', [col('secondary', 0.4)] * N, skin),
    'empty_slice_ends_the_shaft': ev(1.0, 'secondary', [col('secondary'), None] + [col('secondary')] * (N - 2), skin),
    'tall_shoe_plus_sock': ev(1.0, 'secondary', [col('secondary'), None] + [col('primary')] * (N - 3) + [skin], skin) | {'shoe_height': 0.86, 'shoe_height_mm': 183.0, 'shoe_fused': False, 'footwear_roles': ['primary', 'secondary']},
    'low_shoe_by_height': ev(1.0, 'secondary', [col('primary')] * N, col('primary')) | {'shoe_height': 0.08, 'shoe_height_mm': 22.0, 'shoe_fused': False, 'footwear_roles': ['secondary']},
    'fused_leggings_by_height': ev(1.0, 'primary', [col('primary')] * N, col('primary')) | {'shoe_height': 0.96, 'shoe_height_mm': 280.0, 'shoe_fused': True, 'footwear_roles': ['primary']},
    'fused_boot_bare_thigh': ev(1.0, 'secondary', [col('secondary')] * N, skin) | {'shoe_height': 0.95, 'shoe_height_mm': 275.0, 'shoe_fused': True, 'footwear_roles': ['secondary']},
}
out = {k: L.pick_shoes(v) for k, v in cases.items()}
out['none'] = L.pick_shoes(None)
print(json.dumps(out))
'''
        out = self.run_py(code)
        want = {'barefoot': ('ankle', True), 'hem_on_the_foot': ('ankle', True), 'shoe_bare_shin': ('ankle', False), 'shoe_under_trousers': ('ankle', False),
                'boot_to_mid_shin': ('knee', False), 'boot_under_a_hem': ('knee', False), 'boot_to_the_knee': ('knee', False),
                'boot_to_the_knee_bare_thigh': ('knee', False), 'footed_leggings': ('ankle', False), 'low_cuff': ('ankle', False),
                'mixed_slice_is_not_shaft': ('ankle', False), 'empty_slice_ends_the_shaft': ('ankle', False),
                'tall_shoe_plus_sock': ('knee', False), 'low_shoe_by_height': ('ankle', False),
                'fused_leggings_by_height': ('ankle', False), 'fused_boot_bare_thigh': ('knee', False)}
        self.assertEqual({k: (out[k]['join'], out[k]['barefoot']) for k in want}, want)
        self.assertIsNone(out['none'])
        self.assertTrue(all(out[k]['reason'] for k in want))                      # the tooltip of the Shoes control
        self.assertEqual(out['boot_to_mid_shin']['shaft'], 0.5)

    def test_join_garment_and_the_mirrored_shoe(self):
        """layers.join_garment on a synthetic right leg (a strip of quads from the hip to the toe): which garment is the shoe at each join,
        and the same faces on the mirrored module are the left shoe (layers.module_layers builds foot.l / lower_leg.l from them)."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
PN = ['root.x', 'thigh_stretch.r', 'leg_stretch.r', 'foot.r', 'thigh_stretch.l', 'leg_stretch.l', 'foot.l']
class Body:
    part_names = PN
def strip(parts, roles, x=0.2):
    # one quad (two triangles) per entry, stacked downwards; `parts` / `roles` per quad
    V, F, part, role = [], [], [], []
    for i, (pt, rl) in enumerate(zip(parts, roles)):
        z0, z1 = -i * 0.1, -(i + 1) * 0.1
        b = len(V)
        V += [[x, 0, z0], [x + 0.1, 0, z0], [x + 0.1, 0, z1], [x, 0, z1]]
        F += [[b, b + 1, b + 2], [b, b + 2, b + 3]]
        part += [PN.index(pt)] * 2
        role += [rl] * 2
    m = gd.Mesh(np.array(V, float), np.array(F), role, part, 'tripo')
    return gd.compact(m)                                     # welded: neighbouring quads share their edge
T, S, FT = 'thigh_stretch.r', 'leg_stretch.r', 'foot.r'
legs = [T] * 4 + [S] * 4 + [FT] * 2
def sides(roles, join, parts=legs, left=None):
    m = strip(parts, roles)
    if left:                                                 # a second strip: the left leg (parts, roles), apart from the right one
        ml_ = strip(left[0], left[1], x=-0.3)
        m = gd.Mesh(np.r_[m.V, ml_.V], np.r_[m.F, ml_.F + len(m.V)], np.r_[m.role, ml_.role], np.r_[m.part, ml_.part], 'tripo')
    side, notes = L.join_garment(m, Body, gd, join)
    return [int(x) for x in side[::2]], notes, m
out = {}
# trousers (primary) to the ankle + a shoe (secondary) with a low top: the shoe is the shoe at both joins, the trousers stay whole
r = ['primary'] * 7 + ['secondary'] * 3
out['shoe_ankle'], n1, m = sides(r, 'ankle')
out['shoe_knee'], n2, _ = sides(r, 'knee')
out['shod'] = n1['shod']
# a boot (secondary) over the whole shin, skin above: whole at the knee; at the ankle it is the footwear in one colour, divided by body part
r = ['skin'] * 4 + ['secondary'] * 6
out['boot_knee'], _, _ = sides(r, 'knee')
out['boot_ankle'], nb, _ = sides(r, 'ankle')
out['boot_divided'] = nb['divided']
# footed leggings in one colour from the waist to the toe (mostly above the knee): divided at either join
long = [T] * 8 + [S] * 4 + [FT] * 2
r = ['primary'] * 14
out['leggings_ankle'], _, _ = sides(r, 'ankle', long)
out['leggings_knee'], _, _ = sides(r, 'knee', long)
# thigh-high boots (mostly below the knee) are the shoe, whole, like a tall armour boot over the thigh
out['thigh_boot_knee'], _, _ = sides(['skin'] * 2 + ['secondary'] * 8, 'knee')
# barefoot under trousers: nothing is a shoe (the hem on the foot is not footwear)
r = ['primary'] * 8 + ['skin'] * 2
out['barefoot_ankle'], nf, _ = sides(r, 'ankle')
out['barefoot_shod'] = nf['shod']
# a sock top (tertiary) between the shoe and bare skin goes with the shoe; under trousers it stays with the outfit
shin6 = [T] * 4 + [S] * 6 + [FT] * 2                         # (a sock top = one sixth of the shin: under TRIM_SHIN)
out['sock_free'], ns, _ = sides(['skin'] * 9 + ['tertiary'] + ['secondary'] * 2, 'ankle', shin6)
out['sock_trim'] = ns['trim']
out['sock_under_trousers'], _, _ = sides(['primary'] * 9 + ['tertiary'] + ['secondary'] * 2, 'ankle', shin6)
# the LEFT twin of the right shoe is dropped (the left shoe is the mirrored right one): a left shoe the generator drew anyway, and at the
# knee join the left hose; left garment in another colour, or of a barefoot outfit, stays with the outfit
LL = ['thigh_stretch.l'] * 4 + ['leg_stretch.l'] * 4 + ['foot.l'] * 2
right_leg = ['skin'] * 4 + ['tertiary'] * 4 + ['secondary'] * 2          # hose into a shoe
out['left_shoe_ankle'], _, _ = sides(right_leg, 'ankle', left=(LL, ['skin'] * 4 + ['tertiary'] * 4 + ['secondary'] * 2))
out['left_hose_knee'], _, _ = sides(right_leg, 'knee', left=(LL, ['skin'] * 4 + ['tertiary'] * 4 + ['skin'] * 2))
out['left_other_colour'], _, _ = sides(right_leg, 'knee', left=(LL, ['skin'] * 4 + ['accent'] * 4 + ['skin'] * 2))
out['left_of_barefoot'], _, _ = sides(['skin'] * 10, 'knee', left=(LL, ['skin'] * 4 + ['tertiary'] * 4 + ['secondary'] * 2))
# below the join but NOT footwear: leg wraps of a barefoot outfit, and a skirt panel round the shin that does not touch the shoe
out['wraps_barefoot_knee'], _, _ = sides(['skin'] * 4 + ['tertiary'] * 4 + ['skin'] * 2, 'knee')
out['panel_apart_knee'], np_, _ = sides(['skin'] * 4 + ['primary'] * 3 + ['skin'] + ['secondary'] * 2, 'knee')
out['panel_notes'] = [np_['right'], np_['below_not_footwear']]
# fused piece spanning BOTH legs (trousers + boot in one colour): left lower leg must be dropped just like the right leg is moved to shoe
mr_f = strip(legs, ['primary'] * 10, x=0.2)
ml_f = strip(LL, ['primary'] * 8 + ['skin'] * 2, x=-0.3)
# join the two top edges (z == 0) with a pelvis quad so right and left are one connected colour piece
tr = np.flatnonzero(np.isclose(mr_f.V[:, 2], 0.0))
tl = np.flatnonzero(np.isclose(ml_f.V[:, 2], 0.0)) + len(mr_f.V)
V_f = np.r_[mr_f.V, ml_f.V]
F_f = np.r_[mr_f.F, ml_f.F + len(mr_f.V), [[tr[0], tr[1], tl[0]], [tr[1], tl[1], tl[0]]]]
role_f = np.r_[mr_f.role, ml_f.role, ['primary', 'primary']]
part_f = np.r_[mr_f.part, ml_f.part, [0, 0]]
m_f = gd.compact(gd.Mesh(V_f, F_f, role_f, part_f, 'tripo'))
side_fk, nfk = L.join_garment(m_f, Body, gd, 'knee')
out['fused_left_knee'] = [int(side_fk[m_f.part == PN.index('leg_stretch.l')].min()), int(side_fk[m_f.part == PN.index('leg_stretch.l')].max()), nfk.get('left_fused_dropped', 0)]
# asymmetric left trouser overhang (separate colour from right boot: stops at mid-shin on right, runs to ankle on bare left):
# join_garment leaves whole pieces intact; left_hem_cut plane-slices the left overhang cleanly to match the right hem
ml_ov = strip(LL, ['primary'] * 8 + ['skin'] * 2, x=-0.3)
mr_ov = strip(legs, ['primary'] * 6 + ['secondary'] * 4, x=0.2)
m_ov = gd.Mesh(np.r_[mr_ov.V, ml_ov.V], np.r_[mr_ov.F, ml_ov.F + len(mr_ov.V)], np.r_[mr_ov.role, ml_ov.role], np.r_[mr_ov.part, ml_ov.part], 'tripo')
s_ov, _ = L.join_garment(m_ov, Body, gd, 'knee')
m_ov2, s_ov2, _, cuts_ov = L.left_hem_cut(m_ov, s_ov, None, Body, gd, 'knee')
kl_ov = (m_ov2.role != gd.SKIN) & np.isin(m_ov2.part, [PN.index('leg_stretch.l'), PN.index('foot.l')]) & (s_ov2 == 0)
out['left_overhang_z'] = [round(float(m_ov2.V[np.unique(m_ov2.F[kl_ov]), 2].min()), 3), cuts_ov['primary']['dropped']]
# long straddling triangle on the left leg (knee -0.40 straight down to ankle -0.90) is plane-sliced cleanly at right hem -0.60
mr_st = strip(legs, ['primary'] * 6 + ['secondary'] * 4, x=0.2)
V_st = np.r_[mr_st.V, [[-0.3, 0, -0.4], [-0.2, 0, -0.4], [-0.25, 0, -0.9]]]
b_st = len(mr_st.V)
F_st = np.r_[mr_st.F, [[b_st, b_st + 1, b_st + 2]]]
m_st = gd.Mesh(V_st, F_st, np.r_[mr_st.role, ['primary']], np.r_[mr_st.part, [PN.index('leg_stretch.l')]], 'tripo')
s_st, _ = L.join_garment(m_st, Body, gd, 'knee')
m_st2, s_st2, _, cuts_st = L.left_hem_cut(m_st, s_st, None, Body, gd, 'knee')
kl_st = (m_st2.role != gd.SKIN) & (m_st2.part == PN.index('leg_stretch.l')) & (s_st2 == 0)
out['left_straddle_z'] = [round(float(m_st2.V[np.unique(m_st2.F[kl_st]), 2].min()), 3), cuts_st['primary']['faces_split'] > 0]
# symmetric skirt/trousers reaching all the way to the ankle on BOTH sides over low shoes: NOT sliced on the left
mr_sy = strip(legs, ['primary'] * 8 + ['secondary'] * 2, x=0.2)
ml_sy = strip(LL, ['primary'] * 8 + ['skin'] * 2, x=-0.3)
m_sy = gd.Mesh(np.r_[mr_sy.V, ml_sy.V], np.r_[mr_sy.F, ml_sy.F + len(mr_sy.V)], np.r_[mr_sy.role, ml_sy.role], np.r_[mr_sy.part, ml_sy.part], 'tripo')
s_sy, _ = L.join_garment(m_sy, Body, gd, 'knee')
_, _, _, cuts_sy = L.left_hem_cut(m_sy, s_sy, None, Body, gd, 'knee')
out['left_sym_cuts'] = cuts_sy
# small disconnected sandal scrap wholly on foot.r (<5% of foot garment) goes to shoe (side=1), and disconnected shin scraps don't poison z_r_min
mr_sc = strip(legs, ['primary'] * 6 + ['skin'] * 2 + ['secondary'] * 2, x=0.2)
ml_sc = strip(LL, ['primary'] * 8 + ['skin'] * 2, x=-0.3)
b_sc = len(mr_sc.V) + len(ml_sc.V)
V_sc = np.r_[mr_sc.V, ml_sc.V, [[0.2, 0, -0.95], [0.21, 0, -0.95], [0.21, 0, -0.96]]]
F_sc = np.r_[mr_sc.F, ml_sc.F + len(mr_sc.V), [[b_sc, b_sc + 1, b_sc + 2]]]
m_sc = gd.Mesh(V_sc, F_sc, np.r_[mr_sc.role, ml_sc.role, ['primary']], np.r_[mr_sc.part, ml_sc.part, [PN.index('foot.r')]], 'tripo')
s_sc, _ = L.join_garment(m_sc, Body, gd, 'knee')
_, _, _, cuts_sc = L.left_hem_cut(m_sc, s_sc, None, Body, gd, 'knee')
out['foot_scrap'] = [int(s_sc[-1]), bool(cuts_sc.get('primary'))]
# the mirror step of the armour boots: same faces, x reflected, right parts become left parts, winding flipped
side, _ = L.join_garment(m, Body, gd, 'ankle')
ml = gd.mirror_mesh(m, 0.0, Body)
shoe = side == 1
out['mirror'] = {'faces': int(shoe.sum()), 'left_parts': sorted({PN[i] for i in ml.part[shoe]}), 'right_parts': sorted({PN[i] for i in m.part[shoe]}),
                 'x_reflected': bool(np.allclose(ml.V[ml.F[shoe]][..., 0].max(), -m.V[m.F[shoe]][..., 0].min())),
                 'winding_flipped': bool((ml.F[shoe] == m.F[shoe][:, [0, 2, 1]]).all()), 'prov': sorted(set(ml.prov[shoe].tolist()))}
print(json.dumps(out))
'''
        out = self.run_py(code)
        self.assertEqual(out['shoe_ankle'], [0] * 7 + [1] * 3)            # the shoe's top face on the shin goes with the shoe (whole piece)
        self.assertEqual(out['shoe_knee'], [0] * 7 + [1] * 3)             # trousers over the shin stay with the outfit at the knee too
        self.assertTrue(out['shod'])
        self.assertEqual(out['boot_knee'], [-1] * 4 + [1] * 6)
        self.assertEqual((out['boot_ankle'], out['boot_divided']), ([-1] * 4 + [0] * 4 + [1] * 2, 1))
        self.assertEqual(out['leggings_ankle'], [0] * 12 + [1] * 2)
        self.assertEqual(out['leggings_knee'], [0] * 8 + [1] * 6)
        self.assertEqual(out['thigh_boot_knee'], [-1] * 2 + [1] * 8)
        self.assertEqual((out['barefoot_ankle'], out['barefoot_shod']), ([0] * 8 + [-1] * 2, False))
        self.assertEqual((out['sock_free'], out['sock_trim']), ([-1] * 9 + [1] * 3, 1))
        self.assertEqual(out['sock_under_trousers'], [0] * 10 + [1] * 2)
        right_leg = [-1] * 4 + [0] * 4 + [1] * 2
        self.assertEqual(out['left_shoe_ankle'], right_leg + [-1] * 4 + [0] * 4 + [2] * 2)       # the drawn left shoe goes, the left hose stays
        self.assertEqual(out['left_hose_knee'], [-1] * 4 + [1] * 6 + [-1] * 4 + [2] * 4 + [-1] * 2)   # hose + shoe are the boot; its left twin goes
        self.assertEqual(out['left_other_colour'], [-1] * 4 + [1] * 6 + [-1] * 4 + [0] * 4 + [-1] * 2)
        self.assertEqual(out['left_of_barefoot'], [-1] * 10 + [-1] * 4 + [0] * 6)                 # no right shoe: nothing is dropped
        self.assertEqual(out['wraps_barefoot_knee'], [-1] * 4 + [0] * 4 + [-1] * 2)
        self.assertEqual((out['panel_apart_knee'], out['panel_notes']), ([-1] * 4 + [0] * 3 + [-1] + [1] * 2, [1, 1]))
        self.assertEqual(out['fused_left_knee'], [2, 2, 8])                                        # all 8 faces on leg_stretch.l dropped
        self.assertEqual(out['left_overhang_z'], [-0.6, 4])                                        # left overhang plane-sliced to right hem (-0.6)
        self.assertEqual(out['left_straddle_z'], [-0.6, True])                                     # long knee-to-ankle triangle split at -0.6
        self.assertEqual(out['left_sym_cuts'], {})                                                 # symmetric skirt/trousers untouched
        self.assertEqual(out['foot_scrap'], [1, True])                                             # foot.r scrap goes to shoe and doesn't block left_hem_cut
        self.assertEqual(out['mirror'], {'faces': 6, 'left_parts': ['foot.l', 'leg_stretch.l'], 'right_parts': ['foot.r', 'leg_stretch.r'],
                                         'x_reflected': True, 'winding_flipped': True, 'prov': ['mirror']})

    def test_hand_ring_seam(self):
        """layers.join_hands (the hands of a mirrored outfit, user 2026-11-29): a synthetic forearm tube and a hand tube that both end on the
        same wrist ring (as the ring snap leaves them), each with its ring cap. The hand's ring vertices become the outfit's, both stump caps
        go when both sides are joined all round, every ring edge then has exactly two faces, and the Amount morph follows the weld. With
        garment over the wrist on the outfit side (no ring cap there) nothing is removed."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
N = 8
ang = 2 * np.pi * np.arange(N) / N
ring = np.stack([np.zeros(N), 0.03 * np.cos(ang), 0.03 * np.sin(ang)], 1) + np.array([0.7, 1.3, 0.])
def tube(to_x, role, cap=True):
    """Ring -> a second ring at x = to_x, optionally with the ring's cap fan (prov 'cap'). Returns a layer and its Amount-100 vertices."""
    far = ring + np.array([to_x - 0.7, 0., 0.])
    V = np.concatenate([ring, far, [ring.mean(0) + [np.sign(0.7 - to_x) * 0.004, 0, 0]]])
    F, prov = [], []
    for i in range(N):
        j = (i + 1) % N
        F += [[i, j, N + j], [i, N + j, N + i]]
        prov += ['tripo', 'tripo']
    if to_x > 0.7:                                                   # (the hand lies on the other side: wind it the other way)
        F = [f[::-1] for f in F]
    if cap:
        for i in range(N):
            j = (i + 1) % N
            F.append([2 * N, j, i] if to_x < 0.7 else [2 * N, i, j])
            prov.append('cap')
    lay = gd.Mesh(V, np.array(F), [role] * len(F), [0] * len(F), prov)
    U1 = V.copy()
    U1[N:2 * N] *= 1.0 + 0.01                                        # the far ring moves with the slider, the wrist ring never does
    return lay, U1
def hand(cap=True):
    lay, U1 = tube(0.8, 'skin', cap)
    return {'slot': 'hand.l', 'lay': lay, 'U1': U1, 'rings': [{'P': ring}],
            'notes': {'seams': {'rings': [{'ring_edges_joined': f'{N}/{N}'}]}, 'end_caps': {'capped': 0}, 'amount': {}}}
def open_edges(F):
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    return int((np.unique(E, axis=0, return_counts=True)[1] == 1).sum())
out = {}
for name, cap in (('joined', True), ('sleeve', False)):
    lay, U1 = tube(0.5, 'skin' if cap else 'primary', cap)
    h = hand()
    m, U, notes = L.join_hands(lay, U1, [h], gd)
    on = np.isin(np.round(m.V, 9).view([('', float)] * 3).ravel(), np.round(ring, 9).view([('', float)] * 3).ravel())
    out[name] = {'notes': notes[0], 'faces': int(len(m.F)), 'caps': int((m.prov == 'cap').sum()), 'ring_vertices': int(on.sum()),
                 'vertices': int(len(m.V)), 'open_edges': open_edges(m.F), 'ring_fixed': bool(np.allclose(U[on], m.V[on])),
                 'morph_kept': bool(len(U) == len(m.V) and not np.allclose(U, m.V)), 'in': [int(len(lay.F)), int(len(h['lay'].F))]}
    # a hand with a second cut whose skin was moved onto the ring (HAND_REACH_MM): only used where the outfit's own skin ends on the ring
    h = hand()
    h['reach'] = dict(hand(), notes=dict(h['notes'], reach_mm=L.HAND_REACH_MM))
    out[name]['reach'] = L.join_hands(lay, U1, [h], gd)[2][0]['reach_mm']
print(json.dumps(out))
'''
        out = self.run_py(code)
        j, sl = out['joined'], out['sleeve']
        n = j['notes']
        self.assertEqual((n['slot'], n['welded_vertices'], n['ring_vertices']), ('hand.l', 8, 8))
        self.assertEqual((n['outfit_ring_caps'], n['hand_ring_caps'], n['caps_removed']), (8, 8, 16))
        self.assertEqual((n['ring_edges'], n['ring_edges_two_faces'], n['ring_edges_missing']), (8, 8, 0))    # one face each side, each way
        self.assertEqual((j['caps'], j['faces']), (0, sum(j['in']) - 16))
        self.assertEqual(j['ring_vertices'], 8)                                  # ONE vertex per ring position: the seam is welded
        self.assertEqual(j['vertices'], 8 * 3)                                   # ring + the two far rings; the cap centres went with the caps
        self.assertEqual(j['open_edges'], 16)                                    # only the two far ends of the tubes; nothing open at the wrist
        self.assertTrue(j['ring_fixed'] and j['morph_kept'])
        n = sl['notes']
        self.assertEqual((n['welded_vertices'], n['outfit_ring_caps'], n['hand_ring_caps'], n['caps_removed']), (8, 0, 8, 0))
        self.assertEqual((sl['caps'], sl['faces']), (8, sum(sl['in'])))          # the hand keeps its closed stump under the sleeve
        self.assertEqual(n['ring_edges_two_faces'], 0)
        self.assertEqual((j['reach'], sl['reach']), (60.0, None))               # the reaching cut joins a bare forearm, never under a sleeve / band

    def test_elbow_ring_seam(self):
        """The Elbow join (user 2026-11-29): the same weld at the elbow ring. A synthetic upper arm + a forearm tube (the piece cut at the elbow
        ring, `lower_arm.l`) that both end on the ring: after join_hands every ring edge has two faces, both stump caps are gone, 0 open edges
        but the far ends, and a sleeve over the elbow (no ring cap on the outfit side) keeps the forearm's closed stump."""
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
N = 12
ang = 2 * np.pi * np.arange(N) / N
ring = np.stack([np.zeros(N), 0.045 * np.cos(ang), 0.045 * np.sin(ang)], 1) + np.array([0.45, 1.3, 0.])      # the elbow, 0.25 short of the wrist
def tube(to_x, role, cap=True):
    far = ring + np.array([to_x - 0.45, 0., 0.])
    V = np.concatenate([ring, far, [ring.mean(0) + [np.sign(0.45 - to_x) * 0.004, 0, 0]]])
    F, prov = [], []
    for i in range(N):
        j = (i + 1) % N
        F += [[i, j, N + j], [i, N + j, N + i]]
        prov += ['tripo', 'tripo']
    if to_x > 0.45:
        F = [f[::-1] for f in F]
    if cap:
        for i in range(N):
            j = (i + 1) % N
            F.append([2 * N, j, i] if to_x < 0.45 else [2 * N, i, j])
            prov.append('cap')
    lay = gd.Mesh(V, np.array(F), [role] * len(F), [0] * len(F), prov)
    U1 = V.copy()
    U1[N:2 * N] *= 1.0 + 0.01
    return lay, U1
def piece(cap=True):
    lay, U1 = tube(0.85, 'skin', cap)                                  # forearm + hand as ONE piece ending on the elbow ring
    return {'slot': 'lower_arm.l', 'lay': lay, 'U1': U1, 'rings': [{'P': ring}],
            'notes': {'seams': {'rings': [{'ring_edges_joined': f'{N}/{N}'}]}, 'end_caps': {'capped': 0}, 'amount': {}}}
def open_edges(F):
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    return int((np.unique(E, axis=0, return_counts=True)[1] == 1).sum())
out = {}
for name, cap in (('joined', True), ('sleeve', False)):
    lay, U1 = tube(0.1, 'skin' if cap else 'primary', cap)           # the upper arm, from the shoulder to the elbow ring
    m, U, notes = L.join_hands(lay, U1, [piece()], gd)
    out[name] = {'notes': notes[0], 'faces': int(len(m.F)), 'caps': int((m.prov == 'cap').sum()), 'vertices': int(len(m.V)),
                 'open_edges': open_edges(m.F), 'in': [int(len(lay.F)), int(len(piece()['lay'].F))]}
print(json.dumps(out))
'''
        out = self.run_py(code)
        j, sl = out['joined'], out['sleeve']
        n = j['notes']
        self.assertEqual((n['slot'], n['welded_vertices'], n['ring_vertices']), ('lower_arm.l', 12, 12))
        self.assertEqual((n['outfit_ring_caps'], n['hand_ring_caps'], n['caps_removed']), (12, 12, 24))
        self.assertEqual((n['ring_edges'], n['ring_edges_two_faces'], n['ring_edges_missing']), (12, 12, 0))
        self.assertEqual((j['caps'], j['faces'], j['vertices']), (0, sum(j['in']) - 24, 12 * 3))
        self.assertEqual(j['open_edges'], 24)                                    # only the two far ends; nothing open on the elbow loop
        n = sl['notes']
        self.assertEqual((n['welded_vertices'], n['outfit_ring_caps'], n['hand_ring_caps'], n['caps_removed']), (12, 0, 12, 0))
        self.assertEqual((sl['caps'], sl['faces']), (12, sum(sl['in'])))

    def test_real_body_elbow_rings(self):
        """On the repo's own game body caches (skipped without them): the Elbow pieces are the gloves' lower_arm slot (forearm_stretch + hand),
        each ends on ONE elbow ring (arm_stretch | forearm_stretch), mirror images of each other; the outfit without them ends at both elbows
        and is not the wrist cut (hand_slots default)."""
        if not all((build.ROOT / 'tools' / 'preview' / 'cache' / 'bases' / f'human_male{x}.npz').is_file() for x in ('', '_rig')):
            self.skipTest('no game body caches')
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
body = L.get_body('human_male', gd)
S = L.slots(body, gd)
E = L.hand_slots(body, gd, 'elbow')
W = L.hand_slots(body, gd)
ob = L.out_body(body, gd)
x0 = gd.fl.mirror_plane('human_male', body)[0]
R = {k: L.rings_of(ob, E[k], gd) for k in E}
a, b = R['lower_arm.r'][0]['P'], R['lower_arm.l'][0]['P'] * [-1, 1, 1] + [2 * x0, 0, 0]
rest = [p for p in S['outfit'] if p not in sum(E.values(), [])]
print(json.dumps({'pieces': {k: sorted(body.part_names[i] for i in v) for k, v in E.items()}, 'wrist_keys': sorted(W), 'in_slots': sorted(set(E) & set(S)),
                  'rings': {k: [[len(r['P']), sorted(body.part_names[i] for i in r['parts'])] for r in v] for k, v in R.items()},
                  'mirror_mm': float(max(np.linalg.norm(a[:, None] - b[None], axis=2).min(1)) * 1000),
                  'outfit_rings': [len(L.rings_of(ob, S['outfit'], gd)), len(L.rings_of(ob, rest, gd))]}))
'''
        out = self.run_py(code)
        self.assertEqual(out['pieces'], {'lower_arm.r': ['forearm_stretch.r', 'hand.r'], 'lower_arm.l': ['forearm_stretch.l', 'hand.l']})
        self.assertEqual(out['wrist_keys'], ['hand.l', 'hand.r'])
        self.assertEqual(out['in_slots'], ['lower_arm.l', 'lower_arm.r'])        # (they are the gloves' slots; module_layers keeps them out of the build contract)
        for s_ in 'rl':
            (n, parts), = out['rings'][f'lower_arm.{s_}']
            self.assertGreaterEqual(n, 4)
            self.assertEqual(parts, [f'arm_stretch.{s_}', f'forearm_stretch.{s_}'])
        self.assertLess(out['mirror_mm'], 1.0)
        self.assertEqual(out['outfit_rings'][1], out['outfit_rings'][0] + 2)

    def test_real_body_wrist_rings(self):
        """On the repo's own game body caches (skipped without them): both hands end on ONE wrist ring between forearm_stretch and hand,
        mirror images of each other, and (since the hand joins, contract 3) the hand slots are bare layers of the build contract."""
        if not all((build.ROOT / 'tools' / 'preview' / 'cache' / 'bases' / f'human_male{x}.npz').is_file() for x in ('', '_rig')):
            self.skipTest('no game body caches')
        code = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
body = L.get_body('human_male', gd)
S = L.slots(body, gd)
H = L.hand_slots(body, gd)
ob = L.out_body(body, gd)
x0 = gd.fl.mirror_plane('human_male', body)[0]
R = {k: L.rings_of(ob, H[k], gd) for k in L.HANDS}
a, b = R['hand.r'][0]['P'], R['hand.l'][0]['P'] * [-1, 1, 1] + [2 * x0, 0, 0]
print(json.dumps({'hands': {k: [body.part_names[i] for i in v] for k, v in H.items()}, 'in_slots': sorted(set(H) & set(S)),
                  'rings': {k: [[len(r['P']), sorted(body.part_names[i] for i in r['parts'])] for r in v] for k, v in R.items()},
                  'mirror_mm': float(max(np.linalg.norm(a[:, None] - b[None], axis=2).min(1)) * 1000),
                  'outfit_rings': [len(L.rings_of(ob, S['outfit'], gd)), len(L.rings_of(ob, [p for p in S['outfit'] if p not in sum(H.values(), [])], gd))]}))
'''
        out = self.run_py(code)
        self.assertEqual(out['hands'], {'hand.r': ['hand.r'], 'hand.l': ['hand.l']})
        self.assertEqual(out['in_slots'], ['hand.l', 'hand.r'])
        for s_ in 'rl':
            (n, parts), = out['rings'][f'hand.{s_}']
            self.assertGreaterEqual(n, 4)
            self.assertEqual(parts, [f'forearm_stretch.{s_}', f'hand.{s_}'])
        self.assertLess(out['mirror_mm'], 1.0)                                   # the left ring is the right one's reflection
        self.assertEqual(out['outfit_rings'][1], out['outfit_rings'][0] + 2)     # the outfit without the hands ends at both wrists too

    def test_real_body_shoe_slots_and_bare_feet(self):
        """On the repo's own game body caches (skipped without them): layers.slots() has the shoe joins where the body has legs, and
        bare_layers writes foot.l / foot.r (the Barefoot option of the ankle join), each ending on ONE ankle ring that is capped."""
        if not all((build.ROOT / 'tools' / 'preview' / 'cache' / 'bases' / f'{r}{x}.npz').is_file() for r in ('human_male', 'gnome_female') for x in ('', '_rig')):
            self.skipTest('no game body caches')
        code = r'''
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
import geodiv as gd
out = {}
for race in ('human_male', 'gnome_female'):
    body = L.get_body(race, gd)
    S = L.slots(body, gd)
    pn = body.part_names
    names = lambda key: sorted(pn[i] for i in S[key])
    rec = {'keys': sorted(S)}
    if 'foot.r' in S:
        ob = L.out_body(body, gd)
        rec['foot_r'] = names('foot.r')
        rec['ankle_rings'] = [len(L.rings_of(ob, S[f'foot.{s}'], gd)) for s in 'lr']
        rec['above_ankle_lacks'] = sorted(set(names('outfit')) - set(names('outfit_above_ankle')))
        rec['above_knee_lacks'] = sorted(set(names('outfit')) - set(names('outfit_above_knee')))
        rec['above_ankle_rings'] = len(L.rings_of(ob, S['outfit_above_ankle'], gd))
        d = Path(tempfile.mkdtemp())
        res = L.bare_layers(race, d)
        rec['bare'] = sorted(res['slots'])
        rec['bare_expected'] = sorted(res['expected'])
        rec['files'] = all((d / f'{k}.glb').is_file() and (d / 'scenes' / f'{k}__a0.npz').is_file() for k in ('foot.l', 'foot.r'))
        rec['foot_faces'] = [res['slots'][k]['faces'] for k in ('foot.l', 'foot.r')]
        rec['leg_faces'] = [res['slots'][k]['faces'] for k in ('lower_leg.l', 'lower_leg.r')]
        rec['open_edges'] = [res['slots'][k]['boundary_edges'] for k in ('foot.l', 'foot.r')]
        notes = json.loads((d / 'foot.r.json').read_text(encoding='utf-8'))
        rec['caps'] = len(notes['neck_caps'])
    out[race] = rec
print(json.dumps(out))
'''
        out = self.run_py(code)
        h, g = out['human_male'], out['gnome_female']
        self.assertTrue({'foot.l', 'foot.r', 'outfit_above_knee', 'outfit_above_ankle'} <= set(h['keys']))
        self.assertFalse({'foot.l', 'foot.r', 'outfit_above_knee', 'outfit_above_ankle', 'lower_leg.r'} & set(g['keys']))     # the gnome has no legs
        self.assertEqual((h['foot_r'], h['ankle_rings'], h['above_ankle_lacks']), (['foot.r'], [1, 1], ['foot.l', 'foot.r']))
        self.assertEqual(h['above_knee_lacks'], ['foot.l', 'foot.r', 'leg_stretch.l', 'leg_stretch.r'])
        self.assertEqual(h['above_ankle_rings'], 3)                              # the neck and both ankles
        self.assertEqual(h['bare'], sorted(build.required_slots('bare', 'human_male')) if build.BASE_CACHE.name == 'bases' else h['bare'])
        self.assertEqual(h['bare'], h['bare_expected'])
        self.assertTrue(h['files'])
        self.assertTrue(all(0 < f < leg for f, leg in zip(h['foot_faces'], h['leg_faces'])))       # the foot alone, capped at the ankle
        self.assertEqual((h['open_edges'], h['caps']), ([0, 0], 1))
        self.assertFalse(any(k.startswith('outfit') for k in h['bare']))

    def test_pickle_free_loads(self):
        code = r'''
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import numpy as np
import shell_slots as ss
d = Path(tempfile.mkdtemp())
np.savez(d / 'ok.npz', body_part_glb_order=np.arange(3), body_part_names=np.array(['a', 'bb']))
np.savez(d / 'obj.npz', body_part_glb_order=np.array([{'x': 1}, None, 3], dtype=object), body_part_names=np.array(['a']))
np.savez(d / 'obj_names.npz', body_part_glb_order=np.arange(3), body_part_names=np.array([['a'], None], dtype=object))
out = {}
ss.load_npz(d / 'ok.npz', {'body_part_glb_order': 'iu', 'body_part_names': 'US'})
for n in ('obj', 'obj_names'):
    try:
        ss.load_npz(d / (n + '.npz'), {'body_part_glb_order': 'iu', 'body_part_names': 'US'})
        out[n] = 'accepted'
    except ValueError as e:
        out[n] = str(e)
print(json.dumps(out))
'''
        out = self.run_py(code)
        for n in ('obj', 'obj_names'):
            self.assertIn('not accepted', out[n])
        src = (HERE / 'layers.py').read_text(encoding='utf-8') + (HERE / 'shell_slots.py').read_text(encoding='utf-8')
        self.assertNotIn('allow_pickle=True', src)

    def test_yaw_fix_on_synthetic_meshes(self):
        """layers.yaw_fix (user 2026-12-06): a left-right symmetric garment mesh turned 6 degrees about the vertical axis is turned back to within 0.3
        degrees (and then reads as symmetric: a second estimate is under the minimum), the same mesh untouched is left exactly as it is, a turn under
        YAW_FIX_MIN_DEG is left, a turn whose gain is under YAW_FIX_MIN_GAIN is left, a one-sided mesh (no symmetry to find) is left, another module
        kind is left, and the bare skin faces are not read (a skin-heavy module whose garment is yawed is still found)."""
        code = r"""
import json, sys, types
sys.path.insert(0, sys.argv[1])
import numpy as np
import layers as L
from shell_slots import Mesh
gd = types.SimpleNamespace(fl=types.SimpleNamespace(mirror_plane=lambda race, body: (0.0, 1.0)), SKIN='skin')

def box(c, s, n=10):
    # a subdivided box (centre c, size s): n x n quads per side, outward winding
    c, s = np.asarray(c, float), np.asarray(s, float)
    V, F = [], []
    for axis in range(3):
        for sign in (-1, 1):
            u, v = [a for a in range(3) if a != axis]
            g = (np.arange(n + 1) / n - 0.5)
            base = len(V)
            for a in g:
                for b in g:
                    p = np.zeros(3)
                    p[axis], p[u], p[v] = sign * 0.5, a, b
                    V.append(c + p * s)
            for i in range(n):
                for j in range(n):
                    q = [base + i * (n + 1) + j, base + (i + 1) * (n + 1) + j, base + (i + 1) * (n + 1) + j + 1, base + i * (n + 1) + j + 1]
                    F += [(q[0], q[1], q[2]), (q[0], q[2], q[3])] if sign * ((axis + 1) % 3 == u) * 2 - 1 > -2 else []
    return np.array(V), np.array(F)

def cat(parts):
    Vs, Fs, off = [], [], 0
    for V, F in parts:
        Vs.append(V); Fs.append(F + off); off += len(V)
    return np.concatenate(Vs), np.concatenate(Fs)

def mesh(parts, roles):
    V, F = cat(parts)
    role = np.concatenate([[r] * len(f) for (v, f), r in zip(parts, roles)])
    return Mesh(V, F, role, 0, 'tripo')

def turned(m, deg, about=(0.0, 0.0)):
    c = np.array([about[0], about[1], 0.0])
    t = np.radians(deg)
    R = np.array([[np.cos(t), -np.sin(t), 0], [np.sin(t), np.cos(t), 0], [0, 0, 1]])
    out = m.copy()
    out.V = (m.V - c) @ R.T + c
    return out

# a symmetric torso: a wide flat chest, two shoulder blocks, a front plate and a back hump off the centre line (so a turn is visible)
sym = lambda roles=('primary',) * 4: mesh([box((0, 0, 0.7), (0.5, 0.22, 0.6)), box((0.33, 0, 0.9), (0.2, 0.2, 0.2)), box((-0.33, 0, 0.9), (0.2, 0.2, 0.2)),
                                             box((0, 0.14, 0.7), (0.3, 0.06, 0.3))], roles)
out = {}
base = sym()
r0 = L.yaw_fix(base.copy(), None, 'x', gd, 'body_armor')
out['sym'] = {k: r0[k] for k in ('applied', 'theta_deg')}
m6 = turned(base, 6.0, (0.0, 0.05))
V6 = m6.V.copy()
r6 = L.yaw_fix(m6, None, 'x', gd, 'body_armor')
out['rot6'] = {k: r6[k] for k in ('applied', 'theta_deg', 'score_before_mm', 'score_after_mm')}
out['rot6_again'] = L.yaw_fix(m6, None, 'x', gd, 'body_armor')['applied']
out['rot6_moved'] = bool(np.abs(m6.V - V6).max() > 1e-3)
out['rot6_back_mm'] = float(np.abs(m6.V - base.V).max() * 1000)
m1 = turned(base, 1.0)
V1 = m1.V.copy()
r1 = L.yaw_fix(m1, None, 'x', gd, 'body_armor')
out['rot1'] = [r1['applied'], bool((m1.V == V1).all())]
mg = turned(base, 6.0)
Vg = mg.V.copy()
L.YAW_FIX_MIN_GAIN = 0.95
rg = L.yaw_fix(mg, None, 'x', gd, 'body_armor')
L.YAW_FIX_MIN_GAIN = 0.15
out['no_gain'] = [rg['applied'], bool((mg.V == Vg).all()), rg['reason']]
one = mesh([box((0.3, 0.0, 0.7), (0.4, 0.2, 0.6)), box((0.45, 0.1, 1.0), (0.2, 0.3, 0.1))], ['primary', 'primary'])
Vo = one.V.copy()
ro = L.yaw_fix(one, None, 'x', gd, 'body_armor')
out['one_sided'] = [ro['applied'], bool((one.V == Vo).all())]
mk = turned(base, 6.0)
Vk = mk.V.copy()
rk = L.yaw_fix(mk, None, 'x', gd, 'right_gauntlet_boot')
out['other_kind'] = [rk['applied'], bool((mk.V == Vk).all()), rk['reason']]
# garment yawed 8 degrees, a big symmetric bare-skin block (the base parts) that is not: the garment's turn is still found
skinny = mesh([box((0, 0, 0.7), (0.5, 0.22, 0.6)), box((0.33, 0, 0.9), (0.2, 0.2, 0.2)), box((-0.33, 0, 0.9), (0.2, 0.2, 0.2)), box((0, 0.14, 0.7), (0.3, 0.06, 0.3)),
               box((0, 0, 0.5), (0.9, 0.9, 0.9), 14)], ['primary'] * 4 + ['skin'])
G = np.concatenate([[True] * len(f) for f in [np.zeros(0)]]) if False else (skinny.role != 'skin')
gm = skinny.copy()
t = np.radians(8.0)
R = np.array([[np.cos(t), -np.sin(t), 0], [np.sin(t), np.cos(t), 0], [0, 0, 1]])
usedg = np.unique(gm.F[G])
gm.V = skinny.V.copy()
gm.V[usedg] = gm.V[usedg] @ R.T
rs = L.yaw_fix(gm, None, 'x', gd, 'outfit')
out['skin_ignored'] = [rs['applied'], rs['theta_deg'], rs['read']]
print(json.dumps(out))
"""
        out = self.run_py(code)
        self.assertFalse(out['sym']['applied'], out['sym'])
        self.assertTrue(out['rot6']['applied'], out['rot6'])
        self.assertAlmostEqual(out['rot6']['theta_deg'], -6.0, delta=0.3)
        self.assertLess(out['rot6']['score_after_mm'], 0.5 * out['rot6']['score_before_mm'])
        self.assertLess(out['rot6_back_mm'], 8.0, out)                 # back to where it was (the pivot is the mesh's own mean y, the turn about it)
        self.assertFalse(out['rot6_again'], out)
        self.assertEqual(out['rot1'], [False, True])
        self.assertEqual(out['no_gain'][:2], [False, True], out['no_gain'])
        self.assertIn('gain', out['no_gain'][2])
        self.assertEqual(out['one_sided'], [False, True], out['one_sided'])
        self.assertEqual(out['other_kind'][:2], [False, True])
        self.assertTrue(out['skin_ignored'][0], out['skin_ignored'])
        self.assertAlmostEqual(out['skin_ignored'][1], -8.0, delta=0.5)
        self.assertEqual(out['skin_ignored'][2], 'garment')


class OffsetSeamRecentreTest(unittest.TestCase):
    """Re-centred seam-ring snapping (user 2026-12-19, african_ceremonial_17 human_female right ankle):
    a wrapping skin seam loop shifted > 0.45 * R['r'] from the game ring re-centres onto R['c'] before mapping onto the ring,
    hitting all 6 ring vertices instead of collapsing into a 3-vertex sliver; a one-sided arc or centred loop stays untouched."""

    def test_offset_loop_hits_all_ring_vertices_and_partial_arc_does_not_recentre(self):
        import types
        import layers as L
        from shell_slots import Mesh
        gd = types.SimpleNamespace(SKIN='skin')
        # 6-sided game ankle ring of radius 39 mm centred at (0, 0.053, 0.093)
        ang = np.linspace(0, 2 * np.pi, 6, endpoint=False)
        rc = np.array([0.0, 0.053, 0.093])
        P = np.column_stack([rc[0] + 0.039 * np.cos(ang), rc[1] + 0.039 * np.sin(ang), np.full(6, rc[2])])
        ring = {'P': P, 'c': rc, 'r': 0.039}
        # 1. Full 6-sided skin ankle tube shifted 47 mm in -Y (more than a full radius!)
        c_off = rc + np.array([0.0, -0.047, 0.0])
        bot = np.column_stack([c_off[0] + 0.038 * np.cos(ang), c_off[1] + 0.038 * np.sin(ang), np.full(6, rc[2])])
        top = np.column_stack([c_off[0] + 0.038 * np.cos(ang), c_off[1] + 0.038 * np.sin(ang), np.full(6, rc[2] + 0.08)])
        V = np.vstack([bot, top])
        F = np.array([[i, (i + 1) % 6, 6 + i] for i in range(6)] + [[(i + 1) % 6, 6 + (i + 1) % 6, 6 + i] for i in range(6)], np.int64)
        lay = Mesh(V, F, np.full(len(F), 'skin'), np.zeros(len(F), np.int64), np.full(len(F), 'tripo'))
        seam = [(i, (i + 1) % 6, 0, i) for i in range(6)]
        out, notes = L.snap_to_rings(lay, seam, [ring], gd)
        self.assertIn('recentred_mm', notes['rings'][0])
        self.assertGreater(notes['rings'][0]['recentred_mm'], 45.0)
        # All 6 game ring vertices must be present in the snapped layer (no 3-vertex sliver collapse!)
        key = lambda A: {tuple(np.round(p * 1e5).astype(int)) for p in A}  # noqa: E731
        self.assertEqual(len(key(out.V) & key(P)), 6)
        # 2. A centred loop (0 mm offset) does NOT trigger re-centring
        V_ok = V.copy()
        V_ok[:, 1] += 0.047
        _, notes_ok = L.snap_to_rings(Mesh(V_ok, F, lay.role, lay.part, lay.prov), seam, [ring], gd)
        self.assertNotIn('recentred_mm', notes_ok['rings'][0])
        # 3. A one-sided partial arc (only 2 edges = 120 deg) does NOT re-centre even when offset
        seam_part = [(0, 1, 0, 0), (1, 2, 0, 1)]
        _, notes_part = L.snap_to_rings(lay, seam_part, [ring], gd)
        self.assertNotIn('recentred_mm', notes_part['rings'][0])


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--worker':
        worker(json.loads(sys.argv[2]))
    else:
        unittest.main()
