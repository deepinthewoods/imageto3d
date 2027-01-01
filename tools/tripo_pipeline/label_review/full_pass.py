"""The whole label review of one app set, automatically, with headless Claude Code judges (user request 2026-11-27).

    python -X utf8 tools/tripo_pipeline/label_review/full_pass.py <set> [--judge-model sonnet] [--judges 4] [--steps body,pads,gloves]
        [--prepare-only] [--apply-only] [--app http://127.0.0.1:8765] [--resume --run-id <id>] [--chain auto|on|off]
        [--units race/module[:lod],race/module[:lod] ...]

Every race of the set, at the LOD the app has selected for each unit (GET /api/v2/item -> units[]; unsaved picks count). Steps:
    body    module `body_armor`, or `outfit` for an outfit (then `--top 60`): run.py per race -> judges write decisions.json ->
            apply.py --apply --mark-partial per folder (the faces of `partial` patches become marks)
    gloves  module `right_gauntlet_boot`: cuff_review.py prepare per race -> judges -> cuff_review.py apply --apply
    pads    armour body_armor only, AFTER the body step was applied: shell_complete.py --sheets -> judges -> shell_complete.py --decisions --apply
After the body step is applied two rules without judges run (each writes only where it finds something; a failure is reported, never fatal):
    left_foot.py    outfits: the anatomical left foot is always bare
    chain_rings.py  chain mail sets (the set id says `chain_mail`; --chain on / off forces it): ring walls green, hole floors blue
Order: prepare body + gloves (Blender renders, one set at a time: a machine-wide prepare lock), judge both, apply both, then pads.
A unit folder without candidates is skipped. Everything is written through the app's /api/v2/label_edits by those scripts (optimistic
concurrency; the user's own edits always win). This script never approves, rejects or changes a LOD pick, and it refuses a set that is
not in the 3D stage (approved / trashed sets), again before the judges start and before anything is applied.
A unit whose selected LOD has KNIFE CUTS (3D Paint, user 2026-12-04) is not reviewed: its saved faces are numbered on the cut mesh and the
review works on the GLB's own faces (summary `cut_units_skipped`; the app refuses such a save with 409 `cuts` anyway).

Judges: `claude -p` (JUDGE_ARGS below; the prompt on stdin, cwd = the repo), about `--per-judge` (3) folders each, at most `--judges`
at once; a folder left without a valid decisions.json is given to one more judge (`--judge-retries`). Prompts: judge_prompts.py.
Outputs under .codex_jobs/label_review/<set>/: `judges/judge_<n>.md` (final reply), `judge_<n>.prompt.md`, `logs/<step>.log` and the
summary `label_review_run.json` (status, step, counts per unit, partials, failures, the judges' notes on problems no patch covered).

--units (user 2026-11-29, the 3D dialog's "Re-review changed LODs") reviews only those units, at the LOD the app has selected for
each now (the `:lod` is what the user saw when asking: a different current LOD is reviewed and noted). The other units, their folders
and their edits are not touched; the pads / left-foot / chain-ring steps run for the named races only. The LOD every unit was last
reviewed at is kept across runs in `label_review_lods.json` (the summary of a run only covers that run's units).

--prepare-only makes the folders and stops (the caller judges them itself); --apply-only applies the folders that have decisions.
--resume (with the --run-id of the earlier run) continues a failed / interrupted run: prepared steps are not prepared again, folders
that already have fresh decisions are not judged again, applied steps are skipped. Without it every run starts fresh: older
decisions.json / applied.json of the folders are set aside as `<name>.prev-<time>.json`.

The LAST stdout line is the verdict `{"status": "ok" | "failed", "error", "summary", "totals"}` (the app's task lane reads it; a
progress line is printed at least once a minute, so the lane never takes a long judging phase for a stall). Exit 0 ok, 1 failed,
2 refused (not in 3D, another pass of the set is running, bad arguments).
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import claim_lock  # noqa: E402  (tools/tripo_pipeline/claim_lock.py: OS byte locks, stdlib only)
import judge_prompts  # noqa: E402

CHAIN_MODES = ('auto', 'on', 'off')


def is_chain_set(set_id: str) -> bool:
    """chain_rings.is_chain_set without importing it (that module needs scipy and the app modules; this script stays stdlib only)."""
    return 'chain_mail' in str(set_id).lower()

APP = os.environ.get('LABEL_REVIEW_APP') or 'http://127.0.0.1:8765'
STEPS = ('body', 'pads', 'gloves')
SUMMARY = 'label_review_run.json'
LODS_FILE = 'label_review_lods.json'      # {"units": {"race/module": {lod, job, at, run_id}}, "modules": [...]}: what each unit was last reviewed at
BODY_MODULES = ('body_armor', 'outfit')
GLOVES_MODULE = 'right_gauntlet_boot'
OUTFIT_TOP = 60
HEARTBEAT_S = 60.0
# the judge command line (the prompt goes to stdin): only the file tools, no prompts, no MCP servers, nothing kept in /resume
JUDGE_TOOLS = 'Read,Write,Glob,Grep'
JUDGE_ARGS = ['-p', '--tools', JUDGE_TOOLS, '--allowedTools', JUDGE_TOOLS, '--permission-mode', 'acceptEdits', '--permission-prompts', 'none',
              '--strict-mcp-config', '--no-session-persistence', '--output-format', 'text']
# Phase-3 interactive v2 judge: Read PNGs + Bash restricted to agent_tool.py
JUDGE_TOOLS_V2 = 'Read,Bash'
JUDGE_ARGS_V2 = ['-p', '--tools', JUDGE_TOOLS_V2, '--allowedTools', JUDGE_TOOLS_V2, '--permission-mode', 'acceptEdits', '--permission-prompts', 'none',
                 '--strict-mcp-config', '--no-session-persistence', '--output-format', 'text']
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class Refused(Exception):
    """The pass may not run (or go on) for this set: exit 2 before anything ran, a failure afterwards."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def stamp() -> str:
    return time.strftime('%Y%m%dT%H%M%S')


def out_root(root: Path = ROOT) -> Path:
    return Path(root) / '.codex_jobs' / 'label_review'


def summary_path(set_id: str, root: Path = ROOT) -> Path:
    return out_root(root) / set_id / SUMMARY


def lods_path(set_id: str, root: Path = ROOT) -> Path:
    return out_root(root) / set_id / LODS_FILE


def reviewed_entries(summary) -> tuple[dict, set]:
    """({"race/module": {lod, job, at, run_id}}, modules) of the body / gloves units a run summary says were reviewed (applied, or skipped
    because the folder had nothing to judge). A unit that failed (prepare / judge / apply) is not reviewed, but its module was run."""
    units: dict = {}
    modules: set = set()
    for rec in (summary.get('units') or {}).values() if isinstance(summary, dict) else []:
        if not isinstance(rec, dict) or rec.get('step') not in ('body', 'gloves') or not rec.get('race') or not rec.get('module'):
            continue
        modules.add(rec['module'])
        if rec.get('lod') and ((rec.get('applied') or {}).get('posted') or rec.get('skipped')):
            at = (rec.get('applied') or {}).get('at') or summary.get('finished') or summary.get('updated')
            units[f"{rec['race']}/{rec['module']}"] = {'lod': rec['lod'], 'job': rec.get('job'), 'at': at, 'run_id': summary.get('run_id')}
    return units, modules


def parse_units(text) -> list[tuple[str, str, str | None]] | None:
    """`race/module[:lod],...` (--units) -> [(race, module, lod | None)]; None for no text, ValueError for a malformed one."""
    if text is None:
        return None
    out = []
    for part in str(text).split(','):
        part = part.strip()
        if not part:
            continue
        head, _, lod = part.partition(':')
        race, _, module = head.partition('/')
        if not race or not module or '/' in module:
            raise ValueError(f'bad unit {part!r} (race/module[:lod])')
        out.append((race, module, lod or None))
    if not out:
        raise ValueError('--units names no unit')
    return out


def read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


def write_atomic(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, indent=1), encoding='utf-8')
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def mtime(path: Path) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


