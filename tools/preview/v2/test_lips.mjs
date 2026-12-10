/** Parity of the painter's lip proposals (tools/preview/web/lips.js) with the Python reference (lips_reference.py) on the user's real label
 * edit files: identical proposal sets on the ORIGINAL GLB labels. Skips the real-data test when no edit files exist.
 *
 *     node --test tools/preview/v2/test_lips.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { lipPrep, lipProposals, strengthParams, yellowEdgeMap, yellowEdgeParams, yellowEdgePass } from '../web/lips.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..', '..');
const SET_PREFIX = 'african_ceremonial_outfit_04';
const PYTHON = process.env.PYTHON || 'python';

const TYPES = { 5120: Int8Array, 5121: Uint8Array, 5122: Int16Array, 5123: Uint16Array, 5125: Uint32Array, 5126: Float32Array };
const COMPONENTS = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };

/** {pos: Float64Array (9 per face), roles: [role per face]} of a GLB, primitives in FILE order (no node transforms, like the reference). */
function readGlb(file) {
  const b = fs.readFileSync(file);
  const jl = b.readUInt32LE(12);
  const g = JSON.parse(b.subarray(20, 20 + jl).toString('utf8'));
  const off = 20 + jl;
  const bl = b.readUInt32LE(off);
  const bin = b.subarray(off + 8, off + 8 + bl);
  const acc = i => {
    const a = g.accessors[i];
    const bv = g.bufferViews[a.bufferView];
    const T = TYPES[a.componentType];
    const n = COMPONENTS[a.type];
    const start = (bv.byteOffset || 0) + (a.byteOffset || 0);
    const stride = bv.byteStride || n * T.BYTES_PER_ELEMENT;
    const out = new Float64Array(a.count * n);
    const view = new DataView(bin.buffer, bin.byteOffset, bin.byteLength);
    const get = { 5120: 'getInt8', 5121: 'getUint8', 5122: 'getInt16', 5123: 'getUint16', 5125: 'getUint32', 5126: 'getFloat32' }[a.componentType];
    for (let k = 0; k < a.count; k++) for (let c = 0; c < n; c++) out[k * n + c] = view[get](start + k * stride + c * T.BYTES_PER_ELEMENT, true);
    return out;
  };
  const pos = [];
  const roles = [];
  for (const mesh of g.meshes) {
    for (const prim of mesh.primitives) {
      const p = acc(prim.attributes.POSITION);
      const idx = prim.indices !== undefined ? acc(prim.indices) : Float64Array.from({ length: p.length / 3 }, (_, i) => i);
      const mat = prim.material !== undefined ? g.materials[prim.material].name : '';
      for (let t = 0; t < idx.length / 3; t++) {
        for (let k = 0; k < 3; k++) { const v = idx[t * 3 + k]; pos.push(p[v * 3], p[v * 3 + 1], p[v * 3 + 2]); }
        roles.push(mat);
      }
    }
  }
  return { pos: Float64Array.from(pos), roles };
}

function editFiles() {
  const models = path.join(ROOT, 'models');
  if (!fs.existsSync(models)) return [];
  const out = [];
  for (const set of fs.readdirSync(models).filter(d => d.startsWith(SET_PREFIX))) {
    const setDir = path.join(models, set);
    for (const job of fs.readdirSync(setDir)) {
      const jobDir = path.join(setDir, job);
      if (!fs.statSync(jobDir).isDirectory()) continue;
      for (const race of fs.readdirSync(jobDir)) {
        const raceDir = path.join(jobDir, race);
        if (!fs.statSync(raceDir).isDirectory()) continue;
        for (const mod of fs.readdirSync(raceDir)) {
          const dir = path.join(raceDir, mod, 'reduced', 'label_edits');
          if (!fs.existsSync(dir)) continue;
          for (const f of fs.readdirSync(dir)) if (/^lod_.*\.json$/.test(f)) out.push(path.join(dir, f));
        }
      }
    }
  }
  return out.sort();
}

