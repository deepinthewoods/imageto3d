"""Offline tests of the Hyper3D multi-tab lane (lane.py, lane_client.py; LANE.md). The browser is a fake: one window, tabs, a
server whose stages advance on a fake clock. Nothing here opens Firefox or reaches hyper3d.ai.

    PYTHONPATH=<hyper3d venv>/Lib/site-packages python -X utf8 -m pytest tools/hyper3d_pipeline/test_lane.py -q
    (rodin_backend needs no selenium at import, test_rodin_backend's helpers need numpy through convert_job)
"""
import json
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

import lane as ln
import lane_client as lc
import lane_diag
import rodin_backend as rb
from test_rodin_backend import CONFIG, FakeSession, make_glb, make_views

paid_gate = rb.paid_gate
PAID = ('geometry', 'material_generate', 'material_confirm')
NEXT = {'geometry': ('geometry_processing', 'material_ready'), 'material_generate': ('material_processing', 'material_preview'),
        'material_confirm': ('material_processing', 'export_ready')}


def url_of(name):
    return f'{rb.BASE}/{uuid.uuid5(uuid.NAMESPACE_URL, name)}'


class World:
    """The fake Hyper3D account and the fake clock. `models[name]` is the server's state of one module's model; it outlives tabs,
    windows and lanes (a resumed tab finds what the server did meanwhile)."""

    def __init__(self, root):
        self.root, self.now, self.log, self.balance, self.refused = Path(root), 0.0, [], 100.0, False
        self.models, self.hooks, self.browsers, self.balances = {}, {}, [], {}
        self.url_delay, self.dl_delay = 10, 10
        self.delay = {'geometry': 20, 'material_generate': 60, 'material_confirm': 5}
        self.costs = {'geometry': 0.5, 'material_generate': None, 'material_confirm': None}
        self.max_tabs = self.max_downloads = self.downloading = self.max_forms = 0
        self.forms = set()               # the tabs between their workspace page and their model URL
        self.open_error = None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def browser(self):
        self.browsers.append(FakeBrowser(self))
        return self.browsers[-1]

    def did(self, what, name=None):
        return [entry for entry in self.log if entry[0] == what and (name is None or entry[1] == name)]

    def clicks(self, name=None):
        return [entry[0][6:] for entry in self.log if entry[0].startswith('click:') and (name is None or entry[1] == name)]


class FakeBrowser:
    def __init__(self, world):
        self.world, self.tabs, self.front, self.is_open, self.dead = world, [], None, False, False
        self.downloads = world.root / 'window_downloads'

    def open(self):
        if self.world.open_error:
            raise self.world.open_error
        self.is_open = True
        self.downloads.mkdir(exist_ok=True)
        self.world.log.append(('window_open', len(self.world.browsers)))
        return self

    def new_tab(self, out):
        assert self.is_open and not self.dead
        tab = FakeTab(self, out)
        self.tabs.append(tab)
        self.front = tab
        self.world.max_tabs = max(self.world.max_tabs, len(self.tabs))
        self.world.log.append(('tab_open', tab.name))
        return tab

    def alive(self):
        return self.is_open and not self.dead

    def close(self):
        if self.is_open:
            self.world.log.append(('window_close', len(self.tabs)))
        self.is_open = False


