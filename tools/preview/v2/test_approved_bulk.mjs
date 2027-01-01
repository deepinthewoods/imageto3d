/** Pure helper tests for the Approved tab's "Regenerate all failed" and "Regenerate all held" buttons (tools/preview/web/approved_bulk.js).
 *
 *     node --test tools/preview/v2/test_approved_bulk.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  failedSets, heldSets,
  regenerateFailedDialog, regenerateFailedLabel, regenerateFailedToast,
  regenerateHeldDialog, regenerateHeldLabel, regenerateHeldToast,
} from '../web/approved_bulk.js';

const setCard = (name, bulk) => ({ id: `set:${name}`, name, title: name.replaceAll('_', ' '), approved_bulk: bulk });

test('failedSets and heldSets pick only character set cards with actionable counts, sorted by name', () => {
  const cards = [
    setCard('zeta', { failed: { tasks: 1, convert_jobs: 0, total: 1 }, held: { retry_tasks: 1, regen_units: 0, regen_views: 0, total: 1 } }),
    setCard('alpha', { failed: { tasks: 0, convert_jobs: 2, total: 2 }, held: { retry_tasks: 0, regen_units: 0, regen_views: 0, total: 0 } }),
    setCard('beta', { failed: { tasks: 0, convert_jobs: 0, total: 0 }, held: { retry_tasks: 0, regen_units: 2, regen_views: 3, total: 2 } }),
    setCard('clean', null),
    { id: 'monster:Orc/1', name: 'Orc/1', approved_bulk: { failed: { tasks: 1, convert_jobs: 0, total: 1 }, held: { retry_tasks: 1, regen_units: 0, regen_views: 0, total: 1 } } },
  ];
  assert.deepEqual(failedSets(cards).map(c => c.name), ['alpha', 'zeta']);
  assert.deepEqual(heldSets(cards).map(c => c.name), ['beta', 'zeta']);
  assert.equal(regenerateFailedLabel(cards), 'Regenerate all failed (2)');
  assert.equal(regenerateHeldLabel(cards), 'Regenerate all held (2)');
  assert.equal(regenerateFailedLabel([setCard('clean', null)]), null);
  assert.equal(regenerateHeldLabel([setCard('clean', null)]), null);
});

test('confirmation dialogs name the sets and summarize counts', () => {
  const f = regenerateFailedDialog([
    setCard('s1', { failed: { tasks: 2, convert_jobs: 1, total: 3 }, held: { total: 0 } }),
    setCard('s2', { failed: { tasks: 0, convert_jobs: 3, total: 3 }, held: { total: 0 } }),
  ]);
  assert.equal(f.title, 'Regenerate failed items across 2 sets?');
  assert.equal(f.confirm, 'Regenerate failed (2)');
  assert.match(f.lines[1], /2 failed view\/front tasks/);
  assert.match(f.lines[1], /4 failed conversion jobs/);

  const h = regenerateHeldDialog([
    setCard('h1', { failed: { total: 0 }, held: { retry_tasks: 1, regen_units: 2, regen_views: 3, total: 3 } }),
  ]);
  assert.equal(h.title, 'Regenerate held items across 1 set?');
  assert.equal(h.confirm, 'Regenerate held (1)');
  assert.match(h.lines[1], /1 failed view\/front task/);
  assert.match(h.lines[1], /2 supervisor-held units \(3 flagged views set aside/);
  assert.match(h.lines[2], /Views-only sets are excluded/);
});

test('toasts summarize retried tasks, reset jobs, regenerated units, skipped and errored sets', () => {
  assert.equal(
    regenerateFailedToast({ sets: ['a', 'b'], tasks_retried: ['t1'], jobs_reset: ['j1', 'j2'], colab_requeued: ['c1'], skipped: {}, failed: {} }),
    'Regenerating failed across 2 sets (1 view/front task, 2 conversion jobs, 1 Colab reduction requeued)',
  );
  assert.equal(
    regenerateFailedToast({ sets: [], tasks_retried: [], jobs_reset: [], colab_requeued: [], skipped: { a: 'nothing failed to retry' }, failed: {} }),
    'Nothing failed was regenerated · 1 skipped (nothing failed to retry)',
  );
  assert.equal(
    regenerateHeldToast({ sets: ['a'], tasks_retried: ['t1'], units_regenerated: ['a/orc/outfit'], views_set_aside: 2, skipped: {}, failed: { b: 'busy' } }),
    'Regenerating held across 1 set (1 failed task retried, 1 unit queued (2 views set aside)) · 1 errored (b: busy)',
  );
  assert.equal(regenerateHeldToast(undefined), 'Nothing held was regenerated');
});
