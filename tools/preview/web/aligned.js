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
// Arm ends from (user 2026-12-10): a build since then also has each arm end's reflection for the other side (forearm_gen_fromr.l, hand_gen_fromr.l,
// forearm_gen_froml.r, hand_gen_froml.r; `item.hands[race].from_sides`), and the Hands box gains **Arm ends from** Own (default) / Right / Left:
// both of the outfit's own arm ends from that arm. Shown only while own arm ends are in use (Game hands at the wrist, or Game hands off); saved
// with the hands choice as `from` (no key = Own).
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
// changed, focus goes back to the dialog so Space and the arrows keep working.
import { api } from './api.js';
import { createViewer, fetchGlb, hasGlb } from './viewer.js';
import { focusDialog, mutationKey } from './modal.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { badge, button, h, pretty, storage } from './util.js';
import { filters } from './filters.js';
import { DEFAULT_AMOUNT, LIMB_MORPH_GROUP, MORPH_GROUPS, NO_AUTO, TITLES, approvedBefore, approvedOf, groupRows, limbGroup, morphWeight, savedOf } from './amount_groups.js';

export { DEFAULT_AMOUNT, groupOfSlot } from './amount_groups.js';

/** Race and camera carried from one set to the next (the camera relative to the model's size). */
export const carry = { race: storage.get('aligned.race'), view: null };

