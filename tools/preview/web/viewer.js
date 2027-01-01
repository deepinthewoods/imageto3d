// three.js viewer shared by the 3D, Aligned/Completed, Mix and Review views.
//   createViewer(container) -> { load, compose, clear, setOutline, setWireframe, setMorph, setLayerMorph, setMorphHold, setBackRed,
//                                setColourByLayer, getView, setView, resetView, dispose }
//   load(urls)      one scene made of the files at `urls` (3D modal, monsters, review);
//   compose(layers) a character made of layers [{key, url}]: one group and one camera; a layer is only read again when its url
//                   changed; every layer has its own `fill` morph weight (the Amount) and, where the GLB has it, a `fill_shoulders`
//                   weight (the gnome's Shoulders slider; default = the `fill` weight); replaced layers are disposed; a newer
//                   call overtakes an older one (stale-load guard).
//   fetchGlb / prefetchGlb / forgetGlb / loadGltf: the shared in-memory cache of /files/ GLB bytes (see below), also used by facepaint.js.
// Models are drawn flat shaded and double sided; a pixel seen from behind is painted red (see backRed), which is
// exactly where a face points the wrong way or the garment is inside out. Same trick as the layers prototype
// (experiments/shell_slots_20261122/out/layers/mix.html).
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { createNavigation } from './nav.js';
import { interactive } from './util.js';

// Navigation is nav.js (shared with the face painter, user request 2026-11-27): left / right drag orbit (turntable), middle drag or
// Shift+drag pans, Ctrl+drag dollies, the wheel zooms towards the surface point under the mouse, no context menu; numpad 1 3 7 (Ctrl) 5 9 2 4 6 8,
// Home / numpad period frame the model. Keys go to the viewer the mouse was last over (or the newest one), when it is visible.
let keyViewer = null;

/**
 * Back faces red without a second mesh: one double-sided material whose fragment shader paints back-facing pixels red.
 * Nothing can drift with a morph or z-fight. `material.userData.backRedUniform.value` = 0 switches the red off. Idempotent.
 */
export function backRed(material) {
  if (material.userData.backRed) return material;
  material.userData.backRed = true;
  material.userData.backRedUniform = { value: 1 };
  material.side = THREE.DoubleSide;
  material.onBeforeCompile = shader => {
    shader.uniforms.uBackRed = material.userData.backRedUniform;
    shader.fragmentShader = 'uniform float uBackRed;\n' + shader.fragmentShader.replace(
      '#include <dithering_fragment>',
      '#include <dithering_fragment>\n\tif (uBackRed > 0.5 && !gl_FrontFacing) gl_FragColor = vec4(1.0, 0.0, 0.0, 1.0);');
  };
  material.customProgramCacheKey = () => 'backred2';
  material.needsUpdate = true;
  return material;
}

export function addLights(scene) {
  scene.add(new THREE.HemisphereLight(0xffffff, 0x66748b, 2));
  const key = new THREE.DirectionalLight(0xffffff, 2.1);
  key.position.set(4, 8, 6);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xb6cbff, 0.8);
  fill.position.set(-5, 2, -4);
  scene.add(fill);
}

const materialsOf = mesh => (Array.isArray(mesh.material) ? mesh.material : [mesh.material]);

// ---- GLB byte cache (user 2026-12-02: switching races in the 3D / Aligned dialogs must be fast) ---------------------------------
// The raw bytes of GLB files, shared by every viewer and the face painter: a file is fetched once and parsed again for every use (a parse
// makes fresh three.js objects, which their owner disposes as before; the cache holds no GPU resources). LRU, capped by size. A url whose
// file may have changed on disk (a rebuilt colour LOD: the reduced GLB urls carry no version) is dropped with forgetGlb(); its next fetch
// then bypasses the browser's HTTP cache too.
const GLB_CACHE_BYTES = 192 * 1024 * 1024;
const glbBytes = new Map();       // url -> {promise, size} in LRU order (oldest first)
const glbReload = new Set();      // forgotten urls: fetched again with cache: 'reload'
let glbTotal = 0;
const sharedLoader = new GLTFLoader();

function trimGlbCache() {
  for (const [url, entry] of glbBytes) {
    if (glbTotal <= GLB_CACHE_BYTES) break;
    if (!entry.size) continue;                        // still loading
    glbBytes.delete(url);
    glbTotal -= entry.size;
  }
}

