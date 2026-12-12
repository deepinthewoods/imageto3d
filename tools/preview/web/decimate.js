/** Decimate for limb pieces (armour gloves / boots, outfit shoes), like Blender's Decimate > Collapse: pure, no three.js, no DOM. The Aligned
 * modal previews it live and the bake runs THE SAME code in node on the same file with the same options, so both give the identical mesh
 * (everything here is deterministic: plain double arithmetic, + - * / and Math.sqrt only, stable orders, ties broken by vertex index).
 *
 * Shapes
 *   prims   what glb_lite.parseGlb gives (glb.prims): one flat, non-indexed primitive per material 'role:prov', with morph target deltas.
 *   mesh    the welded form the decimation works on:
 *             { positions: Float32Array(3 nV), morphs: [Float32Array(3 nV)] (the deltas, one per target), faces: Uint32Array(3 nF),
 *               faceMaterial: Int32Array(nF), materials: [{ name: 'role:prov', ... }] }
 *   ring    { points: [[x, y, z], ...], closed: true | false, centre?: [x, y, z] }: the game body's ring at the slot's joint, in the GLB's
 *           own space (glTF Y-up, metres). closed = a loop (segments between neighbours and last -> first); false / a bare array of points =
 *           loose points. ringFromBareCap(barePrims) makes them from the race's bare layer.
 *
 * API
 *   weld(prims) -> mesh                 corners with exactly the same position AND the same deltas become one vertex (across primitives);
 *                                       vertices and faces in first-seen order.
 *   unweld(mesh) -> prims               back to one primitive per material (the materials' order kept, a material without faces dropped),
 *                                       flat normals recomputed in float32 as shell_slots.glb_bytes does, for the base and per target
 *                                       (normal delta = normal(base + delta) - base normal).
 *   decimate(mesh, opts) -> { mesh, stats, vertexMap, faceMap }
 *                                       vertexMap[new vertex] = old vertex, faceMap[new face] = old face (both keep the input order).
 *   decimateGlb(glb, opts) -> { glb, stats }
 *                                       weld + decimate + unweld of a parsed layer GLB; with no collapse done the SAME glb object comes
 *                                       back (so ratio 1 writes the file byte for byte).
 *   ringFromBareCap(barePrims) -> [ring]   see there.           bareSlotFor(slotKey) -> the bare slot whose cap is that piece's ring.
 *
 * opts
 *   ratio        MIN_RATIO (0.2)..1 (anything smaller counts as MIN_RATIO: below it a piece loses its shape), Blender's Collapse ratio applied to the ELIGIBLE faces: collapses stop when the next one would leave fewer than
 *                round(ratio x eligible faces) of them (1 = unchanged). A collapse removes two faces, so the result is the target or one more
 *                (or more when the locks and the validity rules leave nothing to collapse: stats.eligibleAfter says).
 *   maxDistance  metres, default Infinity; with rings: a vertex is eligible only within this distance of the nearest ring segment / point.
 *   rings        [ring] (alias ringPoints). Without rings maxDistance is ignored and nothing is ring-locked.
 *   skinOnly     a vertex is eligible only if ALL its faces have the role 'skin' (role = material name before ':'), or if it lies on the
 *                border between skin and another material: such a vertex only collapses ALONG that border onto a neighbouring border vertex
 *                (the rule of every border vertex), which takes one skin face and one face of the other side with it and reshapes the
 *                other side's faces at the border. A vertex with no skin face is never removed, so the other roles' interiors stay exactly
 *                as they were (user decision 2026-12-11). The app's default: false for armour gloves / boots, true for outfit shoes.
 *   An ELIGIBLE FACE has at least one vertex that is eligible and not locked; a face with no such vertex is never touched (not even
 *   renumbered: its three positions and its material come out as they went in).
 *
 * Rules (decisions, 2026-12-11)
 *   Half-edge collapse u -> v onto an EXISTING vertex: u goes, v keeps its own position and its own morph deltas, so every morph target of
 *   every surviving vertex is exact and no new position is ever made.
 *   Always locked (never removed, never moved; they can still be the v a neighbour collapses onto):
 *     - a vertex within RING_LOCK (0.5 mm) of a ring point;
 *     - a vertex on an open boundary edge, on an edge with more than two faces, or whose faces are not one closed fan (non-manifold);
 *     - every vertex of a face whose prov is in LOCKED_PROVS: cap, seamband, endcap, lip, plug, backing (the builder's own stitching: the
 *       simplest safe choice, those faces are few);
 *     - a vertex where three or more materials meet, or with any number of material-border edges other than 0 or 2 (a corner / pinch).
 *   Material borders ('role:prov', so every role border and also e.g. tripo | mirror): a vertex with exactly two border edges may only
 *     collapse ALONG the border onto one of its two border neighbours, and not when that would cut the tip off a one-triangle wedge
 *     (rejected 'border'); the last face of a material is never removed (rejected 'material').
 *   Cost of u -> v = E0 + MORPH_WEIGHT x max over targets Ek + EDGE_WEIGHT x |u v|^4, where E0 = v' (Qu + Qv) v is the quadric error at the
 *     base positions (area-weighted face planes, plus for every material-border edge the planes through it square to its two faces, weight
 *     BORDER_WEIGHT x length^2, so an outline keeps its shape) and Ek the same error with target k applied at weight 1 (its own quadrics),
 *     so parts that move differently along a slider are not merged. Quadrics add up on the survivor. The |u v|^4 term only orders flat areas
 *     (short edges first).
 *   A collapse is valid when
 *     - the edge has exactly two faces and u and v share exactly their two opposite vertices (link condition: stays 2-manifold);
 *     - it makes no duplicate face;
 *     - no remaining face of u turns by more than 60 degrees (cos < COS_FLIP) from what it is now NOR from what it was in the input (so
 *       a face moved several times never ends more than 60 degrees from its own start), and none gets a corner under 3 degrees that is
 *       also sharper than its sharpest corner before; all at the base positions AND with each target at weight 1 and at weight 2 (the
 *       Boot tops slider's range).
 *   stats.rejected counts rejection EVENTS by reason (a pair can be tried again after its neighbourhood changed).
 */

