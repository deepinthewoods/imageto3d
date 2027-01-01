"""Every external command of the pixal3d_colab backend (rclone, the Colab CLI and its ssh) behind one small class.

`Transport` is the only place that starts `rclone` or `colab`; colab_backend.py and colab_manager.py take one as an
argument, so the tests pass a fake with the same methods (test_colab_pipeline.FakeTransport). Every call has a timeout and
kills the whole process tree when it expires; a failure is a TransportError (never a hang, never a partial answer).

Remote paths are RELATIVE to the queue base `<remote>:<remote_root>[/ns/<namespace>]` (`queue/pending/<qid>/READY`,
`workers/<vm>.json`); the build cache lives at `<remote>:<remote_root>/cache/` whatever the namespace is.
"""
import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

RCLONE_FLAGS = ['--low-level-retries', '10', '--timeout', '60s', '--contimeout', '20s', '-q']
NO_TRASH = ['--drive-use-trash=false']   # deletes are final: 50 MB GLBs would otherwise pile up in the Drive trash for 30 days
NOT_FOUND = ('directory not found', 'object not found', 'not found', "couldn't find", 'no such file')


class TransportError(Exception):
    """An external command failed, timed out or could not be started."""


def kill_tree(proc):
    """Kill `proc` and its children (the `colab` and `rclone` launchers on Windows are shims that start the real program)."""
    try:
        import psutil
        children = psutil.Process(proc.pid).children(recursive=True)
    except Exception:  # noqa: BLE001
        children = []
    for child in children:
        try:
            child.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run(command, timeout, data=None):
    """(returncode, stdout, stderr) as text; TransportError on timeout or when the program cannot be started."""
    env = dict(os.environ, NO_COLOR='1', PYTHONIOENCODING='utf-8', PYTHONUTF8='1', TERM='dumb', MSYS_NO_PATHCONV='1')
    if os.name == 'nt':
        # `colab ssh` starts `ssh` with a ProxyCommand that is a Windows path. Started from Git Bash, PATH finds Git's ssh first,
        # which runs the ProxyCommand through $SHELL (bash) and loses the backslashes ("exec: C:Users...python.exe: not found").
        # Windows' own OpenSSH goes first and SHELL is dropped, whatever shell started the manager.
        openssh = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'OpenSSH')
        env['PATH'] = openssh + os.pathsep + env.get('PATH', '')
        env.pop('SHELL', None)
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as error:
        raise TransportError(f'cannot start {command[0]}: {error}') from None
    try:
        out, err = proc.communicate(data.encode('utf-8') if isinstance(data, str) else data, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        raise TransportError(f'{Path(command[0]).name} {command[1] if len(command) > 1 else ""} timed out after {timeout} s') from None
    return proc.returncode, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')


def tail(text, lines=3, width=300):
    rows = [row.strip() for row in re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text or '').splitlines() if row.strip()]
    return ' | '.join(rows[-lines:])[-width:]


def heredoc(path, text, mode=None):
    """bash lines that write `text` to `path` on the VM (base64, so quoting and line endings cannot break it)."""
    body = base64.b64encode(text.replace('\r\n', '\n').encode('utf-8')).decode('ascii')
    wrapped = '\n'.join(body[i:i + 76] for i in range(0, len(body), 76))
    out = f"mkdir -p \"$(dirname '{path}')\"\nbase64 -d > '{path}' <<'P3DC_EOF'\n{wrapped}\nP3DC_EOF\n"
    return out + (f"chmod {mode} '{path}'\n" if mode else '')


