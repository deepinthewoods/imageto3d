// The Knife of the 3D painter (user request 2026-12-04): helpers that need no three.js, shared by facepaint.js and model3d.js.
//
// A cut adds edges across faces so that a colour border can follow the line the user wants. The LOD file is never rewritten: the cut
// operations are saved with the label edits (`cuts` of <module>/reduced/label_edits/lod_<lv>.json) and ONE implementation, on the server
// (tools/tripo_pipeline/mesh_cuts.py, POST /api/v2/cut_mesh), makes the EFFECTIVE mesh from the GLB's triangles and the ops. This file
// only (1) decodes that mesh, (2) finds the point under the mouse, SNAPS it to a vertex (or, with Ctrl, to a point on an edge: an end point is
// never inside a triangle, user change 2026-12-04) and makes the cut plane, and (3) computes the PREVIEW line: the committed
// result always comes from the server, so a difference in the preview (it does not snap to nearby vertices) can never reach saved data.
//
// Effective mesh: face i < n0 is the GLB's face i (or its first piece), faces >= n0 are the other pieces; `parent[i]` = the GLB face,
// `origin[i]` = the face it was split from by the op that made it, `flags[i]` bit k = edge k -> k+1 was made by a cut.

function bytes(b64) {
  const raw = atob(b64 || '');
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/** The server's answer of POST /api/v2/cut_mesh as typed arrays: {n, n0, pos (n x 9), parent, origin, flags, sha, ops}. */
export function decodeCutMesh(data, ops) {
  const n = data.faces;
  const parent = new Int32Array(bytes(data.parent).buffer);
  const origin = new Int32Array(bytes(data.origin).buffer);
  const flags = bytes(data.edge_flags);
  const pos = new Float32Array(bytes(data.positions).buffer);
  if (parent.length !== n || origin.length !== n || flags.length !== n || pos.length !== n * 9) throw new Error('the cut mesh is incomplete');
  return { n, n0: data.source_faces, pos, parent, origin, flags, sha: data.mesh_sha256, ops: ops.slice() };
}

/** The mesh without cuts, in the same shape (`pos` = n faces x 3 corners x xyz). */
export function plainCutMesh(pos, n) {
  const identity = new Int32Array(n);
  for (let i = 0; i < n; i++) identity[i] = i;
  return { n, n0: n, pos, parent: identity, origin: identity, flags: new Uint8Array(n), sha: null, ops: [] };
}

/** mirror_info for the effective mesh: its per-face `parts` (base64, one byte per GLB face) expanded by `parent`. */
export function expandMirrorInfo(info, parent) {
  if (!info || !info.parts || !parent) return info;
  const raw = atob(info.parts);
  let out = '';
  for (let i = 0; i < parent.length; i++) out += raw[parent[i]] ?? '\0';
  return { ...info, parts: btoa(out) };
}

/**
 * The nearest face a ray hits (both sides): {face, t, point: [x, y, z], bary: [u, v, w]} or null. `skip(i)` leaves faces out (hidden ones).
 */
export function rayHit(pos, n, origin, dir, skip = null) {
  const [ox, oy, oz] = origin;
  const [dx, dy, dz] = dir;
  let best = null;
  for (let i = 0; i < n; i++) {
    if (skip && skip(i)) continue;
    const b = i * 9;
    const ax = pos[b], ay = pos[b + 1], az = pos[b + 2];
    const e1x = pos[b + 3] - ax, e1y = pos[b + 4] - ay, e1z = pos[b + 5] - az;
    const e2x = pos[b + 6] - ax, e2y = pos[b + 7] - ay, e2z = pos[b + 8] - az;
    const px = dy * e2z - dz * e2y, py = dz * e2x - dx * e2z, pz = dx * e2y - dy * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < 1e-20) continue;
    const inv = 1 / det;
    const tx = ox - ax, ty = oy - ay, tz = oz - az;
    const u = (tx * px + ty * py + tz * pz) * inv;
    if (u < 0 || u > 1) continue;
    const qx = ty * e1z - tz * e1y, qy = tz * e1x - tx * e1z, qz = tx * e1y - ty * e1x;
    const v = (dx * qx + dy * qy + dz * qz) * inv;
    if (v < 0 || u + v > 1) continue;
    const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
    if (t <= 0 || (best && t >= best.t)) continue;
    best = { face: i, t, bary: [1 - u - v, u, v] };
  }
  if (!best) return null;
  best.point = [ox + dx * best.t, oy + dy * best.t, oz + dz * best.t];
  return best;
}

/**
 * The normal of the cut plane through the surface points `a` and `b` as the user sees them: the plane that also holds the eye
 * (perspective) or the view direction (orthographic), i.e. the straight screen line projected onto the surface. Null when a and b
 * are (nearly) the same point or in line with the eye.
 */
