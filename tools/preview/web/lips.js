// Lip proposals for the face painter (user request 2026-11-27). Generated garments have layers (a yellow collar over a green dress); the thin
// strip of faces where the outer layer rolls down to the inner one (the "lip") is often labelled with the INNER layer's role. Geometrically
// the lip meets the outer layer at a CONVEX fold and its own (inner) colour at a CONCAVE fold. This module proposes new roles for such
// strips; the painter shows them as a preview the user applies, selects or excludes (assisted, not automatic: ~43% recall at usable precision).
//
// Pure functions without three.js / DOM so node can run them (tools/preview/web/test_lips.mjs checks parity with the Python reference
// tools/preview/v2/lips_reference.py on real edit files). Port of the analysis' `prep` + `lip_pass`:
//   prep: weld vertices by position (key = round(pos / (h * 1e-5)), h = largest bbox extent), manifold edges (exactly 2 faces) give the
//         adjacent pairs (a, b) with signed dihedral s = +fold if convex (dot(n_a, c_b - c_a) < 0) else -fold (degrees) and edge length l.
//   pass: up to `iters` times on the current labels: patches = same label joined across |s| < crease; a patch of label X (not a `noFrom`
//         label, no `frozen` face) with width 2 * area / perimeter <= maxw * h takes the neighbouring label Y (not X, not a `noTo` label)
//         whose length-weighted mean s >= theta and border >= contact * perimeter (longest such border wins), provided its own colour is on
//         the concave side (border with other X patches: mean s <= -theta / 2). All changes of an iteration apply together.

/** Parameters of strength 0..100 (piecewise linear through 0, 50, 100). */
export function strengthParams(strength) {
  const s = Math.max(0, Math.min(100, Number(strength) || 0));
  const lerp = (a, b, c) => (s <= 50 ? a + (b - a) * (s / 50) : b + (c - b) * ((s - 50) / 50));
  return { crease: 30, theta: lerp(40, 25, 15), maxw: lerp(0.005, 0.02, 0.04), contact: lerp(0.3, 0.15, 0.1), iters: 2 };
}

/** numpy's np.round (half to even), so the weld keys match the Python reference. */
function rint(x) {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r;
}

/**
 * Geometry of a triangle soup: `pos` = 9 numbers per face (the three corners), `n` faces.
 * Returns {n, h, area: Float64Array, pa, pb: Int32Array, s, l: Float64Array} (pairs in the reference's order).
 */