import { provOf, roleOf } from './glb_lite.js';

export const LOCKED_PROVS = ['cap', 'seamband', 'endcap', 'lip', 'plug', 'backing'];
export const MIN_RATIO = 0.2;                    // the slider's lower end: a smaller opts.ratio is taken as this (user decision 2026-12-11)
export const RING_LOCK = 0.0005;                 // metres: a vertex this close to a ring point is on the ring
export const COS_FLIP = 0.5;                     // cos 60 degrees: the most a face may turn in one collapse
export const COS_SLIVER = 0.9986295347545738;    // cos 3 degrees (a literal: Math.cos may differ in the last bit between engines)
export const MORPH_WEIGHT = 1.0;
export const BORDER_WEIGHT = 10.0;
export const EDGE_WEIGHT = 1e-3;
export const MORPH_CHECK_WEIGHTS = [1, 2];       // the morph weights the flip / sliver test runs at, besides the base
const REASONS = ['link', 'border', 'material', 'duplicate', 'flip', 'degenerate'];

// ------------------------------------------------------------------------------------------------ weld / unweld

const BITS = new Int32Array(1), BITS_F = new Float32Array(BITS.buffer);
const bitsOf = x => { BITS_F[0] = x === 0 ? 0 : x; return BITS[0]; };          // -0 and 0 are the same place

export function weld(prims) {
  const nT = prims.length ? prims[0].targets.length : 0;
  let corners = 0;
  for (const p of prims) {
    if (p.targets.length !== nT) throw new Error('decimate.weld: the primitives have different morph targets');
    corners += p.position.length / 3;
  }
  const faces = new Uint32Array(corners), faceMaterial = new Int32Array(corners / 3);
  const pos = [], del = Array.from({ length: nT }, () => []);
  const seen = new Map();
  let c = 0, f = 0;
  prims.forEach((p, m) => {
    const P = p.position, n = P.length / 3;
    for (let i = 0; i < n; i++) {
      const o = 3 * i;
      let key = bitsOf(P[o]) + ',' + bitsOf(P[o + 1]) + ',' + bitsOf(P[o + 2]);
      for (let t = 0; t < nT; t++) {
        const D = p.targets[t].position;
        key += ',' + bitsOf(D[o]) + ',' + bitsOf(D[o + 1]) + ',' + bitsOf(D[o + 2]);
      }
      let v = seen.get(key);
      if (v === undefined) {
        v = pos.length / 3;
        seen.set(key, v);
        pos.push(P[o], P[o + 1], P[o + 2]);
        for (let t = 0; t < nT; t++) {
          const D = p.targets[t].position;
          del[t].push(D[o], D[o + 1], D[o + 2]);
        }
      }
      faces[c++] = v;
    }
    for (let i = 0; i < n / 3; i++) faceMaterial[f++] = m;
  });
  return {
    positions: Float32Array.from(pos), morphs: del.map(d => Float32Array.from(d)), faces, faceMaterial,
    materials: prims.map(p => ({ ...p.material, baseColorFactor: p.material.baseColorFactor.slice() })),
  };
}

const fr = Math.fround;
const TINY = fr(1e-30);

/** Unit normal of the triangle at T[o .. o + 8], in float32 steps as numpy does in shell_slots.glb_bytes (cross, norm, maximum, divide). */
function flatNormal(T, o, out) {
  const ax = fr(T[o + 3] - T[o]), ay = fr(T[o + 4] - T[o + 1]), az = fr(T[o + 5] - T[o + 2]);
  const bx = fr(T[o + 6] - T[o]), by = fr(T[o + 7] - T[o + 1]), bz = fr(T[o + 8] - T[o + 2]);
  const cx = fr(fr(ay * bz) - fr(az * by)), cy = fr(fr(az * bx) - fr(ax * bz)), cz = fr(fr(ax * by) - fr(ay * bx));
  let len = fr(Math.sqrt(fr(fr(fr(cx * cx) + fr(cy * cy)) + fr(cz * cz))));
  if (len < TINY) len = TINY;
  out[0] = fr(cx / len); out[1] = fr(cy / len); out[2] = fr(cz / len);
}

