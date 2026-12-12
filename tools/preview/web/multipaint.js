// Multi-paint (user request 2026-12-11; tools/preview/v2/DESIGN_PHASE3.md section W): the hover button of a 3D-tab card opens a dialog
// that fills the whole window (no border, radius or margin) with a 3 x 2 grid of face painters of ONE set and ONE unit (module) at a
// time, so the same body region can be looked at and painted on six races at once.
//   Pages: 1 = human, elf, halfling; 2 = dwarf, orc, gnome (columns); top row male, bottom row female (no gnome_male: an empty cell).
//          A race the set does not have (dropped, no LODs) is a placeholder cell with its name. Top bar buttons; Space / PageDown and Shift+Space / PageUp step through every (page, unit) pair, wrapping round.
//   Unit:  an armour set has two modules per race; the top bar's toggle switches ALL panes (an outfit set has just `outfit`: no toggle).
//   Pane:  a full painter (facepaint.js, `headless`) of the unit's selected LOD (`unit.lod`, what the 3D dialog shows) with the unit's
//          Mirror choice, saving the SAME label edits as the 3D dialog's Paint mode. Left click / drag selects, right drag orbits.
//          The painter's keys (Backspace / Ctrl+Shift+A assign, Ctrl+Z, M, Ctrl+S, A, L, H ...) go to the pane under the mouse only
//          (the last one hovered); one selection on the screen: selecting in a pane clears the others. Unsaved paint is saved on a page switch, a unit switch and on closing.
//   Speed (user 2026-12-11: a page / unit switch must be near-instant): a switch does not wait for the saves of the panes it replaces
//          (facepaint.js `backgroundSave`: each save starts at once and goes on behind the new page; only a unit that comes back before
//          its own save has finished waits for it), and once the first page is shown everything the other (page, unit) pairs need is
//          read in the background, a few at a time, in the order Space reaches them: the GET label_edits answer (the dialog's `infos`
//          cache, the painters' `info` source), the GLB bytes (viewer.js fetchGlb) and, where a unit has knife cuts, its cut mesh.
//          Only six painters ever exist (a browser allows about 16 WebGL contexts), so a switch still parses and builds its six models.
//   Approve (top right, user 2026-12-11): NO confirmation. Saves every pane, then sends the 3D dialog's approval (model3d.js approveArgs:
//          every live unit of the set at its selected LOD, conversion and Mirror choice, not only the shown page); success closes the
//          dialog with the 3D dialog's toast (Undo), a refusal is a toast and the dialog stays open with the item read again.
//   Roles: a column of dots down the left edge (no text, the name is the tooltip, the active one has a ring). ONE active role for
//          every pane: a dot sets it everywhere, and a role the painter itself makes active (clicking a face) goes to the others.
//   View:  right drag in any pane turns all six the same way and the wheel zooms all: the CHANGE of the pane that moved (yaw, pitch,
//          zoom factor: multipaint_math.js) is applied to every other pane about ITS OWN pivot. The camera only ever orbits / zooms about
//          the pivot (nav.js `fixedPivot`: no re-pivot to the surface under the mouse; a middle drag pans, synced, and a view change re-centres).
//   Regions (top-row digits, every pane at once): each pane's pivot jumps to that region of its own model (the server's `regions` of
//          GET /api/v2/label_edits, paint_labels.regions), framed (the region's box as seen from that direction fits the pane's width
//          and height with 15 % to spare), from the region's own direction: 1 neck, 2 / 4 right / left upper
//          arm, 3 / 5 right / left wrist, 6 / 8 right / left foot, 7 / 9 right / left leg (pivot at the knee), 0 pelvis from below,
//          Home the whole model from the front (also the view the dialog opens with). Right / left are anatomical (the model's own
//          `right` vector, from its body parts); a pane whose model has no such region (a gnome's legs) keeps its view.
// Agents never paint or approve on the user's behalf.
import { api } from './api.js';
import { createPainter } from './facepaint.js';
import { decodeCutMesh } from './knife.js';
import { openModal } from './modal.js';
import { approveArgs, approveBlockOf, noteApproved, noteUnits, shownUnitsOf, unitMirror } from './model3d.js';
import { addDelta, applyViewDelta, cellRace, fitBoxDistance, NO_DELTA, PAGES, REGION_KEYS, regionSpec, unionRoles, viewDelta, viewOfAngles, WHOLE } from './multipaint_math.js';
import { findCard, refresh } from './state.js';
import { toast } from './toast.js';
import { $, button, h, lodLabel, pretty } from './util.js';
import { fetchGlb } from './viewer.js';