class FakeTab:
    """One tab: the session interface lane.py uses (SeleniumRodin's page methods + TabSession's poll methods). Every page
    operation asserts that this tab is the one in front, as a real hover / click needs."""

    last_wallet = None

    def __init__(self, browser, out):
        self.browser, self.world, self.out, self.name, self.closed = browser, browser.world, Path(out), Path(out).name, False

    def _page(self, what=None):
        if self.browser.dead:
            raise RuntimeError('Browsing context has been discarded')
        assert not self.closed, f'{what} on a closed tab'
        assert self.browser.front is self, f'{what} on {self.name}, which is not the tab in front'
        if what:
            self.world.log.append((what, self.name))
            hook = self.world.hooks.get((what, self.name))
            if hook:
                hook()

    def focus(self):
        if self.browser.dead:
            raise RuntimeError('Browsing context has been discarded')
        self.browser.front = self

    def close(self):
        self.closed = True
        if self in self.browser.tabs:
            self.browser.tabs.remove(self)
        self.browser.front = None
        self.world.forms.discard(self.name)
        self.world.log.append(('tab_close', self.name))

    def model(self):
        model = self.world.models[self.name]
        if model.get('ready_at') is not None and self.world.now >= model['ready_at']:
            model['stage'], model['ready_at'] = model['then'], None
        return model

    # submit
    def screenshot(self, label):
        self._page()

    def open_workspace(self):
        self._page('open_workspace')
        self.world.forms.add(self.name)
        self.world.max_forms = max(self.world.max_forms, len(self.world.forms))

    def prepare_multiview(self, paths, config):
        self._page('upload')
        return {'thumbnails': len(paths)}

    def read_balance(self):
        self._page()
        return self.world.balances.get(self.name, self.world.balance)

    def click_free_preview(self):
        self._page('click:free_preview')
        if not self.world.refused:
            self.world.models[self.name] = {'stage': 'geometry_processing', 'then': 'geometry_preview',
                                            'ready_at': self.world.now + self.world.url_delay}

    def current_model_url(self):
        self._page()
        if self.name in self.world.models and self.model()['stage'] != 'geometry_processing':
            self.world.forms.discard(self.name)
            return url_of(self.name)
        return None

    def insufficient_balance(self):
        self._page()
        return self.world.refused

    # collect
    def open_model(self, url):
        assert url == url_of(self.name), (url, self.name)
        self._page('open_model')

    def poll_stage(self):
        self._page()
        return self.model()['stage']

    def select_mesh_mode(self, config):
        self._page()
        return 'popover text'

    def read_cost(self, kind):
        self._page()
        cost = self.world.costs.get(kind)
        return cost, f'{kind} {cost} Credits'

    def symmetric_value(self):
        return 'Symmetric'

    def material_effort(self):
        return {'head': 'Material | Native | High', 'eight_k_on': False}

    def set_delight(self):
        self._page()

    def click(self, kind):
        self._page(f'click:{kind}')
        model = self.model()
        assert model['stage'] == {'geometry': 'geometry_preview', 'material_generate': 'material_ready',
                                  'material_confirm': 'material_preview'}[kind], (kind, model)
        model['stage'], model['then'] = NEXT[kind]
        model['ready_at'] = self.world.now + self.world.delay[kind]

    def export_begin(self, config):
        self._page('download_click')
        self.world.downloading += 1
        self.world.max_downloads = max(self.world.max_downloads, self.world.downloading)
        return {'panel_text': 'panel .glb 2K', 'ready_at': self.world.now + self.world.dl_delay}

    def export_poll(self, state):
        self._page()
        if self.world.now < state['ready_at']:
            return None
        target = self.browser.downloads / 'base_basic_pbr.glb'
        assert not target.exists(), 'two downloads in the window folder at once'
        make_glb(target)
        self.world.downloading -= 1
        return target


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.batch = self.root / '.codex_jobs' / '_batch'
        self.batch.mkdir(parents=True)
        self.views = make_views(self.root / 'views')
        self.world = World(self.root)
        patch = mock.patch.dict(os.environ, paid_gate.env_for(self.root))     # the lane's gate = this temp root's files
        patch.start()
        self.addCleanup(patch.stop)

    def out(self, name):
        return self.root / 'models' / 'set_a' / 'abc' / 'human_male' / name

    def queue(self, *names, **options):
        for name in names:
            lc.enqueue(self.root, self.out(name), self.views, key=f'human_male/{name}', job='set_a--abc',
                       **{'allow_paid': True, 'accept_preview': True, **options})

    def lane(self, slots=1, **kw):
        lane = ln.Lane(self.root, config=CONFIG, browser_factory=self.world.browser, clock=self.world.clock, sleep=self.world.sleep,
                       slots=slots, **kw)
        lane.emit = lambda text: self.world.log.append(('emit', text))
        self.addCleanup(self.kill, lane)        # a failing test must not leave record locks behind (the temp folder is removed)
        return lane

    def drive(self, lane, until=None, ticks=4000, step=1.0):
        """tick() on the fake clock until `until()` is true or the lane wants to leave; returns tick()'s last answer."""
        for _ in range(ticks):
            alive = lane.tick()
            if not alive or (until and until()):
                return alive
            self.world.now += step
        self.fail('the lane neither finished nor reached the condition')

    def kill(self, lane):
        """The lane process dies: nothing is written, the kernel frees its locks, the window is gone."""
        for tab in list(lane.tabs):
            if tab.flow is not None:
                tab.flow.close()
            tab.stack.close()
        lane.tabs.clear()
        for browser in self.world.browsers:
            browser.dead, browser.is_open = True, False

    def record(self, name):
        return json.loads((self.out(name) / rb.RECORD).read_text())

    def events(self, name):
        return [json.loads(line)['event'] for line in (self.out(name) / 'events.jsonl').read_text().splitlines()]

    def result(self, name):
        return lc.result(self.out(name)) or {}

    def hold(self, on=True):
        path = self.batch / 'CONVERT_HOLD'
        if on:
            path.write_text(json.dumps({'reason': 'test hold'}))
        else:
            path.unlink()

    def assert_exported(self, *names):
        for name in names:
            data = self.record(name)
            self.assertEqual((data['status'], self.result(name).get('state')), ('exported', 'exported'), name)
            self.assertTrue(Path(data['exports']['GLB']['path']).is_file())
            self.assertEqual(self.world.clicks(name), ['free_preview', *PAID], name)       # every click exactly once
            self.assertFalse(lc.waiting(self.root, self.out(name)))


class SerialEquivalenceTests(Base):
    def test_one_tab_records_the_same_event_sequence_as_the_serial_path(self):
        self.queue('outfit')
        self.assertEqual(self.lane(slots=1).run(), 0)
        self.assert_exported('outfit')
        serial = self.root / 'serial'
        rb.submit(self.views, serial, config=CONFIG, session_factory=lambda: FakeSession(serial))
        rb.collect(serial, config=CONFIG, allow_paid=True, accept_preview=True, session_factory=lambda: FakeSession(
            serial, stages=['geometry_preview', 'material_ready', 'material_preview', 'export_ready'], costs=self.world.costs))
        expected = [json.loads(line)['event'] for line in (serial / 'events.jsonl').read_text().splitlines()]
        self.assertEqual(self.events('outfit'), expected)
        lane_record, serial_record = self.record('outfit'), json.loads((serial / rb.RECORD).read_text())
        self.assertEqual(sorted(lane_record), sorted(serial_record))                       # the same record fields
        self.assertEqual((lane_record['credits_committed'], list(lane_record['actions'])),
                         (serial_record['credits_committed'], list(serial_record['actions'])))
        for kind in PAID:                                                                  # each paid action: receipt, then confirmed
            self.assertTrue(lane_record['actions'][kind]['intent_at'] and lane_record['actions'][kind]['confirmed_at'])

    def test_every_receipt_is_on_disk_before_its_click(self):
        self.queue('outfit')
        seen = []

        def check(kind):
            data = self.record('outfit')
            seen.append((kind, data['pending_action'], kind in data['actions']))
        for kind in ('free_preview', *PAID):
            self.world.hooks[(f'click:{kind}', 'outfit')] = lambda kind=kind: check(kind)
        self.lane().run()
        self.assertEqual(seen, [(kind, kind, True) for kind in ('free_preview', *PAID)])

    def test_setting_one_is_one_module_at_a_time(self):
        self.queue('a', 'b', 'c')
        self.lane(slots=1).run()
        self.assert_exported('a', 'b', 'c')
        self.assertEqual(self.world.max_tabs, 1)
        opens, closes = [e[1] for e in self.world.did('tab_open')], [e[1] for e in self.world.did('tab_close')]
        self.assertEqual((opens, closes), (['a', 'b', 'c'], ['a', 'b', 'c']))               # queue order, one after the other


