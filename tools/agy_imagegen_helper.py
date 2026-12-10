#!/usr/bin/env python3
"""Antigravity (Gemini) image-generation helper for tools/view_batch.py (switchable backend alongside Codex).

Subcommands:
    python -X utf8 tools/agy_imagegen_helper.py run <job-name> <prompt-file> [ref1 ...]
        Runs one headless Antigravity CLI (`agy -p`) job that delegates raster edits to Antigravity's
        built-in `image-generator` subagent (Gemini image model) and converts outputs to native-size RGBA PNGs.
        Writes the exact same `.codex_jobs/<job>/{prompt.md,log.txt,result.md,exit_code,.done}` contract as
        `tools/codex_imagegen.sh` so `tools/view_batch.py` tracks, validates, and retries it transparently.

    python -X utf8 tools/agy_imagegen_helper.py postprocess <src_img> <dst_png> --base <base_png> [--bg black|corner]
        Converts an opaque image produced by Gemini `image-generator` (e.g. 1024x1024 RGB JPEG on solid black)
        into a crisp native-size RGBA PNG matching `--base` (e.g. 1254x1254 RGBA with transparent background)
        and validates it with `tools/png_check.py`.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import png_check  # noqa: E402

DEFAULT_MODEL = 'gemini-4-neon-medium'


def flatten_reference(src: Path, dst: Path, bg_rgb: tuple[int, int, int] = (0, 0, 0)) -> tuple[int, int]:
    """Composite a transparent RGBA PNG onto a solid background colour so Gemini edits never paint a checkerboard.
    Returns the original (width, height)."""
    from PIL import Image

    with Image.open(src) as im:
        size = im.size
        rgba = im.convert('RGBA')
        canvas = Image.new('RGBA', size, (*bg_rgb, 255))
        canvas.alpha_composite(rgba)
        dst.parent.mkdir(parents=True, exist_ok=True)
        canvas.convert('RGB').save(dst, format='PNG')
        return size


def _border_bg_color(rgb) -> tuple[float, float, float]:
    import numpy as np

    top = rgb[0, :, :]
    bot = rgb[-1, :, :]
    left = rgb[:, 0, :]
    right = rgb[:, -1, :]
    border = np.concatenate([top, bot, left, right], axis=0)
    med = np.median(border, axis=0)
    return float(med[0]), float(med[1]), float(med[2])


def remove_solid_background(im, bg_mode: str = 'black', tol: float = 34.0, fringe_tol: float = 68.0):
    """Border-seeded flood fill removing a uniform solid background (pure black by default) with 1px edge de-fringing.
    Never touches interior dark pixels that are not connected to the image edges."""
    import numpy as np
    from PIL import Image

    rgb = np.asarray(im.convert('RGB'), dtype=np.float32)
    h, w, _ = rgb.shape
    if bg_mode == 'black':
        bg = np.array([0.0, 0.0, 0.0], dtype=np.float32)
    else:
        bg = np.array(_border_bg_color(rgb), dtype=np.float32)

    dist = np.linalg.norm(rgb - bg[None, None, :], axis=2)
    cand = dist <= tol

    # Fast 4-connected BFS from all border pixels that match background
    bg_mask = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        if cand[0, x] and not bg_mask[0, x]:
            bg_mask[0, x] = True
            q.append((0, x))
        if cand[h - 1, x] and not bg_mask[h - 1, x]:
            bg_mask[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(1, h - 1):
        if cand[y, 0] and not bg_mask[y, 0]:
            bg_mask[y, 0] = True
            q.append((y, 0))
        if cand[y, w - 1] and not bg_mask[y, w - 1]:
            bg_mask[y, w - 1] = True
            q.append((y, w - 1))

    while q:
        y, x = q.popleft()
        if y > 0 and cand[y - 1, x] and not bg_mask[y - 1, x]:
            bg_mask[y - 1, x] = True
            q.append((y - 1, x))
        if y + 1 < h and cand[y + 1, x] and not bg_mask[y + 1, x]:
            bg_mask[y + 1, x] = True
            q.append((y + 1, x))
        if x > 0 and cand[y, x - 1] and not bg_mask[y, x - 1]:
            bg_mask[y, x - 1] = True
            q.append((y, x - 1))
        if x + 1 < w and cand[y, x + 1] and not bg_mask[y, x + 1]:
            bg_mask[y, x + 1] = True
            q.append((y, x + 1))

    # 1px boundary ring adjacent to bg_mask: softly anti-alias and un-premultiply dark fringe
    adj = np.zeros((h, w), dtype=bool)
    adj[1:, :] |= bg_mask[:-1, :]
    adj[:-1, :] |= bg_mask[1:, :]
    adj[:, 1:] |= bg_mask[:, :-1]
    adj[:, :-1] |= bg_mask[:, 1:]
    ring = adj & (~bg_mask)

    alpha = np.where(bg_mask, 0.0, 1.0).astype(np.float32)
    soft = ring & (dist < fringe_tol)
    if soft.any():
        a_soft = np.clip((dist[soft] - tol) / max(fringe_tol - tol, 1.0), 0.0, 1.0)
        alpha[soft] = a_soft
        # Un-premultiply RGB against bg where partial alpha > 0.05 so dark halos vanish
        nz = soft & (alpha > 0.05)
        if nz.any():
            a_col = alpha[nz, None]
            rgb[nz] = np.clip((rgb[nz] - (1.0 - a_col) * bg[None, :]) / a_col, 0.0, 255.0)

    out = np.empty((h, w, 4), dtype=np.uint8)
    out[:, :, :3] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(np.round(alpha * 255.0), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode='RGBA')


def resize_premultiplied_rgba(im, target_size: tuple[int, int]):
    """Resize RGBA using premultiplied alpha so LANCZOS never bleeds RGB from transparent pixels."""
    import numpy as np
    from PIL import Image

    if im.size == target_size:
        return im
    arr = np.asarray(im.convert('RGBA'), dtype=np.float32)
    a = arr[:, :, 3:4] / 255.0
    pm = np.empty_like(arr)
    pm[:, :, :3] = arr[:, :, :3] * a
    pm[:, :, 3:4] = arr[:, :, 3:4]
    channels = [Image.fromarray(np.clip(np.round(pm[:, :, c]), 0, 255).astype(np.uint8), mode='L')
                .resize(target_size, Image.Resampling.LANCZOS) for c in range(4)]
    res = np.stack([np.asarray(ch, dtype=np.float32) for ch in channels], axis=2)
    ra = res[:, :, 3:4] / 255.0
    rgb = np.where(ra > 1e-4, res[:, :, :3] / np.maximum(ra, 1e-4), 0.0)
    out = np.empty((target_size[1], target_size[0], 4), dtype=np.uint8)
    out[:, :, :3] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    out[:, :, 3] = np.clip(np.round(res[:, :, 3]), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode='RGBA')


def postprocess_image(src_path: Path, dst_path: Path, base_path: Path | None = None,
                      size: tuple[int, int] | None = None, bg_mode: str = 'black') -> dict:
    from PIL import Image

    if size is None and base_path is not None and base_path.is_file():
        with Image.open(base_path) as bim:
            size = bim.size
    with Image.open(src_path) as im:
        if im.mode == 'RGBA':
            # Already has alpha — check if it actually has transparent background; if opaque, key bg
            extrema = im.getchannel('A').getextrema()
            rgba = im.copy() if extrema[0] < 10 else remove_solid_background(im, bg_mode=bg_mode)
        else:
            rgba = remove_solid_background(im, bg_mode=bg_mode)
    if size is not None and rgba.size != size:
        rgba = resize_premultiplied_rgba(rgba, size)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_suffix('.tmp.png')
    rgba.save(tmp, format='PNG')
    os.replace(tmp, dst_path)
    problem = png_check.png_problem(dst_path)
    return {'path': str(dst_path), 'size': list(rgba.size), 'mode': rgba.mode, 'png_problem': problem}


def find_agy() -> str:
    found = shutil.which('agy') or shutil.which('agy.exe') or shutil.which('agy.EXE')
    if found:
        return found
    for cand in (
        Path.home() / 'AppData' / 'Local' / 'agy' / 'bin' / 'agy.EXE',
        Path.home() / 'AppData' / 'Local' / 'agy' / 'bin' / 'agy.exe',
    ):
        if cand.is_file():
            return str(cand)
    raise FileNotFoundError('agy CLI executable not found on PATH')


def build_adapter_prompt(orig_prompt: str, ref_pairs: list[tuple[Path, Path, tuple[int, int]]],
                         helper_py: Path, bg_mode: str = 'black') -> str:
    ref_lines = []
    for idx, (orig, flat, (w, h)) in enumerate(ref_pairs, 1):
        ref_lines.append(f'- Image {idx}: original `{orig.as_posix()}` ({w}x{h}) -> flattened solid-background copy for image-generator: `{flat.as_posix()}`')
    bg_desc = 'flat uniform solid pure black (#000000)' if bg_mode == 'black' else 'flat uniform solid background matching Image 1'
    refs_block = '\n'.join(ref_lines) if ref_lines else '(no reference images attached)'
    return f'''# BACKEND OVERRIDE: Gemini via Antigravity (`image-generator` subagent)

You are running via the **Antigravity Gemini image backend** instead of Codex.
Follow ALL design, coverage, camera, framing, record-writing, and scope rules in the original task prompt below, WITH THESE BACKEND ADAPTATIONS:

1. **Image generation tool:** Ignore instructions referencing Codex's `imagegen` skill or `~/.codex/generated_images/...`. Instead, invoke Antigravity's built-in **`image-generator`** subagent (`invoke_subagent` with `TypeName="image-generator"`) to generate or edit each requested image.
2. **Solid background (NEVER checkerboard):** Antigravity's `image-generator` saves opaque `.jpg` images (often 1024x1024). Pass the flattened solid-background reference copies below to `image-generator` and ALWAYS instruct `image-generator` to keep a **{bg_desc} background** with ZERO checkerboard, ZERO floor shadows, and ZERO background gradient.
3. **Convert every generated image to exact native RGBA PNG:** Immediately after `image-generator` replies with its saved image path, run this post-processor to remove the solid background cleanly and resize to the exact native dimensions of the base image (e.g. 1254x1254 RGBA PNG):
   ```
   python -X utf8 "{helper_py.as_posix()}" postprocess "<generated_image_path>" "<target_output_png>" --base "<matching_original_base_png>" --bg {bg_mode}
   ```
   Verify it returns `"png_problem": null`. (This post-processor replaces the Codex rule against resizing, because Gemini `generate_image` only outputs fixed-resolution JPEGs.)
4. **Records:** In `*_prompts.json` records, set `"tool": "antigravity:image-generator"` (instead of Codex imagegen).
5. **Capacity / quota errors:**
   - If `image-generator` fails with a transient **`HTTP 503 UNAVAILABLE`** / **`No capacity available`** error, wait **35 seconds** (e.g. run `python -c "import time; time.sleep(35)"`) and retry the `image-generator` call up to **2 times** before giving up — upstream 503 bursts usually clear in 30–45 seconds.
   - If `image-generator` fails with **`429` / `RESOURCE_EXHAUSTED` / `quota exceeded` / `Five Hour Limit`**, or if `HTTP 503 UNAVAILABLE` still fails after 2 retries, STOP immediately and report the exact error string in your final message so the batch runner pauses cleanly without counting an attempt.

## Attached Reference Images (in order)
{refs_block}

---

# ORIGINAL TASK PROMPT

{orig_prompt}
'''


def cmd_run(args) -> int:
    workdir = Path(os.environ.get('AGY_WORKDIR') or args.workdir or REPO).resolve()
    job = args.job
    prompt_src = Path(args.prompt_file).resolve()
    logdir = workdir / '.codex_jobs' / job
    if logdir.exists():
        print(f'job dir exists: {logdir} (pick a new job name)', file=sys.stderr)
        return 2
    logdir.mkdir(parents=True, exist_ok=True)
    orig_prompt = prompt_src.read_text(encoding='utf-8-sig')
    (logdir / 'prompt.md').write_text(orig_prompt, encoding='utf-8')

    bg_mode = os.environ.get('AGY_BG_MODE') or ('corner' if workdir != REPO else 'black')
    bg_rgb = (0, 0, 0) if bg_mode == 'black' else (255, 0, 255)
    refs_dir = logdir / 'refs_flat'
    ref_pairs: list[tuple[Path, Path, tuple[int, int]]] = []
    for idx, raw_ref in enumerate(args.refs, 1):
        ref_path = Path(raw_ref).resolve()
        flat_path = refs_dir / f'ref_{idx:02d}_{ref_path.stem}.png'
        try:
            size = flatten_reference(ref_path, flat_path, bg_rgb=bg_rgb)
        except Exception:
            flat_path = ref_path
            size = (1254, 1254)
        ref_pairs.append((ref_path, flat_path, size))

    wrapped = build_adapter_prompt(orig_prompt, ref_pairs, Path(__file__).resolve(), bg_mode=bg_mode)
    (logdir / 'agy_prompt.md').write_text(wrapped, encoding='utf-8')

    model = os.environ.get('AGY_MODEL') or DEFAULT_MODEL
    timeout_s = int(os.environ.get('AGY_TIMEOUT') or os.environ.get('CODEX_TIMEOUT') or '5400')
    try:
        agy_bin = find_agy()
    except FileNotFoundError as exc:
        (logdir / 'log.txt').write_text(f'{exc}\n', encoding='utf-8')
        (logdir / 'exit_code').write_text('127\n', encoding='utf-8')
        (logdir / '.done').touch()
        print(f'agy job {job} failed: {exc}', file=sys.stderr)
        return 127

    cmd = [agy_bin, '--dangerously-skip-permissions', '--model', model, '--output-format', 'text', '-p', wrapped]
    log_path = logdir / 'log.txt'
    result_path = logdir / 'result.md'
    code = 1
    try:
        with open(log_path, 'w', encoding='utf-8', errors='replace') as log_f:
            proc = subprocess.run(
                cmd,
                cwd=str(workdir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout_s,
                text=True,
                encoding='utf-8',
                errors='replace',
            )
            out = proc.stdout or ''
            log_f.write(out)
            result_path.write_text(out, encoding='utf-8')
            code = int(proc.returncode)
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or '') if isinstance(exc.stdout, str) else ''
        log_path.write_text(out + f'\n[agy_imagegen] timed out after {timeout_s}s\n', encoding='utf-8')
        result_path.write_text(out, encoding='utf-8')
        code = 124
    except Exception as exc:  # noqa: BLE001
        log_path.write_text(f'[agy_imagegen] launch error: {type(exc).__name__}: {exc}\n', encoding='utf-8')
        code = 1

    (logdir / 'exit_code').write_text(f'{code}\n', encoding='utf-8')
    (logdir / '.done').touch()
    print(f'agy job {job} finished: exit {code} ({logdir})')
    return code


def cmd_postprocess(args) -> int:
    size = None
    if args.size:
        w_s, h_s = args.size.lower().split('x', 1)
        size = (int(w_s), int(h_s))
    base = Path(args.base) if args.base else None
    res = postprocess_image(Path(args.src), Path(args.dst), base_path=base, size=size, bg_mode=args.bg)
    print(json.dumps(res), flush=True)
    return 0 if res['png_problem'] is None else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p_run = sub.add_parser('run')
    p_run.add_argument('--workdir', default=None)
    p_run.add_argument('job')
    p_run.add_argument('prompt_file')
    p_run.add_argument('refs', nargs='*')
    p_post = sub.add_parser('postprocess')
    p_post.add_argument('src')
    p_post.add_argument('dst')
    p_post.add_argument('--base', help='reference PNG whose exact native WxH dimensions to match')
    p_post.add_argument('--size', help='explicit WxH override (e.g. 1254x1254)')
    p_post.add_argument('--bg', choices=('black', 'corner'), default='black')
    args = ap.parse_args(argv)
    if args.cmd == 'run':
        return cmd_run(args)
    return cmd_postprocess(args)


if __name__ == '__main__':
    sys.exit(main())
