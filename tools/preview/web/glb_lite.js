/** A minimal reader / writer for the LAYER GLBs of tools/layers (shell_slots.glb_bytes, called by layers.write_layer): pure, no three.js, no
 * DOM, the same code in the browser and in node (the Decimate preview and its bake, decimate.js).
 *
 * The layer convention (the only thing this file reads; anything else throws):
 *   - one scene, one node, one mesh 'shell'; one primitive PER MATERIAL, material i = primitive i, name 'role:prov' ('primary:tripo',
 *     'skin:cap', 'primary:endcap', ...), doubleSided, baseColorFactor / metallicFactor / roughnessFactor;
 *   - NON-indexed triangles (3 vertices per face, flat): float32 VEC3 POSITION (with min / max) + NORMAL;
 *   - morph targets: POSITION deltas (with min / max) + NORMAL deltas per primitive, their names in mesh.extras.targetNames ('fill',
 *     'boot_top', 'glove_size', 'fill_shoulders', ...), mesh.weights all 0;
 *   - one buffer in the BIN chunk, one bufferView (target 34962) per accessor, in accessor order.
 *
 * parseGlb(bytes) -> glb = { generator, meshName, nodeName, targetNames: [name], prims: [prim] }
 *   prim = { material: { name, doubleSided, baseColorFactor: [r, g, b, a], metallicFactor, roughnessFactor },
 *            position: Float32Array(9 x faces), normal: Float32Array(9 x faces),
 *            targets: [{ position: Float32Array, normal: Float32Array }] }          (one per target name, the DELTAS as stored)
 * writeGlb(glb) -> Uint8Array: the bytes shell_slots.glb_bytes writes for those arrays, so writeGlb(parseGlb(file)) is the file byte for
 *   byte (the JSON is written in the Python writer's key order with Python's float text, e.g. 1.0 and 1e-05; min / max are recomputed).
 * Primitives without faces are not written (glTF has no empty accessor); the materials are written in the order given (the Python writer
 * sorts them by (role, prov): a caller that only removes faces keeps that order).
 */

const MAGIC = 0x46546c67, JSON_CHUNK = 0x4e4f534a, BIN_CHUNK = 0x004e4942;
const FLOAT = 5126, ARRAY_BUFFER = 34962;

/** 'role:prov' -> role ('skin', 'primary', ...). */
export const roleOf = name => String(name).split(':')[0];
/** 'role:prov' -> prov ('tripo', 'mirror', 'cap', 'endcap', ...; '' without one). */
export const provOf = name => String(name).split(':')[1] || '';

function asBytes(data) {
  if (data instanceof Uint8Array) return data;
  if (data instanceof ArrayBuffer) return new Uint8Array(data);
  if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  throw new Error('glb_lite: need an ArrayBuffer or a Uint8Array');
}

