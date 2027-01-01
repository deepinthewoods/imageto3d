"""Gnome female base + hat/nose head variant exporter for the 20261120-v1 game standard.

Runs inside headless Blender 5.1+ on `projects/gnome_female.blend` (strictly in-memory; NEVER saves
or modifies `projects/gnome_female.blend`):

    blender -b --factory-startup projects/gnome_female.blend --python-exit-code 3 \\
        --python tools/outfit_studio/blender/export_gnome_base.py -- \\
        --batch-dir ../../export/outfit_studio/20261120-v1

What it exports:
1. `<batch-dir>/bases/gnome_female/`:
   - `base.glb`, `base.json` (version 2), `prepared.blend`, `skeleton.json`, `sections_sheet.png`
   - Skips `feet` and `location head` (imagegen placeholder only).
   - Removes `c_surface_foot.l` / `c_surface_foot.r` and `ce_foot_surface_profile` completely;
     strips any residual leg/foot weights on `base` into `c_root_bend.x` (`Hips`).
   - Rebuilds clean `bulk_*` morphs (`bulk_arm_l/r`, `bulk_hand_l/r`, `bulk_torso`, `bulk_neck`,
     `bulk_head`) on `base` (clearing stale shape keys with Basis-edit spikes).
   - Combines `head` (default hat, 82 verts) + `Nose` (default nose, 24 verts) into a clean
     default `head` node 100% weighted to `head.x` (`Head`), with `TEXCOORD_1` source polygon IDs
     and clean `bulk_head` + `head_*` morphs.
   - Refits `AP_*` attachment leaves (re-parenting the 31 former `c_surface_foot.*` APs onto the
     lower spherical body under `Hips`, keeping the 131 head APs on `Head`), installs `Seat` bone,
     and validates with `native_audit.audit(..., require_twist_weights=True)` (`legless=True`).
2. `<batch-dir>/heads/gnome_female/`:
   - `catalog.json` (`head_mode: "hat_nose"`):
     - 4 individual hats (`hat_00`..`hat_03` from `head`, `hat 1 8`, `hat 2 7`, `hat 3 6 0`),
     - 6 individual noses (`nose_00`..`nose_05` from `Nose`, `nose 1`..`nose 5`),
     - 6 combined hat+nose head presets (`h_gnome_female_00`..`h_gnome_female_05`) for standard
       `catalog['heads']` loaders.
   - All head/hat/nose GLBs are unskinned, flat-shaded, in the native `Head`-bone frame
     (origin = `Head` bone rest position, glTF Y-up, face +Z, metres).
   - `check_sheet.png` showing the exported body with hats and noses (front + side).
3. Updates `<batch-dir>/heads/bases.json` cleanly, preserving all existing races untouched and
   adding `gnome_female`.
"""
from pathlib import Path
import argparse
import json
import math
import sys
import time

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]                                      # .../imageto3d
BLENDER_ROOT = ROOT.parents[1]                              # .../godot/blender
SCRIPTS_HEADS = BLENDER_ROOT / 'scripts' / 'heads'

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import arp_export as arp                                    # noqa: E402
import export_base as eb                                    # noqa: E402
import heads as heads_mod                                   # noqa: E402

BASE_NAME = 'gnome_female'
LEG_GROUP_PREFIXES = (
    'c_thigh_', 'thigh_', 'c_leg_', 'leg_', 'foot.', 'toes_', 'c_surface_foot',
)
SURFACE_FOOT_BONES = ('c_surface_foot.l', 'c_surface_foot.r')
SKIP_OBJECTS = ('feet', 'location head')

HAT_SOURCES = [
    ('hat_00', 'head', 'Default sculpted gnome hat', True),
    ('hat_01', 'hat 1 8', '8-sided cone gnome hat', False),
    ('hat_02', 'hat 2 7', '7-sided cone gnome hat', False),
    ('hat_03', 'hat 3 6 0', '6-sided cone gnome hat', False),
]
NOSE_SOURCES = [
    ('nose_00', 'Nose', 'Default sculpted gnome nose', True),
    ('nose_01', 'nose 1', 'Faceted gnome nose 1', False),
    ('nose_02', 'nose 2', 'Faceted gnome nose 2', False),
    ('nose_03', 'nose 3', 'Faceted gnome nose 3', False),
    ('nose_04', 'nose 4', 'Faceted gnome nose 4', False),
    ('nose_05', 'nose 5', 'Faceted gnome nose 5', False),
]
HEAD_PRESETS = [
    ('h_gnome_female_00', 'hat_00', 'nose_00'),
    ('h_gnome_female_01', 'hat_01', 'nose_01'),
    ('h_gnome_female_02', 'hat_02', 'nose_02'),
    ('h_gnome_female_03', 'hat_03', 'nose_03'),
    ('h_gnome_female_04', 'hat_01', 'nose_04'),
    ('h_gnome_female_05', 'hat_02', 'nose_05'),
]

HAT_COLOUR = (0.76, 0.28, 0.26, 1.0)
SKIN_COLOUR = eb.SKIN_COLOUR
HEAD_SCALE_RANGE = 0.30


# ---------------------------------------------------------------------------
# Helpers

def _clear_shape_keys(obj):
    if obj.data.shape_keys:
        for kb in list(obj.data.shape_keys.key_blocks)[::-1]:
            obj.shape_key_remove(kb)
    for prop in ('ce_bulk_morphs', 'ce_head_morphs'):
        if prop in obj:
            del obj[prop]


def _make_material(name, colour, roughness=0.88):
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.diffuse_color = colour
    try:
        mat.use_nodes = True
    except Exception:
        pass
    node = mat.node_tree.nodes.get('Principled BSDF') if mat.node_tree else None
    if node:
        node.inputs['Base Color'].default_value = colour
        node.inputs['Roughness'].default_value = roughness
    return mat


