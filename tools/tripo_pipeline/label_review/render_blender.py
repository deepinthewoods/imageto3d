"""Blender side of label_review/render.py: renders tiles of one labelled mesh (flat role colours) from a JSON spec.

    blender -b --factory-startup --python render_blender.py -- <spec.json>

spec = {"mesh": npz with v [n,3] (Blender Z-up), f [m,3], mat [m] (role index), "colors": [[r,g,b] sRGB 0-1 per role],
        "dim": 0-1 (grey-out strength), "resolution": [w, h], "wire_thickness": float | null,
        "tiles": [{"out": png, "loc": [x,y,z], "dir": [x,y,z] (view direction), "up": [x,y,z], "ortho": scale,
                   "clip_start": d, "clip_end": d, "dim_except": [faces] | null, "wire": bool, "override": [[face, role index]] | null,
                   "mask_faces": [faces] | null  (also writes <out>.mask.png: those faces white on black, same camera),
                   "project": [[x,y,z], ...] | null, "project_out": json | null  ([[px, py, visible], ...])}]}
Workbench engine (fast, no Freestyle: render.py draws the outline from the mask).
"""
import json
import os
import sys

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

args = sys.argv[sys.argv.index('--') + 1:]
spec = json.loads(open(args[0], encoding='utf-8').read())
d = np.load(spec['mesh'])
V, F, MAT = d['v'], d['f'], d['mat'].astype(np.int32)


def lin(c):
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
me = bpy.data.meshes.new('lod')
me.from_pydata(V.tolist(), [], F.tolist())
me.update()
ob = bpy.data.objects.new('lod', me)
sc.collection.objects.link(ob)
K = len(spec['colors'])
dim = float(spec.get('dim', 0.75))
grey = (0.62, 0.62, 0.62)
for k, c in enumerate(spec['colors']):
    m = bpy.data.materials.new(f'r{k}')
    m.diffuse_color = (*lin(c), 1)
    me.materials.append(m)
for k, c in enumerate(spec['colors']):
    m = bpy.data.materials.new(f'd{k}')
    m.diffuse_color = (*lin([a * (1 - dim) + g * dim for a, g in zip(c, grey)]), 1)
    me.materials.append(m)
me.polygons.foreach_set('material_index', MAT)
for p in me.polygons:
    p.use_smooth = False

# thin wireframe twin so single triangles (teeth) are readable
wire_ob = None
if spec.get('wire_thickness'):
    wme = me.copy()
    wire_ob = bpy.data.objects.new('wire', wme)
    sc.collection.objects.link(wire_ob)
    mod = wire_ob.modifiers.new('w', 'WIREFRAME')
    mod.thickness = float(spec['wire_thickness'])
    mod.use_replace = True
    mod.use_even_offset = False
    wm = bpy.data.materials.new('wire')
    wm.diffuse_color = (0.05, 0.05, 0.05, 1)
    wme.materials.clear()
    wme.materials.append(wm)
    wme.polygons.foreach_set('material_index', np.zeros(len(wme.polygons), np.int32))

sc.render.engine = 'BLENDER_WORKBENCH'
sh = sc.display.shading
sh.light = 'STUDIO'
sh.color_type = 'MATERIAL'
sh.show_backface_culling = bool(spec.get('backface_culling', False))
sh.show_cavity = False
sh.show_shadows = False
sh.show_object_outline = False
sc.display_settings.display_device = 'sRGB'
sc.view_settings.view_transform = 'Standard'
sc.render.film_transparent = False
sc.render.dither_intensity = 0
sc.display.render_aa = 'OFF' if spec.get('no_aa') else '8'
sc.world = bpy.data.worlds.new('w')
sc.world.color = (0.18, 0.18, 0.18)
w, h = spec['resolution']
sc.render.resolution_x, sc.render.resolution_y = int(w), int(h)
sc.render.resolution_percentage = 100
mask_on = bpy.data.materials.new('mask_on')
mask_on.diffuse_color = (1, 1, 1, 1)
mask_off = bpy.data.materials.new('mask_off')
mask_off.diffuse_color = (0, 0, 0, 1)
clay_mat = bpy.data.materials.new('clay')
clay_mat.diffuse_color = (*lin((0.76, 0.76, 0.76)), 1)
me.materials.append(mask_off)
me.materials.append(mask_on)
me.materials.append(clay_mat)
M_OFF, M_ON, M_CLAY = 2 * K, 2 * K + 1, 2 * K + 2
# 4 clearance-overlay materials (0=flush skin slate-blue, 1=off-body shell orange, 2=inner/underside cyan, 3=prior raw-RGB lime)
M_CLR0 = 2 * K + 3
for ci, rgb in enumerate(((0.25, 0.42, 0.68), (1.00, 0.55, 0.10), (0.00, 0.86, 0.86), (0.38, 0.88, 0.18))):
    cm = bpy.data.materials.new(f'clr_{ci}')
    cm.diffuse_color = (*lin(rgb), 1)
    me.materials.append(cm)