class SchedulingTests(Base):
    def test_n_tabs_in_flight_one_window_and_tabs_close_when_done(self):
        names = ['m1', 'm2', 'm3', 'm4', 'm5']
        self.queue(*names)
        self.lane(slots=3).run()
        self.assert_exported(*names)
        self.assertEqual(self.world.max_tabs, 3)                         # never more than N, and N were reached
        self.assertEqual(self.world.max_downloads, 1)                    # one download at a time in the window's folder
        self.assertEqual(len(self.world.did('window_open')), 1)          # ONE window for all five
        log = self.world.log
        first_close = log.index(('tab_close', next(e[1] for e in log if e[0] == 'tab_close')))
        window_close = log.index(next(e for e in log if e[0] == 'window_close'))
        self.assertGreater(window_close, max(log.index(('tab_close', n)) for n in names))    # the window outlives every tab
        self.assertTrue(any(e[0] == 'tab_open' for e in log[first_close:]))                  # a freed slot is used again
        self.assertEqual(next(e for e in log if e[0] == 'window_close')[1], 0)               # closed with no tab left
        for name in names:                                               # each tab: opened once, closed once, after its export
            self.assertEqual((len(self.world.did('tab_open', name)), len(self.world.did('tab_close', name))), (1, 1))

    def test_modules_are_collected_as_they_finish_not_in_submit_order(self):
        self.queue('slow', 'fast')                                             # 'slow' is queued, opened and submitted first
        real_click = FakeTab.click

        def click(tab, kind):
            real_click(tab, kind)
            if tab.name == 'slow' and kind == 'material_generate':
                self.world.models['slow']['ready_at'] = self.world.now + 600      # this model's material takes ten minutes
        with mock.patch.object(FakeTab, 'click', click):
            self.lane(slots=2).run()
        self.assert_exported('slow', 'fast')
        self.assertEqual([e[1] for e in self.world.did('tab_open')], ['slow', 'fast'])
        self.assertEqual([e[1] for e in self.world.did('tab_close')], ['fast', 'slow'])

    def test_the_download_is_placed_in_the_modules_own_folder(self):
        self.queue('a', 'b')
        self.lane(slots=2).run()
        for name in ('a', 'b'):
            data = self.record(name)
            glb = Path(data['exports']['GLB']['path'])
            self.assertEqual(glb.parent, self.out(name))
            self.assertTrue((self.out(name) / 'downloads' / 'base_basic_pbr.glb').is_file())
        self.assertEqual(list((self.root / 'window_downloads').iterdir()), [])              # nothing stays in the window's folder

    def test_a_tab_holds_only_its_own_record_lock_and_only_while_it_is_open(self):
        self.queue('a', 'b')
        lane = self.lane(slots=1)
        self.drive(lane, until=lambda: self.world.did('click:free_preview', 'a'))
        probe = {}

        def try_lock(name):
            try:
                with rb.output_lock(self.out(name)):
                    probe[name] = 'free'
            except rb.Stop as exc:
                probe[name] = str(exc)
        for name in ('a', 'b'):
            self.out(name).mkdir(parents=True, exist_ok=True)
            thread = threading.Thread(target=try_lock, args=(name,))
            thread.start()
            thread.join()
        self.assertIn(rb.OUTPUT_BUSY, probe['a'])        # a's tab is open: its record is locked
        self.assertEqual(probe['b'], 'free')             # b is only queued: not locked
        self.drive(lane, until=lambda: self.world.did('tab_close', 'a'))
        thread = threading.Thread(target=try_lock, args=('a',))
        thread.start()
        thread.join()
        self.assertEqual(probe['a'], 'free')             # released with the tab
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a', 'b')

    def test_a_module_in_a_tab_holds_convert_jobs_module_lock(self):
        """So convert_job.claim_module, convert_queue.free_modules and the preview app's set actions see it as being converted."""
        self.queue('a', 'b')
        lane = self.lane(slots=1)
        self.assertEqual(lc.module_lock_path(self.out('a')), self.root / 'models' / 'set_a' / 'abc' / '.module_locks' / 'human_male__a.lock')
        self.drive(lane, until=lambda: self.world.did('click:free_preview', 'a'))
        self.assertEqual((lc.module_lock_holder(self.out('a')), lc.module_lock_holder(self.out('b'))), (os.getpid(), None))
        self.drive(lane, until=lambda: self.world.did('tab_close', 'a'))
        self.assertIsNone(lc.module_lock_holder(self.out('a')))               # released with the tab
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a', 'b')
        self.assertEqual(list(lc.module_lock_path(self.out('a')).parent.glob('*.lock')), [])

    def test_a_module_a_convert_job_works_on_stays_queued(self):
        self.queue('a')
        lock = lc.module_lock_path(self.out('a'))
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getppid()))                                    # a live other process holds the module
        lane = self.lane()
        self.drive(lane, until=lambda: any('BUSY' in e[1] for e in self.world.did('emit')))
        self.assertEqual((lane.tabs, self.world.clicks()), ([], []))
        self.assertTrue(lc.waiting(self.root, self.out('a')))
        lock.write_text('999999999')                                          # its holder died: the lock is taken over
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a')

    def test_a_request_whose_job_folder_is_gone_is_dropped_and_nothing_is_created(self):
        """The set was trashed / unapproved while its module was only queued: no tab, no click, no folder."""
        gone = self.root / 'processing' / 'trashed--job' / 'human_male' / 'a'
        lc.enqueue(self.root, self.out('a'), gone, key='human_male/a', job='trashed--job', allow_paid=True, accept_preview=True)
        self.queue('b')
        self.lane(slots=2).run()
        self.assert_exported('b')
        self.assertEqual(self.world.did('tab_open', 'a'), [])
        self.assertFalse(self.out('a').exists())
        self.assertFalse(lc.waiting(self.root, self.out('a')))
        self.assertTrue(any(e[1].startswith('DROPPED set_a__abc__human_male__a') for e in self.world.did('emit')))

    def test_a_module_locked_elsewhere_stays_queued_and_is_tried_again(self):
        self.queue('a')
        self.out('a').mkdir(parents=True, exist_ok=True)
        release, held = threading.Event(), threading.Event()

        def holder():
            with rb.output_lock(self.out('a')):
                held.set()
                release.wait(30)
        thread = threading.Thread(target=holder)
        thread.start()
        held.wait(10)
        lane = self.lane()
        try:
            self.drive(lane, until=lambda: any('BUSY' in e[1] for e in self.world.did('emit')))
            self.assertEqual((lane.tabs, self.world.clicks()), ([], []))
            self.assertTrue(lc.waiting(self.root, self.out('a')))
        finally:
            release.set()
            thread.join()
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a')

    def test_a_failed_tab_fails_only_its_own_module(self):
        self.queue('good', 'bad')
        real = FakeTab.read_cost
        with mock.patch.object(FakeTab, 'read_cost', lambda tab, kind: (2, 'geometry 2 Credits') if tab.name == 'bad' and kind == 'geometry'
                               else real(tab, kind)):
            self.lane(slots=2).run()
        self.assert_exported('good')
        self.assertEqual(self.result('bad')['state'], 'failed')
        self.assertIn('displayed cost 2', self.result('bad')['error'])          # the Smart Low-poly price: never clicked
        self.assertEqual(self.world.clicks('bad'), ['free_preview'])
        self.assertEqual(list(self.record('bad')['actions']), ['free_preview'])
        self.assertFalse(lc.waiting(self.root, self.out('bad')))                # the request is gone: convert_job reports it

    def test_only_one_tab_at_a_time_is_between_its_upload_and_its_model_url(self):
        """The submit slot: while one tab has a filled upload form or waits for its model, no other tab is on the workspace page."""
        names = ['m1', 'm2', 'm3', 'm4']
        self.queue(*names)
        self.world.url_delay = 30
        self.lane(slots=4).run()
        self.assert_exported(*names)
        self.assertEqual(self.world.max_forms, 1)
        self.assertGreater(self.world.max_tabs, 1)                    # the collect stages of several modules did overlap

    def test_the_submit_slots_are_a_config_value(self):
        names = ['m1', 'm2', 'm3', 'm4']
        self.queue(*names)
        self.world.url_delay = 30
        lane = self.lane(slots=4)
        lane.config = {**CONFIG, 'lane_submit_slots': 3}
        lane.run()
        self.assert_exported(*names)
        self.assertEqual(self.world.max_forms, 3)

    def test_two_modules_are_never_bound_to_one_model(self):
        """A tab that shows a model this lane already bound to another module stops for review; it binds and clicks nothing."""
        self.queue('a', 'b')
        real = FakeTab.current_model_url
        with mock.patch.object(FakeTab, 'current_model_url', lambda tab: url_of('a') if real(tab) else None):
            self.lane(slots=2).run()
        self.assert_exported('a')
        self.assertEqual(self.result('b')['state'], 'failed')
        self.assertIn('already bound to set_a__abc__human_male__a', self.result('b')['error'])
        data = self.record('b')
        self.assertEqual((data['status'], data['model_url'], data['pending_action']), ('submission_needs_review', None, 'free_preview'))
        self.assertEqual(self.world.clicks('b'), ['free_preview'])    # nothing paid

    def test_only_one_lane_runs(self):
        self.queue('a')
        with lc.try_lane_lock(self.root, owner=True) as held:
            self.assertTrue(held)
            self.assertEqual(self.lane().run(), 0)                               # leaves at once
        self.assertEqual((self.world.log, lc.waiting(self.root, self.out('a'))), ([], True))