# ------------------------------------------------------------------------------------------------------------------- the app
def fetch_item(set_id: str, app: str = APP) -> dict:
    q = urllib.parse.urlencode({'id': f'set:{set_id}'})
    try:
        with urllib.request.urlopen(f'{app}/api/v2/item?{q}', timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise Refused(f'the app does not know the set {set_id} ({exc.code})') from None
    except (urllib.error.URLError, OSError) as exc:
        raise Refused(f'the app at {app} is not reachable ({exc})') from None


def stage_problem(item: dict) -> str | None:
    """Why the set is not reviewable: only an unapproved set in the 3D stage is (label edits of an approved set are locked)."""
    if not isinstance(item, dict):
        return 'the app gave no item'
    if item.get('stage') != '3d':
        return f"the set is in {item.get('stage') or 'no stage'}, not in 3D"
    if item.get('locked'):
        return 'the set is approved (its LODs and label edits are locked): use Back to 3D first'
    return None


# ------------------------------------------------------------------------------------------------------------------ the folders
CANDIDATES = {'body': 'suspects.json', 'outfit': 'suspects.json', 'gloves': 'candidates.json', 'pads': 'candidates.json'}
STALE = {'body': ('decisions.json', 'applied.json'), 'outfit': ('decisions.json', 'applied.json'), 'gloves': ('decisions.json',),
         'pads': ('decisions.json', 'candidates.json')}


def has_cuts(unit: dict) -> bool:
    """The unit's selected LOD has knife cuts saved with its label edits (`label_edits.<lod>.cuts` of the app's item)."""
    entry = (unit.get('label_edits') or {}).get(unit.get('lod'))
    return bool(isinstance(entry, dict) and entry.get('cuts'))


def body_dir(root: Path, unit: dict) -> Path:
    return out_root(root) / unit['model_set'] / unit['job'] / unit['race'] / unit['module'] / f"lod_{unit['lod']}"


def gloves_dir(root: Path, set_id: str, race: str) -> Path:
    return out_root(root) / set_id / 'gloves_boots' / race


def pads_dir(root: Path, set_id: str) -> Path:
    return out_root(root) / set_id / 'pads'


def has_candidates(kind: str, folder: Path) -> bool:
    """The folder holds something to judge (a prepared folder without candidates is skipped)."""
    folder = Path(folder)
    if kind in ('body', 'outfit'):
        return (folder / 'task.md').is_file() and (folder / 'suspects.json').is_file() and any((folder / 'sheets').glob('*.png'))
    data = read_json(folder / 'candidates.json')
    if not isinstance(data, dict) or not data.get('patches'):
        return False
    return kind == 'pads' or (folder / 'task.md').is_file()


def load_decisions(kind: str, folder: Path):
    """The folder's decisions in the shape its apply step reads, or None (missing / not JSON / another shape)."""
    data = read_json(Path(folder) / 'decisions.json')
    if kind in ('body', 'outfit'):
        if isinstance(data, dict):
            data = data.get('decisions')
        return data if isinstance(data, list) and all(isinstance(d, dict) and 'patch' in d for d in data) else None
    patches = data.get('patches') if isinstance(data, dict) else None
    return patches if isinstance(patches, dict) and all(isinstance(d, dict) for d in patches.values()) else None


def decisions_fresh(kind: str, folder: Path) -> bool:
    """A valid decisions.json that is not older than the candidates it answers."""
    folder = Path(folder)
    made, cand = mtime(folder / 'decisions.json'), mtime(folder / CANDIDATES[kind])
    return made is not None and cand is not None and made >= cand and load_decisions(kind, folder) is not None


def decision_counts(kind: str, folder: Path) -> dict:
    dec = load_decisions(kind, folder)
    if dec is None:
        return {}
    rows = dec if isinstance(dec, list) else dec.values()
    return dict(Counter(str(d.get('decision', '')).lower().split(':')[0].strip() or '?' for d in rows))


def set_aside(kind: str, folder: Path, tag: str) -> list[str]:
    """A fresh run: what an earlier run left in the folder is renamed `<name>.prev-<time>.json` (never deleted)."""
    moved = []
    for name in STALE[kind]:
        src = Path(folder) / name
        if src.is_file():
            dst = src.with_name(f'{src.stem}.prev-{tag}{src.suffix}')
            try:
                os.replace(src, dst)
                moved.append(dst.name)
            except OSError:
                pass
    return moved


# -------------------------------------------------------------------------------------------------------------------- runners
def step_env(app: str) -> dict:
    env = os.environ.copy()
    env.update({'LABEL_REVIEW_APP': app, 'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1'})
    return env


def run_command(argv: list[str], log: Path, app: str, beat=None) -> tuple[int, str]:
    """Run one step script: output appended to `log`; (exit code, this run's output). `beat()` is called about once a minute."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'ab') as handle:
        handle.write(f'--- {time.strftime("%Y-%m-%d %H:%M:%S")} {" ".join(map(str, argv))}\n'.encode('utf-8', 'replace'))
        handle.flush()
        start = handle.tell()
        try:
            proc = subprocess.Popen([str(a) for a in argv], stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(ROOT),
                                    env=step_env(app), creationflags=NO_WINDOW)
        except OSError as exc:
            handle.write(f'could not start: {exc}\n'.encode('utf-8', 'replace'))
            return -1, f'could not start: {exc}'
        last = time.monotonic()
        while True:
            try:
                code = proc.wait(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                if beat and time.monotonic() - last >= HEARTBEAT_S:
                    last = time.monotonic()
                    beat()
    try:
        with open(log, 'rb') as handle:
            handle.seek(start)
            text = handle.read().decode('utf-8', 'replace')
    except OSError:
        text = ''
    return code, text


def find_claude(explicit: str | None = None) -> list[str]:
    """The judge executable as an argv prefix: --claude / LABEL_REVIEW_CLAUDE, else `claude` on PATH, else ~/.local/bin/claude(.exe).
    A `.py` path is run with this Python (tests use a fake judge that way)."""
    path = explicit or os.environ.get('LABEL_REVIEW_CLAUDE') or shutil.which('claude')
    if not path:
        for name in ('claude.exe', 'claude'):
            cand = Path.home() / '.local' / 'bin' / name
            if cand.is_file():
                path = str(cand)
                break
    if not path:
        raise Refused('the `claude` command was not found (PATH, ~/.local/bin; or pass --claude / set LABEL_REVIEW_CLAUDE)')
    return [sys.executable, str(path)] if str(path).lower().endswith('.py') else [str(path)]


JUDGE_EFFORT = os.environ.get('LABEL_REVIEW_EFFORT', 'medium')   # user 2026-11-28: Sonnet judges at medium effort


def judge_argv(model: str, claude: str | None = None, effort: str | None = JUDGE_EFFORT) -> list[str]:
    return find_claude(claude) + ['--model', model] + (['--effort', effort] if effort else []) + JUDGE_ARGS


def claude_judge(prompt: str, argv: list[str], timeout: float, cwd: Path = ROOT) -> tuple[int, str, str]:
    """One headless judge: (exit code, final reply, stderr). The prompt goes to stdin; cwd is the repo."""
    env = os.environ.copy()
    for name in ('CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):          # started from inside a Claude Code session: this is its own session
        env.pop(name, None)
    try:
        proc = subprocess.run(argv, input=prompt, capture_output=True, text=True, encoding='utf-8', errors='replace', cwd=str(cwd),
                              timeout=timeout, env=env, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b'').decode('utf-8', 'replace')
        return -9, out, f'timed out after {int(timeout)} s'
    except OSError as exc:
        return -1, '', f'could not start: {exc}'
    return proc.returncode, proc.stdout or '', proc.stderr or ''


class FileLock:
    """An OS byte lock on a file (released by the OS when the process dies)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, 'a+b')
        if not claim_lock.try_lock(handle):
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        handle, self.handle = self.handle, None
        if handle:
            try:
                claim_lock.release_lock(handle)
            except OSError:
                pass
            handle.close()


