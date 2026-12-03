"""Is more conversion work about to be handed to the Colab CPU stage? (reduce_manager.py: batching of new CPU runtimes, REDUCE.md.)

    upstream(root, code_root=None) -> (drained, why)

drained True   nothing is converting and no job of a listed set waits for a conversion: the backlog on Colab is all there will be for now
drained False  more modules are coming (`why` names the first sign of it)
drained None   it could not be determined (an unreadable list / record / lock); the caller treats it as NOT drained

Read-only, stdlib only and scoped to `root` (the checkout whose `.codex_jobs/` the manager uses). It is a cheap equivalent of convert_queue's
job selection (convert_queue.next_job / candidate / free_modules / job_eligible), which is not imported here: importing it would pull
convert_job and the Hyper3D lane client into the colab service process and put tools/tripo_pipeline first on its sys.path. The rules mirrored:

  * the convert list `.codex_jobs/_batch/convert_sets.txt` (one fnmatch pattern per line, `#` comments, `!pattern` excludes; a missing file
    lists nothing, the convert worker does nothing without it);
  * jobs in `processing/` and `multiview_ready/` of listed sets (`<set>--<job id>`), whose `.tripo-job.json` is not `converted*` (processing/),
    failed fewer than MAX_TRIES times (`convert_locks/<job>.fails`), and that still have a module nobody has converted (module_conversion
    entry + reduced/manifest.json = converted) and that is not already handed to Colab (colab_reduce.json state in WAITING);
  * a conversion is running when a job lock `convert_locks/*.lock` or a module lock `models/<set>/<job>/.module_locks/*.lock` is held by a
    live pid (the Hyper3D multi-tab lane holds its modules' locks, so tabs in flight count too);
  * extra, from the views stage: a listed set's job still in `processing_views/` (its views are being generated, it will be converted next).

Not mirrored (the answer is then "more may come", the safe side): the set_namespace.json owner check (an owner-refused job counts as
waiting), and approved sets the supervisor has not claimed yet (no job folder exists to see). The caller's max-wait setting is the
backstop for a job that never converts.
"""
import fnmatch
import importlib.util
import json
from pathlib import Path

MAX_TRIES = 3     # = convert_queue.MAX_TRIES
STAGES = ('processing_views', 'multiview_ready', 'processing')
HANDED_OVER = ('staged', 'uploading', 'queued', 'processing', 'processed', 'downloading')   # = reduce_backend.WAITING

_PORTABLE = {}


class Unknown(Exception):
    """Something that decides the answer could not be read."""


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise Unknown(f'{Path(path).name} unreadable ({type(error).__name__})') from error
    return data


