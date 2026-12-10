"""Material-role labelling shared by reduce_model.py and make_highpoly_blend.py.

Roles (palette.py): 0 base (body + all anchors), 1..K the garment colours of the palette (legacy
tricolor_v1: 1 primary, 2 secondary; white_anchor_v2: primary, secondary, tertiary, accent), K+1 no
usable colour.

Evidence per texture sample
  * hue: nearest swatch hue within HUE_TOLERANCE degrees. Saturation is NOT compared: Tripo's body
    red is more saturated than the swatch, and the old chromaticity-distance test rejected it.
  * weight: ramps with saturation and brightness, so murky pixels count little and grey/black
    pixels count nothing.
  * visibility: texture only counts where one of the concept cameras saw the surface. Unseen areas
    (inner legs, crotch, armpits) are Tripo's invention and count UNSEEN_WEIGHT.

Low-poly faces combine evidence with a soft module prior from the base body, the mirror face
(symmetric modules) and crease-aware neighbours; every face records which of those decided it.
The prior's body zones come from the base's per-face body parts (base_views/<race>/parts.npz,
transferred onto the mesh by BaseParts/fit_base/transfer_parts below), which works for any pose;
without a parts file they fall back to the T-pose landmarks of base_views/<race>/regions.json.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from palette import HUE_TOLERANCE, SAT_RAMP, VAL_RAMP, Palette, hsv, ramp, swatch_rgb  # noqa: E402,F401

UNSEEN_WEIGHT = .05       # texture on surfaces no concept view saw
GRAZING_COS = .25         # view cosine at which a surface counts as fully seen
PRIOR_WEIGHT = .6         # strength of the module prior (score units; full clear evidence = 1)
NEIGHBOUR_WEIGHT = .25    # per smooth edge
MIRROR_WEIGHT = .5
TIE_BONUS = 1e-6          # score bonus of the default garment: breaks exact ties between garment classes only
SYMMETRIC_MODULES = {'body_armor'}
SOURCES = ('texture', 'symmetry', 'prior', 'neighbours', 'off_body', 'riser', 'mirrored')
# 'mirrored' never appears on the labelled LOD faces: only the copies added to the wearable carry it
OFF_BODY_PENALTY = 3.      # base score taken away from a face fully outside the base body (clear texture = 1)
OFF_BODY_MARGIN = .02      # added to the bare-mesh p99.9 clearance of a part (normalized units, height 2)
OFF_BODY_FLOOR = .03       # threshold never below this
OFF_BODY_RAMP = .02        # the penalty grows over this distance beyond the threshold
RISER_MIN_ANGLE = 60.      # degrees between a hem riser's normal and the nearest base surface normal
RISER_RINGS = 2            # a riser may only flip next to wear faces, at most this many rings deep
OFF_BODY_MIN_PRIOR = .4    # only where the module prior allows wear (body parts that must stay bare are exempt)


def classify_samples(colors, palette):
    """Return (class 0..K+1, weight 0..1) per colour sample. `palette` is a palette.Palette or anything
    Palette.coerce takes (a legacy swatches dict, a palette dict, a JSON path)."""
    return Palette.coerce(palette).classify(colors)


# ---------------------------------------------------------------- cameras and visibility

def load_cameras(transforms_path, regions, omit=()):
    """Concept cameras mapped into the normalized frame (base bbox centre XY, feet Z=0, height 2).

    `omit`: view names (`back`, `front_three_quarter`, ...) of a three-view module whose image does not exist; those
    cameras are left out, so surfaces only they would have seen count as unseen."""
    omit = {str(o)[:-4] if str(o).endswith('.png') else str(o) for o in omit or ()}
    t = json.loads(Path(transforms_path).read_text(encoding='utf-8-sig'))
    low = np.array(regions['base_scene_bbox']['min'])
    high = np.array(regions['base_scene_bbox']['max'])
    origin = (low + high) / 2
    origin[2] = low[2]
    scale = 2 / (high[2] - low[2])
    cams = []
    for frame in t['frames']:
        if frame['name'] in omit:
            continue
        m = np.array(frame['transform_matrix'])
        cams.append({'name': frame['name'], 'position': (m[:3, 3] - origin) * scale,
                     'rotation': m[:3, :3], 'tan_half': math.tan(t['camera_angle_x'] / 2)})
    return cams


def visibility(points, normals, tree, cameras, eps=.004):
    """Per point: best view cosine over unoccluded concept cameras (0 = never seen)."""
    from mathutils import Vector
    best = np.zeros(len(points))
    for cam in cameras:
        to_cam = cam['position'][None] - points
        dist = np.linalg.norm(to_cam, axis=1)
        unit = to_cam / np.maximum(dist[:, None], 1e-12)
        cos = (normals * unit).sum(1)
        local = (points - cam['position'][None]) @ cam['rotation']   # camera looks down -Z
        depth = -local[:, 2]
        inside = (depth > 0) & (np.abs(local[:, 0]) < depth * cam['tan_half']) & \
                 (np.abs(local[:, 1]) < depth * cam['tan_half'])
        todo = np.flatnonzero(inside & (cos > 0) & (cos > best))
        start = points[todo] + normals[todo] * eps
        for i, origin, direction, d in zip(todo, start, unit[todo], dist[todo]):
            hit = tree.ray_cast(Vector(origin), Vector(direction), float(d))
            if hit[0] is None:
                best[i] = cos[i]
    return best


def visibility_weight(best_cos, have_cameras):
    if not have_cameras:
        return np.ones_like(best_cos)
    return np.maximum(ramp(best_cos, 0, GRAZING_COS), UNSEEN_WEIGHT)


# ---------------------------------------------------------------- enclosed (interior) surface

INTERIOR_RAYS = 14         # outward-hemisphere rays per face
INTERIOR_MIN_ELEVATION = 20.  # degrees above the face plane; flatter rays graze their own neighbourhood
INTERIOR_EPS = .004        # ray origin offset along the normal (normalized units, height 2)
# Area share of enclosed faces that flags a source and (mode auto) triggers stripping. Calibrated on 30
# Tripo sources (2026-10-22): bare bases <= 0.005, plate-mail modules <= 0.044, a double-shell source 0.415.
INTERIOR_THRESHOLD = .15


def hemisphere_rays(normals, count=INTERIOR_RAYS):
    """(n, count, 3) unit directions over each face's outward hemisphere (Fibonacci spiral, first = normal,
    nothing flatter than INTERIOR_MIN_ELEVATION)."""
    k = np.arange(count) + .5
    sin_min = math.sin(math.radians(INTERIOR_MIN_ELEVATION))
    z = 1 - (1 - sin_min) * k / count                      # cos(polar) from 1 down to sin_min
    z[0] = 1.
    phi = k * math.pi * (3 - math.sqrt(5))
    r = np.sqrt(np.maximum(1 - z * z, 0))
    local = np.stack([r * np.cos(phi), r * np.sin(phi), z], axis=1)
    helper = np.where(np.abs(normals[:, 2:3]) < .9, np.array([[0., 0., 1.]]), np.array([[1., 0., 0.]]))
    t = np.cross(normals, helper)
    t /= np.linalg.norm(t, axis=1, keepdims=True)
    b = np.cross(normals, t)
    return local[None, :, 0:1] * t[:, None] + local[None, :, 1:2] * b[:, None] + local[None, :, 2:3] * normals[:, None]


def escaping_rays(v, f, tree, ids, normals=None, count=INTERIOR_RAYS, stop_at_first=False):
    """Per face in `ids`: how many of `count` rays over the outward hemisphere (from the centroid,
    nudged along the normal) leave the mesh without hitting any triangle. 0 = enclosed: the face
    looks only at other surface, e.g. an inner shell or skin under armour. With `stop_at_first`,
    faces count 1 as soon as one ray escapes (cheaper; only 0 vs >0 is meaningful)."""
    from mathutils import Vector
    if normals is None:
        normals = face_normals(v, f)[0]
    n = normals[ids]
    origin = v[f[ids]].mean(1) + n * INTERIOR_EPS
    rays = hemisphere_rays(n, count)
    out = np.zeros(len(ids), np.int64)
    for i in range(len(ids)):
        o = Vector(origin[i])
        for d in rays[i]:
            if tree.ray_cast(o, Vector(d))[0] is None:
                out[i] += 1
                if stop_at_first:
                    break
    return out


def enclosed_faces(v, f, tree, count=INTERIOR_RAYS):
    """Per face: True when no outward ray escapes (inner shell, duplicated body). Isolated faces and
    small islands are merged into their surroundings (clean_parts) so the result is contiguous."""
    normals, area = face_normals(v, f)
    esc = escaping_rays(v, f, tree, np.arange(len(f)), normals, count, stop_at_first=True)
    return clean_parts(v, f, (esc == 0).astype(np.int64), area).astype(bool)


def interior_metrics(v, f, tree=None, samples=5000, seed=11, count=INTERIOR_RAYS):
    """Interior-surface audit of a mesh: area share of faces whose outward hemisphere is fully
    blocked (`interior_area_share`, no ray escapes), mostly blocked (<= 1 escapes) and blocked along
    the normal alone (`normal_blocked_share`, the simple test), from an area-weighted face sample.
    A closed concavity (inner thigh, armpit) still lets some rays out; an inner shell or a
    duplicated body does not."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    if tree is None:
        tree = BVHTree.FromPolygons(v.tolist(), f.tolist(), all_triangles=True)
    normals, area = face_normals(v, f)
    ids = np.random.default_rng(seed).choice(len(f), samples, p=area / area.sum())
    esc = escaping_rays(v, f, tree, ids, normals, count)
    origin = v[f[ids]].mean(1) + normals[ids] * INTERIOR_EPS
    gap = []
    for i, o in zip(ids[esc == 0], origin[esc == 0]):
        hit = tree.ray_cast(Vector(o), Vector(normals[i]))
        if hit[0] is not None:
            gap.append(hit[3])
    return {'interior_area_share': float((esc == 0).mean()),
            'interior_area_share_loose': float((esc <= 1).mean()),
            'normal_blocked_share': float(np.mean([tree.ray_cast(Vector(o), Vector(normals[i]))[0] is not None
                                                   for i, o in zip(ids, origin)])),
            'interior_gap_median': float(np.median(gap)) if gap else None,
            'samples': samples, 'rays': count, 'total_area': float(area.sum())}


