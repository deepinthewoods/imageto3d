/** Multi-paint (user request 2026-12-11; tools/preview/web/multipaint.js): the pure parts in multipaint_math.js: the page layout, the region
 * keys, the directions of the region views and the DELTA sync of the navigation (a pane that moved gives its change of yaw / pitch / zoom to
 * every other pane, each about its own pivot).
 *
 *     node --test tools/preview/v2/test_multipaint.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { addDelta, applyViewDelta, cellRace, fitBoxDistance, viewDirection, NO_DELTA, PAGES, REGION_KEYS, regionSpec, unionRoles, viewDelta, viewOfAngles, viewOfDirection, WHOLE }
  from '../web/multipaint_math.js';

const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);
/** nav.js's camera offset direction for a view: (0, 0, 1) turned by Euler(pitch, yaw, 0, 'YXZ'). */
const direction = ({ yaw, pitch }) => [Math.sin(yaw) * Math.cos(pitch), -Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch)];

test('pages: columns are races, the top row male, the bottom row female', () => {
  assert.deepEqual(PAGES, [['human', 'elf', 'halfling'], ['dwarf', 'orc', 'gnome']]);
  assert.deepEqual([0, 1, 2, 3, 4, 5].map(i => cellRace(0, i)), ['human_male', 'elf_male', 'halfling_male', 'human_female', 'elf_female', 'halfling_female']);
  assert.deepEqual([0, 1, 2, 3, 4, 5].map(i => cellRace(1, i)), ['dwarf_male', 'orc_male', 'gnome_male', 'dwarf_female', 'orc_female', 'gnome_female']);
});

test('region keys: the ten top-row digits and Home, left = the mirror of right', () => {
  assert.deepEqual(Object.keys(REGION_KEYS).sort(), ['Digit0', 'Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8', 'Digit9', 'Home']);
  assert.deepEqual(['Digit1', 'Digit2', 'Digit3', 'Digit4', 'Digit5', 'Digit6', 'Digit7', 'Digit8', 'Digit9', 'Digit0'].map(k => REGION_KEYS[k].region),
    ['neck', 'upper_arm_r', 'wrist_r', 'upper_arm_l', 'wrist_l', 'foot_r', 'leg_r', 'foot_l', 'leg_l', 'pelvis']);
  for (const name of ['upper_arm', 'wrist', 'foot', 'leg']) {
    const r = regionSpec(`${name}_r`);
    const l = regionSpec(`${name}_l`);
    assert.ok(r.az > 0, name);
    assert.equal(l.az, -r.az);
    assert.equal(l.el, r.el);
  }
  assert.ok(regionSpec('pelvis').el < 0);                    // from below
  assert.equal(WHOLE.region, 'whole');
  assert.equal(regionSpec('nope'), null);
});

test('view directions: the front is +z, a positive azimuth goes towards the model\'s own right', () => {
  const front = viewOfAngles(0, 0);
  near(front.yaw, 0);
  near(front.pitch, 0);
  for (const right of [[-1, 0, 0], [1, 0, 0]]) {             // whichever world side the anatomical right is on
    const d = direction(viewOfAngles(45, 25, right));
    assert.ok(d[0] * right[0] > 0.5, 'on the right side');
    assert.ok(d[2] > 0.5, 'in front');
    near(d[1], Math.sin(25 * Math.PI / 180));                // above
    const mirrored = direction(viewOfAngles(-45, 25, right));
    near(mirrored[0], -d[0]);
    near(mirrored[2], d[2]);
  }
  near(direction(viewOfAngles(0, -35))[1], -Math.sin(35 * Math.PI / 180));       // the pelvis view: the camera is below
  near(direction(viewOfAngles(90, 0, [-1, 0, 0]))[0], -1);                        // from the right side
  const v = viewOfDirection([0, 0, 5]);
  near(v.yaw, 0);
  near(v.pitch, 0);
});

test('delta sync: every pane turns and zooms by the same change about its own pivot', () => {
  const panes = [{ yaw: 0.1, pitch: -0.2, dist: 2 }, { yaw: 1.0, pitch: 0.3, dist: 0.5 }, { yaw: -2, pitch: 0, dist: 7 }];
  const before = panes.map(p => ({ ...p }));
  const moved = { yaw: panes[0].yaw - 0.35, pitch: panes[0].pitch + 0.15, dist: panes[0].dist * 1.2 };     // a drag + a wheel notch
  const delta = viewDelta(panes[0], moved);
  near(delta.yaw, -0.35);
  near(delta.pitch, 0.15);
  near(delta.factor, 1.2);
  const after = [moved, ...panes.slice(1).map(p => applyViewDelta(p, delta))];
  after.forEach((view, i) => {
    near(view.yaw - before[i].yaw, -0.35);
    near(view.pitch - before[i].pitch, 0.15);
    near(view.dist / before[i].dist, 1.2);
  });
  assert.deepEqual(applyViewDelta(panes[1], NO_DELTA), panes[1]);
  // a pane that loads later catches up with everything since the jump in one step
  const second = { yaw: 0.2, pitch: -0.05, factor: 0.5 };
  const both = addDelta(delta, second);
  const stepwise = applyViewDelta(applyViewDelta(panes[2], delta), second);
  const once = applyViewDelta(panes[2], both);
  near(once.yaw, stepwise.yaw);
  near(once.pitch, stepwise.pitch);
  near(once.dist, stepwise.dist);
  near(viewDelta({ yaw: 0, pitch: 0, dist: 0 }, { yaw: 0, pitch: 0, dist: 3 }).factor, 1);     // never a division by zero
});