# ----------------------------------------------------------------------------------------------------------------------- pass
class FullPass:
    """One run. The three hooks make it testable without Blender, the app or Claude:
    `run(argv, log) -> (exit, output)` a step script, `judge(prompt, n) -> (exit, reply, stderr)` one judge, `item() -> dict` the app's item."""

    def __init__(self, set_id: str, *, root: Path = ROOT, app: str = APP, judge_model: str = 'sonnet', judges: int = 4, per_judge: int = 3,
                 steps=STEPS, prepare_only: bool = False, apply_only: bool = False, run_id: str | None = None, resume: bool = False,
                 judge_retries: int = 1, judge_timeout: float = 60 * 60.0, top: int | None = None, claude: str | None = None,
                 force_stage: bool = False, chain: str = 'auto', only=None, engine: str = 'v1',
                 prepare_on: str = 'local', colab_runtime: str = 'L4,T4,CPU-HM', colab_workers: int = 6,
                 prepare_workers: int = 4,
                 no_claude: bool = False, clean_hems: bool = False,
                 auto_lod: bool = False, yellow_stage: bool = False,
                 run=None, judge=None, item=None, out=None) -> None:
        self.set = set_id
        self.engine = engine if engine in ('v1', 'v2') else 'v1'
        self.prepare_on = prepare_on if prepare_on in ('local', 'colab') else 'local'
        self.colab_runtime = colab_runtime
        self.colab_workers = max(1, int(colab_workers))
        self.prepare_workers = max(1, int(prepare_workers))
        self.no_claude = bool(no_claude)
        self.clean_hems = bool(clean_hems)
        self.auto_lod = bool(auto_lod)
        self.yellow_stage = bool(yellow_stage)
        self.root = Path(root)
        self.app = app
        self.judge_model = judge_model
        self.judges = max(1, int(judges))
        self.per_judge = max(1, int(per_judge))
        self.steps = [s for s in STEPS if s in steps]
        self.prepare_only = prepare_only
        self.apply_only = apply_only
        self.run_id = run_id or f'{set_id}:{stamp()}'
        self.resume = resume
        self.judge_retries = max(0, int(judge_retries))
        self.judge_timeout = judge_timeout
        self.top = top
        self.claude = claude
        self.force_stage = force_stage
        self.chain = chain if chain in CHAIN_MODES else 'auto'
        self.only = [(r, m, lod) for r, m, lod in only] if only else None      # [(race, module, lod the caller saw)] or every unit
        self.all_units: list[dict] = []
        self.out = out or (lambda text: print(text, flush=True))
        self.resumed = False
        self.dir = out_root(self.root) / set_id
        self.py = [sys.executable, '-X', 'utf8']
        self._run = run or (lambda argv, log: run_command(argv, log, self.app, self.beat))
        self._judge = judge
        self._item = item or (lambda: fetch_item(self.set, self.app))
        self.state: dict = {}
        self.units: list[dict] = []
        self.body_module: str | None = None
        self.judge_n = 0
        self.tag = f'{stamp()}-{os.getpid()}-{time.monotonic_ns() % 1000000}'      # this run (set-aside names, the judges of this run)

    # ---------------------------------------------------------------------------------------------------------- state
    def say(self, text: str) -> None:
        self.out(f'[{time.strftime("%H:%M:%S")}] {text}')

    def beat(self) -> None:
        self.say(f'... {self.state.get("step") or "working"}')

    def save(self) -> None:
        self.state['updated'] = now_iso()
        write_atomic(self.dir / SUMMARY, self.state)

    def step(self, text: str) -> None:
        self.state['step'] = text
        self.say(text)
        self.save()

    def fail(self, text: str) -> None:
        if text not in self.state['failures']:
            self.state['failures'].append(text)
        self.say(f'FAILED: {text}')

    def record(self, step: str, race: str, module: str, folder: Path, lod: str | None = None) -> dict:
        """The summary record of a unit folder (kept on a resume while it still names the same folder)."""
        key = f'{step}:{race}/{module}'
        rec = self.state['units'].get(key)
        if rec is None or rec.get('dir') != str(folder):
            rec = self.state['units'][key] = {'step': step, 'race': race, 'module': module, 'dir': str(folder)}
        if lod:
            rec['lod'] = lod
        return rec

    def register(self) -> None:
        """A record for every body / gloves unit of the requested steps (the apply-only mode has no prepare step to make them)."""
        for unit in self.units:
            if 'body' in self.steps and unit['module'] == self.body_module:
                rec = self.record('body', unit['race'], unit['module'], body_dir(self.root, unit), unit['lod'])
                rec.update({'kind': 'outfit' if self.body_module == 'outfit' else 'body', 'job': unit['job']})
            elif 'gloves' in self.steps and unit['module'] == GLOVES_MODULE:
                rec = self.record('gloves', unit['race'], GLOVES_MODULE, gloves_dir(self.root, self.set, unit['race']), unit['lod'])
                rec.update({'kind': 'gloves', 'job': unit['job']})
        live = {(u['race'], u['module']) for u in self.units}
        self.state['units'] = {k: r for k, r in self.state['units'].items() if r['step'] == 'pads' or (r['race'], r['module']) in live}

    def prepared_before(self, rec: dict) -> bool:
        """Resume: this folder was prepared by the earlier run (its decisions, if any, stay valid)."""
        return self.resumed and 'candidates' in rec and not str(rec.get('error') or '').startswith('prepare failed')

    def begin(self) -> None:
        old = read_json(self.dir / SUMMARY)
        resumed = bool(self.resume and isinstance(old, dict) and old.get('run_id') == self.run_id and isinstance(old.get('steps'), dict))
        self.resumed = resumed
        self.state = {'schema': 1, 'set': self.set, 'run_id': self.run_id, 'status': 'running', 'step': 'starting', 'started': now_iso(),
                      'finished': None, 'app': self.app, 'judge_model': self.judge_model, 'judges_at_once': self.judges,
                      'requested_steps': list(self.steps), 'mode': 'prepare-only' if self.prepare_only else 'apply-only' if self.apply_only else 'full',
                      'pid': os.getpid(), 'steps': old['steps'] if resumed else {}, 'units': old.get('units', {}) if resumed else {},
                      'judges': old.get('judges', []) if resumed else [], 'partials': [], 'failures': [], 'judge_notes': [],
                      'totals': {}, 'resumed_from': old.get('started') if resumed else None}
        self.judge_n = max([j.get('n', 0) for j in self.state['judges']] + [0])
        if getattr(self, 'cut_skipped', None):
            self.state['cut_units_skipped'] = list(self.cut_skipped)
        if self.only:
            self.state['only'] = [{'race': r, 'module': m, 'lod': lod} for r, m, lod in self.only]
        if not resumed:
            self.seed_lods(old)
        self.save()

    def seed_lods(self, old) -> None:
        """The summary of an earlier run is about to be replaced: keep the LODs its units were reviewed at (a run of a few units must not
        make the app forget the rest). Only when no cumulative file exists yet."""
        path = lods_path(self.set, self.root)
        if path.is_file() or not isinstance(old, dict):
            return
        units, modules = reviewed_entries(old)
        if modules:
            write_atomic(path, {'schema': 1, 'set': self.set, 'units': units, 'modules': sorted(modules)})

    def record_lods(self) -> None:
        """Merge the units this run reviewed (and their modules) into label_review_lods.json: the app compares them with the LODs now selected."""
        if self.prepare_only:
            return
        units, modules = reviewed_entries(self.state)
        path = lods_path(self.set, self.root)
        old = read_json(path)
        old = old if isinstance(old, dict) else {}
        merged = dict(old.get('units') if isinstance(old.get('units'), dict) else {})
        merged.update(units)
        names = sorted(set(old.get('modules') or []) | modules)
        if units or names:
            write_atomic(path, {'schema': 1, 'set': self.set, 'units': merged, 'modules': names, 'updated': now_iso()})

    def step_state(self, name: str) -> dict:
        return self.state['steps'].setdefault(name, {})

    def check_set(self) -> None:
        if self.force_stage:
            return
        problem = stage_problem(self._item())
        if problem:
            raise Refused(problem)

    # -------------------------------------------------------------------------------------------------------- prepare
    def script(self, name: str) -> str:
        return str(HERE / name)

    def prepare_body(self) -> None:
        st = self.step_state('body')
        kind = 'outfit' if self.body_module == 'outfit' else 'body'
        units = [u for u in self.units if u['module'] == self.body_module]
        top = self.top if self.top is not None else (OUTFIT_TOP if kind == 'outfit' else None)
        for k, unit in enumerate(units, 1):
            folder = body_dir(self.root, unit)
            rec = self.record('body', unit['race'], unit['module'], folder, unit['lod'])
            if self.prepared_before(rec):
                continue
            rec.update({'kind': kind, 'job': unit['job'], 'set_aside': set_aside(kind, folder, self.tag)})
            self.step(f'preparing {k}/{len(units)} (body: {unit["race"]})')
            argv = self.py + [self.script('run.py'), self.set, '--module', unit['module'], '--race', unit['race'], '--app', self.app]
            if top is not None:
                argv += ['--top', str(top)]
            code, text = self._run(argv, self.dir / 'logs' / 'prepare_body.log')
            if code != 0:
                rec['error'] = f'prepare failed (exit {code}): {text.strip()[-300:]}'
                self.fail(f'body {unit["race"]}: {rec["error"]}')
                continue
            rec.pop('error', None)
            for line in text.splitlines():                        # run.py prints one JSON line per unit
                info = read_line_json(line)
                if info and info.get('race') == unit['race']:
                    rec['prepared'] = {k2: info.get(k2) for k2 in ('faces', 'lips_faces', 'patches_found', 'patches_rendered', 'user_edited_faces')}
            rec['candidates'] = has_candidates(kind, folder)
        st['prepared'] = now_iso()
        self.save()

    def prepare_gloves(self) -> None:
        st = self.step_state('gloves')
        units = [u for u in self.units if u['module'] == GLOVES_MODULE]
        for k, unit in enumerate(units, 1):
            folder = gloves_dir(self.root, self.set, unit['race'])
            rec = self.record('gloves', unit['race'], GLOVES_MODULE, folder, unit['lod'])
            if self.prepared_before(rec):
                continue
            rec.update({'kind': 'gloves', 'job': unit['job'], 'set_aside': set_aside('gloves', folder, self.tag)})
            self.step(f'preparing {k}/{len(units)} (gloves / boots: {unit["race"]})')
            code, text = self._run(self.py + [self.script('cuff_review.py'), 'prepare', self.set, '--race', unit['race']],
                                   self.dir / 'logs' / 'prepare_gloves.log')
            if code != 0:
                rec['error'] = f'prepare failed (exit {code}): {text.strip()[-300:]}'
                self.fail(f'gloves {unit["race"]}: {rec["error"]}')
                continue
            rec.pop('error', None)
            rec['candidates'] = has_candidates('gloves', folder)
        st['prepared'] = now_iso()
        self.save()

    def prepare_pads(self) -> None:
        st = self.step_state('pads')
        if st.get('prepared') and self.resumed:
            self.say('pads: already prepared (resume)')
            return
        base = pads_dir(self.root, self.set)
        races = sorted({u['race'] for u in self.units if u['module'] == 'body_armor'})
        for folder in sorted(p for p in base.glob('*') if p.is_dir()) if base.is_dir() else []:
            if not self.only or folder.name in races:             # a units run leaves the other races' pad folders alone
                set_aside('pads', folder, self.tag)
        self.step('pads: preparing')
        argv = self.py + [self.script('shell_complete.py'), self.set, '--sheets', str(base)]
        if self.only:
            for race in races:
                argv += ['--race', race]
        code, text = self._run(argv, self.dir / 'logs' / 'prepare_pads.log')
        if code != 0:
            st['error'] = f'prepare failed (exit {code}): {text.strip()[-300:]}'
            self.fail(f'pads: {st["error"]}')
            return
        st.pop('error', None)
        st['prepared'] = now_iso()
        self.save()

    def pad_folders(self) -> list[Path]:
        base = pads_dir(self.root, self.set)
        races = {u['race'] for u in self.units if u['module'] == 'body_armor'}
        return [p for p in sorted(base.glob('*')) if p.is_dir() and p.name in races and has_candidates('pads', p)] if base.is_dir() else []

    # ---------------------------------------------------------------------------------------------------------- judges
    def work_of(self, step: str) -> list[tuple[str, Path]]:
        """(kind, folder) of the step's folders that have candidates."""
        if step == 'pads':
            return [('pads', p) for p in self.pad_folders()]
        out = []
        for rec in self.state['units'].values():
            if rec['step'] == step and not str(rec.get('error') or '').startswith('prepare failed') and has_candidates(rec['kind'], Path(rec['dir'])):
                out.append((rec['kind'], Path(rec['dir'])))
        return out

    def run_judges(self, work: list[tuple[str, Path]], label: str) -> list[tuple[str, Path]]:
        """Judge the folders of `work` that have no fresh decisions yet; returns the ones still without after the retries."""
        pending = [w for w in work if not decisions_fresh(*w)]
        if self._judge is None and pending:
            argv = judge_argv(self.judge_model, self.claude)          # (Refused when there is no claude: before any judge starts)
            self._judge = lambda prompt, n: claude_judge(prompt, argv, self.judge_timeout, self.root)
        for round_no in range(1 + self.judge_retries):
            if not pending:
                break
            batches = []
            for kind in judge_prompts.KINDS:
                dirs = [d for k, d in pending if k == kind]
                batches += [(kind, dirs[i:i + self.per_judge]) for i in range(0, len(dirs), self.per_judge)]
            done = 0
            self.step(f'{label}judging 0/{len(batches)}' + (' (retry)' if round_no else ''))
            with ThreadPoolExecutor(max_workers=self.judges) as pool:
                futures = {}
                for kind, dirs in batches:
                    self.judge_n += 1
                    futures[pool.submit(self.one_judge, self.judge_n, kind, dirs, round_no)] = self.judge_n
                waiting = set(futures)
                while waiting:
                    finished, waiting = wait(waiting, timeout=HEARTBEAT_S, return_when=FIRST_COMPLETED)
                    if not finished:
                        self.beat()
                    for future in finished:
                        done += 1
                        self.state['judges'].append(future.result())
                        self.step(f'{label}judging {done}/{len(batches)}' + (' (retry)' if round_no else ''))
            pending = [w for w in pending if not decisions_fresh(*w)]
        return pending

    def one_judge(self, n: int, kind: str, dirs: list[Path], round_no: int) -> dict:
        """Worker thread: one judge over `dirs`. Its files go to <set>/judges/; nothing of `self.state` is touched here."""
        jdir = self.dir / 'judges'
        jdir.mkdir(parents=True, exist_ok=True)
        prompt = judge_prompts.build(kind, dirs, self.root)
        (jdir / f'judge_{n}.prompt.md').write_text(prompt, encoding='utf-8')
        started = time.time()
        try:
            code, reply, err = self._judge(prompt, n)
        except Exception as exc:  # noqa: BLE001  (one judge never stops the pass)
            code, reply, err = -1, '', f'{type(exc).__name__}: {exc}'
        seconds = round(time.time() - started, 1)
        head = (f'<!-- label review judge {n} ({kind}, {self.judge_model}) of run {self.run_id}; exit {code}; {seconds} s; '
                f'folders: {", ".join(d.as_posix() for d in dirs)} -->\n\n')
        (jdir / f'judge_{n}.md').write_text(head + (reply or '(no reply)') + '\n', encoding='utf-8')
        if err.strip():
            (jdir / f'judge_{n}.err.log').write_text(err, encoding='utf-8')
        missing = [d.as_posix() for d in dirs if not decisions_fresh(kind, d)]
        return {'n': n, 'kind': kind, 'round': round_no, 'dirs': [d.as_posix() for d in dirs], 'exit': code, 'seconds': seconds,
                'reply': str(jdir / f'judge_{n}.md'), 'no_decisions': missing, 'error': err.strip()[-300:] if code != 0 else None,
                'uncovered': judge_prompts.uncovered(reply), 'run': self.tag}

    # ----------------------------------------------------------------------------------------------------------- apply
    def apply_body(self) -> None:
        st = self.step_state('body')
        recs = [r for r in self.state['units'].values() if r['step'] == 'body']
        for rec in recs:
            folder, kind = Path(rec['dir']), rec['kind']
            rec['decisions'] = decision_counts(kind, folder)
            rec.pop('skipped', None)
            if str(rec.get('error') or '').startswith('prepare failed'):
                self.fail(f'body {rec["race"]}: {rec["error"]}')
                continue
            if not has_candidates(kind, folder):
                rec.pop('error', None)
                rec['skipped'] = 'no candidates'
                continue
            if not decisions_fresh(kind, folder):
                rec['error'] = 'not judged: no valid decisions.json'
                self.fail(f'body {rec["race"]}: {rec["error"]}')
                continue
            old = read_json(folder / 'applied.json')
            if isinstance(old, dict) and old.get('posted') and (mtime(folder / 'applied.json') or 0) >= (mtime(folder / 'decisions.json') or 0):
                self.say(f'body {rec["race"]}: already applied')
            else:
                code, text = self._run(self.py + [self.script('apply.py'), str(folder), '--apply', '--mark-partial', '--app', self.app],
                                       self.dir / 'logs' / 'apply_body.log')
                if code != 0:
                    rec['error'] = f'apply refused (exit {code}): {text.strip()[-300:]}'
                    self.fail(f'body {rec["race"]}: {rec["error"]}')
                    continue
            rec.pop('error', None)
            done = read_json(folder / 'applied.json') or {}
            rec['applied'] = {k: done.get(k) for k in ('posted', 'at', 'faces_in_edits', 'lips_applied', 'lips_reverted', 'agent_changed_faces',
                                                       'agent_changed_patches', 'marked', 'user_edited_faces')}
            rec['partial'] = [{'patch': p.get('patch'), 'faces': len(p.get('faces') or []), 'reason': p.get('reason', '')}
                              for p in done.get('partial') or []]
        if not any(r.get('error') for r in recs):
            st['applied'] = now_iso()
        self.save()

    def apply_gloves(self) -> None:
        st = self.step_state('gloves')
        recs = [r for r in self.state['units'].values() if r['step'] == 'gloves']
        todo = []
        for rec in recs:
            folder = Path(rec['dir'])
            rec['decisions'] = decision_counts('gloves', folder)
            rec.pop('skipped', None)
            if str(rec.get('error') or '').startswith('prepare failed'):
                self.fail(f'gloves {rec["race"]}: {rec["error"]}')
            elif not has_candidates('gloves', folder):
                rec.pop('error', None)
                rec['skipped'] = 'no candidates'
            elif not decisions_fresh('gloves', folder):
                rec['error'] = 'not judged: no valid decisions.json'
                self.fail(f'gloves {rec["race"]}: {rec["error"]}')
            elif not rec.get('applied'):
                todo.append(rec)
        if todo:
            argv = self.py + [self.script('cuff_review.py'), 'apply', self.set, '--apply']
            for rec in todo:
                argv += ['--race', rec['race']]
            started = time.time()
            code, text = self._run(argv, self.dir / 'logs' / 'apply_gloves.log')
            if code != 0:
                for rec in todo:
                    rec['error'] = f'apply failed (exit {code}): {text.strip()[-300:]}'
                self.fail(f'gloves: apply failed (exit {code}): {text.strip()[-300:]}')
            else:
                log_path = self.dir / 'gloves_boots' / 'applied.json'
                log = read_json(log_path) or {}
                fresh = (mtime(log_path) or 0) >= started - 2
                written = {e.get('race'): len(e.get('faces') or {}) for e in (log.get('lods') or []) if isinstance(e, dict)} if fresh else {}
                for rec in todo:
                    line = next((ln for ln in text.splitlines() if ln.startswith(f'{rec["race"]}:')), '')
                    if 'skipped' in line:                              # e.g. "the LOD or its edits changed since prepare, skipped"
                        rec['error'] = line.split(':', 1)[1].strip()
                        self.fail(f'gloves {rec["race"]}: {rec["error"]}')
                    else:
                        rec.pop('error', None)
                        rec['applied'] = {'posted': True, 'at': now_iso(), 'faces_written': written.get(rec['race'], 0)}
        if not any(r.get('error') for r in recs):
            st['applied'] = now_iso()
        self.save()

    def apply_pads(self) -> None:
        st = self.step_state('pads')
        base = pads_dir(self.root, self.set)
        folders = self.pad_folders()
        judged = [p for p in folders if decisions_fresh('pads', p)]
        for folder in folders:
            rec = self.record('pads', folder.name, 'body_armor', folder)
            rec.update({'kind': 'pads', 'decisions': decision_counts('pads', folder)})
            if folder not in judged:
                rec['error'] = 'not judged: no valid decisions.json'
                self.fail(f'pads {folder.name}: {rec["error"]}')
        if judged and not st.get('applied'):
            argv = self.py + [self.script('shell_complete.py'), self.set, '--decisions', str(base), '--apply']
            for folder in judged:
                argv += ['--race', folder.name]
            started = time.time()
            code, text = self._run(argv, self.dir / 'logs' / 'apply_pads.log')
            if code != 0:
                st['error'] = f'apply failed (exit {code}): {text.strip()[-300:]}'
                self.fail(f'pads: {st["error"]}')
                self.save()
                return
            st.pop('error', None)
            log_path = out_root(self.root) / self.set / 'shell_complete_pads.json'
            log = read_json(log_path) if (mtime(log_path) or 0) >= started - 2 else None
            written = {e.get('race'): e for e in ((log or {}).get('lods') or []) if isinstance(e, dict)}
            for folder in judged:
                rec = self.state['units'][f'pads:{folder.name}/body_armor']
                entry = written.get(folder.name) or {}
                rec.pop('error', None)
                rec['applied'] = {'posted': True, 'at': now_iso(), 'faces_written': len(entry.get('faces') or {}), 'pad_role': entry.get('pad_role')}
        if not any(r.get('error') for r in self.state['units'].values() if r['step'] == 'pads') and not st.get('error'):
            st['applied'] = now_iso()
        self.save()

    # ------------------------------------------------------------------------------------------------------------- run
    def plan(self) -> None:
        item = self._item()
        problem = None if self.force_stage else stage_problem(item)
        if problem:
            raise Refused(problem)
        self.units = [u for u in item.get('units') or [] if u.get('status') == 'reduced' and u.get('lod') and u.get('model_set') and u.get('job')]
        # knife cuts (user 2026-12-04): the saved faces of a cut LOD are numbered on its cut mesh, the review works on the GLB's own faces
        # (and the app refuses its saves there). Such a unit is left out, with a line in the log and the summary.
        cut = [u for u in self.units if has_cuts(u)]
        if cut:
            self.units = [u for u in self.units if not has_cuts(u)]
            self.cut_skipped = [f"{u['race']}/{u['module']} {u['lod']}" for u in cut]       # (into the summary by begin())
            self.say('not reviewed (the LOD has knife cuts, the label review works on the uncut faces): ' + ', '.join(self.cut_skipped))
            if not self.units:
                raise Refused('nothing to review: every unit has knife cuts at its selected LOD (the label review works on the uncut faces)')
        self.all_units = list(self.units)
        if self.only:
            wanted = {(r, m): lod for r, m, lod in self.only}
            self.units = [u for u in self.units if (u['race'], u['module']) in wanted]
            if not self.units:
                if any((u['race'], u['module']) in wanted for u in cut):
                    raise Refused('nothing to review: the requested units have knife cuts at their selected LOD (the label review works on the uncut faces)')
                raise Refused('nothing to review: none of the requested units is a reduced unit with a selected LOD')
            for u in self.units:
                asked = wanted[(u['race'], u['module'])]
                if asked not in (None, u['lod']):
                    self.say(f"{u['race']}/{u['module']}: the LOD is {u['lod']} now (asked for {asked}): reviewing {u['lod']}")
        modules = {u['module'] for u in self.units}
        self.body_module = next((m for m in BODY_MODULES if m in modules), None)
        steps = []
        for step in self.steps:
            if step == 'body' and self.body_module:
                steps.append(step)
            elif step == 'pads' and 'body_armor' in modules:
                steps.append(step)
            elif step == 'gloves' and GLOVES_MODULE in modules:
                steps.append(step)
        self.steps = steps
        if not steps:
            raise Refused('nothing to review: no reduced unit of the requested steps')

    def judge_and_apply(self, steps: list[str], label: str = '') -> None:
        """The judge + apply half of `steps` (already prepared)."""
        work = [w for s in steps for w in self.work_of(s)]
        if not self.apply_only:
            self.check_set()
            left = self.run_judges(work, label)
            for kind, folder in left:
                self.say(f'no decisions for {folder}')
        self.check_set()
        self.step(f'{label}applying')
        for name in steps:
            {'body': self.apply_body, 'gloves': self.apply_gloves, 'pads': self.apply_pads}[name]()

    def run(self) -> dict:
        set_lock = FileLock(self.dir / 'label_review_run.lock')
        if not set_lock.acquire():
            raise Refused(f'another label review pass of {self.set} is running')
        try:
            if self.auto_lod and not self.only and not self.prepare_only and not self.apply_only:
                self.run_auto_lod()
            self.plan()
            self.begin()
            try:
                self.register()
                self.work()
                if self.yellow_stage and not self.prepare_only:
                    self.run_yellow_stage()
            except Refused as exc:                                 # the set left the 3D stage while the pass ran
                self.fail(f'stopped: {exc}; nothing more was written')
            except Exception as exc:  # noqa: BLE001  (the summary is written on every path)
                self.fail(f'{type(exc).__name__}: {exc}')
            return self.finish()
        finally:
            set_lock.release()

    def run_auto_lod(self) -> None:
        """Stage 1 (--auto-lod, user 2026-12-16): automatic 0p4c vs 0p2c LOD selection based on yellow detail before plan/prepare (non-fatal)."""
        script = self.script('yellow_review.py')
        argv = self.py + [script, self.set, '--pick-lod', '--no-yellow', '--apply', '--app', self.app, '--root', str(self.root)]
        self.say('stage 1: selecting 0p4c vs 0p2c based on yellow detail')
        code, text = self._run(argv, self.dir / 'logs' / 'yellow_lod.log')
        tail = text.strip().splitlines()[-1] if text.strip() else f'exit {code}'
        self.say(f'auto lod: {tail[:300]}')

    def run_yellow_stage(self) -> None:
        """Stage 2 (--yellow-stage, user 2026-12-16): dedicated yellow button/stud/bleed cleanup pass after normal label review (non-fatal)."""
        st = self.step_state('yellow_stage')
        if self.resumed and st.get('applied'):
            return
        self.step('yellow stage: refining buttons/studs & bleed')
        script = self.script('yellow_review.py')
        argv = self.py + [script, self.set, '--apply', '--app', self.app, '--root', str(self.root), '--workers', '3']
        if self.only:
            races = sorted({u['race'] for u in self.units})
            if races:
                argv += ['--races'] + races
        code, text = self._run(argv, self.dir / 'logs' / 'yellow_stage.log')
        tail = text.strip().splitlines()[-1] if text.strip() else f'exit {code}'
        self.say(f'yellow stage: {tail[:300]}')
        if code == 0:
            st['applied'] = now_iso()
            st['summary'] = tail[:300]
            self.save()

    def run_clean_hems(self) -> None:
        """Optional pre-pass (--clean-hems): run tools/preview/v2/clean_hems.py on the set at its selected LODs before prepare/judging (non-fatal)."""
        st = self.step_state('clean_hems')
        if st.get('applied') and self.resumed:
            return
        self.check_set()
        self.step('clean hems')
        script = self.root / 'tools' / 'preview' / 'v2' / 'clean_hems.py'
        py = self.py
        try:
            import portable
            for cand in portable.venv_python_candidates():
                if Path(cand).is_file():
                    py = [str(cand), '-X', 'utf8']
                    break
        except Exception:
            pass
        code, text = self._run(py + [str(script), self.set], self.dir / 'logs' / 'clean_hems.log')
        tail = text.strip().splitlines()[-1] if text.strip() else f'exit {code}'
        self.say(f'clean hems: {tail}')
        if code == 0:
            st['applied'] = now_iso()
            st['summary'] = tail[:300]
            self.save()

    def work(self) -> None:
        if self.engine == 'v2':
            self.work_v2()
            # Run clean_hems AFTER GNN v2 (2026-12-16): never lock pre-GNN clean_hems edits as
            # protected user edits before GNN v2 + geo_prepass run; skip on unit-subset runs.
            if self.clean_hems and not self.apply_only and not self.only:
                self.run_clean_hems()
            return
        if self.clean_hems and not self.apply_only and not self.only:
            self.run_clean_hems()
        first = [s for s in self.steps if s in ('body', 'gloves')]
        first = [s for s in first if not (self.resumed and self.step_state(s).get('applied'))]
        pads = 'pads' in self.steps and not (self.resumed and self.step_state('pads').get('applied'))
        if not self.apply_only:
            with self.prepare_lock():
                for name in first:
                    {'body': self.prepare_body, 'gloves': self.prepare_gloves}[name]()
                if pads and self.prepare_only:
                    self.prepare_pads()
        if self.prepare_only:
            self.state['to_judge'] = [{'kind': k, 'dir': str(d)} for s in self.steps for k, d in self.work_of(s)]
            return
        if first:
            self.judge_and_apply(first)
            if 'body' in first and not self.prepare_only and self.body_module == 'outfit':
                # outfits: the anatomical left foot is always bare (AGENTS.md; left_foot.py, 2026-11-28); a no-op for armour sets
                foot = self.py + [self.script('left_foot.py'), self.set, '--apply', '--app', self.app]
                if self.only:
                    for race in sorted({u['race'] for u in self.units if u['module'] == 'outfit'}):
                        foot += ['--race', race]
                code, text = self._run(foot, self.dir / 'logs' / 'left_foot.log')
                self.say(f'left foot: {text.strip().splitlines()[-1] if text.strip() else "exit " + str(code)}')
            if 'body' in first and self.body_module == 'body_armor' and self.chain_wanted():
                self.chain_rings()
        if pads:
            if 'body' in first and not self.step_state('body').get('applied'):
                self.fail('pads: skipped, the body step was not applied completely (the pads build on its labels)')
                return
            if not self.apply_only:
                self.check_set()
                with self.prepare_lock():
                    self.prepare_pads()
            if not self.step_state('pads').get('error'):
                self.judge_and_apply(['pads'], 'pads: ')

    def chain_wanted(self) -> bool:
        return self.chain == 'on' or (self.chain == 'auto' and is_chain_set(self.set))

    def chain_rings(self) -> None:
        """Chain mail: the ring walls take the ring colour (chain_rings.py; user 2026-11-28, automatic since 2026-11-29: the user kept
        99.6% of what its hand runs wrote on chain_mail_05). After the body step, on its labels, before the pads; only when the body
        step was applied completely, and never fatal: the judges' work stands without it."""
        st = self.step_state('chain_rings')
        if st.get('applied') and self.resumed:
            return
        if not self.step_state('body').get('applied'):
            self.say('chain rings: skipped, the body step was not applied completely')
            return
        self.check_set()
        self.step('chain rings')
        argv = self.py + [self.script('chain_rings.py'), self.set]
        if self.only:                                          # the races this run did not review keep their labels
            mine = {u['race'] for u in self.units if u['module'] == 'body_armor'}
            rest = sorted({u['race'] for u in self.all_units if u['module'] == 'body_armor'} - mine)
            if rest:
                argv += ['--exclude', *rest]
        code, text = self._run(argv + ['--apply', '--app', self.app], self.dir / 'logs' / 'chain_rings.log')
        rows = [r for r in (read_line_json(line) for line in text.splitlines()) if r and 'to_green' in r]
        st['faces'] = sum(int(r.get('to_green') or 0) for r in rows if r.get('posted') is True)
        st['skipped'] = [f"{r.get('race')}: {r.get('posted')}" for r in rows if isinstance(r.get('posted'), str)]
        if code != 0:
            st['error'] = f'exit {code}: {text.strip()[-300:]}'
            self.say(f'chain rings: failed ({st["error"]}); the judged labels stand')
        else:
            st.pop('error', None)
            st['applied'] = now_iso()
            self.say(f'chain rings: {st["faces"]} ring wall faces set to the ring colour on '
                     f'{sum(1 for r in rows if r.get("posted") is True)} unit(s)')
        self.save()

    def work_v2(self) -> None:
        """Phase-3 interactive v2 review: 1 set_design pass -> Mesh-GNN + 3-panel init per unit ->
        1 focused tool-using Claude agent per unit -> apply.py --v2 --apply."""
        design_path = self.dir / 'set_design.json'
        if not self.apply_only and not (self.resumed and design_path.is_file()):
            self.step('v2: set design spec' + (' (no Claude)' if self.no_claude else ''))
            sd_argv = self.py + [self.script('set_design.py'), self.set, '--model', self.judge_model, '--out', str(design_path)]
            if self.no_claude:
                sd_argv.append('--no-llm')
            self._run(sd_argv, self.dir / 'logs' / 'set_design.log')
        v2_dirs: list[tuple[dict, Path]] = []
        for u in self.units:
            wdir = out_root(self.root) / u['model_set'] / u['job'] / u['race'] / u['module'] / f"lod_{u['lod']}" / 'v2_work'
            v2_dirs.append((u, wdir))
            step_key = 'gloves' if u['module'] == GLOVES_MODULE else 'body'
            rec = self.record(step_key, u['race'], u['module'], wdir, u['lod'])
            rec.update({'kind': 'v2', 'job': u['job']})
        if not self.apply_only:
            # Phase-4 cross-race canonical consensus per module (read-only across all races of this set)
            cr_priors: dict[tuple[str, str], Path] = {}
            try:
                import common as _C
                import cross_race as _CR
                import numpy as _np
                by_mod: dict[str, dict[str, _C.Lod]] = {}
                for u in self.units:
                    md = self.root / 'models' / u['model_set'] / u['job'] / u['race'] / u['module']
                    if (md / 'reduced' / f"lod_error_{u['lod']}.glb").is_file():
                        by_mod.setdefault(u['module'], {})[u['race']] = _C.Lod(md, u['lod'])
                cr_dir = self.dir / 'cross_race'
                cr_dir.mkdir(parents=True, exist_ok=True)
                for mod_name, lods_map in by_mod.items():
                    if len(lods_map) < 2:
                        continue
                    cons = _CR.consensus_for_set(lods_map)
                    for r_name, rec_c in cons.items():
                        p_npz = cr_dir / f'{r_name}__{mod_name}.npz'
                        _np.savez_compressed(p_npz, prior=rec_c['prior'], outlier_score=rec_c['outlier_score'])
                        cr_priors[(r_name, mod_name)] = p_npz
            except Exception as exc:  # noqa: BLE001 - optional enrichment, never fatal
                self.say(f'v2 cross-race consensus skipped: {exc}')
            todo_prep = [(u, wdir) for u, wdir in v2_dirs if not (self.resumed and (wdir / 'draft.json').is_file())]
            if todo_prep and self.prepare_on == 'colab' and not self.no_claude:
                self.step(f'v2 preparing {len(todo_prep)} units on Colab ({self.colab_runtime}, {self.colab_workers} workers)')
                m_path = self.dir / 'colab_prep_manifest.json'
                m_data = {
                    'set': self.set,
                    'set_design': str(design_path) if design_path.is_file() else None,
                    'cross_race': {f'{r}/{m}': str(p) for (r, m), p in cr_priors.items()},
                    'units': [{**u, 'work_dir': str(wdir)} for u, wdir in todo_prep],
                }
                write_atomic(m_path, m_data)
                argv = self.py + [self.script('colab_runner.py'), 'prepare-v2', str(m_path),
                                  '--runtime', self.colab_runtime, '--workers', str(self.colab_workers)]
                if self.top:
                    argv += ['--top', str(self.top)]
                code, text = self._run(argv, self.dir / 'logs' / 'prepare_v2_colab.log')
                if code != 0:
                    self.fail(f'v2 colab prepare failed (exit {code}): {text.strip()[-300:]}')
            elif todo_prep:
                def _prep_argv(u: dict, wdir: Path) -> list[str]:
                    md = self.root / 'models' / u['model_set'] / u['job'] / u['race'] / u['module']
                    argv = self.py + [self.script('agent_tool.py'), 'init', str(md), '--lod', u['lod'], '--work', str(wdir)]
                    if self.no_claude:
                        argv.append('--no-render')
                    if design_path.is_file():
                        argv += ['--set-design', str(design_path)]
                    if (u['race'], u['module']) in cr_priors:
                        argv += ['--cross-race-prior', str(cr_priors[(u['race'], u['module'])])]
                    if self.top:
                        argv += ['--top', str(self.top)]
                    return argv

                label_p = 'auto' if self.no_claude else 'preparing'
                workers = min(self.prepare_workers, len(todo_prep))
                with self.prepare_lock():
                    if workers <= 1:
                        for k, (u, wdir) in enumerate(todo_prep, 1):
                            self.step(f'v2 {label_p} {k}/{len(todo_prep)} ({u["race"]}/{u["module"]})')
                            code, text = self._run(_prep_argv(u, wdir), self.dir / 'logs' / 'prepare_v2.log')
                            if code != 0:
                                self.fail(f'v2 init {u["race"]}/{u["module"]}: exit {code}: {text.strip()[-200:]}')
                    else:
                        self.step(f'v2 {label_p} 0/{len(todo_prep)} ({workers} parallel)')
                        done_p = 0
                        with ThreadPoolExecutor(max_workers=workers) as pool:
                            futs = {
                                pool.submit(
                                    self._run,
                                    _prep_argv(u, wdir),
                                    self.dir / 'logs' / f'prepare_v2_{u["race"]}_{u["module"]}.log',
                                ): (u, wdir)
                                for u, wdir in todo_prep
                            }
                            waiting = set(futs)
                            while waiting:
                                finished, waiting = wait(waiting, timeout=HEARTBEAT_S, return_when=FIRST_COMPLETED)
                                if not finished:
                                    self.say(f'... v2 {label_p} {done_p}/{len(todo_prep)}')
                                    continue
                                for fut in finished:
                                    u, _wdir = futs[fut]
                                    done_p += 1
                                    try:
                                        code, text = fut.result()
                                    except Exception as exc:  # noqa: BLE001
                                        code, text = -1, f'{type(exc).__name__}: {exc}'
                                    if code != 0:
                                        self.fail(f'v2 init {u["race"]}/{u["module"]}: exit {code}: {text.strip()[-200:]}')
                                    self.step(f'v2 {label_p} {done_p}/{len(todo_prep)} ({u["race"]}/{u["module"]})')
            if self.no_claude:
                for k, (u, wdir) in enumerate(v2_dirs, 1):
                    if not (wdir / 'draft.json').is_file() or (self.resumed and (wdir / 'decisions_v2.json').is_file()):
                        continue
                    self.step(f'v2 auto {k}/{len(v2_dirs)} ({u["race"]}/{u["module"]})')
                    code2, text2 = self._run(self.py + [self.script('agent_tool.py'), 'auto_apply', '--work', str(wdir)],
                                             self.dir / 'logs' / 'auto_apply_v2.log')
                    if code2 != 0:
                        self.fail(f'v2 auto_apply {u["race"]}/{u["module"]}: exit {code2}: {text2.strip()[-200:]}')
            if self.prepare_only:
                return
            self.check_set()
            pending = [] if self.no_claude else [(u, w) for u, w in v2_dirs if (w / 'draft.json').is_file() and not (w / 'decisions_v2.json').is_file()]
            if pending:
                argv_v2 = find_claude(self.claude) + ['--model', self.judge_model] + (['--effort', JUDGE_EFFORT] if JUDGE_EFFORT else []) + JUDGE_ARGS_V2
                runner = self._judge or (lambda prompt, n: claude_judge(prompt, argv_v2, self.judge_timeout, self.root))
                self.step(f'v2 judging 0/{len(pending)}')
                done = 0
                with ThreadPoolExecutor(max_workers=self.judges) as pool:
                    futs = {}
                    for u, wdir in pending:
                        self.judge_n += 1
                        prompt = judge_prompts.build_v2(wdir, self.root)
                        jdir = self.dir / 'judges'
                        jdir.mkdir(parents=True, exist_ok=True)
                        (jdir / f'judge_{self.judge_n}.prompt.md').write_text(prompt, encoding='utf-8')
                        futs[pool.submit(runner, prompt, self.judge_n)] = (self.judge_n, u, wdir)
                    waiting = set(futs)
                    while waiting:
                        finished, waiting = wait(waiting, timeout=HEARTBEAT_S, return_when=FIRST_COMPLETED)
                        if not finished:
                            self.beat()
                        for fut in finished:
                            done += 1
                            jn, u, wdir = futs[fut]
                            code, reply, err = fut.result()
                            (self.dir / 'judges' / f'judge_{jn}.md').write_text(reply or '(no reply)', encoding='utf-8')
                            self.state['judges'].append({'n': jn, 'kind': 'v2', 'dirs': [wdir.as_posix()], 'exit': code,
                                                         'error': err.strip()[-300:] if code != 0 else None, 'run': self.tag})
                            self.step(f'v2 judging {done}/{len(pending)}')
        self.check_set()
        self.step('v2 applying')
        for u, wdir in v2_dirs:
            step_key = 'gloves' if u['module'] == GLOVES_MODULE else 'body'
            rec = self.state['units'][f'{step_key}:{u["race"]}/{u["module"]}']
            if not (wdir / 'decisions_v2.json').is_file() and (wdir / 'draft.json').is_file():
                # Safety net: if a judge painted into draft.json and forgot `finalize`, finalize it now
                self._run(self.py + [self.script('agent_tool.py'), 'finalize', '--work', str(wdir)],
                          self.dir / 'logs' / 'apply_v2.log')
            if not (wdir / 'decisions_v2.json').is_file():
                rec['error'] = 'no decisions_v2.json'
                self.fail(f'v2 {u["race"]}/{u["module"]}: no decisions_v2.json')
                continue
            code, text = self._run(self.py + [self.script('apply.py'), str(wdir), '--v2', '--apply', '--app', self.app],
                                   self.dir / 'logs' / 'apply_v2.log')
            if code != 0:
                rec['error'] = f'apply failed (exit {code}): {text.strip()[-200:]}'
                self.fail(f'v2 apply {u["race"]}/{u["module"]}: {rec["error"]}')
            else:
                done_rec = read_json(wdir / 'applied_v2.json') or {}
                rec['applied'] = {'posted': True, 'at': done_rec.get('at'), 'agent_changed_faces': done_rec.get('agent_faces_added', 0)}
        self.save()

    def prepare_lock(self):
        """The machine-wide prepare lock: the prepare steps start Blender renders (CPU), one set at a time."""
        owner = self

        class Held:
            def __enter__(self):
                self.lock = FileLock(out_root(owner.root) / '_prepare.lock')
                told = 0.0
                while not self.lock.acquire():
                    if time.monotonic() - told >= HEARTBEAT_S:
                        told = time.monotonic()
                        owner.step('waiting: another set is being prepared')
                    time.sleep(2.0)
                return self

            def __exit__(self, *exc):
                self.lock.release()
        return Held()

    def finish(self) -> dict:
        units = self.state['units'].values()
        self.state['partials'] = [{'unit': f'{r["race"]}/{r["module"]}', 'dir': r['dir'], **p} for r in units for p in r.get('partial') or []]
        self.state['judge_notes'] = [{'judge': j['n'], 'kind': j['kind'], 'dirs': j['dirs'], 'reply': j['reply'], 'uncovered': j['uncovered']}
                                     for j in self.state['judges'] if j.get('run') == self.tag and j.get('uncovered')]
        totals = {'units': len(self.state['units']), 'judges': sum(1 for j in self.state['judges'] if j.get('run') == self.tag),
                  'skipped_no_candidates': sum(1 for r in units if r.get('skipped')),
                  'applied_units': sum(1 for r in units if (r.get('applied') or {}).get('posted')),
                  'agent_changed_faces': sum(int((r.get('applied') or {}).get('agent_changed_faces') or 0) +
                                             int((r.get('applied') or {}).get('faces_written') or 0) for r in units),
                  'lips_applied': sum(int((r.get('applied') or {}).get('lips_applied') or 0) for r in units),
                  'partial_patches': len(self.state['partials']), 'failures': len(self.state['failures'])}
        self.state['totals'] = totals
        ok = not self.state['failures']
        self.state['status'] = ('prepared' if self.prepare_only else 'done') if ok else 'failed'
        self.state['step'] = self.state['status']
        self.state['finished'] = now_iso()
        try:
            self.record_lods()
        except OSError as exc:                                   # display data only: never fails the review
            self.say(f'could not record the reviewed LODs: {exc}')
        self.save()
        return {'status': 'ok' if ok else 'failed', 'error': None if ok else '; '.join(self.state['failures'][:4]) +
                (f' (+{len(self.state["failures"]) - 4} more)' if len(self.state['failures']) > 4 else ''),
                'summary': str(self.dir / SUMMARY), 'totals': totals}


