// The Approved tab's header buttons "Regenerate all failed (N)" and "Regenerate all held (N)" (user request 2026-12-26).
// Mounted in #filters beside "Release all views-only"; hidden outside the Approved tab and while nothing is actionable.
import { api } from './api.js';
import { confirmDialog } from './confirm.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { button } from './util.js';
import {
  failedSets, heldSets,
  regenerateFailedDialog, regenerateFailedLabel, regenerateFailedToast,
  regenerateHeldDialog, regenerateHeldLabel, regenerateHeldToast,
} from './approved_bulk.js';

/** Append both buttons to `container`; `update(tab, approvedCards)` shows / hides them and sets their counts. */
export function mountApprovedBulk(container) {
  let failedWaiting = [];
  let heldWaiting = [];
  let busyFailed = false;
  let busyHeld = false;

  const failedBtn = button('Regenerate all failed', async () => {
    if (busyFailed || !failedWaiting.length) return;
    const chosen = failedWaiting;
    if (!await confirmDialog(regenerateFailedDialog(chosen))) return;
    busyFailed = true;
    failedBtn.disabled = true;
    try {
      const result = await api.queuePost({ op: 'regenerate_failed', sets: chosen.map(card => card.name) });
      toast(regenerateFailedToast(result), { ms: 8000 });
    } catch (error) {
      toast(`Regenerate failed error: ${error.message}`, { ms: 8000 });
    } finally {
      busyFailed = false;
      failedBtn.disabled = false;
    }
    refresh().catch(() => {});
  }, '', 'Retry all failed view/front tasks (missing views only) and reset all maxed-out failed 3D conversion jobs');
  failedBtn.id = 'regenerate-all-failed';
  failedBtn.hidden = true;

  const heldBtn = button('Regenerate all held', async () => {
    if (busyHeld || !heldWaiting.length) return;
    const chosen = heldWaiting;
    if (!await confirmDialog(regenerateHeldDialog(chosen))) return;
    busyHeld = true;
    heldBtn.disabled = true;
    try {
      const result = await api.queuePost({ op: 'regenerate_held', sets: chosen.map(card => card.name) });
      toast(regenerateHeldToast(result), { ms: 8000 });
    } catch (error) {
      toast(`Regenerate held error: ${error.message}`, { ms: 8000 });
    } finally {
      busyHeld = false;
      heldBtn.disabled = false;
    }
    refresh().catch(() => {});
  }, '', 'Regenerate flagged/missing views of all supervisor-held units on the Approved tab (views-only sets excluded)');
  heldBtn.id = 'regenerate-all-held';
  heldBtn.hidden = true;

  container.append(failedBtn, heldBtn);

  return {
    update(tab, approvedCards) {
      failedWaiting = failedSets(approvedCards);
      heldWaiting = heldSets(approvedCards);
      const failLabel = tab === 'approved' ? regenerateFailedLabel(approvedCards) : null;
      const heldLabel = tab === 'approved' ? regenerateHeldLabel(approvedCards) : null;
      failedBtn.hidden = !failLabel;
      if (failLabel) failedBtn.textContent = failLabel;
      heldBtn.hidden = !heldLabel;
      if (heldLabel) heldBtn.textContent = heldLabel;
    },
  };
}