# ---------------------------------------------------------------- base body parts

PART_RADIUS = .07          # soft part membership kernel radius (normalized units, height 2)
NORMAL_PENALTY = .04       # hard transfer: extra distance a flipped normal is worth
BASE_SAMPLES = 20000       # dense area-uniform surface samples of the base
MULTI_SAMPLE_FACES = 20000  # meshes up to this size vote with 4 points per face
ISLAND_TINY, ISLAND_SMALL = .0005, .003   # area share of a part island that is always / usually merged
SCALE_RANGE = (.6, 1.6)


def _sample_surface(v, f, count, seed):
    normals, area = face_normals(v, f)
    rng = np.random.default_rng(seed)
    ids = rng.choice(len(f), count, p=area / area.sum())
    r, s = np.sqrt(rng.random(count)), rng.random(count)
    w = np.stack((1 - r, r * (1 - s), r * s), axis=1)
    return np.einsum('ij,ijk->ik', w, v[f[ids]]), ids, normals[ids]


# Knee cops (plate body armour whose thigh section continues over the knee; user request 2026-10-25, the cop is its OWN rigid section):
# with `knee_cops` on, the knee band of the BASE gets its own body parts `knee_cop.l/.r` before anything uses it: the top of each lower-leg
# part (`leg_stretch.*`, from the knee ring down `band_fraction` of the knee->ankle distance) and the bottom of the thigh part
# (`thigh_stretch.*`, `above_fraction` of that distance above the knee ring). The garment may be there (the module prior and the
# wearable cut only keep leg_stretch / foot / forearm / hand / head bare, `knee_cop` is none of them), and split_pieces / segment-first
# use the part as the zone of the knee_l / knee_r sections. The rest of the shin stays leg_stretch (bare).
KNEE_COP_BAND = .33        # default: share of the knee->ankle distance below the knee ring (config.json knee_cops.band_fraction)
KNEE_COP_ABOVE = .15       # default: share of that distance above the knee ring (config.json knee_cops.above_fraction)
KNEE_COP_PARTS = ('knee_cop.l', 'knee_cop.r')
CONFIG = Path(__file__).resolve().parent / 'config.json'


def _knee_cfg(key, default):
    try:
        return float((json.loads(CONFIG.read_text(encoding='utf-8-sig')).get('knee_cops') or {}).get(key, default))
    except (OSError, ValueError):
        return default


def knee_cop_band(fraction=None):
    """The knee band below the knee ring as a share of the knee->ankle length: `fraction` if given (a number), else config.json
    knee_cops.band_fraction, else KNEE_COP_BAND. A dict (manifest knee_cops record or CLI options) gives its `band_fraction`."""
    if isinstance(fraction, dict):
        fraction = fraction.get('band_fraction')
    if fraction is not None and fraction is not True:
        return float(fraction)
    return _knee_cfg('band_fraction', KNEE_COP_BAND)


def knee_cop_above(fraction=None):
    """The share of the knee->ankle length above the knee ring that counts as knee cop (config.json knee_cops.above_fraction); a dict gives its `above_fraction`."""
    if isinstance(fraction, dict):
        fraction = fraction.get('above_fraction')
    if fraction is not None and fraction is not True:
        return float(fraction)
    return _knee_cfg('above_fraction', KNEE_COP_ABOVE)


