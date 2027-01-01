// Queue tab "Now running" strip (user request 2026-11-27): one glance at what the pipeline is doing right now, above every other section.
// Fed by the same GET /api/v2/queue payload the tab already polls (conversions.current, views.running, tasks, colab, mode, services, convert_hold,
// stalled); there is no request of its own. Shows
//   * running things with how long they have been running: conversions (set / race / module / backend step), view and front generation jobs,
//     layer builds and post-select tasks, Colab runtimes that are busy (GPU generation, CPU processing slots, active downloads);
//   * Hyper3D lane tabs (hyper3d_lane: one row per open tab, "Hyper3D <set> <race>/<module> <phase>"; a tab that still waits for the submit slot is
//     a waiting row, a lane that is not alive but has requests is one waiting row) and the view runner's Codex usage-limit pause (views.pause: a chip
//     plus a waiting row with the pending view tasks and the jobs in processing_views);
//   * waiting things (a module that is waiting for Colab, a Colab backlog) as a separate, dimmer "waiting" group, never as running;
//   * the pipeline mode and what pauses it (PAUSE file, mode, you at the PC, CONVERT_HOLD) and a warning for every stopped / crashed service;
//   * "Idle - nothing running" when there is nothing in either group.
// The strip rebuilds its DOM only when its structure changes; the elapsed times tick in place once a second, so the 3 s poll never flickers it.
import { badge, duration, h, pretty } from './util.js';

const ACTIVE_TASK = new Set(['running', 'starting', 'stalled', 'orphan']);
const SERVICE_BAD = new Set(['crashed', 'held', 'duplicate']);
const LANE_TEXT = { layers: 'Layer build', bare: 'Bare layer build', monster_convert: 'Monster conversion', label_review: 'Label review', colour_lod: 'Colour LODs' };

const asList = value => (Array.isArray(value) ? value : []);
const asMap = value => (value && typeof value === 'object' && !Array.isArray(value) ? value : {});
const num = value => (typeof value === 'number' && Number.isFinite(value) ? value : null);

/** {set, module} of a Colab queue id `<set>__<job_id>__<race>__<module>__s<seed>` (null fields for another shape). */
function qidWhat(qid) {
  const parts = typeof qid === 'string' ? qid.split('__') : [];
  return parts.length >= 5 ? { set: parts[0], module: `${parts[2]}/${parts[3]}` } : { set: null, module: null };
}

/** Seconds since an ISO timestamp (a trailing Z is UTC, a naive one is local time, as the browser reads it), or null. */
function secondsSince(iso) {
  const at = typeof iso === 'string' ? Date.parse(iso) : NaN;
  return Number.isNaN(at) ? null : Math.max(0, (Date.now() - at) / 1000);
}

/** A step label that says the module is not being worked on here: it waits for Colab (upload, queue, remote generation or processing, download). */
const isWaitingStep = step => typeof step === 'string' && /^colab/i.test(step);

/** What a view / fronts task name stands for: `views--<set>--<race>--<module>[-suffix]` or `fronts--<set>--<race>[-suffix]`. */
function taskName(name) {
  const parts = String(name || '').split('--');
  if (parts[0] === 'views' && parts.length === 4) return { kind: 'views', set: parts[1], unit: `${pretty(parts[2])} / ${pretty(parts[3].split('-')[0])}` };
  if (parts[0] === 'fronts' && parts.length === 3) return { kind: 'fronts', set: parts[1], unit: pretty(parts[2].split('-')[0]) };
  return { kind: parts[0] || 'task', set: null, unit: String(name || '') };
}