export function lipPrep(pos, n) {
  let lo = [Infinity, Infinity, Infinity];
  let hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < n * 3; i++) {
    for (let c = 0; c < 3; c++) {
      const x = pos[i * 3 + c];
      if (x < lo[c]) lo[c] = x;
      if (x > hi[c]) hi[c] = x;
    }
  }
  const h = n ? Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) : 0;
  const q = h * 1e-5 || 1;
  const vid = new Map();
  const wpos = [];
  const fw = new Int32Array(n * 3);
  for (let i = 0; i < n * 3; i++) {
    const x = pos[i * 3];
    const y = pos[i * 3 + 1];
    const z = pos[i * 3 + 2];
    const key = `${rint(x / q)},${rint(y / q)},${rint(z / q)}`;
    let id = vid.get(key);
    if (id === undefined) { id = vid.size; vid.set(key, id); wpos.push(x, y, z); }
    fw[i] = id;
  }
  const nrm = new Float64Array(n * 3);
  const cen = new Float64Array(n * 3);
  const area = new Float64Array(n);
  for (let f = 0; f < n; f++) {
    const b = f * 9;
    const ux = pos[b + 3] - pos[b]; const uy = pos[b + 4] - pos[b + 1]; const uz = pos[b + 5] - pos[b + 2];
    const vx = pos[b + 6] - pos[b]; const vy = pos[b + 7] - pos[b + 1]; const vz = pos[b + 8] - pos[b + 2];
    const cx = uy * vz - uz * vy; const cy = uz * vx - ux * vz; const cz = ux * vy - uy * vx;
    const len = Math.sqrt(cx * cx + cy * cy + cz * cz);
    area[f] = len / 2;
    const d = Math.max(len, 1e-20);
    nrm[f * 3] = cx / d; nrm[f * 3 + 1] = cy / d; nrm[f * 3 + 2] = cz / d;
    for (let c = 0; c < 3; c++) cen[f * 3 + c] = (pos[b + c] + pos[b + 3 + c] + pos[b + 6 + c]) / 3;
  }
  const nv = vid.size;
  const edges = new Map();             // edge key -> [faces], insertion order = the reference's dict order
  for (let f = 0; f < n; f++) {
    for (const [i, j] of [[0, 1], [1, 2], [2, 0]]) {
      const a = fw[f * 3 + i];
      const b = fw[f * 3 + j];
      if (a === b) continue;
      const key = Math.min(a, b) * nv + Math.max(a, b);
      const list = edges.get(key);
      if (list) list.push(f); else edges.set(key, [f]);
    }
  }
  const pa = [];
  const pb = [];
  const s = [];
  const l = [];
  for (const [key, fs] of edges) {
    if (fs.length !== 2) continue;
    const [a, b] = fs;
    const dot = nrm[a * 3] * nrm[b * 3] + nrm[a * 3 + 1] * nrm[b * 3 + 1] + nrm[a * 3 + 2] * nrm[b * 3 + 2];
    const fold = Math.acos(Math.max(-1, Math.min(1, dot))) * 180 / Math.PI;
    const side = nrm[a * 3] * (cen[b * 3] - cen[a * 3]) + nrm[a * 3 + 1] * (cen[b * 3 + 1] - cen[a * 3 + 1]) + nrm[a * 3 + 2] * (cen[b * 3 + 2] - cen[a * 3 + 2]);
    const v0 = Math.floor(key / nv);
    const v1 = key - v0 * nv;
    const dx = wpos[v0 * 3] - wpos[v1 * 3]; const dy = wpos[v0 * 3 + 1] - wpos[v1 * 3 + 1]; const dz = wpos[v0 * 3 + 2] - wpos[v1 * 3 + 2];
    pa.push(a); pb.push(b); s.push(side < 0 ? fold : -fold); l.push(Math.sqrt(dx * dx + dy * dy + dz * dz));
  }
  return { n, h, area, nrm, pa: Int32Array.from(pa), pb: Int32Array.from(pb), s: Float64Array.from(s), l: Float64Array.from(l) };
}

/**
 * The lip pass. `labels` = integer label per face (not modified). Options: crease, theta, maxw, contact, iters (strengthParams),
 * noFrom: labels never changed (base), noTo: labels never proposed (base, uncertain, ...), frozen: Uint8Array of faces whose patch must not
 * change (hidden faces; they still count as neighbours). Returns the new labels (Int32Array).
 */
export function lipPass(prep, labels, { crease = 30, theta = 25, maxw = 0.02, contact = 0.15, iters = 2, noFrom = new Set(), noTo = new Set(), frozen = null } = {}) {
  const { n, h, area, pa, pb, s, l } = prep;
  const lab = Int32Array.from(labels);
  const par = new Int32Array(n);
  const root = new Int32Array(n);
  const find = x => { while (par[x] !== x) { par[x] = par[par[x]]; x = par[x]; } return x; };
  for (let it = 0; it < iters; it++) {
    for (let i = 0; i < n; i++) par[i] = i;
    for (let k = 0; k < pa.length; k++) {
      const a = pa[k];
      const b = pb[k];
      if (lab[a] === lab[b] && Math.abs(s[k]) < crease) {
        const ra = find(a);
        const rb = find(b);
        if (ra !== rb) par[ra] = rb;
      }
    }
    for (let i = 0; i < n; i++) root[i] = find(i);
    const parea = new Float64Array(n);
    const perim = new Float64Array(n);
    const blocked = new Uint8Array(n);
    for (let i = 0; i < n; i++) {
      parea[root[i]] += area[i];
      if (frozen && frozen[i]) blocked[root[i]] = 1;
    }
    const border = new Map();          // root -> Map(label -> [len, len * s]); insertion orders as in the reference
    for (let k = 0; k < pa.length; k++) {
      const ra = root[pa[k]];
      const rb = root[pb[k]];
      if (ra === rb) continue;
      for (const [r, other] of [[ra, pb[k]], [rb, pa[k]]]) {
        perim[r] += l[k];
        let bd = border.get(r);
        if (!bd) { bd = new Map(); border.set(r, bd); }
        const y = lab[other];
        let e = bd.get(y);
        if (!e) { e = [0, 0]; bd.set(y, e); }
        e[0] += l[k];
        e[1] += l[k] * s[k];
      }
    }
    const change = new Map();
    for (const [r, bd] of border) {
      const X = lab[r];
      if (noFrom.has(X) || blocked[r]) continue;
      const width = 2 * parea[r] / Math.max(perim[r], 1e-12);
      if (width > maxw * h) continue;
      let best = null;
      for (const [Y, [ly, sy]] of bd) {
        if (Y === X || noTo.has(Y)) continue;
        if (sy / ly < theta || ly < contact * perim[r]) continue;
        if (best === null || ly > best[1]) best = [Y, ly];
      }
      if (!best) continue;
      const own = bd.get(X);
      if (own && own[0] > 0 && own[1] / own[0] > -theta * 0.5) continue;   // its own colour must be on the inner (concave) side
      change.set(r, best[0]);
    }
    if (!change.size) break;
    for (let i = 0; i < n; i++) {
      const y = change.get(root[i]);
      if (y !== undefined) lab[i] = y;
    }
  }
  return lab;
}

