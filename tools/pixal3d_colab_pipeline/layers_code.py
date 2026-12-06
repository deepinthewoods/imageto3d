"""The code + data snapshot a Colab CPU runtime builds layers with (tools/layers/COLAB.md "Same code").

The remote build must be the build this PC would make: its fingerprint (tools/layers/build.py `fingerprint_module`) covers build.CODE_DEPS and the
race's game body caches, so the snapshot holds exactly those files of this checkout, byte for byte, plus what they import and the remote runner:
tools/layers/*.py, tools/tripo_pipeline/*.py|json (no tests), tools/outfit_studio/core/, experiments/body_mask_20261104/bm_core.py,
tools/preview/cache/bases/*.npz|json and layers_runner.py. One tar.gz named by the sha256 of its content (`code_hash`), uploaded once per hash
to `cache/code/<hash>.tgz`; the worker extracts it to /content/l3d/code/<hash>/imageto3d/ (= ROOT of every script there). A change of any file
gives the next uploads a new snapshot (and the units that are built get a new fingerprint anyway).

  python layers_code.py            print the hash, the file count and the size
  python layers_code.py --list     also list the files
"""
import gzip
import hashlib
import io
import os
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOP = 'imageto3d'
SKIP_DIRS = {'__pycache__', 'node_modules', 'results', '.git', 'checks'}


def _py(rel):
    name = rel.rsplit('/', 1)[-1]
    return name.endswith('.py') and not name.startswith('test_')


def _py_or_json(rel):
    name = rel.rsplit('/', 1)[-1]
    return (name.endswith('.py') or name.endswith('.json')) and not name.startswith('test_')


# (folder relative to ROOT, recursive, predicate on the relative POSIX path inside that folder)
RULES = [
    ('tools/layers', False, _py),
    ('tools/tripo_pipeline', False, _py_or_json),
    ('tools/outfit_studio/core', True, lambda rel: rel.endswith('.py')),
    ('tools/preview/cache/bases', False, lambda rel: rel.endswith(('.npz', '.json'))),
]
FILES = ['experiments/body_mask_20261104/bm_core.py', 'tools/pixal3d_colab_pipeline/layers_runner.py']


def files(root=ROOT):
    """Sorted relative POSIX paths of every file of the snapshot."""
    root = Path(root)
    out = set()
    for folder, recursive, keep in RULES:
        base = root / folder
        if not base.is_dir():
            continue
        if recursive:
            for dirpath, dirnames, names in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith('archive'))
                for name in names:
                    rel = (Path(dirpath) / name).relative_to(base).as_posix()
                    if keep(rel):
                        out.add(f'{folder}/{rel}')
        else:
            for path in base.iterdir():
                if path.is_file() and keep(path.name):
                    out.add(f'{folder}/{path.name}')
    for rel in FILES:
        if (root / rel).is_file():
            out.add(rel)
    return sorted(out)


_CACHE = {}


def snapshot(root=ROOT):
    """(hash, tgz bytes, file list). The hash covers names and contents only (not times), so it is stable while nothing changes; the archive is
    rebuilt only when a file's (size, mtime) changed since the last call of this process. Files are packed as they are on disk (CRLF included:
    build.py's fingerprint normalises the line ends of .py / .json itself, and the binary caches must not change)."""
    root = Path(root)
    names = files(root)
    stamp = tuple((rel, *(lambda s: (s.st_size, s.st_mtime_ns))((root / rel).stat())) for rel in names)
    key = str(root)
    if key in _CACHE and _CACHE[key][0] == stamp:
        return _CACHE[key][1:]
    digest = hashlib.sha256()
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode='wb', compresslevel=6, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode='w', format=tarfile.PAX_FORMAT) as tar:
            for rel in names:
                data = (root / rel).read_bytes()
                digest.update(rel.encode('utf-8') + b'\0' + hashlib.sha256(data).digest())
                info = tarfile.TarInfo(f'{TOP}/{rel}')
                info.size, info.mtime, info.mode = len(data), 0, 0o644
                tar.addfile(info, io.BytesIO(data))
    result = (digest.hexdigest()[:16], buffer.getvalue(), names)
    _CACHE[key] = (stamp, *result)
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    code, blob, names = snapshot()
    print(f'{code}: {len(names)} files, {len(blob) / 1e6:.1f} MB gzipped')
    if '--list' in argv:
        for rel in names:
            print(rel)
    return 0


if __name__ == '__main__':
    sys.exit(main())
