"""Pure-Python/NumPy Godot exporter for Experiment A swappable layers (outfit_studio_v3).

Strictly READ-ONLY on `models/`, `tools/preview/cache/layers/`, and `20261120-v1/`.
Writes all output under `--out` (default: the sibling `export/outfit_studio/layers-20261227-v1` folder).

Subcommands:
  export-bases         Splice canonical unweighted generic skirt bones into base.glb + anims.glb,
                       skin & export all bare swap slots, copy/link heads, validate skeleton hashes.
  export-experiment-a  Resolve every Experiment A set via Preview v2's exact decision/build chain
                       (normal -> hand_align -> aligned_mirror -> stitch -> decimate -> __bedit ->
                       hand_fit/foot_fit -> shoes own/donor -> hands -> amount/auto_amount), bake
                       all active morph sliders, collapse materials to 5 roles + skin (+ COLOR_0),
                       transfer swap-ring-pinned skin weights & bulk_* morphs, export Godot GLBs.
  write-catalog        Build top-level catalog.json from exported bases, anims, heads, and items.
  all                  Run export-bases, export-experiment-a, and write-catalog in order.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import numpy as np

REPO = Path(__file__).resolve().parents[2]
DEFAULT_V1_ROOT = REPO.parents[1] / "export" / "outfit_studio" / "20261120-v1"
DEFAULT_OUT_ROOT = REPO.parents[1] / "export" / "outfit_studio" / "layers-20261227-v1"
CHAR_EXPORT_DIR = REPO.parents[1] / "scripts"

for _p in (
    REPO / "tools" / "preview" / "v2",
    REPO / "tools" / "outfit_studio" / "core",
    CHAR_EXPORT_DIR,
):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import morph_transfer  # noqa: E402


def _native_audit_module():
    try:
        from character_export import native_audit
    except ModuleNotFoundError as error:
        if error.name not in {"character_export", "character_export.native_audit"}:
            raise
        raise RuntimeError(
            "Godot export requires the linked character_export add-on at scripts/character_export"
        ) from error
    return native_audit


FORMAT_VERSION = 3
FORMAT_NAME = "outfit_studio_v3"

# Canonical 5 garment roles + skin (matches Preview v2 & four-ways palette).
ROLE_ORDER = ("primary", "secondary", "tertiary", "accent", "joint", "skin")
ROLE_INDEX = {"primary": 0, "secondary": 1, "tertiary": 2, "accent": 3, "joint": 4}
ROLE_COLORS_LINEAR = {
    "primary": [0.16, 0.24, 0.42, 1.0],
    "secondary": [0.58, 0.52, 0.40, 1.0],
    "tertiary": [0.34, 0.26, 0.20, 1.0],
    "accent": [0.62, 0.20, 0.16, 1.0],
    "joint": [0.22, 0.20, 0.19, 1.0],
    "skin": [0.73, 0.45, 0.30, 1.0],
}

# Generic unweighted skirt bones (kilt_skinning.py conventions, glTF Y-up).
SKIRT_LEGGED_CODES = ("FL", "FR", "SL", "SR", "BL", "BR", "FL2", "FR2")
SKIRT_LEGGED_AZIMUTHS = {
    "FL": 50.0, "FR": -50.0,
    "SL": 90.0, "SR": -90.0,
    "BL": 150.0, "BR": -150.0,
    "FL2": 18.0, "FR2": -18.0,
}
SKIRT_LEGLESS_CODES = ("FL", "FR", "SL", "SR", "BL", "BR")
SKIRT_LEGLESS_AZIMUTHS = {
    "FL": 30.0, "FR": -30.0,
    "SL": 90.0, "SR": -90.0,
    "BL": 150.0, "BR": -150.0,
}
SKIRT_JOINT_RADIUS = 0.015
SKIRT_SPRING_STIFFNESS = (2.4, 1.0)
SKIRT_SPRING_DRAG = (0.8, 0.5)
SKIRT_LEGLESS_STIFFNESS = 6.0
SKIRT_LEGLESS_DRAG = 0.9

# Smooth skinning / hips blend parameters (mirrors outfit_studio/data/rigid_bones.json).
SMOOTH_PASSES = 2
SMOOTH_FACTOR = 0.5
MAX_INFLUENCES = 4
HIPS_ROOT_WEIGHT = 0.6
HIPS_THIGH_WEIGHT = 0.4

# Swap-ring pinning thresholds (metres).
SKIN_PIN_DIST = 0.005       # skin:* vertices within 5 mm of base surface get exact unsmoothed base weights
BOUNDARY_PIN_DIST = 0.012   # open cut-ring boundary vertices within 12 mm of base surface get exact base weights
CROTCH_SKIRT_MIN_DIST = 0.018  # only apply hips_blend to cloth > 18 mm off individual leg cylinders (skips tight pants)

# Morph slider gain (mirrors web/amount_groups.js & catalog.MORPH_GAIN).
MORPH_GROUPS = {
    "glove_size": "glove_size",
    "hand_shape": "hand_shape",
    "boot_tops": "boot_top",
    "boot_top_fit": "boot_top_fit",
    "knee_size": "knee_cop",
    "shoe_fit": "shoe_fit",
    "shoe_height": "shoe_height",
    "toe_point": "toe_point",
    "sole_level": "sole_level",
    "shoe_pitch": "shoe_pitch",
}
MORPH_GAIN = {
    "glove_size": 1.0,
    "hand_shape": 1.0,
    "boot_tops": 2.0,
    "boot_top_fit": 2.0,
    "knee_size": 1.0,
    "shoe_fit": 1.0,
    "shoe_height": 1.0,
    "toe_point": 1.0,
    "sole_level": 1.0,
    "shoe_pitch": 1.0,
}
SHOE_MORPH_GROUPS = ("shoe_fit", "shoe_height", "toe_point", "sole_level", "shoe_pitch")

BARE_SLOT_ORDER = (
    "head", "torso",
    "lower_arm.l", "lower_arm.r", "hand.l", "hand.r",
    "lower_leg.l", "lower_leg.r", "foot.l", "foot.r", "shin.l", "shin.r",
)


# ---------------------------------------------------------------------------
# Low-level GLB reading / writing utilities
# ---------------------------------------------------------------------------

def read_glb(path: Path) -> tuple[dict, bytes]:
    data = Path(path).read_bytes()
    if len(data) < 20:
        raise ValueError(f"Truncated GLB: {path}")
    magic, version, total_len = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2:
        raise ValueError(f"Invalid GLB header: {path}")
    json_len, json_type = struct.unpack_from("<II", data, 12)
    if json_type != 0x4E4F534A:
        raise ValueError(f"Missing JSON chunk: {path}")
    doc = json.loads(data[20:20 + json_len].decode("utf-8"))
    off = 20 + json_len
    binary = b""
    if off + 8 <= len(data):
        bin_len, bin_type = struct.unpack_from("<II", data, off)
        if bin_type != 0x004E4942:
            raise ValueError(f"Invalid BIN chunk: {path}")
        binary = data[off + 8:off + 8 + bin_len]
    return doc, binary


def write_glb(path: Path, doc: dict, binary: bytes | bytearray) -> str:
    """Write GLB atomically and return its sha256 hex digest."""
    bin_bytes = bytes(binary)
    bin_pad = (-len(bin_bytes)) % 4
    if bin_pad:
        bin_bytes += b"\x00" * bin_pad
    doc = dict(doc)
    doc["buffers"] = [{"byteLength": len(bin_bytes)}]
    json_bytes = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    json_pad = (-len(json_bytes)) % 4
    if json_pad:
        json_bytes += b" " * json_pad
    total = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)
    if total >= 2**32:
        raise ValueError(f"GLB exceeds 4 GiB limit: {path}")
    header = struct.pack("<4sII", b"glTF", 2, total)
    jhdr = struct.pack("<II", len(json_bytes), 0x4E4F534A)
    bhdr = struct.pack("<II", len(bin_bytes), 0x004E4942)
    payload = header + jhdr + json_bytes + bhdr + bin_bytes
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_bytes(payload)
    os.replace(tmp, path)
    return hashlib.sha256(payload).hexdigest()


def write_json_atomic(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_accessor(doc: dict, binary: bytes, idx: int) -> np.ndarray:
    a = doc["accessors"][idx]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[a["type"]]
    dtype = np.dtype({5120: "<i1", 5121: "<u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[a["componentType"]])
    count = int(a["count"])
    if "bufferView" not in a:
        arr = np.zeros((count, width), dtype=dtype)
    else:
        v = doc["bufferViews"][a["bufferView"]]
        offset = int(v.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
        stride = int(v.get("byteStride", dtype.itemsize * width))
        arr = np.ndarray((count, width), dtype=dtype, buffer=binary, offset=offset, strides=(stride, dtype.itemsize)).copy()
    if "sparse" in a:
        sp = a["sparse"]
        sc = int(sp["count"])
        iv = doc["bufferViews"][sp["indices"]["bufferView"]]
        ioff = int(iv.get("byteOffset", 0)) + int(sp["indices"].get("byteOffset", 0))
        idt = np.dtype({5121: "<u1", 5123: "<u2", 5125: "<u4"}[sp["indices"]["componentType"]])
        indices = np.frombuffer(binary, dtype=idt, count=sc, offset=ioff)
        vv = doc["bufferViews"][sp["values"]["bufferView"]]
        voff = int(vv.get("byteOffset", 0)) + int(sp["values"].get("byteOffset", 0))
        values = np.frombuffer(binary, dtype=dtype, count=sc * width, offset=voff).reshape(sc, width)
        arr[indices] = values
    return arr


def _mat4_from_trs(t, r, s) -> np.ndarray:
    x, y, z, w = r
    rot = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)
    m = np.eye(4, dtype=np.float64)
    m[:3, :3] = rot * np.asarray(s, dtype=np.float64)[None, :]
    m[:3, 3] = np.asarray(t, dtype=np.float64)
    return m


def decompose_mat4(m: np.ndarray) -> tuple[list[float], list[float], list[float]]:
    m = np.asarray(m, dtype=np.float64)
    scale = np.linalg.norm(m[:3, :3], axis=0)
    if np.min(scale) < 1e-10:
        raise ValueError("Singular matrix in decompose_mat4")
    rot = m[:3, :3] / scale[None, :]
    if np.linalg.det(rot) < 0:
        scale[0] *= -1.0
        rot = m[:3, :3] / scale[None, :]
    r = rot
    K = np.array([
        [r[0, 0] - r[1, 1] - r[2, 2], r[1, 0] + r[0, 1], r[2, 0] + r[0, 2], r[2, 1] - r[1, 2]],
        [r[1, 0] + r[0, 1], r[1, 1] - r[0, 0] - r[2, 2], r[2, 1] + r[1, 2], r[0, 2] - r[2, 0]],
        [r[2, 0] + r[0, 2], r[2, 1] + r[1, 2], r[2, 2] - r[0, 0] - r[1, 1], r[1, 0] - r[0, 1]],
        [r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1], np.trace(r)],
    ], dtype=np.float64) / 3.0
    _, vecs = np.linalg.eigh(K)
    q = vecs[:, -1]
    if q[3] < 0:
        q = -q
    q = q / max(float(np.linalg.norm(q)), 1e-12)
    t = [0.0 if abs(v) < 1e-9 else float(v) for v in m[:3, 3]]
    ql = [0.0 if abs(v) < 1e-9 else float(v) for v in q]
    sl = [1.0 if abs(v - 1.0) < 1e-6 else float(v) for v in scale]
    return t, ql, sl


def node_world_matrices(doc: dict) -> list[np.ndarray]:
    nodes = doc.get("nodes", [])
    n = len(nodes)
    local = []
    for node in nodes:
        if "matrix" in node:
            local.append(np.asarray(node["matrix"], dtype=np.float64).reshape(4, 4).T)
        else:
            t = node.get("translation", [0.0, 0.0, 0.0])
            r = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
            s = node.get("scale", [1.0, 1.0, 1.0])
            local.append(_mat4_from_trs(t, r, s))
    parents = {}
    for i, node in enumerate(nodes):
        for c in node.get("children", []):
            parents[c] = i
    world = [None] * n

    def _get(i: int) -> np.ndarray:
        if world[i] is None:
            world[i] = (_get(parents[i]) @ local[i]) if i in parents else local[i]
        return world[i]

    for i in range(n):
        _get(i)
    return world


# ---------------------------------------------------------------------------
# Generic canonical skirt bones + GLB skeleton splicer
# ---------------------------------------------------------------------------

def build_generic_skirt_bones(doc: dict, binary: bytes, legless: bool) -> tuple[list[dict], dict]:
    """Compute canonical unweighted generic skirt bones in glTF Y-up space.

    Returns (bone_defs, skirt_rig_metadata) where each entry in bone_defs has:
      name, parent, rest (4x4 world), local (4x4 relative to parent rest), length, code, segment.
    """
    skin = doc["skins"][0]
    joints = skin["joints"]
    names = [doc["nodes"][j]["name"] for j in joints]
    ibm = read_accessor(doc, binary, skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1).astype(np.float64)
    rests = np.linalg.inv(ibm)
    by_name = {n: rests[i] for i, n in enumerate(names)}

    if "Hips" not in by_name or "Spine" not in by_name:
        raise ValueError("Skeleton missing Hips or Spine bone")
    M_hips = by_name["Hips"]
    hip_y = float(M_hips[1, 3])
    hip_z = float(M_hips[2, 3])
    spine_y = float(by_name["Spine"][1, 3])
    waist_y = hip_y + 0.60 * max(spine_y - hip_y, 0.08)

    # Measure hip/waist torso width & depth from base meshes (non-head).
    body_pts = []
    for node in doc.get("nodes", []):
        if "mesh" not in node or node.get("name") == "head":
            continue
        mesh = doc["meshes"][node["mesh"]]
        for prim in mesh.get("primitives", []):
            if "POSITION" in prim["attributes"]:
                body_pts.append(read_accessor(doc, binary, prim["attributes"]["POSITION"]).astype(np.float64))
    all_v = np.vstack(body_pts) if body_pts else np.zeros((1, 3), dtype=np.float64)
    band = all_v[np.abs(all_v[:, 1] - waist_y) <= 0.08]
    if len(band) < 6:
        band = all_v[(all_v[:, 1] >= hip_y - 0.05) & (all_v[:, 1] <= spine_y + 0.05)]
    if len(band) < 6:
        band = all_v
    rx = float(np.max(np.abs(band[:, 0]))) + 0.03
    rz = float(np.max(np.abs(band[:, 2] - hip_z))) + 0.03

    has_legs = (not legless) and all(k in by_name for k in ("LeftUpperLeg", "RightUpperLeg", "LeftLowerLeg", "RightLowerLeg", "LeftFoot", "RightFoot"))
    if has_legs:
        thigh_x = 0.5 * (abs(float(by_name["LeftUpperLeg"][0, 3])) + abs(float(by_name["RightUpperLeg"][0, 3])))
        rx = max(rx, thigh_x * 1.35, 0.14)
        rz = max(rz, 0.12)
        knee_y = 0.5 * (float(by_name["LeftLowerLeg"][1, 3]) + float(by_name["RightLowerLeg"][1, 3]))
        ankle_y = 0.5 * (float(by_name["LeftFoot"][1, 3]) + float(by_name["RightFoot"][1, 3]))
        mid_thigh_y = 0.5 * (hip_y + knee_y)
        hem_y = ankle_y + 0.04 * max(waist_y - ankle_y, 0.10)
        if waist_y > mid_thigh_y > knee_y > hem_y and min(waist_y - mid_thigh_y, mid_thigh_y - knee_y, knee_y - hem_y) >= 0.05:
            levels = [waist_y, mid_thigh_y, knee_y, hem_y]
        else:
            span = max(waist_y - hem_y, 0.18)
            levels = [waist_y - span * i / 3.0 for i in range(4)]
        codes = SKIRT_LEGGED_CODES
        azimuths = SKIRT_LEGGED_AZIMUTHS
        segments = 3
    else:
        rx = max(rx, 0.14)
        rz = max(rz, 0.14)
        hem_y = max(0.05, waist_y - max(0.18, 0.45 * waist_y))
        levels = [waist_y, hem_y]
        codes = SKIRT_LEGLESS_CODES
        azimuths = SKIRT_LEGLESS_AZIMUTHS
        segments = 1

    # skirt_master: level under Hips, local +Y pointing straight down (-Y world), local +Z forward (+Z world).
    M_master = np.eye(4, dtype=np.float64)
    M_master[:3, 0] = [-1.0, 0.0, 0.0]
    M_master[:3, 1] = [0.0, -1.0, 0.0]
    M_master[:3, 2] = [0.0, 0.0, 1.0]
    M_master[:3, 3] = [0.0, waist_y, hip_z]
    M_master_local = np.linalg.inv(M_hips) @ M_master

    bone_defs: list[dict] = [{
        "name": "skirt_master",
        "parent": "Hips",
        "rest": M_master,
        "local": M_master_local,
        "length": 0.10,
        "code": None,
        "segment": 0,
    }]

    chains_meta = []
    for code in codes:
        deg = float(azimuths[code])
        a = math.radians(deg)
        sa, ca = math.sin(a), math.cos(a)
        px = rx * sa
        pz = hip_z + rz * ca
        # Outward radial direction (on ellipse normal)
        out_x, out_z = sa * rz, ca * rx
        out_n = math.hypot(out_x, out_z) or 1.0
        col_z = np.array([out_x / out_n, 0.0, out_z / out_n], dtype=np.float64)
        col_y = np.array([0.0, -1.0, 0.0], dtype=np.float64)
        col_x = np.cross(col_y, col_z)
        col_x = col_x / max(float(np.linalg.norm(col_x)), 1e-12)

        prev_name = "skirt_master"
        prev_rest = M_master
        joint_rows = []
        for j in range(segments):
            bname = f"skirt_{code}_{j + 1:02d}"
            seg_len = float(levels[j] - levels[j + 1])
            M_seg = np.eye(4, dtype=np.float64)
            M_seg[:3, 0] = col_x
            M_seg[:3, 1] = col_y
            M_seg[:3, 2] = col_z
            M_seg[:3, 3] = [px, levels[j], pz]
            M_local = np.linalg.inv(prev_rest) @ M_seg
            bone_defs.append({
                "name": bname,
                "parent": prev_name,
                "rest": M_seg,
                "local": M_local,
                "length": seg_len,
                "code": code,
                "segment": j + 1,
            })
            if has_legs:
                t = j / (segments - 1) if segments > 1 else 0.5
                stiff = SKIRT_SPRING_STIFFNESS[0] + (SKIRT_SPRING_STIFFNESS[1] - SKIRT_SPRING_STIFFNESS[0]) * t
                drag = SKIRT_SPRING_DRAG[0] + (SKIRT_SPRING_DRAG[1] - SKIRT_SPRING_DRAG[0]) * t
            else:
                stiff, drag = SKIRT_LEGLESS_STIFFNESS, SKIRT_LEGLESS_DRAG
            joint_rows.append({
                "bone": bname,
                "length": round(seg_len, 5),
                "radius": SKIRT_JOINT_RADIUS,
                "stiffness": round(stiff, 3),
                "drag": round(drag, 3),
            })
            prev_name = bname
            prev_rest = M_seg

        chains_meta.append({
            "code": code,
            "azimuth_deg": deg,
            "segments": segments,
            "root_bone": joint_rows[0]["bone"],
            "end_bone": joint_rows[-1]["bone"],
            "center_bone": "Hips",
            "end_bone_direction": "Y",
            "extend_end_bone": True,
            "joints": joint_rows,
        })

    skirt_meta = {
        "version": 1,
        "status": "generic_unweighted",
        "master": "skirt_master",
        "bone_count": len(bone_defs),
        "bones": [b["name"] for b in bone_defs],
        "legless": not has_legs,
        "waist_y": round(waist_y, 5),
        "hem_y": round(levels[-1], 5),
        "levels_y": [round(float(v), 5) for v in levels],
        "radii_xz": [round(rx, 5), round(rz, 5)],
        "chains": chains_meta,
    }
    return bone_defs, skirt_meta


def splice_skirt_bones_into_glb(doc: dict, binary: bytes, bone_defs: list[dict]) -> tuple[dict, bytearray]:
    """Append `bone_defs` to `doc` & `binary` WITHOUT shifting any existing node or bufferView index.

    This preserves 100% of animation channel node targets and mesh accessors verbatim.
    """
    doc = json.loads(json.dumps(doc))  # deep copy
    buf = bytearray(binary)
    nodes = doc["nodes"]
    skin = doc["skins"][0]
    joints = list(skin["joints"])
    joint_names = {nodes[j]["name"]: j for j in joints}

    # Skip if already spliced identically.
    if bone_defs and bone_defs[0]["name"] in joint_names:
        return doc, buf

    # Read existing IBMs (raw float32 column-major 16-floats per joint).
    old_ibm_acc = read_accessor(doc, binary, skin["inverseBindMatrices"]).astype("<f4")
    if old_ibm_acc.shape != (len(joints), 16):
        raise ValueError(f"Unexpected IBM shape: {old_ibm_acc.shape} vs {len(joints)} joints")

    # Compute local transform of skirt_master relative to THIS doc's Hips rest (from IBM)
    # so even if anims.glb nodes hold a frame-0 pose, rest IBMs match base.glb identically!
    hips_joint_idx = [nodes[j]["name"] for j in joints].index("Hips")
    hips_ibm = old_ibm_acc[hips_joint_idx].reshape(4, 4).T.astype(np.float64)
    M_hips_rest = np.linalg.inv(hips_ibm)

    new_ibms = []
    name_to_node = dict(joint_names)
    for bdef in bone_defs:
        parent_name = bdef["parent"]
        if parent_name not in name_to_node:
            raise ValueError(f"Missing parent bone {parent_name!r} while splicing {bdef['name']!r}")
        parent_idx = name_to_node[parent_name]
        if parent_name == "Hips":
            local_m = np.linalg.inv(M_hips_rest) @ bdef["rest"]
        else:
            local_m = bdef["local"]
        t, q, s = decompose_mat4(local_m)
        node_idx = len(nodes)
        nodes.append({
            "name": bdef["name"],
            "translation": t,
            "rotation": q,
            "scale": s,
        })
        parent_node = nodes[parent_idx]
        parent_node.setdefault("children", []).append(node_idx)
        name_to_node[bdef["name"]] = node_idx
        joints.append(node_idx)
        ibm = np.linalg.inv(bdef["rest"]).T.reshape(16).astype("<f4")
        new_ibms.append(ibm)

    all_ibms = np.vstack([old_ibm_acc, np.asarray(new_ibms, dtype="<f4")])
    while len(buf) % 4:
        buf.append(0)
    offset = len(buf)
    raw = all_ibms.tobytes()
    buf.extend(raw)
    bv_idx = len(doc["bufferViews"])
    doc["bufferViews"].append({
        "buffer": 0,
        "byteOffset": offset,
        "byteLength": len(raw),
    })
    acc_idx = len(doc["accessors"])
    doc["accessors"].append({
        "bufferView": bv_idx,
        "componentType": 5126,
        "count": len(all_ibms),
        "type": "MAT4",
    })
    skin["joints"] = joints
    skin["inverseBindMatrices"] = acc_idx
    return doc, buf


# ---------------------------------------------------------------------------
# Base reference extraction (skeleton template + body/head geometry + weights + morphs)
# ---------------------------------------------------------------------------

class RaceBaseRef:
    """Everything needed to skin & morph-transfer swap slots and items for one race."""

    def __init__(self, race: str, base_glb: Path, legless: bool):
        self.race = race
        self.legless = legless
        doc, binary = read_glb(base_glb)
        self.doc = doc
        self.binary = binary

        skin = doc["skins"][0]
        self.joints = list(skin["joints"])
        self.joint_names = [doc["nodes"][j]["name"] for j in self.joints]
        self.joint_name_to_idx = {n: i for i, n in enumerate(self.joint_names)}
        self.ibm_raw = read_accessor(doc, binary, skin["inverseBindMatrices"]).astype("<f4")
        self.rests = np.linalg.inv(self.ibm_raw.reshape(-1, 4, 4).transpose(0, 2, 1).astype(np.float64))

        # Skeleton template nodes (only the skeleton root + joint hierarchy, NO base meshes).
        self.skel_template = self._build_skeleton_template(doc)

        # Landmarks for crotch / skirt hips_blend.
        self.hips_idx = self.joint_name_to_idx.get("Hips")
        self.lu_leg_idx = self.joint_name_to_idx.get("LeftUpperLeg")
        self.ru_leg_idx = self.joint_name_to_idx.get("RightUpperLeg")
        self.ll_leg_idx = self.joint_name_to_idx.get("LeftLowerLeg")
        self.rl_leg_idx = self.joint_name_to_idx.get("RightLowerLeg")
        if (not legless) and all(x is not None for x in (self.hips_idx, self.lu_leg_idx, self.ru_leg_idx, self.ll_leg_idx, self.rl_leg_idx)):
            hip_y = float(self.rests[self.hips_idx][1, 3])
            knee_y = 0.5 * (float(self.rests[self.ll_leg_idx][1, 3]) + float(self.rests[self.rl_leg_idx][1, 3]))
            lx = float(self.rests[self.lu_leg_idx][0, 3])
            rx = float(self.rests[self.ru_leg_idx][0, 3])
            self.mid_x = 0.5 * (lx + rx)
            self.thigh_gap = max(0.5 * abs(lx - rx), 0.05)
            self.crotch_y = hip_y - 0.14 * max(hip_y - knee_y, 0.10)
        else:
            self.mid_x = 0.0
            self.thigh_gap = 0.0
            self.crotch_y = None

        # Extract combined body surface (all sec_* meshes) AND full surface (head + sec_*)
        # with dense weight matrices & morph target deltas.
        self.body_V, self.body_F, self.body_W, self.body_bulk = self._extract_surfaces(doc, binary, include_head=False)
        self.full_V, self.full_F, self.full_W, self.full_morphs = self._extract_surfaces(doc, binary, include_head=True)

        # Skeleton sha256 verified by native_audit.
        audit_info = _native_audit_module().audit(base_glb, require_twist_weights=False)
        self.skeleton_sha256 = audit_info["skeleton_sha256"]

    def _build_skeleton_template(self, doc: dict) -> dict:
        """Keep only the skeleton root and bone nodes (drop base meshes), preserving exact joint order."""
        skin = doc["skins"][0]
        old_joints = list(skin["joints"])
        joint_set = set(old_joints)
        # Find root node(s) holding the skeleton hierarchy
        scene_roots = list(doc["scenes"][doc.get("scene", 0)]["nodes"])
        parents = {}
        for i, node in enumerate(doc["nodes"]):
            for c in node.get("children", []):
                parents[c] = i
        keep = set(joint_set)
        for j in old_joints:
            cur = j
            while cur in parents:
                cur = parents[cur]
                keep.add(cur)
        for r in scene_roots:
            keep.add(r)

        # Remap kept nodes cleanly, preserving relative order.
        old_to_new = {}
        new_nodes = []
        for old_i in sorted(keep):
            old_to_new[old_i] = len(new_nodes)
            n = doc["nodes"][old_i]
            clean = {}
            for k in ("name", "translation", "rotation", "scale", "matrix"):
                if k in n:
                    clean[k] = n[k]
            new_nodes.append(clean)
        for old_i, new_i in old_to_new.items():
            ch = [old_to_new[c] for c in doc["nodes"][old_i].get("children", []) if c in old_to_new]
            if ch:
                new_nodes[new_i]["children"] = ch
        new_roots = [old_to_new[r] for r in scene_roots if r in old_to_new]
        # Mesh nodes attach under the skeleton root node (e.g. 'Skeleton', parent of 'Root').
        root_joint_new = old_to_new[old_joints[self.joint_name_to_idx["Root"]]]
        mesh_parent = new_roots[0]
        for old_i, new_i in old_to_new.items():
            if root_joint_new in new_nodes[new_i].get("children", []):
                mesh_parent = new_i
                break
        return {
            "nodes": new_nodes,
            "scene_roots": new_roots,
            "mesh_parent": mesh_parent,
            "joints": [old_to_new[j] for j in old_joints],
            "asset_extras": doc.get("asset", {}).get("extras", {}),
        }

    def _extract_surfaces(
        self, doc: dict, binary: bytes, include_head: bool
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, np.ndarray]]:
        n_joints = len(self.joints)
        verts_list = []
        faces_list = []
        weights_list = []
        morph_names_set: set[str] = set()
        raw_meshes = []

        for node in doc.get("nodes", []):
            if "mesh" not in node:
                continue
            nname = node.get("name", "")
            is_head = (nname == "head")
            if is_head and not include_head:
                continue
            mesh = doc["meshes"][node["mesh"]]
            tnames = list(mesh.get("extras", {}).get("targetNames") or [])
            for tn in tnames:
                if tn.startswith("bulk_") or (include_head and tn.startswith("head_")):
                    morph_names_set.add(tn)
            raw_meshes.append((mesh, tnames))

        morph_names = sorted(morph_names_set)
        morph_chunks: dict[str, list[np.ndarray]] = {m: [] for m in morph_names}
        v_offset = 0

        for mesh, tnames in raw_meshes:
            tmap = {n: i for i, n in enumerate(tnames)}
            for prim in mesh.get("primitives", []):
                attrs = prim["attributes"]
                if "POSITION" not in attrs or "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
                    continue
                pos = read_accessor(doc, binary, attrs["POSITION"]).astype(np.float64)
                ji = read_accessor(doc, binary, attrs["JOINTS_0"]).astype(np.int64)
                wt = read_accessor(doc, binary, attrs["WEIGHTS_0"]).astype(np.float64)
                nv = len(pos)
                if "indices" in prim:
                    idx = read_accessor(doc, binary, prim["indices"]).ravel().astype(np.int64)
                    F = idx.reshape(-1, 3) + v_offset
                else:
                    F = np.arange(nv, dtype=np.int64).reshape(-1, 3) + v_offset

                W = np.zeros((nv, n_joints), dtype=np.float64)
                rows = np.arange(nv)[:, None]
                np.add.at(W, (rows, ji), wt)
                s = W.sum(axis=1, keepdims=True)
                W = np.where(s > 1e-9, W / np.maximum(s, 1e-9), W)

                verts_list.append(pos)
                faces_list.append(F)
                weights_list.append(W)

                targets = prim.get("targets") or []
                for mname in morph_names:
                    ti = tmap.get(mname)
                    if ti is not None and ti < len(targets) and "POSITION" in targets[ti]:
                        delta = read_accessor(doc, binary, targets[ti]["POSITION"]).astype(np.float64)
                    else:
                        delta = np.zeros((nv, 3), dtype=np.float64)
                    morph_chunks[mname].append(delta)
                v_offset += nv

        if not verts_list:
            return (
                np.zeros((0, 3), dtype=np.float64),
                np.zeros((0, 3), dtype=np.int64),
                np.zeros((0, n_joints), dtype=np.float64),
                {},
            )
        V = np.vstack(verts_list)
        F = np.vstack(faces_list)
        W = np.vstack(weights_list)
        morphs = {m: np.vstack(chunks) for m, chunks in morph_chunks.items()}
        return V, F, W, morphs


# ---------------------------------------------------------------------------
# Layer GLB loading + morph baking + normal recomputation
# ---------------------------------------------------------------------------

def collapse_role(mat_name: str | None) -> tuple[str, str]:
    """Map `<role>:<provenance>` (e.g. 'primary:gen', 'skin:game', 'AF_Hat') -> (role, provenance)."""
    raw = str(mat_name or "primary").strip()
    if ":" in raw:
        role, prov = raw.split(":", 1)
    else:
        role, prov = raw, ""
    role = role.lower().strip()
    if role not in ROLE_ORDER:
        if role.startswith("skin") or role == "af_skin":
            role = "skin"
        elif role == "af_hat":
            role = "primary"
        else:
            role = "primary"
    return role, prov.lower().strip()


def load_layer_triangles(
    glb_path: Path,
    morph_weights: dict[str, float] | None = None,
) -> list[dict]:
    """Load a layer GLB, apply world transform + morph weights, return flat-shaded triangle chunks.

    Each chunk dict has:
      role: str ('primary'..'joint' | 'skin')
      prov: str ('game' | 'cap' | 'gen' | 'seamband' | ...)
      pos:  np.ndarray (3*nf, 3) float64  (baked positions, flat triangles)
      norm: np.ndarray (3*nf, 3) float64  (recomputed crisp flat face normals)
    """
    doc, binary = read_glb(glb_path)
    worlds = node_world_matrices(doc)
    mats = doc.get("materials") or []
    mw = morph_weights or {}
    chunks = []

    for node_idx, node in enumerate(doc.get("nodes", [])):
        if "mesh" not in node:
            continue
        M = worlds[node_idx]
        mesh = doc["meshes"][node["mesh"]]
        tnames = list(mesh.get("extras", {}).get("targetNames") or [])
        for prim in mesh.get("primitives", []):
            attrs = prim["attributes"]
            if "POSITION" not in attrs:
                continue
            pos = read_accessor(doc, binary, attrs["POSITION"]).astype(np.float64)
            targets = prim.get("targets") or []
            if targets and mw:
                for ti, tname in enumerate(tnames):
                    if ti >= len(targets):
                        break
                    w = mw.get(tname)
                    if w is None and tname == "fill_shoulders":
                        w = mw.get("fill", 0.0)
                    if w and abs(w) > 1e-9 and "POSITION" in targets[ti]:
                        delta = read_accessor(doc, binary, targets[ti]["POSITION"]).astype(np.float64)
                        pos = pos + float(w) * delta

            # Transform to world space (identity for standard layers, safe for any node transform).
            if not np.allclose(M, np.eye(4), atol=1e-7):
                pos = (pos @ M[:3, :3].T) + M[:3, 3]

            # Expand to unindexed flat triangles so face normals are razor sharp.
            if "indices" in prim:
                idx = read_accessor(doc, binary, prim["indices"]).ravel().astype(np.int64)
                if len(idx) < 3:
                    continue
                tri_pos = pos[idx[: (len(idx) // 3) * 3]]
            else:
                if len(pos) < 3:
                    continue
                tri_pos = pos[: (len(pos) // 3) * 3]

            # Recompute flat face normals from baked triangle positions.
            tris = tri_pos.reshape(-1, 3, 3)
            e1 = tris[:, 1] - tris[:, 0]
            e2 = tris[:, 2] - tris[:, 0]
            fn = np.cross(e1, e2)
            lens = np.linalg.norm(fn, axis=1, keepdims=True)
            valid = (lens[:, 0] > 1e-12)
            if not np.all(valid):
                tris = tris[valid]
                fn = fn[valid]
                lens = lens[valid]
            if len(tris) == 0:
                continue
            fn = fn / lens
            tri_pos = tris.reshape(-1, 3)
            tri_norm = np.repeat(fn, 3, axis=0)

            mat_idx = prim.get("material")
            mat_name = mats[mat_idx].get("name") if (mat_idx is not None and mat_idx < len(mats)) else "primary"
            role, prov = collapse_role(mat_name)
            chunks.append({
                "role": role,
                "prov": prov,
                "pos": tri_pos,
                "norm": tri_norm,
            })
    return chunks


# ---------------------------------------------------------------------------
# Spatial welding, watertight skinning, and morph transfer
# ---------------------------------------------------------------------------

def weld_positions(pos: np.ndarray, quant: float = 1e-5) -> tuple[np.ndarray, np.ndarray]:
    """Quantize `pos` (n, 3) to unique spatial vertices `U` (u, 3) and inverse map `inv` (n,)."""
    keys = np.round(pos / quant).astype(np.int64)
    _, first_idx, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    return pos[first_idx], inv


def open_boundary_vertex_mask(u_count: int, welded_tris: np.ndarray) -> np.ndarray:
    """Boolean mask (u_count,) of vertices touching any open boundary edge (edge shared by only 1 triangle)."""
    if len(welded_tris) == 0:
        return np.zeros(u_count, dtype=bool)
    e01 = welded_tris[:, [0, 1]]
    e12 = welded_tris[:, [1, 2]]
    e20 = welded_tris[:, [2, 0]]
    edges = np.sort(np.vstack([e01, e12, e20]), axis=1)
    # Drop degenerate edges
    edges = edges[edges[:, 0] != edges[:, 1]]
    if len(edges) == 0:
        return np.zeros(u_count, dtype=bool)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    boundary_edges = uniq[counts == 1]
    mask = np.zeros(u_count, dtype=bool)
    if len(boundary_edges):
        mask[boundary_edges.ravel()] = True
    return mask


def limit_weights(W: np.ndarray, k: int = MAX_INFLUENCES) -> np.ndarray:
    W = np.maximum(W, 0.0)
    if W.shape[1] > k:
        # Partition top-k per row without full sort
        drop = np.argsort(-W, axis=1)[:, k:]
        W = W.copy()
        np.put_along_axis(W, drop, 0.0, axis=1)
    s = W.sum(axis=1, keepdims=True)
    return np.where(s > 1e-9, W / np.maximum(s, 1e-9), W)


def smooth_weights_pinned(
    W: np.ndarray, welded_tris: np.ndarray, pinned: np.ndarray, passes: int = SMOOTH_PASSES, factor: float = SMOOTH_FACTOR
) -> np.ndarray:
    if len(welded_tris) == 0 or passes <= 0:
        return W
    e = np.sort(np.vstack([welded_tris[:, [0, 1]], welded_tris[:, [1, 2]], welded_tris[:, [2, 0]]]), axis=1)
    e = e[e[:, 0] != e[:, 1]]
    if len(e) == 0:
        return W
    edges = np.unique(e, axis=0)
    a, b = edges[:, 0], edges[:, 1]
    deg = np.bincount(np.r_[a, b], minlength=len(W)).astype(np.float64)
    W_orig = W.copy()
    W_cur = W.copy()
    free = ~pinned
    for _ in range(passes):
        acc = np.zeros_like(W_cur)
        np.add.at(acc, a, W_cur[b])
        np.add.at(acc, b, W_cur[a])
        mean = acc / np.maximum(deg, 1.0)[:, None]
        W_next = np.where((deg[:, None] > 0) & free[:, None], (1.0 - factor) * W_cur + factor * mean, W_cur)
        W_next[pinned] = W_orig[pinned]
        W_cur = W_next
    return W_cur


def pack_top4_skin(W: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Convert dense weight matrix (n, n_joints) -> (JOINTS_0 uint16 (n,4), WEIGHTS_0 float32 (n,4))."""
    order = np.argsort(-W, axis=1)[:, :4]
    vals = np.take_along_axis(W, order, axis=1).astype(np.float64)
    vals = np.maximum(vals, 0.0)
    s = vals.sum(axis=1, keepdims=True)
    # Fallback for any degenerate zero-weight vertex: assign 1.0 to joint 0 (Root)
    bad = (s[:, 0] <= 1e-9)
    if np.any(bad):
        order[bad] = 0
        vals[bad] = [1.0, 0.0, 0.0, 0.0]
        s[bad] = 1.0
    vals = vals / s
    # Zero out tiny weights (<1e-6) and re-normalize in float32
    vals[vals < 1e-6] = 0.0
    s2 = vals.sum(axis=1, keepdims=True)
    vals = (vals / np.maximum(s2, 1e-12)).astype("<f4")
    # Ensure exact float32 unit sum on slot 0
    drift = 1.0 - vals.sum(axis=1)
    vals[:, 0] = np.maximum(vals[:, 0] + drift, 0.0)
    # Set unused slots' joint index to 0 cleanly
    joints = np.where(vals > 0.0, order, 0).astype("<u2")
    return joints, vals


