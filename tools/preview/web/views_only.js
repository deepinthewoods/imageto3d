// "Approve (views only)" (user request 2026-12-05): pure helpers, no DOM (node --test tools/preview/v2/test_views_only.mjs).
// The verb is a client-side twin of Approve: actions.js sends it as POST /api/v2/action {verb: 'approve', args: {views_only: true}} and the server
// marks the set views-only instead of putting it on the convert list (tools/preview/v2/convert_list.py). Characters only: monsters keep their own flow.

export const APPROVE_VIEWS_ONLY = 'approve_views_only';
export const APPROVE_VIEWS_ONLY_LABEL = 'Approve (views only)';

// the card id types whose Approve lands a character set in approved/ (concepts, provisional, archive and the flat legacy entries)
const LANDING_TYPES = ['concepts', 'provisional', 'archive', 'legacy', 'archlegacy'];

/** Does Approve of this card land a character set in approved/ (so that Approve (views only) makes sense)? Monsters and every other card: no. */
export function landsInApproved(card) {
  if (!card || card.type === 'monster' || card.kind === 'monster') return false;
  const type = String(card.id || '').split(':')[0];
  return LANDING_TYPES.includes(type) && (card.actions || []).includes('approve');
}

/** The verbs to offer for a card: its own, with Approve (views only) right after Approve when that approval lands a character set in approved/. */
export function withViewsOnly(card, verbs = card?.actions || []) {
  const list = [...verbs];
  const at = list.indexOf('approve');
  if (at < 0 || !landsInApproved(card) || list.includes(APPROVE_VIEWS_ONLY)) return list;
  list.splice(at + 1, 0, APPROVE_VIEWS_ONLY);
  return list;
}

/** Turn a verb the UI offers into what the server takes: Approve (views only) is approve + views_only. */
export function serverVerb(verb, args) {
  return verb === APPROVE_VIEWS_ONLY ? { verb: 'approve', args: { ...(args || {}), views_only: true }, viewsOnly: true } : { verb, args, viewsOnly: false };
}

/** The set cards of the Approved tab whose views are all complete and that wait for a Release (card.views_only.state === 'done'), by name. */
export function releasable(cards) {
  return (cards || []).filter(card => card?.views_only?.state === 'done' && String(card.id || '').startsWith('set:'))
    .sort((a, b) => String(a.name).localeCompare(String(b.name)));
}

/** Text of the confirmation of "Release all views-only": title, the sets (at most `max` named) and what happens. */
export function releaseAllDialog(cards, max = 12) {
  const n = cards.length;
  const names = cards.map(card => card.title || card.name);
  const shown = names.slice(0, max).join(', ') + (n > max ? ` and ${n - max} more` : '');
  return {
    title: `Release ${n} views-only set${n === 1 ? '' : 's'} for conversion?`,
    lines: [shown,
      'Each set is added to the convert list. The convert worker then converts it to 3D automatically (Tripo credits when the setting allows, else Hyper3D), like any other approved set.'],
    confirm: `Release ${n}`,
  };
}

/** The toast of an answer of op release_views_only {released, skipped, failed}. */
export function releaseAllToast(result) {
  const released = (result?.released || []).length;
  const skipped = Object.keys(result?.skipped || {}).length;
  const failed = Object.entries(result?.failed || {});
  const parts = [released ? `Released ${released} set${released === 1 ? ': it will' : 's: they will'} be converted` : 'Nothing was released'];
  if (skipped) parts.push(`${skipped} skipped (${Object.values(result.skipped)[0]}${skipped > 1 ? ', ...' : ''})`);
  if (failed.length) parts.push(`${failed.length} failed (${failed[0][0]}: ${failed[0][1]})`);
  return parts.join(' · ');
}

/** The label of the header button ("Release all views-only (3)") or null when nothing is waiting. */
export function releaseAllLabel(cards) {
  const n = releasable(cards).length;
  return n ? `Release all views-only (${n})` : null;
}
