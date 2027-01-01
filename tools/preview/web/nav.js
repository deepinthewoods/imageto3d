// Blender-style 3D navigation shared by the viewer (viewer.js: 3D modal, Aligned, Completed, Mix, Review, monster 3D) and the face
// painter (facepaint.js), so the two cannot drift (user requests 2026-11-27).
//
// Based on the user's Blender 5.1 prefs: turntable orbit about the up axis (0.4 deg per pixel), Shift = pan (the plane through the orbit
// target follows the mouse), Ctrl = dolly (Blender's USER_ZOOM_DOLLY formula, drag up = in), wheel x1.2 per notch (wheel up = in); wheel and
// dolly zoom towards the SURFACE point under the mouse (raycast through `hitTest`, else the plane through the orbit target facing the
// camera): the view is scaled about that point, so it stays under the cursor and the orbit target moves with it (works in ortho too).
// Buttons (user 2026-11-27): right drag orbits (and left drag, unless the owner uses the left button itself: `leftNavigates: false`, the
// painter's selection); middle drag pans; Shift+any drag pans; Ctrl+any drag dollies. No context menu; a right click alone does nothing.
// Keys (handleKey): numpad 1 / 3 / 7 front / right / top (Ctrl = opposite), 9 opposite side, 5 ortho toggle, 2 4 6 8 orbit 15 deg,
// . frame selected (owner's callback, else all), Home frame all. Auto depth (2026-11-28): an orbit / pan drag first moves the pivot
// to the depth of the surface under the mouse (repivot; the camera does not move). Auto perspective (pref ON): an axis view switches to ortho and orbiting
// switches back.
//
// Fixed pivot (opt-in, `fixedPivot: true`; the Multi-paint view, user request 2026-12-11): the camera only ever orbits and zooms about
// `state.target`: no auto depth, wheel and Ctrl+drag zoom about the target instead of the surface under the mouse, and only a MIDDLE drag
// pans (moves the target in the view plane; user 2026-12-11; Shift is not a pan modifier there). The owner moves the target itself (setView).
//
// createNavigation(canvas, {fov, size, request, hitTest, leftNavigates, onChange, fixedPivot}) -> nav
//   nav.state {target, dist, yaw, pitch, ortho, autoOrtho, radius}; nav.persp / nav.orthoCam (add both to the scene); nav.camera();
//   nav.update() (call before rendering); orbit / pan / zoomAbout / axisView / frameSphere / surfacePoint / screenOf / handleKey;
//   nav.dragging; setFromPositionTarget(position, target) / positionOf(); setView({target, dist, yaw, pitch, ortho}, {notify}) /
//   fitDistance(radius) (the distance at which a ball of that radius fits the canvas, narrow canvases included); dispose().
// (The view maths of the Multi-paint sync, deltas between views and region directions, is multipaint_math.js: no three.js, node-testable.)
import * as THREE from 'three';

export const ORBIT_SENS = THREE.MathUtils.degToRad(0.4);
const STEP = THREE.MathUtils.degToRad(15);

