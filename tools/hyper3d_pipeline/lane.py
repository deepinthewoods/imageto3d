"""Hyper3D multi-tab lane: ONE Firefox window, up to N tabs, one module per tab (design and guarantees: LANE.md).

    <hyper3d venv python> lane.py run [--root <imageto3d root>] [--slots N]
    <any python>          lane.py status [--root <imageto3d root>]     read-only: alive?, the setting, the requests, status.json
    <any python>          lane.py stop [--root <imageto3d root>]       ask the running lane to drain: no new tab, its open tabs run
                                                                       to their end, then it exits (requests still queued stay queued)

Started by the convert worker (tools/convert_queue.py) when modules are queued for it and the Queue setting `hyper3d_parallel` is
above 1; never needed with 1. It serves the requests of lane_client.py: for each one it opens a tab and runs the serial path's own
sequence (rodin_backend._submit_held, then _collect_locked) as a generator that yields where the serial code sleeps, so the waits of
several modules overlap while every click is still one tab's, guarded by that module's own record:

- `Lane.submit_flow` mirrors rodin_backend._submit_held and `Lane.collect_flow` mirrors rodin_backend._collect_locked. A change to
  one must be made to the other (test_lane.py compares the recorded event sequence of both paths).
- Every guard is the serial path's function: snapshot_inputs, verify_upload_inputs, Record.create, Record.intent (the receipt
  before the free click), _step (cost, budget, paid gate, the receipt before a paid click), _click (gate + click under the
  transition lock), Record.observed (a paid intent is confirmed only by an advanced stage), _record_export, _finish.
- A tab holds its module's `.record.lock`, and convert_job.py's module lock, from the moment it is created until it closes.
- The scheduler opens no tab and starts no stage action while the conversion gate is closed, and leaves (window closed) when the
  gate stays closed, when nothing is queued, or when its stop file asks it to drain.

The lane never touches a job record, a module lock, the reduction or the choice of backend: convert_job.py does, as before.
"""
import argparse
import contextlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import lane_client as lc  # noqa: E402
import lane_diag  # noqa: E402
import rodin_backend as rb  # noqa: E402
from job_state import model_id, now  # noqa: E402

Stop, GateClosed, paid_gate = rb.Stop, rb.GateClosed, rb.paid_gate

POLL_BALANCE_S = 2       # = SeleniumRodin.wait_balance
POLL_URL_S = 2           # = SeleniumRodin.wait_model_url
POLL_STAGE_S = 5         # = SeleniumRodin.wait_stage
POLL_DOWNLOAD_S = 3      # = SeleniumRodin.export_glb
URL_WAIT_S = 600         # = the serial submit's wait_model_url(600)
GATE_POLL_S = 15         # a step that met a closed gate is tried again after this
SETTLE_S = 90            # after a paid click the tab is not parked until the page left the clicked stage, at most this long
PARK_AFTER_S = 60        # the gate closed this long: tabs are parked (closed, their requests stay queued) and the lane leaves
IDLE_EXIT_S = 20         # nothing queued and no tab this long: the window closes and the lane leaves
BUSY_RETRY_S = 30        # a module whose `.record.lock` is held elsewhere, or that was requeued, is tried again after this
BROWSER_RETRY_S = 30     # after the window could not be opened, or died
MAX_BROWSER_FAILS = 3    # consecutive failures to open the window: the lane leaves (the worker starts it again later)
MAX_INTERRUPTS = 3       # a request whose tab was lost to a dead browser this often fails
MAX_STAGES = 8           # = the serial collect's `for _ in range(8)`
FOCUS_SETTLE_S = 0.5     # after a tab is brought to the front, before its page is read
STATUS_EVERY_S = 10      # status.json is rewritten at least this often (the heartbeat), and whenever it changed


class Wait:
    """What a tab's flow yields: come back in `seconds`."""
    __slots__ = ('seconds',)

    def __init__(self, seconds):
        self.seconds = seconds


class Requeue(Exception):
    """The tab closes and its request stays queued: nothing is pending for the module (e.g. its record was set aside unclicked)."""


class Tab:
    """One request in flight: its output folder, its `.record.lock` (stack), its browser tab (session, opened on first use) and
    its flow. `hold`: the tab is in a step that must not be cut off (see LANE.md), so it is stepped and kept while the gate is
    closed."""

    def __init__(self, request):
        self.request, self.rid, self.out = request, request['rid'], Path(request['out'])
        self.stack = contextlib.ExitStack()
        self.session = self.flow = self.settle = None
        self.due, self.hold, self.phase, self.note, self.opened = 0.0, False, 'new', '', lc.stamp()


# --------------------------------------------------------------------------- browser (one window, many tabs)

