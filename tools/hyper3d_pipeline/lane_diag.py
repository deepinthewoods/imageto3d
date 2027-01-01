"""Exit diagnostics of the Hyper3D multi-tab lane (LANE.md, "When a lane dies"). stdlib only; nothing here touches a record,
a request, a lock or the browser, so it is safe beside the paid path: it only writes its own files under
`<root>/.codex_jobs/_batch/hyper3d_lane/`:

  lane_exit.log    one line per event of every lane process: START, HEART (memory / handles every few minutes), SIGNAL, CONSOLE
                   (Windows console control events), EXCEPTION + traceback, EXIT (the lane's own last word), and the WITNESS
                   block (below). Written through its own handle, opened and closed per line, never through stdout: a lane whose
                   stdout / stderr broke still leaves its trace here.
  lane_fault.log   faulthandler's output: the Python stack of every thread when the interpreter dies of a native fault (access
                   violation, stack overflow, abort), which never reaches lane.log by itself.
  lane_last.txt    ONE line, overwritten before every step: what the lane was doing last (which tab, which phase).

The witness (Windows): the lane starts `lane_diag.py witness` as a detached process outside its own console, process group and
(when the job allows it) job. It holds a handle to the lane process and to the lane's parent (the venv launcher), waits for the
lane to end and then writes what the dead process cannot: the exact time, the EXIT CODE and what it means, whether the launcher
went first, whether geckodriver / Firefox were still running, the lane's last step and its last memory / handle counts. A lane
that was killed from outside (TerminateProcess, a job object, a closed console) has no last word of its own; its exit code is
the evidence. The witness is started through a helper that exits at once, so it is nobody's child: a kill of the lane's process
tree (taskkill /T, psutil children(recursive=True)) does not find it. A death with NO witness block at all therefore means the
witness itself was picked out and killed, or the machine went down.
"""
import argparse
import atexit
import faulthandler
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

EXIT_LOG = 'lane_exit.log'
FAULT_LOG = 'lane_fault.log'
CRUMB = 'lane_last.txt'
CRUMB_BYTES = 400            # the crumb file is one fixed-size record, rewritten in place
HEART_EVERY_S = 300          # a HEART line (memory, handles, tabs) at most this often
PARENT_WAIT_S = 5            # after the lane ended the witness waits this long for the launcher to end too

CONSOLE_EVENTS = {0: 'CTRL_C_EVENT', 1: 'CTRL_BREAK_EVENT', 2: 'CTRL_CLOSE_EVENT', 5: 'CTRL_LOGOFF_EVENT', 6: 'CTRL_SHUTDOWN_EVENT'}
EXIT_CODES = {
    0: 'a normal end',
    1: 'exit 1: an uncaught Python exception, OR killed from outside with exit code 1 (taskkill /F, TerminateJobObject(.., 1), '
       'Task Manager). No EXIT / EXCEPTION line of the lane above = it was killed',
    3: 'the C runtime ended it (abort(), or a fatal signal raised in native code): a native crash, see lane_fault.log',
    15: 'killed from outside by psutil terminate() / kill() or os.kill(pid, SIGTERM) (TerminateProcess with code 15)',
    0xC000013A: 'STATUS_CONTROL_C_EXIT: Ctrl+C / Ctrl+Break reached its console, or its console was closed',
    0xC0000005: 'STATUS_ACCESS_VIOLATION: a native crash (see lane_fault.log)',
    0xC00000FD: 'STATUS_STACK_OVERFLOW: a native crash (see lane_fault.log)',
    0xC0000409: 'STATUS_STACK_BUFFER_OVERRUN / fail-fast abort (see lane_fault.log)',
    0xC0000374: 'STATUS_HEAP_CORRUPTION: a native crash',
    0xC0000017: 'STATUS_NO_MEMORY',
    0xC000012D: 'STATUS_COMMITMENT_LIMIT: the system ran out of commit (memory)',
    0xC0000142: 'STATUS_DLL_INIT_FAILED (session ending / desktop heap)',
    0x40010004: 'DBG_TERMINATE_PROCESS: ended by the system (logoff / shutdown)',
}
STILL_ACTIVE = 259


def stamp(at=None):
    at = time.time() if at is None else at
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(at)) + f'.{int(at * 1000) % 1000:03d}'


