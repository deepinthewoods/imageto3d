// Version list of the Experiment A dialog (user 2026-12-26): every published iteration of the shown race, so any of them can be looked at.
// The data is /versions/<set>.json, written by tools/armour_cleanup/build_versions.py (without it the dialog keeps Current / Original only).
// An entry is the whole outfit after one publish: it names the edited slots of each unit; a unit it does not name is the original.
// View only: nothing here changes which version is live.
import { h } from './util.js';

export const CURRENT = 'current';
export const ORIGINAL = 'original';
const PART_NAMES = { body_armor: 'torso', right_gauntlet_boot: 'gloves + boots', outfit: 'outfit' };

/** The set's version index, or null when the script never wrote one. */
export async function fetchVersions(setName) {
  const response = await fetch(`/versions/${encodeURIComponent(setName)}.json`, { cache: 'no-cache' });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

/** The newest Neon entry of a race (its finished version; entries are newest first), or null. */
export const neonFinal = entries => entries.find(e => e.artist === 'Neon') ?? null;

/** The keys of the list from top to bottom: Current, Neon's finished version, Original, then every other iteration. */
export function listKeys(entries) {
  const neon = neonFinal(entries);
  return [CURRENT, ...(neon ? [neon.id] : []), ORIGINAL, ...entries.filter(e => e !== neon).map(e => e.id)];
}

export const entryName = entry => `${entry.artist} #${entry.n}`;

const whenText = entry => new Date(entry.t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });

export const entryText = entry => `${entryName(entry)} · ${whenText(entry)} · ${PART_NAMES[entry.part] || entry.part}`;

/**
 * The item as it was after `entry`, for `race`: the settings (decisions, fits) stay the live item's, each unit of the race is the
 * original build (the backup item's) with the entry's edited slots over it.
 */
export function versionItem(live, original, race, entry) {
  const builds = { ...live.builds };
  for (const key of Object.keys(builds)) {
    if (!key.startsWith(`${race}/`)) continue;
    const base = original?.builds?.[key] ?? builds[key];
    const edit = entry.builds[key.slice(race.length + 1)];
    if (!edit || !base?.slots) {
      builds[key] = base;
      continue;
    }
    const record = { ...base, slots: { ...base.slots, ...edit.slots }, blender_edit: { build_id: edit.build_id, slots: Object.keys(edit.slots) } };
    if (base.limbs?.base_slots) {                                   // the same as the server does for a live edit
      const baseSlots = { ...base.limbs.base_slots };
      for (const slot of Object.keys(baseSlots)) if (edit.slots[slot]) baseSlots[slot] = edit.slots[slot];
      record.limbs = { ...base.limbs, base_slots: baseSlots };
    }
    builds[key] = record;
  }
  return { ...live, builds };
}

/** The list box of the side panel. draw(entries | null, chosen key, message); `onPick(key)` on a click. null entries = box hidden. */
export function createVersionList({ onPick }) {
  const list = h('div', { class: 'version-list', role: 'listbox', 'aria-label': 'Versions' });
  const note = h('div', { class: 'hint' });
  const box = h('div', { class: 'version-box', hidden: true }, h('h3', { text: 'Versions' }), list, note);
  let shown = null;

  function draw(entries, selected, message = '') {
    box.hidden = !entries;
    if (!entries) return;
    const row = (key, name, detail, title, cls = '') => h('button', {
      type: 'button', role: 'option', class: `version-row ${cls}${key === selected ? ' on' : ''}`, title,
      'aria-selected': String(key === selected), dataset: { key }, onclick: () => onPick(key),
    }, h('b', { text: name }), h('span', { text: detail }));
    const top = list.scrollTop;
    const neon = neonFinal(entries);
    const live = entries.some(e => e.live) ? `live · ${{ Carbon: 'Gemini Carbon', Neon: 'Gemini Neon' }[entries.find(e => e.live).artist] || entries.find(e => e.live).artist}` : neon ? 'live · not cleaned up yet' : 'what is live';
    list.replaceChildren(
      row(CURRENT, 'Current', live, 'The version that is live now'),
      ...(neon ? [row(neon.id, 'Neon final', `${whenText(neon)} · whole outfit`, neon.note, 'neon')] : []),
      row(ORIGINAL, 'Original', 'before Experiment A', 'The backup taken before Experiment A'),
      ...entries.filter(e => e !== neon).map(e => row(e.id, entryName(e), `${whenText(e)} · ${PART_NAMES[e.part] || e.part}`, e.note, e.artist === 'Neon' ? 'neon' : '')));
    list.scrollTop = top;
    // keep the chosen row in view when the choice changed (keyboard stepping), without scrolling the side panel
    const on = list.querySelector('.version-row.on');
    if (on && selected !== shown) {
      const above = on.offsetTop - list.offsetTop;
      if (above < list.scrollTop) list.scrollTop = above;
      else if (above + on.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = above + on.offsetHeight - list.clientHeight;
    }
    shown = selected;
    note.textContent = message || (entries.length ? 'Up / Down or [ ] steps through the list.' : 'No iterations of this race yet.');
  }

  return { box, draw };
}
