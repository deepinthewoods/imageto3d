/** Decimate for limb pieces (tools/preview/web/decimate.js, user request 2026-12-11) and the layer GLB reader / writer it bakes with
 * (tools/preview/web/glb_lite.js): the round trip of real layer files is byte for byte, ratio 1 changes nothing, a ratio halves the eligible
 * faces, rings / open edges / the builder's stitching stay, every surviving vertex keeps its position and its morph deltas, the mesh stays
 * manifold and consistently wound at the morph weights 0 / 1 / 2, no material disappears, Distance from joint and Skin only leave the other
 * faces exactly as they were, and two runs give the same bytes.
 *
 *     node --test tools/preview/v2/test_decimate.mjs
 *
 * The real files are read-only (models/, tools/preview/cache/layers/); a test whose file is not on this machine is skipped. With the
 * environment variable DECIMATE_OUT=<folder> the before / after GLBs of the examples are written there (for a look at them).
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseGlb, pyFloat, roleOf, writeGlb } from '../web/glb_lite.js';
import { bareSlotFor, decimate, decimateGlb, LOCKED_PROVS, MIN_RATIO, RING_LOCK, ringFromBareCap, unweld, weld } from '../web/decimate.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const OUT = process.env.DECIMATE_OUT || '';

/** The published layer GLB of a slot: models/<set>/<job>/<race>/<module>/layers/current_<lod>.json -> its slot file (null = not here). */
function layerFile(set, race, module, slot) {
  const base = path.join(ROOT, 'models', set);
  if (!fs.existsSync(base)) return null;
  for (const job of fs.readdirSync(base).sort()) {
    const dir = path.join(base, job, race, module, 'layers');
    if (!fs.existsSync(dir)) continue;
    for (const cur of fs.readdirSync(dir).filter(n => /^current_[0-9a-z]+\.json$/.test(n)).sort()) {
      const rec = JSON.parse(fs.readFileSync(path.join(dir, cur), 'utf8'));
      const s = rec.slots && rec.slots[slot];
      if (s && fs.existsSync(path.join(dir, s.glb))) return path.join(dir, s.glb);
    }
  }
  return null;
}

function bareFile(race, slot) {
  const dir = path.join(ROOT, 'tools', 'preview', 'cache', 'layers', race);
  const cur = path.join(dir, 'current_bare.json');
  if (!fs.existsSync(cur)) return null;
  const s = JSON.parse(fs.readFileSync(cur, 'utf8')).slots[slot];
  return s && fs.existsSync(path.join(dir, s.glb)) ? path.join(dir, s.glb) : null;
}

const EXAMPLES = {
  chain_boot: { set: 'magic_chain_mail_03_beholder_yeoman', race: 'orc_female', module: 'right_gauntlet_boot', slot: 'lower_leg.r' },
  chain_glove: { set: 'magic_chain_mail_03_beholder_yeoman', race: 'orc_female', module: 'right_gauntlet_boot', slot: 'lower_arm.r' },
  padded_boot: { set: 'padded_06_tinker_quilted_coat', race: 'human_male', module: 'right_gauntlet_boot', slot: 'lower_leg.r' },
  outfit_shoe: { set: 'ragged_outfit_23_castilian_picaro', race: 'orc_female', module: 'outfit', slot: 'foot.r' },
};

function example(name) {
  const e = EXAMPLES[name];
  const file = layerFile(e.set, e.race, e.module, e.slot);
  const bare = bareFile(e.race, bareSlotFor(e.slot));
  if (!file || !bare) return null;
  const bytes = fs.readFileSync(file);
  const glb = parseGlb(bytes);
  return { ...e, name, file, bytes, glb, mesh: weld(glb.prims), rings: ringFromBareCap(parseGlb(fs.readFileSync(bare)).prims) };
}

const real = (name, fn) => {
  const ex = example(name);
  return ex ? fn(ex) : undefined;
};
const have = name => { const e = EXAMPLES[name]; return !!(layerFile(e.set, e.race, e.module, e.slot) && bareFile(e.race, bareSlotFor(e.slot))); };
const skip = name => (have(name) ? false : 'the layer files of ' + name + ' are not on this machine');