class GateTests(Base):
    def test_convert_hold_blocks_new_submits_and_the_lane_leaves(self):
        self.queue('a', 'b')
        self.hold()
        lane = self.lane(slots=2)
        lane.run()
        self.assertEqual(self.world.clicks(), [])                    # nothing was submitted
        self.assertEqual(self.world.did('window_open'), [])          # no window either
        self.assertIn('gate stayed closed', lane.reason)
        self.assertEqual(len(lc.pending(self.root)), 2)              # both requests wait for the next lane
        self.hold(False)
        self.lane(slots=2).run()
        self.assert_exported('a', 'b')

    def test_a_hold_during_the_run_stops_new_tabs_and_paid_clicks_until_it_is_lifted(self):
        self.queue('a', 'b', 'c')
        lane = self.lane(slots=2)
        self.drive(lane, until=lambda: self.world.did('click:geometry', 'a'))
        self.hold()
        before = len(self.world.clicks())
        for _ in range(40):                                          # 40 s: less than PARK_AFTER_S
            lane.tick()
            self.world.now += 1
        self.assertEqual(len(self.world.clicks()), before)           # no click of any kind while the hold is there
        self.assertEqual(self.world.did('tab_open', 'c'), [])        # and no new tab
        self.assertEqual(len(lane.tabs), 2)
        self.hold(False)
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a', 'b', 'c')

    def test_a_long_hold_parks_the_tabs_and_a_new_lane_resumes_them_with_collect(self):
        self.queue('a', 'b')
        lane = self.lane(slots=2)
        self.drive(lane, until=lambda: self.world.did('click:material_generate', 'a'))
        self.hold()
        self.assertFalse(self.drive(lane))                            # it leaves by itself
        lane.shutdown()
        self.assertIn('gate stayed closed', lane.reason)
        self.assertEqual(len(lc.pending(self.root)), 2)
        self.assertEqual(self.world.browsers[-1].is_open, False)      # no window while conversions are held
        self.hold(False)
        self.world.now += 3600
        self.lane(slots=2).run()
        self.assert_exported('a', 'b')                                # every click still exactly once
        self.assertEqual(len(self.world.did('upload', 'a')), 1)       # resumed by collect: nothing was uploaded again

    def test_a_tab_waiting_for_its_model_url_is_never_parked(self):
        self.queue('a')
        self.world.url_delay = 200
        lane = self.lane()
        self.drive(lane, until=lambda: self.world.did('click:free_preview', 'a'))
        self.hold()
        self.assertFalse(self.drive(lane))
        lane.shutdown()
        data = self.record('a')
        self.assertEqual((data['status'], data['model_url'], data['pending_action']), ('submitted', url_of('a'), None))
        self.assertGreater(self.world.now, ln.PARK_AFTER_S)           # it outlasted the parking time to bind its model
        self.assertEqual(self.world.clicks('a'), ['free_preview'])    # and clicked nothing paid under the hold
        self.hold(False)
        self.lane().run()
        self.assert_exported('a')

    def test_a_gate_that_closes_before_the_free_click_sets_the_record_aside_unclicked(self):
        """The gate closes after the scheduler opened the tab and before the tab's Free Preview click (during the upload)."""
        self.queue('a')
        closed = {'on': True}
        lane = self.lane(gate=lambda: 'test hold' if closed['on'] and self.world.did('upload', 'a') else None)
        self.drive(lane, until=lambda: self.world.did('tab_close', 'a'))
        self.assertEqual(self.world.clicks(), [])                     # nothing was clicked
        self.assertFalse((self.out('a') / rb.RECORD).exists())
        aside = json.loads(next(self.out('a').glob('studio_submission.not_submitted_*.json')).read_text())
        self.assertEqual((aside['status'], aside['actions']), ('not_submitted', {}))
        self.assertIn('gate closed before the Free Preview click', aside['why'])
        self.assertTrue(lc.waiting(self.root, self.out('a')))         # still queued, not failed
        self.assertIsNone(lc.result(self.out('a')))
        closed['on'] = False
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a')

    def test_the_click_time_gate_still_decides_when_the_scheduler_thought_it_was_open(self):
        """The hold is written between the scheduler's look and the click: _step / _click stop there (no click, no intent left)."""
        self.queue('a')
        lane = self.lane(gate=lambda: None)                           # the scheduler never sees the hold: only the click-time check does
        self.world.hooks[('open_model', 'a')] = self.hold             # written while the tab is on its way to the geometry confirm
        self.drive(lane, until=lambda: self.world.did('open_model', 'a'))
        for _ in range(60):
            lane.tick()
            self.world.now += 1
        data = self.record('a')
        self.assertEqual((self.world.clicks('a'), data['pending_action'], list(data['actions'])), (['free_preview'], None, ['free_preview']))
        self.assertEqual(len(lane.tabs), 1)                           # the tab waits; nothing failed
        self.hold(False)
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a')

    def test_an_unreadable_wallet_never_clicks_and_fails_the_module(self):
        self.queue('a')
        self.world.balance = None
        self.lane().run()
        self.assertEqual(self.world.clicks(), [])
        self.assertEqual(self.result('a')['state'], 'failed')
        self.assertIn('wallet still showed None', self.result('a')['error'])
        self.assertFalse((self.out('a') / rb.RECORD).exists())        # set aside: a retry submits again


