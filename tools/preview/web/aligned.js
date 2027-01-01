// Aligned and Completed modals (ported from experiments/shell_slots_20261122/out/layers/mix.html, on the shared viewer.js).
//
// Composition of the shown race: the bare head, then either the outfit layer, or the torso plus both lower arms and both lower legs
// (a gnome has no legs); a slot with no usable layer falls back to the race's bare layer. Every layer has the morph target `fill`
// (the Amount): the sliders drive it live and are saved on release (POST /api/v2/amount, one write at a time, each with the set's rev).
// Armour sets can try other sets' gloves and boots (both sides of a slot are taken from the donor, with the donor's own saved Amount).
// Hold Space = every layer at Amount 0. Completed (`readOnly`) shows the same viewer with the approved Amount as text.
//
// Outfit shoes (user 2026-11-28): an outfit built with the shoe joins is shown as the outfit ABOVE a join (knee or ankle) plus the shoes
// BELOW it, per race: this set's own pair (the right shoe and its mirror), Barefoot (the race's bare layers) or the shoes of another
// outfit set of the same race at the same join. The default is the builder's automatic pick (`item.shoes[race].auto`, its reason is the
// tooltip); a change is saved at once (POST /api/v2/shoes) and Approve sends the choice of every race. The shoes have their own Amount
// (group `shoes`), also when they come from another set. A build from before the shoe joins shows the single outfit layer as before.
//
// Fit glove hands (user 2026-12-01): an armour set's gauntlet build may carry the variant glove pair `lower_arm_handfit.r/.l` (the glove's hand
// bent at the wrist onto the game body's hand). A per-race checkbox (saved at once: POST /api/v2/hand_fit, Approve sends it as `hand_fit`) makes
// THIS set's own gloves come from the variant pair, under the same keys `lower_arm.r/.l`; another set's gloves are never changed. Default ON
// (user 2026-12-02): a race with no saved choice uses the pair whenever its build has it (`item.hand_fit[race].on` is the effective value).
//
// Fit boot feet (user 2026-12-01): the same for the boots on a race with legs (the gnome has none: no control). The gauntlet build may carry the
// variant boot pair `lower_leg_footfit.r/.l` (the boot's foot moved, turned and lengthened about the ankle onto the game foot); a per-race
// checkbox (POST /api/v2/foot_fit, Approve sends `foot_fit`) makes this set's own boots come from it, under the keys `lower_leg.r/.l`. Default on too.
//
// Outfit hands (user 2026-12-03, DESIGN_PHASE3.md M): an outfit built with the hand joins (`item.hands[race]`, build metrics.hands.active) ends
// its outfit layers at the game body's elbow rings; per race a Hands box picks the arm ends shown with them: **Game hands** (default on) = the
// race's bare hand.r/.l with this set's generated forearms forearm_gen.r/.l (Join: Wrist) or the bare lower_arm.r/.l (Join: Elbow); off = this
// set's own fitted arm ends forearm_gen.r/.l + hand_gen.r/.l. Join Auto = the builder's pick (`item.hands[race].auto`, its reason is the tooltip).
// Saved at once (POST /api/v2/hands), Approve sends the shown choice of every race (`hands`); the own arm ends move with the outfit's Amount.
// A build from before the hand joins (and a mirrored unit) shows its outfit layer with its own hands, as before.
// Align arms by hand (user 2026-12-10; `item.hand_align[race]`, only an unmirrored outfit unit of a race with arms): a per-race checkbox in the
// Hands box, default off. Ticked (saved at once: POST /api/v2/hand_align) the server queues the unit's HAND-ALIGNED VARIANT layer build (the arm
// fitted by the generated bare hand, kept beside the normal build) when it is missing, the box says "Building hand-aligned arms..." and the
// normal build stays shown; once it is published `item.builds` IS that build (every layer of the unit), so everything below reads it without
// knowing. Unticked the normal build is shown again at once. Approve sends the shown value of every race (`hand_align`).
// Mirror in Aligned (user 2026-12-10; `item.aligned_mirror[race]`, an outfit unit): a per-race **Mirror** box, None (default) / Left / Right plus a
// centre snap slider (% of the height). Unlike the 3D tab's Mirror (a build input: Back to 3D and a full layer build) this one mirrors the
// LAYERS that are already built, in seconds (tools/layers/layer_mirror.py, the app's own mirror lane, not the layer queue). Saved at once (POST
// /api/v2/aligned_mirror); the box says "Mirroring..." and the unmirrored build stays shown until the mirror build is published, then
// `item.builds` IS the mirror build (every layer of the unit: both halves from the chosen side, both arm ends from that side's arm), so
// everything below reads it without knowing. None shows the unmirrored build again at once. A unit mirrored in 3D shows "Mirrored in 3D"
// (read-only: Back to 3D changes that one). Approve sends the shown choice of every race (`mirror`).
// Arm ends from (user 2026-12-10): a build since then also has each arm end's reflection for the other side (forearm_gen_fromr.l, hand_gen_fromr.l,
// forearm_gen_froml.r, hand_gen_froml.r; `item.hands[race].from_sides`), and the Hands box gains **Arm ends from** Own (default) / Right / Left:
// both of the outfit's own arm ends from that arm. Shown only while own arm ends are in use (Game hands at the wrist, or Game hands off); saved
// with the hands choice as `from` (no key = Own).
//
// Stitch and Decimate of the limb pieces (user 2026-12-11, DESIGN_PHASE3.md X; `item.stitch[race]`, `item.decimate[race]`): per race, for an
// armour set's gloves / boots and an outfit's shoes only. **Stitch** (beside the Shoes Join menu of an outfit, in the box "Gloves and boots:
// stitch and decimate" of an armour set): Current / Transition strip / Socket & plug / Garment only; saved at once (POST /api/v2/stitch). The
// pieces of all three methods are in the unit's STITCH PACK, a layer build the server makes by itself for every unit with limb pieces, so
// the menu switches at once; while the pack is not published the menu marks the methods "(building...)", the hint says so and the current
// pieces stay shown. With a method chosen `item.builds` has that method's limb slots (`builds[unit].limbs` says so). A garment-only piece
// (`limbs.bare_under`) is drawn over the build's own under-limb slot (`limbs.under`) or, without one, the race's bare limb. **Decimate**: a
// ratio slider (1 = off), Distance from joint (mm, the last step = all) and Skin only; moving them only PREVIEWS, live, with the same code the
// bake runs (decimate.js + glb_lite.js on the pieces' GLBs, the ring from the race's bare layer; debounced; shown from Blob urls). **Bake**
// (POST /api/v2/decimate) saves the settings and makes the server bake them; until the bake is published and while the sliders differ from
// the baked settings ("not baked") Approve is off. Approve sends `stitch`, `decimate` and `limbs` (the limb builds shown) for every race.
//
// Automatic Amount (user 2026-12-02, DESIGN_PHASE3.md K): an Amount that was never saved shows the server's automatic value
// (`item.auto_amount[race][group].value`, from the builds' inside curves) marked "auto"; a saved one shows an "auto" button that deletes it again
// (POST /api/v2/amount with value null). A build without the curve shows DEFAULT_AMOUNT and "rebuild for auto". The race selector lists the races
// worst fit first (`item.fit_scores`: the share of garment inside the body at Amount 0) and, in the Worst fit first order, opens on the worst race.
//
// Shoulders (user 2026-12-03, DESIGN_PHASE3.md L): a race whose shown outfit / torso layer has the second morph target `fill_shoulders` (the
// gnome: tools/layers SHOULDER_SPLIT_RACES; `item.amount_groups[race]` lists 'shoulders') gets a "Shoulders" slider under the Amount / Body one,
// with its own auto value, reset, save and approval like every Amount group. The viewer drives `fill` with the Amount and `fill_shoulders` with
// it (viewer.setLayerMorph's second weight); Hold Space puts both at 0.
//
// Gloves / Boots Amounts and the radial morph sliders (user 2026-12-05, DESIGN_PHASE3.md S; amount_groups.js): an armour race has a Gloves
// and a Boots Amount (one "Gloves & boots" slider before; a value saved then counts for both until one is moved), and, while its shown
// gloves / boots have the morph target, a "Slim gloves" slider (`glove_size`: slimmer across the arm, never shorter; 0 = as built, no auto
// value) and a "Boot tops" slider (`boot_top`: the shaft above the knee flared out of the thigh; also an outfit's own knee-join shoes; auto
// value from its own curve). Both are Amount groups (`glove_size`, `boot_tops`): saved, reset and approved like every other; the viewer
// drives the targets through the layers' `morphs` weights, also on another set's gloves / boots picked in the dropdowns.
// Knee size (user 2026-12-05, DESIGN_PHASE3.md T): a plate set with knee cops has a "Knee size" slider under Body (`knee_size`: the torso's
// `knee_cop` target, each cop scaled about its knee so it overlaps the boot top; 0 = as built, no auto value), saved / reset / approved alike.
//
// Approve (phase 3 review fixes): it is only possible when every unit of every race has a build AND the composition on screen holds
// every required layer (the bare head and the set's own slots) with no load failure; it sends exactly what the reviewer saw (the build
// id of every unit, the bare build id of every race, the amounts) and a 409 (changed / stale / rev) reloads, lists what changed and
// stays on the set. Sliders belong to the race and set they were drawn for (disabled synchronously when the race changes).
// The item is polled while ANY build or rebuild task of the set is queued / running / stalled.
// Back to 3D (user 2026-12-04): clears the 3D approval; since 2026-12-10 it closes this dialog at once and a toast button "Open in 3D" opens the 3D modal on the race shown here, in Paint mode (host.openIn handoff);
// approving there again rebuilds only what changed (a repainted unit shows as stale with its reason until its rebuild is published).
// Approve (phase 3 re-check R1): the click captures the composition generation (bumped on every compose / item replacement / race change)
// and the exact displayed ids; after the pending Amount saves it ABORTS (no POST, "the view changed - check it and approve again", a fresh
// gesture needed) when the generation or an id changed or the composition is not fully loaded.
//
// Speed (user 2026-12-02: switching races must be fast; opening a set may take longer): the layer list of every race (GET /api/v2/layers)
// is fetched in parallel right after the first composition and kept per race; then the GLBs of every race's own and bare layers are fetched
// in the background (nearest races in the selector first, three at a time; viewer.js keeps the bytes). A race switch with a kept list
// composes at once. A list is marked out of date when the item's builds of that race (build id / status / bare build / bare urls) change,
// and after a Rebuild and an Amount / Shoes / Fit save; an out-of-date list is still drawn at once and read again behind it (the race is
// drawn again when it changed). Layer urls carry the build id, so a rebuilt piece is always a new file.
//
// Keyboard (same rules as the other modals): the shortcuts only fire when no control has focus; after a slider / select / checkbox
// changed, focus goes back to the dialog so Space and the arrows keep working. Backspace (Paint's Assign key, the mouse's side button C)
// goes to the next race, like the race picker's > (user 2026-12-11).
import { cardSettled } from './actions.js';
import { api } from './api.js';
import { createViewer, fetchGlb, hasGlb } from './viewer.js';
import { parseGlb, writeGlb } from './glb_lite.js';
import { MIN_RATIO, bareSlotFor, decimateGlb, ringFromBareCap } from './decimate.js';
import { focusDialog, mutationKey } from './modal.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { badge, button, h, pretty, storage } from './util.js';
import { DEFAULT_AMOUNT, LIMB_MORPH_GROUP, MORPH_GROUPS, NO_AUTO, SHOE_MORPH_GROUPS, TITLES, approvedBefore, approvedOf, groupMax, groupMin, groupRows, limbGroup, morphWeight, savedOf } from './amount_groups.js';
import { CURRENT, ORIGINAL, createVersionList, entryName, entryText, fetchVersions, listKeys, neonFinal, versionItem } from './versions.js';

export { DEFAULT_AMOUNT, groupOfSlot } from './amount_groups.js';

/** Last selected race (modal always opens on the top race of the list and resets camera since 2026-12-12). */
export const carry = { race: storage.get('aligned.race'), view: null };

export const LIMBS = [
  { id: 'gloves', label: 'Gloves', limb: 'lower_arm' },
  { id: 'boots', label: 'Boots', limb: 'lower_leg' },
];
/** Stitch methods of the limb pieces (user 2026-12-11): the server's ids and the menu's words. */
export const STITCH_LABELS = { weld: 'Current', strip: 'Transition strip', socket: 'Socket & plug', garment: 'Garment only' };
/** The unit of a set kind that holds its limb pieces, and their slots (builds.LIMB_SLOTS). */
const LIMB_MODULE = { armour: 'right_gauntlet_boot', outfit: 'outfit' };
const LIMB_SLOT_NAMES = {
  armour: ['lower_arm.r', 'lower_arm.l', 'lower_arm_handfit.r', 'lower_arm_handfit.l', 'lower_leg.r', 'lower_leg.l', 'lower_leg_footfit.r', 'lower_leg_footfit.l'],
  outfit: ['lower_leg.r', 'lower_leg.l', 'foot.r', 'foot.l'],
};
const DISTANCE_MAX = 300, DISTANCE_STEP = 10;        // mm; the slider's last step (DISTANCE_MAX + DISTANCE_STEP) = the whole piece
/** A Decimate choice in words. */
export const decimateText = c => (!c || !(c.ratio < 1) ? 'off'
  : `ratio ${(+c.ratio).toFixed(2)}, ${c.distance_mm == null ? 'the whole piece' : `within ${c.distance_mm} mm of the joint`}${c.skin_only ? ', skin only' : ''}`);
const usable = build => !!build && ['published', 'stale'].includes(build.status) && !!build.slots;
const keyOf = (race, module) => `${race}/${module}`;
const TASK_ACTIVE = ['queued', 'running', 'stalled'];
/** A build (or bare build) with a task that is still going: the status alone says "published" while a rebuild runs. */
const taskActive = build => TASK_ACTIVE.includes(build?.task?.state);
const buildBusy = build => ['queued', 'building'].includes(build?.status) || taskActive(build);
/** Where a layer task is in the queue (`build.queue` / `bare build.queue`, catalog.attach_queue; user 2026-12-04): running now, or queued with its
 *  place in the order the orchestrator starts them in (a layers task also waits for the bare layers of its race when those are queued). */
const queueText = q => (!q ? null : q.state === 'running' ? 'running now'
  : `queued, position ${q.position} of ${q.of}${q.after_bare ? ', after the bare layers of its race' : ''}`);
/** The set line of the notes: `item.rebuild` {total, current, waiting, running, position} while stale builds are being rebuilt. */
const rebuildText = r => (!r ? null : `Rebuilding stale layers: ${r.current} of ${r.total} builds current`
  + `${r.running ? `, ${r.running} running` : ''}${r.waiting ? `, ${r.waiting} queued${r.position ? ` (first at position ${r.position})` : ''}` : ''}.`);
