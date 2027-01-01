// node tools/preview/v2/test_amount_groups.mjs : the Amount groups of the Aligned modal (tools/preview/web/amount_groups.js).
import assert from 'node:assert/strict';
import { approvedBefore, approvedOf, groupMax, groupMin, groupOfSlot, groupRows, legacyServer, limbGroup, savedOf, LIMB_MORPH_GROUP, MORPH_GAIN, MORPH_GROUPS, NO_AUTO, SIGNED_GROUPS, TITLES, morphWeight } from '../web/amount_groups.js';

const ids = rows => rows.map(([g]) => g);
let n = 0;
const test = (name, fn) => { fn(); n++; console.log(`ok ${name}`); };

test('armour rows: body, gloves, boots, each morph slider under its limb', () => {
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'boots'] })), ['body', 'gloves', 'boots']);
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'boots', 'glove_size', 'boot_tops'] })), ['body', 'gloves', 'glove_size', 'boots', 'boot_tops']);
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'boots', 'shoulders'] })), ['body', 'shoulders', 'gloves', 'boots']);
});
test('Knee size (a plate set with knee cops) sits under Body, only when the server lists it', () => {
  assert.deepEqual(groupRows('armour', { groups: ['body', 'gloves', 'boots', 'glove_size', 'boot_tops', 'knee_size'] }),
    [['body', 'Body'], ['knee_size', 'Knee size'], ['gloves', 'Gloves'], ['glove_size', 'Slim gloves'], ['boots', 'Boots'], ['boot_tops', 'Boot tops']]);
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'boots', 'shoulders', 'knee_size'] })), ['body', 'shoulders', 'knee_size', 'gloves', 'boots']);
  assert.deepEqual(ids(groupRows('outfit', { shoes: true, groups: ['outfit', 'shoes', 'knee_size'] })), ['outfit', 'shoes']);
  assert.equal(approvedOf({ body: 60, gloves: 30, boots: 30 }, 'knee_size', 'armour'), 0);
  assert.equal(approvedBefore({ body: 60, gloves: 30, boots: 30 }, 'knee_size'), true);
  assert.equal(approvedBefore({ body: 60, gloves: 30, boots: 30, knee_size: 40 }, 'knee_size'), false);
});
test('a race without legs has only gloves', () => {
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'shoulders', 'glove_size'] })), ['body', 'shoulders', 'gloves', 'glove_size']);
  assert.deepEqual(ids(groupRows('armour', { groups: null, legs: false })), ['body', 'gloves']);
  assert.deepEqual(ids(groupRows('armour', { groups: null, legs: true })), ['body', 'gloves', 'boots']);
});
test('an old server keeps its one limbs group', () => {
  assert.ok(legacyServer(['body', 'limbs']));
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'limbs'] })), ['body', 'limbs']);
  assert.equal(limbGroup(['body', 'limbs'], 'lower_arm'), 'limbs');
  assert.equal(limbGroup(['body', 'gloves', 'boots'], 'lower_arm'), 'gloves');
  assert.equal(limbGroup(null, 'lower_leg'), 'boots');
});
test('outfit rows: shoe morph sliders and Boot tops only when the server lists them', () => {
  assert.deepEqual(groupRows('outfit', { shoes: false, groups: ['outfit', 'shoes'] }), [['outfit', 'Amount']]);
  assert.deepEqual(ids(groupRows('outfit', { shoes: true, groups: ['outfit', 'shoes'] })), ['outfit', 'shoes']);
  assert.deepEqual(ids(groupRows('outfit', { shoes: true, groups: ['outfit', 'shoes', 'shoulders', 'boot_tops', 'boot_top_fit', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch'] })),
    ['outfit', 'shoulders', 'shoes', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch', 'boot_tops', 'boot_top_fit']);
  assert.deepEqual(ids(groupRows('armour', { groups: ['body', 'gloves', 'boots', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch', 'boot_tops', 'boot_top_fit'] })),
    ['body', 'gloves', 'boots', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch', 'boot_tops', 'boot_top_fit']);
});
test('slots', () => {
  assert.equal(groupOfSlot('lower_arm.r'), 'gloves');
  assert.equal(groupOfSlot('lower_arm_handfit.l'), 'gloves');
  assert.equal(groupOfSlot('lower_leg.l'), 'boots');
  assert.equal(groupOfSlot('lower_leg_footfit.r'), 'boots');
  assert.equal(groupOfSlot('torso'), 'body');
  assert.equal(groupOfSlot('lower_leg.r', 'outfit'), 'shoes');
  assert.deepEqual(LIMB_MORPH_GROUP, { lower_arm: 'glove_size', lower_leg: 'boot_tops' });
  assert.deepEqual(MORPH_GROUPS, {
    glove_size: 'glove_size', hand_shape: 'hand_shape', boot_tops: 'boot_top', boot_top_fit: 'boot_top_fit', knee_size: 'knee_cop',
    shoe_fit: 'shoe_fit', shoe_height: 'shoe_height', toe_point: 'toe_point', sole_level: 'sole_level', shoe_pitch: 'shoe_pitch',
  });
  assert.deepEqual(NO_AUTO, ['knee_size', 'boot_top_fit']);
});
test('a saved limbs value counts for gloves and boots until one has its own', () => {
  assert.equal(savedOf({ body: 40, limbs: 25 }, 'gloves'), 25);
  assert.equal(savedOf({ body: 40, limbs: 25 }, 'boots'), 25);
  assert.equal(savedOf({ limbs: 25, gloves: 60 }, 'gloves'), 60);
  assert.equal(savedOf({ limbs: 25 }, 'body'), undefined);
  assert.equal(savedOf({ limbs: 25 }, 'glove_size'), undefined);
  assert.equal(savedOf(undefined, 'gloves'), undefined);
  assert.equal(savedOf({ gloves: 0 }, 'gloves'), 0);
});
test('approved values: old limbs approvals, shoulders, morph groups', () => {
  assert.equal(approvedOf({ body: 60, limbs: 30 }, 'gloves', 'armour'), 30);
  assert.equal(approvedOf({ body: 60, limbs: 30 }, 'boots', 'armour'), 30);
  assert.equal(approvedOf({ body: 60, gloves: 10, boots: 20 }, 'boots', 'armour'), 20);
  assert.equal(approvedOf({ body: 60, limbs: 30 }, 'shoulders', 'armour'), 60);
  assert.equal(approvedOf({ outfit: 45 }, 'shoulders', 'outfit'), 45);
  assert.equal(approvedOf({ body: 60, limbs: 30 }, 'glove_size', 'armour'), 0);
  assert.equal(approvedOf({ outfit: 45, shoes: 5 }, 'boot_tops', 'outfit'), 0);
  assert.equal(approvedOf({ body: 60, gloves: 1, boots: 2, glove_size: 70 }, 'glove_size', 'armour'), 70);
  assert.equal(approvedOf(undefined, 'gloves', 'armour'), undefined);
});
test('an approval older than a group', () => {
  assert.equal(approvedBefore({ body: 60, limbs: 30 }, 'gloves'), true);
  assert.equal(approvedBefore({ body: 60, limbs: 30 }, 'boots'), true);
  assert.equal(approvedBefore({ body: 60, limbs: 30 }, 'body'), false);
  assert.equal(approvedBefore({ body: 60, gloves: 30, boots: 30 }, 'gloves'), false);
  assert.equal(approvedBefore({ body: 60, gloves: 30, boots: 30 }, 'boot_tops'), true);
  assert.equal(approvedBefore({ body: 60, gloves: 30, boots: 30, boot_tops: 0 }, 'boot_tops'), false);
  assert.equal(approvedBefore(undefined, 'gloves'), false);
});
test('morph weights: Boot tops has twice the range (user 2026-12-06), the other radial sliders keep gain 1', () => {
  assert.deepEqual(MORPH_GAIN, { glove_size: 1, hand_shape: 1, boot_tops: 2, boot_top_fit: 2, knee_size: 1, shoe_fit: 1, shoe_height: 1, toe_point: 1, sole_level: 1, shoe_pitch: 1 });
  assert.deepEqual(Object.keys(MORPH_GAIN).sort(), Object.keys(MORPH_GROUPS).sort());
  assert.equal(morphWeight('boot_tops', 0), 0);
  assert.equal(morphWeight('boot_tops', 50), 1);          // the old 100
  assert.equal(morphWeight('boot_tops', 100), 2);
  assert.equal(morphWeight('boot_top_fit', 0), 0);
  assert.equal(morphWeight('boot_top_fit', 50), 1);       // cleared at 50%
  assert.equal(morphWeight('boot_top_fit', 100), 2);
  assert.equal(morphWeight('glove_size', 100), 1);
  assert.equal(morphWeight('knee_size', 60), 0.6);
  assert.equal(morphWeight('shoe_fit', 80), 0.8);
  assert.equal(morphWeight('shoe_height', -40), -0.4);
  assert.equal(morphWeight('toe_point', 70), 0.7);
  assert.equal(morphWeight('sole_level', -50), -0.5);
  assert.equal(morphWeight('shoe_pitch', -30), -0.3);
  assert.deepEqual(SIGNED_GROUPS, ['shoe_height', 'sole_level', 'shoe_pitch']);
  assert.equal(groupMin('shoe_height'), -100);
  assert.equal(groupMax('shoe_height'), 100);
  assert.equal(groupMin('shoe_pitch'), -200);
  assert.equal(groupMax('shoe_pitch'), 200);
  assert.equal(groupMin('sole_level'), -100);
  assert.equal(groupMax('sole_level'), 100);
  assert.equal(groupMin('toe_point'), 0);
  assert.equal(groupMax('toe_point'), 100);
  assert.equal(groupMin('outfit'), 0);
  assert.equal(groupMax('outfit'), 100);
  assert.equal(morphWeight('shoe_pitch', 130), 1.3);
  assert.equal(morphWeight('something_else', 40), 0.4);
  assert.match(TITLES.boot_tops, /50 = clear of the thigh.*100 = twice that/);
});
console.log(`${n} tests passed`);