def skin_and_morph_chunks(
    chunks: list[dict],
    base_ref: RaceBaseRef,
    *,
    exact_base: bool = False,
    include_head_morphs: bool = False,
    apply_hips_blend: bool = False,
) -> tuple[list[dict], list[str]]:
    """Collapse chunks by role, compute watertight weights + morphs, return (primitives, morph_names)."""
    if not chunks:
        return [], []

    # Concatenate all triangles across chunks to perform ONE spatial weld + closest_points pass.
    all_pos = np.vstack([c["pos"] for c in chunks])
    all_norm = np.vstack([c["norm"] for c in chunks])
    roles = []
    is_skin_pinned_vert = np.zeros(len(all_pos), dtype=bool)
    off = 0
    for c in chunks:
        nv = len(c["pos"])
        roles.append((c["role"], off, off + nv))
        if c["role"] == "skin" and c["prov"] in ("game", "cap", "seamband", ""):
            is_skin_pinned_vert[off:off + nv] = True
        off += nv

    U_pos, inv = weld_positions(all_pos)
    u_count = len(U_pos)
    welded_tris = inv.reshape(-1, 3)

    # Probe against base.glb surface (full surface with head when include_head_morphs, else body surface).
    ref_V = base_ref.full_V if include_head_morphs else base_ref.body_V
    ref_F = base_ref.full_F if include_head_morphs else base_ref.body_F
    ref_W = base_ref.full_W if include_head_morphs else base_ref.body_W
    ref_M = base_ref.full_morphs if include_head_morphs else base_ref.body_bulk

    tri, bary, dist = morph_transfer.closest_points(U_pos, ref_V, ref_F)
    W_bary = np.einsum("nj,njg->ng", bary, ref_W[ref_F[tri]])
    W_raw = limit_weights(W_bary, MAX_INFLUENCES)

    if exact_base:
        W_u = W_raw
    else:
        # Pin vertices that sit on exposed game skin / end-caps OR open swap-ring boundaries near the body.
        u_skin = np.zeros(u_count, dtype=bool)
        np.logical_or.at(u_skin, inv, is_skin_pinned_vert)
        u_bound = open_boundary_vertex_mask(u_count, welded_tris)
        pinned = (u_skin & (dist <= SKIN_PIN_DIST)) | (u_bound & (dist <= BOUNDARY_PIN_DIST))

        W_u = smooth_weights_pinned(W_raw, welded_tris, pinned, SMOOTH_PASSES, SMOOTH_FACTOR)
        W_u = limit_weights(W_u, MAX_INFLUENCES)
        W_u[pinned] = W_raw[pinned]

        # Skirt / coat crotch hips_blend: only on non-pinned garment cloth hanging between the thighs
        # well clear of individual tight pant legs.
        if apply_hips_blend and (not base_ref.legless) and base_ref.crotch_y is not None:
            between = (
                (~pinned)
                & (~u_skin)
                & (U_pos[:, 1] < base_ref.crotch_y)
                & (np.abs(U_pos[:, 0] - base_ref.mid_x) < 0.72 * base_ref.thigh_gap)
                & (dist > CROTCH_SKIRT_MIN_DIST)
            )
            if np.any(between):
                W_u = W_u.copy()
                W_u[between] = 0.0
                left_t = np.clip(0.5 + (U_pos[between, 0] - base_ref.mid_x) / (2.0 * base_ref.thigh_gap), 0.0, 1.0)
                W_u[between, base_ref.hips_idx] = HIPS_ROOT_WEIGHT
                W_u[between, base_ref.lu_leg_idx] = HIPS_THIGH_WEIGHT * left_t
                W_u[between, base_ref.ru_leg_idx] = HIPS_THIGH_WEIGHT * (1.0 - left_t)

    joints_u, weights_u = pack_top4_skin(W_u)
    all_joints = joints_u[inv]
    all_weights = weights_u[inv]

    # Transfer morph deltas (bulk_* and optionally head_*).
    transferred_u = morph_transfer.transfer_deltas(tri, bary, ref_F, ref_M)
    morph_names = sorted(transferred_u.keys())
    all_morphs = {m: transferred_u[m][inv].astype("<f4") for m in morph_names}

    # Group triangles cleanly into one primitive per present role in ROLE_ORDER.
    by_role: dict[str, list[tuple[int, int]]] = {}
    for role, s, e in roles:
        by_role.setdefault(role, []).append((s, e))

    primitives = []
    for role in ROLE_ORDER:
        spans = by_role.get(role)
        if not spans:
            continue
        p_pos = np.vstack([all_pos[s:e] for s, e in spans]).astype("<f4")
        p_norm = np.vstack([all_norm[s:e] for s, e in spans]).astype("<f4")
        p_joints = np.vstack([all_joints[s:e] for s, e in spans]).astype("<u2")
        p_weights = np.vstack([all_weights[s:e] for s, e in spans]).astype("<f4")
        nv = len(p_pos)
        if role in ROLE_INDEX:
            col = np.tile([ROLE_INDEX[role] / 8.0, 0.0, 0.0, 1.0], (nv, 1)).astype("<f4")
        else:
            col = np.ones((nv, 4), dtype="<f4")
        p_targets = [np.vstack([all_morphs[m][s:e] for s, e in spans]).astype("<f4") for m in morph_names]
        primitives.append({
            "role": role,
            "POSITION": p_pos,
            "NORMAL": p_norm,
            "COLOR_0": col,
            "JOINTS_0": p_joints,
            "WEIGHTS_0": p_weights,
            "targets": p_targets,
        })
    return primitives, morph_names


