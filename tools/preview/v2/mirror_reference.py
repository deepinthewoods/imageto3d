"""Reference data for test_mirror3d.mjs: the synthetic figure of tools/layers/test_outfit_mirror.py (torso + two arms, closed) and what the
layer build's cut (tools/layers/outfit_mirror.mirror_arrays) keeps of it, with the hands by body part for each hand join
(outfit_mirror.preview_faces: the editor's rule, user 2026-11-29), as JSON on stdout. The editor's cut (tools/preview/web/mirror3d.js) must
show the same source faces.

    python tools/preview/v2/mirror_reference.py
"""
import base64
import json
import sys
from pathlib import Path

import numpy as np

LAYERS = Path(__file__).resolve().parents[2] / 'layers'
sys.path.insert(0, str(LAYERS))
import outfit_mirror as om  # noqa: E402
import test_outfit_mirror as fixtures  # noqa: E402

CODES = {'hand.r': 1, 'forearm_stretch.r': 2, 'hand.l': 3, 'forearm_stretch.l': 4}


def main():
    V, F, role, part = fixtures.figure()
    codes = np.array([CODES.get(fixtures.NAMES[p], 0) for p in part], np.uint8)
    ids = lambda *names: [int(i) for i in np.flatnonzero(np.isin(part, [fixtures.NAMES.index(n) for n in names]))]   # noqa: E731
    cases = []
    for side in om.SIDES:
        for join in om.HAND_JOINS:
            for snap in (0., 0.5, om.SNAP_DEFAULT, 2.0):
                out = fixtures.run(V, F, role, part, side, snap)
                faces = om.preview_faces(out['parent'], part, fixtures.NAMES, side, join)
                taken = side == 'left' and join != 'mirrored'                      # the right side's pieces replace the left's
                gone = ids('hand.l', 'forearm_stretch.l') if join == 'elbow' else ids('hand.l')
                right = ids('hand.r', 'forearm_stretch.r') if join == 'elbow' else ids('hand.r')
                own = ~out['mirrored']
                if taken:                                                         # the kept half without the left pieces, plus the whole right ones
                    own &= ~np.isin(out['parent'], gone)
                tri = out['V'][out['F'][own]]
                area = float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum() / 2)
                if taken:
                    piece = V[F[right]]
                    area += float(np.linalg.norm(np.cross(piece[:, 1] - piece[:, 0], piece[:, 2] - piece[:, 0]), axis=1).sum() / 2)
                cases.append({'side': side, 'hand_join': join, 'snap': snap, 'faces': faces, 'area': area, 'taken': taken,
                              'taken_r': right if taken else [], 'gone_l': gone if taken else [],
                              'hand_r': ids('hand.r'), 'hand_l': ids('hand.l'), 'forearm_r': ids('forearm_stretch.r'), 'forearm_l': ids('forearm_stretch.l')})
    print(json.dumps({'pos': [round(float(x), 9) for x in V[F].ravel()], 'n': int(len(F)), 'parts': base64.b64encode(codes.tobytes()).decode('ascii'),
                      'info': {'normal': [1., 0., 0.], 'offset': 0., 'per_pct': fixtures.HEIGHT / 100., 'left_sign': 1.}, 'cases': cases}))


if __name__ == '__main__':
    main()