def _strip_leg_weights(body):
    """Fold any residual leg/foot/surface-foot weights on `body` into `c_root_bend.x` and drop those groups."""
    root_vg = body.vertex_groups.get('c_root_bend.x') or body.vertex_groups.new(name='c_root_bend.x')
    leg_groups = {g.index: g.name for g in body.vertex_groups if g.name.startswith(LEG_GROUP_PREFIXES)}
    moved_verts = 0
    moved_mass = 0.0
    if leg_groups:
        for v in body.data.vertices:
            mass = 0.0
            for g in list(v.groups):
                if g.group in leg_groups:
                    mass += g.weight
            if mass > 0.0:
                moved_verts += 1
                moved_mass += mass
                cur = 0.0
                for g in v.groups:
                    if g.group == root_vg.index:
                        cur = g.weight
                        break
                root_vg.add([v.index], cur + mass, 'REPLACE')
        for gname in list(leg_groups.values()):
            vg = body.vertex_groups.get(gname)
            if vg is not None:
                body.vertex_groups.remove(vg)
    return dict(verts=moved_verts, mass=round(moved_mass, 6), removed_groups=sorted(leg_groups.values()))


def _remove_surface_foot_bones(rig):
    """Delete `c_surface_foot.l/.r` and `ce_foot_surface_profile` from `rig` (in-memory only)."""
    ce = arp.ce
    removed = []
    ce('standard_arp').activate(rig, 'EDIT')
    ebones = rig.data.edit_bones
    for name in SURFACE_FOOT_BONES:
        bone = ebones.get(name)
        if bone is not None:
            for child in list(bone.children):
                child.parent = None
            ebones.remove(bone)
            removed.append(name)
    bpy.ops.object.mode_set(mode='OBJECT')
    col = rig.data.collections.get('Surface Feet')
    if col is not None:
        rig.data.collections.remove(col)
    if 'ce_foot_surface_profile' in rig:
        del rig['ce_foot_surface_profile']
    rig['ce_legless'] = True
    return removed


def _bake_world_mesh(src_obj):
    """Return (verts_world_list, faces_list, uvs_per_loop_or_None) of `src_obj` in rest world space."""
    me = src_obj.data
    mw = src_obj.matrix_world
    verts = [mw @ v.co for v in me.vertices]
    faces = [tuple(p.vertices) for p in me.polygons]
    uvs = None
    if me.uv_layers.active:
        layer = me.uv_layers.active.data
        uvs = [[tuple(layer[li].uv) for li in p.loop_indices] for p in me.polygons]
    return verts, faces, uvs


def _build_default_head(rig, hat_obj, nose_obj, collection):
    """Build the clean default `head` mesh = `head` (hat) + `Nose` combined in world space,
    100% rigid on `head.x`, with `UVMap` + `ce_source_polygon` (`TEXCOORD_1`), `bulk_head`, and `head_*` morphs."""
    hv, hf, huv = _bake_world_mesh(hat_obj)
    nv, nf, nuv = _bake_world_mesh(nose_obj)
    off = len(hv)
    verts = [tuple(p) for p in hv] + [tuple(p) for p in nv]
    faces = list(hf) + [tuple(i + off for i in f) for f in nf]

    me = bpy.data.meshes.new('gnome_default_head')
    me.from_pydata(verts, [], faces)
    me.update()
    me.shade_flat()

    # Preserve UV0 and add UV1 `ce_source_polygon` (required by native_audit.audit on node `head`).
    uv0 = me.uv_layers.new(name='UVMap')
    uv1 = me.uv_layers.new(name='ce_source_polygon')
    all_uv = (huv if huv else [[(0.0, 0.0)] * len(f) for f in hf]) + \
             (nuv if nuv else [[(0.0, 0.0)] * len(f) for f in nf])
    for fi, poly in enumerate(me.polygons):
        fuv = all_uv[fi]
        for k, li in enumerate(poly.loop_indices):
            uv0.data[li].uv = fuv[k] if k < len(fuv) else (0.0, 0.0)
            uv1.data[li].uv = (float(fi), 0.0)
    me.uv_layers.active_index = 0
    uv0.active_render = True

    # Assign bone_head.x material temporarily so head_morphs / attachment surface queries recognise head.x region.
    bmat = bpy.data.materials.get('bone_head.x') or _make_material('bone_head.x', HAT_COLOUR)
    me.materials.append(bmat)
    me.polygons.foreach_set('material_index', [0] * len(me.polygons))

    obj = bpy.data.objects.new('gnome_head_tmp', me)
    collection.objects.link(obj)
    obj.parent = rig
    obj.matrix_parent_inverse.identity()
    obj.matrix_world = Matrix.Identity(4)

    vg = obj.vertex_groups.new(name='head.x')
    vg.add(list(range(len(me.vertices))), 1.0, 'REPLACE')
    mod = obj.modifiers.new('rig', 'ARMATURE')
    mod.object = rig
    mod.use_deform_preserve_volume = False
    obj['ce_deformation'] = 'skinned'
    obj['ce_rig_workflow'] = 'standard_arp_v1'
    obj['ce_role'] = 'head'

    ce = arp.ce
    ce('native_morphs').body_bulk_keys(obj, rig)
    ce('head_morphs').install(obj)
    return obj


