// Run a verb on a card: optimistic removal from its tab, POST /api/v2/action, then an 8 s toast with Undo built from
// the response's `undo` ({verb, id, args?}). A refused or failed action puts the card back.
// The card leaves its tab at once (user 2026-12-11): nothing waits for the state to be read again after the server's HTTP 200 (that
// can take 20-30 s); the removal is "settled" (state.js) and stays until a state answer asked for AFTER the 200 replaces it.
import { api } from './api.js';
import { confirmDialog } from './confirm.js';
import { optimistic, refresh, TAB_KEYS } from './state.js';
import { toast } from './toast.js';
import { pretty } from './util.js';
import { APPROVE_VIEWS_ONLY, APPROVE_VIEWS_ONLY_LABEL, serverVerb } from './views_only.js';

const PAST = {
  provisional: 'Moved to Provisional',
  approve: 'Approved',
  reject: 'Rejected',
  unapprove: 'Unapproved',
  archive: 'Archived',
  unarchive: 'Unarchived',
  restore: 'Restored',
  trash: 'Moved to the trash:',
  drop_race: 'Dropped race of',
  undrop_race: 'Restored race of',
  complete: 'Completed',
  rollback: 'Rolled back',
};
const inflight = new Set();

export const verbLabel = verb => ({ provisional: 'Provisional', rollback: 'Roll back', complete: 'Complete', multi_paint: 'Multi-paint', [APPROVE_VIEWS_ONLY]: APPROVE_VIEWS_ONLY_LABEL }[verb]
  || pretty(verb).replace(/^./, c => c.toUpperCase()));
export const verbClass = verb => (verb === 'approve' || verb === 'provisional' || verb === 'restore' ? 'primary'
  : verb === 'reject' || verb === 'trash' ? 'danger' : '');

export async function undoAction(undo) {
  try {
    // the descriptor carries the rev (and prior drop metadata) of the action it reverses: never re-fetched, so an undo can never
    // silently reverse a LATER decision (the server answers 409 instead)
    await api.action(undo.id, undo.verb, { args: undo.args, rev: undo.rev });
    toast('Undone');
  } catch (error) {
    if (!error.stale) toast(`Undo failed: ${error.message}`);
    else toast('Undo not applied: the item changed since');
  }
  refresh().catch(() => {});
}

/**
 * Drop / undrop one race of a set (set verbs, `rev` = the revision the user saw). The toast's Undo is the descriptor the server
 * returned: it carries the new rev and the earlier drop metadata, so it is never rebuilt from a fresh fetch. `onDone` runs after
 * the call and after an Undo (the caller reloads its item).
 */
export async function raceVerb(item, race, verb, { onDone } = {}) {
  let result = null;
  try {
    result = await api.action(item.id, verb, { rev: item.rev, args: { race } });
    toast(`${verb === 'drop_race' ? 'Dropped' : 'Restored'} ${pretty(race)}`, {
      undo: result?.undo ? async () => { await undoAction(result.undo); await onDone?.(); } : null,
    });
  } catch (error) {
    if (!error.conflict) toast(`${verbLabel(verb)} failed: ${error.message}`); // a 409 is reported by the conflict handler
  }
  await onDone?.();
  return result;
}

/**
 * A set verb was accepted (HTTP 200) and its answer names the stage the set is in NOW (`result.stage`, actions.py `_finish_set`): when
 * that is another tab than `tab`, the set's card leaves `tab` at once, without waiting for the next state read (user 2026-12-11).
 * When the set stays in `tab` (a 3D approval while its layers are built) `patch` (optional, only facts the action itself made true,
 * e.g. {locked: true}) is laid over the card instead. The edit is settled (state.js): a state answer asked for before the action
 * cannot bring the old card back. Returns the edit, or null when nothing was changed.
 */
export function cardSettled(tab, id, result, patch = null) {
  if (!tab || !String(id).startsWith('set:')) return null;
  const stage = result?.stage;
  const edit = typeof stage === 'string' && TAB_KEYS.includes(stage) && stage !== tab ? optimistic.remove(tab, id)
    : patch && (stage == null || stage === tab) ? optimistic.patch(tab, id, patch) : null;
  edit?.settle();
  return edit;
}

