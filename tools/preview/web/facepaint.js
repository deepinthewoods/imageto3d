// Face role painting in the 3D modal (user request 2026-11-27): fix the garment role ("material") of faces of a reduced LOD the way the
// user does it in Blender's Edit Mode, and mark faces for a later review pass. Saved per module + LOD through /api/v2/label_edits
// (tools/preview/v2/paint_labels.py has the file contract; face index = position in the GLB's primitives in FILE order, mesh 0 primitive 0..n,
// triangles in index order; the role of a face is its primitive's material name).
//
// Blender behaviour copied (the user's 5.1 prefs: left-click select, turntable orbit, no orbit-around-selection, no zoom-to-mouse,
// wheel / dolly not inverted, Ctrl+MMB dolly on the vertical axis, auto perspective ON, drag threshold 3 px):
//   right drag orbit (turntable about the up axis), middle drag or Shift+drag pan (user 2026-11-27), Ctrl+drag dolly (drag up = in), wheel zoom (x1.2 per notch); wheel and
//   dolly zoom towards the surface point under the mouse (Zoom to Mouse Position, user request 2026-11-27; the orbit target moves with it);
//   numpad 1 / 3 / 7 front / right / top (Ctrl = opposite), 9 opposite side, 5 ortho, 2 4 6 8 orbit 15 deg, . frame selected, Home frame all;
//   an axis view switches to ortho and orbiting switches back (auto perspective).
//   LMB click = select that face only (click on nothing = deselect all) and make its role the active one (the "active material");
//   Shift+click toggles a face, LMB drag = box select (Shift extends, Ctrl subtracts), A / Alt+A select / deselect all, Ctrl+I invert,
//   L / Shift+L (de)select linked under the cursor, Ctrl+L linked of the selection, Ctrl+Numpad+ / - grow / shrink,
//   H / Shift+H / Alt+H hide selected / unselected / reveal, Alt+Z X-ray (box and click then also take hidden-behind faces).
//   Assign: Backspace (the mouse's side button C, MacroMouse sends it to browsers) or Ctrl+Shift+A (the pipeline add-on's key):
//   the active role goes to the selected faces; with "Mirror X" also to the face nearest each one's mirror across x = 0
//   (pipeline.assign_symmetrical: same role on both sides). Box select / Shift+click never change the active role.
//   M marks / unmarks the selected faces; Ctrl+Z / Ctrl+Shift+Z undo / redo assigns and marks; Ctrl+S saves; Tab leaves paint mode.
// Lips (user request 2026-11-27, lips.js): proposes the outer layer's role for the thin strips ("lips") where a garment layer rolls down to
// the one under it; a strength slider, a preview (proposed faces tinted in their new role and outlined cyan; Shift+click on one excludes
// its whole proposal patch, drawn dimmed), Apply lips (one undo step) and Select lips. Applied / rejected faces are saved with the edits
// (`lips` in the edits file, paint_labels.py) so the rule can be tuned from the user's choices.
// Mirror (user decisions 2026-11-29, mirror3d.js): an outfit unit whose Mirror choice is Left / Right is shown as that half plus its
// reflection (the hands from the right at the wrist / elbow, or the chosen half's own with the 'mirrored' hand join: mirror3d.js), the model the layer build makes. Every shown triangle maps to its SOURCE face
// (model.dsrc); all the state (role, selection, marks, hidden, undo) stays per source face, so a click, a box or a stroke on EITHER
// side acts on the source face and both sides always look the same, and the saved file keeps the face indices of the GLB. The faces
// of the half that is not shown (model.absent) keep their paint and marks and cannot be selected, hidden or changed (Select all,
// Clear marks, Lips and the box only reach shown faces): switch the side to edit them (the user's way: Left for the body, Right for
// the right foot; with Left and a Wrist / Elbow hand join the right hand (or forearm + hand) is shown on both sides, so painting either one paints the right side's faces of that region). Undo / redo work across a switch (their faces are source faces).
// "Mirror X" (the nearest face across x = 0) is switched off while the unit's own mirror is shown: it would only reach faces that
// are not shown. With no Mirror choice the display is the GLB itself, as before.
// Knife (user request 2026-12-04; knife.js, tools/tripo_pipeline/mesh_cuts.py): low-poly faces are big, so a colour border could only follow
// the edges the reduction left. The Knife (button or K) adds edges: click a start point on the surface, move (a live preview line shows where
// the cut will run: the straight screen line projected onto the surface, across every face between the two points), click the end point to
// commit; Shift+click commits and goes on from that point; Esc drops the start point, a second Esc (or K) leaves the tool.
// END POINTS NEVER LIE INSIDE A TRIANGLE (user change 2026-12-04): every point (start, end, each chained one) snaps to the nearest VERTEX of
// the face under the mouse; while CTRL is held it is the nearest point on the nearest EDGE of that face instead (near an end of the edge:
// that vertex). The marker under the mouse shows the snap target live (yellow = a vertex, light blue = a point on an edge), so no face is
// fanned around an end point. Ctrl does nothing else while the Knife is on (no remove-from-selection click, no box). The LOD file is
// never changed: the cut ops are saved WITH the label edits (`cuts`), and the server's one implementation makes the EFFECTIVE mesh (POST
// /api/v2/cut_mesh) that is shown, painted and built. The first piece of a cut face keeps the face's number and the other pieces are
// appended, so paint, marks, selection and the undo stack stay valid; the pieces start with the role / mark / selection of the face they
// were cut from. A cut is one undo step (Ctrl+Z removes it; the faces painted after it are undone before it, as always). The edges made by
// cuts are drawn as thin light lines. The Knife is off while the unit's mirrored view is shown (switch Mirror to None to cut: the cuts
// stay, and are shown and built mirrored), while Original is shown, and on an approved set.
// Remove (user request 2026-12-05; tools/tripo_pipeline/mesh_remove.py): the last swatch, "remove" (dark grey), is painted like a role
// (click / box / Assign, Mirror X, either side of a mirrored unit, undo, save) but is not a garment colour: the faces painted with it are
// DELETED from the unit's mesh when the set is built (the post-select step) and every hole that leaves is closed with new triangles in
// the role of the faces round it; a patch that reaches an open edge of the mesh is just trimmed. "Hide removed" stops drawing those faces
// (not pickable, not selected; still painted and saved) so the model can be judged without them; the closed hole itself is made by the
// server-side build only and shows in Aligned. The server names the role (`remove_role` of GET label_edits); the lips never propose it.
// Picking renders face ids into an offscreen buffer, so a click hits the visible face and a box takes only visible faces (Blender's
// solid mode); in X-ray the projected face centres decide (Blender's face dots).
import * as THREE from 'three';
import { api } from './api.js';
import { cutEdgePositions, cutPlane, decodeCutMesh, endRef, expandMirrorInfo, nearestCorner, plainCutMesh, previewPath, rayHit, snapHit } from './knife.js';
import { lipPrep, lipProposals, strengthParams, YELLOW_LADDER_STEP, yellowEdgeMap, yellowEdgeParams } from './lips.js';
import { buildMirror, mirrorPrep, mirrorSpec, plainDisplay } from './mirror3d.js';
import { createNavigation } from './nav.js';
import { loadGltf } from './viewer.js';
import { toast } from './toast.js';
import { button, h, lodLabel, pretty, storage } from './util.js';

const ORANGE = new THREE.Color('#ffa000');        // Blender's selected edge / face colour
const WHITE = new THREE.Color('#ffffff');
const LIP_TINT = 0.3;                              // proposed lip faces: their new role's colour, lightened
const LIP_DIM = 0.5;                               // excluded lip faces: their current colour, darkened
const LIP_DEBOUNCE = 100;
const SELECT_MIX = 0.42;
const DRAG_THRESHOLD = 3;
const PICK_RADIUS = 6;                             // css px searched around the cursor when the pixel under it is background
const UNDO_LIMIT = 200;
const STASH = 'paint.unsaved.';                    // localStorage key prefix of edits whose save failed (restored on the next load)

/**
 * `info(target)` (optional) = a promise of the target's GET /api/v2/label_edits answer: the 3D modal passes its per-dialog cache (prefetched
 * for every race, user 2026-12-02) so a switch does not wait for the server; without it the painter asks the server itself.
 *
 * Several painters side by side (the Multi-paint view, user request 2026-12-11; multipaint.js) use the opt-in options, all off by default:
 * `headless` (the side panel is built but not put on the page: the owner draws its own swatches / status from `roles()`, `stats()`,
 * `notes()` and `onDraw`), `keysActive` (false: this painter ignores the keyboard until `setKeysActive(true)`; the owner gives the keys
 * to the painter under the mouse), `fixedPivot` (nav.js: orbit / zoom only about the pivot the owner sets), `onView` (every camera
 * change), `onActiveRole(name)` (the user made a role active by clicking a face), `onDraw` (the panel's state was redrawn) and
 * `onSelect` (a selection change left faces selected; Multi-paint then clears the other panes: one selection on the screen, user 2026-12-11).
 * Fast page / unit switches of Multi-paint (user 2026-12-11), also opt-in: `backgroundSave` (load() does not wait for the save of the
 * model it replaces: that save is started at once, with the edits as they are, and goes on behind the new model; its promise is
 * `outgoing`, a failure stashes the edits and tells the user as always; the owner must not let `info` answer for a unit whose save is
 * still running), `cut(target, info, ops)` (a promise of the decoded effective mesh of saved knife cuts, knife.js decodeCutMesh: the
 * owner's cache instead of a POST /api/v2/cut_mesh per load; the mesh is shared and never modified) and `onSaveFailed(target)`.
 */
