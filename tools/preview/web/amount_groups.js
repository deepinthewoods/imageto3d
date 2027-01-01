// The Amount groups of the Aligned / Completed modal (pure helpers, no imports: also run by tools/preview/v2/test_amount_groups.mjs).
//
// Armour (user 2026-12-05, DESIGN_PHASE3.md S): the gloves and the boots each have their own Amount (`gloves`, `boots`; one group `limbs`
// for both before). A `limbs` value saved or approved before the split counts for both until one of them is saved (the server then writes
// both and drops it). A race without legs (the gnome) has no `boots`.
// Radial morph sliders (tools/layers/limb_morphs.py): `glove_size` ("Slim gloves": the morph target `glove_size`, 0 = as built, 100 = as
// tight on the arm as the body allows, no automatic value) and `boot_tops` ("Boot tops": the target `boot_top`, the boot shaft above the knee
// flared out of the thigh; armour boots and an outfit's own knee-join shoes; automatic value). A race has them only while the server lists
// the group (`item.amount_groups[race]`: a shown slot has the target); an approval from before them shows 0.
// `knee_size` ("Knee size", user 2026-12-05; DESIGN_PHASE3.md T): the knee cops of a plate set with knee cops (the torso layer's morph target
// `knee_cop`: each cop scaled about its knee joint, so it overlaps the boot top); 0 = as built, no automatic value; under the Body slider.

export const DEFAULT_AMOUNT = 0;
export const LEGACY_LIMBS = 'limbs';
/** limb slot stem -> its Amount group. */
export const LIMB_GROUPS = { lower_arm: 'gloves', lower_leg: 'boots' };
/** radial morph group -> the morph target of the layer GLB it drives. */
export const SHOE_MORPH_GROUPS = ['shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch'];
export const MORPH_GROUPS = {
  glove_size: 'glove_size', hand_shape: 'hand_shape', boot_tops: 'boot_top', boot_top_fit: 'boot_top_fit', knee_size: 'knee_cop',
  shoe_fit: 'shoe_fit', shoe_height: 'shoe_height', toe_point: 'toe_point', sole_level: 'sole_level', shoe_pitch: 'shoe_pitch',
};
/**
 * Group-specific slider value (0..100, -100..100 for signed groups, or -200..200 for `shoe_pitch`) -> morph weight multiplier of a radial morph group (user 2026-12-06: Boot tops has
 * twice the range, app-side, no layer rebuild: 100 = weight 2 = twice the built flare, 50 = the old 100; user 2026-12-19: Boot top fit also
 * uses gain 2 so 50 = cleared, 100 = twice that). Mirrored by catalog.MORPH_GAIN; ready.json records it as `amount_gain`.
 */
export const MORPH_GAIN = { glove_size: 1, hand_shape: 1, boot_tops: 2, boot_top_fit: 2, knee_size: 1, shoe_fit: 1, shoe_height: 1, toe_point: 1, sole_level: 1, shoe_pitch: 1 };
/** The morph weight a radial morph group's group-specific slider value drives (a group without a gain counts 1). */
export const morphWeight = (group, value) => (value / 100) * (MORPH_GAIN[group] ?? 1);
/** limb slot stem -> its radial morph group. */
export const LIMB_MORPH_GROUP = { lower_arm: 'glove_size', lower_leg: 'boot_tops' };
/** Groups that never have an automatic value (no "auto" mark; the reset goes back to 0). */
export const NO_AUTO = ['knee_size', 'boot_top_fit'];
/** Bipolar sliders that go negative with 0 = as built (user 2026-12-13; shoe_pitch widened to -200..200 = +/-40 deg, user 2026-12-16). */
export const SIGNED_GROUPS = ['shoe_height', 'sole_level', 'shoe_pitch'];
export const WIDE_GROUPS = { shoe_pitch: [-200, 200] };
export const groupMin = group => (group in WIDE_GROUPS ? WIDE_GROUPS[group][0] : (SIGNED_GROUPS.includes(group) ? -100 : 0));
export const groupMax = group => (group in WIDE_GROUPS ? WIDE_GROUPS[group][1] : 100);
export const LABELS = {
  outfit: 'Outfit', shoes: 'Shoes', body: 'Body', shoulders: 'Shoulders', gloves: 'Gloves', boots: 'Boots', limbs: 'Gloves & boots',
  glove_size: 'Slim gloves', hand_shape: 'Hand shape', boot_tops: 'Boot tops', boot_top_fit: 'Boot top fit', knee_size: 'Knee size',
  shoe_fit: 'Shoe fit', shoe_height: 'Shoe height', toe_point: 'Toe point', sole_level: 'Sole level', shoe_pitch: 'Shoe pitch',
};
export const TITLES = {
  glove_size: 'Uniformly slims the gloves towards the arm and hand while preserving shape: 0 = as built, 100 = tightest safe fit',
  hand_shape: 'Conforms the glove hand and fingers smoothly toward the base game hand silhouette: 0 = as built, 100 = full hand match',
  boot_tops: 'Flares the boot shaft above the knee out of the thigh: 0 = as built, 50 = clear of the thigh everywhere above the knee, 100 = twice that',
  boot_top_fit: 'Pushes only the poking-through parts of the boot top above the knee outwards (face-aware, clean areas stay untouched): 0 = as built, 50 = cleared, 100 = twice that',
  knee_size: 'Scales the knee cops about the knees so they overlap the boot tops: 0 = as built, 100 = 1.4 times the size',
  shoe_fit: 'Horizontally stretches only the length and width of the shoe/boot where it falls short of the foot (no vertical inflation): 0 = as built, 100 = full horizontal fit',
  shoe_height: 'Adjusts the top/instep height of the shoe independently (sole stays grounded): -100 = lower top, 0 = as built, +100 = raise top to clear base foot',
  toe_point: 'Shapes and extends the front of the shoe towards the base foot silhouette (pointier on humans/elves, wider on halflings): 0 = as built, 100 = full forefoot match',
  sole_level: 'Moves the bottom of the shoe independently up or down: -100 = -45 mm down, 0 = as built, +100 = +45 mm up',
  shoe_pitch: 'Pitches the foot around the ankle joint: -200 = -40° downward, 0 = as built, +100 = +20° upward, +200 = +40° upward',
};

