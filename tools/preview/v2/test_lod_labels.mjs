/** The LOD menu labels and order (tools/preview/web/util.js): standard levels keep "0.2%", the opt-in colour levels (user 2026-11-29) read "0.2C"
 * and sit right after their standard level.
 *
 *     node --test tools/preview/v2/test_lod_labels.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { lodLabel, lodOrder } from '../web/util.js';

test('standard labels are unchanged, colour levels read 0.4C / 0.2C / 0.1C', () => {
  assert.deepEqual(['0p4', '0p2', '0p1', '0p8'].map(lodLabel), ['0.4%', '0.2%', '0.1%', '0.8%']);
  assert.deepEqual(['0p4c', '0p2c', '0p1c'].map(lodLabel), ['0.4C', '0.2C', '0.1C']);
});

test('menu order: 0p4, 0p4c, 0p2, 0p2c, 0p1, 0p1c; a unit without colour levels keeps 0p4, 0p2, 0p1', () => {
  assert.deepEqual(lodOrder(['0p1', '0p2c', '0p4', '0p1c', '0p2', '0p4c']), ['0p4', '0p4c', '0p2', '0p2c', '0p1', '0p1c']);
  assert.deepEqual(lodOrder(['0p1', '0p4', '0p2']), ['0p4', '0p2', '0p1']);
  assert.deepEqual(lodOrder(['0p2', '0p4c']), ['0p4c', '0p2']);
  assert.deepEqual(lodOrder(['0p4', '0p8', '0p6']), ['0p8', '0p6', '0p4']);
});