CLR_MAT = (d['clearance'].astype(np.int32) + M_CLR0) if 'clearance' in d.files else None
HAS_RAW_RGB = False
if 'raw_rgb' in d.files and len(d['raw_rgb']) == len(me.polygons):
    rr = np.clip(d['raw_rgb'].astype(np.float32), 0.0, 1.0)
    # Convert sRGB -> linear for Blender FLOAT_COLOR corner attribute
    rr_lin = np.where(rr <= 0.04045, rr / 12.92, ((rr + 0.055) / 1.055) ** 2.4)
    rgba = np.ones((len(me.polygons), 3, 4), dtype=np.float32)
    rgba[:, :, :3] = rr_lin[:, None, :]
    ca = me.color_attributes.new('raw_rgb', 'FLOAT_COLOR', 'CORNER')
    ca.data.foreach_set('color', rgba.ravel())
    me.color_attributes.active_color = ca
    me.color_attributes.render_color_index = 0
    HAS_RAW_RGB = True

# Optional high-poly source GLB for `style == 'texture'` tiles (Phase 3 3-panel renders)
tex_objs = []
if spec.get('source_glb'):
    before_objs = set(bpy.data.objects)
    try:
        bpy.ops.import_scene.gltf(filepath=str(spec['source_glb']), merge_vertices=False)
        for o in set(bpy.data.objects) - before_objs:
            if o.type == 'MESH':
                o.hide_viewport = True
                o.hide_render = True
                tex_objs.append(o)
    except Exception as exc:
        print('SOURCE_GLB_WARN', exc)

cam_data = bpy.data.cameras.new('cam')
cam_data.type = 'ORTHO'
cam = bpy.data.objects.new('cam', cam_data)
sc.collection.objects.link(cam)
sc.camera = cam
base_mat = MAT.copy()



def seen(loc, dirn, clip, probes, faces):
    """How many probe points (patch face centroids) the first hit from the clip plane lands on a patch face."""
    dg = bpy.context.evaluated_depsgraph_get()
    k = 0
    for p in probes:
        pv = Vector(p)
        dist = (pv - loc).dot(dirn)
        hit, _, _, idx, obj, _ = sc.ray_cast(dg, pv - dirn * (dist - clip), dirn)
        k += bool(hit) and obj.name == 'lod' and idx in faces
    return k