/** The items of the payload: {running: [...], waiting: [...]} with {key, kind, tone, set, what, detail, elapsed}. Pure: nothing here touches the DOM. */
export function nowItems(data) {
  const running = [];
  const waiting = [];

  for (const c of asList(data?.conversions?.current)) {
    const setName = String(c.job || '').split('--')[0];
    const item = { key: `convert:${c.job}:${c.module || ''}`, kind: 'Conversion', tone: 'info', set: setName, what: c.module ? pretty(c.module) : 'starting',
      detail: c.step || (c.module ? '' : 'claimed, no module yet'), elapsed: num(c.elapsed), pid: c.holder_pid };
    if (isWaitingStep(c.step)) waiting.push({ ...item, tone: 'warn', detail: `waiting: ${c.step}` });
    else running.push(item);
  }

  for (const r of asList(data?.views?.running)) {
    const parsed = taskName(r.name);
    running.push({ key: `view:${r.name}`, kind: parsed.kind === 'fronts' ? 'Fronts' : 'Views', tone: 'info', set: parsed.set, what: parsed.unit,
      detail: r.launching ? 'launching' : (r.job || ''), elapsed: num(r.elapsed) });
  }

  for (const t of asList(data?.tasks)) {
    if (!ACTIVE_TASK.has(t.state)) continue;
    const bad = t.state === 'stalled' || t.state === 'orphan';
    running.push({ key: `task:${t.id}`, kind: LANE_TEXT[t.lane] || (t.lane ? pretty(t.lane) : 'Layer build'), tone: bad ? 'error' : 'info', set: t.set,
      what: t.unit ? pretty(t.unit) : '',
      // a label review shows its step ("preparing 3/11 (body: orc male)", "judging 2/8", "applying"), also while it is stalled
      detail: bad ? [t.state, t.step].filter(Boolean).join(' · ') : t.state === 'starting' ? 'starting' : (t.step || (t.attempts > 1 ? `attempt ${t.attempts}` : '')),
      elapsed: num(t.elapsed) });
  }

  const lane = asMap(data?.hyper3d_lane);
  const laneTabs = asList(lane.tabs);
  for (const t of laneTabs) {
    const item = { key: `lane:${t.rid || t.key}`, kind: 'Hyper3D', tone: 'info', set: t.set || String(t.job || '').split('--')[0] || null,
      what: t.key ? pretty(t.key) : String(t.rid || ''), detail: t.phase || '', elapsed: num(t.elapsed) };
    if (t.waiting) waiting.push({ ...item, tone: 'warn' });
    else running.push(item);
  }
  const laneRequests = num(lane.requests) || 0;
  if (lane.alive && laneRequests > laneTabs.length) {
    waiting.push({ key: 'lane:queued', kind: 'Hyper3D', tone: 'warn', set: null, what: 'lane queue',
      detail: `${laneRequests - laneTabs.length} queued, waiting for a free tab`, elapsed: null });
  } else if (!lane.alive && laneRequests > 0) {
    waiting.push({ key: 'lane:down', kind: 'Hyper3D', tone: 'warn', set: null, what: 'lane not running',
      detail: [`${laneRequests} request${laneRequests === 1 ? '' : 's'} queued`, typeof lane.gate === 'string' ? lane.gate : ''].filter(Boolean).join(' · '), elapsed: null });
  }

  const viewsPause = asMap(data?.views?.pause);
  const pendingViews = num(data?.views?.counts?.pending) || 0;
  if (viewsPause.until_text && pendingViews > 0) {
    const jobs = num(data?.views?.jobs_in_processing_views) || 0;
    waiting.push({ key: 'views:paused', kind: 'Views', tone: 'warn', set: null, what: 'paused',
      detail: `${pendingViews} view task${pendingViews === 1 ? '' : 's'} pending${jobs ? ` · ${jobs} job${jobs === 1 ? '' : 's'} in processing_views` : ''}`, elapsed: null });
  }

  const colab = asMap(data?.colab);
  if (colab.show) {
    for (const i of asList(colab.instances)) {
      const what = qidWhat(i.qid);
      if (i.state === 'busy') {
        running.push({ key: `colab:${i.name}`, kind: 'Colab GPU', tone: i.stale ? 'warn' : 'info', set: i.set || what.set, what: i.module ? pretty(i.module) : what.module ? pretty(what.module) : i.name,
          detail: [i.gpu, i.stale ? 'no heartbeat' : ''].filter(Boolean).join(' · '), elapsed: secondsSince(i.since) });
      } else if (i.state === 'bootstrap') {
        running.push({ key: `colab:${i.name}`, kind: 'Colab GPU', tone: 'info', set: null, what: i.name, detail: ['starting runtime', i.gpu].filter(Boolean).join(' · '), elapsed: secondsSince(i.since) });
      }
    }
    for (const d of asList(colab.downloads?.active)) {
      const what = qidWhat(d.qid);
      running.push({ key: `colab-dl:${d.qid}`, kind: 'Colab download', tone: 'info', set: what.set, what: what.module ? pretty(what.module) : String(d.qid || ''),
        detail: d.percent != null ? `${Math.round(d.percent)}%` : '', elapsed: null });
    }
    const backlog = asMap(colab.backlog);
    const parts = [['staged', 'uploading'], ['queued', 'queued'], ['generating', 'generating'], ['generated', 'generated, waiting for download'], ['downloading', 'downloading']]
      .filter(([key]) => backlog[key]).map(([key, label]) => `${backlog[key]} ${label}`);
    if (parts.length) waiting.push({ key: 'colab:backlog', kind: 'Colab GPU', tone: 'warn', set: null, what: 'backlog', detail: parts.join(' · '), elapsed: null });

    const reduce = asMap(colab.reduce);
    for (const i of asList(reduce.instances)) {
      for (const s of asList(i.slots).filter(slot => slot.rid)) {
        const what = qidWhat(s.rid);
        running.push({ key: `colab-cpu:${i.name}:${s.slot}`, kind: 'Colab CPU', tone: 'info', set: what.set, what: what.module ? pretty(what.module) : String(s.rid),
          detail: [s.step, i.name].filter(Boolean).join(' · '), elapsed: secondsSince(s.since) });
      }
    }
    for (const d of asList(reduce.downloads?.active)) {
      const what = qidWhat(d.qid);
      running.push({ key: `colab-cpu-dl:${d.qid}`, kind: 'Colab CPU download', tone: 'info', set: what.set, what: what.module ? pretty(what.module) : String(d.qid || ''),
        detail: d.percent != null ? `${Math.round(d.percent)}%` : '', elapsed: null });
    }
    const rb = asMap(reduce.backlog);
    const rparts = [['staged', 'waiting to upload'], ['uploading', 'uploading'], ['queued', 'queued'], ['processed', 'processed, waiting for download'], ['downloading', 'downloading']]
      .filter(([key]) => rb[key]).map(([key, label]) => `${rb[key]} ${label}`);
    if (rparts.length) waiting.push({ key: 'colab-cpu:backlog', kind: 'Colab CPU', tone: 'warn', set: null, what: 'backlog', detail: rparts.join(' · '), elapsed: null });
  }
  return { running, waiting };
}