def read_line_json(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith('{'):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('set')
    ap.add_argument('--judge-model', default='sonnet')
    ap.add_argument('--judges', type=int, default=4, help='judges running at once (default 4)')
    ap.add_argument('--per-judge', type=int, default=3, help='review folders per judge (default 3)')
    ap.add_argument('--steps', default=','.join(STEPS), help='comma-separated: body, pads, gloves (default all that the set has)')
    ap.add_argument('--prepare-only', action='store_true', help='make the review folders and stop (no judges, nothing applied)')
    ap.add_argument('--apply-only', action='store_true', help='apply the folders that have decisions (no prepare, no judges)')
    ap.add_argument('--app', default=APP)
    ap.add_argument('--run-id', help='an id of this run (the app passes its task key)')
    ap.add_argument('--resume', action='store_true', help='continue the earlier run with the same --run-id instead of starting fresh')
    ap.add_argument('--judge-retries', type=int, default=1)
    ap.add_argument('--judge-timeout', type=float, default=60.0, help='minutes one judge may take (default 60)')
    ap.add_argument('--top', type=int, help='run.py --top (default: its own 100; 60 for an outfit)')
    ap.add_argument('--claude', help='the claude executable (default: LABEL_REVIEW_CLAUDE, PATH, ~/.local/bin)')
    ap.add_argument('--force-stage', action='store_true', help='do not require the 3D stage (the apply steps still refuse an approved set)')
    ap.add_argument('--chain', choices=CHAIN_MODES, default='auto',
                    help='chain_rings.py after the body step: auto = only for a set whose id says chain_mail (default)')
    ap.add_argument('--units', help='review only these units: race/module[:lod],race/module[:lod] (user 2026-11-29: re-review changed LODs)')
    ap.add_argument('--engine', choices=('v1', 'v2'), default='v1',
                    help='v1 = legacy static patch quiz (default); v2 = Phase-2 Mesh-GNN + Phase-3 interactive 4-panel agent_tool')
    ap.add_argument('--prepare-on', choices=('local', 'colab'), default='local',
                    help='v2 only: run agent_tool.py init locally or in parallel on a Colab GPU/CPU runtime (zero local CPU lag)')
    ap.add_argument('--colab-runtime', default='L4,T4,CPU-HM',
                    help='Colab runtime preference order for --prepare-on colab (default: L4,T4,CPU-HM)')
    ap.add_argument('--colab-workers', type=int, default=6,
                    help='parallel init workers on the single Colab runtime (default: 6)')
    ap.add_argument('--prepare-workers', type=int, default=4,
                    help='parallel local v2 prepare workers (default: 4)')
    ap.add_argument('--no-claude', action='store_true',
                    help='v2 only: skip Blender sheets and Claude judges; run fast automatic GNN + geometric + raw-RGB + fill_enclosed pass only')
    ap.add_argument('--clean-hems', action='store_true',
                    help='run clean_hems.py on the set at its selected LODs before prepare/judging (non-fatal)')
    ap.add_argument('--auto-lod', action='store_true',
                    help='Stage 1 (user 2026-12-16): pick 0p4c vs 0p2c based on yellow detail before prepare/judging')
    ap.add_argument('--yellow-stage', action='store_true',
                    help='Stage 2 (user 2026-12-16): run dedicated Neon Medium yellow stud/button/bleed refinement after apply')
    a = ap.parse_args(argv)
    try:
        only = parse_units(a.units)
    except ValueError as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)}))
        return 2
    steps = [s.strip() for s in a.steps.split(',') if s.strip()]
    bad = [s for s in steps if s not in STEPS]
    if bad or (a.prepare_only and a.apply_only):
        print(json.dumps({'status': 'failed', 'error': f'unknown step(s) {bad}' if bad else '--prepare-only and --apply-only exclude each other'}))
        return 2
    job = FullPass(a.set, app=a.app.rstrip('/'), judge_model=a.judge_model, judges=a.judges, per_judge=a.per_judge, steps=steps,
                   prepare_only=a.prepare_only, apply_only=a.apply_only, run_id=a.run_id, resume=a.resume, judge_retries=a.judge_retries,
                   judge_timeout=a.judge_timeout * 60.0, top=a.top, claude=a.claude, force_stage=a.force_stage, chain=a.chain, only=only,
                   engine=a.engine, prepare_on=a.prepare_on, colab_runtime=a.colab_runtime, colab_workers=a.colab_workers,
                   prepare_workers=a.prepare_workers,
                   no_claude=a.no_claude, clean_hems=a.clean_hems, auto_lod=a.auto_lod, yellow_stage=a.yellow_stage)
    try:
        verdict = job.run()
    except Refused as exc:
        print(json.dumps({'status': 'failed', 'error': f'refused: {exc}'}), flush=True)
        return 2
    print(json.dumps(verdict), flush=True)
    return 0 if verdict['status'] == 'ok' else 1


if __name__ == '__main__':
    sys.exit(main())