class TabSession(rb.SeleniumRodin):
    """One tab of the lane's window as the session rodin_backend's steps expect: the same page code as the serial path
    (SeleniumRodin), on the shared driver. Screenshots go to the module's own folder; downloads go to the WINDOW's folder
    (one Firefox has one download folder; the lane serialises exports and moves each file to its module)."""

    def __init__(self, browser, out_dir, handle):
        super().__init__(browser.config, out_dir)
        self.browser, self.driver, self.wf, self.handle = browser, browser.driver, browser.wf, handle
        self.downloads = browser.downloads
        self.kind = None

    def prepare_multiview(self, paths, config):
        """Monster requests upload through the live homepage uploader (Single image for 1 view, Multi-view for 2-4 views,
        identical to monsters/aaa/tools/hyper3d_single.py and hyper3d_multiview.py); character requests use SeleniumRodin's path."""
        if self.kind != 'monster':
            return super().prepare_multiview(paths, config)
        self._mine('upload')
        from selenium.webdriver.common.by import By
        wf, driver = self.wf, self.driver
        if not wf.exact(driver, config['model']):
            raise Stop(f'Select {config["model"]} in the browser before proceeding')
        self._pick_effort(config['effort'], config.get('effort_levels', ['Extreme-Low', 'Low', 'Medium', 'High', 'Extreme-High']))
        selector = '.rodin-homepage-upload-wrapper > input[type=file]'
        strip = '.rodin-homepage-upload-strip > div > div'
        if not config.get('multi_view'):
            if len(paths) != 1:
                raise Stop(f'single-image plan expected one file, got {len(paths)}')
            tabs = driver.execute_script('const t=document.querySelector(".generation-tabs"); return t && t.getAttribute("style")')
            if tabs and '--active: 1' in tabs:
                self.screenshot('multiview_mode_active')
                raise Stop('The upload card is in Multi-view mode; switch it back to Single image in the browser')
            inputs = [e for e in driver.find_elements(By.CSS_SELECTOR, selector) if 'png' in (e.get_attribute('accept') or '')]
            if len(inputs) != 1:
                self.screenshot('upload_input_missing')
                raise Stop(f'Expected one homepage image input, found {len(inputs)}')
            if driver.find_elements(By.CSS_SELECTOR, strip):
                self.screenshot('upload_strip_not_empty')
                raise Stop('The upload strip already holds an image; clear it in the browser first')
            inputs[0].send_keys(str(paths[0][1]))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and len(driver.find_elements(By.CSS_SELECTOR, strip)) != 1:
                time.sleep(1)
            time.sleep(3)
            cards = driver.find_elements(By.CSS_SELECTOR, strip)
            if len(cards) != 1:
                self.screenshot('upload_count_mismatch')
                raise Stop(f'Expected 1 uploaded thumbnail, found {len(cards)}')
            return {'thumbnails': 1, 'directions_assigned': False, 'mode': 'single_image', 'input': selector}
        wanted = list(config['view_order'])
        if [name for name, _ in paths] != wanted:
            raise Stop(f'multi-view plan expected {wanted}, got {[name for name, _ in paths]}')
        if not 2 <= len(paths) <= 4:
            raise Stop(f'multi-view plan wants 2 to 4 images, got {len(paths)}')
        self._select_multiview_tab()
        inputs = [e for e in driver.find_elements(By.CSS_SELECTOR, selector)
                  if 'png' in (e.get_attribute('accept') or '') and e.get_attribute('multiple') is not None]
        if len(inputs) != 1:
            self.screenshot('upload_input_missing')
            raise Stop(f'Expected one homepage multi-file image input, found {len(inputs)}')
        if driver.find_elements(By.CSS_SELECTOR, strip):
            self.screenshot('upload_strip_not_empty')
            raise Stop('The upload strip already holds an image; clear it in the browser first')
        inputs[0].send_keys('\n'.join(str(path) for _, path in paths))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(driver.find_elements(By.CSS_SELECTOR, strip)) != len(paths):
            time.sleep(1)
        time.sleep(3)
        cards = driver.find_elements(By.CSS_SELECTOR, strip)
        if len(cards) != len(paths):
            self.screenshot('upload_count_mismatch')
            raise Stop(f'Expected {len(paths)} uploaded thumbnails, found {len(cards)}')
        labels = driver.execute_script(
            'const t=document.querySelector(".generation-tabs"); '
            'return t ? [...t.querySelectorAll("span")].map(e => e.innerText.trim()) : null')
        if labels != ['Multi-view']:
            self.screenshot('multiview_mode_lost')
            raise Stop(f'The upload card does not show Multi-view alone after the upload (mode labels {labels!r}); '
                       'in Single image mode several files would become several jobs')
        return {'thumbnails': len(cards), 'directions_assigned': False, 'mode': 'multi_view',
                'views': [name for name, _ in paths], 'input': selector}

    def __enter__(self):
        raise RuntimeError('a lane tab is opened by LaneBrowser.new_tab, not as a session of its own')

    def focus(self):
        if self.browser.front != self.handle:
            self.driver.switch_to.window(self.handle)
            self.browser.front = self.handle
            time.sleep(FOCUS_SETTLE_S)

    def close(self):
        """Close this tab; the home tab keeps the window open."""
        self.driver.switch_to.window(self.handle)
        self.browser.front = self.handle
        self.driver.close()
        self.browser.front = None       # the driver is on no tab until the next switch
        self.browser.to_home()

    def _mine(self, what):
        """Fail closed unless the driver is on THIS tab. The scheduler focuses a tab before each of its steps and nothing else
        switches inside a step; this is the check that it is so before anything that identifies the model or clicks: a model
        URL read from, or a click made in, another module's tab must never happen."""
        if self.driver.current_window_handle != self.handle:
            raise Stop(f'{what}: the browser is not on this module\'s tab; nothing was read or clicked')

    def poll_stage(self):
        """One look of SeleniumRodin.wait_stage."""
        self._mine('stage')
        self._require_signed_in()
        return self.observe_stage()

    def current_model_url(self):
        """One look of SeleniumRodin.wait_model_url: the tab's URL once it names a model, else None."""
        self._mine('model URL')
        url = self.driver.current_url
        return url if model_id(url) else None

    def click_free_preview(self):
        self._mine('Free Preview')
        return super().click_free_preview()

    def read_cost(self, kind):
        self._mine(f'{kind} cost')
        return super().read_cost(kind)

    def click(self, kind):
        self._mine(f'{kind} click')
        return super().click(kind)

    def export_begin(self, config):
        self._mine('export')
        return super().export_begin(config)