export const LIMBS = [
  { id: 'gloves', label: 'Gloves', limb: 'lower_arm' },
  { id: 'boots', label: 'Boots', limb: 'lower_leg' },
];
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
/** "Ankle · own shoes" / "Knee · barefoot" / "Ankle · shoes of <set>". */
export const shoesText = (choice, title = null) => (!choice ? '' : `${SHOE_JOINS[choice.join]?.label ?? choice.join} · ${
  choice.source === 'own' ? 'own shoes' : choice.source === 'bare' ? 'barefoot' : `shoes of ${title || pretty(String(choice.source).slice(4))}`}`);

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
  let race = null;
  const donors = { gloves: 'own', boots: 'own' };   // 'own' | 'bare' | 'set:<name>'
  const amounts = {};                               // race -> {group: 0..100}, the local copy of the saved Amount
  const shoePicks = {};                             // race -> {join, source}: the shoe choice made here (saved in the background)
  const fitPicks = { hand_fit: {}, foot_fit: {} };  // key -> race -> true | false: the Fit glove hands / Fit boot feet choice made here (saved in the background)
  const handPicks = {};                             // race -> {join: auto | wrist | elbow, game}: the Hands choice made here (saved in the background)
  const alignPicks = {};                            // race -> true | false: the Align arms by hand choice made here (saved in the background)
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
  wrap.append(message);
  const side = h('div', { class: 'aligned-side' });
  const raceSelect = h('select', { class: 'race-select', title: 'Race', onchange: () => { selectRace(raceSelect.value); focusDialog(); } });
  const setButtons = [button('‹', () => host.go(-1), '', 'Previous set'), button('›', () => host.go(1), '', 'Next set')];
  setButtons[0].disabled = document.getElementById('prev-set').disabled;
  setButtons[1].disabled = document.getElementById('next-set').disabled;
  const raceStep = d => {
    const races = raceOrder();
    const i = races.indexOf(race) + d;
    if (i >= 0 && i < races.length) selectRace(races[i]);
  };
  const top = h('div', { class: 'aligned-top' },
    h('span', { class: 'entry-picker' }, ...setButtons), h('strong', { class: 'set-title', text: card.title || pretty(card.name) }),
    h('span', { class: 'entry-picker' }, button('‹', () => raceStep(-1), '', 'Previous race'), raceSelect, button('›', () => raceStep(1), '', 'Next race')));
  modal.body.append(h('div', { class: 'aligned-view' }, top, h('div', { class: 'aligned-main' }, wrap, side)));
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
    onPick: value => pickShoes({ join: value, source: shoeChoice(race)?.source ?? 'own' }),
  });
  const shoePicker = stepper('Shoes', {
    title: 'This set\'s own shoes, barefoot, or the shoes of another outfit of this race at the same join',
    onPick: value => pickShoes({ join: shoeChoice(race)?.join ?? 'ankle', source: value }),
  });
  const autoButton = button('Auto', () => autoShoes(), '', 'Back to the automatic choice');
  const autoHint = h('div', { class: 'hint' });
  const shoeText = h('div', { class: 'amount-row' });
  const shoeBox = h('div', { class: 'pick-box', hidden: true }, h('h3', { text: 'Shoes' }),
    ...(readOnly ? [shoeText] : [joinPicker.node, shoePicker.node, autoButton, autoHint]));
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
  side.append(...[amountBox, shoeBox, handBox, readOnly ? null : pickBox, fitUi.hand_fit.box, fitUi.foot_fit.box, h('div', { class: 'toggles' }, ...toggles.nodes),
    h('div', { class: 'hint', text: 'Hold Space: every layer at Amount 0.' }), notes].filter(Boolean));

  // ---- bottom bar ------------------------------------------------------------------------------------------
  modal.actions.classList.add('model-actions');
  const rebuildButton = button('Rebuild', () => rebuild(), '', 'Build this race again (a current build stays as it is)');
  const backButton = button('Back to 3D', () => sendBack(), '', 'Clear the 3D approval so the LODs can be changed again');
  const approveButton = button('Approve', () => approve(), 'primary', 'Approve the Amounts of every race (A)');
  const unapproveButton = button('Unapprove', () => unapprove(), 'danger', 'Send the set back to Aligned');
  const status = h('span', { class: 'phase-hint' });
  if (readOnly) modal.actions.append(unapproveButton, status);
  else modal.actions.append(approveButton, rebuildButton, backButton, status);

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
   * {morphs: {target: weight}} of a glove / boot / knee-shoe layer for the radial morph group `group` (glove_size | boot_tops): this race's
   * slider when it has one, else `own` (another set's own value from the layer list, 0..100), else nothing (the target stays at 0).
   */
  const limbMorphs = (r, group, own = null) => {
    const value = hasGroup(r, group) ? amountOf(r, group) : own;
    return typeof value === 'number' ? { morphGroup: group, morphs: { [MORPH_GROUPS[group]]: morphWeight(group, value) } } : {};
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
  const shoeChoice = r => (!shoesInfo(r) ? null : readOnly ? approvedShoes(r) : shoePicks[r] ?? shoesInfo(r).choice);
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
    return { join, source };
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
  // ---- armour glove hand fit / boot foot fit (key = 'hand_fit' | 'foot_fit') ----
  /** The server knows the control (an app restarted since 2026-12-01): only then is it shown and args.<key> sent. */
  const fitApi = key => kind() === 'armour' && item?.[key] != null;
  /** {on, frozen, available, status, reason, slots, ...the summary} of a race with a gauntlet build (and, for the boots, legs), else null: no control. */
  const fitInfo = (key, r) => (fitApi(key) ? item[key][r] ?? null : null);
  /** The checkbox value shown for a race (Completed: the approved one). */
  const fitOn = (key, r) => { const info = fitInfo(key, r); return !info ? false : readOnly ? info.frozen === true : fitPicks[key][r] ?? info.on; };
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
            out.push({ key: slot, url: b.slots[slot], ...own(), group: 'shoes', morph: amountOf(race, 'shoes') / 100, own: true,
              ...(low === 'lower_leg' && b.metrics?.boot_top?.[slot] ? limbMorphs(race, 'boot_tops') : {}) });
          } else if (found) {
            // another set's shoe: moved by THIS set's shoes Amount (user 2026-11-28), not the donor's; its boot tops keep the donor's own value
            out.push({ key: slot, url: found.url, set: found.set, title: found.title, group: 'shoes', morph: amountOf(race, 'shoes') / 100, donor: true,
              ...(found.amount_boot_tops != null ? { morphs: { [MORPH_GROUPS.boot_tops]: morphWeight('boot_tops', found.amount_boot_tops) } } : {}) });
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
        ...(armour.metrics?.[MORPH_GROUPS.knee_size]?.torso ? limbMorphs(race, 'knee_size') : {}) });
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
          out.push({ key: slot, url: gear.slots[shown], ...own(), group, morph: amountOf(race, group) / 100, own: true,
            ...(gear.metrics?.[MORPH_GROUPS[morphGroup]]?.[shown] ? limbMorphs(race, morphGroup) : {}) });
          continue;
        }
        const found = donor && donorLayers(limb).length ? (layerLists.get(race).layers.find(l => l.set === donor && l.slot === slot)) : null;
        if (found) {
          // another set's piece: its own Amount; its Slim gloves / Boot tops target follows THIS race's slider when it has one, else the donor's value
          out.push({ key: slot, url: found.url, set: found.set, title: found.title, group: null, morph: (found.amount ?? 100) / 100, donor: true,
            ...(found[`amount_${morphGroup}`] != null ? limbMorphs(race, morphGroup, found[`amount_${morphGroup}`]) : {}) });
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
        const input = h('input', { type: 'range', min: 0, max: 100, step: 1, value, 'aria-label': `${label} amount`, title: TITLES[group] || '', dataset: { group, race } });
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
      amountBox.replaceChildren(h('h3', { text: readOnly ? 'Approved Amount' : 'Amount' }), ...rows);
      updateMarks();
    }
    // pickers
    for (const { id, limb } of LIMBS) {
      const present = hasLimb(limb) && kind() === 'armour';
      pickers[id].node.hidden = !present;
      if (!present) continue;
      const options = [['own', 'Own (this set)'], ...[...new Map(donorLayers(limb).map(l => [l.set, l])).values()]
        .map(l => [`set:${l.set}`, `${l.title} · ${l.stage}`]), ['bare', 'Bare']];
      if (!options.some(([v]) => v === donors[id])) donors[id] = 'own';
      pickers[id].set(options, donors[id]);
    }
    pickBox.hidden = kind() === 'outfit';
    ownButton.disabled = donors.gloves === 'own' && donors.boots === 'own';
    drawShoes();
    drawHands();
    for (const key of Object.keys(FITS)) drawFit(key);
    // buttons
    updateApprove();
    rebuildButton.disabled = !!item?.error;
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
      const changed = saved && (saved.join !== choice.join || saved.source !== choice.source);
      shoeText.replaceChildren(h('span', { text: shoesText(choice, donorTitle(choice.source)) }),
        changed ? h('span', { class: 'changed', title: 'The shoes were changed after the approval: approve it again from Aligned', text: ` shoes changed: now ${shoesText(saved, donorTitle(saved.source))}` }) : '');
      return;
    }
    joinPicker.set(Object.entries(SHOE_JOINS).filter(([join]) => info.joins[join]?.outfit).map(([join, j]) => [join, j.label]), choice.join);
    const options = [...(info.joins[choice.join].own ? [['own', 'Own (this set)']] : []),
      ...shoeDonors(race, choice.join).map(l => [`set:${l.set}`, `${l.title} · ${l.stage}`]), ['bare', 'Barefoot']];
    shoePicker.set(options, choice.source);
    const auto = info.auto;
    const isAuto = auto.join === choice.join && auto.source === choice.source;
    autoButton.disabled = isAuto && !info.saved && !shoePicks[race];
    autoButton.title = `Back to the automatic choice: ${shoesText(auto)}${auto.reason ? ` (${auto.reason})` : ''}`;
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
      // (a layer with a radial morph: this race's slider when it has one, else the weight the layer was composed with - a donor's own)
      const extra = entry.morphGroup && hasGroup(race, entry.morphGroup) ? { [MORPH_GROUPS[entry.morphGroup]]: morphWeight(entry.morphGroup, amountOf(race, entry.morphGroup)) } : undefined;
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
    const result = await viewer.compose(layers, { view: first ? carry.view : null, relative });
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
    // a kept list (even an out-of-date one, read again behind it) draws at once; only a race never read waits for its list
    await ensureLayers(race, { onChange: () => { if (host.isCurrent() && race === next) render(); } });
    if (host.isCurrent() && race === next) render({ relative: true });
  }

  // ---- saving ----------------------------------------------------------------------------------------------
  const enqueue = fn => { writes = writes.catch(() => {}).then(fn); return writes; };

  function saveAmount(setId, r, group, value) {
    enqueue(async () => {
      const result = await api.amount({ id: setId, race: r, group, value, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      invalidateLists();                              // (the lists carry this set's Amounts)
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
      invalidateLists();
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
      invalidateLists();                              // (the lists carry each outfit's shoe choice)
      if (result?.shoes) item.decisions.shoes = result.shoes;
      if (result?.state && item.id === owner.setId) item.shoes[owner.race] = result.state;
      // a poll that reloaded the item while this was being saved showed the older choice again: draw the saved one
      if (!shoePicks[owner.race] && host.isCurrent() && item.id === owner.setId && race === owner.race) render();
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
      invalidateLists();                              // (the lists carry each outfit's hands choice)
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

  /** Show the Fit glove hands / Fit boot feet choice (`key`) of the shown race now and save it in the background (one write at a time, with the rev). */
  function pickFit(key, on) {
    const info = fitInfo(key, race);
    if (readOnly || !info) return;
    const owner = { setId: item.id, race };
    fitPicks[key][race] = on;
    enqueue(async () => {
      const result = await api[FITS[key].call]({ id: owner.setId, race: owner.race, on, rev: item.rev });
      if (typeof result?.rev === 'number') item.rev = result.rev;
      invalidateLists();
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
      invalidateLists();
      if (result?.shoes) item.decisions.shoes = result.shoes;
      if (result?.state && item.id === owner.setId) { item.shoes[owner.race] = result.state; delete shoePicks[owner.race]; }
      if (host.isCurrent() && race === owner.race) drawControls();
    }).catch(async error => {
      if (!error.conflict) toast(`Shoes not saved: ${error.message}`);
      await reload();
    });
    render();
    focusDialog();
  }

  async function reload({ quiet = false } = {}) {
    try {
      const fresh = await api.item(card.id);
      if (!host.isCurrent()) return;
      noteRebuilt(item, fresh);
      item = fresh;
      generation++;
      for (const key of Object.keys(amounts)) delete amounts[key];   // the saved values are the truth again
      for (const key of Object.keys(shoePicks)) delete shoePicks[key];
      for (const key of Object.keys(handPicks)) delete handPicks[key];
      for (const key of Object.keys(alignPicks)) delete alignPicks[key];
      for (const picks of Object.values(fitPicks)) for (const key of Object.keys(picks)) delete picks[key];
      if (!raceList().includes(race)) race = raceList().includes(carry.race) ? carry.race : raceList()[0] ?? null;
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
    const busy = all.some(buildBusy) || aligning;
    const stalled = all.some(b => b?.task?.state === 'stalled') || raceList().some(r => alignInfo(r)?.on && alignInfo(r).task?.state === 'stalled');
    if (!holding) status.textContent = busy ? (stalled ? 'Layer build stalled...' : all.some(buildBusy) ? 'Building layers...' : 'Building hand-aligned arms...') : '';
    if (busy && !timer) timer = setInterval(() => reload({ quiet: true }), 2500);
    if (!busy && timer) { clearInterval(timer); timer = null; }
  }

  // ---- verbs -------------------------------------------------------------------------------------------------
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
    try {
      await api.action(item.id, 'unapprove', { rev: item.rev, args: { to: '3d' }, quiet: true });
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
      notice = [];
      let refused = null;
      const result = await host.actThenAdvance(card, 'approve', {   // no await between the check above and the request
        rev: item.rev,
        args: { amount: amountMap(), builds: sent.builds, bare: sent.bare, ...(shoesMap() ? { shoes: shoesMap() } : {}), ...(handsMap() ? { hands: handsMap() } : {}), ...(alignMap() ? { hand_align: alignMap() } : {}), ...Object.fromEntries(Object.keys(FITS).filter(key => Object.keys(fitMap(key) || {}).length).map(key => [key, fitMap(key)])) },
        onError: error => { refused = error; },
      });
      if (!result && refused?.conflict && host.isCurrent()) await explainRefusal(sent, refused);
    } finally {
      approving = false;
      if (host.isCurrent()) updateApprove();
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
    return false;
  });
  modal.setTeardown(() => {
    carry.view = viewer.hasModel ? viewer.getView() : carry.view;
    clearInterval(timer);
    timer = null;
    sliderEpoch++;
    prefetchGen++;                                    // a running background prefetch stops
    document.removeEventListener('keyup', onKeyUp);
    document.removeEventListener('pointerup', onPointerUp);
    window.removeEventListener('blur', onBlur);
    viewer.dispose();
  });

  // ---- start ---------------------------------------------------------------------------------------------------
  modal.setBadges([badge(card.stage || (readOnly ? 'completed' : 'aligned')), ...(card.badges || []).map(b => badge(b.text, b.tone))]);
  setMessage('Loading...');
  try {
    item = await api.item(card.id);
  } catch (error) {
    if (host.isCurrent()) setMessage(`Details not available: ${error.message}`);
    return;
  }
  if (!host.isCurrent()) return;
  const races = raceList();
  race = races.includes(carry.race) ? carry.race : races.includes('human_male') ? 'human_male' : races[0] ?? null;
  // the Worst fit first order (the Aligned tab's default): open on the race that fits worst
  if (!readOnly && filters.alignedSort !== 'name' && fitScore(raceOrder()[0]) != null) race = raceOrder()[0];
  await ensureLayers(race);
  if (!host.isCurrent()) return;
  await render({ first: true });
  watch();
  prefetchAll();
}
