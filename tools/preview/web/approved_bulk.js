// The Approved tab's header buttons "Regenerate all failed (N)" and "Regenerate all held (N)" (user request 2026-12-26):
// pure helpers, no DOM (node --test tools/preview/v2/test_approved_bulk.mjs).
// Both act on character set cards (`id: "set:<name>"`) using `card.approved_bulk` computed by progress.approved_bulk_summary:
//   - failed: retries failed view/front tasks (missing views only) and resets maxed-out failed 3D conversion jobs (.fails).
//   - held:   regenerates supervisor-held units (retries failed view/front tasks; sets aside only the flagged views, or all 4 if
//             none are named, on framing/colour-drift holds). Views-only holds are strictly excluded.

const isCharSet = card => Boolean(card && String(card.id || '').startsWith('set:'));
const byName = (a, b) => String(a.name).localeCompare(String(b.name));
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

/** Approved character set cards that have at least one failed view/front task or maxed-out failed 3D conversion job. */
export function failedSets(cards) {
  return (cards || []).filter(card => isCharSet(card) && (card.approved_bulk?.failed?.total || 0) > 0).sort(byName);
}

/** Approved character set cards that have at least one actionable supervisor-held unit (excluding views-only holds). */
export function heldSets(cards) {
  return (cards || []).filter(card => isCharSet(card) && (card.approved_bulk?.held?.total || 0) > 0).sort(byName);
}

/** Label of "Regenerate all failed (N)", or null when nothing is actionable. */
export function regenerateFailedLabel(cards) {
  const n = failedSets(cards).length;
  return n ? `Regenerate all failed (${n})` : null;
}

/** Label of "Regenerate all held (N)", or null when nothing is actionable. */
export function regenerateHeldLabel(cards) {
  const n = heldSets(cards).length;
  return n ? `Regenerate all held (${n})` : null;
}

function namedList(cards, max = 12) {
  const n = cards.length;
  const names = cards.map(card => card.title || card.name);
  return names.slice(0, max).join(', ') + (n > max ? ` and ${n - max} more` : '');
}

/** Confirmation dialog copy for "Regenerate all failed". */
export function regenerateFailedDialog(cards, max = 12) {
  const n = cards.length;
  const tasks = cards.reduce((s, c) => s + (c.approved_bulk?.failed?.tasks || 0), 0);
  const jobs = cards.reduce((s, c) => s + (c.approved_bulk?.failed?.convert_jobs || 0), 0);
  const parts = [];
  if (tasks) parts.push(`${plural(tasks, 'failed view/front task')} (resets to pending; generates missing views only)`);
  if (jobs) parts.push(`${plural(jobs, 'failed conversion job')} (clears .fails so the convert worker retries them)`);
  return {
    title: `Regenerate failed items across ${plural(n, 'set')}?`,
    lines: [
      namedList(cards, max),
      parts.length ? `Will retry: ${parts.join(' and ')}.` : 'Retries all failed view/front tasks and failed conversion jobs.',
      'Existing good views are kept; nothing is deleted.',
    ],
    confirm: `Regenerate failed (${n})`,
  };
}

/** Confirmation dialog copy for "Regenerate all held". */
export function regenerateHeldDialog(cards, max = 12) {
  const n = cards.length;
  const retryTasks = cards.reduce((s, c) => s + (c.approved_bulk?.held?.retry_tasks || 0), 0);
  const regenUnits = cards.reduce((s, c) => s + (c.approved_bulk?.held?.regen_units || 0), 0);
  const regenViews = cards.reduce((s, c) => s + (c.approved_bulk?.held?.regen_views || 0), 0);
  const parts = [];
  if (retryTasks) parts.push(`${plural(retryTasks, 'failed view/front task')} (missing views only)`);
  if (regenUnits) {
    parts.push(`${plural(regenUnits, 'supervisor-held unit')}`
      + (regenViews ? ` (${plural(regenViews, 'flagged view')} set aside into .concept_notes)` : ''));
  }
  return {
    title: `Regenerate held items across ${plural(n, 'set')}?`,
    lines: [
      namedList(cards, max),
      parts.length ? `Will regenerate: ${parts.join(' and ')}.` : 'Regenerates flagged/missing views of supervisor-held units.',
      'Only flagged views (or all 4 if a hold names no specific views) are set aside into .concept_notes and queued again. Views-only sets are excluded.',
    ],
    confirm: `Regenerate held (${n})`,
  };
}

/** Toast message for op `regenerate_failed`. */
export function regenerateFailedToast(result) {
  const sets = (result?.sets || []).length;
  const tasks = (result?.tasks_retried || []).length;
  const jobs = (result?.jobs_reset || []).length;
  const colab = (result?.colab_requeued || []).length;
  const skipped = Object.keys(result?.skipped || {}).length;
  const failed = Object.entries(result?.failed || {});
  const bits = [];
  if (tasks) bits.push(plural(tasks, 'view/front task'));
  if (jobs) bits.push(plural(jobs, 'conversion job'));
  if (colab) bits.push(`${plural(colab, 'Colab reduction')} requeued`);
  const parts = [sets
    ? `Regenerating failed across ${plural(sets, 'set')}${bits.length ? ` (${bits.join(', ')})` : ''}`
    : 'Nothing failed was regenerated'];
  if (skipped) parts.push(`${skipped} skipped (${Object.values(result.skipped)[0]}${skipped > 1 ? ', ...' : ''})`);
  if (failed.length) parts.push(`${failed.length} errored (${failed[0][0]}: ${failed[0][1]})`);
  return parts.join(' · ');
}

/** Toast message for op `regenerate_held`. */
export function regenerateHeldToast(result) {
  const sets = (result?.sets || []).length;
  const tasks = (result?.tasks_retried || []).length;
  const units = (result?.units_regenerated || []).length;
  const views = Number(result?.views_set_aside) || 0;
  const skipped = Object.keys(result?.skipped || {}).length;
  const failed = Object.entries(result?.failed || {});
  const bits = [];
  if (tasks) bits.push(`${plural(tasks, 'failed task')} retried`);
  if (units) bits.push(`${plural(units, 'unit')} queued${views ? ` (${plural(views, 'view')} set aside)` : ''}`);
  const parts = [sets
    ? `Regenerating held across ${plural(sets, 'set')}${bits.length ? ` (${bits.join(', ')})` : ''}`
    : 'Nothing held was regenerated'];
  if (skipped) parts.push(`${skipped} skipped (${Object.values(result.skipped)[0]}${skipped > 1 ? ', ...' : ''})`);
  if (failed.length) parts.push(`${failed.length} errored (${failed[0][0]}: ${failed[0][1]})`);
  return parts.join(' · ');
}