class LaneBrowser(rb.SeleniumRodin):
    """The lane's one Firefox window on the Hyper3D profile. Opened through SeleniumRodin._start, so the browser lock is taken
    before the profile check and held until close(). Its first tab stays as the `home` tab (blank): closing work tabs never
    closes the window."""

    def __init__(self, config, lane_dir):
        super().__init__(config, lane_dir)
        self.downloads = Path(lane_dir) / 'downloads'
        self.home = self.front = None

    def open(self):
        self.out.mkdir(parents=True, exist_ok=True)
        self.downloads.mkdir(parents=True, exist_ok=True)
        for stale in self.downloads.iterdir():      # a download a dead window left: its tab downloads again
            if stale.is_file():
                with contextlib.suppress(OSError):
                    stale.unlink()
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        self.home = self.front = self.driver.current_window_handle
        return self

    def to_home(self):
        """Put the driver on the home tab (on any tab that is left when somebody closed the home tab by hand)."""
        handles = self.driver.window_handles
        target = self.home if self.home in handles else handles[0]
        self.driver.switch_to.window(target)
        self.front = target

    def new_tab(self, out_dir):
        """A new tab of THIS window for one module; it is in front when this returns."""
        self.to_home()
        self.front = None
        self.driver.switch_to.new_window('tab')
        handle = self.driver.current_window_handle
        self.front = handle
        return TabSession(self, out_dir, handle)

    def alive(self):
        try:
            return bool(self.driver is not None and self.driver.window_handles)
        except Exception:   # noqa: BLE001  any driver error = the window is gone
            return False

    def close(self):
        with contextlib.suppress(Exception):
            self.__exit__(None, None, None)


# --------------------------------------------------------------------------- the lane

