"""Contact sheets of a LOD's suspect label patches, for an AI reviewer (label review stage, user request 2026-11-27).

For one review dir (suspects.json + face_scores.npz from suspects.py) renders, in parallel Blender processes (render_blender.py,
Workbench, flat role colours):
  * per patch two tiles from along the patch's mean normal (geometry nearer the camera than the patch's surroundings is clipped away):
    CLOSE (about 3.5x the patch extent, triangle wireframe) and CONTEXT (wider, everything except the patch greyed out); the patch is
    outlined black/white in both, its own colour unchanged;
  * sheets/sheet_NN.png: 12 patches per sheet, captioned "#id current -> candidates | cues";
  * overview.png: the whole LOD from the four concept-like cameras and from below front / below back, all rendered patches outlined
    and numbered where visible;
  * views.png + views.json: the job's design view images (the design reference) and where they live;
  * task.md: what the reviewing agent judges and the decisions.json format.

    python -X utf8 tools/tripo_pipeline/label_review/render.py <review dir> [--top 50] [--procs 4]
    python -X utf8 tools/tripo_pipeline/label_review/render.py --module <module dir> --lod 0p2 [--labels original] [--top 50]
        (runs suspects.py first)
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common as C  # noqa: E402

BLENDER = os.environ.get('BLENDER', r'C:\Program Files\Blender Foundation\Blender 4.4\blender.exe')
TILE = 300
PER_SHEET = 12
COLS = 3
# view directions in Blender coords (camera looks along dir). The GLB front faces glTF +Z = Blender -Y.
OVERVIEW = [('front', (0, 1, 0)), ('front_three_quarter', (-0.5, 0.5, -0.7071)), ('back', (0, -1, 0)),
            ('back_three_quarter', (-0.5, -0.5, 0.7071)), ('below_front', (0, 0.55, 0.835)), ('below_back', (0, -0.55, 0.835))]


def to_blender(p):
    p = np.asarray(p, float)
    return np.stack([p[..., 0], -p[..., 2], p[..., 1]], -1)


def hex_rgb(h):
    h = h.lstrip('#')
    return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def font(size):
    for name in ('arial.ttf', 'DejaVuSans.ttf', 'segoeui.ttf'):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def select(patches: list[dict], top: int) -> list[dict]:
    """Every Lips patch (each Lips change is judged) + the `top` most suspicious other patches, in suspects.json order."""
    others = [p for p in patches if not p.get('lips') and not p.get('stud')][:top]
    keep = {id(p) for p in others}
    return [p for p in patches if p.get('lips') or p.get('stud') or id(p) in keep]      # Lips and stud patches: all of them


def outlined(png: Path, inner=2, outer=5) -> Image.Image:
    """The tile with a white then black halo drawn just OUTSIDE the patch mask (<tile>.mask.png), so the patch colour stays visible."""
    im = Image.open(png).convert('RGB')
    mp = png.with_name(png.stem + '.mask.png')
    if not mp.is_file():
        return im
    m = Image.open(mp).convert('L').point(lambda v: 255 if v > 127 else 0)
    if not m.getbbox():
        return im
    d1 = m.filter(ImageFilter.MaxFilter(2 * inner + 1))
    d2 = d1.filter(ImageFilter.MaxFilter(2 * (outer - inner) + 1))
    im.paste((255, 255, 255), mask=ImageChops.subtract(d1, m))
    im.paste((0, 0, 0), mask=ImageChops.subtract(d2, d1))
    return im


def patch_camera(pt, lod, VB, H, centre):
    c = to_blender(pt['centroid'])
    n = to_blender(pt['normal'])
    if np.linalg.norm(n) < 0.3:          # mixed normals: look from outside the body axis, horizontally
        n = c - centre; n[2] = 0
    n = n / (np.linalg.norm(n) or 1)
    ext = float(pt['extent'])
    D = 2.0 * H
    close = max(3.5 * ext, 0.10 * H)
    clip_r = max(1.5 * ext, 0.07 * H)
    return c, n, D, close, clip_r


def anchor_point(pt, lod):
    fs = np.array(pt['faces'])
    c = np.array(pt['centroid'])
    k = fs[np.argmin(np.linalg.norm(lod.centroid[fs] - c, axis=1))]
    return to_blender(lod.centroid[k] + lod.normal[k] * lod.h * 0.002)


def run_blender(specs, procs):
    t = time.time()
    running = []
    for sp in specs:
        log = open(sp + '.log', 'w', encoding='utf-8')     # a file, not a pipe: a full pipe would block Blender
        running.append((subprocess.Popen([BLENDER, '-b', '--factory-startup', '--python', str(HERE / 'render_blender.py'), '--', sp],
                                         stdout=log, stderr=subprocess.STDOUT), log))
        while len([p for p, _ in running if p.poll() is None]) >= procs:
            time.sleep(0.2)
    fails = []
    for (p, log), sp in zip(running, specs):
        p.wait()
        log.close()
        out = Path(sp + '.log').read_text(encoding='utf-8', errors='replace')
        if p.returncode != 0 or 'RENDER_DONE' not in out:
            fails.append((sp, out[-2000:]))
    if fails:
        raise RuntimeError('blender failed: ' + '\n'.join(f'{s}: {o}' for s, o in fails))
    return time.time() - t


def render(review_dir: Path, top: int = 50, procs: int = 4) -> dict:
    t0 = time.time()
    review_dir = Path(review_dir).resolve()
    sj = json.loads((review_dir / 'suspects.json').read_text(encoding='utf-8'))
    md = C.MODELS / sj['set'] / sj['job'] / sj['race'] / sj['module']
    lod = C.Lod(md, sj['lod'])
    z = np.load(review_dir / 'face_scores.npz')
    lab = z['labels']
    before = z['labels_before_lips'] if 'labels_before_lips' in z.files else lab
    roles = list(sj['roles'])
    for r in sorted((set(lab.tolist()) | set(before.tolist())) - set(roles)):
        roles.append(r)
    hexes = {r: sj['hex'].get(r, C.DEFAULT_HEX.get(r, '#808080')) for r in roles}
    ri = {r: k for k, r in enumerate(roles)}
    VB = to_blender(lod.vw)
    H = float(np.ptp(VB, axis=0).max())
    centre = (VB.min(0) + VB.max(0)) / 2
    tiles_dir = review_dir / 'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='lr_', dir=str(review_dir)))
    mesh = tmp / 'mesh.npz'
    np.savez(mesh, v=VB, f=lod.fw, mat=np.array([ri[str(x)] for x in lab], np.int32))
    patches = select(sj['patches'], top)
    tiles = []
    for pt in patches:
        c, n, D, close, clip_r = patch_camera(pt, lod, VB, H, centre)
        loc = (c + n * D).tolist()
        pid = pt['patch']
        fs = np.array(pt['faces'])
        probe = to_blender(lod.centroid[fs[np.linspace(0, len(fs) - 1, min(8, len(fs))).astype(int)]]).tolist()
        common = {'loc': loc, 'dir': (-n).tolist(), 'target': c.tolist(), 'probe': probe, 'mask_faces': pt['faces'],
                  'clip_end': D + 2 * H}
        tiles.append({**common, 'out': str(tiles_dir / f'p{pid:03d}_close.png'), 'ortho': close, 'clip_start': D - clip_r,
                      'wire': True})
        ctx = {**common, 'out': str(tiles_dir / f'p{pid:03d}_context.png'), 'ortho': min(max(0.45 * H, 2.5 * close), 1.1 * H),
               'clip_start': D - max(clip_r, 0.2 * H), 'dim_except': pt['faces']}
        if pt.get('lips'):            # Lips patch: the right tile shows it BEFORE Lips (same framing as the close-up)
            ctx.update({'ortho': close, 'clip_start': D - clip_r, 'dim_except': None, 'wire': True,
                        'override': [[i, ri[str(before[i])]] for i in pt['faces']]})
        tiles.append(ctx)
    all_faces = sorted({i for pt in patches for i in pt['faces']})
    anchors = [anchor_point(pt, lod).tolist() for pt in patches]
    for name, dvec in OVERVIEW:
        dv = np.array(dvec, float); dv /= np.linalg.norm(dv)
        tiles.append({'out': str(tiles_dir / f'overview_{name}.png'), 'loc': (centre - dv * 3 * H).tolist(), 'dir': dv.tolist(),
                      'ortho': 1.08 * H, 'clip_start': 0.01, 'clip_end': 10 * H, 'mask_faces': all_faces,
                      'project': anchors, 'project_tol': 0.01 * H, 'project_out': str(tmp / f'proj_{name}.json'), 'res': 'overview'})
    base = {'mesh': str(mesh), 'colors': [hex_rgb(hexes[r]) for r in roles], 'dim': 0.78, 'engine': 'BLENDER_WORKBENCH',
            'wire_thickness': 0.0007 * H}
    specs = []
    patch_tiles = [t for t in tiles if t.get('res') != 'overview']
    ov_tiles = [t for t in tiles if t.get('res') == 'overview']
    k = max(1, procs)
    chunks = [patch_tiles[i::k] for i in range(k)]
    for i, ch in enumerate(chunks):
        if not ch:
            continue
        sp = tmp / f'spec_{i}.json'
        sp.write_text(json.dumps({**base, 'resolution': [TILE, TILE], 'tiles': ch}), encoding='utf-8')
        specs.append(str(sp))
    sp = tmp / 'spec_ov.json'
    sp.write_text(json.dumps({**base, 'resolution': [480, 640], 'tiles': ov_tiles}), encoding='utf-8')
    specs.append(str(sp))
    bt = run_blender(specs, procs + 1)
    visible = overview_sheet(review_dir, tiles_dir, tmp, patches, lod, VB, H)
    sheets = contact_sheets(review_dir, tiles_dir, patches, hexes, roles, sj)
    views = view_sheet(review_dir, sj)
    write_task(review_dir, sj, patches, sheets, views, visible)
    for m in tiles_dir.glob('*.mask.png'):     # only needed for the outlines drawn above
        m.unlink()
    for p in tmp.iterdir():
        p.unlink()
    tmp.rmdir()
    info = {'patches_rendered': len(patches), 'sheets': [str(s) for s in sheets], 'overview': str(review_dir / 'overview.png'),
            'views': views, 'blender_seconds': round(bt, 1), 'seconds': round(time.time() - t0, 1)}
    (review_dir / 'render.json').write_text(json.dumps(info, indent=1), encoding='utf-8')
    return info


def overview_sheet(review_dir, tiles_dir, tmp, patches, lod, VB, H):
    f = font(15)
    ims = []
    visible = {pt['patch']: [] for pt in patches}
    for name, dvec in OVERVIEW:
        im = outlined(tiles_dir / f'overview_{name}.png', 1, 3)
        dr = ImageDraw.Draw(im)
        proj = json.loads((tmp / f'proj_{name}.json').read_text(encoding='utf-8'))
        for pt, (x, y, vis) in zip(patches, proj):
            if not vis:                      # the patch's central face is hidden from this camera
                continue
            visible[pt['patch']].append(name)
            s = str(pt['patch'])
            w = dr.textlength(s, font=f)
            dr.rectangle([x + 4, y - 9, x + 8 + w, y + 9], fill=(255, 255, 255), outline=(0, 0, 0))
            dr.text((x + 6, y - 8), s, fill=(0, 0, 0), font=f)
        dr.text((6, 4), name.replace('_', ' '), fill=(255, 255, 255), font=font(18))
        ims.append(im)
    w, h = ims[0].size
    sheet = Image.new('RGB', (w * 3, h * 2), (40, 40, 40))
    for i, im in enumerate(ims):
        sheet.paste(im, ((i % 3) * w, (i // 3) * h))
    sheet.save(review_dir / 'overview.png')
    return visible


def contact_sheets(review_dir, tiles_dir, patches, hexes, roles, sj):
    out_dir = review_dir / 'sheets'
    out_dir.mkdir(exist_ok=True)
    for old in out_dir.glob('sheet_*.png'):
        old.unlink()
    cap_h = 44
    cell_w, cell_h = 2 * TILE + 6, TILE + cap_h
    f, fs = font(16), font(13)
    sheets = []
    for s0 in range(0, len(patches), PER_SHEET):
        group = patches[s0:s0 + PER_SHEET]
        rows = (len(group) + COLS - 1) // COLS
        legend_h = 30
        sheet = Image.new('RGB', (COLS * cell_w, rows * cell_h + legend_h), (28, 28, 28))
        dr = ImageDraw.Draw(sheet)
        x = 8
        for r in roles:
            if r == 'uncertain':
                continue
            dr.rectangle([x, 8, x + 18, 24], fill=hexes[r], outline=(255, 255, 255))
            dr.text((x + 24, 8), r, fill=(230, 230, 230), font=fs)
            x += 34 + int(dr.textlength(r, font=fs)) + 10
        dr.text((x + 10, 8), f"{sj['set'][:40]} / {sj['race']} / {sj['module']} / LOD {sj['lod']} ({sj['labels']} labels)  "
                f"left: close-up (wireframe), right: context (rest greyed; Lips patches: before Lips). Patch = outlined black/white.",
                fill=(200, 200, 200), font=fs)
        for k, pt in enumerate(group):
            cx, cy = (k % COLS) * cell_w, legend_h + (k // COLS) * cell_h
            for j, kind in enumerate(('close', 'context')):
                im = outlined(tiles_dir / f"p{pt['patch']:03d}_{kind}.png")
                sheet.paste(im, (cx + j * (TILE + 2), cy))
            cands = ' / '.join(pt['candidates'][:3]) or '-'
            if pt.get('lips'):
                cands = f"LIPS, was {pt['lips']['from']} (right tile)"
            dr.rectangle([cx, cy + TILE, cx + cell_w - 6, cy + TILE + cap_h - 4], fill=(255, 236, 200) if pt.get('lips') else (245, 245, 245))
            dr.rectangle([cx + 4, cy + TILE + 4, cx + 22, cy + TILE + 22], fill=hexes.get(pt['role'], '#808080'), outline=(0, 0, 0))
            dr.text((cx + 28, cy + TILE + 3), f"#{pt['patch']}  {pt['role']} -> {cands}   ({pt['n_faces']} faces{', ' + pt['body_part'] if pt['body_part'] else ''})",
                    fill=(0, 0, 0), font=f)
            dr.text((cx + 6, cy + TILE + 23), ', '.join(pt['reasons'])[:95] or '-', fill=(70, 70, 70), font=fs)
        p = out_dir / f'sheet_{s0 // PER_SHEET + 1:02d}.png'
        sheet.save(p)
        sheets.append(p)
    return sheets


def view_sheet(review_dir, sj):
    v = C.view_images(sj['set'], sj['job'], sj['race'], sj['module'])
    (review_dir / 'views.json').write_text(json.dumps(v, indent=1), encoding='utf-8')
    ims = [(n, Image.open(p).convert('RGBA')) for n, p in v['views'].items()]
    if ims:
        size = 420
        sheet = Image.new('RGB', (size * len(ims), size + 24), (235, 235, 235))
        dr = ImageDraw.Draw(sheet)
        for i, (n, im) in enumerate(ims):
            im.thumbnail((size, size))
            bg = Image.new('RGBA', im.size, (235, 235, 235, 255))
            bg.alpha_composite(im)
            sheet.paste(bg.convert('RGB'), (i * size + (size - im.size[0]) // 2, 24))
            dr.text((i * size + 6, 4), n, fill=(0, 0, 0), font=font(16))
        sheet.save(review_dir / 'views.png')
    return v


# shown in task.md only when a rendered patch has the cue (outfits; suspects.RULE_CLASS_MODULES). User's corrections 2026-11-29: on three
# sandal outfits the user set 238 garment faces of the foot to skin; over all approved outfits 286 of 3446 riser faces became skin.
RISER_RULE = (
    '- **Cue `riser`** (the hem-riser rule made the face garment although the texture saw skin; `base` is the first candidate): '
    'on sandals and open shoes these are often the SIDES of the foot between the straps, on a hem a strip of the limb beside the '
    'edge. Of a sandal only the sole slab and the strap bands are garment; the top of the foot, the toes and the sides of the foot '
    'between two straps are skin. Recolour a riser patch `base` when the render shows it lying on the skin surface of the foot / '
    'limb (it continues the skin beside it); keep it when it is the side wall of a strap or of the sole, or when you cannot tell '
    '(most riser faces are right: the user changed 1 in 12). A red face that interrupts a strap band takes the strap colour.')


EDITS_NOTE = " + the user's saved edits"


def write_task(review_dir, sj, patches, sheets, views, visible):
    guide = C.ROOT / 'tools' / 'tripo_pipeline' / 'LABEL_REVIEW_GUIDE.md'
    lines = [
        f"# Label review task: {sj['set']} / {sj['race']} / {sj['module']} / LOD {sj['lod']}", '',
        f"Labels shown: **{sj['labels']}** (GLB defaults{EDITS_NOTE if sj['labels'] == 'current' else ''})"
        f"{' + the Lips tool at strength 100' if sj.get('lips_strength') else ''}. "
        f"{len(patches)} patches rendered: {sum(1 for p in patches if p.get('lips'))} Lips patches (all of them) + the "
        f"{sum(1 for p in patches if not p.get('lips'))} most suspicious others (of {len(sj['patches'])} found).", '',
        '**Starting point.** The Lips tool at strength 100 has already been applied to these labels (the user: "lips on a hundred is a '
        'good starting point"); its changes WILL be written unless you revert them. Your job: correct what is left, including bad Lips '
        'changes. Patches captioned `LIPS (was <role>)` (orange caption) are Lips changes: their right tile shows the same view BEFORE '
        'Lips. Keep a Lips change when it is a thin strip / lip / edge of one layer lying on another that takes the outer layer\'s colour; '
        '`revert` it when it flipped a broad flat panel or a region that clearly belongs to the other piece (known failure: a whole chest '
        'panel flipping colour; on soft outfits more than half of the Lips changes were undone by the user).', '',
        '## What you have', '',
        f"- `views.png` (paths in `views.json`): the job's four design views = the intended design. Colours are material ROLES, "
        'not final colours: red = bare body (base), green = primary, blue = secondary, yellow = tertiary, magenta = accent.',
        '- `overview.png`: the whole LOD from front / front-three-quarter / back / back-three-quarter / below-front / below-back, '
        'every rendered patch outlined and numbered where it faces that camera.',
        '- `sheets/sheet_NN.png`: per patch a close-up (left, triangle wireframe) and a context view (right, the rest greyed out), '
        'both looking along the patch normal with nearer geometry clipped away. The patch is outlined black/white; its own colour is '
        'unchanged. Caption: `#id current_role -> candidate roles (best first) (faces, body part)` and the cues that flagged it.',
        '- `suspects.json`: per patch `faces` (GLB draw-order indices), `role`, `candidates`, `border` (share of its border per '
        'neighbouring role), `reasons`, scores, `centroid` / `normal` (glTF: +Y up, +Z front).', '',
        '## How to judge each patch', '',
        f'Read `{guide.relative_to(C.ROOT).as_posix()}` first. In short:',
        '- **Lips between layers** take the OUTER layer\'s colour: a thin strip where one piece lies on another (collar, strap, '
        'tasset edge). A broad flat panel that Lips flipped is usually wrong: revert it.',
        '- **Undercarriage / inner surfaces** (below, between the legs, inner thighs, under tassets / sleeves): an unseen surface takes '
        'the colour of the visible surface of the SAME piece it continues; bare skin is `base`.',
        '- **Rare role** patches (a colour with a tiny share of the model): keep only where the design views really show that colour.',
        '- **Odd single panels** coloured differently from the design: recolour to the design\'s colour for that piece.',
        '- **Teeth / sawtooth**: obvious single triangles of another colour and sawtooth runs along a boundary take the surrounding '
        'colour; thin, slightly ragged decorative trim that the design has is WANTED: keep it.',
        '- **Studs / rivets** are one colour, whole bump.',
        # the user's corrections of 26 approved sets (2026-11-29): 309 of 1455 skin -> garment recolours at openings were painted back
        '- **Openings (sleeve ends, armholes, collar, trouser / skirt hems)**: the RIM is garment, the LIMB is skin. The rim is the '
        "garment's own thickness: the ring of faces between its outer surface and the concave crease where the limb goes in, in the "
        'colour of the piece, even where the cameras saw red. Faces of the limb itself stay `base`: they continue the arm / leg / neck '
        'surface smoothly, or they are the flat red "floor" seen deep inside a wide sleeve or trouser leg from its end. The cue '
        '`skin_continues` marks skin that runs smoothly into a large bare-skin surface: the user painted about half of the '
        'recolours of such patches back (e.g. "inner rim of the trouser cuff", "rim of the sleeve opening"), so keep them unless the '
        'render shows a WALL of the garment. A thin red ring at a sleeve or trouser end that you cannot tell from the limb: keep. The '
        'armpit gap between chest plate and arm tube takes the chest colour (user, plate_basic_05). But knee cops are open at the BACK '
        'of the knee: red there is leg skin.',
        *([RISER_RULE] if any(p.get('rule') == 'riser' for p in patches) else []),
        '- **Each colour stays inside its own shape**: colour spilling over a piece edge onto the next piece takes that piece\'s colour.',
        '- Heads, hands, feet, forearms (armour) are almost never wrong; front-facing faces are the least often wrong.',
        '- When unsure, `keep` with low confidence: a wrong recolour costs the user more than a missed one.', '',
        '## Answer format', '',
        'Write `decisions.json` in this folder: a JSON list with one entry per patch you judged (judge every rendered patch):', '',
        '```json',
        '[{"patch": 1, "decision": "recolour", "role": "secondary", "confidence": 0.8, "reason": "lip of the strap over the chest plate"},',
        ' {"patch": 2, "decision": "keep", "role": null, "confidence": 0.6, "reason": "yellow trim is in the design"}]',
        '```', '',
        f"`decision` is `keep`, `recolour`, `revert` or `partial`; `role` (for recolour) is one of {', '.join(r for r in sj['roles'])}; "
        '`revert` (Lips patches only) gives every face its role before Lips; `keep` on a Lips patch keeps the Lips change. '
        '`confidence` 0-1; `reason` one short line (it is stored next to the edits for the user). A recolour applies to the WHOLE patch. '
        'When only PART of a patch is wrong (e.g. just the stud sides, one end of a strip), answer `partial` and describe in `reason` '
        'which faces should become which role (e.g. "partial: lower 3 triangles -> tertiary, rest is fine"): nothing is changed, the '
        'patch is flagged for a person. '
        'The edits written = the Lips changes you did not revert + your recolours; faces the user already edited are never changed.', '',
        '## Patches', '',
        '| # | role | candidates | faces | body part | cues | seen in overview |', '|---|---|---|---:|---|---|---|']
    for pt in patches:
        lines.append(f"| {pt['patch']} | {pt['role']}{' (Lips, was ' + pt['lips']['from'] + ')' if pt.get('lips') else ''} | "
                     f"{', '.join(pt['candidates'][:3])} | {pt['n_faces']} | {pt['body_part']} | "
                     f"{', '.join(pt['reasons'])} | {', '.join(visible.get(pt['patch'], [])) or '-'} |")
    lines += ['', 'Sheets: ' + ', '.join(f'`sheets/{s.name}`' for s in sheets), '',
              f"Design views: {views.get('dir') or 'not found'}"]
    (review_dir / 'task.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('review_dir', nargs='?')
    ap.add_argument('--module')
    ap.add_argument('--lod')
    ap.add_argument('--labels', choices=('original', 'current'), default='current')
    ap.add_argument('--top', type=int, default=50)
    ap.add_argument('--procs', type=int, default=4)
    a = ap.parse_args(argv)
    if a.module:
        import suspects as SU
        lod = C.Lod(Path(a.module), a.lod)
        res = SU.suspects(lod, a.labels)
        rd = C.out_dir(Path(a.module), a.lod)
        SU.write(res, rd)
    else:
        rd = Path(a.review_dir)
    info = render(rd, a.top, a.procs)
    print(json.dumps(info, indent=1))


if __name__ == '__main__':
    main()