function save(name, tag, glb) {
  if (!OUT) return;
  fs.mkdirSync(OUT, { recursive: true });
  fs.writeFileSync(path.join(OUT, name + '__' + tag + '.glb'), writeGlb(glb));
}

// ------------------------------------------------------------------------------------------------ mesh checks

const pt = (mesh, v, w = 0, t = -1) => [0, 1, 2].map(k => mesh.positions[3 * v + k] + (t < 0 ? 0 : w * mesh.morphs[t][3 * v + k]));

/** Edge use: { boundary, nonManifold, misWound } = edges with one face, with more than two, and two-face edges both faces run the same way. */
function topology(mesh) {
  const edges = new Map();
  const nF = mesh.faceMaterial.length;
  for (let f = 0; f < nF; f++) {
    for (let k = 0; k < 3; k++) {
      const a = mesh.faces[3 * f + k], b = mesh.faces[3 * f + (k + 1) % 3];
      const key = a < b ? a + ':' + b : b + ':' + a;
      const e = edges.get(key) || { n: 0, dir: 0 };
      e.n++;
      e.dir += a < b ? 1 : -1;
      edges.set(key, e);
    }
  }
  const out = { boundary: 0, nonManifold: 0, misWound: 0, boundaryVerts: new Set() };
  for (const [key, e] of edges) {
    if (e.n === 1) { out.boundary++; key.split(':').forEach(v => out.boundaryVerts.add(Number(v))); }
    else if (e.n > 2) out.nonManifold++;
    else if (e.dir !== 0) out.misWound++;
  }
  return out;
}

/** No face twice (as a vertex set), none with a repeated vertex. */
function faceProblems(mesh) {
  const seen = new Set();
  let bad = 0;
  for (let f = 0; f < mesh.faceMaterial.length; f++) {
    const v = [mesh.faces[3 * f], mesh.faces[3 * f + 1], mesh.faces[3 * f + 2]];
    if (v[0] === v[1] || v[1] === v[2] || v[0] === v[2]) bad++;
    const key = v.slice().sort((a, b) => a - b).join(':');
    if (seen.has(key)) bad++;
    seen.add(key);
  }
  return bad;
}

function normal(a, b, c) {
  const e = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], g = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const n = [e[1] * g[2] - e[2] * g[1], e[2] * g[0] - e[0] * g[2], e[0] * g[1] - e[1] * g[0]];
  const l = Math.hypot(...n);
  return l > 0 ? n.map(x => x / l) : null;
}

/** For every face of `after` that changed (a corner moved to another vertex): its normal against the same face before, at the morph weights
 * 0 / 1 / 2 of every target: no face ends more than 60 degrees from where it started (decimate.js COS_FLIP). */
function flips(before, res) {
  let turned = 0, changed = 0;
  const states = [[0, -1]];
  before.morphs.forEach((_, t) => states.push([1, t], [2, t]));
  res.faceMap.forEach((old, f) => {
    const vo = [0, 1, 2].map(k => before.faces[3 * old + k]), vn = [0, 1, 2].map(k => res.vertexMap[res.mesh.faces[3 * f + k]]);
    if (vo.every((v, k) => v === vn[k])) return;
    changed++;
    for (const [w, t] of states) {
      const n0 = normal(...vo.map(v => pt(before, v, w, t))), n1 = normal(...vn.map(v => pt(before, v, w, t)));
      if (!n1 || (n0 && n0[0] * n1[0] + n0[1] * n1[1] + n0[2] * n1[2] < 0.5 - 1e-9)) { turned++; break; }
    }
  });
  return { turned, changed };
}

function ringDist(rings, p) {
  let best = Infinity;
  for (const r of rings) {
    r.points.forEach((a, i) => {
      const b = r.points[(i + 1) % r.points.length];
      const e = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], ee = e[0] * e[0] + e[1] * e[1] + e[2] * e[2];
      let t = ee > 0 ? ((p[0] - a[0]) * e[0] + (p[1] - a[1]) * e[1] + (p[2] - a[2]) * e[2]) / ee : 0;
      t = Math.min(1, Math.max(0, r.closed ? t : 0));
      best = Math.min(best, Math.hypot(a[0] + t * e[0] - p[0], a[1] + t * e[1] - p[1], a[2] + t * e[2] - p[2]));
    });
  }
  return best;
}

