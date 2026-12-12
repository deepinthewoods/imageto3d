// The Decimate bake of limb pieces (user 2026-12-11; DESIGN_PHASE3.md section X): THE SAME code as the Aligned modal's live preview
// (tools/preview/web/decimate.js + glb_lite.js), run in node on the published layer GLBs, so the baked file is the mesh the user saw.
//
//   node tools/preview/v2/decimate_bake.mjs <job.json>
//
// job.json = { ratio, distance_mm (number | null = the whole piece), skin_only,
//              slots: [{ slot, src (the limb piece's GLB), dst (where the decimated GLB goes), bare (the race's bare GLB whose cap is
//                        the piece's joint ring: decimate.bareSlotFor(slot); null / missing file = no ring) }] }
// Stdout, last line: {"status": "ok", "slots": {slot: {facesBefore, facesAfter, eligibleBefore, eligibleAfter, rings, changed}}} or
// {"status": "failed", "error": "..."} (exit code 1). Nothing but `dst` is written; a piece no collapse changed is written byte for byte
// (decimateGlb gives the same glb object back). decimate_lane.py makes the build folder, the digests and the publication from the result.

import fs from 'node:fs';
import { parseGlb, writeGlb } from '../web/glb_lite.js';
import { decimateGlb, ringFromBareCap } from '../web/decimate.js';

/** The decimate.js options of a saved choice and a slot's rings: what the modal's preview passes too (aligned.js decimateOptions). */
export function optionsOf(choice, rings) {
  return {
    ratio: choice.ratio,
    maxDistance: choice.distance_mm == null ? Infinity : choice.distance_mm / 1000,
    skinOnly: !!choice.skin_only,
    rings,
  };
}

export function bakeSlot(job, entry) {
  const bytes = fs.readFileSync(entry.src);
  const glb = parseGlb(bytes);
  const rings = entry.bare && fs.existsSync(entry.bare) ? ringFromBareCap(parseGlb(fs.readFileSync(entry.bare)).prims) : [];
  const done = decimateGlb(glb, optionsOf(job, rings));
  const changed = done.glb !== glb;
  fs.writeFileSync(entry.dst, changed ? writeGlb(done.glb) : bytes);
  const s = done.stats || {};
  return { facesBefore: s.facesBefore ?? null, facesAfter: s.facesAfter ?? null, eligibleBefore: s.eligibleBefore ?? null,
    eligibleAfter: s.eligibleAfter ?? null, rings: rings.length, changed };
}

export function bake(job) {
  const slots = {};
  for (const entry of job.slots) slots[entry.slot] = bakeSlot(job, entry);
  return { status: 'ok', slots };
}

const isMain = process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(new URL(import.meta.url));
if (isMain && process.argv.length < 3) {
  // (no job: nothing to do. `node --test tools/preview/v2/*.mjs` also runs this file, without arguments: that is not a failure)
  console.error('usage: node decimate_bake.mjs <job.json>');
} else if (isMain) {
  let result;
  try {
    if (process.argv.length !== 3) throw new Error('usage: node decimate_bake.mjs <job.json>');
    result = bake(JSON.parse(fs.readFileSync(process.argv[2], 'utf8')));
  } catch (error) {
    result = { status: 'failed', error: `${error?.name || 'Error'}: ${error?.message || error}` };
  }
  console.log(JSON.stringify(result));
  process.exit(result.status === 'ok' ? 0 : 1);
}
