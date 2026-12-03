"""The code + data snapshot a Colab CPU runtime runs the conversion processing stage with (REDUCE.md "Code snapshot").

The remote side must run the SAME code as this PC: every file the reduction chain reads (tools/tripo_pipeline, tools/lowpoly with its
Linux meshoptimizer library, tools/paid_gate.py that convert_job loads, tools/outfit_studio/core, the cached game bases of
tools/preview/cache/bases, the active base_views/<race>/ data files, and reduce_runner.py) is packed into one tar.gz named by the
sha256 of its content (`code_hash`). The worker extracts it to /content/r3d/code/<hash>/imageto3d/, so every module runs in a tree
laid out like this checkout (ROOT = that folder) and a change of any file here gives the next uploads a new snapshot.

  python reduce_code.py            print the hash, the file count and the size
  python reduce_code.py --list     also list the files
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
TOP = 'imageto3d'          # the folder name inside the archive: portable.local_path maps "<anything>/imageto3d/<rel>" back onto a checkout

# (folder relative to ROOT, recursive, predicate on the relative POSIX path inside that folder)
SKIP_DIRS = {'__pycache__', 'node_modules', 'results', '.git'}


def _py_or_json(rel):
    name = rel.rsplit('/', 1)[-1]
    return (name.endswith('.py') or name.endswith('.json')) and not name.startswith('test_')


RULES = [
    ('tools/tripo_pipeline', False, _py_or_json),
    ('tools/lowpoly', False, lambda rel: rel.endswith('.py')),
    ('tools/lowpoly/lib', False, lambda rel: rel.endswith('.so')),
    ('tools/outfit_studio/core', True, lambda rel: rel.endswith('.py')),
    ('tools/preview/cache/bases', False, lambda rel: rel.endswith(('.npz', '.json'))),
    ('base_views', True, lambda rel: '/' in rel and not rel.lower().endswith('.png')),
]
FILES = ['tools/paid_gate.py', 'tools/pixal3d_colab_pipeline/reduce_runner.py']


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
    """(hash, tgz bytes, file list). The hash covers names and contents only (not times), so it is stable while nothing changes;
    the archive is rebuilt only when a file's (size, mtime) changed since the last call of this process."""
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
                info.size, info.mtime, info.mode = len(data), 0, 0o755 if rel.endswith(('.so', '.sh')) else 0o644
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