const CELLS = 6;
const PRELOAD_PARALLEL = 3;             // background requests at once (they must not fight the page that is being shown)
const APPROVE_TITLE = 'Approve the set at the LODs shown (no confirmation)';
const PAINTER_FOV = 40;                 // facepaint.js's camera (createNavigation fov)
const FIT_MARGIN = 1.15;                // free space round a framed region
const KEY_HELP = 'Keys (every pane): 1 neck · 2 right upper arm · 3 right wrist · 4 left upper arm · 5 left wrist · 6 right foot · 7 right leg · '
  + '8 left foot · 9 left leg · 0 pelvis from below · Home whole model · Shift (tap) next region · Ctrl (tap) next page / unit, then the next region; Alt (tap) the same backwards (not with the Knife on) · Middle drag pans (a view change re-centres) · Space / PageDown next page or unit, Shift+Space / PageUp back (wraps round). '
  + 'Right-drag orbits and the wheel zooms all panes about their pivots. Painting keys (Backspace assign, Ctrl+Z, M, Ctrl+S, A, L, H ...) '
  + 'act on the pane under the mouse. Esc closes (unsaved paint is saved).';

const hasLods = unit => !!unit?.lods && Object.keys(unit.lods).length > 0;
/** One unit at one LOD of one conversion: the key of the dialog's caches (a painter target or anything with these four fields). */
const targetKey = t => `${t.race}/${t.module}/${t.job}/${t.lod}`;

