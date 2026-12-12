// Saves paint edits that are still stashed in this browser after a failed save (facepaint.js STASH), without opening each LOD
// (user 2026-11-28, after an app restart changed the token and a painting session's saves were refused). A stash holds the unit's
// WHOLE edit set (faces, marks, lips), so it replaces the saved edits; it is only sent when the GLB it was painted on (source sha) and
// the job are still the same and the set is not locked. A stash of another model is dropped silently; anything else stays stashed
// (no toast): facepaint.js offers it again, with a note in the dialog, when the LOD is opened.

import { api } from './api.js';
import { toast } from './toast.js';
import { pretty, storage } from './util.js';

const PREFIX = 'v2.paint.unsaved.';         // util.storage adds 'v2.'; facepaint.js STASH = 'paint.unsaved.'

/** key = `${itemId}/${race}/${module}/${job}/${lod}`; a monster id holds slashes itself, so the four last parts are read from the right. */
function parseKey(key) {
  const parts = key.split('/');
  if (parts.length < 5) return null;
  const [race, module, job, lod] = parts.slice(-4);
  return { itemId: parts.slice(0, -4).join('/'), race, module, job, lod };
}

export async function saveStashedPaint() {
  const keys = [];
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (k && k.startsWith(PREFIX)) keys.push(k.slice(PREFIX.length));
    }
  } catch { return; }
  const saved = [];
  const drop = key => {
    storage.set('paint.unsaved.' + key, null);
    try { localStorage.removeItem(PREFIX + key); } catch { /* ignore */ }
  };
  for (const key of keys) {
    const stash = storage.get('paint.unsaved.' + key);
    const t = parseKey(key);
    if (!stash || !t) continue;
    const name = `${pretty(t.race)} ${pretty(t.module)} ${t.lod}`;
    try {
      const info = await api.labelEdits({ id: t.itemId, race: t.race, module: t.module, lod: t.lod });
      // a stash painted on another model (new job / regenerated GLB) can never be applied (facepaint.js restoreStash refuses it too):
      // dropped silently (user 2026-12-11: the page-load toast about it was noise). A locked set's stash is kept, silently, in case it
      // is unapproved; the painter notes a restored stash inside the dialog itself.
      if (info.job !== t.job || info.source_sha256 !== stash.sha) { drop(key); continue; }
      if (info.locked) continue;
      const body = { id: t.itemId, race: t.race, module: t.module, lod: t.lod, job: t.job, source_sha256: stash.sha,
        base_updated_at: info.edits?.updated_at ?? null,
        // knife cuts (2026-12-04): a stash made since carries its cut ops, and its faces are numbered on that cut mesh (the server checks
        // them against it); an older stash has no `cuts` key and is refused by the server when the saved file has cuts
        ...(Array.isArray(stash.cuts) ? { cuts: stash.cuts } : { face_count: info.faces }),
        faces: stash.faces || {}, marks: stash.marks || [], ...(stash.lips ? { lips: stash.lips } : {}) };
      await api.saveLabelEdits(body);
      drop(key);
      saved.push(name);
    } catch {
      // kept: opening that LOD offers it again (with a note in the dialog)
    }
  }
  if (saved.length) toast(`Saved paint kept from an earlier failed save: ${saved.join(', ')}`, { ms: 10000 });
}