def knee_cop_parts(v, f, part, names, fraction=None, above=None):
    """Relabel the knee band of each leg of a base as the parts `knee_cop.l` / `knee_cop.r` (appended to `names`).

    Per side the knee point is the mean of the vertices the thigh_stretch and leg_stretch triangles share (the knee ring), the ankle
    point the mean of those shared with the foot. A triangle whose centroid projects onto the knee->ankle axis within the first `fraction`
    (config.json knee_cops.band_fraction, default KNEE_COP_BAND) of it, if it is a leg_stretch triangle, or within `above` (default
    KNEE_COP_ABOVE) of it above the knee, if it is a thigh_stretch triangle, becomes the side's knee_cop. The axis is the part's own
    (a splayed A-pose leg is measured along its own direction). A side without both rings (a legless base: gnome_female's leg part is a
    0.02-tall hem) is left unchanged and reported. Returns (new part array, new names, info)."""
    if isinstance(fraction, dict) and above is None:     # a manifest `knee_cops` record: replay exactly the band the reduction used
        above = fraction
    fraction, above = knee_cop_band(fraction), knee_cop_above(above)
    part = np.asarray(part).copy()
    f = np.asarray(f)
    names = list(names)
    info = {'band_fraction': fraction, 'above_fraction': above, 'sides': {}}
    for side in ('l', 'r'):
        leg_name, thigh_name, foot_name = f'leg_stretch.{side}', f'thigh_stretch.{side}', f'foot.{side}'
        if not all(n in names for n in (leg_name, thigh_name, foot_name)):
            info['sides'][side] = {'status': 'unchanged', 'reason': 'part missing'}
            continue
        leg, thigh, foot = names.index(leg_name), names.index(thigh_name), names.index(foot_name)
        verts = lambda i: set(f[part == i].ravel().tolist())
        v_leg = verts(leg)
        knee_ring, ankle_ring = sorted(v_leg & verts(thigh)), sorted(v_leg & verts(foot))
        if not knee_ring or not ankle_ring:
            info['sides'][side] = {'status': 'unchanged', 'reason': 'no knee ring' if not knee_ring else 'no ankle ring'}
            continue
        knee, ankle = v[knee_ring].mean(0), v[ankle_ring].mean(0)
        axis = ankle - knee
        length2 = float(axis @ axis)
        if length2 < 1e-8:
            info['sides'][side] = {'status': 'unchanged', 'reason': 'degenerate knee-ankle axis'}
            continue
        cop_name = f'knee_cop.{side}'
        if cop_name not in names:
            names.append(cop_name)
        cop = names.index(cop_name)
        t_of = lambda ids: ((v[f[ids]].mean(1) - knee) @ axis) / length2    # 0 at the knee ring, 1 at the ankle ring, < 0 above the knee
        leg_faces, thigh_faces = np.flatnonzero(part == leg), np.flatnonzero(part == thigh)
        below = leg_faces[t_of(leg_faces) < fraction]
        over = thigh_faces[t_of(thigh_faces) > -above]
        part[below] = cop
        part[over] = cop
        info['sides'][side] = {'status': 'applied', 'faces_moved': int(len(below) + len(over)), 'faces_below_knee': int(len(below)),
                               'faces_above_knee': int(len(over)), 'leg_faces': int(len(leg_faces)),
                               'knee': [round(float(x), 4) for x in knee], 'ankle': [round(float(x), 4) for x in ankle],
                               'length': round(float(np.sqrt(length2)), 4)}
    return part, names, info


class BaseParts:
    """Per-triangle body parts of a marker base (base_parts.py npz): nearest-surface lookup and
    soft membership. `names[part]` are Armourforge bone names (head.x, hand.l, forearm_stretch.r...).
    """

    def __init__(self, v, f, part, names, path=None, sha256=None, samples=None, clearance=None, knee_cops=None):
        self.v, self.f, self.part, self.names = v, f, part, list(names)
        self.path, self.sha256, self._tree = path, sha256, None
        self.knee_cops = knee_cops   # knee_cop_parts info when the knee band was relabelled thigh, else None
        self.clearance = clearance   # base_clearance.py record: p99.9 outside distance per part
        if samples is None:
            pts, ids, normals = _sample_surface(v, f, BASE_SAMPLES, 7)
            samples = (pts, part[ids], normals)
        self.samples = samples     # points, part, normal

    @classmethod
    def load(cls, path, clearance_path=None, knee_cops=None):
        """`clearance_path` defaults to clearance.json beside the parts file (absent = no off-body rule). `knee_cops`: None/False =
        the file's parts as they are; True or a band fraction = the knee band of each leg becomes the part knee_cop.l/.r (knee_cop_parts; True, a band fraction or a manifest `knee_cops` dict)."""
        z = np.load(path, allow_pickle=False)
        beside = Path(clearance_path) if clearance_path else Path(path).with_name('clearance.json')
        v, f, part = z['v'].astype(float), z['f'].astype(np.int64), z['part'].astype(np.int64)
        names = [str(n) for n in z['part_names']]
        cops = None
        if knee_cops is not None and knee_cops is not False:
            part, names, cops = knee_cop_parts(v, f, part, names, knee_cops)
        return cls(v, f, part, names, str(path), str(z['source_sha256']),
                   clearance=json.loads(beside.read_text(encoding='utf-8-sig')) if beside.is_file() else None, knee_cops=cops)

    @property
    def tree(self):
        if self._tree is None:
            from mathutils.bvhtree import BVHTree
            self._tree = BVHTree.FromPolygons(self.v.tolist(), self.f.tolist(), all_triangles=True)
        return self._tree

    def moved(self, scale, translation):
        """The base after `x -> scale * x + translation` (fit_base result)."""
        pts, part, normals = self.samples
        return BaseParts(self.v * scale + translation, self.f, self.part, self.names, self.path,
                         self.sha256, (pts * scale + translation, part, normals), self.clearance, self.knee_cops)

    def nearest_part(self, points, normals=None):
        """Part of the nearest base surface point. With face `normals`, a base triangle whose normal
        agrees wins over a slightly nearer one facing away (NORMAL_PENALTY per unit of disagreement)."""
        from mathutils import Vector
        tree, out = self.tree, np.empty(len(points), np.int64)
        for i, p in enumerate(points):
            co = Vector(p)
            hit = tree.find_nearest(co)
            best = hit[2]
            if normals is not None:
                near = tree.find_nearest_range(co, hit[3] + NORMAL_PENALTY)
                if len(near) > 1:
                    n = Vector(normals[i])
                    best = min(near, key=lambda h: h[3] + NORMAL_PENALTY * (1 - max(h[1].dot(n), 0)))[2]
            out[i] = self.part[best]
        return out

    def signed_distance(self, points):
        """Distance to the nearest base surface point, positive outside the body (base normal side)."""
        from mathutils import Vector
        tree, out = self.tree, np.empty(len(points))
        for i, p in enumerate(points):
            co = Vector(p)
            loc, normal, _, dist = tree.find_nearest(co)
            out[i] = dist if (co - loc).dot(normal) >= 0 else -dist
        return out

    def nearest_normal(self, points):
        """Outward normal of the base triangle nearest to each point."""
        from mathutils import Vector
        return np.array([tuple(self.tree.find_nearest(Vector(p))[1]) for p in points])

    def membership(self, points, normals=None, radius=PART_RADIUS):
        """(n, parts) distance-weighted vote of base surface samples within `radius` of each point
        (triangular kernel, mild normal weighting); rows sum to 1. Points with no sample in range
        take their nearest part outright."""
        pts, label, sample_normals = self.samples
        count = len(self.names)
        pack = lambda a: (a[..., 0] << 42) | (a[..., 1] << 21) | a[..., 2]
        cells = np.floor(pts / radius).astype(np.int64) + 1024
        order = np.argsort(pack(cells), kind='stable')
        sorted_key = pack(cells)[order]
        qcells = np.floor(points / radius).astype(np.int64) + 1024
        qkey = pack(qcells)
        qorder = np.argsort(qkey, kind='stable')
        uniq, starts = np.unique(qkey[qorder], return_index=True)
        offsets = np.array([(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)])
        out = np.zeros((len(points), count))
        onehot = np.eye(count)
        for members in np.split(qorder, starts[1:]):
            cand = []
            for off in offsets:
                key = pack(qcells[members[0]] + off)
                lo, hi = np.searchsorted(sorted_key, key, 'left'), np.searchsorted(sorted_key, key, 'right')
                if hi > lo:
                    cand.append(order[lo:hi])
            if not cand:
                continue
            cand = np.concatenate(cand)
            d = np.linalg.norm(points[members][:, None] - pts[cand][None], axis=2)
            w = np.clip(1 - d / radius, 0, 1)
            if normals is not None:
                w = w * (.3 + .7 * np.clip(normals[members] @ sample_normals[cand].T, 0, 1))
            out[members] = w @ onehot[label[cand]]
        empty = out.sum(1) < 1e-9
        if empty.any():
            out[empty, self.nearest_part(points[empty])] = 1
        return out / out.sum(1, keepdims=True)