def describe_exit(code):
    if code is None:
        return 'unknown (the exit code could not be read)'
    return f'{code} (0x{code & 0xFFFFFFFF:08X}): ' + EXIT_CODES.get(code & 0xFFFFFFFF, 'no known meaning; a code a caller of TerminateProcess chose, or sys.exit')


def append_line(folder, text):
    """Append to lane_exit.log through a handle of its own (opened and closed here). Never raises."""
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        fd = os.open(str(Path(folder) / EXIT_LOG), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        try:
            os.write(fd, (text.rstrip('\n') + '\n').encode('utf-8', 'replace'))
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def output_is_file(stream):
    """The stream writes to a regular file or a console (not a pipe, not closed, not missing)."""
    try:
        mode = os.fstat(stream.fileno()).st_mode
    except (AttributeError, OSError, ValueError):
        return False
    return stat.S_ISREG(mode) or stat.S_ISCHR(mode)


def ensure_file_output(folder):
    """stdout / stderr that are pipes (a reader that goes away breaks every print; one that stops reading blocks it), closed or
    missing are pointed at lane.log. A file or a console is left alone. Returns the names that were redirected."""
    changed = []
    for name, fd in (('stdout', 1), ('stderr', 2)):
        if output_is_file(getattr(sys, name, None)):
            continue
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            log = open(Path(folder) / 'lane.log', 'a', encoding='utf-8', errors='replace', buffering=1)
        except OSError:
            continue
        try:
            os.dup2(log.fileno(), fd)       # the C level and anything that inherits the standard handles, too
        except OSError:
            pass
        setattr(sys, name, log)
        changed.append(name)
    return changed


def process_counts():
    """{rss_mb, peak_rss_mb, commit_mb, handles, threads} of this process; a value that cannot be read is left out."""
    out = {'threads': threading.active_count()}
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD), ('PeakWorkingSetSize', ctypes.c_size_t),
                            ('WorkingSetSize', ctypes.c_size_t), ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                            ('QuotaPagedPoolUsage', ctypes.c_size_t), ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                            ('QuotaNonPagedPoolUsage', ctypes.c_size_t), ('PagefileUsage', ctypes.c_size_t),
                            ('PeakPagefileUsage', ctypes.c_size_t)]
            k = ctypes.WinDLL('kernel32', use_last_error=True)
            k.GetCurrentProcess.restype = wintypes.HANDLE
            k.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            k.K32GetProcessMemoryInfo.restype = wintypes.BOOL
            k.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k.GetProcessHandleCount.restype = wintypes.BOOL
            me, info, handles = k.GetCurrentProcess(), Counters(), wintypes.DWORD()
            info.cb = ctypes.sizeof(info)
            if k.K32GetProcessMemoryInfo(me, ctypes.byref(info), info.cb):
                out.update(rss_mb=round(info.WorkingSetSize / 2 ** 20, 1), peak_rss_mb=round(info.PeakWorkingSetSize / 2 ** 20, 1),
                           commit_mb=round(info.PagefileUsage / 2 ** 20, 1))
            if k.GetProcessHandleCount(me, ctypes.byref(handles)):
                out['handles'] = int(handles.value)
        except Exception:   # noqa: BLE001  diagnostics never fail the lane
            pass
    else:
        try:
            import resource
            out['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
            out['handles'] = len(os.listdir('/proc/self/fd'))
        except Exception:   # noqa: BLE001
            pass
    return out


class Diag:
    """The lane process's side. Every method is safe to call at any time and never raises."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.started = time.time()
        self.reason = None                # set by finish(): the lane's normal end
        self.failed = False
        self.witness_pid = None
        self._fault = self._crumb_fd = self._console_handler = None
        self._heart_at = 0.0
        self._installed = []

    # -- writing
    def note(self, text):
        return append_line(self.folder, f'{stamp()} pid {os.getpid()} {text}')

    def say(self, text):
        """note + stdout (lane.log), each on its own: a broken stdout does not lose the note."""
        self.note(text)
        try:
            print(f'{time.strftime("%m-%d %H:%M:%S")} {text}', flush=True)
        except (OSError, ValueError):
            pass

    def crumb(self, text):
        """What the lane is about to do, overwritten in place (one fixed-size record): the witness reads it after a death."""
        try:
            if self._crumb_fd is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                self._crumb_fd = os.open(str(self.folder / CRUMB), os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o666)
            line = f'{stamp()} pid {os.getpid()} {text}'.encode('utf-8', 'replace')[:CRUMB_BYTES - 1]
            os.lseek(self._crumb_fd, 0, os.SEEK_SET)
            os.write(self._crumb_fd, line.ljust(CRUMB_BYTES - 1) + b'\n')
        except OSError:
            pass

    def heartbeat(self, text=''):
        """A HEART line (memory, handles, threads + `text`) at most every HEART_EVERY_S seconds."""
        if time.time() - self._heart_at < HEART_EVERY_S:
            return
        self._heart_at = time.time()
        self.note(f'HEART up {int(time.time() - self.started)} s {json.dumps(process_counts(), sort_keys=True)} {text}'.rstrip())

    # -- hooks
    def install(self, witness=True):
        self._guard('faulthandler', self._install_faulthandler)
        self._guard('signals', self._install_signals)
        self._guard('console', self._install_console_handler)
        self._guard('excepthook', self._install_excepthooks)
        self._guard('atexit', lambda: atexit.register(self._atexit) and True)
        if witness:
            self._guard('witness', self._start_witness)
        self.note(f'START parent {os.getppid()} python {sys.executable} hooks [{", ".join(self._installed)}] '
                  f'stdout {"file" if output_is_file(sys.stdout) else "NOT a file"} {json.dumps(process_counts(), sort_keys=True)}')
        return self

    def _guard(self, name, action):
        try:
            result = action()
            self._installed.append(name if result in (None, True) else f'{name}={result}')
        except Exception as exc:   # noqa: BLE001  a hook that cannot be installed is reported, the lane runs without it
            self._installed.append(f'{name} FAILED ({type(exc).__name__}: {exc})')

    def _install_faulthandler(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self._fault = open(self.folder / FAULT_LOG, 'a', encoding='utf-8', errors='replace', buffering=1)
        self._fault.write(f'=== {stamp()} pid {os.getpid()} lane started; a traceback below this line is this process\n')
        self._fault.flush()
        faulthandler.enable(file=self._fault, all_threads=True)

    def _install_signals(self):
        """SIGTERM / SIGBREAK / SIGINT are logged with the stack they interrupted, then end the lane through its normal
        shutdown (KeyboardInterrupt for SIGINT as before; SystemExit for the others, where the default is to die at once,
        on Windows without a word)."""
        names = []
        for name in ('SIGINT', 'SIGTERM', 'SIGBREAK', 'SIGHUP'):
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                signal.signal(number, self._on_signal)
                names.append(name)
            except (OSError, ValueError, RuntimeError):
                continue
        return '+'.join(names) if names else False

    def _on_signal(self, number, frame):
        try:
            name = signal.Signals(number).name
        except ValueError:
            name = str(number)
        stack = ''.join(traceback.format_stack(frame)[-8:]) if frame is not None else ''
        self.say(f'SIGNAL {name} ({number}) received; the lane shuts down. It interrupted:\n{stack}'.rstrip())
        if number == getattr(signal, 'SIGINT', None):
            raise KeyboardInterrupt
        raise SystemExit(128 + int(number))

    def _install_console_handler(self):
        """Windows: log every console control event (close / logoff / shutdown never become a Python signal). The handler
        only writes a line and returns FALSE, so the next handler (Python's for Ctrl+C / Ctrl+Break, else the default) decides
        as before."""
        if os.name != 'nt':
            return False
        import ctypes
        from ctypes import wintypes
        kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def handler(event):
            append_line(self.folder, f'{stamp()} pid {os.getpid()} CONSOLE {CONSOLE_EVENTS.get(event, "event")} ({event}) '
                                     f'reached this process')
            return False
        self._console_handler = kind(handler)     # kept alive for the life of the process
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.SetConsoleCtrlHandler.argtypes = [kind, wintypes.BOOL]
        k.SetConsoleCtrlHandler.restype = wintypes.BOOL
        if not k.SetConsoleCtrlHandler(self._console_handler, True):
            raise OSError(f'SetConsoleCtrlHandler failed (WinError {ctypes.get_last_error()})')

    def _install_excepthooks(self):
        before = sys.excepthook

        def hook(kind, value, trace):
            self.exception('uncaught', (kind, value, trace))
            try:
                before(kind, value, trace)
            except Exception:   # noqa: BLE001  (stderr is gone)
                pass
        sys.excepthook = hook
        thread_before = threading.excepthook

        def thread_hook(args):
            self.exception(f'uncaught in thread {getattr(args.thread, "name", "?")}', (args.exc_type, args.exc_value, args.exc_traceback))
            try:
                thread_before(args)
            except Exception:   # noqa: BLE001
                pass
        threading.excepthook = thread_hook

    def _start_witness(self):
        if os.name != 'nt':
            return False
        self.witness_pid = start_witness(self.folder, os.getpid(), os.getppid())
        return self.witness_pid

    def _atexit(self):
        if self.reason is not None:
            self.note(f'EXIT normal end: {self.reason}')
        elif self.failed:
            self.note('EXIT after the exception above')
        else:
            self.note('EXIT the interpreter is exiting without the lane\'s normal end (sys.exit / an exception outside run)')

    # -- the lane's own last words
    def exception(self, where, info=None):
        self.failed = True
        kind, value, trace = info or sys.exc_info()
        text = ''.join(traceback.format_exception(kind, value, trace)).rstrip()
        self.note(f'EXCEPTION {where}: {getattr(kind, "__name__", kind)}\n{text}')

    def finish(self, reason):
        self.reason = reason or 'the lane left'


# --------------------------------------------------------------------------- the witness (Windows)

def _detached(command, folder, stdout=subprocess.DEVNULL):
    """Popen with its own hidden console (a console event that kills the lane does not reach it, and Windows Terminal never
    opens a visible tab), in its own process group and, when the caller's job allows it, outside that job."""
    env = {k: v for k, v in os.environ.items() if k != '__PYVENV_LAUNCHER__'}
    base = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    breakaway = getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x01000000)
    last = None
    for flags in (base | breakaway, base):
        try:
            return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL,
                                    close_fds=True, env=env, cwd=str(folder), creationflags=flags)
        except OSError as exc:      # the job does not allow a breakaway: start it inside the job
            last = exc
    raise last