/**
 * Proposals of the lip pass on `labels`: {role: Int32Array (new label per face, -1 = unchanged), group: Int32Array (proposal patch per
 * face, -1 = none; connected proposed faces with the same new label), faces: proposed face count, groups: group count}.
 */
export function lipProposals(prep, labels, options) {
  const out = lipPass(prep, labels, options);
  const n = prep.n;
  const role = new Int32Array(n).fill(-1);
  let faces = 0;
  for (let i = 0; i < n; i++) if (out[i] !== labels[i]) { role[i] = out[i]; faces++; }
  // groups: union-find over the adjacent pairs of proposed faces with the same new label
  const par = new Int32Array(n);
  for (let i = 0; i < n; i++) par[i] = i;
  const find = x => { while (par[x] !== x) { par[x] = par[par[x]]; x = par[x]; } return x; };
  for (let k = 0; k < prep.pa.length; k++) {
    const a = prep.pa[k];
    const b = prep.pb[k];
    if (role[a] >= 0 && role[a] === role[b]) { const ra = find(a); const rb = find(b); if (ra !== rb) par[ra] = rb; }
  }
  const group = new Int32Array(n).fill(-1);
  const ids = new Map();
  for (let i = 0; i < n; i++) {
    if (role[i] < 0) continue;
    const r = find(i);
    let g = ids.get(r);
    if (g === undefined) { g = ids.size; ids.set(r, g); }
    group[i] = g;
  }
  return { role, group, faces, groups: ids.size };
}

/**
 * Parameters of the 3D view's Yellow edges slider (strength 0..100, 0 = off; user request 2026-12-09).
 * Handles both:
 *   1. Direct convex folds from a yellow outer face onto a non-yellow bevel strip (theta: 75 -> 42 -> 21.5 deg), and
 *   2. Half-quad continuations where one triangle of the ~90 deg bevel quad is already yellow (flat across the
 *      quad diagonal <= flatTol) and the second triangle is still primary / secondary / base stepping down
 *      concavely (<= ownConc) onto a plate facing the same general direction as the yellow outer face (stepDot).
 */
export function yellowEdgeParams(strength) {
  const s = Math.max(0, Math.min(100, Math.round(Number(strength) || 0)));
  if (s <= 0) {
    return { strength: 0, theta: 90, wallTheta: 90, flatTol: 0, ownConc: -90, ownConv: -90, stepDot: 1, maxw: 0, contact: 1, iters: 0 };
  }
  const lerp = (a, b, c) => (s <= 50 ? a + (b - a) * (s / 50) : b + (c - b) * ((s - 50) / 50));
  return {
    strength: s,
    theta: lerp(75, 42, 21.5),
    wallTheta: lerp(70, 42, 23.5),
    flatTol: lerp(15, 25, 35.5),
    ownConc: lerp(-50, -30, -17.5),
    ownConv: lerp(-22, -10, -1.8),
    stepDot: lerp(0.45, 0.25, 0.085),
    maxw: lerp(0.014, 0.03, 0.05),
    contact: lerp(0.2, 0.12, 0.07),
    iters: 4,
  };
}

export const YELLOW_LADDER_STEP = 2;

