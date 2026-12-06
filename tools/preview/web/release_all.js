// The Approved tab's header button "Release all views-only (N)" (user request 2026-12-05): releases every set that was approved with
// "Approve (views only)" and whose views are all complete (card.views_only.state === 'done'), after one confirmation that names them
// (POST /api/v2/queue {op: 'release_views_only', sets: [...the ones shown]}). Hidden outside the Approved tab and while nothing is waiting.
import { api } from './api.js';
import { confirmDialog } from './confirm.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { button } from './util.js';
import { releasable, releaseAllDialog, releaseAllLabel, releaseAllToast } from './views_only.js';

/** Append the button to the filter row `container`; `update(tab, approvedCards)` shows / hides it and sets its count. */
export function mountReleaseAll(container) {
  let waiting = [];
  let busy = false;
  const node = button('Release all views-only', async () => {
    if (busy || !waiting.length) return;
    const chosen = waiting;
    if (!await confirmDialog(releaseAllDialog(chosen))) return;
    busy = true;
    node.disabled = true;
    try {
      const result = await api.queuePost({ op: 'release_views_only', sets: chosen.map(card => card.name) });
      toast(releaseAllToast(result), { ms: 8000 });
    } catch (error) {
      toast(`Release failed: ${error.message}`, { ms: 8000 });
    } finally {
      busy = false;
      node.disabled = false;
    }
    refresh().catch(() => {});
  }, 'primary', 'Add every views-only set whose views are complete to the convert list, so it is converted to 3D');
  node.id = 'release-views-only';
  node.hidden = true;
  container.append(node);
  return {
    update(tab, approvedCards) {
      waiting = releasable(approvedCards);
      const label = tab === 'approved' ? releaseAllLabel(approvedCards) : null;
      node.hidden = !label;
      if (label) node.textContent = label;
    },
  };
}
