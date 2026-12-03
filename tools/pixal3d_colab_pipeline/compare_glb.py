"""Compare two textured GLBs from pixal3d (used to check that the GPU/CPU split gives the same model as a whole run).

    python compare_glb.py A.glb B.glb [--samples 200000] [--seed 1]

Prints vertex / face counts, bounding boxes, the symmetric surface distance (area-weighted points on each surface, nearest
point on the other's sample set; mean / p95 / max as a fraction of A's bounding-box diagonal) and the base-colour difference at
those matched points (mean / p95 absolute RGB difference, 0-255). Exit 0 always; the numbers are the result.
"""
import argparse
import io
import json
import struct
import sys

import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

COMPONENTS = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}


def load(path):
    data = open(path, 'rb').read()
    magic, _, _ = struct.unpack_from('<III', data, 0)
    assert magic == 0x46546C67, 'not a GLB'
    size, _ = struct.unpack_from('<II', data, 12)
    gltf = json.loads(data[20:20 + size])
    offset = 20 + size
    bsize, _ = struct.unpack_from('<II', data, offset)
    binary = data[offset + 8:offset + 8 + bsize]

    def view(index):
        v = gltf['bufferViews'][index]
        return binary[v.get('byteOffset', 0):v.get('byteOffset', 0) + v['byteLength']]

    def accessor(index):
        a = gltf['accessors'][index]
        raw = view(a['bufferView'])
        arr = np.frombuffer(raw, COMPONENTS[a['componentType']], a['count'] * WIDTH[a['type']], a.get('byteOffset', 0))
        return arr.reshape(a['count'], WIDTH[a['type']]) if WIDTH[a['type']] > 1 else arr

    prim = gltf['meshes'][0]['primitives'][0]
    pos = accessor(prim['attributes']['POSITION']).astype(np.float64)
    faces = accessor(prim['indices']).astype(np.int64).reshape(-1, 3)
    uv = accessor(prim['attributes']['TEXCOORD_0']).astype(np.float64) if 'TEXCOORD_0' in prim['attributes'] else None
    image = None
    material = gltf.get('materials', [{}])[prim.get('material', 0)] if gltf.get('materials') else {}
    tex = ((material.get('pbrMetallicRoughness') or {}).get('baseColorTexture') or {}).get('index')
    if tex is not None:
        source = gltf['textures'][tex].get('source')
        if source is None:
            source = next(iter((gltf['textures'][tex].get('extensions') or {}).values()), {}).get('source')
        image = np.asarray(Image.open(io.BytesIO(view(gltf['images'][source]['bufferView']))).convert('RGB'), dtype=np.float64)
    return pos, faces, uv, image


def sample(pos, faces, uv, image, count, rng):
    a, b, c = pos[faces[:, 0]], pos[faces[:, 1]], pos[faces[:, 2]]
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    pick = rng.choice(len(faces), count, p=area / area.sum())
    r1, r2 = rng.random(count), rng.random(count)
    s = np.sqrt(r1)
    w = np.stack([1 - s, s * (1 - r2), s * r2], axis=1)
    f = faces[pick]
    points = w[:, :1] * pos[f[:, 0]] + w[:, 1:2] * pos[f[:, 1]] + w[:, 2:] * pos[f[:, 2]]
    colours = None
    if uv is not None and image is not None:
        t = w[:, :1] * uv[f[:, 0]] + w[:, 1:2] * uv[f[:, 1]] + w[:, 2:] * uv[f[:, 2]]
        h, wd = image.shape[:2]
        x = np.clip((t[:, 0] % 1.0) * wd, 0, wd - 1).astype(int)
        y = np.clip((t[:, 1] % 1.0) * h, 0, h - 1).astype(int)
        colours = image[y, x]
    return points, colours, area.sum()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('a')
    parser.add_argument('b')
    parser.add_argument('--samples', type=int, default=200000)
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args(argv)
    rng = np.random.default_rng(args.seed)
    A, B = load(args.a), load(args.b)
    for label, (pos, faces, uv, image) in (('A', A), ('B', B)):
        print(f'{label}: V={len(pos):,} F={len(faces):,} bbox min={np.round(pos.min(0), 5).tolist()} max={np.round(pos.max(0), 5).tolist()}'
              f' texture={None if image is None else image.shape[:2]}')
    diag = float(np.linalg.norm(A[0].max(0) - A[0].min(0)))

    def measure(first, second, label):
        p1, c1, area1 = sample(*first, args.samples, rng)
        p2, c2, area2 = sample(*second, args.samples, rng)
        d1, i1 = cKDTree(p2).query(p1)
        d2, i2 = cKDTree(p1).query(p2)
        dist = np.concatenate([d1, d2]) / diag
        line = (f'{label}: area ratio {area2 / area1:.5f}; surface distance / bbox diagonal mean {dist.mean():.2e} '
                f'p95 {np.percentile(dist, 95):.2e} max {dist.max():.2e}')
        if c1 is not None and c2 is not None:
            diff = np.concatenate([np.abs(c1 - c2[i1]).mean(1), np.abs(c2 - c1[i2]).mean(1)])
            line += f'; base colour |diff| (0-255) mean {diff.mean():.2f} p95 {np.percentile(diff, 95):.2f}'
        print(line)

    measure(A, A, 'floor (A vs A, independent samples)')
    measure(A, B, 'A vs B')
    return 0


if __name__ == '__main__':
    sys.exit(main())