/** The bytes of the GLB at `url` (an ArrayBuffer, shared: never modify it), fetched once. A failed fetch is not cached. */
export function fetchGlb(url) {
  const hit = glbBytes.get(url);
  if (hit) {
    glbBytes.delete(url);                             // most recently used last
    glbBytes.set(url, hit);
    return hit.promise;
  }
  const reload = glbReload.delete(url);
  const entry = { size: 0, promise: null };
  entry.promise = fetch(url, reload ? { cache: 'reload' } : {}).then(response => {
    if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
    return response.arrayBuffer();
  }).then(buffer => {
    if (glbBytes.get(url) === entry) {
      entry.size = buffer.byteLength;
      glbTotal += entry.size;
      trimGlbCache();
    }
    return buffer;
  }, error => {
    if (glbBytes.get(url) === entry) glbBytes.delete(url);
    throw error;
  });
  glbBytes.set(url, entry);
  return entry.promise;
}

/** Start fetching `url` in the background (errors ignored: the real load reports them). */
export const prefetchGlb = url => { fetchGlb(url).catch(() => {}); };

/** Whether the bytes of `url` are cached (or being fetched). */
export const hasGlb = url => glbBytes.has(url);

/** Drop `url` from the cache: its file changed (or may have). The next fetch goes to the server. */
export function forgetGlb(url) {
  const entry = glbBytes.get(url);
  if (entry) {
    glbBytes.delete(url);
    glbTotal -= entry.size;
  }
  glbReload.add(url);
}

/**
 * A fresh glTF (scene, parser) of the GLB at `url`. Project files (/files/...) are parsed from the cached bytes; anything else (a monster's
 * blob: url, /mfiles/) is loaded as before, uncached.
 */
export async function loadGltf(url) {
  if (!String(url).startsWith('/files/')) return sharedLoader.loadAsync(url);
  const buffer = await fetchGlb(url);
  return sharedLoader.parseAsync(buffer, THREE.LoaderUtils.extractUrlBase(url));
}

/** Free GPU memory of a loaded glTF scene (geometries, materials, textures). */
export function disposeObject(root) {
  root.traverse(node => {
    if (!node.isMesh) return;
    node.geometry?.dispose();
    for (const material of materialsOf(node)) {
      for (const value of Object.values(material)) if (value?.isTexture) value.dispose();
      material.dispose();
    }
  });
}

/** One colour per layer slot for "colour by layer" (stable, so a slot keeps its colour when another set's piece replaces it). */
const TINTS = ['#e6194b', '#3cb44b', '#ffe119', '#4363d8', '#f58231', '#911eb4', '#42d4f4', '#f032e6', '#bfef45', '#fabed4'];
const SKIN_TINT = '#cfc6bd';
export const tintOf = key => {
  let n = 0;
  for (const c of String(key)) n = (n * 31 + c.charCodeAt(0)) >>> 0;
  return TINTS[n % TINTS.length];
};

