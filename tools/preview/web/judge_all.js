// The Aligned tab's header button "Queue auto judging (N)" (user request 2026-12-16):
// sits right next to the Aligned sorting dropdown in #filters, queueing `aligned_judge_all`
// for every unapproved, unjudged Aligned set (ordered: own-shoe outfits first, then barefoot
// outfits so they benefit from the updated donor shoe catalog, then armour).
import { api } from './api.js';
import { confirmDialog } from './confirm.js';
import { refresh } from './state.js';
import { toast } from './toast.js';
import { button } from './util.js';

function judgeable(alignedCards) {
  return (alignedCards || []).filter(card =>
    card?.type === 'character' && card.id?.startsWith('set:')
    && !card.aligned_judge?.done && !card.aligned_judge?.pending
    && !(card.badges || []).some(b => b?.tone === 'error'));
}

export function mountJudgeAll(container) {
  let waiting = [];
  let busy = false;
  const node = button('Queue auto judging', async () => {
    if (busy || !waiting.length) return;
    const chosen = waiting;
    const outfits = chosen.filter(c => c.kind === 'outfit').length;
    const armours = chosen.filter(c => c.kind !== 'outfit').length;
    const parts = [];
    if (outfits) parts.push(`${outfits} outfit${outfits === 1 ? '' : 's'}`);
    if (armours) parts.push(`${armours} armour set${armours === 1 ? '' : 's'}`);
    const msg = `Queue automatic visual judging (Gemini 4 Neon Medium) for ${chosen.length} unjudged Aligned set${chosen.length === 1 ? '' : 's'} (${parts.join(', ')})?\n\n`
      + '• Outfits with own shoes run first (enriching the Donor Shoe Catalog), then barefoot outfits (swapped + verified), then armour boots (malformed only flagged).\n'
      + '• Races you already manually edited are never overwritten, and no set is ever approved automatically.';
    if (!await confirmDialog({ title: `Queue auto judging (${chosen.length})?`, lines: [msg], confirm: 'Queue' })) return;
    busy = true;
    node.disabled = true;
    try {
      const result = await api.queuePost({ op: 'aligned_judge_all', sets: chosen.map(c => c.name) });
      const q = (result.queued || []).length;
      const sk = Object.keys(result.skipped || {}).length;
      const fa = Object.keys(result.failed || {}).length;
      toast(`Queued auto judging for ${q} set${q === 1 ? '' : 's'}${sk ? ` (${sk} skipped)` : ''}${fa ? ` (${fa} failed)` : ''}`, { ms: 7000 });
    } catch (error) {
      toast(`Queue auto judging failed: ${error.message}`, { ms: 8000 });
    } finally {
      busy = false;
      node.disabled = !waiting.length;
    }
    refresh().catch(() => {});
  }, 'primary', 'Queue automatic visual judging (shoe joins, donor swaps for barefoot/malformed shoes, armour boot checks) for all unjudged Aligned sets');
  node.id = 'queue-auto-judge-all';
  node.hidden = true;
  container.append(node);
  return {
    update(tab, alignedCards) {
      waiting = judgeable(alignedCards);
      node.hidden = tab !== 'aligned' || !waiting.length;
      if (tab === 'aligned') {
        node.textContent = waiting.length ? `Queue auto judging (${waiting.length})` : 'Queue auto judging (0)';
        node.disabled = busy || !waiting.length;
      }
    },
  };
}
