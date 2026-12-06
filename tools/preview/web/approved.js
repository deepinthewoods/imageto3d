// Approved modal (claimed sets): per race and module the four views at a readable size (click = full size),
// the unit's status and error, and Drop race / Undrop race (set verbs that write pipeline_v2.json with the rev seen).
// Phase 4: each unit shows its `progress` ({views_done, views_total, held_reason, converting_step, error}) and, when units are held because the
// set is not in the convert list, a Release button (POST /api/v2/queue {op: 'release', set}: appends the set to convert_sets.txt).
// A set approved with "Approve (views only)" (user 2026-12-05; `progress.views_only`, held_kind `views_only`) says "views only - Release to convert"
// once its jobs are staged and has the same Release button; Release also ends the views-only state.
// View choices (user request 2026-11-28; `progress.convert_with` / `convert_with_blocked` / `view_actions` say what is allowed and why not):
// a unit whose views are incomplete gets "Convert with 3 views" / "Convert with 2 views" (op convert_with_views), and every view image
// gets hover buttons "Don't use" (op view_exclude, never on front) and "Regenerate" (op view_regenerate). Each asks first (confirm.js).
import { api } from './api.js';
import { raceVerb, trashSet, verbClass, verbLabel } from './actions.js';
import { confirmDialog } from './confirm.js';
import { refresh } from './state.js';
import { showImage } from './modal.js';
import { toast } from './toast.js';
import { badge, blockRepeat, button, h, pretty } from './util.js';

const VIEW_ORDER = ['front', 'front_three_quarter', 'back', 'back_three_quarter'];
const TONE = { reduced: 'ok', converting: 'info', ready: 'info', views: 'info', held: 'warn', failed: 'error' };
const REFRESH_MS = 10000;

function groupByRace(units) {
  const races = new Map();
  for (const unit of units) {
    if (!races.has(unit.race)) races.set(unit.race, []);
    races.get(unit.race).push(unit);
  }
  return races;
}

const viewList = names => (names || []).map(pretty).join(', ');

/**
 * A button of a view choice. A blocked one stays focusable and says why (tooltip, and a toast when it is clicked: a disabled button shows
 * no tooltip on touch screens); it never calls `run`.
 */
function choiceButton(label, allowed, reason, run, cls, title, action) {
  const node = button(label, () => (allowed ? run() : toast(reason || 'Not possible right now', { ms: 6000 })), allowed ? cls : 'blocked',
    allowed ? title : (reason || 'Not possible right now'));
  node.dataset.action = action;
  if (!allowed) node.setAttribute('aria-disabled', 'true');
  return node;
}

/** The hover buttons of one view image: Don't use (non-front views) and Regenerate; null when the unit carries no view choices. */
function viewButtons(unit, name, ops) {
  const entry = unit.progress?.view_actions?.[name];
  if (!entry || !ops) return null;
  const nodes = [];
  if (name !== 'front') {
    nodes.push(choiceButton("Don't use", !!entry.exclude, entry.exclude_blocked, () => ops.excludeView(unit, name, entry.exclude), 'danger',
      `Take this view out: the module is converted with ${viewList(entry.exclude?.views)}`, 'view-exclude'));
  }
  nodes.push(choiceButton('Regenerate', !!entry.regenerate, entry.regenerate_blocked, () => ops.regenerateView(unit, name), '',
    'Queue a Codex job that generates this view again (this image is kept aside)', 'view-regenerate'));
  return h('div', { class: 'view-actions' }, nodes);
}

function viewStrip(unit, ops) {
  const views = unit.views;
  const names = VIEW_ORDER.filter(name => views?.[name]);
  for (const name of Object.keys(views || {})) if (!names.includes(name)) names.push(name);
  if (!names.length) return h('div', { class: 'no-views', text: 'No views yet' });
  return h('div', { class: 'view-strip' }, names.map(name => h('figure', { dataset: { view: name } },
    h('img', { src: views[name], alt: name, loading: 'lazy', title: 'Click for full size', onclick: () => showImage(views[name]) }),
    viewButtons(unit, name, ops),
    h('figcaption', { text: pretty(name) }))));
}

/** "Convert with N views" of a unit whose views are incomplete (blocked with the reason when the views are no supported set). */
function convertWithButton(unit, ops) {
  const p = unit.progress;
  if (!p || !ops || (!p.convert_with && !p.convert_with_blocked)) return null;
  const count = p.convert_with?.views?.length;
  return choiceButton(count ? `Convert with ${count} views` : 'Convert with these views', !!p.convert_with, p.convert_with_blocked,
    () => ops.convertWith(unit, p.convert_with), 'primary',
    `Convert this module with ${viewList(p.convert_with?.views)} instead of waiting for ${viewList(p.convert_with?.omitted)}`, 'convert-with');
}

