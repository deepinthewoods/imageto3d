"""Tests of the lane's exit diagnostics (lane_diag.py; LANE.md "When a lane dies"). The "lane" here is a small fake process
(a script that installs the diagnostics and then ends in the way under test); the last test starts the real `lane.py run` the
way the convert worker does (lane_client.spawn) on an EMPTY temp root: no request, so no browser, no job, no click.

    python -X utf8 -m pytest tools/hyper3d_pipeline/test_lane_diag.py -q
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import lane_client as lc
import lane_diag

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == 'nt'

VICTIM = '''
import sys, time
sys.path.insert(0, {here!r})
import lane_diag
mode = sys.argv[1]
if mode == 'pipe':
    changed = lane_diag.ensure_file_output({folder!r})
    print('hello from the lane', flush=True)
    lane_diag.append_line({folder!r}, 'redirected ' + ','.join(changed))
    sys.exit(0)
d = lane_diag.Diag({folder!r}).install(witness={witness!r})
d.crumb('step of set_a__abc__human_male__a [submit: waiting for the model URL] hold')
d._heart_at = 0
d.heartbeat('1 tab(s)')
print('ready', flush=True)
if mode == 'clean':
    d.finish('nothing queued')
    sys.exit(0)
if mode == 'raise':
    raise RuntimeError('boom in the lane')
if mode == 'segv':
    import ctypes, faulthandler
    ctypes.windll.kernel32.SetErrorMode(0x8003)      # no crash dialog
    faulthandler._sigsegv()
time.sleep(120)
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / 'hyper3d_lane'
        self.folder.mkdir()
        self.script = Path(self.temp.name) / 'victim.py'

    def victim(self, mode, witness=True, **popen):
        self.script.write_text(VICTIM.format(here=str(HERE), folder=str(self.folder), witness=witness), encoding='utf-8')
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', str(self.script), mode], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, **popen)
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()

    def ready(self, proc):
        self.assertEqual(proc.stdout.readline().strip(), 'ready', proc.stderr.read() if proc.poll() is not None else '')

    def log(self):
        try:
            return (self.folder / lane_diag.EXIT_LOG).read_text(encoding='utf-8')
        except OSError:
            return ''

    def wait_log(self, text, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if text in self.log():
                return self.log()
            time.sleep(0.1)
        self.fail(f'{text!r} never appeared in {lane_diag.EXIT_LOG}:\n{self.log()}')


class HookTests(Base):
    def test_a_normal_end_leaves_start_heart_and_exit_lines(self):
        proc = self.victim('clean', witness=False)
        self.assertEqual(proc.wait(30), 0, proc.stderr.read())
        log = self.log()
        for word in (f'pid {proc.pid} START', 'faulthandler', 'atexit', f'pid {proc.pid} HEART', '"threads"',
                     f'pid {proc.pid} EXIT normal end: nothing queued'):
            self.assertIn(word, log)
        crumb = (self.folder / lane_diag.CRUMB).read_text(encoding='utf-8').strip()
        self.assertIn(f'pid {proc.pid} step of set_a__abc__human_male__a [submit: waiting for the model URL] hold', crumb)
        self.assertIn(f'pid {proc.pid} lane started', (self.folder / lane_diag.FAULT_LOG).read_text(encoding='utf-8'))

    def test_an_uncaught_exception_is_in_the_exit_log_with_its_traceback(self):
        proc = self.victim('raise', witness=False)
        self.assertEqual(proc.wait(30), 1)
        log = self.log()
        self.assertIn(f'pid {proc.pid} EXCEPTION uncaught: RuntimeError', log)
        self.assertIn('RuntimeError: boom in the lane', log)
        self.assertIn('victim.py', log)                                   # the traceback, not only the message
        self.assertIn(f'pid {proc.pid} EXIT after the exception above', log)

    def test_the_crumb_is_one_record_overwritten_in_place(self):
        diag = lane_diag.Diag(self.folder)
        diag.crumb('a long first step ' + 'x' * 900)
        diag.crumb('second')
        data = (self.folder / lane_diag.CRUMB).read_bytes()
        os.close(diag._crumb_fd)
        self.assertEqual(len(data), lane_diag.CRUMB_BYTES)
        self.assertTrue(data.decode().strip().endswith(' second'))

    def test_the_heart_line_is_rate_limited_and_counts_are_numbers(self):
        diag = lane_diag.Diag(self.folder)
        diag.heartbeat('first')
        diag.heartbeat('second')                                          # within HEART_EVERY_S: not written
        log = self.log()
        self.assertEqual((log.count(' HEART '), 'second' in log), (1, False))
        counts = lane_diag.process_counts()
        self.assertIsInstance(counts['threads'], int)
        if WINDOWS:
            self.assertGreater(counts['rss_mb'], 1)
            self.assertGreater(counts['handles'], 1)

    def test_a_note_never_raises_when_the_folder_cannot_be_written(self):
        blocker = Path(self.temp.name) / 'a_file'
        blocker.write_text('x')
        diag = lane_diag.Diag(blocker / 'below_a_file')
        self.assertFalse(diag.note('lost'))
        diag.crumb('lost')
        diag.heartbeat('lost')
        diag.say('lost')

    def test_a_pipe_as_stdout_is_replaced_by_the_lane_log(self):
        proc = self.victim('pipe')
        out, err = proc.communicate(timeout=30)
        self.assertEqual((proc.returncode, out), (0, ''), err)            # nothing went into the pipe
        self.assertIn('hello from the lane', (self.folder / 'lane.log').read_text(encoding='utf-8'))
        self.assertIn('redirected stdout,stderr', self.log())

    def test_a_file_as_stdout_is_left_alone(self):
        self.script.write_text(VICTIM.format(here=str(HERE), folder=str(self.folder), witness=False), encoding='utf-8')
        own = Path(self.temp.name) / 'own.log'
        with open(own, 'ab') as handle:                                   # = lane_client.spawn
            code = subprocess.call([sys.executable, '-X', 'utf8', str(self.script), 'pipe'], stdout=handle, stderr=subprocess.STDOUT)
        self.assertEqual(code, 0)
        self.assertIn('hello from the lane', own.read_text(encoding='utf-8'))
        self.assertFalse((self.folder / 'lane.log').exists())
        self.assertIn('redirected \n', self.log())

    @unittest.skipUnless(WINDOWS, 'Ctrl+Break is a Windows console event')
    def test_ctrl_break_is_logged_and_ends_the_lane_through_its_shutdown(self):
        proc = self.victim('sleep', witness=False, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.ready(proc)
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        except OSError as exc:
            self.skipTest(f'this test process has no console to send Ctrl+Break through ({exc})')
        try:
            code = proc.wait(20)
        except subprocess.TimeoutExpired:
            self.skipTest('Ctrl+Break did not reach the child (no shared console)')
        log = self.log()
        self.assertEqual(code, 128 + signal.SIGBREAK)                     # SystemExit from the handler, not the silent 0xC000013A
        self.assertIn(f'pid {proc.pid} SIGNAL SIGBREAK', log)
        self.assertIn('It interrupted:', log)
        self.assertIn(f'pid {proc.pid} CONSOLE CTRL_BREAK_EVENT (1)', log)


@unittest.skipUnless(WINDOWS, 'the witness reads Windows exit codes')
class WitnessTests(Base):
    def status(self, pid, browser):
        lc.write_json(self.folder / 'status.json', {'pid': pid, 'state': 'running', 'updated': lc.stamp(), 'tabs': [{}, {}],
                                                    'proc': {'rss_mb': 200.5, 'handles': 400, 'browser': browser}})

    def test_a_lane_killed_from_outside_leaves_its_exit_code_its_last_step_and_the_browser_state(self):
        bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])       # "geckodriver": outlives the lane
        self.addCleanup(self.reap, bystander)
        proc = self.victim('sleep')
        self.ready(proc)
        self.wait_log(f'WITNESS watching lane {proc.pid} (parent {os.getpid()})')
        self.status(proc.pid, {'geckodriver': bystander.pid, 'firefox': 4_000_000})
        proc.kill()                                                       # TerminateProcess(.., 1): no last word
        log = self.wait_log('last counts:')
        self.assertIn(f'WITNESS lane {proc.pid} ENDED at ', log)
        self.assertIn('with exit code 1 (0x00000001)', log)
        self.assertIn('its own last word: NONE', log)
        self.assertIn(f'pid {proc.pid} step of set_a__abc__human_male__a [submit: waiting for the model URL] hold', log.split('ENDED')[1])
        self.assertIn(f'parent {os.getpid()}: still running', log)
        self.assertIn('"geckodriver": "running"', log)
        self.assertIn('"firefox": "gone"', log)
        self.assertIn('2 tab(s)', log)
        self.assertIn('"rss_mb": 200.5', log)
        self.assertIn(f'pid {proc.pid} HEART', log.split('last counts:')[1])
        self.assertNotIn(f'pid {proc.pid} EXIT', log)

    def test_a_psutil_style_kill_is_told_from_a_plain_one(self):
        import ctypes
        proc = self.victim('sleep')
        self.ready(proc)
        self.wait_log(f'WITNESS watching lane {proc.pid}')
        handle = ctypes.windll.kernel32.OpenProcess(0x0001, False, proc.pid)                       # PROCESS_TERMINATE
        self.assertTrue(ctypes.windll.kernel32.TerminateProcess(handle, 15))                       # = psutil kill() / terminate()
        ctypes.windll.kernel32.CloseHandle(handle)
        log = self.wait_log('last counts:')
        self.assertIn('with exit code 15 (0x0000000F): killed from outside by psutil', log)

    def test_a_normal_end_is_witnessed_with_the_lanes_own_last_word(self):
        proc = self.victim('clean')
        self.assertEqual(proc.wait(30), 0)
        log = self.wait_log('last counts:')
        self.assertIn(f'WITNESS lane {proc.pid} ENDED', log)
        self.assertIn('with exit code 0 (0x00000000): a normal end', log)
        self.assertIn(f'its own last word: ', log)
        self.assertIn('EXIT normal end: nothing queued', log.split('its own last word:')[1].splitlines()[0])
        self.assertIn('last status.json: not this lane', log)

    def test_a_native_crash_leaves_the_python_stack_and_the_crash_code(self):
        proc = self.victim('segv')
        proc.wait(30)
        log = self.wait_log('last counts:')
        self.assertIn("with exit code 3 (0x00000003): the C runtime ended it", log)       # raise(SIGSEGV) ends with the CRT's code 3
        fault = (self.folder / lane_diag.FAULT_LOG).read_text(encoding='utf-8')
        self.assertIn("Segmentation fault", fault)
        self.assertIn('victim.py', fault)                                 # the Python stack at the crash

    def test_a_kill_of_the_whole_process_tree_does_not_take_the_witness_along(self):
        """taskkill /T (and psutil's children(recursive=True)) walk the parent links: the witness has none to the lane."""
        proc = self.victim('sleep')
        self.ready(proc)
        self.wait_log(f'WITNESS watching lane {proc.pid}')
        done = subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        log = self.wait_log('last counts:')
        self.assertIn(f'WITNESS lane {proc.pid} ENDED', log)
        self.assertIn('with exit code 1 (0x00000001)', log)
        self.assertIn('its own last word: NONE', log)

    def test_the_signal_handler_logs_the_stack_and_ends_the_lane_through_its_shutdown(self):
        diag = lane_diag.Diag(self.folder)
        with self.assertRaises(SystemExit) as caught:
            diag._on_signal(signal.SIGTERM, sys._getframe())
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        with self.assertRaises(KeyboardInterrupt):
            diag._on_signal(signal.SIGINT, None)
        log = self.log()
        self.assertIn('SIGNAL SIGTERM', log)
        self.assertIn('test_the_signal_handler_logs_the_stack', log)             # the stack it interrupted
        self.assertIn('SIGNAL SIGINT', log)

    def test_a_process_that_is_already_gone_is_reported_not_watched(self):
        self.assertIsNone(lane_diag.witness(4_000_000, 0, self.folder))
        self.assertIn('WITNESS could not open the lane process 4000000', self.log())

    def test_the_exit_codes_are_named(self):
        self.assertIn('STATUS_CONTROL_C_EXIT', lane_diag.describe_exit(0xC000013A))
        self.assertIn('STATUS_CONTROL_C_EXIT', lane_diag.describe_exit(-1073741510))               # the same code, signed
        self.assertIn('no known meaning', lane_diag.describe_exit(77))
        self.assertIn('unknown', lane_diag.describe_exit(None))


class RealLaneStartTests(Base):
    """`lane.py run` started exactly as the convert worker starts it (lane_client.spawn: detached, stdout / stderr appended to
    lane.log), on a temp root with NO request: it opens no window, leaves after IDLE_EXIT_S and must leave the whole trace."""

    def test_an_idle_lane_started_by_the_workers_spawn_leaves_the_whole_trace(self):
        root = Path(self.temp.name) / 'root'
        folder = lc.lane_dir(root)
        lc.requests_dir(root).mkdir(parents=True)
        pid = lc.spawn(sys.executable, root, env=dict(os.environ))
        deadline = time.monotonic() + 90
        text = ''
        while time.monotonic() < deadline:
            try:
                text = (folder / lane_diag.EXIT_LOG).read_text(encoding='utf-8')
            except OSError:
                text = ''
            if ' EXIT ' in text and (not WINDOWS or 'last counts:' in text):
                break
            time.sleep(0.5)
        lane_log = (folder / 'lane.log').read_text(encoding='utf-8')
        self.assertIn('LANE started (pid ', lane_log)
        self.assertIn('LANE leaving: nothing queued', lane_log)
        self.assertNotIn('Traceback', lane_log)
        self.assertIn(' START parent ', text)
        self.assertIn('stdout file', text)
        self.assertIn(' EXIT normal end: nothing queued', text)
        status = json.loads(lc.status_path(root).read_text(encoding='utf-8'))
        self.assertEqual((status['state'], status['window'], status['tabs']), ('stopped', False, []))
        self.assertIn('threads', status['proc'])
        self.assertEqual(status['proc']['browser'], {})
        self.assertIn('left: nothing queued', (folder / lane_diag.CRUMB).read_text(encoding='utf-8'))
        self.assertFalse(lc.lane_alive(root))
        if WINDOWS:
            self.assertIn('with exit code 0 (0x00000000): a normal end', text)
            self.assertIsInstance(status['proc']['witness'], int)
        self.assertIsInstance(pid, int)


if __name__ == '__main__':
    unittest.main()