# ---------------------------------------------------------------------------
# Skinned GLB assembly (matching base.glb skeleton identically!)
# ---------------------------------------------------------------------------

def build_skinned_glb(
    out_path: Path,
    base_ref: RaceBaseRef,
    meshes_spec: list[dict],
) -> dict:
    """Write a skinned GLB sharing `base_ref`'s exact skeleton + IBMs.

    `meshes_spec`: list of {"name": str, "primitives": list[dict], "morph_names": list[str], "extras": dict}.
    Returns stats dict {sha256, vertices, faces, roles, morphs}.
    """
    tmpl = base_ref.skel_template
    nodes = json.loads(json.dumps(tmpl["nodes"]))
    buf = bytearray()
    buffer_views = []
    accessors = []
    materials = []
    mat_index: dict[str, int] = {}

    def add_accessor(arr: np.ndarray, kind: str, comp: int, bounds: bool = False) -> int:
        a = np.ascontiguousarray(arr)
        if comp == 5126 and not np.isfinite(a).all():
            raise ValueError(f"Non-finite float32 data in {out_path.name}")
        while len(buf) % 4:
            buf.append(0)
        off = len(buf)
        raw = a.tobytes()
        buf.extend(raw)
        bv = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(raw)})
        acc: dict[str, Any] = {
            "bufferView": bv,
            "componentType": comp,
            "count": int(a.shape[0]),
            "type": kind,
        }
        if bounds:
            flat = a.reshape(int(a.shape[0]), -1)
            acc["min"] = [float(x) for x in flat.min(axis=0)]
            acc["max"] = [float(x) for x in flat.max(axis=0)]
        idx = len(accessors)
        accessors.append(acc)
        return idx

    def get_material(role: str) -> int:
        if role not in mat_index:
            mat_index[role] = len(materials)
            materials.append({
                "name": role,
                "doubleSided": True,
                "pbrMetallicRoughness": {
                    "baseColorFactor": ROLE_COLORS_LINEAR.get(role, [0.5, 0.5, 0.5, 1.0]),
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.95,
                },
            })
        return mat_index[role]

    ibm_acc = add_accessor(base_ref.ibm_raw, "MAT4", 5126, bounds=False)
    skins = [{"joints": list(tmpl["joints"]), "inverseBindMatrices": ibm_acc}]

    gltf_meshes = []
    total_verts = 0
    total_faces = 0
    roles_seen = []
    morphs_seen = []

    for spec in meshes_spec:
        prims_in = spec["primitives"]
        if not prims_in:
            continue
        mnames = list(spec.get("morph_names") or [])
        gltf_prims = []
        for p in prims_in:
            attrs = {
                "POSITION": add_accessor(p["POSITION"], "VEC3", 5126, bounds=True),
                "NORMAL": add_accessor(p["NORMAL"], "VEC3", 5126, bounds=False),
                "COLOR_0": add_accessor(p["COLOR_0"], "VEC4", 5126, bounds=False),
                "JOINTS_0": add_accessor(p["JOINTS_0"], "VEC4", 5123, bounds=False),
                "WEIGHTS_0": add_accessor(p["WEIGHTS_0"], "VEC4", 5126, bounds=False),
            }
            prim_obj: dict[str, Any] = {
                "attributes": attrs,
                "mode": 4,
                "material": get_material(p["role"]),
            }
            if p.get("targets"):
                prim_obj["targets"] = [
                    {"POSITION": add_accessor(t, "VEC3", 5126, bounds=True)}
                    for t in p["targets"]
                ]
            gltf_prims.append(prim_obj)
            total_verts += len(p["POSITION"])
            total_faces += len(p["POSITION"]) // 3
            if p["role"] not in roles_seen:
                roles_seen.append(p["role"])
        for m in mnames:
            if m not in morphs_seen:
                morphs_seen.append(m)

        mesh_entry: dict[str, Any] = {"name": spec["name"], "primitives": gltf_prims}
        extras = dict(spec.get("extras") or {})
        if mnames:
            mesh_entry["weights"] = [0.0] * len(mnames)
            extras["targetNames"] = mnames
        if extras:
            mesh_entry["extras"] = extras
        mesh_idx = len(gltf_meshes)
        gltf_meshes.append(mesh_entry)

        node_idx = len(nodes)
        nodes.append({"name": spec["name"], "mesh": mesh_idx, "skin": 0})
        nodes[tmpl["mesh_parent"]].setdefault("children", []).append(node_idx)

    # Strip attachment_revision from asset extras on item/bare GLBs so native_audit doesn't
    # demand TEXCOORD_1 polygon IDs on bare/item meshes named 'head'.
    asset_extras = json.loads(json.dumps(tmpl["asset_extras"]))
    if isinstance(asset_extras.get("character_export"), dict):
        asset_extras["character_export"]["outfit_studio_format"] = FORMAT_NAME
        # Keep legless flag, remove base-only attachment_revision check for slot meshes
        asset_extras["character_export"].pop("attachment_revision", None)

    doc = {
        "asset": {
            "version": "2.0",
            "generator": f"OutfitStudio export_godot ({FORMAT_NAME})",
            "extras": asset_extras,
        },
        "scene": 0,
        "scenes": [{"nodes": list(tmpl["scene_roots"])}],
        "nodes": nodes,
        "meshes": gltf_meshes,
        "materials": materials,
        "skins": skins,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [],
    }
    sha = write_glb(out_path, doc, buf)
    return {
        "sha256": sha,
        "vertices": total_verts,
        "faces": total_faces,
        "roles": roles_seen,
        "morphs": morphs_seen,
    }