for t in spec['tiles']:
    dirn = Vector(t['dir']).normalized()
    if t.get('probe'):     # look from the other side when the patch is hidden from this one (inward normals)
        faces = set(t.get('probe_faces') or t.get('mask_faces') or ())
        if wire_ob is not None:
            wire_ob.hide_viewport = True
        loc0 = Vector(t['loc'])
        loc1 = 2 * Vector(t['target']) - loc0
        D = (Vector(t['target']) - loc0).length
        r = D - float(t['clip_start'])
        for f in (1, .5, .25, .1, .03):      # still hidden from both sides: clip nearer to the patch
            cs = D - r * f
            k0 = seen(loc0, dirn, cs, t['probe'], faces)
            k1 = seen(loc1, -dirn, cs, t['probe'], faces) if k0 < len(t['probe']) else -1
            if max(k0, k1) > 0:
                break
        t['clip_start'] = cs
        if k1 > k0:
            t['loc'], dirn = list(loc1), -dirn
        if wire_ob is not None:
            wire_ob.hide_viewport = False
    up = Vector(t.get('up', (0, 0, 1)))
    if abs(dirn.dot(up.normalized())) > 0.95:
        up = Vector((0, 1, 0))
    z = -dirn
    x = up.cross(z).normalized()
    y = z.cross(x)
    rot = Matrix((x, y, z)).transposed().to_4x4()
    cam.matrix_world = Matrix.Translation(Vector(t['loc'])) @ rot
    cam_data.ortho_scale = float(t['ortho'])
    cam_data.clip_start = float(t.get('clip_start', 0.01))
    cam_data.clip_end = float(t.get('clip_end', 100))
    mat = base_mat.copy()
    if t.get('dim_except') is not None:
        keep = np.zeros(len(mat), bool)
        keep[np.asarray(t['dim_except'], dtype=np.int64)] = True
        mat[~keep] += K
    for i, k in t.get('override') or []:      # e.g. a Lips patch drawn in its roles before Lips
        mat[int(i)] = int(k)
    style = t.get('style', 'flat')
    if style == 'clay':
        me.polygons.foreach_set('material_index', np.full(len(mat), M_CLAY, np.int32))
        me.update()
        ob.hide_render = False
        for to in tex_objs:
            to.hide_render = True
        sh.light = 'STUDIO'
        sh.color_type = 'MATERIAL'
        sh.show_cavity = True
        try:
            sh.cavity_type = 'BOTH'
            sh.cavity_ridge_factor = 1.5
            sh.cavity_valley_factor = 2.0
        except AttributeError:
            pass
        sh.show_shadows = True
    elif style == 'clearance' and CLR_MAT is not None:
        me.polygons.foreach_set('material_index', CLR_MAT)
        me.update()
        ob.hide_render = False
        for to in tex_objs:
            to.hide_render = True
        sh.light = 'STUDIO'
        sh.color_type = 'MATERIAL'
        sh.show_cavity = True
        sh.show_shadows = False
    elif style == 'texture' and tex_objs:
        ob.hide_render = True
        for to in tex_objs:
            to.hide_render = False
        sh.light = 'STUDIO'
        sh.color_type = 'TEXTURE'
        sh.show_cavity = False
        sh.show_shadows = False
    elif style == 'texture' and HAS_RAW_RGB:
        ob.hide_render = False
        for to in tex_objs:
            to.hide_render = True
        sh.light = 'STUDIO'
        sh.color_type = 'VERTEX'
        sh.show_cavity = False
        sh.show_shadows = False
    else:
        me.polygons.foreach_set('material_index', mat)
        me.update()
        ob.hide_render = False
        for to in tex_objs:
            to.hide_render = True
        sh.light = 'STUDIO'
        sh.color_type = 'MATERIAL'
        sh.show_cavity = False
        sh.show_shadows = False
    sc.display.render_aa = '8'
    if wire_ob is not None:
        wire_ob.hide_render = not t.get('wire', False)
    out_path = os.path.abspath(t['out'])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    sc.render.filepath = out_path
    bpy.ops.render.render(write_still=True)
    if not os.path.isfile(out_path):
        raise RuntimeError(f'Blender did not write expected output: {out_path}')
    # Restore lod visibility for mask/projection passes
    ob.hide_render = False
    for to in tex_objs:
        to.hide_render = True
    sh.color_type = 'MATERIAL'
    sh.show_cavity = False
    sh.show_shadows = False
    if t.get('mask_faces') is not None:      # patch mask (white on black, same camera, occlusion included)
        mm = np.full(len(mat), M_OFF, np.int32)
        mm[np.asarray(t['mask_faces'], dtype=np.int64)] = M_ON
        me.polygons.foreach_set('material_index', mm)
        me.update()
        sh.light = 'FLAT'
        sc.display.render_aa = 'OFF'
        if wire_ob is not None:
            wire_ob.hide_render = True
        sc.render.filepath = out_path[:-4] + '.mask.png'
        bpy.ops.render.render(write_still=True)
    if t.get('project') and t.get('project_out'):
        bpy.context.view_layer.update()
        pts = []
        dg = bpy.context.evaluated_depsgraph_get()
        tol = float(t.get('project_tol', 0.01))
        for p in t['project']:
            pv = Vector(p)
            q = world_to_camera_view(sc, cam, pv)
            origin = pv - dirn * 10 * float(t['ortho'])
            hit, loc, *_ = sc.ray_cast(dg, origin, dirn)
            vis = bool(hit) and (loc - pv).length < tol
            pts.append([q.x * w, (1 - q.y) * h, vis])
        open(os.path.abspath(t['project_out']), 'w', encoding='utf-8').write(json.dumps(pts))
    if t.get('project_faces') and t.get('project_faces_out'):
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        tol = float(t.get('project_tol', 0.01))
        out_f = []
        for item in t['project_faces']:
            fid = int(item[0])
            pv = Vector(item[1:4])
            q = world_to_camera_view(sc, cam, pv)
            if not (0.02 <= q.x <= 0.98 and 0.02 <= q.y <= 0.98):
                continue
            origin = pv - dirn * 10 * float(t['ortho'])
            hit, loc, _, hit_idx, hit_obj, _ = sc.ray_cast(dg, origin, dirn)
            vis = bool(hit) and hit_obj.name == 'lod' and (hit_idx == fid or (loc - pv).length < tol)
            if vis:
                out_f.append([fid, round(q.x * w, 1), round((1 - q.y) * h, 1)])
        open(os.path.abspath(t['project_faces_out']), 'w', encoding='utf-8').write(json.dumps(out_f))
print('RENDER_DONE', len(spec['tiles']))