export function createPainter(container, { onSaved = () => {}, onExit = () => {}, info: infoOf = null, headless = false, keysActive: keysOn = true,
  fixedPivot = false, onView = () => {}, onActiveRole = () => {}, onDraw = () => {}, onSelect = () => {},
  backgroundSave = false, cut: cutOf = null, onSaveFailed = () => {} } = {}) {
  // ---- DOM --------------------------------------------------------------------------------------------------
  const root = h('div', { class: 'paint-root' + (headless ? ' paint-headless' : ''), hidden: true });
  const canvasBox = h('div', { class: 'paint-canvas' });
  const boxRect = h('div', { class: 'paint-box', hidden: true });
  const message = h('div', { class: 'viewer-message', hidden: true });
  const panel = h('div', { class: 'paint-panel' });
  canvasBox.append(boxRect);
  if (headless) root.append(canvasBox, message); else root.append(canvasBox, panel, message);
  container.append(root);

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(devicePixelRatio || 1);
  canvasBox.prepend(renderer.domElement);
  const canvas = renderer.domElement;
  canvas.tabIndex = -1;

  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#3d3d3d');   // Blender's default viewport grey
  scene.add(new THREE.HemisphereLight(0xffffff, 0x5a6070, 1.7));
  // navigation (orbit / pan / dolly / wheel / numpad, zoom to the surface under the mouse) is nav.js, shared with viewer.js; the left
  // button stays the painter's (selection)
  const navigation = createNavigation(canvas, { fov: 40, size: () => size(), request: () => request(), leftNavigates: false, fixedPivot,
    hitTest: ray => (model ? ray.intersectObject(model.mesh, false)[0]?.point ?? null : null),
    // every orbit / pan / zoom step: only the Ortho button depends on the view (a full drawPanel() rebuilt the swatches and
    // serialised every edit for isDirty() on each mouse move, which made navigation laggy on painted LODs)
    onChange: () => { orthoBtn?.classList.toggle('on', !!nav.ortho); onView(); } });
  const persp = navigation.persp;
  const ortho = navigation.orthoCam;
  const head = new THREE.DirectionalLight(0xffffff, 1.5);   // a light that follows the view (studio-like)
  head.position.set(-0.4, 0.6, 1);
  const headOrtho = head.clone();
  head.target.position.set(0, 0, -1);
  headOrtho.target.position.set(0, 0, -1);
  persp.add(head, head.target);
  ortho.add(headOrtho, headOrtho.target);
  scene.add(persp, ortho);

  const idScene = new THREE.Scene();
  const idTarget = new THREE.WebGLRenderTarget(1, 1, { depthBuffer: true });
  const idMaterial = new THREE.ShaderMaterial({
    vertexShader: 'attribute vec3 idColor; varying vec3 vId; void main() { vId = idColor; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'varying vec3 vId; void main() { gl_FragColor = vec4(vId, 1.0); }',
    side: THREE.DoubleSide,
  });

  const surface = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, flatShading: true,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
  surface.onBeforeCompile = shader => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <dithering_fragment>',
      '#include <dithering_fragment>\n\tif (!gl_FrontFacing) gl_FragColor.rgb *= 0.45;');   // inside of a face: darker, same role colour
  };
  const markMaterial = new THREE.ShaderMaterial({        // white screen-space stripes over marked faces, independent of the role colour
    uniforms: { uScale: { value: renderer.getPixelRatio() } },
    vertexShader: 'void main() { gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'uniform float uScale; void main() { float s = mod(gl_FragCoord.x + gl_FragCoord.y, 10.0 * uScale); if (s > 3.5 * uScale) discard; gl_FragColor = vec4(1.0, 1.0, 1.0, 0.9); }',
    side: THREE.DoubleSide, transparent: true, depthWrite: false,
  });
  const wireMaterial = new THREE.LineBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.35, depthWrite: false });
  const selEdgeMaterial = new THREE.LineBasicMaterial({ color: ORANGE, depthWrite: false });
  const markEdgeMaterial = new THREE.LineBasicMaterial({ color: 0xffffff, depthWrite: false });
  const lipEdgeMaterial = new THREE.LineBasicMaterial({ color: 0x00e5ff, depthWrite: false });
  const lipOffEdgeMaterial = new THREE.LineBasicMaterial({ color: 0x6a7280, depthWrite: false });
  // knife: the edges cuts made (subtle, always shown), the preview line (drawn over everything) and the picked points
  const cutEdgeMaterial = new THREE.LineBasicMaterial({ color: 0xd8f6ff, transparent: true, opacity: 0.55, depthWrite: false });
  const knifeLineMaterial = new THREE.LineBasicMaterial({ color: 0xffe14a, depthTest: false, depthWrite: false, transparent: true });
  const knifeBadMaterial = new THREE.LineBasicMaterial({ color: 0xff5a4a, depthTest: false, depthWrite: false, transparent: true, opacity: 0.8 });
  const knifeDotMaterial = new THREE.PointsMaterial({ color: 0xffe14a, size: 10, sizeAttenuation: false, depthTest: false, depthWrite: false, transparent: true });
  const knifeEdgeDotMaterial = new THREE.PointsMaterial({ color: 0x7fe9ff, size: 10, sizeAttenuation: false, depthTest: false, depthWrite: false, transparent: true });
  const knifeLine = new THREE.Line(new THREE.BufferGeometry(), knifeLineMaterial);
  const knifeDots = new THREE.Points(new THREE.BufferGeometry(), knifeDotMaterial);          // end points snapped to a vertex
  const knifeEdgeDots = new THREE.Points(new THREE.BufferGeometry(), knifeEdgeDotMaterial);  // end points on an edge (Ctrl)
  knifeLine.renderOrder = 9;
  knifeDots.renderOrder = knifeEdgeDots.renderOrder = 10;
  knifeLine.visible = knifeDots.visible = knifeEdgeDots.visible = false;
  knifeLine.frustumCulled = knifeDots.frustumCulled = knifeEdgeDots.frustumCulled = false;
  scene.add(knifeLine, knifeDots, knifeEdgeDots);
  const raycaster = new THREE.Raycaster();

  // ---- state ------------------------------------------------------------------------------------------------
  let model = null;          // {key, info, n, pos, centers, orig, cur, sel, mark, hidden, geom, mesh, ..., ro, roles, colors}
  let active = 0;            // active role index
  let showOriginal = false;
  let wire = !!storage.get('paint.wire', false);
  let marksOn = storage.get('paint.marks', true) !== false;   // show the review marks (stripes); off only hides them
  let xray = false;
  let mirror = !!storage.get('paint.mirror', false);
  let hideRemoved = !!storage.get('paint.hideRemoved', false);   // do not draw the faces painted `remove` (the build deletes them and closes the hole)
  const nav = navigation.state;
  let savedView = null;      // relative view kept across loads
  let undoStack = [];
  let redoStack = [];
  let savedKey = '';
  let baseUpdatedAt = null;
  let loads = 0;
  let saving = null;
  let savingModel = null;    // the model `saving` is for (with `backgroundSave` it may no longer be the shown one)
  let outgoing = Promise.resolve(true);   // the save load() last started for the model it replaced (resolves false when it failed)
  let visible = false;
  let running = true;
  let needsRender = true;
  let mouse = null;          // last pointer position over the canvas (css px, canvas relative)
  let drag = null;           // the left button's {kind: 'select', ...} (navigation drags are nav.js's)
  let lipsOn = false;        // lip preview shown
  let lipStrength = Math.max(0, Math.min(100, Number(storage.get('paint.lips', 50)) || 0));
  let lipResult = null;      // lipProposals() of the current labels: {role, group, faces, groups}
  const lipExcluded = new Set();   // faces the user excluded (Shift+click); a proposal patch holding any of them is excluded
  let lipTimer = null;
  let lipsSaved = [];        // lips record entries of the saved file: {strength, at, faces, roles (applied role per face), rejected}
  let lipsSession = [];      // Apply lips ops since the last save (op.lips = {strength, at, rejected, undone})
  let yellowEdgesSaved = null; // Yellow edges record ({strength, faces: [int]}): the 3D view's slider or Paint's own (saved with the paint)
  let yeDrag = null;          // Paint's Yellow edges slider being dragged: {trigger, base, yeSet, labels, strength, faces} (labels = the preview)
  let knifeOn = false;       // the Knife tool: the left button picks cut points instead of selecting
  let knifeStart = null;     // the picked start point, SNAPPED (knife.js snapHit): {face, kind: 'vertex' | 'edge', corner | edge + t, point}
  let knifeHover = null;     // {hit, path}: the snapped point under the mouse (+ its ray: eye, dir, ortho) and the preview polyline from the start (null: not connected)
  let knifeCtrl = false;     // Ctrl is held: the point is on the nearest edge instead of the nearest vertex
  let knifeBusy = false;     // a cut is being made by the server

  // ---- sizing / rendering -------------------------------------------------------------------------------------
  const size = () => ({ w: canvasBox.clientWidth || 1, h: canvasBox.clientHeight || 1 });
  const observer = new ResizeObserver(() => { resize(); });
  observer.observe(canvasBox);

  function resize() {
    const { w, h: hh } = size();
    renderer.setSize(w, hh, false);
    request();
  }

  const camera = () => navigation.camera();
  const updateCamera = () => navigation.update();

  function request() { needsRender = true; }

  (function frame() {
    if (!running) return;
    if (needsRender && visible) {
      needsRender = false;
      updateCamera();
      renderer.render(scene, camera());
    }
    requestAnimationFrame(frame);
  })();

  // ---- messages / panel -------------------------------------------------------------------------------------
  function setMessage(text) {
    message.hidden = !text;
    message.textContent = text || '';
  }

  const swatches = h('div', { class: 'paint-roles' });
  const activeLine = h('div', { class: 'paint-active' });
  const counts = h('div', { class: 'paint-counts' });
  const status = h('div', { class: 'paint-status' });
  const warn = h('div', { class: 'paint-warn', hidden: true });
  const assignBtn = button('Assign', () => assign(), 'primary', 'Give the selected faces the active role (Backspace / Ctrl+Shift+A)');
  const selectRoleBtn = button('Select', () => selectRole(true), '', 'Add the faces of the active role to the selection');
  const deselectRoleBtn = button('Deselect', () => selectRole(false), '', 'Remove the faces of the active role from the selection');
  const markBtn = button('Mark', () => toggleMarks(), '', 'Mark / unmark the selected faces for review (M)');
  const clearMarksBtn = button('Clear marks', () => clearMarks(), '', 'Remove every mark (undoable)');
  const undoBtn = button('Undo', () => undo(), '', 'Ctrl+Z');
  const redoBtn = button('Redo', () => redo(), '', 'Ctrl+Shift+Z');
  const saveBtn = button('Save', () => save(), 'primary', 'Ctrl+S (also saved when the dialog closes or another LOD / unit is shown)');
  const flag = (text, title, get, set) => {
    const b = button(text, () => { set(!get()); drawPanel(); }, 'paint-flag', title);
    return b;
  };
  const mirrorBtn = flag('Mirror X', 'Assign also gives the role to the mirrored face across x = 0 (the pipeline add-on\'s Assign Symmetrical)',
    () => mirror, on => { mirror = on; storage.set('paint.mirror', on); });
  const originalBtn = flag('Original', 'Show the labels as the reduction made them (editing is off while shown)', () => showOriginal, on => { showOriginal = on; repaint(); });
  const wireBtn = flag('Wire', 'Wireframe overlay', () => wire, on => { wire = on; storage.set('paint.wire', on); buildWire(); request(); });
  const xrayBtn = flag('X-ray', 'See and select through the mesh (Alt+Z)', () => xray, on => setXray(on));
  const marksBtn = flag('Marks', 'Show the review marks (white stripes); hiding them changes nothing that is saved',
    () => marksOn, on => { marksOn = on; storage.set('paint.marks', on); if (model) buildMarks(); });
  const hideRemovedBtn = flag('Hide removed', 'Do not draw the faces painted "remove", to see the model without them. The build deletes those faces '
    + 'and closes every hole with new triangles (the closed hole shows in Aligned after the build); a patch that reaches an open edge of the mesh is just trimmed.',
    () => hideRemoved, on => { hideRemoved = on; storage.set('paint.hideRemoved', on); if (model) applyHidden(); });
  const orthoBtn = flag('Ortho', 'Orthographic view (Numpad 5)', () => nav.ortho, on => { nav.ortho = on; nav.autoOrtho = false; request(); });
  const resetViewBtn = button('Reset view', () => resetView(), '', 'Put the camera back in its default position (the whole model, from the front)');
  const exitBtn = button('Done', () => onExit(), '', 'Leave paint mode (Tab)');
  const KNIFE_TITLE = 'Knife (K): add edges so a colour border can run where you want it. Click a start point on the model, move (the yellow line '
    + 'previews the cut across every face in between), click the end point. Every point snaps to the nearest vertex (yellow dot); hold Ctrl to put it '
    + 'on the nearest edge instead (light blue dot). Shift+click: cut and go on from there. Esc: drop the start point / leave. '
    + 'The LOD file is not changed: the cuts are saved with the paint, one undo step each.';
  const knifeBtn = flag('Knife', KNIFE_TITLE, () => knifeOn, on => setKnife(on));
  const knifeHint = h('div', { class: 'paint-knife-hint', hidden: true });
  const lipsBtn = flag('Preview', 'Show the proposed lip faces: thin strips between garment layers that should take the outer layer\'s role '
    + '(tinted in that role, outlined cyan; Shift+click a proposed face to exclude its patch)', () => lipsOn, on => setLips(on));
  const lipValue = h('span', { class: 'paint-lip-value' });
  const lipSlider = h('input', { type: 'range', min: 0, max: 100, step: 1, value: lipStrength, class: 'paint-lip-slider',
    title: 'Strength: higher proposes wider strips with gentler folds' });
  lipSlider.addEventListener('input', () => {
    lipStrength = Number(lipSlider.value);
    storage.set('paint.lips', lipStrength);
    drawPanel();
    scheduleLips();
  });
  lipSlider.addEventListener('pointerup', () => lipSlider.blur());   // keys go back to the painter
  const lipCount = h('div', { class: 'paint-lip-count' });
  // Yellow edges in Paint (user request 2026-12-10): the 3D view's slider (lips.js yellowEdgeMap) on the painter's current labels,
  // unsaved paint included; previews while dragged, one undo step on release, saved with the paint as the `yellow_edges` record.
  const yeValue = h('span', { class: 'paint-ye-value' });
  const YE_TITLE = 'Yellow edges: spread yellow (tertiary) onto perpendicular-ish side, top and bottom bevel faces of primary, secondary and skin. '
      + 'Higher includes gentler folds (75 deg down to 22 deg); 0 = off. Faces you painted yourself are never changed. Previews while dragged; '
      + 'release = one undo step, saved with the paint.';
  const yeSlider = h('input', { type: 'range', min: 0, max: 100, step: YELLOW_LADDER_STEP, value: 0, class: 'paint-lip-slider', title: YE_TITLE });
  yeSlider.addEventListener('input', () => previewYellow(Number(yeSlider.value)));
  yeSlider.addEventListener('change', () => commitYellow(Number(yeSlider.value)));
  yeSlider.addEventListener('pointerup', () => yeSlider.blur());   // keys go back to the painter
  const applyLipsBtn = button('Apply lips', () => applyLips(), 'primary', 'Give the proposed (not excluded) faces their proposed roles (one undo step)');
  const selectLipsBtn = button('Select lips', () => selectLips(), '', 'Select the proposed (not excluded) faces instead, to assign the active role or mark them');
  panel.append(
    h('div', { class: 'paint-title' }, h('b', { text: 'Paint roles' }), status),
    warn, activeLine, swatches,
    h('div', { class: 'paint-row' }, assignBtn, mirrorBtn),
    h('div', { class: 'paint-row' }, selectRoleBtn, deselectRoleBtn),
    h('div', { class: 'paint-row' }, markBtn, clearMarksBtn),
    h('div', { class: 'paint-row' }, knifeBtn), knifeHint,
    h('div', { class: 'paint-row' }, undoBtn, redoBtn, saveBtn),
    h('div', { class: 'paint-row' }, originalBtn, wireBtn, marksBtn, xrayBtn, orthoBtn),
    h('div', { class: 'paint-row' }, hideRemovedBtn),
    h('div', { class: 'paint-row' }, resetViewBtn),
    h('div', { class: 'paint-lips' },
      h('div', { class: 'paint-lip-head' }, h('b', { text: 'Lips' }), lipsBtn),
      h('div', { class: 'paint-lip-strength' }, lipSlider, lipValue),
      lipCount,
      h('div', { class: 'paint-row' }, applyLipsBtn, selectLipsBtn)),
    h('div', { class: 'paint-lips' },
      h('div', { class: 'paint-lip-head' }, h('b', { text: 'Yellow edges' })),
      h('div', { class: 'paint-lip-strength' }, yeSlider, yeValue)),
    counts,
    h('details', { class: 'paint-help' }, h('summary', { text: 'Keys' }), h('div', { text:
      'Right-drag orbit · middle-drag or Shift+drag pan · Ctrl+drag / wheel zoom to the mouse · Numpad 1 3 7 (Ctrl: opposite) 5 9 · . frame selected · Home frame all. '
      + 'Click select + pick role · Shift+click toggle · drag box (Shift add, Ctrl remove) · A / Alt+A all / none · Ctrl+I invert · '
      + 'L / Shift+L linked under cursor · Ctrl+L linked · Ctrl+Numpad +/- grow / shrink · H / Shift+H / Alt+H hide / reveal · Alt+Z X-ray. '
      + 'Backspace or Ctrl+Shift+A assign · M mark · Ctrl+Z / Ctrl+Shift+Z undo / redo · Ctrl+S save · Tab done. '
      + 'Lips preview: Shift+click a proposed face to exclude / include its patch. '
      + 'K knife: click start, click end (points snap to the nearest vertex; hold Ctrl for a point on the nearest edge; Shift+click: go on from there), '
      + 'Esc drops the start / leaves; a cut is one undo step.' })),
    h('div', { class: 'paint-row' }, exitBtn));

  const roleName = i => model?.roles[i] ?? '?';
  const editable = () => !!model && !model.ro && !showOriginal;

  function drawPanel() {
    drawPanelNow();
    onDraw();
  }

  function drawPanelNow() {
    if (!model) {
      swatches.replaceChildren();
      activeLine.replaceChildren();
      counts.textContent = '';
      status.textContent = '';
      lipCount.textContent = '';
      lipValue.textContent = String(lipStrength);
      for (const b of [lipsBtn, lipSlider, applyLipsBtn, selectLipsBtn, knifeBtn]) b.disabled = true;
      knifeHint.hidden = true;
      return;
    }
    const assignable = model.assignable;
    swatches.replaceChildren(...model.roles.map((name, i) => {
      if (!assignable.has(name)) return null;
      const title = i === model.removeRole ? 'remove: faces painted with it are deleted from the mesh when the set is built, and the hole is closed'
        : `Make ${name} the active role`;
      return h('button', { type: 'button', class: 'paint-swatch' + (i === active ? ' on' : ''), title,
        onclick: () => { active = i; drawPanel(); } },
        h('span', { class: i === model.removeRole ? 'chip chip-remove' : 'chip', style: { background: model.colors[i] } }), h('span', { text: name }));
    }));
    activeLine.replaceChildren('Active: ', h('span', { class: 'chip', style: { background: model.colors[active] } }), h('b', { text: roleName(active) }));
    const edits = editedCount();
    const marks = countOf(model.mark);
    const selected = countOf(model.sel);
    const hidden = countOf(model.hidden);
    const cutCount = model.cut.ops.length;
    const removed = removedCount();
    counts.textContent = `${selected.toLocaleString()} / ${model.n.toLocaleString()} selected · ${edits} painted · ${marks} marked`
      + (removed ? ` · ${removed} to remove${hideRemoved ? ' (not shown)' : ''}` : '')
      + (cutCount ? ` · ${cutCount} cut${cutCount === 1 ? '' : 's'} (${(model.n - model.n0).toLocaleString()} faces added)` : '')
      + (hidden ? ` · ${hidden} hidden` : '')
      + (model.mirrorShown ? ` · mirrored ${model.mirror.side} (${countOf(model.absent).toLocaleString()} faces of the other half not shown)` : '');
    const dirty = isDirty();
    status.textContent = model.ro ? 'view only' : saving ? 'saving...' : dirty ? 'unsaved' : (baseUpdatedAt ? 'saved' : 'no edits');
    status.className = 'paint-status' + (dirty ? ' dirty' : '');
    const can = editable();
    for (const b of [assignBtn, markBtn, clearMarksBtn]) b.disabled = !can;
    mirrorBtn.disabled = !!model.mirrorShown;      // the unit's own mirror is shown: both sides are one face already
    undoBtn.disabled = !can || !undoStack.length;
    redoBtn.disabled = !can || !redoStack.length;
    saveBtn.disabled = model.ro || !dirty || !!saving;
    for (const [b, on] of [[mirrorBtn, mirror && !model.mirrorShown], [originalBtn, showOriginal], [wireBtn, wire], [marksBtn, marksOn], [xrayBtn, xray], [orthoBtn, nav.ortho], [lipsBtn, lipsOn], [knifeBtn, knifeOn], [hideRemovedBtn, hideRemoved]]) b.classList.toggle('on', on);
    hideRemovedBtn.disabled = model.removeRole < 0;
    const noKnife = knifeBlock();
    knifeBtn.disabled = !can || (!!noKnife && !knifeOn);
    knifeBtn.title = noKnife ? `Knife not available: ${noKnife}` : KNIFE_TITLE;
    knifeHint.hidden = !knifeOn;
    const snapText = knifeCtrl ? 'on the nearest edge (Ctrl)' : 'snaps to the nearest vertex; hold Ctrl for a point on an edge';
    knifeHint.textContent = !knifeOn ? '' : knifeBusy ? 'Knife: cutting...' : !knifeStart ? `Knife: click the start point: ${snapText} (Esc / K: leave)`
      : knifeHover?.hit && !knifeHover.path ? 'Knife: no cut between these two points (not connected, the same point, or only along existing edges)'
        : `Knife: click the end point: ${snapText} (Shift+click: cut and go on; Esc: drop the start)`;
    canvas.style.cursor = knifeOn ? 'crosshair' : '';
    lipValue.textContent = String(lipStrength);
    const lip = lipCounts();
    lipCount.textContent = !lipsOn ? '' : !lip ? 'computing...'
      : `${lip.faces} face${lip.faces === 1 ? '' : 's'} in ${lip.groups} patch${lip.groups === 1 ? '' : 'es'}`
        + (lip.excludedGroups ? ` · ${lip.excludedGroups} excluded (${lip.excludedFaces} faces)` : '');
    lipsBtn.disabled = !can;
    lipSlider.disabled = !can;
    const yeCan = can && !!yellowRole();
    yeSlider.disabled = !yeCan;
    yeSlider.title = can && !yeCan ? 'Yellow edges: this unit has no paintable yellow (tertiary) role' : YE_TITLE;
    if (!yeDrag && document.activeElement !== yeSlider) {
      const sv = yellowEdgesSaved?.strength ?? 0;
      yeSlider.value = String(sv);
      yeValue.textContent = yeLabel(sv, sv > 0 ? (yellowEdgesRecord()?.faces.length ?? 0) : null);
    }
    applyLipsBtn.disabled = selectLipsBtn.disabled = !can || !lip || !lip.faces;
  }

  const countOf = arr => { let c = 0; for (let i = 0; i < arr.length; i++) c += arr[i] ? 1 : 0; return c; };
  /** The face is painted `remove` and "Hide removed" is on: it is not drawn, picked or selected (it stays painted). */
  const gone = i => hideRemoved && !showOriginal && model.removeRole >= 0 && model.cur[i] === model.removeRole;
  /** A face that is not drawn: hidden by the user (H), or a removed face while "Hide removed" is on. */
  const unseen = i => !!model.hidden[i] || gone(i);
  function removedCount() {
    let c = 0;
    if (model.removeRole >= 0) for (let i = 0; i < model.n; i++) if (model.cur[i] === model.removeRole) c++;
    return c;
  }
  function editedCount() {
    let c = 0;
    for (let i = 0; i < model.n; i++) if (model.cur[i] !== model.orig[i]) c++;
    return c;
  }

  // ---- model ------------------------------------------------------------------------------------------------
  function disposeModel() {
    if (!model) return;
    for (const obj of [model.mesh, model.idMesh, model.markMesh, model.wire, model.selEdges, model.markEdges, model.lipEdges, model.lipOffEdges, model.cutEdges]) {
      if (!obj) continue;
      obj.parent?.remove(obj);
      if (obj.geometry !== model.geom) obj.geometry?.dispose();
    }
    model.geom.dispose();
    model = null;
    knifeStart = null;
    knifeHover = null;
    drawKnife();
  }

  /**
   * Show `target` = {itemId, race, module, job, lod, url, locked, mirror}. Unsaved edits of the shown LOD are saved first.
   * `mirror` = the unit's Mirror choice {side, snap, hand_join?} | null; a change of it alone only redraws (nothing is reloaded or saved).
   * Resolves when the model is on screen (or failed: the message says why).
   */
  async function load(target) {
    const key = `${target.itemId}/${target.race}/${target.module}/${target.job}/${target.lod}`;
    if (model?.key === key && model.locked === !!target.locked && !target.force) {   // force: the saved edits changed elsewhere (label review)
      setMirror(target.mirror);
      return;
    }
    const mine = ++loads;
    // `backgroundSave` (Multi-paint): the save of the shown model's unsaved edits is only STARTED here. save() reads what is unsaved
    // before its first await unless another save is still running, so only then (rare: Ctrl+S just before the switch) it is waited for.
    const busy = !!saving;
    outgoing = flush();
    if (!backgroundSave || busy) {
      await outgoing;
      if (mine !== loads) return;
    }
    if (model) savedView = relativeView();
    disposeModel();
    undoStack = [];
    redoStack = [];
    showOriginal = false;
    resetLips();
    drawPanel();
    setMessage(`Loading ${pretty(target.race)} ${pretty(target.module)} ${lodLabel(target.lod)}...`);
    warn.hidden = true;
    let info;
    let gltf;
    try {
      [info, gltf] = await Promise.all([
        infoOf ? infoOf(target) : api.labelEdits({ id: target.itemId, race: target.race, module: target.module, lod: target.lod }),
        loadGltf(target.url),         // the shared GLB byte cache (viewer.js): a race seen before / prefetched is not fetched again
      ]);
    } catch (error) {
      if (mine === loads) setMessage(`Not loaded: ${error.message}`);
      return;
    }
    if (mine !== loads || !running) return;
    // knife cuts saved with the edits: the effective mesh comes from the server (the one implementation), never from this page
    let cut = null;
    let cutError = null;
    const savedOps = info.edits && !info.edits.error && !info.stale ? (info.edits.cuts?.ops || []) : [];
    if (savedOps.length) {
      try {
        cut = cutOf ? await cutOf(target, info, savedOps) : decodeCutMesh(await api.cutMesh(cutBody(target, info, savedOps)), savedOps);
      } catch (error) {
        cutError = error.message || 'error';
      }
      if (mine !== loads || !running) return;
    }
    build(key, target, info, gltf, cut, cutError);
    setMessage(null);
    await restoreStash(key, info, mine);
  }

  const cutBody = (target, info, ops) => ({ id: target.itemId, race: target.race, module: target.module, lod: target.lod, job: target.job,
    source_sha256: info.source_sha256, cuts: ops });

  function addNote(text) {
    model.notes.push(text);
    warn.textContent = model.notes.join(' ');
    warn.hidden = false;
  }

  /** Edits whose save failed earlier (this browser), on top of what was loaded; a stash with other knife cuts brings its own mesh. */
  async function restoreStash(key, info, mine) {
    const m = model;
    const stash = storage.get(STASH + key);
    if (!m || !stash || stash.sha !== info.source_sha256 || m.ro) return;
    const ops = Array.isArray(stash.cuts) ? stash.cuts : null;
    if (!ops && m.cut.ops.length) {
      addNote('Unsaved edits from an earlier failed save were made before this LOD was cut: they are not restored.');
      return;
    }
    if (ops && JSON.stringify(ops) !== JSON.stringify(m.cut.ops)) {
      try {
        const mesh = ops.length ? decodeCutMesh(await api.cutMesh(cutBody(m.target, info, ops)), ops) : plainCutMesh(m.pos0, m.n0);
        if (mine !== loads || model !== m) return;
        setMesh(mesh, false);
      } catch (error) {
        if (mine === loads && model === m) addNote(`Unsaved edits from an earlier failed save were not restored (their knife cuts: ${error.message}).`);
        return;
      }
    }
    const n = m.n;
    for (let i = 0; i < n; i++) m.cur[i] = m.orig[i];
    for (const [k, name] of Object.entries(stash.faces || {})) {
      const r = m.roles.indexOf(name);
      if (Number(k) < n && r >= 0) m.cur[Number(k)] = r;
    }
    m.mark.fill(0);
    for (const i of stash.marks || []) if (i < n) m.mark[i] = 1;
    lipsSaved = lipEntries(stash.lips, stash.faces);
    yellowEdgesSaved = yellowEdgesEntry(stash.yellow_edges, stash.faces);
    addNote('Unsaved edits from an earlier failed save were restored: Save to keep them.');
    repaint();
    buildMarks();
  }

  function build(key, target, info, gltf, cut = null, cutError = null) {
    gltf.scene.updateMatrixWorld(true);
    // FILE order (meshes[m].primitives[k]), the face index contract: GLTFLoader's parser associations give each three.js mesh its
    // (mesh, primitive); a mesh used by two nodes counts once.
    const byPrim = new Map();
    gltf.scene.traverse(node => {
      if (!node.isMesh) return;
      const a = gltf.parser.associations.get(node);
      const key = a && Number.isInteger(a.meshes) ? `${a.meshes}/${a.primitives ?? 0}` : `x${byPrim.size}`;
      if (!byPrim.has(key)) byPrim.set(key, { node, m: a?.meshes ?? 1e9, k: a?.primitives ?? 0 });
    });
    const meshes = [...byPrim.values()].sort((a, b) => a.m - b.m || a.k - b.k).map(e => e.node);
    const prims = meshes.map(mesh => {
      const g = mesh.geometry;
      return { mesh, faces: (g.index ? g.index.count : g.attributes.position.count) / 3 };
    });
    const problems = [];
    if (info.job !== target.job) problems.push(`the server has conversion ${info.job}, the modal showed ${target.job}`);
    if (meshes.length !== byPrim.size || [...byPrim.keys()].some(k => k.startsWith('x')) || prims.length !== info.primitives.length
      || prims.some((p, i) => p.faces !== info.primitives[i].faces
      || (p.mesh.material?.name || '') !== info.primitives[i].material)) {
      problems.push('the loaded GLB does not match the server\'s triangle order (reload)');
    }
    const n0 = prims.reduce((a, p) => a + p.faces, 0);
    const roles = [...info.roles];
    const colorHex = { ...info.colors };
    // the pseudo-role `remove` (user 2026-12-05): painted like a role; the build deletes those faces and closes the holes. Not one of the
    // palette roles (`info.roles`), so nothing automatic (lips) proposes it. An older server does not name it: no swatch then.
    const removeName = typeof info.remove_role === 'string' && info.remove_role ? info.remove_role : null;
    if (removeName && !roles.includes(removeName)) roles.push(removeName);
    const roleIndex = name => {
      let i = roles.indexOf(name);
      if (i < 0) { roles.push(name); i = roles.length - 1; }
      return i;
    };
    const pos0 = new Float32Array(n0 * 9);
    const orig0 = new Uint8Array(n0);
    let f = 0;
    const v = new THREE.Vector3();
    for (const { mesh } of prims) {
      const g = mesh.geometry;
      const p = g.attributes.position;
      const idx = g.index;
      const name = mesh.material?.name || 'uncertain';
      if (!colorHex[name] && mesh.material?.color) colorHex[name] = '#' + mesh.material.color.getHexString();
      const r = roleIndex(name);
      const count = (idx ? idx.count : p.count) / 3;
      for (let t = 0; t < count; t++, f++) {
        orig0[f] = r;
        for (let k = 0; k < 3; k++) {
          const vi = idx ? idx.getX(t * 3 + k) : t * 3 + k;
          v.fromBufferAttribute(p, vi).applyMatrix4(mesh.matrixWorld);
          pos0.set([v.x, v.y, v.z], f * 9 + k * 3);
        }
      }
    }
    for (const { mesh } of prims) { mesh.geometry.dispose(); mesh.material?.dispose?.(); }

    // knife cuts: the EFFECTIVE mesh (the server's) replaces the GLB's triangles; every piece's own role is its GLB face's (`parent`)
    const rec = info.edits;
    if (cutError) problems.push(`the knife cuts saved with these edits could not be applied (${cutError}): the uncut model is shown without the saved paint`);
    if (cut && cut.n0 !== n0) { cut = null; cutError = 'mismatch'; problems.push('the cut mesh does not match the loaded GLB (reload)'); }
    if (cut && rec?.cuts?.mesh_sha256 && cut.sha !== rec.cuts.mesh_sha256) problems.push('the saved knife cuts give another mesh than the one that was painted (another version of the cut code)');
    const mesh0 = cut || plainCutMesh(pos0, n0);
    const n = mesh0.n;
    const pos = mesh0.pos;
    const orig = cut ? Uint8Array.from(cut.parent, parent => orig0[parent]) : orig0;
    const centers = centersOf(pos, n);
    const colors = roles.map(name => colorHex[name] || '#ff8000');
    model = {
      key, target, info, n, n0, pos, pos0, orig0, cut: mesh0, notes: [],
      centers, orig, cur: orig.slice(), sel: new Uint8Array(n), mark: new Uint8Array(n), hidden: new Uint8Array(n),
      geom: null, roles, colors, linear: colors.map(c => new THREE.Color(c)), assignable: new Set(removeName ? [...info.roles, removeName] : info.roles),
      removeRole: removeName ? roles.indexOf(removeName) : -1, goneKey: '', locked: !!target.locked,
      ro: !!target.locked || problems.length > 0, adjacency: null, grid: null,
      mirror: target.mirror?.side ? { side: target.mirror.side, snap: Number(target.mirror.snap) || 0, hand_join: target.mirror.hand_join } : null, mirrorShown: false, prep: undefined,
      absent: new Uint8Array(n), dn: 0, dpos: null, dsrc: null, dcenters: null,
    };
    makeDisplay();
    const geom = model.geom;
    if (model.mirror && !model.mirrorShown) problems.push('the mirrored preview is not available for this unit (no plane data): the whole model is shown');

    // saved edits on top of the GLB's labels (only when painted on this very GLB)
    const notes = model.notes;
    notes.push(...problems);
    if (rec?.error) {
      notes.push(`The saved edits file is unreadable (${rec.error}); saving replaces it (the old one is kept in history).`);
    } else if (rec && info.stale) {
      notes.push(`Saved edits (${Object.keys(rec.faces || {}).length} faces, ${(rec.marks || []).length} marks) were painted on an older GLB and are not shown; saving replaces them (kept in history).`);
    } else if (rec && !cutError) {
      let unknown = 0;
      for (const [k, name] of Object.entries(rec.faces || {})) {
        const i = Number(k);
        const r = model.roles.indexOf(name);
        if (i >= 0 && i < n && r >= 0) model.cur[i] = r; else unknown++;
      }
      for (const i of rec.marks || []) if (i >= 0 && i < n) model.mark[i] = 1;
      lipsSaved = lipEntries(rec.lips, rec.faces);
      yellowEdgesSaved = yellowEdgesEntry(rec.yellow_edges, rec.faces);
      if (unknown) notes.push(`${unknown} saved face edits did not apply (unknown role or face).`);
    }
    baseUpdatedAt = rec && !rec.error ? (rec.updated_at ?? null) : null;    // the server's check that nobody saved in between
    savedKey = editsKey();                     // what is shown now counts as saved (a stale / unreadable file is only replaced by a real edit)
    // (edits whose save failed earlier in this browser: restoreStash, after the build)
    if (model.locked) notes.unshift('The set is approved: labels are view only (Back to 3D to edit).');
    warn.textContent = notes.join(' ');
    warn.hidden = !notes.length;
    active = Math.max(0, model.roles.indexOf('primary'));

    // camera: keep the previous view relative to the model size, else a front-ish view of the whole model
    const box = new THREE.Box3().setFromBufferAttribute(geom.attributes.position);
    nav.radius = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 0.01);
    if (savedView) applyRelativeView(savedView, box);
    else frameBox(box, true);
    repaint();
    buildMarks();
    buildWire();
    buildCutEdges();
    setXray(xray);
    if (knifeOn && knifeBlock()) setKnife(false);
    drawPanel();
    request();
  }

  function centersOf(pos, n) {
    const centers = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      for (let c = 0; c < 3; c++) centers[i * 3 + c] = (pos[i * 9 + c] + pos[i * 9 + 3 + c] + pos[i * 9 + 6 + c]) / 3;
    }
    return centers;
  }

  /**
   * Show another effective mesh of the same GLB (a knife cut was made, undone or redone; `mesh` = knife.js decodeCutMesh / plainCutMesh).
   * Face numbers are stable (the first piece keeps the cut face's number, the others are appended), so the per-face state is kept and
   * only its length changes: `grow` = the new faces take the role / mark / selection / hidden state of the face they were cut from;
   * a shorter mesh (undo) drops the appended faces.
   */
  function setMesh(mesh, grow) {
    const old = model.n;
    const fit = arr => {
      const out = new Uint8Array(mesh.n);
      out.set(arr.subarray(0, Math.min(old, mesh.n)));
      if (grow) for (let i = old; i < mesh.n; i++) out[i] = out[mesh.origin[i]];
      return out;
    };
    for (const name of ['cur', 'sel', 'mark', 'hidden']) model[name] = fit(model[name]);
    Object.assign(model, { cut: mesh, n: mesh.n, pos: mesh.pos, centers: centersOf(mesh.pos, mesh.n),
      orig: Uint8Array.from(mesh.parent, parent => model.orig0[parent]), adjacency: null, grid: null, prep: undefined, lipPrep: null });
    lipResult = null;
    lipExcluded.clear();
    yeDrag = null;
    knifeStart = null;
    knifeHover = null;
    makeDisplay();
    applyHidden();
    drawKnife();
  }

  /**
   * (Re)build what is drawn from the source faces and the unit's Mirror choice: the shown triangles (model.dpos, dn), their source face
   * (model.dsrc) and the faces that are not shown (model.absent). Without a choice the display is the source itself.
   */
  function makeDisplay() {
    for (const slot of ['mesh', 'idMesh', 'markMesh', 'wire', 'selEdges', 'markEdges', 'lipEdges', 'lipOffEdges', 'cutEdges']) {
      const obj = model[slot];
      if (!obj) continue;
      obj.parent?.remove(obj);
      if (obj.geometry !== model.geom) obj.geometry?.dispose();
      model[slot] = null;
    }
    model.geom?.dispose();
    model.goneKey = '';        // (a new geometry draws every face until drawVisible runs)
    let shown = null;
    if (model.mirror) {
      // (the parts of mirror_info are per GLB face: with knife cuts every piece reads its parent's)
      if (model.prep === undefined) model.prep = mirrorPrep(model.pos, model.n, model.cut.ops.length ? expandMirrorInfo(model.info.mirror_info, model.cut.parent) : model.info.mirror_info);
      if (model.prep) shown = buildMirror(model.prep, model.mirror.side, model.mirror.snap, model.mirror.hand_join);
    }
    model.mirrorShown = !!shown;
    shown ??= plainDisplay(model.pos, model.n);
    const dn = shown.count;
    Object.assign(model, { dn, dpos: shown.dpos, dsrc: shown.dsrc, absent: shown.absent });
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(model.dpos, 3));
    geom.computeVertexNormals();
    geom.setAttribute('color', new THREE.BufferAttribute(new Float32Array(dn * 9), 3));
    const ids = new Uint8Array(dn * 9);            // the id buffer carries the SOURCE face: a click on either side picks the same face
    const dcenters = new Float32Array(dn * 3);
    for (let d = 0; d < dn; d++) {
      const k = model.dsrc[d] + 1;
      for (let c = 0; c < 3; c++) {
        ids.set([(k >> 16) & 255, (k >> 8) & 255, k & 255], d * 9 + c * 3);
        dcenters[d * 3 + c] = (model.dpos[d * 9 + c] + model.dpos[d * 9 + 3 + c] + model.dpos[d * 9 + 6 + c]) / 3;
      }
    }
    geom.setAttribute('idColor', new THREE.BufferAttribute(ids, 3, true));
    model.geom = geom;
    model.dcenters = dcenters;
    model.mesh = new THREE.Mesh(geom, surface);
    model.idMesh = new THREE.Mesh(geom, idMaterial);
    scene.add(model.mesh);
    idScene.add(model.idMesh);
    const markGeom = new THREE.BufferGeometry();
    markGeom.setAttribute('position', geom.attributes.position);
    model.markMesh = new THREE.Mesh(markGeom, markMaterial);
    model.markMesh.renderOrder = 2;
    scene.add(model.markMesh);
    for (let i = 0; i < model.n; i++) if (model.absent[i]) { model.sel[i] = 0; model.hidden[i] = 0; }   // not shown: neither selected nor "hidden"
  }

  /** A source face that takes no part in selection / editing now: hidden by the user, or of the half that is not shown. */
  const off = i => model.hidden[i] || model.absent[i] || gone(i);

  /** The unit's Mirror choice changed ({side, snap, hand_join?} | null): redraw the same faces (edits, marks, undo and the camera stay). */
  function setMirror(choice) {
    if (!model) return;
    const next = choice?.side ? { side: choice.side, snap: Number(choice.snap) || 0, hand_join: choice.hand_join } : null;
    if (mirrorSpec(next) === mirrorSpec(model.mirror)) return;
    model.mirror = next;
    makeDisplay();
    applyHidden();
    if (knifeOn && model.mirrorShown) setKnife(false);       // the Knife works on the model as generated
  }

  function relativeView() {
    const box = new THREE.Box3().setFromBufferAttribute(model.geom.attributes.position);
    const c = box.getCenter(new THREE.Vector3());
    return { yaw: nav.yaw, pitch: nav.pitch, ortho: nav.ortho, autoOrtho: nav.autoOrtho, dist: nav.dist / nav.radius,
      aim: nav.target.clone().sub(c).divideScalar(nav.radius) };
  }

  function applyRelativeView(view, box) {
    const c = box.getCenter(new THREE.Vector3());
    Object.assign(nav, { yaw: view.yaw, pitch: view.pitch, ortho: view.ortho, autoOrtho: view.autoOrtho, dist: view.dist * nav.radius });
    nav.target.copy(c).addScaledVector(view.aim, nav.radius);
  }

  function frameBox(box, home = false) {
    if (box.isEmpty()) return;
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    navigation.frameSphere(sphere, home ? { yaw: 0.4, pitch: -0.2 } : {});
  }

  // the default camera of a freshly opened model: perspective, front-ish, whole model framed
  function resetView() {
    if (!model) return;
    nav.ortho = false;
    nav.autoOrtho = false;
    frameBox(new THREE.Box3().setFromBufferAttribute(model.geom.attributes.position), true);
    drawPanel();
    request();
  }

  function frameFaces(useSelection) {
    if (!model) return;
    const box = new THREE.Box3();
    const p = new THREE.Vector3();
    let any = false;
    for (let d = 0; d < model.dn; d++) {
      const i = model.dsrc[d];
      if (unseen(i) || (useSelection && !model.sel[i])) continue;
      for (let k = 0; k < 3; k++) box.expandByPoint(p.fromArray(model.dpos, d * 9 + k * 3));
      any = true;
    }
    if (any) frameBox(box);
  }

  // ---- drawing of roles / selection / marks / wire ------------------------------------------------------------
  function repaint() {
    if (!model) return;
    if (goneKeyOf() !== model.goneKey) drawVisible();     // "Hide removed": the painted set changed (assign, undo, Original)
    const col = model.geom.attributes.color.array;
    const c = new THREE.Color();
    const lip = lipsOn && lipResult && !showOriginal ? lipResult : null;
    const excluded = lip ? lipExcludedGroups() : null;
    const lipOn = new Uint8Array(model.n);
    const lipOff = new Uint8Array(model.n);
    const face = new Float32Array(model.n * 3);
    for (let i = 0; i < model.n; i++) {
      c.copy(model.linear[showOriginal ? model.orig[i] : yeDrag?.labels ? yeDrag.labels[i] : model.cur[i]]);
      if (lip && lip.role[i] >= 0) {
        if (excluded[lip.group[i]]) { c.multiplyScalar(LIP_DIM); lipOff[i] = 1; } else { c.copy(model.linear[lip.role[i]]).lerp(WHITE, LIP_TINT); lipOn[i] = 1; }
      }
      if (model.sel[i]) c.lerp(ORANGE, SELECT_MIX);
      face.set([c.r, c.g, c.b], i * 3);
    }
    for (let d = 0; d < model.dn; d++) {             // every shown triangle takes its source face's colour (both sides of a mirror)
      const s = model.dsrc[d] * 3;
      for (let k = 0; k < 3; k++) { col[d * 9 + k * 3] = face[s]; col[d * 9 + k * 3 + 1] = face[s + 1]; col[d * 9 + k * 3 + 2] = face[s + 2]; }
    }
    model.geom.attributes.color.needsUpdate = true;
    buildEdges('selEdges', model.sel, selEdgeMaterial, 3);
    buildEdges('lipEdges', lipOn, lipEdgeMaterial, 5);
    buildEdges('lipOffEdges', lipOff, lipOffEdgeMaterial, 5);
    drawPanel();
    request();
  }

  function edgeGeometry(flags) {
    let count = 0;
    for (let d = 0; d < model.dn; d++) if (flags[model.dsrc[d]] && !unseen(model.dsrc[d])) count++;
    const out = new Float32Array(count * 18);
    let o = 0;
    for (let d = 0; d < model.dn; d++) {
      const i = model.dsrc[d];
      if (!flags[i] || unseen(i)) continue;
      const b = d * 9;
      for (const [a, z] of [[0, 3], [3, 6], [6, 0]]) {
        out.set(model.dpos.subarray(b + a, b + a + 3), o); o += 3;
        out.set(model.dpos.subarray(b + z, b + z + 3), o); o += 3;
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(out, 3));
    return g;
  }

  function buildEdges(slot, flags, material, order) {
    if (model[slot]) { scene.remove(model[slot]); model[slot].geometry.dispose(); }
    model[slot] = new THREE.LineSegments(edgeGeometry(flags), material);
    model[slot].renderOrder = order;
    scene.add(model[slot]);
  }

  function buildMarks() {
    const idx = [];
    for (let d = 0; d < model.dn; d++) if (model.mark[model.dsrc[d]] && !unseen(model.dsrc[d])) idx.push(d * 3, d * 3 + 1, d * 3 + 2);
    model.markMesh.geometry.setIndex(idx);
    buildEdges('markEdges', model.mark, markEdgeMaterial, 4);
    model.markMesh.visible = marksOn;
    model.markEdges.visible = marksOn;
    request();
  }

  function buildWire() {
    if (!model) return;
    if (model.wire) { scene.remove(model.wire); model.wire.geometry.dispose(); model.wire = null; }
    if (wire) {
      model.wire = new THREE.LineSegments(edgeGeometry(new Uint8Array(model.n).fill(1)), wireMaterial);
      model.wire.renderOrder = 1;
      scene.add(model.wire);
    }
    request();
  }

  /** The edges knife cuts made, as thin light lines (not while the mirrored view is shown: its triangles are clipped and reflected). */
  function buildCutEdges() {
    if (!model) return;
    if (model.cutEdges) { scene.remove(model.cutEdges); model.cutEdges.geometry.dispose(); model.cutEdges = null; }
    if (model.cut.ops.length && !model.mirrorShown) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(cutEdgePositions(model.pos, model.n, model.cut.flags, i => unseen(i)), 3));
      model.cutEdges = new THREE.LineSegments(g, cutEdgeMaterial);
      model.cutEdges.renderOrder = 2;
      scene.add(model.cutEdges);
    }
    request();
  }

  /** Which faces "Hide removed" takes out of the picture now (a change of it rebuilds what is drawn: repaint). */
  function goneKeyOf() {
    if (!hideRemoved || showOriginal || model.removeRole < 0) return '';
    const out = [];
    for (let i = 0; i < model.n; i++) if (model.cur[i] === model.removeRole) out.push(i);
    return out.join(',');
  }

  /** The drawn triangles (index buffer) and the overlays that follow them: everything but the faces that are not seen. */
  function drawVisible() {
    model.goneKey = goneKeyOf();
    for (let i = 0; i < model.n; i++) if (gone(i)) model.sel[i] = 0;        // what is not drawn is not selected
    const idx = [];
    for (let d = 0; d < model.dn; d++) if (!unseen(model.dsrc[d])) idx.push(d * 3, d * 3 + 1, d * 3 + 2);
    model.geom.setIndex(idx);
    buildMarks();
    buildWire();
    buildCutEdges();
  }

  function applyHidden() {
    drawVisible();
    repaint();
    scheduleLips(0);
  }

  function setXray(on) {
    xray = !!on;
    surface.transparent = xray;
    surface.opacity = xray ? 0.5 : 1;
    surface.depthWrite = !xray;
    surface.needsUpdate = true;
    for (const m of [selEdgeMaterial, markEdgeMaterial, markMaterial, lipEdgeMaterial, lipOffEdgeMaterial, cutEdgeMaterial]) { m.depthTest = !xray; m.needsUpdate = true; }
    drawPanel();
    request();
  }

  // ---- picking ------------------------------------------------------------------------------------------------
  /** Face ids (0-based) in a css-pixel rectangle of the canvas, read from the id buffer: only faces visible there. */
  function readIds(x0, y0, x1, y1) {
    const ratio = renderer.getPixelRatio();
    const buffer = renderer.getDrawingBufferSize(new THREE.Vector2());
    if (idTarget.width !== buffer.x || idTarget.height !== buffer.y) idTarget.setSize(buffer.x, buffer.y);
    updateCamera();
    renderer.setRenderTarget(idTarget);
    renderer.setClearColor(0x000000, 1);
    renderer.clear();
    renderer.render(idScene, camera());
    renderer.setRenderTarget(null);
    const px = Math.max(0, Math.floor(Math.min(x0, x1) * ratio));
    const py = Math.max(0, Math.floor(Math.min(y0, y1) * ratio));
    const qx = Math.min(buffer.x, Math.ceil(Math.max(x0, x1) * ratio) + 1);
    const qy = Math.min(buffer.y, Math.ceil(Math.max(y0, y1) * ratio) + 1);
    const w = Math.max(0, qx - px);
    const hh = Math.max(0, qy - py);
    if (!w || !hh) return { w: 0, h: 0, ids: new Int32Array(0) };
    const raw = new Uint8Array(w * hh * 4);
    renderer.readRenderTargetPixels(idTarget, px, buffer.y - py - hh, w, hh, raw);   // GL rows go up
    const ids = new Int32Array(w * hh);
    for (let r = 0; r < hh; r++) {
      for (let c = 0; c < w; c++) {
        const s = ((hh - 1 - r) * w + c) * 4;
        ids[r * w + c] = ((raw[s] << 16) | (raw[s + 1] << 8) | raw[s + 2]) - 1;
      }
    }
    request();
    return { w, h: hh, ids, ratio };
  }

  /** Screen position (css px) of the centre of every shown triangle in front of the camera (index = shown triangle): [x, y] or NaN. */
  function projectCenters() {
    const { w, h: hh } = size();
    updateCamera();
    const cam = camera();
    const m = new THREE.Matrix4().multiplyMatrices(cam.projectionMatrix, cam.matrixWorldInverse);
    const out = new Float32Array(model.dn * 2).fill(NaN);
    const v = new THREE.Vector4();
    for (let i = 0; i < model.dn; i++) {
      if (unseen(model.dsrc[i])) continue;
      v.set(model.dcenters[i * 3], model.dcenters[i * 3 + 1], model.dcenters[i * 3 + 2], 1).applyMatrix4(m);
      if (v.w <= 0 && !nav.ortho) continue;
      const x = v.x / v.w;
      const y = v.y / v.w;
      const z = v.z / v.w;
      if (z < -1 || z > 1) continue;
      out[i * 2] = (x * 0.5 + 0.5) * w;
      out[i * 2 + 1] = (0.5 - y * 0.5) * hh;
    }
    return out;
  }

  /** The face under css point (x, y), or -1: the visible one (id buffer), or the nearest face centre in X-ray. */
  function pickAt(x, y) {
    if (!model) return -1;
    if (xray) {
      const pts = projectCenters();
      let best = -1;
      let bestD = (PICK_RADIUS * 2) ** 2;
      for (let i = 0; i < model.dn; i++) {
        const dx = pts[i * 2] - x;
        const dy = pts[i * 2 + 1] - y;
        const d = dx * dx + dy * dy;
        if (d < bestD) { bestD = d; best = model.dsrc[i]; }
      }
      return best;
    }
    const r = PICK_RADIUS;
    const { w, h: hh, ids, ratio } = readIds(x - r, y - r, x + r, y + r);
    if (!w) return -1;
    const cx = (x - Math.max(0, x - r)) * ratio;
    const cy = (y - Math.max(0, y - r)) * ratio;
    let best = -1;
    let bestD = Infinity;
    for (let row = 0; row < hh; row++) {
      for (let col = 0; col < w; col++) {
        const id = ids[row * w + col];
        if (id < 0 || id >= model.n) continue;
        const d = (col + 0.5 - cx) ** 2 + (row + 0.5 - cy) ** 2;
        if (d < bestD) { bestD = d; best = id; }
      }
    }
    return best;
  }

  function facesInBox(x0, y0, x1, y1) {
    const out = new Set();
    if (xray) {
      const pts = projectCenters();
      const [ax, bx, ay, by] = [Math.min(x0, x1), Math.max(x0, x1), Math.min(y0, y1), Math.max(y0, y1)];
      for (let i = 0; i < model.dn; i++) {
        const x = pts[i * 2];
        const y = pts[i * 2 + 1];
        if (x >= ax && x <= bx && y >= ay && y <= by) out.add(model.dsrc[i]);
      }
      return out;
    }
    const { ids } = readIds(x0, y0, x1, y1);
    for (const id of ids) if (id >= 0 && id < model.n) out.add(id);
    return out;
  }

  // ---- connectivity (select linked / more / less, mirror) ------------------------------------------------------
  function adjacency() {
    if (model.adjacency) return model.adjacency;
    const box = new THREE.Box3().setFromBufferAttribute(model.geom.attributes.position);
    const eps = Math.max(box.getSize(new THREE.Vector3()).length() * 1e-6, 1e-9);
    const keyOf = (x, y, z) => `${Math.round(x / eps)},${Math.round(y / eps)},${Math.round(z / eps)}`;
    const vid = new Map();
    const faceVerts = new Int32Array(model.n * 3);
    for (let i = 0; i < model.n * 3; i++) {
      const k = keyOf(model.pos[i * 3], model.pos[i * 3 + 1], model.pos[i * 3 + 2]);
      let id = vid.get(k);
      if (id === undefined) { id = vid.size; vid.set(k, id); }
      faceVerts[i] = id;
    }
    const start = new Int32Array(vid.size + 1);
    for (const v of faceVerts) start[v + 1]++;
    for (let i = 0; i < vid.size; i++) start[i + 1] += start[i];
    const fill = start.slice(0, vid.size);
    const faces = new Int32Array(model.n * 3);
    for (let i = 0; i < model.n * 3; i++) faces[fill[faceVerts[i]]++] = Math.floor(i / 3);
    model.adjacency = { faceVerts, start, faces };
    return model.adjacency;
  }

  function neighbours(face, fn) {
    const { faceVerts, start, faces } = adjacency();
    for (let k = 0; k < 3; k++) {
      const v = faceVerts[face * 3 + k];
      for (let j = start[v]; j < start[v + 1]; j++) fn(faces[j]);
    }
  }

  function linkedFrom(seeds) {
    const seen = new Uint8Array(model.n);
    const stack = [];
    for (const s of seeds) if (!off(s) && !seen[s]) { seen[s] = 1; stack.push(s); }
    while (stack.length) {
      const f = stack.pop();
      neighbours(f, g => { if (!seen[g] && !off(g)) { seen[g] = 1; stack.push(g); } });
    }
    return seen;
  }

  /** Face whose centre is nearest to the mirror (x -> -x) of face i's centre (pipeline.assign_symmetrical: KD-tree nearest). */
  function mirrorFace(i) {
    if (!model.grid) {
      const box = new THREE.Box3().setFromArray(model.centers);
      const cell = Math.max(box.getSize(new THREE.Vector3()).length() / 64, 1e-6);
      const cells = new Map();
      for (let f = 0; f < model.n; f++) {
        const k = cellKey(model.centers[f * 3] / cell, model.centers[f * 3 + 1] / cell, model.centers[f * 3 + 2] / cell);
        if (!cells.has(k)) cells.set(k, []);
        cells.get(k).push(f);
      }
      model.grid = { cell, cells };
    }
    const { cell, cells } = model.grid;
    const x = -model.centers[i * 3];
    const y = model.centers[i * 3 + 1];
    const z = model.centers[i * 3 + 2];
    const [cx, cy, cz] = [Math.floor(x / cell), Math.floor(y / cell), Math.floor(z / cell)];
    let best = -1;
    let bestD = Infinity;
    for (let ring = 0; ring < 64; ring++) {
      for (let dx = -ring; dx <= ring; dx++) for (let dy = -ring; dy <= ring; dy++) for (let dz = -ring; dz <= ring; dz++) {
        if (Math.max(Math.abs(dx), Math.abs(dy), Math.abs(dz)) !== ring) continue;
        for (const f of cells.get(`${cx + dx},${cy + dy},${cz + dz}`) || []) {
          const d = (model.centers[f * 3] - x) ** 2 + (model.centers[f * 3 + 1] - y) ** 2 + (model.centers[f * 3 + 2] - z) ** 2;
          if (d < bestD) { bestD = d; best = f; }
        }
      }
      if (best >= 0 && bestD <= (ring * cell) ** 2) break;     // nothing in a farther ring can be nearer
    }
    return best;
  }
  const cellKey = (x, y, z) => `${Math.floor(x)},${Math.floor(y)},${Math.floor(z)}`;

  // ---- selection ----------------------------------------------------------------------------------------------
  function setSelection(fn) {
    if (!model) return;
    fn(model.sel);
    for (let i = 0; i < model.n; i++) if (off(i)) model.sel[i] = 0;
    repaint();
    if (model.sel.some(Boolean)) onSelect();
  }
  const selectAll = on => setSelection(sel => sel.fill(on ? 1 : 0));
  const invert = () => setSelection(sel => { for (let i = 0; i < sel.length; i++) sel[i] = sel[i] ? 0 : 1; });

  function selectRole(on) {
    if (!model) return;
    const labels = showOriginal ? model.orig : model.cur;
    setSelection(sel => { for (let i = 0; i < model.n; i++) if (labels[i] === active) sel[i] = on ? 1 : 0; });
  }

  function grow() {
    const add = [];
    for (let i = 0; i < model.n; i++) if (model.sel[i]) neighbours(i, g => add.push(g));
    setSelection(sel => { for (const g of add) sel[g] = 1; });
  }

  function shrink() {
    const drop = [];
    for (let i = 0; i < model.n; i++) {
      if (!model.sel[i]) continue;
      let edge = false;
      neighbours(i, g => { if (!model.sel[g] && !off(g)) edge = true; });
      if (edge) drop.push(i);
    }
    setSelection(sel => { for (const g of drop) sel[g] = 0; });
  }

  function linkedUnderCursor(on) {
    if (!model || !mouse) return;
    const f = pickAt(mouse.x, mouse.y);
    if (f < 0) return;
    const linked = linkedFrom([f]);
    setSelection(sel => { for (let i = 0; i < model.n; i++) if (linked[i]) sel[i] = on ? 1 : 0; });
  }

  function linkedOfSelection() {
    const seeds = [];
    for (let i = 0; i < model.n; i++) if (model.sel[i]) seeds.push(i);
    const linked = linkedFrom(seeds);
    setSelection(sel => { for (let i = 0; i < model.n; i++) if (linked[i]) sel[i] = 1; });
  }

  function hide(selected) {
    if (!model) return;
    for (let i = 0; i < model.n; i++) if (!model.absent[i] && !!model.sel[i] === selected) model.hidden[i] = 1;
    for (let i = 0; i < model.n; i++) if (model.hidden[i]) model.sel[i] = 0;
    applyHidden();
  }

  function reveal() {
    if (!model) return;
    for (let i = 0; i < model.n; i++) if (model.hidden[i]) { model.hidden[i] = 0; model.sel[i] = 1; }   // Blender selects what it reveals
    applyHidden();
  }

  /** A left click: Blender's select on a face (plain = only it + its role becomes active; Shift = toggle; Ctrl = remove). */
  function click(x, y, event) {
    const f = pickAt(x, y);
    if (event.shiftKey && lipsOn && lipResult && !showOriginal && f >= 0 && lipResult.role[f] >= 0) { toggleLipPatch(f); return; }
    if (event.shiftKey) {
      if (f >= 0) setSelection(sel => { sel[f] = sel[f] ? 0 : 1; });
      return;
    }
    if (event.ctrlKey) {
      if (f >= 0) setSelection(sel => { sel[f] = 0; });
      return;
    }
    if (f < 0) { selectAll(false); return; }
    const role = (showOriginal ? model.orig : model.cur)[f];
    const picked = model.assignable.has(model.roles[role]) && active !== role;
    if (model.assignable.has(model.roles[role])) active = role;
    setSelection(sel => { sel.fill(0); sel[f] = 1; });
    if (picked) onActiveRole(model.roles[role]);
  }

  function boxSelect(x0, y0, x1, y1, mode) {
    const hit = facesInBox(x0, y0, x1, y1);
    setSelection(sel => {
      if (mode === 'set') sel.fill(0);
      for (const f of hit) sel[f] = mode === 'sub' ? 0 : 1;
    });
  }

  // ---- edits (undoable) ---------------------------------------------------------------------------------------
  function selectedList() {
    const out = [];
    for (let i = 0; i < model.n; i++) if (model.sel[i] && !off(i)) out.push(i);
    return out;
  }

  function push(op) {
    undoStack.push(op);
    if (undoStack.length > UNDO_LIMIT) undoStack.shift();
    redoStack = [];
  }

  function refuse() {
    if (!model) return true;
    if (model.ro) { toast(model.locked ? 'The set is approved: labels are view only' : 'View only: this GLB cannot be edited (see the note)'); return true; }
    if (showOriginal) { toast('Showing the original labels: switch Original off to edit'); return true; }
    return false;
  }

  function assign() {
    if (refuse()) return;
    let faces = selectedList();
    if (!faces.length) { toast('Nothing selected'); return; }
    const mirrorX = mirror && !model.mirrorShown;          // with the unit's own mirror shown both sides are one source face
    if (mirrorX) {
      const all = new Set(faces);
      for (const f of faces) { const m = mirrorFace(f); if (m >= 0 && !off(m)) all.add(m); }
      faces = [...all];
    }
    const before = Uint8Array.from(faces, f => model.cur[f]);
    const op = { kind: 'assign', faces: Int32Array.from(faces), before, after: active };
    redoOp(op);
    push(op);
    toast(`${faces.length} face${faces.length === 1 ? '' : 's'} -> ${roleName(active)}${mirrorX ? ' (with mirror)' : ''}`, { ms: 2500 });
  }

  function toggleMarks() {
    if (refuse()) return;
    const faces = selectedList();
    if (!faces.length) { toast('Nothing selected'); return; }
    const value = faces.every(f => model.mark[f]) ? 0 : 1;
    const op = { kind: 'mark', faces: Int32Array.from(faces), before: Uint8Array.from(faces, f => model.mark[f]), after: value };
    redoOp(op);
    push(op);
    toast(`${value ? 'Marked' : 'Unmarked'} ${faces.length} face${faces.length === 1 ? '' : 's'}`, { ms: 2500 });
  }

  function clearMarks() {
    if (refuse()) return;
    const faces = [];
    for (let i = 0; i < model.n; i++) if (model.mark[i] && !model.absent[i]) faces.push(i);   // (the marks of the half not shown stay)
    if (!faces.length) return;
    const op = { kind: 'mark', faces: Int32Array.from(faces), before: Uint8Array.from(faces, () => 1), after: 0 };
    redoOp(op);
    push(op);
  }

  function redoOp(op) {
    if (op.kind === 'cut') { setMesh(op.after, true); return; }
    if (op.ye) yellowEdgesSaved = op.ye.after;
    const arr = op.kind === 'assign' ? model.cur : model.mark;
    if (typeof op.after === 'number') for (const f of op.faces) arr[f] = op.after;
    else op.faces.forEach((f, k) => { arr[f] = op.after[k]; });     // Apply lips: a role per face
    changed(op.kind);
  }

  function undoOp(op) {
    if (op.kind === 'cut') { setMesh(op.before, false); return; }     // (everything done after the cut was undone before it)
    if (op.ye) yellowEdgesSaved = op.ye.before;
    const arr = op.kind === 'assign' ? model.cur : model.mark;
    op.faces.forEach((f, k) => { arr[f] = op.before[k]; });
    changed(op.kind);
  }

  function changed(kind) {
    if (kind === 'mark') buildMarks();
    repaint();
    if (kind === 'assign') scheduleLips(0);
  }

  function undo() {
    if (!model || model.ro || !undoStack.length) return;
    const op = undoStack.pop();
    if (op.lips) op.lips.undone = true;
    undoOp(op);
    redoStack.push(op);
    drawPanel();
  }

  function redo() {
    if (!model || model.ro || !redoStack.length) return;
    const op = redoStack.pop();
    if (op.lips) op.lips.undone = false;
    redoOp(op);
    undoStack.push(op);
    drawPanel();
  }

  // ---- knife (knife.js; the cut itself is the server's: POST /api/v2/cut_mesh) -------------------------------------
  /** Why the Knife cannot be used on what is shown, or null. */
  function knifeBlock() {
    if (!model) return 'no model';
    if (model.ro) return model.locked ? 'the set is approved' : 'this LOD is view only';
    if (showOriginal) return 'the original labels are shown';
    if (!model.info.knife) return 'the app server is older than this page: restart the app';
    if (!model.info.knife.available) return model.info.knife.reason || 'not available for this GLB';
    if (model.mirrorShown) return 'the mirrored view is shown: switch Mirror to None to cut (the cuts stay when the mirror is switched on again)';
    return null;
  }

  function setKnife(on) {
    if (on) {
      if (refuse()) return;
      const why = knifeBlock();
      if (why) { toast(`Knife: ${why}`, { ms: 6000 }); return; }
      if (lipsOn) setLips(false);
    }
    knifeOn = !!on;
    knifeStart = null;
    knifeHover = null;
    drawKnife();
    drawPanel();
  }

  /**
   * The END POINT under css point (x, y): the surface hit snapped to the nearest vertex of its face, or with `onEdge` (Ctrl) to the nearest
   * point on its nearest edge (knife.js snapHit), plus the ray it was picked with; null off the model. Hidden faces are skipped.
   */
  function knifeHit(x, y, onEdge = knifeCtrl) {
    if (!model) return null;
    const { w, h: hh } = size();
    updateCamera();
    const cam = camera();
    raycaster.setFromCamera(new THREE.Vector2((x / w) * 2 - 1, 1 - (y / hh) * 2), cam);
    const o = raycaster.ray.origin;
    const d = raycaster.ray.direction;
    const hit = rayHit(model.pos, model.n, [o.x, o.y, o.z], [d.x, d.y, d.z], off);
    return hit ? { ...snapHit(model.pos, hit, onEdge), eye: [o.x, o.y, o.z], dir: [d.x, d.y, d.z], ortho: !!cam.isOrthographicCamera } : null;
  }

  /** Ctrl went down / up (or the mouse moved with it): the snap target under the mouse changes at once. */
  function setKnifeCtrl(on) {
    if (knifeCtrl === !!on) return;
    knifeCtrl = !!on;
    if (knifeOn && mouse) knifeMove(mouse);
    if (knifeOn) drawPanel();
  }

  /** The cut plane of start point `a` and end point `b` as seen NOW (b's ray: the eye, or the view direction in ortho). */
  const knifePlane = (a, b) => cutPlane(a.point, b.point, b.eye, b.dir, b.ortho);

  function knifeMove(p) {
    if (!knifeOn || knifeBusy || !model) return;
    const hit = knifeHit(p.x, p.y);
    let path = null;
    if (hit && knifeStart) {
      const normal = knifePlane(knifeStart, hit);
      if (normal) path = previewPath(model.pos, model.n, adjacency().faceVerts, knifeStart, hit, normal);
    }
    const was = knifeHover;
    knifeHover = hit ? { hit, path } : null;
    drawKnife();
    if (!!was?.path !== !!path || !!was !== !!knifeHover) drawPanel();
  }

  /**
   * The preview: the picked start point and the snap target under the mouse (yellow dot = a vertex, light blue = a point on an edge) and the
   * line of the cut between them (red and straight: no cut there).
   */
  function drawKnife() {
    const dots = { vertex: [], edge: [] };
    if (knifeOn && knifeStart) dots[knifeStart.kind].push(...knifeStart.point);
    if (knifeOn && knifeHover?.hit) dots[knifeHover.hit.kind].push(...knifeHover.hit.point);
    for (const [object, list] of [[knifeDots, dots.vertex], [knifeEdgeDots, dots.edge]]) {
      object.geometry.dispose();
      object.geometry = new THREE.BufferGeometry();
      object.geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(list), 3));
      object.visible = list.length > 0;
    }
    const line = knifeOn && knifeStart && knifeHover?.hit ? (knifeHover.path || [...knifeStart.point, ...knifeHover.hit.point]) : null;
    knifeLine.geometry.dispose();
    knifeLine.geometry = new THREE.BufferGeometry();
    knifeLine.geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(line || []), 3));
    knifeLine.material = line && !knifeHover.path ? knifeBadMaterial : knifeLineMaterial;
    knifeLine.visible = !!line;
    request();
  }

  /** A left click with the Knife: the first sets the start point, the second commits the cut (Shift: and goes on from its end). */
  function knifeClick(p, event) {
    if (knifeBusy) return undefined;
    const why = knifeBlock();
    if (why) { toast(`Knife: ${why}`, { ms: 6000 }); setKnife(false); return undefined; }
    const hit = knifeHit(p.x, p.y);
    if (!hit) { toast('Knife: click on the model', { ms: 1500 }); return undefined; }
    if (!knifeStart) {
      knifeStart = hit;
      knifeHover = null;
      drawKnife();
      drawPanel();
      return undefined;
    }
    return knifeCommit(knifeStart, hit, !!event?.shiftKey, p);
  }

  /** Make the cut from `a` to `b`: the server applies it to the cuts so far and returns the new effective mesh (one undo step). */
  async function knifeCommit(a, b, chain, at) {
    const normal = knifePlane(a, b);
    if (!normal) { toast('Knife: the two points are the same', { ms: 2500 }); return; }
    const m = model;
    const op = { a: endRef(a), b: endRef(b), normal };          // (end points: a vertex or a point on an edge, never inside a face)
    const ops = [...m.cut.ops, op];
    knifeBusy = true;
    drawPanel();
    try {
      const mesh = decodeCutMesh(await api.cutMesh(cutBody(m.target, m.info, ops)), ops);
      if (model !== m) return;
      const before = m.cut;
      setMesh(mesh, true);
      push({ kind: 'cut', before, after: mesh });
      if (chain && knifeOn) knifeStart = nearestCorner(model.pos, model.n, b.point, off);      // go on from the end point: a vertex of the new mesh
      toast(`Cut: ${mesh.n - before.n} face${mesh.n - before.n === 1 ? '' : 's'} added`, { ms: 2000 });
    } catch (error) {
      if (model === m) toast(`Knife: ${error.message}`, { ms: 7000 });
    } finally {
      knifeBusy = false;
      if (model === m) { drawKnife(); drawPanel(); }
    }
  }

  // ---- yellow edges (lips.js yellowEdgeMap; the 3D view's slider, here on the painter's labels) -----------------------
  /** The tertiary role index when the unit can be painted yellow, else null. */
  function yellowRole() {
    if (!model) return null;
    const t = model.roles.indexOf('tertiary');
    return t >= 0 && model.assignable.has('tertiary') ? t : null;
  }

  function yeLabel(strength, count = null) {
    const s = Math.max(0, Math.min(100, Math.round(Number(strength) || 0)));
    if (s <= 0) return 'off';
    const deg = Math.round(yellowEdgeParams(s).theta);
    return count != null ? `${s} (${deg}° · +${count})` : `${s} (${deg}°)`;
  }

  /**
   * The drag's fixed inputs, made once when it starts: the labels without the current yellow-edge faces (they go back to their default
   * role, like the 3D view's slider), the faces the pass may not change (painted by hand, hidden, not shown, `remove`) and the trigger table.
   */
  function yeStart() {
    const tert = yellowRole();
    if (tert == null) return null;
    const rec = yellowEdgesRecord();
    const yeSet = new Set(rec ? rec.faces : []);
    const base = Int32Array.from(model.cur);
    const frozen = new Uint8Array(model.n);
    for (let i = 0; i < model.n; i++) {
      if (yeSet.has(i)) { base[i] = model.orig[i]; continue; }
      if (model.cur[i] !== model.orig[i] || model.hidden[i] || model.absent?.[i] || model.cur[i] === model.removeRole) frozen[i] = 1;
    }
    const allowFrom = new Set(['primary', 'secondary', 'base'].map(r => model.roles.indexOf(r)).filter(i => i >= 0));
    model.lipPrep ||= lipPrep(model.pos, model.n);
    const trigger = yellowEdgeMap(model.lipPrep, base, { target: tert, allowFrom, maxStrength: 100, frozen });
    return { tert, yeSet, base, trigger, labels: null, strength: 0, faces: [] };
  }

  /** Preview `strength` while the slider is dragged (the labels are not changed yet). */
  function previewYellow(value) {
    if (!model || !editable()) return;
    if (knifeOn) setKnife(false);
    if (lipsOn) { lipsOn = false; lipResult = null; lipExcluded.clear(); }
    yeDrag ||= yeStart();
    if (!yeDrag) return;
    const s = Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
    const labels = Uint8Array.from(yeDrag.base);
    const faces = [];
    if (s >= YELLOW_LADDER_STEP) {
      const trig = yeDrag.trigger;
      for (let i = 0; i < model.n; i++) {
        if (trig[i] > 0 && trig[i] <= s && yeDrag.base[i] !== yeDrag.tert) { labels[i] = yeDrag.tert; faces.push(i); }
      }
    }
    Object.assign(yeDrag, { labels, strength: s, faces });
    yeValue.textContent = yeLabel(s, s > 0 ? faces.length : null);
    repaint();
  }

  /** Release: the preview becomes one undo step (the faces that change, and the `yellow_edges` record before / after). */
  function commitYellow(value) {
    if (!model || !editable()) { yeDrag = null; drawPanel(); return; }
    previewYellow(value);
    const d = yeDrag;
    yeDrag = null;
    if (!d) { repaint(); return; }
    const faces = [];
    for (let i = 0; i < model.n; i++) if (d.labels[i] !== model.cur[i]) faces.push(i);
    const after = d.strength > 0 ? { strength: d.strength, faces: d.faces } : null;
    const before = yellowEdgesSaved;
    if (!faces.length && (after?.strength ?? 0) === (before?.strength ?? 0)) { repaint(); return; }
    const op = { kind: 'assign', faces: Int32Array.from(faces), before: Uint8Array.from(faces, f => model.cur[f]),
      after: Uint8Array.from(faces, f => d.labels[f]), ye: { before, after } };
    redoOp(op);
    push(op);
    toast(after ? `Yellow edges (${after.strength}): ${after.faces.length} face${after.faces.length === 1 ? '' : 's'}` : 'Yellow edges cleared', { ms: 2500 });
  }

  // ---- lips (lips.js) -------------------------------------------------------------------------------------------
  function resetLips() {
    clearTimeout(lipTimer);
    lipTimer = null;
    lipsOn = false;
    lipResult = null;
    lipExcluded.clear();
    lipsSaved = [];
    lipsSession = [];
    yellowEdgesSaved = null;
    yeDrag = null;
  }

  function setLips(on) {
    if (on && refuse()) return;
    if (on && knifeOn) setKnife(false);
    lipsOn = !!on;
    lipExcluded.clear();
    clearTimeout(lipTimer);
    lipTimer = null;
    lipResult = null;
    if (lipsOn) computeLips();
    else repaint();
  }

  function scheduleLips(delay = LIP_DEBOUNCE) {
    if (!lipsOn) return;
    clearTimeout(lipTimer);
    lipTimer = setTimeout(computeLips, delay);
  }

  /** The proposals on the current labels (unsaved edits included); hidden faces are not changed but count as neighbours. */
  function computeLips() {
    clearTimeout(lipTimer);
    lipTimer = null;
    if (!model || !lipsOn) return;
    model.lipPrep ||= lipPrep(model.pos, model.n);
    const noFrom = new Set();
    const noTo = new Set();
    model.roles.forEach((name, i) => {
      if (name === 'base' || i === model.removeRole) { noFrom.add(i); noTo.add(i); } else if (!model.assignable.has(name)) noTo.add(i);   // never propose base / uncertain / remove
    });
    const frozen = model.mirrorShown ? Uint8Array.from(model.hidden, (h, i) => (h || model.absent[i] ? 1 : 0)) : model.hidden;   // not shown = not proposed
    lipResult = lipProposals(model.lipPrep, model.cur, { ...strengthParams(lipStrength), noFrom, noTo, frozen });
    repaint();
  }

  function lipExcludedGroups() {
    const out = new Uint8Array(lipResult.groups);
    for (const f of lipExcluded) { const g = lipResult.group[f]; if (g >= 0) out[g] = 1; }
    return out;
  }

  function lipCounts() {
    if (!model || !lipResult) return null;
    const ex = lipExcludedGroups();
    let faces = 0;
    let excludedFaces = 0;
    for (let i = 0; i < model.n; i++) {
      const g = lipResult.group[i];
      if (g < 0) continue;
      if (ex[g]) excludedFaces++; else faces++;
    }
    const excludedGroups = countOf(ex);
    return { faces, groups: lipResult.groups - excludedGroups, excludedFaces, excludedGroups };
  }

  /** Shift+click on a proposed face: exclude / include its whole proposal patch. */
  function toggleLipPatch(f) {
    const g = lipResult.group[f];
    const off = lipExcludedGroups()[g];
    for (let i = 0; i < model.n; i++) {
      if (lipResult.group[i] !== g) continue;
      if (off) lipExcluded.delete(i); else lipExcluded.add(i);
    }
    repaint();
  }

  /** {faces, roles, rejected} of the shown, not excluded proposals (faces whose role would really change). */
  function lipChoice() {
    const ex = lipExcludedGroups();
    const faces = [];
    const roles = [];
    const rejected = [];
    for (let i = 0; i < model.n; i++) {
      const r = lipResult.role[i];
      if (r < 0 || off(i)) continue;
      if (ex[lipResult.group[i]]) { rejected.push(i); continue; }
      if (model.cur[i] === r) continue;
      faces.push(i);
      roles.push(r);
    }
    return { faces, roles, rejected };
  }

  function applyLips() {
    if (refuse() || !lipsOn || !lipResult) return;
    const { faces, roles, rejected } = lipChoice();
    if (!faces.length) { toast('No lip faces to apply'); return; }
    const op = { kind: 'assign', faces: Int32Array.from(faces), before: Uint8Array.from(faces, f => model.cur[f]), after: Uint8Array.from(roles),
      lips: { strength: lipStrength, at: new Date().toISOString(), rejected, undone: false } };
    lipsOn = false;
    lipResult = null;
    lipExcluded.clear();
    redoOp(op);
    push(op);
    lipsSession.push(op);
    toast(`Lips applied: ${faces.length} face${faces.length === 1 ? '' : 's'}${rejected.length ? `, ${rejected.length} excluded` : ''}`, { ms: 2500 });
  }

  function selectLips() {
    if (refuse() || !lipsOn || !lipResult) return;
    const { faces } = lipChoice();
    lipsOn = false;
    lipResult = null;
    lipExcluded.clear();
    setSelection(sel => { sel.fill(0); for (const f of faces) sel[f] = 1; });
    toast(`${faces.length} lip face${faces.length === 1 ? '' : 's'} selected`, { ms: 2500 });
  }

  /** Internal lips entries from a saved / stashed record (`faceEdits` = that record's face edits: the role each applied face got). */
  function lipEntries(list, faceEdits) {
    if (!Array.isArray(list)) return [];
    const ok = f => Number.isInteger(f) && f >= 0 && f < model.n;
    return list.filter(e => e && typeof e === 'object').map(e => {
      const applied = (Array.isArray(e.applied) ? e.applied : []).filter(ok);
      return { strength: e.strength, at: e.at, faces: applied, roles: applied.map(f => model.roles.indexOf((faceEdits || {})[f])),
        rejected: (Array.isArray(e.rejected) ? e.rejected : []).filter(ok) };
    });
  }

  /** The `lips` record to save: saved entries, then this session's applies that are not undone; `applied` keeps only faces that still
   * have the role Apply lips gave them. */
  function lipsRecord() {
    const entries = [...lipsSaved];
    for (const op of lipsSession) {
      if (!op.lips.undone) entries.push({ strength: op.lips.strength, at: op.lips.at, faces: op.faces, roles: op.after, rejected: op.lips.rejected });
    }
    return entries.map(e => {
      const applied = [];
      e.faces.forEach((f, k) => { if (e.roles[k] >= 0 && model.cur[f] === e.roles[k]) applied.push(f); });
      const out = { strength: e.strength, applied: applied.sort((a, b) => a - b), rejected: [...e.rejected].sort((a, b) => a - b) };
      if (e.at) out.at = e.at;
      return out;
    });
  }

  /** Internal yellow_edges entry from a saved / stashed record ({strength, faces} | null). */
  function yellowEdgesEntry(raw, faceEdits) {
    if (!raw || typeof raw !== 'object') return null;
    const strength = Math.max(0, Math.min(100, Math.round(Number(raw.strength) || 0)));
    if (strength <= 0) return null;
    const faces = (Array.isArray(raw.faces) ? raw.faces : [])
      .filter(f => Number.isInteger(f) && f >= 0 && f < model.n && (faceEdits || {})[f] === 'tertiary');
    return { strength, faces };
  }

  /** The `yellow_edges` record to save: keeps only faces that still have role `tertiary`. */
  function yellowEdgesRecord() {
    if (!yellowEdgesSaved || !(yellowEdgesSaved.strength > 0)) return null;
    const tert = model.roles.indexOf('tertiary');
    if (tert < 0) return null;
    const kept = [];
    for (const f of yellowEdgesSaved.faces) {
      if (f >= 0 && f < model.n && model.cur[f] === tert) kept.push(f);
    }
    return { strength: yellowEdgesSaved.strength, faces: kept.sort((a, b) => a - b) };
  }

  // ---- saving -------------------------------------------------------------------------------------------------
  function editsOf() {
    const faces = {};
    const marks = [];
    for (let i = 0; i < model.n; i++) {
      if (model.cur[i] !== model.orig[i]) faces[i] = model.roles[model.cur[i]];
      if (model.mark[i]) marks.push(i);
    }
    return { faces, marks, lips: lipsRecord(), yellow_edges: yellowEdgesRecord(), cuts: model.cut.ops };
  }
  const editsKey = () => JSON.stringify(editsOf());
  const isDirty = () => !!model && !model.ro && editsKey() !== savedKey;

  /** Save the shown LOD's edits. Resolves true when saved (or nothing to save). Never throws. */
  async function save() {
    if (!model || model.ro) return true;
    if (saving) await saving.catch(() => {});
    if (!isDirty()) return true;
    const m = model;
    const { faces, marks, lips, yellow_edges, cuts } = editsOf();
    const key = JSON.stringify({ faces, marks, lips, yellow_edges, cuts });
    const t = m.target;
    // `cuts` is always sent (the knife ops the face numbers belong to; [] = none): the server refuses a save without it on a cut file
    const body = { id: t.itemId, race: t.race, module: t.module, lod: t.lod, job: t.job, source_sha256: m.info.source_sha256,
      face_count: m.n, base_updated_at: baseUpdatedAt, faces, marks, lips, yellow_edges, cuts };
    // `backgroundSave`: the model may be replaced (or the page closed) while this request runs, so the edits are kept in this browser
    // from the start; a save that worked removes them again (below), any other end leaves them for the next load of this LOD
    if (backgroundSave) storage.set(STASH + m.key, { sha: m.info.source_sha256, faces, marks, lips, yellow_edges, cuts, at: Date.now() });
    saving = api.saveLabelEdits(body);
    savingModel = m;
    drawPanel();
    try {
      const result = await saving;
      storage.set(STASH + m.key, null);
      if (model === m) {
        baseUpdatedAt = result.updated_at;
        savedKey = key;
        lipsSaved = lipEntries(lips, faces);
        lipsSession = [];
        yellowEdgesSaved = yellowEdgesEntry(yellow_edges, faces);
      }
      onSaved({ ...t, faces: result.faces, marks: result.marks, cuts: cuts.length, yellow_edges: result.yellow_edges ?? 0, updated_at: result.updated_at });
      toast(`Labels saved: ${result.faces} painted, ${result.marks} marked (${pretty(t.race)} ${pretty(t.module)} ${lodLabel(t.lod)})`, { ms: 3000 });
      return true;
    } catch (error) {
      storage.set(STASH + m.key, { sha: m.info.source_sha256, faces, marks, lips, yellow_edges, cuts, at: Date.now() });
      const why = error.code === 'glb' ? 'the GLB changed since it was loaded'
        : error.code === 'changed' ? 'the labels were saved elsewhere meanwhile'
          : error.code === 'locked' ? 'the set is approved'
            : error.code === 'cuts' ? 'the saved edits have knife cuts this page did not load (reload the page)' : error.message;
      toast(`Labels NOT saved: ${why}. Your edits are kept in this browser and come back when this LOD is opened again.`, { ms: 12000 });
      try { onSaveFailed(t, error); } catch (failure) { console.warn('onSaveFailed failed', failure); }
      return false;
    } finally {
      saving = null;
      savingModel = null;
      if (model === m || (backgroundSave && model)) drawPanel();   // (a background save: the model shown now was waiting for it)
    }
  }

  /** Save when there is anything unsaved (before another LOD / unit / closing). */
  /** Save unsaved edits; false when a save was needed and failed (the caller should not go on as if they were saved). */
  async function flush() {
    return (await save()) !== false;      // save() waits for a running save and is a no-op when nothing is unsaved
  }

  function beforeUnload(event) {
    if (!isDirty()) return;
    const { faces, marks, lips, yellow_edges, cuts } = editsOf();
    storage.set(STASH + model.key, { sha: model.info.source_sha256, faces, marks, lips, yellow_edges, cuts, at: Date.now() });
    event.preventDefault();
    event.returnValue = '';
  }
  window.addEventListener('beforeunload', beforeUnload);

  // ---- navigation (nav.js) ---------------------------------------------------------------------------------
  const surfacePoint = (x, y) => (model ? navigation.surfacePoint(x, y) : null);
  const screenOf = point => navigation.screenOf(point);

  // ---- pointer ----------------------------------------------------------------------------------------------
  const local = event => {
    const r = canvas.getBoundingClientRect();
    return { x: event.clientX - r.left, y: event.clientY - r.top };
  };

  // middle / right drag, wheel, context menu: nav.js (its own listeners on the canvas). Here: the left button's selection.
  canvas.addEventListener('pointermove', event => {
    mouse = local(event);
    if (knifeOn) {
      const held = event.ctrlKey || event.metaKey;
      if (held !== knifeCtrl) { knifeCtrl = held; drawPanel(); }
      knifeMove(mouse);
    }
    if (!drag) return;
    const p = mouse;
    drag.last = p;
    if (drag.kind === 'select') {
      if (!drag.box && Math.hypot(p.x - drag.start.x, p.y - drag.start.y) >= DRAG_THRESHOLD) drag.box = true;
      if (drag.box) {
        Object.assign(boxRect.style, { left: `${Math.min(p.x, drag.start.x)}px`, top: `${Math.min(p.y, drag.start.y)}px`,
          width: `${Math.abs(p.x - drag.start.x)}px`, height: `${Math.abs(p.y - drag.start.y)}px` });
        boxRect.hidden = false;
      }
    }
  });
  canvas.addEventListener('pointerdown', event => {
    if (!model) return;
    if (document.activeElement && document.activeElement !== document.body && document.activeElement.closest?.('select, input')) {
      document.activeElement.blur();                    // keys must reach the painter, not a select that kept the focus
    }
    const p = local(event);
    mouse = p;
    if (event.button === 0) {
      drag = knifeOn ? { kind: 'knife', start: p, last: p, pointer: event.pointerId }
        : { kind: 'select', start: p, last: p, box: false, pointer: event.pointerId,
          mode: event.shiftKey ? 'add' : event.ctrlKey ? 'sub' : 'set' };
    } else {
      return;
    }
    canvas.setPointerCapture(event.pointerId);
  });
  const endDrag = (event, cancel = false) => {
    if (!drag || (event && event.pointerId !== drag.pointer)) return;
    const d = drag;
    drag = null;
    boxRect.hidden = true;
    if (cancel || !model) return;
    if (d.kind === 'select') {
      const p = event ? local(event) : d.last;
      if (d.box) boxSelect(d.start.x, d.start.y, p.x, p.y, d.mode);
      else click(d.start.x, d.start.y, event);
    } else if (d.kind === 'knife') {
      const p = event ? local(event) : d.last;
      if (Math.hypot(p.x - d.start.x, p.y - d.start.y) <= DRAG_THRESHOLD * 3) {     // a click, not a drag (Ctrl = on an edge, nothing else)
        if (event) knifeCtrl = event.ctrlKey || event.metaKey;
        knifeClick(p, event);
      }
    }
  };
  canvas.addEventListener('pointerup', event => endDrag(event));
  canvas.addEventListener('pointercancel', event => endDrag(event, true));
  canvas.addEventListener('pointerleave', () => {
    if (!drag) mouse = null;
    if (knifeOn && knifeHover) { knifeHover = null; drawKnife(); drawPanel(); }
  });

  // ---- keys -------------------------------------------------------------------------------------------------
  /** Ctrl pressed / released while the Knife is on: the snap target switches between vertex and edge without a mouse move. */
  function onCtrl(event) {
    if (visible && keysOn && knifeOn && (event.key === 'Control' || event.key === 'Meta')) setKnifeCtrl(event.type === 'keydown');
  }
  window.addEventListener('keydown', onCtrl, true);
  window.addEventListener('keyup', onCtrl, true);

  function onKey(event) {
    if (!visible || !keysOn) return;
    const t = event.target;
    if (t instanceof Element && (t.closest('select, textarea') || (t.matches('input') && t.type !== 'checkbox'))) return;
    if (document.querySelector('.confirm-overlay, .q-confirm')) return;
    const key = event.key.toLowerCase();
    if (key === 'backspace' && !model) { event.preventDefault(); event.stopPropagation(); return; }   // never "back", even while loading
    const code = event.code;
    const ctrl = event.ctrlKey || event.metaKey;
    const handled = () => { event.preventDefault(); event.stopPropagation(); };
    if (key === 'backspace' || (ctrl && event.shiftKey && key === 'a')) { handled(); if (!event.repeat) assign(); return; }
    if (key === 'tab') { handled(); onExit(); return; }
    if (key === 'escape' && (drag || navigation.dragging)) { handled(); endDrag(null, true); navigation.cancelDrag(); return; }
    if (key === 'escape' && knifeOn) {                      // first Esc drops the start point, the next leaves the Knife
      handled();
      if (knifeStart) { knifeStart = null; knifeHover = null; drawKnife(); drawPanel(); } else setKnife(false);
      return;
    }
    if (ctrl && key === 's') { handled(); save(); return; }
    if (ctrl && key === 'z') { handled(); if (event.shiftKey) redo(); else undo(); return; }
    if (ctrl && key === 'y') { handled(); redo(); return; }
    if (!model) { if (key.length === 1 && !ctrl && !event.altKey) handled(); return; }   // still loading: no letter reaches the modal (A = approve)
    if (ctrl && key === 'i') { handled(); invert(); return; }
    if (ctrl && key === 'l') { handled(); linkedOfSelection(); return; }
    if (ctrl && code === 'NumpadAdd') { handled(); grow(); return; }
    if (ctrl && code === 'NumpadSubtract') { handled(); shrink(); return; }
    if (event.altKey && key === 'a') { handled(); selectAll(false); return; }
    if (event.altKey && key === 'h') { handled(); reveal(); return; }
    if (event.altKey && key === 'z') { handled(); setXray(!xray); return; }
    if (navigation.handleKey(event, { frameAll: () => frameFaces(false), frameSelected: () => frameFaces(model.sel.some(Boolean)) })) {
      handled();
      return;
    }
    if (ctrl || event.altKey) return;
    if (key === 'a') { handled(); selectAll(true); return; }
    if (key === 'm') { handled(); if (!event.repeat) toggleMarks(); return; }
    if (key === 'l') { handled(); linkedUnderCursor(!event.shiftKey); return; }
    if (key === 'h') { handled(); hide(!event.shiftKey); return; }
    if (key === 'k') { handled(); if (!event.repeat) setKnife(!knifeOn); return; }
    if (key.length === 1) event.stopPropagation();      // other letters do nothing here (no Approve on A, no base toggle on B)
  }
  window.addEventListener('keydown', onKey, true);

  // ---- api --------------------------------------------------------------------------------------------------
  const handle = {
    load,
    setMirror,
    save,
    flush,
    get dirty() { return isDirty(); },
    get visible() { return visible; },
    show() {
      visible = true;
      root.hidden = false;
      resize();
      request();
    },
    hide() {
      visible = false;
      root.hidden = true;
      drag = null;
      boxRect.hidden = true;
      if (knifeOn) setKnife(false);
    },
    /** Give / take the keyboard (several painters on one page: only the one under the mouse reacts to keys). */
    setKeysActive(on) { keysOn = !!on; },
    get keysActive() { return keysOn; },
    get loaded() { return !!model; },
    /** The target of the model that is loaded now (load()'s argument), or null. */
    get target() { return model?.target ?? null; },
    /** The roles that can be painted, in the painter's order: {names, colors: {name: hex}, remove (the remove role's name | null), active}; null without a model. */
    roles() {
      if (!model) return null;
      const names = model.roles.filter(name => model.assignable.has(name));
      return { names, colors: Object.fromEntries(names.map(name => [name, model.colors[model.roles.indexOf(name)]])),
        remove: model.removeRole >= 0 ? model.roles[model.removeRole] : null, active: roleName(active) };
    },
    /** Make `name` the active role (false when this model cannot be painted with it: the active role then stays). No onActiveRole call. */
    setActiveRole(name) {
      const i = model ? model.roles.indexOf(name) : -1;
      if (i < 0 || !model.assignable.has(name)) return false;
      if (active !== i) { active = i; drawPanel(); }
      return true;
    },
    assign: () => assign(),
    /** Deselect every face (no onSelect call). */
    clearSelection: () => { if (model?.sel.some(Boolean)) selectAll(false); },
    /** The notes of the shown model (view only, stale edits ...), what the panel's warning box says. */
    notes: () => (model ? [...model.notes] : []),
    /** The GET label_edits answer the shown model was built from (its `regions`: the Multi-paint region keys). */
    get info() { return model?.info ?? null; },
    /** The shown model's edits are being saved (not: a `backgroundSave` of the model it replaced is still running). */
    get saving() { return !!saving && savingModel === model; },
    /** The save load() last started for the model it replaced: a promise of true (saved, or nothing to save) / false (failed: stashed, the user was told). */
    get outgoing() { return outgoing; },
    get readOnly() { return !!model?.ro; },
    /** {center: [x, y, z], radius, box: [[lo], [hi]]} of what is drawn (the painter's own "frame all": the box and the ball round it), or null. */
    bounds() {
      if (!model) return null;
      const box = new THREE.Box3().setFromBufferAttribute(model.geom.attributes.position);
      if (box.isEmpty()) return null;
      const sphere = box.getBoundingSphere(new THREE.Sphere());
      return { center: sphere.center.toArray(), radius: sphere.radius, box: [box.min.toArray(), box.max.toArray()] };
    },
    /** For the browser test: counts of the shown model. */
    stats() {
      if (!model) return null;
      return { n: model.n, selected: countOf(model.sel), painted: editedCount(), marked: countOf(model.mark), active: roleName(active), dirty: isDirty(),
        ro: model.ro, roles: [...model.roles], lips: { on: lipsOn, strength: lipStrength, ...(lipCounts() || {}) },
        mirror: model.mirrorShown ? mirrorSpec(model.mirror) : null, shown: model.dn, absent: countOf(model.absent),
        n0: model.n0, cuts: model.cut.ops.length, undo: undoStack.length, redo: redoStack.length };
    },
    /** Browser check of the Knife: its state, the preview polyline (points) and the tool's own entry points. */
    knife: {
      get on() { return knifeOn; },
      get busy() { return knifeBusy; },
      get block() { return knifeBlock(); },
      get start() { return knifeStart ? { ...endRef(knifeStart), kind: knifeStart.kind, point: knifeStart.point } : null; },
      get hover() { return knifeHover?.hit ? { ...endRef(knifeHover.hit), kind: knifeHover.hit.kind, point: knifeHover.hit.point } : null; },
      get ctrl() { return knifeCtrl; },
      get preview() { return knifeHover?.path ? Array.from(knifeHover.path) : null; },
      get lineVisible() { return knifeLine.visible; },
      set: on => setKnife(on),
      move: (x, y) => knifeMove({ x, y }),
      click: (x, y, shift = false, ctrl = false) => { knifeCtrl = ctrl; return knifeClick({ x, y }, { shiftKey: shift }); },
      hit: (x, y, onEdge = false) => knifeHit(x, y, onEdge),
      ops: () => (model ? model.cut.ops.slice() : []),
    },
    undo: () => undo(),
    redo: () => redo(),
    /** Browser check of the Lips tool: proposed faces ([face, new role, excluded]) and the record that would be saved. */
    lipInfo() {
      if (!model) return null;
      const ex = lipResult ? lipExcludedGroups() : null;
      const faces = [];
      if (lipResult) for (let i = 0; i < model.n; i++) if (lipResult.role[i] >= 0) faces.push([i, roleName(lipResult.role[i]), !!ex[lipResult.group[i]]]);
      return { on: lipsOn, faces, record: lipsRecord() };
    },
    /** Screen position (css px) of face f's centre (browser checks). */
    faceScreen: f => screenOf(new THREE.Vector3().fromArray(model.centers, f * 3)),
    selectedFaces: () => (model ? selectedList() : []),
    /** Pick the face at css point (x, y) of the canvas (the browser test checks picking hits the visible face). */
    pickAt: (x, y) => pickAt(x, y),
    /** nav.js of the painter (browser checks). */
    navigation,
    /** Browser check of zoom to mouse: the surface point under (x, y) and where a world point is on screen now. */
    surfacePoint: (x, y) => surfacePoint(x, y)?.toArray() ?? null,
    screenOf: xyz => screenOf(new THREE.Vector3().fromArray(xyz)),
    roleOf: f => (model && f >= 0 ? roleName(model.cur[f]) : null),
    canvas,
    dispose() {
      const pending = flush();
      running = false;
      ++loads;
      clearTimeout(lipTimer);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('keydown', onCtrl, true);
      window.removeEventListener('keyup', onCtrl, true);
      navigation.dispose();
      window.removeEventListener('beforeunload', beforeUnload);
      observer.disconnect();
      pending.finally(() => {
        disposeModel();
        idTarget.dispose();
        for (const m of [surface, idMaterial, markMaterial, wireMaterial, selEdgeMaterial, markEdgeMaterial, lipEdgeMaterial, lipOffEdgeMaterial,
          cutEdgeMaterial, knifeLineMaterial, knifeBadMaterial, knifeDotMaterial, knifeEdgeDotMaterial]) m.dispose();
        knifeLine.geometry.dispose();
        knifeDots.geometry.dispose();
        knifeEdgeDots.geometry.dispose();
        renderer.dispose();
        renderer.forceContextLoss();
        root.remove();
      });
      return pending;
    },
  };
  root.painter = handle;           // for the browser check (document.querySelector('.paint-root').painter.stats())
  return handle;
}