def witness_command(folder, pid, parent):
    python = getattr(sys, '_base_executable', None) or sys.executable
    return [str(python), '-I', '-X', 'utf8', str(Path(__file__).resolve()), 'witness', '--pid', str(pid),
            '--parent', str(parent), '--dir', str(folder)]


def start_witness(folder, pid, parent, wait=20):
    """Start the witness of the process `pid` and return the witness's pid. It is started by a helper (`--detach`) that prints
    the witness's pid and exits at once: the witness's parent is gone, so nothing that kills the lane's process TREE finds it."""
    helper = _detached(witness_command(folder, pid, parent) + ['--detach'], folder, stdout=subprocess.PIPE)
    try:
        out, _ = helper.communicate(timeout=wait)
    except subprocess.TimeoutExpired:
        helper.kill()
        helper.communicate()
        raise OSError('the witness helper did not answer') from None
    text = out.decode('ascii', 'replace').strip()
    if not text.isdigit():
        raise OSError(f'the witness helper answered {text!r} (exit {helper.returncode})')
    return int(text)


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.WaitForSingleObject.restype, k.WaitForSingleObject.argtypes = wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]
    k.GetExitCodeProcess.restype, k.GetExitCodeProcess.argtypes = wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.restype, k.CloseHandle.argtypes = wintypes.BOOL, [wintypes.HANDLE]
    return k