const NOT_LISTED = 'not in convert list';

/** The per-unit progress line: views a/b with a bar, the held reason, the converting step, the error. */
function progressLine(unit, ops) {
  const p = unit.progress;
  if (!p || typeof p !== 'object') return null;
  const total = Number(p.views_total) || 0;
  const done = Math.min(Number(p.views_done) || 0, total);
  const nodes = [];
  if (total) {
    nodes.push(h('span', { class: 'prog-views', title: `${done} of ${total} views made` },
      `views ${done}/${total} `, h('progress', { max: total, value: done })));
  }
  if (p.views_omitted?.length) nodes.push(badge(`without ${viewList(p.views_omitted)}`, 'info'));
  const convertWith = convertWithButton(unit, ops);
  if (convertWith) nodes.push(convertWith);
  // Retry of a failed views (or fronts) task: the Queue tab's view_retry (user 2026-11-28)
  const failedTask = p.views_state === 'failed' ? p.views_task : p.fronts_state === 'failed' ? p.fronts_task : null;
  if (failedTask && ops?.retryTask) {
    nodes.push(button('Retry', () => ops.retryTask(unit, failedTask), 'retry-task', `Run ${failedTask} again (attempts start from 0; a new Codex job)`));
  }
  if (p.views_only && p.held_kind !== 'views_only') nodes.push(badge('views only', 'info'));      // views still being made: nothing to release yet
  if (p.held_reason) nodes.push(badge(p.held_kind === 'views_only' ? p.held_reason : `held: ${p.held_reason}`, p.held_kind === 'views_only' ? 'info' : 'warn'));
  // a module on Colab shows its own state (`colab: queued` ...) even without a module lock; the converting badge says the same for a locked one
  if (p.converting_step) nodes.push(badge(String(p.converting_step).startsWith('colab:') ? p.converting_step : `converting: ${p.converting_step}`,
    String(p.converting_step).startsWith('colab: failed') ? 'error' : 'info'));
  else if (p.colab_step) nodes.push(badge(p.colab_step, p.colab_state === 'failed' ? 'error' : 'info'));
  const errorText = p.error && p.error !== unit.error ? p.error : null;
  if (!nodes.length && !errorText) return null;
  return h('div', { class: 'unit-progress', dataset: { race: unit.race, module: unit.module } },
    ...nodes, errorText ? h('div', { class: 'unit-error', text: errorText, title: p.views_failure || errorText }) : null,
    p.views_failure && p.views_failure !== errorText
      ? h('details', { class: 'unit-failure' }, h('summary', { text: 'Codex report' }), h('pre', { text: p.views_failure })) : null);
}

function unitRow(unit, ops) {
  const head = h('div', { class: 'unit-head' }, h('strong', { text: pretty(unit.module) }),
    badge(unit.status, TONE[unit.status] || ''));
  if (unit.folder) head.append(h('span', { class: 'unit-folder', text: unit.folder }));
  return h('div', { class: 'unit' }, head,
    progressLine(unit, ops),
    unit.error ? h('div', { class: 'unit-error', text: unit.error }) : null,
    viewStrip(unit, ops));
}