/** The server still has the one `limbs` group (an app not restarted since the split): its groups are used as they are. */
export const legacyServer = groups => Array.isArray(groups) && groups.includes(LEGACY_LIMBS);

/**
 * The slider rows of a race: [[group, label]]. `groups` = the server's list for the race (`item.amount_groups[race]`, null before the 3D
 * approval / on an old server), `shoes` = an outfit with the Shoes control, `legs` = the race has lower legs (only read without `groups`).
 */
export function groupRows(kind, { shoes = false, groups = null, legs = true } = {}) {
  const has = g => Array.isArray(groups) && groups.includes(g);
  if (kind === 'outfit') {
    return [['outfit', shoes ? 'Outfit' : 'Amount'], ...(has('shoulders') ? [['shoulders', LABELS.shoulders]] : []),
      ...(shoes ? [['shoes', LABELS.shoes]] : []),
      ...SHOE_MORPH_GROUPS.filter(has).map(g => [g, LABELS[g]]),
      ...(has('boot_tops') ? [['boot_tops', LABELS.boot_tops]] : []),
      ...(has('boot_top_fit') ? [['boot_top_fit', LABELS.boot_top_fit]] : [])];
  }
  const rows = [['body', LABELS.body], ...(has('shoulders') ? [['shoulders', LABELS.shoulders]] : []),
    ...(has('knee_size') ? [['knee_size', LABELS.knee_size]] : [])];
  if (legacyServer(groups)) return [...rows, [LEGACY_LIMBS, LABELS.limbs]];
  rows.push(['gloves', LABELS.gloves]);
  if (has('glove_size')) rows.push(['glove_size', LABELS.glove_size]);
  if (has('hand_shape')) rows.push(['hand_shape', LABELS.hand_shape]);
  if (Array.isArray(groups) ? has('boots') : legs) rows.push(['boots', LABELS.boots]);
  for (const g of SHOE_MORPH_GROUPS) if (has(g)) rows.push([g, LABELS[g]]);
  if (has('boot_tops')) rows.push(['boot_tops', LABELS.boot_tops]);
  if (has('boot_top_fit')) rows.push(['boot_top_fit', LABELS.boot_top_fit]);
  return rows;
}

/** The Amount group of an armour limb slot stem (`lower_arm` / `lower_leg`) for a race with the server groups `groups`. */
export const limbGroup = (groups, limb) => (legacyServer(groups) ? LEGACY_LIMBS : LIMB_GROUPS[limb]);

/** Which Amount group a layer slot belongs to (an outfit's lower_leg.* / foot.* are its shoes; an armour's fitted variants go with their limb). */
export const groupOfSlot = (slot, kind = 'armour') => (kind === 'outfit' ? (/^(lower_leg|foot)\./.test(slot) ? 'shoes' : 'outfit')
  : slot === 'outfit' ? 'outfit' : slot === 'torso' ? 'body' : slot.startsWith('lower_arm') ? 'gloves' : slot.startsWith('lower_leg') ? 'boots' : null);

/** The saved value of a group in one race's saved map ({group: value} | undefined), with `limbs` standing in for gloves / boots; else undefined. */
export function savedOf(saved, group) {
  const own = saved?.[group];
  if (own != null) return own;
  return (group === 'gloves' || group === 'boots') && saved?.[LEGACY_LIMBS] != null ? saved[LEGACY_LIMBS] : undefined;
}

/**
 * The approval of a race (its frozen map) was made before `group` existed: a radial morph group it has no value of, or gloves / boots
 * approved as the one `limbs` value. While nothing was saved for such a group since, its automatic value is not a change of the approved
 * set (catalog._approved_before).
 */
export function approvedBefore(frozen, group) {
  if (!frozen) return false;
  if (group in MORPH_GROUPS) return frozen[group] == null;
  return (group === 'gloves' || group === 'boots') && frozen[group] == null && frozen[LEGACY_LIMBS] != null;
}

/**
 * The approved value of a group in one race's frozen map (aligned_approval.amount[race]), like catalog.frozen_amount: `limbs` for gloves /
 * boots approved before the split, the main group for Shoulders approved before the shoulder split, 0 for a radial morph group approved
 * before it existed. undefined without an approval of the race.
 */
export function approvedOf(frozen, group, kind) {
  if (!frozen) return undefined;
  const own = savedOf(frozen, group);
  if (own != null) return own;
  if (group === 'shoulders') return frozen[kind === 'outfit' ? 'outfit' : 'body'];
  if (group in MORPH_GROUPS) return DEFAULT_AMOUNT;
  return undefined;
}
