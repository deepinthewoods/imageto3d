// 3D modal for character sets in the 3D tab: the unit's labelled LOD GLB plus the LOD choice, and Approve (key A) for the whole set.
// Bottom bar: Approve, race, module, LOD with face counts, All, wireframe. A small race x module grid shows the chosen LOD of every
// unit so an odd one stands out. Race, module, wireframe and camera carry over between sets.
//
// Approve opens a confirmation that lists the LOD and conversion of every race x module cell; confirming sends `approve` with
// args.units = {"race/module": {job, lod}} for EVERY cell shown (the server refuses with a 409 when a newer conversion or another LOD
// is current: the dialog then stays open, the item is reloaded and the changed cells are highlighted) and args.lods = the cells whose
// LOD was never saved (the server writes them with the approval). A held key never repeats the approval (modal.js mutationKey). After it the set stays in 3D while its layers are built: a
// progress bar "Building layers n/m", per-unit errors with Retry (`rebuild`), the item is polled every 2 s until the set moves on.
//
// LOD writes (DESIGN.md section 4): every write carries the set's `rev` and the `job` of each unit the user was looking at; a 409
// (stale rev, newer conversion, approved set) reloads the item and never retries. "All" returns the previous picks and the new rev;
// its Undo sends that map ONCE, with that rev, and stops on a conflict. Once the set is approved (Aligned / Completed, `item.locked`)
// the LOD selector is view-only: it changes the displayed mesh and posts nothing.
//
// Paint (Tab, user request 2026-11-27): the shown unit + LOD opens in the face role painter (facepaint.js: Blender-style navigation,
// selection, Assign with Backspace / Ctrl+Shift+A, marks, undo, Ctrl+S); the edits go to <module>/reduced/label_edits/lod_<lv>.json
// (tools/preview/v2/paint_labels.py). Unsaved edits are saved before another unit / LOD is shown and when the dialog closes.
// Aligned's Back to 3D (user 2026-12-04) opens this dialog through the router's handoff (`host.open` = {race, paint}, main.js): on the race
// the Aligned dialog showed (module: this dialog's own default for it), in Paint. Approving again builds only the units that changed since
// their published layers (repainted, another LOD / Mirror choice, code / inputs); the toast names them (`building`, `kept` of the answer).
//
// Knife (user request 2026-12-04; facepaint.js, knife.js): in Paint the Knife (K) adds edges across faces so a colour border can run where
// the user wants it (its end points snap to a vertex, or with Ctrl to a point on an edge: never inside a triangle). The cuts are saved with the unit + LOD's label edits (never in the LOD file) and the server makes the EFFECTIVE mesh
// (POST /api/v2/cut_mesh, tools/tripo_pipeline/mesh_cuts.py); this viewer shows that mesh (plain and mirrored) whenever the saved edits
// have cuts, and the face line says "n cuts". Off while the mirrored view is shown; the label review skips a unit whose LOD has cuts.
//
// Queue label review (user request 2026-11-27): beside Approve, for a set in 3D that is not approved. It queues ONE task that runs the
// whole automatic label review of the set (every race, at the LODs shown here: prepare, Sonnet judges, apply; tools/preview/v2/
// label_review_lane.py). `item.label_review` = {state, step, finished, error, totals, summary, can_queue, blocked}: the button is disabled
// with the reason while one is queued / running; a note shows "Label review queued / running: <step> / done <time>" with a link to the
// summary. Nothing is approved and no LOD pick changes; the user corrects the written edits in Paint as usual.
// Re-review changed LODs (user 2026-11-29): `item.label_review.lod_mismatch` = [{race, module, reviewed_lod, selected_lod}] (the dialog
// recomputes it from `reviewed_lods` so a pick made here counts at once) lists the units
// whose selected LOD is not the one their last review covered (the review writes edits for its LOD only). A note names them and a second
// button queues the review for just those units at the LODs selected now ({op:'label_review', units}); the user's own edits at that LOD
// still win, the edits of the old LOD stay. Same availability as Queue label review (unapproved set in 3D, none queued / running).
//
// Colour LODs (user request 2026-11-29; tools/preview/v2/colour_lod_lane.py): beside Queue label review, for a set in 3D that is not approved.
// Queues one task per unit shown (the selected race's modules; with race "All", every unit) that makes the opt-in colour-guided levels
// 0.4C / 0.2C / 0.1C beside the standard ones (same error, the geometry follows the garment colour borders). `item.colour_lod` = {can_queue,
// blocked, queued, running, failed}; each unit's `colour_lod` = {state: none | queued | running | done | failed | cancelled, levels, error}.
// A note shows "Colour LODs: running 1 / queued 2" and the toast says when the units finish; the new levels then appear in the LOD menu
// and are picked, painted and approved like the standard ones. A rebuild sets the paint edits of those levels aside (reduced/label_edits/stale/).
//
// Mirror (user decisions 2026-11-29; mirror3d.js, tools/layers/outfit_mirror.py): for an OUTFIT unit three buttons None / Left / Right
// (radio) and, with Left / Right, the centre snap slider (% of the model's height: corners that close to the centre plane are moved onto
// it instead of leaving tiny triangles). Left / Right make the FINAL outfit that anatomical half plus its reflection; the shoes
// always come from the right. With Left a second group of buttons, **Hand join** Mirrored / Wrist / Elbow (user 2026-11-29: the left hand
// is the white alignment anchor, and some meshes have complicated cuffs): Wrist (default) = the right hand cut at the game body's wrist
// ring, Elbow = the right forearm + hand cut at the elbow ring, both mirrored to the left and welded in by the layer build; Mirrored = the
// left half's own hand, nothing special. Right needs none (its hands are its own). The preview shows the right side's region (no
// stitching: holes are expected here; the built layers join). The viewer and Paint show the mirrored model (saved paint applied; a stroke on either side
// paints the source face; the other half keeps its own paint). Saved per unit like a LOD pick (POST /api/v2/mirror with the set's rev
// and the unit's job; optimistic, a 409 reloads), frozen by Approve (the confirmation shows it, the server refuses when it changed) and
// view-only afterwards. The slider previews live in Paint and is applied on release in the plain viewer; it is saved on release.
import * as THREE from 'three';
import { api } from './api.js';
import { createCleanHems } from './cleanhems.js';
import { createPainter } from './facepaint.js';
import { decodeCutMesh, expandMirrorInfo } from './knife.js';
import { lipPrep, YELLOW_LADDER_STEP, yellowEdgeMap, yellowEdgeParams } from './lips.js';
import { buildMirror, HAND_JOIN_DEFAULT, HAND_JOINS, mirrorPrep, mirrorSpec, SNAP_DEFAULT, SNAP_MAX, SNAP_STEP } from './mirror3d.js';
import { createViewer, fetchGlb, forgetGlb, hasGlb, prefetchGlb } from './viewer.js';
import { cardSettled, raceVerb, undoAction } from './actions.js';
import { confirmDialog } from './confirm.js';
import { mutationKey } from './modal.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { ago, badge, button, faceText, field, fillSelect, h, lodLabel, lodOrder, pretty, storage, toggle } from './util.js';

const MODULE_SHORT = { body_armor: 'armour', right_gauntlet_boot: 'gloves+boots', outfit: 'outfit' };
const moduleShort = module => MODULE_SHORT[module] || pretty(module);
const hasLods = unit => !!unit?.lods && Object.keys(unit.lods).length > 0;
const lodKeys = unit => lodOrder(Object.keys(unit?.lods || {})); // 0p4, 0p4c, 0p2, 0p2c, 0p1, 0p1c (colour levels only where made)
const keyOf = unit => `${unit.race}/${unit.module}`;

// Speed (user 2026-12-02: "switching races takes a long time, especially in paint mode"): every race used to wait for GET label_edits
// (a fresh derivation on the server) and then for its GLB. Now the GLB bytes are cached (viewer.js fetchGlb) and the label_edits answers per
// dialog (`infos`, checked against the item's saved-edit stamp and conversion before use); right after the first model is shown the shown
// LOD of every other unit of the set is fetched in the background (nearest races first, a few at a time), so a switch only parses.
// The reduced GLB urls carry no version: a colour LOD rebuilt in place is noticed from the item (its face count or colour_lod record
// changed) and dropped from the cache (noteUnits).
const glbSeen = new Map();        // url -> what the item said about that level when last seen (all dialogs)
const PREFETCH_PARALLEL = 3;

/** Remember the item's levels; returns the [unit, lod] whose GLB may have changed since they were last seen (their cached bytes are dropped). */
export function noteUnits(units) {
  const changed = [];
  for (const unit of units || []) {
    for (const [lod, level] of Object.entries(unit.lods || {})) {
      if (!level?.url) continue;
      const sig = `${level.faces}|${lod.endsWith('c') ? JSON.stringify(unit.colour_lod ?? null) : ''}`;
      const was = glbSeen.get(level.url);
      if (was !== undefined && was !== sig) {
        forgetGlb(level.url);
        changed.push([unit, lod]);
      }
      glbSeen.set(level.url, sig);
    }
  }
  return changed;
}

// ---- the approval of a set in 3D: shared with Multi-paint's Approve button (multipaint.js, user 2026-12-11) -------------------------
/** The unit's Mirror choice {side, snap, hand_join?} (outfit units only), or null. hand_join (Left only) is absent for the default, wrist. */
export const unitMirror = unit => (unit?.module === 'outfit' && unit.mirror?.side ? unit.mirror : null);

/** The units an approval is about: every unit of the item that is not dropped and has LODs. */
export const liveUnitsOf = item => (item?.units || []).filter(u => u.status !== 'dropped' && hasLods(u));

/** Why the item cannot be approved in 3D, or null. The server checks the same (and answers 400 with the missing units). */
export function approveBlockOf(item) {
  if (item?.error) return `Decisions unreadable: ${item.error}`;
  if (!item) return 'Loading...';
  const live = (item.units || []).filter(u => u.status !== 'dropped');
  if (!live.length) return 'No unit to approve';
  const bad = live.filter(u => u.status !== 'reduced' || !hasLods(u));
  if (bad.length) return `Not ready: ${bad.map(u => `${pretty(u.race)} ${moduleShort(u.module)} (${u.status})`).join(', ')}`;
  return null;
}

/** What an approval freezes: {"race/module": {job, lod, saved (the LOD pick is saved), mirror ('left:1.0' | null)}} of every live unit. */
export const shownUnitsOf = item => Object.fromEntries(liveUnitsOf(item).map(u => [keyOf(u),
  { job: u.job, lod: u.lod, saved: !!u.lod_saved, mirror: mirrorSpec(unitMirror(u)) }]));

/**
 * The `args` of the `approve` verb for a shown map (shownUnitsOf): `units` = {"race/module": {job, lod, mirror}} for EVERY unit (the
 * server refuses when a newer conversion, another LOD or another Mirror choice is current) and `lods` = the units whose LOD was never
 * saved (the server writes those with the approval).
 */
export const approveArgs = (shown, { autoJudge = storage.get('autoJudgeOnApprove', true) !== false } = {}) => ({
  lods: Object.fromEntries(Object.entries(shown).filter(([, v]) => !v.saved).map(([key, v]) => [key, v.lod])),
  units: Object.fromEntries(Object.entries(shown).map(([key, v]) => [key, { job: v.job, lod: v.lod, mirror: v.mirror ?? null }])),
  auto_judge: !!autoJudge,
});

/**
 * The server accepted a 3D approval (`result` = its answer): the toast with Undo, and the set's 3D card at once (user 2026-12-11; not
 * when the state was read again): it leaves the 3D tab when the answer says the set is in another stage already (nothing had to be
 * built), else it is marked `locked` (approved: no Multi-paint button) while its layers are built.
 */
export function noteApproved(itemId, result) {
  cardSettled('3d', itemId, result, { locked: true });
  // the server's undo descriptor has no rev: ask for the current one (the approval just bumped it)
  const undoable = result?.undo ? async () => {
    const rev = typeof result.rev === 'number' ? result.rev : (await api.item(itemId)).rev;
    await undoAction({ ...result.undo, rev });
    refresh().catch(() => {});
  } : null;
  // only units whose inputs changed since their published layers are built again (user 2026-12-04: `building`, `kept`)
  const building = Array.isArray(result?.building) ? result.building : null;
  const text = !building ? 'Approved: building layers'
    : !building.length ? 'Approved: nothing changed, the published layers are kept'
      : `Approved: rebuilding ${building.map(key => { const [r, m] = key.split('/'); return `${pretty(r)} ${moduleShort(m)}`; }).join(', ')}`
        + (result.kept ? ` (${result.kept} kept)` : '');
  toast(text, { undo: undoable });
}

