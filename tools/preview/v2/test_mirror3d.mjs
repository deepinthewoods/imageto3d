/** The editor's mirror cut (tools/preview/web/mirror3d.js, user 2026-11-29): every shown triangle maps to its source face, the reflected copy
 * follows its original, the centre snap, and PARITY with the layer build's cut (tools/layers/outfit_mirror.py, through mirror_reference.py):
 * the same source faces are shown for Left / Right at several snap distances and for every hand join (user 2026-11-29): with Left and the
 * Wrist join the hand.l faces are not shown and the hand.r faces are, in their place and reflected; Elbow does the same with the forearm too;
 * Mirrored and Right show the kept half as it is (Right has no join).
 *
 *     node --test tools/preview/v2/test_mirror3d.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildMirror, HAND_JOINS, mirrorPrep, mirrorSpec, plainDisplay, SNAP_DEFAULT } from '../web/mirror3d.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PYTHON = process.env.PYTHON || 'python';
const INFO = { normal: [1, 0, 0], offset: 0, per_pct: 0.018, left_sign: 1, parts: null };

/** Two quads in the plane z = 0: one across x = 0 (4 triangles round a centre 1 mm left of the plane), one wholly on the right. */
function strip() {
  const c = [0.001, 0.5, 0];
  const q = [[-1, 0, 0], [1, 0, 0], [1, 1, 0], [-1, 1, 0]];
  const tris = [];
  for (let k = 0; k < 4; k++) tris.push([q[k], q[(k + 1) % 4], c]);
  tris.push([[-3, 0, 0], [-2, 0, 0], [-2, 1, 0]], [[-3, 0, 0], [-2, 1, 0], [-3, 1, 0]]);
  return { pos: new Float32Array(tris.flat(2)), n: tris.length };
}

const xs = (shown, d) => [0, 3, 6].map(k => shown.dpos[d * 9 + k]);

test('spec and plain display', () => {
  assert.equal(mirrorSpec({ side: 'left', snap: 1 }), 'left:1.0');
  assert.equal(mirrorSpec(null), null);
  assert.equal(SNAP_DEFAULT, 1.0);
  assert.deepEqual(HAND_JOINS, ['mirrored', 'wrist', 'elbow']);
  // the wrist is the default and has no suffix; Right has no hand join (the same specs as tools/layers/outfit_mirror.spec)
  assert.equal(mirrorSpec({ side: 'left', snap: 1, hand_join: 'wrist' }), 'left:1.0');
  assert.equal(mirrorSpec({ side: 'left', snap: 1, hand_join: 'elbow' }), 'left:1.0:elbow');
  assert.equal(mirrorSpec({ side: 'left', snap: 0.5, hand_join: 'mirrored' }), 'left:0.5:mirrored');
  assert.equal(mirrorSpec({ side: 'right', snap: 1, hand_join: 'elbow' }), 'right:1.0');
  const { pos, n } = strip();
  const plain = plainDisplay(pos, n);
  assert.equal(plain.count, n);
  assert.deepEqual([...plain.dsrc], [0, 1, 2, 3, 4, 5]);
  assert.equal(plain.dpos, pos);
  assert.equal(mirrorPrep(pos, n, null), null);                       // no plane data: the caller shows the plain model
});

test('each shown triangle knows its source; the copy is the reflection, winding flipped', () => {
  const { pos, n } = strip();
  const prep = mirrorPrep(pos, n, INFO);
  for (const side of ['left', 'right']) {
    const shown = buildMirror(prep, side, 0);
    const keep = side === 'left' ? 1 : -1;
    assert.equal(shown.count % 2, 0);
    for (let d = 0; d < shown.count; d += 2) {
      assert.equal(shown.dsrc[d], shown.dsrc[d + 1]);
      assert.ok(xs(shown, d).every(x => keep * x >= -1e-9), `${side}: the original lies on the kept side`);
      const a = [...shown.dpos.subarray(d * 9, d * 9 + 9)];
      const b = [...shown.dpos.subarray(d * 9 + 9, d * 9 + 18)];
      const want = [a.slice(0, 3), a.slice(6, 9), a.slice(3, 6)].flat().map((v, i) => (i % 3 === 0 ? -v : v));
      b.forEach((v, i) => assert.ok(Math.abs(v - want[i]) < 1e-6));
    }
    // right: the far quad is shown, left: it is not; the faces of the half that is not shown are `absent`
    assert.deepEqual([...shown.absent], side === 'left' ? [0, 0, 0, 0, 1, 1] : [0, 1, 0, 0, 0, 0]);   // (face 1 lies wholly on the left)
  }
});