const sameArrays = (a, b) => a.length === b.length && a.every((x, i) => Object.is(x, b[i]) || x === b[i]);

/** Everything that must hold for any options. */
function audit(before, res, rings) {
  const after = res.mesh;
  // surviving vertices: the same position and the same deltas of every target
  res.vertexMap.forEach((old, v) => {
    for (let k = 0; k < 3; k++) {
      assert.equal(after.positions[3 * v + k], before.positions[3 * old + k]);
      before.morphs.forEach((D, t) => assert.equal(after.morphs[t][3 * v + k], D[3 * old + k]));
    }
  });
  const kept = new Set(res.vertexMap);
  const t0 = topology(before), t1 = topology(after);
  // open edges, ring vertices and the builder's stitching are all still there
  for (const v of t0.boundaryVerts) assert.ok(kept.has(v), 'a boundary vertex was removed');
  for (let v = 0; v < before.positions.length / 3; v++) {
    if (rings && rings.some(r => r.points.some(p => Math.hypot(p[0] - before.positions[3 * v], p[1] - before.positions[3 * v + 1], p[2] - before.positions[3 * v + 2]) <= RING_LOCK))) {
      assert.ok(kept.has(v), 'a ring vertex was removed');
    }
  }
  const back = new Map(Array.from(res.faceMap, (old, f) => [old, f]));
  const count0 = before.materials.map(() => 0), count1 = before.materials.map(() => 0);
  before.faceMaterial.forEach(m => count0[m]++);
  after.faceMaterial.forEach(m => count1[m]++);
  before.materials.forEach((m, i) => {
    assert.ok(count1[i] >= 1 || count0[i] === 0, 'material ' + m.name + ' lost all its faces');
    if (LOCKED_PROVS.includes(m.name.split(':')[1])) assert.equal(count1[i], count0[i], m.name + ' faces changed');
  });
  for (let f = 0; f < before.faceMaterial.length; f++) {
    if (!LOCKED_PROVS.includes(before.materials[before.faceMaterial[f]].name.split(':')[1])) continue;
    const g = back.get(f);
    assert.ok(g !== undefined);
    for (let k = 0; k < 3; k++) assert.equal(res.vertexMap[after.faces[3 * g + k]], before.faces[3 * f + k]);
  }
  res.faceMap.forEach((old, f) => assert.equal(after.faceMaterial[f], before.faceMaterial[old]));
  // still the same kind of surface
  assert.equal(t1.boundary, t0.boundary, 'open edges');
  assert.equal(t1.nonManifold, t0.nonManifold, 'non-manifold edges');
  assert.equal(t1.misWound, t0.misWound, 'winding');
  assert.equal(faceProblems(after), faceProblems(before), 'duplicate / collapsed faces');
  assert.equal(flips(before, res).turned, 0, 'a face turned by more than 60 degrees');
  assert.equal(res.stats.facesAfter, after.faceMaterial.length);
  assert.equal(res.stats.facesBefore - res.stats.facesAfter, 2 * res.stats.collapses);
  assert.equal(res.stats.eligibleBefore - res.stats.eligibleAfter, 2 * res.stats.collapses);
}

/** Per vertex: has a face of the role skin (all = true: ONLY faces of the role skin). */
function touchesSkin(mesh, all = false) {
  const n = mesh.positions.length / 3, any = new Uint8Array(n), other = new Uint8Array(n);
  mesh.faceMaterial.forEach((m, f) => {
    const skin = roleOf(mesh.materials[m].name) === 'skin';
    for (let k = 0; k < 3; k++) (skin ? any : other)[mesh.faces[3 * f + k]] = 1;
  });
  return Array.from(any, (a, v) => !!a && (!all || !other[v]));
}