/**
 * runAction(card, 'approve', {tab: 'concepts'})
 *   'approve_views_only' (user 2026-12-05) = Approve with args.views_only: the same endpoint and checks, but the set is not put on the convert list
 *   removes (default true): the card leaves `tab` at once, before the server answers (set verbs that only edit a decision pass false;
 *     the card of a set then still leaves `tab` as soon as the server's answer says the set is in another stage: cardSettled)
 *   rev, args: forwarded to the server
 *   onError(error): runs first when the server refuses (the caller can handle a 409 itself, e.g. keep its dialog open)
 *   quiet: a 409 is not reported by the global conflict handler (onError words it)
 *   subject: the toast's name for the card, or a function (response) -> name
 * Resolves the response as soon as the server accepted (the state is read again in the background), or null when it failed or another
 * action on this card is still running.
 */
export async function runAction(card, verb, { tab, rev, args, removes = true, subject, onError, quiet = false } = {}) {
  if (inflight.has(card.id)) return null;
  const sent = serverVerb(verb, args);
  inflight.add(card.id);
  const edit = removes ? optimistic.remove(tab, card.id) : null;
  const withTag = (text, tone, title) => ({
    badges: [{ text, tone, title }, ...(card.badges || []).filter(b => b.text !== 'Approving...' && b.text !== 'Approved')],
  });
  const badgeEdit = !removes && verb === 'approve' ? optimistic.patch(tab, card.id, withTag('Approving...', 'info', 'Approval in progress')) : null;
  let result;
  try {
    result = await api.action(card.id, sent.verb, { rev, args: sent.args, quiet });
  } catch (error) {
    edit?.revert();
    badgeEdit?.revert();
    onError?.(error);
    if (!error.conflict) toast(`${verbLabel(verb)} failed: ${error.message}`); // a 409 is reported by the conflict handler
    return null;
  } finally {
    inflight.delete(card.id);
  }
  badgeEdit?.revert();
  // accepted: the removal stays until a state answer asked for from now on is applied (never an older one, never a failed refresh)
  const settledPatch = verb === 'approve' ? withTag('Approved', 'ok', 'Approved') : null;
  if (edit) edit.settle(); else cardSettled(tab, card.id, result, settledPatch);
  refresh().catch(() => { /* the poll will catch up */ });
  const warning = result?.warning ? ` · Warning: ${result.warning}` : '';
  const named = typeof subject === 'function' ? subject(result || {}) : subject;     // a function: the text may use the response (phase 5)
  toast(`${sent.viewsOnly ? 'Approved (views only):' : PAST[verb] || verbLabel(verb)} ${named || card.title || pretty(card.name)}${warning}`, {
    undo: result?.undo ? () => undoAction(result.undo) : null,
  });
  return result || {};
}

/**
 * Move a claimed set (an Approved / 3D / Aligned / Completed card) to the trash, after a confirmation (set verb `trash`, no rev).
 * Its files stay in place; the server stops its processing and refuses (409 `active`) while a conversion, a view job or a layer
 * build of the set is running: that message is shown as it is, for longer than a normal toast. The toast's Undo is the restore.
 * Resolves the response, or null when the user cancelled or the server refused.
 */
export async function trashSet(card, tab) {
  const name = card.title || pretty(card.name);
  const ok = await confirmDialog({
    title: `Move ${name} to the trash?`,
    lines: [
      'Its processing stops: no more views, conversions or layer builds, and it leaves this tab.',
      'Nothing is deleted or moved: its files stay where they are. Restore in the Trash tab brings it back to this stage.',
    ],
    confirm: 'Move to trash',
    danger: true,
  });
  if (!ok) return null;
  return runAction(card, 'trash', {
    tab,
    quiet: true,
    onError: error => { if (error.conflict) { toast(error.message, { ms: 20000 }); refresh().catch(() => {}); } },
  });
}
