"""Blender side of colour_lod.py: export meshes to GLB exactly like the standard levels and the cut wearables.

    blender -b --factory-startup -t 3 --python-exit-code 1 --python tools/tripo_pipeline/colour_lod_blender.py -- <job.json>

job.json: {"manifest": <reduced/manifest.json>, "palette": <the reduction's palette dict>, "result": <path>,
           "items": [{"name", "mesh": <npz with v (normalised frame), f, role (palette class per face)>, "dest": <glb>}]}
Every item goes through wearcut_blender.export_level (reduce_model.assign_materials + export_native: native frame, the palette's material
slots, faces grouped by slot). The result file gets {name: {"triangles", "materials"}}; a GLB whose material names are not palette
roles is an error.
"""
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def main(argv):
    job = json.loads(Path(argv[0]).read_text(encoding='utf-8'))
    import reduce_model as rm
    import wearcut_blender as wb
    info = json.loads(Path(job['manifest']).read_text(encoding='utf-8-sig'))
    pal = wb.palette_from_dict(job['palette'])
    cache = {}
    wb.free_material_names(pal, cache)
    allowed = set(pal.material_names())
    out = {}
    for item in job['items']:
        with np.load(item['mesh'], allow_pickle=False) as z:
            v, f, role = z['v'], z['f'], z['role']
        count = wb.export_level(rm, info, item['name'], v, f, role, pal, cache, item['dest'])
        names = wb.glb_material_names(item['dest'])
        bad = [n for n in names if n not in allowed]
        if bad:
            raise ValueError(f'{item["name"]}: GLB material names {bad} are not the palette roles')
        out[item['name']] = {'triangles': int(count), 'materials': names}
        print('COLOUR_LOD_EXPORT', item['name'], count, flush=True)
    Path(job['result']).write_text(json.dumps(out), encoding='utf-8')


if __name__ == '__main__':
    main(sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else sys.argv[1:])