/** The old faces that are exactly as they were (same three vertices in the same corners). */
function unchangedFaces(before, res) {
  const same = new Set();
  res.faceMap.forEach((old, f) => {
    if ([0, 1, 2].every(k => res.vertexMap[res.mesh.faces[3 * f + k]] === before.faces[3 * old + k])) same.add(old);
  });
  return same;
}

// ------------------------------------------------------------------------------------------------ glb_lite

test('pyFloat writes Python\'s float text', () => {
  const cases = [[0, '0.0'], [-0, '-0.0'], [1, '1.0'], [-12, '-12.0'], [0.9, '0.9'], [0.098, '0.098'], [1e-5, '1e-05'], [1.5e-7, '1.5e-07'],
    [0.0001, '0.0001'], [123456789, '123456789.0'], [1e16, '1e+16'], [1.25e22, '1.25e+22'], [9007199254740992, '9007199254740992.0'],
    [-0.24555528163909912, '-0.24555528163909912'], [Math.fround(-0.0117), '-0.011699999682605267'], [5e-324, '5e-324']];
  for (const [x, s] of cases) assert.equal(pyFloat(x), s);
});

for (const name of Object.keys(EXAMPLES)) {
  test('glb_lite round trip is byte for byte: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const out = writeGlb(ex.glb);
    assert.ok(Buffer.compare(Buffer.from(out), ex.bytes) === 0, 'writeGlb(parseGlb(file)) differs from the file');
    const again = parseGlb(out);
    assert.deepEqual(again.targetNames, ex.glb.targetNames);
    again.prims.forEach((p, i) => {
      assert.equal(p.material.name, ex.glb.prims[i].material.name);
      assert.ok(sameArrays(p.position, ex.glb.prims[i].position) && sameArrays(p.normal, ex.glb.prims[i].normal));
      p.targets.forEach((t, k) => assert.ok(sameArrays(t.position, ex.glb.prims[i].targets[k].position) && sameArrays(t.normal, ex.glb.prims[i].targets[k].normal)));
    });
  }));

  test('weld / unweld give the file\'s own arrays back: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const prims = unweld(ex.mesh);
    assert.equal(prims.length, ex.glb.prims.length);
    let worst = 0;
    prims.forEach((p, i) => {
      const q = ex.glb.prims[i];
      assert.equal(p.material.name, q.material.name);
      assert.ok(sameArrays(p.position, q.position), 'positions');
      assert.ok(sameArrays(p.normal, q.normal), 'base normals (float32 steps as the builder)');
      p.targets.forEach((t, k) => {
        assert.ok(sameArrays(t.position, q.targets[k].position), 'target deltas');
        assert.equal(t.normal.length, q.targets[k].normal.length);
        t.normal.forEach((x, j) => { worst = Math.max(worst, Math.abs(x - q.targets[k].normal[j])); });
      });
    });
    assert.ok(worst < 2e-3, 'target normal deltas differ by ' + worst);      // the builder's float64 target positions are not in the file
  }));
}

test('parseGlb refuses what is not a layer GLB', () => {
  assert.throws(() => parseGlb(new Uint8Array(40)), /not a GLB/);
});

// ------------------------------------------------------------------------------------------------ rings

test('bareSlotFor names the bare slot whose cap is the joint', () => {
  assert.equal(bareSlotFor('lower_leg_footfit.r'), 'lower_leg.r');
  assert.equal(bareSlotFor('lower_arm_handfit.l'), 'lower_arm.l');
  assert.equal(bareSlotFor('forearm_gen.r'), 'lower_arm.r');
  assert.equal(bareSlotFor('hand_gen.l'), 'hand.l');
  assert.equal(bareSlotFor('foot.r'), 'foot.r');
});