/** `/files/tools/preview/cache/layers/<race>/<bare build id>/<slot>.glb` -> the build id (the item does not carry it separately). */
const idFromUrl = url => /\/layers\/[^/]+\/([^/?#]+)\/[^/?#]+(?:[?#].*)?$/.exec(String(url || ''))?.[1] ?? null;

/** The glove variant slots of the Fit glove hands choice: the plain slot each replaces (tools/layers: lower_arm_handfit.r/.l). */
export const HAND_FIT_SLOTS = { 'lower_arm.r': 'lower_arm_handfit.r', 'lower_arm.l': 'lower_arm_handfit.l' };
/** ... and the boot variant slots of the Fit boot feet choice (tools/layers: lower_leg_footfit.r/.l). */
export const FOOT_FIT_SLOTS = { 'lower_leg.r': 'lower_leg_footfit.r', 'lower_leg.l': 'lower_leg_footfit.l' };
/** The per-race fit checkboxes of an armour set, by their key in the item (`item.<key>`, args.<key>): the api call and the wording; `gear` is also the
 * key of the Gloves / Boots dropdown the choice depends on. */
const FITS = {
  hand_fit: { call: 'handFit', control: 'Fit glove hands', title: 'Glove hands', short: 'Glove hand fit', pieces: 'hand-fitted gloves', pair: 'hand-fitted pair', gear: 'gloves', slots: 'lower_arm_handfit.r/.l', own: 'The glove hands' },
  foot_fit: { call: 'footFit', control: 'Fit boot feet', title: 'Boot feet', short: 'Boot foot fit', pieces: 'foot-fitted boots', pair: 'foot-fitted pair', gear: 'boots', slots: 'lower_leg_footfit.r/.l', own: 'The boot feet' },
};
/** Where an outfit's shoes join it: the outfit layer above the join and the limb slot of the shoes below it (tools/layers/layers.py). */
export const SHOE_JOINS = {
  ankle: { label: 'Ankle', above: 'outfit_above_ankle', low: 'foot' },
  knee: { label: 'Knee', above: 'outfit_above_knee', low: 'lower_leg' },
};
/** Where an outfit's arm ends join it (tools/layers ARM_END_SLOTS): the label of each join of the Hands box. */
export const HAND_JOINS = { wrist: 'Wrist', elbow: 'Elbow' };
/** "Arm ends from" (user 2026-12-10): the label of each source, and from -> {side worn on: [forearm slot, hand slot]} (catalog.py ARM_END_FROM). */
export const HAND_FROM = { own: 'Own', right: 'Right', left: 'Left' };
export const ARM_END_FROM = { right: { l: ['forearm_gen_fromr.l', 'hand_gen_fromr.l'] }, left: { r: ['forearm_gen_froml.r', 'hand_gen_froml.r'] } };
/** "Wrist · game hands" / "Elbow · own hands" (+ " · arm ends from the right" when that is chosen and own arm ends are shown). */
export const handsText = choice => (!choice ? '' : `${HAND_JOINS[choice.join] ?? choice.join} · ${choice.game ? 'game hands' : 'own hands'}${
  choice.from && !(choice.game && choice.join === 'elbow') ? ` · arm ends from the ${choice.from}` : ''}`);
/**
 * The arm-end layers shown with an outfit layer that ends at the elbows: [[slot, 'own' | 'bare'], ...] for choice {join, game[, from]}, the unit
 * build's slots `own` and the race's bare slots `bare` (the same rule as tools/preview/v2/catalog.py hand_pieces). `from` right | left: the other
 * side's own pieces are the reflections of that arm's.
 */
export function handPieces(choice, own, bare) {
  const out = [];
  const mirrored = ARM_END_FROM[choice.from] || {};
  for (const s of ['r', 'l']) {
    const [fore, hand] = mirrored[s] || [`forearm_gen.${s}`, `hand_gen.${s}`];
    if (choice.game && choice.join === 'elbow') {
      if (`lower_arm.${s}` in bare) out.push([`lower_arm.${s}`, 'bare']);
      continue;
    }
    if (fore in own) out.push([fore, 'own']);
    if (choice.game && `hand.${s}` in bare) out.push([`hand.${s}`, 'bare']);
    else if (hand in own) out.push([hand, 'own']);
    else if (`hand.${s}` in bare) out.push([`hand.${s}`, 'bare']);
  }
  return out;
}
/** "Ankle · own shoes" / "Knee · barefoot" / "Knee · shoes of <set> · bare shins". */
export const shoesText = (choice, title = null) => (!choice ? '' : `${SHOE_JOINS[choice.join]?.label ?? choice.join} · ${
  choice.source === 'own' ? 'own shoes' : choice.source === 'bare' ? 'barefoot' : `shoes of ${title || pretty(String(choice.source).slice(4))}`}${
  choice.bare_shin ? ' · bare shins' : ''}`);

/** "wall crossings left 74 · boundary edges 0" from a build's metrics. */
export function metricsText(metrics) {
  const parts = [];
  const sum = value => (value && typeof value === 'object' ? Object.values(value).reduce((a, b) => a + (Number(b) || 0), 0) : value);
  if (metrics?.wall_crossings_left != null) parts.push(`wall crossings left ${metrics.wall_crossings_left}`);
  if (metrics?.boundary_edges != null) parts.push(`boundary edges ${sum(metrics.boundary_edges)}`);
  return parts.join(' · ');
}

/** The three display toggles, remembered in localStorage and shared with the Mix tab. */
export function viewToggles(viewer, { onChange } = {}) {
  const state = { backs: !!storage.get('view.backs', true), wire: !!storage.get('wire', false), tint: !!storage.get('view.tint', false) };
  const apply = () => {
    viewer.setBackRed(state.backs);
    viewer.setWireframe(state.wire);
    viewer.setColourByLayer(state.tint);
  };
  const box = (key, label, storeKey, title) => {
    const input = h('input', {
      type: 'checkbox', checked: state[key], onchange: () => {
        state[key] = input.checked;
        storage.set(storeKey, input.checked);
        apply();
        onChange?.();
        focusDialog();
      },
    });
    return h('label', { class: 'check', title }, input, label);
  };
  apply();
  const nodes = [
    box('backs', 'Red backs', 'view.backs', 'Paint the inside of faces red: shows faces that point the wrong way'),
    box('wire', 'Wireframe', 'wire', 'Wireframe'),
    box('tint', 'Colour by layer', 'view.tint', 'One colour per layer, to see where one piece ends and the next begins'),
  ];
  return { state, nodes, apply };
}

/** A labelled dropdown with previous / next buttons ("1 / 5"). `options` is read each time: () => [[value, text], ...]. */
export function stepper(label, { onPick, title = '' }) {
  const select = h('select', { title });
  const count = h('span', { class: 'n' });
  let options = [];
  const step = d => {
    if (!options.length) return;
    const i = Math.max(0, options.findIndex(([v]) => v === select.value));
    onPick(options[(i + d + options.length) % options.length][0]);
  };
  select.onchange = () => { onPick(select.value); focusDialog(); };
  const prev = button('◀', () => step(-1), '', 'Previous');
  const next = button('▶', () => step(1), '', 'Next');
  const node = h('div', { class: 'pick' }, h('div', { class: 'lbl' }, h('span', { text: label }), count), h('div', { class: 'ctl' }, prev, select, next));
  return {
    node,
    select,
    set(newOptions, value, { disabled = false } = {}) {
      options = newOptions;
      select.replaceChildren(...options.map(([v, text]) => h('option', { value: v, text })));
      if (options.some(([v]) => v === value)) select.value = value;
      count.textContent = options.length ? `${Math.max(0, options.findIndex(([v]) => v === select.value)) + 1} / ${options.length}` : '';
      select.disabled = disabled;
      prev.disabled = next.disabled = disabled || options.length < 2;
      node.classList.toggle('off', disabled);
    },
  };
}

export const showAligned = (modal, host) => showComposite(modal, host, { readOnly: false });
export const showCompleted = (modal, host) => showComposite(modal, host, { readOnly: true });

async function showComposite(modal, host, { readOnly }) {
  const { card } = host;
  let item = null;
  let liveItem = null;
  let backupItem = null;
  let backupPromise = null;
  let showingBackup = false;
  let versions = null;                              // Experiment A: /versions/<set>.json (tools/armour_cleanup/build_versions.py), else null
  let versionsNote = '';
  let chosen = CURRENT;                             // the version shown (and the one B comes back to from Original): CURRENT or an entry id
  let viewSeq = 0;
  let race = null;
  const donors = { gloves: 'own', boots: 'own' };   // 'own' | 'bare' | 'set:<name>'
  const amounts = {};                               // race -> {group: slider value in that group's range}, the local copy of the saved Amount
  const shoePicks = {};                             // race -> {join, source}: the shoe choice made here (saved in the background)
  const fitPicks = { hand_fit: {}, foot_fit: {} };  // key -> race -> true | false: the Fit glove hands / Fit boot feet choice made here (saved in the background)
  const handPicks = {};                             // race -> {join: auto | wrist | elbow, game}: the Hands choice made here (saved in the background)
  const alignPicks = {};                            // race -> true | false: the Align arms by hand choice made here (saved in the background)
  const mirrorPicks = {};                           // race -> {side, snap} | null: the Mirror in Aligned choice made here (saved in the background)
  const stitchPicks = {};                           // race -> weld | strip | socket | garment: the Stitch method picked here (saved in the background)
  const decForms = {};                              // race -> {ratio, distance_mm, skin_only}: the Decimate sliders as moved here (a preview until Bake)
  let preview = null;                               // the live Decimate preview: {key, race, urls: {slot: blob url | source url}, before, after}
  let previewTimer = null;
  let previewSeq = 0;
  let previewing = false;
  const parsedGlbs = new Map();                     // source url -> parsed GLB (glb_lite), the last few
  const bareRings = new Map();                      // bare url -> rings (decimate.ringFromBareCap)
  const blobUrls = new Set();                       // every Blob url made here (revoked when replaced and at teardown)
  const layerLists = new Map();                     // race -> GET /api/v2/layers response (possibly out of date: see listState)
  const listState = new Map();                      // race -> {sig, stale, pending}: what the kept list was read for (listCurrent)
  let prefetchGen = 0;                              // bumped to stop a running background prefetch
  const PREFETCH_PARALLEL = 3;
  let writes = Promise.resolve();
  let renderSeq = 0;
  let composed = [];                                // the layers of the last composition: [{key, set, title, group, own, fallback}]
  let timer = null;
  let infoByKey = {};
  let sliderEpoch = 0;                              // bumped when the race changes: older sliders are dead
  let dragging = false;                             // a slider is being dragged (the poll must not rebuild it)
  let composition = { ok: false, reason: 'Loading layers...' };   // can the composition on screen be approved?
  let failures = [];                                // layers of the last composition that did not load: [{key, url, error}]
  let lastExtra = [];
  let notice = [];                                  // what changed when the server refused an approve
  let rebuilt = [];                                 // published build ids that changed under the viewer
  let approving = false;
  let generation = 0;                               // bumped on every compose / item replacement / race change: what Approve was clicked on
  let markRows = [];                                // the slider rows' auto marks: [{race, group, mark, reset}]

  // ---- layout ---------------------------------------------------------------------------------------------
  const wrap = h('div', { class: 'viewer-wrap' });
  const message = h('div', { class: 'viewer-message', hidden: true });
  let feetOpposite = false;
  let controlsOpen = false;
  let drawerToggleBtn = null;
  let camDrawerBtn = null;
  let mainEl = null;
  const setControlsOpen = open => {
    controlsOpen = !!open;
    mainEl?.classList.toggle('drawer-open', controlsOpen);
    if (drawerToggleBtn) {
      drawerToggleBtn.textContent = controlsOpen ? '✕ Hide sliders ▾' : '☰ Shoes & Sliders ▴';
      drawerToggleBtn.setAttribute('aria-expanded', String(controlsOpen));
    }
    if (camDrawerBtn) {
      camDrawerBtn.classList.toggle('on', controlsOpen);
      camDrawerBtn.setAttribute('aria-expanded', String(controlsOpen));
    }
  };
  const feetBtn = button('Feet', () => { viewer.viewFeetSide({ opposite: feetOpposite }); feetOpposite = !feetOpposite; }, 'cam-btn', 'Side view of feet (F; tap again for opposite side)');
  const bodyBtn = button('Body', () => { feetOpposite = false; viewer.resetView(); }, 'cam-btn', 'Entire body view (G)');
  camDrawerBtn = button('☰ Sliders', () => setControlsOpen(!controlsOpen), 'cam-btn cam-drawer-btn', 'Show or hide shoe and fit sliders');
  camDrawerBtn.setAttribute('aria-expanded', 'false');
  const camBar = h('div', { class: 'viewer-cam-bar' }, feetBtn, bodyBtn, camDrawerBtn);
  wrap.append(message, camBar);
  const side = h('div', { class: 'aligned-side' });
  drawerToggleBtn = button('☰ Shoes & Sliders ▴', () => setControlsOpen(!controlsOpen), 'aligned-drawer-toggle', 'Expand or collapse controls');
  drawerToggleBtn.setAttribute('aria-expanded', 'false');
  const drawerBar = h('div', { class: 'aligned-drawer-bar' }, drawerToggleBtn);
  const raceSelect = h('select', { class: 'race-select', title: 'Race', onchange: () => { selectRace(raceSelect.value); focusDialog(); } });
  const setButtons = [button('‹', () => host.go(-1), '', 'Previous set'), button('›', () => host.go(1), '', 'Next set')];
  setButtons[0].disabled = document.getElementById('prev-set').disabled;
  setButtons[1].disabled = document.getElementById('next-set').disabled;
  const raceStep = d => {
    const races = raceOrder();
    if (races.length < 2) return;
    const i = races.indexOf(race);
    selectRace(races[(Math.max(0, i) + d + races.length) % races.length]);
  };
  // Experiment A before/after comparison toggle (Current vs Backup snapshot; keeps camera angle & race locked!)
  const currentBtn = button('Current', () => (neonShown() ? pickVersion(CURRENT) : setBackupView(false)), 'cmp-btn on', 'Show the current Experiment A version (B)');
  const backupBtn = button('Original', () => setBackupView(true), 'cmp-btn', 'Show the pre-experiment backup version (B)');
  const neonBtn = button('Neon', () => showNeon(), 'cmp-btn', "Show Neon's finished version (N)");
  neonBtn.hidden = true;
  const versionList = createVersionList({ onPick: key => pickVersion(key) });
  const refreshLiveBtn = button('↻', () => refreshLive(), 'cmp-refresh', 'Reload latest Experiment A files from disk');
  const compareBar = h('span', { class: 'compare-toggle', hidden: true, title: 'Compare current version with the backup before Experiment A (shortcut: B)' },
    currentBtn, neonBtn, backupBtn, refreshLiveBtn);
  const top = h('div', { class: 'aligned-top' },
    h('span', { class: 'entry-picker' }, ...setButtons), h('strong', { class: 'set-title', text: card.title || pretty(card.name) }),
    compareBar,
    h('span', { class: 'entry-picker' }, button('‹', () => raceStep(-1), '', 'Previous race'), raceSelect, button('›', () => raceStep(1), '', 'Next race (Backspace)')));
  mainEl = h('div', { class: 'aligned-main' }, wrap, drawerBar, side);
  modal.body.append(h('div', { class: 'aligned-view' }, top, mainEl));
  const viewer = createViewer(wrap);

  // ---- side panel ------------------------------------------------------------------------------------------
  const amountBox = h('div', { class: 'amount-box' });
  const pickers = Object.fromEntries(LIMBS.map(limb => [limb.id, stepper(limb.label, {
    title: `${limb.label} of this set, of another set's published layers, or bare`,
    onPick: value => { donors[limb.id] = value; render(); },
  })]));
  const ownButton = button('Own pieces', () => { donors.gloves = donors.boots = 'own'; render(); }, '', 'Back to this set\'s own gloves and boots');
  const pickBox = h('div', { class: 'pick-box' }, h('h3', { text: 'Gloves and boots' }), pickers.gloves.node, pickers.boots.node, ownButton);
  // outfit shoes: the join, where the shoes come from, and back to the automatic choice
  const joinPicker = stepper('Join', {
    title: 'Where the shoes join the outfit: at the ankle (shoes) or at the knee (boots)',
    onPick: value => pickShoes({ join: value, source: shoeChoice(race)?.source ?? 'own', bare_shin: !!shoeChoice(race)?.bare_shin }),
  });
  const shoePicker = stepper('Shoes', {
    title: 'This set\'s own shoes, barefoot, or the shoes of another outfit of this race at the same join',
    onPick: value => pickShoes({ join: shoeChoice(race)?.join ?? 'ankle', source: value, bare_shin: !!shoeChoice(race)?.bare_shin }),
  });
  const bareShinInput = h('input', { type: 'checkbox', onchange: () => {
    const c = shoeChoice(race);
    if (c) pickShoes({ join: c.join, source: c.source, bare_shin: bareShinInput.checked });
    focusDialog();
  } });
  const bareShinLabel = h('label', { class: 'check', hidden: true,
    title: 'Draw the base body\'s bare shin (no foot) under a short donor shoe at the knee join to fill the gap below the hem' }, bareShinInput, 'Bare shins');
  let shoesAllBusy = false;                         // true while "All" is applying a shoe choice across races
  const autoButton = button('Auto', () => autoShoes(), '', 'Back to the automatic choice');
  const shoesAllButton = button('All', () => allShoes(), '', 'Apply this shoe join and source to every race with shoes');
  const autoHint = h('div', { class: 'hint' });
  const shoeText = h('div', { class: 'amount-row' });
  const shoeBox = h('div', { class: 'pick-box', hidden: true }, h('h3', { text: 'Shoes' }),
    ...(readOnly ? [shoeText] : [joinPicker.node, shoePicker.node, bareShinLabel, h('div', { class: 'amount-row' }, autoButton, shoesAllButton), autoHint]));
  // armour: Fit glove hands and Fit boot feet (a checkbox each in Aligned, the approved value as text in Completed)
  const fitUi = Object.fromEntries(Object.entries(FITS).map(([key, w]) => {
    const input = h('input', { type: 'checkbox', onchange: () => { pickFit(key, input.checked); focusDialog(); } });
    const label = h('label', { class: 'check' }, input, w.control);
    const text = h('div', { class: 'amount-row' });
    const hint = h('div', { class: 'hint' });
    return [key, { input, label, text, hint, box: h('div', { class: 'pick-box', hidden: true }, h('h3', { text: w.title }), ...(readOnly ? [text] : [label]), hint) }];
  }));
  // outfit hands: Game hands checkbox and the join (Aligned), the approved choice as text (Completed)
  const gameInput = h('input', { type: 'checkbox', onchange: () => { pickHands({ ...handForm(race), game: gameInput.checked }); focusDialog(); } });
  const gameLabel = h('label', { class: 'check' }, gameInput, 'Game hands');
  const handJoinPicker = stepper('Join', {
    title: 'Where the arm ends join the outfit: at the wrist (the game hands, the outfit\'s own forearms) or at the elbow (the game forearms and hands)',
    onPick: value => pickHands({ ...handForm(race), join: value }),
  });
  const handFromPicker = stepper('Arm ends from', {
    title: 'Which arm the outfit\'s own arm ends come from: Own = each side its own; Right / Left = both from that arm (the other side shows its mirror image)',
    onPick: value => pickHands({ ...handForm(race), from: value }),
  });
  const handHint = h('div', { class: 'hint' });
  const handText = h('div', { class: 'amount-row' });
  // Align arms by hand (user 2026-12-10): the checkbox and its status line (Aligned), the approved value as text (Completed)
  const alignInput = h('input', { type: 'checkbox', onchange: () => { pickAlign(alignInput.checked); focusDialog(); } });
  const alignLabel = h('label', { class: 'check', title: 'Fit the generated arms by the visible bare hand instead of the labelled hand faces (for wide sleeves whose hands end up too high). Builds a second set of layers for this race the first time; ticking and unticking then switch at once' }, alignInput, 'Align arms by hand');
  const alignHint = h('div', { class: 'hint' });
  const alignText = h('div', { class: 'amount-row' });
  const handBox = h('div', { class: 'pick-box', hidden: true }, h('h3', { text: 'Hands' }),
    ...(readOnly ? [handText, alignText] : [gameLabel, handJoinPicker.node, handFromPicker.node, handHint, alignLabel, alignHint]));
  // Mirror in Aligned (user 2026-12-10; legs / arms partial symmetry 2026-12-15): Whole (None / Left / Right), or when Whole is None
  // independent Legs (None / Left / Right) and Arms (None / Left / Right) + centre snap slider and a status line (Aligned), text (Completed)
  const MIRROR_SIDES = { none: 'None', left: 'Left', right: 'Right' };
  const makePartial = (legs, arms, snap) => (legs || arms ? { ...(legs ? { legs } : {}), ...(arms ? { arms } : {}), snap } : null);
  const mirrorPicker = stepper('Whole', {
    title: 'Mirror the entire outfit of this race: Left / Right = that anatomical half plus its reflection (both arm ends from that arm; the shoes are unchanged). Takes a few seconds, no layer rebuild',
    onPick: value => pickMirror(value === 'none' ? null : { side: value, snap: mirrorChoice(race)?.snap ?? mirrorInfo(race)?.snap_default ?? 1 }),
  });
  const mirrorLegsPicker = stepper('Legs', {
    title: 'Mirror ONLY the legs / lower body below the hip joint, keeping the torso, chest sash and arms untouched',
    onPick: value => {
      const now = mirrorChoice(race);
      const snap = now?.snap ?? mirrorInfo(race)?.snap_default ?? 1;
      pickMirror(makePartial(value === 'none' ? null : value, now?.side ? null : (now?.arms ?? null), snap));
    },
  });
  const mirrorArmsPicker = stepper('Arms', {
    title: 'Mirror ONLY the arms (upper sleeves from the shoulder plus arm ends), keeping the torso, chest sash and legs untouched',
    onPick: value => {
      const now = mirrorChoice(race);
      const snap = now?.snap ?? mirrorInfo(race)?.snap_default ?? 1;
      pickMirror(makePartial(now?.side ? null : (now?.legs ?? null), value === 'none' ? null : value, snap));
    },
  });
  const snapOut = h('output');
  const snapInput = h('input', { type: 'range', min: 0, max: 3, step: 0.1, value: 1, 'aria-label': 'Centre snap',
    oninput: () => { snapOut.textContent = `${(+snapInput.value).toFixed(1)}%`; },
    onchange: () => { const now = mirrorChoice(race); if (now) pickMirror({ ...now, snap: +snapInput.value }); focusDialog(); } });
  const snapRow = h('div', { class: 'amount-row', title: 'Centre snap, % of the height: vertices this close to the middle are moved onto it, so no tiny triangles are left along the seam' },
    h('label', { text: 'Centre snap' }), snapInput, snapOut);
  const mirrorHint = h('div', { class: 'hint' });
  const mirrorText = h('div', { class: 'amount-row' });
  const mirrorBox = h('div', { class: 'pick-box', hidden: true }, h('h3', { text: 'Mirror' }),
    ...(readOnly ? [mirrorText] : [mirrorPicker.node, mirrorLegsPicker.node, mirrorArmsPicker.node, snapRow, mirrorHint, mirrorText]));
  // Stitch and Decimate of the limb pieces (user 2026-12-11): the Stitch menu (moved beside the Shoes Join menu for an outfit), the Decimate
  // sliders + Bake (Aligned), the approved choices as text (Completed)
  const stitchPicker = stepper('Stitch', {
    title: 'How the limb pieces (gloves / boots, shoes) are joined to the body at the seam: Current = welded as built; the other methods come from the stitch pieces built for every set (a method marked "building..." is shown as soon as they are)',
    onPick: value => pickStitch(value),
  });
  const stitchHint = h('div', { class: 'hint' });
  const stitchText = h('div', { class: 'amount-row' });
  const ratioOut = h('output', { class: 'val' });
  const ratioInput = h('input', { type: 'range', min: MIN_RATIO, max: 1, step: 0.05, value: 1, 'aria-label': 'Decimate ratio',
    oninput: () => moveDecimate(), onchange: () => focusDialog() });
  const ratioRow = h('div', { class: 'amount-row', title: 'Decimate: the share of the faces that may be removed which is kept (1 = off). A live preview; Bake keeps it' },
    h('label', { text: 'Decimate' }), ratioInput, ratioOut);
  const distOut = h('output', { class: 'val' });
  const distInput = h('input', { type: 'range', min: 0, max: DISTANCE_MAX + DISTANCE_STEP, step: DISTANCE_STEP, value: DISTANCE_MAX + DISTANCE_STEP, 'aria-label': 'Distance from joint',
    oninput: () => moveDecimate(), onchange: () => focusDialog() });
  const distRow = h('div', { class: 'amount-row', title: 'Only faces within this distance of the joint ring (knee / ankle / elbow) are decimated; all = the whole piece' },
    h('label', { text: 'Distance from joint' }), distInput, distOut);
  const skinInput = h('input', { type: 'checkbox', onchange: () => { moveDecimate(); focusDialog(); } });
  const skinLabel = h('label', { class: 'check', title: 'Decimate only the skin faces of the pieces (and the skin side of their border); the garment keeps every face' }, skinInput, 'Skin only');
  const bakeButton = button('Bake', () => bakeDecimate(), '', 'Save these Decimate settings and bake them into the pieces');
  const decHint = h('div', { class: 'hint' });
  const decText = h('div', { class: 'amount-row' });
  const limbTitle = h('h3', { text: 'Limb pieces' });
  const limbBox = h('div', { class: 'pick-box', hidden: true }, limbTitle,
    ...(readOnly ? [stitchText, decText] : [stitchPicker.node, stitchHint, ratioRow, distRow, skinLabel, bakeButton, decHint]));
  const toggles = viewToggles(viewer);
  // "Base outline": the race's bare game-body layers drawn as lines over the composition (remembered, on by default)
  let outlineOn = !!storage.get('aligned.outline', true);
  const outlineInput = h('input', {
    type: 'checkbox', checked: outlineOn, onchange: () => {
      outlineOn = outlineInput.checked;
      storage.set('aligned.outline', outlineOn);
      applyOutline();
      focusDialog();
    },
  });
  toggles.nodes.push(h('label', { class: 'check', title: 'Draw the base body this race is aligned to as a line outline' }, outlineInput, 'Base outline'));
  const notes = h('div', { class: 'layer-notes' });
  const shortcutHint = h('div', { class: 'hint', text: 'Hold Space: Amount 0. F: feet side view (Shift+F: other side). G: reset view.' });
  side.append(...[versionList.box, amountBox, shoeBox, limbBox, handBox, mirrorBox, readOnly ? null : pickBox, fitUi.hand_fit.box, fitUi.foot_fit.box, h('div', { class: 'toggles' }, ...toggles.nodes),
    shortcutHint, notes].filter(Boolean));

  // ---- bottom bar ------------------------------------------------------------------------------------------
  modal.actions.classList.add('model-actions');
  const rebuildButton = button('Rebuild', () => rebuild(), '', 'Build this race again (a current build stays as it is)');
  const judgeButton = button('Auto judge', () => queueAutoJudge(), '', 'Run automatic visual judging (shoe joins, donor swaps for barefoot/malformed shoes, armour boot check) on this set');
  let judgeBusy = false;
  const backButton = button('Back to 3D', () => sendBack(), '', 'Clear the 3D approval so the LODs can be changed again');
  const approveButton = button('Approve', () => approve(), 'primary', 'Approve the Amounts of every race (A)');
  const unapproveButton = button('Unapprove', () => unapprove(), 'danger', 'Send the set back to Aligned');
  const status = h('span', { class: 'phase-hint' });
  if (readOnly) {
    unapproveButton.hidden = (card.stage !== 'completed');
    modal.actions.append(unapproveButton, status);
  }
  else modal.actions.append(approveButton, judgeButton, rebuildButton, backButton, status);

  // ---- data ------------------------------------------------------------------------------------------------
  const kind = () => item?.kind === 'outfit' ? 'outfit' : 'armour';
  const dropped = () => Object.keys(item?.decisions?.dropped || {});
  const raceList = () => (item?.required_races || item?.races || []).filter(r => !dropped().includes(r));
  const build = (module, r = race) => item?.builds?.[keyOf(r, module)];
  const modulesOf = () => (kind() === 'outfit' ? ['outfit'] : ['body_armor', 'right_gauntlet_boot']);
  const bareOf = r => item?.bare?.[r] || layerLists.get(r)?.bare || {};
  /** The automatic Amount entry {value, share_at_0, p90_at_0, from_slot, barefoot?} of a race and group, or null (no curve: an old build). */
  const autoEntry = (r, group) => item?.auto_amount?.[r]?.[group] ?? null;
  /** The server sends automatic Amounts (an app restarted since 2026-12-02, and the set approved in 3D). */
  const autoApi = () => !!item?.auto_amount && Object.keys(item.auto_amount).length > 0;
  /** The saved Amount (pipeline_v2.json), else the automatic one, else DEFAULT_AMOUNT. */
  const savedAmount = (r, group) => savedOf(item?.decisions?.amount?.[r], group) ?? autoEntry(r, group)?.value ?? DEFAULT_AMOUNT;
  /** Nothing saved and nothing moved here: the slider shows the automatic (or default) value. */
  const isAuto = (r, group) => amounts[r]?.[group] == null && savedOf(item?.decisions?.amount?.[r], group) == null;
  const pct = x => `${Math.round(x * 100)}%`;
  /** Races worst fit first (the share of garment inside the body at Amount 0); the server's order without scores. */
  const fitScore = r => item?.fit_scores?.[r]?.score ?? null;
  const raceOrder = () => [...raceList()].sort((a, b) => (fitScore(b) ?? -1) - (fitScore(a) ?? -1));
  // (an approval from before the shoulder split / the gloves-boots split / the radial morphs: amount_groups.js approvedOf, catalog.frozen_amount)
  const approvedAmount = (r, group) => approvedOf(item?.decisions?.aligned_approval?.amount?.[r], group, kind());
  /** The server's Amount groups of a race (`item.amount_groups[race]`), or null (before the 3D approval, an older server). */
  const serverGroups = r => item?.amount_groups?.[r] ?? null;
  const hasGroup = (r, group) => (serverGroups(r) || []).includes(group);
  /** The race has the Shoulders slider (its shown main layer has the `fill_shoulders` target; the server's `amount_groups`). */
  const shouldersOf = r => hasGroup(r, 'shoulders');
  /** The slider rows of a race: [[group, label]] (amount_groups.js groupRows). */
  const rowsOf = r => groupRows(kind(), { shoes: kind() === 'outfit' ? !!shoesInfo(r) : false, groups: serverGroups(r), legs: `lower_leg.r` in bareOf(r) });
  /** The same for the approval map: an outfit sends `shoes` for every race when the server knows the group (also a race without the slider). */
  const sentGroups = r => groupRows(kind(), { shoes: shoesApi(), groups: serverGroups(r), legs: `lower_leg.r` in bareOf(r) }).map(([group]) => group);
  /**
   * {morphGroups: {group: own}, morphs: {target: weight}} of a layer for one or more extra morph groups (`glove_size`, `hand_shape`,
   * `boot_tops`, `boot_top_fit`, `knee_size`, `shoe_fit`, `shoe_height`, `toe_point`, `sole_level`, `shoe_pitch`): each `[group, own]` uses
   * this race's slider when it has one, else `own` (another set's saved value in that group's range).
   */
  const layerMorphs = (r, specs) => {
    const groups = {};
    const morphs = {};
    for (const [group, own = null] of specs) {
      const value = hasGroup(r, group) ? amountOf(r, group) : own;
      if (typeof value === 'number') {
        groups[group] = own;
        morphs[MORPH_GROUPS[group]] = morphWeight(group, value);
      }
    }
    return Object.keys(morphs).length ? { morphGroups: groups, morphs } : {};
  };
  const amountOf = (r, group) => (readOnly ? (approvedAmount(r, group) ?? savedAmount(r, group)) : (amounts[r]?.[group] ?? savedAmount(r, group)));
  const setAmount = (r, group, value) => { (amounts[r] ??= {})[group] = value; };
  // (armour pieces only: an outfit's lower_leg.* layers are its knee-join shoes, offered in the outfits' own Shoes dropdown)
  const donorLayers = (limb, r = race) => (layerLists.get(r)?.layers || []).filter(l => l.slot === `${limb}.r` && l.set !== item.name && l.kind !== 'outfit');
  // ---- outfit shoes ----
  /** The server knows the Shoes control (an app restarted since 2026-11-28): only then the `shoes` Amount group and args.shoes are sent. */
  const shoesApi = () => kind() === 'outfit' && item?.shoes != null;
  /** {joins, auto, saved, choice} of a race whose outfit build has the shoe joins, else null (a gnome, or a build from before them). */
  const shoesInfo = r => (shoesApi() ? item.shoes[r] ?? null : null);
  const approvedShoes = r => item?.decisions?.aligned_approval?.shoes?.[r] ?? null;
  /** The shoe choice shown for a race: {join, source} (Completed: the approved one), or null = the single outfit layer. */
  const shoeChoice = r => (!shoesInfo(r) ? null : readOnly ? (approvedShoes(r) ?? shoesInfo(r).choice) : shoePicks[r] ?? shoesInfo(r).choice);
  /** Other outfit sets of this race with a published shoe pair at `join`: one layer row per set. */
  const shoeDonors = (r, join) => [...new Map((layerLists.get(r)?.layers || [])
    .filter(l => l.kind === 'outfit' && l.slot === `${SHOE_JOINS[join].low}.r` && l.set !== item.name).map(l => [l.set, l])).values()];
  /** A choice that can be shown: own shoes that do not exist become barefoot, a donor that is gone this set's own (or barefoot). */
  const usableChoice = (r, choice) => {
    const info = shoesInfo(r);
    const join = info.joins[choice.join]?.outfit ? choice.join : info.choice.join;
    let source = choice.source;
    if (source.startsWith('set:') && layerLists.has(r) && !shoeDonors(r, join).some(l => `set:${l.set}` === source)) source = 'own';
    if (source === 'own' && !info.joins[join].own) source = 'bare';
    return { join, source, ...(choice.bare_shin && join === 'knee' && source.startsWith('set:') ? { bare_shin: true } : {}) };
  };
  // ---- outfit hands ----
  /** The server knows the Hands box (an app restarted since 2026-12-03): only then is it shown and args.hands sent. */
  const handsApi = () => kind() === 'outfit' && item?.hands != null;
  /** {auto, saved, choice, frozen, own, bare_hands, pieces} of a race whose outfit build has the hand joins, else null (an older build, a mirrored unit). */
  const handsInfo = r => (handsApi() ? item.hands[r] ?? null : null);
  /** The Hands box's own form of a race: {join: auto | wrist | elbow, game[, from: right | left]} (what was picked here, else the saved one, else the default). */
  const handForm = r => handPicks[r] ?? handsInfo(r)?.saved ?? { join: 'auto', game: true };
  /** The arms whose reflections the race's build has (Arm ends from offers them): ['right', 'left'], fewer, or none (an older build). */
  const handFromSides = r => Object.keys(ARM_END_FROM).filter(side => handsInfo(r)?.from_sides?.[side]);
  /** The hands choice shown for a race: {join: wrist | elbow, game} (Completed: the approved one), or null = no hand joins. */
  const handChoice = r => {
    const info = handsInfo(r);
    if (!info) return null;
    if (readOnly) return info.frozen ?? info.choice;
    const form = handPicks[r];
    return form ? { join: form.join === 'auto' ? info.auto.join : form.join, game: form.game, ...(form.from && info.from_sides?.[form.from] ? { from: form.from } : {}) } : info.choice;
  };
  // ---- outfit: Align arms by hand ----
  /** {on, shown, status, build_id, error, task, queue, frozen, arm_fit} of a race whose outfit unit can have the hand-aligned build, else null
   *  (a mirrored unit, a race without arms, a server from before the control). */
  const alignInfo = r => (kind() === 'outfit' && item?.hand_align ? item.hand_align[r] ?? null : null);
  /** The Align arms by hand value shown for a race (what was picked here, else the saved one). */
  const alignOn = r => (alignInfo(r) ? alignPicks[r] ?? alignInfo(r).on : false);
  /** The hand-aligned build of a race is wanted and not shown yet because it is queued / being built. */
  const alignBusy = r => { const a = alignInfo(r); return !!a && a.on && !a.shown && (['queued', 'building'].includes(a.status) || TASK_ACTIVE.includes(a.task?.state)); };
  // ---- outfit: Mirror in Aligned ----
  /** {possible, in_3d, choice, shown, status, build_id, error, frozen, snap_default, snap_max, snap_step} of a race with an approved outfit
   *  unit, else null (another kind, a server from before the control). */
  const mirrorInfo = r => (kind() === 'outfit' && item?.aligned_mirror ? item.aligned_mirror[r] ?? null : null);
  /** The Mirror choice shown for a race: {side, snap} | null (what was picked here, else the saved one; null for a unit mirrored in 3D). */
  const mirrorChoice = r => { const m = mirrorInfo(r); return !m || !m.possible ? null : (r in mirrorPicks ? mirrorPicks[r] : m.choice); };
  const sameMirror = (a, b) => (a?.side ?? null) === (b?.side ?? null) && (a?.legs ?? null) === (b?.legs ?? null) && (a?.arms ?? null) === (b?.arms ?? null) && (a ? a.snap === b?.snap : true);
  /** The mirror build of a race is wanted and on its way (not shown yet). */
  const mirrorBusy = r => { const m = mirrorInfo(r); return !!m && !!m.choice && !m.shown && ['queued', 'building', 'none'].includes(m.status); };
  // ---- Stitch and Decimate of the limb pieces (user 2026-12-11) ----
  /** {unit, method, methods, available, shown, status (of the unit's stitch pack), build_id, error, task, queue, slots, bare_under, under,
   *  no_op, frozen} of a race with an approved unit with limb pieces, else null (a server from before the control). */
  const stitchInfo = r => item?.stitch?.[r] ?? null;
  /** The Stitch method shown for a race (what was picked here, else the saved one). */
  const stitchOf = r => (stitchInfo(r) ? stitchPicks[r] ?? stitchInfo(r).method : 'weld');
  /** The stitch pack of a race's unit is on its way (queued / being built, or about to be queued). */
  const packBusy = r => { const s = stitchInfo(r); return !!s && (['queued', 'building', 'none'].includes(s.status) || TASK_ACTIVE.includes(s.task?.state)); };
  /** A Stitch method of a race is chosen and its pieces are not shown yet because the pack is on its way. */
  const stitchBusy = r => { const s = stitchInfo(r); return !!s && s.method !== 'weld' && !s.shown && packBusy(r); };
  /** {unit, choice, shown, status, build_id, error, stats, source_slots, skin_only_default, min_ratio, frozen} of such a race, else null. */
  const decInfo = r => item?.decimate?.[r] ?? null;
  const decOff = r => ({ ratio: 1, distance_mm: null, skin_only: !!decInfo(r)?.skin_only_default });
  /** The saved (= baked, or being baked) Decimate choice of a race, as a form (ratio 1 = off). */
  const decSaved = r => decInfo(r)?.choice ?? decOff(r);
  /** The Decimate sliders of a race: what was moved here, else the saved choice. */
  const decForm = r => decForms[r] ?? decSaved(r);
  const sameDec = (a, b) => (!(a.ratio < 1) && !(b.ratio < 1)) || (a.ratio === b.ratio && (a.distance_mm ?? null) === (b.distance_mm ?? null) && !!a.skin_only === !!b.skin_only);
  /** The sliders of a race differ from its saved choice: what is shown is a preview, "not baked". */
  const decDirty = r => !!decInfo(r) && !sameDec(decForm(r), decSaved(r));
  /** The bake of a race's saved choice is on its way (not shown yet). */
  const bakeBusy = r => { const d = decInfo(r); return !!d && !!d.choice && !d.shown && ['queued', 'building', 'none'].includes(d.status); };
  /** The build (id) the limb pieces shown for a race come from: a stitch variant build / a bake, else null (the unit's own). */
  const limbBuildId = r => item?.builds?.[stitchInfo(r)?.unit]?.limbs?.build_id ?? null;
  const previewKey = r => JSON.stringify([r, decForm(r), decInfo(r)?.source_slots ?? null, bareOf(r)]);
  /** {slot: url} of the limb pieces to show INSTEAD of the item's while a race's sliders differ from the bake: the un-decimated pieces
   *  (sliders at off, or the preview not computed yet) or the preview's Blob urls; null = show what the item has. */
  const previewUrls = r => (!decDirty(r) ? null : decForm(r).ratio < 1 && preview?.race === r ? preview.urls : decInfo(r).source_slots || null);
  /** The url of an own limb piece `slot` of build `b` of race `r`: the preview's while there is one. */
  const limbUrl = (r, b, slot) => previewUrls(r)?.[slot] ?? b.slots[slot];
  /** What goes UNDER an own limb piece built as garment only ({key, url, ...} | null): the build's own under-limb slot, else the race's bare
   *  limb (`plain` = the piece's plain slot name, the bare layer's). */
  const underLayer = (r, b, slot, plain) => {
    const limbs = b?.limbs;
    if (!limbs || !(limbs.bare_under || []).includes(slot)) return null;
    const own = limbs.under?.[slot] && b.slots[limbs.under[slot]];
    const url = own || bareOf(r)[plain];
    return url ? { key: `${plain}.bare`, url, set: null, title: own ? 'under the garment-only piece' : 'bare (under the garment-only piece)', group: null, morph: 1, under: true } : null;
  };
  // ---- armour glove hand fit / boot foot fit (key = 'hand_fit' | 'foot_fit') ----
  /** The server knows the control (an app restarted since 2026-12-01): only then is it shown and args.<key> sent. */
  const fitApi = key => kind() === 'armour' && item?.[key] != null;
  /** {on, frozen, available, status, reason, slots, ...the summary} of a race with a gauntlet build (and, for the boots, legs), else null: no control. */
  const fitInfo = (key, r) => (fitApi(key) ? item[key][r] ?? null : null);
  /** The checkbox value shown for a race (Completed: the approved one). */
  const fitOn = (key, r) => { const info = fitInfo(key, r); return !info ? false : readOnly ? (info.frozen != null ? info.frozen === true : info.on === true) : fitPicks[key][r] ?? info.on; };
  /** Is the variant pair what this race's OWN gloves / boots are made of right now (on, and the published build has it)? */
  const fitUsed = (key, r) => { const info = fitInfo(key, r); return !!info && info.available && fitOn(key, r); };
  const angleText = info => (info.angle_deg != null ? `${Math.round(info.angle_deg * 10) / 10}°${info.capped ? ' (capped)' : ''}` : null);
  const round1 = x => Math.round(x * 10) / 10;
  /** The boot fit's measured summary: turn, shift, stretch and how much of the game foot was outside the boot before / after. */
  const footText = info => {
    const parts = [];
    if (info.yaw_deg != null) parts.push(`turn ${round1(info.yaw_deg)}°`);
    if (info.shift_mm != null) parts.push(`shift ${round1(info.shift_mm)} mm`);
    if (info.stretch != null && info.stretch > 1) parts.push(`stretch ${Math.round(info.stretch * 100) / 100}`);
    if (info.foot_out_pct?.before != null && info.foot_out_pct?.after != null) parts.push(`foot outside the boot ${Math.round(info.foot_out_pct.before)}% to ${Math.round(info.foot_out_pct.after)}%`);
    return parts.length ? `${parts.join(', ')}${info.capped?.length ? ` (capped: ${info.capped.join(', ')})` : ''}` : null;
  };
  const fitDetail = (key, info) => (key === 'hand_fit' ? angleText(info) : footText(info));
  const hasLimb = (limb, r = race) => `${limb}.r` in bareOf(r);
  const bareInfo = r => item?.bare_builds?.[r] || null;
  const bareBuildId = r => bareInfo(r)?.build_id ?? idFromUrl(Object.values(bareOf(r))[0]);
  /** The slots of THIS set's own build that the composition must show to be approved (besides the bare head). */
  const ownSlots = () => (kind() === 'outfit' ? [shoeChoice(race) ? SHOE_JOINS[shoeChoice(race).join].above : 'outfit']
    : ['torso', ...LIMBS.filter(l => hasLimb(l.limb)).flatMap(l => [`${l.limb}.l`, `${l.limb}.r`])]);
  /** The shoe slots the composition must show too, whatever they come from (own, another set, bare). */
  const shoeSlots = () => (kind() === 'outfit' && shoeChoice(race) ? ['l', 'r'].map(s => `${SHOE_JOINS[shoeChoice(race).join].low}.${s}`) : []);
  /** The arm-end slots of the shown hands choice: [[slot, 'own' | 'bare']] (none without the hand joins). */
  const armSlots = (r = race) => {
    const b = item?.builds?.[keyOf(r, 'outfit')];
    return kind() === 'outfit' && handChoice(r) && usable(b) ? handPieces(handChoice(r), b.slots, bareOf(r)) : [];
  };
  const idOf = module => build(module)?.build_id ?? null;
  /** Every unit of every race of the set, as the approval needs them: [[key, build]]. */
  const allUnitBuilds = () => raceList().flatMap(r => modulesOf().map(m => [keyOf(r, m), item?.builds?.[keyOf(r, m)]]));
  /** The build ids the reviewer is looking at: {builds: {"race/module": id}, bare: {race: id}}. */
  const seenIds = () => ({
    builds: Object.fromEntries(allUnitBuilds().map(([key, b]) => [key, b?.build_id ?? null])),
    bare: Object.fromEntries(raceList().map(r => [r, bareBuildId(r)])),
    // the build the limb pieces of every race with the Stitch / Decimate controls come from (null = the unit's own)
    limbs: Object.fromEntries(raceList().filter(r => stitchInfo(r)).map(r => [r, limbBuildId(r)])),
  });

  /** A layer slot of build `b` with the `fill_shoulders` target (build.json metrics.shoulders): {shoulders: true, morphShoulders} (the viewer
   *  drives that target with the race's Shoulders Amount), else nothing (the viewer moves any such target with `morph`). */
  function shoulderMorph(b, slot, r) {
    return b?.metrics?.shoulders?.[slot] && shouldersOf(r) ? { shoulders: true, morphShoulders: amountOf(r, 'shoulders') / 100 } : {};
  }

  /**
   * The layers of race `r` (default: the shown race) and its choices: [{key, url, set, title, group, morph, morphShoulders?}]. `picks` = the Gloves / Boots
   * dropdowns (another race's prefetch passes {gloves: 'own', boots: 'own'}: what a race switch shows first).
   */
  function computeLayers(r = race, picks = donors) {
    const race = r;                                  // (the body below reads `race`: the race being composed, not necessarily the shown one)
    const donors = picks;
    const build = module => item?.builds?.[keyOf(race, module)];
    const hasLimb = limb => `${limb}.r` in bareOf(race);
    const donorLayers = limb => (layerLists.get(race)?.layers || []).filter(l => l.slot === `${limb}.r` && l.set !== item.name && l.kind !== 'outfit');
    const bare = bareOf(race);
    const out = [];
    const notes = [];
    const own = (title = card.title || pretty(card.name)) => ({ set: item.name, title });
    const bareLayer = (slot, fallback = false) => {
      if (bare[slot]) out.push({ key: slot, url: bare[slot], set: null, title: fallback ? 'bare (fallback)' : 'bare', group: null, morph: 1, fallback });
    };
    /** The bare shin (no foot) drawn under another outfit's knee-join shoe when "Bare shins" is on (key `shin.<s>.bare`; ready.json `shoes.bare_under`). */
    const kneeUnder = side => ({ key: `shin.${side}.bare`, url: bare[`shin.${side}`], set: null, title: 'bare shin (under the donor shoe)', group: null, morph: 1, under: true });
    if (bare.head) bareLayer('head');
    else notes.push('No bare layers for this race: build them first.');
    if (kind() === 'outfit') {
      const b = build('outfit');
      const choice = shoeChoice(race);
      // the arm ends shown with an outfit layer that ends at the elbows (the Hands box): own ones move with the outfit's Amount
      const arms = () => {
        if (!usable(b) || !handChoice(race)) return;
        for (const [slot, source] of handPieces(handChoice(race), b.slots, bare)) {
          if (source === 'own') out.push({ key: slot, url: b.slots[slot], ...own(), group: 'outfit', morph: amountOf(race, 'outfit') / 100, own: true });
          else bareLayer(slot);
        }
        if (handChoice(race).game && handChoice(race).join === 'wrist' && !handsInfo(race)?.bare_hands) {
          notes.push(`No bare hand layers for ${pretty(race)} (built before the hand joins): the outfit's own hands as a fallback. Use Rebuild.`);
        }
      };
      if (usable(b) && choice && b.slots[SHOE_JOINS[choice.join].above]) {
        // the outfit above the join + the shoes below it
        const { above, low, label } = SHOE_JOINS[choice.join];
        out.push({ key: above, url: b.slots[above], ...own(), group: 'outfit', morph: amountOf(race, 'outfit') / 100, ...shoulderMorph(b, above, race), own: true });
        const donor = choice.source.startsWith('set:') ? choice.source.slice(4) : null;
        for (const side of ['l', 'r']) {
          const slot = `${low}.${side}`;
          const found = donor ? (layerLists.get(race)?.layers || []).find(l => l.set === donor && l.kind === 'outfit' && l.slot === slot) : null;
          if (choice.source === 'own' && b.slots[slot]) {
            const under = underLayer(race, b, slot, slot);            // a garment-only shoe (Stitch): the under-limb piece / the bare limb first
            if (under) out.push(under);
            out.push({ key: slot, url: limbUrl(race, b, slot), ...own(), group: 'shoes', morph: amountOf(race, 'shoes') / 100, own: true,
              ...layerMorphs(race, [...(low === 'lower_leg' && b.metrics?.boot_top?.[slot] ? [['boot_tops']] : []),
                ...(low === 'lower_leg' && b.metrics?.boot_top_fit?.[slot] ? [['boot_top_fit']] : []),
                ...SHOE_MORPH_GROUPS.filter(g => b.metrics?.[MORPH_GROUPS[g]]?.[slot]).map(g => [g])]) });
          } else if (found) {
            // another set's shoe: moved by THIS set's shoes Amount (user 2026-11-28), not the donor's; its boot tops / shoe morphs keep the donor's own values
            // Knee join (user 2026-12-14): no bare leg under donor shoes by default; toggle "Bare shins" on to draw the shin-only bare piece (no foot)
            if (low === 'lower_leg' && choice.bare_shin) {
              if (bare[`shin.${side}`]) out.push(kneeUnder(side));
              else if (side === 'r') notes.push(`No bare shin layers for ${pretty(race)} (built before the bare shins option): use Rebuild.`);
            }
            // (a donor's shoes are always its welded, un-decimated pair: `base_url` when its own set shows them stitched / baked)
            // Shoe morph targets (Shoe fit, Toe point, Sole level, Shoe pitch) follow THIS set's sliders when shown, else the donor's own value
            out.push({ key: slot, url: found.base_url ?? found.url, set: found.set, title: found.title, group: 'shoes', morph: amountOf(race, 'shoes') / 100, donor: true,
              ...layerMorphs(race, [...(found.amount_boot_tops != null ? [['boot_tops', found.amount_boot_tops]] : []),
                ...(found.amount_boot_top_fit != null ? [['boot_top_fit', found.amount_boot_top_fit]] : []),
                ...SHOE_MORPH_GROUPS.filter(g => found[`amount_${g}`] != null).map(g => [g, found[`amount_${g}`]])]) });
          } else if (bare[slot]) {
            bareLayer(slot, choice.source !== 'bare');
            if (choice.source !== 'bare') notes.push(`The chosen shoes are not published for ${pretty(race)} at the ${label.toLowerCase()}: barefoot as a fallback.`);
          } else {
            notes.push(`No bare ${low === 'foot' ? 'foot' : 'lower leg'} layers for ${pretty(race)} (built before the shoe joins): use Rebuild.`);
          }
        }
        arms();
      } else if (usable(b) && b.slots.outfit) {
        if (!readOnly && shoesApi() && !shoesInfo(race) && hasLimb('lower_leg')) {
          notes.push(`The outfit of ${pretty(race)} was built before the shoe joins: one layer, no separate shoes. Use Rebuild.`);
        }
        out.push({ key: 'outfit', url: b.slots.outfit, ...own(), group: 'outfit', morph: amountOf(race, 'outfit') / 100, ...shoulderMorph(b, 'outfit', race), own: true });
        arms();
      } else {
        notes.push(`No published outfit build for ${pretty(race)} (${b?.status || 'none'}): showing the bare body as a fallback.`);
        for (const slot of ['torso', 'lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r']) bareLayer(slot, true);
      }
      return { layers: out, notes };
    }
    const armour = build('body_armor');
    if (usable(armour) && armour.slots.torso) {
      out.push({ key: 'torso', url: armour.slots.torso, ...own(), group: 'body', morph: amountOf(race, 'body') / 100, ...shoulderMorph(armour, 'torso', race), own: true,
        // Knee size: the knee cops of a plate set whose torso has the `knee_cop` target
        ...(armour.metrics?.[MORPH_GROUPS.knee_size]?.torso ? layerMorphs(race, [['knee_size']]) : {}) });
    } else {
      bareLayer('torso', true);
      notes.push(`No published body armour build for ${pretty(race)} (${armour?.status || 'none'}): bare torso as a fallback.`);
    }
    const gear = build('right_gauntlet_boot');
    for (const { id, limb } of LIMBS) {
      if (!hasLimb(limb)) continue;
      const choice = donors[id];
      const donor = choice.startsWith('set:') ? choice.slice(4) : null;
      for (const side of ['l', 'r']) {
        const slot = `${limb}.${side}`;
        // Fit glove hands: the own glove of a race that has it on is the hand-fitted variant, under the plain key
        // Fit boot feet: the same for the own boot of a race with legs (the pair lower_leg_footfit.r/.l)
        const variant = limb === 'lower_arm' && fitUsed('hand_fit', race) ? HAND_FIT_SLOTS[slot]
          : limb === 'lower_leg' && fitUsed('foot_fit', race) ? FOOT_FIT_SLOTS[slot] : null;
        const group = limbGroup(serverGroups(race), limb);            // gloves | boots (limbs on a server from before the split)
        const morphGroup = LIMB_MORPH_GROUP[limb];                    // glove_size | boot_tops
        if (choice === 'own' && usable(gear) && gear.slots[slot]) {
          const shown = variant && gear.slots[variant] ? variant : slot;
          const under = underLayer(race, gear, shown, slot);          // a garment-only piece (Stitch): the under-limb piece / the bare limb first
          if (under) out.push(under);
          out.push({ key: slot, url: limbUrl(race, gear, shown), ...own(), group, morph: amountOf(race, group) / 100, own: true,
            ...layerMorphs(race, [...(gear.metrics?.[MORPH_GROUPS[morphGroup]]?.[shown] ? [[morphGroup]] : []),
              ...(limb === 'lower_leg' && gear.metrics?.boot_top_fit?.[shown] ? [['boot_top_fit']] : []),
              ...(limb === 'lower_arm' && gear.metrics?.hand_shape?.[shown] ? [['hand_shape']] : []),
              ...(limb === 'lower_leg' ? SHOE_MORPH_GROUPS.filter(g => gear.metrics?.[MORPH_GROUPS[g]]?.[shown]).map(g => [g]) : [])]) });
          continue;
        }
        const found = donor && donorLayers(limb).length ? (layerLists.get(race).layers.find(l => l.set === donor && l.slot === slot)) : null;
        if (found) {
          // another set's piece: its own Amount; its Slim gloves / Hand shape / Boot tops / Boot top fit / Shoe morph targets follow THIS race's slider when it has one, else the donor's value
          out.push({ key: slot, url: found.base_url ?? found.url, set: found.set, title: found.title, group: null, morph: (found.amount ?? 100) / 100, donor: true,
            ...layerMorphs(race, [...(found[`amount_${morphGroup}`] != null ? [[morphGroup, found[`amount_${morphGroup}`]]] : []),
              ...(limb === 'lower_leg' && found.amount_boot_top_fit != null ? [['boot_top_fit', found.amount_boot_top_fit]] : []),
              ...(limb === 'lower_arm' && found.amount_hand_shape != null ? [['hand_shape', found.amount_hand_shape]] : []),
              ...(limb === 'lower_leg' ? SHOE_MORPH_GROUPS.filter(g => found[`amount_${g}`] != null).map(g => [g, found[`amount_${g}`]]) : [])]) });
        } else {
          bareLayer(slot, choice === 'own');
          if (choice === 'own') notes.push(`No published ${limb === 'lower_arm' ? 'gloves' : 'boots'} for ${pretty(race)}: bare fallback.`);
        }
      }
    }
    return { layers: out, notes };
  }

  // ---- drawing ---------------------------------------------------------------------------------------------
  function setMessage(text) {
    message.hidden = !text;
    message.textContent = text || '';
  }

  function drawControls() {
    const races = raceOrder();
    raceSelect.replaceChildren(...races.map(r => {
      const modules = modulesOf();
      const built = modules.every(m => usable(item?.builds?.[keyOf(r, m)]));
      const fit = item?.fit_scores?.[r];
      const score = fit?.score != null ? ` · inside ${pct(fit.score)}${fit.auto != null ? ` · auto ${fit.auto}` : ''}` : '';
      return h('option', { value: r, text: pretty(r) + score + (built ? '' : ' (not fully built)') });
    }));
    if (races.includes(race)) raceSelect.value = race;
    // sliders: bound to the set, race and epoch they were drawn for; the poll keeps them while one is being dragged
    const groupRowsNow = rowsOf(race);
    const sliderKey = `${item?.id}|${race}|${kind()}|${groupRowsNow.map(([group]) => group).join(',')}|${sliderEpoch}`;
    if (!readOnly && amountBox.dataset.key === sliderKey) {
      if (!dragging) {
        for (const input of amountBox.querySelectorAll('input[type=range]')) {
          input.value = amountOf(race, input.dataset.group);
          input.nextElementSibling.textContent = `${input.value}%`;
        }
      }
      updateMarks();
    } else {
      amountBox.dataset.key = readOnly ? '' : sliderKey;
      const owner = { setId: item?.id, race, epoch: sliderEpoch };
      markRows = [];
      const live = () => !!item && owner.setId === item.id && owner.race === race && owner.epoch === sliderEpoch && host.isCurrent();
      const rows = groupRowsNow.map(([group, label]) => {
        const value = amountOf(race, group);
        const out = h('span', { class: 'val', text: `${value}%` });
        if (readOnly) {
          const approved = approvedAmount(race, group);
          const saved = savedAmount(race, group);
          // (a group the approval is older than, with nothing saved since: its automatic value is not a change; catalog._approved_before)
          const changed = approved != null && approved !== saved
            && !(approvedBefore(item?.decisions?.aligned_approval?.amount?.[race], group) && savedOf(item?.decisions?.amount?.[race], group) == null);
          return h('div', { class: 'amount-row', title: TITLES[group] || '' }, h('label', { text: label }), out, changed ? h('span', { class: 'changed', title: 'The Amount was changed after the approval: approve it again from Aligned', text: `amount changed: now ${saved}%` }) : null);
        }
        const input = h('input', { type: 'range', min: groupMin(group), max: groupMax(group), step: 1, value, 'aria-label': `${label} amount`, title: TITLES[group] || '', dataset: { group, race } });
        input.onpointerdown = () => { dragging = true; };
        input.oninput = () => {
          if (input.disabled || !live()) return;
          setAmount(owner.race, group, +input.value);
          out.textContent = `${input.value}%`;
          applyAmounts();
          updateMarks();
        };
        input.onchange = () => {
          dragging = false;
          // a release on a slider of another race / set (or one disabled while the race changed) never writes
          if (input.disabled || !live()) return;
          saveAmount(owner.setId, owner.race, group, +input.value);
          focusDialog();
        };
        // "auto" (the automatic value is shown) or an "auto" button that deletes the saved value again (DESIGN_PHASE3.md K)
        const mark = h('span', { class: 'auto-mark' });
        const reset = button('auto', () => { if (live()) resetAmount(owner.setId, owner.race, group); focusDialog(); }, 'auto-reset', '');
        markRows.push({ race, group, mark, reset });
        return h('div', { class: 'amount-row' }, h('label', { text: label, title: TITLES[group] || '' }), input, out, mark, reset);
      });
      amountBox.replaceChildren(h('h3', { text: readOnly ? (showingBackup ? 'Original Amount' : (host.tab === 'experiment_a' ? 'Current Amount' : 'Approved Amount')) : 'Amount' }), ...rows);
      updateMarks();
    }
    // pickers
    for (const { id, limb } of LIMBS) {
      const present = hasLimb(limb) && kind() === 'armour';
      pickers[id].node.hidden = !present;
      if (!present) continue;
      const options = [['own', 'Own (this set)'], ...[...new Map(donorLayers(limb).map(l => [l.set, l])).values()]
        .map(l => [`set:${l.set}`, `${l.stage === 'completed' ? '* ' : ''}${l.title} · ${l.stage}`]), ['bare', 'Bare']];
      if (!options.some(([v]) => v === donors[id])) donors[id] = 'own';
      pickers[id].set(options, donors[id]);
    }
    pickBox.hidden = kind() === 'outfit';
    ownButton.disabled = donors.gloves === 'own' && donors.boots === 'own';
    drawShoes();
    drawHands();
    drawMirror();
    drawLimbs();
    for (const key of Object.keys(FITS)) drawFit(key);
    // buttons
    updateApprove();
    rebuildButton.disabled = !!item?.error;
    const aj = item?.aligned_judge;
    judgeButton.disabled = judgeBusy || !!item?.error || !!aj?.pending;
    judgeButton.textContent = aj?.pending ? (aj.state === 'running' ? 'Judging…' : 'Judge queued') : (aj?.done ? 'Re-judge' : 'Auto judge');
  }

  /** The "auto" mark / reset button of every slider row: the automatic value is shown (with what it was measured from), "rebuild for auto"
   *  for a build without the inside curve, or an "auto" button when a value is saved (or moved here). */
  function updateMarks() {
    const rule = item?.auto_rule;
    for (const { race: r, group, mark, reset } of markRows) {
      const entry = autoEntry(r, group);
      const auto = isAuto(r, group);
      const known = autoApi();
      if (group in MORPH_GROUPS && !entry) {
        // Slim gloves has no automatic value (0 = as built); a Boot tops slot without a curve the same: no mark, the reset goes back to 0
        mark.textContent = '';
        mark.classList.remove('missing');
        mark.title = '';
        reset.hidden = auto;
        reset.textContent = NO_AUTO.includes(group) ? 'reset' : 'auto';
        reset.title = `Back to ${DEFAULT_AMOUNT}% (as built)`;
        continue;
      }
      if (group === 'boot_tops') {
        mark.textContent = !known ? '' : auto ? 'auto' : '';
        mark.classList.remove('missing');
        mark.title = !known || !auto ? '' : `Automatic: ${entry.value}% - as built, ${pct(entry.share_at_0)} of the boot above the knee is inside the thigh (${entry.from_slot} needs the most). Move the slider to save your own value.`;
        reset.hidden = !known || auto;
        reset.title = `Back to the automatic value (${entry.value}%)`;
        continue;
      }
      if (group in MORPH_GROUPS && entry) {
        mark.textContent = !known ? '' : auto ? 'auto' : '';
        mark.classList.remove('missing');
        mark.title = !known || !auto ? '' : `Automatic: ${entry.value}% (computed from the mesh vs the base body). Move the slider to save your own value.`;
        reset.hidden = !known || auto;
        reset.textContent = 'auto';
        reset.title = `Back to the automatic value (${entry.value}%)`;
        continue;
      }
      mark.textContent = !known ? '' : auto ? (entry ? 'auto' : 'rebuild for auto') : '';
      mark.classList.toggle('missing', auto && known && !entry);
      mark.title = !known || !auto ? '' : entry
        ? (entry.barefoot ? 'Automatic: barefoot, no shoes to fit' : `Automatic: ${entry.value}% - at Amount 0, ${pct(entry.share_at_0)} of the garment is more than ${rule?.depth_mm ?? '?'} mm inside the body `
          + `(the deepest tenth up to ${entry.p90_at_0} mm; ${entry.from_slot} needs the most). The auto value is the smallest Amount with at most ${pct(rule?.share ?? 0)} inside. Move the slider to save your own value.`)
        : 'This build has no inside curve: rebuild the set to get an automatic Amount';
      reset.hidden = !known || auto;
      reset.title = entry ? `Back to the automatic Amount (${entry.value}%)` : `Back to the default (${DEFAULT_AMOUNT}%): rebuild for an automatic Amount`;
    }
  }

  /** The Shoes box of the shown race: join and source dropdowns (Aligned) or the approved choice as text (Completed). */
  function drawShoes() {
    const info = shoesInfo(race);
    const choice = info ? shoeChoice(race) : null;
    shoeBox.hidden = !info || !choice;
    if (!info || !choice) return;
    const donorTitle = source => (layerLists.get(race)?.layers || []).find(l => `set:${l.set}` === source)?.title ?? null;
    if (readOnly) {
      const saved = info.saved;
      const changed = saved && (saved.join !== choice.join || saved.source !== choice.source || !!saved.bare_shin !== !!choice.bare_shin);
      shoeText.replaceChildren(h('span', { text: shoesText(choice, donorTitle(choice.source)) }),
        changed ? h('span', { class: 'changed', title: 'The shoes were changed after the approval: approve it again from Aligned', text: ` shoes changed: now ${shoesText(saved, donorTitle(saved.source))}` }) : '');
      return;
    }
    joinPicker.set(Object.entries(SHOE_JOINS).filter(([join]) => info.joins[join]?.outfit).map(([join, j]) => [join, j.label]), choice.join);
    const options = [...(info.joins[choice.join].own ? [['own', 'Own (this set)']] : []),
      ...shoeDonors(race, choice.join).map(l => [`set:${l.set}`, `${l.stage === 'completed' ? '* ' : ''}${l.title} · ${l.stage}`]), ['bare', 'Barefoot']];
    shoePicker.set(options, choice.source);
    const showBareShin = choice.join === 'knee' && choice.source.startsWith('set:');
    bareShinLabel.hidden = !showBareShin;
    bareShinInput.checked = !!choice.bare_shin;
    bareShinInput.disabled = shoesAllBusy;
    const auto = info.auto;
    const isAuto = auto.join === choice.join && auto.source === choice.source && !choice.bare_shin;
    autoButton.disabled = shoesAllBusy || (isAuto && !info.saved && !shoePicks[race]);
    autoButton.title = `Back to the automatic choice: ${shoesText(auto)}${auto.reason ? ` (${auto.reason})` : ''}`;
    const shoeRaces = raceOrder().filter(r => !!shoesInfo(r));
    shoesAllButton.hidden = shoeRaces.length <= 1;
    shoesAllButton.disabled = shoesAllBusy || !!item?.error;
    shoesAllButton.textContent = shoesAllBusy ? 'Applying...' : 'All';
    shoesAllButton.title = `Apply ${shoesText(choice, donorTitle(choice.source))} to all ${shoeRaces.length} races with shoes`;
    autoHint.textContent = `Auto: ${shoesText(auto)}${isAuto ? ' (shown)' : ''}${auto.reason ? ` - ${auto.reason}` : ''}`;
    autoHint.title = auto.reason || '';
  }

  /** The Hands box of the shown race: the Game hands checkbox and the join (Aligned) or the approved choice as text (Completed). */
  function drawHands() {
    const info = handsInfo(race);
    const choice = info ? handChoice(race) : null;
    const align = alignInfo(race);
    handBox.hidden = (!info || !choice) && !align;
    for (const node of [gameLabel, handJoinPicker.node, handFromPicker.node, handHint, handText]) node.hidden = !info || !choice;
    drawAlign(align);
    if (!info || !choice) return;
    if (readOnly) {
      const now = info.choice;
      const changed = info.frozen && (now.join !== info.frozen.join || now.game !== info.frozen.game || (now.from ?? null) !== (info.frozen.from ?? null));
      handText.replaceChildren(h('span', { text: handsText(choice) }),
        changed ? h('span', { class: 'changed', title: 'The hands were changed after the approval: approve it again from Aligned', text: ` hands changed: now ${handsText(now)}` }) : '');
      return;
    }
    const form = handForm(race);
    const auto = info.auto;
    gameInput.checked = form.game;
    gameLabel.title = gameInput.title = form.game
      ? `The game's ${choice.join === 'elbow' ? 'forearms and hands (from the elbow)' : 'hands (from the wrist; the outfit\'s own forearms)'}. Untick for the outfit's own fitted arm ends`
      : 'The outfit\'s own fitted forearms and hands. Tick for the game\'s hands';
    handJoinPicker.set([['auto', `Auto (${HAND_JOINS[auto.join]})`], ...Object.entries(HAND_JOINS)], form.join, { disabled: !form.game });
    handJoinPicker.select.title = auto.reason ? `Auto: ${HAND_JOINS[auto.join]} - ${auto.reason}` : '';
    // Arm ends from: only for a build that has the reflections, and only while the outfit's own arm ends are shown (not the game forearms)
    const sides = handFromSides(race);
    handFromPicker.node.hidden = !sides.length || (form.game && choice.join === 'elbow');   // (after the box-wide un-hide above)
    handFromPicker.set([['own', HAND_FROM.own], ...sides.map(side => [side, HAND_FROM[side]])], form.from && sides.includes(form.from) ? form.from : 'own');
    const missing = form.game && choice.join === 'wrist' && !info.bare_hands;
    handHint.textContent = missing ? 'The bare layers of this race have no hands (built before the hand joins): rebuild them.'
      : !form.game ? 'The outfit\'s own arm ends (the join only matters with Game hands).'
        : `Auto: ${HAND_JOINS[auto.join]}${auto.reason ? ` - ${auto.reason}` : ''}`;
    handHint.title = auto.reason || '';
  }

  /** The Glove hands / Boot feet box of the shown race: the Fit checkbox (Aligned) or the approved value as text (Completed). No box without the
   * control: a race without a gauntlet build, and for the boots a race without legs. */
  function drawFit(key) {
    const w = FITS[key];
    const { input, label, text, hint, box } = fitUi[key];
    const info = fitInfo(key, race);
    box.hidden = !info;
    if (!info) return;
    const detail = fitDetail(key, info);
    const own = donors[w.gear] === 'own';
    const how = key === 'hand_fit' ? `Bends the glove's hand ${detail ?? ''}${detail ? ' ' : ''}at the wrist to line up with the body's hand`
      : `Moves, turns and lengthens the boot's foot about the ankle to cover the body's foot${detail ? ` (${detail})` : ''}`;
    const scope = own ? '' : ` (not applied while another set's ${w.gear} are chosen in the ${w.gear[0].toUpperCase()}${w.gear.slice(1)} dropdown)`;
    const rebuild = `rebuild to get the ${w.pieces}`;
    if (readOnly) {
      const frozen = info.frozen;
      const changed = frozen != null && (info.on !== frozen);
      text.replaceChildren(h('span', { text: frozen ? `${w.control}: on${detail ? `, ${detail}` : ''}` : `${w.control}: off` }),
        changed ? h('span', { class: 'changed', title: `The ${w.short.toLowerCase()} was changed after the approval: approve it again from Aligned`, text: ` changed: now ${info.on ? 'on' : 'off'}` }) : '');
      hint.textContent = '';
      return;
    }
    const on = fitOn(key, race);
    input.checked = on;
    input.disabled = !info.available && !on;
    const tip = info.available ? `${how}${scope}` : info.reason || rebuild;
    label.title = input.title = on && !info.available ? `On, but ${info.reason || `the published ${w.gear} have no ${w.pair}`}: untick it or rebuild` : tip;
    label.classList.toggle('off', input.disabled);
    hint.textContent = !info.available ? (on ? `On, but ${info.reason || `the published ${w.gear} have no ${w.pair}`} (untick it, or rebuild)` : info.reason || rebuild)
      : `${how}${scope}.`;
  }

  /** Why Approve is not possible right now, or null: decisions, stage, every unit of every race built, and the composition on screen complete. */
  /** The Mirror box of the shown race: None / Left / Right + centre snap and a status line (Aligned), the approved choice as text (Completed),
   *  "Mirrored in 3D" for a unit whose layer build is mirrored already. */
  function drawMirror() {
    const m = mirrorInfo(race);
    const words = c => {
      if (!c) return 'None';
      if (c.side) return `${MIRROR_SIDES[c.side]} (centre snap ${(+c.snap).toFixed(1)}%)`;
      const parts = [];
      if (c.legs) parts.push(`Legs: ${MIRROR_SIDES[c.legs]}`);
      if (c.arms) parts.push(`Arms: ${MIRROR_SIDES[c.arms]}`);
      return parts.join(' + ') + (c.legs ? ` (centre snap ${(+c.snap).toFixed(1)}%)` : '');
    };
    mirrorBox.hidden = !m;
    if (!m) return;
    if (!m.possible) {
      mirrorBox.hidden = !m.in_3d;
      for (const node of [mirrorPicker.node, mirrorLegsPicker.node, mirrorArmsPicker.node, snapRow, mirrorHint]) node.hidden = true;
      mirrorText.hidden = false;
      mirrorText.replaceChildren(h('span', { title: 'This unit\'s layers were built mirrored (the 3D tab\'s Mirror choice): Back to 3D changes it', text: `Mirrored in 3D: ${words(m.in_3d)}` }));
      return;
    }
    if (readOnly) {
      const frozen = m.frozen || null;
      mirrorBox.hidden = !frozen && !m.choice;
      mirrorText.replaceChildren(h('span', { text: `Mirror: ${words(frozen)}` }),
        m.frozen != null && !sameMirror(frozen, m.choice)
          ? h('span', { class: 'changed', title: 'Changed after the approval: approve it again from Aligned', text: ` changed: now ${words(m.choice)}` }) : '');
      return;
    }
    for (const node of [mirrorPicker.node, mirrorHint]) node.hidden = false;
    mirrorText.hidden = true;
    const choice = mirrorChoice(race);
    const whole = choice?.side ?? 'none';
    mirrorPicker.set(Object.entries(MIRROR_SIDES), whole);
    mirrorLegsPicker.node.hidden = whole !== 'none';
    mirrorArmsPicker.node.hidden = whole !== 'none';
    mirrorLegsPicker.set(Object.entries(MIRROR_SIDES), choice?.legs ?? 'none');
    mirrorArmsPicker.set(Object.entries(MIRROR_SIDES), choice?.arms ?? 'none');
    snapRow.hidden = !(choice && (choice.side || choice.legs));
    snapInput.max = m.snap_max ?? 3;
    snapInput.step = m.snap_step ?? 0.1;
    if (choice && document.activeElement !== snapInput) snapInput.value = choice.snap;
    snapOut.textContent = `${(+snapInput.value).toFixed(1)}%`;
    const saved = sameMirror(choice, m.choice);
    mirrorHint.className = 'hint' + (choice && saved && !m.shown && m.status === 'failed' ? ' warn-text' : '');
    mirrorHint.textContent = !choice ? ''
      : !saved ? 'Saving...'
      : m.shown ? `Mirrored layers shown (${words(choice)})${m.status === 'outdated' ? '; being made again with the current mirror code' : ''}`
      : mirrorBusy(race) ? 'Mirroring... The unmirrored build is shown meanwhile.'
      : m.status === 'failed' ? `Mirroring failed${m.error ? `: ${m.error}` : ''}. The unmirrored build is shown; pick the side again to retry, or None.`
      : m.status === 'waiting' ? 'The layers of this race are not built yet: they are mirrored when they are.'
      : `The mirror build is ${m.status || 'not made'}: the unmirrored build is shown.`;
  }

  /** The Stitch menu and the Decimate controls of the shown race's limb pieces (Aligned), the approved choices as text (Completed). */
  function drawLimbs() {
    const s = stitchInfo(race), d = decInfo(race);
    const b = build(LIMB_MODULE[kind()]);
    // no box for a race whose unit has no limb piece (a gnome's outfit, an outfit built before the shoe joins) and no choice
    const pieces = !usable(b) || LIMB_SLOT_NAMES[kind()].some(name => name in b.slots);
    const any = (!!s || !!d) && (pieces || (s && s.method !== 'weld') || !!d?.choice);
    limbBox.hidden = !any;
    if (!any) {
      stitchPicker.node.hidden = stitchHint.hidden = true;
      return;
    }
    const what = kind() === 'outfit' ? 'Shoes' : 'Gloves and boots';
    limbTitle.textContent = `${what}: stitch and decimate`;
    const words = method => STITCH_LABELS[method] || method;
    if (readOnly) {
      const frozen = s?.frozen ? s.frozen.method : 'weld';
      stitchText.hidden = !s || (frozen === 'weld' && s.method === 'weld');
      if (s) {
        stitchText.replaceChildren(h('span', { text: `Stitch: ${words(frozen)}` }),
          s.frozen != null && s.method !== frozen ? h('span', { class: 'changed', title: 'Changed after the approval: approve it again from Aligned', text: ` changed: now ${words(s.method)}` }) : '');
      }
      const baked = d?.frozen || null;
      decText.hidden = !d || (!baked && !d.choice);
      if (d) {
        decText.replaceChildren(h('span', { text: `Decimate: ${decimateText(baked)}` }),
          d.frozen != null && !sameDec(baked ?? decOff(race), decSaved(race)) ? h('span', { class: 'changed', title: 'Changed after the approval: approve it again from Aligned', text: ` changed: now ${decimateText(d.choice)}` }) : '');
      }
      limbBox.hidden = stitchText.hidden && decText.hidden;
      return;
    }
    // ---- Stitch: beside the Shoes Join menu of an outfit, else at the top of this box
    stitchPicker.node.hidden = stitchHint.hidden = !s;
    if (kind() === 'outfit' && !shoeBox.hidden) {
      if (stitchPicker.node.parentNode !== shoeBox) joinPicker.node.after(stitchPicker.node, stitchHint);
    } else if (stitchPicker.node.parentNode !== limbBox) limbTitle.after(stitchPicker.node, stitchHint);
    if (s) {
      const method = stitchOf(race);
      const available = s.available || ['weld'];
      const built = ['published', 'stale'].includes(s.status);
      // (user 2026-12-12: "they just look the same"): a method that changes nothing on this race's pieces says so in the menu itself
      // (`item.stitch_same[race][method]` = [pieces it changes nothing on, pieces], from the pack's slot notes)
      const same = m => {
        const [none, all] = item?.stitch_same?.[race]?.[m] || [0, 0];
        return !none ? '' : none >= all ? ' (same as Current)' : ` (changes ${all - none} of ${all} pieces)`;
      };
      stitchPicker.set((s.methods || Object.keys(STITCH_LABELS)).map(m => [m, words(m) + (available.includes(m) ? same(m) : built || !s.status ? ' (none)' : packBusy(race) ? ' (building...)' : ' (not built)')]), method);
      const where = queueText(s.queue);
      const noOp = Object.entries(s.no_op || {}).map(([slot, why]) => `${slot}: ${why}`);
      stitchHint.className = 'hint' + (method !== 'weld' && method === s.method && !s.shown && ['failed', 'cancelled', 'damaged'].includes(s.status) ? ' warn-text' : '');
      stitchHint.title = noOp.join('\n');
      stitchHint.textContent = method === 'weld' ? ''
        : method !== s.method ? 'Saving...'
        : s.shown && noOp.length && noOp.length >= (s.slots || []).length ? `${words(method)}: the same pieces as Current for this race, it changes nothing here (hover for why)${s.status === 'stale' ? ' (stale: use Rebuild)' : ''}`
        : s.shown ? `${words(method)} pieces shown${s.status === 'stale' ? ' (stale: use Rebuild)' : ''}${noOp.length ? `. No change for ${Object.keys(s.no_op).join(', ')} (hover for why)` : ''}`
        : stitchBusy(race) ? `Building the stitch pieces...${where ? ` (${where})` : ''} The current pieces are shown meanwhile.`
        : s.status === 'failed' ? `The stitch pieces failed to build${s.error ? `: ${s.error}` : ''}. The current pieces are shown; pick Current, or use Rebuild.`
        : built || !s.status ? `This set has no ${words(method).toLowerCase()} pieces for this race: the current pieces are shown.`
        : `The stitch pieces are ${s.status || 'not built'}: the current pieces are shown. Use Rebuild.`;
    }
    // ---- Decimate
    for (const node of [ratioRow, distRow, skinLabel, bakeButton, decHint]) node.hidden = !d;
    if (!d) return;
    const form = decForm(race);
    const on = form.ratio < 1;
    ratioInput.min = d.min_ratio ?? MIN_RATIO;
    if (document.activeElement !== ratioInput) ratioInput.value = form.ratio;
    if (document.activeElement !== distInput) distInput.value = form.distance_mm == null ? DISTANCE_MAX + DISTANCE_STEP : Math.min(DISTANCE_MAX, form.distance_mm);
    skinInput.checked = !!form.skin_only;
    ratioOut.textContent = on ? (+form.ratio).toFixed(2) : 'off';
    distOut.textContent = form.distance_mm == null ? 'all' : `${form.distance_mm} mm`;
    distRow.classList.toggle('off', !on);
    skinLabel.classList.toggle('off', !on);
    distInput.disabled = skinInput.disabled = !on;
    const dirty = decDirty(race);
    const failed = !dirty && !!d.choice && !d.shown && d.status === 'failed';
    bakeButton.textContent = dirty && !on ? 'Remove bake' : failed ? 'Bake again' : 'Bake';
    bakeButton.disabled = !(dirty || failed);
    bakeButton.title = dirty ? (on ? 'Save these Decimate settings and bake them into the pieces (a few seconds)' : 'Back to the pieces as built: the saved Decimate settings are removed')
      : failed ? 'Try the bake again' : on ? 'These settings are baked' : 'Move the Decimate slider below 1 first';
    const faces = stats => { const all = Object.values(stats || {}); return all.length ? `${all.reduce((n, x) => n + (x?.facesBefore ?? 0), 0).toLocaleString('en-US')} -> ${all.reduce((n, x) => n + (x?.facesAfter ?? 0), 0).toLocaleString('en-US')} faces` : ''; };
    decHint.className = 'hint' + (failed ? ' warn-text' : '');
    decHint.textContent = dirty
      ? (on ? `Preview, not baked${preview?.race === race && preview.key === previewKey(race) ? `: ${preview.before.toLocaleString('en-US')} -> ${preview.after.toLocaleString('en-US')} faces` : previewing ? ': decimating...' : ''}. Bake to keep it (Approve is off until then).`
        : 'Preview: the pieces as built. "Remove bake" saves that (Approve is off until then).')
      : !d.choice ? ''
      : d.shown ? `Baked${faces(d.stats) ? `: ${faces(d.stats)}` : ''} (${decimateText(d.choice)})`
      : bakeBusy(race) ? 'Baking... The un-decimated pieces are shown meanwhile.'
      : d.status === 'failed' ? `The bake failed${d.error ? `: ${d.error}` : ''}. The un-decimated pieces are shown.`
      : d.status === 'waiting' ? 'The build these pieces come from is not published yet: they are baked when it is.'
      : d.status === 'no_limbs' ? 'This build has no limb pieces to decimate.'
      : `The bake is ${d.status || 'not made'}: the un-decimated pieces are shown.`;
  }

  /** The Align arms by hand checkbox and its status line of the shown race (Aligned), the approved value as text (Completed). */
  function drawAlign(align) {
    for (const node of [alignLabel, alignHint, alignText]) node.hidden = !align;
    if (!align) return;
    const offsets = a => Object.entries(a.arm_fit || {}).filter(([, n]) => n.mode === 'hand' && !n.hand_fallback && Array.isArray(n.hand_offset_mm))
      .map(([side, n]) => `${side} hand ${Math.round(n.hand_offset_mm[0])} -> ${Math.round(n.hand_offset_mm[1])} mm`).join(', ');
    const fallback = a => Object.entries(a.arm_fit || {}).filter(([, n]) => n.hand_fallback).map(([side, n]) => `${side} arm fitted the normal way (${n.hand_fallback})`).join('; ');
    if (readOnly) {
      const frozen = align.frozen ?? align.on;
      alignText.hidden = !frozen && !align.on;
      alignText.replaceChildren(h('span', { text: `Arms aligned by hand: ${frozen ? 'yes' : 'no'}` }),
        align.frozen != null && align.on !== align.frozen
          ? h('span', { class: 'changed', title: 'Changed after the approval: approve it again from Aligned', text: ` changed: now ${align.on ? 'on' : 'off'}` }) : '');
      return;
    }
    const on = alignOn(race);
    alignInput.checked = on;
    const where = queueText(align.queue);
    alignHint.className = 'hint' + (on && align.on && !align.shown && ['failed', 'cancelled', 'damaged'].includes(align.status) ? ' warn-text' : '');
    alignHint.textContent = !on ? ''
      : !align.on ? 'Saving...'
      : align.shown ? `Hand-aligned arms shown${align.status === 'stale' ? ' (stale: use Rebuild)' : ''}${offsets(align) ? `: ${offsets(align)}` : ''}${fallback(align) ? `. ${fallback(align)}` : ''}`
      : alignBusy(race) ? `Building hand-aligned arms...${where ? ` (${where})` : ''} The normal build is shown meanwhile.`
      : align.status === 'failed' ? `The hand-aligned build failed${align.error ? `: ${align.error}` : ''}. The normal build is shown; untick, or use Rebuild.`
      : `The hand-aligned build is ${align.status || 'not built'}: the normal build is shown. Use Rebuild.`;
  }

  function approveBlock({ ignoreApproving = false } = {}) {
    if (!item) return 'Loading...';
    if (item.error) return `Decisions unreadable: ${item.error}`;
    if ((item.stage ?? card.stage) !== 'aligned') return 'The set is not in Aligned';
    const unbuilt = allUnitBuilds().filter(([, b]) => !usable(b) || !b.build_id);
    if (unbuilt.length) return `Every layer build must be published first: ${unbuilt.map(([key, b]) => `${key} (${b?.status || 'none'})`).join(', ')}`;
    const noBare = raceList().filter(r => !bareBuildId(r));
    if (noBare.length) return `No bare layers for ${noBare.map(pretty).join(', ')}: build them first`;
    for (const [key, w] of Object.entries(FITS)) {
      const noFit = raceList().filter(r => fitInfo(key, r) && fitOn(key, r) && !fitInfo(key, r).available);
      if (noFit.length) return `${w.control} is on for ${noFit.map(pretty).join(', ')}, but its published ${w.gear} have no ${w.pair}: rebuild, or untick it`;
    }
    const noHands = raceList().filter(r => handChoice(r)?.game && handChoice(r).join === 'wrist' && !handsInfo(r).bare_hands);
    if (noHands.length) return `Game hands at the wrist for ${noHands.map(pretty).join(', ')}, but the bare layers have no hands: rebuild them, or untick Game hands`;
    const noAlign = raceList().filter(r => alignInfo(r) && alignOn(r) && !(alignInfo(r).on && alignInfo(r).shown));
    if (noAlign.length) return `Align arms by hand is on for ${noAlign.map(pretty).join(', ')}, but its hand-aligned layers are not built yet: wait for the build, or untick it`;
    const noMirror = raceList().filter(r => mirrorChoice(r) && !(sameMirror(mirrorChoice(r), mirrorInfo(r).choice) && mirrorInfo(r).shown));
    if (noMirror.length) return `Mirror is on for ${noMirror.map(pretty).join(', ')}, but its mirrored layers are not made yet: wait for them, or set Mirror to None`;
    const noStitch = raceList().filter(r => stitchInfo(r) && stitchOf(r) !== 'weld' && !(stitchOf(r) === stitchInfo(r).method && stitchInfo(r).shown));
    if (noStitch.length) return `Stitch is not Current for ${noStitch.map(pretty).join(', ')}, but its stitch pieces are not shown (not built yet, or none): wait for them, or pick Current`;
    const savingStitch = raceList().filter(r => stitchInfo(r) && stitchOf(r) !== stitchInfo(r).method);
    if (savingStitch.length) return `The Stitch method of ${savingStitch.map(pretty).join(', ')} is being saved`;
    const notBaked = raceList().filter(decDirty);
    if (notBaked.length) return `The Decimate settings of ${notBaked.map(pretty).join(', ')} are not baked: Bake them, or move the sliders back`;
    const noBake = raceList().filter(r => decInfo(r)?.choice && !decInfo(r).shown);
    if (noBake.length) return `Decimate is on for ${noBake.map(pretty).join(', ')}, but its bake is not made yet: wait for it, or set the ratio to 1 and Remove bake`;
    if (approving && !ignoreApproving) return 'Approving...';
    if (!composition.ok) return composition.reason;
    return null;
  }

  function updateApprove() {
    if (readOnly) return;
    const block = approveBlock();
    approveButton.disabled = !!block;
    approveButton.title = block || 'Approve the Amounts of every race (A)';
  }

  function drawNotes(extra = lastExtra) {
    lastExtra = extra;
    const nodes = notice.map(text => h('div', { class: 'warn error', text }));
    nodes.push(...rebuilt.map(text => h('div', { class: 'warn', text })));
    if (!composition.ok && !composition.loading && !readOnly) nodes.push(h('div', { class: 'warn error', text: `Approve is off: ${composition.reason}` }));
    nodes.push(...extra.map(text => h('div', { class: 'warn', text })));
    if (item?.rebuild) nodes.push(h('div', { class: 'layer-row', text: rebuildText(item.rebuild) }));
    for (const f of failures) nodes.push(h('div', { class: 'warn error', text: `Not loaded: ${f.key} (${f.url}): ${f.error}` }));
    for (const entry of composed) {
      const info = infoByKey[entry.key];
      const failed = failures.some(f => f.key === entry.key);
      nodes.push(h('div', { class: 'layer-row slot' + (failed ? ' failed' : '') },
        h('b', { text: entry.key }), h('span', { text: `${entry.title} · ${failed ? 'NOT LOADED' : info ? `${info.faces.toLocaleString('en-US')} faces` : '...'}${entry.donor ? ' · donor' : ''}` })));
    }
    for (const module of modulesOf()) {
      const b = build(module);
      const lines = [];
      if (!b) { nodes.push(h('div', { class: 'warn', text: `${pretty(module)}: no build` })); continue; }
      lines.push(`${pretty(module)}: ${b.status}${b.build_id ? ' · ' + b.build_id : ''}`);
      const ps = b.post_select;                       // tools/tripo_pipeline/post_select.py: label edits -> split / align / fit at this LOD
      if (ps?.edits?.faces) lines.push(`label edits: ${ps.edits.faces} faces`);
      if (ps?.status === 'running' && ['running', 'starting'].includes(b.task?.state)) lines.push(`post-select: ${ps.step || 'running'}`);
      for (const w of ps?.warnings || []) nodes.push(h('div', { class: 'warn', text: `${pretty(module)}: post-select: ${w}` }));
      if (b.status === 'stale') {
        const why = b.stale_reason && b.stale_reason !== 'code or inputs changed since the build' ? b.stale_reason : 'built with older layer code';
        const where = queueText(b.queue);
        nodes.push(h('div', { class: 'warn', text: `${pretty(module)}: ${why}. ${where ? `Rebuild ${where}.` : taskActive(b) ? 'Rebuilding.' : 'Not queued: use Rebuild.'}` }));
      }
      if (b.status === 'failed') nodes.push(h('div', { class: 'warn error', text: `${pretty(module)}: build failed${b.error ? ' - ' + b.error : ''}` }));
      if (b.task && b.task.state !== 'failed') lines.push(`rebuild ${b.task.state}${b.queue?.state === 'queued' ? ` #${b.queue.position}/${b.queue.of}` : ''}${b.task.elapsed != null ? ` ${Math.round(b.task.elapsed)}s` : ''}`);
      if (b.task?.state === 'stalled') nodes.push(h('div', { class: 'warn error', text: `${pretty(module)}: the build is stalled (Queue tab: Kill & retry)` }));
      if (b.task?.state === 'failed' && b.status !== 'failed') {
        nodes.push(h('div', { class: 'warn error', text: `${pretty(module)}: rebuild failed${b.task.error || b.error ? ' - ' + (b.task.error || b.error) : ''}; the older build is still shown` }));
      }
      nodes.push(h('div', { class: 'layer-row' }, lines.join(' · ')));
      for (const warning of b.warnings || []) nodes.push(h('div', { class: 'warn', text: `${pretty(module)}: ${warning}` }));
      const metrics = metricsText(b.metrics);
      if (metrics) nodes.push(h('div', { class: 'layer-row' + (b.metrics?.wall_crossings_left > 0 ? ' warn-text' : ''), text: metrics }));
    }
    if (shoeChoice(race)) {
      const c = shoeChoice(race);
      const title = (layerLists.get(race)?.layers || []).find(l => `set:${l.set}` === c.source)?.title ?? null;
      nodes.push(h('div', { class: 'layer-row', title: shoesInfo(race)?.auto?.reason || '', text: `Shoes: ${shoesText(c, title)}${shoesInfo(race)?.saved || shoePicks[race] ? '' : ' (auto)'}` }));
    }
    if (handChoice(race)) {
      const form = readOnly ? null : handForm(race);
      nodes.push(h('div', { class: 'layer-row', title: handsInfo(race)?.auto?.reason || '', text: `Hands: ${handsText(handChoice(race))}${form && form.join === 'auto' ? ' (auto join)' : ''}` }));
    } else if (kind() === 'outfit' && !readOnly && handsApi() && usable(build('outfit')) && !build('outfit')?.metrics?.hands) {
      nodes.push(h('div', { class: 'layer-row', text: 'Hands: the outfit\'s own (built before the hand joins: rebuild for hand joins)' }));
    }
    for (const [key, w] of Object.entries(FITS)) {
      if (!fitUsed(key, race)) continue;
      const detail = fitDetail(key, fitInfo(key, race));
      nodes.push(h('div', { class: 'layer-row', title: `${w.own} of this set are the ${w.pair} ${w.slots}`, text: `${w.short}: on${detail ? `, ${detail}` : ''}` }));
    }
    const bareState = bareInfo(race);
    if (bareState) {
      const text = `Bare layers of ${pretty(race)}: ${bareState.status}${bareState.build_id ? ' · ' + bareState.build_id : ''}${bareState.task ? ` · ${bareState.task.state}` : ''}`;
      if (bareState.status === 'stale') {
        const where = queueText(bareState.queue);
        nodes.push(h('div', { class: 'warn', text: `${text}: built with older layer code. ${where ? `Rebuild ${where}.` : 'Not queued: use Rebuild.'}` }));
      }
      else if (bareState.status === 'failed' || bareState.task?.state === 'failed') nodes.push(h('div', { class: 'warn error', text: `${text}: rebuild failed${bareState.error ? ' - ' + bareState.error : ''}` }));
      else nodes.push(h('div', { class: 'layer-row', text }));
    }
    for (const r of raceList().filter(r => r !== race && bareInfo(r)?.status === 'stale')) {
      const where = queueText(bareInfo(r)?.queue);
      nodes.push(h('div', { class: 'warn', text: `Bare layers of ${pretty(r)}: stale: built with older layer code. ${where ? `Rebuild ${where}.` : 'Not queued: select that race and use Rebuild, or Rebuild stale in the Queue tab.'}` }));
    }
    if (item?.aligned_judge) {
      const aj = item.aligned_judge;
      if (aj.pending) {
        nodes.push(h('div', { class: 'warn', text: `Auto judging: ${aj.step || aj.state || 'queued'}` }));
      } else if (aj.state === 'failed') {
        nodes.push(h('div', { class: 'warn', text: `Auto judging failed: ${aj.error || 'see Queue tab'}` }));
      } else if (aj.done) {
        const flagged = aj.needs_manual_review || [];
        const rinfo = aj.races?.[race];
        const summary = rinfo ? `${pretty(race)}: ${rinfo.action}${rinfo.join ? ` (${rinfo.join})` : ''}${rinfo.reason ? ` — ${rinfo.reason}` : ''}` : 'done';
        nodes.push(h('div', { class: 'layer-row', text: `Auto judged: ${summary}` }));
        if (flagged.length) {
          nodes.push(h('div', { class: 'warn', text: 'Needs manual review: ' + flagged.map(f => `${pretty(f.race)} (${f.reason})`).join('; ') }));
        }
      }
    }
    if (item?.not_converted?.length) nodes.push(h('div', { class: 'layer-row', text: 'Not converted: ' + item.not_converted.map(n => pretty(n.race)).join(', ') }));
    notes.replaceChildren(h('h3', { text: 'Layers' }), ...nodes);
  }

  /** Show (or hide) the outline of every bare layer of the shown race; the viewer ignores the same urls again. */
  function applyOutline() {
    // (the bare foot.* layers are the feet of the lower_leg.* layers again: one outline is enough)
    viewer.setOutline(outlineOn && race ? Object.entries(bareOf(race)).filter(([slot]) => !slot.startsWith('foot.') && !slot.startsWith('hand.')).map(([, url]) => url) : []);
  }

  function applyAmounts() {
    for (const entry of composed) {
      // (a layer with extra morphs: this race's slider when it has one, else the weight the layer was composed with - a donor's own)
      let extra;
      if (entry.morphGroups) {
        extra = {};
        for (const [group, own] of Object.entries(entry.morphGroups)) {
          const value = hasGroup(race, group) ? amountOf(race, group) : own;
          if (typeof value === 'number') extra[MORPH_GROUPS[group]] = morphWeight(group, value);
        }
        if (!Object.keys(extra).length) extra = undefined;
      }
      if (entry.group) viewer.setLayerMorph(entry.key, amountOf(race, entry.group) / 100, entry.shoulders ? amountOf(race, 'shoulders') / 100 : null, extra);
      else if (extra) viewer.setLayerMorph(entry.key, entry.morph, null, extra);
    }
  }

  /** The list of other sets' pieces is needed for an armour set in Aligned, for an outfit with the Shoes control, and in Completed when the
   *  approved shoes are another set's; otherwise the item already carries the bare layers of its races. */
  const listWanted = r => (kind() === 'outfit' ? (readOnly ? String(approvedShoes(r)?.source ?? '').startsWith('set:') : !!shoesInfo(r)) : !readOnly)
    || !item.bare?.[r];
  /** What a race's list depends on in this item: its units' build ids and states, its bare build and bare urls (a rebuild changes them). */
  const raceSig = r => JSON.stringify([modulesOf().map(m => { const b = item?.builds?.[keyOf(r, m)]; return [b?.build_id ?? null, b?.status ?? null]; }),
    item?.bare_builds?.[r]?.build_id ?? null, Object.values(item?.bare?.[r] || {})]);
  const listCurrent = r => layerLists.has(r) && !!listState.get(r) && !listState.get(r).stale && listState.get(r).sig === raceSig(r);
  /** Every kept list is out of date (a save or a rebuild of this set): read again when next needed, drawn meanwhile. */
  const invalidateLists = () => { for (const st of listState.values()) st.stale = true; };

  /** Read race r's list (one request at a time per race); resolves true when it changed. `quiet`: no toast (background). */
  function fetchList(r, { quiet = false } = {}) {
    const st = listState.get(r);
    if (st?.pending) return st.pending;
    const sig = raceSig(r);
    const pending = api.layers(r).then(data => {
      const changed = JSON.stringify(layerLists.get(r) ?? null) !== JSON.stringify(data);
      layerLists.set(r, data);
      listState.set(r, { sig, stale: false, pending: null });
      return changed;
    }, error => {
      listState.set(r, { ...(listState.get(r) || { sig: null }), stale: true, pending: null });
      if (!quiet) toast(`Layers not available: ${error.message}`);
      if (!layerLists.has(r)) { layerLists.set(r, { race: r, bare: {}, layers: [] }); return true; }
      return false;
    });
    listState.set(r, { ...(st || { sig: null, stale: true }), pending });
    return pending;
  }

  /**
   * Make race r's list usable. With no list read yet it waits for it; a kept list that is out of date is used at once and read again
   * behind it, and `onChange` runs when the fresh one differs.
   */
  async function ensureLayers(r, { quiet = false, onChange = null } = {}) {
    if (!listWanted(r) || listCurrent(r)) return;
    if (layerLists.has(r) && listState.has(r)) {
      fetchList(r, { quiet: true }).then(changed => { if (changed && onChange) onChange(); });
      return;
    }
    await fetchList(r, { quiet });
  }

  /** In the background: every race's list in parallel, then the GLBs of every race's own and bare layers, nearest races first, 3 at a time. */
  async function prefetchAll() {
    const mine = ++prefetchGen;
    if (!item || !host.isCurrent()) return;
    const order = raceOrder();
    await Promise.all(order.filter(r => r !== race && listWanted(r) && !listCurrent(r)).map(r => fetchList(r, { quiet: true }).catch(() => {})));
    if (mine !== prefetchGen || !host.isCurrent()) return;
    const here = Math.max(0, order.indexOf(race));
    const near = [...order].sort((a, b) => Math.abs(order.indexOf(a) - here) - Math.abs(order.indexOf(b) - here));
    const urls = [];
    for (const r of near) {
      for (const layer of computeLayers(r, r === race ? donors : { gloves: 'own', boots: 'own' }).layers) urls.push(layer.url);
      // the shown race: every own piece too (the other Shoes / Hands Join's, user 2026-12-12), so switching a Join needs no download
      if (r === race) for (const m of modulesOf()) for (const url of Object.values(item?.builds?.[keyOf(r, m)]?.slots || {})) urls.push(url);
      for (const [slot, url] of Object.entries(bareOf(r))) if (!slot.startsWith('foot.') && !slot.startsWith('hand.')) urls.push(url);    // the Base outline
    }
    const todo = [...new Set(urls)].filter(url => url && !hasGlb(url));
    const worker = async () => {
      while (todo.length && mine === prefetchGen && host.isCurrent()) await fetchGlb(todo.shift()).catch(() => {});
    };
    await Promise.all(Array.from({ length: PREFETCH_PARALLEL }, worker));
  }

  /** The composition is approvable when nothing failed to load and the bare head plus every own slot of the set is on screen. */
  function judge(layers, result) {
    if (result.failed.length) return { ok: false, reason: `a layer did not load (${result.failed.map(f => f.key).join(', ')})` };
    const missing = ['head', ...ownSlots()].filter(slot => {
      const entry = layers.find(l => l.key === slot);
      return !entry || (slot !== 'head' && !entry.own) || result.info[slot]?.url !== entry.url;
    });
    // the shoes may be another set's or bare, and the arm ends own or bare, but all must be on screen (own ones from this set)
    missing.push(...armSlots().filter(([slot, source]) => {
      const entry = layers.find(l => l.key === slot);
      return !entry || (source === 'own' && !entry.own) || result.info[slot]?.url !== entry.url;
    }).map(([slot]) => slot));
    missing.push(...shoeSlots().filter(slot => {
      const entry = layers.find(l => l.key === slot);
      return !entry || result.info[slot]?.url !== entry.url;
    }));
    return missing.length ? { ok: false, reason: `required layers not shown: ${missing.join(', ')} (own pieces of this set and the bare head)` } : { ok: true };
  }

  async function render({ relative = false, first = false } = {}) {
    const mine = ++renderSeq;
    generation++;
    composition = { ok: false, loading: true, reason: 'Loading layers...' };
    failures = [];
    drawControls();
    if (!race) { composition = { ok: false, reason: 'No race to show' }; updateApprove(); setMessage('No race to show'); return; }
    // Decimate sliders that differ from the bake and have no preview yet (the race was switched, the pieces changed): make it, then draw again
    if (!readOnly && decDirty(race) && decForm(race).ratio < 1 && preview?.key !== previewKey(race) && !previewTimer && !previewing) schedulePreview(0);
    const { layers, notes: extra } = computeLayers();
    composed = layers;
    if (!layers.length) {
      viewer.clear();
      infoByKey = {};
      composition = { ok: false, reason: `no layers for ${pretty(race)}` };
      updateApprove();
      setMessage(`No layers for ${pretty(race)}`);
      drawNotes(extra);
      return;
    }
    if (!viewer.hasModel) setMessage('Loading...');
    const result = await viewer.compose(layers, { reframe: first, relative });
    if (mine !== renderSeq || !host.isCurrent() || !result.applied) return;
    infoByKey = result.info;
    failures = result.failed;
    composition = judge(layers, result);
    setMessage(result.failed.length ? `Not loaded: ${result.failed.map(f => `${f.key} (${f.error})`).join(', ')}` : null);
    applyAmounts();
    applyOutline();
    drawNotes(extra);
    updateApprove();
  }

  async function selectRace(next) {
    if (!next || next === race) return;
    const keepNeon = neonChosen();
    race = next;
    generation++;
    // synchronously, before any await: the sliders on screen belong to the old race and must not save into the new one
    sliderEpoch++;
    for (const input of amountBox.querySelectorAll('input')) input.disabled = true;
    composition = { ok: false, loading: true, reason: 'Loading layers...' };
    updateApprove();
    carry.race = race;
    storage.set('aligned.race', race);
    donors.gloves = donors.boots = 'own';
    if (backupAvailable()) {                        // the version list belongs to a race: an iteration goes back to Current
      chosen = keepNeon ? neonFinal(entriesOf(next))?.id ?? CURRENT : CURRENT;      // Neon's finished version stays chosen from race to race
      if (!showingBackup) item = chosenItem();
      updateCompareBar();
      loadVersions();
    }
    // a kept list (even an out-of-date one, read again behind it) draws at once; only a race never read waits for its list
    await ensureLayers(race, { onChange: () => { if (host.isCurrent() && race === next) render(); } });
    if (host.isCurrent() && race === next) {
      render({ relative: true });
      prefetchOtherVersion(next);
    }
  }

  // ---- Experiment A before/after backup comparison ----------------------------------------------------------
  const backupAvailable = () => !!(readOnly && liveItem?.backup?.available);

  // ---- every iteration (versions.js): the list of the shown race ---------------------------------------------
  const entriesOf = r => versions?.races?.[r] || [];
  const chosenEntry = () => entriesOf(race).find(e => e.id === chosen) ?? null;
  /** The item of the chosen version: the live item, or an iteration laid over the original (needs the backup item). */
  const chosenItem = () => { const entry = chosenEntry(); return entry && backupItem ? versionItem(liveItem, backupItem, race, entry) : liveItem; };
  const neonChosen = () => { const neon = neonFinal(entriesOf(race)); return !!neon && chosen === neon.id; };
  const neonShown = () => !showingBackup && neonChosen();
  const showNeon = () => { const neon = neonFinal(entriesOf(race)); if (neon) pickVersion(neon.id); };
  const shownKey = () => (showingBackup ? ORIGINAL : chosen);
  const drawVersions = () => versionList.draw(backupAvailable() && (versions || versionsNote) ? entriesOf(race) : null, shownKey(), versionsNote);

  async function loadVersions() {
    if (!backupAvailable()) return;
    try {
      versions = await fetchVersions(liveItem.name);
      versionsNote = '';
    } catch (error) {
      versionsNote = `Version list not loaded: ${error.message}`;
    }
    if (host.isCurrent()) updateCompareBar();
  }

  async function pickVersion(key) {
    if (key !== ORIGINAL) chosen = key;
    await setBackupView(key === ORIGINAL);
  }

  function updateModalBadges() {
    const entry = chosenEntry();
    const extra = showingBackup ? [badge('Original (before)', 'warn', `Viewing backup snapshot ${liveItem?.backup?.name || ''}`)]
      : entry ? [badge(`Showing ${entryText(entry)}`, 'info', entry.note)]
        : backupAvailable() && versions ? [badge('Showing Current (live)', 'info', 'The version that is live now')] : [];
    modal.setBadges([badge(card.stage || (readOnly ? 'completed' : 'aligned')), ...extra, ...(card.badges || []).map(b => badge(b.text, b.tone, b.title))]);
  }

  function updateCompareBar() {
    const on = backupAvailable();
    compareBar.hidden = !on;
    if (!on) return;
    neonBtn.hidden = !neonFinal(entriesOf(race));
    neonBtn.classList.toggle('on', neonShown());
    neonBtn.setAttribute('aria-pressed', String(neonShown()));
    const mainShown = !showingBackup && !neonShown();
    currentBtn.classList.toggle('on', mainShown);
    backupBtn.classList.toggle('on', showingBackup);
    backupBtn.classList.toggle('backup-on', showingBackup);
    currentBtn.setAttribute('aria-pressed', String(mainShown));
    backupBtn.setAttribute('aria-pressed', String(showingBackup));
    const entry = chosenEntry();
    const name = entry ? entryName(entry) : 'Current';
    const mainEntry = neonChosen() ? null : entry;                  // Neon's finished version has its own button
    currentBtn.textContent = mainEntry ? name : 'Current';
    currentBtn.title = `Show ${mainEntry ? entryText(mainEntry) : 'the live version'}${neonChosen() ? '' : ' (B)'}`;
    shortcutHint.textContent = `Hold Space: Amount 0. B: toggle ${name} / Original.${neonBtn.hidden ? '' : ' N: toggle Neon / Current.'}${versions ? ' Up / Down or [ ]: other versions.' : ''} F: feet side view (Shift+F: other side). G: reset view.`;
    drawVersions();
    updateModalBadges();
  }

  function ensureBackupItem() {
    if (backupItem) return Promise.resolve(backupItem);
    if (!backupAvailable()) return Promise.resolve(null);
    if (!backupPromise) {
      backupPromise = api.item(card.id, { backup: 1 }).then(data => {
        backupItem = data;
        return data;
      }, error => {
        backupPromise = null;
        throw error;
      });
    }
    return backupPromise;
  }

  /** Pre-fetch the inactive version's GLBs for race `r` so pressing B or clicking Current/Backup swaps instantaneously. */
  function prefetchOtherVersion(r) {
    if (!backupAvailable() || !r) return;
    const other = showingBackup ? chosenItem() : backupItem;
    if (!other) return;
    for (const m of modulesOf()) {
      for (const url of Object.values(other.builds?.[keyOf(r, m)]?.slots || {})) {
        if (url && !hasGlb(url)) fetchGlb(url).catch(() => {});
      }
    }
  }

  async function setBackupView(wantBackup) {
    if (!backupAvailable()) return;
    wantBackup = !!wantBackup;
    const mine = ++viewSeq;
    if ((wantBackup || chosen !== CURRENT) && !backupItem) {          // an iteration is laid over the original too
      backupBtn.disabled = true;
      status.textContent = 'Loading backup...';
      try {
        await ensureBackupItem();
      } catch (error) {
        toast(`Backup not available: ${error.message}`);
        if (mine === viewSeq) { chosen = CURRENT; updateCompareBar(); }
        return;
      } finally {
        backupBtn.disabled = false;
        status.textContent = '';
      }
      if (!host.isCurrent() || mine !== viewSeq) return;
    }
    showingBackup = wantBackup;
    item = showingBackup ? backupItem : chosenItem();
    updateCompareBar();
    status.textContent = 'Loading version...';
    await render({ relative: false, first: false });       // preserve exact camera orbit / zoom / pan!
    if (mine === viewSeq) status.textContent = '';
    prefetchOtherVersion(race);
    focusDialog();
  }

  async function refreshLive() {
    if (!backupAvailable()) return;
    refreshLiveBtn.disabled = true;
    status.textContent = 'Reloading...';
    try {
      const fresh = await api.item(card.id, { refresh: 1 });
      if (!host.isCurrent()) return;
      liveItem = fresh;
      await loadVersions();
      if (!chosenEntry()) chosen = CURRENT;
      if (!showingBackup) {
        item = chosenItem();
        updateCompareBar();
        await render({ relative: false, first: false });   // preserve camera!
      }
      prefetchOtherVersion(race);
      toast('Reloaded latest Experiment A files', { ms: 2000 });
    } catch (error) {
      toast(`Reload failed: ${error.message}`);
    } finally {
      refreshLiveBtn.disabled = false;
      status.textContent = '';
      focusDialog();
    }
  }

  // ---- saving ----------------------------------------------------------------------------------------------
  const enqueue = fn => { writes = writes.catch(() => {}).then(fn); return writes; };

  function saveAmount(setId, r, group, value) {
    enqueue(async () => {
      const result = await api.amount({ id: setId, race: r, group, value, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      // the server's own map when it sends one (the first Gloves / Boots save also turns an older `limbs` value into the two)
      if (result?.amount && typeof result.amount === 'object') item.decisions.amount = result.amount;
      else item.decisions.amount = { ...(item.decisions.amount || {}), [r]: { ...(item.decisions.amount?.[r] || {}), [group]: value } };
      if (host.isCurrent() && item.id === setId && race === r) updateMarks();
    }).catch(async error => {
      if (!error.conflict) toast(`Amount not saved: ${error.message}`);
      await reload();
    });
  }

  /** Delete the saved Amount of a race and group: the automatic one is shown at once and the deletion saved in the background (value null). */
  function resetAmount(setId, r, group) {
    if (readOnly || !item || item.id !== setId) return;
    const forget = () => {
      if (amounts[r]) delete amounts[r][group];
      const groups = { ...(item.decisions.amount?.[r] || {}) };
      if (groups.limbs != null && (group === 'gloves' || group === 'boots')) {   // like the server: the old value stays with the other one
        const other = group === 'gloves' ? 'boots' : 'gloves';
        if (groups[other] == null) groups[other] = groups.limbs;
        delete groups.limbs;
      }
      delete groups[group];
      item.decisions.amount = { ...(item.decisions.amount || {}), [r]: groups };
    };
    forget();
    enqueue(async () => {
      const result = await api.amount({ id: setId, race: r, group, value: null, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (item.id !== setId) return;
      forget();                                       // (an earlier queued save of this slider wrote its value into the item meanwhile)
      if (result?.auto && item.auto_amount) item.auto_amount[r] = result.auto;
      if (host.isCurrent() && race === r) { drawControls(); applyAmounts(); }
    }).catch(async error => {
      if (!error.conflict) toast(`Amount not reset: ${error.message}`);
      await reload();
    });
    drawControls();
    applyAmounts();
  }

  /** Show a shoe choice for the shown race now and save it in the background (like an Amount: one write at a time, with the rev). */
  function pickShoes(next) {
    if (readOnly || !shoesInfo(race)) return;
    const choice = usableChoice(race, next);
    const owner = { setId: item.id, race };
    shoePicks[race] = choice;
    enqueue(async () => {
      const result = await api.shoes({ id: owner.setId, race: owner.race, ...choice, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.shoes) item.decisions.shoes = result.shoes;
      if (result?.amount && typeof result.amount === 'object') {
        item.decisions.amount = result.amount;
        if (amounts[owner.race]) {
          for (const g of ['shoes', 'boot_tops', 'boot_top_fit', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch']) delete amounts[owner.race][g];
        }
      }
      if (result?.auto_amount && item.id === owner.setId && item.auto_amount) item.auto_amount[owner.race] = result.auto_amount;
      if (result?.state && item.id === owner.setId) item.shoes[owner.race] = result.state;
      if (Array.isArray(result?.amount_groups) && item.id === owner.setId && item.amount_groups) item.amount_groups[owner.race] = result.amount_groups;
      // a poll that reloaded the item while this was being saved showed the older choice again: draw the saved one
      if (host.isCurrent() && item.id === owner.setId && race === owner.race) { drawControls(); applyAmounts(); if (!shoePicks[owner.race]) render(); }
    }).catch(async error => {
      if (!error.conflict) toast(`Shoes not saved: ${error.message}`);
      await reload();
    });
    render();
  }

  /** Show a Hands choice ({join: auto | wrist | elbow, game[, from: right | left]}) for the shown race now and save it in the background (the default clears the saved one). */
  function pickHands(next) {
    if (readOnly || !handsInfo(race)) return;
    const owner = { setId: item.id, race };
    const form = { join: next.join, game: !!next.game, ...(next.from && next.from !== 'own' ? { from: next.from } : {}) };
    handPicks[race] = form;
    const isDefault = form.join === 'auto' && form.game && !form.from;
    enqueue(async () => {
      const result = await api.hands({ id: owner.setId, race: owner.race, join: isDefault ? null : form.join, game: form.game, from: form.from ?? 'own', rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.hands) item.decisions.hands = result.hands;
      if (result?.state && item.id === owner.setId && item.hands) item.hands[owner.race] = result.state;
      if (handPicks[owner.race] === form) delete handPicks[owner.race];          // saved: the item says the same now
      if (host.isCurrent() && race === owner.race) drawControls();
    }).catch(async error => {
      if (!error.conflict) toast(`Hands not saved: ${error.message}`);
      await reload();
    });
    render();
  }

  /** Show the Align arms by hand choice of the shown race now and save it in the background; the reload that follows shows the build it asks
   *  for (the hand-aligned one when it is published, else the normal one while the server builds it: watch() polls until then). */
  function pickAlign(on) {
    if (readOnly || !alignInfo(race)) return;
    const owner = { setId: item.id, race };
    alignPicks[race] = on;
    drawControls();
    enqueue(async () => {
      const result = await api.handAlign({ id: owner.setId, race: owner.race, on, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.build === 'queued' || result?.build === 'retried') toast('Building hand-aligned arms for this race...', { ms: 2500 });
      if (host.isCurrent() && item.id === owner.setId) await reload({ quiet: true });   // the builds of the unit are the chosen ones now
    }).catch(async error => {
      if (!error.conflict) toast(`Align arms by hand not saved: ${error.message}`);
      await reload();
    });
  }

  /** Show the Mirror choice ({side, snap} | null) of the shown race now and save it in the background; the reload that follows shows the build it
   *  asks for (the mirror build when it is published, else the unmirrored one while it is made: watch() polls until then). */
  function pickMirror(choice) {
    const m = mirrorInfo(race);
    if (readOnly || !m || !m.possible) return;
    const owner = { setId: item.id, race };
    mirrorPicks[race] = choice;
    drawControls();
    enqueue(async () => {
      const result = await api.alignedMirror({
        id: owner.setId, race: owner.race,
        side: choice?.side || 'none',
        ...(choice?.legs ? { legs: choice.legs } : {}),
        ...(choice?.arms ? { arms: choice.arms } : {}),
        ...(choice ? { snap: choice.snap } : {}),
        rev: item.rev,
      });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.build === 'queued' || result?.build === 'building') toast('Mirroring this race...', { ms: 2000 });
      if (host.isCurrent() && item.id === owner.setId) await reload({ quiet: true });   // the build of the unit is the chosen one now
    }).catch(async error => {
      if (!error.conflict) toast(`Mirror not saved: ${error.message}`);
      await reload();
    });
  }

  /** Save the Stitch method of the shown race's limb pieces in the background; the reload that follows shows the pieces it asks for (that
   *  method's from the unit's stitch pack, else the current ones while the server builds the pack: watch() polls until then). */
  function pickStitch(method) {
    if (readOnly || !stitchInfo(race) || !(method in STITCH_LABELS)) return;
    const owner = { setId: item.id, race };
    stitchPicks[race] = method;
    drawControls();
    enqueue(async () => {
      const result = await api.stitch({ id: owner.setId, race: owner.race, method, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      invalidateLists();                              // (the lists carry this set's limb pieces)
      if (result?.build === 'queued' || result?.build === 'retried') toast('Building the stitch pieces for this race...', { ms: 2500 });
      if (host.isCurrent() && item.id === owner.setId) await reload({ quiet: true });   // the limb pieces of the unit are the chosen ones now
    }).catch(async error => {
      if (!error.conflict) toast(`Stitch not saved: ${error.message}`);
      await reload();
    });
  }

  /** A Decimate slider / the Skin only box of the shown race moved: keep the form, say so, and preview it (debounced). Nothing is saved. */
  function moveDecimate() {
    if (readOnly || !decInfo(race)) return;
    const ratio = Math.round(+ratioInput.value * 100) / 100;
    const mm = +distInput.value;
    const form = { ratio, distance_mm: mm > DISTANCE_MAX ? null : mm, skin_only: skinInput.checked };
    if (sameDec(form, decSaved(race))) delete decForms[race];
    else decForms[race] = form;
    generation++;                                     // (what is shown is not what Approve was clicked on any more)
    drawLimbs();
    updateApprove();
    schedulePreview();
  }

  function schedulePreview(ms = 150) {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => { previewTimer = null; updatePreview(); }, ms);
  }

  const revoke = urls => { for (const url of urls) if (blobUrls.delete(url)) URL.revokeObjectURL(url); };

  async function parsedGlb(url) {
    if (!parsedGlbs.has(url)) {
      const glb = parseGlb(await fetchGlb(url));
      parsedGlbs.set(url, glb);
      while (parsedGlbs.size > 16) parsedGlbs.delete(parsedGlbs.keys().next().value);
    }
    return parsedGlbs.get(url);
  }

  async function ringsOf(url) {
    if (!bareRings.has(url)) {
      const rings = ringFromBareCap(parseGlb(await fetchGlb(url)).prims);
      bareRings.set(url, rings);
      while (bareRings.size > 32) bareRings.delete(bareRings.keys().next().value);
    }
    return bareRings.get(url);
  }

  /** Make the live preview of the shown race's Decimate sliders (the code and options of the bake: decimate_bake.mjs optionsOf) and draw it. */
  async function updatePreview() {
    const r = race;
    const mine = ++previewSeq;
    const info = decInfo(r);
    if (readOnly || !info || !host.isCurrent()) return;
    const form = decForm(r);
    if (!decDirty(r) || !(form.ratio < 1)) { render(); return; }      // (back at the bake, or off: the item's / the un-decimated pieces)
    const key = previewKey(r);
    if (preview?.key === key) { render(); return; }
    previewing = true;
    drawLimbs();
    const urls = {};
    let before = 0, after = 0;
    try {
      for (const [slot, url] of Object.entries(info.source_slots || {})) {
        const glb = await parsedGlb(url);
        const bareUrl = bareOf(r)[bareSlotFor(slot)];
        const rings = bareUrl ? await ringsOf(bareUrl) : [];
        await new Promise(resolve => setTimeout(resolve));           // (let the page breathe between pieces)
        if (mine !== previewSeq || !host.isCurrent()) { revoke(Object.values(urls)); return; }
        const done = decimateGlb(glb, { ratio: form.ratio, maxDistance: form.distance_mm == null ? Infinity : form.distance_mm / 1000, skinOnly: !!form.skin_only, rings });
        before += done.stats.facesBefore;
        after += done.stats.facesAfter;
        if (done.glb === glb) urls[slot] = url;                        // (nothing to collapse: the piece itself)
        else {
          urls[slot] = URL.createObjectURL(new Blob([writeGlb(done.glb)], { type: 'model/gltf-binary' }));
          blobUrls.add(urls[slot]);
        }
      }
    } catch (error) {
      revoke(Object.values(urls));
      if (mine === previewSeq) { previewing = false; toast(`Decimate preview failed: ${error.message}`); drawLimbs(); }
      return;
    }
    if (mine !== previewSeq || !host.isCurrent()) { revoke(Object.values(urls)); return; }
    const old = preview;
    preview = { key, race: r, urls, before, after };
    previewing = false;
    if (old) setTimeout(() => revoke(Object.values(old.urls).filter(url => !Object.values(preview?.urls || {}).includes(url))), 15000);   // (the viewer may still be reading them)
    if (race === r) render();
  }

  /** Bake: save the Decimate sliders of the shown race (ratio 1 = remove the choice) and have the server bake them; the reload that follows
   *  shows the bake when it is published (watch() polls until then; the un-decimated pieces meanwhile). */
  function bakeDecimate() {
    const d = decInfo(race);
    if (readOnly || !d) return;
    const owner = { setId: item.id, race };
    const form = { ...decForm(race) };
    bakeButton.disabled = true;
    enqueue(async () => {
      const result = await api.decimate({ id: owner.setId, race: owner.race, ratio: form.ratio, distance_mm: form.distance_mm ?? null, skin_only: !!form.skin_only, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      invalidateLists();
      if (decForms[owner.race] && sameDec(decForms[owner.race], form)) delete decForms[owner.race];   // saved: the item says the same now
      if (result?.bake === 'queued' || result?.bake === 'building') toast('Baking the decimated pieces...', { ms: 2000 });
      if (host.isCurrent() && item.id === owner.setId) await reload({ quiet: true });
    }).catch(async error => {
      if (!error.conflict) toast(`Decimate not baked: ${error.message}`);
      await reload();
    });
    focusDialog();
  }

  /** Show the Fit glove hands / Fit boot feet choice (`key`) of the shown race now and save it in the background (one write at a time, with the rev). */
  function pickFit(key, on) {
    const info = fitInfo(key, race);
    if (readOnly || !info) return;
    const owner = { setId: item.id, race };
    fitPicks[key][race] = on;
    enqueue(async () => {
      const result = await api[FITS[key].call]({ id: owner.setId, race: owner.race, on, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.[key]) item.decisions[key] = result[key];
      if (result?.state && item.id === owner.setId && item[key]) item[key][owner.race] = result.state;
      if (fitPicks[key][owner.race] === on) delete fitPicks[key][owner.race];     // saved: the item says the same now
    }).catch(async error => {
      if (!error.conflict) toast(`${FITS[key].short} not saved: ${error.message}`);
      await reload();
    });
    render();
  }

  /** Back to the builder's automatic choice: the saved choice is cleared. */
  function autoShoes() {
    const info = shoesInfo(race);
    if (readOnly || !info) return;
    const owner = { setId: item.id, race };
    shoePicks[race] = { join: info.auto.join, source: info.auto.source };
    enqueue(async () => {
      const result = await api.shoes({ id: owner.setId, race: owner.race, join: null, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      if (result?.shoes) item.decisions.shoes = result.shoes;
      if (result?.state && item.id === owner.setId) { item.shoes[owner.race] = result.state; delete shoePicks[owner.race]; }
      if (Array.isArray(result?.amount_groups) && item.id === owner.setId && item.amount_groups) item.amount_groups[owner.race] = result.amount_groups;
      if (host.isCurrent() && race === owner.race) drawControls();
    }).catch(async error => {
      if (!error.conflict) toast(`Shoes not saved: ${error.message}`);
      await reload();
    });
    render();
    focusDialog();
  }

  /** Apply the shown race's shoe join and source (own, barefoot, or donor outfit) to every race that supports it (single batch write). */
  function allShoes() {
    const info0 = shoesInfo(race);
    const choice = info0 ? shoeChoice(race) : null;
    if (readOnly || !info0 || !choice || shoesAllBusy) return;
    const setId = item.id;
    const targets = raceOrder().filter(r => !!shoesInfo(r));
    if (!targets.length) return;
    const donorTitle = (layerLists.get(race)?.layers || []).find(l => `set:${l.set}` === choice.source)?.title ?? null;
    const label = shoesText(choice, donorTitle);
    shoesAllBusy = true;
    drawShoes();
    enqueue(async () => {
      try {
        if (item.id !== setId) return;
        const result = await api.shoes({ id: setId, all: true, join: choice.join, source: choice.source, ...(choice.bare_shin ? { bare_shin: true } : {}), rev: item.rev });
        if (typeof result?.rev === 'number') item.rev = result.rev;
        if (result?.shoes) item.decisions.shoes = result.shoes;
        if (result?.amount && typeof result.amount === 'object') {
          item.decisions.amount = result.amount;
          for (const r of result?.applied || []) {
            if (amounts[r]) {
              for (const g of ['shoes', 'boot_tops', 'boot_top_fit', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch']) delete amounts[r][g];
            }
          }
        }
        if (item.id === setId && result?.auto_amount && item.auto_amount) {
          for (const [r, auto] of Object.entries(result.auto_amount)) if (auto) item.auto_amount[r] = auto;
        }
        if (item.id === setId && result?.states) {
          for (const [r, state] of Object.entries(result.states)) {
            if (state) item.shoes[r] = state;
            shoePicks[r] = state?.choice ?? choice;
          }
          if (result?.amount_groups && item.amount_groups) {
            for (const [r, grps] of Object.entries(result.amount_groups)) {
              if (Array.isArray(grps)) item.amount_groups[r] = grps;
            }
          }
        }
        const applied = (result?.applied || []).length;
        const skipped = (result?.skipped || []).map(pretty);
        const skipText = skipped.length ? ` (skipped ${skipped.join(', ')})` : '';
        toast(`Shoes set to ${label} on ${applied} race${applied === 1 ? '' : 's'}${skipText}`, { ms: 4000 });
      } finally {
        shoesAllBusy = false;
        if (host.isCurrent() && item.id === setId) { drawControls(); applyAmounts(); render(); }
      }
    }).catch(async error => {
      shoesAllBusy = false;
      if (!error.conflict) toast(`Shoes not applied to all races: ${error.message}`);
      await reload();
    });
    focusDialog();
  }

  async function reload({ quiet = false } = {}) {
    try {
      const fresh = await api.item(card.id);
      if (!host.isCurrent()) return;
      if (backupAvailable()) {                             // keep Original / the chosen iteration on screen
        noteRebuilt(liveItem, fresh);
        liveItem = fresh;
        item = showingBackup ? backupItem : chosenItem();
      } else {
        noteRebuilt(item, fresh);
        item = fresh;
      }
      generation++;
      for (const key of Object.keys(amounts)) delete amounts[key];   // the saved values are the truth again
      for (const key of Object.keys(shoePicks)) delete shoePicks[key];
      for (const key of Object.keys(handPicks)) delete handPicks[key];
      for (const key of Object.keys(alignPicks)) delete alignPicks[key];
      for (const key of Object.keys(mirrorPicks)) delete mirrorPicks[key];
      for (const key of Object.keys(stitchPicks)) delete stitchPicks[key];
      // (the Decimate sliders are NOT saved values: a form that differs from the saved choice stays a preview; one that is the same goes)
      for (const key of Object.keys(decForms)) if (!decInfo(key) || sameDec(decForms[key], decSaved(key))) delete decForms[key];
      for (const picks of Object.values(fitPicks)) for (const key of Object.keys(picks)) delete picks[key];
      if (!raceList().includes(race)) race = raceOrder()[0] ?? null;
      // a race whose builds changed has a new raceSig: its kept list is read again (the shown one now, the others in prefetchAll)
      const shown = race;
      if (race) await ensureLayers(race, { quiet, onChange: () => { if (host.isCurrent() && race === shown) render(); } });
      if (!host.isCurrent()) return;
      await render();
      watch();
      prefetchAll();                                   // rebuilt pieces of the other races (new urls) and their lists
    } catch (error) {
      if (!quiet) toast(`Reload failed: ${error.message}`);
    }
  }

  /** A published build id that differs from the one on screen (a rebuild finished): say so, the composition re-reads the new files. */
  function noteRebuilt(before, after) {
    if (!before) return;
    const changes = [];
    const compare = (label, old, now) => {
      if (old?.build_id && now?.build_id && old.build_id !== now.build_id && ['published', 'stale'].includes(now.status ?? 'published')) {
        changes.push(`${label}: rebuilt ${old.build_id} -> ${now.build_id}`);
      }
    };
    for (const [key, b] of Object.entries(after?.builds || {})) compare(key, before.builds?.[key], b);
    for (const [r, b] of Object.entries(after?.bare_builds || {})) compare(`bare ${r}`, before.bare_builds?.[r], b);
    if (changes.length) { rebuilt = changes; toast('Layers rebuilt: the viewer shows the new build', { ms: 2500 }); }
  }

  /**
   * Poll the item while ANY build of this set (or its bare layers) has a task that is queued, running or stalled, or a status of
   * queued / building. The top-level status alone stays "published" while a rebuild of an older build runs.
   */
  function watch() {
    const all = [...Object.values(item?.builds || {}), ...Object.values(item?.bare_builds || {})];
    const aligning = raceList().some(alignBusy);          // a hand-aligned variant build on its way (not in item.builds until it is published)
    const mirroring = raceList().some(mirrorBusy);        // a mirror build on its way (seconds; not in item.builds until it is published)
    const stitching = raceList().some(stitchBusy);        // a chosen Stitch method whose pack is on its way (its limb slots are not in item.builds until it is published)
    const baking = raceList().some(bakeBusy);             // a Decimate bake on its way (seconds)
    const judging = !!item?.aligned_judge?.pending;       // automatic visual judging queued or running
    const busy = all.some(buildBusy) || aligning || mirroring || stitching || baking || judging;
    const stalled = all.some(b => b?.task?.state === 'stalled') || raceList().some(r => alignInfo(r)?.on && alignInfo(r).task?.state === 'stalled');
    if (!holding) status.textContent = busy ? (stalled ? 'Layer build stalled...' : all.some(buildBusy) ? 'Building layers...' : aligning ? 'Building hand-aligned arms...' : mirroring ? 'Mirroring...' : stitching ? 'Building the stitch pieces...' : baking ? 'Baking...' : `Auto judging (${item?.aligned_judge?.step || item?.aligned_judge?.state || 'queued'})...`) : '';
    if (busy && !timer) timer = setInterval(() => reload({ quiet: true }), 2500);
    if (!busy && timer) { clearInterval(timer); timer = null; }
  }

  // ---- verbs -------------------------------------------------------------------------------------------------
  async function queueAutoJudge() {
    if (judgeBusy || !item) return;
    judgeBusy = true;
    judgeButton.disabled = true;
    try {
      const res = await api.queuePost({ op: 'aligned_judge', id: item.id, force: !!item.aligned_judge?.done });
      toast(res.already_open ? 'Auto judging is already queued or running for this set' : 'Queued automatic visual judging (Gemini 4 Neon Medium)', { ms: 5000 });
    } catch (error) {
      toast(`Auto judging failed: ${error.message}`, { ms: 7000 });
    } finally {
      judgeBusy = false;
    }
    refresh().catch(() => {});
    await reload({ quiet: true });
  }

  async function rebuild() {
    notice = [];
    invalidateLists();
    try {
      await api.action(item.id, 'rebuild', { rev: item.rev, args: { race } });
      toast(`Rebuilding ${pretty(race)}`);
    } catch (error) {
      if (!error.conflict) toast(`Rebuild failed: ${error.message}`);
    }
    refresh().catch(() => {});
    await reload();
  }

  async function sendBack() {
    const open = { race, paint: true };
    let result;
    try {
      result = await api.action(item.id, 'unapprove', { rev: item.rev, args: { to: '3d' }, quiet: true });
    } catch (error) {
      if (error.code === 'busy') toast('Back to 3D: this set is busy (being written by another process); try again in a moment', { ms: 15000 });
      else if (error.conflict) toast(error.stale ? 'Changed elsewhere; reloaded' : error.message);
      else toast(`Back to 3D failed: ${error.message}`);
      refresh().catch(() => {});
      await reload();
      return;
    }
    // user 2026-12-10: no waiting for the state to be read again and no 3D modal popping up minutes later: close this dialog at once, the
    // tabs update in the background, and the 3D modal (on the race shown here, in Paint mode; main.js host.openIn handoff) opens only on the click
    cardSettled(host.tab, card.id, result);          // the card leaves this tab at once (user 2026-12-11), not when the state was read again
    if (host.isCurrent()) modal.close();
    toast('Sent back to 3D: paint, then approve again (only what changed is built again)',
      { action: { label: 'Open in 3D', run: () => host.openIn?.('3d', open) }, ms: 20000 });
    refresh().catch(() => {});
  }

  /** The Amount of every race the set needs, as the server stores it: {race: {outfit, shoes} | {body, gloves, boots}} (every group of the
   *  kind, also for a race that shows no shoes slider; `shoes` only for a server that knows the group; no `boots` for a race without legs;
   *  + `shoulders` / `glove_size` / `boot_tops` for a race that has them: the server's `amount_groups`). */
  function amountMap() {
    return Object.fromEntries(raceList().map(r => [r, Object.fromEntries(sentGroups(r).map(group => [group, amountOf(r, group)]))]));
  }

  /** The shoe choice of every race that has shoe joins, as shown: {race: {join, source}} (null for a server without the Shoes control). */
  function shoesMap() {
    return shoesApi() ? Object.fromEntries(raceList().filter(r => shoesInfo(r)).map(r => [r, { ...shoeChoice(r) }])) : null;
  }

  /** The hands choice of every race with the hand joins, as shown: {race: {join: wrist | elbow, game[, from]}} (null for a server without the Hands box). */
  function handsMap() {
    return handsApi() ? Object.fromEntries(raceList().filter(r => handsInfo(r)).map(r => [r, { ...handChoice(r) }])) : null;
  }

  /** The Align arms by hand value of every race with the checkbox, as shown: {race: true | false} (null for a set / server without it). */
  function alignMap() {
    const races = raceList().filter(r => alignInfo(r));
    return races.length ? Object.fromEntries(races.map(r => [r, alignOn(r)])) : null;
  }

  /** The Mirror in Aligned choice of every race with the control, as shown: {race: {side, snap} | null} (null for a set / server without it). */
  function mirrorMap() {
    const races = raceList().filter(r => mirrorInfo(r)?.possible);
    return races.length ? Object.fromEntries(races.map(r => [r, mirrorChoice(r) ? { ...mirrorChoice(r) } : null])) : null;
  }

  /** The Stitch method of every race with the menu, as shown: {race: weld | strip | socket | garment} (null for a set / server without it). */
  function stitchMap() {
    const races = raceList().filter(r => stitchInfo(r));
    return races.length ? Object.fromEntries(races.map(r => [r, stitchOf(r)])) : null;
  }

  /** The Decimate settings of every race with the controls, as shown (= baked: Approve is off otherwise): {race: {ratio, distance_mm, skin_only} | null}. */
  function decimateMap() {
    const races = raceList().filter(r => decInfo(r));
    return races.length ? Object.fromEntries(races.map(r => { const f = decForm(r); return [r, f.ratio < 1 ? { ratio: f.ratio, distance_mm: f.distance_mm ?? null, skin_only: !!f.skin_only } : null]; })) : null;
  }

  /** The Fit glove hands / Fit boot feet value (`key`) of every race with the control, as shown: {race: true | false} (null for a server without it). */
  function fitMap(key) {
    return fitApi(key) ? Object.fromEntries(raceList().filter(r => fitInfo(key, r)).map(r => [r, fitOn(key, r)])) : null;
  }

  /** What changed between the ids sent and the ones the reloaded item shows (build per unit, bare build per race). */
  function describeChanges(sent, now) {
    const lines = [];
    for (const [key, id] of Object.entries(sent.builds)) {
      if (now.builds[key] !== id) lines.push(`${key}: build ${id ?? 'none'} -> ${now.builds[key] ?? 'none'}`);
    }
    for (const [r, id] of Object.entries(sent.bare)) {
      if (now.bare[r] !== id) lines.push(`bare ${pretty(r)}: build ${id ?? 'none'} -> ${now.bare[r] ?? 'none'}`);
    }
    return lines;
  }

  /** The server refused with a 409 (changed / stale / rev): nothing was approved. Reload, say what changed, stay on the set. */
  async function explainRefusal(sent, error) {
    await writes.catch(() => {});
    await reload();
    if (!host.isCurrent()) return;
    const lines = describeChanges(sent, seenIds());
    const server = [].concat(error.body?.changes ?? []).map(c => (typeof c === 'string' ? c : c?.message || JSON.stringify(c)));
    const stage = item?.stage ?? card.stage;
    const moved = stage !== 'aligned';
    const why = moved ? `Not approved: the set is now in ${stage === '3d' ? '3D' : pretty(stage)}, not Aligned (it was moved elsewhere). Nothing was approved here.`
      : error.code === 'stale' ? 'Not approved: some layers are stale (built with older layer code). Rebuild them first.'
      : lines.length || server.length ? 'Not approved: the layers changed since you looked at them. Review them and approve again.'
        : 'Not approved: the set changed (revision) since you looked at it. Review it and approve again.';
    rebuilt = [];                                          // the refusal lists the changes itself
    notice = [why, ...(moved ? [] : lines.length ? lines : server)];
    drawNotes();
    updateApprove();
  }

  /** The composition or the ids changed between the click and the moment Approve would send: nothing is posted, a fresh gesture is needed. */
  function viewChanged(block) {
    rebuilt = [];
    notice = ['Not approved: the view changed - check it and approve again.', ...(block ? [`(${block})`] : [])];
    toast('The view changed - check it and approve again', { ms: 3000 });
    drawNotes();
    updateApprove();
  }

  async function approve() {
    if (readOnly || approving) return;
    const early = approveBlock();
    if (early) { toast(early); return; }
    // what the reviewer looked at when the gesture happened: the composition generation and the exact build ids (units and bare)
    const clicked = { generation, ids: JSON.stringify(seenIds()) };
    approving = true;
    updateApprove();
    try {
      await writes.catch(() => {});                       // saved Amounts first, so the rev is the newest
      if (!host.isCurrent()) return;
      // after the wait: the same composition, fully loaded, with the same ids - otherwise abort and ask for a fresh gesture
      const sent = seenIds();
      const block = approveBlock({ ignoreApproving: true });
      if (generation !== clicked.generation || JSON.stringify(sent) !== clicked.ids || block) { viewChanged(block); return; }
      if (host.isCurrent()) {
        modal.setBadges([badge(card.stage || (readOnly ? 'completed' : 'aligned')), badge('Approving...', 'info', 'Approval in progress'),
          ...(card.badges || []).map(b => badge(b.text, b.tone, b.title))]);
        status.textContent = 'Approving...';
      }
      notice = [];
      let refused = null;
      const result = await host.actThenAdvance(card, 'approve', {   // no await between the check above and the request
        rev: item.rev,
        args: { amount: amountMap(), builds: sent.builds, bare: sent.bare, ...(shoesMap() ? { shoes: shoesMap() } : {}), ...(handsMap() ? { hands: handsMap() } : {}), ...(alignMap() ? { hand_align: alignMap() } : {}), ...(mirrorMap() ? { mirror: mirrorMap() } : {}), ...(stitchMap() ? { stitch: stitchMap(), limbs: sent.limbs } : {}), ...(decimateMap() ? { decimate: decimateMap() } : {}), ...Object.fromEntries(Object.keys(FITS).filter(key => Object.keys(fitMap(key) || {}).length).map(key => [key, fitMap(key)])) },
        onError: error => { refused = error; },
      });
      if (!result && refused?.conflict && host.isCurrent()) await explainRefusal(sent, refused);
    } finally {
      approving = false;
      if (host.isCurrent()) {
        modal.setBadges([badge(card.stage || (readOnly ? 'completed' : 'aligned')), ...(card.badges || []).map(b => badge(b.text, b.tone, b.title))]);
        status.textContent = '';
        updateApprove();
      }
    }
  }

  async function unapprove() {
    host.actAndAdvance(card, 'unapprove', { rev: item.rev, args: { to: 'aligned' } });
  }

  // ---- keyboard: hold Space = Amount 0 -------------------------------------------------------------------------
  let holding = false;
  const hold = on => {
    if (holding === on) return;
    holding = on;
    viewer.setMorphHold(on ? 0 : null);
    status.textContent = on ? 'Amount 0 (holding Space)' : (timer ? 'Building layers...' : '');
  };
  const onKeyUp = event => { if (event.key === ' ') hold(false); };
  const onBlur = () => hold(false);
  const onPointerUp = () => { dragging = false; };
  document.addEventListener('keyup', onKeyUp);
  document.addEventListener('pointerup', onPointerUp);
  window.addEventListener('blur', onBlur);
  modal.setKeyHandler(event => {
    if (event.key === ' ') {
      event.preventDefault();
      if (!event.repeat) hold(true);
      return true;
    }
    if (!readOnly && event.key.toLowerCase() === 'a') return mutationKey(event, approve);   // one fresh press, never a held key
    if (event.key === 'Backspace') {                  // Paint's Assign key (the mouse's side button C) = the next race (user 2026-12-11)
      event.preventDefault();
      if (!event.repeat) raceStep(1);
      return true;
    }
    if (event.key.toLowerCase() === 'f') {            // straight side view lined up with the bottom of the feet (user 2026-12-15)
      event.preventDefault();
      if (!event.repeat) viewer.viewFeetSide({ opposite: event.shiftKey });
      return true;
    }
    if (event.key.toLowerCase() === 'g') {            // return camera to normal/home view (user 2026-12-15)
      event.preventDefault();
      if (!event.repeat) viewer.resetView();
      return true;
    }
    if (backupAvailable() && versions && ['ArrowUp', 'ArrowDown', '[', ']'].includes(event.key)) {   // step through the version list
      event.preventDefault();
      const keys = listKeys(entriesOf(race));
      const step = event.key === 'ArrowUp' || event.key === '[' ? -1 : 1;
      const next = keys[Math.min(keys.length - 1, Math.max(0, keys.indexOf(shownKey()) + step))];
      if (next !== shownKey()) pickVersion(next);
      return true;
    }
    if (backupAvailable() && event.key.toLowerCase() === 'n' && !neonBtn.hidden) {   // Neon's finished version vs Current (user 2026-12-26)
      event.preventDefault();
      if (!event.repeat) { if (neonShown()) pickVersion(CURRENT); else showNeon(); }
      return true;
    }
    if (backupAvailable() && event.key.toLowerCase() === 'b') {   // Experiment A: toggle Current vs Backup (user 2026-12-25)
      event.preventDefault();
      if (!event.repeat) setBackupView(!showingBackup);
      return true;
    }
    return false;
  });
  modal.setTeardown(() => {
    clearInterval(timer);
    timer = null;
    sliderEpoch++;
    prefetchGen++;                                    // a running background prefetch stops
    clearTimeout(previewTimer);                       // ... and the Decimate preview; its Blob urls are released
    previewSeq++;
    revoke([...blobUrls]);
    document.removeEventListener('keyup', onKeyUp);
    document.removeEventListener('pointerup', onPointerUp);
    window.removeEventListener('blur', onBlur);
    viewer.dispose();
  });

  // ---- start ---------------------------------------------------------------------------------------------------
  modal.setBadges([badge(card.stage || (readOnly ? 'completed' : 'aligned')), ...(card.badges || []).map(b => badge(b.text, b.tone, b.title))]);
  setMessage('Loading...');
  try {
    liveItem = await api.item(card.id, host.tab === 'experiment_a' ? { refresh: 1 } : undefined);
    item = liveItem;
  } catch (error) {
    if (host.isCurrent()) setMessage(`Details not available: ${error.message}`);
    return;
  }
  if (!host.isCurrent()) return;
  updateCompareBar();
  // Always start on the top race of the list (user 2026-12-12)
  race = raceOrder()[0] ?? null;
  loadVersions();                                    // needs the race; the list fills in when it arrives
  await ensureLayers(race);
  if (!host.isCurrent()) return;
  await render({ first: true });
  watch();
  prefetchAll();
  if (backupAvailable()) {
    ensureBackupItem().then(() => { if (host.isCurrent()) prefetchOtherVersion(race); }).catch(() => {});
  }
}