export function createViewer(container, { background = '#323944' } = {}) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(background);
  addLights(scene);
  // No MSAA (it draws back faces as red hairlines on silhouettes): render at >= 2x and let the browser scale down.
  const renderer = new THREE.WebGLRenderer({ antialias: false });
  renderer.setPixelRatio(Math.max(devicePixelRatio || 1, 2));
  container.prepend(renderer.domElement);
  const canvas = renderer.domElement;
  const size = () => ({ w: container.clientWidth || 1, h: container.clientHeight || 1 });
  const nav = createNavigation(canvas, { fov: 42, size, hitTest: ray => ray.intersectObject(group, true)[0]?.point ?? null });
  const group = new THREE.Group();
  scene.add(group);
  // Line overlay of other meshes (the Aligned modal's "Base outline"): its own group, so it never counts for framing or picking.
  const outline = new THREE.Group();
  scene.add(outline);
  const outlineMaterial = new THREE.LineBasicMaterial({ color: 0xff2a2a, transparent: true, opacity: 0.6, depthTest: false });   // red (user 2026-12-05)
  let outlineKey = '';
  let outlineLoads = 0;

  let center = new THREE.Vector3();
  let radius = 1;
  let loads = 0;        // stale-load guard: only the newest load() / compose() may touch the scene
  let wire = false;
  let hasModel = false;
  let backsRed = true;
  let tinted = false;
  let hold = null;                  // a number overrides every layer's `fill` weight (hold-to-compare)
  const morphs = new Map();         // load(): morph name -> weight for every mesh
  const layers = new Map();         // compose(): key -> {url, root, tint, faces}
  const layerMorph = new Map();     // compose(): key -> weight 0..1
  const layerShoulders = new Map(); // compose(): key -> the `fill_shoulders` weight 0..1 (the Shoulders slider; absent = the `fill` weight)
  const layerExtra = new Map();     // compose(): key -> {target name: weight 0..1 (up to 2 for `boot_top`: amount_groups.js MORPH_GAIN)} of a layer's other morph targets (`glove_size`, `boot_top`, `knee_cop`:
                                    // tools/layers/limb_morphs.py; a target with no weight here stays at 0, the shape as built)
  let running = true;
  let observer = null;

  function resize() {
    const w = container.clientWidth;
    const h = container.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
  }
  observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();

  let paused = false;               // setPaused(true): covered by another view (Paint), so do not draw every frame behind it
  (function frameLoop() {
    if (!running) return;
    if (!paused) {
      nav.update();
      renderer.render(scene, nav.camera());
    }
    requestAnimationFrame(frameLoop);
  })();

  function applyHomeView() {
    nav.state.ortho = false;
    nav.state.autoOrtho = false;
    nav.setFromPositionTarget(center.clone().add(new THREE.Vector3(radius * 0.65, radius * 0.3, radius * 1.5)), center);
  }

  const getView = () => ({
    offset: nav.positionOf().sub(center).divideScalar(radius),
    aim: nav.state.target.clone().sub(center).divideScalar(radius),
  });

  function setView(view) {
    nav.setFromPositionTarget(center.clone().addScaledVector(view.offset, radius), center.clone().addScaledVector(view.aim, radius));
  }

  /** Home / numpad period: fit the model, keeping the view direction (Blender's View All). */
  function frameAll() {
    if (!hasModel) return;
    nav.frameSphere(new THREE.Box3().setFromObject(group).getBoundingSphere(new THREE.Sphere()));
  }

  /** Morphed world-space bounding box of `roots` (optionally limited to vertices with world `y <= maxY`). */
  function morphedBounds(roots, maxY = Infinity) {
    const box = new THREE.Box3();
    const v = new THREE.Vector3();
    const tmp = new THREE.Vector3();
    for (const root of roots) {
      root.updateMatrixWorld(true);
      root.traverse(node => {
        if (!node.isMesh) return;
        const pos = node.geometry?.attributes?.position;
        if (!pos) return;
        const morphPos = node.geometry.morphAttributes?.position || [];
        const inf = node.morphTargetInfluences || [];
        const rel = node.geometry.morphTargetsRelative !== false;
        const active = [];
        for (let m = 0; m < morphPos.length; m++) {
          const w = inf[m];
          if (w) active.push([morphPos[m], w]);
        }
        for (let i = 0; i < pos.count; i++) {
          v.fromBufferAttribute(pos, i);
          for (let k = 0; k < active.length; k++) {
            tmp.fromBufferAttribute(active[k][0], i);
            if (rel) v.addScaledVector(tmp, active[k][1]);
            else v.lerp(tmp, active[k][1]);
          }
          v.applyMatrix4(node.matrixWorld);
          if (v.y <= maxY) box.expandByPoint(v);
        }
      });
    }
    return box;
  }

  /** Line the camera up level with the bottom of the feet from a straight side view (Aligned modal: F, Shift+F = opposite side). */
  function viewFeetSide({ opposite = false } = {}) {
    if (!hasModel) return;
    const fullBox = morphedBounds([group]);
    if (fullBox.isEmpty()) return;
    const fullH = Math.max(fullBox.max.y - fullBox.min.y, 0.1);
    const footRoots = ['foot.l', 'foot.r'].map(k => layers.get(k)?.root).filter(Boolean);
    let footBox = footRoots.length ? morphedBounds(footRoots) : new THREE.Box3();
    if (footBox.isEmpty()) footBox = morphedBounds([group], fullBox.min.y + Math.min(fullH * 0.16, 0.28));
    if (footBox.isEmpty()) footBox = fullBox;
    const footZ = footBox.max.z - footBox.min.z;
    const footH = footBox.max.y - footBox.min.y;
    const { w, h } = size();
    const aspect = w / Math.max(h, 1);
    let half = Math.max(footZ * 0.7, footH * 1.4, fullH * 0.14);
    half = Math.max(half, (footZ * 0.85) / Math.max(aspect, 0.4));
    const dist = half / Math.tan(THREE.MathUtils.degToRad(42 / 2));
    const target = new THREE.Vector3(
      (footBox.min.x + footBox.max.x) * 0.5,
      footBox.min.y,
      (footBox.min.z + footBox.max.z) * 0.5,
    );
    nav.setView({
      target,
      dist,
      yaw: opposite ? -Math.PI / 2 : Math.PI / 2,
      pitch: 0,
      ortho: true,
      autoOrtho: true,
    });
  }

  function onKey(event) {
    if (keyViewer !== api || event.defaultPrevented || !canvas.isConnected || !canvas.getClientRects().length) return;
    if (getComputedStyle(canvas).visibility === 'hidden' || interactive(event.target)) return;
    if (nav.handleKey(event, { frameAll })) event.preventDefault();
  }
  window.addEventListener('keydown', onKey);
  canvas.addEventListener('pointerenter', () => { keyViewer = api; });
  canvas.addEventListener('pointerdown', () => { keyViewer = api; });

  function prepare(root) {
    const seen = new Set();
    root.traverse(node => {
      if (!node.isMesh) return;
      for (const material of materialsOf(node)) {
        if (seen.has(material)) continue;
        seen.add(material);
        material.flatShading = true;
        material.wireframe = wire;
        backRed(material).userData.backRedUniform.value = backsRed ? 1 : 0;
        material.userData.baseColor ??= material.color?.clone();
      }
    });
  }

  const faceCount = root => {
    let n = 0;
    root.traverse(node => {
      if (node.isMesh) n += (node.geometry.index?.count ?? node.geometry.attributes.position.count) / 3;
    });
    return Math.round(n);
  };

  /** Colour by layer: every layer one flat colour (its skin pale grey), or back to the colours of the file. */
  function applyTint() {
    for (const layer of layers.values()) {
      layer.root.traverse(node => {
        if (!node.isMesh) return;
        for (const material of materialsOf(node)) {
          if (!material.userData.baseColor) continue;
          if (tinted) material.color.set(String(material.name).startsWith('skin') ? SKIN_TINT : layer.tint);
          else material.color.copy(material.userData.baseColor);
        }
      });
    }
  }

  function applyMorphs() {
    group.traverse(node => {
      if (!node.isMesh || !node.morphTargetDictionary) return;
      let owner = node;
      while (owner && owner.userData.layerKey === undefined) owner = owner.parent;
      if (owner && 'fill' in node.morphTargetDictionary) {
        const key = owner.userData.layerKey;
        const fill = hold ?? layerMorph.get(key) ?? 1;
        node.morphTargetInfluences[node.morphTargetDictionary.fill] = fill;
        // the shoulder split (a gnome's outfit / torso, DESIGN_PHASE3.md L): its own weight, else the same as `fill` (the single-target shape)
        if ('fill_shoulders' in node.morphTargetDictionary) {
          node.morphTargetInfluences[node.morphTargetDictionary.fill_shoulders] = hold ?? layerShoulders.get(key) ?? fill;
        }
        // the radial morphs of the armour gloves / boots (Glove size, Boot tops) and a torso's knee cops (Knee size): their own weights; holding Space (Amount 0) leaves them
        const extra = layerExtra.get(key);
        for (const name of Object.keys(node.morphTargetDictionary)) {
          if (name === 'fill' || name === 'fill_shoulders') continue;
          node.morphTargetInfluences[node.morphTargetDictionary[name]] = extra?.[name] ?? 0;
        }
        return;
      }
      for (const [name, value] of morphs) {
        if (name in node.morphTargetDictionary) node.morphTargetInfluences[node.morphTargetDictionary[name]] = value;
      }
    });
  }

  function removeAll() {
    for (const child of [...group.children]) {
      group.remove(child);
      disposeObject(child);
    }
    layers.clear();
  }

  function clearOutline() {
    for (const child of [...outline.children]) {
      outline.remove(child);
      child.geometry?.dispose();
    }
  }

  /**
   * Draw the feature edges of the glTF files at `urls` as a subtle line overlay (seen through the model); [] / null removes it.
   * The same urls again do nothing; a newer call overtakes an older one; a file that cannot be read is left out.
   */
  async function setOutline(urls) {
    const list = [].concat(urls || []).filter(Boolean);
    const key = list.join('|');
    if (key === outlineKey) return;
    outlineKey = key;
    const mine = ++outlineLoads;
    clearOutline();
    if (!list.length) return;
    const loaded = await Promise.all(list.map(url => loadGltf(url).catch(() => null)));
    if (mine !== outlineLoads || !running) {
      loaded.forEach(gltf => gltf && disposeObject(gltf.scene));
      return;
    }
    for (const gltf of loaded) {
      if (!gltf) continue;
      gltf.scene.updateMatrixWorld(true);
      gltf.scene.traverse(node => {
        if (!node.isMesh) return;
        const edges = new THREE.EdgesGeometry(node.geometry, 15);
        edges.applyMatrix4(node.matrixWorld);
        const lines = new THREE.LineSegments(edges, outlineMaterial);
        lines.renderOrder = 10;
        lines.frustumCulled = false;
        outline.add(lines);
      });
      disposeObject(gltf.scene);
    }
  }

  function clear() {
    ++loads;
    removeAll();
    container.dataset.layers = '';
    hasModel = false;
  }

  function reframe() {
    const box = new THREE.Box3().setFromObject(group);
    center = box.getCenter(new THREE.Vector3());
    radius = Math.max(box.getSize(new THREE.Vector3()).length() * 0.8, 0.1);
    nav.state.radius = radius;
  }

  /**
   * Replace the model by the glTF files at `urls`. The camera is kept relative to the model's size, so stepping
   * through LODs, races or sets does not jump; `view` forces one (from getView()), `reframe` forces the home view.
   * Resolves {applied: false} when a newer load() or clear() overtook this one; rejects when a file cannot be read.
   */
  async function load(urls, { view = null, reframe: home = false, onLoaded = null } = {}) {
    const mine = ++loads;
    const loaded = await Promise.all([].concat(urls).map(url => loadGltf(url)));
    if (mine !== loads || !running) {
      loaded.forEach(gltf => disposeObject(gltf.scene));
      return { applied: false };
    }
    const keep = home ? null : (view || (hasModel ? getView() : null));
    removeAll();
    for (const gltf of loaded) {
      try { onLoaded?.(gltf); } catch (error) { console.warn('onLoaded failed', error); }   // e.g. the 3D modal's saved label edits
      prepare(gltf.scene);
      group.add(gltf.scene);
    }
    hasModel = true;
    applyMorphs();
    reframe();
    if (keep) setView(keep); else applyHomeView();
    return { applied: true };
  }

  /**
   * Show the character made of `layers` [{key, url}] (keys are unique: a slot name). Layers whose key and url are unchanged stay
   * (no re-read, no flicker); the others are replaced and disposed. A layer that cannot be read is left out and reported in `failed`
   * ({key, url, error}); the mesh it was to replace is removed too, so the scene never keeps the previous geometry under the new selection.
   * Camera: the same absolute view when only some layers changed; `view` (from getView()) or `relative: true` keep the view relative to
   * the model's size (a race of another size, a new viewer); `reframe: true` goes home.
   * Resolves {applied, failed: [{key, error}], info: {key: {faces, url}}}; applied false when a newer call overtook this one.
   */
  async function compose(wanted, { view = null, relative = false, reframe: home = false } = {}) {
    const mine = ++loads;
    const todo = wanted.filter(layer => layers.get(layer.key)?.url !== layer.url);
    const results = await Promise.all(todo.map(async layer => {
      try { return { layer, gltf: await loadGltf(layer.url) }; } catch (error) { return { layer, error }; }
    }));
    if (mine !== loads || !running) {
      results.forEach(r => r.gltf && disposeObject(r.gltf.scene));
      return { applied: false, failed: [], info: {} };
    }
    const keys = new Set(wanted.map(layer => layer.key));
    const absolute = !home && !view && !relative && hasModel
      ? { position: nav.positionOf(), target: nav.state.target.clone() } : null;
    const keep = home ? null : (view || (!absolute && hasModel ? getView() : null));
    for (const [key, entry] of [...layers]) {
      const gone = !keys.has(key) || results.some(r => r.layer.key === key);   // replaced, or its replacement failed to load
      if (!gone) continue;
      group.remove(entry.root);
      disposeObject(entry.root);
      layers.delete(key);
    }
    const failed = [];
    for (const { layer, gltf, error } of results) {
      if (!gltf) { failed.push({ key: layer.key, url: layer.url, error: error?.message || String(error) }); continue; }
      const root = gltf.scene;
      root.userData.layerKey = layer.key;
      prepare(root);
      group.add(root);
      layers.set(layer.key, { url: layer.url, root, tint: tintOf(layer.key), faces: faceCount(root) });
    }
    hasModel = group.children.length > 0;
    for (const layer of wanted) {
      if (typeof layer.morph === 'number') layerMorph.set(layer.key, layer.morph);
      if (typeof layer.morphShoulders === 'number') layerShoulders.set(layer.key, layer.morphShoulders);
      else layerShoulders.delete(layer.key);
      if (layer.morphs && typeof layer.morphs === 'object') layerExtra.set(layer.key, { ...layer.morphs });
      else layerExtra.delete(layer.key);
    }
    applyMorphs();
    applyTint();
    reframe();
    if (absolute) {
      nav.setFromPositionTarget(absolute.position, absolute.target);
    } else if (keep) setView(keep); else applyHomeView();
    const info = Object.fromEntries([...layers].map(([key, entry]) => [key, { faces: entry.faces, url: entry.url }]));
    container.dataset.layers = [...layers.keys()].join(',');      // which slots really hold a mesh (read by the browser tests)
    return { applied: true, failed, info };
  }

  canvas.addEventListener('dblclick', applyHomeView);

  const api = {
    load,
    compose,
    clear,
    setOutline,
    getView,
    setView,
    resetView: applyHomeView,
    viewFeetSide,
    get hasModel() { return hasModel; },
    /** nav.js of this viewer (browser checks: surfacePoint / screenOf / state). */
    navigation: nav,
    setWireframe(on) {
      wire = on;
      group.traverse(node => { if (node.isMesh) for (const m of materialsOf(node)) m.wireframe = on; });
    },
    /** Set a morph target weight on every mesh that has it (by name, e.g. "fill"); remembered across loads. */
    setMorph(name, value) {
      morphs.set(name, value);
      applyMorphs();
    },
    /** The `fill` weight (0..1) of one composed layer (the Amount) and, when given as a number, its `fill_shoulders` weight (the Shoulders
     *  slider; null / omitted = the same as `fill`, the shape of a single target); remembered across compose() calls. `extra` = {target name:
     *  weight} of the layer's other morph targets (`glove_size`, `boot_top`); omitted = they keep the weights they have. */
    setLayerMorph(key, value, shoulders = null, extra = undefined) {
      layerMorph.set(key, value);
      if (typeof shoulders === 'number') layerShoulders.set(key, shoulders);
      else layerShoulders.delete(key);
      if (extra !== undefined) {
        if (extra && typeof extra === 'object') layerExtra.set(key, { ...extra });
        else layerExtra.delete(key);
      }
      applyMorphs();
    },
    /** A number forces every composed layer's `fill` (and `fill_shoulders`) weight (hold to compare with Amount 0); null releases it. */
    setMorphHold(value) {
      hold = value;
      applyMorphs();
    },
    /** Paint the inside of faces red (default on). */
    setBackRed(on) {
      backsRed = !!on;
      group.traverse(node => {
        if (!node.isMesh) return;
        for (const m of materialsOf(node)) if (m.userData.backRedUniform) m.userData.backRedUniform.value = backsRed ? 1 : 0;
      });
    },
    /** Flat colour per composed layer instead of the colours of the file. */
    setColourByLayer(on) {
      tinted = !!on;
      applyTint();
    },
    /** Stop / resume drawing (the 3D modal pauses its viewer while the painter covers it). */
    setPaused(on) {
      paused = !!on;
    },
    dispose() {
      running = false;
      ++loads;
      observer.disconnect();
      nav.dispose();
      window.removeEventListener('keydown', onKey);
      if (keyViewer === api) keyViewer = null;
      removeAll();
      ++outlineLoads;
      clearOutline();
      outlineMaterial.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    },
  };
  keyViewer = api;                 // the newest viewer takes the keys until the mouse goes over another one
  return api;
}