for (const name of Object.keys(EXAMPLES)) {
  test('ringFromBareCap: one closed loop, and the piece has vertices on it: ' + name, { skip: skip(name) }, () => real(name, ex => {
    assert.equal(ex.rings.length, 1);
    const ring = ex.rings[0];
    assert.equal(ring.closed, true);
    assert.ok(ring.points.length >= 5);
    // a loop round its centre: every point about as far from the centre as the others
    const r = ring.points.map(p => Math.hypot(p[0] - ring.centre[0], p[1] - ring.centre[1], p[2] - ring.centre[2]));
    assert.ok(Math.min(...r) > 0.2 * Math.max(...r));
    let on = 0;
    for (let v = 0; v < ex.mesh.positions.length / 3; v++) if (ringDist([{ points: ring.points, closed: false }], pt(ex.mesh, v)) <= RING_LOCK) on++;
    // a piece stitched to the body (seam band / cap) has the ring's own vertices; a free one (padded_boot: an end cap) is just near it
    const stitched = ex.glb.prims.some(p => /:(seamband|cap)$/.test(p.material.name));
    if (stitched) assert.ok(on >= 3, 'only ' + on + ' vertices of the piece are on the ring');
    assert.ok(Math.min(...Array.from({ length: ex.mesh.positions.length / 3 }, (_, v) => ringDist(ex.rings, pt(ex.mesh, v)))) < 0.05, 'the ring is not at the piece');
  }));
}

// ------------------------------------------------------------------------------------------------ decimate on real pieces