class Lane:
    def __init__(self, root, config=None, browser_factory=None, clock=time.monotonic, sleep=time.sleep, slots=None, gate=None,
                 diag=None):
        self.root = Path(root)
        self.diag = diag                 # lane_diag.Diag (exit diagnostics; main() installs it), None in tests
        self._stdout_lost = False
        self.config = config or rb.load_config()
        self.browser_factory = browser_factory or (lambda: LaneBrowser(self.config, lc.lane_dir(self.root)))
        self.clock, self.sleep = clock, sleep
        self._slots, self._gate = slots, gate
        self._base_gate_env = os.environ.get(paid_gate.ENV)
        self.browser, self.tabs, self.download_owner = None, [], None
        self.submitting = set()          # the tabs between their workspace upload and their bound model URL (submit_slots at most)
        self.models = {}                 # model id -> rid: every model this lane saw bound to a module (never two modules)
        self.draining, self.gate, self.gate_closed_since, self.idle_since = False, None, None, None
        self.retry = {}                  # rid -> clock time before which the request is not tried again
        self.browser_retry, self.browser_fails = 0.0, 0
        self.finished = []               # [(rid, state, error)] of this run (status.json, tests)
        self.reason = None               # why run() ended
        self._status, self._status_at = None, 0.0

    # -- small things
    def emit(self, text):
        line = f'{time.strftime("%m-%d %H:%M:%S")} {text}'
        try:
            print(line, flush=True)
        except (OSError, ValueError) as exc:    # stdout (lane.log) is gone or unwritable: the lane goes on, events.log has the line
            if self.diag and not self._stdout_lost:
                self.diag.note(f'STDOUT lost ({type(exc).__name__}: {exc}); the events go to events.log only')
            self._stdout_lost = True
        try:
            lc.lane_dir(self.root).mkdir(parents=True, exist_ok=True)
            with (lc.lane_dir(self.root) / 'events.log').open('a', encoding='utf-8') as handle:
                handle.write(line + '\n')
        except OSError:
            pass

    def crumb(self, text):
        """What the lane is about to do, for the witness of a death (lane_diag; nothing without diagnostics)."""
        if self.diag:
            self.diag.crumb(text)

    def browser_pids(self):
        """{geckodriver, firefox}: the pids of the window's processes, as far as the driver tells them."""
        found, driver = {}, getattr(self.browser, 'driver', None)
        try:
            pid = getattr(getattr(getattr(driver, 'service', None), 'process', None), 'pid', None)
            if isinstance(pid, int):
                found['geckodriver'] = pid
            pid = (getattr(driver, 'capabilities', None) or {}).get('moz:processID')
            if isinstance(pid, int):
                found['firefox'] = pid
        except Exception:   # noqa: BLE001  information only
            pass
        return found

    def slots(self):
        value = self._slots() if callable(self._slots) else (self._slots if self._slots else lc.parallel(self.root))
        return max(1, min(lc.MAX_PARALLEL, int(value)))

    def tab_config(self, request):
        """Per-request Rodin config: unchanged `self.config` for characters; 1-view Single image or 2-4-view Multi-view
        (no direction labels, allow_mixed_sizes) for monsters."""
        if request.get('kind') != 'monster':
            return self.config
        files = [str(f) for f in (request.get('view_files') or ['front.png'])]
        cfg = dict(self.config)
        if len(files) == 1:
            cfg['view_order'] = [files[0]]
            cfg['directions'] = {'front.png': 'Front'} if files[0] == 'front.png' else {}
            cfg['multi_view'] = False
        else:
            cfg['view_order'] = list(files)
            cfg['directions'] = {}
            cfg['multi_view'] = True
            cfg['max_images'] = 4
            cfg['allow_mixed_sizes'] = True
        return cfg

    def request_gate_env(self, request):
        """The paid_gate environment dict for `request`: monster requests carry `monsters=True` + their own `gate_cmd` and
        `override_pause` so `monsters-only` mode and per-task Run now work while characters remain gated."""
        if request.get('kind') == 'monster':
            return paid_gate.env_for(self.root, override_pause=bool(request.get('override_pause')),
                                     cmd=request.get('gate_cmd'), monsters=True)
        return {paid_gate.ENV: self._base_gate_env} if self._base_gate_env else paid_gate.env_for(self.root)

    def request_gate_reason(self, request):
        """Why `request` may not open a tab or take a stage action right now, else None."""
        if self._gate:
            return self._gate()
        return paid_gate.closed_reason(self.request_gate_env(request))

    @contextlib.contextmanager
    def _tab_gate_env(self, request):
        """Temporarily bind $IMAGETO3D_PAID_GATE to `request`'s gate around rodin_backend._step / _click."""
        if self._gate is not None:
            yield
            return
        env = self.request_gate_env(request)
        prev = os.environ.get(paid_gate.ENV)
        os.environ[paid_gate.ENV] = env[paid_gate.ENV]
        try:
            yield
        finally:
            if prev is None:
                os.environ.pop(paid_gate.ENV, None)
            else:
                os.environ[paid_gate.ENV] = prev

    def gate_reason(self):
        """Why no tab may be opened and no stage action started now (CONVERT_HOLD, CONVERT_DRAIN, a pause), else None. When
        requests exist (including monster requests in `monsters-only` mode), the lane stays open as long as at least one
        request or open tab has an open gate; individual gated requests are skipped in fill() and step_tabs()."""
        if self._gate:
            return self._gate()
        reqs = [t.request for t in self.tabs] + lc.pending(self.root)
        if not reqs:
            return paid_gate.closed_reason()
        first_closed = None
        for req in reqs:
            reason = self.request_gate_reason(req)
            if not reason:
                return None
            if first_closed is None:
                first_closed = reason
        return first_closed

    def write_status(self, state='running'):
        """status.json: written when something changed, and every STATUS_EVERY_S seconds as the heartbeat."""
        body = {'pid': os.getpid(), 'state': state, 'slots': self.slots(), 'gate': self.gate, 'draining': self.draining,
                'window': self.browser is not None, 'queued': max(0, lc.pending_count(self.root) - len(self.tabs)),
                'tabs': [{'rid': t.rid, 'key': t.request.get('key'), 'job': t.request.get('job'), 'phase': t.phase, 'hold': t.hold,
                          'opened': t.opened, 'note': t.note} for t in self.tabs],
                'finished': [{'rid': r, 'state': s, 'error': e} for r, s, e in self.finished[-20:]], 'reason': self.reason}
        if body == self._status and self.clock() - self._status_at < STATUS_EVERY_S:
            return
        self._status, self._status_at = body, self.clock()
        extra = {}
        if self.diag:       # the heartbeat's memory / handle counts and the window's pids (not compared above: they always change)
            extra['proc'] = {**lane_diag.process_counts(), 'browser': self.browser_pids(), 'witness': self.diag.witness_pid}
            self.diag.heartbeat(f'{len(self.tabs)} tab(s), {body["queued"]} queued, gate {self.gate!r}')
        try:
            lc.write_json(lc.status_path(self.root), {**body, 'updated': lc.stamp(), **extra})
        except OSError:
            pass

    # -- scheduler
    def tick(self):
        """One scheduler pass; False when the lane has nothing it may do and must leave."""
        if not self.draining and lc.stop_requested(self.root):
            self.draining = True
            self.emit(f'STOP requested: no new tab, {len(self.tabs)} open tab(s) run to their end')
        reason = self.gate_reason()
        if reason and self.gate_closed_since is None:
            self.gate_closed_since = self.clock()
            self.emit(f'GATE closed ({reason}): no new tab, no stage action')
        elif not reason and self.gate_closed_since is not None:
            self.gate_closed_since = None
            self.emit('GATE open')
        self.gate = reason
        if not reason and not self.draining:
            self.fill()
        self.step_tabs()
        if self.parking():
            for tab in [t for t in self.tabs if not t.hold]:
                self.release(tab, 'parked: the conversion gate is closed', retry=0)
        go_on = self.keep_running()
        self.write_status()
        return go_on

    def parking(self):
        return self.gate_closed_since is not None and self.clock() - self.gate_closed_since >= PARK_AFTER_S

    def keep_running(self):
        if self.tabs:
            self.idle_since = None
            return True
        if self.draining:
            self.reason = 'stop requested and every tab is closed'
            return False
        if self.parking():
            self.reason = f'the conversion gate stayed closed ({self.gate}); requests stay queued'
            return False
        if self.browser is None and self.browser_fails >= MAX_BROWSER_FAILS:
            self.reason = f'the Hyper3D window could not be opened {self.browser_fails} times; requests stay queued'
            return False
        if lc.pending_count(self.root):
            self.idle_since = None
            return True
        if self.idle_since is None:
            self.idle_since = self.clock()
        if self.clock() - self.idle_since >= IDLE_EXIT_S:
            self.reason = 'nothing queued'
            return False
        return True

    def fill(self):
        """Open tabs for queued requests (oldest first) while slots are free."""
        free = self.slots() - len(self.tabs)
        if free <= 0:
            return
        active, at = {t.rid for t in self.tabs}, self.clock()
        queue = [r for r in lc.pending(self.root) if r['rid'] not in active and self.retry.get(r['rid'], 0) <= at
                 and not self.request_gate_reason(r)]
        if not queue:
            return
        if self.browser is not None and not self.browser.alive():      # e.g. the window was closed by hand
            self.browser_died('the window is gone')
        if not self.ensure_browser():
            return
        for request in queue[:free]:
            self.open_tab(request)

    def ensure_browser(self):
        if self.browser is not None:
            return True
        if self.clock() < self.browser_retry:
            return False
        self.crumb('opening the Hyper3D window')
        try:
            self.browser = self.browser_factory().open()
        except Exception as exc:   # noqa: BLE001  Stop (browser lock busy, profile open elsewhere) or a driver error
            self.browser = None
            self.browser_fails += 1
            self.browser_retry = self.clock() + BROWSER_RETRY_S
            self.emit(f'WINDOW not opened ({type(exc).__name__}: {str(exc).splitlines()[0][:200] if str(exc) else ""}); '
                      f'trying again in {BROWSER_RETRY_S} s')
            return False
        self.browser_fails = 0
        self.emit('WINDOW opened')
        return True

    def open_tab(self, request):
        tab = Tab(request)
        self.crumb(f'opening a tab for {tab.rid}')
        views = request.get('views')
        is_monster = request.get('kind') == 'monster'
        if (not is_monster or not (tab.out / rb.RECORD).exists()) and (not views or not Path(views).is_dir()):
            # the job folder was moved away (trashed, unapproved, by hand) while its module was queued: nothing is opened,
            # nothing is created; a job that comes back is queued again by convert_job.py
            with contextlib.suppress(OSError):
                Path(request['path']).unlink()
            self.emit(f'DROPPED {tab.rid}: its views folder {views} is gone (the job was moved); no tab was opened')
            return None
        try:
            tab.out.mkdir(parents=True, exist_ok=True)
            if not is_monster:
                # convert_job.py's module lock first: a module in a tab is "being converted" for everything that asks
                if not lc.claim_module_lock(tab.out):
                    raise Stop(f'the module lock is held by pid {lc.module_lock_holder(tab.out)} (a convert_job.py works on it)')
                tab.stack.callback(lc.release_module_lock, tab.out)
            tab.stack.enter_context(rb.output_lock(tab.out))     # this module's .record.lock, held until the tab closes
        except (Stop, OSError) as exc:
            tab.stack.close()
            self.retry[tab.rid] = self.clock() + BUSY_RETRY_S
            self.emit(f'BUSY {tab.rid}: {exc}; trying again in {BUSY_RETRY_S} s')
            return None
        tab.flow = self.flow(tab)
        self.tabs.append(tab)
        self.emit(f'TAB open {tab.rid} ({len(self.tabs)}/{self.slots()})')
        return tab

    def step_tabs(self):
        for tab in list(self.tabs):
            if tab not in self.tabs or self.clock() < tab.due:
                continue
            if not tab.hold and (self.gate or self.request_gate_reason(tab.request)):
                continue        # gate closed: only a step that must not be cut off goes on
            self.step(tab)

    def step(self, tab):
        self.crumb(f'step of {tab.rid} [{tab.phase}]' + (' hold' if tab.hold else ''))
        try:
            if tab.session is not None:
                tab.session.focus()
            wait = next(tab.flow)
            tab.due = self.clock() + wait.seconds
        except StopIteration:
            self.finish(tab, 'exported')
        except Requeue as exc:
            self.release(tab, f'requeued: {exc}', retry=BUSY_RETRY_S)
        except GateClosed as exc:      # outside the stage actions (they handle it themselves): nothing was clicked
            self.release(tab, f'gate closed: {exc}', retry=GATE_POLL_S)
        except Stop as exc:
            self.finish(tab, 'failed', str(exc))
        except Exception as exc:   # noqa: BLE001  a tab's failure is that tab's, unless the window is gone
            text = f'{type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ""}'
            if self.browser is not None and not self.browser.alive():
                self.browser_died(text)
            else:
                self.finish(tab, 'failed', text)

    def close_tab(self, tab):
        """Stop the tab's flow, close its browser tab and release its `.record.lock` (in that order)."""
        self.crumb(f'closing the tab of {tab.rid} [{tab.phase}]')
        if tab.flow is not None:
            with contextlib.suppress(Exception):
                tab.flow.close()
        if self.download_owner is tab:
            self.download_owner = None
        self.submitting.discard(tab)
        if tab.session is not None:
            with contextlib.suppress(Exception):
                tab.session.close()
        tab.stack.close()
        if tab in self.tabs:
            self.tabs.remove(tab)

    def finish(self, tab, state, error=None):
        """The tab's module is done: result first (exported / failed + message), then the request goes."""
        self.close_tab(tab)
        if state == 'exported':
            data = lc.read_json(tab.out / rb.RECORD) or {}
            if data.get('status') != 'exported' or 'GLB' not in (data.get('exports') or {}):
                state, error = 'failed', f'the tab ended without an exported record (status {data.get("status")!r})'
        lc.write_result(tab.out, state, error)
        with contextlib.suppress(OSError):
            Path(tab.request['path']).unlink()
        self.retry.pop(tab.rid, None)
        self.finished.append((tab.rid, state, error))
        self.emit(f'TAB closed {tab.rid}: {state}' + (f' ({error})' if error else '') + f'; {len(self.tabs)} open')

    def release(self, tab, note, retry):
        """Close the tab but keep its request queued (the record on disk says where it continues)."""
        self.close_tab(tab)
        self.retry[tab.rid] = self.clock() + retry
        self.emit(f'TAB closed {tab.rid}: {note}; request stays queued')

    def browser_died(self, text):
        self.emit(f'WINDOW lost ({text}): {len(self.tabs)} tab(s) go back to the queue')
        for tab in list(self.tabs):
            count = int(tab.request.get('interrupted') or 0) + 1
            if count >= MAX_INTERRUPTS:
                self.finish(tab, 'failed', f'the Hyper3D window died {count} times while this module was in a tab ({text})')
                continue
            path = Path(tab.request['path'])
            data = lc.read_json(path)
            if data:
                with contextlib.suppress(OSError):
                    lc.write_json(path, {**data, 'interrupted': count})
            self.release(tab, 'the window died', retry=BROWSER_RETRY_S)
        self.close_browser()
        self.browser_retry = self.clock() + BROWSER_RETRY_S

    def close_browser(self):
        browser, self.browser = self.browser, None
        if browser is not None:
            self.crumb('closing the Hyper3D window')
            with contextlib.suppress(Exception):
                browser.close()
            self.emit('WINDOW closed')

    def shutdown(self):
        for tab in list(self.tabs):
            self.release(tab, 'the lane is leaving', retry=0)
        self.close_browser()
        if lc.stop_requested(self.root):
            with contextlib.suppress(OSError):
                lc.stop_path(self.root).unlink()
        self.write_status('stopped')

    def nap_seconds(self):
        at = self.clock()
        due = [t.due - at for t in self.tabs if not (self.gate and not t.hold)]
        return max(0.2, min([2.0] + due))

    def run(self):
        """Serve requests until there is nothing the lane may do. One lane per checkout (`lane.lock`)."""
        with lc.try_lane_lock(self.root, owner=True) as held:
            if not held:
                print('another Hyper3D lane holds lane.lock; leaving', flush=True)
                return 0
            self.emit(f'LANE started (pid {os.getpid()}, up to {self.slots()} tab(s), {lc.pending_count(self.root)} request(s))')
            try:
                while self.tick():
                    self.crumb(f'between passes ({len(self.tabs)} tab(s) open)')
                    self.sleep(self.nap_seconds())
            except BaseException as exc:   # noqa: BLE001  logged where a broken stdout cannot hide it, then raised as before
                if self.diag:
                    self.diag.exception(f'in the lane loop ({type(exc).__name__})')
                raise
            finally:
                self.crumb('shutting down')
                self.shutdown()
                self.emit(f'LANE leaving: {self.reason or "interrupted"}')
                self.crumb(f'left: {self.reason or "interrupted"}')
        return 0

    # -- a tab's flow
    def session(self, tab):
        """The tab's browser tab, opened on first use (a module that needs no page, e.g. already exported, never opens one)."""
        if tab.session is None:
            tab.session = self.browser.new_tab(tab.out)
            if isinstance(tab.session, TabSession):
                tab.session.kind = tab.request.get('kind')
        return tab.session

    def flow(self, tab):
        """Submit when the module has no (clicked) record, then collect by server stage: what `rodin_backend.py submit` followed
        by `collect` do for one module."""
        record_path = tab.out / rb.RECORD
        if record_path.exists():
            # the serial submit's first step for a record an earlier submit left before its click: archive it, submit fresh.
            # Any other record (a click intent of any kind) is left exactly as it is and continued by collect.
            rb.set_aside_pre_click(tab.out, 'an earlier submit stopped before the Free Preview click (no click intent, no model)')
        if not record_path.exists():
            if not tab.request.get('views'):
                raise Stop(f'no submission record in {tab.out} and the request names no views folder')
            # one upload form at a time (config `lane_submit_slots`, default 1): from the workspace page to the bound model URL a
            # tab is alone, so no second tab has a filled form or waits for a model while this one's model appears
            tab.phase = 'submit: waiting for the submit slot'
            while tab not in self.submitting and len(self.submitting) >= self.submit_slots():
                yield Wait(POLL_URL_S)
            self.submitting.add(tab)
            try:
                yield from self.submit_flow(tab)
            finally:
                self.submitting.discard(tab)
            yield Wait(0)       # the scheduler looks at the gate before the first stage action
        yield from self.collect_flow(tab)

    def submit_slots(self):
        try:
            return max(1, int(self.config.get('lane_submit_slots', 1)))
        except (TypeError, ValueError):
            return 1

    def claim_model(self, tab, url):
        """The model `url` belongs to this tab's module in this lane; Stop when the lane already saw it bound to ANOTHER module
        (two records must never name one model: fail closed, for review)."""
        ident = model_id(url or '')
        if not ident:
            return
        owner = self.models.setdefault(ident, tab.rid)
        if owner != tab.rid:
            raise Stop(f'this tab shows model {ident}, which this lane already bound to {owner}; needs review, nothing was clicked')

    def submit_flow(self, tab):
        """rodin_backend._submit_held, with the waits yielded. Ends with the record `submitted` (bound to its model); every other
        outcome raises (Stop: the tab failed; Requeue: nothing was clicked, try again later)."""
        config, out = self.tab_config(tab.request), tab.out
        tab.phase = 'submit: upload'
        plan = rb.validate_views(tab.request['views'], config)
        # prior item 14: the snapshot folder stays held open (not renameable; Windows) through the writes, the upload and the click
        with contextlib.ExitStack() as holds:
            upload_dir, inputs, pin = rb.snapshot_inputs(plan, out, holds)
            upload_plan = rb.validate_views(upload_dir, config)
            if upload_plan['uploaded'] != plan['uploaded']:
                raise Stop(f'upload snapshot differs from the views: {upload_plan["uploaded"]} != {plan["uploaded"]}')
            rb._require_pin(out, pin)
            record = rb.Record.create(out / rb.RECORD, {**rb._record_data(plan, config, tab.request['views'], out),
                                                       'upload_dir': str(upload_dir.resolve()), 'upload_dir_id': pin, 'inputs': inputs})
            try:
                session = self.session(tab)
            except Stop as exc:
                rb.not_submitted(record, str(exc))
            except Exception as exc:   # noqa: BLE001
                rb.not_submitted(record, f'{type(exc).__name__} opening the tab: {str(exc).splitlines()[0][:200] if str(exc) else ""}')
            try:
                session.open_workspace()
                paths = [(name, Path(upload_plan['views_dir']) / name) for name in upload_plan['uploaded']]
                changed = rb.verify_upload_inputs(record)
                if changed:
                    rb.not_submitted(record, f'the upload copies changed after they were hashed ({"; ".join(changed)})')
                prepared = session.prepare_multiview(paths, config) or {}
                record.save('uploaded', upload_info=prepared)
                session.screenshot('before_submit')
                record.save('ready_to_submit', status='ready_to_submit', displayed_cost_credits=0, ready_at=now())
                tab.phase = 'submit: wallet'
                deadline = self.clock() + rb.BALANCE_WAIT_S        # = wait_balance: above 0, else the last value read
                while True:
                    balance = session.read_balance()
                    if (balance or 0) > 0 or self.clock() >= deadline:
                        break
                    yield Wait(POLL_BALANCE_S)
                wallet = getattr(session, 'last_wallet', None)
                record.save('balance_before_submit', balance_before_submit=balance,
                            **({'wallet_before_submit': wallet} if wallet else {}))
            except Stop as exc:
                if record.path.exists() and rb.proven_pre_click(record.data):
                    rb.not_submitted(record, str(exc))
                raise
            except Exception as exc:   # noqa: BLE001  (GeneratorExit, a parked tab, is not an Exception: the record stays pre-click)
                rb.not_submitted(record, f'{type(exc).__name__} before the click: {str(exc).splitlines()[0][:200] if str(exc) else ""}')
            if not balance:
                rb.not_submitted(record, f'the wallet still showed {balance!r} credits after {rb.BALANCE_WAIT_S} s')
            reason = self.request_gate_reason(tab.request)
            if reason:      # no new submission while the gate is closed: nothing was clicked, the record proves it
                aside = rb._set_aside(record, f'the conversion gate closed before the Free Preview click ({reason})')
                raise Requeue(f'the gate closed before the Free Preview click; record moved to {aside.name}')
            changed = rb.verify_upload_inputs(record)
            if changed:
                rb.not_submitted(record, f'the upload copies changed during the upload ({"; ".join(changed)})')
            record.intent('free_preview')           # written before the click: never repeated
            session.click_free_preview()
            record.save('submission_clicked', status='submission_attempted', submit_clicked_at=now())
            tab.hold, tab.phase = True, 'submit: waiting for the model URL'     # the URL is the model's only identity
            deadline, url = self.clock() + URL_WAIT_S, None
            while self.clock() < deadline:
                url = session.current_model_url()
                if url or session.insufficient_balance():
                    break
                yield Wait(POLL_URL_S)
            session.screenshot('after_submit')
            if url and model_id(url):
                try:
                    self.claim_model(tab, url)
                except Stop:
                    record.save('needs_review', status='submission_needs_review', after_submit_at=now())
                    raise
                record.bind(url, how='submit', after_submit_at=now())
            elif session.insufficient_balance():
                rb.not_submitted(record, f'Hyper3D answered "{rb.INSUFFICIENT}" to Free Preview')
            else:
                record.save('needs_review', status='submission_needs_review', after_submit_at=now())
                raise Stop(f'no model URL after the Free Preview click; record says submission_needs_review, '
                           f'find the model under Mine and run bind: {record.path}')
        tab.hold = False

    def collect_flow(self, tab):
        """rodin_backend._collect_locked, with the waits yielded."""
        config, out, request = self.tab_config(tab.request), tab.out, tab.request
        allow_paid, accept_preview = bool(request.get('allow_paid')), bool(request.get('accept_preview'))
        record = rb.load_record(out, 'collect')
        data = record.data
        if data.get('backend') != 'hyper3d':
            raise Stop(f'{record.path} is not a hyper3d record')
        if data.get('status') not in ('submitted', 'exported'):
            raise Stop(f'record status {data.get("status")!r}; inspect {record.path}')
        exported = data.get('exports', {}).get('GLB')
        if exported and Path(exported['path']).is_file():
            rb._finish(record, exported)
            return
        if not data.get('model_url'):
            raise Stop('record has no model URL; find the model under Mine and run bind')
        self.claim_model(tab, data['model_url'])
        expected = {**{k: None for k in rb.COST_KINDS}, **config['expected_costs']}
        timeout = config.get('stage_timeout_s', 1800)
        tab.phase = 'collect: opening the model'
        session = self.session(tab)
        session.open_model(data['model_url'])
        if 'balance_start' not in data:
            record.save('balance_start', balance_start=session.read_balance())
        exclude, acted = set(), 0
        while acted < MAX_STAGES:
            stage = yield from self.wait_stage(tab, session, rb.STAGES_TO_ACT - exclude, timeout)
            balance = session.read_balance()
            unresolved = record.observed(stage, balance=balance,
                                         provider_action_id=rb._provider_action_id(session, record.data.get('pending_action')))
            record.save('balance', balances=record.data.get('balances', []) + [
                {'stage': stage, 'credits': balance, 'at': now()}])
            if unresolved:   # finding 8: the same stage is no evidence; never certified, never clicked again automatically
                raise Stop(f'{unresolved} intent is unresolved and the model shows {stage}: the click may or may not have '
                           f'happened; needs review (not repeated automatically; a later collect confirms it once the stage '
                           f'has advanced)')
            tab.phase = f'collect: {stage}'
            try:
                if stage == 'export_ready':
                    yield from self.export_flow(tab, session, record)
                    return
                with self._tab_gate_env(tab.request):
                    if stage == 'geometry_preview':
                        # the raw option is selected before the cost is read: the price belongs to that choice
                        before = rb._step(record, session, config, 'geometry', expected, allow_paid, accept_preview,
                                          prepare=lambda: record.save('mesh_mode_selected',
                                                                      geometry_options_seen=session.select_mesh_mode(config)))
                        record.save('symmetric_selector', symmetric_selector=session.symmetric_value())
                        before['symmetric_selector'] = record.data['symmetric_selector']   # an observation, kept on a withdrawal
                        rb._click(record, session, 'geometry', before)
                    elif stage == 'material_ready':
                        effort = session.material_effort()
                        record.save('material_options_seen', material_options=effort)
                        want = config.get('material_effort')
                        if want and (want not in effort['head'] or 'Extreme' in effort['head']):
                            raise Stop(f'Material effort reads {effort["head"]!r}, expected {want!r}')
                        if effort['eight_k_on']:
                            raise Stop('8K is switched on; refusing (not in the configured material options)')
                        if config.get('de_light', True):
                            session.set_delight()
                        before = rb._step(record, session, config, 'material_generate', expected, allow_paid)
                        rb._click(record, session, 'material_generate', before)
                    elif stage == 'material_preview':
                        before = rb._step(record, session, config, 'material_confirm', expected, allow_paid)
                        rb._click(record, session, 'material_confirm', before)
            except GateClosed as exc:
                # nothing was clicked and no intent is left (_step raised before it, _click withdrew it): the same stage again
                tab.note = f'gate closed at {stage}: {exc}'
                yield Wait(GATE_POLL_S)
                continue
            exclude, acted = {stage}, acted + 1
            # the click just made must not be cut off: no parking until the page left this stage (or SETTLE_S)
            tab.hold, tab.settle = True, (stage, self.clock() + SETTLE_S)
        raise Stop('stage machine did not reach export_ready; inspect the model and resume')

    def wait_stage(self, tab, session, stages, timeout):
        """SeleniumRodin.wait_stage as a generator: the stage once it is one of `stages` AND the gate is open."""
        deadline = self.clock() + timeout
        while True:
            stage = session.poll_stage()
            if tab.settle and (stage != tab.settle[0] or self.clock() >= tab.settle[1]):
                tab.settle, tab.hold = None, False
            if stage in stages and not self.gate and not self.request_gate_reason(tab.request):
                session.screenshot(stage)
                tab.settle, tab.hold = None, False
                return stage
            if stage not in stages and self.clock() >= deadline:
                raise TimeoutError('Stage did not finish; the saved model can be resumed later')
            tab.phase = f'collect: waiting ({stage})'
            yield Wait(POLL_STAGE_S)

    def export_flow(self, tab, session, record):
        """SeleniumRodin.export_glb for a tab: one download at a time in the window's folder, the file then goes to the module's
        own downloads/ and is placed and recorded exactly as in the serial path."""
        tab.phase = 'export: waiting for the download slot'
        while self.download_owner not in (None, tab):
            yield Wait(POLL_DOWNLOAD_S)
        self.download_owner = tab
        try:
            tab.phase = 'export: download'
            state = session.export_begin(self.config)
            tab.hold = True
            deadline = self.clock() + self.config.get('download_timeout_s', 900)
            while True:
                fresh = session.export_poll(state)
                if fresh is not None:
                    break
                if self.clock() >= deadline:
                    raise TimeoutError('Download not found; resume to download again without regenerating')
                yield Wait(POLL_DOWNLOAD_S)
            path, adopted = self.place_download(fresh, tab.out)
        finally:
            if self.download_owner is tab:
                self.download_owner = None
        record.save('balance_end', balance_end=session.read_balance())
        rb._record_export(record, path, state['panel_text'], adopted=adopted)

    def place_download(self, fresh, out):
        """Move the finished download from the window's folder to <out>/downloads/ (where the serial path downloads to), then
        place_glb: (path, adopted)."""
        fresh, folder = Path(fresh), Path(out) / 'downloads'
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / fresh.name
        if os.path.lexists(target):
            # a download an interrupted earlier collect left under this name: set aside (never deleted), so the new file keeps
            # the name the serial path would give it and place_glb can adopt an identical GLB that is already placed
            serial = 1
            while os.path.lexists(folder / f'{fresh.stem}.previous_{serial}{fresh.suffix}'):
                serial += 1
            os.replace(target, folder / f'{fresh.stem}.previous_{serial}{fresh.suffix}')
        try:
            os.replace(fresh, target)
        except OSError:           # another volume
            shutil.move(str(fresh), str(target))
        return rb.place_glb(target, out)


