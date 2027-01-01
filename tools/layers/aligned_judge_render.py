"""Blender Workbench headless renderer for Aligned automatic judging contact sheets.

Used by tools/layers/aligned_judge.py to render flat-shaded role-coloured lower-leg
and full-outfit views with cavity shading so creases, pinches, skin slivers, and
hem distortions show up clearly.

    blender -b --factory-startup --python tools/layers/aligned_judge_render.py -- <spec.json>
"""
import json
import sys
import bpy
import numpy as np
from mathutils import Matrix, Vector

args = sys.argv[sys.argv.index('--') + 1:]
spec = json.loads(open(args[0], encoding='utf-8').read())


def lin(c):
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.engine = 'BLENDER_WORKBENCH'
sh = sc.display.shading
sh.light = 'STUDIO'
sh.studio_light = 'studio.sl'
sh.color_type = 'MATERIAL'
sh.show_backface_culling = False
sh.show_cavity = True
sh.cavity_type = 'BOTH'
sh.cavity_ridge_factor = 0.7
sh.cavity_valley_factor = 0.85
sh.show_shadows = False
sh.show_object_outline = True
sh.object_outline_color = (0.08, 0.08, 0.08)

sc.display_settings.display_device = 'sRGB'
sc.view_settings.view_transform = 'Standard'
sc.render.film_transparent = False
sc.render.dither_intensity = 0
sc.display.render_aa = '8'
sc.world = bpy.data.worlds.new('w')
sc.world.color = (0.14, 0.15, 0.18)

default_res = spec.get('resolution', [360, 420])
sc.render.resolution_percentage = 100

cam_data = bpy.data.cameras.new('cam')
cam_data.type = 'ORTHO'
cam = bpy.data.objects.new('cam', cam_data)
sc.collection.objects.link(cam)
sc.camera = cam

PALETTE = spec['palette']
MATS = []
for k, rgb in enumerate(PALETTE):
    m = bpy.data.materials.new(f'p{k}')
    m.diffuse_color = (*lin(rgb), 1.0)
    MATS.append(m)

for job in spec['jobs']:
    d = np.load(job['mesh'])
    V, F, MAT = d['v'], d['f'], d['mat'].astype(np.int32)
    me = bpy.data.meshes.new('m')
    me.from_pydata(V.tolist(), [], F.tolist())
    me.update()
    for m in MATS:
        me.materials.append(m)
    me.polygons.foreach_set('material_index', MAT)
    for p in me.polygons:
        p.use_smooth = False
    ob = bpy.data.objects.new('m', me)
    sc.collection.objects.link(ob)

    for t in job['tiles']:
        rw, rh = t.get('resolution', default_res)
        sc.render.resolution_x, sc.render.resolution_y = int(rw), int(rh)
        dirn = Vector(t['dir']).normalized()
        up = Vector(t.get('up', (0, 0, 1)))
        if abs(dirn.dot(up.normalized())) > 0.95:
            up = Vector((0, 1, 0))
        z = -dirn
        x = up.cross(z).normalized()
        y = z.cross(x)
        rot = Matrix((x, y, z)).transposed().to_4x4()
        cam.matrix_world = Matrix.Translation(Vector(t['loc'])) @ rot
        cam_data.ortho_scale = float(t['ortho'])
        cam_data.clip_start = float(t['clip_start'])
        cam_data.clip_end = float(t['clip_end'])
        sc.render.filepath = t['out']
        bpy.ops.render.render(write_still=True)

    bpy.data.objects.remove(ob, do_unlink=True)
    bpy.data.meshes.remove(me)

print('ALIGNED_JUDGE_RENDER_DONE')