for (const name of Object.keys(EXAMPLES)) {
  test('ratio 1 changes nothing: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const res = decimate(ex.mesh, { ratio: 1, rings: ex.rings });
    assert.equal(res.stats.collapses, 0);
    assert.ok(sameArrays(res.mesh.faces, ex.mesh.faces) && sameArrays(res.mesh.positions, ex.mesh.positions));
    const baked = decimateGlb(ex.glb, { ratio: 1, rings: ex.rings });
    assert.equal(baked.glb, ex.glb);
    assert.ok(Buffer.compare(Buffer.from(writeGlb(baked.glb)), ex.bytes) === 0);
  }));

  test('ratio 0.5 about halves the eligible faces and keeps every rule: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const res = decimate(ex.mesh, { ratio: 0.5, rings: ex.rings });
    audit(ex.mesh, res, ex.rings);
    const s = res.stats;
    assert.ok(s.eligibleBefore > 0 && s.eligibleBefore <= s.facesBefore);
    assert.ok(s.eligibleAfter >= s.eligibleTarget, 'went below the target');
    assert.ok(s.eligibleAfter <= 0.62 * s.eligibleBefore, 'eligible ' + s.eligibleBefore + ' -> ' + s.eligibleAfter + ' (target ' + s.eligibleTarget + ')');
    save(name, 'before', ex.glb);
    save(name, 'ratio50', decimateGlb(ex.glb, { ratio: 0.5, rings: ex.rings }).glb);
  }));

  test('ratio 0.2 and 0 still keep every rule: ' + name, { skip: skip(name) }, () => real(name, ex => {
    let last = Infinity;
    for (const ratio of [0.2, 0]) {
      const res = decimate(ex.mesh, { ratio, rings: ex.rings });
      audit(ex.mesh, res, ex.rings);
      assert.ok(res.stats.facesAfter <= last);
      last = res.stats.facesAfter;
      if (ratio === 0.2) save(name, 'ratio20', decimateGlb(ex.glb, { ratio, rings: ex.rings }).glb);
    }
  }));

  test('the baked GLB reads back as the decimated mesh, and two runs are the same bytes: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const opts = { ratio: 0.4, rings: ex.rings, maxDistance: 0.25 };
    const a = writeGlb(decimateGlb(ex.glb, opts).glb);
    const b = writeGlb(decimateGlb(parseGlb(ex.bytes), { ...opts, rings: ex.rings.map(r => ({ ...r, points: r.points.map(p => p.slice()) })) }).glb);
    assert.ok(Buffer.compare(Buffer.from(a), Buffer.from(b)) === 0, 'two runs differ');
    const back = parseGlb(a);
    assert.deepEqual(back.targetNames, ex.glb.targetNames);
    const direct = decimate(ex.mesh, opts);
    const welded = weld(back.prims);
    assert.equal(welded.faceMaterial.length, direct.stats.facesAfter);
    assert.equal(welded.positions.length, direct.mesh.positions.length);
    const names = new Set(ex.glb.prims.map(p => p.material.name));
    back.prims.forEach(p => {
      assert.ok(names.has(p.material.name));
      for (let i = 0; i < p.normal.length; i += 3) assert.ok(Math.abs(Math.hypot(p.normal[i], p.normal[i + 1], p.normal[i + 2]) - 1) < 1e-4, 'a normal is not unit');
    });
    assert.ok(Buffer.compare(Buffer.from(writeGlb(back)), Buffer.from(a)) === 0, 'the baked file does not round trip');
  }));

  test('Distance from joint: only faces near the ring change: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const d = ex.mesh.positions.length ? Array.from({ length: ex.mesh.positions.length / 3 }, (_, v) => ringDist(ex.rings, pt(ex.mesh, v))) : [];
    const sorted = d.slice().sort((a, b) => a - b);
    const maxDistance = sorted[Math.floor(sorted.length / 2)];              // the nearer half of the vertices
    const res = decimate(ex.mesh, { ratio: 0, rings: ex.rings, maxDistance });
    audit(ex.mesh, res, ex.rings);
    const same = unchangedFaces(ex.mesh, res);
    let far = 0;
    for (let f = 0; f < ex.mesh.faceMaterial.length; f++) {
      if ([0, 1, 2].some(k => d[ex.mesh.faces[3 * f + k]] <= maxDistance)) continue;
      far++;
      assert.ok(same.has(f), 'a face beyond the distance changed');
    }
    assert.ok(far > 0);
    for (const v of res.vertexMap) d[v] = -1;
    assert.ok(d.every(x => x <= maxDistance), 'a vertex beyond the distance was removed');
    const all = decimate(ex.mesh, { ratio: 0, rings: ex.rings });
    assert.ok(res.stats.eligibleBefore < all.stats.eligibleBefore);
    assert.ok(res.stats.facesAfter >= all.stats.facesAfter);
    // nothing within reach: nothing happens
    const none = decimate(ex.mesh, { ratio: 0, rings: ex.rings, maxDistance: 0 });
    assert.equal(none.stats.collapses, 0);
  }));

  test('Skin only: vertices without a skin face stay, and faces made of them are exactly as they were: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const res = decimate(ex.mesh, { ratio: 0.2, rings: ex.rings, skinOnly: true });
    audit(ex.mesh, res, ex.rings);                                          // every surviving vertex: position and every morph delta exact
    const skinAt = touchesSkin(ex.mesh);
    const kept = new Set(res.vertexMap);
    for (let v = 0; v < skinAt.length; v++) if (!skinAt[v]) assert.ok(kept.has(v), 'a vertex with no skin face was removed');
    const same = unchangedFaces(ex.mesh, res);
    for (let f = 0; f < ex.mesh.faceMaterial.length; f++) {
      if ([0, 1, 2].every(k => !skinAt[ex.mesh.faces[3 * f + k]])) assert.ok(same.has(f), 'a face away from the skin changed');
    }
    // every removed face had a vertex on skin; a removed face of another role was on the skin's border
    for (let f = 0; f < ex.mesh.faceMaterial.length; f++) {
      if (!res.faceMap.includes(f)) assert.ok([0, 1, 2].some(k => skinAt[ex.mesh.faces[3 * f + k]]));
    }
  }));
}

for (const name of ['chain_boot', 'outfit_shoe']) {
  test('Skin only removes skin faces, border vertices included: ' + name, { skip: skip(name) }, () => real(name, ex => {
    const res = decimate(ex.mesh, { ratio: 0.2, rings: ex.rings, skinOnly: true });
    const skinFaces = m => { let n = 0; m.faceMaterial.forEach(i => { if (roleOf(m.materials[i].name) === 'skin') n++; }); return n; };
    assert.ok(res.stats.collapses >= 3, 'only ' + res.stats.collapses + ' collapses');
    assert.ok(skinFaces(res.mesh) < skinFaces(ex.mesh), 'no skin face went');
    // more than the vertices that are skin all round could give: a border vertex went too
    const skinAt = touchesSkin(ex.mesh), allSkin = touchesSkin(ex.mesh, true);
    const kept = new Set(res.vertexMap);
    let border = 0;
    for (let v = 0; v < skinAt.length; v++) if (!kept.has(v) && skinAt[v] && !allSkin[v]) border++;
    assert.ok(border > 0, 'no vertex on the border of the skin was removed');
  }));
}