/** What the next set opens with (race, module, camera); wireframe is kept in localStorage. */
export const carry = {
  race: storage.get('3d.race'),
  module: storage.get('3d.module'),
  view: null,
  paint: false,
};

/**
 * Recolour a loaded LOD GLB with its saved label edits (info = GET /api/v2/label_edits). Faces are numbered in the GLB FILE order
 * (meshes[m].primitives[k]), the same contract as the painter; a primitive with an edited face gets per-face vertex colours. A GLB that
 * does not match the primitive list of the server is left as it is.
 */
function applyLabelEdits(gltf, info) {
  const faces = info.edits?.faces || {};
  if (!Object.keys(faces).length) return;
  const byPrim = new Map();
  gltf.scene.traverse(node => {
    if (!node.isMesh) return;
    const a = gltf.parser.associations.get(node);
    if (!a || !Number.isInteger(a.meshes)) return;
    const key = `${a.meshes}/${a.primitives ?? 0}`;
    if (!byPrim.has(key)) byPrim.set(key, { node, m: a.meshes, k: a.primitives ?? 0 });
  });
  const meshes = [...byPrim.values()].sort((a, b) => a.m - b.m || a.k - b.k).map(e => e.node);
  const prims = info.primitives || [];
  const count = g => (g.index ? g.index.count : g.attributes.position.count) / 3;
  if (meshes.length !== prims.length || meshes.some((m, i) => count(m.geometry) !== prims[i].faces)) return;
  const colour = {};
  for (const [role, hex] of Object.entries(info.colors || {})) colour[role] = new THREE.Color(hex);
  let start = 0;
  for (const mesh of meshes) {
    const n = count(mesh.geometry);
    let edited = false;
    for (let t = 0; t < n && !edited; t++) if (faces[start + t] && colour[faces[start + t]]) edited = true;
    if (edited) {
      const g = mesh.geometry.index ? mesh.geometry.toNonIndexed() : mesh.geometry;
      const base = mesh.material.color ? mesh.material.color.clone() : new THREE.Color(1, 1, 1);
      const col = new Float32Array(n * 9);
      for (let t = 0; t < n; t++) {
        const c = faces[start + t] && colour[faces[start + t]] ? colour[faces[start + t]] : base;
        for (let k = 0; k < 3; k++) col.set([c.r, c.g, c.b], t * 9 + k * 3);
      }
      g.setAttribute('color', new THREE.BufferAttribute(col, 3));
      if (g !== mesh.geometry) mesh.geometry.dispose();
      mesh.geometry = g;
      mesh.material = mesh.material.clone();
      mesh.material.vertexColors = true;
      mesh.material.color?.set(0xffffff);
    }
    start += n;
  }
}

/** The (mesh, primitive) nodes of a loaded GLB in FILE order (the face index contract), or null when they do not match `info.primitives`. */
function fileOrderMeshes(gltf, info) {
  const byPrim = new Map();
  gltf.scene.traverse(node => {
    if (!node.isMesh) return;
    const a = gltf.parser.associations.get(node);
    if (!a || !Number.isInteger(a.meshes)) return;
    const key = `${a.meshes}/${a.primitives ?? 0}`;
    if (!byPrim.has(key)) byPrim.set(key, { node, m: a.meshes, k: a.primitives ?? 0 });
  });
  const meshes = [...byPrim.values()].sort((a, b) => a.m - b.m || a.k - b.k).map(e => e.node);
  const prims = info.primitives || [];
  const count = g => (g.index ? g.index.count : g.attributes.position.count) / 3;
  if (!meshes.length || meshes.length !== prims.length || meshes.some((m, i) => count(m.geometry) !== prims[i].faces)) return null;
  return meshes;
}

/**
 * The faces of a loaded LOD GLB as flat arrays in world space, every face in its role colour with the saved label edits applied (unless
 * they are stale): {meshes, n, pos (n x 9), col (n x 3), parent}. `cut` (knife.js decodeCutMesh: the saved edits have knife cuts) gives the
 * EFFECTIVE mesh instead of the GLB's triangles; its faces take their GLB face's colour and the edits index them. Null when the GLB does
 * not match the server's primitive list (or the cut mesh the GLB).
 */
function flatFaces(gltf, info, cut = null) {
  gltf.scene.updateMatrixWorld(true);
  const meshes = fileOrderMeshes(gltf, info);
  if (!meshes) return null;
  const count = g => (g.index ? g.index.count : g.attributes.position.count) / 3;
  const n0 = meshes.reduce((a, m) => a + count(m.geometry), 0);
  if (cut && cut.n0 !== n0) return null;
  const edits = info.stale ? {} : (info.edits?.faces || {});
  const colour = {};
  for (const [role, hex] of Object.entries(info.colors || {})) colour[role] = new THREE.Color(hex);
  const pos0 = new Float32Array(n0 * 9);
  const base0 = [];
  const origRoles0 = [];
  const v = new THREE.Vector3();
  let f = 0;
  for (const mesh of meshes) {
    const p = mesh.geometry.attributes.position;
    const idx = mesh.geometry.index;
    const base = mesh.material.color ? mesh.material.color : new THREE.Color(1, 1, 1);
    const matName = mesh.material?.name || 'uncertain';
    for (let t = 0; t < count(mesh.geometry); t++, f++) {
      for (let k = 0; k < 3; k++) {
        v.fromBufferAttribute(p, idx ? idx.getX(t * 3 + k) : t * 3 + k).applyMatrix4(mesh.matrixWorld);
        pos0.set([v.x, v.y, v.z], f * 9 + k * 3);
      }
      base0.push(base);
      origRoles0.push(matName);
    }
  }
  const n = cut ? cut.n : n0;
  const col = new Float32Array(n * 3);
  const origRoles = cut ? Array.from(cut.parent, p => origRoles0[p]) : origRoles0;
  for (let i = 0; i < n; i++) {
    const c = edits[i] && colour[edits[i]] ? colour[edits[i]] : base0[cut ? cut.parent[i] : i];
    col.set([c.r, c.g, c.b], i * 3);
  }
  return { meshes, n, pos: cut ? cut.pos : pos0, col, parent: cut ? cut.parent : null, origRoles, base0 };
}

/** Replace `meshes` of a loaded GLB by one mesh of `count` triangles (`positions` in world space, one colour per source face `src[d]`). */
function replaceMeshes(gltf, meshes, positions, count, col, src, name) {
  const colours = new Float32Array(count * 9);
  for (let d = 0; d < count; d++) {
    const s = (src ? src[d] : d) * 3;
    for (let k = 0; k < 3; k++) colours.set([col[s], col[s + 1], col[s + 2]], d * 9 + k * 3);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(colours, 3));
  geometry.computeVertexNormals();
  const material = meshes[0].material.clone();
  material.name = name;
  material.vertexColors = true;
  material.color?.set(0xffffff);
  const mesh = new THREE.Mesh(geometry, material);
  mesh.applyMatrix4(gltf.scene.matrixWorld.clone().invert());       // the positions are in world space already
  for (const old of meshes) {
    old.parent?.remove(old);
    old.geometry.dispose();
    old.material?.dispose?.();
  }
  gltf.scene.add(mesh);
  return mesh;
}

/**
 * Replace the meshes of a loaded LOD GLB by the unit's MIRRORED model (choice = {side, snap, hand_join?}; mirror3d.js, the cut of the layer build),
 * every face in its role colour with the saved label edits applied (unless they are stale). Null when it cannot be done (no plane
 * data, a GLB that does not match the server's primitive list): the caller shows the plain model. `cut`: the effective mesh of the saved
 * knife cuts (the mirror then works on it, like the layer build does on the cut shadow).
 */
function applyMirrorView(gltf, info, choice, cut = null) {
  if (!info.mirror_info || !choice?.side) return null;
  const flat = flatFaces(gltf, info, cut);
  if (!flat) return null;
  const prep = mirrorPrep(flat.pos, flat.n, flat.parent ? expandMirrorInfo(info.mirror_info, flat.parent) : info.mirror_info);
  if (!prep) return null;
  const shown = buildMirror(prep, choice.side, choice.snap, choice.hand_join);
  const mesh = replaceMeshes(gltf, flat.meshes, shown.dpos, shown.count, flat.col, shown.dsrc, 'mirrored');
  return { mesh, dsrc: shown.dsrc, flat };
}

/** Replace the meshes of a loaded LOD GLB by the EFFECTIVE mesh of its saved knife cuts, with the saved paint. Null: it cannot be done. */
function applyCutView(gltf, info, cut) {
  const flat = flatFaces(gltf, info, cut);
  if (!flat) return null;
  const mesh = replaceMeshes(gltf, flat.meshes, flat.pos.slice(), flat.n, flat.col, null, 'cut');
  return { mesh, dsrc: null, flat };
}

/** Replace the meshes of a loaded LOD GLB by one flat vertex-colored mesh (for live Yellow edges preview). Null: it cannot be done. */
function applyEditableView(gltf, info, cut = null) {
  const flat = flatFaces(gltf, info, cut);
  if (!flat) return null;
  const mesh = replaceMeshes(gltf, flat.meshes, flat.pos.slice(), flat.n, flat.col, null, cut ? 'cut' : 'editable');
  return { mesh, dsrc: null, flat };
}