class CrashTests(Base):
    def test_a_crash_between_the_receipt_and_the_paid_click_never_clicks_again(self):
        self.queue('a')

        def die():
            raise KeyboardInterrupt
        self.world.hooks[('click:geometry', 'a')] = die
        lane = self.lane()
        with self.assertRaises(KeyboardInterrupt):
            self.drive(lane)
        self.assertEqual(self.record('a')['pending_action'], 'geometry')          # the receipt is on disk
        self.kill(lane)
        del self.world.hooks[('click:geometry', 'a')]
        self.world.log.clear()
        self.lane().run()
        self.assertEqual(self.world.clicks('a'), [])                               # resumed with collect only: no click at all
        self.assertEqual(self.world.did('upload', 'a'), [])
        self.assertEqual(self.result('a')['state'], 'failed')
        self.assertIn('geometry intent is unresolved', self.result('a')['error'])  # same stage = needs review, as the serial path
        self.assertEqual(self.record('a')['pending_action'], 'geometry')

    def test_a_crash_after_a_paid_click_resumes_with_collect_and_confirms_it(self):
        self.queue('a')
        lane = self.lane()
        self.drive(lane, until=lambda: self.world.did('click:geometry', 'a'))
        self.assertEqual(self.record('a')['pending_action'], 'geometry')           # clicked, not confirmed yet
        self.kill(lane)
        self.world.now += 500                                                      # the server went on meanwhile
        self.lane().run()
        self.assert_exported('a')                                                  # geometry clicked once, in the first lane
        self.assertEqual(len(self.world.did('upload', 'a')), 1)
        self.assertEqual(self.record('a')['actions']['geometry']['confirmed_by'], 'stage_advanced')

    def test_a_crash_after_the_free_click_before_the_url_is_never_submitted_again(self):
        self.queue('a')
        lane = self.lane()
        self.drive(lane, until=lambda: self.world.did('click:free_preview', 'a'))
        self.kill(lane)
        self.world.log.clear()
        self.lane().run()
        self.assertEqual((self.world.clicks('a'), self.world.did('upload', 'a')), ([], []))
        self.assertEqual(self.result('a')['state'], 'failed')
        self.assertIn("'submission_attempted'", self.result('a')['error'])         # needs bind, exactly as the serial path
        self.assertEqual(self.record('a')['pending_action'], 'free_preview')

    def test_a_crash_with_several_tabs_resumes_each_tab_from_its_own_record(self):
        """Three modules at three different points: after a paid click, before the free click, and queued behind them."""
        self.queue('ahead', 'early', 'queued')
        self.world.balances['early'] = 0.0                                          # its wallet is still loading: it waits, unclicked
        lane = self.lane(slots=2)
        self.drive(lane, until=lambda: self.world.did('click:material_generate', 'ahead'))
        self.kill(lane)
        states = {name: (self.record(name)['status'], self.record(name)['pending_action']) for name in ('ahead', 'early')}
        self.assertEqual(states, {'ahead': ('submitted', 'material_generate'), 'early': ('ready_to_submit', None)})
        self.assertEqual(self.world.clicks('early'), [])
        self.world.balances.clear()
        self.world.now += 1000
        lane = self.lane(slots=2)
        lane.run()
        self.assert_exported('ahead', 'early', 'queued')                           # every click of every module exactly once
        self.assertEqual(len(self.world.did('upload', 'ahead')), 1)
        self.assertEqual(self.world.max_tabs, 2)

    def test_a_tab_that_died_before_its_free_click_is_submitted_fresh(self):
        self.queue('a')
        self.world.balance = 0.0
        lane = self.lane()
        self.drive(lane, until=lambda: self.world.did('upload', 'a'))
        self.assertEqual((self.record('a')['status'], self.world.clicks()), ('ready_to_submit', []))   # uploaded, nothing clicked
        self.kill(lane)
        self.world.balance = 100.0
        self.lane().run()
        self.assert_exported('a')
        self.assertEqual(len(list(self.out('a').glob('studio_submission.not_submitted_*.json'))), 1)   # the stranded record, archived

    def test_a_dead_window_sends_its_tabs_back_to_the_queue_and_a_new_window_finishes_them(self):
        self.queue('a', 'b')
        lane = self.lane(slots=2)
        self.drive(lane, until=lambda: self.world.did('click:geometry', 'b'))
        self.world.browsers[-1].dead = True
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a', 'b')
        self.assertEqual(len(self.world.did('window_open')), 2)
        self.assertTrue(any('WINDOW lost' in e[1] for e in self.world.did('emit')))

    def test_a_window_that_keeps_dying_fails_the_request_after_three_times(self):
        self.queue('a')
        self.world.delay['material_generate'] = 10 ** 6               # the model sits in its material generation
        lane = self.lane()
        for _ in range(ln.MAX_INTERRUPTS):
            self.drive(lane, until=lambda: lane.tabs and lane.tabs[0].session is not None
                       and lane.tabs[0].phase == 'collect: waiting (material_processing)')
            self.world.browsers[-1].dead = True
            self.drive(lane, until=lambda: not lane.tabs)
        self.assertEqual(self.result('a')['state'], 'failed')
        self.assertIn('window died 3 times', self.result('a')['error'])
        self.assertEqual(self.world.clicks('a'), ['free_preview', 'geometry', 'material_generate'])   # each once, over three windows
        self.assertEqual(len(self.world.did('window_open')), 3)

    def test_a_window_closed_by_hand_between_two_tabs_fails_nothing(self):
        self.queue('a', 'b')
        lane = self.lane(slots=1)
        self.drive(lane, until=lambda: self.world.did('tab_close', 'a'))
        self.world.browsers[-1].dead = True                      # somebody closed the Firefox window
        while lane.tick():
            self.world.now += 1
        lane.shutdown()
        self.assert_exported('a', 'b')                           # b was not opened in the dead window: no failure, no set-aside
        self.assertEqual(len(self.world.did('window_open')), 2)
        self.assertEqual(list(self.out('b').glob('studio_submission.not_submitted_*.json')), [])

    def test_a_window_that_cannot_be_opened_leaves_the_requests_queued(self):
        self.queue('a')
        self.world.open_error = rb.Stop(rb.LOCK_BUSY)
        lane = self.lane()
        lane.run()
        self.assertIn('could not be opened', lane.reason)
        self.assertEqual((self.world.clicks(), len(lc.pending(self.root))), ([], 1))


