// Thin fetch wrapper for /api/v2/*. Writes carry the per-session token (X-Token); a 409 means the item changed
// under us (another tab, the pipeline): the conflict handler refreshes state and tells the user, and the caller
// gets an ApiError with status 409 (and the server's current item, when it sent one) so it can reload its view.

let token = document.querySelector('meta[name="v2-token"]')?.content ?? '';

/** The app makes a new token at every start: after a restart a write is refused (403) until the page is reloaded, which lost unsaved work
 *  (user 2026-11-28). Read the current token from a fresh index.html (same origin only, so no other site can) and let the caller retry once. */
async function renewToken() {
  try {
    const html = await (await fetch('/', { cache: 'no-store' })).text();
    const fresh = new DOMParser().parseFromString(html, 'text/html').querySelector('meta[name="v2-token"]')?.content;
    if (fresh && fresh !== token) { token = fresh; return true; }
  } catch { /* server down: the original error stands */ }
  return false;
}
const BASE = '/api/v2';

export class ApiError extends Error {
  constructor(message, status, body) {
    super(message);
    this.status = status;
    this.body = body;
    /** The server's current copy of the item on a 409, when it sent one. */
    this.item = body?.item ?? null;
    /** The server's reason for a 409 / 503: rev, job, locked, unreadable, busy, read_only. */
    this.code = body?.code ?? null;
  }
  get conflict() { return this.status === 409; }
  /** A 409 that only means "somebody else changed it" (reload and retry), as opposed to a refusal that needs the user's attention. */
  get stale() { return this.status === 409 && (this.code === 'rev' || this.code === 'job' || this.code == null); }
}

let conflictHandler = null;
/** main.js registers what to do on a 409 (refresh state + toast). */
export function onConflict(fn) { conflictHandler = fn; }

function url(path, query) {
  const out = new URL(BASE + path, location.origin);
  for (const [key, value] of Object.entries(query || {})) {
    if (value != null) out.searchParams.set(key, value);
  }
  return out.pathname + out.search;
}

async function request(path, options = {}, renewed = false) {
  const { method = 'GET', query, json, blob, quiet = false } = options;
  const headers = {};
  let body;
  if (method !== 'GET') headers['X-Token'] = token;
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(json);
  } else if (blob) {
    headers['Content-Type'] = blob.type || 'application/octet-stream';
    body = blob;
  }
  let response;
  try {
    response = await fetch(url(path, query), { method, headers, body, cache: 'no-store' });
  } catch (error) {
    throw new ApiError(`Server not reachable (${error.message})`, 0, null);
  }
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (response.status === 403 && method !== 'GET' && !renewed && /token/i.test(data?.error || '') && await renewToken()) {
    return request(path, options, true);       // the app was restarted: same request with the new token
  }
  if (!response.ok) {
    const error = new ApiError(data?.error || `HTTP ${response.status}`, response.status, data);
    if (error.conflict && !quiet) conflictHandler?.(error);   // quiet: the caller shows the 409's own message (the service manager's "off")
    throw error;
  }
  return data;
}