export async function showApproved(modal, host) {
  const { card } = host;
  const box = h('div', { class: 'approved-view' }, h('p', { text: 'Loading...' }));
  blockRepeat(box);                 // a held Enter never repeats Release / Drop race
  modal.body.append(box);
  let item = null;

  /** Trash asks first and only leaves the dialog once the server accepted (a refusal says what is still running). */
  async function trashVerb() {
    const result = await trashSet(card, host.tab);
    if (result && host.isCurrent()) modal.close();
  }
  for (const verb of card.actions || []) {
    modal.actions.append(verb === 'trash'
      ? button(verbLabel(verb), trashVerb, verbClass(verb), 'Move this set to the trash (its files stay in place; Restore in the Trash tab)')
      : button(verbLabel(verb), () => host.actAndAdvance(card, verb), verbClass(verb)));
  }
  modal.actions.append(button('Previous', () => host.go(-1)), button('Next', () => host.go(1)));

  async function dropVerb(race, verb) {
    await raceVerb(item, race, verb, { onDone: async () => { refresh().catch(() => {}); await load(); } });
  }

  let releasing = false;
  /** Add the set to convert_sets.txt so the convert worker takes its jobs. */
  async function releaseSet() {
    if (releasing) return;
    releasing = true;
    draw();
    const set = String(item?.name || card.name || '').split('--')[0];
    try {
      const result = await api.queuePost({ op: 'release', set });
      const excluded = Object.keys(result?.excluded || {}).length;
      const added = (result?.added || []).length;
      toast(excluded ? `${pretty(set)} is added, but a ! line in convert_sets.txt still excludes it`
        : added || (result?.views_only_cleared || []).length ? `Released ${pretty(set)}: it will be converted` : `${pretty(set)} was already in the convert list`, { ms: 5000 });
    } catch (error) {
      toast(`Release failed: ${error.message}`);
    } finally {
      releasing = false;
    }
    refresh().catch(() => {});
    await load();
  }

  let choosing = false;
  /** One view choice: ask, POST the op, toast the outcome (a refusal shows the server's reason), reload. */
  async function viewOp(question, body, done) {
    if (choosing) return;
    if (!await confirmDialog(question)) return;
    if (choosing || !host.isCurrent()) return;
    choosing = true;
    try {
      const result = await api.queuePost({ set: item?.name || card.name, ...body });
      toast(done(result || {}) + (result?.warning ? ` · Warning: ${result.warning}` : ''), { ms: result?.warning ? 12000 : 6000 });
    } catch (error) {
      toast(`Not done: ${error.message}`, { ms: 12000 });
    } finally {
      choosing = false;
    }
    refresh().catch(() => {});
    await load();
  }
  const unitName = unit => `${pretty(unit.race)} ${pretty(unit.module)}`;
  const AUTO = 'The conversion then runs automatically, like for a module with all four views (the usual checks still apply).';
  let retrying = false;
  const viewOps = {
    retryTask: async (unit, name) => {
      if (retrying) return;
      retrying = true;
      try {
        await api.queuePost({ op: 'view_retry', name });
        toast(`View task ${name} will run again`, { ms: 3000 });
      } catch (error) {
        toast(`Retry failed: ${error.message}`, { ms: 8000 });
      } finally {
        retrying = false;
      }
      refresh().catch(() => {});
      await load();
    },
    convertWith: (unit, choice) => viewOp({
      title: `Convert ${unitName(unit)} with ${choice.views.length} views?`,
      lines: [`Used: ${viewList(choice.views)}.`, `Left out: ${viewList(choice.omitted)} (its views task is withdrawn, so it is not generated any more).`, AUTO],
      confirm: `Convert with ${choice.views.length} views`,
    }, { op: 'convert_with_views', race: unit.race, module: unit.module },
    result => (result.already ? `${unitName(unit)} already converts with ${viewList(result.views)}`
      : `${unitName(unit)} converts with ${viewList(result.views)} (${(result.views || []).length} views)`)),
    excludeView: (unit, view, choice) => viewOp({
      title: `Don't use the ${pretty(view)} view of ${unitName(unit)}?`,
      lines: [`The module then converts with ${viewList(choice.views)} (${choice.views.length} views); left out: ${viewList(choice.omitted)}.`,
        'The image is not deleted: it is kept aside in the job\'s .concept_notes folder.', AUTO],
      confirm: "Don't use this view",
      danger: true,
    }, { op: 'view_exclude', race: unit.race, module: unit.module, view },
    result => `${unitName(unit)} converts with ${viewList(result.views)} (${(result.views || []).length} views)`),
    regenerateView: (unit, view) => viewOp({
      title: `Regenerate the ${pretty(view)} view of ${unitName(unit)}?`,
      lines: [`This queues a Codex job that generates a new ${pretty(view)} view (and any other view this module is still missing); the other views stay and are its references.`,
        'The current image is not deleted: it is kept aside in the job\'s .concept_notes folder. The job is checked again when the new image arrives.'],
      confirm: 'Regenerate',
    }, { op: 'view_regenerate', race: unit.race, module: unit.module, view },
    result => `Queued: a new ${pretty(view)} view of ${unitName(unit)}` + ((result.missing || []).length > 1 ? ` (missing: ${viewList(result.missing)})` : '')),
  };

  /** The "held, not in the convert list" notice with Release (units whose conversion nobody will start). */
  function heldBlocks() {
    const live = (item.units || []).filter(unit => unit.status !== 'dropped');
    const unlisted = live.filter(unit => unit.progress?.held_reason === NOT_LISTED);
    const excluded = live.filter(unit => unit.progress?.held_reason === 'excluded');
    const nodes = [];
    const viewsOnly = live.filter(unit => unit.progress?.views_only);
    if (viewsOnly.length) {
      const waiting = viewsOnly.filter(unit => unit.progress?.held_kind === 'views_only').length;
      const release = button(releasing ? 'Releasing...' : 'Release', releaseSet, 'primary', 'Add the set to the convert list: it is then converted to 3D');
      release.disabled = releasing;
      release.dataset.action = 'release';
      nodes.push(h('div', { class: 'held-block views-only', dataset: { held: 'views_only' } },
        h('span', { text: waiting === viewsOnly.length
          ? 'Views only: the views are made and this set is not converted (approved with "Approve (views only)"). Release converts it.'
          : `Views only: approved without converting. ${waiting} of ${viewsOnly.length} unit${viewsOnly.length === 1 ? '' : 's'} wait${waiting === 1 ? 's' : ''} for a Release; the rest is still making views.` }),
        release));
    }
    if (unlisted.length) {
      const release = button(releasing ? 'Releasing...' : 'Release', releaseSet, 'primary', 'Add the set to the convert list (convert_sets.txt)');
      release.disabled = releasing;
      release.dataset.action = 'release';
      nodes.push(h('div', { class: 'held-block', dataset: { held: 'unlisted' } },
        h('span', { text: `Held: this set is not in the convert list, so the conversion worker ignores ${unlisted.length} unit${unlisted.length === 1 ? '' : 's'}.` }),
        release));
    }
    // `owner`: listed, but the worker's owner check refuses the job (its record names another parent). No Release: it cannot fix that.
    const owner = live.filter(unit => unit.progress?.held_kind === 'owner');
    if (owner.length) {
      const details = [...new Set(owner.map(unit => unit.progress.held_detail).filter(Boolean))];
      nodes.push(h('div', { class: 'held-block', dataset: { held: 'owner' } },
        `Held: the owner of ${owner.length} unit${owner.length === 1 ? '' : 's'} is not verified, so the conversion worker will not start ${owner.length === 1 ? 'it' : 'them'}. `
        + `${details.join('; ') || 'The job record does not name this set as its owner.'} Release does not help: the job's owner has to be fixed by hand.`));
    }
    if (excluded.length) {
      nodes.push(h('div', { class: 'held-block', dataset: { held: 'excluded' } },
        `Held: ${excluded.length} unit${excluded.length === 1 ? ' is' : 's are'} excluded by a ! line in convert_sets.txt. Release does not help: that line has to be removed by hand.`));
    }
    return nodes;
  }

  function draw() {
    const dropped = item.decisions?.dropped || {};
    const sections = [];
    for (const [race, units] of groupByRace(item.units || [])) {
      const isDropped = race in dropped;
      const head = h('div', { class: 'race-head' }, h('h3', { text: pretty(race) }));
      if (isDropped) head.append(badge('dropped', 'warn'));
      head.append(button(isDropped ? 'Undrop race' : 'Drop race',
        () => dropVerb(race, isDropped ? 'undrop_race' : 'drop_race'), isDropped ? 'primary' : '',
        isDropped ? 'Require this race again' : 'This set no longer needs this race'));
      sections.push(h('section', { class: 'race-block' + (isDropped ? ' dropped' : '') }, head, units.map(unit => unitRow(unit, isDropped ? null : viewOps))));
    }
    const extra = heldBlocks();
    if (item.error) extra.push(h('div', { class: 'item-error', text: `Decisions unreadable, nothing can be changed: ${item.error}` }));
    if (item.not_converted?.length) {
      extra.push(h('p', { class: 'not-converted', text: 'Not converted: ' + item.not_converted.map(n => `${pretty(n.race)} (${n.reason})`).join(', ') }));
    }
    box.replaceChildren(...extra, ...(sections.length ? sections : [h('p', { text: 'No units yet.' })]));
  }

  async function load() {
    try {
      const next = await api.item(card.id);
      if (!host.isCurrent()) return;
      item = next;
      draw();
    } catch (error) {
      if (host.isCurrent() && !item) box.replaceChildren(h('p', { text: `Details not available: ${error.message}` }));
    }
  }

  await load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
  modal.setTeardown(() => clearInterval(timer));
  if (!host.isCurrent()) clearInterval(timer);
}
