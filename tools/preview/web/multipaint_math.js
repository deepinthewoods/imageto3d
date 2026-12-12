// Pure helpers of the Multi-paint view (user request 2026-12-11; multipaint.js): the page layout, the region keys and the view maths of the
// synchronised navigation. No DOM, no three.js (node --test tools/preview/v2/test_multipaint.mjs).
//
// A view is nav.js's {yaw, pitch, dist} about a pivot: the camera sits at pivot + dist * (0, 0, 1) turned by Euler(pitch, yaw, 0, 'YXZ'),
// so yaw 0 / pitch 0 looks from +z (the front view, numpad 1) and a negative pitch looks from above.

/** Pages x columns: the race stems; the top row is `_male`, the bottom row `_female` (there is no gnome_male: an empty cell). */
export const PAGES = [['human', 'elf', 'halfling'], ['dwarf', 'orc', 'gnome']];
export const GENDERS = ['male', 'female'];

/** The race id of cell `index` (0..5: the top row left to right, then the bottom row) of `page`. */
export const cellRace = (page, index) => `${PAGES[page][index % 3]}_${GENDERS[Math.floor(index / 3)]}`;

/**
 * The region keys (top-row digits; Home = whole): `region` = the key of the server's `regions.keys` (paint_labels.regions), `az` = degrees
 * round the up axis from the front (positive = towards the model's anatomical RIGHT), `el` = degrees above the horizon (negative = below).
 */
export const REGION_KEYS = {
  Digit1: { region: 'neck', az: 0, el: 15, label: 'neck' },
  Digit2: { region: 'upper_arm_r', az: 60, el: 12, label: 'right upper arm' },
  Digit3: { region: 'wrist_r', az: 45, el: 12, label: 'right wrist' },
  Digit4: { region: 'upper_arm_l', az: -60, el: 12, label: 'left upper arm' },
  Digit5: { region: 'wrist_l', az: -45, el: 12, label: 'left wrist' },
  Digit6: { region: 'foot_r', az: 45, el: 25, label: 'right foot' },
  Digit7: { region: 'leg_r', az: 30, el: 0, label: 'right leg' },
  Digit8: { region: 'foot_l', az: -45, el: 25, label: 'left foot' },
  Digit9: { region: 'leg_l', az: -30, el: 0, label: 'left leg' },
  Digit0: { region: 'pelvis', az: 0, el: -35, label: 'pelvis (from below)' },
  Home: { region: 'whole', az: 0, el: 0, label: 'whole model' },
};
export const WHOLE = REGION_KEYS.Home;
export const regionSpec = region => Object.values(REGION_KEYS).find(spec => spec.region === region) ?? null;

/** {yaw, pitch} of a camera that sits in direction `dir` ([x, y, z], any length) from its pivot. */
export function viewOfDirection(dir) {
  const len = Math.hypot(dir[0], dir[1], dir[2]) || 1;
  return { yaw: Math.atan2(dir[0] / len, dir[2] / len), pitch: -Math.asin(Math.min(1, Math.max(-1, dir[1] / len))) };
}

/**
 * {yaw, pitch} of a view from `azimuth` degrees round the up axis (0 = the front, +z; positive = towards `right`, the model's horizontal
 * unit vector to its anatomical right, from the data) and `elevation` degrees above the horizon.
 */
export function viewOfAngles(azimuth, elevation, right = [-1, 0, 0]) {
  const az = azimuth * Math.PI / 180;
  const el = elevation * Math.PI / 180;
  const c = Math.cos(el);
  return viewOfDirection([c * Math.sin(az) * right[0], Math.sin(el), c * (Math.cos(az) + Math.sin(az) * right[2])]);
}

/** What changed between two views: the {yaw, pitch} differences and the zoom `factor` (new dist / old dist). */
export function viewDelta(before, after) {
  return { yaw: after.yaw - before.yaw, pitch: after.pitch - before.pitch, factor: before.dist > 0 ? after.dist / before.dist : 1 };
}

/** `view` turned and zoomed by a delta, about its own pivot (the pivot is not part of a delta). */
export function applyViewDelta(view, delta) {
  return { yaw: view.yaw + delta.yaw, pitch: view.pitch + delta.pitch, dist: view.dist * delta.factor };
}

/** Two deltas in a row as one (what a pane that loads later has to catch up with). */
export function addDelta(a, b) {
  return { yaw: a.yaw + b.yaw, pitch: a.pitch + b.pitch, factor: a.factor * b.factor };
}
export const NO_DELTA = Object.freeze({ yaw: 0, pitch: 0, factor: 1 });

/** The roles of several painters as one list: every name once in first-seen order, the `remove` role last. `lists` = painter.roles() | null. */
export function unionRoles(lists) {
  const names = [];
  const colors = {};
  let remove = null;
  for (const roles of lists) {
    if (!roles) continue;
    if (roles.remove) remove = roles.remove;
    for (const name of roles.names) {
      if (!names.includes(name)) names.push(name);
      colors[name] ??= roles.colors[name];
    }
  }
  if (remove && names.includes(remove)) { names.splice(names.indexOf(remove), 1); names.push(remove); }
  return { names, colors, remove };
}

/** The camera's offset direction for a view: (0, 0, 1) turned by Euler(pitch, yaw, 0, 'YXZ') (nav.js). */
export const viewDirection = ({ yaw, pitch }) => [Math.sin(yaw) * Math.cos(pitch), -Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch)];

/**
 * The camera distance at which everything inside `box` ([[lo], [hi]], world) is in the picture when the camera looks at `pivot` from
 * `view` {yaw, pitch}: the box's eight corners are projected on the camera's own right / up axes and BOTH the pane's width and height
 * are fitted (perspective, vertical field of view `fov` degrees, `aspect` = width / height), with `margin` (1.15 = 15 % free space
 * round the region). The pivot stays in the middle of the pane, so a box that lies to one side of it is fitted by its far side.
 */
export function fitBoxDistance(box, pivot, view, { fov = 40, aspect = 1, margin = 1.15 } = {}) {
  const d = viewDirection(view);                               // towards the camera
  const r = [Math.cos(view.yaw), 0, -Math.sin(view.yaw)];      // the camera's right
  const u = [d[1] * r[2] - d[2] * r[1], d[2] * r[0] - d[0] * r[2], d[0] * r[1] - d[1] * r[0]];   // its up (d x r)
  const tanV = Math.tan(fov * Math.PI / 360);
  const tanH = tanV * Math.max(aspect, 1e-6);
  let dist = 0;
  for (let i = 0; i < 8; i++) {
    const p = [0, 1, 2].map(k => box[(i >> k) & 1][k] - pivot[k]);
    const dot = a => p[0] * a[0] + p[1] * a[1] + p[2] * a[2];
    dist = Math.max(dist, dot(d) + margin * Math.max(Math.abs(dot(r)) / tanH, Math.abs(dot(u)) / tanV));
  }
  return dist;
}