export const api = {
  state: () => request('/state'),
  item: (id, extra) => request('/item', { query: { id, ...(extra || {}) } }),
  /** Concept-stage and set verbs. `rev` is the item revision the user saw (set verbs). `quiet`: a 409 is not routed to the global conflict handler (the caller words it). */
  action: (id, verb, { rev, args, quiet } = {}) =>
    request('/action', { method: 'POST', json: { id, verb, ...(rev != null ? { rev } : {}), ...(args ? { args } : {}) }, quiet: quiet === true }),
  /** One unit: {id, race, module, lod, rev}; every unit: {id, lod, all: true, rev}; monsters: {id, lod}. */
  lod: body => request('/lod', { method: 'POST', json: body }),
  /** Set an Amount: {id, race, group: outfit|shoes|body|gloves|boots|shoulders|glove_size|hand_shape|boot_tops|boot_top_fit|knee_size|shoe_fit|shoe_height|toe_point|sole_level|shoe_pitch, value: group-specific range (0..100, -100..100, or -200..200) | null, rev}. */
  amount: body => request('/amount', { method: 'POST', json: body }),
  shoes: body => request('/shoes', { method: 'POST', json: body }),
  /** POST /api/v2/hands {id, race, join: auto | wrist | elbow | null, game, from: own | right | left, rev}: an outfit's Hands box (user 2026-12-03; `from` = Arm ends from, 2026-12-10). */
  hands: body => request('/hands', { method: 'POST', json: body }),
  /** POST /api/v2/hand_align {id, race, on, rev}: an outfit race's "Align arms by hand" (user 2026-12-10); on also queues the hand-aligned variant build when it is missing. */
  handAlign: body => request('/hand_align', { method: 'POST', json: body }),
  /** POST /api/v2/aligned_mirror {id, race, side: none | left | right, snap, rev}: an outfit race's Mirror in Aligned (user 2026-12-10); a side also starts the fast mirror build when it is missing. */
  alignedMirror: body => request('/aligned_mirror', { method: 'POST', json: body }),
  /** POST /api/v2/stitch {id, race, method: weld | strip | socket | garment, rev}: the Stitch method of a race's limb pieces (user 2026-12-11); a method other than weld also queues the unit's stitch variant build when it is missing. */
  stitch: body => request('/stitch', { method: 'POST', json: body }),
  /** POST /api/v2/decimate {id, race, ratio, distance_mm (null = the whole piece), skin_only, rev}: Bake = save the Decimate settings of a race's limb pieces and bake them (user 2026-12-11); ratio 1 = off. */
  decimate: body => request('/decimate', { method: 'POST', json: body }),
  /** The Fit glove hands checkbox of one race of an armour set (Aligned, user 2026-12-01): {id, race, on: true|false, rev}. */
  handFit: body => request('/hand_fit', { method: 'POST', json: body }),
  /** The Fit boot feet checkbox of one race (with legs) of an armour set (Aligned, user 2026-12-01): {id, race, on: true|false, rev}. */
  footFit: body => request('/foot_fit', { method: 'POST', json: body }),
  /** The Mirror choice of one outfit unit (3D modal, user 2026-11-29): {id, race, module, job, rev, mirror: none|left|right, snap?: % of the height, hand_join?: mirrored|wrist|elbow (Left only)}. */
  mirror: body => request('/mirror', { method: 'POST', json: body }),
  /** Published layer builds of a race (and the race's bare layers) for the donor dropdowns and the Mix tab. */
  layers: race => request('/layers', { query: { race } }),
  queue: () => request('/queue'),
  /** op: retry | cancel | kill_retry | rebuild_stale. `extra` is merged into the body (kill_retry: {token} of the attempt the user saw). */
  queueOp: (op, id, extra) => request('/queue', { method: 'POST', json: { op, id, ...(extra || {}) } }),
  /**
   * Phase 4 Queue ops (service, mode, settings, check_tripo, release, view_retry, convert_reset): `body` = {op, ...args}. A 409 is NOT
   * routed to the global conflict handler (it would toast "Changed elsewhere"): the caller shows the server's message.
   */
  queuePost: body => request('/queue', { method: 'POST', json: body, quiet: true }),
  /**
   * Queue the automatic label review of a set in the 3D stage (3D dialog). A refusal (400) carries the reason. `units` = [{race, module, lod}]
   * reviews only those (Re-review changed LODs, user 2026-11-29); without it the whole set.
   */
  colourLods: (set, units, levels) => request('/queue', { method: 'POST', json: { op: 'colour_lod', set, ...(units ? { units } : {}), ...(levels?.length ? { levels } : {}) }, quiet: true }),
  labelReview: (set, units, opts) => request('/queue', { method: 'POST', json: { op: 'label_review', set, ...(units ? { units } : {}), ...(opts?.use_claude === false ? { use_claude: false } : {}) }, quiet: true }),
  /** Clean hems of a set in the 3D stage (3D dialog; tools/preview/v2/clean_hems.py): runs at once, answers {totals, units, clean_hems}; and its Undo. */
  cleanHems: set => request('/queue', { method: 'POST', json: { op: 'clean_hems', set }, quiet: true }),
  cleanHemsUndo: set => request('/queue', { method: 'POST', json: { op: 'clean_hems_undo', set }, quiet: true }),
  /** Yellow edges set-wide apply (3D dialog; tools/preview/v2/yellow_edges.py): spreads yellow onto perpendicular-ish edge faces at every unit's selected LOD. */
  yellowEdges: (set, strength) => request('/queue', { method: 'POST', json: { op: 'yellow_edges', set, strength }, quiet: true }),
  /** Face label edits of a reduced LOD (3D modal paint mode): {id, race, module, lod} -> roles, triangle counts, GLB sha256, saved edits. */
  labelEdits: query => request('/label_edits', { query }),
  /** Save them: {id, race, module, lod, job, source_sha256, base_updated_at, faces, marks}. A 409 (glb / changed / job / locked) is the caller's to word. */
  saveLabelEdits: body => request('/label_edits', { method: 'POST', json: body, quiet: true }),
  /**
   * The Knife (3D Paint, user 2026-12-04): the EFFECTIVE mesh of a LOD after `cuts` (the ops), made by the server's one implementation
   * (tools/tripo_pipeline/mesh_cuts.py). {id, race, module, lod, job, source_sha256, cuts} -> {faces, source_faces, mesh_sha256, parent,
   * origin, edge_flags, positions (base64 typed arrays)}. Computes only (a POST for the body's size; a read-only server answers it too).
   * A cut that cannot be made is a 400 with the reason; the caller words every error.
   */
  cutMesh: body => request('/cut_mesh', { method: 'POST', json: body, quiet: true }),
  /** LOD / decimation A/B Lab (tools/preview/v2/lod_trial.py; non-destructive under experiments/lod_ab_trial/). */
  lodTrialList: () => request('/lod_trial'),
  lodTrialUnit: query => request('/lod_trial', { query }),
  lodTrialRun: body => request('/lod_trial', { method: 'POST', json: body, quiet: true }),
  thumbnail: (glbUrl, blob) => request('/thumbnail', { method: 'POST', query: { url: glbUrl }, blob }),
};