def _pid_alive(code_root):
    """portable.pid_alive of the checkout whose tools run (loaded by path under a private name: tools/tripo_pipeline never joins sys.path)."""
    if 'alive' not in _PORTABLE:
        path = Path(code_root) / 'tools' / 'tripo_pipeline' / 'portable.py'
        try:
            spec = importlib.util.spec_from_file_location('reduce_upstream_portable', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _PORTABLE['alive'] = module.pid_alive
        except Exception as error:  # noqa: BLE001
            raise Unknown(f'portable.py cannot be loaded ({type(error).__name__}: {error})') from error
    return _PORTABLE['alive']


def lock_holder(lock, alive):
    """The live pid in the lock file, else None (a dead holder's lock is stale, as convert_job.lock_holder reads it)."""
    try:
        pid = int(Path(lock).read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return None
    return pid if alive(pid) else None


def listed_sets(root):
    """The convert list's patterns; [] when the file does not exist."""
    path = Path(root) / '.codex_jobs' / '_batch' / 'convert_sets.txt'
    try:
        text = path.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return []
    except OSError as error:
        raise Unknown(f'convert_sets.txt unreadable ({type(error).__name__})') from error
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith('#')]


def is_listed(set_id, patterns):
    """= convert_queue.listed: some allow pattern matches and no `!` exclude does."""
    return (any(fnmatch.fnmatchcase(set_id, p) for p in patterns if not p.startswith('!'))
            and not any(fnmatch.fnmatchcase(set_id, p[1:]) for p in patterns if p.startswith('!')))


def _fails(root, job_name):
    try:
        return int((Path(root) / '.codex_jobs' / '_batch' / 'convert_locks' / f'{job_name}.fails').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return 0
    except (OSError, ValueError) as error:
        raise Unknown(f'{job_name}.fails unreadable ({type(error).__name__})') from error


def _unconverted(root, record):
    """Modules of a staged job nobody has converted and that are not on Colab already."""
    base = Path(root) / 'models' / record['set'] / record['job_id']
    done = record.get('module_conversion') if isinstance(record.get('module_conversion'), dict) else {}
    count = 0
    for entry in record['modules']:
        race, module = entry['race_gender'], entry['module']
        out = base / race / module
        if f'{race}/{module}' in done and (out / 'reduced' / 'manifest.json').exists():
            continue
        state = (_read_json(out / 'colab_reduce.json') or {}).get('state')
        if state in HANDED_OVER:
            continue
        count += 1
    return count


def _module_lock_live(root, record, alive):
    folder = Path(root) / 'models' / record['set'] / record['job_id'] / '.module_locks'
    try:
        locks = sorted(folder.glob('*.lock'))
    except OSError:
        return None
    for lock in locks:
        pid = lock_holder(lock, alive)
        if pid:
            return f'{record["set"]}/{record["job_id"]}/{lock.stem} (pid {pid})'
    return None


def upstream(root, code_root=None):
    """(drained, why); see the module docstring. Never raises."""
    root = Path(root)
    try:
        alive = _pid_alive(root if code_root is None else code_root)
        locks = root / '.codex_jobs' / '_batch' / 'convert_locks'
        try:
            held = sorted(locks.glob('*.lock')) if locks.is_dir() else []
        except OSError as error:
            raise Unknown(f'convert_locks unreadable ({type(error).__name__})') from error
        for lock in held:
            pid = lock_holder(lock, alive)
            if pid:
                return False, f'a conversion is running ({lock.stem}, pid {pid})'
        patterns = listed_sets(root)
        unknown = None
        for stage in STAGES:
            folder = root / stage
            if not folder.is_dir() or not patterns:
                continue
            for job in sorted(folder.glob('*--*')):
                if not job.is_dir() or not is_listed(job.name.split('--')[0], patterns):
                    continue
                if stage == 'processing_views':
                    return False, f'views are being generated for {job.name}'
                try:
                    record = _read_json(job / '.tripo-job.json')
                    if not isinstance(record, dict) or not all(k in record for k in ('set', 'job_id', 'modules')):
                        raise Unknown(f'{job.name}: record unreadable or incomplete')
                    if stage == 'processing' and str(record.get('state', '')).startswith('converted'):
                        continue
                    if _fails(root, job.name) >= MAX_TRIES:
                        continue
                    live = _module_lock_live(root, record, alive)
                    if live:
                        return False, f'a module is being converted ({live})'
                    waiting = _unconverted(root, record)
                except Unknown as error:
                    unknown = unknown or str(error)
                    continue
                except (KeyError, TypeError) as error:
                    unknown = unknown or f'{job.name}: record malformed ({type(error).__name__}: {error})'
                    continue
                if waiting:
                    return False, f'{stage}/{job.name} still has {waiting} module(s) to convert'
        if unknown:
            return None, f'cannot tell: {unknown}'
        return True, 'no conversion running and no listed job waiting'
    except Unknown as error:
        return None, f'cannot tell: {error}'
    except Exception as error:  # noqa: BLE001  (a probe must never stop the manager)
        return None, f'cannot tell: {type(error).__name__}: {error}'