export function createNavigation(canvas, { fov = 40, size, request = () => {}, hitTest = () => null, leftNavigates = true, onChange = () => {}, fixedPivot = false } = {}) {
  const state = { target: new THREE.Vector3(), dist: 3, yaw: 0.4, pitch: -0.2, ortho: false, autoOrtho: false, radius: 1 };
  const persp = new THREE.PerspectiveCamera(fov, 1, 0.01, 1000);
  const orthoCam = new THREE.OrthographicCamera(-1, 1, 1, -1, -1000, 1000);
  const raycaster = new THREE.Raycaster();
  const tanHalf = () => Math.tan(THREE.MathUtils.degToRad(fov / 2));
  const camera = () => (state.ortho ? orthoCam : persp);
  const quat = () => new THREE.Quaternion().setFromEuler(new THREE.Euler(state.pitch, state.yaw, 0, 'YXZ'));
  let drag = null;

  function update() {
    const { w, h } = size();
    const q = quat();
    const offset = new THREE.Vector3(0, 0, state.dist).applyQuaternion(q);
    for (const cam of [persp, orthoCam]) {
      cam.quaternion.copy(q);
      cam.position.copy(state.target).add(offset);
    }
    persp.aspect = w / h;
    persp.near = Math.max(state.radius / 1000, state.dist / 1000);
    persp.far = state.dist + state.radius * 100;
    persp.updateProjectionMatrix();
    const half = state.dist * tanHalf();
    Object.assign(orthoCam, { top: half, bottom: -half, left: -half * (w / h), right: half * (w / h),
      near: -state.radius * 100 - state.dist, far: state.radius * 100 + state.dist });
    orthoCam.updateProjectionMatrix();
    persp.updateMatrixWorld();
    orthoCam.updateMatrixWorld();
  }

  const changed = () => { request(); onChange(); };
  const clampDist = d => Math.min(Math.max(d, state.radius * 1e-3), state.radius * 200);

  function orbit(dx, dy) {
    if (state.autoOrtho) { state.ortho = false; state.autoOrtho = false; }
    state.yaw -= dx;
    state.pitch -= dy;
    changed();
  }

  function pan(dx, dy) {
    const perPx = (2 * state.dist * tanHalf()) / size().h;
    const q = quat();
    state.target.addScaledVector(new THREE.Vector3(1, 0, 0).applyQuaternion(q), -dx * perPx)
      .addScaledVector(new THREE.Vector3(0, 1, 0).applyQuaternion(q), dy * perPx);
    changed();
  }

  /** Scale the view about `point` by `factor` (distance multiplier), from `from` = {target, dist} (a dolly drag scales from its start). */
  function zoomAbout(point, factor, from = { target: state.target.clone(), dist: state.dist }) {
    const dist = clampDist(from.dist * factor);
    const f = dist / from.dist;
    state.dist = dist;
    if (point) state.target.copy(point).addScaledVector(from.target.clone().sub(point), f);
    else state.target.copy(from.target);
    changed();
  }

  function axisView(yaw, pitch) {
    state.yaw = yaw;
    state.pitch = pitch;
    if (!state.ortho) { state.ortho = true; state.autoOrtho = true; }   // auto perspective
    changed();
  }

  /** Centre `sphere` and fit it (keeping the direction unless `yaw` / `pitch` are given). */
  function frameSphere(sphere, { yaw, pitch } = {}) {
    state.target.copy(sphere.center);
    state.dist = Math.max(sphere.radius, 1e-3) / Math.sin(THREE.MathUtils.degToRad(fov / 2)) * 1.05;
    if (yaw != null) state.yaw = yaw;
    if (pitch != null) state.pitch = pitch;
    changed();
  }

  /** The distance at which a ball of `radius` about the target fits the canvas (the vertical field of view, or the narrower horizontal one). */
  function fitDistance(radius) {
    const { w, h } = size();
    const half = Math.atan(tanHalf() * Math.min(1, w / h));
    return Math.max(radius, 1e-3) / Math.sin(half) * 1.05;
  }

  /** Set any of {target (Vector3 | [x, y, z]), dist, yaw, pitch, ortho, autoOrtho}; `notify: false` redraws without calling onChange. */
  function setView(view, { notify = true } = {}) {
    if (view.target) { if (Array.isArray(view.target)) state.target.fromArray(view.target); else state.target.copy(view.target); }
    if (view.dist != null) state.dist = clampDist(view.dist);
    if (view.yaw != null) state.yaw = view.yaw;
    if (view.pitch != null) state.pitch = view.pitch;
    if (view.ortho != null) { state.ortho = !!view.ortho; state.autoOrtho = !!view.autoOrtho; }
    if (notify) changed(); else request();
  }

  /** The world point under css point (x, y): `hitTest(raycaster)`, else the plane through the target facing the camera, else null. */
  function surfacePoint(x, y) {
    update();
    const { w, h } = size();
    const cam = camera();
    raycaster.setFromCamera(new THREE.Vector2((x / w) * 2 - 1, 1 - (y / h) * 2), cam);
    const hit = hitTest(raycaster);
    if (hit) return hit.clone();
    const normal = cam.getWorldDirection(new THREE.Vector3());
    return raycaster.ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(normal, state.target), new THREE.Vector3());
  }

  function screenOf(point) {
    update();
    const { w, h } = size();
    const v = point.clone().project(camera());
    return { x: (v.x * 0.5 + 0.5) * w, y: (0.5 - v.y * 0.5) * h };
  }

  /** Auto depth (user 2026-11-28: after panning / zooming the orbit pivot drifted off the model, so rotating swung it off screen).
   * Move the pivot along the view axis to the depth of the model surface under css point (x, y) (else under the screen centre),
   * keeping the camera where it is: nothing on screen moves, but the orbit now turns about the model. Perspective only (in ortho
   * `dist` is the zoom; an orbit drag leaves an auto-ortho axis view first). Returns true when the pivot moved. */
  function repivot(x, y) {
    if (state.ortho) return false;
    update();
    const { w, h } = size();
    let hit = null;
    for (const [px, py] of [[x, y], [w / 2, h / 2]]) {
      raycaster.setFromCamera(new THREE.Vector2((px / w) * 2 - 1, 1 - (py / h) * 2), persp);
      hit = hitTest(raycaster);
      if (hit) break;
    }
    if (!hit) return false;
    const eye = positionOf();
    const forward = state.target.clone().sub(eye).normalize();
    const depth = hit.clone().sub(eye).dot(forward);
    if (!(depth > state.radius * 1e-3)) return false;
    state.target.copy(eye).addScaledVector(forward, depth);
    state.dist = depth;
    return true;
  }

  /** Camera position for the current state (world). */
  function positionOf() {
    return state.target.clone().add(new THREE.Vector3(0, 0, state.dist).applyQuaternion(quat()));
  }

  /** Look from `position` at `target` (turntable: no roll). */
  function setFromPositionTarget(position, target) {
    const d = position.clone().sub(target);
    const len = Math.max(d.length(), 1e-6);
    d.divideScalar(len);
    state.target.copy(target);
    state.dist = len;
    state.pitch = -Math.asin(THREE.MathUtils.clamp(d.y, -1, 1));
    state.yaw = Math.atan2(d.x, d.z);
    changed();
  }

  // ---- pointer (mouse + touch) ---------------------------------------------------------------------------
  const local = event => {
    const r = canvas.getBoundingClientRect();
    return { x: event.clientX - r.left, y: event.clientY - r.top };
  };
  const navButton = button => button === 1 || button === 2 || (leftNavigates && button === 0);
  const touches = new Map();       // active touch pointers: pointerId -> {x, y}
  let pinch = null;                // {mid: {x, y}, dist: number} while 2+ touches are down

  function twoTouches() {
    const pts = [...touches.values()];
    if (pts.length < 2) return null;
    const [a, b] = pts;
    return { mid: { x: (a.x + b.x) * 0.5, y: (a.y + b.y) * 0.5 }, dist: Math.hypot(b.x - a.x, b.y - a.y) };
  }

  function down(event) {
    if (event.pointerType === 'touch') {
      if (!leftNavigates) return;                        // painter owns touch when leftNavigates is false
      event.preventDefault();
      const p = local(event);
      touches.set(event.pointerId, p);
      canvas.setPointerCapture?.(event.pointerId);
      if (touches.size === 1) {
        if (state.autoOrtho) { state.ortho = false; state.autoOrtho = false; }
        if (!fixedPivot) repivot(p.x, p.y);
        drag = { kind: 'orbit', last: p, start: p, pointer: event.pointerId, point: null,
          from: { target: state.target.clone(), dist: state.dist } };
        pinch = null;
      } else if (touches.size === 2) {
        drag = null;
        pinch = twoTouches();
        if (pinch && !fixedPivot) repivot(pinch.mid.x, pinch.mid.y);
      }
      return;
    }
    if (!navButton(event.button) || drag) return;
    if (event.button !== 0) event.preventDefault();      // no middle-click autoscroll
    const p = local(event);
    // user 2026-11-27: middle drag pans (like Shift+drag); left (viewer) / right drag orbit; Ctrl = dolly
    const kind = fixedPivot ? (event.button === 1 ? 'pan' : event.ctrlKey ? 'dolly' : 'orbit')      // fixed pivot: middle drag pans, nothing else
      : event.shiftKey ? 'pan' : event.ctrlKey ? 'dolly' : event.button === 1 ? 'pan' : 'orbit';
    if (!kind) return;
    if (kind === 'orbit' && state.autoOrtho) { state.ortho = false; state.autoOrtho = false; }   // what orbit() would do on the first move
    if (!fixedPivot && (kind === 'orbit' || kind === 'pan')) repivot(p.x, p.y);   // pan too: its speed follows the pivot depth
    drag = { kind, last: p, start: p, pointer: event.pointerId, point: kind === 'dolly' && !fixedPivot ? surfacePoint(p.x, p.y) : null,
      from: { target: state.target.clone(), dist: state.dist } };
    canvas.setPointerCapture?.(event.pointerId);
  }
  function move(event) {
    if (event.pointerType === 'touch') {
      if (!touches.has(event.pointerId)) return;
      event.preventDefault();
      const p = local(event);
      touches.set(event.pointerId, p);
      if (touches.size >= 2) {
        const cur = twoTouches();
        if (cur && pinch) {
          const dx = cur.mid.x - pinch.mid.x;
          const dy = cur.mid.y - pinch.mid.y;
          if (dx || dy) pan(dx, dy);
          if (pinch.dist > 4 && cur.dist > 4) {
            const factor = pinch.dist / cur.dist;
            if (Math.abs(factor - 1) > 1e-4) zoomAbout(fixedPivot ? null : surfacePoint(cur.mid.x, cur.mid.y), factor);
          }
        }
        pinch = cur;
        return;
      }
      if (drag && event.pointerId === drag.pointer) {
        const dx = p.x - drag.last.x;
        const dy = p.y - drag.last.y;
        drag.last = p;
        orbit(dx * ORBIT_SENS, dy * ORBIT_SENS);
      }
      return;
    }
    if (!drag || event.pointerId !== drag.pointer) return;
    const p = local(event);
    const dx = p.x - drag.last.x;
    const dy = p.y - drag.last.y;
    drag.last = p;
    if (drag.kind === 'orbit') orbit(dx * ORBIT_SENS, dy * ORBIT_SENS);
    else if (drag.kind === 'pan') pan(dx, dy);
    else zoomAbout(drag.point, Math.max(0.02, 2 * (Math.max(p.y, 0) / Math.max(drag.start.y, 1) - 1) + 1), drag.from);
  }
  function up(event) {
    if (event.pointerType === 'touch') {
      touches.delete(event.pointerId);
      if (touches.size < 2) pinch = null;
      if (touches.size === 1) {
        const [[id, pt]] = touches.entries();
        drag = { kind: 'orbit', last: pt, start: pt, pointer: id, point: null,
          from: { target: state.target.clone(), dist: state.dist } };
      } else if (touches.size === 0) {
        drag = null;
      }
      return;
    }
    if (drag && event.pointerId === drag.pointer) drag = null;
  }
  function wheel(event) {
    event.preventDefault();
    const delta = event.deltaY * (event.deltaMode === 1 ? 33 : event.deltaMode === 2 ? 400 : 1);
    const p = local(event);
    zoomAbout(fixedPivot ? null : surfacePoint(p.x, p.y), Math.pow(1.2, delta / 100));
  }
  const noMenu = event => event.preventDefault();
  const noAux = event => { if (event.button === 1 || event.button === 2) event.preventDefault(); };
  canvas.addEventListener('pointerdown', down);
  canvas.addEventListener('pointermove', move);
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointercancel', up);
  canvas.addEventListener('wheel', wheel, { passive: false });
  canvas.addEventListener('contextmenu', noMenu);
  canvas.addEventListener('auxclick', noAux);

  /** Numpad views / Home / numpad period. Returns true when the key was a navigation key (the caller prevents its default). */
  function handleKey(event, { frameAll = () => {}, frameSelected = null } = {}) {
    const ctrl = event.ctrlKey || event.metaKey;
    if (event.key === 'Home' && !ctrl && !event.altKey) { frameAll(); return true; }
    if (!event.code.startsWith('Numpad') || event.altKey) return false;
    const n = event.code.slice(6);
    const views = { 1: [0, 0], 3: [Math.PI / 2, 0], 7: [0, -Math.PI / 2] };
    if (views[n]) {
      const [yaw, pitch] = views[n];
      if (ctrl) axisView(n === '7' ? 0 : yaw + Math.PI, -pitch); else axisView(yaw, pitch);
      return true;
    }
    if (ctrl) return false;                       // Ctrl+Numpad +/- belong to the owner (grow / shrink)
    if (n === '9') { state.yaw += Math.PI; state.pitch = -state.pitch; changed(); return true; }
    if (n === '5') { state.ortho = !state.ortho; state.autoOrtho = false; changed(); return true; }
    if (n === '4') { orbit(STEP, 0); return true; }
    if (n === '6') { orbit(-STEP, 0); return true; }
    if (n === '8') { orbit(0, STEP); return true; }
    if (n === '2') { orbit(0, -STEP); return true; }
    if (n === 'Decimal') { (frameSelected || frameAll)(); return true; }
    return false;
  }

  return {
    state, persp, orthoCam, camera, update, orbit, pan, zoomAbout, axisView, frameSphere, surfacePoint, screenOf, handleKey, repivot,
    positionOf, setFromPositionTarget, clampDist, setView, fitDistance,
    get dragging() { return !!drag; },
    cancelDrag() { drag = null; },
    dispose() {
      canvas.removeEventListener('pointerdown', down);
      canvas.removeEventListener('pointermove', move);
      canvas.removeEventListener('pointerup', up);
      canvas.removeEventListener('pointercancel', up);
      canvas.removeEventListener('wheel', wheel);
      canvas.removeEventListener('contextmenu', noMenu);
      canvas.removeEventListener('auxclick', noAux);
    },
  };
}