export function cutPlane(a, b, eye, viewDir, ortho) {
  const u = ortho ? [b[0] - a[0], b[1] - a[1], b[2] - a[2]] : [a[0] - eye[0], a[1] - eye[1], a[2] - eye[2]];
  const v = ortho ? viewDir : [b[0] - eye[0], b[1] - eye[1], b[2] - eye[2]];
  const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
  const len = Math.hypot(n[0], n[1], n[2]);
  const scale = Math.hypot(u[0], u[1], u[2]) * Math.hypot(v[0], v[1], v[2]);
  if (!(len > 1e-9 * Math.max(scale, 1e-30))) return null;
  return [n[0] / len, n[1] / len, n[2] / len];
}

export const EDGE_END = 0.03;        // mesh_cuts.END_TOL: a point this close (x the edge's length) to an end of its edge is that vertex

/**
 * The END POINT of a cut for a surface hit (rayHit): never inside a triangle (user change 2026-12-04). Default: the nearest VERTEX of the
 * face under the mouse, {face, kind: 'vertex', corner, point}. `onEdge` (Ctrl held): the nearest point on the nearest EDGE of that face
 * (the hit's projection onto the edge, clamped), {face, kind: 'edge', edge, t, point} with edge k = corner k -> k+1; within EDGE_END of an
 * end of the edge it is that vertex.
 */
export function snapHit(pos, hit, onEdge = false) {
  const base = hit.face * 9;
  const corner = k => [pos[base + k * 3], pos[base + k * 3 + 1], pos[base + k * 3 + 2]];
  const dist = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
  const vertex = k => ({ face: hit.face, kind: 'vertex', corner: k, point: corner(k) });
  if (!onEdge) {
    let best = 0;
    for (let k = 1; k < 3; k++) if (dist(corner(k), hit.point) < dist(corner(best), hit.point)) best = k;
    return vertex(best);
  }
  let found = null;
  for (let k = 0; k < 3; k++) {
    const a = corner(k);
    const b = corner((k + 1) % 3);
    const d = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
    const len2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
    if (!(len2 > 0)) continue;
    const t = Math.min(1, Math.max(0, ((hit.point[0] - a[0]) * d[0] + (hit.point[1] - a[1]) * d[1] + (hit.point[2] - a[2]) * d[2]) / len2));
    const point = [a[0] + t * d[0], a[1] + t * d[1], a[2] + t * d[2]];
    const away = dist(point, hit.point);
    if (!found || away < found.away) found = { away, k, t, point };
  }
  if (!found) return vertex(0);
  if (found.t <= EDGE_END) return vertex(found.k);
  if (found.t >= 1 - EDGE_END) return vertex((found.k + 1) % 3);
  return { face: hit.face, kind: 'edge', edge: found.k, t: found.t, point: found.point };
}

/** The end point as the op stores it (mesh_cuts.py): {face, corner} or {face, edge, t}. */
export const endRef = end => (end.kind === 'edge' ? { face: end.face, edge: end.edge, t: end.t } : { face: end.face, corner: end.corner });

/** The mesh vertex nearest to `point` as an end point {face, kind: 'vertex', corner, point} (after a cut: the vertex its end point became). */
export function nearestCorner(pos, n, point, skip = null) {
  let best = null;
  let low = Infinity;
  for (let i = 0; i < n; i++) {
    if (skip && skip(i)) continue;
    for (let k = 0; k < 3; k++) {
      const o = i * 9 + k * 3;
      const d = (pos[o] - point[0]) ** 2 + (pos[o + 1] - point[1]) ** 2 + (pos[o + 2] - point[2]) ** 2;
      if (d < low) { low = d; best = { face: i, kind: 'vertex', corner: k, point: [pos[o], pos[o + 1], pos[o + 2]] }; }
    }
  }
  return best;
}

/**
 * PREVIEW of a cut: the polyline from end point `a` to end point `b` (snapHit: a vertex or a point on an edge) along the plane with
 * `normal`, over the faces between them, as a flat array of points (x, y, z ...), or null when the two are not connected along the plane.
 * `faceVerts` = welded vertex id of every corner (3 per face). The same graph as the server's (mesh_cuts.py): vertices on the plane and
 * edge crossings, one arc per crossed face and per edge that lies in the plane, the shortest chain. No snapping to nearby vertices here.
 * Null also when the chain only follows existing edges (nothing would be cut).
 */