class StopTests(Base):
    def test_a_stop_request_drains_the_open_tabs_and_starts_no_new_one(self):
        self.queue('a', 'b', 'c')
        lane = self.lane(slots=2)
        self.drive(lane, until=lambda: self.world.did('click:geometry', 'b'))
        lc.write_json(lc.stop_path(self.root), {'pid': os.getpid(), 'why': 'test'})
        self.assertFalse(self.drive(lane))
        lane.shutdown()
        self.assert_exported('a', 'b')
        self.assertEqual(self.world.did('tab_open', 'c'), [])
        self.assertTrue(lc.waiting(self.root, self.out('c')))
        self.assertFalse(lc.stop_path(self.root).exists())               # its own stop file is removed when it leaves

    def test_a_stop_file_for_another_process_is_ignored(self):
        self.queue('a')
        lc.write_json(lc.stop_path(self.root), {'pid': os.getpid() + 1, 'why': 'an earlier lane'})
        self.lane().run()
        self.assert_exported('a')


class ClientTests(Base):
    def test_the_setting(self):
        settings = self.root / '.codex_jobs' / '_app' / 'settings.json'
        settings.parent.mkdir(parents=True)
        self.assertEqual(lc.parallel(self.root), 1)                       # no file: the serial path
        for value, expected in ((4, 4), (10, 10), (1, 1), (0, 1), (11, 1), ('4', 1), (True, 1), (2.5, 1), (None, 1)):
            settings.write_text(json.dumps({'hyper3d_parallel': value}))
            self.assertEqual(lc.parallel(self.root), expected, value)
        settings.write_text('{not json')
        self.assertEqual(lc.parallel(self.root), 1)
        self.assertEqual((lc.backlog_cap(1), lc.backlog_cap(4)), (2, 8))

    def test_requests_results_and_cancel(self):
        out = self.out('a')
        self.assertEqual(lc.enqueue(self.root, out, self.views, key='k')[1], True)
        self.assertEqual(lc.enqueue(self.root, out, self.views, key='k')[1], False)       # idempotent
        self.assertEqual(lc.rid_for(out), 'set_a__abc__human_male__a')
        self.assertTrue(lc.waiting(self.root, out))
        self.assertFalse(lc.holds(self.root, out))                        # setting 1 and no lane: nobody serves it
        with lc.try_lane_lock(self.root, owner=True):
            self.assertTrue(lc.lane_alive(self.root) and lc.holds(self.root, out))
            self.assertFalse(lc.cancel(self.root, out))                   # never under a live lane
            self.assertEqual(lc.request_stop(self.root, 'x'), os.getpid())
        self.assertFalse(lc.lane_alive(self.root))
        lc.clear_stale_stop(self.root)
        self.assertFalse(lc.stop_path(self.root).exists())
        self.assertTrue(lc.cancel(self.root, out))
        self.assertFalse(lc.waiting(self.root, out))
        out.mkdir(parents=True)
        lc.write_result(out, 'failed', 'why')
        self.assertEqual(lc.result(out)['error'], 'why')
        lc.enqueue(self.root, out, self.views)                            # a new request forgets the old result
        self.assertIsNone(lc.result(out))