# --------------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'status', 'stop'))
    parser.add_argument('--root', default=str(lc.ROOT))
    parser.add_argument('--slots', type=int, help='tabs in flight (default: the Queue setting hyper3d_parallel, read every pass)')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if args.command == 'status':
        print(json.dumps({'alive': lc.lane_alive(root), 'setting': lc.parallel(root), 'requests': [r['rid'] for r in lc.pending(root)],
                          'status': lc.status(root)}, indent=2))
        return 0
    if args.command == 'stop':
        pid = lc.request_stop(root, 'lane.py stop')
        print(f'asked the lane (pid {pid}) to drain: no new tab, its open tabs run to their end' if pid else 'no lane is running')
        return 0
    # the lane always has a gate: the worker passes its own; started by hand it takes the files of its root (never "no gate")
    if not os.environ.get(paid_gate.ENV):
        os.environ.update(paid_gate.env_for(root))
    # exit diagnostics (lane_diag.py; LANE.md "When a lane dies"): stdout / stderr never a pipe, faulthandler, signal and console
    # event logging, the witness that records the exit code. Nothing of it touches a record, a request or the browser.
    redirected = lane_diag.ensure_file_output(lc.lane_dir(root))
    diag = lane_diag.Diag(lc.lane_dir(root)).install()
    if redirected:
        diag.note(f'{" and ".join(redirected)} was not a file; now lane.log')
    lane = Lane(root, slots=args.slots, diag=diag)
    try:
        code = lane.run()
    except BaseException as exc:   # noqa: BLE001
        if not diag.failed:
            diag.exception(f'outside the lane loop ({type(exc).__name__})')
        raise
    diag.finish(lane.reason or 'left without serving (another lane holds lane.lock)')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