test('centre snap: a corner near the plane on a crossing edge moves onto it; 0 is a plain clip', () => {
  const { pos, n } = strip();
  const prep = mirrorPrep(pos, n, INFO);
  const plain = buildMirror(prep, 'left', 0);
  const snapped = buildMirror(prep, 'left', 1.0);                     // 18 mm: the centre (1 mm off) goes onto the plane
  assert.ok(snapped.count < plain.count, 'fewer, larger triangles');
  const min = shown => {
    let m = Infinity;
    for (let d = 0; d < shown.count; d++) {
      const x = xs(shown, d).map(Math.abs).sort((a, b) => a - b);
      if (x[2] > 1e-9) m = Math.min(m, ...x.filter(v => v > 1e-9));
    }
    return m;
  };
  assert.ok(min(plain) < 0.002, 'the plain clip keeps the 1 mm sliver');
  assert.ok(min(snapped) > 0.5, 'no corner within the band is left off the plane');
});

test('parity with the layer build: the same source faces are shown, for every hand join', () => {
  const run = spawnSync(PYTHON, ['-X', 'utf8', path.join(HERE, 'mirror_reference.py')], { encoding: 'utf8', maxBuffer: 1 << 28 });
  assert.equal(run.status, 0, run.stderr);
  const ref = JSON.parse(run.stdout);
  const pos = new Float32Array(ref.pos);
  const prep = mirrorPrep(pos, ref.n, { ...ref.info, parts: ref.parts });
  assert.ok(prep.rightHand, 'the right hand is found from the part codes');
  assert.equal(ref.cases.length, 2 * 3 * 4);                           // sides x joins x snaps
  for (const c of ref.cases) {
    const label = `${c.side} ${c.hand_join} snap ${c.snap}`;
    const shown = buildMirror(prep, c.side, c.snap, c.hand_join);
    const faces = [];
    for (let i = 0; i < ref.n; i++) if (!shown.absent[i]) faces.push(i);
    assert.deepEqual(faces, c.faces, label);
    let area = 0;
    for (let d = 0; d < shown.count; d += 2) {
      const p = shown.dpos.subarray(d * 9, d * 9 + 9);
      const u = [p[3] - p[0], p[4] - p[1], p[5] - p[2]];
      const v = [p[6] - p[0], p[7] - p[1], p[8] - p[2]];
      area += Math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]) / 2;
    }
    assert.ok(Math.abs(area - c.area) < 0.01 * c.area, `${label}: area ${area} vs ${c.area}`);
    // the hands: with Left + Wrist / Elbow the right side's pieces are drawn whole in their own place (the other half) and reflected, the left
    // side's are not shown, so painting either one paints the right side's faces. With Mirrored / Right nothing is taken.
    assert.equal(c.taken, c.side === 'left' && c.hand_join !== 'mirrored', label);
    assert.ok(c.taken_r.every(f => !shown.absent[f]) && c.gone_l.every(f => shown.absent[f]), `${label}: the taken pieces are shown, the replaced ones not`);
    if (c.side === 'right') assert.ok(c.hand_r.every(f => !shown.absent[f]) && c.hand_l.every(f => shown.absent[f]), `${label}: Right keeps its own hand`);
    if (c.side === 'left' && c.hand_join === 'mirrored') {
      assert.ok(c.hand_l.every(f => !shown.absent[f]) && c.hand_r.every(f => shown.absent[f]), `${label}: the left hand is kept`);
    }
    if (c.side === 'left' && c.hand_join === 'wrist') {
      assert.ok(c.forearm_l.every(f => !shown.absent[f]) && c.forearm_r.every(f => shown.absent[f]), `${label}: the wrist join leaves the forearms`);
    }
    const taken = new Set(c.taken_r);
    let drawn = 0;
    for (let d = 0; d < shown.count; d += 2) {
      if (!taken.has(shown.dsrc[d])) continue;
      drawn++;
      assert.equal(shown.dsrc[d + 1], shown.dsrc[d]);
      const p = shown.dpos.subarray(d * 9, d * 9 + 9);
      const q = shown.dpos.subarray(d * 9 + 9, d * 9 + 18);
      assert.ok([0, 3, 6].every(k => p[k] < 0) && [0, 3, 6].every(k => q[k] > 0), 'the right side in its place, its copy on the left');
      for (let k = 0; k < 9; k++) assert.ok(Math.abs(p[k] - pos[shown.dsrc[d] * 9 + k]) < 1e-6, 'the face as it is in the file');
    }
    assert.equal(drawn, c.taken_r.length, `${label}: every taken face is drawn once (whole) and once reflected`);
  }
});
