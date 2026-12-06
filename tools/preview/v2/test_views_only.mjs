/** The pure parts of "Approve (views only)" (user request 2026-12-05; tools/preview/web/views_only.js): which cards get the extra verb, how it is
 * sent to the server, and what the Approved tab's "Release all views-only" button lists.
 *
 *     node --test tools/preview/v2/test_views_only.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  APPROVE_VIEWS_ONLY, landsInApproved, releasable, releaseAllDialog, releaseAllLabel, releaseAllToast, serverVerb, withViewsOnly,
} from '../web/views_only.js';

const concept = { id: 'concepts:one', type: 'character', kind: 'outfit', actions: ['provisional', 'approve', 'reject'] };

test('Approve (views only) sits right after Approve of every character card that lands in approved/', () => {
  assert.deepEqual(withViewsOnly(concept), ['provisional', 'approve', APPROVE_VIEWS_ONLY, 'reject']);
  assert.deepEqual(withViewsOnly({ id: 'provisional:two', type: 'character', actions: ['approve', 'unapprove'] }), ['approve', APPROVE_VIEWS_ONLY, 'unapprove']);
  assert.deepEqual(withViewsOnly({ id: 'archive:three', type: 'character', actions: ['approve', 'unarchive'] }), ['approve', APPROVE_VIEWS_ONLY, 'unarchive']);
  assert.deepEqual(withViewsOnly({ id: 'legacy:batch:01_plate', type: 'character', actions: ['approve', 'reject'] }), ['approve', APPROVE_VIEWS_ONLY, 'reject']);
  assert.deepEqual(withViewsOnly({ id: 'archlegacy:b:02_x', type: 'character', actions: ['approve', 'unarchive'] }), ['approve', APPROVE_VIEWS_ONLY, 'unarchive']);
});

test('the dialog may pass its own verb list (Archive added), and the extra verb is never added twice', () => {
  assert.deepEqual(withViewsOnly(concept, ['provisional', 'approve', 'reject', 'archive']), ['provisional', 'approve', APPROVE_VIEWS_ONLY, 'reject', 'archive']);
  const once = withViewsOnly(concept);
  assert.deepEqual(withViewsOnly(concept, once), once);
});

test('monsters, set cards of the model tabs and cards without Approve get nothing', () => {
  assert.deepEqual(withViewsOnly({ id: 'mconcept:Hobgoblin/codex3', type: 'monster', kind: 'monster', actions: ['provisional', 'approve', 'reject'] }),
    ['provisional', 'approve', 'reject']);
  assert.deepEqual(withViewsOnly({ id: 'monster:Hobgoblin/1', type: 'character', kind: 'monster', actions: ['approve'] }), ['approve']);
  assert.deepEqual(withViewsOnly({ id: 'set:s', type: 'character', actions: ['trash'] }), ['trash']);
  assert.deepEqual(withViewsOnly({ id: 'set:s', type: 'character', actions: ['approve', 'trash'] }), ['approve', 'trash']);     // a 3D card's approve is the LOD approval
  assert.deepEqual(withViewsOnly({ id: 'approved:four', type: 'character', actions: ['unapprove'] }), ['unapprove']);
  assert.deepEqual(withViewsOnly({ id: 'trash:one', type: 'character', actions: ['restore'] }), ['restore']);
  assert.deepEqual(withViewsOnly({ id: 'concepts:x' }), []);
  assert.deepEqual(withViewsOnly(null, []), []);
  assert.equal(landsInApproved(concept), true);
  assert.equal(landsInApproved({ ...concept, actions: ['reject'] }), false);
});

test('the verb is sent as approve with views_only, everything else is untouched', () => {
  assert.deepEqual(serverVerb(APPROVE_VIEWS_ONLY), { verb: 'approve', args: { views_only: true }, viewsOnly: true });
  assert.deepEqual(serverVerb(APPROVE_VIEWS_ONLY, { to: 'x' }), { verb: 'approve', args: { to: 'x', views_only: true }, viewsOnly: true });
  assert.deepEqual(serverVerb('approve', undefined), { verb: 'approve', args: undefined, viewsOnly: false });
  assert.deepEqual(serverVerb('reject', { a: 1 }), { verb: 'reject', args: { a: 1 }, viewsOnly: false });
});

const set = (name, state) => ({ id: `set:${name}`, name, title: name.replaceAll('_', ' '), views_only: state ? { state } : null });

test('Release all lists only the set cards whose views are complete, by name', () => {
  const cards = [set('zeta', 'done'), set('busy', 'waiting'), set('alpha', 'done'), set('plain', null), { id: 'concepts:early', name: 'early', views_only: { state: 'done' } }];
  assert.deepEqual(releasable(cards).map(c => c.name), ['alpha', 'zeta']);
  assert.equal(releaseAllLabel(cards), 'Release all views-only (2)');
  assert.equal(releaseAllLabel([set('busy', 'waiting')]), null);
  assert.equal(releaseAllLabel(undefined), null);
});

test('the confirmation names the sets and says what happens', () => {
  const one = releaseAllDialog(releasable([set('alpha', 'done')]));
  assert.equal(one.title, 'Release 1 views-only set for conversion?');
  assert.equal(one.confirm, 'Release 1');
  assert.equal(one.lines[0], 'alpha');
  assert.match(one.lines[1], /convert list/);
  const many = releaseAllDialog(Array.from({ length: 15 }, (_, i) => set(`s${String(i).padStart(2, '0')}`, 'done')), 3);
  assert.equal(many.title, 'Release 15 views-only sets for conversion?');
  assert.equal(many.lines[0], 's00, s01, s02 and 12 more');
});

test('the toast reports released, skipped and failed sets', () => {
  assert.equal(releaseAllToast({ released: ['a', 'b'], skipped: {}, failed: {} }), 'Released 2 sets: they will be converted');
  assert.equal(releaseAllToast({ released: ['a'], skipped: { b: 'its views are not complete yet' }, failed: {} }),
    'Released 1 set: it will be converted · 1 skipped (its views are not complete yet)');
  assert.equal(releaseAllToast({ released: [], skipped: {}, failed: { c: 'KeyError: x' } }), 'Nothing was released · 1 failed (c: KeyError: x)');
  assert.equal(releaseAllToast(undefined), 'Nothing was released');
});