# ---------------------------------------------------------------------------
# Subcommand 1: export-bases (base.glb + skirt bones + anims.glb + bare slots + heads)
# ---------------------------------------------------------------------------

def _extract_base_head_chunks(bdoc: dict, bbin: bytes) -> list[dict]:
    """Extract the `head` node triangles from `base.glb` (e.g., gnome_female hat + nose)."""
    mats = bdoc.get("materials") or []
    chunks = []
    for node in bdoc.get("nodes", []):
        if node.get("name") != "head" or "mesh" not in node:
            continue
        mesh = bdoc["meshes"][node["mesh"]]
        for prim in mesh.get("primitives", []):
            attrs = prim["attributes"]
            if "POSITION" not in attrs:
                continue
            pos = read_accessor(bdoc, bbin, attrs["POSITION"]).astype(np.float64)
            if "indices" in prim:
                idx = read_accessor(bdoc, bbin, prim["indices"]).ravel().astype(np.int64)
                tri_pos = pos[idx[: (len(idx) // 3) * 3]]
            else:
                tri_pos = pos[: (len(pos) // 3) * 3]
            tris = tri_pos.reshape(-1, 3, 3)
            fn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
            lens = np.linalg.norm(fn, axis=1, keepdims=True)
            valid = lens[:, 0] > 1e-12
            tris, fn, lens = tris[valid], fn[valid], lens[valid]
            if len(tris) == 0:
                continue
            fn = fn / lens
            mat_idx = prim.get("material")
            mat_name = mats[mat_idx].get("name") if (mat_idx is not None and mat_idx < len(mats)) else "skin"
            role, prov = collapse_role(mat_name)
            chunks.append({
                "role": role,
                "prov": prov,
                "pos": tris.reshape(-1, 3),
                "norm": np.repeat(fn, 3, axis=0),
            })
    return chunks


def export_one_base(race: str, v1_root: Path, out_root: Path, repo_root: Path, *, copy_anims: bool = True) -> dict:
    t0 = time.monotonic()
    src_base_dir = v1_root / "bases" / race
    src_base_glb = src_base_dir / "base.glb"
    src_base_json = src_base_dir / "base.json"
    if not src_base_glb.is_file() or not src_base_json.is_file():
        raise FileNotFoundError(f"Missing source base for {race}: {src_base_dir}")

    base_meta = json.loads(src_base_json.read_text(encoding="utf-8"))
    legless = bool(base_meta.get("legless", False))

    # 1. Compute canonical generic unweighted skirt bones and splice into base.glb.
    bdoc, bbin = read_glb(src_base_glb)
    bone_defs, skirt_meta = build_generic_skirt_bones(bdoc, bbin, legless=legless)
    spliced_doc, spliced_bin = splice_skirt_bones_into_glb(bdoc, bbin, bone_defs)

    dst_base_dir = out_root / "bases" / race
    dst_base_glb = dst_base_dir / "base.glb"
    base_glb_sha = write_glb(dst_base_glb, spliced_doc, spliced_bin)

    base_audit = _native_audit_module().audit(dst_base_glb, require_twist_weights=False)
    new_skel_sha = base_audit["skeleton_sha256"]

    # 2. Splice the exact same skirt bones into anims/<race>/<race>.anims.glb (zero re-retargeting!).
    anims_info = None
    src_anims_dir = v1_root / "anims" / race
    src_anims_glb = src_anims_dir / f"{race}.anims.glb"
    if not src_anims_glb.is_file() and race == "gnome_female":
        pilot_dir = v1_root.parent / "review-20261227-gnome"
        if (pilot_dir / f"{race}.anims.glb").is_file():
            src_anims_dir = pilot_dir
            src_anims_glb = pilot_dir / f"{race}.anims.glb"
    if copy_anims and src_anims_glb.is_file():
        dst_anims_dir = out_root / "anims" / race
        dst_anims_glb = dst_anims_dir / f"{race}.anims.glb"
        adoc, abin = read_glb(src_anims_glb)
        s_adoc, s_abin = splice_skirt_bones_into_glb(adoc, abin, bone_defs)
        anims_glb_sha = write_glb(dst_anims_glb, s_adoc, s_abin)

        anims_audit = _native_audit_module().audit(dst_anims_glb, require_twist_weights=False)
        if anims_audit["skeleton_sha256"] != new_skel_sha:
            raise RuntimeError(
                f"Skeleton hash mismatch for {race}: base={new_skel_sha} anims={anims_audit['skeleton_sha256']}"
            )

        # Copy cast manifest + update clips.json with the new skeleton_sha256.
        src_cast = src_anims_dir / f"{race}.anims.cast.json"
        if src_cast.is_file():
            dst_anims_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_cast, dst_anims_dir / src_cast.name)
        src_clips = src_anims_dir / "clips.json"
        clip_count = anims_audit["animations"]
        if src_clips.is_file():
            clips_doc = json.loads(src_clips.read_text(encoding="utf-8"))
            clips_doc["skeleton_sha256"] = new_skel_sha
            if isinstance(clips_doc.get("base_check"), dict):
                clips_doc["base_check"]["skeleton_sha256"] = new_skel_sha
            for c in clips_doc.get("clips") or []:
                if isinstance(c, dict):
                    c["skeleton"] = new_skel_sha
            write_json_atomic(dst_anims_dir / "clips.json", clips_doc)
            clip_count = len(clips_doc.get("clips") or [])
        anims_info = {
            "glb": f"anims/{race}/{race}.anims.glb",
            "cast": f"anims/{race}/{race}.anims.cast.json" if src_cast.is_file() else None,
            "clips_json": f"anims/{race}/clips.json" if src_clips.is_file() else None,
            "clip_count": clip_count,
            "skeleton_sha256": new_skel_sha,
            "glb_sha256": anims_glb_sha,
        }

    # 3. Skin & export all bare swap slots from Preview v2's published bare cache.
    base_ref = RaceBaseRef(race, dst_base_glb, legless=legless)
    bare_dir = repo_root / "tools" / "preview" / "cache" / "layers" / race
    bare_ptr_path = bare_dir / "current_bare.json"
    bare_slots_meta: dict[str, dict] = {}
    if bare_ptr_path.is_file():
        bare_ptr = json.loads(bare_ptr_path.read_text(encoding="utf-8-sig"))
        slots_map = bare_ptr.get("slots") or {}
        for slot in BARE_SLOT_ORDER:
            if slot not in slots_map:
                continue
            slot_glb = bare_dir / slots_map[slot]["glb"]
            if not slot_glb.is_file():
                continue
            is_head = (slot == "head")
            if is_head and legless:
                # For legless gnome_female, extract the clean hat + nose `head` mesh directly
                # from base.glb (never the old Preview v2 placeholder spherical head).
                chunks = _extract_base_head_chunks(bdoc, bbin)
            else:
                chunks = load_layer_triangles(slot_glb, morph_weights=None)
            prims, mnames = skin_and_morph_chunks(
                chunks, base_ref, exact_base=True, include_head_morphs=is_head, apply_hips_blend=False
            )
            dst_slot_glb = dst_base_dir / "bare" / f"{slot}.glb"
            stats = build_skinned_glb(
                dst_slot_glb,
                base_ref,
                [{"name": f"bare_{slot.replace('.', '_')}", "primitives": prims, "morph_names": mnames}],
            )
            slot_audit = _native_audit_module().audit(dst_slot_glb, require_twist_weights=False)
            if slot_audit["skeleton_sha256"] != new_skel_sha:
                raise RuntimeError(f"Bare slot {race}/{slot} skeleton hash mismatch!")
            bare_slots_meta[slot] = {
                "glb": f"bare/{slot}.glb",
                "sha256": stats["sha256"],
                "vertices": stats["vertices"],
                "faces": stats["faces"],
                "morphs": stats["morphs"],
            }

    # 4. Write updated base.json.
    out_meta = dict(base_meta)
    out_meta["format"] = FORMAT_NAME
    out_meta["version"] = FORMAT_VERSION
    out_meta["skeleton_sha256"] = new_skel_sha
    out_meta["source_skeleton_sha256"] = base_meta.get("skeleton_sha256")
    out_meta["bones"] = base_audit["bones"]
    out_meta["joints"] = [row["name"] for row in base_audit["bones_rest"]]
    out_meta["glb_sha256"] = base_glb_sha
    out_meta["skirt_rig"] = skirt_meta
    out_meta["bare_slots"] = bare_slots_meta
    if anims_info:
        out_meta["animations"] = anims_info
    write_json_atomic(dst_base_dir / "base.json", out_meta)

    dt = time.monotonic() - t0
    print(
        f"  [base] {race:16s} bones={base_audit['bones']} (+{len(bone_defs)} skirt) "
        f"bare={len(bare_slots_meta)} clips={anims_info['clip_count'] if anims_info else 0} "
        f"sha={new_skel_sha[:12]} ({dt:.1f}s)",
        flush=True,
    )
    return {
        "race": race,
        "legless": legless,
        "bones": base_audit["bones"],
        "skeleton_sha256": new_skel_sha,
        "bare_slots": sorted(bare_slots_meta.keys()),
        "animations": anims_info,
    }


def sync_heads(v1_root: Path, out_root: Path) -> dict:
    src_heads = v1_root / "heads"
    dst_heads = out_root / "heads"
    if not src_heads.is_dir():
        return {}
    copied = 0
    for src in src_heads.rglob("*"):
        if src.is_dir():
            continue
        if src.suffix.lower() not in (".glb", ".json"):
            continue
        rel = src.relative_to(src_heads)
        dst = dst_heads / rel
        if dst.is_file() and dst.stat().st_size == src.stat().st_size and int(dst.stat().st_mtime) == int(src.stat().st_mtime):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied += 1
    races = sorted(p.name for p in dst_heads.iterdir() if p.is_dir() and (p / "catalog.json").is_file())
    print(f"  [heads] synced {copied} updated files; libraries: {len(races)} ({', '.join(races)})", flush=True)
    return {"libraries": races, "bases_json": "heads/bases.json" if (dst_heads / "bases.json").is_file() else None}


def cmd_export_bases(args: argparse.Namespace) -> None:
    v1_root = Path(args.v1_root)
    out_root = Path(args.out)
    races = args.races.split(",") if args.races else sorted(
        p.name for p in (v1_root / "bases").iterdir() if p.is_dir() and (p / "base.glb").is_file()
    )
    print(f"Exporting {len(races)} bases from {v1_root} -> {out_root}", flush=True)
    for race in races:
        export_one_base(race, v1_root, out_root, REPO, copy_anims=not args.skip_anims)
    if not args.skip_heads:
        sync_heads(v1_root, out_root)


# ---------------------------------------------------------------------------
# Subcommand 2: export-experiment-a (exact Preview v2 composition -> Godot GLBs)
# ---------------------------------------------------------------------------

def _url_to_path(repo_root: Path, url: str) -> Path:
    if not isinstance(url, str):
        raise ValueError(f"Expected URL string, got {url!r}")
    clean = url.split("?", 1)[0]
    if clean.startswith("/files/"):
        rel = unquote(clean.removeprefix("/files/"))
        return repo_root / rel
    return Path(clean)


def derive_experiment_a(repo_root: Path, only_sets: list[str] | None = None) -> tuple[dict[str, dict], dict[str, dict]]:
    """Fast-derive all Experiment A sets + any referenced shoe donor sets using catalog.py verbatim."""
    import catalog  # noqa: E402
    import convert_list  # noqa: E402
    import guard  # noqa: E402
    import progress  # noqa: E402
    import serve  # noqa: E402
    import builds as v2_builds  # noqa: E402

    # 1. Fast scan pipeline_v2.json to find Experiment A sets + their shoe donors.
    exp_names: list[str] = []
    donor_names: set[str] = set()
    for p in sorted((repo_root / "models").glob("*/pipeline_v2.json")):
        try:
            dec = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if not isinstance(dec, dict) or dec.get("experiment_tab") != "experiment_a":
            continue
        name = p.parent.name
        if only_sets and name not in only_sets:
            continue
        exp_names.append(name)
        for sh in (dec.get("shoes") or {}).values():
            if isinstance(sh, dict) and str(sh.get("source", "")).startswith("set:"):
                donor_names.add(sh["source"][4:])
    needed = sorted(set(exp_names) | donor_names)
    print(f"Deriving {len(exp_names)} Experiment A sets (+ {len(donor_names - set(exp_names))} external shoe donors)...", flush=True)

    v2_builds.load_valid_cache(repo_root)
    races = serve._base_races(repo_root)
    namespace = convert_list.read_namespace(repo_root)
    jobs, _retired = catalog.scan_jobs(repo_root, races, namespace)
    present = [n for n in needed if n in jobs]
    models = catalog.scan_models(repo_root, races, {n: catalog.model_sets(n, jobs[n]) for n in present})
    fronts = catalog.fronts_index(repo_root, races, namespace)
    intents = guard.list_intents(repo_root)
    facts = progress.Facts(repo_root, races, lambda prefix: catalog.job_set(prefix, races, repo_root, namespace=namespace))
    shared = catalog.Shared(repo_root, whole=True)
    for race in races:
        shared.bare_snapshot(race)

    def _derive_one(name: str):
        return name, catalog._derive_or_damaged(
            repo_root, name, jobs[name], models.get(name), races, fronts.get(name), intents, facts,
            compute_auto_lod=False, shared=shared,
        )

    sets: dict[str, dict] = dict(catalog.DERIVE_POOL.map(_derive_one, present))

    # Cross-set pass for outfits borrowing shoes from donor sets.
    for info in sets.values():
        if info.get("kind") == "outfit" and info.get("locked") and not info.get("derive_error"):
            try:
                catalog.apply_auto(info, sets)
            except Exception:
                pass
    v2_builds.flush_valid_cache(repo_root)

    exp_sets = {n: sets[n] for n in exp_names if n in sets}
    return exp_sets, sets


def _current_amount(catalog_mod, info: dict, race: str, group: str) -> int:
    """Resolve the active slider value for an Experiment A set (saved -> auto -> frozen -> 0)."""
    dec = info["decisions"]
    auto = info.get("auto_amount") or {}
    saved = catalog_mod.saved_amount(dec, race, group)
    if saved is not None:
        return int(saved)
    av = catalog_mod.auto_value(auto, race, group)
    if av is not None:
        return int(av)
    aa = dec.get("aligned_approval")
    if isinstance(aa, dict) and isinstance(aa.get("amount"), dict):
        fv = catalog_mod.frozen_amount({"amount": aa["amount"]}, race, group, info["kind"])
        if isinstance(fv, int):
            return int(fv)
    return 0


def _morph_dict(fill_val: int, shoulders_val: int | None, extra_groups: dict[str, int]) -> dict[str, float]:
    out: dict[str, float] = {"fill": fill_val / 100.0}
    if shoulders_val is not None:
        out["fill_shoulders"] = shoulders_val / 100.0
    for grp, val in extra_groups.items():
        target = MORPH_GROUPS.get(grp)
        if target:
            out[target] = (val / 100.0) * MORPH_GAIN.get(grp, 1.0)
    return out


def _donor_shoe_entry(catalog_mod, all_sets: dict[str, dict], donor_name: str, race: str, slot: str) -> dict | None:
    """Resolve a donor outfit's shoe slot URL + its own morph values (matches catalog.layers_for_race)."""
    dinfo = all_sets.get(donor_name)
    if not dinfo or dinfo.get("kind") != "outfit" or not dinfo.get("locked"):
        return None
    rec = (dinfo.get("builds") or {}).get(f"{race}/outfit")
    if not rec or rec.get("status") not in ("published", "stale"):
        return None
    slots = rec.get("slots") or {}
    if slot not in slots:
        return None
    limbs = rec.get("limbs") or {}
    # Donor shoes use `base_url` (welded, un-decimated pair) just like aligned.js line 765!
    url = (limbs.get("base_slots") or {}).get(slot, slots[slot])
    morphs = {}
    for grp in ("boot_tops", "boot_top_fit") + SHOE_MORPH_GROUPS:
        if slot in catalog_mod._limb_morph(rec, grp):
            morphs[grp] = _current_amount(catalog_mod, dinfo, race, grp)
    return {"url": url, "morphs": morphs, "set": donor_name}


def resolve_outfit_race_layers(
    catalog_mod, repo_root: Path, info: dict, all_sets: dict[str, dict], race: str, bare_slots_avail: set[str]
) -> dict | None:
    """Compose the exact visible layers for an outfit race (parity with aligned.js computeLayers).

    Returns {
      "layers": [{"key", "path", "morphs", "source_set", "slot"}],
      "required_bare_slots": [slot_name, ...],
      "shoes": choice_dict | None,
      "hands": choice_dict | None,
      "build_id": str,
    } or None if build missing.
    """
    rec = (info.get("builds") or {}).get(f"{race}/outfit")
    if not rec or rec.get("status") not in ("published", "stale"):
        return None
    slots = rec.get("slots") or {}
    metrics = rec.get("metrics") or {}
    groups = set(catalog_mod.amount_groups(info, race))
    has_shoulders = "shoulders" in groups
    amt_outfit = _current_amount(catalog_mod, info, race, "outfit")
    amt_shoulders = _current_amount(catalog_mod, info, race, "shoulders") if has_shoulders else None
    amt_shoes = _current_amount(catalog_mod, info, race, "shoes")

    layers_out: list[dict] = []
    req_bare: list[str] = []

    def add_bare(slot_name: str):
        if slot_name not in req_bare:
            req_bare.append(slot_name)

    def add_under(slot_name: str, plain_slot: str):
        limbs = rec.get("limbs") or {}
        if slot_name not in (limbs.get("bare_under") or []):
            return
        under_key = (limbs.get("under") or {}).get(slot_name)
        if under_key and under_key in slots:
            layers_out.append({
                "key": f"{plain_slot}.under",
                "path": _url_to_path(repo_root, slots[under_key]),
                "morphs": {"fill": 1.0},
                "source_set": info["name"],
                "slot": under_key,
            })
        elif plain_slot in bare_slots_avail:
            add_bare(plain_slot)

    # 1. Shoes / main outfit body split
    s_state = catalog_mod.shoes_state(info["decisions"], race, rec)
    s_choice = s_state["choice"] if s_state else None
    if s_choice and catalog_mod.SHOE_JOINS[s_choice["join"]][0] in slots:
        above, low = catalog_mod.SHOE_JOINS[s_choice["join"]]
        sh_w = amt_shoulders if (has_shoulders and (metrics.get("shoulders") or {}).get(above)) else None
        layers_out.append({
            "key": above,
            "path": _url_to_path(repo_root, slots[above]),
            "morphs": _morph_dict(amt_outfit, sh_w, {}),
            "source_set": info["name"],
            "slot": above,
        })
        src = s_choice["source"]
        donor_name = src[4:] if src.startswith("set:") else None
        for side in ("l", "r"):
            slot = f"{low}.{side}"
            if src == "own" and slot in slots:
                add_under(slot, slot)
                extra = {}
                if low == "lower_leg" and (metrics.get("boot_top") or {}).get(slot):
                    extra["boot_tops"] = _current_amount(catalog_mod, info, race, "boot_tops")
                if low == "lower_leg" and (metrics.get("boot_top_fit") or {}).get(slot):
                    extra["boot_top_fit"] = _current_amount(catalog_mod, info, race, "boot_top_fit")
                for g in SHOE_MORPH_GROUPS:
                    if (metrics.get(MORPH_GROUPS[g]) or {}).get(slot):
                        extra[g] = _current_amount(catalog_mod, info, race, g)
                layers_out.append({
                    "key": slot,
                    "path": _url_to_path(repo_root, slots[slot]),
                    "morphs": _morph_dict(amt_shoes, None, extra),
                    "source_set": info["name"],
                    "slot": slot,
                })
            elif donor_name:
                found = _donor_shoe_entry(catalog_mod, all_sets, donor_name, race, slot)
                if found:
                    if low == "lower_leg" and s_choice.get("bare_shin") and f"shin.{side}" in bare_slots_avail:
                        add_bare(f"shin.{side}")
                    # Shoe morphs follow THIS set's slider when shown, else donor's own value.
                    extra = {}
                    for g, dval in found["morphs"].items():
                        extra[g] = _current_amount(catalog_mod, info, race, g) if g in groups else dval
                    layers_out.append({
                        "key": slot,
                        "path": _url_to_path(repo_root, found["url"]),
                        "morphs": _morph_dict(amt_shoes, None, extra),
                        "source_set": donor_name,
                        "slot": slot,
                    })
                elif slot in bare_slots_avail:
                    add_bare(slot)
            else:
                if slot in bare_slots_avail:
                    add_bare(slot)
    elif "outfit" in slots:
        sh_w = amt_shoulders if (has_shoulders and (metrics.get("shoulders") or {}).get("outfit")) else None
        layers_out.append({
            "key": "outfit",
            "path": _url_to_path(repo_root, slots["outfit"]),
            "morphs": _morph_dict(amt_outfit, sh_w, {}),
            "source_set": info["name"],
            "slot": "outfit",
        })
    else:
        return None

    # 2. Hands / arm ends
    h_state = catalog_mod.hands_state(info["decisions"], race, rec, bare_slots_avail)
    h_choice = h_state["choice"] if h_state else None
    if h_state:
        for slot_name, src_kind in h_state["pieces"]:
            if src_kind == "own" and slot_name in slots:
                layers_out.append({
                    "key": slot_name,
                    "path": _url_to_path(repo_root, slots[slot_name]),
                    "morphs": _morph_dict(amt_outfit, None, {}),
                    "source_set": info["name"],
                    "slot": slot_name,
                })
            elif slot_name in bare_slots_avail:
                add_bare(slot_name)

    return {
        "layers": layers_out,
        "required_bare_slots": req_bare,
        "shoes": s_choice,
        "hands": h_choice,
        "build_id": rec.get("build_id"),
        "blender_edit": rec.get("blender_edit"),
        "stitch": (rec.get("limbs") or {}).get("stitch"),
    }


def resolve_armour_race_slots(
    catalog_mod, repo_root: Path, info: dict, race: str, bare_slots_avail: set[str]
) -> dict[str, dict]:
    """Resolve the 3 interchangeable armour item types for one race: body_armor, gauntlets, boots."""
    out: dict[str, dict] = {}
    groups = set(catalog_mod.amount_groups(info, race))
    has_shoulders = "shoulders" in groups

    # 1. body_armor (replaces bare torso)
    b_rec = (info.get("builds") or {}).get(f"{race}/body_armor")
    if b_rec and b_rec.get("status") in ("published", "stale") and "torso" in (b_rec.get("slots") or {}):
        metrics = b_rec.get("metrics") or {}
        amt_body = _current_amount(catalog_mod, info, race, "body")
        amt_sh = _current_amount(catalog_mod, info, race, "shoulders") if (has_shoulders and (metrics.get("shoulders") or {}).get("torso")) else None
        extra = {}
        if (metrics.get("knee_cop") or {}).get("torso"):
            extra["knee_size"] = _current_amount(catalog_mod, info, race, "knee_size")
        out["body_armor"] = {
            "layers": [{
                "key": "torso",
                "path": _url_to_path(repo_root, b_rec["slots"]["torso"]),
                "morphs": _morph_dict(amt_body, amt_sh, extra),
                "source_set": info["name"],
                "slot": "torso",
            }],
            "required_bare_slots": [],
            "replaces_bare_slots": ["torso"],
            "build_id": b_rec.get("build_id"),
            "blender_edit": b_rec.get("blender_edit"),
        }

    # 2 & 3. gauntlets (lower_arm.l/.r) and boots (lower_leg.l/.r)
    g_rec = (info.get("builds") or {}).get(f"{race}/right_gauntlet_boot")
    if g_rec and g_rec.get("status") in ("published", "stale"):
        slots = g_rec.get("slots") or {}
        metrics = g_rec.get("metrics") or {}
        limbs = g_rec.get("limbs") or {}
        hf = catalog_mod.hand_fit_state(info["decisions"], race, g_rec)
        ff = catalog_mod.foot_fit_state(info["decisions"], race, g_rec) if "lower_leg.r" in bare_slots_avail else None

        for item_slot, limb, fit_state, fit_map, grp_name, replaces in (
            ("gauntlets", "lower_arm", hf, catalog_mod.HAND_FIT_SLOTS, "gloves", ["lower_arm.l", "lower_arm.r"]),
            ("boots", "lower_leg", ff, catalog_mod.FOOT_FIT_SLOTS, "boots", ["lower_leg.l", "lower_leg.r"]),
        ):
            if limb == "lower_leg" and "lower_leg.r" not in bare_slots_avail:
                continue
            layers_list = []
            req_bare = []
            amt = _current_amount(catalog_mod, info, race, grp_name)
            use_fit = bool(fit_state and fit_state.get("available") and fit_state.get("on"))
            for side in ("l", "r"):
                plain = f"{limb}.{side}"
                shown = fit_map[plain] if (use_fit and fit_map[plain] in slots) else plain
                if shown not in slots:
                    continue
                if shown in (limbs.get("bare_under") or []):
                    ukey = (limbs.get("under") or {}).get(shown)
                    if ukey and ukey in slots:
                        layers_list.append({
                            "key": f"{plain}.under",
                            "path": _url_to_path(repo_root, slots[ukey]),
                            "morphs": {"fill": 1.0},
                            "source_set": info["name"],
                            "slot": ukey,
                        })
                    elif plain in bare_slots_avail and plain not in req_bare:
                        req_bare.append(plain)
                extra = {}
                if limb == "lower_arm":
                    if (metrics.get("glove_size") or {}).get(shown):
                        extra["glove_size"] = _current_amount(catalog_mod, info, race, "glove_size")
                    if (metrics.get("hand_shape") or {}).get(shown):
                        extra["hand_shape"] = _current_amount(catalog_mod, info, race, "hand_shape")
                else:
                    if (metrics.get("boot_top") or {}).get(shown):
                        extra["boot_tops"] = _current_amount(catalog_mod, info, race, "boot_tops")
                    if (metrics.get("boot_top_fit") or {}).get(shown):
                        extra["boot_top_fit"] = _current_amount(catalog_mod, info, race, "boot_top_fit")
                    for g in SHOE_MORPH_GROUPS:
                        if (metrics.get(MORPH_GROUPS[g]) or {}).get(shown):
                            extra[g] = _current_amount(catalog_mod, info, race, g)
                layers_list.append({
                    "key": plain,
                    "path": _url_to_path(repo_root, slots[shown]),
                    "morphs": _morph_dict(amt, None, extra),
                    "source_set": info["name"],
                    "slot": shown,
                })
            if layers_list:
                out[item_slot] = {
                    "layers": layers_list,
                    "required_bare_slots": req_bare,
                    "replaces_bare_slots": replaces,
                    "build_id": g_rec.get("build_id"),
                    "blender_edit": g_rec.get("blender_edit"),
                    "stitch": limbs.get("stitch"),
                    "fit_used": use_fit,
                }
    return out


def _export_item_race(
    item_id: str,
    slot_type: str,
    race: str,
    spec: dict,
    base_ref: RaceBaseRef,
    out_root: Path,
) -> dict:
    all_chunks = []
    sources = []
    for layer in spec["layers"]:
        p = Path(layer["path"])
        if not p.is_file():
            raise FileNotFoundError(f"Missing layer GLB for {item_id}/{race}: {p}")
        chunks = load_layer_triangles(p, morph_weights=layer["morphs"])
        all_chunks.extend(chunks)
        sources.append({
            "key": layer["key"],
            "source_set": layer["source_set"],
            "slot": layer["slot"],
            "morphs": {k: round(float(v), 4) for k, v in layer["morphs"].items() if abs(v) > 1e-6},
        })
    apply_hips = slot_type in ("outfit", "body_armor")
    prims, mnames = skin_and_morph_chunks(
        all_chunks, base_ref, exact_base=False, include_head_morphs=False, apply_hips_blend=apply_hips
    )
    item_dir = out_root / "items" / item_id
    glb_path = item_dir / f"{race}.glb"
    mesh_name = f"{item_id}__{race}"
    stats = build_skinned_glb(
        glb_path,
        base_ref,
        [{"name": mesh_name, "primitives": prims, "morph_names": mnames, "extras": {"slot_type": slot_type}}],
    )
    race_meta = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "item_id": item_id,
        "slot_type": slot_type,
        "race": race,
        "glb": f"{race}.glb",
        "glb_sha256": stats["sha256"],
        "skeleton_sha256": base_ref.skeleton_sha256,
        "vertices": stats["vertices"],
        "faces": stats["faces"],
        "roles": stats["roles"],
        "morphs": stats["morphs"],
        "required_bare_slots": list(spec.get("required_bare_slots") or []),
        "replaces_bare_slots": list(spec.get("replaces_bare_slots") or []),
        "build_id": spec.get("build_id"),
        "blender_edit": bool(spec.get("blender_edit")),
        "stitch": (spec.get("stitch") or {}).get("method") if isinstance(spec.get("stitch"), dict) else None,
        "shoes": spec.get("shoes"),
        "hands": spec.get("hands"),
        "sources": sources,
    }
    write_json_atomic(item_dir / f"{race}.json", race_meta)
    return race_meta


def load_exported_bases(out_root: Path, races_filter: set[str] | None = None) -> tuple[dict[str, RaceBaseRef], dict[str, set[str]]]:
    bases_dir = out_root / "bases"
    if not bases_dir.is_dir():
        raise FileNotFoundError(f"No exported bases in {bases_dir}; run export-bases first")
    refs: dict[str, RaceBaseRef] = {}
    bare_avail: dict[str, set[str]] = {}
    for d in sorted(bases_dir.iterdir()):
        if not d.is_dir() or not (d / "base.glb").is_file() or not (d / "base.json").is_file():
            continue
        race = d.name
        if races_filter and race not in races_filter:
            continue
        meta = json.loads((d / "base.json").read_text(encoding="utf-8"))
        refs[race] = RaceBaseRef(race, d / "base.glb", legless=bool(meta.get("legless", False)))
        bare_avail[race] = set((meta.get("bare_slots") or {}).keys())
    return refs, bare_avail


def cmd_export_experiment_a(args: argparse.Namespace) -> None:
    import catalog  # noqa: E402

    t0 = time.monotonic()
    out_root = Path(args.out)
    races_filter = set(args.races.split(",")) if args.races else None
    only_sets = args.sets.split(",") if args.sets else None

    print(f"Loading exported bases from {out_root / 'bases'}...", flush=True)
    base_refs, bare_avail = load_exported_bases(out_root, races_filter=races_filter)
    print(f"Loaded {len(base_refs)} bases: {', '.join(sorted(base_refs))}", flush=True)

    exp_sets, all_sets = derive_experiment_a(REPO, only_sets=only_sets)
    names = sorted(exp_sets.keys())
    if args.limit and args.limit > 0:
        names = names[: args.limit]
    print(f"Exporting {len(names)} Experiment A sets across {len(base_refs)} bases...", flush=True)

    # Build flat list of (set_name, title, kind, item_id, slot_type, race, spec) tasks.
    tasks = []
    item_headers: dict[str, dict] = {}
    skipped = 0
    for set_name in names:
        info = exp_sets[set_name]
        title = catalog.pretty(set_name)
        kind = info["kind"]
        for race in info["races"]:
            if race not in base_refs:
                continue
            if kind == "outfit":
                spec = resolve_outfit_race_layers(catalog, REPO, info, all_sets, race, bare_avail[race])
                if not spec:
                    skipped += 1
                    continue
                item_id = f"{set_name}__outfit"
                item_headers.setdefault(item_id, {
                    "format": FORMAT_NAME,
                    "version": FORMAT_VERSION,
                    "id": item_id,
                    "set": set_name,
                    "title": title,
                    "kind": "outfit",
                    "slot_type": "outfit",
                    "races": {},
                })
                tasks.append((item_id, "outfit", race, spec))
            else:
                slot_specs = resolve_armour_race_slots(catalog, REPO, info, race, bare_avail[race])
                for slot_type, spec in slot_specs.items():
                    item_id = f"{set_name}__{slot_type}"
                    label = {"body_armor": "Armor", "gauntlets": "Gauntlets", "boots": "Boots"}[slot_type]
                    item_headers.setdefault(item_id, {
                        "format": FORMAT_NAME,
                        "version": FORMAT_VERSION,
                        "id": item_id,
                        "set": set_name,
                        "title": f"{title} ({label})",
                        "kind": "armour",
                        "slot_type": slot_type,
                        "races": {},
                    })
                    tasks.append((item_id, slot_type, race, spec))

    print(f"Queued {len(tasks)} item-race GLBs across {len(item_headers)} items (skipped {skipped} unbuilt).", flush=True)
    done = 0
    errors = []

    def _run_one(task):
        item_id, slot_type, race, spec = task
        return item_id, race, _export_item_race(item_id, slot_type, race, spec, base_refs[race], out_root)

    workers = max(1, int(args.workers))
    if workers == 1:
        for task in tasks:
            try:
                item_id, race, rmeta = _run_one(task)
                item_headers[item_id]["races"][race] = {
                    "glb": rmeta["glb"],
                    "meta": f"{race}.json",
                    "glb_sha256": rmeta["glb_sha256"],
                    "skeleton_sha256": rmeta["skeleton_sha256"],
                    "faces": rmeta["faces"],
                    "roles": rmeta["roles"],
                    "required_bare_slots": rmeta["required_bare_slots"],
                    "replaces_bare_slots": rmeta["replaces_bare_slots"],
                }
            except Exception as exc:
                errors.append((task[0], task[2], f"{type(exc).__name__}: {exc}"))
            done += 1
            if done % 100 == 0 or done == len(tasks):
                print(f"  progress: {done}/{len(tasks)} ({time.monotonic() - t0:.1f}s, errors={len(errors)})", flush=True)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for res_task, fut in [(t, ex.submit(_run_one, t)) for t in tasks]:
                try:
                    item_id, race, rmeta = fut.result()
                    item_headers[item_id]["races"][race] = {
                        "glb": rmeta["glb"],
                        "meta": f"{race}.json",
                        "glb_sha256": rmeta["glb_sha256"],
                        "skeleton_sha256": rmeta["skeleton_sha256"],
                        "faces": rmeta["faces"],
                        "roles": rmeta["roles"],
                        "required_bare_slots": rmeta["required_bare_slots"],
                        "replaces_bare_slots": rmeta["replaces_bare_slots"],
                    }
                except Exception as exc:
                    errors.append((res_task[0], res_task[2], f"{type(exc).__name__}: {exc}"))
                done += 1
                if done % 100 == 0 or done == len(tasks):
                    print(f"  progress: {done}/{len(tasks)} ({time.monotonic() - t0:.1f}s, errors={len(errors)})", flush=True)

    # Merge with any existing item.json (so incremental `--races gnome_female` runs preserve other races!).
    for item_id, hdr in sorted(item_headers.items()):
        item_json = out_root / "items" / item_id / "item.json"
        if item_json.is_file():
            try:
                old = json.loads(item_json.read_text(encoding="utf-8"))
                merged_races = dict(old.get("races") or {})
                merged_races.update(hdr["races"])
                hdr["races"] = dict(sorted(merged_races.items()))
            except Exception:
                hdr["races"] = dict(sorted(hdr["races"].items()))
        else:
            hdr["races"] = dict(sorted(hdr["races"].items()))
        write_json_atomic(item_json, hdr)

    if args.audit_sample > 0:
        sample = tasks[: args.audit_sample]
        for item_id, _st, race, _sp in sample:
            p = out_root / "items" / item_id / f"{race}.glb"
            if p.is_file():
                a = _native_audit_module().audit(p, require_twist_weights=False)
                if a["skeleton_sha256"] != base_refs[race].skeleton_sha256:
                    raise RuntimeError(f"Audit mismatch on {p}!")
        print(f"  [audit] verified {len(sample)} sample item GLBs with native_audit.", flush=True)

    print(
        f"Done exporting {done - len(errors)}/{len(tasks)} GLBs across {len(item_headers)} items "
        f"in {time.monotonic() - t0:.1f}s (errors={len(errors)}).",
        flush=True,
    )
    if errors:
        for e in errors[:20]:
            print("  ERROR:", e, flush=True)
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# Subcommand 3: write-catalog
# ---------------------------------------------------------------------------

def cmd_write_catalog(args: argparse.Namespace) -> None:
    out_root = Path(args.out)
    bases = {}
    bases_dir = out_root / "bases"
    if bases_dir.is_dir():
        for d in sorted(bases_dir.iterdir()):
            bj = d / "base.json"
            if not bj.is_file():
                continue
            meta = json.loads(bj.read_text(encoding="utf-8"))
            bases[d.name] = {
                "glb": f"bases/{d.name}/base.glb",
                "meta": f"bases/{d.name}/base.json",
                "skeleton_sha256": meta["skeleton_sha256"],
                "bones": meta["bones"],
                "legless": bool(meta.get("legless", False)),
                "bare_slots": sorted((meta.get("bare_slots") or {}).keys()),
                "skirt_bones": (meta.get("skirt_rig") or {}).get("bones", []),
                "animations": meta.get("animations"),
            }

    heads = {}
    heads_dir = out_root / "heads"
    if heads_dir.is_dir():
        for d in sorted(heads_dir.iterdir()):
            cj = d / "catalog.json"
            if cj.is_file():
                heads[d.name] = f"heads/{d.name}/catalog.json"

    items = {}
    items_dir = out_root / "items"
    if items_dir.is_dir():
        for d in sorted(items_dir.iterdir()):
            ij = d / "item.json"
            if not ij.is_file():
                continue
            meta = json.loads(ij.read_text(encoding="utf-8"))
            items[d.name] = {
                "id": meta["id"],
                "set": meta["set"],
                "title": meta["title"],
                "kind": meta["kind"],
                "slot_type": meta["slot_type"],
                "meta": f"items/{d.name}/item.json",
                "races": sorted((meta.get("races") or {}).keys()),
            }

    catalog_doc = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "roles": list(ROLE_ORDER),
        "bases": bases,
        "heads": {
            "bases_json": "heads/bases.json" if (heads_dir / "bases.json").is_file() else None,
            "dragon_seats_json": "heads/dragon_seats.json" if (heads_dir / "dragon_seats.json").is_file() else None,
            "libraries": heads,
        },
        "items": items,
        "counts": {
            "bases": len(bases),
            "head_libraries": len(heads),
            "items": len(items),
            "outfits": sum(1 for x in items.values() if x["slot_type"] == "outfit"),
            "body_armor": sum(1 for x in items.values() if x["slot_type"] == "body_armor"),
            "gauntlets": sum(1 for x in items.values() if x["slot_type"] == "gauntlets"),
            "boots": sum(1 for x in items.values() if x["slot_type"] == "boots"),
        },
    }
    write_json_atomic(out_root / "catalog.json", catalog_doc)
    print(f"Wrote {out_root / 'catalog.json'}: {catalog_doc['counts']}", flush=True)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Export Experiment A swappable layers + bases to Godot.")
    p.add_argument("--v1-root", default=str(DEFAULT_V1_ROOT), help="20261120-v1 base/anims/heads directory")
    p.add_argument("--out", default=str(DEFAULT_OUT_ROOT), help="Output batch directory")
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("export-bases")
    pb.add_argument("--races", default=None, help="Comma-separated race list (default: all in v1-root/bases)")
    pb.add_argument("--skip-anims", action="store_true")
    pb.add_argument("--skip-heads", action="store_true")

    pe = sub.add_parser("export-experiment-a")
    pe.add_argument("--sets", default=None, help="Comma-separated set names (default: all Experiment A)")
    pe.add_argument("--races", default=None, help="Comma-separated race filter (default: all exported bases)")
    pe.add_argument("--limit", type=int, default=0, help="Export only first N sets")
    pe.add_argument("--workers", type=int, default=4, help="Parallel worker threads")
    pe.add_argument("--audit-sample", type=int, default=12, help="Run native_audit on N sample GLBs")

    sub.add_parser("write-catalog")

    pa = sub.add_parser("all")
    pa.add_argument("--races", default=None)
    pa.add_argument("--sets", default=None)
    pa.add_argument("--limit", type=int, default=0)
    pa.add_argument("--workers", type=int, default=4)
    pa.add_argument("--audit-sample", type=int, default=12)
    pa.add_argument("--skip-anims", action="store_true")
    pa.add_argument("--skip-heads", action="store_true")

    args = p.parse_args(argv)
    if args.cmd == "export-bases":
        cmd_export_bases(args)
    elif args.cmd == "export-experiment-a":
        cmd_export_experiment_a(args)
    elif args.cmd == "write-catalog":
        cmd_write_catalog(args)
    elif args.cmd == "all":
        cmd_export_bases(args)
        cmd_export_experiment_a(args)
        cmd_write_catalog(args)


if __name__ == "__main__":
    main()