/**
 * Compute the monotonic activation strength map (`Uint8Array(n)`) for the Yellow edges slider (user request 2026-12-09).
 * Runs the two-tier bevel + half-quad spread cumulatively along the fixed ascending ladder `2, 4, ..., maxStrength`,
 * recording for each face the FIRST strength level at which it flips to yellow (`0` = never flips).
 * Because each level builds on the faces already flipped at lower levels, the slider is mathematically 100% monotonic:
 * dragging right ONLY adds faces and NEVER unsets any face. Also makes live scrubbing O(n) (<0.1 ms per frame).
 */
export function yellowEdgeMap(prep, labels, { target, allowFrom = new Set(), maxStrength = 100, frozen = null } = {}) {
  const { n, h, area, nrm, pa, pb, s, l } = prep;
  const trig = new Uint8Array(n);
  const maxS = Math.max(0, Math.min(100, Math.round(Number(maxStrength) || 0)));
  if (maxS < YELLOW_LADDER_STEP || target == null || target < 0 || !allowFrom.size) return trig;

  const lab = Int32Array.from(labels);
  const nE = pa.length;
  const nb = Array.from({ length: n }, () => []);
  const fPerim = new Float64Array(n);
  for (let k = 0; k < nE; k++) {
    const a = pa[k];
    const b = pb[k];
    const sk = s[k];
    const lk = l[k];
    nb[a].push([b, sk, lk]);
    nb[b].push([a, sk, lk]);
    fPerim[a] += lk;
    fPerim[b] += lk;
  }
  const fWidth = new Float64Array(n);
  for (let i = 0; i < n; i++) fWidth[i] = fPerim[i] > 1e-12 ? (2 * area[i] / fPerim[i]) : 1e9;

  const dotN = (i, j) => nrm[i * 3] * nrm[j * 3] + nrm[i * 3 + 1] * nrm[j * 3 + 1] + nrm[i * 3 + 2] * nrm[j * 3 + 2];
  const angN = (i, j) => Math.acos(Math.max(-1, Math.min(1, dotN(i, j)))) * 180 / Math.PI;

  function refreshActive() {
    const yyConv = [];
    const yyFlat = [];
    const cand = [];
    for (let k = 0; k < nE; k++) {
      const a = pa[k];
      const b = pb[k];
      if (lab[a] === target && lab[b] === target) {
        const sk = s[k];
        if (sk >= 18) yyConv.push([a, b, sk]);
        if (sk > -20 && sk < 20) yyFlat.push([a, b]);
      }
    }
    for (let i = 0; i < n; i++) {
      if ((frozen && frozen[i]) || !allowFrom.has(lab[i])) continue;
      const adj = nb[i];
      for (let m = 0; m < adj.length; m++) {
        if (lab[adj[m][0]] === target) { cand.push(i); break; }
      }
    }
    return { yyConv, yyFlat, cand };
  }

  function buildOuters(yyConv, yyFlat, wt, maxwH) {
    const outer = new Map();
    for (let m = 0; m < yyConv.length; m++) {
      const [a, b, sk] = yyConv[m];
      if (sk >= wt) {
        let oa = outer.get(a); if (!oa) { oa = []; outer.set(a, oa); } oa.push(b);
        let ob = outer.get(b); if (!ob) { ob = []; outer.set(b, ob); } ob.push(a);
      }
    }
    const extra = new Map();
    for (let m = 0; m < yyFlat.length; m++) {
      const [a, b] = yyFlat[m];
      const oa = outer.get(a);
      const ob = outer.get(b);
      if (oa && !ob && fWidth[b] <= maxwH) {
        let eb = extra.get(b); if (!eb) { eb = []; extra.set(b, eb); }
        for (let t = 0; t < oa.length; t++) eb.push(oa[t]);
      }
      if (ob && !oa && fWidth[a] <= maxwH) {
        let ea = extra.get(a); if (!ea) { ea = []; extra.set(a, ea); }
        for (let t = 0; t < ob.length; t++) ea.push(ob[t]);
      }
    }
    for (const [k, v] of extra) outer.set(k, v);
    return outer;
  }

  const par = new Int32Array(n);
  const find = x => { while (par[x] !== x) { par[x] = par[par[x]]; x = par[x]; } return x; };

  function buildPatches() {
    for (let i = 0; i < n; i++) par[i] = i;
    for (let k = 0; k < nE; k++) {
      const sk = s[k];
      if (sk > -14 && sk < 22) {
        const a = pa[k];
        const b = pb[k];
        if ((frozen && (frozen[a] || frozen[b])) || lab[a] !== lab[b]) continue;
        const ra = find(a);
        const rb = find(b);
        if (ra !== rb) par[ra] = rb;
      }
    }
    const root = new Int32Array(n);
    const parea = new Float64Array(n);
    for (let i = 0; i < n; i++) {
      const r = find(i);
      root[i] = r;
      parea[r] += area[i];
    }
    const perim = new Float64Array(n);
    const yRoots = new Set();
    const cross = [];
    for (let k = 0; k < nE; k++) {
      const a = pa[k];
      const b = pb[k];
      const ra = root[a];
      const rb = root[b];
      if (ra === rb) continue;
      const lk = l[k];
      perim[ra] += lk;
      perim[rb] += lk;
      cross.push([ra, a, rb, b, s[k], lk]);
      if (lab[b] === target && !(frozen && frozen[ra]) && allowFrom.has(lab[ra])) yRoots.add(ra);
      if (lab[a] === target && !(frozen && frozen[rb]) && allowFrom.has(lab[rb])) yRoots.add(rb);
    }
    const pEdges = cross.filter(e => yRoots.has(e[0]) || yRoots.has(e[2]));
    return { root, parea, perim, pEdges, yRoots };
  }

  let active = null;
  let patches = null;

  for (let lv = YELLOW_LADDER_STEP; lv <= maxS; lv += YELLOW_LADDER_STEP) {
    const p = yellowEdgeParams(lv);
    const maxwH = p.maxw * h;
    const wallMinAng = p.wallTheta * 0.75;

    for (let it = 0; it < 2; it++) {
      if (!active) active = refreshActive();
      let outer = buildOuters(active.yyConv, active.yyFlat, p.wallTheta, maxwH);

      // Step 1: Single-face pass on yellow-bordering candidates
      const fChg = [];
      const cand = active.cand;
      for (let ci = 0; ci < cand.length; ci++) {
        const i = cand[ci];
        if (fWidth[i] > maxwH) continue;
        const pr = fPerim[i];
        let posTl = 0;
        let allTl = 0;
        let flatWl = 0;
        let ol = 0;
        let ols = 0;
        const flatOuter = [];
        const ownConcNbs = [];
        const adj = nb[i];
        for (let m = 0; m < adj.length; m++) {
          const [j, sj, lj] = adj[m];
          if (lab[j] === target) {
            allTl += lj;
            if (sj >= p.theta) posTl += lj;
            const oj = outer.get(j);
            if (oj && sj >= -p.flatTol && sj <= p.flatTol) {
              for (let t = 0; t < oj.length; t++) {
                const fk = oj[t];
                if (angN(i, fk) >= wallMinAng) {
                  flatWl += lj;
                  flatOuter.push(fk);
                  break;
                }
              }
            }
          } else if (lab[j] === lab[i]) {
            ol += lj;
            ols += lj * sj;
            if (sj <= p.ownConc) ownConcNbs.push(j);
          }
        }
        if (allTl <= 0) continue;
        const ownS = ol > 0 ? ols / ol : -999;
        let ok = false;
        if (posTl > 0 && (posTl >= p.contact * pr || allTl >= 0.45 * pr)) {
          if (ol === 0 || ownS <= p.ownConv) ok = true;
        }
        if (!ok && flatWl >= p.contact * pr) {
          if (ol === 0) {
            ok = true;
          } else if (ownS <= p.ownConc) {
            faceCheck:
            for (let a = 0; a < ownConcNbs.length; a++) {
              for (let b = 0; b < flatOuter.length; b++) {
                if (dotN(ownConcNbs[a], flatOuter[b]) >= p.stepDot) { ok = true; break faceCheck; }
              }
            }
          }
        }
        if (ok) fChg.push(i);
      }
      if (fChg.length) {
        for (let m = 0; m < fChg.length; m++) {
          const i = fChg[m];
          lab[i] = target;
          if (trig[i] === 0) trig[i] = lv;
        }
        active = refreshActive();
        outer = buildOuters(active.yyConv, active.yyFlat, p.wallTheta, maxwH);
        patches = null;
      }

      // Step 2: Narrow flat-strip patch pass
      if (!patches) patches = buildPatches();
      const { root, parea, perim, pEdges, yRoots } = patches;
      const allT = new Map();
      const posT = new Map();
      const flatW = new Map();
      const flatNk = new Map();
      const own = new Map();
      const ownConcM = new Map();
      for (let m = 0; m < pEdges.length; m++) {
        const [ra, a, rb, b, sk, lk] = pEdges[m];
        for (const [r, me, other] of [[ra, a, b], [rb, b, a]]) {
          if (!yRoots.has(r)) continue;
          const y = lab[other];
          if (y === target) {
            allT.set(r, (allT.get(r) || 0) + lk);
            if (sk >= p.theta) posT.set(r, (posT.get(r) || 0) + lk);
            const oo = outer.get(other);
            if (oo && sk >= -p.flatTol && sk <= p.flatTol) {
              for (let t = 0; t < oo.length; t++) {
                const fk = oo[t];
                if (angN(me, fk) >= wallMinAng) {
                  flatW.set(r, (flatW.get(r) || 0) + lk);
                  let arr = flatNk.get(r);
                  if (!arr) { arr = []; flatNk.set(r, arr); }
                  arr.push(fk);
                  break;
                }
              }
            }
          } else if (y === lab[r]) {
            let e = own.get(r);
            if (!e) { e = [0, 0]; own.set(r, e); }
            e[0] += lk;
            e[1] += lk * sk;
            if (sk <= p.ownConc) {
              let arr = ownConcM.get(r);
              if (!arr) { arr = []; ownConcM.set(r, arr); }
              arr.push(other);
            }
          }
        }
      }
      const pChg = new Set();
      for (const [r, atl] of allT) {
        const pr = perim[r];
        if (pr <= 1e-12 || (2 * parea[r] / pr) > maxwH) continue;
        const oe = own.get(r);
        const ol = oe ? oe[0] : 0;
        const ownS = ol > 0 ? oe[1] / ol : -999;
        const ptl = posT.get(r) || 0;
        const fwl = flatW.get(r) || 0;
        let ok = false;
        if (ptl > 0 && (ptl >= p.contact * pr || atl >= 0.45 * pr)) {
          if (ol === 0 || ownS <= p.ownConv) ok = true;
        }
        if (!ok && fwl >= p.contact * pr) {
          if (ol === 0) {
            ok = true;
          } else if (ownS <= p.ownConc) {
            const nks = flatNk.get(r) || [];
            const ons = ownConcM.get(r) || [];
            patchCheck:
            for (let a = 0; a < ons.length; a++) {
              for (let b = 0; b < nks.length; b++) {
                if (dotN(ons[a], nks[b]) >= p.stepDot) { ok = true; break patchCheck; }
              }
            }
          }
        }
        if (ok) pChg.add(r);
      }
      if (pChg.size) {
        for (let i = 0; i < n; i++) {
          if (pChg.has(root[i])) {
            lab[i] = target;
            if (trig[i] === 0) trig[i] = lv;
          }
        }
        active = null;
        patches = null;
      }
      if (!fChg.length && !pChg.size) break;
    }
  }
  return trig;
}

/**
 * Yellow-only bevel / edge spread at `strength` (0..100; parity with lips_reference.py yellow_edge_pass).
 * Returns {labels: Int32Array, changed: Int32Array (sorted face indices)}.
 */
export function yellowEdgePass(prep, labels, { target, allowFrom = new Set(), strength = 0, frozen = null } = {}) {
  const s = Math.max(0, Math.min(100, Math.round(Number(strength) || 0)));
  const lab = Int32Array.from(labels);
  if (s < YELLOW_LADDER_STEP || target == null || target < 0 || !allowFrom.size) {
    return { labels: lab, changed: new Int32Array(0) };
  }
  const trig = yellowEdgeMap(prep, labels, { target, allowFrom, maxStrength: s, frozen });
  const changed = [];
  for (let i = 0; i < prep.n; i++) {
    if (trig[i] > 0 && trig[i] <= s) { lab[i] = target; changed.push(i); }
  }
  return { labels: lab, changed: Int32Array.from(changed) };
}
