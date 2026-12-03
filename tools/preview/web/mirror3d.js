// The Mirror control of an outfit unit in the 3D modal (user decisions 2026-11-29): the unit is shown, and painted, as its anatomical-left
// or right half plus the reflection, the way the layer build makes the final outfit (tools/layers/outfit_mirror.py has the rules; this is
// the same cut in JS on the unaligned LOD GLB, so the editor shows the faces the build keeps):
//   * the plane is the model's sagittal plane (`info.normal` / `info.offset` from GET /api/v2/label_edits `mirror_info`, glTF coordinates);
//   * centre snap (`snap`, % of the model's height): a corner within that distance of the plane that is an end of an edge crossing the plane
//     is moved onto it; a face left with no corner on the kept side is not shown; a face that still crosses is clipped along the plane;
//   * the HANDS follow the unit's HAND JOIN (user 2026-11-29; the concepts keep the left hand bare as an anchor, and generated arms are not
//     symmetric). With Left: 'wrist' (the default) = the RIGHT hand is taken instead of the left one, 'elbow' = the right FOREARM + hand,
//     'mirrored' = nothing special, the left half's own hand is kept and reflected like everything else. The build cuts the right hand /
//     forearm at the game body's wrist / elbow ring and welds it and its mirror into the outfit there (tools/layers/layers.py hand_layers /
//     join_hands). The editor has no game body, so its border is the body-part border: with Left the faces labelled hand.l (elbow: and
//     forearm_stretch.l) are not shown and every face labelled hand.r (elbow: and forearm_stretch.r) is shown whole, in its place and
//     reflected. No ring snap and no stitching here (the preview shows holes; the built layers join on the game body's ring). With Right
//     the kept half has its own hand and forearm already: nothing is taken, whatever the join. Painting either side's hand paints the
//     right side's faces of that region (both are the same source faces).
// Every shown triangle knows its SOURCE face (`dsrc`): label edits stay per original face of the GLB, a reflected copy is painted through
// its source, and the faces that are not shown (`absent`: the other half) keep their own paint untouched.

export const SNAP_DEFAULT = 1.0;   // outfit_mirror.SNAP_DEFAULT (the server sends its own values in mirror_info; these are fallbacks)
export const SNAP_MAX = 3.0;
export const SNAP_STEP = 0.1;
export const HAND_JOINS = ['mirrored', 'wrist', 'elbow'];   // outfit_mirror.HAND_JOINS (the buttons' order)
export const HAND_JOIN_DEFAULT = 'wrist';
const EPS = 1e-9;

/** 'left:1.0' / 'left:1.0:elbow' (the builder's spec) of a choice {side, snap, hand_join?}, or null. The wrist is the default and has no suffix;
 * Right has no hand join (its hands are its own). */
export const mirrorSpec = choice => {
  if (!choice?.side) return null;
  const base = `${choice.side}:${Number(choice.snap).toFixed(1)}`;
  return choice.side === 'left' && choice.hand_join && choice.hand_join !== HAND_JOIN_DEFAULT ? `${base}:${choice.hand_join}` : base;
};

function decodeParts(b64, n) {
  if (!b64) return null;
  const raw = atob(b64);
  if (raw.length !== n) return null;
  const out = new Uint8Array(n);
  for (let i = 0; i < n; i++) out[i] = raw.charCodeAt(i);
  return out;
}

/**
 * What does not change with the side / snap: `pos` = n faces x 3 corners x xyz (file order, world space), `info` = mirror_info.
 * Returns null when the unit cannot be shown mirrored (no info).
 */
export function mirrorPrep(pos, n, info) {
  if (!info || !Array.isArray(info.normal) || !(info.per_pct > 0)) return null;
  const [nx, ny, nz] = info.normal;
  const sign = info.left_sign < 0 ? -1 : 1;
  // welded vertex ids (corners at the same place): the snap rule needs "an end of an edge that crosses the plane", whichever face has the edge
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = 0; i < n * 9; i++) { if (pos[i] < lo) lo = pos[i]; if (pos[i] > hi) hi = pos[i]; }
  const eps = Math.max((hi - lo) * 1e-6, 1e-9);
  const ids = new Map();
  const vid = new Int32Array(n * 3);
  const dist = new Float64Array(n * 3);          // signed distance of every corner, positive on the anatomical left
  for (let c = 0; c < n * 3; c++) {
    const x = pos[c * 3], y = pos[c * 3 + 1], z = pos[c * 3 + 2];
    const key = `${Math.round(x / eps)},${Math.round(y / eps)},${Math.round(z / eps)}`;
    let id = ids.get(key);
    if (id === undefined) { id = ids.size; ids.set(key, id); }
    vid[c] = id;
    dist[c] = sign * (x * nx + y * ny + z * nz - info.offset);
  }
  const parts = decodeParts(info.parts, n);
  let rightHand = false;                           // any face labelled hand.r (code 1): the hands can be taken from the right
  if (parts) for (let i = 0; i < n && !rightHand; i++) rightHand = parts[i] === 1;
  return { pos, n, info, vid, vertices: ids.size, dist, parts, rightHand };
}

