"""Run heavy label-review v2 workloads on Google Colab GPU / CPU-HM runtimes (zero local CPU lag).

Reuses the existing `tools/pixal3d_colab_pipeline` Transport (`colab` CLI + `rclone` Drive),
under its own session prefix `lr3d-` and Drive folder `pixal3d_colab/label_review/` so it never
interferes with `p3dc-*`, `r3dc-*`, or `l3dc-*` managed runtimes. Always stops its session and
cleans temporary Drive folders in a `finally` block.

Subcommands:
  1. `train-gnn`:
     Builds (or uses) the 103-dim training dataset `.pt`, uploads it + training scripts to a Colab
     GPU runtime (default `L4`, fallback `T4`), runs 5-fold Group-by-Set CV + final training on CUDA
     in ~1 minute, and downloads `mesh_gnn_v2.pt` + `mesh_gnn_v2.cv.json` locally.

     python -X utf8 tools/tripo_pipeline/label_review/colab_runner.py train-gnn [--runtime L4] [--epochs 28]

  2. `prepare-v2`:
     Packs a character set's units (GLBs, `_colors.npz`, `manifest.json`, `source.glb`, `base_views`,
     `set_design.json`, `cross_race/*.npz`, and code) into one tarball, starts ONE Colab GPU or CPU-HM
     runtime, runs `agent_tool.py init` for ALL units IN PARALLEL on that instance (`--workers 6`),
     downloads the rendered `v2_work/` folders back to `.codex_jobs/label_review/<set>/...`, and
     rewrites local paths in `draft.json`.

     python -X utf8 tools/tripo_pipeline/label_review/colab_runner.py prepare-v2 <manifest.json> [--runtime L4] [--workers 6]
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import time

HERE = Path(__file__).resolve().parent
TRIPO = HERE.parent
ROOT = HERE.parents[2]
COLAB_DIR = ROOT / 'tools' / 'pixal3d_colab_pipeline'
for _p in (HERE, TRIPO, COLAB_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import colab_backend as CB  # noqa: E402
import colab_manager as CM  # noqa: E402
import colab_transport as CT  # noqa: E402


SESSION_PREFIX = 'lr3d-'
REMOTE_SUB = 'label_review'
CU_RESERVE = 50.0
BLENDER_CACHE = 'reduce/cache/blender-5.0.1-linux-x64.tar.xz'
BLENDER_URL = 'https://download.blender.org/release/Blender5.0/blender-5.0.1-linux-x64.tar.xz'
BLENDER_APT = (
    'libxrender1 libxi6 libxkbcommon0 libsm6 libice6 libgl1 libegl1 '
    'libxxf86vm1 libxfixes3 libxkbcommon-x11-0 libgl1-mesa-dri'
)


def _transport(root: Path = ROOT) -> CT.Transport:
    cfg = dict(CB.load_config())
    cfg['session_prefix'] = SESSION_PREFIX
    return CT.Transport(cfg)


def _check_budget(t: CT.Transport, reserve: float = CU_RESERVE) -> float:
    usage = t.colab_usage()
    bal = usage.get('balance')
    if bal is None:
        raise RuntimeError('Cannot read Colab compute-unit balance; refusing to start a paid runtime.')
    if bal <= reserve:
        raise RuntimeError(f'Colab balance {bal:.2f} CU <= reserve {reserve:.2f} CU; refusing to start.')
    return float(bal)


def _start_session(t: CT.Transport, name: str, runtimes: list[str]) -> str:
    last_err = ''
    for rt in runtimes:
        print(f'[colab] requesting {rt} runtime {name} ...', flush=True)
        status, msg = t.colab_new(name, rt, timeout=420)
        if status == 'ok':
            print(f'[colab] {name} ({rt}) READY: {msg}', flush=True)
            return rt
        last_err = f'{rt}: {status} ({msg})'
        print(f'[colab] {last_err}', flush=True)
    raise RuntimeError(f'Could not allocate Colab runtime ({last_err})')


def _run_remote_bash(t: CT.Transport, session: str, bash_script: str, timeout: int = 1800) -> tuple[int, str]:
    """Run a bash script on a Colab runtime via `colab exec` (Jupyter kernel — no SSH required,
    streams output live and keeps the kernel busy automatically)."""
    import base64
    b64 = base64.b64encode(bash_script.replace('\r\n', '\n').encode('utf-8')).decode('ascii')
    py = (
        'import base64, subprocess, sys\n'
        f'open("/tmp/lr3d_job.sh", "wb").write(base64.b64decode("{b64}"))\n'
        'p = subprocess.Popen(["bash", "/tmp/lr3d_job.sh"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n'
        'for line in p.stdout:\n'
        '    print(line, end="", flush=True)\n'
        'rc = p.wait()\n'
        'print(f"__LR3D_RC__={rc}", flush=True)\n'
        'if rc != 0:\n'
        '    raise SystemExit(rc)\n'
    )
    code, out = t.colab_exec(session, py, timeout=timeout, idle=600)
    if '__LR3D_RC__=0' in out:
        return 0, out
    return (code if code != 0 else 1), out


def _rclone_bootstrap_sh(t: CT.Transport) -> str:
    conf = t.rclone_conf()
    return (
        'set -e\n'
        'if ! command -v rclone >/dev/null 2>&1; then\n'
        '  curl -fsSL https://rclone.org/install.sh | bash >/dev/null 2>&1\n'
        'fi\n'
        + CT.heredoc('/tmp/lr3d_rclone.conf', conf, mode='600')
        + 'export RCLONE_CONFIG=/tmp/lr3d_rclone.conf\n'
    )


def _remote_base(t: CT.Transport, sub: str) -> str:
    return f'{t.remote}/{REMOTE_SUB}/{sub}'


# --------------------------------------------------------------------------------------------- train-gnn
def train_gnn_on_colab(*, dataset_path: Path, out_model: Path,
                       runtimes: list[str] = ('L4', 'T4', 'CPU-HM'),
                       epochs: int = 28, folds: int = 5, hidden: int = 64, layers: int = 4,
                       change_weight: float = 3.5) -> dict:
    dataset_path = Path(dataset_path).resolve()
    out_model = Path(out_model).resolve()
    if not dataset_path.is_file():
        raise FileNotFoundError(f'Dataset file not found: {dataset_path}')

    t = _transport()
    bal = _check_budget(t)
    print(f'[colab] balance={bal:.2f} CU (reserve={CU_RESERVE})', flush=True)

    run_id = f'gnn_{time.strftime("%Y%m%dT%H%M%S")}_{os.getpid()}'
    session = f'{SESSION_PREFIX}tr-{int(time.time()) % 100000}'
    rbase = _remote_base(t, f'train/{run_id}')

    # Pack minimal code bundle
    tmp = Path(tempfile.mkdtemp(prefix='lr3d_tr_'))
    try:
        code_tgz = tmp / 'code.tgz'
        with tarfile.open(code_tgz, 'w:gz') as tf:
            for rel in (
                'tools/tripo_pipeline/palette.py',
                'tools/tripo_pipeline/face_labels.py',
                'tools/tripo_pipeline/wearcut_rules.py',
                'tools/preview/v2/lips_reference.py',
                'tools/tripo_pipeline/label_review/common.py',
                'tools/tripo_pipeline/label_review/suspects.py',
                'tools/tripo_pipeline/label_review/geo_prepass.py',
                'tools/tripo_pipeline/label_review/mesh_features.py',
                'tools/tripo_pipeline/label_review/gnn_relabeller.py',
            ):
                src = ROOT / rel
                if src.is_file():
                    tf.add(src, arcname=rel)
        # Compress dataset (float16 features + int32 indices + gzip) -> ~5-8x smaller upload!
        import gzip, torch
        ds_raw = torch.load(dataset_path, map_location='cpu', weights_only=False)
        ds_slim = []
        for g in ds_raw:
            ds_slim.append({
                'set': g['set'], 'module': g['module'],
                'x': g['x'].astype('float16'),
                'edge_index': g['edge_index'].astype('int32'),
                'edge_attr': g['edge_attr'].astype('float16'),
                'cur_idx': g['cur_idx'].astype('uint8'),
                'valid_roles': g['valid_roles'],
                'y': g['y'].astype('uint8'),
            })
        ds_slim_pt = tmp / 'dataset_slim.pt'
        torch.save(ds_slim, ds_slim_pt)
        ds_gz = tmp / 'dataset_slim.pt.gz'
        with open(ds_slim_pt, 'rb') as fin, gzip.open(ds_gz, 'wb', compresslevel=5) as fout:
            shutil.copyfileobj(fin, fout)
        print(f'[colab] uploading compressed dataset ({ds_gz.stat().st_size / 1e6:.1f} MB vs {dataset_path.stat().st_size / 1e6:.1f} MB raw) + code to {rbase} ...', flush=True)
        t._rclone(['copyto', str(code_tgz), f'{rbase}/code.tgz'], timeout=300)
        t._rclone(['copyto', str(ds_gz), f'{rbase}/dataset_slim.pt.gz'], timeout=600)

        rt = _start_session(t, session, list(runtimes))
        is_cpu = rt.startswith('CPU')
        dev = 'cpu' if is_cpu else 'cuda'
        install_torch = (
            'python3 -c "import torch" >/dev/null 2>&1 || pip install -q torch --index-url https://download.pytorch.org/whl/cpu\n'
            if is_cpu else
            'python3 -c "import torch; assert torch.cuda.is_available()" || pip install -q torch\n'
        )
        unpack_ds_py = (
            'import gzip, shutil, torch, numpy as np\n'
            'with gzip.open("dataset_slim.pt.gz", "rb") as f, open("dataset_slim.pt", "wb") as o: shutil.copyfileobj(f, o)\n'
            'ds = torch.load("dataset_slim.pt", map_location="cpu", weights_only=False)\n'
            'for g in ds:\n'
            '    g["x"] = g["x"].astype(np.float32); g["edge_index"] = g["edge_index"].astype(np.int64)\n'
            '    g["edge_attr"] = g["edge_attr"].astype(np.float32); g["cur_idx"] = g["cur_idx"].astype(np.int64); g["y"] = g["y"].astype(np.int64)\n'
            'torch.save(ds, "dataset.pt")\n'
        )
        remote_script = (
            _rclone_bootstrap_sh(t)
            + 'mkdir -p /content/lr3d_train && cd /content/lr3d_train\n'
            + f'rclone copyto "{rbase}/code.tgz" code.tgz -q\n'
            + f'rclone copyto "{rbase}/dataset_slim.pt.gz" dataset_slim.pt.gz -q\n'
            + 'tar -xzf code.tgz\n'
            + install_torch
            + 'python3 -c "import scipy" >/dev/null 2>&1 || pip install -q scipy\n'
            + CT.heredoc('/content/lr3d_train/unpack_ds.py', unpack_ds_py)
            + 'python3 /content/lr3d_train/unpack_ds.py\n'
            + f'python3 -u tools/tripo_pipeline/label_review/gnn_relabeller.py train '
            + f'--dataset /content/lr3d_train/dataset.pt --device {dev} '
            + f'--epochs {epochs} --folds {folds} --hidden {hidden} --layers {layers} '
            + f'--change-weight {change_weight} --out /content/lr3d_train/mesh_gnn_out.pt\n'
            + f'rclone copyto /content/lr3d_train/mesh_gnn_out.pt "{rbase}/mesh_gnn_out.pt" -q\n'
            + f'rclone copyto /content/lr3d_train/mesh_gnn_out.cv.json "{rbase}/mesh_gnn_out.cv.json" -q\n'
            + 'echo LR3D_TRAIN_OK\n'
        )
        print(f'[colab] running MeshColourGNN training on {session} ({rt}, device={dev}) ...', flush=True)
        code, out = _run_remote_bash(t, session, remote_script, timeout=1800)
        print(out[-3000:], flush=True)
        if code != 0 or 'LR3D_TRAIN_OK' not in out:
            raise RuntimeError(f'Colab GNN training failed (exit {code})')

        out_model.parent.mkdir(parents=True, exist_ok=True)
        t._rclone(['copyto', f'{rbase}/mesh_gnn_out.pt', str(out_model)], timeout=300)
        cv_path = out_model.with_suffix('.cv.json')
        t._rclone(['copyto', f'{rbase}/mesh_gnn_out.cv.json', str(cv_path)], timeout=120)
        print(f'[colab] downloaded {out_model} + {cv_path}', flush=True)
        return json.loads(cv_path.read_text(encoding='utf-8-sig'))
    finally:
        try:
            t.colab_stop(session)
            print(f'[colab] stopped session {session}', flush=True)
        except Exception as exc:
            print(f'[colab] warning stopping {session}: {exc}', flush=True)
        try:
            t._rclone(['purge', rbase, *CT.NO_TRASH], timeout=120, missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------------------------- prepare-v2
def _pack_prepare_bundle(units: list[dict], set_design_path: Path | None,
                         cr_priors: dict[tuple[str, str], Path], out_tgz: Path,
                         root: Path = ROOT, include_source_glb: bool = False) -> dict:
    """Pack code + lightweight low-poly LODs (~10-15 MB total for 22 units; skips 40 MB/unit high-poly
    `source.glb` by default since `render_blender.py` renders per-face `face_mean_source_rgb` directly)."""
    races = sorted({u['race'] for u in units})
    manifest = {'units': [], 'set_design': None}
    added: set[str] = set()

    def add_file(tf: tarfile.TarFile, src: Path, arc: str):
        arc = arc.replace('\\', '/')
        if arc in added or not src.is_file():
            return
        tf.add(src, arcname=arc)
        added.add(arc)

    with tarfile.open(out_tgz, 'w:gz') as tf:
        # 1. Code + models
        for pat in ('tools/tripo_pipeline/*.py', 'tools/tripo_pipeline/*.json',
                    'tools/tripo_pipeline/label_review/*.py', 'tools/tripo_pipeline/label_review/*.json',
                    'tools/tripo_pipeline/label_review/models/mesh_gnn_v*.pt'):
            for p in root.glob(pat):
                if p.name.startswith('test_'):
                    continue
                add_file(tf, p, str(p.relative_to(root)))
        for rel in ('tools/preview/v2/lips_reference.py', 'tools/lowpoly/polygon_materials05.py'):
            add_file(tf, root / rel, rel)
        # 2. Race base_views (parts.npz + clearance.json)
        for race in races:
            for fn in ('parts.npz', 'clearance.json'):
                p = root / 'base_views' / race / fn
                add_file(tf, p, f'base_views/{race}/{fn}')
        # 3. Set design
        if set_design_path and Path(set_design_path).is_file():
            add_file(tf, Path(set_design_path), 'inputs/set_design.json')
            manifest['set_design'] = 'inputs/set_design.json'
        # 4. Unit files
        import common as C
        for u in units:
            rel_mod = f"models/{u['model_set']}/{u['job']}/{u['race']}/{u['module']}"
            md = root / rel_mod
            lv = u['lod']
            fns = [f'reduced/lod_error_{lv}.glb', f'reduced/lod_error_{lv}_colors.npz',
                   'reduced/manifest.json', f'reduced/label_edits/lod_{lv}.json']
            if include_source_glb:
                fns.append('source.glb')
            for fn in fns:
                add_file(tf, md / fn, f'{rel_mod}/{fn}')
            # Design views (for views.png)
            vi = C.view_images(u['model_set'], u['job'], u['race'], u['module'])
            if vi.get('views'):
                for vname, vp in vi['views'].items():
                    vsrc = Path(vp)
                    try:
                        vrel = str(vsrc.resolve().relative_to(root.resolve()))
                        add_file(tf, vsrc, vrel)
                    except ValueError:
                        pass
            cr_arc = None
            cr_p = cr_priors.get((u['race'], u['module']))
            if cr_p and Path(cr_p).is_file():
                cr_arc = f"inputs/cross_race/{u['race']}__{u['module']}.npz"
                add_file(tf, Path(cr_p), cr_arc)
            manifest['units'].append({
                'model_set': u['model_set'],
                'job': u['job'],
                'race': u['race'],
                'module': u['module'],
                'lod': lv,
                'module_rel': rel_mod,
                'work_rel': f"work/{u['job']}/{u['race']}/{u['module']}/lod_{lv}/v2_work",
                'cross_race': cr_arc,
                'local_work': str(u['work_dir']),
                'local_module': str(md.resolve()),
            })
        m_bytes = json.dumps(manifest, indent=1).encode('utf-8')
        ti = tarfile.TarInfo('inputs/manifest.json')
        ti.size = len(m_bytes)
        import io
        tf.addfile(ti, io.BytesIO(m_bytes))
    return manifest


REMOTE_PREP_DRIVER = r'''
import concurrent.futures, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path('/content/lr3d_prep').resolve()
manifest = json.loads((ROOT / 'inputs' / 'manifest.json').read_text(encoding='utf-8'))
workers = max(1, int(os.environ.get('LR3D_WORKERS', '4')))
blender = os.environ['BLENDER']
top_n = int(os.environ.get('LR3D_TOP', '40'))

def run_one(u):
    t0 = time.time()
    md = ROOT / u['module_rel']
    wd = ROOT / u['work_rel']
    argv = [sys.executable, '-X', 'utf8', str(ROOT / 'tools/tripo_pipeline/label_review/agent_tool.py'),
            'init', str(md), '--lod', u['lod'], '--work', str(wd), '--top', str(top_n)]
    if manifest.get('set_design'):
        argv += ['--set-design', str(ROOT / manifest['set_design'])]
    if u.get('cross_race'):
        argv += ['--cross-race-prior', str(ROOT / u['cross_race'])]
    env = dict(os.environ, BLENDER=blender, EGL_PLATFORM='surfaceless', PYTHONUNBUFFERED='1')
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=600)
    dt = time.time() - t0
    if proc.returncode != 0:
        return (u['race'], u['module'], False, dt, (proc.stdout + proc.stderr)[-800:])
    return (u['race'], u['module'], True, dt, 'ok')

t_all = time.time()
fails = []
with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
    futs = [pool.submit(run_one, u) for u in manifest['units']]
    for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
        r, m, ok, dt, msg = fut.result()
        print(f'[{i}/{len(futs)}] {r}/{m}: {"OK" if ok else "FAIL"} ({dt:.1f}s) {"" if ok else msg}', flush=True)
        if not ok:
            fails.append((r, m, msg))
print(f'Prepared {len(futs) - len(fails)}/{len(futs)} units in {time.time() - t_all:.1f}s (workers={workers})', flush=True)
if fails:
    sys.exit(1)
'''


def prepare_v2_on_colab(units: list[dict], *, set_id: str, set_design_path: Path | None = None,
                        cr_priors: dict[tuple[str, str], Path] | None = None,
                        runtimes: list[str] = ('L4', 'T4', 'CPU-HM'),
                        workers: int = 6, top_patches: int = 40,
                        include_source_glb: bool = False, root: Path = ROOT) -> dict:
    """Run `agent_tool.py init` for all `units` in parallel on ONE Colab GPU/CPU runtime."""
    cr_priors = cr_priors or {}
    t = _transport(root)
    bal = _check_budget(t)
    print(f'[colab] prepare-v2 {set_id}: {len(units)} units, balance={bal:.2f} CU, workers={workers}', flush=True)

    run_id = f'prep_{set_id[:24]}_{time.strftime("%H%M%S")}_{os.getpid()}'
    session = f'{SESSION_PREFIX}pr-{int(time.time()) % 100000}'
    rbase = _remote_base(t, f'prep/{run_id}')
    blender_remote = f'{t.remote}/{BLENDER_CACHE}'

    tmp = Path(tempfile.mkdtemp(prefix='lr3d_pr_'))
    try:
        in_tgz = tmp / 'inputs.tgz'
        t0 = time.time()
        manifest = _pack_prepare_bundle(units, set_design_path, cr_priors, in_tgz, root=root,
                                        include_source_glb=include_source_glb)
        print(f'[colab] packed bundle {in_tgz.stat().st_size / 1e6:.1f} MB in {time.time() - t0:.1f}s; uploading ...', flush=True)
        t._rclone(['copyto', str(in_tgz), f'{rbase}/inputs.tgz'], timeout=600)

        rt = _start_session(t, session, list(runtimes))
        is_cpu = rt.startswith('CPU')
        install_py = (
            'python3 -c "import torch" >/dev/null 2>&1 || pip install -q torch --index-url https://download.pytorch.org/whl/cpu\n'
            'python3 -c "import scipy, PIL" >/dev/null 2>&1 || pip install -q scipy pillow\n'
            if is_cpu else
            'python3 -c "import scipy, PIL" >/dev/null 2>&1 || pip install -q scipy pillow\n'
        )
        remote_script = (
            _rclone_bootstrap_sh(t)
            + 'mkdir -p /content/lr3d_prep /content/lr3d_blender && cd /content/lr3d_prep\n'
            + f'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq {BLENDER_APT} >/dev/null 2>&1\n'
            + install_py
            + 'if [ ! -x /content/lr3d_blender/blender-5.0.1-linux-x64/blender ]; then\n'
            + f'  if rclone copyto "{blender_remote}" /content/lr3d_blender/blender.tar.xz -q 2>/dev/null; then\n'
            + '    echo "[colab] fetched Blender 5.0.1 from Drive cache"\n'
            + '  else\n'
            + '    echo "[colab] downloading Blender 5.0.1 ..."\n'
            + f'    curl -fsSL -o /content/lr3d_blender/blender.tar.xz "{BLENDER_URL}"\n'
            + '  fi\n'
            + '  tar -xJf /content/lr3d_blender/blender.tar.xz -C /content/lr3d_blender\n'
            + '  rm -f /content/lr3d_blender/blender.tar.xz\n'
            + 'fi\n'
            + 'export BLENDER=/content/lr3d_blender/blender-5.0.1-linux-x64/blender\n'
            + f'rclone copyto "{rbase}/inputs.tgz" inputs.tgz -q\n'
            + 'tar -xzf inputs.tgz\n'
            + CT.heredoc('/content/lr3d_prep/run_prep.py', REMOTE_PREP_DRIVER)
            + f'LR3D_WORKERS={int(workers)} LR3D_TOP={int(top_patches)} python3 -u /content/lr3d_prep/run_prep.py\n'
            + 'tar -czf /content/lr3d_prep/results.tgz --exclude="*/tiles_v2/*" work\n'
            + f'rclone copyto /content/lr3d_prep/results.tgz "{rbase}/results.tgz" -q\n'
            + 'echo LR3D_PREP_OK\n'
        )
        print(f'[colab] running parallel prepare-v2 ({workers} workers on {session} / {rt}) ...', flush=True)
        code, out = _run_remote_bash(t, session, remote_script, timeout=2400)
        print(out[-3000:], flush=True)
        if code != 0 or 'LR3D_PREP_OK' not in out:
            raise RuntimeError(f'Colab prepare-v2 failed (exit {code})')

        res_tgz = tmp / 'results.tgz'
        t._rclone(['copyto', f'{rbase}/results.tgz', str(res_tgz)], timeout=600)
        ext_dir = tmp / 'ext'
        ext_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(res_tgz, 'r:gz') as tf:
            tf.extractall(ext_dir)

        # Install each unit's v2_work into local work_dir and fix local paths in draft.json
        installed = 0
        for u in manifest['units']:
            src_w = ext_dir / u['work_rel']
            dst_w = Path(u['local_work'])
            if not src_w.is_dir():
                continue
            if dst_w.exists():
                shutil.rmtree(dst_w)
            dst_w.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_w, dst_w)
            dp = dst_w / 'draft.json'
            if dp.is_file():
                d = json.loads(dp.read_text(encoding='utf-8-sig'))
                d['module_dir'] = u['local_module']
                d['glb'] = str(Path(u['local_module']) / 'reduced' / f"lod_error_{u['lod']}.glb")
                dp.write_text(json.dumps(d, indent=1) + '\n', encoding='utf-8')
            installed += 1
        print(f'[colab] installed {installed}/{len(units)} v2_work folders locally', flush=True)
        return {'runtime': rt, 'workers': workers, 'installed': installed, 'total': len(units)}
    finally:
        try:
            t.colab_stop(session)
            print(f'[colab] stopped session {session}', flush=True)
        except Exception as exc:
            print(f'[colab] warning stopping {session}: {exc}', flush=True)
        try:
            t._rclone(['purge', rbase, *CT.NO_TRASH], timeout=120, missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)

    tr = sub.add_parser('train-gnn', help='Train MeshColourGNN v2 on a Colab GPU runtime')
    tr.add_argument('--dataset', default=str(ROOT / '.codex_jobs' / 'label_review' / '_gnn_cache' / 'dataset_v2_nochain.pt'))
    tr.add_argument('--out', default=str(HERE / 'models' / 'mesh_gnn_v2.pt'))
    tr.add_argument('--runtime', default='L4,T4,CPU-HM', help='Comma-separated runtime preference order')
    tr.add_argument('--epochs', type=int, default=28)
    tr.add_argument('--folds', type=int, default=5)
    tr.add_argument('--hidden', type=int, default=64)
    tr.add_argument('--layers', type=int, default=4)
    tr.add_argument('--change-weight', type=float, default=3.5)

    pr = sub.add_parser('prepare-v2', help='Run parallel agent_tool.py init on a Colab GPU/CPU runtime')
    pr.add_argument('manifest_json', help='JSON file with {"set": ..., "set_design": ..., "units": [...]}')
    pr.add_argument('--runtime', default='L4,T4,CPU-HM')
    pr.add_argument('--workers', type=int, default=6)
    pr.add_argument('--top', type=int, default=40)
    pr.add_argument('--include-source-glb', action='store_true', help='also upload 40MB/unit high-poly source.glb (default: off, uses low-poly raw_rgb)')

    a = ap.parse_args(argv)
    rts = [x.strip() for x in a.runtime.split(',') if x.strip()]
    if a.cmd == 'train-gnn':
        rep = train_gnn_on_colab(
            dataset_path=Path(a.dataset),
            out_model=Path(a.out),
            runtimes=rts,
            epochs=a.epochs,
            folds=a.folds,
            hidden=a.hidden,
            layers=a.layers,
            change_weight=a.change_weight,
        )
        print(json.dumps({'status': 'ok', 'suspect_auc': rep.get('suspect_auc'),
                          'suspect_recall': rep.get('suspect_recall')}, indent=2))
    else:
        m = json.loads(Path(a.manifest_json).read_text(encoding='utf-8-sig'))
        cr = {(k.split('/')[0], k.split('/')[1]): Path(v) for k, v in (m.get('cross_race') or {}).items()}
        res = prepare_v2_on_colab(
            m['units'],
            set_id=m['set'],
            set_design_path=Path(m['set_design']) if m.get('set_design') else None,
            cr_priors=cr,
            runtimes=rts,
            workers=a.workers,
            top_patches=a.top,
            include_source_glb=a.include_source_glb,
        )
        print(json.dumps(res, indent=2))


if __name__ == '__main__':
    main()