export function unweld(mesh) {
  const { positions: P, morphs, faces: F, faceMaterial: M, materials } = mesh;
  const nF = M.length, nT = morphs.length;
  const count = new Int32Array(materials.length);
  for (let f = 0; f < nF; f++) count[M[f]]++;
  const prims = materials.map((m, i) => !count[i] ? null : {
    material: { ...m, baseColorFactor: m.baseColorFactor.slice() },
    position: new Float32Array(9 * count[i]), normal: new Float32Array(9 * count[i]),
    targets: Array.from({ length: nT }, () => ({ position: new Float32Array(9 * count[i]), normal: new Float32Array(9 * count[i]) })),
  });
  const at = new Int32Array(materials.length);
  const n0 = [0, 0, 0], n1 = [0, 0, 0], T1 = new Float32Array(9);
  for (let f = 0; f < nF; f++) {
    const p = prims[M[f]], o = 9 * at[M[f]]++;
    for (let k = 0; k < 3; k++) {
      const v = 3 * F[3 * f + k];
      p.position[o + 3 * k] = P[v]; p.position[o + 3 * k + 1] = P[v + 1]; p.position[o + 3 * k + 2] = P[v + 2];
    }
    flatNormal(p.position, o, n0);
    for (let k = 0; k < 9; k++) p.normal[o + k] = n0[k % 3];
    for (let t = 0; t < nT; t++) {
      const D = morphs[t], tp = p.targets[t];
      for (let k = 0; k < 3; k++) {
        const v = 3 * F[3 * f + k];
        for (let a = 0; a < 3; a++) {
          tp.position[o + 3 * k + a] = D[v + a];
          T1[3 * k + a] = P[v + a] + D[v + a];                 // a Float32Array: stored as float32, like the builder's T1
        }
      }
      flatNormal(T1, 0, n1);
      for (let k = 0; k < 9; k++) tp.normal[o + k] = n1[k % 3] - n0[k % 3];
    }
  }
  return prims.filter(Boolean);
}

// ------------------------------------------------------------------------------------------------ rings

/** The bare slot whose ring cap is the joint a limb piece hangs on: 'lower_leg_footfit.r' -> 'lower_leg.r' (knee), 'lower_arm_handfit.l'
 * -> 'lower_arm.l' (elbow), 'forearm_gen.r' -> 'lower_arm.r', 'hand_gen.l' -> 'hand.l' (wrist), 'foot.r' -> 'foot.r' (ankle). */
export function bareSlotFor(slotKey) {
  const [stem, side] = String(slotKey).split('.');
  const base = stem.replace(/_(handfit|footfit)$/, '').replace(/^forearm_gen$/, 'lower_arm').replace(/^hand_gen$/, 'hand');
  return side ? base + '.' + side : base;
}

/** The game body's ring(s) of a BARE layer (tools/preview/cache/layers/<race>/<bare build>/<slot>.glb, parseGlb(...).prims): the bare piece
 * is closed at its joint by a fan of 'skin:cap' faces round one centre vertex; the fan's rim vertices, which the non-cap faces share, ARE
 * the ring, and the centre is the cap vertex no other face uses. One ring per cap (a limb slot has one, the torso five), each
 * { points (in order round the loop), closed: true, centre }; a cap whose rim cannot be walked as one loop gives closed: false (loose
 * points). The layers of the same race have vertices exactly on these points. */
export function ringFromBareCap(barePrims) {
  const mesh = weld(barePrims);
  const { positions: P, faces: F, faceMaterial: M, materials } = mesh;
  const nV = P.length / 3, nF = M.length;
  const isCap = materials.map(m => provOf(m.name) === 'cap');
  const other = new Uint8Array(nV);
  for (let f = 0; f < nF; f++) if (!isCap[M[f]]) for (let k = 0; k < 3; k++) other[F[3 * f + k]] = 1;
  const caps = new Map();                                       // centre vertex -> [[a, b]] rim edges, in face order
  for (let f = 0; f < nF; f++) {
    if (!isCap[M[f]]) continue;
    const v = [F[3 * f], F[3 * f + 1], F[3 * f + 2]];
    const k = v.findIndex(x => !other[x]);
    if (k < 0 || v.filter(x => !other[x]).length !== 1) continue;      // not a fan face
    if (!caps.has(v[k])) caps.set(v[k], []);
    caps.get(v[k]).push([v[(k + 1) % 3], v[(k + 2) % 3]]);
  }
  const pt = v => [P[3 * v], P[3 * v + 1], P[3 * v + 2]];
  const rings = [];
  for (const [centre, edges] of caps) {
    const next = new Map(edges.map(e => [e[0], e[1]]));
    const loop = [edges[0][0]];
    for (let v = next.get(loop[0]); v !== undefined && v !== loop[0] && loop.length <= edges.length; v = next.get(v)) loop.push(v);
    const closed = loop.length === edges.length && next.size === edges.length && next.get(loop[loop.length - 1]) === loop[0];
    const verts = closed ? loop : [...new Set(edges.flat())];
    rings.push({ points: verts.map(pt), closed, centre: pt(centre) });
  }
  return rings;
}