function jsProposals(file, strength) {
  const ed = JSON.parse(fs.readFileSync(file, 'utf8'));
  const { pos, roles } = readGlb(path.join(path.dirname(path.dirname(file)), path.basename(ed.source_glb)));
  const names = [...new Set(roles)];
  const labels = Int32Array.from(roles, r => names.indexOf(r));
  const ids = list => new Set(list.map(r => names.indexOf(r)).filter(i => i >= 0));
  const prep = lipPrep(pos, roles.length);
  const result = lipProposals(prep, labels, { ...strengthParams(strength), noFrom: ids(['base']), noTo: ids(['base', 'uncertain']) });
  const out = {};
  for (let i = 0; i < roles.length; i++) if (result.role[i] >= 0) out[String(i)] = names[result.role[i]];
  return { out, result };
}

test('strength mapping hits the agreed points', () => {
  assert.deepEqual(strengthParams(50), { crease: 30, theta: 25, maxw: 0.02, contact: 0.15, iters: 2 });
  assert.deepEqual(strengthParams(0), { crease: 30, theta: 40, maxw: 0.005, contact: 0.3, iters: 2 });
  assert.deepEqual(strengthParams(100), { crease: 30, theta: 15, maxw: 0.04, contact: 0.1, iters: 2 });
});

test('a thin convex strip takes the outer colour', () => {
  // a step: top plate (outer, role 1) at z=1, a vertical lip (role 2) down to the floor plate (role 2) at z=0; normals face +z / outward.
  const quads = [];
  const quad = (a, b, c, d, r) => quads.push([a, b, c, r], [a, c, d, r]);
  const W = 10;
  for (let x = 0; x < W; x++) {
    quad([x, 0, 1], [x + 1, 0, 1], [x + 1, 5, 1], [x, 5, 1], 1);        // top (normal +z)
    quad([x, 0, 0.05], [x + 1, 0, 0.05], [x + 1, 0, 1], [x, 0, 1], 2);   // lip, normal -y (outward)
    quad([x, -5, 0], [x + 1, -5, 0], [x + 1, 0, 0.05], [x, 0, 0.05], 2); // floor (normal ~ +z)
  }
  const pos = new Float64Array(quads.length * 9);
  const labels = new Int32Array(quads.length);
  quads.forEach(([a, b, c, r], i) => { pos.set([...a, ...b, ...c], i * 9); labels[i] = r; });
  const prep = lipPrep(pos, quads.length);
  const { role, faces, groups } = lipProposals(prep, labels, { crease: 30, theta: 25, maxw: 0.2, contact: 0.15, iters: 2 });
  assert.equal(groups, 1);
  for (let i = 0; i < quads.length; i++) {
    const lip = i % 6 === 2 || i % 6 === 3;
    assert.equal(role[i], lip ? 1 : -1, `face ${i}`);
  }
  assert.equal(faces, 2 * W);
});