/** Open the Multi-paint dialog of a 3D-tab set card. */
export async function showMultiPaint(card) {
  const overlay = $('modal');
  const modal = openModal({ title: card.title || pretty(card.name), onDismiss: () => {} });
  overlay.classList.add('multipaint');

  // ---- state ------------------------------------------------------------------------------------------------
  let item = null;
  let closed = false;
  let page = 0;
  let module = null;
  let role = 'primary';                 // the one active role of every pane
  let active = null;                    // the pane under the mouse (the last one hovered): the keyboard's
  let gen = 0;                          // page / unit switches
  let syncing = false;
  /** What every pane shows: a region and the turns / zoom made since the jump to it (a pane that loads later catches up). */
  let shared = { region: WHOLE.region, delta: { ...NO_DELTA }, pan: [0, 0, 0], ortho: false, autoOrtho: false };
  const infos = new Map();              // targetKey -> promise of the unit's GET label_edits answer (see infoFor)
  const cutMeshes = new Map();          // targetKey + '/' + mesh sha -> promise of the effective mesh of its saved knife cuts (see cutFor)
  const saves = new Map();              // targetKey -> promise (true / false) of a save of that unit that is still running
  const unsaved = new Map();            // targetKey -> target of a unit whose last save FAILED (its edits are kept in this browser)
  let preloadGen = 0;
  const preloaded = { total: 0, done: 0, running: false };
  let timing = null;                    // the running switch: {gen, t0, page, module}
  let lastSwitch = null;                // the last finished one: {page, module, ms (models built), paintMs (drawn), panes}
  let approving = false;
  let reloading = null;                 // the promise of a running reload of the item
  let seenCard = null;                  // the set's 3D card (JSON) when `item` was read: a difference = the set changed since

  // ---- DOM --------------------------------------------------------------------------------------------------
  const title = h('b', { class: 'mp-title', text: card.title || pretty(card.name) });
  const pageButtons = PAGES.map((races, i) => button(races.map(r => r[0].toUpperCase() + r.slice(1)).join(' · '), () => setPage(i), 'mp-page',
    `Page ${i + 1}: ${races.join(', ')} (Space / PageDown: next page or unit)`));
  const unitBox = h('span', { class: 'mp-units' });
  const note = h('span', { class: 'mp-note' });
  // the view (region) every pane is on: its key and name (user 2026-12-11), e.g. "3 right wrist", "Home whole model"
  const viewBadge = h('span', { class: 'mp-view', title: 'The view every pane is on (digits 1-0, Home; Shift tap: next view)' });
  const drawView = region => {
    const code = Object.keys(REGION_KEYS).find(k => REGION_KEYS[k].region === region);
    const key = !code ? '' : code === 'Home' ? 'Home' : code.replace('Digit', '');
    viewBadge.replaceChildren(h('b', { text: key }), ` ${regionSpec(region)?.label ?? region}`);
  };
  drawView(WHOLE.region);
  const help = h('span', { class: 'mp-help', text: 'keys ?', title: KEY_HELP });
  const closeButton = button('×', () => modal.close(), 'mp-close', 'Close (Esc): unsaved paint is saved');
  const approveButton = button('Approve', () => approve(), 'primary mp-approve', APPROVE_TITLE);
  approveButton.hidden = true;
  const bar = h('div', { class: 'mp-bar' }, title, h('span', { class: 'mp-pages' }, pageButtons), unitBox, viewBadge, note, h('span', { class: 'mp-space' }), help, approveButton, closeButton);
  const swatches = h('div', { class: 'mp-swatches' });
  const grid = h('div', { class: 'mp-grid' });
  const panes = Array.from({ length: CELLS }, (_, index) => {
    const label = h('div', { class: 'mp-label', hidden: true });
    const empty = h('div', { class: 'mp-empty', hidden: true });
    const cell = h('div', { class: 'mp-cell' }, label, empty);
    const pane = { index, cell, label, empty, painter: null, target: null, race: null, loading: false, ready: false, last: null };
    for (const type of ['pointerenter', 'pointermove', 'pointerdown']) cell.addEventListener(type, () => setActive(pane));
    grid.append(cell);
    return pane;
  });
  modal.body.append(h('div', { class: 'mp-wrap' }, bar, swatches, grid));

  // ---- data -------------------------------------------------------------------------------------------------
  const units = () => item?.units || [];
  const unitOf = (race, mod) => units().find(u => u.race === race && u.module === mod);
  const MODULE_ORDER = ['body_armor', 'right_gauntlet_boot', 'outfit'];
  const modules = () => [...new Set(units().filter(hasLods).map(u => u.module))]
    .sort((a, b) => ((MODULE_ORDER.indexOf(a) + 1) || 99) - ((MODULE_ORDER.indexOf(b) + 1) || 99));
  const isLocked = () => !!item?.locked || ['aligned', 'completed'].includes(item?.stage);
  const mirrorOf = unitMirror;
  const shownPanes = () => panes.filter(p => p.ready && p.painter?.loaded);

  /** The painter target of a race's unit of module `mod` (default: the shown one), or the reason there is none (the placeholder's text). */
  function targetOf(race, mod = module) {
    const all = units().filter(u => u.race === race);
    if (!all.length) return { why: 'not in this set' };
    const unit = unitOf(race, mod);
    if (!unit) return { why: `no ${pretty(mod)}` };
    const url = unit.lods?.[unit.lod]?.url;
    if (!hasLods(unit) || !url) return { why: unit.status && unit.status !== 'reduced' ? pretty(unit.status) : 'no model yet' };
    return { target: { itemId: item.id, race: unit.race, module: unit.module, job: unit.job, lod: unit.lod, url, locked: isLocked(), mirror: mirrorOf(unit) } };
  }

  // ---- caches / preload (user 2026-12-11) ---------------------------------------------------------------------------
  function fetchInfo(t) {
    const key = targetKey(t);
    const promise = api.labelEdits({ id: t.itemId, race: t.race, module: t.module, lod: t.lod });
    infos.set(key, promise);
    promise.catch(() => { if (infos.get(key) === promise) infos.delete(key); });
    return promise;
  }

  /**
   * The painters' source of GET label_edits answers: the dialog's cache (read ahead by preload), never while a save of that very unit
   * is still running (a unit that comes back before its background save has finished waits for it: the save replaces the cached answer,
   * see paneSaved, so the model is built from what was saved). An answer of another conversion is read again.
   */
  async function infoFor(t) {
    const key = targetKey(t);
    for (;;) {
      const saving = saves.get(key);
      if (saving) { await saving; continue; }
      const cached = infos.get(key);
      if (!cached) return fetchInfo(t);
      const info = await cached.catch(() => null);
      if (saves.has(key) || infos.get(key) !== cached) continue;      // saved (or read again) meanwhile: the newer answer
      return info && info.job === t.job ? info : fetchInfo(t);
    }
  }

  /** The effective mesh of saved knife cuts (`ops`; knife.js decodeCutMesh), from the server's one implementation, kept per saved mesh. Shared: never modified. */
  function cutFor(t, info, ops = null) {
    const list = ops || (info?.edits && !info.edits.error && !info.stale ? (info.edits.cuts?.ops || []) : []);
    if (!list.length) return Promise.resolve(null);
    const key = `${targetKey(t)}/${info.edits?.cuts?.mesh_sha256 ?? JSON.stringify(list)}`;
    let promise = cutMeshes.get(key);
    if (!promise) {
      promise = api.cutMesh({ id: t.itemId, race: t.race, module: t.module, lod: t.lod, job: t.job, source_sha256: info.source_sha256, cuts: list })
        .then(data => decodeCutMesh(data, list));
      cutMeshes.set(key, promise);
      promise.catch(() => { if (cutMeshes.get(key) === promise) cutMeshes.delete(key); });
    }
    return promise;
  }

  /** A save of unit `t` is running (`done` = its promise of true / false): infoFor waits for it. */
  function trackSave(t, done) {
    const key = targetKey(t);
    const entry = Promise.resolve(done).then(ok => ok !== false, () => false).then(ok => {
      if (saves.get(key) === entry) saves.delete(key);
      return ok;
    });
    saves.set(key, entry);
    return entry;
  }

  /** A painter saved unit `saved` (its target + counts): the cached answer is out of date, read the saved edits again in the background. */
  function paneSaved(saved) {
    unsaved.delete(targetKey(saved));
    const unit = unitOf(saved.race, saved.module);
    if (unit && unit.job === saved.job) {
      unit.label_edits = { ...(unit.label_edits || {}), [saved.lod]: { faces: saved.faces, marks: saved.marks, cuts: saved.cuts || 0,
        ...(saved.yellow_edges ? { yellow_edges: saved.yellow_edges } : {}), updated_at: saved.updated_at } };
    }
    if (!closed) fetchInfo(saved).then(info => cutFor(saved, info)).catch(() => {});
  }

  /** A save failed (the painter told the user and kept the edits in this browser): the unit's next load reads the server again and restores them. */
  function paneSaveFailed(t) {
    unsaved.set(targetKey(t), t);
    infos.delete(targetKey(t));
  }

  /** What one target needs to be shown without a request: its label_edits answer, its GLB bytes and the mesh of its knife cuts. */
  async function preloadTarget(t) {
    const glb = String(t.url).startsWith('/files/') ? fetchGlb(t.url).catch(() => {}) : null;
    try {
      const info = await (infos.get(targetKey(t)) || fetchInfo(t));
      await cutFor(t, info);
    } catch { /* the pane's own load reports it */ }
    await glb;
  }

  /**
   * In the background, PRELOAD_PARALLEL at a time: every unit of the other (page, unit) pairs, in the order Space reaches them from the
   * shown one. Started when a page has been shown; what is cached already costs nothing, and a newer call replaces a running one.
   */
  async function preload() {
    const mine = ++preloadGen;
    const mods = modules();
    const n = PAGES.length * mods.length;
    const at = page * mods.length + Math.max(0, mods.indexOf(module));
    const todo = [];
    for (let k = 1; k < n; k++) {
      const to = (at + k) % n;
      for (let i = 0; i < CELLS; i++) {
        const { target } = targetOf(cellRace(Math.floor(to / mods.length), i), mods[to % mods.length]);
        if (target) todo.push(target);
      }
    }
    Object.assign(preloaded, { total: todo.length, done: 0, running: true });
    const worker = async () => {
      while (todo.length && mine === preloadGen && !closed) {
        await preloadTarget(todo.shift());
        if (mine === preloadGen) preloaded.done++;
      }
    };
    await Promise.all(Array.from({ length: PRELOAD_PARALLEL }, worker));
    if (mine === preloadGen) preloaded.running = false;
  }

  // ---- bar / labels / swatches ----------------------------------------------------------------------------------
  function drawBar() {
    approveButton.hidden = !item || isLocked();
    approveButton.disabled = approving;
    approveButton.textContent = approving ? 'Approving...' : 'Approve';
    pageButtons.forEach((b, i) => b.classList.toggle('on', i === page));
    const list = modules();
    unitBox.hidden = list.length <= 1;
    unitBox.replaceChildren(...list.map(name => h('button', { type: 'button', class: 'mp-unit' + (name === module ? ' on' : ''), text: pretty(name),
      title: `Show ${pretty(name)} in every pane`, onclick: () => setModule(name) })));
  }

  function drawLabel(pane) {
    const t = pane.target;
    pane.label.hidden = !t;
    if (!t) return;
    const p = pane.painter;
    const state = !p?.loaded ? '' : p.readOnly ? 'view only' : p.saving ? 'saving...' : p.dirty ? 'unsaved' : '';
    pane.label.replaceChildren(...[h('b', { text: pretty(t.race) }), ` ${lodLabel(t.lod)}`,
      state ? h('span', { class: 'mp-state' + (state === 'unsaved' ? ' dirty' : ''), text: state }) : null].filter(Boolean));
    pane.label.title = [`${pretty(t.race)} ${pretty(t.module)} ${lodLabel(t.lod)}`, ...(p?.notes() || [])].join('\n');
    pane.label.classList.toggle('warn', !!p?.notes().length);
  }

  function drawSwatches() {
    const { names, colors, remove } = unionRoles(shownPanes().map(p => p.painter.roles()));
    swatches.replaceChildren(...names.map(name => h('button', { type: 'button',
      class: 'mp-dot' + (name === role ? ' on' : '') + (name === remove ? ' mp-dot-remove' : ''), style: { background: colors[name] },
      title: name === remove ? 'remove: faces painted with it are deleted from the mesh when the set is built' : name,
      'aria-label': name, onclick: () => setRole(name) })));
  }

  /** One active role for every pane (a pane whose model cannot be painted with it keeps its own). */
  function setRole(name, from = null) {
    role = name;
    for (const pane of shownPanes()) if (pane !== from) pane.painter.setActiveRole(name);
    drawSwatches();
  }

  function setActive(pane) {
    if (active === pane || closed) return;
    active = pane;
    for (const p of panes) {
      p.painter?.setKeysActive(p === pane);
      p.cell.classList.toggle('active', p === pane);
    }
  }

  // ---- views ------------------------------------------------------------------------------------------------
  const viewOf = pane => { const s = pane.painter.navigation.state; return { yaw: s.yaw, pitch: s.pitch, dist: s.dist }; };
  const record = pane => { pane.last = viewOf(pane); pane.lastTarget = pane.painter.navigation.state.target.toArray(); };
  // Middle-drag pan (user 2026-12-11) is synced too: shared.pan = the pivot's offset from the region's centre in units of each pane's own
  // region distance (pane.scale, set by applyRegion), so every pane slides the same share of its view. A view change (jump) resets it.

  /** Put a pane's pivot on `region` of its own model, framed, from the region's direction. False when the model has no such region. */
  function applyRegion(pane, region) {
    const painter = pane.painter;
    const regions = painter.info?.regions || null;
    const spec = regionSpec(region);
    const entry = region === WHOLE.region ? painter.bounds() : regions?.keys?.[region];     // whole: what is drawn (a mirrored unit too)
    if (!spec || !entry || !Array.isArray(entry.center) || !(entry.radius > 0)) return false;
    const nav = painter.navigation;
    const view = viewOfAngles(spec.az, spec.el, regions?.right || undefined);
    // the region's real extent as seen from this direction, fitted into the pane's width AND height with 15 % to spare (user 2026-12-11:
    // "fairly zoomed in but enough to show the entire area"); an answer without a box (an older server) falls back to the ball
    const canvas = painter.canvas;
    const boxed = Array.isArray(entry.box) ? fitBoxDistance(entry.box, entry.center, view, { fov: PAINTER_FOV, margin: FIT_MARGIN,
      aspect: (canvas.clientWidth || 1) / (canvas.clientHeight || 1) }) : 0;
    nav.setView({ target: entry.center, dist: boxed > 0 ? boxed : nav.fitDistance(entry.radius), ...view, ortho: false, autoOrtho: false }, { notify: false });
    pane.scale = nav.state.dist;
    record(pane);
    return true;
  }

  /** A pane that has just loaded takes the view the others have: the shared region (else the whole model) and the turns / zoom since. */
  function applyShared(pane) {
    if (!applyRegion(pane, shared.region)) applyRegion(pane, WHOLE.region);
    const nav = pane.painter.navigation;
    const t = nav.state.target, k = pane.scale || nav.state.dist, off = shared.pan || [0, 0, 0];
    nav.setView({ ...applyViewDelta(viewOf(pane), shared.delta), target: [t.x + off[0] * k, t.y + off[1] * k, t.z + off[2] * k],
      ortho: shared.ortho, autoOrtho: shared.autoOrtho }, { notify: false });
    record(pane);
  }

  /** A region key: every pane at once (a pane without the region keeps its view). */
  function jump(region) {
    shared = { region, delta: { ...NO_DELTA }, pan: [0, 0, 0], ortho: false, autoOrtho: false };
    for (const pane of shownPanes()) applyRegion(pane, region);
    const missing = shownPanes().filter(p => region !== WHOLE.region && !p.painter.info?.regions?.keys?.[region]).map(p => pretty(p.race));
    drawView(region);
    note.textContent = missing.length ? `(not on ${missing.join(', ')})` : '';
  }

  /** A pane's camera changed (drag, wheel, numpad): the same change for every other pane, about its own pivot. */
  function viewChanged(pane) {
    if (syncing || pane.loading || !pane.ready || !pane.last) return;
    const nav = pane.painter.navigation;
    const delta = viewDelta(pane.last, viewOf(pane));
    const now = nav.state.target, before = pane.lastTarget || now.toArray(), k = pane.scale || pane.last.dist || 1;
    const move = [(now.x - before[0]) / k, (now.y - before[1]) / k, (now.z - before[2]) / k];     // a pan, in region units
    const panned = move.some(v => Math.abs(v) > 1e-9);
    record(pane);
    shared.delta = addDelta(shared.delta, delta);
    if (panned) shared.pan = (shared.pan || [0, 0, 0]).map((v, i) => v + move[i]);
    shared.ortho = !!nav.state.ortho;
    shared.autoOrtho = !!nav.state.autoOrtho;
    syncing = true;
    try {
      for (const other of shownPanes()) {
        if (other === pane) continue;
        const ot = other.painter.navigation.state.target, ok = other.scale || other.painter.navigation.state.dist;
        other.painter.navigation.setView({ ...applyViewDelta(viewOf(other), delta),
          ...(panned ? { target: [ot.x + move[0] * ok, ot.y + move[1] * ok, ot.z + move[2] * ok] } : {}),
          ortho: shared.ortho, autoOrtho: shared.autoOrtho }, { notify: false });
        record(other);
      }
    } finally {
      syncing = false;
    }
  }

  // ---- pages / units ----------------------------------------------------------------------------------------
  /**
   * Show the (page, unit) pair: every pane loads its new target AT ONCE. The unsaved paint of the panes that change is saved behind
   * the switch (the painters' `backgroundSave`; trackSave), never waited for here.
   */
  function showPage() {
    const mine = ++gen;
    timing = { gen: mine, t0: performance.now(), page, module };
    drawBar();
    panes.forEach(pane => fill(pane, cellRace(page, pane.index), mine));
    drawSwatches();
    settled(mine);                                         // (a page of placeholders only)
  }

  /** Every pane of switch `mine` is shown (or failed): the time it took (the browser check reads it), then the read-ahead of the other pages. */
  function settled(mine) {
    if (mine !== gen || closed || !timing || timing.gen !== mine || panes.some(p => p.loading)) return;
    const done = timing;
    timing = null;
    const entry = { page: done.page, module: done.module, ms: performance.now() - done.t0, paintMs: null, panes: shownPanes().length };
    lastSwitch = entry;
    requestAnimationFrame(() => { entry.paintMs = performance.now() - done.t0; });
    preload();
  }

  function fill(pane, race, mine) {
    const { target, why } = targetOf(race);
    pane.race = race;
    pane.target = target || null;
    pane.last = null;
    pane.ready = false;
    pane.loading = !!target;
    pane.empty.hidden = !!target;
    pane.empty.replaceChildren(h('b', { text: pretty(race) }), h('span', { text: why || '' }));
    if (!target) {
      if (pane.painter) {
        if (pane.painter.target) trackSave(pane.painter.target, pane.painter.flush());   // it keeps its model: unsaved paint is saved now
        pane.painter.hide();
      }
      drawLabel(pane);
      return;
    }
    pane.painter ||= createPainter(pane.cell, { headless: true, fixedPivot: true, keysActive: active === pane,
      backgroundSave: true, info: infoFor, cut: cutFor, onSaved: paneSaved, onSaveFailed: paneSaveFailed,
      onView: () => viewChanged(pane), onActiveRole: name => setRole(name, pane), onDraw: () => drawLabel(pane),
      onSelect: () => { for (const p of panes) if (p !== pane) p.painter?.clearSelection(); } });   // one selection on the screen (user 2026-12-11)
    pane.painter.show();
    drawLabel(pane);
    const before = pane.painter.target;                    // the unit this painter shows now: load() starts the save of its unsaved paint
    const loading = pane.painter.load(target);
    if (before) trackSave(before, pane.painter.outgoing);
    loading.catch(error => console.error(error)).then(() => {
      if (mine !== gen || closed) return;
      pane.loading = false;
      if (pane.painter.loaded) {                           // (not loaded: the painter's own message says why)
        pane.ready = true;
        unsaved.delete(targetKey(target));                 // shown again: a failed save's edits are back in the painter (unsaved), or its note says why not
        if (!pane.painter.setActiveRole(role) && !shownPanes().some(p => p !== pane)) role = pane.painter.roles().active;
        applyShared(pane);
        drawLabel(pane);
        drawSwatches();
      }
      settled(mine);
    });
  }

  /** Take a freshly read item (the start, and after a refused approval): the caches of the old one go, the shown page is drawn from it. */
  function adopt(fresh) {
    item = fresh;
    noteUnits(item.units);                                 // a colour LOD rebuilt in place: its cached GLB bytes are dropped (else saves fail 'glb')
    infos.clear();
    seenCard = JSON.stringify(findCard('3d', card.id));
    const mods = modules();
    if (!mods.includes(module)) module = mods[0] ?? null;
    note.textContent = module ? '' : 'No converted model in this set yet';
    showPage();
  }

  function reload() {
    const mine = (async () => {
      try {
        const fresh = await api.item(card.id);
        if (!closed) adopt(fresh);
      } catch (error) {
        if (!closed) toast(`Reload failed: ${error.message}`);
      } finally {
        if (reloading === mine) reloading = null;
      }
    })();
    reloading = mine;
    return mine;
  }

  // ---- approve (user 2026-12-11: a small button, no confirmation) -------------------------------------------------
  /**
   * Approve the set in 3D exactly as the 3D dialog's confirmed Approve does (model3d.js approveArgs / noteApproved): every live unit of
   * the set (all races and modules, not only the shown page) at its selected LOD, conversion and Mirror choice. Every pane is saved
   * first; a failed save stops it. Success closes the dialog; a refusal is a toast, the dialog stays open and the item is read again.
   */
  async function approve() {
    approveButton.blur();                                  // the keys stay the painters'
    if (approving || closed || !item || isLocked()) return;
    const early = approveBlockOf(item);
    if (early) { toast(early); return; }
    approving = true;
    drawBar();
    try {
      if (reloading) await reloading;                      // (a reload after a refusal: its item is the one to approve)
      // unsaved paint first, the saves still running behind a page switch included; a failed save stops the approval (the painter's
      // toast says why and the edits stay in this browser)
      const saved = await Promise.all([...panes.map(p => (p.painter ? p.painter.flush() : true)), ...saves.values()]);
      if (closed) return;
      if (saved.some(ok => ok === false)) return;
      if (unsaved.size) {
        toast(`Not approved: the paint of ${[...unsaved.values()].map(t => `${pretty(t.race)} ${pretty(t.module)}`).join(', ')} was not saved. `
          + 'It is kept in this browser: show that page (it comes back there) and save it first.', { ms: 12000 });
        return;
      }
      // the set changed since the item was read (its card is another one now): read it again, so the rev is current; when what would
      // be approved is no longer what the panes show, nothing is sent
      if (JSON.stringify(findCard('3d', card.id)) !== seenCard) {
        const before = JSON.stringify([shownUnitsOf(item), isLocked()]);
        const fresh = await api.item(card.id);
        if (closed) return;
        const same = JSON.stringify([shownUnitsOf(fresh), !!fresh.locked || ['aligned', 'completed'].includes(fresh.stage)]) === before;
        adopt(fresh);
        if (!same) { toast('Not approved: the set changed elsewhere. It was read again: check it and approve again.'); return; }
      }
      const block = isLocked() ? 'The set is approved already' : approveBlockOf(item);
      if (block) { toast(block); return; }
      const result = await api.action(item.id, 'approve', { rev: item.rev, args: approveArgs(shownUnitsOf(item)), quiet: true });
      noteApproved(item.id, result);                       // the 3D dialog's toast with Undo; the 3D card changes at once
      if (!closed) modal.close();
      refresh().catch(() => {});
    } catch (error) {
      toast(!error.conflict ? `Approve failed: ${error.message}`
        : error.stale ? 'Not approved: the set changed elsewhere. It is read again: check it and approve again.' : `Not approved: ${error.message}`);
      if (error.conflict) refresh().catch(() => {});
      if (!closed) reload();                               // behind the toast: the dialog stays open
    } finally {
      approving = false;
      if (!closed) drawBar();
    }
  }

  function setPage(next) {
    const to = Math.max(0, Math.min(PAGES.length - 1, next));
    if (to === page || !item) return;
    page = to;
    showPage();
  }

  function setModule(name) {
    if (name === module || !item) return;
    module = name;
    showPage();
  }

  /** Space / PageDown (+1), Shift+Space / PageUp (-1), user 2026-12-11: one cycle over every (page, unit) pair, the units of a page
   *  first (armour: body armour p1, gauntlet/boot p1, body armour p2, gauntlet/boot p2), wrapping round at both ends. */
  function step(dir) {
    const mods = modules();
    if (!item || !mods.length) return;
    const n = PAGES.length * mods.length;
    const at = page * mods.length + Math.max(0, mods.indexOf(module));
    const to = (((at + dir) % n) + n) % n;
    const nextPage = Math.floor(to / mods.length), nextModule = mods[to % mods.length];
    if (nextPage === page && nextModule === module) return;
    page = nextPage;
    module = nextModule;
    showPage();
  }

  // ---- keys -------------------------------------------------------------------------------------------------
  // Registered on window (capture) BEFORE any painter exists, so it runs before the painters' own listeners: the region digits,
  // Home and the page keys never reach a painter (stopImmediatePropagation). Everything else goes on to the painter under the mouse.
  // A Shift TAP (pressed and released with no other key, click, drag or wheel in between; user 2026-12-11) jumps every pane to the next
  // region in digit order 1 .. 9, 0, wrapping round (from the whole model: 1). Shift+click / Shift+drag / Shift+Space stay what they were.
  const REGION_CYCLE = ['Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8', 'Digit9', 'Digit0'].map(k => REGION_KEYS[k].region);
  // A Ctrl TAP (user 2026-12-11) is a tour: the next page / unit like Space, and from the last one round to the first page AND the next
  // region. Not while the Knife is on in any pane (Ctrl snaps knife points to edges there). Ctrl+Z / Ctrl+S / Ctrl+drag are no tap.
  let shiftTap = false, ctrlTap = false, altTap = false;
  const knifeOn = () => panes.some(p => p.painter?.knife?.on);
  function tour() {
    const mods = modules();
    if (!item || !mods.length) return;
    const last = page === PAGES.length - 1 && Math.max(0, mods.indexOf(module)) === mods.length - 1;
    if (last) nextRegion();
    step(1);
  }
  /** An Alt TAP (user 2026-12-11): the Ctrl tour backwards (the previous page / unit; from the first one round to the last with the previous region). */
  function tourBack() {
    const mods = modules();
    if (!item || !mods.length) return;
    const first = page === 0 && Math.max(0, mods.indexOf(module)) === 0;
    if (first) prevRegion();
    step(-1);
  }
  function prevRegion() {
    const at = REGION_CYCLE.indexOf(shared.region);
    jump(REGION_CYCLE[at <= 0 ? REGION_CYCLE.length - 1 : at - 1]);   // at = -1 (whole model) -> the last
  }
  function nextRegion() {
    const at = REGION_CYCLE.indexOf(shared.region);
    jump(REGION_CYCLE[(at + 1) % REGION_CYCLE.length]);           // at = -1 (whole model) -> the first
  }
  function onKeyUp(event) {
    const key = event.key;
    if (key !== 'Shift' && key !== 'Control' && key !== 'Alt') return;
    if (key === 'Alt' && !closed) event.preventDefault();               // a lone Alt must not move the focus to the browser's menu
    const tap = key === 'Control' ? ctrlTap : key === 'Alt' ? altTap : shiftTap;
    if (key === 'Control') ctrlTap = false; else if (key === 'Alt') altTap = false; else shiftTap = false;
    if (!tap || closed || document.querySelector('.confirm-overlay, .q-confirm')) return;
    if (key === 'Shift') nextRegion();
    else if (!knifeOn()) (key === 'Control' ? tour : tourBack)();
  }
  const noTap = () => { shiftTap = false; ctrlTap = false; altTap = false; };

  function onKey(event) {
    shiftTap = event.key === 'Shift' ? (event.repeat ? shiftTap : true) : false;
    ctrlTap = event.key === 'Control' ? (event.repeat ? ctrlTap : true) : false;
    altTap = event.key === 'Alt' ? (event.repeat ? altTap : true) : false;
    if (event.key === 'Alt' && !closed) event.preventDefault();
    if (closed || document.querySelector('.confirm-overlay, .q-confirm')) return;
    const t = event.target;
    if (t instanceof Element && (t.closest('select, textarea') || t.matches('input'))) return;
    const plain = !event.ctrlKey && !event.metaKey && !event.altKey;
    const swallow = () => { event.preventDefault(); event.stopImmediatePropagation(); };
    const spec = plain && !event.shiftKey ? REGION_KEYS[event.code === 'Home' ? 'Home' : event.code] : null;   // Digit0..9 (never the numpad), Home
    if (spec) { swallow(); if (!event.repeat) jump(spec.region); return; }
    if (plain && (event.key === 'PageDown' || event.key === 'PageUp' || event.code === 'Space')) {
      swallow();
      if (document.activeElement instanceof HTMLButtonElement) document.activeElement.blur();   // Space must not also click a focused button
      if (!event.repeat) step(event.key === 'PageUp' || (event.code === 'Space' && event.shiftKey) ? -1 : 1);
      return;
    }
    if (event.code === 'NumpadDecimal' || event.key === 'Tab') { swallow(); return; }      // frame selected would move the pivot; Tab would move the focus
    if (event.key === 'Backspace' && !active?.painter?.loaded) event.preventDefault();      // never "back"
  }
  window.addEventListener('keydown', onKey, true);
  window.addEventListener('keyup', onKeyUp, true);
  window.addEventListener('pointerdown', noTap, true);
  window.addEventListener('wheel', noTap, true);
  window.addEventListener('blur', noTap);

  modal.setTeardown(() => {
    closed = true;
    gen++;
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('keyup', onKeyUp, true);
    window.removeEventListener('pointerdown', noTap, true);
    window.removeEventListener('wheel', noTap, true);
    window.removeEventListener('blur', noTap);
    overlay.classList.remove('multipaint');
    preloadGen++;                                          // a running read-ahead stops after its current file
    delete overlay.multiPaint;
    for (const pane of panes) pane.painter?.dispose();     // saves unsaved label edits first
  });
  /** For the browser check: `document.getElementById('modal').multiPaint` (switch times, the read-ahead, the keys' own entry points). */
  overlay.multiPaint = {
    get lastSwitch() { return lastSwitch; },
    get switching() { return !!timing; },
    get preload() { return { ...preloaded }; },
    get page() { return page; },
    get module() { return module; },
    get saving() { return saves.size; },
    get panes() { return panes.map(p => ({ race: p.race, ready: p.ready, loading: p.loading, target: p.target ? targetKey(p.target) : null })); },
    step: dir => step(dir),
  };

  // ---- start ------------------------------------------------------------------------------------------------
  note.textContent = 'Loading...';
  try {
    item = await api.item(card.id);
  } catch (error) {
    if (!closed) note.textContent = `Details not available: ${error.message}`;
    return;
  }
  if (closed) return;
  setActive(panes[0]);
  adopt(item);
}