/** "01:03" for a pause ending today, "01:03 tomorrow" / "01:03 on 2026-11-29" otherwise (`untilText` is the runner's local "YYYY-MM-DD HH:MM"). */
export function untilLabel(untilText, now = new Date()) {
  const [date, clock] = String(untilText || '').split(' ');
  if (!date || !clock) return String(untilText || '');
  const pad = n => String(n).padStart(2, '0');
  const day = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  if (date === day(now)) return clock;
  return date === day(tomorrow) ? `${clock} tomorrow` : `${clock} on ${date}`;
}

/** The status lines: [{tone: 'ok' | 'info' | 'warn' | 'error', text}], the mode first. Pure. */
export function nowStatus(data, now = new Date()) {
  const out = [];
  const mode = asMap(data?.mode);
  const modeKey = mode.mode?.mode;
  if (data?.mode) {
    out.push({ tone: 'info', text: `Mode: ${mode.mode?.label || modeKey || 'unknown'}` });
    if (mode.pause) {
      const scope = asList(mode.pause.scope).join(' + ');
      out.push({ tone: 'warn', text: `Paused: ${mode.pause.reason || 'no reason given'}${scope ? ` (${scope})` : ''}` });
    }
    if (modeKey === 'pause') out.push({ tone: 'warn', text: 'Everything is paused (mode: Pause everything)' });
    else if (modeKey === 'pause-conversions') out.push({ tone: 'warn', text: 'Conversions are paused (mode: Pause conversions); images keep running' });
    else if (modeKey === 'monsters-only') out.push({ tone: 'info', text: 'Only monster conversions run (mode: Monsters only); character conversions are paused, images keep running' });
    else if (modeKey === 'views-run' && mode.away === false) out.push({ tone: 'warn', text: 'Conversions wait while you are at the PC (images keep running)' });
    if (mode.supervisor_running === false) out.push({ tone: 'error', text: mode.warning || 'The supervisor is not running: the mode has no effect on conversions' });
  }
  const hold = data?.mode?.convert_hold ?? data?.convert_hold ?? data?.services?.convert_hold;
  if (hold) out.push({ tone: 'warn', text: `Conversions held (CONVERT_HOLD)${hold.reason ? `: ${hold.reason}` : ''}` });
  const services = asMap(asMap(data?.services).services);
  for (const [name, svc] of Object.entries(services)) {
    if (!svc || typeof svc !== 'object') continue;
    const note = svc.message || svc.error;
    if (SERVICE_BAD.has(svc.state)) out.push({ tone: 'error', text: `Service ${name}: ${svc.state}${note ? ` (${note})` : ''}` });
    else if (svc.state === 'stopped' && svc.enabled && svc.message !== 'stopped on request') out.push({ tone: 'warn', text: `Service ${name} is not running` });
    else if (svc.state === 'waiting' && svc.enabled && !/waiting for the supervisor/.test(String(svc.message || ''))) out.push({ tone: 'warn', text: `Service ${name} has not started${note ? ` (${note})` : ''}` });
  }
  const colab = asMap(data?.colab);
  if (colab.show && colab.service_enabled && colab.manager === 'stale') out.push({ tone: 'warn', text: 'Colab manager: no recent status (not running?)' });
  if (colab.show && colab.capacity_backoff_s) out.push({ tone: 'warn', text: `Colab: no capacity, backing off ${duration(colab.capacity_backoff_s)}` });
  const lane = asMap(data?.hyper3d_lane);
  const tabs = asList(lane.tabs).length;
  const requests = num(lane.requests) || 0;
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  if (lane.alive && (tabs || requests)) out.push({ tone: 'info', text: `Hyper3D lane: ${plural(tabs, 'tab')}, ${plural(requests, 'request')}` });
  else if (!lane.alive && requests > 0) out.push({ tone: 'warn', text: `Hyper3D lane is not running: ${plural(requests, 'request')} queued` });
  const viewsPause = asMap(data?.views?.pause);
  if (viewsPause.until_text) {
    out.push({ tone: 'warn', text: `View generation paused: ${viewsPause.reason || 'paused'} until ${untilLabel(viewsPause.until_text, now)}` });
  }
  if (num(data?.stalled) > 0) out.push({ tone: 'error', text: `${data.stalled} layer build${data.stalled === 1 ? '' : 's'} stalled` });
  return out;
}