for (const name of Object.keys(EXAMPLES)) {
  test('a ratio under MIN_RATIO is MIN_RATIO: ' + name, { skip: skip(name) }, () => real(name, ex => {
    assert.equal(MIN_RATIO, 0.2);
    const at = decimate(ex.mesh, { ratio: MIN_RATIO, rings: ex.rings });
    for (const ratio of [0, 0.05, 0.199, -1]) {
      const res = decimate(ex.mesh, { ratio, rings: ex.rings });
      assert.equal(res.stats.ratio, MIN_RATIO);
      assert.equal(res.stats.eligibleTarget, Math.round(MIN_RATIO * res.stats.eligibleBefore));
      assert.ok(sameArrays(res.mesh.faces, at.mesh.faces) && sameArrays(res.mesh.positions, at.mesh.positions) && sameArrays(res.faceMap, at.faceMap));
      assert.ok(res.stats.eligibleAfter >= res.stats.eligibleTarget);
    }
  }));
}

// ------------------------------------------------------------------------------------------------ synthetic

/** A closed-sided tube round the y axis: `rings` x `seg` quads, wobbly, two materials split at half height (skin below), a ring at the top
 * row (open boundary), and one morph target that flares the top. */
function tube(rows = 26, seg = 40) {
  const positions = [], delta = [], faces = [], mats = [];
  for (let r = 0; r < rows; r++) {
    for (let s = 0; s < seg; s++) {
      const a = 2 * Math.PI * s / seg, y = r / (rows - 1);
      const rad = 0.06 + 0.012 * Math.sin(5 * a + 9 * y) * Math.sin(3.1 * y * Math.PI);
      positions.push(Math.fround(rad * Math.cos(a)), Math.fround(0.4 * y), Math.fround(rad * Math.sin(a)));
      const flare = 0.03 * y * y;
      delta.push(Math.fround(flare * Math.cos(a)), 0, Math.fround(flare * Math.sin(a)));
    }
  }
  for (let r = 0; r + 1 < rows; r++) {
    for (let s = 0; s < seg; s++) {
      const a = r * seg + s, b = r * seg + (s + 1) % seg, c = a + seg, d = b + seg;
      faces.push(a, c, b, b, c, d);
      mats.push(r < rows / 2 ? 0 : 1, r < rows / 2 ? 0 : 1);
    }
  }
  const material = name => ({ name, doubleSided: true, baseColorFactor: [0.5, 0.5, 0.5, 1], metallicFactor: 0, roughnessFactor: 0.9 });
  const top = Array.from({ length: seg }, (_, s) => [0, 1, 2].map(k => positions[3 * ((rows - 1) * seg + s) + k]));
  return {
    mesh: { positions: Float32Array.from(positions), morphs: [Float32Array.from(delta)], faces: Uint32Array.from(faces), faceMaterial: Int32Array.from(mats), materials: [material('skin:tripo'), material('primary:tripo')] },
    rings: [{ points: top, closed: true }],
  };
}

test('a tube: borders stay, the open ends stay, the border between the two materials keeps its loop', () => {
  const { mesh, rings } = tube();
  const res = decimate(mesh, { ratio: 0.3, rings });
  audit(mesh, res, rings);
  assert.ok(res.stats.eligibleAfter <= 0.35 * res.stats.eligibleBefore, JSON.stringify(res.stats));
  // the material border is still one closed loop: every border vertex has exactly two border edges
  const edges = new Map();
  for (let f = 0; f < res.mesh.faceMaterial.length; f++) {
    for (let k = 0; k < 3; k++) {
      const a = res.mesh.faces[3 * f + k], b = res.mesh.faces[3 * f + (k + 1) % 3];
      const key = a < b ? a + ':' + b : b + ':' + a;
      (edges.get(key) || edges.set(key, []).get(key)).push(res.mesh.faceMaterial[f]);
    }
  }
  const deg = new Map();
  for (const [key, m] of edges) if (m.length === 2 && m[0] !== m[1]) key.split(':').forEach(v => deg.set(v, (deg.get(v) || 0) + 1));
  assert.ok(deg.size >= 3);
  for (const n of deg.values()) assert.equal(n, 2);
  // the border did not leave its height (the outline of the colour region is kept): all border vertices were border vertices before
  const y = 0.4 * 13 / 25;
  for (const v of deg.keys()) assert.ok(Math.abs(res.mesh.positions[3 * v + 1] - y) < 1e-6);
});