def fit_base(base, v, f, tree=None, iterations=15, keep=.7, count=4000, seed=3):
    """Trimmed ICP of the base body onto mesh (v, f): uniform scale + translation only, no rotation.

    Each iteration pairs base samples with their nearest mesh point and mesh samples with their
    nearest base point, keeps the closest `keep` fraction of each direction (armour bulk and Tripo
    inventions fall outside), and solves the closed-form scale/translation. The best iterate wins;
    identity is used when no iterate beats the starting residual. Returns (scale, translation, info);
    residuals are mean trimmed distances in normalized units (height 2).
    """
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    if tree is None:
        tree = BVHTree.FromPolygons(v.tolist(), f.tolist(), all_triangles=True)
    mesh_pts = _sample_surface(v, f, count, seed)[0]
    base_pts = base.samples[0][np.random.default_rng(seed).choice(len(base.samples[0]), count, replace=False)]

    def pairs(s, t):
        p = base_pts * s + t
        q = np.array([tuple(tree.find_nearest(Vector(x))[0]) for x in p])
        d1 = np.linalg.norm(p - q, axis=1)
        inv = (mesh_pts - t) / s
        c = np.array([tuple(base.tree.find_nearest(Vector(x))[0]) for x in inv])
        d2 = np.linalg.norm(inv - c, axis=1) * s
        k1, k2 = d1 <= np.quantile(d1, keep), d2 <= np.quantile(d2, keep)
        return (np.concatenate([base_pts[k1], c[k2]]), np.concatenate([q[k1], mesh_pts[k2]]),
                float(np.concatenate([d1[k1], d2[k2]]).mean()))

    s, t = 1., np.zeros(3)
    P, Q, start = pairs(s, t)
    best = (start, s, t)
    used = 0
    for _ in range(iterations):
        pm, qm = P.mean(0), Q.mean(0)
        dp = P - pm
        s_new = min(max(float((dp * (Q - qm)).sum() / (dp * dp).sum()), SCALE_RANGE[0]), SCALE_RANGE[1])
        t_new = qm - s_new * pm
        settled = abs(s_new - s) < 1e-5 and np.abs(t_new - t).max() < 1e-5
        s, t = s_new, t_new
        P, Q, res = pairs(s, t)
        used += 1
        if np.isfinite(res) and res < best[0]:
            best = (res, s, t)
        if settled:
            break
    res, s, t = best
    icp = res < start - 1e-6
    if not icp:
        res, s, t = start, 1., np.zeros(3)
    return s, t, {'method': 'trimmed_icp_scale_translation', 'used': 'icp' if icp else 'identity',
                  'scale': float(s), 'translation': [float(x) for x in t], 'iterations': used,
                  'keep_fraction': keep, 'residual_identity': start, 'residual_fitted': res,
                  'residual_identity_pct_height': start / 2 * 100, 'residual_fitted_pct_height': res / 2 * 100}


def _components(n, a, b):
    """Connected-component root (smallest face index) per face, given edges a-b."""
    lab = np.arange(n)
    while True:
        m = np.minimum(lab[a], lab[b])
        new = lab.copy()
        np.minimum.at(new, a, m)
        np.minimum.at(new, b, m)
        new = new[new]
        if np.array_equal(new, lab):
            return lab
        lab = new


