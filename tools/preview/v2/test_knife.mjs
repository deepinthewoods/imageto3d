/** The Knife's browser helpers (tools/preview/web/knife.js, user 2026-12-04): decoding the server's effective mesh, the point under the
 * mouse, the cut plane, and the PREVIEW line. The committed cut is always the server's (tools/tripo_pipeline/mesh_cuts.py); the last test
 * checks that the preview draws the same line: its points are the vertices the real cut makes.
 *
 *     node --test tools/preview/v2/test_knife.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { cutEdgePositions, cutPlane, decodeCutMesh, EDGE_END, endRef, expandMirrorInfo, nearestCorner, plainCutMesh, previewPath, rayHit, snapHit } from '../web/knife.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PYTHON = process.env.PYTHON || 'python';

/** A flat nx x ny grid of unit squares in z = 0 (two triangles each), like tools/tripo_pipeline/test_mesh_cuts.py grid(). */
function grid(nx = 4, ny = 4) {
  const tris = [];
  for (let j = 0; j < ny; j++) {
    for (let i = 0; i < nx; i++) {
      const a = [i, j, 0], b = [i + 1, j, 0], c = [i + 1, j + 1, 0], d = [i, j + 1, 0];
      tris.push([a, b, c], [a, c, d]);
    }
  }
  return { pos: new Float32Array(tris.flat(2)), n: tris.length };
}

/** Welded vertex ids per corner (what facepaint.js adjacency() gives). */
function weld(pos, n) {
  const ids = new Map();
  const out = new Int32Array(n * 3);
  for (let c = 0; c < n * 3; c++) {
    const key = `${pos[c * 3]},${pos[c * 3 + 1]},${pos[c * 3 + 2]}`;
    if (!ids.has(key)) ids.set(key, ids.size);
    out[c] = ids.get(key);
  }
  return out;
}

const b64 = typed => Buffer.from(typed.buffer, typed.byteOffset, typed.byteLength).toString('base64');

test('decode and plain mesh', () => {
  const data = { faces: 3, source_faces: 2, mesh_sha256: 'abc', parent: b64(new Int32Array([0, 1, 0])), origin: b64(new Int32Array([0, 1, 0])),
    edge_flags: b64(new Uint8Array([1, 0, 4])), positions: b64(new Float32Array(27).fill(0.5)) };
  const ops = [{ a: {}, b: {}, normal: [0, 1, 0] }];
  const mesh = decodeCutMesh(data, ops);
  assert.deepEqual([mesh.n, mesh.n0, mesh.sha, mesh.ops.length], [3, 2, 'abc', 1]);
  assert.deepEqual([...mesh.parent], [0, 1, 0]);
  assert.deepEqual([...mesh.flags], [1, 0, 4]);
  assert.equal(mesh.pos.length, 27);
  assert.notEqual(mesh.ops, ops);
  assert.throws(() => decodeCutMesh({ ...data, faces: 4 }, ops), /incomplete/);
  const plain = plainCutMesh(new Float32Array(18), 2);
  assert.deepEqual([plain.n, plain.n0, [...plain.parent], plain.ops.length], [2, 2, [0, 1], 0]);
});

test('mirror parts follow the parent face', () => {
  const info = { normal: [1, 0, 0], parts: btoa(String.fromCharCode(1, 0, 3)) };
  const out = expandMirrorInfo(info, new Int32Array([0, 1, 2, 2, 0]));
  assert.deepEqual([...atob(out.parts)].map(c => c.charCodeAt(0)), [1, 0, 3, 3, 1]);
  assert.equal(expandMirrorInfo({ parts: null }, new Int32Array(2)).parts, null);
  assert.equal(out.normal, info.normal);
});

test('ray hit: nearest face, barycentric point, skipped faces', () => {
  const { pos, n } = grid(2, 2);
  const hit = rayHit(pos, n, [0.75, 0.25, 5], [0, 0, -1]);
  assert.equal(hit.face, 0);                                  // square 0, the triangle (a, b, c) under x > y
  assert.ok(Math.abs(hit.t - 5) < 1e-9);
  const p = [0, 1, 2].map(c => hit.bary[0] * pos[c] + hit.bary[1] * pos[3 + c] + hit.bary[2] * pos[6 + c]);
  assert.ok(Math.hypot(p[0] - 0.75, p[1] - 0.25, p[2]) < 1e-9);
  assert.deepEqual(hit.point, [0.75, 0.25, 0]);
  assert.equal(rayHit(pos, n, [0.75, 0.25, 5], [0, 0, -1], i => i === 0), null);       // the only face under the ray is hidden
  assert.equal(rayHit(pos, n, [5, 5, 5], [0, 0, -1]), null);
  assert.equal(rayHit(pos, n, [0.75, 0.25, 5], [0, 0, 1]), null);                      // behind the eye
});