test('Skin only on the tube: the other half changes only along the border, which keeps its height', () => {
  const { mesh, rings } = tube();
  const res = decimate(mesh, { ratio: 0, rings, skinOnly: true });
  audit(mesh, res, rings);
  const same = unchangedFaces(mesh, res);
  const skinAt = touchesSkin(mesh), kept = new Set(res.vertexMap);
  let other = 0, borderGone = 0;
  for (let v = 0; v < skinAt.length; v++) {
    if (!skinAt[v]) assert.ok(kept.has(v), 'a vertex of the other half was removed');
    else if (!kept.has(v) && Math.abs(mesh.positions[3 * v + 1] - 0.4 * 13 / 25) < 1e-6) borderGone++;
  }
  assert.ok(borderGone > 0, 'no border vertex was removed');
  mesh.faceMaterial.forEach((m, f) => {
    if (m === 1 && [0, 1, 2].every(k => !skinAt[mesh.faces[3 * f + k]])) { other++; assert.ok(same.has(f)); }
  });
  assert.equal(res.stats.facesBefore - res.stats.facesAfter, 2 * res.stats.collapses);
  assert.ok(res.stats.collapses > 100 && other > 0);
});

test('a morph that moves two parts apart keeps them apart', () => {
  // a flat strip: at the base every collapse is free; the target folds it along x = 0, so the fold line must survive
  const n = 9, positions = [], delta = [], faces = [];
  for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
    const x = (i - 4) * 0.01;
    positions.push(x, 0, j * 0.01);
    delta.push(0, Math.abs(x) * 0.8, 0);
  }
  for (let j = 0; j + 1 < n; j++) for (let i = 0; i + 1 < n; i++) {
    const a = j * n + i;
    faces.push(a, a + n, a + 1, a + 1, a + n, a + n + 1);
  }
  const mesh = { positions: Float32Array.from(positions), morphs: [Float32Array.from(delta)], faces: Uint32Array.from(faces), faceMaterial: new Int32Array(faces.length / 3),
    materials: [{ name: 'primary:tripo', doubleSided: true, baseColorFactor: [0, 1, 0, 1], metallicFactor: 0, roughnessFactor: 0.9 }] };
  const res = decimate(mesh, { ratio: 0.4 });
  audit(mesh, res, null);
  assert.ok(res.stats.collapses > 10);
  // no face spans the fold: no face has vertices on both sides of x = 0
  for (let f = 0; f < res.mesh.faceMaterial.length; f++) {
    const xs = [0, 1, 2].map(k => res.mesh.positions[3 * res.mesh.faces[3 * f + k]]);
    assert.ok(!(Math.min(...xs) < -1e-9 && Math.max(...xs) > 1e-9), 'a face crosses the fold of the morph target');
  }
});

test('timing: about 2000 faces decimate in well under 50 ms', () => {
  const { mesh, rings } = tube();
  assert.equal(mesh.faceMaterial.length, 2000);
  const prims = unweld(mesh);
  const run = () => { const t = performance.now(); decimate(weld(prims), { ratio: 0.5, rings }); return performance.now() - t; };
  for (let i = 0; i < 5; i++) run();                                        // warm up
  const times = Array.from({ length: 15 }, run).sort((a, b) => a - b);
  const median = times[7];
  console.log('decimate 2000 faces (weld + decimate, ratio 0.5): median ' + median.toFixed(1) + ' ms, best ' + times[0].toFixed(1) + ' ms');
  assert.ok(median < 50, 'median ' + median.toFixed(1) + ' ms');
});
