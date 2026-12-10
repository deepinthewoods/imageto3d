// LOD Lab tab: interactive side-by-side A/B trial for mesh reduction & cleanup methods (2026-12-06).
// Non-destructive: reads models/ (and offload prep.npz) and writes trials under experiments/lod_ab_trial/.
// Synced dual three.js viewports (Side A vs Side B), wireframe & wearable toggles, live comparison metrics table.
import { api } from './api.js';
import { createViewer, forgetGlb } from './viewer.js';
import { toast } from './toast.js';
import { button, fillSelect, h, lodLabel, pretty, storage, toggle } from './util.js';

const fmtInt = v => (typeof v === 'number' ? v.toLocaleString() : '—');
const fmtPct = v => (typeof v === 'number' ? `${v.toFixed(1)}%` : '—');

/** Parse `#lod_lab?set=...&job=...&race=...&module=...` query params from location.hash. */
function hashQuery() {
  const raw = location.hash.slice(1);
  const q = raw.indexOf('?');
  if (q < 0) return {};
  const p = new URLSearchParams(raw.slice(q + 1));
  return { set: p.get('set') || '', job: p.get('job') || '', race: p.get('race') || '', module: p.get('module') || '' };
}

/** Mount the LOD Lab page into `container`. Returns {unmount}. */
export function mountLodLab(container) {
  let alive = true;
  let catalogData = null;      // {sets, methods, defaults}
  let unitView = null;         // GET /api/v2/lod_trial?set=...
  let running = false;
  let wire = storage.get('lodlab.wire', true);
  let wearOnly = storage.get('lodlab.wearOnly', false);
  let backRed = storage.get('lodlab.backRed', true);
  let syncCam = storage.get('lodlab.syncCam', true);
  let sideAId = '';
  let sideBId = '';
  let loadSeqA = 0;
  let loadSeqB = 0;

  // ---- sidebar controls -----------------------------------------------------------------------------
  const stageFilter = h('select', { title: 'Filter sets by stage', onchange: () => populateSets() });
  fillSelect(stageFilter, [
    ['all', 'All stages'],
    ['3d', '3D (unapproved)'],
    ['aligned', 'Aligned (approved)'],
    ['completed', 'Completed'],
    ['colour', 'Has colour LODs'],
  ], storage.get('lodlab.stage', 'all'));

  const searchInput = h('input', { type: 'search', placeholder: 'Filter sets…', class: 'lod-lab-search', oninput: () => populateSets() });
  const setSelect = h('select', { class: 'lod-lab-select', title: 'Set', onchange: () => populateUnits() });
  const unitSelect = h('select', { class: 'lod-lab-select', title: 'Race / module', onchange: () => loadUnit() });

  const autoBox = h('div', { class: 'lod-lab-auto', text: 'Select a module to inspect Auto LOD and run A/B trials.' });
  const hpBadge = h('div', { class: 'lod-lab-hp' });

  const methodsBox = h('div', { class: 'lod-lab-methods' });
  const methodChecks = new Map();

  // Tunable parameters
  const cleanSrcSelect = h('select', { title: 'Which existing LOD to run Stage-2 cleanup on' });
  const baseMultInput = h('input', { type: 'number', step: '0.1', min: '0', max: '10', value: '1.2', style: 'width:64px' });
  const trimMultInput = h('input', { type: 'number', step: '0.5', min: '0', max: '20', value: '4.5', style: 'width:64px' });
  const budgetLoInput = h('input', { type: 'number', step: '50', min: '200', max: '8000', value: '1200', style: 'width:72px' });
  const budgetHiInput = h('input', { type: 'number', step: '50', min: '300', max: '10000', value: '1850', style: 'width:72px' });
  const minEdgeInput = h('input', { type: 'number', step: '0.05', min: '0.1', max: '2.0', value: '0.45', style: 'width:64px' });
  const forceCheck = h('input', { type: 'checkbox' });

  const runBtn = button('Run A/B Trial', () => runTrial(), 'primary', 'Generate selected trial methods under experiments/lod_ab_trial/ (non-destructive)');
  const runStatus = h('div', { class: 'lod-lab-status' });

  const paramsDetails = h('details', { class: 'lod-lab-params', open: false },
    h('summary', { text: 'Parameters' }),
    h('div', { class: 'lod-lab-param-row' }, h('label', { text: 'Cleanup source LOD' }), cleanSrcSelect),
    h('div', { class: 'lod-lab-param-row' }, h('label', { text: 'Base / Trim attr mult', title: 'Weight multiplier (x err) for base+primary+secondary vs tertiary+accent' }),
      h('span', { class: 'lod-lab-pair' }, baseMultInput, ' / ', trimMultInput)),
    h('div', { class: 'lod-lab-param-row' }, h('label', { text: 'Budget wear tris', title: 'Target wearable triangle band for Budget-guided attr-QEM (Rec C)' }),
      h('span', { class: 'lod-lab-pair' }, budgetLoInput, ' – ', budgetHiInput)),
    h('div', { class: 'lod-lab-param-row' }, h('label', { text: 'Min edge (% height)', title: 'Stage-2 short-edge collapse threshold' }), minEdgeInput),
    h('label', { class: 'lod-lab-force' }, forceCheck, ' Force rebuild cached methods'),
  );

  const side = h('div', { class: 'lod-lab-side' },
    h('div', { class: 'hint', text: 'Non-destructive A/B comparison of existing LODs, smooth attr-QEM (Rec A), Stage-2 cleanup (Rec B, works on already-approved meshes too), and budget-guided attr-QEM (Rec C). Writes only to experiments/lod_ab_trial/.' }),
    h('div', { class: 'lod-lab-pick' },
      h('div', { class: 'lod-lab-row' }, stageFilter, searchInput),
      h('div', { class: 'lbl', text: 'Set' }), setSelect,
      h('div', { class: 'lbl', text: 'Race / module' }), unitSelect,
    ),
    autoBox,
    hpBadge,
    h('div', { class: 'lbl', text: 'Trial methods' }),
    methodsBox,
    paramsDetails,
    h('div', { class: 'lod-lab-run-row' }, runBtn),
    runStatus,
  );

  // ---- main area: dual synced viewers + comparison table --------------------------------------------
  const selectA = h('select', { class: 'lod-lab-cand', onchange: () => { sideAId = selectA.value; loadSide('A'); } });
  const selectB = h('select', { class: 'lod-lab-cand', onchange: () => { sideBId = selectB.value; loadSide('B'); } });
  const swapBtn = button('⇄ Swap', () => { const t = sideAId; sideAId = sideBId; sideBId = t; syncCandSelects(); loadSide('A'); loadSide('B'); }, '', 'Swap Side A and Side B');
  const wireTgl = toggle('Wireframe', wire, on => {
    wire = on; storage.set('lodlab.wire', on);
    viewerA.setWireframe(on); viewerB.setWireframe(on);
  });
  const wearTgl = toggle('Wearable only', wearOnly, on => {
    wearOnly = on; storage.set('lodlab.wearOnly', on);
    loadSide('A', true); loadSide('B', true);
  });
  const backTgl = toggle('Red backs', backRed, on => {
    backRed = on; storage.set('lodlab.backRed', on);
    viewerA.setBackRed(on); viewerB.setBackRed(on);
  });
  const syncTgl = toggle('Sync cameras', syncCam, on => { syncCam = on; storage.set('lodlab.syncCam', on); });
  const resetBtn = button('Reset view', () => { viewerA.resetView(); viewerB.resetView(); }, '', 'Frame both models');

  const toolbar = h('div', { class: 'lod-lab-toolbar' },
    h('span', { class: 'lod-lab-ab-pick' }, h('strong', { text: 'A:' }), selectA),
    swapBtn,
    h('span', { class: 'lod-lab-ab-pick' }, h('strong', { text: 'B:' }), selectB),
    h('span', { class: 'lod-lab-toggles' }, wireTgl.label, wearTgl.label, backTgl.label, syncTgl.label, resetBtn),
  );

  const headA = h('div', { class: 'lod-lab-pane-head' });
  const headB = h('div', { class: 'lod-lab-pane-head' });
  const wrapA = h('div', { class: 'viewer-wrap lod-lab-viewer' });
  const wrapB = h('div', { class: 'viewer-wrap lod-lab-viewer' });
  const msgA = h('div', { class: 'viewer-message', hidden: true });
  const msgB = h('div', { class: 'viewer-message', hidden: true });
  wrapA.append(msgA);
  wrapB.append(msgB);

  const split = h('div', { class: 'lod-lab-split' },
    h('div', { class: 'lod-lab-pane' }, headA, wrapA),
    h('div', { class: 'lod-lab-pane' }, headB, wrapB),
  );

  const tableWrap = h('div', { class: 'lod-lab-table-wrap' });
  const main = h('div', { class: 'lod-lab-main' }, toolbar, split, tableWrap);
  container.replaceChildren(h('div', { class: 'lod-lab-page' }, side, main));

  const viewerA = createViewer(wrapA);
  const viewerB = createViewer(wrapB);
  viewerA.setWireframe(wire);
  viewerB.setWireframe(wire);
  viewerA.setBackRed(backRed);
  viewerB.setBackRed(backRed);

  // ---- camera lockstep sync between A and B ---------------------------------------------------------
  let activeSource = null;
  let rafId = 0;
  let lastViewKey = '';
  const viewKey = v => (v ? `${v.position.map(x => x.toFixed(4)).join(',')}|${v.target.map(x => x.toFixed(4)).join(',')}` : '');
  const onEnterA = () => { activeSource = 'A'; };
  const onEnterB = () => { activeSource = 'B'; };
  wrapA.addEventListener('pointerdown', onEnterA, { capture: true });
  wrapA.addEventListener('wheel', onEnterA, { capture: true, passive: true });
  wrapB.addEventListener('pointerdown', onEnterB, { capture: true });
  wrapB.addEventListener('wheel', onEnterB, { capture: true, passive: true });

  function syncLoop() {
    if (!alive) return;
    if (syncCam && activeSource && viewerA.hasModel && viewerB.hasModel) {
      const src = activeSource === 'A' ? viewerA : viewerB;
      const dst = activeSource === 'A' ? viewerB : viewerA;
      const v = src.getView();
      const k = viewKey(v);
      if (v && k !== lastViewKey) {
        lastViewKey = k;
        dst.setView(v);
      }
    }
    rafId = requestAnimationFrame(syncLoop);
  }
  rafId = requestAnimationFrame(syncLoop);

  // ---- data helpers ---------------------------------------------------------------------------------
  function allCandidates() {
    const trial = unitView?.trial;
    const existing = trial?.existing || unitView?.existing || [];
    const results = trial?.results || [];
    return [...existing, ...results];
  }

  function candidateById(id) {
    return allCandidates().find(c => c.id === id) || null;
  }

  function renderMethods(methods, hasHp) {
    methodsBox.replaceChildren();
    methodChecks.clear();
    for (const m of methods || []) {
      const disabled = m.needs_hp && !hasHp;
      const prev = storage.get(`lodlab.m.${m.id}`, m.default_on);
      const cb = h('input', {
        type: 'checkbox',
        checked: !disabled && !!prev,
        disabled,
        onchange: () => storage.set(`lodlab.m.${m.id}`, cb.checked),
      });
      methodChecks.set(m.id, cb);
      methodsBox.append(h('label', { class: 'lod-lab-m-item' + (disabled ? ' disabled' : ''), title: disabled ? 'Requires high-poly prep.npz + wearcut/labels.npz' : m.desc },
        cb, h('span', { text: m.label })));
    }
  }

  function populateSets(preferSet = '') {
    const sets = catalogData?.sets || [];
    const st = stageFilter.value;
    storage.set('lodlab.stage', st);
    const q = searchInput.value.trim().toLowerCase();
    const filtered = sets.filter(s => {
      if (st === 'colour' && !s.has_colour) return false;
      if (st !== 'all' && st !== 'colour' && s.stage !== st) return false;
      if (q && !s.set.toLowerCase().includes(q)) return false;
      return true;
    });
    const wanted = preferSet || setSelect.value || storage.get('lodlab.set', '');
    const opts = filtered.map(s => [s.set, `${pretty(s.set)} [${s.stage}${s.has_colour ? ' · C' : ''}]`]);
    fillSelect(setSelect, opts.length ? opts : [['', 'No matching sets']], opts.some(([v]) => v === wanted) ? wanted : (opts[0]?.[0] || ''));
    populateUnits();
  }

  function populateUnits(preferKey = '') {
    const s = (catalogData?.sets || []).find(x => x.set === setSelect.value);
    if (!s) {
      fillSelect(unitSelect, [['', '—']], '');
      return;
    }
    storage.set('lodlab.set', s.set);
    const keyOf = u => `${u.job}|${u.race}|${u.module}`;
    const opts = s.units.map(u => [keyOf(u), `${pretty(u.race)} · ${pretty(u.module)}${u.lod ? ` (${lodLabel(u.lod)})` : ''}${u.has_trial ? ' ★' : ''}`]);
    // Prefer human_male if none specified
    let wanted = preferKey || storage.get(`lodlab.unit.${s.set}`, '');
    if (!opts.some(([v]) => v === wanted)) {
      const hm = s.units.find(u => u.race === 'human_male');
      wanted = hm ? keyOf(hm) : (opts[0]?.[0] || '');
    }
    fillSelect(unitSelect, opts, wanted);
    loadUnit();
  }

  function selectedUnitCoords() {
    const set = setSelect.value;
    const raw = unitSelect.value;
    if (!set || !raw) return null;
    const [job, race, module] = raw.split('|');
    return { set, job, race, module };
  }

  async function loadUnit() {
    const u = selectedUnitCoords();
    if (!u) return;
    storage.set(`lodlab.unit.${u.set}`, unitSelect.value);
    runStatus.textContent = 'Loading unit…';
    try {
      const data = await api.lodTrialUnit(u);
      if (!alive) return;
      unitView = data;
      const info = data.unit;
      // Update Auto LOD box
      const al = info.auto_lod;
      autoBox.replaceChildren(
        h('div', { class: 'lod-lab-auto-title', text: `Auto LOD: ${al?.lod ? lodLabel(al.lod) : '—'}${info.lod ? ` · Current/approved: ${lodLabel(info.lod)}` : ' · Unsaved'}` }),
        h('div', { class: 'lod-lab-auto-why', text: al?.reason || '' }),
      );
      hpBadge.textContent = info.has_hp ? `High-poly prep available (${info.prep_from})` : 'No high-poly prep found — Stage-2 cleanup (Rec B) still available on existing LODs';
      hpBadge.className = 'lod-lab-hp ' + (info.has_hp ? 'ok' : 'warn');

      renderMethods(data.methods || catalogData?.methods || [], info.has_hp);

      // Update cleanup source dropdown and budget defaults
      const ex = data.existing || [];
      const defaultClean = info.lod && ex.some(e => e.lod === info.lod) ? info.lod : (ex.some(e => e.lod === '0p4c') ? '0p4c' : (ex[0]?.lod || ''));
      fillSelect(cleanSrcSelect, ex.map(e => [e.lod, `${lodLabel(e.lod)} (${fmtInt(e.triangles)} tris)`]), data.trial?.params?.cleanup_source_lod || defaultClean);
      const defB = data.trial?.params ? [data.trial.params.budget_lo, data.trial.params.budget_hi] : (info.default_budget || [1200, 1850]);
      if (defB[0]) budgetLoInput.value = String(defB[0]);
      if (defB[1]) budgetHiInput.value = String(defB[1]);

      // Pick smart default A & B
      const cands = allCandidates();
      const pickFirst = ids => ids.find(id => cands.some(c => c.id === id)) || cands[0]?.id || '';
      sideAId = pickFirst([info.lod ? `existing_${info.lod}` : '', 'existing_0p4c', 'existing_0p4']);
      sideBId = pickFirst(['budget_qem_clean', 'budget_qem', 'attr_qem_clean_0p4', 'attr_qem_0p4', 'cleanup_existing', 'existing_0p4', 'existing_0p2']);
      if (sideBId === sideAId && cands.length > 1) sideBId = cands.find(c => c.id !== sideAId)?.id || sideAId;

      syncCandSelects();
      renderTable();
      runStatus.textContent = data.trial ? `Loaded cached trial (${data.trial.results?.length || 0} methods).` : 'Ready. Click "Run A/B Trial" to generate methods.';
      await Promise.all([loadSide('A', false), loadSide('B', false)]);
    } catch (error) {
      if (!alive) return;
      runStatus.textContent = `Load error: ${error.message}`;
      toast(error.message);
    }
  }

  function syncCandSelects() {
    const cands = allCandidates();
    const opts = cands.map(c => {
      const m = c.metrics;
      const t = m?.triangles ?? c.triangles;
      return [c.id, `${c.label}${t != null ? ` · ${fmtInt(t)} tris` : ''}`];
    });
    fillSelect(selectA, opts, sideAId);
    fillSelect(selectB, opts, sideBId);
    sideAId = selectA.value;
    sideBId = selectB.value;
  }

  function updatePaneHead(sideTag, cand) {
    const head = sideTag === 'A' ? headA : headB;
    if (!cand) {
      head.replaceChildren(h('span', { text: `Side ${sideTag}: —` }));
      return;
    }
    const m = cand.metrics || {};
    const tris = m.triangles ?? cand.triangles;
    const wear = m.wearable_triangles ?? cand.wearable_triangles;
    const parts = [`${fmtInt(tris)} tris`, wear != null ? `${fmtInt(wear)} wear` : ''];
    if (m.tiny_area != null) parts.push(`${m.tiny_area} tiny`);
    if (m.slivers != null) parts.push(`${m.slivers} slivers`);
    if (m.tert_recall_pct != null) parts.push(`yellow ${m.tert_recall_pct}%`);
    head.replaceChildren(
      h('span', { class: 'lod-lab-side-tag', text: sideTag }),
      h('strong', { text: cand.label }),
      h('span', { class: 'lod-lab-pane-stats', text: parts.filter(Boolean).join(' · ') }),
    );
  }

  async function loadSide(sideTag, keepView = true) {
    const cand = candidateById(sideTag === 'A' ? sideAId : sideBId);
    const viewer = sideTag === 'A' ? viewerA : viewerB;
    const msg = sideTag === 'A' ? msgA : msgB;
    updatePaneHead(sideTag, cand);
    if (!cand) {
      viewer.clear();
      msg.hidden = false;
      msg.textContent = 'No model selected';
      return;
    }
    const url = (wearOnly && cand.wearable_url) ? cand.wearable_url : cand.url;
    const mySeq = sideTag === 'A' ? ++loadSeqA : ++loadSeqB;
    msg.hidden = false;
    msg.textContent = `Loading ${cand.label}…`;
    try {
      const prevView = keepView && viewer.hasModel ? viewer.getView() : null;
      await viewer.load([url], { keepView: !!prevView });
      if (!alive || mySeq !== (sideTag === 'A' ? loadSeqA : loadSeqB)) return;
      viewer.setWireframe(wire);
      viewer.setBackRed(backRed);
      if (prevView) viewer.setView(prevView);
      msg.hidden = true;
    } catch (error) {
      if (!alive) return;
      msg.hidden = false;
      msg.textContent = `Failed to load: ${error.message}`;
    }
  }

  function renderTable() {
    const cands = allCandidates();
    if (!cands.length) {
      tableWrap.replaceChildren();
      return;
    }
    const head = h('tr', null,
      h('th', { text: 'Compare' }),
      h('th', { text: 'Method' }),
      h('th', { text: 'Full tris', class: 'num' }),
      h('th', { text: 'Wear tris', class: 'num' }),
      h('th', { text: 'Tiny tris', class: 'num', title: 'Triangles with area < 5e-5 (0.5% height scale)' }),
      h('th', { text: 'Short edges', class: 'num', title: 'Triangles with an edge < 0.5% of body height' }),
      h('th', { text: 'Slivers', class: 'num', title: 'Skinny triangles with equilateral quality < 0.25' }),
      h('th', { text: 'Non-manif', class: 'num' }),
      h('th', { text: 'Mixed %', class: 'num', title: 'Area share of reduced faces straddling multiple high-poly roles (<75% top vote)' }),
      h('th', { text: 'Yellow rec / prec', class: 'num', title: 'Tertiary (yellow) high-poly area recall / precision' }),
      h('th', { text: 'Notes' }),
    );
    const rows = cands.map(c => {
      const m = c.metrics || {};
      const isA = c.id === sideAId;
      const isB = c.id === sideBId;
      const btnA = button('A', () => { sideAId = c.id; syncCandSelects(); renderTable(); loadSide('A'); }, isA ? 'ab-on' : 'ab-btn', 'Show on Side A');
      const btnB = button('B', () => { sideBId = c.id; syncCandSelects(); renderTable(); loadSide('B'); }, isB ? 'ab-on' : 'ab-btn', 'Show on Side B');
      const yell = (m.tert_recall_pct != null) ? `${m.tert_recall_pct}% / ${m.tert_prec_pct}%` : '—';
      return h('tr', { class: (c.kind === 'trial' ? 'trial-row' : 'existing-row') + (isA || isB ? ' active-row' : '') },
        h('td', { class: 'ab-cell' }, btnA, btnB),
        h('td', { text: c.label, class: 'method-name' }),
        h('td', { text: fmtInt(m.triangles ?? c.triangles), class: 'num' }),
        h('td', { text: fmtInt(m.wearable_triangles ?? c.wearable_triangles), class: 'num' }),
        h('td', { text: fmtInt(m.tiny_area), class: 'num' + ((m.tiny_area ?? 0) > 25 ? ' bad-metric' : '') }),
        h('td', { text: fmtInt(m.short_edges), class: 'num' + ((m.short_edges ?? 0) > 50 ? ' bad-metric' : '') }),
        h('td', { text: fmtInt(m.slivers), class: 'num' }),
        h('td', { text: fmtInt(m.non_manifold_edges), class: 'num' + ((m.non_manifold_edges ?? 0) > 0 ? ' bad-metric' : '') }),
        h('td', { text: fmtPct(m.mixed_pct), class: 'num' }),
        h('td', { text: yell, class: 'num' }),
        h('td', { text: c.notes || '', class: 'notes-cell' }),
      );
    });
    tableWrap.replaceChildren(h('table', { class: 'lod-lab-table' }, h('thead', null, head), h('tbody', null, ...rows)));
  }

  async function runTrial() {
    if (running) return;
    const u = selectedUnitCoords();
    if (!u) return;
    const methods = [...methodChecks.entries()].filter(([, cb]) => cb.checked && !cb.disabled).map(([id]) => id);
    if (!methods.length) {
      toast('Select at least one trial method first');
      return;
    }
    running = true;
    runBtn.disabled = true;
    const t0 = performance.now();
    runStatus.textContent = `Running ${methods.length} method${methods.length === 1 ? '' : 's'}…`;
    try {
      const body = {
        ...u,
        methods,
        force: forceCheck.checked,
        params: {
          base_mult: Number(baseMultInput.value) || 1.2,
          trim_mult: Number(trimMultInput.value) || 4.5,
          budget_lo: Number(budgetLoInput.value) || null,
          budget_hi: Number(budgetHiInput.value) || null,
          min_edge_frac: (Number(minEdgeInput.value) || 0.45) / 100.0,
          cleanup_source_lod: cleanSrcSelect.value || null,
        },
      };
      const res = await api.lodTrialRun(body);
      if (!alive) return;
      // Forget cached GLBs for the trial URLs so regenerated meshes reload cleanly
      for (const r of res.results || []) {
        if (r.url) forgetGlb(r.url);
        if (r.wearable_url) forgetGlb(r.wearable_url);
      }
      unitView = { ...unitView, unit: res.unit, trial: res };
      // Auto-select the first newly built trial method on Side B for instant A/B
      if (res.results?.length && (!sideBId || sideBId.startsWith('existing_'))) {
        const pref = ['budget_qem_clean', 'budget_qem', 'attr_qem_clean_0p4', 'attr_qem_0p4', 'cleanup_existing'];
        sideBId = pref.find(id => res.results.some(r => r.id === id)) || res.results[0].id;
      }
      syncCandSelects();
      renderTable();
      const sec = ((performance.now() - t0) / 1000).toFixed(1);
      runStatus.textContent = `Done in ${sec}s (${res.results?.length || 0} trial methods ready).`;
      toast(`LOD trial ready (${sec}s)`);
      await Promise.all([loadSide('A', true), loadSide('B', true)]);
    } catch (error) {
      if (!alive) return;
      runStatus.textContent = `Failed: ${error.message}`;
      toast(`LOD trial failed: ${error.message}`);
    } finally {
      running = false;
      runBtn.disabled = false;
    }
  }

  // ---- initial load ---------------------------------------------------------------------------------
  (async () => {
    try {
      const data = await api.lodTrialList();
      if (!alive) return;
      catalogData = data;
      const hq = hashQuery();
      if (hq.set) {
        stageFilter.value = 'all';
        populateSets(hq.set);
        if (hq.job && hq.race && hq.module) {
          populateUnits(`${hq.job}|${hq.race}|${hq.module}`);
        }
      } else {
        populateSets();
      }
    } catch (error) {
      if (!alive) return;
      runStatus.textContent = `Failed to load module list: ${error.message}`;
      toast(error.message);
    }
  })();

  return {
    unmount() {
      alive = false;
      cancelAnimationFrame(rafId);
      wrapA.removeEventListener('pointerdown', onEnterA, { capture: true });
      wrapA.removeEventListener('wheel', onEnterA, { capture: true });
      wrapB.removeEventListener('pointerdown', onEnterB, { capture: true });
      wrapB.removeEventListener('wheel', onEnterB, { capture: true });
      viewerA.dispose();
      viewerB.dispose();
    },
  };
}