class Transport:
    def __init__(self, config):
        self.config = config
        self.rclone_exe = shutil.which(config.get('rclone', 'rclone')) or config.get('rclone', 'rclone')
        self.colab_exe = shutil.which(config.get('colab', 'colab')) or config.get('colab', 'colab')
        self.key = os.path.expanduser(config.get('ssh_key', '~/.ssh/colab_ed25519'))
        self.remote = f'{config["rclone_remote"]}:{config["remote_root"].strip("/")}'
        namespace = config.get('namespace')
        self.base = self.remote + (f'/ns/{namespace}' if namespace else '')
        self.prefix = config.get('session_prefix', 'p3dc-')

    # ------------------------------------------------------------------ rclone
    def path(self, rel):
        return f'{self.base}/{rel}' if rel else self.base

    def cache_path(self, name):
        return f'{self.remote}/cache/{name}'

    def _rclone(self, args, timeout=120, data=None, missing_ok=False):
        # a missing file / folder is an answer, not an error: rclone's whole-command retries would only repeat it
        code, out, err = run([self.rclone_exe, *args, *RCLONE_FLAGS, '--retries', '1' if missing_ok else '3'], timeout, data)
        if code != 0:
            if missing_ok and (code in (3, 4) or any(text in err.lower() for text in NOT_FOUND)):   # 3 / 4: directory / file not found
                return None
            raise TransportError(f'rclone {args[0]} failed (exit {code}): {tail(err) or tail(out)}')
        return out

    def listing(self):
        """[{path, size, modtime}] of every file under queue/ and workers/ (paths relative to the base); [] when nothing exists yet."""
        out = self._rclone(['lsjson', '-R', '--files-only', '--no-mimetype', '--fast-list', self.base,
                            '--include', '/queue/**', '--include', '/workers/**'], timeout=180, missing_ok=True)
        if out is None:
            return []
        try:
            rows = json.loads(out or '[]')
        except ValueError as error:
            raise TransportError(f'rclone lsjson: unreadable answer ({error})') from None
        return [{'path': row['Path'], 'size': row.get('Size', 0), 'modtime': row.get('ModTime')} for row in rows]

    def read_text(self, rel):
        """The file's text, None when it does not exist."""
        return self._rclone(['cat', self.path(rel)], timeout=90, missing_ok=True)

    def write_text(self, rel, text):
        self._rclone(['rcat', self.path(rel)], timeout=120, data=text)

    def upload_dir(self, local, rel, timeout=300):
        self._rclone(['copy', str(local), self.path(rel)], timeout=timeout)

    def download(self, rel, local, bwlimit=None, timeout=1800):
        extra = ['--bwlimit', str(bwlimit)] if bwlimit else []
        self._rclone(['copyto', self.path(rel), str(local), *extra], timeout=timeout)

    def move(self, source, dest):
        self._rclone(['moveto', self.path(source), self.path(dest)], timeout=180)

    def delete_dir(self, rel):
        self._rclone(['purge', self.path(rel), *NO_TRASH], timeout=180, missing_ok=True)

    def delete_file(self, rel):
        self._rclone(['deletefile', self.path(rel), *NO_TRASH], timeout=90, missing_ok=True)

    # pre-uploaded inputs (upload_inputs.py): <remote>:<remote_root>/inputs/<key>/, whatever the namespace is
    def inputs_path(self, key):
        return f'{self.remote}/inputs/{key}'

    def read_inputs_meta(self, key):
        """inputs/<key>/inputs.json as text, None when the module was not pre-uploaded (or not completely)."""
        return self._rclone(['cat', f'{self.inputs_path(key)}/inputs.json'], timeout=90, missing_ok=True)

    def read_inputs_file(self, key, name):
        return self._rclone(['cat', f'{self.inputs_path(key)}/{name}'], timeout=90, missing_ok=True)

    def copy_inputs(self, key, rel, timeout=300):
        """Server-side Drive copy of the pre-uploaded inputs into a queue folder (no bytes pass through this PC)."""
        self._rclone(['copy', self.inputs_path(key), self.path(rel), '--exclude', 'inputs.json'],
                     timeout=timeout)

    def rclone_conf(self):
        """The `[<remote>]` section of the local rclone config (the drive.file token; never logged or printed)."""
        name = self.config['rclone_remote']
        code, out, err = run([self.rclone_exe, 'config', 'show', name], 60)
        if code != 0 or f'[{name}]' not in out:
            raise TransportError(f'rclone config show {name} failed (exit {code}); is the remote configured?')
        return out[out.index(f'[{name}]'):].strip() + '\n'

    def drive_creds_json(self):
        """Extract `{client_id, client_secret, refresh_token}` from the local rclone remote config for pure-Python Drive v3 workers."""
        import configparser  # noqa: PLC0415
        text = self.rclone_conf()
        cp = configparser.ConfigParser()
        cp.read_string(text)
        name = self.config.get('rclone_remote')
        sec = cp[name] if name and name in cp else (cp[cp.sections()[0]] if cp.sections() else None)
        if sec is None or 'token' not in sec:
            return None
        try:
            tok = json.loads(sec['token'])
        except ValueError:
            return None
        if not tok.get('refresh_token') or not sec.get('client_id') or not sec.get('client_secret'):
            return None
        return json.dumps({
            'client_id': sec['client_id'],
            'client_secret': sec['client_secret'],
            'refresh_token': tok['refresh_token'],
        })

    # ------------------------------------------------------------------ colab
    def _colab(self, args, timeout, data=None):
        code, out, err = run([self.colab_exe, *args], timeout, data)
        return code, re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out + ('\n' + err if err else ''))

    def colab_new(self, name, gpu, timeout=420):
        """('ok' | 'capacity' | 'limit' | 'error', text); `limit` = the account has too many runtimes (HTTP 412)."""
        # `gpu` is a GPU type (`L4`, `T4`, `T4-HM`, `A100`, ...), or a CPU runtime: CPU (standard, 2 vCPU) / CPU-HM (`--high-mem`, 8 vCPU, 50 GB)
        if gpu == 'CPU':
            shape = []
        elif gpu == 'CPU-HM':
            shape = ['--high-mem']
        elif isinstance(gpu, str) and gpu.endswith('-HM'):
            shape = ['--gpu', gpu[:-3], '--high-mem']
        else:
            shape = ['--gpu', gpu]
        try:
            code, text = self._colab(['new', '-s', name, *shape], timeout)
        except TransportError as error:
            return 'error', str(error)
        low = text.lower()
        if '412' in low or 'too many' in low or 'precondition' in low:
            return 'limit', tail(text)
        if 'service unavailable' in low or 'no capacity' in low or 'unavailable' in low and 'ready' not in low:
            return 'capacity', tail(text)
        if code == 0 and 'READY' in text:
            return 'ok', tail(text, 1)
        if code == 0 and 'error' not in low and 'not eligible' not in low:
            return 'ok', tail(text, 1)
        return 'error', tail(text)

    def colab_ssh(self, name, script, timeout=120):
        """Run a bash script on the VM (sent on stdin to `bash -s`, so no quoting layer can change it). (exit status, output)."""
        return self._colab(['ssh', '-s', name, '-i', self.key, '--', 'bash', '-s'], timeout, script.replace('\r\n', '\n'))

    def colab_exec(self, name, code, timeout=120, idle=20):
        """Send Python code to the session's Jupyter kernel (`colab exec`, code on stdin). (exit status, output). `idle`: the
        CLI gives up after that many seconds without output; the cell keeps running in the kernel (the CLI only closes its
        websocket), which is how the keepalive cell is left running."""
        return self._colab(['exec', '-s', name, '--timeout', str(idle)], timeout, code.replace('\r\n', '\n'))

    def cli_python(self):
        """The Colab CLI's own interpreter (config `colab_python`, else its uv tool venv; `colab.exe` itself is often a uv shim)."""
        exe = 'python.exe' if os.name == 'nt' else 'python'
        sub = 'Scripts' if os.name == 'nt' else 'bin'
        configured = self.config.get('colab_python')
        if configured:
            return configured
        candidates = [str(Path(self.colab_exe).parent / exe)]           # a real venv install of the CLI
        for base in (os.environ.get('UV_TOOL_DIR'), os.path.join(os.environ.get('APPDATA', ''), 'uv', 'tools'),
                     os.path.expanduser('~/.local/share/uv/tools')):
            if base:
                candidates.append(os.path.join(base, 'google-colab-cli', sub, exe))
        for path in candidates:
            if os.path.isfile(path) and 'google-colab-cli' in path.replace('\\', '/'):
                return path
        raise TransportError('the Colab CLI\'s python was not found (set config "colab_python")')

    def colab_keepalive(self, names, timeout=180):
        """{name: 'ok' | 'gone' | 'error: ...'}: Colab's tunnel keep-alive for each session (colab_keepalive.py, run with the
        CLI's own python, which holds its login and the sessions' endpoints). TransportError when it cannot run at all."""
        if not names:
            return {}
        python = self.cli_python()
        helper = str(Path(__file__).resolve().parent / 'colab_keepalive.py')
        code, out, err = run([python, helper, *names], timeout)
        line = next((row for row in reversed(out.splitlines()) if row.strip().startswith('{')), '')
        try:
            answer = json.loads(line)
        except ValueError:
            raise TransportError(f'colab keep-alive failed (exit {code}): {tail(err) or tail(out)}') from None
        if '_error' in answer:
            raise TransportError(answer['_error'])
        return answer

    def colab_stop(self, name, timeout=120):
        code, text = self._colab(['stop', '-s', name], timeout)
        if code != 0:
            raise TransportError(f'colab stop {name} failed (exit {code}): {tail(text)}')
        return True

    def colab_sessions(self, timeout=90):
        """Names of the active sessions that start with the managed prefix (others are never listed, so never touched)."""
        code, text = self._colab(['sessions'], timeout)
        if code != 0:
            raise TransportError(f'colab sessions failed (exit {code}): {tail(text)}')
        return sorted(set(re.findall(r'(?<![A-Za-z0-9_-])(' + re.escape(self.prefix) + r'[A-Za-z0-9_-]+)', text)))

    def colab_usage(self, timeout=90):
        """{'balance': compute units or None, 'rate': units per hour or None}."""
        code, text = self._colab(['usage'], timeout)
        if code != 0:
            raise TransportError(f'colab usage failed (exit {code}): {tail(text)}')
        balance = re.search(r'balance:\s*([0-9][0-9.,]*)', text, re.I)
        rate = re.search(r'rate:\s*([0-9][0-9.,]*)', text, re.I)
        number = lambda m: float(m.group(1).replace(',', '')) if m else None  # noqa: E731
        return {'balance': number(balance), 'rate': number(rate)}