export function parseGlb(data) {
  const u8 = asBytes(data);
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  if (u8.length < 20 || dv.getUint32(0, true) !== MAGIC || dv.getUint32(4, true) !== 2) throw new Error('glb_lite: not a GLB 2 file');
  const jlen = dv.getUint32(12, true);
  if (dv.getUint32(16, true) !== JSON_CHUNK) throw new Error('glb_lite: no JSON chunk');
  const json = JSON.parse(new TextDecoder().decode(u8.subarray(20, 20 + jlen)));
  const boff = 20 + jlen;
  if (boff + 8 > u8.length || dv.getUint32(boff + 4, true) !== BIN_CHUNK) throw new Error('glb_lite: no BIN chunk');
  const bin = u8.subarray(boff + 8, boff + 8 + dv.getUint32(boff, true));
  if (!json.meshes || json.meshes.length !== 1) throw new Error('glb_lite: a layer GLB has exactly one mesh');
  const mesh = json.meshes[0];
  const names = (mesh.extras && mesh.extras.targetNames) || [];

  const vec3 = index => {
    const a = json.accessors[index];
    if (!a || a.componentType !== FLOAT || a.type !== 'VEC3' || a.sparse) throw new Error('glb_lite: accessor ' + index + ' is not a float32 VEC3');
    const v = json.bufferViews[a.bufferView];
    if (v.byteStride && v.byteStride !== 12) throw new Error('glb_lite: interleaved buffer views are not layer GLBs');
    const off = (v.byteOffset || 0) + (a.byteOffset || 0), n = a.count * 3;
    if (off + n * 4 > bin.length) throw new Error('glb_lite: accessor ' + index + ' runs past the buffer');
    const out = new Float32Array(n);
    new Uint8Array(out.buffer).set(bin.subarray(off, off + n * 4));       // a copy: the chunk need not be 4-aligned in the caller's buffer
    return out;
  };

  const prims = mesh.primitives.map((p, i) => {
    if (p.indices !== undefined) throw new Error('glb_lite: primitive ' + i + ' is indexed (layer GLBs are not)');
    if (p.mode !== undefined && p.mode !== 4) throw new Error('glb_lite: primitive ' + i + ' is not triangles');
    const keys = Object.keys(p.attributes).sort().join();
    if (keys !== 'NORMAL,POSITION') throw new Error('glb_lite: primitive ' + i + ' has attributes ' + keys + ' (want POSITION + NORMAL)');
    const m = (json.materials || [])[p.material];
    if (!m) throw new Error('glb_lite: primitive ' + i + ' has no material');
    const pbr = m.pbrMetallicRoughness || {};
    const position = vec3(p.attributes.POSITION), normal = vec3(p.attributes.NORMAL);
    if (position.length % 9 || normal.length !== position.length) throw new Error('glb_lite: primitive ' + i + ' is not whole flat triangles');
    const targets = (p.targets || []).map(t => ({ position: vec3(t.POSITION), normal: vec3(t.NORMAL) }));
    if (targets.length !== names.length) throw new Error('glb_lite: primitive ' + i + ' has ' + targets.length + ' targets, mesh.extras.targetNames ' + names.length);
    for (const t of targets) if (t.position.length !== position.length || t.normal.length !== position.length) throw new Error('glb_lite: a target of primitive ' + i + ' has another size');
    return {
      material: {
        name: m.name || '', doubleSided: m.doubleSided !== false,
        baseColorFactor: (pbr.baseColorFactor || [1, 1, 1, 1]).slice(),
        metallicFactor: pbr.metallicFactor === undefined ? 1 : pbr.metallicFactor,
        roughnessFactor: pbr.roughnessFactor === undefined ? 1 : pbr.roughnessFactor,
      },
      position, normal, targets,
    };
  });
  return {
    generator: (json.asset && json.asset.generator) || 'shell_slots.py',
    meshName: mesh.name || 'shell',
    nodeName: (json.nodes && json.nodes[0] && json.nodes[0].name) || 'shell',
    targetNames: names.slice(),
    prims,
  };
}

/** The text Python's json.dumps writes for a float: repr(), i.e. the shortest digits that round-trip (as JS), but '1.0' for whole numbers
 * and an exponent ('1e-05', '1.5e+16') below 1e-4 and from 1e16 on. */
export function pyFloat(x) {
  if (!Number.isFinite(x)) throw new Error('glb_lite: a non-finite number cannot be written');
  if (x === 0) return Object.is(x, -0) ? '-0.0' : '0.0';
  const [mant, e] = x.toExponential().split('e');            // shortest round-trip digits, 'd.ddd' + exponent
  const exp = Number(e), neg = mant[0] === '-';
  const digits = mant.replace('-', '').replace('.', '');
  let s;
  if (exp < -4 || exp >= 16) {
    s = digits[0] + (digits.length > 1 ? '.' + digits.slice(1) : '') + 'e' + (exp < 0 ? '-' : '+') + String(Math.abs(exp)).padStart(2, '0');
  } else if (exp < 0) {
    s = '0.' + '0'.repeat(-exp - 1) + digits;
  } else if (digits.length <= exp + 1) {
    s = digits + '0'.repeat(exp + 1 - digits.length) + '.0';
  } else {
    s = digits.slice(0, exp + 1) + '.' + digits.slice(exp + 1);
  }
  return neg ? '-' + s : s;
}

const floats = a => '[' + Array.from(a, pyFloat).join(',') + ']';

function minMax(arr) {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < arr.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      const x = arr[i + k];
      if (x < lo[k]) lo[k] = x;
      if (x > hi[k]) hi[k] = x;
    }
  }
  return [lo, hi];
}