export function previewPath(pos, n, faceVerts, a, b, normal) {
  const [nx, ny, nz] = normal;
  const d = (nx * (a.point[0] + b.point[0]) + ny * (a.point[1] + b.point[1]) + nz * (a.point[2] + b.point[2])) / 2;
  let lo = [Infinity, Infinity, Infinity];
  let hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < n * 3; i++) for (let c = 0; c < 3; c++) { const x = pos[i * 3 + c]; if (x < lo[c]) lo[c] = x; if (x > hi[c]) hi[c] = x; }
  const eps = Math.max(Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) * 1e-7, 1e-12);
  const nodes = new Map();              // 'v<id>' | 'e<lo>/<hi>' -> {p, links: [[other key, length]]}
  const edgeKey = (va, vb) => (va < vb ? `e${va}/${vb}` : `e${vb}/${va}`);
  const forced = new Set();             // welded vertices that ARE on the plane: the vertex end points
  const ends = [a, b].map(end => {
    const va = faceVerts[end.face * 3 + (end.kind === 'edge' ? end.edge : end.corner)];
    if (end.kind !== 'edge') { forced.add(va); return `v${va}`; }
    const key = edgeKey(va, faceVerts[end.face * 3 + (end.edge + 1) % 3]);
    nodes.set(key, { p: end.point.slice(), links: [] });          // the edge end point is its edge's crossing
    return key;
  });
  if (ends[0] === ends[1]) return null;
  const node = (key, make) => {
    let it = nodes.get(key);
    if (!it) { it = { p: make(), links: [] }; nodes.set(key, it); }
    return it;
  };
  const link = (ka, kb, cuts) => {
    if (ka === kb) return;
    const na = nodes.get(ka);
    const nb = nodes.get(kb);
    const len = Math.hypot(na.p[0] - nb.p[0], na.p[1] - nb.p[1], na.p[2] - nb.p[2]);
    na.links.push([kb, len, cuts]);
    nb.links.push([ka, len, cuts]);
  };
  const s = [0, 0, 0];
  const sg = [0, 0, 0];
  for (let i = 0; i < n; i++) {
    const base = i * 9;
    let plus = 0, minus = 0, zero = 0;
    for (let k = 0; k < 3; k++) {
      s[k] = nx * pos[base + k * 3] + ny * pos[base + k * 3 + 1] + nz * pos[base + k * 3 + 2] - d;
      sg[k] = forced.has(faceVerts[i * 3 + k]) || Math.abs(s[k]) <= eps ? 0 : (s[k] > 0 ? 1 : -1);
      if (sg[k] > 0) plus++; else if (sg[k] < 0) minus++; else zero++;
    }
    if (zero < 2 && !(plus && minus)) continue;
    const at = k => [pos[base + k * 3], pos[base + k * 3 + 1], pos[base + k * 3 + 2]];
    const vkey = k => { const key = `v${faceVerts[i * 3 + k]}`; node(key, () => at(k)); return key; };
    if (plus && minus) {                // the face is crossed: its segment between a vertex on the plane / edge crossings
      const mine = [];
      for (let k = 0; k < 3; k++) if (sg[k] === 0) mine.push(vkey(k));
      for (let k = 0; k < 3; k++) {
        const j = (k + 1) % 3;
        if (sg[k] * sg[j] !== -1) continue;
        const key = edgeKey(faceVerts[i * 3 + k], faceVerts[i * 3 + j]);
        node(key, () => { const t = s[k] / (s[k] - s[j]); const p = at(k); const q = at(j); return [p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), p[2] + t * (q[2] - p[2])]; });
        mine.push(key);
      }
      if (mine.length === 2) link(mine[0], mine[1], true);
    } else {                            // an edge (or the whole face) lies in the plane: the path may run along it
      for (let k = 0; k < 3; k++) if (sg[k] === 0 && sg[(k + 1) % 3] === 0) link(vkey(k), vkey((k + 1) % 3), false);
    }
  }
  if (!nodes.has(ends[0]) || !nodes.has(ends[1])) return null;
  const best = new Map([[ends[0], 0]]);
  const prev = new Map();
  const done = new Set();
  for (;;) {
    let at = null;
    let low = Infinity;
    for (const [key, value] of best) if (!done.has(key) && value < low) { low = value; at = key; }
    if (at === null) return null;
    if (at === ends[1]) break;
    done.add(at);
    for (const [other, len, cuts] of nodes.get(at).links) {
      if (!done.has(other) && low + len < (best.get(other) ?? Infinity)) { best.set(other, low + len); prev.set(other, [at, cuts]); }
    }
  }
  const chain = [];
  let cutsAny = false;                  // a path that only follows existing edges cuts nothing (the server refuses it): no preview
  for (let key = ends[1]; key !== undefined; key = prev.get(key)?.[0]) {
    chain.push(nodes.get(key).p);
    if (prev.get(key)?.[1]) cutsAny = true;
  }
  if (!cutsAny) return null;
  chain.reverse();
  return chain.flat();
}

/** Line segments (x, y, z pairs) of the edges that cuts made, of the faces `skip` does not leave out. */
export function cutEdgePositions(pos, n, flags, skip = null) {
  const out = [];
  if (!flags) return new Float32Array(0);
  for (let i = 0; i < n; i++) {
    if (!flags[i] || (skip && skip(i))) continue;
    for (let k = 0; k < 3; k++) {
      if (!(flags[i] & (1 << k))) continue;
      const a = i * 9 + k * 3;
      const b = i * 9 + ((k + 1) % 3) * 3;
      out.push(pos[a], pos[a + 1], pos[a + 2], pos[b], pos[b + 1], pos[b + 2]);
    }
  }
  return new Float32Array(out);
}