function normRings(rings) {
  return (rings || []).map(r => {
    const pts = Array.isArray(r) || ArrayBuffer.isView(r) ? r : r.points;
    const closed = !(Array.isArray(r) || ArrayBuffer.isView(r)) && r.closed !== false && pts.length >= 3;
    const flat = typeof pts[0] === 'number' ? Array.from(pts) : pts.flatMap(p => [p[0], p[1], p[2]]);
    return { p: flat, n: flat.length / 3, closed };
  }).filter(r => r.n > 0);
}

/** [squared distance to the nearest ring segment / point, squared distance to the nearest ring POINT]. */
function ringDistance2(rings, x, y, z) {
  let seg = Infinity, point = Infinity;
  for (const r of rings) {
    const p = r.p;
    for (let i = 0; i < r.n; i++) {
      const ax = p[3 * i], ay = p[3 * i + 1], az = p[3 * i + 2];
      const d = (x - ax) * (x - ax) + (y - ay) * (y - ay) + (z - az) * (z - az);
      if (d < point) point = d;
      if (!r.closed) continue;
      const j = (i + 1) % r.n;
      const ex = p[3 * j] - ax, ey = p[3 * j + 1] - ay, ez = p[3 * j + 2] - az;
      const ee = ex * ex + ey * ey + ez * ez;
      if (ee <= 0) continue;
      let t = ((x - ax) * ex + (y - ay) * ey + (z - az) * ez) / ee;
      t = t < 0 ? 0 : t > 1 ? 1 : t;
      const qx = ax + t * ex - x, qy = ay + t * ey - y, qz = az + t * ez - z;
      const s = qx * qx + qy * qy + qz * qz;
      if (s < seg) seg = s;
    }
  }
  return [Math.min(seg, point), point];
}

// ------------------------------------------------------------------------------------------------ decimate

/** A binary min-heap of collapse candidates ordered by (cost, u, v): parallel arrays, no objects. */
class Heap {
  constructor() { this.c = []; this.u = []; this.v = []; this.s = []; this.n = 0; }
  less(i, j) {
    const { c, u, v } = this;
    return c[i] < c[j] || (c[i] === c[j] && (u[i] < u[j] || (u[i] === u[j] && v[i] < v[j])));
  }
  swap(i, j) {
    for (const a of [this.c, this.u, this.v, this.s]) { const t = a[i]; a[i] = a[j]; a[j] = t; }
  }
  push(c, u, v, s) {
    let i = this.n++;
    this.c[i] = c; this.u[i] = u; this.v[i] = v; this.s[i] = s;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (!this.less(i, p)) break;
      this.swap(i, p);
      i = p;
    }
  }
  /** Moves the smallest entry to index n (after the live part) and returns that index, or -1 when empty. */
  pop() {
    if (!this.n) return -1;
    const last = --this.n;
    this.swap(0, last);
    let i = 0;
    for (;;) {
      const l = 2 * i + 1, r = l + 1;
      let m = i;
      if (l < last && this.less(l, m)) m = l;
      if (r < last && this.less(r, m)) m = r;
      if (m === i) break;
      this.swap(i, m);
      i = m;
    }
    return last;
  }
}