export function writeGlb(glb) {
  const names = glb.targetNames || [];
  const prims = glb.prims.filter(p => p.position.length > 0);
  if (!prims.length) throw new Error('glb_lite: nothing to write (no faces)');
  const chunks = [], views = [], accs = [];
  let size = 0;
  const add = (arr, withMinMax) => {
    if (!(arr instanceof Float32Array) || arr.length % 3) throw new Error('glb_lite: accessors are Float32Array VEC3');
    views.push('{"buffer":0,"byteOffset":' + size + ',"byteLength":' + arr.byteLength + ',"target":' + ARRAY_BUFFER + '}');
    let a = '{"bufferView":' + (views.length - 1) + ',"componentType":' + FLOAT + ',"count":' + arr.length / 3 + ',"type":"VEC3"';
    if (withMinMax) {
      const [lo, hi] = minMax(arr);
      a += ',"min":' + floats(lo) + ',"max":' + floats(hi);
    }
    accs.push(a + '}');
    chunks.push(arr);
    size += arr.byteLength;                                    // float32 x 3: always a multiple of 4, no padding
    return accs.length - 1;
  };
  const primJson = [], matJson = [];
  prims.forEach((p, i) => {
    if (p.position.length % 9 || p.normal.length !== p.position.length) throw new Error('glb_lite: primitive ' + i + ' is not whole flat triangles');
    if ((p.targets || []).length !== names.length) throw new Error('glb_lite: primitive ' + i + ' has ' + (p.targets || []).length + ' targets, targetNames ' + names.length);
    let s = '{"attributes":{"POSITION":' + add(p.position, true) + ',"NORMAL":' + add(p.normal, false) + '},"material":' + i;
    if (names.length) {
      s += ',"targets":[' + p.targets.map(t => {
        if (t.position.length !== p.position.length || t.normal.length !== p.position.length) throw new Error('glb_lite: a target of primitive ' + i + ' has another size');
        return '{"POSITION":' + add(t.position, true) + ',"NORMAL":' + add(t.normal, false) + '}';
      }).join(',') + ']';
    }
    primJson.push(s + '}');
    const m = p.material;
    matJson.push('{"name":' + JSON.stringify(m.name) + ',"doubleSided":' + (m.doubleSided !== false) + ',"pbrMetallicRoughness":{"baseColorFactor":'
      + floats(m.baseColorFactor) + ',"metallicFactor":' + pyFloat(m.metallicFactor) + ',"roughnessFactor":' + pyFloat(m.roughnessFactor) + '}}');
  });
  let mesh = '{"name":' + JSON.stringify(glb.meshName || 'shell') + ',"primitives":[' + primJson.join(',') + ']';
  if (names.length) mesh += ',"weights":' + floats(names.map(() => 0)) + ',"extras":{"targetNames":' + JSON.stringify(names) + '}';
  mesh += '}';
  let text = '{"asset":{"version":"2.0","generator":' + JSON.stringify(glb.generator || 'shell_slots.py') + '},"scene":0,"scenes":[{"nodes":[0]}],'
    + '"nodes":[{"mesh":0,"name":' + JSON.stringify(glb.nodeName || 'shell') + '}],"meshes":[' + mesh + '],"materials":[' + matJson.join(',') + '],'
    + '"accessors":[' + accs.join(',') + '],"bufferViews":[' + views.join(',') + '],"buffers":[{"byteLength":' + size + '}]}';
  let jbytes = new TextEncoder().encode(text);
  const jpad = (4 - jbytes.length % 4) % 4;
  if (jpad) {
    text += ' '.repeat(jpad);
    jbytes = new TextEncoder().encode(text);
  }
  const total = 12 + 8 + jbytes.length + 8 + size;
  const out = new Uint8Array(total), dv = new DataView(out.buffer);
  dv.setUint32(0, MAGIC, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, total, true);
  dv.setUint32(12, jbytes.length, true);
  dv.setUint32(16, JSON_CHUNK, true);
  out.set(jbytes, 20);
  let off = 20 + jbytes.length;
  dv.setUint32(off, size, true);
  dv.setUint32(off + 4, BIN_CHUNK, true);
  off += 8;
  for (const arr of chunks) {
    out.set(new Uint8Array(arr.buffer, arr.byteOffset, arr.byteLength), off);
    off += arr.byteLength;
  }
  return out;
}
