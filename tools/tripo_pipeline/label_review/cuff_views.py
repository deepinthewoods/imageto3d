"""Close-up sheets of the glove / boot cuffs of right_gauntlet_boot LODs: per race, the arm cuff and the leg cuff (wherever the
garment|skin boundary rings, largest 4) from 4 sides around the limb and from both ends along it, near clip plane through the
limb; top row = default labels, bottom row = with the edits file (changed faces outlined). For the colouring agents
(tools/tripo_pipeline/LABEL_REVIEW_GLOVES_BOOTS.md).

    python -X utf8 tools/tripo_pipeline/label_review/cuff_views.py <set> <out dir> [--lod 0p2]
"""
import json, subprocess, sys
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
ROOT = Path(r'F:/godot/blender/characters/imageto3d')
sys.path.insert(0, str(ROOT / 'tools/tripo_pipeline/label_review'))
import shell_complete as sc
from render import outlined, BLENDER
RB = ROOT / 'tools/tripo_pipeline/label_review/render_blender.py'
ROLES = ['base', 'primary', 'secondary', 'tertiary', 'accent']; HEX = ['E61923', '19D228', '1E41EB', 'F5DC14', 'E119DC']


red_override = {}


def tb(p):
    p = np.asarray(p, float); return np.stack([p[..., 0], -p[..., 2], p[..., 1]], -1)


def cuffs(lab, g, min_faces=4, top=6):
    """The garment|skin boundary rings: faces with a neighbour on the other side of base / garment, grouped into connected
    rings, largest first (a gauntlet cuff, a boot top, the glove's wrist / finger edges...)."""
    b = {i for i in range(len(lab)) if any((lab[j] == 'base') != (lab[i] == 'base') for j, _ in g['nb'][i])}
    seen, rings = set(), []
    for s0 in sorted(b):
        if s0 in seen:
            continue
        st, ring = [s0], []
        seen.add(s0)
        while st:
            i = st.pop(); ring.append(i)
            for j, _ in g['nb'][i]:
                if j in b and j not in seen:
                    seen.add(j); st.append(j)
        if len(ring) >= min_faces:
            rings.append(ring)
    return sorted(rings, key=len, reverse=True)[:top]


def ring_views(C, ring, H):
    """centre, size and 6 view directions of a ring: 4 around it (perpendicular to the limb axis = the ring's least-spread
    direction) and 2 along the axis, looking into the opening from either end."""
    P = C[ring]; c = P.mean(0)
    _, _, vt = np.linalg.svd(P - c, full_matrices=False)
    ax = vt[2]; u = vt[0]; w = np.cross(ax, u)
    ext = max(float(np.percentile(np.linalg.norm(P - c, axis=1), 90)), .02 * H)
    return c, ext, [('side 1', u), ('side 2', w), ('side 3', -u), ('side 4', -w), ('along +', ax), ('along -', -ax)]


def sheet(edit, out):
    ed = json.loads(Path(edit).read_text(encoding='utf-8'))
    red = red_override.get(str(edit), Path(edit).parent.parent)
    v, f, orig = sc.lr.read_glb(red / f"lod_error_{ed['lod']}.glb")
    final = orig.copy()
    for k, r in ed['faces'].items():
        final[int(k)] = r
    g = sc.geometry(v, f)
    z = np.load(red / f"lod_error_{ed['lod']}_colors.npz")
    names = [str(x) for x in z['body_part_names']]
    part = [names[k] if 0 <= k < len(names) else '' for k in z['body_part_glb_order']] if len(z['body_part_glb_order']) == len(f) else [''] * len(f)
    changed = [i for i in range(len(f)) if final[i] != orig[i]]
    out = Path(out).resolve(); work = out.parent / (out.stem + '_w'); work.mkdir(parents=True, exist_ok=True)
    VB = tb(v); H = np.ptp(VB, 0).max(); C = VB[f].mean(1)
    np.savez(work / 'mesh.npz', v=VB, f=f, mat=np.array([ROLES.index(r) for r in orig]))
    rings = cuffs(final, g)
    tiles = []; names_t = []
    for k, ring in enumerate(rings):
        tgt, ext, views = ring_views(C, ring, H)
        for nm, d in views:
            d = np.asarray(d, float) / np.linalg.norm(d)
            up = [0, 0, 1] if abs(d[2]) < .9 else [0, 1, 0]
            for row in ('before', 'after'):
                ov = [[i, ROLES.index(final[i])] for i in changed] if row == 'after' else None
                pth = work / f'{k}_{nm}_{row}.png'
                tiles.append({'out': str(pth), 'loc': (tgt - d * 2 * H).tolist(), 'dir': d.tolist(), 'up': up, 'ortho': 3.2 * ext,
                              'clip_start': 2 * H - 1.6 * ext, 'clip_end': 4 * H, 'override': ov, 'mask_faces': changed or None, 'wire': True})
            names_t.append((k, nm, len(ring)))
    spec = {'mesh': str(work / 'mesh.npz'), 'colors': [[int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)] for h in HEX], 'dim': .6,
            'resolution': [260, 260], 'wire_thickness': H * .0008, 'tiles': tiles}
    (work / 'spec.json').write_text(json.dumps(spec))
    r = subprocess.run([BLENDER, '-b', '--factory-startup', '--python', str(RB), '--', str(work / 'spec.json')], capture_output=True, text=True)
    if 'RENDER_DONE' not in r.stdout:
        print(r.stdout[-1500:]); raise SystemExit(1)
    W = 260; nring = max(len(rings), 1)
    im = Image.new('RGB', (W * 6, nring * (2 * W + 30)), 'white'); dr = ImageDraw.Draw(im)
    for k, nm, nr in names_t:          # one block per ring: views across, defaults (top) / with edits (bottom)
        col = [n for kk, n, _ in names_t if kk == k].index(nm); y0 = k * (2 * W + 30)
        dr.text((col * W + 3, y0 + 2), f'ring {k} ({nr} faces) {nm}', fill='black')
        for j, row in enumerate(('before', 'after')):
            pth = work / f'{k}_{nm}_{row}.png'
            im.paste(outlined(pth) if changed else Image.open(pth), (col * W, y0 + 16 + j * (W + 4)))
    im.save(out); return out, len(changed)


if __name__ == '__main__':
    import argparse
    a = argparse.ArgumentParser(); a.add_argument('set'); a.add_argument('out'); a.add_argument('--lod', default='0p2')
    a = a.parse_args()
    od = Path(a.out); od.mkdir(parents=True, exist_ok=True)
    for red in sorted((ROOT / 'models' / a.set).glob('*/*/right_gauntlet_boot/reduced')):
        race = red.parts[-3]
        e = red / 'label_edits' / f'lod_{a.lod}.json'
        if not e.is_file():          # no edits yet: an empty edits record, both rows show the defaults
            tmp = od / f'_{race}_noedits' / 'reduced' / 'label_edits'; tmp.mkdir(parents=True, exist_ok=True)
            e = tmp / f'lod_{a.lod}.json'
            e.write_text(json.dumps({'lod': a.lod, 'faces': {}}), encoding='utf-8')
            red_override[str(e)] = red
        print(race, sheet(e, od / f'{race}.png'))