test('cut plane: holds both points and the eye (perspective) or the view direction (ortho)', () => {
  const a = [0, 0, 0], b = [1, 0, 0], eye = [0.5, 0, 5];
  const n = cutPlane(a, b, eye, [0, 0, -1], false);
  const dot = (u, v) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
  assert.ok(Math.abs(Math.hypot(...n) - 1) < 1e-12);
  assert.ok(Math.abs(dot(n, a) - dot(n, b)) < 1e-12 && Math.abs(dot(n, a) - dot(n, eye)) < 1e-12);
  const o = cutPlane(a, b, null, [0, 0, -1], true);
  assert.ok(Math.abs(Math.abs(o[1]) - 1) < 1e-12);
  assert.equal(cutPlane(a, a, eye, [0, 0, -1], false), null);
  assert.equal(cutPlane(a, [0, 0, 0], null, [0, 0, -1], true), null);
});

const down = (pos, n, x, y) => rayHit(pos, n, [x, y, 5], [0, 0, -1]);
const points = line => { const out = []; for (let q = 0; q < line.length; q += 3) out.push([line[q], line[q + 1], line[q + 2]]); return out; };

test('end points snap to the nearest vertex, or with Ctrl to the nearest edge', () => {
  const { pos, n } = grid(2, 2);
  const hit = down(pos, n, 0.75, 0.2);                      // face 0 = (0,0) (1,0) (1,1); nearest corner (1,0), nearest edge the bottom one
  const v = snapHit(pos, hit);
  assert.deepEqual([v.kind, v.face, v.corner, v.point], ['vertex', 0, 1, [1, 0, 0]]);
  assert.deepEqual(endRef(v), { face: 0, corner: 1 });
  const e = snapHit(pos, hit, true);
  assert.deepEqual([e.kind, e.face, e.edge], ['edge', 0, 0]);
  assert.ok(Math.abs(e.t - 0.75) < 1e-9 && Math.hypot(e.point[0] - 0.75, e.point[1], e.point[2]) < 1e-9);
  assert.deepEqual(endRef(e), { face: 0, edge: 0, t: e.t });
  // near the end of the edge: that vertex (the same tolerance as the server's END_TOL)
  assert.equal(EDGE_END, 0.03);
  const near = snapHit(pos, down(pos, n, 0.98, 0.01), true);
  assert.deepEqual([near.kind, near.corner], ['vertex', 1]);
  const start = snapHit(pos, down(pos, n, 0.02, 0.01), true);
  assert.deepEqual([start.kind, start.corner], ['vertex', 0]);
  // the nearest edge can be the diagonal, the point is the projection onto it
  const diag = snapHit(pos, down(pos, n, 0.5, 0.45), true);
  assert.deepEqual([diag.kind, diag.edge], ['edge', 2]);     // corner 2 (1,1) -> corner 0 (0,0)
  assert.ok(Math.abs(diag.point[0] - diag.point[1]) < 1e-9);
  // after a cut: the vertex an end point became
  const c = nearestCorner(pos, n, [1.02, 0.97, 0]);
  assert.deepEqual([c.kind, c.point], ['vertex', [1, 1, 0]]);
  assert.equal(nearestCorner(pos, n, [1.02, 0.97, 0], i => true), null);
});