export function decimate(mesh, opts = {}) {
  const t0 = typeof performance !== 'undefined' ? performance.now() : 0;
  const { positions, morphs, faceMaterial, materials } = mesh;
  const nV = positions.length / 3, nF = faceMaterial.length, nT = morphs.length, nM = materials.length;
  const asked = opts.ratio === undefined || opts.ratio === null || Number.isNaN(Number(opts.ratio)) ? 1 : Number(opts.ratio);
  const ratio = Math.min(1, Math.max(MIN_RATIO, asked));
  const rings = normRings(opts.rings || opts.ringPoints);
  const maxDistance = rings.length && opts.maxDistance !== undefined && opts.maxDistance !== null ? Number(opts.maxDistance) : Infinity;
  const skinOnly = !!opts.skinOnly;
  const F = Uint32Array.from(mesh.faces);                       // the working copy: corners are rewritten in place

  // the positions of every state the geometry is tested in: base, then each target at weight 1, then each at the further check weights
  const P0 = Float64Array.from(positions);
  const morphed = w => morphs.map(D => { const X = new Float64Array(3 * nV); for (let i = 0; i < 3 * nV; i++) X[i] = P0[i] + w * D[i]; return X; });
  const P1 = morphed(1);
  const states = [P0, ...P1];
  for (const w of MORPH_CHECK_WEIGHTS) if (w !== 1) states.push(...morphed(w));
  const costStates = [P0, ...P1];                               // the states with quadrics

  // ---- adjacency and the static classes
  const vfaces = Array.from({ length: nV }, () => []);
  for (let f = 0; f < nF; f++) for (let k = 0; k < 3; k++) vfaces[F[3 * f + k]].push(f);
  const role = materials.map(m => roleOf(m.name)), prov = materials.map(m => provOf(m.name));
  const lockedProv = prov.map(p => (opts.lockedProvs || LOCKED_PROVS).includes(p));

  const LOCK = { ring: 1, boundary: 2, nonManifold: 4, prov: 8, corner: 16, filtered: 32 };
  const lock = new Uint8Array(nV);
  const edges = new Map();                                      // a * nV + b (a < b) -> { n faces, f0, f1 }
  for (let f = 0; f < nF; f++) {
    for (let k = 0; k < 3; k++) {
      const a = F[3 * f + k], b = F[3 * f + (k + 1) % 3];
      if (a === b) { lock[a] |= LOCK.nonManifold; continue; }
      const key = a < b ? a * nV + b : b * nV + a;
      const e = edges.get(key);
      if (!e) edges.set(key, { n: 1, f0: f, f1: -1 });
      else { e.n++; if (e.n === 2) e.f1 = f; }
    }
  }
  const borderNbr = Array.from({ length: nV }, () => null);     // per vertex: the other ends of its material-border edges
  const borderEdges = [];
  for (const [key, e] of edges) {
    const a = Math.floor(key / nV), b = key - a * nV;
    if (e.n === 1) { lock[a] |= LOCK.boundary; lock[b] |= LOCK.boundary; }
    else if (e.n > 2) { lock[a] |= LOCK.nonManifold; lock[b] |= LOCK.nonManifold; }
    else if (faceMaterial[e.f0] !== faceMaterial[e.f1]) {
      (borderNbr[a] || (borderNbr[a] = [])).push(b);
      (borderNbr[b] || (borderNbr[b] = [])).push(a);
      borderEdges.push([a, b, e.f0, e.f1]);
    }
  }
  const isBorder = new Uint8Array(nV);
  const mark = new Int32Array(nV).fill(-1), mark2 = new Int32Array(nV).fill(-1);
  let stamp = 0;
  const dsu = new Int32Array(nV);
  const find = x => { while (dsu[x] !== x) { dsu[x] = dsu[dsu[x]]; x = dsu[x]; } return x; };
  for (let v = 0; v < nV; v++) {
    const fs = vfaces[v];
    if (!fs.length) { lock[v] |= LOCK.nonManifold; continue; }
    let m0 = -1, m1 = -1, more = false, skin = true, anySkin = false;
    for (const f of fs) {
      const m = faceMaterial[f];
      if (lockedProv[m]) lock[v] |= LOCK.prov;
      if (role[m] !== 'skin') skin = false; else anySkin = true;
      if (m0 < 0 || m === m0) m0 = m; else if (m1 < 0 || m === m1) m1 = m; else more = true;
    }
    const nb = borderNbr[v];
    if (nb) {
      isBorder[v] = 1;
      if (more || nb.length !== 2) lock[v] |= LOCK.corner;
    }
    // Skin only: all its faces skin, or on the border of skin and another material (then it only moves along that border, as any border vertex)
    if (skinOnly && !skin && !(anySkin && nb)) lock[v] |= LOCK.filtered;
    if (rings.length) {
      const [d2, p2] = ringDistance2(rings, P0[3 * v], P0[3 * v + 1], P0[3 * v + 2]);
      if (p2 <= RING_LOCK * RING_LOCK) lock[v] |= LOCK.ring;
      if (!(d2 <= maxDistance * maxDistance)) lock[v] |= LOCK.filtered;
    }
    if (!(lock[v] & (LOCK.boundary | LOCK.nonManifold))) {      // its faces must be ONE fan: the opposite edges join all its neighbours
      for (const f of fs) for (let k = 0; k < 3; k++) { const x = F[3 * f + k]; dsu[x] = x; }
      let parts = 0;
      for (const f of fs) {
        const k = F[3 * f] === v ? 0 : F[3 * f + 1] === v ? 1 : 2;
        const a = find(F[3 * f + (k + 1) % 3]), b = find(F[3 * f + (k + 2) % 3]);
        if (a !== b) dsu[a] = b;
      }
      stamp++;
      for (const f of fs) for (let k = 0; k < 3; k++) {
        const x = F[3 * f + k];
        if (x === v) continue;
        const r = find(x);
        if (mark[r] !== stamp) { mark[r] = stamp; parts++; }
      }
      if (parts !== 1) lock[v] |= LOCK.nonManifold;
    }
  }
  const eligibleFace = new Uint8Array(nF);
  let eligibleBefore = 0;
  for (let f = 0; f < nF; f++) {
    if (!lock[F[3 * f]] || !lock[F[3 * f + 1]] || !lock[F[3 * f + 2]]) { eligibleFace[f] = 1; eligibleBefore++; }
  }
  const target = Math.round(ratio * eligibleBefore);

  // ---- quadrics: 10 numbers per vertex and state (a2 ab ac ad b2 bc bd c2 cd d2)
  const Q = costStates.map(() => new Float64Array(10 * nV));
  const addPlane = (q, v, a, b, c, d, w) => {
    const o = 10 * v;
    q[o] += w * a * a; q[o + 1] += w * a * b; q[o + 2] += w * a * c; q[o + 3] += w * a * d;
    q[o + 4] += w * b * b; q[o + 5] += w * b * c; q[o + 6] += w * b * d;
    q[o + 7] += w * c * c; q[o + 8] += w * c * d; q[o + 9] += w * d * d;
  };
  const nrm = [0, 0, 0];
  /** Unit normal of face (a, b, c) in state X into nrm; returns twice its area (0 = degenerate, nrm then 0). */
  const faceNormal = (X, a, b, c) => {
    const ax = X[3 * b] - X[3 * a], ay = X[3 * b + 1] - X[3 * a + 1], az = X[3 * b + 2] - X[3 * a + 2];
    const bx = X[3 * c] - X[3 * a], by = X[3 * c + 1] - X[3 * a + 1], bz = X[3 * c + 2] - X[3 * a + 2];
    const cx = ay * bz - az * by, cy = az * bx - ax * bz, cz = ax * by - ay * bx;
    const len = Math.sqrt(cx * cx + cy * cy + cz * cz);
    if (len > 0) { nrm[0] = cx / len; nrm[1] = cy / len; nrm[2] = cz / len; } else { nrm[0] = nrm[1] = nrm[2] = 0; }
    return len;
  };
  costStates.forEach((X, s) => {
    const q = Q[s];
    for (let f = 0; f < nF; f++) {
      const a = F[3 * f], b = F[3 * f + 1], c = F[3 * f + 2];
      const area2 = faceNormal(X, a, b, c);
      if (!(area2 > 0)) continue;
      const d = -(nrm[0] * X[3 * a] + nrm[1] * X[3 * a + 1] + nrm[2] * X[3 * a + 2]);
      for (const v of [a, b, c]) addPlane(q, v, nrm[0], nrm[1], nrm[2], d, 0.5 * area2);
    }
    for (const [a, b, f0, f1] of borderEdges) {                 // the outline of a colour region: planes through the edge, square to its faces
      const ex = X[3 * b] - X[3 * a], ey = X[3 * b + 1] - X[3 * a + 1], ez = X[3 * b + 2] - X[3 * a + 2];
      const ee = ex * ex + ey * ey + ez * ez;
      for (const f of [f0, f1]) {
        if (!(faceNormal(X, F[3 * f], F[3 * f + 1], F[3 * f + 2]) > 0)) continue;
        const mx = ey * nrm[2] - ez * nrm[1], my = ez * nrm[0] - ex * nrm[2], mz = ex * nrm[1] - ey * nrm[0];
        const ml = Math.sqrt(mx * mx + my * my + mz * mz);
        if (!(ml > 0)) continue;
        const px = mx / ml, py = my / ml, pz = mz / ml;
        const d = -(px * X[3 * a] + py * X[3 * a + 1] + pz * X[3 * a + 2]);
        addPlane(q, a, px, py, pz, d, BORDER_WEIGHT * ee);
        addPlane(q, b, px, py, pz, d, BORDER_WEIGHT * ee);
      }
    }
  });
  const N0 = states.map(X => {                                  // every face's unit normal as it came in, per tested state
    const N = new Float64Array(3 * nF);
    for (let f = 0; f < nF; f++) {
      faceNormal(X, F[3 * f], F[3 * f + 1], F[3 * f + 2]);
      N[3 * f] = nrm[0]; N[3 * f + 1] = nrm[1]; N[3 * f + 2] = nrm[2];
    }
    return N;
  });
  const quadric = (q, u, v, X) => {
    const a = 10 * u, b = 10 * v, x = X[3 * v], y = X[3 * v + 1], z = X[3 * v + 2];
    const e = (q[a] + q[b]) * x * x + 2 * (q[a + 1] + q[b + 1]) * x * y + 2 * (q[a + 2] + q[b + 2]) * x * z + 2 * (q[a + 3] + q[b + 3]) * x
      + (q[a + 4] + q[b + 4]) * y * y + 2 * (q[a + 5] + q[b + 5]) * y * z + 2 * (q[a + 6] + q[b + 6]) * y
      + (q[a + 7] + q[b + 7]) * z * z + 2 * (q[a + 8] + q[b + 8]) * z + (q[a + 9] + q[b + 9]);
    return e > 0 ? e : 0;                                       // rounding can leave a tiny negative
  };
  const cost = (u, v) => {
    let worst = 0;
    for (let s = 1; s < costStates.length; s++) {
      const e = quadric(Q[s], u, v, costStates[s]);
      if (e > worst) worst = e;
    }
    const dx = P0[3 * u] - P0[3 * v], dy = P0[3 * u + 1] - P0[3 * v + 1], dz = P0[3 * u + 2] - P0[3 * v + 2];
    const l2 = dx * dx + dy * dy + dz * dz;
    return quadric(Q[0], u, v, P0) + MORPH_WEIGHT * worst + EDGE_WEIGHT * l2 * l2;
  };

  // ---- the queue
  const heap = new Heap();
  const version = new Int32Array(nV), gone = new Uint8Array(nV), dead = new Uint8Array(nF);
  const neighbours = v => {                                     // distinct, in first-seen order of the vertex's faces
    const out = [];
    stamp++;
    for (const f of vfaces[v]) for (let k = 0; k < 3; k++) {
      const x = F[3 * f + k];
      if (x !== v && mark[x] !== stamp) { mark[x] = stamp; out.push(x); }
    }
    return out;
  };
  const offer = u => {
    if (lock[u] || gone[u]) return;
    for (const v of isBorder[u] ? borderNbr[u] : neighbours(u)) heap.push(cost(u, v), u, v, version[u]);
  };
  for (let u = 0; u < nV; u++) offer(u);

  const matCount = new Int32Array(nM);
  for (let f = 0; f < nF; f++) matCount[faceMaterial[f]]++;
  const rejected = Object.fromEntries(REASONS.map(r => [r, 0]));
  const shared = [0, 0];

  /** 0 when u -> v is valid now, else the reason. Fills `shared` with the two faces on the edge. */
  const invalid = (u, v) => {
    let n = 0;
    for (const f of vfaces[u]) {
      if (F[3 * f] === v || F[3 * f + 1] === v || F[3 * f + 2] === v) { if (n < 2) shared[n] = f; n++; }
    }
    if (n !== 2) return 'link';
    const opp = f => { for (let k = 0; k < 3; k++) { const x = F[3 * f + k]; if (x !== u && x !== v) return x; } return -1; };
    const o1 = opp(shared[0]), o2 = opp(shared[1]);
    if (o1 < 0 || o2 < 0 || o1 === o2) return 'link';
    stamp++;
    const su = stamp;
    for (const f of vfaces[u]) for (let k = 0; k < 3; k++) mark[F[3 * f + k]] = su;
    let common = 0, twin = false;
    for (const f of vfaces[v]) {
      let hasU = false, hits = 0;
      for (let k = 0; k < 3; k++) {
        const x = F[3 * f + k];
        if (x === u) hasU = true;
        if (x === v || x === u) continue;
        if (x === o1 || x === o2) hits++;
        if (mark[x] === su && mark2[x] !== su) { mark2[x] = su; common++; }
      }
      if (!hasU && hits === 2) twin = true;                     // v already has the face (v, o1, o2)
    }
    if (common !== 2) return 'link';
    if (isBorder[u]) {
      const nb = borderNbr[u], w = nb[0] === v ? nb[1] : nb[0];
      if (w === o1 || w === o2) return 'border';
    }
    const ma = faceMaterial[shared[0]], mb = faceMaterial[shared[1]];
    if (matCount[ma] - (ma === mb ? 2 : 1) < 1 || matCount[mb] - (ma === mb ? 2 : 1) < 1) return 'material';
    if (twin) {
      for (const f of vfaces[u]) {
        if (f === shared[0] || f === shared[1]) continue;
        let hits = 0;
        for (let k = 0; k < 3; k++) { const x = F[3 * f + k]; if (x === o1 || x === o2) hits++; }
        if (hits === 2) return 'duplicate';
      }
    }
    for (const f of vfaces[u]) {
      if (f === shared[0] || f === shared[1]) continue;
      const k = F[3 * f] === u ? 0 : F[3 * f + 1] === u ? 1 : 2;
      const a = F[3 * f + (k + 1) % 3], b = F[3 * f + (k + 2) % 3];
      for (let si = 0; si < states.length; si++) {
        const X = states[si];
        // the face (u, a, b) becomes (v, a, b): same winding
        const ex = X[3 * b] - X[3 * a], ey = X[3 * b + 1] - X[3 * a + 1], ez = X[3 * b + 2] - X[3 * a + 2];
        const ux = X[3 * u] - X[3 * a], uy = X[3 * u + 1] - X[3 * a + 1], uz = X[3 * u + 2] - X[3 * a + 2];
        const vx = X[3 * v] - X[3 * a], vy = X[3 * v + 1] - X[3 * a + 1], vz = X[3 * v + 2] - X[3 * a + 2];
        const n0x = ey * uz - ez * uy, n0y = ez * ux - ex * uz, n0z = ex * uy - ey * ux;
        const n1x = ey * vz - ez * vy, n1y = ez * vx - ex * vz, n1z = ex * vy - ey * vx;
        const l0 = n0x * n0x + n0y * n0y + n0z * n0z, l1 = n1x * n1x + n1y * n1y + n1z * n1z;
        if (!(l1 > 0)) return 'degenerate';
        if (l0 > 0) {                                           // against the face as it is now
          const d = n0x * n1x + n0y * n1y + n0z * n1z;
          if (d <= 0 || d * d < COS_FLIP * COS_FLIP * l0 * l1) return 'flip';
        }
        const N = N0[si], o = 3 * f;                            // and against the face as it came in (unit, 0 = it had no area)
        if (N[o] !== 0 || N[o + 1] !== 0 || N[o + 2] !== 0) {
          const d = N[o] * n1x + N[o + 1] * n1y + N[o + 2] * n1z;
          if (d <= 0 || d * d < COS_FLIP * COS_FLIP * l1) return 'flip';
        }
        const after = sharpest(X, v, a, b);
        if (after > COS_SLIVER && after > sharpest(X, u, a, b)) return 'degenerate';
      }
    }
    return 0;
  };
  /** The largest cosine of the three corners of (p, a, b) in state X (1 = a zero angle or a zero edge). */
  const sharpest = (X, p, a, b) => {
    let worst = -1;
    const id = [p, a, b];
    for (let k = 0; k < 3; k++) {
      const c = 3 * id[k], i = 3 * id[(k + 1) % 3], j = 3 * id[(k + 2) % 3];
      const ax = X[i] - X[c], ay = X[i + 1] - X[c + 1], az = X[i + 2] - X[c + 2];
      const bx = X[j] - X[c], by = X[j + 1] - X[c + 1], bz = X[j + 2] - X[c + 2];
      const ll = (ax * ax + ay * ay + az * az) * (bx * bx + by * by + bz * bz);
      if (!(ll > 0)) return 1;
      const cs = (ax * bx + ay * by + az * bz) / Math.sqrt(ll);
      if (cs > worst) worst = cs;
    }
    return worst;
  };

  let eligibleNow = eligibleBefore, collapses = 0;
  while (eligibleNow - 2 >= target) {
    const i = heap.pop();
    if (i < 0) break;
    const u = heap.u[i], v = heap.v[i];
    if (gone[u] || gone[v] || heap.s[i] !== version[u]) continue;
    const why = invalid(u, v);
    if (why) { rejected[why]++; continue; }
    // ---- collapse u onto v
    const s0 = shared[0], s1 = shared[1];
    for (const f of vfaces[u]) {
      if (f === s0 || f === s1) {
        dead[f] = 1;
        matCount[faceMaterial[f]]--;
        if (eligibleFace[f]) eligibleNow--;
        for (let k = 0; k < 3; k++) {
          const x = F[3 * f + k];
          if (x !== u) vfaces[x].splice(vfaces[x].indexOf(f), 1);
        }
      } else {
        for (let k = 0; k < 3; k++) if (F[3 * f + k] === u) F[3 * f + k] = v;
        vfaces[v].push(f);
      }
    }
    vfaces[u] = [];
    gone[u] = 1;
    for (const q of Q) for (let k = 0; k < 10; k++) q[10 * v + k] += q[10 * u + k];
    if (isBorder[u]) {                                          // the border u was on now runs w - v
      const nb = borderNbr[u], w = nb[0] === v ? nb[1] : nb[0];
      const bv = borderNbr[v], bw = borderNbr[w];
      bv[bv.indexOf(u)] = w;
      bw[bw.indexOf(u)] = v;
    }
    collapses++;
    const around = neighbours(v);
    version[v]++;
    offer(v);
    for (const x of around) { version[x]++; offer(x); }
  }

  // ---- the result: the surviving vertices and faces in their input order
  const vertexMap = [], newIndex = new Int32Array(nV).fill(-1);
  for (let v = 0; v < nV; v++) if (!gone[v]) { newIndex[v] = vertexMap.length; vertexMap.push(v); }
  const faceMap = [];
  for (let f = 0; f < nF; f++) if (!dead[f]) faceMap.push(f);
  const out = {
    positions: new Float32Array(3 * vertexMap.length), morphs: morphs.map(() => new Float32Array(3 * vertexMap.length)),
    faces: new Uint32Array(3 * faceMap.length), faceMaterial: new Int32Array(faceMap.length),
    materials: materials.map(m => ({ ...m, baseColorFactor: m.baseColorFactor.slice() })),
  };
  vertexMap.forEach((v, i) => {
    for (let k = 0; k < 3; k++) {
      out.positions[3 * i + k] = positions[3 * v + k];
      for (let t = 0; t < nT; t++) out.morphs[t][3 * i + k] = morphs[t][3 * v + k];
    }
  });
  faceMap.forEach((f, i) => {
    for (let k = 0; k < 3; k++) out.faces[3 * i + k] = newIndex[F[3 * f + k]];
    out.faceMaterial[i] = faceMaterial[f];
  });
  const locked = {};
  for (const [name, bit] of Object.entries(LOCK)) { let n = 0; for (let v = 0; v < nV; v++) if (lock[v] & bit) n++; locked[name] = n; }
  let free = 0;
  for (let v = 0; v < nV; v++) if (!lock[v]) free++;
  const stats = {
    ratio, facesBefore: nF, facesAfter: faceMap.length, eligibleBefore, eligibleAfter: eligibleNow, eligibleTarget: target,
    verticesBefore: nV, verticesAfter: vertexMap.length, removable: free, collapses, rejected, locked,
    ms: typeof performance !== 'undefined' ? performance.now() - t0 : 0,
  };
  return { mesh: out, stats, vertexMap: Int32Array.from(vertexMap), faceMap: Int32Array.from(faceMap) };
}

/** weld + decimate + unweld of a parsed layer GLB (glb_lite.parseGlb). With no collapse done the same glb object comes back. */
export function decimateGlb(glb, opts = {}) {
  const t0 = typeof performance !== 'undefined' ? performance.now() : 0;
  const { mesh, stats } = decimate(weld(glb.prims), opts);
  const out = stats.collapses ? { ...glb, prims: unweld(mesh) } : glb;
  stats.msTotal = typeof performance !== 'undefined' ? performance.now() - t0 : 0;
  return { glb: out, stats };
}
