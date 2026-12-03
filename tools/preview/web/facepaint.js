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
// Picking renders face ids into an offscreen buffer, so a click hits the visible face and a box takes only visible faces (Blender's
// solid mode); in X-ray the projected face centres decide (Blender's face dots).
import * as THREE from 'three';
import { api } from './api.js';
import { lipPrep, lipProposals, strengthParams } from './lips.js';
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
 */
export function createPainter(container, { onSaved = () => {}, onExit = () => {}, info: infoOf = null } = {}) {
  // ---- DOM --------------------------------------------------------------------------------------------------
  const root = h('div', { class: 'paint-root', hidden: true });
  const canvasBox = h('div', { class: 'paint-canvas' });
  const boxRect = h('div', { class: 'paint-box', hidden: true });
  const message = h('div', { class: 'viewer-message', hidden: true });
  const panel = h('div', { class: 'paint-panel' });
  canvasBox.append(boxRect);
  root.append(canvasBox, panel, message);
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
  const navigation = createNavigation(canvas, { fov: 40, size: () => size(), request: () => request(), leftNavigates: false,
    hitTest: ray => (model ? ray.intersectObject(model.mesh, false)[0]?.point ?? null : null), onChange: () => drawPanel() });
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

  // ---- state ------------------------------------------------------------------------------------------------
  let model = null;          // {key, info, n, pos, centers, orig, cur, sel, mark, hidden, geom, mesh, ..., ro, roles, colors}
  let active = 0;            // active role index
  let showOriginal = false;
  let wire = !!storage.get('paint.wire', false);
  let marksOn = storage.get('paint.marks', true) !== false;   // show the review marks (stripes); off only hides them
  let xray = false;
  let mirror = !!storage.get('paint.mirror', false);
  const nav = navigation.state;
  let savedView = null;      // relative view kept across loads
  let undoStack = [];
  let redoStack = [];
  let savedKey = '';
  let baseUpdatedAt = null;
  let loads = 0;
  let saving = null;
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
  const orthoBtn = flag('Ortho', 'Orthographic view (Numpad 5)', () => nav.ortho, on => { nav.ortho = on; nav.autoOrtho = false; request(); });
  const resetViewBtn = button('Reset view', () => resetView(), '', 'Put the camera back in its default position (the whole model, from the front)');
  const exitBtn = button('Done', () => onExit(), '', 'Leave paint mode (Tab)');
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
  const applyLipsBtn = button('Apply lips', () => applyLips(), 'primary', 'Give the proposed (not excluded) faces their proposed roles (one undo step)');
  const selectLipsBtn = button('Select lips', () => selectLips(), '', 'Select the proposed (not excluded) faces instead, to assign the active role or mark them');
  panel.append(
    h('div', { class: 'paint-title' }, h('b', { text: 'Paint roles' }), status),
    warn, activeLine, swatches,
    h('div', { class: 'paint-row' }, assignBtn, mirrorBtn),
    h('div', { class: 'paint-row' }, selectRoleBtn, deselectRoleBtn),
    h('div', { class: 'paint-row' }, markBtn, clearMarksBtn),
    h('div', { class: 'paint-row' }, undoBtn, redoBtn, saveBtn),
    h('div', { class: 'paint-row' }, originalBtn, wireBtn, marksBtn, xrayBtn, orthoBtn),
    h('div', { class: 'paint-row' }, resetViewBtn),
    h('div', { class: 'paint-lips' },
      h('div', { class: 'paint-lip-head' }, h('b', { text: 'Lips' }), lipsBtn),
      h('div', { class: 'paint-lip-strength' }, lipSlider, lipValue),
      lipCount,
      h('div', { class: 'paint-row' }, applyLipsBtn, selectLipsBtn)),
    counts,
    h('details', { class: 'paint-help' }, h('summary', { text: 'Keys' }), h('div', { text:
      'Right-drag orbit · middle-drag or Shift+drag pan · Ctrl+drag / wheel zoom to the mouse · Numpad 1 3 7 (Ctrl: opposite) 5 9 · . frame selected · Home frame all. '
      + 'Click select + pick role · Shift+click toggle · drag box (Shift add, Ctrl remove) · A / Alt+A all / none · Ctrl+I invert · '
      + 'L / Shift+L linked under cursor · Ctrl+L linked · Ctrl+Numpad +/- grow / shrink · H / Shift+H / Alt+H hide / reveal · Alt+Z X-ray. '
      + 'Backspace or Ctrl+Shift+A assign · M mark · Ctrl+Z / Ctrl+Shift+Z undo / redo · Ctrl+S save · Tab done. '
      + 'Lips preview: Shift+click a proposed face to exclude / include its patch.' })),
    h('div', { class: 'paint-row' }, exitBtn));

  const roleName = i => model?.roles[i] ?? '?';
  const editable = () => !!model && !model.ro && !showOriginal;

  function drawPanel() {
    if (!model) {
      swatches.replaceChildren();
      activeLine.replaceChildren();
      counts.textContent = '';
      status.textContent = '';
      lipCount.textContent = '';
      lipValue.textContent = String(lipStrength);
      for (const b of [lipsBtn, lipSlider, applyLipsBtn, selectLipsBtn]) b.disabled = true;
      return;
    }
    const assignable = model.assignable;
    swatches.replaceChildren(...model.roles.map((name, i) => {
      if (!assignable.has(name)) return null;
      return h('button', { type: 'button', class: 'paint-swatch' + (i === active ? ' on' : ''), title: `Make ${name} the active role`,
        onclick: () => { active = i; drawPanel(); } },
        h('span', { class: 'chip', style: { background: model.colors[i] } }), h('span', { text: name }));
    }));
    activeLine.replaceChildren('Active: ', h('span', { class: 'chip', style: { background: model.colors[active] } }), h('b', { text: roleName(active) }));
    const edits = editedCount();
    const marks = countOf(model.mark);
    const selected = countOf(model.sel);
    const hidden = countOf(model.hidden);
    counts.textContent = `${selected.toLocaleString()} / ${model.n.toLocaleString()} selected · ${edits} painted · ${marks} marked`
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
    for (const [b, on] of [[mirrorBtn, mirror && !model.mirrorShown], [originalBtn, showOriginal], [wireBtn, wire], [marksBtn, marksOn], [xrayBtn, xray], [orthoBtn, nav.ortho], [lipsBtn, lipsOn]]) b.classList.toggle('on', on);
    lipValue.textContent = String(lipStrength);
    const lip = lipCounts();
    lipCount.textContent = !lipsOn ? '' : !lip ? 'computing...'
      : `${lip.faces} face${lip.faces === 1 ? '' : 's'} in ${lip.groups} patch${lip.groups === 1 ? '' : 'es'}`
        + (lip.excludedGroups ? ` · ${lip.excludedGroups} excluded (${lip.excludedFaces} faces)` : '');
    lipsBtn.disabled = !can;
    lipSlider.disabled = !can;
    applyLipsBtn.disabled = selectLipsBtn.disabled = !can || !lip || !lip.faces;
  }

  const countOf = arr => { let c = 0; for (let i = 0; i < arr.length; i++) c += arr[i] ? 1 : 0; return c; };
  function editedCount() {
    let c = 0;
    for (let i = 0; i < model.n; i++) if (model.cur[i] !== model.orig[i]) c++;
    return c;
  }

  // ---- model ------------------------------------------------------------------------------------------------
  function disposeModel() {
    if (!model) return;
    for (const obj of [model.mesh, model.idMesh, model.markMesh, model.wire, model.selEdges, model.markEdges, model.lipEdges, model.lipOffEdges]) {
      if (!obj) continue;
      obj.parent?.remove(obj);
      if (obj.geometry !== model.geom) obj.geometry?.dispose();
    }
    model.geom.dispose();
    model = null;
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
    await flush();
    if (mine !== loads) return;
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
    build(key, target, info, gltf);
    setMessage(null);
  }

  function build(key, target, info, gltf) {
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
    const n = prims.reduce((a, p) => a + p.faces, 0);
    const roles = [...info.roles];
    const colorHex = { ...info.colors };
    const roleIndex = name => {
      let i = roles.indexOf(name);
      if (i < 0) { roles.push(name); i = roles.length - 1; }
      return i;
    };
    const pos = new Float32Array(n * 9);
    const orig = new Uint8Array(n);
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
        orig[f] = r;
        for (let k = 0; k < 3; k++) {
          const vi = idx ? idx.getX(t * 3 + k) : t * 3 + k;
          v.fromBufferAttribute(p, vi).applyMatrix4(mesh.matrixWorld);
          pos.set([v.x, v.y, v.z], f * 9 + k * 3);
        }
      }
    }
    for (const { mesh } of prims) { mesh.geometry.dispose(); mesh.material?.dispose?.(); }

    const centers = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) {
      for (let c = 0; c < 3; c++) centers[i * 3 + c] = (pos[i * 9 + c] + pos[i * 9 + 3 + c] + pos[i * 9 + 6 + c]) / 3;
    }
    const colors = roles.map(name => colorHex[name] || '#ff8000');
    model = {
      key, target, info, n, pos, centers, orig, cur: orig.slice(), sel: new Uint8Array(n), mark: new Uint8Array(n), hidden: new Uint8Array(n),
      geom: null, roles, colors, linear: colors.map(c => new THREE.Color(c)), assignable: new Set(info.roles), locked: !!target.locked,
      ro: !!target.locked || problems.length > 0, adjacency: null, grid: null,
      mirror: target.mirror?.side ? { side: target.mirror.side, snap: Number(target.mirror.snap) || 0, hand_join: target.mirror.hand_join } : null, mirrorShown: false, prep: undefined,
      absent: new Uint8Array(n), dn: 0, dpos: null, dsrc: null, dcenters: null,
    };
    makeDisplay();
    const geom = model.geom;
    if (model.mirror && !model.mirrorShown) problems.push('the mirrored preview is not available for this unit (no plane data): the whole model is shown');

    // saved edits on top of the GLB's labels (only when painted on this very GLB)
    const notes = [...problems];
    const rec = info.edits;
    if (rec?.error) {
      notes.push(`The saved edits file is unreadable (${rec.error}); saving replaces it (the old one is kept in history).`);
    } else if (rec && info.stale) {
      notes.push(`Saved edits (${Object.keys(rec.faces || {}).length} faces, ${(rec.marks || []).length} marks) were painted on an older GLB and are not shown; saving replaces them (kept in history).`);
    } else if (rec) {
      let unknown = 0;
      for (const [k, name] of Object.entries(rec.faces || {})) {
        const i = Number(k);
        const r = model.roles.indexOf(name);
        if (i >= 0 && i < n && r >= 0) model.cur[i] = r; else unknown++;
      }
      for (const i of rec.marks || []) if (i >= 0 && i < n) model.mark[i] = 1;
      lipsSaved = lipEntries(rec.lips, rec.faces);
      if (unknown) notes.push(`${unknown} saved face edits did not apply (unknown role or face).`);
    }
    baseUpdatedAt = rec && !rec.error ? (rec.updated_at ?? null) : null;    // the server's check that nobody saved in between
    savedKey = editsKey();                     // what is shown now counts as saved (a stale / unreadable file is only replaced by a real edit)
    // edits whose save failed earlier (this browser)
    const stash = storage.get(STASH + key);
    if (stash && stash.sha === info.source_sha256 && !model.ro) {
      for (let i = 0; i < n; i++) model.cur[i] = model.orig[i];
      for (const [k, name] of Object.entries(stash.faces || {})) {
        const r = model.roles.indexOf(name);
        if (Number(k) < n && r >= 0) model.cur[Number(k)] = r;
      }
      model.mark.fill(0);
      for (const i of stash.marks || []) if (i < n) model.mark[i] = 1;
      lipsSaved = lipEntries(stash.lips, stash.faces);
      notes.push('Unsaved edits from an earlier failed save were restored: Save to keep them.');
    }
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
    setXray(xray);
    drawPanel();
    request();
  }

  /**
   * (Re)build what is drawn from the source faces and the unit's Mirror choice: the shown triangles (model.dpos, dn), their source face
   * (model.dsrc) and the faces that are not shown (model.absent). Without a choice the display is the source itself.
   */
  function makeDisplay() {
    for (const slot of ['mesh', 'idMesh', 'markMesh', 'wire', 'selEdges', 'markEdges', 'lipEdges', 'lipOffEdges']) {
      const obj = model[slot];
      if (!obj) continue;
      obj.parent?.remove(obj);
      if (obj.geometry !== model.geom) obj.geometry?.dispose();
      model[slot] = null;
    }
    model.geom?.dispose();
    let shown = null;
    if (model.mirror) {
      if (model.prep === undefined) model.prep = mirrorPrep(model.pos, model.n, model.info.mirror_info);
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
  const off = i => model.hidden[i] || model.absent[i];

  /** The unit's Mirror choice changed ({side, snap, hand_join?} | null): redraw the same faces (edits, marks, undo and the camera stay). */
  function setMirror(choice) {
    if (!model) return;
    const next = choice?.side ? { side: choice.side, snap: Number(choice.snap) || 0, hand_join: choice.hand_join } : null;
    if (mirrorSpec(next) === mirrorSpec(model.mirror)) return;
    model.mirror = next;
    makeDisplay();
    applyHidden();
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
      if (model.hidden[i] || (useSelection && !model.sel[i])) continue;
      for (let k = 0; k < 3; k++) box.expandByPoint(p.fromArray(model.dpos, d * 9 + k * 3));
      any = true;
    }
    if (any) frameBox(box);
  }

  // ---- drawing of roles / selection / marks / wire ------------------------------------------------------------
  function repaint() {
    if (!model) return;
    const col = model.geom.attributes.color.array;
    const c = new THREE.Color();
    const lip = lipsOn && lipResult && !showOriginal ? lipResult : null;
    const excluded = lip ? lipExcludedGroups() : null;
    const lipOn = new Uint8Array(model.n);
    const lipOff = new Uint8Array(model.n);
    const face = new Float32Array(model.n * 3);
    for (let i = 0; i < model.n; i++) {
      c.copy(model.linear[showOriginal ? model.orig[i] : model.cur[i]]);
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
    for (let d = 0; d < model.dn; d++) if (flags[model.dsrc[d]] && !model.hidden[model.dsrc[d]]) count++;
    const out = new Float32Array(count * 18);
    let o = 0;
    for (let d = 0; d < model.dn; d++) {
      const i = model.dsrc[d];
      if (!flags[i] || model.hidden[i]) continue;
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
    for (let d = 0; d < model.dn; d++) if (model.mark[model.dsrc[d]] && !model.hidden[model.dsrc[d]]) idx.push(d * 3, d * 3 + 1, d * 3 + 2);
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

  function applyHidden() {
    const idx = [];
    for (let d = 0; d < model.dn; d++) if (!model.hidden[model.dsrc[d]]) idx.push(d * 3, d * 3 + 1, d * 3 + 2);
    model.geom.setIndex(idx);
    buildMarks();
    buildWire();
    repaint();
    scheduleLips(0);
  }

  function setXray(on) {
    xray = !!on;
    surface.transparent = xray;
    surface.opacity = xray ? 0.5 : 1;
    surface.depthWrite = !xray;
    surface.needsUpdate = true;
    for (const m of [selEdgeMaterial, markEdgeMaterial, markMaterial, lipEdgeMaterial, lipOffEdgeMaterial]) { m.depthTest = !xray; m.needsUpdate = true; }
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
      if (model.hidden[model.dsrc[i]]) continue;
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
    if (model.assignable.has(model.roles[role])) active = role;
    setSelection(sel => { sel.fill(0); sel[f] = 1; });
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
    const arr = op.kind === 'assign' ? model.cur : model.mark;
    if (typeof op.after === 'number') for (const f of op.faces) arr[f] = op.after;
    else op.faces.forEach((f, k) => { arr[f] = op.after[k]; });     // Apply lips: a role per face
    changed(op.kind);
  }

  function undoOp(op) {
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

  // ---- lips (lips.js) -------------------------------------------------------------------------------------------
  function resetLips() {
    clearTimeout(lipTimer);
    lipTimer = null;
    lipsOn = false;
    lipResult = null;
    lipExcluded.clear();
    lipsSaved = [];
    lipsSession = [];
  }

  function setLips(on) {
    if (on && refuse()) return;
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
      if (name === 'base') { noFrom.add(i); noTo.add(i); } else if (!model.assignable.has(name)) noTo.add(i);   // never propose base / uncertain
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

  // ---- saving -------------------------------------------------------------------------------------------------
  function editsOf() {
    const faces = {};
    const marks = [];
    for (let i = 0; i < model.n; i++) {
      if (model.cur[i] !== model.orig[i]) faces[i] = model.roles[model.cur[i]];
      if (model.mark[i]) marks.push(i);
    }
    return { faces, marks, lips: lipsRecord() };
  }
  const editsKey = () => JSON.stringify(editsOf());
  const isDirty = () => !!model && !model.ro && editsKey() !== savedKey;

  /** Save the shown LOD's edits. Resolves true when saved (or nothing to save). Never throws. */
  async function save() {
    if (!model || model.ro) return true;
    if (saving) await saving.catch(() => {});
    if (!isDirty()) return true;
    const m = model;
    const { faces, marks, lips } = editsOf();
    const key = JSON.stringify({ faces, marks, lips });
    const t = m.target;
    const body = { id: t.itemId, race: t.race, module: t.module, lod: t.lod, job: t.job, source_sha256: m.info.source_sha256,
      face_count: m.n, base_updated_at: baseUpdatedAt, faces, marks, lips };
    saving = api.saveLabelEdits(body);
    drawPanel();
    try {
      const result = await saving;
      storage.set(STASH + m.key, null);
      if (model === m) {
        baseUpdatedAt = result.updated_at;
        savedKey = key;
        lipsSaved = lipEntries(lips, faces);
        lipsSession = [];
      }
      onSaved({ ...t, faces: result.faces, marks: result.marks, updated_at: result.updated_at });
      toast(`Labels saved: ${result.faces} painted, ${result.marks} marked (${pretty(t.race)} ${pretty(t.module)} ${lodLabel(t.lod)})`, { ms: 3000 });
      return true;
    } catch (error) {
      storage.set(STASH + m.key, { sha: m.info.source_sha256, faces, marks, lips, at: Date.now() });
      const why = error.code === 'glb' ? 'the GLB changed since it was loaded'
        : error.code === 'changed' ? 'the labels were saved elsewhere meanwhile'
          : error.code === 'locked' ? 'the set is approved' : error.message;
      toast(`Labels NOT saved: ${why}. Your edits are kept in this browser and come back when this LOD is opened again.`, { ms: 12000 });
      return false;
    } finally {
      saving = null;
      if (model === m) drawPanel();
    }
  }

  /** Save when there is anything unsaved (before another LOD / unit / closing). */
  async function flush() {
    if (isDirty()) await save();
  }

  function beforeUnload(event) {
    if (!isDirty()) return;
    const { faces, marks, lips } = editsOf();
    storage.set(STASH + model.key, { sha: model.info.source_sha256, faces, marks, lips, at: Date.now() });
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
      drag = { kind: 'select', start: p, last: p, box: false, pointer: event.pointerId,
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
    }
  };
  canvas.addEventListener('pointerup', event => endDrag(event));
  canvas.addEventListener('pointercancel', event => endDrag(event, true));
  canvas.addEventListener('pointerleave', () => { if (!drag) mouse = null; });

  // ---- keys -------------------------------------------------------------------------------------------------
  function onKey(event) {
    if (!visible) return;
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
    },
    /** For the browser test: counts of the shown model. */
    stats() {
      if (!model) return null;
      return { n: model.n, selected: countOf(model.sel), painted: editedCount(), marked: countOf(model.mark), active: roleName(active), dirty: isDirty(),
        ro: model.ro, roles: [...model.roles], lips: { on: lipsOn, strength: lipStrength, ...(lipCounts() || {}) },
        mirror: model.mirrorShown ? mirrorSpec(model.mirror) : null, shown: model.dn, absent: countOf(model.absent) };
    },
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
      navigation.dispose();
      window.removeEventListener('beforeunload', beforeUnload);
      observer.disconnect();
      pending.finally(() => {
        disposeModel();
        idTarget.dispose();
        for (const m of [surface, idMaterial, markMaterial, wireMaterial, selEdgeMaterial, markEdgeMaterial, lipEdgeMaterial, lipOffEdgeMaterial]) m.dispose();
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