test('swatches: the union of the panes\' roles in painter order, remove last', () => {
  const a = { names: ['base', 'primary', 'secondary', 'remove'], colors: { base: '#E61923', primary: '#19D228', secondary: '#1E41EB', remove: '#2B2B2B' }, remove: 'remove', active: 'primary' };
  const b = { names: ['base', 'primary', 'secondary', 'tertiary', 'accent', 'remove'],
    colors: { base: '#E61923', primary: '#19D228', secondary: '#1E41EB', tertiary: '#F5DC14', accent: '#E119DC', remove: '#2B2B2B' }, remove: 'remove', active: 'base' };
  const u = unionRoles([null, a, b]);
  assert.deepEqual(u.names, ['base', 'primary', 'secondary', 'tertiary', 'accent', 'remove']);
  assert.equal(u.remove, 'remove');
  assert.equal(u.colors.tertiary, '#F5DC14');
  assert.deepEqual(unionRoles([]).names, []);
});

/** Where a world point is in the picture (x, y in -1 .. 1 = the pane's edges) for a camera at `dist` from `pivot` looking along `view`. */
function project(point, pivot, view, dist, fov, aspect) {
  const d = viewDirection(view);
  const r = [Math.cos(view.yaw), 0, -Math.sin(view.yaw)];
  const u = [d[1] * r[2] - d[2] * r[1], d[2] * r[0] - d[0] * r[2], d[0] * r[1] - d[1] * r[0]];
  const p = point.map((v, k) => v - pivot[k]);
  const dot = a => p[0] * a[0] + p[1] * a[1] + p[2] * a[2];
  const depth = dist - dot(d);
  const tanV = Math.tan(fov * Math.PI / 360);
  return [dot(r) / (depth * tanV * aspect), dot(u) / (depth * tanV), depth];
}
const corners = box => [0, 1, 2, 3, 4, 5, 6, 7].map(i => [0, 1, 2].map(k => box[(i >> k) & 1][k]));

test('framing: the region\'s box fits the pane\'s width and height from the view direction, with the margin', () => {
  const tan20 = Math.tan(20 * Math.PI / 180);
  const cube = [[-1, -1, -1], [1, 1, 1]];
  near(fitBoxDistance(cube, [0, 0, 0], { yaw: 0, pitch: 0 }, { fov: 40, aspect: 1, margin: 1.15 }), 1 + 1.15 / tan20);
  near(fitBoxDistance(cube, [0, 0, 0], { yaw: 0, pitch: 0 }, { fov: 40, aspect: 0.5, margin: 1 }), 1 + 2 / tan20);       // a narrow pane: the width decides
  near(fitBoxDistance(cube, [0, 0, 0], { yaw: 0, pitch: 0 }, { fov: 40, aspect: 3, margin: 1 }), 1 + 1 / tan20);         // a wide pane: the height decides
  // a flat, wide region (a foot from the side) needs less distance in a wide pane than a ball round it would
  const foot = [[-0.05, 0, -0.15], [0.05, 0.1, 0.15]];
  const ball = Math.hypot(0.05, 0.05, 0.15) / Math.sin(20 * Math.PI / 180);
  assert.ok(fitBoxDistance(foot, [0, 0.05, 0], { yaw: Math.PI / 2, pitch: 0 }, { aspect: 1.6, margin: 1 }) < ball);
  // every corner is inside the picture, at least one touches the margin, for angled views, off-centre pivots and both pane shapes
  for (const [box, pivot] of [[cube, [0, 0, 0]], [foot, [0, 0.05, 0]], [[[-0.9, 1.1, -0.1], [-0.6, 1.5, 0.1]], [-0.8, 1.46, 0]], [[[0, 0, 0], [0.3, 0.9, 0.2]], [0.1, 0.5, 0.1]]]) {
    for (const [az, el] of [[0, 15], [60, 12], [45, 25], [-30, 0], [0, -35]]) {
      for (const aspect of [0.6, 1.25, 2]) {
        const view = viewOfAngles(az, el);
        const dist = fitBoxDistance(box, pivot, view, { fov: 40, aspect, margin: 1.15 });
        let most = 0;
        for (const corner of corners(box)) {
          const [x, y, depth] = project(corner, pivot, view, dist, 40, aspect);
          assert.ok(depth > 0);
          assert.ok(Math.abs(x) <= 1 / 1.15 + 1e-9 && Math.abs(y) <= 1 / 1.15 + 1e-9, `corner outside the margin: ${x}, ${y}`);
          most = Math.max(most, Math.abs(x), Math.abs(y));
        }
        near(most, 1 / 1.15, 1e-9);                              // as close as the margin allows: "fairly zoomed in"
      }
    }
  }
});