def _build_ref_surface(body, head_obj, rig, collection):
    """Temporary combined mesh (`base` + `head`) carrying union of materials, deform weights and morph keys,
    used ONLY for `native_attachment_restore.refit_authored` + `bindings` + `attachment_offsets`."""
    bme, hme = body.data, head_obj.data
    bmw, hmw = body.matrix_world, head_obj.matrix_world
    bverts = [bmw @ v.co for v in bme.vertices]
    hverts = [hmw @ v.co for v in hme.vertices]
    off = len(bverts)
    verts = [tuple(p) for p in bverts] + [tuple(p) for p in hverts]
    faces = [tuple(p.vertices) for p in bme.polygons] + \
            [tuple(i + off for i in p.vertices) for p in hme.polygons]

    me = bpy.data.meshes.new('_gnome_ref_surface')
    me.from_pydata(verts, [], faces)
    me.update()

    # Materials: copy body's materials, plus ensure bone_head.x index
    mat_idx = {}
    for m in bme.materials:
        mat_idx[m.name if m else ''] = len(me.materials)
        me.materials.append(m)
    if 'bone_head.x' not in mat_idx:
        mat_idx['bone_head.x'] = len(me.materials)
        me.materials.append(bpy.data.materials.get('bone_head.x') or _make_material('bone_head.x', HAT_COLOUR))
    head_mi = mat_idx['bone_head.x']
    p_mats = [p.material_index for p in bme.polygons] + [head_mi] * len(hme.polygons)
    me.polygons.foreach_set('material_index', p_mats)

    obj = bpy.data.objects.new('_gnome_ref_surface', me)
    collection.objects.link(obj)
    obj.matrix_world = Matrix.Identity(4)

    # Copy deform weights
    vgs = {}
    def get_vg(name):
        if name not in vgs:
            vgs[name] = obj.vertex_groups.new(name=name)
        return vgs[name]

    for v in bme.vertices:
        for g in v.groups:
            if g.weight > 1e-8:
                get_vg(body.vertex_groups[g.group].name).add([v.index], g.weight, 'REPLACE')
    get_vg('head.x').add(list(range(off, off + len(hverts))), 1.0, 'REPLACE')

    # Union of shape keys (world-space deltas, since obj.matrix_world == I)
    key_names = []
    for src in (body, head_obj):
        if src.data.shape_keys:
            for kb in src.data.shape_keys.key_blocks[1:]:
                if kb.name not in key_names:
                    key_names.append(kb.name)
    if key_names:
        obj.shape_key_add(name='Basis', from_mix=False)
        bm3 = bmw.to_3x3()
        hm3 = hmw.to_3x3()
        b_basis = bme.shape_keys.key_blocks[0] if bme.shape_keys else None
        h_basis = hme.shape_keys.key_blocks[0] if hme.shape_keys else None
        for kname in key_names:
            kb = obj.shape_key_add(name=kname, from_mix=False)
            b_kb = bme.shape_keys.key_blocks.get(kname) if bme.shape_keys else None
            h_kb = hme.shape_keys.key_blocks.get(kname) if hme.shape_keys else None
            for i in range(len(bverts)):
                if b_kb is not None:
                    kb.data[i].co = bverts[i] + bm3 @ (b_kb.data[i].co - b_basis.data[i].co)
                else:
                    kb.data[i].co = bverts[i]
            for j in range(len(hverts)):
                if h_kb is not None:
                    kb.data[off + j].co = hverts[j] + hm3 @ (h_kb.data[j].co - h_basis.data[j].co)
                else:
                    kb.data[off + j].co = hverts[j]
            kb.slider_min, kb.slider_max, kb.value = -1.0, 1.0, 0.0
    return obj