test('preview: vertex to vertex across faces, edge points, along existing edges, not across a gap', () => {
  const { pos, n } = grid();
  const verts = weld(pos, n);
  const vertexAt = (x, y) => nearestCorner(pos, n, [x, y, 0]);
  // (0,1) -> (4,2): through the four squares of row 1; every point on the straight line, in order, starting and ending on the vertices
  const a = vertexAt(0, 1), b = vertexAt(4, 2);
  const line = points(previewPath(pos, n, verts, a, b, [-1 / Math.hypot(1, 4), 4 / Math.hypot(1, 4), 0]));
  assert.deepEqual([line[0], line.at(-1)], [[0, 1, 0], [4, 2, 0]]);
  assert.equal(line.length, 2 + 5);                         // + the crossings of x = 1, 2, 3 and of two diagonals
  let last = -1;
  for (const p of line) {
    assert.ok(Math.abs(p[1] - (1 + p[0] / 4)) < 1e-6);
    assert.ok(p[0] > last);
    last = p[0];
  }
  // an edge point (Ctrl) as the start: the line starts exactly there
  const e = snapHit(pos, down(pos, n, 0.02, 0.6), true);
  assert.equal(e.kind, 'edge');
  const d = [4 - e.point[0], 2 - e.point[1]];
  const fromEdge = points(previewPath(pos, n, verts, e, b, [-d[1] / Math.hypot(...d), d[0] / Math.hypot(...d), 0]));
  assert.ok(Math.hypot(fromEdge[0][0] - e.point[0], fromEdge[0][1] - e.point[1]) < 1e-9);
  assert.deepEqual(fromEdge.at(-1), [4, 2, 0]);
  // along the squares' own diagonals: the path only follows existing edges, nothing would be cut (the server refuses it): no preview
  assert.equal(previewPath(pos, n, verts, vertexAt(0, 0), vertexAt(3, 3), [Math.SQRT1_2, -Math.SQRT1_2, 0]), null);
  // ... but partly along edges and partly across faces is a path: (0,0) -> (1,1) along the diagonal, then across to (3,2)? not in one plane; (0,0) -> (2,1) crosses square 0 and 1
  const mixed = points(previewPath(pos, n, verts, vertexAt(0, 0), vertexAt(2, 1), [-1 / Math.hypot(1, 2), 2 / Math.hypot(1, 2), 0]));
  assert.deepEqual([mixed[0], mixed.at(-1)], [[0, 0, 0], [2, 1, 0]]);
  assert.ok(mixed.length >= 3);
  // the same vertex twice, and two separate patches: no path
  assert.equal(previewPath(pos, n, verts, a, vertexAt(0, 1), [0, 1, 0]), null);
  const two = new Float32Array([...grid(2, 2).pos, ...grid(2, 2).pos.map((x, i) => (i % 3 === 0 ? x + 5 : x))]);
  const m = two.length / 9;
  assert.equal(previewPath(two, m, weld(two, m), nearestCorner(two, m, [0, 1, 0]), nearestCorner(two, m, [7, 1, 0]), [0, 1, 0]), null);
});

test('cut edges from the flags', () => {
  const { pos, n } = grid(1, 1);
  const lines = cutEdgePositions(pos, n, new Uint8Array([0b101, 0]));
  assert.equal(lines.length, 12);                            // edges 0 and 2 of face 0
  assert.deepEqual([...lines.slice(0, 6)], [0, 0, 0, 1, 0, 0]);
  assert.equal(cutEdgePositions(pos, n, new Uint8Array([0b101, 0]), i => i === 0).length, 0);
  assert.equal(cutEdgePositions(pos, n, null).length, 0);
});

test('the preview line runs through the vertices the server cut makes', () => {
  const { pos, n } = grid();
  const verts = weld(pos, n);
  const run = (a, b, normal) => {
    const len = Math.hypot(...normal);
    const line = points(previewPath(pos, n, verts, a, b, normal.map(x => x / len)));
    const op = { a: endRef(a), b: endRef(b), normal };
    const code = `
import json, sys
import numpy as np
sys.path.insert(0, r'${path.resolve(HERE, '..', '..', 'tripo_pipeline')}')
import mesh_cuts
tri = np.array(json.loads(sys.argv[1]), float).reshape(-1, 3, 3)
base = mesh_cuts.CutMesh(tri)
mesh = mesh_cuts.apply(tri, mesh_cuts.clean_ops([json.loads(sys.argv[2])]))
print(json.dumps({'new': mesh.V[len(base.V):].tolist(), 'old': base.V.tolist()}))
`;
    const res = spawnSync(PYTHON, ['-X', 'utf8', '-c', code, JSON.stringify([...pos]), JSON.stringify(op)], { encoding: 'utf8' });
    assert.equal(res.status, 0, res.stderr);
    const { new: made, old } = JSON.parse(res.stdout.trim().split('\n').pop());
    const same = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]) < 1e-5;
    // every vertex the server made is a point of the preview, and every preview point is such a vertex or a vertex the mesh already had
    for (const v of made) assert.ok(line.some(p => same(p, v)), `server vertex ${v} is not on the preview`);
    for (const p of line) assert.ok(made.some(v => same(p, v)) || old.some(v => same(p, v)), `preview point ${p} is no vertex of the cut mesh`);
    assert.equal(line.filter(p => !old.some(v => same(p, v))).length, made.length);
    return { line, made };
  };
  // vertex to vertex: the new vertices are the crossings only
  const a = nearestCorner(pos, n, [0, 1, 0]), b = nearestCorner(pos, n, [4, 2, 0]);
  assert.equal(run(a, b, [-1, 4, 0]).made.length, 5);
  // an edge point (Ctrl) to a vertex: the edge point becomes a vertex too
  const e = snapHit(pos, rayHit(pos, n, [0.02, 0.6, 5], [0, 0, -1]), true);
  const made = run(e, b, [-(2 - e.point[1]), 4 - e.point[0], 0]).made;
  assert.ok(made.some(v => Math.hypot(v[0] - e.point[0], v[1] - e.point[1]) < 1e-6));
});