SYNCHRONIZE, QUERY_LIMITED = 0x00100000, 0x1000


def _exit_code(k, handle):
    from ctypes import byref, wintypes
    code = wintypes.DWORD()
    return int(code.value) if handle and k.GetExitCodeProcess(handle, byref(code)) else None


def _state(k, pid):
    """'running', 'exited <code>' or 'gone' for a pid looked at now."""
    handle = k.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, int(pid))
    if not handle:
        return 'gone'
    try:
        code = _exit_code(k, handle)
        return 'running' if code == STILL_ACTIVE and k.WaitForSingleObject(handle, 0) != 0 else f'exited {describe_exit(code)}'
    finally:
        k.CloseHandle(handle)


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def witness(pid, parent, folder, poll_ms=1000):
    """Wait for the lane process `pid` to end and write the WITNESS block. Returns the lane's exit code (None: not watched)."""
    folder = Path(folder)

    def note(text):
        append_line(folder, f'{stamp()} witness {os.getpid()} {text}')
    if os.name != 'nt':
        note(f'WITNESS not available on this system (lane {pid})')
        return None
    k = _kernel32()
    lane = k.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, int(pid))
    if not lane:
        note(f'WITNESS could not open the lane process {pid}; nothing is watched')
        return None
    launcher = k.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, int(parent)) if parent else None
    note(f'WITNESS watching lane {pid} (parent {parent}{"" if launcher else ", not opened"})')
    parent_first = None
    while k.WaitForSingleObject(lane, poll_ms) != 0:
        if launcher and parent_first is None and k.WaitForSingleObject(launcher, 0) == 0:
            parent_first = time.time()        # the launcher ended while the lane still ran
    died = time.time()
    code = _exit_code(k, lane)
    status = _read_json(folder / 'status.json') or {}
    mine = status.get('pid') == int(pid)
    browser = (status.get('proc') or {}).get('browser') or {} if mine else {}
    seen = {name: _state(k, value) for name, value in browser.items() if isinstance(value, int)}      # at once: before they follow
    parent_text = 'not watched'
    if launcher:
        ended = k.WaitForSingleObject(launcher, PARENT_WAIT_S * 1000) == 0
        parent_text = (f'ended {describe_exit(_exit_code(k, launcher))}'
                       + (f', BEFORE the lane (seen {stamp(parent_first)})' if parent_first else ', with or after the lane')
                       if ended else f'still running {PARENT_WAIT_S} s later')
    later = {name: _state(k, value) for name, value in browser.items() if isinstance(value, int)}
    try:
        crumb = (folder / CRUMB).read_bytes().decode('utf-8', 'replace').strip()
    except OSError:
        crumb = ''
    try:
        log = (folder / EXIT_LOG).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        log = []
    own = [line for line in log if f' pid {int(pid)} ' in line]
    last_word = next((line for line in reversed(own) if ' EXIT ' in line or ' EXCEPTION ' in line or ' SIGNAL ' in line
                      or ' CONSOLE ' in line), None)
    heart = next((line for line in reversed(own) if ' HEART ' in line or ' START ' in line), None)
    lines = [f'WITNESS lane {pid} ENDED at {stamp(died)} with exit code {describe_exit(code)}',
             f'    its own last word: {last_word or "NONE (no EXIT, EXCEPTION, SIGNAL or CONSOLE line): it did not end by itself"}',
             f'    its last step ({CRUMB}): {crumb or "none"}' + ('' if f'pid {int(pid)} ' in crumb else ' [another process wrote this]' if crumb else ''),
             f'    parent {parent}: {parent_text}',
             f'    browser at the death: {json.dumps(seen, sort_keys=True) if seen else "no pids in status.json"}'
             + (f'; {PARENT_WAIT_S} s later: {json.dumps(later, sort_keys=True)}' if later else ''),
             f'    last status.json: {"updated " + str(status.get("updated")) + ", state " + str(status.get("state")) + ", " + str(len(status.get("tabs") or [])) + " tab(s), proc " + json.dumps(status.get("proc"), sort_keys=True) if mine else "not this lane (pid " + str(status.get("pid")) + ")"}',
             f'    last counts: {heart or "none"}']
    note('\n'.join(lines))
    k.CloseHandle(lane)
    if launcher:
        k.CloseHandle(launcher)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('witness',))
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--parent', type=int, default=0)
    parser.add_argument('--dir', required=True)
    parser.add_argument('--detach', action='store_true', help='start the witness as a process of its own, print its pid, exit')
    args = parser.parse_args(argv)
    if args.detach:
        print(_detached(witness_command(args.dir, args.pid, args.parent), args.dir).pid, flush=True)
        return 0
    try:
        witness(args.pid, args.parent, args.dir)
    except Exception:   # noqa: BLE001  the witness has no output of its own: its failure goes to the log it writes
        append_line(args.dir, f'{stamp()} witness {os.getpid()} WITNESS failed:\n{traceback.format_exc().rstrip()}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