class DiagTests(Base):
    """The lane's side of the exit diagnostics (lane_diag.py; its own tests are test_lane_diag.py)."""

    def diag(self):
        diag = lane_diag.Diag(lc.lane_dir(self.root))           # not installed: no hooks, no witness in the test process
        self.addCleanup(lambda: diag._crumb_fd is not None and os.close(diag._crumb_fd))
        return diag

    def exit_log(self):
        path = lc.lane_dir(self.root) / lane_diag.EXIT_LOG
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def test_a_run_with_diagnostics_exports_the_same_and_leaves_crumbs_counts_and_a_heart_line(self):
        self.queue('a', 'b')
        diag = self.diag()
        lane = self.lane(slots=2, diag=diag)
        seen = []
        crumb = diag.crumb
        diag.crumb = lambda text: (seen.append(text), crumb(text))[1]
        self.assertEqual(lane.run(), 0)
        self.assert_exported('a')
        self.assert_exported('b')
        self.assertTrue(any(text.startswith('step of set_a__abc__human_male__a [submit: waiting for the model URL] hold')
                            for text in seen), seen[:40])
        self.assertIn('opening the Hyper3D window', seen)
        self.assertIn('opening a tab for set_a__abc__human_male__b', seen)
        self.assertEqual(seen[-1], 'left: nothing queued')
        self.assertIn('left: nothing queued', (lc.lane_dir(self.root) / lane_diag.CRUMB).read_text(encoding='utf-8'))
        status = lc.status(self.root)
        self.assertEqual(status['state'], 'stopped')
        self.assertIn('threads', status['proc'])
        self.assertEqual((status['proc']['browser'], status['proc']['witness']), ({}, None))     # the fake window has no pids
        self.assertIn(' HEART up ', self.exit_log())

    def test_without_diagnostics_the_status_is_what_it_was(self):
        self.queue('a')
        self.lane().run()
        self.assertNotIn('proc', lc.status(self.root))
        self.assertEqual(self.exit_log(), '')

    def test_the_window_pids_are_in_the_status(self):
        lane = self.lane(diag=self.diag())
        lane.browser = mock.Mock()
        lane.browser.driver.service.process.pid = 4321
        lane.browser.driver.capabilities = {'moz:processID': 8765}
        self.assertEqual(lane.browser_pids(), {'geckodriver': 4321, 'firefox': 8765})
        lane.write_status()
        self.assertEqual(lc.status(self.root)['proc']['browser'], {'geckodriver': 4321, 'firefox': 8765})
        lane.browser = None
        self.assertEqual(lane.browser_pids(), {})

    def test_a_broken_stdout_neither_stops_the_lane_nor_hides_its_events(self):
        class Broken:
            def write(self, text):
                raise OSError(28, 'No space left on device')

            def flush(self):
                raise OSError(28, 'No space left on device')
        self.queue('a')
        lane = ln.Lane(self.root, config=CONFIG, browser_factory=self.world.browser, clock=self.world.clock, sleep=self.world.sleep,
                       slots=1, diag=self.diag())                      # the real emit
        self.addCleanup(self.kill, lane)
        with mock.patch('sys.stdout', Broken()):
            self.assertEqual(lane.run(), 0)
        self.assert_exported('a')
        events = (lc.lane_dir(self.root) / 'events.log').read_text(encoding='utf-8')
        self.assertIn('LANE leaving: nothing queued', events)
        self.assertEqual(self.exit_log().count('STDOUT lost (OSError'), 1)   # said once, not per line

    def test_an_exception_that_ends_the_loop_is_in_the_exit_log_with_its_traceback(self):
        self.queue('a')
        lane = self.lane(diag=self.diag())
        with mock.patch.object(lane, 'step_tabs', side_effect=RuntimeError('the scheduler broke')):
            with self.assertRaises(RuntimeError):
                lane.run()
        log = self.exit_log()
        self.assertIn('EXCEPTION in the lane loop (RuntimeError)', log)
        self.assertIn('RuntimeError: the scheduler broke', log)
        self.assertIn('in tick', log)                                  # the traceback
        self.assertEqual(lane.tabs, [])                                # shutdown still ran: the tab was released
        self.assertTrue(lc.waiting(self.root, self.out('a')))          # and its request stays queued

    def test_an_interrupt_is_logged_too(self):
        self.queue('a')
        lane = self.lane(diag=self.diag())
        with mock.patch.object(lane, 'step_tabs', side_effect=SystemExit(149)):
            with self.assertRaises(SystemExit):
                lane.run()
        self.assertIn('EXCEPTION in the lane loop (SystemExit)', self.exit_log())


class FakeDriver:
    """The part of a selenium driver the window / tab classes use: handles, switch_to, close, quit."""

    def __init__(self):
        self.handles, self.current, self.calls, self.quit_called, self.urls = ['home'], 'home', [], False, {}
        self.switch_to = self

    def window(self, handle):
        assert handle in self.handles, handle
        self.current = handle
        self.calls.append(('switch', handle))

    def new_window(self, kind):
        assert kind == 'tab'                       # a tab of the SAME window, never a second window
        self.handles.append(f'tab{len(self.calls)}')
        self.current = self.handles[-1]
        self.calls.append(('new_tab', self.current))

    @property
    def current_window_handle(self):
        return self.current

    @property
    def window_handles(self):
        if self.quit_called:
            raise RuntimeError('no such window')
        return list(self.handles)

    @property
    def current_url(self):
        return self.urls.get(self.current, 'about:blank')

    def close(self):
        self.calls.append(('close', self.current))
        self.handles.remove(self.current)

    def quit(self):
        self.quit_called = True


