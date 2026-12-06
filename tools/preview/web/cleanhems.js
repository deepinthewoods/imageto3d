// Clean hems (user decision 2026-12-04; tools/preview/v2/clean_hems.py, DESIGN_PHASE3.md section O): a button in the 3D dialog, beside
// Queue label review, for a set in 3D that is not approved. It runs at once on the server (about a second per unit): every unit at the LOD
// selected in the dialog gets label edits that put back to base the garment the off-body / hem-riser rules made where the texture clearly
// reads skin (spikes on bare forearms, ankles, feet), rule-made garment cut off from real garment, and garment on an outfit's bare left foot.
// Only faces nobody painted are written (the user's and the label review's edits win); knife-cut LODs and stale edits are skipped.
// `item.clean_hems` = {can_run, blocked, can_undo, last: {at, totals, undone, units}, summary}. A note shows the last run with Undo (the
// faces it wrote are taken out again where they still have the role it gave them). Nothing is approved and no LOD pick changes.
import { api } from './api.js';
import { confirmDialog } from './confirm.js';
import { toast } from './toast.js';
import { ago, button, h, pretty } from './util.js';

/**
 * `host` = {item: () => the dialog's item, editable: () => the button may show (unapproved set in the 3D stage), title: () => the set's
 * title, before: async () => flush unsaved paint + pending LOD writes, after: async (cleanHems) => adopt the new status, reload Paint, redraw}.
 */
export function createCleanHems(host) {
  let busy = false;
  const runButton = button('Clean hems', () => run(), 'label-review', '');
  runButton.hidden = true;

  function state() {
    return host.item()?.clean_hems || null;
  }

  function draw() {
    const ch = state();
    runButton.hidden = !host.editable() || !ch;
    runButton.disabled = busy || !ch?.can_run || !!host.item()?.error;
    runButton.title = ch?.blocked ? `Not available: ${ch.blocked}`
      : 'Put back to base the garment spikes the labelling rules made on bare skin (forearms, ankles, feet; an outfit\'s left foot), '
        + 'on every unit at the LOD shown. Only faces nobody painted are changed; takes a few seconds. Undo is offered afterwards.';
  }

  /** "Clean hems 5 min ago: 42 faces set to base in 6 units · Undo" (or "... undone"), null without a run. */
  function note() {
    const ch = state();
    const last = ch?.last;
    if (!last || !host.editable()) return null;
    const t = last.totals || {};
    const skipped = (last.units || []).filter(u => u.status === 'skipped');
    const text = `Clean hems ${ago(last.at)}: ${t.faces || 0} face${t.faces === 1 ? '' : 's'} set to base in ${t.applied || 0} unit${t.applied === 1 ? '' : 's'}`
      + (last.undone ? ` (undone ${ago(last.undone.at)})` : '');
    const undoButton = ch.can_undo ? button('Undo', () => undo(), '', 'Take the faces this run wrote out of the label edits again (faces painted since stay)') : null;
    const link = ch.summary ? h('a', { href: ch.summary, target: '_blank', rel: 'noopener', text: 'details', title: 'Every face per unit and the rule that changed it' }) : null;
    return h('div', { class: 'drop-line', dataset: { cleanHems: last.undone ? 'undone' : 'done' },
      title: skipped.length ? `Skipped: ${skipped.map(u => `${pretty(u.race)} ${u.module} (${u.reason})`).join('; ')}` : '' },
    text, skipped.length ? `, ${skipped.length} skipped` : '', link ? ' · ' : '', link, undoButton ? ' ' : '', undoButton);
  }

  async function run() {
    const ch = state();
    if (busy || !ch?.can_run) return;
    const ok = await confirmDialog({
      title: `Clean hems of ${host.title()}?`, confirm: 'Clean hems',
      lines: ['Every unit at the LOD shown: garment that the off-body / hem-riser rules made where the texture clearly reads skin (spikes on bare forearms, ankles, feet), '
        + 'rule-made garment cut off from the rest, and garment on an outfit\'s bare left foot become base, as label edits.',
      'Only faces nobody painted change: your edits and the label review\'s win. Knife-cut LODs are skipped. Nothing is approved; Undo is offered afterwards.'] });
    if (!ok || busy) return;
    busy = true;
    draw();
    try {
      await host.before();
      const result = await api.cleanHems(host.item().name);
      const t = result?.totals || {};
      toast(`Clean hems: ${t.faces || 0} faces set to base in ${t.applied || 0} unit${t.applied === 1 ? '' : 's'}${t.skipped ? `, ${t.skipped} skipped` : ''}`,
        t.faces ? { undo: () => undo(), ms: 10000 } : { ms: 4000 });
      await host.after(result?.clean_hems);
    } catch (error) {
      toast(`Clean hems not run: ${error.message}`);
    } finally {
      busy = false;
      draw();
    }
  }

  async function undo() {
    if (busy || !state()?.can_undo) return;
    busy = true;
    draw();
    try {
      await host.before();
      const result = await api.cleanHemsUndo(host.item().name);
      toast(`Clean hems undone: ${result?.undone?.faces ?? 0} faces taken out of the edits`, { ms: 4000 });
      await host.after(result?.clean_hems);
    } catch (error) {
      toast(`Clean hems not undone: ${error.message}`);
    } finally {
      busy = false;
      draw();
    }
  }

  return { button: runButton, draw, note };
}