/** Keep the part of the polygon `poly` ([{p: [x, y, z], d}]) where d >= 0. */
function clip(poly) {
  if (!poly.some(v => v.d > 0)) return [];
  if (poly.every(v => v.d >= 0)) return poly;
  const out = [];
  for (let k = 0; k < poly.length; k++) {
    const a = poly[k];
    const b = poly[(k + 1) % poly.length];
    if (a.d >= 0) out.push(a);
    if ((a.d > 0 && b.d < 0) || (a.d < 0 && b.d > 0)) {
      const t = a.d / (a.d - b.d);
      out.push({ p: [a.p[0] + t * (b.p[0] - a.p[0]), a.p[1] + t * (b.p[1] - a.p[1]), a.p[2] + t * (b.p[2] - a.p[2])], d: 0 });
    }
  }
  return out.length >= 3 ? out : [];
}

/**
 * The shown triangles of `prep` for `side` ('left' | 'right'), `snap` (% of the height) and `handJoin` ('wrist' | 'elbow' | 'mirrored'; only
 * read with Left):
 * {dpos: Float32Array (count x 9), dsrc: Int32Array (source face per shown triangle), absent: Uint8Array (1 = the face is not shown), count}.
 */
export function buildMirror(prep, side, snap, handJoin = HAND_JOIN_DEFAULT) {
  const { pos, n, info, vid, dist, parts } = prep;
  const [nx, ny, nz] = info.normal;
  const sign = info.left_sign < 0 ? -1 : 1;
  const keep = side === 'left' ? 1 : -1;
  const band = Math.max((Number(snap) || 0) * info.per_pct, EPS);
  const reflect = p => {
    const e = 2 * (p[0] * nx + p[1] * ny + p[2] * nz - info.offset);
    return [p[0] - e * nx, p[1] - e * ny, p[2] - e * nz];
  };
  const crossing = new Uint8Array(prep.vertices);
  for (let i = 0; i < n; i++) {
    for (let k = 0; k < 3; k++) {
      const a = i * 3 + k;
      const b = i * 3 + (k + 1) % 3;
      if (dist[a] * dist[b] < 0) { crossing[vid[a]] = 1; crossing[vid[b]] = 1; }
    }
  }
  /** The corners of face i after the centre snap: [{p, d}], d > 0 on the kept side. */
  const corners = i => {
    const tri = [];
    for (let k = 0; k < 3; k++) {
      const c = i * 3 + k;
      let p = [pos[c * 3], pos[c * 3 + 1], pos[c * 3 + 2]];
      let d = dist[c];
      if (Math.abs(d) <= band && (crossing[vid[c]] || Math.abs(d) <= EPS)) {       // the centre snap: onto the plane
        const e = sign * d;
        p = [p[0] - e * nx, p[1] - e * ny, p[2] - e * nz];
        d = 0;
      }
      tri.push({ p, d: keep * d });
    }
    return tri;
  };
  // the hands from the right, by body part (codes: 1 hand.r, 2 forearm_stretch.r, 3 hand.l, 4 forearm_stretch.l); with Right the kept half
  // has them already, with 'mirrored' they are not special. 'wrist' takes codes 1 / 3, 'elbow' codes 1 + 2 / 3 + 4
  const hands = side === 'left' && prep.rightHand && handJoin !== 'mirrored';
  const elbow = handJoin === 'elbow';
  /** A right-side face as it is in the file (on the other half: no centre snap or clip there). */
  const whole = i => [0, 1, 2].map(k => ({ p: [pos[(i * 3 + k) * 3], pos[(i * 3 + k) * 3 + 1], pos[(i * 3 + k) * 3 + 2]], d: 0 }));
  let dpos = new Float32Array(Math.max(n, 16) * 2 * 9);
  let dsrc = new Int32Array(Math.max(n, 16) * 2);
  let count = 0;
  const absent = new Uint8Array(n).fill(1);
  const room = more => {
    if (count + more <= dsrc.length) return;
    const size = Math.max(dsrc.length * 2, count + more);
    const p2 = new Float32Array(size * 9);
    p2.set(dpos.subarray(0, count * 9));
    const s2 = new Int32Array(size);
    s2.set(dsrc.subarray(0, count));
    dpos = p2;
    dsrc = s2;
  };
  const emit = (poly, face) => {
    if (poly.length < 3) return;
    room((poly.length - 2) * 2);
    const mirrored = poly.map(v => reflect(v.p));
    for (let k = 1; k + 1 < poly.length; k++) {
      dpos.set(poly[0].p, count * 9); dpos.set(poly[k].p, count * 9 + 3); dpos.set(poly[k + 1].p, count * 9 + 6);
      dsrc[count++] = face;
      dpos.set(mirrored[0], count * 9); dpos.set(mirrored[k + 1], count * 9 + 3); dpos.set(mirrored[k], count * 9 + 6);   // winding flipped
      dsrc[count++] = face;
    }
    absent[face] = 0;
  };
  for (let i = 0; i < n; i++) {
    const code = hands ? parts[i] : 0;
    if (code === 3 || (elbow && code === 4)) continue;     // the left (anchor) hand / forearm is not shown: the reflected right one is in its place
    if (code === 1 || (elbow && code === 2)) emit(whole(i), i);   // the right hand / forearm: in its place and, reflected, on the left
    else emit(clip(corners(i)), i);
  }
  return { dpos: dpos.slice(0, count * 9), dsrc: dsrc.slice(0, count), absent, count };
}

/** Every face shown as it is (no mirror): the identity display of `pos`. */
export function plainDisplay(pos, n) {
  const dsrc = new Int32Array(n);
  for (let i = 0; i < n; i++) dsrc[i] = i;
  return { dpos: pos, dsrc, absent: new Uint8Array(n), count: n };
}