/** Build the strip. Returns {node, update(data), dispose()}. */
export function createNowRunning() {
  const title = h('h3', { class: 'q-heading', text: 'Now running' });
  const headline = h('span', { class: 'q-now-head' });
  const status = h('div', { class: 'q-now-status' });
  const list = h('div', { class: 'q-now-list' });
  const node = h('section', { class: 'q-now', dataset: { sec: 'now' }, 'aria-live': 'polite' }, h('div', { class: 'q-now-top' }, title, headline), status, list);
  let sig = '';
  let fetchedAt = Date.now();
  let base = new Map();            // item key -> elapsed seconds at fetchedAt
  let spans = new Map();           // item key -> the <span> showing it

  function tick() {
    const delta = (Date.now() - fetchedAt) / 1000;
    for (const [key, span] of spans) {
      const start = base.get(key);
      const textNow = start == null ? '' : duration(start + delta);
      if (span.textContent !== textNow) span.textContent = textNow;
    }
  }

  const row = (item, group) => {
    const time = h('span', { class: 'q-now-time' });
    spans.set(item.key, time);
    return h('div', { class: `q-now-item ${group} tone-${item.tone}`, dataset: { kind: item.kind, group } },
      h('span', { class: 'q-now-kind', text: item.kind }),
      h('span', { class: 'q-now-what' },
        item.set ? h('b', { text: pretty(item.set) }) : null, item.set && item.what ? ' ' : null, item.what ? h('span', { text: item.what }) : null),
      item.detail ? h('span', { class: 'q-now-detail', text: item.detail }) : null,
      time);
  };

  function update(data) {
    if (!data) return;
    const items = nowItems(data);
    const lines = nowStatus(data);
    const paused = lines.some(line => line.tone === 'warn' && /^(Paused|Everything is paused|Conversions are paused|Conversions held|View generation paused)/.test(line.text));
    const next = JSON.stringify([items.running.map(({ elapsed, ...rest }) => rest), items.waiting.map(({ elapsed, ...rest }) => rest), lines]);
    fetchedAt = Date.now();
    base = new Map([...items.running, ...items.waiting].map(item => [item.key, item.elapsed]));
    if (next !== sig) {
      sig = next;
      spans = new Map();
      const worst = lines.some(l => l.tone === 'error') ? 'error' : lines.some(l => l.tone === 'warn') ? 'warn' : 'ok';
      node.dataset.tone = worst;
      headline.replaceChildren(...[
        items.running.length ? badge(`${items.running.length} running`, 'info') : badge('idle', 'ok'),
        items.waiting.length ? badge(`${items.waiting.length} waiting`, 'warn') : null,
        paused ? badge('paused', 'warn') : null].filter(Boolean));
      status.replaceChildren(...lines.map(line => h('span', { class: `q-now-chip tone-${line.tone}`, text: line.text })));
      const idle = !items.running.length && !items.waiting.length;
      list.replaceChildren(...[
        ...items.running.map(item => row(item, 'running')),
        ...items.waiting.map(item => row(item, 'waiting')),
        idle ? h('div', { class: 'q-now-idle', text: paused ? 'Idle - nothing running (paused)' : 'Idle - nothing running' }) : null].filter(Boolean));
    }
    tick();
  }

  const timer = setInterval(tick, 1000);
  return { node, update, dispose() { clearInterval(timer); } };
}