class BrowserTests(Base):
    """LaneBrowser / TabSession on a fake driver: one window, tabs opened and closed in it, the home tab kept."""

    def browser(self):
        folder = lc.lane_dir(self.root)
        (folder / 'downloads').mkdir(parents=True)
        (folder / 'downloads' / 'left_by_a_dead_window.glb.part').write_bytes(b'x')
        browser = ln.LaneBrowser(CONFIG, folder)
        lock = mock.Mock()

        def start():
            browser.driver, browser.wf, browser.lock = FakeDriver(), mock.Mock(), lock
        with mock.patch.object(browser, '_start', start):
            browser.open()
        return browser, lock

    def test_tabs_open_and_close_in_one_window_and_the_home_tab_keeps_it_open(self):
        browser, lock = self.browser()
        driver = browser.driver
        self.assertEqual((browser.home, list((browser.downloads).iterdir())), ('home', []))     # stale downloads are cleared
        with mock.patch.object(ln.time, 'sleep'):
            one, two = browser.new_tab(self.out('a')), browser.new_tab(self.out('b'))
            self.assertEqual((len(driver.handles), browser.front), (3, two.handle))
            self.assertNotEqual(one.handle, two.handle)
            one.focus()
            self.assertEqual((driver.current, browser.front), (one.handle, one.handle))
            calls = len(driver.calls)
            one.focus()                                                    # already in front: no switch
            self.assertEqual(len(driver.calls), calls)
            # a tab is the serial session on the shared driver: its own folder for screenshots, the window's for downloads
            self.assertEqual((one.driver, one.out, one.downloads), (driver, self.out('a'), browser.downloads))
            driver.urls[one.handle] = url_of('a')
            self.assertEqual(one.current_model_url(), url_of('a'))
            # a tab never reads another tab's page: not in front = fail closed (the model URL is the model's only identity)
            for read in (two.current_model_url, two.poll_stage, two.click_free_preview, lambda: two.click('geometry'),
                         lambda: two.read_cost('geometry'), lambda: two.export_begin(CONFIG)):
                with self.assertRaisesRegex(rb.Stop, "not on this module's tab"):
                    read()
            two.focus()
            self.assertIsNone(two.current_model_url())
            two.close()
            self.assertEqual((driver.handles, driver.current, browser.front), (['home', one.handle], 'home', 'home'))
            one.close()
        self.assertEqual(driver.handles, ['home'])                         # every work tab closed: the window is still there
        self.assertTrue(browser.alive())
        self.assertFalse(driver.quit_called)
        lock.release.assert_not_called()                                   # and the browser lock is still held
        browser.close()
        self.assertTrue(driver.quit_called)
        lock.release.assert_called_once()
        self.assertFalse(browser.alive())

    def test_a_tab_is_not_a_session_of_its_own(self):
        browser, _ = self.browser()
        tab = browser.new_tab(self.out('a'))
        with self.assertRaises(RuntimeError):
            tab.__enter__()                                                # it never starts a second Firefox on the profile
        browser.close()

    def test_a_download_is_moved_from_the_window_folder_to_the_module(self):
        lane = self.lane()
        window = self.root / 'window_downloads'
        window.mkdir()
        make_glb(window / 'base_basic_pbr.glb')
        self.out('a').mkdir(parents=True)
        (self.out('a') / 'downloads').mkdir()
        (self.out('a') / 'downloads' / 'base_basic_pbr.glb').write_bytes(b'left by an interrupted serial collect')
        path, adopted = lane.place_download(window / 'base_basic_pbr.glb', self.out('a'))
        self.assertEqual((path, adopted), (self.out('a') / 'glb_base_basic_pbr.glb', False))      # the serial path's name
        self.assertEqual(sorted(p.name for p in (self.out('a') / 'downloads').iterdir()),
                         ['base_basic_pbr.glb', 'base_basic_pbr.previous_1.glb'])                   # the leftover is kept, set aside
        self.assertEqual(list(window.iterdir()), [])
        # the same export again (a collect interrupted after the placement, before the receipt): the placed GLB is adopted
        make_glb(window / 'base_basic_pbr.glb')
        self.assertEqual(lane.place_download(window / 'base_basic_pbr.glb', self.out('a')), (self.out('a') / 'glb_base_basic_pbr.glb', True))


class MonsterTabTests(Base):
    def test_monsters_run_in_parallel_tabs_while_characters_stay_gated_in_monsters_only_mode(self):
        import sys
        from PIL import Image
        v2_dir = str(Path(__file__).resolve().parents[1] / 'preview' / 'v2')
        if v2_dir not in sys.path:
            sys.path.insert(0, v2_dir)
        import modes  # noqa: PLC0415

        (self.root / '.codex_jobs' / '_app').mkdir(parents=True, exist_ok=True)
        (self.root / '.codex_jobs' / '_app' / 'settings.json').write_text(json.dumps({'hyper3d_parallel': 4}), encoding='utf-8')
        modes.write_mode(self.root, 'monsters-only')

        # Character request: MUST stay gated and never open a tab in monsters-only mode
        c_views = make_views(self.root / 'processing' / 'set_a--job1' / 'human_male' / 'outfit')
        c_out = self.root / 'models' / 'set_a' / 'job1' / 'human_male' / 'outfit'
        lc.enqueue(self.root, c_out, c_views, key='set_a/outfit', job='job1', allow_paid=True, accept_preview=True)

        # Two monster requests: 1-view + 2-view mixed resolution
        m1_out = self.root / 'monsters' / 'Goblin' / 'models' / 'main' / 'hyper3d'
        m1_views = m1_out / 'inputs_aaa'
        m1_views.mkdir(parents=True, exist_ok=True)
        Image.new('RGBA', (64, 64), (100, 200, 50, 255)).save(m1_views / 'front.png')
        lc.enqueue(self.root, m1_out, m1_views, key='monster:Goblin/main', job='aaa', allow_paid=True, accept_preview=True,
                   kind='monster', view_files=['front.png'])

        m2_out = self.root / 'monsters' / 'Orc' / 'models' / 'main' / 'hyper3d'
        m2_views = m2_out / 'inputs_bbb'
        m2_views.mkdir(parents=True, exist_ok=True)
        Image.new('RGBA', (64, 64), (50, 100, 200, 255)).save(m2_views / 'front.png')
        Image.new('RGBA', (80, 60), (50, 150, 200, 255)).save(m2_views / 'back.png')
        lc.enqueue(self.root, m2_out, m2_views, key='monster:Orc/main', job='bbb', allow_paid=True, accept_preview=True,
                   kind='monster', view_files=['front.png', 'back.png'])

        orig_init = FakeTab.__init__

        def named_init(tab_self, browser, out):
            orig_init(tab_self, browser, out)
            tab_self.name = lc.rid_for(out)

        with mock.patch.object(FakeTab, '__init__', named_init):
            lane = ln.Lane(self.root, browser_factory=self.world.browser, clock=self.world.clock, sleep=self.world.sleep)
            lane.run()

        opened = [e[1] for e in self.world.log if e[0] == 'tab_open']
        self.assertEqual(self.world.max_tabs, 2)
        self.assertEqual(len(self.world.browsers), 1)
        self.assertNotIn(lc.rid_for(c_out), opened)
        self.assertIsNone(lc.result(c_out))
        self.assertTrue(lc.waiting(self.root, c_out))
        self.assertEqual(lc.result(m1_out)['state'], 'exported')
        self.assertEqual(lc.result(m2_out)['state'], 'exported')
        self.assertFalse((self.root / 'monsters' / 'Goblin' / 'models' / '.module_locks').exists())


if __name__ == '__main__':
    unittest.main()
