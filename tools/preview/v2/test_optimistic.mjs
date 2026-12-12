/** Cards leave their tab at once (user 2026-12-11; tools/preview/web/state.js `settle`, actions.js `cardSettled`): after the server accepted
 * an action the card is removed / patched in the client state without waiting for the next state read, and a state answer that was asked
 * for BEFORE the action cannot bring the old card back.
 *
 *     node --test tools/preview/v2/test_optimistic.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';

// the browser bits api.js / util.js touch when they are imported
globalThis.document = { querySelector: () => null, getElementById: () => null, addEventListener() {} };
globalThis.location = { origin: 'http://test' };
const pending = [];                       // the GET /api/v2/state requests that are still open: {resolve(tabs)}
globalThis.fetch = () => new Promise(resolve => {
  pending.push({ answer: tabs => resolve({ ok: true, status: 200, text: async () => JSON.stringify({ tabs }) }) });
});

const { state, refresh, optimistic } = await import('../web/state.js');
const { cardSettled } = await import('../web/actions.js');
const ids = tab => state.tabs[tab].map(card => card.id);
const card = (id, extra = {}) => ({ id, ...extra });

test('a settled removal survives a state answer asked for before the action, and ends with one asked for after it', async () => {
  const before = refresh();                              // asked for BEFORE the action
  const old = pending.shift();
  const edit = optimistic.remove('3d', 'set:a');         // the action was accepted
  edit.settle();
  old.answer({ '3d': [card('set:a'), card('set:b')] });
  await before;
  assert.deepEqual(ids('3d'), ['set:b'], 'the older answer must not bring the card back');
  const after = refresh();                               // asked for AFTER it: the server's word
  pending.shift().answer({ '3d': [card('set:b')], aligned: [card('set:a')] });
  await after;
  assert.deepEqual(ids('3d'), ['set:b']);
  assert.deepEqual(ids('aligned'), ['set:a']);
  const again = refresh();                               // and the edit is gone: the server may list the card in 3D again
  pending.shift().answer({ '3d': [card('set:a'), card('set:b')] });
  await again;
  assert.deepEqual(ids('3d'), ['set:a', 'set:b']);
});

test('cardSettled: the card leaves the tab when the answer names another stage; a set that stays is only patched', async () => {
  const load = refresh();
  pending.shift().answer({ '3d': [card('set:a', { locked: false }), card('set:b', { locked: false })], aligned: [card('set:c')] });
  await load;
  assert.equal(cardSettled('3d', 'set:a', { stage: 'aligned' }, { locked: true }) !== null, true);
  assert.deepEqual(ids('3d'), ['set:b']);
  assert.equal(cardSettled('3d', 'set:b', { stage: '3d' }, { locked: true }) !== null, true);     // approved, its layers are being built
  assert.deepEqual(state.tabs['3d'], [{ id: 'set:b', locked: true }]);
  assert.equal(cardSettled('aligned', 'set:c', { stage: 'aligned' }), null, 'same stage, no patch: nothing changes');
  assert.equal(cardSettled('aligned', 'set:c', {}), null, 'an answer without a stage: nothing changes');
  assert.equal(cardSettled('aligned', 'monster:x/1', { stage: '3d' }), null, 'only sets');
  assert.deepEqual(ids('aligned'), ['set:c']);
  const next = refresh();
  pending.shift().answer({ '3d': [card('set:b', { locked: true })], aligned: [card('set:a'), card('set:c')] });
  await next;
  assert.deepEqual(ids('3d'), ['set:b']);
  assert.deepEqual(ids('aligned'), ['set:a', 'set:c']);
});

test('an edit that is not settled is put back by revert (a refused action)', async () => {
  const load = refresh();
  pending.shift().answer({ concepts: [card('c1'), card('c2')] });
  await load;
  const edit = optimistic.remove('concepts', 'c1');
  assert.deepEqual(ids('concepts'), ['c2']);
  edit.revert();
  assert.deepEqual(ids('concepts'), ['c1', 'c2']);
});
