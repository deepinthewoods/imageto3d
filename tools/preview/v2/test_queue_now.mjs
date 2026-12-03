/** The pure parts of the Queue tab's "Now running" strip (tools/preview/web/queue_now.js): which things are running, which are waiting and
 * which status lines show, from a GET /api/v2/queue payload.
 *
 *     node --test tools/preview/v2/test_queue_now.mjs
 */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { nowItems, nowStatus, untilLabel } from '../web/queue_now.js';

const idle = { conversions: { current: [] }, views: { running: [] }, tasks: [], colab: { show: false },
  mode: { mode: { mode: 'run', label: 'Run everything now' }, pause: null, away: true, supervisor_running: true }, services: { services: {} }, stalled: 0 };

test('idle payload: nothing running or waiting', () => {
  assert.deepEqual(nowItems(idle), { running: [], waiting: [] });
  assert.deepEqual(nowItems(undefined), { running: [], waiting: [] });
  assert.deepEqual(nowStatus(idle).map(l => l.tone), ['info']);
});

test('running conversion, view job and layer build; a finished task is not shown', () => {
  const data = { ...idle,
    conversions: { current: [{ job: 'plate--abc123', module: 'human_male/outfit', holder_pid: 5, step: 'hyper3d: new', elapsed: 61 }] },
    views: { running: [{ name: 'views--plate--human_male--body_armor-1', job: 'j1', elapsed: 12, launching: false }] },
    tasks: [{ id: 1, lane: 'layers', set: 'plate', unit: 'human_male/outfit', state: 'running', elapsed: 5, attempts: 2 },
      { id: 2, lane: 'layers', set: 'plate', unit: 'x', state: 'done', elapsed: 5 },
      { id: 3, lane: 'layers', set: 'plate', unit: 'y', state: 'stalled', elapsed: 9 }] };
  const { running, waiting } = nowItems(data);
  assert.equal(waiting.length, 0);
  assert.deepEqual(running.map(i => i.kind), ['Conversion', 'Views', 'Layer build', 'Layer build']);
  assert.equal(running[0].detail, 'hyper3d: new');
  assert.equal(running[0].elapsed, 61);
  assert.equal(running[1].what, 'human male / body armor');
  assert.equal(running[2].detail, 'attempt 2');
  assert.equal(running[3].tone, 'error');
  assert.equal(nowStatus({ ...data, stalled: 1 }).some(l => l.tone === 'error' && /stalled/.test(l.text)), true);
});

test('a running label review shows its step', () => {
  const data = { ...idle, tasks: [
    { id: 7, lane: 'label_review', set: 'plate_basic_05', unit: null, state: 'running', elapsed: 300, attempts: 1, step: 'judging 2/8' },
    { id: 8, lane: 'label_review', set: 'other', unit: null, state: 'queued', elapsed: null, attempts: 0, step: null },
    { id: 9, lane: 'label_review', set: 'stuck', unit: null, state: 'stalled', elapsed: 4000, attempts: 1, step: 'preparing 3/11 (body: orc_male)' }] };
  const { running } = nowItems(data);
  assert.deepEqual(running.map(i => [i.kind, i.set, i.what, i.detail, i.tone]), [
    ['Label review', 'plate_basic_05', '', 'judging 2/8', 'info'],
    ['Label review', 'stuck', '', 'stalled · preparing 3/11 (body: orc_male)', 'error']]);
});

test('a module waiting for Colab is waiting, not running; busy Colab runtimes are running', () => {
  const data = { ...idle,
    conversions: { current: [{ job: 's--a', module: 'dwarf_male/outfit', step: 'colab: generated, waiting for download', elapsed: 9 }] },
    colab: { show: true, instances: [{ name: 'vm1', state: 'busy', gpu: 'L4', qid: 's__a__dwarf_male__outfit__s1', since: null, stale: false },
      { name: 'vm2', state: 'idle', qid: null }], backlog: { queued: 2, generated: 1 }, downloads: { active: [] }, reduce: {} } };
  const { running, waiting } = nowItems(data);
  assert.deepEqual(running.map(i => [i.kind, i.what]), [['Colab GPU', 'dwarf male/outfit']]);
  assert.deepEqual(waiting.map(i => i.kind), ['Conversion', 'Colab GPU']);
  assert.match(waiting[1].detail, /2 queued/);
});