const files = editFiles();
test('identical to the Python reference on the real edit files', { skip: files.length ? false : 'no edit files' }, () => {
  for (const strength of [50, 0, 100]) {
    const py = spawnSync(PYTHON, ['-X', 'utf8', path.join(HERE, 'lips_reference.py'), '--strength', String(strength), ...files],
      { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
    assert.equal(py.status, 0, py.stderr);
    const ref = JSON.parse(py.stdout);
    let total = 0;
    for (const file of files) {
      const { out } = jsProposals(file, strength);
      assert.deepEqual(out, ref[file], `${path.relative(ROOT, file)} at strength ${strength}`);
      total += Object.keys(out).length;
    }
    console.log(`strength ${strength}: ${files.length} files, ${total} proposed faces, identical`);
  }
});

test('yellowEdgeParams maps 0 to off and stays monotonic across sensitivity', () => {
  assert.equal(yellowEdgeParams(0).strength, 0);
  assert.equal(yellowEdgeParams(0).iters, 0);
  const p20 = yellowEdgeParams(20);
  const p50 = yellowEdgeParams(50);
  const p100 = yellowEdgeParams(100);
  assert.ok(p20.theta > p50.theta && p50.theta > p100.theta);
  assert.ok(p20.wallTheta > p50.wallTheta && p50.wallTheta > p100.wallTheta);
  assert.ok(p20.flatTol < p50.flatTol && p50.flatTol < p100.flatTol);
  assert.ok(p20.maxw < p50.maxw && p50.maxw < p100.maxw);
});

test('yellowEdgePass catches half-quad bevels where one bevel triangle is already yellow', () => {
  // Raised yellow bar (z=0.25) with a vertical bevel quad split diagonally:
  //   Tri A (touching yellow top at +90 deg) is ALREADY yellow (3)
  //   Tri B (touching Tri A at 0 deg flat and the primary floor at -90 deg concave) is primary (1)
  // Tri B has NO 90 deg edge to yellow — it must still be caught via the half-quad rule while the floor stays primary.
  const tris = [];
  const quad = (a, b, c, d, r) => tris.push([a, b, c, r], [a, c, d, r]);
  for (let x = 0; x < 6; x++) {
    quad([x, 0, 0.25], [x + 1, 0, 0.25], [x + 1, 10, 0.25], [x, 10, 0.25], 3);       // yellow top (+z)
    // Vertical bevel quad: a=[x,0,0.01], b=[x+1,0,0.01], c=[x+1,0,0.25], d=[x,0,0.25]
    tris.push([[x, 0, 0.01], [x + 1, 0, 0.01], [x + 1, 0, 0.25], 1]);                // Tri B: bottom half -> primary (touching floor!)
    tris.push([[x, 0, 0.01], [x + 1, 0, 0.25], [x, 0, 0.25], 3]);                    // Tri A: top half -> ALREADY yellow!
    quad([x, -20, 0], [x + 1, -20, 0], [x + 1, 0, 0.01], [x, 0, 0.01], 1);           // primary floor (~+z)
  }
  const pos = new Float64Array(tris.length * 9);
  const labels = new Int32Array(tris.length);
  tris.forEach(([a, b, c, r], i) => { pos.set([...a, ...b, ...c], i * 9); labels[i] = r; });
  const prep = lipPrep(pos, tris.length);
  const res = yellowEdgePass(prep, labels, { target: 3, allowFrom: new Set([0, 1, 2]), strength: 50 });
  assert.equal(res.changed.length, 6);
  for (const idx of res.changed) assert.equal(idx % 6, 2, `only Tri B should flip, got ${idx}`);
});

test('yellowEdgePass spreads tertiary onto primary/secondary/base bevels only, respecting accent and frozen', () => {
  // Build a raised yellow bar (z=1) with vertical bevel lips on a big floor (z=0, large extent h=40 so lip width <= maxw*h):
  // roles: 0=base, 1=primary, 2=secondary, 3=tertiary (yellow), 4=accent
  const quads = [];
  const quad = (a, b, c, d, r) => quads.push([a, b, c, r], [a, c, d, r]);
  const makeStrip = (x0, lipRole, floorRole) => {
    for (let x = x0; x < x0 + 6; x++) {
      quad([x, 0, 0.25], [x + 1, 0, 0.25], [x + 1, 10, 0.25], [x, 10, 0.25], 3);              // yellow top (+z)
      quad([x, 0, 0.01], [x + 1, 0, 0.01], [x + 1, 0, 0.25], [x, 0, 0.25], lipRole);          // vertical lip (-y)
      quad([x, -20, 0], [x + 1, -20, 0], [x + 1, 0, 0.01], [x, 0, 0.01], floorRole);          // big floor (~+z)
    }
  };
  makeStrip(0, 1, 1);    // primary lip -> should turn yellow
  makeStrip(10, 2, 2);   // secondary lip -> should turn yellow
  makeStrip(20, 0, 0);   // base (skin) lip -> should turn yellow
  makeStrip(30, 4, 4);   // accent (gem) lip -> MUST NOT turn yellow
  const pos = new Float64Array(quads.length * 9);
  const labels = new Int32Array(quads.length);
  quads.forEach(([a, b, c, r], i) => { pos.set([...a, ...b, ...c], i * 9); labels[i] = r; });
  const prep = lipPrep(pos, quads.length);
  const allowFrom = new Set([0, 1, 2]);
  // Strength 0 -> no change
  assert.equal(yellowEdgePass(prep, labels, { target: 3, allowFrom, strength: 0 }).changed.length, 0);
  // Strength 50 -> flips primary, secondary, base lips (12 faces each = 36), leaves floors and accent untouched
  const res = yellowEdgePass(prep, labels, { target: 3, allowFrom, strength: 50 });
  assert.equal(res.changed.length, 36);
  for (const idx of res.changed) {
    assert.ok(labels[idx] === 0 || labels[idx] === 1 || labels[idx] === 2, `unexpected source role ${labels[idx]}`);
  }
  // Freezing one lip face protects it
  const frozen = new Uint8Array(quads.length);
  frozen[res.changed[0]] = 1;
  const resFrozen = yellowEdgePass(prep, labels, { target: 3, allowFrom, strength: 50, frozen });
  assert.ok(!resFrozen.changed.includes(res.changed[0]));
});

const clericGlbs = (() => {
  const dir = path.join(ROOT, 'models', 'srd_cleric_13_enameled_conurbation');
  if (!fs.existsSync(dir)) return [];
  const out = [];
  for (const job of fs.readdirSync(dir)) {
    const jd = path.join(dir, job);
    if (!fs.statSync(jd).isDirectory()) continue;
    for (const race of ['human_male', 'orc_male', 'dwarf_male']) {
      const g = path.join(jd, race, 'body_armor', 'reduced', 'lod_error_0p4c.glb');
      if (fs.existsSync(g)) out.push(g);
    }
  }
  return out.sort();
})();

test('yellowEdgePass is strictly monotonic across 0..100 and matches yellowEdgeMap', { skip: clericGlbs.length ? false : 'no srd_cleric_13 GLBs' }, () => {
  const { pos, roles } = readGlb(clericGlbs[0]);
  const names = [...new Set(roles)];
  const labels = Int32Array.from(roles, r => names.indexOf(r));
  const prep = lipPrep(pos, roles.length);
  const target = names.indexOf('tertiary');
  const allowFrom = new Set(['primary', 'secondary', 'base'].map(r => names.indexOf(r)).filter(i => i >= 0));
  const trig = yellowEdgeMap(prep, labels, { target, allowFrom, maxStrength: 100 });
  let prev = new Set();
  for (let s = 0; s <= 100; s += 2) {
    const cur = new Set();
    for (let i = 0; i < roles.length; i++) if (trig[i] > 0 && trig[i] <= s) cur.add(i);
    for (const f of prev) assert.ok(cur.has(f), `face ${f} dropped at strength ${s}`);
    prev = cur;
  }
  for (const s of [20, 50, 80, 100]) {
    const fromMap = [];
    for (let i = 0; i < roles.length; i++) if (trig[i] > 0 && trig[i] <= s) fromMap.push(i);
    const { changed } = yellowEdgePass(prep, labels, { target, allowFrom, strength: s });
    assert.deepEqual(Array.from(changed), fromMap, `yellowEdgePass vs yellowEdgeMap at ${s}`);
  }
});

test('yellowEdgePass matches Python reference on srd_cleric_13 0p4c GLBs', { skip: clericGlbs.length ? false : 'no srd_cleric_13 GLBs' }, () => {
  for (const strength of [0, 25, 50, 100]) {
    const py = spawnSync(PYTHON, ['-X', 'utf8', path.join(HERE, 'lips_reference.py'), '--yellow', '--strength', String(strength), ...clericGlbs],
      { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
    assert.equal(py.status, 0, py.stderr);
    const ref = JSON.parse(py.stdout);
    for (const glb of clericGlbs) {
      const { pos, roles } = readGlb(glb);
      const names = [...new Set(roles)];
      const labels = Int32Array.from(roles, r => names.indexOf(r));
      const prep = lipPrep(pos, roles.length);
      const target = names.indexOf('tertiary');
      const allowFrom = new Set(['primary', 'secondary', 'base'].map(r => names.indexOf(r)).filter(i => i >= 0));
      const { changed } = yellowEdgePass(prep, labels, { target, allowFrom, strength });
      assert.deepEqual(Array.from(changed), ref[glb], `${path.relative(ROOT, glb)} at strength ${strength}`);
    }
  }
});