def _gnome_head_block(rig, head_obj, hat_obj):
    """Build `base.json['head']` block in the exact schema of `export_base.head_block()`,
    measuring default_head (hat+nose) in Head-bone frame and socket attach data from the hat rim."""
    hb = rig.matrix_world @ rig.data.bones['head.x'].head_local
    me = head_obj.data
    me.calc_loop_triangles()
    verts = np.array([list(head_obj.matrix_world @ v.co) for v in me.vertices]) - np.array(hb)
    tris = np.array([list(t.vertices) for t in me.loop_triangles], dtype=np.int64)
    ext = verts.max(0) - verts.min(0)
    head_size = float((ext[1] * ext[2]) ** 0.5)
    crown = float(verts[:, 2].max() + hb.z)

    # Measure socket rim from the legacy base_attach.json if present (identical seam ring of the original
    # hat-body join), falling back to the hat bottom boundary ring.
    attach_file = SCRIPTS_HEADS / 'base_attach.json'
    seam_pts = None
    if attach_file.is_file():
        ba = json.loads(attach_file.read_text(encoding='utf-8')).get(BASE_NAME)
        if ba and ba.get('seam'):
            seam_pts = [Vector(p) for p in ba['seam']]
    if not seam_pts:
        bm = bmesh.new()
        bm.from_mesh(hat_obj.data)
        mw = hat_obj.matrix_world
        bverts = {v for e in bm.edges if e.is_boundary for v in e.verts}
        seam_pts = [mw @ v.co for v in bverts if (mw @ v.co).z < 0.96]
        bm.free()
        c0 = sum(seam_pts, Vector()) / len(seam_pts)
        seam_pts.sort(key=lambda p: math.atan2(p.x - c0.x, -(p.y - c0.y)))

    c = sum(seam_pts, Vector()) / len(seam_pts)
    r = sum(math.hypot(p.x - c.x, p.y - c.y) for p in seam_pts) / len(seam_pts)
    zs = sorted(p.z for p in seam_pts)
    upper = [p for p in seam_pts if p.z >= zs[len(zs) // 2]]
    anchor = c.lerp(sum(upper, Vector()) / len(upper), 0.5)
    anchor.x = 0.0
    falloff = min(0.16, 0.35 * (zs[-1] - zs[0]) + 0.05)
    target = crown - anchor.z

    return dict(
        head_frame=dict(head_bone_gltf=eb.gltf_vec(hb), head_size=round(head_size, 5)),
        default_head=dict(
            frame='Head-bone frame, glTF axes (x, y up, z forward), metres',
            crown=round(float(verts[:, 2].max()), 5),
            chin=round(float(verts[:, 2].min()), 5),
            front=round(float(verts[:, 1].min()), 5),
            back=round(float(verts[:, 1].max()), 5),
            width=round(float(np.ptp(verts[:, 0])), 5),
            tris=int(len(tris)),
            vertices=[eb.gltf_vec(v) for v in verts],
            triangles=tris.tolist(),
        ),
        attach=dict(
            mode='socket',
            anchor=eb.gltf_vec(anchor),
            falloff=round(falloff, 4),
            seam_radius=round(r, 4),
            target_height=round(target, 4),
        ),
        neck_seam=dict(
            centre=eb.gltf_vec(c),
            radius=round(r, 4),
            vertices=len(seam_pts),
            ring=[eb.gltf_vec(p) for p in seam_pts],
        ),
        head_target_height=round(round(target, 3) * 0.93, 4),
        head_mode='hat_nose',
    )


# ---------------------------------------------------------------------------
# 1. Base export

def export_gnome_base(project_path, out_dir, layout='fine'):
    """Export `<out_dir>/{base.glb, base.json, prepared.blend, skeleton.json, sections_sheet.png}`."""
    project_path = Path(project_path).resolve()
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    arp.enable_arp()
    bpy.ops.wm.open_mainfile(filepath=str(project_path), load_ui=False)
    body = bpy.data.objects['base']
    rig = body.find_armature()
    if rig is None or rig.get('ce_rig_workflow') != 'standard_arp_v1':
        raise ValueError('Expected standard_arp_v1 rig in ' + str(project_path))
    eb.reset_pose(rig)
    spacing = eb.read_spacing(bpy.context.scene)

    hat_src = bpy.data.objects['head']
    nose_src = bpy.data.objects['Nose']
    char_coll = body.users_collection[0]

    # 1. Remove c_surface_foot.l/.r and ce_foot_surface_profile from rig; strip residual leg weights on base.
    removed_bones = _remove_surface_foot_bones(rig)
    leg_strip = _strip_leg_weights(body)
    body['ce_legless'] = True

    # 2. Repair & normalize base weights (top-4), rebuild clean bulk_* morphs on base.
    fixed = arp.fix_weights([body], rig)
    _clear_shape_keys(body)
    ce = arp.ce
    base_morphs = ce('native_morphs').body_bulk_keys(body, rig)

    # 3. Build clean default head (hat + nose combined, 100% head.x, TEXCOORD_1, bulk_head + head_* morphs).
    default_head = _build_default_head(rig, hat_src, nose_src, char_coll)
    head_morphs = [k.name for k in default_head.data.shape_keys.key_blocks[1:]]
    all_morphs = sorted(set(base_morphs) | set(head_morphs))

    # 4. Refit AP_* attachments on combined (base + default head) surface so:
    #    - the 31 former c_surface_foot.* APs cleanly re-parent to c_root_bend.x (Hips) on the lower sphere,
    #    - the 131 head APs stay on the hat+nose surface under Head,
    #    - all 10 gameplay sockets stay intact.
    ref_surface = _build_ref_surface(body, default_head, rig, char_coll)
    restore = ce('native_attachment_restore')
    refit_res = restore.refit_authored(ref_surface, rig)
    points = restore.bindings(ref_surface, rig)
    ce('native_morphs').attachment_offsets(ref_surface, points)
    ref_mesh = ref_surface.data
    bpy.data.objects.remove(ref_surface, do_unlink=True)
    bpy.data.meshes.remove(ref_mesh)

    # Double check zero references to c_surface_foot in attachment contract
    contract = ce('native_contract').contract_from_rig(rig)
    bad_ap = [k for k, v in contract['bones'].items() if 'surface_foot' in v['parent']]
    if bad_ap:
        raise ValueError('Attachments still reference c_surface_foot: ' + str(bad_ap[:10]))

    # 5. Install Seat bone.
    seat_rec = eb.ensure_seat(body, rig, BASE_NAME)

    # 6. Measure head_block before removing original hat_src / nose_src.
    head_data = _gnome_head_block(rig, default_head, hat_src)

    # 7. Clean in-memory scene for `prepared.blend`: remove feet, location head, extra hats/noses,
    #    and original separate head/Nose, then rename `default_head` -> `head`.
    to_remove = list(SKIP_OBJECTS) + [s[1] for s in HAT_SOURCES] + [s[1] for s in NOSE_SOURCES]
    for nm in to_remove:
        obj = bpy.data.objects.get(nm)
        if obj is not None:
            me = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if me and me.users == 0:
                bpy.data.meshes.remove(me)
    default_head.name = 'head'
    default_head.data.name = 'head'

    # Save prepared.blend (exact skeleton + base + default head, used by anim_gnome.py for bit-identical skeleton_sha256)
    prepared = out / 'prepared.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(prepared), copy=True, compress=True)

    # 8. Assign single `skin` material to `head` and cut `base` into fine sections.
    mat = eb.skin_material()
    eb.assign_skin(default_head, mat)
    sections, section_rows, cut_report = eb.make_sections(body, rig, BASE_NAME, mat, layout)
    repaired = {o.name: len(v) for o in sections for v in [arp.fix_weights([o], rig)[o.name]] if v}
    body.hide_set(True)
    body.hide_render = True

    # 9. Export base.glb and validate with native_audit + native_morphs!
    glb = out / 'base.glb'
    audit = arp.export_glb(glb, rig, [*sections, default_head], animations=False, twist=True)
    if not audit['legless']:
        raise ValueError('Expected legless=True in exported gnome_female base.glb')
    morph_audit = ce('native_morphs').audit_glb(glb, all_morphs)

    doc, binary = ce('gltf').read(glb)
    joints = [doc['nodes'][i]['name'] for i in doc['skins'][0]['joints']]
    for bad_bone in SURFACE_FOOT_BONES:
        if bad_bone in joints:
            raise ValueError(f'{bad_bone} must not be in exported gnome_female skeleton')

    socket_map = ce('native_contract').SOCKETS
    missing = [s for s in socket_map if s not in joints]
    if missing:
        raise ValueError('Exported skeleton lacks sockets: ' + str(missing))
    if eb.SEAT not in joints:
        raise ValueError('Exported skeleton lacks the rider Seat bone')

    # Verify zero leg/foot skin weights in exported GLB
    leg_joint_ids = {
        idx for idx, name in enumerate(joints)
        if any(tok in name for tok in ('UpperLeg', 'LowerLeg', 'Foot', 'Toes', 'surface_foot'))
    }
    accessor = ce('native_audit').accessor
    for mesh in doc['meshes']:
        for prim in mesh['primitives']:
            ji = accessor(doc, binary, prim['attributes']['JOINTS_0'])
            wt = accessor(doc, binary, prim['attributes']['WEIGHTS_0'])
            mask = np.isin(ji, list(leg_joint_ids)) & (wt > 1e-8)
            if mask.any():
                raise ValueError(f'Mesh {mesh["name"]} has non-zero leg/foot weights!')

    inventory = eb.glb_meshes(doc)
    names = {r['node'] for r in inventory}
    expect = {r['node'] for r in section_rows} | {'head'}
    if names != expect:
        raise ValueError(f'Exported mesh nodes differ from planned sections / head: {sorted(names ^ expect)}')
    bad = [r['node'] for r in inventory if r['materials'] != ['skin'] or not r['skinned']]
    if bad:
        raise ValueError('Mesh nodes not skinned on single `skin` material: ' + str(bad))

    by_node = {r['node']: r for r in inventory}
    warnings = eb.section_warnings(section_rows)
    for r in section_rows:
        r['tris_glb'] = by_node[r['node']]['tris']
        r['morph_targets_glb'] = by_node[r['node']]['targets']

    record = dict(
        version=2,
        base=BASE_NAME,
        skeleton_sha256=audit['skeleton_sha256'],
        bones=audit['bones'],
        joints=joints,
        sockets=[dict(name=n, parent=p) for n, p in socket_map.items()] + [dict(name=eb.SEAT, parent='Hips', kind='rider_seat')],
        seat=seat_rec,
        attachments=points,
        ap_groups=eb.ap_inventory(joints),
        morphs=all_morphs,
        base_body=None,
        body_mode='sections',
        default_head='head',
        skin_material='skin',
        sections=section_rows,
        section_layout=layout,
        section_report=cut_report,
        warnings=warnings,
        skeleton_inputs=dict(
            prepared_blend='prepared.blend',
            skeleton_json='skeleton.json',
            function='outfit_studio.blender.export_gnome_base.export_gnome_base',
            steps=[
                'open projects/gnome_female.blend (in-memory only); reset_pose; skip feet and location head',
                f'remove {removed_bones} and ce_foot_surface_profile; strip leg weights on base into c_root_bend.x',
                f'normalize base weights ({len(fixed.get("base", []))} repaired); rebuild clean bulk_* morphs on base',
                'combine default head (hat) + Nose into `head` (100% head.x, TEXCOORD_1, bulk_head + head_* morphs)',
                f'refit AP_* attachments ({refit_res["points"]} points, 31 former surface-foot APs moved to Hips); install Seat bone',
            ],
            attachments_refit=True,
        ),
        head=head_data,
        mesh_nodes=inventory,
        legless=True,
        spacing=dict(arm_deg=spacing['arm_deg'], leg_cm=0.0, overrides=spacing.get('overrides', {})),
        source=dict(
            project=str(project_path.relative_to(ROOT)) if ROOT in project_path.parents else str(project_path),
            sha256=eb.sha256(project_path),
            rig_fingerprint=eb.rig_fingerprint(rig),
        ),
        glb_sha256=eb.sha256(glb),
        export_env=eb.env_versions(),
        weights_repaired=dict(base=len(fixed.get('base', [])), sections=repaired, leg_strip=leg_strip),
        attachments_refit='c_surface_foot.l/.r removed and AP_* refit onto legless base + default head',
        morph_max_displacement={m['mesh']: m['max_displacement'] for m in morph_audit['meshes']},
    )
    eb.dump_json(out / 'base.json', record)
    eb.dump_json(out / 'skeleton.json', dict(
        base=BASE_NAME,
        skeleton_sha256=audit['skeleton_sha256'],
        bones=audit['bones'],
        prepared_blend='prepared.blend',
        rig_fingerprint=record['source']['rig_fingerprint'],
        project_sha256=record['source']['sha256'],
        joints=audit['bones_rest'],
    ))

    # Render sections_sheet.png from the exported base.glb
    heads_mod.render_sections(BASE_NAME, out, record)

    return dict(
        base=BASE_NAME,
        glb=str(glb),
        json=str(out / 'base.json'),
        prepared=str(prepared),
        skeleton_sha256=record['skeleton_sha256'],
        bones=record['bones'],
        aps=len(points),
        sockets=len(record['sockets']),
        morphs=all_morphs,
        sections=len(section_rows),
        section_tris=sum(r['tris'] for r in section_rows),
        head_tris=by_node['head']['tris'],
        legless=record['legless'],
        removed_bones=removed_bones,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 2. Modular hat + nose (+ combined head presets) export

def _add_head_frame_morphs(obj, pivot_local=None):
    """Install neutral `head_scale`, `head_size`, `head_width`, `head_depth`, `head_height`
    shape keys in Head-bone frame (scaling about `pivot_local`, default Head bone origin (0,0,0))."""
    me = obj.data
    pivot = Vector((0.0, 0.0, 0.0)) if pivot_local is None else Vector(pivot_local)
    obj.shape_key_add(name='Basis', from_mix=False)
    basis = me.shape_keys.key_blocks[0]
    specs = [
        ('head_scale', lambda p: (p - pivot) * HEAD_SCALE_RANGE),
        ('head_size', lambda p: (p - pivot) * 0.25),
        ('head_width', lambda p: Vector(((p.x - pivot.x) * 0.30, 0.0, 0.0))),
        ('head_depth', lambda p: Vector((0.0, (p.y - pivot.y) * 0.30, 0.0))),
        ('head_height', lambda p: Vector((0.0, 0.0, (p.z - pivot.z) * 0.30))),
    ]
    names = []
    for kname, fn in specs:
        deltas = [fn(v.co) for v in basis.data]
        if max((d.length for d in deltas), default=0.0) < 1e-8:
            continue
        kb = obj.shape_key_add(name=kname, from_mix=False)
        for kv, bv, d in zip(kb.data, basis.data, deltas):
            kv.co = bv.co + d
        kb.slider_min, kb.slider_max, kb.value = -1.0, 1.0, 0.0
        names.append(kname)
    return names


def _build_head_frame_mesh(name, parts, hb, collection):
    """Create an unskinned, flat-shaded, triangulated mesh object in the Head-bone frame
    from `parts = [(src_obj, material), ...]`. Returns (obj, stats)."""
    verts, faces, mat_indices, mats = [], [], [], []
    mat_map = {}
    for src_obj, mat in parts:
        if mat.name not in mat_map:
            mat_map[mat.name] = len(mats)
            mats.append(mat)
        mi = mat_map[mat.name]
        v_world, f_list, _ = _bake_world_mesh(src_obj)
        off = len(verts)
        for p in v_world:
            verts.append(tuple(p - hb))
        for f in f_list:
            faces.append(tuple(i + off for i in f))
            mat_indices.append(mi)

    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    for m in mats:
        me.materials.append(m)
    me.polygons.foreach_set('material_index', mat_indices)
    me.update()

    # Triangulate cleanly via bmesh while keeping flat shading
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.triangulate(bm, faces=list(bm.faces), quad_method='BEAUTY', ngon_method='BEAUTY')
    bm.to_mesh(me)
    bm.free()
    me.shade_flat()
    me.update()

    obj = bpy.data.objects.new(name, me)
    collection.objects.link(obj)
    obj.matrix_world = Matrix.Identity(4)

    pts = np.array([list(v.co) for v in me.vertices])
    stats = dict(
        vertices=len(me.vertices),
        tris=len(me.polygons),
        width=round(float(np.ptp(pts[:, 0])), 5),
        depth=round(float(np.ptp(pts[:, 1])), 5),
        height=round(float(np.ptp(pts[:, 2])), 5),
        top=round(float(pts[:, 2].max()), 5),
        bottom=round(float(pts[:, 2].min()), 5),
        bbox_gltf=[
            eb.gltf_vec(pts.min(axis=0)),
            eb.gltf_vec(pts.max(axis=0)),
        ],
    )
    return obj, stats


def _export_single_head_glb(obj, path):
    bpy.ops.object.select_all(action='DESELECT')
    obj.hide_viewport = False
    obj.hide_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(path),
        export_format='GLB',
        use_selection=True,
        export_yup=True,
        export_apply=False,
        export_morph=True,
        export_morph_normal=False,
        export_animations=False,
        export_skins=False,
        export_extras=True,
        export_materials='EXPORT',
        export_image_format='NONE',
    )


def _update_bases_json(heads_root, base_json_path):
    """Add/update `gnome_female` in `<heads_root>/bases.json` while preserving all existing races untouched."""
    bases_path = Path(heads_root) / 'bases.json'
    base_data = json.loads(Path(base_json_path).read_text(encoding='utf-8'))
    head = base_data['head']

    if bases_path.is_file():
        doc = json.loads(bases_path.read_text(encoding='utf-8'))
    else:
        doc = dict(
            version=3,
            standard='imageto3d_v2',
            head_frames={},
            head_target_height={},
            attach_gltf={},
            head_size_notes={},
        )

    existing_races = set(doc.get('head_frames', {}).keys()) - {BASE_NAME}

    frame = dict(head['head_frame'])
    frame['head_size_measured'] = frame['head_size']
    frames = dict(doc.get('head_frames', {}))
    frames[BASE_NAME] = frame
    doc['head_frames'] = dict(sorted(frames.items()))

    targets = dict(doc.get('head_target_height', {}))
    targets[BASE_NAME] = head['head_target_height']
    doc['head_target_height'] = dict(sorted(targets.items()))

    attach = dict(doc.get('attach_gltf', {}))
    attach[BASE_NAME] = dict(
        anchor=head['attach']['anchor'],
        falloff=head['attach']['falloff'],
        mode=head['attach']['mode'],
    )
    doc['attach_gltf'] = dict(sorted(attach.items()))

    eb.dump_json(bases_path, doc)
    final_races = set(doc['head_frames'].keys())
    if not existing_races.issubset(final_races):
        raise RuntimeError('bases.json update lost existing races!')
    return bases_path, sorted(final_races)


def _render_gnome_head_sheet(batch_dir, hats_dir):
    """Render `heads/gnome_female/check_sheet.png` showing base + all 4 hats & 6 noses (front + side)."""
    base_dir = Path(batch_dir) / 'bases' / BASE_NAME
    bpy.ops.wm.read_factory_settings(use_empty=True)
    imported = heads_mod._import_glb(base_dir / 'base.glb')
    arm = next(o for o in imported if o.type == 'ARMATURE')
    hb = arm.matrix_world @ arm.data.bones['Head'].head_local
    sections = [o for o in imported if o.type == 'MESH' and o.name.startswith('sec_')]
    default_head = next(o for o in imported if o.type == 'MESH' and o.name == 'head')
    for o in sections:
        o['os_body'] = True

    columns = [('default', sections + [default_head], [])]
    # 6 combined presets cover all 4 hats and all 6 noses cleanly
    for pid, hid, nid in HEAD_PRESETS:
        objs = heads_mod._import_glb(Path(hats_dir) / f'{pid}.glb')
        meshes = [o for o in objs if o.type == 'MESH']
        for m in meshes:
            m.matrix_world = Matrix.Translation(hb) @ m.matrix_world
        columns.append((f'{hid}+{nid}', sections + meshes, []))

    originals = list(bpy.data.objects)
    # Use larger vertical framing because gnome hat rises ~1.0 m above Head bone
    sc = bpy.context.scene
    spacing, th, tw = 1.65, 2.20, 1.65
    zc = 0.96
    tiles = []
    for i, (label, members, _) in enumerate(columns):
        copies = [heads_mod._detach(m) for m in members]
        for c in copies:
            c.color = heads_mod.BODY_COLOUR if c.get('os_body') else heads_mod.HEAD_COLOUR
        tiles.append(heads_mod._tile(i, spacing, (hb.x, hb.y), copies))
        heads_mod._label(label, (i * spacing, -1.2, zc - th / 2 + 0.08), 0.095)
    for o in originals:
        o.hide_render = True
    n = len(columns)
    px = 260
    cam = heads_mod._setup_render(int(n * tw * px), int(th * px), n * spacing)
    cam.location = ((n - 1) * spacing / 2, -6.0, zc)
    cam.rotation_euler = (math.radians(90), 0, 0)
    out = Path(hats_dir) / 'check_sheet.png'
    parts = []
    for name, rot in (('front', 0), ('3q', 35), ('side', 90)):
        for t in tiles:
            t.rotation_euler = (0, 0, math.radians(rot))
        p = out.with_name(out.stem + f'_{name}.png')
        heads_mod._render(p)
        parts.append(p)
    heads_mod._stack(parts, out)
    for p in parts:
        p.unlink(missing_ok=True)
    return out


def export_gnome_heads(project_path, batch_dir):
    """Export `<batch-dir>/heads/gnome_female/` (hats, noses, combined presets, catalog, check_sheet)
    and update `<batch-dir>/heads/bases.json`."""
    project_path = Path(project_path).resolve()
    batch_dir = Path(batch_dir).resolve()
    base_json = batch_dir / 'bases' / BASE_NAME / 'base.json'
    if not base_json.is_file():
        raise FileNotFoundError(f'{base_json} missing; run base export first')
    base_rec = json.loads(base_json.read_text(encoding='utf-8'))
    ref_h = base_rec['head']['head_target_height']

    heads_root = batch_dir / 'heads'
    out = heads_root / BASE_NAME
    out.mkdir(parents=True, exist_ok=True)

    # Re-open source blend cleanly (read-only) to extract exact hat and nose meshes
    bpy.ops.wm.open_mainfile(filepath=str(project_path), load_ui=False)
    rig = bpy.data.objects['base'].find_armature()
    eb.reset_pose(rig)
    hb = rig.matrix_world @ rig.data.bones['head.x'].head_local

    tmp_coll = bpy.data.collections.new('_gnome_head_export')
    bpy.context.scene.collection.children.link(tmp_coll)
    mat_hat = _make_material('AF_Hat', HAT_COLOUR, roughness=0.88)
    mat_skin = _make_material('AF_Skin', SKIN_COLOUR, roughness=0.88)

    coord_desc = (
        'native body Head-bone frame: origin = Head bone of gnome_female '
        f'{eb.gltf_vec(hb)}, glTF Y-up, face +Z, metres; attach GLB root directly to Head bone'
    )

    hat_rows = {}
    for hid, src_name, desc, is_def in HAT_SOURCES:
        src = bpy.data.objects[src_name]
        obj, stats = _build_head_frame_mesh(hid, [(src, mat_hat)], hb, tmp_coll)
        morph_names = _add_head_frame_morphs(obj)
        glb_path = out / f'{hid}.glb'
        _export_single_head_glb(obj, glb_path)
        meta = dict(
            id=hid,
            part='hat',
            source_object=src_name,
            description=desc,
            default=is_def,
            geometry=glb_path.name,
            race=BASE_NAME,
            replacement_for='head_hat',
            attach_bone='Head',
            binding='rigid_head_bone',
            coordinate_space=coord_desc,
            reference_base=BASE_NAME,
            reference_head_height=ref_h,
            materials=dict(hat='AF_Hat'),
            morphs=dict(names=morph_names, range=[-1, 1], default=0),
            usable=True,
            **stats,
        )
        eb.dump_json(out / f'{hid}.json', meta)
        hat_rows[hid] = dict(
            geometry=glb_path.name,
            metadata=f'{hid}.json',
            source_object=src_name,
            default=is_def,
            vertices=stats['vertices'],
            tris=stats['tris'],
            usable=True,
        )
        me = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(me)

    nose_rows = {}
    for nid, src_name, desc, is_def in NOSE_SOURCES:
        src = bpy.data.objects[src_name]
        obj, stats = _build_head_frame_mesh(nid, [(src, mat_skin)], hb, tmp_coll)
        morph_names = _add_head_frame_morphs(obj)
        # Also add a local `nose_size` morph about the nose's own centroid so nose size can be tuned independently
        basis = obj.data.shape_keys.key_blocks[0]
        centroid = sum((v.co for v in basis.data), Vector()) / len(basis.data)
        kb = obj.shape_key_add(name='nose_size', from_mix=False)
        for kv, bv in zip(kb.data, basis.data):
            kv.co = bv.co + (bv.co - centroid) * 0.35
        kb.slider_min, kb.slider_max, kb.value = -1.0, 1.0, 0.0
        morph_names.append('nose_size')

        glb_path = out / f'{nid}.glb'
        _export_single_head_glb(obj, glb_path)
        meta = dict(
            id=nid,
            part='nose',
            source_object=src_name,
            description=desc,
            default=is_def,
            geometry=glb_path.name,
            race=BASE_NAME,
            replacement_for='head_nose',
            attach_bone='Head',
            binding='rigid_head_bone',
            coordinate_space=coord_desc,
            reference_base=BASE_NAME,
            reference_head_height=ref_h,
            materials=dict(skin='AF_Skin'),
            morphs=dict(names=morph_names, range=[-1, 1], default=0),
            usable=True,
            **stats,
        )
        eb.dump_json(out / f'{nid}.json', meta)
        nose_rows[nid] = dict(
            geometry=glb_path.name,
            metadata=f'{nid}.json',
            source_object=src_name,
            default=is_def,
            vertices=stats['vertices'],
            tris=stats['tris'],
            usable=True,
        )
        me = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(me)

    hat_obj_map = {hid: bpy.data.objects[src] for hid, src, _, _ in HAT_SOURCES}
    nose_obj_map = {nid: bpy.data.objects[src] for nid, src, _, _ in NOSE_SOURCES}

    preset_rows = {}
    for pid, hid, nid in HEAD_PRESETS:
        obj, stats = _build_head_frame_mesh(
            pid,
            [(hat_obj_map[hid], mat_hat), (nose_obj_map[nid], mat_skin)],
            hb,
            tmp_coll,
        )
        morph_names = _add_head_frame_morphs(obj)
        glb_path = out / f'{pid}.glb'
        _export_single_head_glb(obj, glb_path)
        meta = dict(
            id=pid,
            part='head_preset',
            hat=hid,
            nose=nid,
            geometry=glb_path.name,
            race=BASE_NAME,
            replacement_for='head',
            attach_bone='Head',
            binding='hat_nose',
            coordinate_space=coord_desc,
            reference_base=BASE_NAME,
            reference_head_height=ref_h,
            materials=dict(hat='AF_Hat', skin='AF_Skin'),
            morphs=dict(names=morph_names, range=[-1, 1], default=0),
            tusks={},
            ears=[],
            usable=True,
            problems=[],
            review=[],
            **stats,
        )
        eb.dump_json(out / f'{pid}.json', meta)
        preset_rows[pid] = dict(
            geometry=glb_path.name,
            metadata=f'{pid}.json',
            hat=hid,
            nose=nid,
            tusks=False,
            ears=False,
            usable=True,
        )
        me = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(me)

    catalog = dict(
        version=1,
        race=BASE_NAME,
        reference_base=BASE_NAME,
        reference_head_height=ref_h,
        head_mode='hat_nose',
        default_hat='hat_00',
        default_nose='nose_00',
        hats=hat_rows,
        noses=nose_rows,
        heads=preset_rows,
        note='Gnome heads consist of a modular hat + nose attached directly to the Head bone '
             '(no spherical skull). Use `hats` + `noses` to mix-and-match all 4x6=24 combinations, '
             'or `heads` for combined hat+nose presets.',
    )
    eb.dump_json(out / 'catalog.json', catalog)

    bases_path, bases_races = _update_bases_json(heads_root, base_json)
    sheet_path = _render_gnome_head_sheet(batch_dir, out)

    return dict(
        heads_dir=str(out),
        catalog=str(out / 'catalog.json'),
        bases_json=str(bases_path),
        bases_races=bases_races,
        hats=len(hat_rows),
        noses=len(nose_rows),
        presets=len(preset_rows),
        check_sheet=str(sheet_path),
    )


def main(argv=None):
    args = sys.argv[sys.argv.index('--') + 1:] if argv is None and '--' in sys.argv else (argv or [])
    p = argparse.ArgumentParser(description='Export gnome_female base + modular hat/nose heads')
    p.add_argument('--project', default=str(eb.PROJECTS / 'gnome_female.blend'))
    p.add_argument('--batch-dir', required=True, help='e.g. ../../export/outfit_studio/20261120-v1')
    p.add_argument('--layout', default='fine', choices=('fine', 'coarse'))
    p.add_argument('--skip-heads', action='store_true')
    a = p.parse_args(args)

    t0 = time.time()
    project = Path(a.project).resolve()
    sha_before = eb.sha256(project)
    batch_dir = Path(a.batch_dir).resolve()

    base_res = export_gnome_base(project, batch_dir / 'bases' / BASE_NAME, layout=a.layout)
    heads_res = None if a.skip_heads else export_gnome_heads(project, batch_dir)

    sha_after = eb.sha256(project)
    if sha_before != sha_after:
        raise RuntimeError(f'Source project was modified on disk! {project}')

    summary = dict(
        base=base_res,
        heads=heads_res,
        project_unchanged=True,
        seconds=round(time.time() - t0, 1),
    )
    print('EXPORT_GNOME_BASE', json.dumps(summary, indent=2), flush=True)
    return summary


if __name__ == '__main__':
    main()