test('status lines: pause, hold, user at the PC and failing services', () => {
  const data = { ...idle,
    mode: { mode: { mode: 'views-run', label: 'Auto' }, pause: { reason: 'user present', scope: ['conversions'] }, away: false, supervisor_running: true },
    convert_hold: { reason: 'supervisor restarting' },
    services: { services: { supervisor: { state: 'running', enabled: true }, convert: { state: 'crashed', enabled: true, message: 'boom' },
      views: { state: 'stopped', enabled: true, message: null }, colab: { state: 'stopped', enabled: true, message: 'stopped on request' } } } };
  const lines = nowStatus(data).map(l => `${l.tone}:${l.text}`);
  assert.ok(lines.some(l => /^warn:Paused: user present \(conversions\)/.test(l)));
  assert.ok(lines.some(l => /^warn:Conversions wait while you are at the PC/.test(l)));
  assert.ok(lines.some(l => /^warn:Conversions held .*supervisor restarting/.test(l)));
  assert.ok(lines.some(l => /^error:Service convert: crashed \(boom\)/.test(l)));
  assert.ok(lines.some(l => /^warn:Service views is not running/.test(l)));
  assert.ok(!lines.some(l => /colab/.test(l)));
});

const laneTab = (key, phase, extra = {}) => ({ rid: `s__j__${key.replace('/', '__')}`, key, job: 'asian_warm--abc123', set: 'asian_warm', phase, waiting: phase.startsWith('submit: waiting for the submit slot'),
  hold: false, opened: '2026-11-27T21:06:23', elapsed: 120, note: '', ...extra });

test('Hyper3D lane: tabs are running rows, tabs waiting for the submit slot are waiting rows, header count chip', () => {
  const data = { ...idle, hyper3d_lane: { alive: true, requests: 22, tabs: [
    laneTab('orc_female/outfit', 'export: download'), laneTab('orc_male/outfit', 'collect: waiting (material_processing)', { elapsed: 300 }),
    laneTab('elf_male/outfit', 'submit: waiting for the submit slot')] } };
  const { running, waiting } = nowItems(data);
  assert.deepEqual(running.map(i => [i.kind, i.set, i.what, i.detail, i.elapsed]), [
    ['Hyper3D', 'asian_warm', 'orc female/outfit', 'export: download', 120], ['Hyper3D', 'asian_warm', 'orc male/outfit', 'collect: waiting (material_processing)', 300]]);
  assert.deepEqual(waiting.map(i => [i.kind, i.what, i.tone]), [['Hyper3D', 'elf male/outfit', 'warn'], ['Hyper3D', 'lane queue', 'warn']]);
  assert.match(waiting[1].detail, /^19 queued/);
  assert.ok(nowStatus(data).some(l => l.tone === 'info' && l.text === 'Hyper3D lane: 3 tabs, 22 requests'));
});

test('Hyper3D lane that is not alive but has requests is one waiting row; no lane = nothing', () => {
  const down = { ...idle, hyper3d_lane: { alive: false, requests: 5, tabs: [] } };
  const { running, waiting } = nowItems(down);
  assert.equal(running.length, 0);
  assert.deepEqual(waiting.map(i => [i.kind, i.what, i.detail]), [['Hyper3D', 'lane not running', '5 requests queued']]);
  assert.ok(nowStatus(down).some(l => l.tone === 'warn' && /lane is not running: 5 requests queued/.test(l.text)));
  const none = { ...idle, hyper3d_lane: { alive: false, requests: 0, tabs: [] } };
  assert.deepEqual(nowItems(none), { running: [], waiting: [] });
  assert.ok(!nowStatus(none).some(l => /Hyper3D/.test(l.text)));
});

test('view generation paused on a usage limit: amber chip and a waiting row with the pending count', () => {
  const data = { ...idle, views: { running: [], counts: { done: 9, pending: 4 }, jobs_in_processing_views: 21,
    pause: { reason: 'Codex usage limit', until_text: '2026-11-28 01:03', until: 1, task: 'views--s--r--m', limited: 4 } } };
  const { running, waiting } = nowItems(data);
  assert.equal(running.length, 0);
  assert.deepEqual(waiting.map(i => [i.kind, i.what, i.detail, i.tone]), [['Views', 'paused', '4 view tasks pending · 21 jobs in processing_views', 'warn']]);
  const chip = nowStatus(data, new Date(2026, 10, 27, 21, 0)).find(l => /View generation paused/.test(l.text));
  assert.deepEqual(chip, { tone: 'warn', text: 'View generation paused: Codex usage limit until 01:03 tomorrow' });
  assert.equal(nowStatus(data, new Date(2026, 10, 28, 0, 30)).find(l => /View generation/.test(l.text)).text, 'View generation paused: Codex usage limit until 01:03');
  // no pause (or nothing pending): no chip, no row
  assert.deepEqual(nowItems({ ...idle, views: { running: [], counts: { pending: 4 }, pause: null } }), { running: [], waiting: [] });
  assert.ok(!nowStatus({ ...idle, views: { pause: null } }).some(l => /View generation/.test(l.text)));
});

test('untilLabel: today, tomorrow, later', () => {
  const now = new Date(2026, 10, 27, 12, 0);
  assert.equal(untilLabel('2026-11-27 18:30', now), '18:30');
  assert.equal(untilLabel('2026-11-28 01:03', now), '01:03 tomorrow');
  assert.equal(untilLabel('2026-12-02 01:03', now), '01:03 on 2026-12-02');
});