def clean_parts(v, f, part, area):
    """Merge isolated faces and small islands of a part into the neighbouring part they share
    the most edges with, so parts form contiguous regions. A part's only island is kept unless
    it is a single face or negligible."""
    part = part.copy()
    count = int(part.max()) + 1
    _, weld = np.unique(np.round(v / 1e-6).astype(np.int64), axis=0, return_inverse=True)
    a, b = face_adjacency(weld.reshape(-1)[f])
    total = area.sum()
    for _ in range(4):
        same = part[a] == part[b]
        comp = np.unique(_components(len(f), a[same], b[same]), return_inverse=True)[1].reshape(-1)
        n = comp.max() + 1
        c_area, c_faces = np.bincount(comp, area, n), np.bincount(comp, minlength=n)
        c_part = np.zeros(n, np.int64)
        c_part[comp] = part
        biggest = np.zeros(count)
        np.maximum.at(biggest, c_part, c_area)
        small = (c_faces <= 1) | (c_area < ISLAND_TINY * total) | \
                ((c_area < ISLAND_SMALL * total) & (c_area < biggest[c_part]))
        if not small.any():
            break
        edge = ~same
        owner = np.concatenate([comp[a[edge]], comp[b[edge]]])
        other = np.concatenate([part[b[edge]], part[a[edge]]])
        pick = small[owner]
        keys, votes = np.unique(owner[pick] * count + other[pick], return_counts=True)
        if not len(keys):
            break
        order = np.lexsort((-votes, keys // count))
        keys = keys[order]
        first = np.r_[True, keys[1:] // count != keys[:-1] // count]
        target = np.full(n, -1)
        target[keys[first] // count] = keys[first] % count
        move = target[comp] >= 0
        if not move.any():
            break
        part[move] = target[comp][move]
    return part


def transfer_parts(v, f, base, clean=True):
    """Body part per face of mesh (v, f): the part of the nearest `base` surface, then cleaned.

    `base` must already be fitted to the mesh (BaseParts.moved). Small meshes vote with the centroid
    and three points towards the corners (centroid breaks ties), so a large low-poly face is not
    decided by one point.
    """
    normals, area = face_normals(v, f)
    cent = v[f].mean(1)
    if len(f) > MULTI_SAMPLE_FACES:
        part = base.nearest_part(cent, normals)
    else:
        votes = np.zeros((len(f), len(base.names)))
        for k, p in enumerate([cent] + [cent + .5 * (v[f[:, i]] - cent) for i in range(3)]):
            votes[np.arange(len(f)), base.nearest_part(p, normals)] += 1.5 if k == 0 else 1.
        part = votes.argmax(1)
    return clean_parts(v, f, part, area) if clean else part


def part_area_shares(part, area, names):
    share = np.bincount(part, area, len(names)) / max(area.sum(), 1e-20)
    return {n: round(float(s), 5) for n, s in zip(names, share) if s > 0}


def off_body_distance(v, f, base):
    """Per face: how far it reaches outside the fitted base body = the largest signed distance over its
    three corners and its centroid. A thin armour-edge sliver has corners on the hem even when its
    centroid sits near the skin."""
    corners = [base.signed_distance(v[f[:, k]]) for k in range(3)]
    return np.maximum.reduce([base.signed_distance(v[f].mean(1)), *corners])


def off_body_threshold(parts, base):
    """Per face: distance outside the base beyond which bare skin is implausible. The p99.9 of the same
    body part on the bare Tripo mesh of that race (base_clearance.py) plus OFF_BODY_MARGIN; parts
    without a record use the race-wide value. None when the base has no clearance record."""
    if base.clearance is None:
        return None
    default = base.clearance['global_outside']
    table = np.array([base.clearance['by_part_outside'].get(n, default) for n in base.names])
    return np.maximum(table[parts] + OFF_BODY_MARGIN, OFF_BODY_FLOOR)


def off_body_excess(v, f, parts, base, prior):
    """0..1 per face, how clearly it lies outside the base body (ramp over OFF_BODY_RAMP beyond the
    threshold); 0 where the module prior says the body part must stay bare. Returns (excess,
    distance, threshold) or None without a clearance record."""
    threshold = off_body_threshold(parts, base)
    if threshold is None:
        return None
    dist = off_body_distance(v, f, base)
    excess = np.clip((dist - threshold) / OFF_BODY_RAMP, 0, 1) * (prior >= OFF_BODY_MIN_PRIOR)
    return excess, dist, threshold


def hem_risers(v, f, labels, source, base, prior, min_angle=RISER_MIN_ANGLE, rings=RISER_RINGS, classes=3):
    """Flip base-labelled hem slivers to the garment next to them.

    Tripo bakes the body's red onto the thin faces where an armour edge meets the limb: they lie flush
    with the skin (so off_body_excess cannot see them) but face along the limb (the edge's underside or
    riser), not out of it. A base face is flipped when it shares an edge with a wear face, the module prior
    allows wear (OFF_BODY_MIN_PRIOR), and its normal differs from the nearest fitted-base normal by more
    than `min_angle`. It takes the wear role most of its wear neighbours have (`classes` = base + garments). At most `rings` rounds, each
    only next to wear faces, so it cannot creep up a limb. Returns (labels, source, flipped mask).
    """
    labels, source = labels.copy(), source.copy()
    normals = face_normals(v, f)[0]
    agree = (normals * base.nearest_normal(v[f].mean(1))).sum(1)
    candidate = (prior >= OFF_BODY_MIN_PRIOR) & (agree < math.cos(math.radians(min_angle)))
    a, b = face_adjacency(f)
    flipped = np.zeros(len(f), bool)
    for _ in range(rings):
        wear = np.zeros((len(f), classes))
        for x, y in ((a, b), (b, a)):
            ok = labels[y] != 0
            np.add.at(wear, (x[ok], labels[y][ok]), 1)
        move = (labels == 0) & candidate & (wear.sum(1) > 0)
        if not move.any():
            break
        labels[move] = wear[move].argmax(1)
        source[move] = SOURCES.index('riser')
        flipped |= move
    return labels, source, flipped


# ---------------------------------------------------------------- module prior

def _sig(x, width=.05):
    return 1 / (1 + np.exp(-np.clip(x / width, -60, 60)))


def landmark_zones(points, regions, knee_cops=None):
    """Body zones (0..1 per point) from T-pose landmarks; wrong for A-posed or legless bases. `knee_cops` (a band fraction or True):
    the lower leg starts that share of the knee->ankle height below the knee."""
    L = regions['landmarks']
    knee_low = L['knee_z'] if knee_cops in (None, False) else L['knee_z'] - knee_cop_band(knee_cops) * (L['knee_z'] - L['ankle_z'])
    x, z = points[:, 0], points[:, 2]
    arm = _sig(np.abs(x) - L['shoulder_x']) * _sig(z - (L['arm_band_z'][0] - .15))
    right = _sig(-x, .03)   # anatomical right is -X
    return {'forearm': arm * _sig(np.abs(x) - L['elbow_x']),
            'hand': arm * _sig(np.abs(x) - L['wrist_x']),
            'head': _sig(z - L['neck_z']) * (1 - arm),
            'lower_leg': _sig(knee_low - z) * (1 - arm),
            'thigh': _sig(z - knee_low) * _sig(L['crotch_z'] + .1 - z) * (1 - arm),
            'right': right,
            'left_foot': (1 - right) * _sig(L['ankle_z'] + .06 - z)}


def part_zones(member, names):
    """The same zones from soft part membership (BaseParts.membership), valid for any pose.
    forearm = forearm_stretch + hand, lower_leg = leg_stretch + foot; `right` is the share of
    '.r' parts among the sided ones nearby."""
    def total(*prefixes, suffix=''):
        cols = [i for i, n in enumerate(names) if n.startswith(prefixes or '') and n.endswith(suffix)]
        return member[:, cols].sum(1)
    right, left = total(suffix='.r'), total(suffix='.l')
    return {'forearm': total('forearm_stretch.', 'hand.'), 'hand': total('hand.'), 'head': total('head.x'),
            'lower_leg': total('leg_stretch.', 'foot.'), 'thigh': total('thigh_stretch.'),
            'right': np.where(right + left > 1e-9, right / np.maximum(right + left, 1e-9), .5),
            'left_foot': total('foot.l')}


def wear_prior(points, module, regions, zones=None, knee_cops=None):
    """Probability that a surface point belongs to the garment/armour, from body zones.

    0.5 is neutral (evidence decides). Low values only where the module definition (AGENTS.md)
    says the base must be bare; generous elsewhere so visible armour can extend past the nominal
    boundary (e.g. a tall boot). `zones` (part_zones) wins over the landmark fallback `regions`. `knee_cops` only matters for the
    landmark fallback (with parts the knee band is already thigh_stretch, see BaseParts.load).
    """
    if module is None or (zones is None and regions is None):
        return np.full(len(points), .5)
    z = zones if zones is not None else landmark_zones(points, regions, knee_cops)
    if module == 'body_armor':
        bare = np.maximum.reduce([z['forearm'], z['lower_leg'], z['head']])
        return .5 - .45 * bare
    if module == 'right_gauntlet_boot':
        likely = np.maximum(z['forearm'] * z['right'], z['lower_leg'] * z['right'])   # gauntlet / boot zones
        possible = z['thigh'] * z['right']                                             # a boot may run up the leg
        p = .05 + .55 * likely
        return np.maximum(p, .3 * possible)
    if module == 'outfit':
        bare = np.maximum.reduce([z['head'], z['hand'], z['left_foot']])
        return .5 - .47 * bare
    return np.full(len(points), .5)


# ---------------------------------------------------------------- low-poly resolution

def face_adjacency(f):
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e.sort(axis=1)
    key = e[:, 0].astype(np.int64) * (int(f.max()) + 1) + e[:, 1]
    owner = np.tile(np.arange(len(f)), 3)
    order = np.argsort(key, kind='stable')
    key, owner = key[order], owner[order]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    counts = np.diff(np.r_[starts, len(key)])
    two = starts[counts == 2]
    return owner[two], owner[two + 1]


def face_normals(v, f):
    n = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    area = np.linalg.norm(n, axis=1) / 2
    return n / np.maximum(2 * area[:, None], 1e-20), area


def signed_dihedrals(v, f, a, b, normals=None):
    """Signed dihedral fold angle (degrees, + convex / - concave) per manifold face pair (a, b)."""
    if normals is None:
        normals = face_normals(v, f)[0]
    if not len(a):
        return np.zeros(0, float)
    cent = v[f].mean(1)
    fold = np.degrees(np.arccos(np.clip((normals[a] * normals[b]).sum(1), -1.0, 1.0)))
    convex = (normals[a] * (cent[b] - cent[a])).sum(1) < 0
    return np.where(convex, fold, -fold)


def signed_edge_weights(signed_deg, flat_deg=18.0, concave_deg=22.0, convex_deg=65.0, convex_floor=0.45, min_w=0.02):
    """Crease-aware edge weights for MRF / Potts smoothing (Phase 1):
    * Flat edges (|s| <= flat_deg): weight 1.0 (strongly smooth flat panels).
    * Concave creases (s < -flat_deg): drops exponentially to `min_w` (colour boundaries snap cleanly into grooves).
    * Convex folds (s > flat_deg): stays strong down to `convex_floor` so outer-layer lips / cuff rims inherit the
      outer layer's role instead of the inner layer across the concave groove.
    """
    s = np.asarray(signed_deg, float)
    w = np.ones_like(s)
    conc = s < -flat_deg
    if conc.any():
        excess = (-s[conc] - flat_deg) / max(concave_deg, 1e-6)
        w[conc] = np.maximum(min_w, np.exp(-(excess ** 2)))
    conv = s > flat_deg
    if conv.any():
        excess = (s[conv] - flat_deg) / max(convex_deg, 1e-6)
        w[conv] = convex_floor + (1.0 - convex_floor) * np.exp(-(excess ** 2))
    return w


def anchor_part_mask(parts, part_names, anchor_parts=('head.x', 'hand.l', 'foot.l')):
    """Per-face bool mask: True where achromatic white-anchor classification is geometrically plausible."""
    if parts is None or part_names is None:
        return None
    allowed_ids = {i for i, n in enumerate(part_names) if str(n) in anchor_parts or str(n).startswith(('head.', 'neck.'))}
    return np.isin(np.asarray(parts), list(allowed_ids))


def resolve_faces(v, f, sample_owner, sample_role, sample_weight, prior, symmetric, off_body=None,
                  garments=2, default_garment=None, crease_mode='unsigned', lip_weight=0.0,
                  bleed_pairs=None, bleed_penalty=0.6):
    """Combine weighted texture votes, module prior, mirror face and crease-aware neighbours.

    Classes: 0 base, 1..`garments` the palette's garment colours; `sample_role` == garments + 1 means no
    usable colour. `off_body` (0..1 per face, off_body_excess) takes score away from the base role: a face
    clearly outside the base body cannot be bare skin, whatever baked texture says.

    Phase 1 extensions (defaults keep exact legacy behaviour):
    * `crease_mode='signed'`: uses signed-dihedral edge weights (`signed_edge_weights`) so boundaries snap to
      concave grooves while staying smooth over flat panels and convex rims.
    * `lip_weight > 0`: adds a directional lip potential — a face meeting role Y across a convex fold (>= 20 deg)
      and its own role across a concave groove (<= -15 deg) receives a boost toward Y.
    * `bleed_pairs`: list of `(mid, a, b)` class triples from `Palette.bleed_pairs()` whose RGB midpoint falls on
      `mid`. A face labelled `mid` bordering BOTH `a` and `b` with <= 1 `mid` neighbour loses `bleed_penalty` on `mid`.

    The module prior says only "garment" for a face with no evidence, not which one; the garment classes
    then tie and `default_garment` decides (a tiny score bonus, so it only matters for exact ties - faces
    with texture, symmetric or neighbour evidence follow that). None = the garment with the most seen
    area on this mesh (votes weighted by sample quality and concept-view visibility); the legacy
    tricolor_v1 palette passes 1 (primary), which is also what argmax's first-index tie-break gave
    before there were more than two. Returns labels (0..garments), source index into SOURCES, and
    per-face evidence arrays (including `default_garment`).
    """
    n_faces = len(f)
    classes = garments + 1
    votes = np.zeros((n_faces, classes))
    ok = sample_role < classes
    np.add.at(votes, (sample_owner[ok], sample_role[ok]), sample_weight[ok])
    n_samples = np.bincount(sample_owner, minlength=n_faces)
    total = votes.sum(1)
    conf = np.clip(total / np.maximum(.5 * n_samples, 1e-9), 0, 1)
    share = votes / np.maximum(total[:, None], 1e-12)
    data = conf[:, None] * share
    prior_score = PRIOR_WEIGHT * np.stack([.5 - prior] + [prior - .5] * garments, axis=1)
    normals, face_area = face_normals(v, f)
    if default_garment is None:
        seen = (conf[:, None] * share * face_area[:, None]).sum(0)[1:]
        default_garment = 1 + int(seen.argmax()) if seen.max() > 0 else 1
    if default_garment != 1:     # argmax already prefers the first garment on a tie
        prior_score[:, default_garment] += TIE_BONUS

    a, b = face_adjacency(f)
    s_deg = signed_dihedrals(v, f, a, b, normals) if (crease_mode == 'signed' or lip_weight > 0) else None
    if crease_mode == 'signed':
        w = signed_edge_weights(s_deg)
    else:
        w = np.maximum(np.clip((normals[a] * normals[b]).sum(1), 0, 1), .02) ** 8
    # Precompute geometric lip-strip indicators (purely geometric, so iterations never oscillate when part of a strip flips):
    # a face is on a lip strip when it lies within 2 flat hops (|s| < 25 deg) of a concave groove (s <= -15 deg) AND
    # within 1 flat hop of a convex edge (s >= 20 deg).
    lip_flat_a = lip_flat_b = lip_conv_a = lip_conv_b = lip_has_conc = None
    if lip_weight > 0 and s_deg is not None and len(a):
        flat_geo = np.abs(s_deg) < 25.0
        lip_flat_a, lip_flat_b = a[flat_geo], b[flat_geo]
        lip_has_conc = np.zeros(n_faces, bool)
        conc_geo = s_deg <= -15.0
        lip_has_conc[a[conc_geo]] = True
        lip_has_conc[b[conc_geo]] = True
        for _hop in range(2):
            if not len(lip_flat_a) or not lip_has_conc.any():
                break
            grow = lip_has_conc.copy()
            grow[lip_flat_a[lip_has_conc[lip_flat_b]]] = True
            grow[lip_flat_b[lip_has_conc[lip_flat_a]]] = True
            lip_has_conc = grow
        conv_geo = s_deg >= 20.0
        lip_conv_a, lip_conv_b = a[conv_geo], b[conv_geo]
    mirror, mirror_ok = None, np.zeros(n_faces, bool)
    if symmetric:
        from mathutils import Vector
        from mathutils.bvhtree import BVHTree
        tree = BVHTree.FromPolygons(v.tolist(), f.tolist(), all_triangles=True)
        cent = v[f].mean(1) * np.array([-1, 1, 1])
        hits = [tree.find_nearest(Vector(p)) for p in cent]
        mirror = np.array([h[2] for h in hits], int)
        dist = np.array([h[3] for h in hits])
        hit_n = np.array([tuple(h[1]) for h in hits])
        mirror_ok = (dist < .02) & ((hit_n * normals * np.array([-1, 1, 1])).sum(1) > .7)
    def solve(ban):
        labels = (data + prior_score + ban).argmax(1)
        for _ in range(10):
            score = data + prior_score + ban
            nb = np.zeros((n_faces, classes))
            np.add.at(nb, (a, labels[b]), w)
            np.add.at(nb, (b, labels[a]), w)
            score += NEIGHBOUR_WEIGHT * nb
            if lip_weight > 0 and lip_has_conc is not None and lip_has_conc.any() and len(lip_conv_a):
                lip_nb = np.zeros((n_faces, classes))
                for src_f, dst_f in ((lip_conv_a, lip_conv_b), (lip_conv_b, lip_conv_a)):
                    ok_l = lip_has_conc[src_f] & (~lip_has_conc[dst_f]) & (labels[dst_f] != 0)
                    if ok_l.any():
                        np.add.at(lip_nb, (src_f[ok_l], labels[dst_f[ok_l]]), 1.0)
                if len(lip_flat_a):
                    lip_prop = lip_nb.copy()
                    m_a = lip_has_conc[lip_flat_a] & (lip_nb[lip_flat_a].sum(1) == 0) & (lip_nb[lip_flat_b].sum(1) > 0)
                    m_b = lip_has_conc[lip_flat_b] & (lip_nb[lip_flat_b].sum(1) == 0) & (lip_nb[lip_flat_a].sum(1) > 0)
                    if m_a.any():
                        lip_prop[lip_flat_a[m_a]] += lip_nb[lip_flat_b[m_a]]
                    if m_b.any():
                        lip_prop[lip_flat_b[m_b]] += lip_nb[lip_flat_a[m_b]]
                    lip_nb = lip_prop
                score += lip_weight * np.minimum(lip_nb, 1.0)
            if bleed_pairs and len(a):
                # RGB bleed veto: a thin sliver of role `mid` sitting right between roles `r1` and `r2`
                adj_cnt = np.zeros((n_faces, classes), np.int32)
                np.add.at(adj_cnt, (a, labels[b]), 1)
                np.add.at(adj_cnt, (b, labels[a]), 1)
                for mid, r1, r2 in bleed_pairs:
                    if mid < classes and r1 < classes and r2 < classes:
                        suspect = (labels == mid) & (adj_cnt[:, r1] > 0) & (adj_cnt[:, r2] > 0) & (adj_cnt[:, mid] <= 1)
                        if suspect.any():
                            score[suspect, mid] -= bleed_penalty
            if symmetric:
                idx = np.flatnonzero(mirror_ok)
                score[idx, labels[mirror[idx]]] += MIRROR_WEIGHT * (1 - conf[idx]) * conf[mirror[idx]]
            new = score.argmax(1)
            if np.array_equal(new, labels):
                break
            labels = new
        return labels
    ban = np.zeros((n_faces, classes))
    labels = free = solve(ban)
    if off_body is not None and off_body.any():
        ban[:, 0] = -OFF_BODY_PENALTY * off_body
        labels = solve(ban)
    texture_choice = share.argmax(1)
    source = np.full(n_faces, 3)                                   # neighbours
    strong_prior = np.abs(prior - .5) > .3
    is_prior = strong_prior & (conf < .5) & ((labels == 0) == (prior < .5))  # prior speaks base vs wear only
    source[is_prior] = 2
    if symmetric:
        is_mirror = mirror_ok & (conf < .5) & (labels == labels[np.where(mirror_ok, mirror, 0)]) & \
                    (conf[np.where(mirror_ok, mirror, 0)] >= .5)
        source[is_mirror] = 1
    source[(conf >= .5) & (labels == texture_choice)] = 0
    source[(free == 0) & (labels != 0)] = SOURCES.index('off_body')
    return labels, source, {'confidence': conf, 'vote_share': share, 'wear_prior': prior,
                            'default_garment': default_garment}


# ---------------------------------------------------------------- mirroring one-sided wear to the bare anchor side
#
# Concepts keep the anatomical-LEFT hand and foot bare as alignment anchors, so a wearable made from them has the
# gauntlet / shoe on the right only. The wearable (never the labelled LOD) gets mirrored copies of the right-side wear
# faces whose mirror position on the left is bare base. The base is left/right symmetric about a plane x = const
# (anatomical right is -X); the plane comes from the base's '.l' / '.r' parts and is mapped into mesh space by the
# ICP fit (scale + translation, so the normal stays X).

MIRROR_GROUPS = {'foot': ('foot.', 'leg_stretch.'), 'hand': ('hand.', 'forearm_stretch.')}   # part name prefixes
MIRROR_NEAR = .05          # a mirrored face counts as "already worn" when a wear face lies within this (height 2)
MIRROR_MIN_FACES = 3       # connected patches smaller than this are dropped (no stray faces)
MIRROR_GROW_RINGS = 2      # the patch grows over at most this many rings of neighbouring right-side wear faces (a boot cuff past the lower-leg part)
MIRROR_MIN_MATCH = .8      # base symmetry: share of reflected right samples landing on the matching left part
MIRROR_MAX_P95 = .04       # ... and 95th-percentile distance of the reflected samples to the base surface


def symmetry_plane(base, samples=6000, seed=5):
    """Sagittal plane x = `x` of a BaseParts (its own frame) from the mean of its '.r' and '.l' surface samples
    (anatomical right is -X), and how well the base mirrors across it: reflected '.r' samples vs the base surface
    (`p50`/`p95` distance, normalized units, height 2) and the share that land on the matching '.l' part."""
    pts, part, _ = base.samples
    side = {n: ('r' if n.endswith('.r') else 'l' if n.endswith('.l') else None) for n in base.names}
    sides = np.array([side[n] or '' for n in base.names])[part]
    xr, xl = pts[sides == 'r', 0], pts[sides == 'l', 0]
    if not len(xr) or not len(xl):
        return {'x': None, 'ok': False, 'reason': 'no .l/.r parts'}
    x = float((xr.mean() + xl.mean()) / 2)
    rng = np.random.default_rng(seed)
    idx = np.flatnonzero(sides == 'r')
    idx = rng.choice(idx, min(samples, len(idx)), replace=False)
    from mathutils import Vector
    dist, match = [], 0
    name_id = {n: i for i, n in enumerate(base.names)}
    for i in idx:
        p = pts[i].copy()
        p[0] = 2 * x - p[0]
        hit = base.tree.find_nearest(Vector(p))
        dist.append(hit[3])
        want = name_id.get(base.names[part[i]][:-1] + 'l')
        match += int(base.part[hit[2]] == want)
    dist = np.array(dist)
    out = {'x': x, 'right_mean_x': float(xr.mean()), 'left_mean_x': float(xl.mean()),
           'p50': float(np.median(dist)), 'p95': float(np.quantile(dist, .95)),
           'p50_pct_height': float(np.median(dist) / 2 * 100), 'p95_pct_height': float(np.quantile(dist, .95) / 2 * 100),
           'counterpart_part_share': match / len(idx)}
    out['ok'] = bool(xr.mean() < xl.mean() and out['counterpart_part_share'] >= MIRROR_MIN_MATCH
                     and out['p95'] <= MIRROR_MAX_P95)
    if not out['ok']:
        out['reason'] = 'base not left/right symmetric enough' if xr.mean() < xl.mean() else 'right is not -X'
    return out


def mirror_wear(v, f, labels, parts, names, prior, plane_x, groups, near=MIRROR_NEAR, min_faces=MIRROR_MIN_FACES):
    """Right-side wear faces to copy onto the left. Returns a dict (`faces` = selected face ids, `left_part` = body
    part id of each copy, `stats`).

    Eligible: a wear face (label >= 1) whose body part is a right part of one of `groups` (MIRROR_GROUPS keys:
    'foot' = foot + lower leg, 'hand' = hand + forearm), right of the plane, and where the module prior allows wear
    (>= OFF_BODY_MIN_PRIOR). Its centroid is mirrored across x = plane_x and looked up on the labelled mesh: when a
    wear face lies within `near` there (a robe hem on both shins) the left already has that garment and the face is
    NOT copied. What remains is cleaned to connected patches of at least `min_faces` faces (no stray faces), then grown
    over MIRROR_GROW_RINGS rings into neighbouring right-side wear faces of any right part (a boot cuff, a gauntlet
    edge past the forearm part) that are not already worn on the left."""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    name_id = {n: i for i, n in enumerate(names)}
    prefixes = tuple(p for g in groups for p in MIRROR_GROUPS[g])
    right = np.array([n.endswith('.r') and n.startswith(prefixes) for n in names])
    normals, area = face_normals(v, f)
    cent = v[f].mean(1)
    right_any = np.array([n.endswith('.r') for n in names])
    allowed = (labels >= 1) & (prior >= OFF_BODY_MIN_PRIOR) & (cent[:, 0] < plane_x)
    eligible = allowed & right[parts]
    tree = BVHTree.FromPolygons(v.tolist(), f.tolist(), all_triangles=True)
    already = np.zeros(len(f), bool)
    for i in np.flatnonzero(allowed & right_any[parts]):
        p = cent[i].copy()
        p[0] = 2 * plane_x - p[0]
        hit = tree.find_nearest(Vector(p))
        already[i] = hit[2] is not None and labels[hit[2]] >= 1 and hit[3] < near
    ok = eligible & ~already
    a, b = face_adjacency(f)
    pruned = np.zeros(len(f), bool)
    if ok.any():
        both = ok[a] & ok[b]
        comp = _components(len(f), a[both], b[both])
        size = np.bincount(comp[ok], minlength=len(f))
        small = ok & (size[comp] < min_faces)
        pruned, ok = small, ok & ~small
    grown = np.zeros(len(f), bool)
    can_grow = allowed & right_any[parts] & ~already
    for _ in range(MIRROR_GROW_RINGS if ok.any() else 0):
        near_patch = np.zeros(len(f), bool)
        near_patch[a[ok[b]]] = True
        near_patch[b[ok[a]]] = True
        add = near_patch & can_grow & ~ok
        if not add.any():
            break
        ok, grown = ok | add, grown | add
    faces = np.flatnonzero(ok)
    left_id = np.array([name_id.get(n[:-1] + 'l', -1) if n.endswith('.r') else -1 for n in names])
    total = area.sum()
    stats = {'groups': list(groups), 'eligible_faces': int(eligible.sum()),
             'skipped_counterpart_wear': int((already & eligible).sum()), 'grown_faces': int(grown.sum()), 'pruned_small_patches': int(pruned.sum()),
             'copied_faces': int(len(faces)), 'copied_area_share_of_mesh': float(area[faces].sum() / total),
             'copied_area_share_of_wear': float(area[faces].sum() / max(area[labels >= 1].sum(), 1e-20)),
             'copied_by_role': {int(r): int((labels[faces] == r).sum()) for r in np.unique(labels[faces])},
             'copied_by_part': {names[p]: int(c) for p, c in zip(*np.unique(parts[faces], return_counts=True))}}
    return {'faces': faces, 'left_part': left_id[parts[faces]], 'stats': stats, 'plane_x': plane_x}


def mirrored_geometry(v, f, faces, plane_x):
    """Vertices (m, 3) and triangles (k, 3, indices into them) of the mirrored copies of `faces`: reflected across
    x = plane_x with the winding reversed so the normals still face outward."""
    used, local = np.unique(f[faces], return_inverse=True)
    verts = v[used].copy()
    verts[:, 0] = 2 * plane_x - verts[:, 0]
    return verts, local.reshape(-1, 3)[:, [0, 2, 1]]