export async function showModel3d(modal, host) {
  const { card, tab } = host;
  // the handoff of the router (main.js `host.open` = {race, module, paint}; user 2026-12-04: Aligned's Back to 3D opens the set on the race
  // it showed, in Paint mode). The module is the dialog's own default for that race (the one last shown here, else the race's first) unless
  // the handoff names one.
  const open = host.open || null;
  let item = null;
  const sel = { race: null, module: null };
  let wire = !!storage.get('wire', false);
  let writes = Promise.resolve();
  let shown = 0; // newest show() call, for the stale guard on messages
  const viewLods = new Map(); // "race/module" -> level displayed while the picks are locked (never saved)
  const infos = new Map();    // "race/module/job/lod" -> promise of its GET label_edits answer (see infoFor)
  const cutMeshes = new Map(); // "race/module/job/lod/<mesh sha>" -> promise of the effective mesh of saved knife cuts (see cutFor)
  let prefetchGen = 0;
  let prefetchTimer = null;

  // ---- viewer ---------------------------------------------------------------------------------------------
  const wrap = h('div', { class: 'viewer-wrap' });
  const message = h('div', { class: 'viewer-message', hidden: true });
  const gridBox = h('details', { class: 'lod-grid', open: !matchMedia('(max-width:650px)').matches });
  const notes = h('div', { class: 'viewer-notes' });
  const buildPanel = h('div', { class: 'build-panel', hidden: true });
  let feetOpposite = false;
  const camBar = h('div', { class: 'viewer-cam-bar' },
    button('Feet', () => { viewer.viewFeetSide({ opposite: feetOpposite }); feetOpposite = !feetOpposite; }, 'cam-btn', 'Side view of feet (tap again for opposite side)'),
    button('Body', () => { feetOpposite = false; viewer.resetView(); }, 'cam-btn', 'Entire body view'));
  wrap.append(message, camBar);
  // the faces / painted / marked line floats over the top of the viewer, out of the crowded bottom bar (user 2026-11-29)
  const facesText = h('span', { class: 'faces-text faces-overlay' });
  modal.body.append(h('div', { class: 'viewer-shell' }, wrap, buildPanel, gridBox, notes, facesText));
  const viewer = createViewer(wrap);
  viewer.setWireframe(wire);

  // ---- bottom bar -----------------------------------------------------------------------------------------
  const raceSelect = h('select', { class: 'race-select', title: 'Race', onchange: () => select(raceSelect.value, sel.module) });
  const moduleSelect = h('select', { title: 'Module', onchange: () => select(sel.race, moduleSelect.value) });
  const lodSelect = h('select', { title: 'Level of detail kept by the Blender reduction', onchange: () => setLod(lodSelect.value) });
  const moduleField = field('', moduleSelect);
  const allButton = button('All', () => setAll(lodSelect.value), 'lod-all', 'Use this LOD for every unit of this set');
  const wireToggle = toggle('Wire', wire, on => {
    wire = on;
    storage.set('wire', on);
    viewer.setWireframe(on);
  });
  const stepRace = d => {
    const races = raceList();
    const i = races.indexOf(sel.race) + d;
    if (i >= 0 && i < races.length) select(races[i], sel.module);
  };
  const prevRace = button('‹', () => stepRace(-1), '', 'Previous race');
  const nextRace = button('›', () => stepRace(1), '', 'Next race');
  let painter = null;
  let painting = false;
  const paintToggle = toggle('Paint', false, on => setPainting(on), 'Paint face roles and marks on this LOD, like Blender Edit Mode (Tab). '
    + 'In Paint, the Knife (K) adds edges where you want a colour border: click a start and an end point on the model (each snaps to the nearest vertex; '
    + 'hold Ctrl for a point on the nearest edge); the cut is saved with the paint.');
  const approveButton = button('Approve', () => askApprove(), 'primary', 'Approve the whole set at the chosen LODs (A)');
  const autoJudgeCheck = h('input', {
    type: 'checkbox',
    checked: storage.get('autoJudgeOnApprove', true) !== false,
    onchange: () => storage.set('autoJudgeOnApprove', autoJudgeCheck.checked),
  });
  const autoJudgeLabel = h('label', {
    class: 'auto-judge-check',
    style: 'display:inline-flex;align-items:center;gap:4px;font-size:12px;margin:0 6px 0 4px;cursor:pointer;user-select:none;',
    title: 'When ticked, automatically runs Gemini 4 Neon Medium visual judging (ankle vs knee joins, donor shoes for barefoot/malformed outfits, armour boot check) as soon as this set finishes building layers for Aligned.',
  }, autoJudgeCheck, 'Auto judge');
  const reviewButton = button('Queue label review', () => queueReview(), '', '');
  reviewButton.classList.add('label-review');
  reviewButton.hidden = true;
  const claudeCheck = h('input', { type: 'checkbox', checked: true });
  const claudeLabel = h('label', {
    class: 'label-review-claude',
    style: 'display:inline-flex;align-items:center;gap:4px;font-size:12px;margin:0 4px;cursor:pointer;user-select:none;',
    title: 'When ticked, runs Sonnet judges over 4-panel Blender sheets (highest accuracy, ~15 min). Untick to test the fast local GNN + geometry + raw-RGB + enclosed-hole pass without Claude (~20 s, no API calls).',
  }, claudeCheck, 'Claude');
  claudeLabel.hidden = true;
  const rereviewButton = button('Re-review changed LODs', () => queueReview(true), '', '');
  rereviewButton.classList.add('label-review');
  rereviewButton.hidden = true;
  const colourButton = button('Request LODs', () => queueColour(), '', '');
  colourButton.classList.add('label-review');
  colourButton.hidden = true;
  let colourBusy = false;
  let colourSeen = null;      // the colour LOD summary last drawn ("queued/running/failed counts"), to tell the user when running ones finish
  let reviewBusy = false;
  let reviewSeen = null;      // the label review state last drawn (to tell the user when a running one finishes)
  // Clean hems (user decision 2026-12-04; cleanhems.js): beside Colour LODs, runs at once; the note below shows the last run with Undo
  const cleanHems = createCleanHems({
    item: () => item, editable: () => !isLocked() && (item?.stage ?? tab) === '3d', title: () => card.title || pretty(card.name),
    before: async () => { if (painting) await painter?.flush(); await writes.catch(() => {}); },
    after: async status => {
      if (status && item) item.clean_hems = status;
      if (painting && painter && !painter.dirty) reloadPaint();   // the written edits show at once (unsaved paint is never dropped)
      await pollItem();
    },
  });
  const approveSlot = h('span', { class: 'approve-slot' }, approveButton, autoJudgeLabel, reviewButton, claudeLabel, rereviewButton, colourButton, cleanHems.button);
  // Mirror: None / Left / Right as radio buttons + the centre snap slider (outfit units only; user 2026-11-29)
  const mirrorButtons = Object.fromEntries([['none', 'None', 'No mirror: the outfit as generated'],
    ['left', 'Left', 'The final outfit = its anatomical LEFT half + the reflection (the hands come from this half, the shoes still from the right)'],
    ['right', 'Right', 'The final outfit = its anatomical RIGHT half + the reflection']]
    .map(([side, text, title]) => [side, button(text, () => setMirrorSide(side), '', title)]));
  const snapValue = h('span');
  const snapSlider = h('input', { type: 'range', min: 0, max: SNAP_MAX, step: SNAP_STEP, value: SNAP_DEFAULT,
    title: 'Centre snap: vertices this close to the centre plane (% of the model\'s height; 1 % is about 18 mm) are moved onto it '
      + 'instead of being cut, so no tiny triangles are left along the middle. 0 = a plain cut. Saved when released.' });
  snapSlider.addEventListener('input', () => previewSnap(Number(snapSlider.value)));
  snapSlider.addEventListener('change', () => commitSnap(Number(snapSlider.value)));
  snapSlider.addEventListener('pointerup', () => snapSlider.blur());      // keys go back to the dialog / painter
  const snapBox = h('span', { class: 'mirror-snap', hidden: true }, 'snap', snapSlider, snapValue);
  // Hand join (Left only; user 2026-11-29): where the right hand piece is stitched in. Plain text radio buttons like Mirror
  const handButtons = Object.fromEntries([
    ['mirrored', 'Mirrored', "Nothing special: the left half's own hand is kept and reflected like the rest of the outfit (no cut, no weld; often the arms are the same)"],
    ['wrist', 'Wrist', "The RIGHT hand cut at the game body's wrist ring (the left hand is the white alignment anchor), mirrored to the left and welded there. The default"],
    ['elbow', 'Elbow', "The RIGHT forearm + hand cut at the game body's elbow ring, mirrored to the left and welded there: for cuffs / sleeves that are complicated at the wrist"]]
    .map(([join, text, title]) => [join, button(text, () => setHandJoin(join), '', title)]));
  const handBox = h('span', { class: 'mirror-hands', hidden: true }, 'Hand join', ...HAND_JOINS.map(join => handButtons[join]));
  const handPick = new Map();   // the hand join last used per unit, for when Left comes back after Right / None
  const handText = choice => (choice?.side === 'left' && choice.hand_join ? ` ${choice.hand_join}` : '');
  const mirrorBox = h('span', { class: 'mirror-pick', hidden: true }, 'Mirror', mirrorButtons.none, mirrorButtons.left, mirrorButtons.right, snapBox, handBox);
  let snapBefore;             // the saved choice while the slider is dragged (undefined = not dragging)
  // Yellow edges (user request 2026-12-09): spreads yellow (`tertiary`) onto perpendicular-ish side/top/bottom bevel faces of primary/secondary/base.
  // Previews live in-place as you drag, commits to label_edits on release (moving it back down reverts its own faces), plus "All" for the whole set.
  let yeLive = null;          // live viewer handle for the currently shown unit + LOD (null while loading, locked, or no yellow role)
  let yeBusy = false;
  const yeValue = h('span', { class: 'yellow-edges-val', text: 'off' });
  const yeSlider = h('input', { type: 'range', min: 0, max: 100, step: YELLOW_LADDER_STEP, value: 0,
    title: 'Yellow edges: spread yellow (tertiary) onto perpendicular-ish side, top and bottom bevel faces of primary, secondary and skin. '
      + 'Higher sensitivity includes gentler folds (75 deg down to 22 deg) and wider edges; strictly monotonic. 0 = off. Previews live; saves on release.' });
  yeSlider.addEventListener('input', () => previewYellowEdges(Number(yeSlider.value)));
  yeSlider.addEventListener('change', () => commitYellowEdges(Number(yeSlider.value)));
  yeSlider.addEventListener('pointerup', () => yeSlider.blur());
  const yeAllButton = button('All', () => applyYellowEdgesAll(), 'lod-all',
    'Apply this Yellow edges sensitivity to every reduced unit of the set at its selected LOD (moving to 0 + All clears it across the set)');
  const yeBox = h('span', { class: 'yellow-edges-pick', hidden: true },
    h('span', { class: 'yellow-dot', title: 'Yellow edges: spread yellow onto perpendicular-ish side, top and bottom bevel faces' }),
    yeSlider, yeValue, yeAllButton);
  const lodLabButton = button('LOD Lab', () => {
    const unit = current();
    if (!unit || !item) return;
    const params = new URLSearchParams({ set: unit.model_set || item.name, job: unit.job || '', race: unit.race, module: unit.module });
    location.hash = `#lod_lab?${params.toString()}`;
  }, '', 'Open this unit in the LOD Lab to A/B compare reduction methods (attr_qem, budget_qem, Stage-2 cleanup)');
  const lodNote = h('span', { class: 'lod-note', hidden: true, text: 'LOD view only: approved' });
  const backButton = button('Back to 3D', () => sendBack(), '', 'Clear the 3D approval so the LODs can be changed again');
  backButton.hidden = true;
  modal.actions.classList.add('model-actions');
  modal.actions.append(approveSlot, h('span', { class: 'entry-picker' }, prevRace, nextRace, raceSelect), moduleField,
    field('LOD', lodSelect), allButton, mirrorBox, yeBox, wireToggle.label, paintToggle.label, lodLabButton, lodNote, backButton);

  // ---- data -----------------------------------------------------------------------------------------------
  const units = () => item?.units || [];
  const unitOf = (race, module) => units().find(u => u.race === race && u.module === module);
  const raceList = () => [...new Set(units().filter(hasLods).map(u => u.race))];
  const modulesOf = race => units().filter(u => u.race === race && hasLods(u)).map(u => u.module);
  const allModules = () => [...new Set(units().map(u => u.module))];
  const current = () => unitOf(sel.race, sel.module);
  /** Approved sets (Aligned / Completed): the persisted picks are frozen; the selector only changes what is displayed. */
  const isLocked = () => !!item?.locked || ['aligned', 'completed'].includes(item?.stage ?? tab);
  const shownLod = unit => (unit && isLocked() ? (viewLods.get(keyOf(unit)) ?? unit.lod) : unit?.lod);
  /** The unit's Mirror choice {side, snap, hand_join?} (outfit units only), or null. hand_join (Left only) is absent for the default, wrist. */
  const mirrorOf = unitMirror;

  // ---- caches / prefetch (user 2026-12-02) ------------------------------------------------------------------
  const infoKey = (unit, lod) => `${unit.race}/${unit.module}/${unit.job}/${lod}`;
  /** A cached label_edits answer still describes the unit: same conversion and the saved edits the item reports (a save / label review moves the stamp). */
  const infoCurrent = (info, unit, lod) => info.job === unit.job
    && (info.edits?.updated_at ?? null) === (unit.label_edits?.[lod]?.updated_at ?? null);

  function fetchInfo(unit, lod) {
    const key = infoKey(unit, lod);
    const promise = api.labelEdits({ id: item.id, race: unit.race, module: unit.module, lod });
    infos.set(key, promise);
    promise.catch(() => { if (infos.get(key) === promise) infos.delete(key); });
    return promise;
  }

  /** The unit's GET label_edits answer for `lod`: from the dialog's cache when it is still current, else from the server. */
  async function infoFor(unit, lod) {
    const cached = infos.get(infoKey(unit, lod));
    if (cached) {
      const info = await cached.catch(() => null);
      if (info && infoCurrent(info, unit, lod)) return info;
    }
    return fetchInfo(unit, lod);
  }

  /**
   * The effective mesh of the knife cuts saved with `info`'s edits (knife.js decodeCutMesh), or null without cuts; from the server's one
   * implementation, cached per saved mesh. Rejects when the cuts cannot be applied (the caller then shows the uncut model without paint).
   */
  function cutFor(unit, lod, info) {
    const ops = !info.stale && !info.edits?.error ? (info.edits?.cuts?.ops || []) : [];
    if (!ops.length) return Promise.resolve(null);
    const key = `${infoKey(unit, lod)}/${info.edits.cuts.mesh_sha256}`;
    let promise = cutMeshes.get(key);
    if (!promise) {
      promise = api.cutMesh({ id: item.id, race: unit.race, module: unit.module, lod, job: unit.job, source_sha256: info.source_sha256, cuts: ops })
        .then(data => decodeCutMesh(data, ops));
      cutMeshes.set(key, promise);
      promise.catch(() => { if (cutMeshes.get(key) === promise) cutMeshes.delete(key); });
    }
    return promise;
  }

  /** The painter's source of label_edits answers (the unit it shows, at the conversion it shows). */
  function painterInfo(target) {
    const unit = unitOf(target.race, target.module);
    return unit && unit.job === target.job ? infoFor(unit, target.lod)
      : api.labelEdits({ id: target.itemId, race: target.race, module: target.module, lod: target.lod });
  }

  /** Take a freshly read item: GLBs that may have been rebuilt in place (and their label_edits answers) leave the caches. */
  function adopt(fresh) {
    for (const [unit, lod] of noteUnits(fresh?.units)) infos.delete(infoKey(unit, lod));
    return fresh;
  }

  /** In the background: the shown LOD (GLB + label_edits) of every unit of the set, the shown race's modules first, then the nearest races. */
  function schedulePrefetch() {
    clearTimeout(prefetchTimer);
    prefetchTimer = setTimeout(prefetchSet, 120);
  }

  async function prefetchSet() {
    const mine = ++prefetchGen;
    if (!item || item.error) return;
    const races = raceList();
    const here = Math.max(0, races.indexOf(sel.race));
    const todo = units().filter(hasLods).map(unit => ({ unit, lod: shownLod(unit) }))
      .filter(({ unit, lod }) => unit.lods[lod]?.url && (!hasGlb(unit.lods[lod].url) || !infos.has(infoKey(unit, lod))))
      .sort((a, b) => Math.abs(races.indexOf(a.unit.race) - here) - Math.abs(races.indexOf(b.unit.race) - here)
        || (a.unit.module === sel.module ? 0 : 1) - (b.unit.module === sel.module ? 0 : 1));
    const worker = async () => {
      while (todo.length && mine === prefetchGen && host.isCurrent()) {
        const { unit, lod } = todo.shift();
        await Promise.all([fetchGlb(unit.lods[lod].url).catch(() => {}), infoFor(unit, lod).catch(() => {})]);
      }
    };
    await Promise.all(Array.from({ length: PREFETCH_PARALLEL }, worker));
  }

  function pick() {
    const races = raceList();
    const race = races.includes(sel.race) ? sel.race : races.includes(carry.race) ? carry.race
      : races.includes('human_male') ? 'human_male' : races[0];
    const modules = modulesOf(race);
    const module = modules.includes(sel.module) ? sel.module : modules.includes(carry.module) ? carry.module : modules[0];
    sel.race = race ?? null;
    sel.module = module ?? null;
  }

  // ---- drawing --------------------------------------------------------------------------------------------
  function drawControls() {
    const races = raceList();
    const locked = isLocked();
    fillSelect(raceSelect, races.map(r => [r, pretty(r)]), sel.race);
    prevRace.disabled = races.indexOf(sel.race) <= 0;
    nextRace.disabled = races.indexOf(sel.race) >= races.length - 1;
    fillSelect(moduleSelect, modulesOf(sel.race).map(m => [m, pretty(m)]), sel.module);
    moduleField.hidden = allModules().length <= 1;
    const unit = current();
    const autoLv = unit?.auto_lod?.lod;
    const methodTag = l => {
      const m = unit?.lods?.[l]?.method;
      return m === 'new' ? ' [new]' : m === 'old' ? ' [old]' : '';
    };
    fillSelect(lodSelect, lodKeys(unit).map(l => [l, `${lodLabel(l)} · ${faceText(unit.lods[l].faces).replace(' faces', '')}${methodTag(l)}${autoLv === l ? ' (auto)' : ''}`]), shownLod(unit));
    lodSelect.disabled = !hasLods(unit);
    lodSelect.title = unit?.auto_lod?.reason ? `Level of detail · Auto suggestion: ${unit.auto_lod.reason}` : 'Level of detail kept by the Blender reduction';
    lodLabButton.hidden = !hasLods(unit);
    allButton.disabled = locked || !hasLods(unit);
    allButton.hidden = locked;
    // (`'mirror' in unit`: an app server that was not restarted since 2026-11-29 does not know the choice; the control stays away)
    const mirrorable = unit?.module === 'outfit' && hasLods(unit) && 'mirror' in unit;
    const choice = mirrorOf(unit);
    mirrorBox.hidden = !mirrorable;
    mirrorBox.title = locked ? 'The mirror choice of an approved set cannot change: use Back to 3D first.' : '';
    for (const [side, b] of Object.entries(mirrorButtons)) {
      b.classList.toggle('on', (choice?.side ?? 'none') === side);
      b.disabled = locked || !!item?.error;
    }
    snapBox.hidden = !choice;
    snapSlider.disabled = locked || !!item?.error;
    if (choice && document.activeElement !== snapSlider) snapSlider.value = choice.snap;
    snapValue.textContent = choice ? `${Number(choice.snap).toFixed(1)} %` : '';
    handBox.hidden = choice?.side !== 'left';
    for (const [join, b] of Object.entries(handButtons)) {
      b.classList.toggle('on', (choice?.hand_join ?? HAND_JOIN_DEFAULT) === join);
      b.disabled = locked || !!item?.error;
    }
    const unitKey = unit && hasLods(unit) ? infoKey(unit, lodSelect.value) : null;
    const yeShown = !locked && !!unitKey && (yeLive ? yeLive.key === unitKey : true);
    const yeReady = !!yeLive && !!unitKey && yeLive.key === unitKey;
    const yeSaved = yeReady ? yeLive.savedStrength : (unit?.label_edits?.[lodSelect.value]?.yellow_edges ?? 0);
    yeBox.hidden = !yeShown || (yeLive === false);
    const yeDisabled = locked || painting || yeBusy || !!item?.error || !yeReady;
    yeSlider.disabled = yeDisabled;
    yeAllButton.disabled = locked || painting || yeBusy || !!item?.error || !unitKey;
    yeAllButton.textContent = yeBusy ? 'Applying...' : 'All';
    yeBox.title = yeBusy ? 'Applying Yellow edges to every unit of the set...' : painting ? 'In Paint mode use the Yellow edges slider in the Paint panel' : '';
    if (document.activeElement !== yeSlider) {
      yeSlider.value = String(yeSaved);
      yeValue.textContent = yeLabel(yeSaved, yeReady && yeSaved > 0 ? yeLive.savedAppliedCount : null);
    }
    lodNote.hidden = !locked;
    lodNote.title = 'The LOD of an approved set cannot change: use Back to 3D first. The selector only switches the displayed mesh.';
    backButton.hidden = !locked;
    const block = approveBlock();
    approveButton.hidden = locked;
    approveButton.disabled = !!block;
    approveButton.title = block || 'Approve the whole set at the chosen LODs (A)';
    const review = item?.label_review;
    autoJudgeLabel.hidden = locked || (item?.stage ?? tab) !== '3d';
    autoJudgeCheck.disabled = !!item?.error;
    reviewButton.hidden = locked || (item?.stage ?? tab) !== '3d' || !review;
    reviewButton.disabled = reviewBusy || !review?.can_queue || !!item?.error;
    claudeLabel.hidden = reviewButton.hidden;
    claudeCheck.disabled = reviewButton.disabled;
    reviewButton.title = review?.blocked ? `Not available: ${review.blocked}`
      : 'Run the automatic label review of the whole set (every race, at the LODs shown): prepare, Sonnet judges, apply. '
        + 'Nothing is approved; you correct the result in Paint as usual.';
    cleanHems.draw();
    const colour = item?.colour_lod;
    colourButton.hidden = locked || (item?.stage ?? tab) !== '3d' || !colour;
    colourButton.disabled = colourBusy || !colour?.can_queue || !!item?.error || !colourTargets(true).length;
    colourButton.title = colour?.blocked ? `Not available: ${colour.blocked}`
      : 'Request extra smooth+cleanup LOD percentages (0.8C / 0.4C / 0.2C / 0.1C) for this race or the whole set, or rebuild an existing percentage. '
        + 'A background task per unit; requested levels appear in the LOD menu when done.';
    const changed = changedLods();
    rereviewButton.hidden = reviewButton.hidden || !changed.length;
    rereviewButton.disabled = reviewBusy || !review?.can_queue || !!item?.error;
    rereviewButton.title = review?.blocked ? `Not available: ${review.blocked}`
      : `Run the label review again for just the ${changed.length} unit${changed.length === 1 ? '' : 's'} whose LOD changed since their review, `
        + 'at the LODs shown. Your own saved edits at that LOD win; nothing is approved.';
    const faces = unit?.lods?.[lodSelect.value]?.faces;
    const edits = unit?.label_edits?.[lodSelect.value];
    const editText = edits && (edits.faces || edits.marks || edits.cuts) ? ` · ${edits.faces || 0} painted · ${edits.marks || 0} marked`
      + (edits.cuts ? ` · ${edits.cuts} cut${edits.cuts === 1 ? '' : 's'}` : '') : '';
    const unsavedTag = unit.lod_saved || locked ? '' : (unit.auto_lod?.lod === lodSelect.value ? ' · auto (not saved)' : ' · not saved');
    facesText.textContent = faces != null ? faceText(faces) + unsavedTag + editText : '';
    facesText.title = unit?.auto_lod?.reason ? `Auto LOD: ${unit.auto_lod.reason}` : '';
    paintToggle.input.checked = painting;
    paintToggle.label.hidden = !hasLods(unit) && !painting;
    facesText.classList.toggle('unsaved', !!unit && !unit.lod_saved && !locked);
  }

  function drawGrid() {
    const races = [...new Set(units().map(u => u.race))];
    const modules = allModules();
    const counts = new Map();
    for (const u of units().filter(hasLods)) counts.set(u.lod, (counts.get(u.lod) || 0) + 1);
    const common = [...counts].sort((a, b) => b[1] - a[1])[0]?.[0];
    const head = h('tr', null, h('th'), modules.map(m => h('th', { text: moduleShort(m), title: pretty(m) })));
    const rows = races.map(race => h('tr', null, h('th', { text: pretty(race), class: 'race-name' }), modules.map(module => {
      const unit = unitOf(race, module);
      const ready = hasLods(unit);
      const painted = ready && Object.values(unit.label_edits || {}).some(e => e && (e.faces || e.marks));
      const cls = ['cell', !ready && 'missing', ready && unit.lod !== common && 'odd', ready && !unit.lod_saved && 'unsaved', painted && 'painted',
        race === sel.race && module === sel.module && 'sel'].filter(Boolean).join(' ');
      const text = ready ? lodLabel(unit.lod).replace('%', '') : unit ? unit.status.replace('_', ' ') : '';
      const mirrored = ready ? mirrorOf(unit) : null;
      return h('td', { class: cls, title: `${pretty(race)} ${pretty(module)}${mirrored ? ` · mirror ${mirrored.side}${handText(mirrored)}` : ''}${unit?.error ? ': ' + unit.error : ''}`,
        onclick: ready ? () => select(race, module) : null }, text, mirrored ? h('small', { class: 'mirror', text: mirrored.side === 'left' ? `mirror L${mirrored.hand_join ? ' ' + mirrored.hand_join[0].toUpperCase() : ''}` : 'mirror R' }) : null);
    })));
    gridBox.replaceChildren(h('summary', { text: 'LODs' }), h('table', null, h('thead', null, head), h('tbody', null, ...rows)));
  }

  /** Warnings the job record keeps for the shown unit (doubled shell, manual review ...), dropped / unconverted races. */
  function drawNotes() {
    const unit = current();
    const nodes = [];
    const reviewNode = reviewNote();
    if (reviewNode) nodes.push(reviewNode);
    const colourNode = colourNote();
    if (colourNode) nodes.push(colourNode);
    const cleanNode = cleanHems.note();
    if (cleanNode) nodes.push(cleanNode);
    const changedNode = mismatchNote();
    if (changedNode) nodes.push(changedNode);
    if (item?.error) nodes.push(h('div', { class: 'warn error', text: `Decisions unreadable, nothing can be changed: ${item.error}` }));
    for (const warning of unit?.warnings || []) nodes.push(h('div', { class: 'warn', text: `${pretty(unit.module)}: ${warning}` }));
    const levels = unit?.review_levels || [];
    if (levels.length) {
      const here = levels.includes(lodSelect.value);
      nodes.push(h('div', { class: 'warn' + (here ? ' error' : ''), text: `Needs review at ${levels.map(lodLabel).join(', ')}${here ? ' (this level)' : ''}` }));
    }
    for (const race of Object.keys(item?.decisions?.dropped || {})) {
      nodes.push(h('div', { class: 'drop-line' }, `Dropped: ${pretty(race)}`, button('Undrop', () => undrop(race), 'primary', 'Require this race again')));
    }
    if (item?.not_converted?.length) {
      nodes.push(h('div', { class: 'drop-line', text: 'Not converted: ' + item.not_converted.map(n => `${pretty(n.race)} (${n.reason})`).join(', ') }));
    }
    notes.replaceChildren(...nodes);
  }

  /**
   * Units whose selected LOD is not the one their last review covered, for an editable set. The same rule as the server's `lod_mismatch`
   * (label_review_lane.py), computed from `reviewed_lods` / `reviewed_modules` and the LODs shown, so a pick made here counts at once.
   */
  function changedLods() {
    const review = item?.label_review;
    if (isLocked() || !review?.reviewed_modules?.length) return [];
    const covered = review.reviewed_lods || {};
    return units().filter(u => u.status === 'reduced' && u.lod && review.reviewed_modules.includes(u.module)
      && !(keyOf(u) in covered && !covered[keyOf(u)]) && (covered[keyOf(u)] ?? null) !== u.lod)
      .map(u => ({ race: u.race, module: u.module, reviewed_lod: covered[keyOf(u)] ?? null, selected_lod: u.lod }))
      .sort((a, b) => a.race.localeCompare(b.race) || a.module.localeCompare(b.module));
  }

  /** "LOD changed since the label review: Human male armour (reviewed at 20%, now 40%) ..." or null. */
  function mismatchNote() {
    const changed = changedLods();
    if (!changed.length || (item?.stage ?? tab) !== '3d') return null;
    const list = changed.map(m => `${pretty(m.race)} ${moduleShort(m.module)} (${m.reviewed_lod
      ? `reviewed at ${lodLabel(m.reviewed_lod)}, now ${lodLabel(m.selected_lod)}` : `not reviewed, now ${lodLabel(m.selected_lod)}`})`);
    return h('div', { class: 'warn', dataset: { review: 'lod-changed' },
      text: `LOD changed since the label review: ${list.join(', ')}. The review's edits belong to the other LOD: use Re-review changed LODs.` });
  }

  /** "Label review queued / running: judging 2/8 / done 5 min ago · summary" (item.label_review), or null when there was none. */
  function reviewNote() {
    const review = item?.label_review;
    if (!review?.state) return null;
    const link = review.summary ? h('a', { href: review.summary, target: '_blank', rel: 'noopener', text: 'summary',
      title: 'Counts per unit, partial patches, failures and the judges\' notes (label_review_run.json)' }) : null;
    const totals = review.totals || {};
    const counts = review.state === 'done' || review.state === 'failed'
      ? [totals.agent_changed_faces != null ? `${totals.agent_changed_faces} faces changed` : null,
        totals.lips_applied ? `${totals.lips_applied} lips` : null,
        totals.partial_patches ? `${totals.partial_patches} partial (marked)` : null,
        totals.failures ? `${totals.failures} problem${totals.failures === 1 ? '' : 's'}` : null].filter(Boolean).join(', ') : '';
    const when = review.finished ? ` ${ago(review.finished)}` : '';
    const text = {
      queued: 'Label review queued',
      running: `Label review running: ${review.step || 'starting'}`,
      done: `Label review done${when}`,
      failed: `Label review failed${when}${review.error ? `: ${review.error}` : ''}`,
      cancelled: 'Label review cancelled',
    }[review.state] || `Label review ${review.state}`;
    return h('div', { class: review.state === 'failed' ? 'warn error' : 'drop-line', dataset: { review: review.state } },
      text, counts ? ` (${counts})` : '', link ? ' · ' : '', link);
  }

  /** The saved edits of the shown unit changed outside the painter (a label review wrote them): load them again. */
  function reloadPaint() {
    const unit = current();
    const lod = lodSelect.value;
    const url = unit?.lods?.[lod]?.url;
    if (unit) infos.delete(infoKey(unit, lod));      // the review wrote new edits: ask the server
    if (url) painter.load({ itemId: item.id, race: unit.race, module: unit.module, job: unit.job, lod, url, locked: isLocked(), force: true, mirror: mirrorOf(unit) });
  }

  /** `onlyChanged`: review just the units whose LOD changed since their review (Re-review changed LODs), at the LODs selected now. */
  async function queueReview(onlyChanged = false) {
    if (reviewBusy || !item?.label_review?.can_queue) return;
    const changed = onlyChanged ? changedLods() : [];
    if (onlyChanged && !changed.length) return;
    const live = units().filter(u => u.status === 'reduced' && hasLods(u));
    const count = onlyChanged ? changed.length : live.length;
    const which = onlyChanged ? ` (${changed.map(m => `${pretty(m.race)} ${moduleShort(m.module)} ${lodLabel(m.selected_lod)}`).join(', ')})` : '';
    const useClaude = claudeCheck.checked;
    const modeDesc = useClaude
      ? 'prepare (4-panel Blender renders), Sonnet judges, then the label edits are written.'
      : 'fast automatic pass WITHOUT Claude (Mesh-GNN v2 + posed-base geometry + raw RGB + Lips + studs + enclosed-hole fill, ~20 s, no API calls).';
    const ok = await confirmDialog({
      title: onlyChanged ? `Re-review the changed LODs of ${card.title || pretty(card.name)}?` : `Queue the label review of ${card.title || pretty(card.name)}?`,
      confirm: onlyChanged ? 'Re-review changed LODs' : (useClaude ? 'Queue label review' : 'Run auto label pass (no Claude)'),
      lines: [`${count} unit${count === 1 ? '' : 's'} at the LODs shown${which}: ${modeDesc}`,
        'Your own saved edits always win. Nothing is approved and no LOD changes. A queued review can be cancelled in the Queue tab.'] });
    if (!ok || reviewBusy || !host.isCurrent()) return;
    reviewBusy = true;
    drawControls();
    try {
      if (painting) await painter?.flush();          // unsaved paint first: the review starts from the saved edits
      await writes.catch(() => {});                  // and from the LOD picks on screen
      const units = onlyChanged ? changed.map(m => ({ race: m.race, module: m.module, lod: m.selected_lod })) : undefined;
      const result = await api.labelReview(item.name, units, { use_claude: useClaude });
      if (result?.label_review) item.label_review = result.label_review;
      toast(useClaude ? 'Label review queued' : 'Auto label pass (no Claude) queued', { ms: 2500 });
    } catch (error) {
      toast(`Label review not queued: ${error.message}`);
    } finally {
      reviewBusy = false;
    }
    await pollItem();
  }

  /** The units the Colour LODs button works on: the selected race's reduced units (`wholeSet`: every race of the set). `quiet`: no queued / running ones. */
  function colourTargets(quiet = false, wholeSet = false) {
    return units().filter(u => u.status === 'reduced' && hasLods(u) && (wholeSet || u.race === sel.race)
      && !(quiet && ['queued', 'running'].includes(u.colour_lod?.state)));
  }

  /** "Colour LODs: running 1 / queued 2 / failed 1 (human male outfit: error)" or null when nothing is going on (item.colour_lod + the units'). */
  function colourNote() {
    const summary = item?.colour_lod;
    if (!summary || (!summary.queued && !summary.running && !summary.failed)) return null;
    const parts = [summary.running ? `running ${summary.running}` : null, summary.queued ? `queued ${summary.queued}` : null,
      summary.failed ? `failed ${summary.failed}` : null].filter(Boolean);
    const failedUnits = units().filter(u => u.colour_lod?.state === 'failed');
    const failedText = failedUnits.map(u => `${pretty(u.race)} ${moduleShort(u.module)}${u.colour_lod.error ? `: ${String(u.colour_lod.error).slice(-160)}` : ''}`).join('; ');
    const live = units().filter(u => u.colour_lod?.state === 'running').map(u => u.colour_lod.step).filter(Boolean);
    return h('div', { class: summary.failed && !summary.running && !summary.queued ? 'warn error' : 'drop-line', dataset: { colour: parts.join(' / ') } },
      `Colour LODs: ${parts.join(' / ')}`, live.length ? ` (${live.join(', ')})` : '', failedText ? ` - ${failedText}` : '',
      ' · cancel or retry them in the Queue tab');
  }

  /** The Request LODs button: pick percentages (0.8C / 0.4C / 0.2C / 0.1C) + scope (selected race or whole set), then queue one task per unit. */
  async function queueColour() {
    if (colourBusy || !item?.colour_lod?.can_queue) return;
    const title = card.title || pretty(card.name);
    const LEVEL_OPTS = [
      ['0p8c', '0.8%', 'coarser / fewer polygons'],
      ['0p4c', '0.4%', 'standard default'],
      ['0p2c', '0.2%', 'finer detail'],
      ['0p1c', '0.1%', 'highest detail'],
    ];
    const haveCur = new Set(current()?.colour_lod?.levels || []);
    const selected = new Set();
    if (!haveCur.size) selected.add('0p4c');
    else if (!haveCur.has('0p2c')) selected.add('0p2c');
    else if (!haveCur.has('0p8c')) selected.add('0p8c');
    else selected.add('0p4c');
    // Default to selected race when requesting extra percentages for a unit that already has 0.4C; whole set when backfilling an older set.
    let whole = !haveCur.size;
    let okBtn = null;
    const list = h('div', { class: 'colour-units' });
    const pickedLevels = () => LEVEL_OPTS.map(([id]) => id).filter(id => selected.has(id));
    const draw = () => {
      const targets = colourTargets(false, whole);
      const levels = pickedLevels();
      const rebuilt = targets.filter(u => levels.some(lv => (u.colour_lod?.levels || []).includes(lv)));
      const lvLabel = levels.map(lv => `${lv.slice(0, -1).replace('p', '.')}C`).join(', ');
      list.replaceChildren(
        h('p', { text: levels.length
          ? `Will build ${lvLabel} for ${targets.length} unit${targets.length === 1 ? '' : 's'}: ${targets.map(u => `${pretty(u.race)} ${moduleShort(u.module)}`).join(', ')}.`
          : 'Pick at least one percentage above.' }),
        rebuilt.length ? h('p', { class: 'warn', text: `Will rebuild already-present percentage(s) and set aside their paint edits on: ${rebuilt.map(u => `${pretty(u.race)} ${moduleShort(u.module)}`).join(', ')}.` }) : null,
      );
      if (okBtn) okBtn.disabled = !levels.length || !targets.length;
    };
    const levelBoxes = h('div', { class: 'colour-levels' }, ...LEVEL_OPTS.map(([id, pct, note]) => {
      const cb = h('input', { type: 'checkbox', checked: selected.has(id), onchange: () => {
        if (cb.checked) selected.add(id); else selected.delete(id);
        draw();
      } });
      const tag = id.slice(0, -1).replace('p', '.') + 'C';
      const curMethod = current()?.lods?.[id]?.method;
      const presentText = curMethod ? ` present (${curMethod})` : ' present';
      return h('label', { class: 'colour-level-opt', title: note },
        cb, ` ${pct} (${tag})`, haveCur.has(id) ? h('span', { class: 'colour-present', text: presentText }) : null);
    }));
    const tick = h('input', { type: 'checkbox', checked: whole, onchange: () => { whole = tick.checked; draw(); } });
    draw();
    const ok = await confirmDialog({
      title: `Request LODs for ${title}`, confirm: 'Queue LODs',
      lines: ['Builds the selected smooth + cleanup LOD percentages. Existing percentages that you do not tick stay untouched along with their paint edits.',
        'Runs as a background task per unit (one at a time). Nothing is approved and no LOD pick changes.'],
      content: h('div', null, levelBoxes, list, h('label', null, tick, ' every race of the set (not just the selected race)')),
      onConfirmButton: btn => { okBtn = btn; draw(); } });
    const levels = pickedLevels();
    if (!ok || !levels.length || colourBusy || !host.isCurrent()) return;
    const targets = colourTargets(false, whole);
    if (!targets.length) return;
    colourBusy = true;
    drawControls();
    try {
      await writes.catch(() => {});
      const result = await api.colourLods(item.name, targets.map(u => ({ race: u.race, module: u.module })), levels);
      if (result?.skipped?.length) toast(`Skipped: ${result.skipped.map(s => `${pretty(s.race)} ${moduleShort(s.module)} (${s.reason})`).join('; ')}`, { ms: 5000 });
      const lvLabel = levels.map(lv => `${lv.slice(0, -1).replace('p', '.')}C`).join(', ');
      toast(`Queued ${lvLabel} for ${result?.queued?.length ?? targets.length} unit${(result?.queued?.length ?? targets.length) === 1 ? '' : 's'}`, { ms: 2500 });
    } catch (error) {
      toast(`LOD request not queued: ${error.message}`);
    } finally {
      colourBusy = false;
    }
    await pollItem();
  }

  /** Why Approve is not possible, or null. The server checks the same (and answers 400 with the missing units). */
  const approveBlock = () => approveBlockOf(item);

  function setMessage(text) {
    message.hidden = !text;
    message.textContent = text || '';
  }

  function noModelMessage() {
    const stuck = units().find(u => u.status === 'pin_missing');
    if (stuck) return `${pretty(stuck.race)} · ${pretty(stuck.module)}: ${stuck.error}. Use Back to 3D to clear the approval.`;
    return 'No converted model in this set yet';
  }

  async function show() {
    const mine = ++shown;
    yeLive = null;
    drawControls();
    drawGrid();
    drawNotes();
    const unit = current();
    const lod = lodSelect.value;
    const url = unit?.lods?.[lod]?.url;
    if (painting && url) {
      setMessage(null);
      await writes.catch(() => {});
      if (mine !== shown) return;
      await painter.load({ itemId: item.id, race: unit.race, module: unit.module, job: unit.job, lod, url, locked: isLocked(), mirror: mirrorOf(unit) });
      if (mine === shown) schedulePrefetch();
      return;
    }
    if (painting) {                       // nothing to paint on this unit: back to the viewer
      painting = false;
      wrap.classList.remove('painting');
      painter?.hide();
      paintToggle.input.checked = false;
    }
    if (!url) {
      viewer.clear();
      setMessage(unit ? `${pretty(unit.race)} · ${pretty(unit.module)}: ${unit.status}${unit.error ? ' - ' + unit.error : ''}` : noModelMessage());
      return;
    }
    setMessage('Loading...');
    try {
      // saved paint (label edits) shows in the plain viewer too (user 2026-11-28), not only in Paint mode
      // and a mirrored outfit unit is shown mirrored, with that paint (user 2026-11-29)
      const edits = unit?.label_edits?.[lod];
      const mirror = mirrorOf(unit);
      prefetchGlb(url);                   // the GLB comes in while the label edits are read (both usually cached already)
      // and saved knife cuts are shown as the cut (effective) mesh, which the paint is numbered on (user 2026-12-04)
      const needInfo = !isLocked() || (edits && (edits.faces || edits.cuts)) || mirror;
      const info = needInfo ? await infoFor(unit, lod).catch(() => null) : null;
      if (mine !== shown) return;
      let cut = null;
      let cutFailed = false;
      if (info && info.job === unit.job) {
        try { cut = await cutFor(unit, lod, info); } catch { cutFailed = true; }     // (not applicable: the uncut model, without the paint numbered on the cut one)
        if (mine !== shown) return;
      }
      let nextYe = null;
      const onLoaded = info && info.job === unit.job ? gltf => {
        if (cutFailed) return;
        const canYe = !isLocked() && Array.isArray(info.roles) && info.roles.includes('tertiary');
        let rendered = null;
        if (mirror) rendered = applyMirrorView(gltf, info, mirror, cut);
        if (!rendered && cut) rendered = applyCutView(gltf, info, cut);
        if (!rendered && canYe) rendered = applyEditableView(gltf, info, null);
        if (!rendered && !info.stale) applyLabelEdits(gltf, info);
        if (canYe && rendered) nextYe = makeYellowLive(unit, lod, info, cut, rendered);
        else if (!isLocked() && Array.isArray(info.roles) && !info.roles.includes('tertiary')) nextYe = false;
      } : null;
      const result = await viewer.load(url, { view: viewer.hasModel ? null : carry.view, onLoaded });
      if (mine === shown && result.applied) {
        yeLive = nextYe;
        drawControls();
        setMessage(null);
      }
      if (mine === shown) schedulePrefetch();
    } catch (error) {
      if (mine === shown) setMessage(`Model not loaded: ${error.message}`);
    }
  }

  function select(race, module) {
    sel.race = race;
    sel.module = module;
    pick();
    carry.race = sel.race;
    carry.module = sel.module;
    storage.set('3d.race', sel.race);
    storage.set('3d.module', sel.module);
    show();
  }

  // ---- paint mode -----------------------------------------------------------------------------------------
  /** The painter saved: the unit's edit counts show in the bottom bar and the grid without a reload. */
  function paintSaved(saved) {
    const unit = units().find(u => u.race === saved.race && u.module === saved.module && u.job === saved.job);
    if (unit) {
      unit.label_edits = { ...(unit.label_edits || {}), [saved.lod]: { faces: saved.faces, marks: saved.marks, cuts: saved.cuts || 0,
        ...(saved.yellow_edges ? { yellow_edges: saved.yellow_edges } : {}), updated_at: saved.updated_at } };
      fetchInfo(unit, saved.lod).catch(() => {});   // the cached answer is out of date now: read the saved edits again in the background
    }
    if (host.isCurrent()) { drawControls(); drawGrid(); }
  }

  function setPainting(on) {
    if (on && !hasLods(current())) on = false;
    painting = on;
    carry.paint = on;
    paintToggle.input.checked = on;
    wrap.classList.toggle('painting', on);
    viewer.setPaused?.(on);           // its canvas is hidden under the painter: no full-resolution redraw every frame behind it
    if (on) {
      painter ??= createPainter(wrap, { onSaved: paintSaved, onExit: () => setPainting(false), info: painterInfo });
      painter.show();
    } else if (painter) {
      const saving = painter.flush();
      painter.hide();
      Promise.resolve(saving).catch(() => {}).finally(() => show());   // the viewer then shows what was just saved
      return;
    }
    show();
  }

  // ---- saving ---------------------------------------------------------------------------------------------
  const enqueue = fn => { writes = writes.catch(() => {}).then(fn); return writes; };

  /** The server bumps the set's rev on every LOD write and returns it. */
  function syncRev(result) {
    if (typeof result?.rev === 'number') item.rev = result.rev;
  }

  /** A refusal: reload the item (the global 409 handler already told the user why); anything else is reported here. */
  async function failed(error, what) {
    if (error.conflict) {
      await reload();
    } else {
      toast(`${what} not saved: ${error.message}`);
    }
  }

  /** Optimistic: the unit shows the new LOD at once; the write is queued so a quick second click cannot 409 the first. */
  async function saveUnit(unit, lod) {
    const before = { lod: unit.lod, saved: unit.lod_saved };
    unit.lod = lod;
    unit.lod_saved = true;
    try {
      await enqueue(async () => {
        const result = await api.lod({ id: item.id, race: unit.race, module: unit.module, lod, job: unit.job, rev: item.rev });
        syncRev(result);
      });
      return true;
    } catch (error) {
      unit.lod = before.lod;
      unit.lod_saved = before.saved;
      await failed(error, 'LOD');
      return false;
    }
  }

  /** Save the Mirror choice of `unit` ({side, snap, hand_join?} | null), optimistic like a LOD pick; `before` = what to go back to when refused. */
  async function saveMirror(unit, choice, before = unit.mirror ?? null) {
    unit.mirror = choice;
    try {
      await enqueue(async () => {
        const result = await api.mirror({ id: item.id, race: unit.race, module: unit.module, job: unit.job, rev: item.rev,
          mirror: choice?.side ?? 'none', ...(choice ? { snap: choice.snap } : {}),
          ...(choice?.side === 'left' ? { hand_join: choice.hand_join ?? HAND_JOIN_DEFAULT } : {}) });
        syncRev(result);
        if (unit.mirror === choice) unit.mirror = result.mirror ?? null;     // the server's rounding of the snap
      });
      return true;
    } catch (error) {
      unit.mirror = before;
      await failed(error, 'Mirror');
      return false;
    }
  }

  /** None / Left / Right: the model switches at once, the choice is saved behind it (an approved set: nothing changes). */
  async function setMirrorSide(side) {
    const unit = current();
    if (!unit || unit.module !== 'outfit' || isLocked()) return;
    const now = mirrorOf(unit);
    if ((now?.side ?? 'none') === side) return;
    if (now?.side === 'left') handPick.set(keyOf(unit), now.hand_join ?? HAND_JOIN_DEFAULT);       // (remembered for when Left comes back)
    const join = handPick.get(keyOf(unit)) ?? HAND_JOIN_DEFAULT;
    const choice = side === 'none' ? null : { side, snap: now?.snap ?? SNAP_DEFAULT,
      ...(side === 'left' && join !== HAND_JOIN_DEFAULT ? { hand_join: join } : {}) };
    const saving = saveMirror(unit, choice, now);
    show();
    if (!(await saving) && host.isCurrent()) show();
  }

  /** Mirrored / Wrist / Elbow (Left only): the same choice with another hand join, saved and shown at once. */
  async function setHandJoin(join) {
    const unit = current();
    const now = mirrorOf(unit);
    if (!unit || now?.side !== 'left' || isLocked() || (now.hand_join ?? HAND_JOIN_DEFAULT) === join) return;
    const { hand_join: _old, ...rest } = now;
    handPick.set(keyOf(unit), join);
    const saving = saveMirror(unit, join === HAND_JOIN_DEFAULT ? rest : { ...rest, hand_join: join }, now);
    if (painting) painter?.setMirror(unit.mirror);
    show();
    if (!(await saving) && host.isCurrent()) show();
  }

  /** The slider moves: preview only (live in Paint; the plain viewer waits for the release). */
  function previewSnap(value) {
    const unit = current();
    const now = mirrorOf(unit);
    if (!now || isLocked()) return;
    if (snapBefore === undefined) snapBefore = now;
    unit.mirror = { ...now, snap: value };
    snapValue.textContent = `${value.toFixed(1)} %`;
    if (painting) painter?.setMirror(unit.mirror);
  }

  /** The slider is released: save the value and show it. */
  async function commitSnap(value) {
    const unit = current();
    const now = mirrorOf(unit);
    const before = snapBefore === undefined ? now : snapBefore;
    snapBefore = undefined;
    if (!now || isLocked()) return;
    const saving = saveMirror(unit, { ...now, snap: value }, before);
    show();
    if (!(await saving) && host.isCurrent()) show();
  }

  // ---- yellow edges slider (lips.js yellowEdgePass; user request 2026-12-09) -------------------------------
  function yeLabel(strength, count = null) {
    const s = Math.max(0, Math.min(100, Math.round(Number(strength) || 0)));
    if (s <= 0) return 'off';
    const deg = Math.round(yellowEdgeParams(s).theta);
    return count != null ? `${s} (${deg}° · +${count})` : `${s} (${deg}°)`;
  }

  /** Build the live preview state for the shown mesh (called inside onLoaded). `lipPrep` is computed lazily on first drag. */
  function makeYellowLive(unit, lod, info, cut, rendered) {
    const { mesh, dsrc, flat } = rendered;
    const { n, pos, origRoles, base0 } = flat;
    const roles = [...info.roles];
    const roleIdx = name => {
      let i = roles.indexOf(name);
      if (i < 0) { roles.push(name); i = roles.length - 1; }
      return i;
    };
    for (const r of origRoles) roleIdx(r);
    const validEdits = !info.stale && info.edits && !info.edits.error ? info.edits : null;
    const savedFaces = { ...(validEdits?.faces || {}) };
    const savedYe = validEdits?.yellow_edges && typeof validEdits.yellow_edges === 'object' ? validEdits.yellow_edges : null;
    const prevYeSet = new Set(
      (Array.isArray(savedYe?.faces) ? savedYe.faces : [])
        .filter(i => Number.isInteger(i) && i >= 0 && i < n && savedFaces[i] === 'tertiary'),
    );
    const baseFaces = {};
    for (const [k, role] of Object.entries(savedFaces)) {
      const i = Number(k);
      if (Number.isInteger(i) && i >= 0 && i < n && !prevYeSet.has(i)) baseFaces[k] = role;
    }
    const baseLabels = new Int32Array(n);
    const frozen = new Uint8Array(n);
    for (let i = 0; i < n; i++) baseLabels[i] = roleIdx(origRoles[i]);
    for (const [k, role] of Object.entries(baseFaces)) {
      const i = Number(k);
      baseLabels[i] = roleIdx(role);
      frozen[i] = 1;
    }
    const colour = {};
    for (const [role, hex] of Object.entries(info.colors || {})) colour[role] = new THREE.Color(hex);
    const baseCol = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      const c = baseFaces[i] && colour[baseFaces[i]] ? colour[baseFaces[i]] : base0[cut ? cut.parent[i] : i];
      baseCol.set([c.r, c.g, c.b], i * 3);
    }
    const yellowIdx = roleIdx('tertiary');
    const allowFrom = new Set(['primary', 'secondary', 'base'].map(r => roles.indexOf(r)).filter(i => i >= 0));
    const yellowColor = colour.tertiary || new THREE.Color('#F5DC14');
    const savedStrength = savedYe && Number(savedYe.strength) > 0 ? Math.max(0, Math.min(100, Math.round(Number(savedYe.strength)))) : 0;
    return {
      key: infoKey(unit, lod), unit, lod, info, cut, mesh, dsrc, n, pos, origRoles, roles,
      yellowIdx, allowFrom, yellowColor, baseCol, baseFaces, baseLabels, frozen,
      prep: null, trigger: null, savedStrength, savedAppliedCount: prevYeSet.size,
      previewStrength: null, previewChanged: null,
    };
  }

  /** Compute yellow-edge faces for `live` at `strength` (0..100) from the monotonic trigger table and repaint vertex colours in-place. */
  function paintYellowPreview(live, strength) {
    const s = Math.max(0, Math.min(100, Math.round(Number(strength) || 0)));
    let changed;
    if (s < YELLOW_LADDER_STEP) {
      changed = new Int32Array(0);
    } else {
      live.prep ||= lipPrep(live.pos, live.n);
      live.trigger ||= yellowEdgeMap(live.prep, live.baseLabels, {
        target: live.yellowIdx, allowFrom: live.allowFrom, maxStrength: 100, frozen: live.frozen,
      });
      const list = [];
      const trig = live.trigger;
      for (let i = 0; i < live.n; i++) if (trig[i] > 0 && trig[i] <= s) list.push(i);
      changed = Int32Array.from(list);
    }
    live.previewStrength = s;
    live.previewChanged = changed;
    const mask = new Uint8Array(live.n);
    for (let k = 0; k < changed.length; k++) mask[changed[k]] = 1;
    const attr = live.mesh.geometry.attributes.color;
    const arr = attr.array;
    const count = live.dsrc ? live.dsrc.length : live.n;
    const yc = live.yellowColor;
    for (let d = 0; d < count; d++) {
      const src = live.dsrc ? live.dsrc[d] : d;
      const r = mask[src] ? yc.r : live.baseCol[src * 3];
      const g = mask[src] ? yc.g : live.baseCol[src * 3 + 1];
      const b = mask[src] ? yc.b : live.baseCol[src * 3 + 2];
      for (let k = 0; k < 3; k++) { arr[d * 9 + k * 3] = r; arr[d * 9 + k * 3 + 1] = g; arr[d * 9 + k * 3 + 2] = b; }
    }
    attr.needsUpdate = true;
    return changed;
  }

  function previewYellowEdges(value) {
    if (!yeLive || isLocked() || painting || yeBusy) return;
    const s = Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
    const changed = paintYellowPreview(yeLive, s);
    yeValue.textContent = yeLabel(s, s > 0 ? changed.length : null);
  }

  async function commitYellowEdges(value) {
    const live = yeLive;
    if (!live || isLocked() || painting || yeBusy) return;
    const s = Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
    const changed = live.previewStrength === s && live.previewChanged ? live.previewChanged : paintYellowPreview(live, s);
    const applied = [];
    const newFaces = { ...live.baseFaces };
    for (let k = 0; k < changed.length; k++) {
      const idx = changed[k];
      if (live.origRoles[idx] !== 'tertiary') {
        newFaces[idx] = 'tertiary';
        applied.push(idx);
      }
    }
    const newYe = s > 0 ? { strength: s, faces: applied } : null;
    const { unit, lod, info, cut } = live;
    const validEdits = !info.stale && info.edits && !info.edits.error ? info.edits : null;
    const baseUpdatedAt = info.edits && !info.edits.error ? (info.edits.updated_at ?? null) : null;
    const body = {
      id: item.id, race: unit.race, module: unit.module, lod, job: unit.job,
      source_sha256: info.source_sha256, face_count: live.n, base_updated_at: baseUpdatedAt,
      faces: newFaces, marks: validEdits ? (validEdits.marks || []) : [],
      ...(validEdits?.lips ? { lips: validEdits.lips } : {}),
      cuts: cut ? cut.ops : [],
      yellow_edges: newYe,
    };
    const prevStrength = live.savedStrength;
    try {
      const result = await enqueue(() => api.saveLabelEdits(body));
      live.savedStrength = s;
      live.savedAppliedCount = applied.length;
      info.stale = false;
      info.edits = { ...(validEdits || {}), faces: newFaces, marks: body.marks, ...(body.lips ? { lips: body.lips } : {}),
        ...(newYe ? { yellow_edges: newYe } : {}), updated_at: result.updated_at };
      if (!newYe) delete info.edits.yellow_edges;
      unit.label_edits = { ...(unit.label_edits || {}), [lod]: { faces: result.faces, marks: result.marks, cuts: cut ? cut.ops.length : 0,
        ...(s > 0 ? { yellow_edges: s } : {}), updated_at: result.updated_at } };
      if (host.isCurrent()) {
        if (yeLive === live) {
          yeSlider.value = String(s);
          yeValue.textContent = yeLabel(s, s > 0 ? applied.length : null);
        }
        drawControls();
        drawGrid();
      }
      toast(s > 0 ? `Yellow edges (${s}): ${applied.length} face${applied.length === 1 ? '' : 's'} (${pretty(unit.race)} ${moduleShort(unit.module)})`
        : `Yellow edges cleared (${pretty(unit.race)} ${moduleShort(unit.module)})`, { ms: 2500 });
    } catch (error) {
      if (yeLive === live) {
        paintYellowPreview(live, prevStrength);
        yeSlider.value = String(prevStrength);
        yeValue.textContent = yeLabel(prevStrength, prevStrength > 0 ? live.savedAppliedCount : null);
      }
      await failed(error, 'Yellow edges');
    }
  }

  async function applyYellowEdgesAll() {
    if (isLocked() || painting || yeBusy || !item) return;
    const s = Math.max(0, Math.min(100, Math.round(Number(yeSlider.value) || 0)));
    yeBusy = true;
    drawControls();
    try {
      await writes.catch(() => {});
      const result = await api.yellowEdges(item.name, s);
      infos.clear();
      const t = result.totals || {};
      const skipped = t.skipped ? ` (${t.skipped} skipped)` : '';
      toast(s > 0
        ? `Yellow edges (${s}) applied to all: ${t.faces ?? 0} face${t.faces === 1 ? '' : 's'} across ${t.units ?? 0} unit${t.units === 1 ? '' : 's'}${skipped}`
        : `Yellow edges cleared across ${t.applied ?? 0} unit${t.applied === 1 ? '' : 's'}${skipped}`, { ms: 3500 });
      yeBusy = false;
      await reload();
    } catch (error) {
      yeBusy = false;
      await failed(error, 'Yellow edges');
    } finally {
      yeBusy = false;
      if (host.isCurrent()) drawControls();
    }
  }

  async function setLod(lod) {
    const unit = current();
    if (!unit) return;
    if (isLocked()) { // approved: view only, nothing is posted
      viewLods.set(keyOf(unit), lod);
      show();
      return;
    }
    const saving = saveUnit(unit, lod); // sets unit.lod at once, so the viewer can switch before the write is done
    show();
    if (!(await saving) && host.isCurrent()) show(); // refused: back to the saved LOD
  }

  async function setAll(lod) {
    if (isLocked()) return;
    const targets = units().filter(hasLods);
    const lacking = targets.filter(u => !u.lods[lod]);
    if (lacking.length) {
      toast(`No ${lodLabel(lod)} level for ${lacking.map(u => `${pretty(u.race)} ${pretty(u.module)}`).join(', ')}`);
      return;
    }
    const jobs = Object.fromEntries(targets.map(u => [keyOf(u), u.job])); // the conversions the user is looking at
    const before = targets.map(unit => ({ unit, lod: unit.lod, saved: unit.lod_saved }));
    targets.forEach(unit => { unit.lod = lod; unit.lod_saved = true; });
    show();
    let result;
    try {
      result = await enqueue(async () => {
        const written = await api.lod({ id: item.id, lod, all: true, jobs, rev: item.rev });
        syncRev(written);
        return written;
      });
    } catch (error) {
      before.forEach(b => { b.unit.lod = b.lod; b.unit.lod_saved = b.saved; });
      await failed(error, 'LOD');
      if (host.isCurrent()) show();
      return;
    }
    toast(`LOD ${lodLabel(lod)} set on all ${targets.length} units`, { undo: () => undoAll(result, jobs) });
  }

  /**
   * Undo of "All": the server's `previous` map goes back in ONE request (null removes a pick that did not exist), at the rev "All"
   * returned. Anything written since gives a 409: nothing is undone, the item reloads and the user decides.
   */
  async function undoAll(result, jobs) {
    try {
      const undone = await enqueue(() => api.lod({ id: item.id, units: result.previous, jobs, rev: result.rev }));
      syncRev(undone);
      toast('Undone');
    } catch (error) {
      toast(error.conflict ? 'Undo not applied: the set changed since' : `Undo failed: ${error.message}`);
    }
    await reload();
  }

  async function reload() {
    try {
      item = adopt(await api.item(card.id));
      if (host.isCurrent()) {
        pick();
        const showing = show();
        drawBadges();
        drawBuild();
        watch();
        await showing;
      }
    } catch (error) {
      toast(`Reload failed: ${error.message}`);
    }
  }

  // ---- decisions on the set ---------------------------------------------------------------------------------
  async function undrop(race) {
    await raceVerb(item, race, 'undrop_race', { onDone: async () => { refresh().catch(() => {}); await reload(); } });
  }

  async function sendBack() {
    try {
      const result = await api.action(item.id, 'unapprove', { rev: item.rev, args: { to: '3d' } });
      toast(`Sent back to 3D (now in ${result?.stage || '3D'})`);
    } catch (error) {
      if (!error.conflict) toast(`Back to 3D failed: ${error.message}`);
    }
    refresh().catch(() => {});
    await reload();
  }

  // ---- approval and layer builds ---------------------------------------------------------------------------
  let confirm = null;     // the open confirmation: {node, shown: {"race/module": {job, lod, saved}}, busy}
  let timer = null;

  const liveUnits = () => liveUnitsOf(item);
  const buildOf = unit => item?.builds?.[keyOf(unit)];
  const built = unit => ['published', 'stale'].includes(buildOf(unit)?.status);
  const shortJob = job => String(job || '').slice(0, 8);

  function closeConfirm() {
    confirm?.node.remove();
    confirm = null;
  }

  /** What the confirmation shows (and what Approve sends back): the conversion (job) and LOD of every live unit. */
  const shownUnits = () => shownUnitsOf(item);

  /** Differences between two shown maps: [{key, text}] (a unit's LOD, its conversion, a unit that appeared or went). */
  function diffShown(before, now) {
    const out = [];
    for (const key of new Set([...Object.keys(before), ...Object.keys(now)])) {
      const a = before[key];
      const b = now[key];
      if (!a || !b) { out.push({ key, text: `${key}: ${a ? 'no longer a unit of this set' : 'new unit'}` }); continue; }
      const parts = [];
      if (a.lod !== b.lod) parts.push(`LOD ${lodLabel(a.lod)} -> ${lodLabel(b.lod)}`);
      if (a.job !== b.job) parts.push(`conversion ${shortJob(a.job)} -> ${shortJob(b.job)}`);
      if ((a.mirror ?? null) !== (b.mirror ?? null)) parts.push(`mirror ${a.mirror ?? 'none'} -> ${b.mirror ?? 'none'}`);
      if (parts.length) out.push({ key, text: `${key}: ${parts.join(', ')}` });
    }
    return out;
  }

  /**
   * (Re)draw the confirmation from the units as they are NOW: the LOD and conversion of every race x module cell, the cells that
   * differ from what the reviewer saw before highlighted, and a fresh confirm required (the same dialog stays open after a 409).
   */
  function renderConfirm(changes = []) {
    const live = liveUnits();
    const races = [...new Set(live.map(u => u.race))];
    const modules = allModules();
    const unsaved = live.filter(u => !u.lod_saved);
    const changed = new Set(changes.map(c => c.key));
    const head = h('tr', null, h('th'), modules.map(m => h('th', { text: moduleShort(m), title: pretty(m) })));
    const rows = races.map(race => h('tr', null, h('th', { class: 'race-name', text: pretty(race) }), modules.map(module => {
      const unit = unitOf(race, module);
      const ready = unit && hasLods(unit);
      const cls = [unit && !unit.lod_saved && 'unsaved', changed.has(keyOf({ race, module })) && 'changed'].filter(Boolean).join(' ');
      return h('td', { class: cls, title: ready ? `conversion ${unit.job}${unit.lod_saved ? '' : ' - LOD not saved yet: it is saved with the approval'}` : '' },
        ready ? [lodLabel(unit.lod) + (unit.lod_saved ? '' : ' *'), h('small', { class: 'job', text: shortJob(unit.job) }),
          mirrorOf(unit) ? h('small', { class: 'mirror', text: `mirror ${mirrorOf(unit).side}${handText(mirrorOf(unit))} · snap ${Number(mirrorOf(unit).snap).toFixed(1)} %` }) : null] : '-');
    })));
    const box = h('div', { class: 'confirm-box' },
      h('h3', { text: `Approve ${card.title || pretty(card.name)}?` }),
      changes.length ? h('div', { class: 'confirm-changes' }, h('b', { text: 'The set changed since you looked at it. Check the highlighted cells and confirm again:' }),
        ...changes.map(c => h('div', { text: c.text }))) : null,
      h('p', { text: `The ${live.length} unit${live.length === 1 ? '' : 's'} below get their layers built at these LODs (conversion id under each LOD). `
        + 'The LODs are frozen until you use Back to 3D.' }),
      h('table', null, h('thead', null, head), h('tbody', null, ...rows)),
      unsaved.length ? h('p', { class: 'note', text: `* ${unsaved.length} LOD${unsaved.length === 1 ? ' is' : 's are'} not saved yet (the default is shown); approving saves ${unsaved.length === 1 ? 'it' : 'them'}.` }) : null,
      h('div', { class: 'confirm-buttons' }, button('Cancel', closeConfirm, '', 'Esc'), button('Approve', doApprove, 'primary', 'Enter or A')));
    const node = h('div', { class: 'confirm-overlay', tabIndex: -1 }, box);
    if (confirm) confirm.node.replaceWith(node); else modal.body.querySelector('.viewer-shell').append(node);
    confirm = { node, shown: shownUnits(), busy: false };
    node.focus();
  }

  /** Approve: show the LOD and conversion of every race x module cell first (the one place a wrong "All" would show up). */
  function askApprove() {
    const block = approveBlock();
    if (block) { toast(block); return; }
    if (confirm || isLocked()) return;
    renderConfirm();
  }

  /**
   * Confirmed. Sends `args.units` = {"race/module": {job, lod}} for EVERY unit the confirmation shows (so the server refuses when a
   * newer conversion or another LOD is current) and `args.lods` for the cells whose LOD was never saved (the server writes those
   * with the approval). Nothing else about the units is sent. A 409 keeps the dialog open: the item is reloaded and the table
   * redrawn with the differences highlighted; the reviewer has to confirm again.
   */
  async function doApprove() {
    if (!confirm || confirm.busy) return;
    const mine = confirm;
    mine.busy = true;
    mine.node.querySelectorAll('button').forEach(b => { b.disabled = true; });
    let done = false;
    try {
      // the table on screen (mine.shown) must be what the units are NOW, at the click and again after the pending saves: otherwise
      // nothing is sent, the table is redrawn with the differences and a fresh confirm is required
      const early = diffShown(mine.shown, shownUnits());
      if (early.length) { renderConfirm(early); return; }
      // unsaved paint first (2026-12-05: painting then approving at once left the edits unsaved, refused afterwards as "approved");
      // a refused / failed save stops the approval: the painter's toast says why and the edits stay in this browser
      if (painting && painter && (await painter.flush()) === false) { closeConfirm(); return; }
      await writes.catch(() => {});             // pending LOD saves first, so the rev is the newest
      if (confirm !== mine) return;
      const drift = diffShown(mine.shown, shownUnits());
      if (drift.length) { renderConfirm(drift); return; }    // what the cells show changed behind the dialog: look again
      // (`mirror` = the choice shown, 'left:1.0' | null: the server refuses the approval when the unit's saved choice is another one)
      const result = await api.action(item.id, 'approve', { rev: item.rev, args: approveArgs(mine.shown, { autoJudge: autoJudgeCheck.checked }) });
      done = true;
      closeConfirm();
      noteApproved(item.id, result);           // the toast with Undo; the 3D card changes at once
    } catch (error) {
      if (error.conflict && confirm === mine && [null, 'rev', 'job', 'lod', 'changed'].includes(error.code)) {
        await changedUnderDialog(mine, error);
        return;
      }
      if (confirm === mine) closeConfirm();
      if (!error.conflict) toast(`Approve failed: ${error.message}`);
    } finally {
      if (confirm === mine && !done) { mine.busy = false; mine.node.querySelectorAll('button').forEach(b => { b.disabled = false; }); }
    }
    refresh().catch(() => {});
    await reload();
  }

  /** The server says the set changed since the confirmation was drawn: reload it and show the confirmation again with the differences. */
  async function changedUnderDialog(old, error) {
    try {
      item = adopt(await api.item(card.id));
    } catch (reloadError) {
      closeConfirm();
      toast(`Reload failed: ${reloadError.message}`);
      return;
    }
    if (!host.isCurrent()) return;
    pick();
    show();
    drawBadges();
    drawBuild();
    watch();
    if (isLocked() || approveBlock()) { closeConfirm(); toast(isLocked() ? 'Not approved: the set was approved elsewhere' : `Not approved: ${approveBlock()}`); return; }
    const server = [].concat(error.body?.changes ?? []).map(c => ({ key: '', text: typeof c === 'string' ? c : c?.message || JSON.stringify(c) }));
    let changes = diffShown(old.shown, shownUnits());
    if (!changes.length) changes = server.length ? server : [{ key: '', text: 'The set was changed elsewhere (revision). The cells are as shown now.' }];
    renderConfirm(changes);
  }

  async function retry(unit) {
    try {
      await api.action(item.id, 'rebuild', { rev: item.rev, args: { race: unit.race, module: unit.module } });
      toast(`Rebuilding ${pretty(unit.race)} ${moduleShort(unit.module)}`);
    } catch (error) {
      if (!error.conflict) toast(`Retry failed: ${error.message}`);
    }
    await pollItem();
  }

  /** "Building layers n/m", the units still working and the failed ones with their error and Retry. */
  function drawBuild() {
    if (!item?.decisions?.lod_approval) { buildPanel.hidden = true; return; }
    const live = liveUnits();
    const done = live.filter(built).length;
    const failed = live.filter(u => buildOf(u)?.status === 'failed');
    const working = live.filter(u => ['queued', 'building'].includes(buildOf(u)?.status) || ['queued', 'running', 'stalled'].includes(buildOf(u)?.task?.state));
    const moved = item.stage && item.stage !== '3d';
    const nodes = [h('div', { class: 'build-line' },
      h('strong', { text: moved ? `Layers built ${done}/${live.length}` : `Building layers ${done}/${live.length}` }),
      h('progress', { max: Math.max(live.length, 1), value: done }))];
    if (moved) {
      nodes.push(h('div', { class: 'build-line' }, `The set is now in ${pretty(item.stage)}.`,
        button(`Open in ${pretty(item.stage)}`, () => host.openIn?.(item.stage), 'primary')));
    }
    for (const unit of failed) {
      nodes.push(h('div', { class: 'build-error' }, h('b', { text: `${pretty(unit.race)} ${moduleShort(unit.module)}: build failed` }),
        h('pre', { text: buildOf(unit).error || 'no error text' }), button('Retry', () => retry(unit), '', 'Build this unit again')));
    }
    if (working.length) {
      nodes.push(h('div', { class: 'build-working', text: working.map(u => {
        const b = buildOf(u);
        const ps = b.post_select?.status === 'running' ? ` (post-select: ${b.post_select.step || 'running'})` : '';
        return `${pretty(u.race)} ${moduleShort(u.module)}: ${b.task?.state === 'stalled' ? 'stalled' : b.status}${ps}${b.task?.elapsed != null ? ` ${Math.round(b.task.elapsed)}s` : ''}`;
      }).join(' · ') }));
    }
    buildPanel.replaceChildren(...nodes);
    buildPanel.hidden = false;
  }

  const drawBadges = () => modal.setBadges([badge(item?.stage || card.stage || tab), ...((item?.card || card).badges || []).map(b => badge(b.text, b.tone, b.title))]);

  /** Re-read the item while layers are being built (no viewer reload): progress, errors, and the move to Aligned. */
  async function pollItem() {
    try {
      const fresh = await api.item(card.id);
      if (!host.isCurrent()) return;
      item = adopt(fresh);
      drawBadges();
      drawControls();
      drawGrid();
      drawNotes();
      drawBuild();
      const state = item.label_review?.state ?? null;
      if (reviewSeen === 'running' && (state === 'done' || state === 'failed')) {
        toast(state === 'done' ? 'Label review done: the edits are in Paint' : `Label review failed: ${item.label_review.error || 'see the summary'}`, { ms: 6000 });
        if (painting && painter && !painter.dirty) reloadPaint();   // the written edits show at once (unsaved paint is never dropped)
      }
      reviewSeen = state;
      const colour = item.colour_lod;
      const colourBusyNow = !!(colour && (colour.queued || colour.running));
      if (colourSeen && !colourBusyNow) {
        toast(colour?.failed ? 'LOD request failed: see the note above or the Queue tab' : 'LODs done: the requested levels are now in the LOD menu', { ms: 6000 });
      }
      colourSeen = colourBusyNow ? 'busy' : null;
    } catch { /* the next poll tries again */ }
    watch();
  }

  function watch() {
    const reviewing = ['queued', 'running'].includes(item?.label_review?.state);    // a label review: the note follows its step
    const colouring = !!(item?.colour_lod && (item.colour_lod.queued || item.colour_lod.running));    // colour LODs: the note follows the tasks
    const busy = reviewing || colouring || (!!item?.decisions?.lod_approval && item?.stage === '3d' && liveUnits().some(u => !built(u)));
    if (busy && !timer) timer = setInterval(pollItem, 2000);
    if (!busy && timer) { clearInterval(timer); timer = null; }
  }

  modal.setKeyHandler(event => {
    if (confirm) {
      if (event.key === 'Escape') closeConfirm();
      else if (event.key === 'Enter' || event.key.toLowerCase() === 'a') return mutationKey(event, doApprove);   // a fresh press, never a repeat
      return true;                          // nothing else (arrows, other shortcuts) reaches the dialog while the confirmation is open
    }
    if (event.key === 'Tab') { event.preventDefault(); setPainting(!painting); return true; }   // Blender's Edit Mode key
    if (event.key.toLowerCase() === 'a' && !isLocked()) return mutationKey(event, askApprove);   // opens the confirmation once per press
    return false;
  });

  // ---- start ----------------------------------------------------------------------------------------------
  modal.setTeardown(() => {
    carry.view = viewer.hasModel ? viewer.getView() : carry.view;
    clearInterval(timer);
    timer = null;
    clearTimeout(prefetchTimer);
    prefetchGen++;               // a running prefetch stops after its current file
    viewer.dispose();
    painter?.dispose();          // saves unsaved label edits first
  });
  modal.setBadges([badge(card.stage || tab), ...(card.badges || []).map(b => badge(b.text, b.tone, b.title))]);
  setMessage('Loading...');
  try {
    item = adopt(await api.item(card.id));
  } catch (error) {
    if (host.isCurrent()) setMessage(`Details not available: ${error.message}`);
    return;
  }
  if (!host.isCurrent()) return;
  reviewSeen = item.label_review?.state ?? null;
  colourSeen = item.colour_lod && (item.colour_lod.queued || item.colour_lod.running) ? 'busy' : null;
  if (open?.race && raceList().includes(open.race)) {
    sel.race = open.race;
    if (open.module) sel.module = open.module;
  }
  pick();
  if (open?.race && sel.race === open.race) {         // remembered like a race picked here
    carry.race = sel.race;
    carry.module = sel.module;
    storage.set('3d.race', sel.race);
    storage.set('3d.module', sel.module);
  }
  drawGrid();
  drawBuild();
  watch();
  if (!sel.race) {
    drawControls();
    drawNotes();
    setMessage(noModelMessage());
    return;
  }
  if (open?.paint || carry.paint) setPainting(true); else show();
}
