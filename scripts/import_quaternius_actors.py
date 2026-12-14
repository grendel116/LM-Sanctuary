#!/usr/bin/env python3
"""Convert Quaternius Universal Base Characters, Hairstyles, Textures, and
UAL1/UAL2 Animations into Oasis Clean-Room GLB + YAML assets.

Features:
- Standard UE5 humanoid bone names (`root`, `pelvis`, `spine_01..03`, `neck_01`,
  `head`, `clavicle_l/r`, `upperarm_l/r`, `lowerarm_l/r`, `hand_l/r`, fingers,
  `thigh_l/r`, `calf_l/r`, `foot_l/r`, `ball_l/r`) + 45 Oasis secondary bones
  (CBPC chest/glute/belly/thigh jiggle, male anatomy chain, fairy wings, cloth,
  XPBD hair chains).
- Standard Bone Sockets (`right_hand`, `left_hand`, `left_shield`, `back_sheath`,
  `hip_sheath_l`) + universal retarget_aliases in skeleton.glb `extras`.
- 6 Laplacian-smoothed Bodyslide morph targets on `male_body.glb`,
  `female_body.glb`, and aligned `male_genitals.glb`.
- Smooth Gaussian skin-weight painting for Male & Female jiggle regions and
  Sebile's flowing hair chains.
- All 50 core Oasis animation GLBs converted directly from UAL1_Standard.glb and
  UAL2_Standard.glb with quaternion continuity and exact identity-rest encoding.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_ROOT = Path("/home/davy/Documents/Assets")
CORE_DIR = REPO_ROOT / "packages" / "oasis" / "plugins" / "core.oesm"
SANCTUARY_PKG_DIR = REPO_ROOT / "packages" / "oasis" / "plugins" / "sanctuary.oesp"
SANCTUARY_DATA_DIR = REPO_ROOT / "data" / "oasis" / "plugins" / "sanctuary.oesp"
BACKUP_DIR = REPO_ROOT / "data" / "tmp" / "scratch" / "actor_backup"

CHAR_DIR = ASSETS_ROOT / "Universal Base Characters[Standard]" / "Base Characters" / "Godot - UE"
TEX_DIR = ASSETS_ROOT / "Universal Base Characters[Standard]" / "Base Characters" / "Textures"
HAIR_GLTF_DIR = ASSETS_ROOT / "Universal Base Characters[Standard]" / "Hairstyles" / "Rigged to Head Bone" / "glTF (Godot -Unreal)"
HAIR_TEX_DIR = ASSETS_ROOT / "Universal Base Characters[Standard]" / "Hairstyles" / "Textures"
UAL1_PATH = ASSETS_ROOT / "Universal Animation Library[Standard]" / "Unreal-Godot" / "UAL1_Standard.glb"
UAL2_PATH = ASSETS_ROOT / "Universal Animation Library 2[Standard]" / "Unreal-Godot" / "UAL2_Standard.glb"

GLB_MAGIC = 0x46546C67
GLB_VERSION = 2
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942


# ---------------------------------------------------------------------------
# Quaternion & Matrix Helpers
# ---------------------------------------------------------------------------

def q_norm(q: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(q))
    if n < 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    return q / n


def q_conj(q: np.ndarray) -> np.ndarray:
    return np.array([-q[0], -q[1], -q[2], q[3]], dtype=np.float64)


def q_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.array([
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ], dtype=np.float64)


def q_rot_vec(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    qv = np.array([v[0], v[1], v[2], 0.0], dtype=np.float64)
    return q_mul(q_mul(q, qv), q_conj(q))[:3]


def q_to_mat3(q: np.ndarray) -> np.ndarray:
    x, y, z, w = q_norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ], dtype=np.float64)


def mat3_to_q(m: np.ndarray) -> np.ndarray:
    t = float(m[0, 0] + m[1, 1] + m[2, 2])
    if t > 0.0:
        s = math.sqrt(t + 1.0) * 2.0
        return q_norm(np.array([(m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s, 0.25 * s]))
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        return q_norm(np.array([0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s, (m[2, 1] - m[1, 2]) / s]))
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        return q_norm(np.array([(m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s, (m[0, 2] - m[2, 0]) / s]))
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        return q_norm(np.array([(m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s, (m[1, 0] - m[0, 1]) / s]))


def q_slerp(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    a = q_norm(a)
    b = q_norm(b)
    dot = float(np.dot(a, b))
    if dot < 0.0:
        b = -b
        dot = -dot
    if dot > 0.9995:
        return q_norm(a + t * (b - a))
    theta = math.acos(max(-1.0, min(1.0, dot)))
    s = math.sin(theta)
    return q_norm((math.sin((1.0 - t) * theta) / s) * a + (math.sin(t * theta) / s) * b)


def trs_mat4(t: np.ndarray, q: np.ndarray, s: np.ndarray | None = None) -> np.ndarray:
    m = np.eye(4, dtype=np.float64)
    r = q_to_mat3(q)
    if s is not None:
        r = r * s[None, :]
    m[:3, :3] = r
    m[:3, 3] = t
    return m


# ---------------------------------------------------------------------------
# glTF / GLB Binary I/O
# ---------------------------------------------------------------------------

def load_gltf_or_glb(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    if path.suffix.lower() == ".glb" or raw[:4] == b"glTF":
        jlen = struct.unpack_from("<I", raw, 12)[0]
        gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
        boff = 20 + jlen
        binb = b""
        while boff + 8 <= len(raw):
            clen = struct.unpack_from("<I", raw, boff)[0]
            ctype = struct.unpack_from("<I", raw, boff + 4)[0]
            boff += 8
            if ctype == CHUNK_BIN:
                binb = raw[boff : boff + clen]
                break
            boff += clen
        return gltf, binb
    gltf = json.loads(raw.decode("utf-8"))
    uri = gltf["buffers"][0]["uri"]
    binb = (path.parent / uri).read_bytes()
    return gltf, binb


def read_accessor(gltf: dict[str, Any], binb: bytes, idx: int) -> np.ndarray:
    acc = gltf["accessors"][idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    comps = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[acc["type"]]
    dt_map = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
    dt = dt_map[acc["componentType"]]
    item_sz = np.dtype(dt).itemsize * comps
    stride = bv.get("byteStride", item_sz)
    base_off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    count = acc["count"]
    if stride == item_sz:
        arr = np.frombuffer(binb, dtype=dt, count=count * comps, offset=base_off).copy()
        if acc["type"] == "MAT4":
            return arr.reshape(count, 4, 4)
        return arr.reshape(count, comps) if comps > 1 else arr
    raw_u8 = np.frombuffer(binb, dtype=np.uint8, offset=base_off, count=(count - 1) * stride + item_sz)
    out = np.empty((count, comps), dtype=dt)
    for i in range(count):
        s = i * stride
        out[i] = np.frombuffer(raw_u8[s : s + item_sz].tobytes(), dtype=dt)
    return out.reshape(-1) if comps == 1 else (out.reshape(count, 4, 4) if acc["type"] == "MAT4" else out)


def pack_glb(gltf: dict[str, Any], binb: bytes) -> bytes:
    bin_pad = (-len(binb)) % 4
    bin_chunk = binb + (b"\x00" * bin_pad)
    if "buffers" in gltf and gltf["buffers"]:
        gltf["buffers"][0]["byteLength"] = len(bin_chunk)
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_pad = (-len(json_bytes)) % 4
    json_chunk = json_bytes + (b" " * json_pad)
    if bin_chunk:
        total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
        hdr = struct.pack("<III", GLB_MAGIC, GLB_VERSION, total)
        jh = struct.pack("<II", len(json_chunk), CHUNK_JSON)
        bh = struct.pack("<II", len(bin_chunk), CHUNK_BIN)
        return hdr + jh + json_chunk + bh + bin_chunk
    total = 12 + 8 + len(json_chunk)
    hdr = struct.pack("<III", GLB_MAGIC, GLB_VERSION, total)
    jh = struct.pack("<II", len(json_chunk), CHUNK_JSON)
    return hdr + jh + json_chunk


def compute_smooth_tangents(pos: np.ndarray, norm: np.ndarray, uv: np.ndarray, indices: np.ndarray) -> np.ndarray:
    """Compute MikkTSpace-style UV tangent vectors (N, 4) float32."""
    nv = len(pos)
    t_acc = np.zeros((nv, 3), dtype=np.float64)
    b_acc = np.zeros((nv, 3), dtype=np.float64)
    tris = indices.reshape(-1, 3)
    i0, i1, i2 = tris[:, 0], tris[:, 1], tris[:, 2]
    p0, p1, p2 = pos[i0], pos[i1], pos[i2]
    u0, u1, u2 = uv[i0], uv[i1], uv[i2]
    e1 = p1 - p0
    e2 = p2 - p0
    duv1 = u1 - u0
    duv2 = u2 - u0
    det = duv1[:, 0] * duv2[:, 1] - duv2[:, 0] * duv1[:, 1]
    inv_det = np.where(np.abs(det) > 1e-8, 1.0 / det, 0.0)
    tan_tri = (e1 * duv2[:, 1:2] - e2 * duv1[:, 1:2]) * inv_det[:, None]
    bit_tri = (e2 * duv1[:, 0:1] - e1 * duv2[:, 0:1]) * inv_det[:, None]
    np.add.at(t_acc, i0, tan_tri)
    np.add.at(t_acc, i1, tan_tri)
    np.add.at(t_acc, i2, tan_tri)
    np.add.at(b_acc, i0, bit_tri)
    np.add.at(b_acc, i1, bit_tri)
    np.add.at(b_acc, i2, bit_tri)

    n = norm.astype(np.float64)
    n_len = np.linalg.norm(n, axis=1, keepdims=True)
    n = n / np.maximum(n_len, 1e-6)
    # Gram-Schmidt orthogonalize
    proj = np.sum(n * t_acc, axis=1, keepdims=True)
    t_orth = t_acc - n * proj
    t_len = np.linalg.norm(t_orth, axis=1, keepdims=True)
    # Fallback where tangent is degenerate
    deg = t_len[:, 0] < 1e-5
    if np.any(deg):
        up = np.where(np.abs(n[:, 1:2]) < 0.9, np.array([[0.0, 1.0, 0.0]]), np.array([[1.0, 0.0, 0.0]]))
        fb = np.cross(up, n)
        fb /= np.maximum(np.linalg.norm(fb, axis=1, keepdims=True), 1e-6)
        t_orth[deg] = fb[deg]
        t_len[deg] = 1.0
    t_unit = t_orth / np.maximum(t_len, 1e-6)
    handed = np.where(np.sum(np.cross(n, t_unit) * b_acc, axis=1) < 0.0, -1.0, 1.0)
    return np.column_stack([t_unit, handed]).astype(np.float32)


def build_mesh_glb(
    name: str,
    pos: np.ndarray,
    norm: np.ndarray,
    uv: np.ndarray,
    joints: np.ndarray,
    weights: np.ndarray,
    indices: np.ndarray,
    skeleton_nodes: list[dict[str, Any]],
    morph_targets: list[tuple[str, np.ndarray]] | None = None,
    tangents: np.ndarray | None = None,
) -> bytes:
    """Write single-primitive skinned glTF 2.0 GLB compatible with Rust GlbMesh and JS parseGlb."""
    pos_f = pos.astype(np.float32)
    norm_f = norm.astype(np.float32)
    uv_f = uv.astype(np.float32)
    tan_f = compute_smooth_tangents(pos_f, norm_f, uv_f, indices) if tangents is None else tangents.astype(np.float32)
    jnt_u16 = joints.astype(np.uint16)
    # Normalize weights strictly to sum 1.0
    w_f = np.maximum(weights.astype(np.float32), 0.0)
    w_sum = np.sum(w_f, axis=1, keepdims=True)
    zero_w = w_sum[:, 0] <= 1e-6
    if np.any(zero_w):
        w_f[zero_w] = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        w_sum[zero_w] = 1.0
    w_f = w_f / w_sum
    idx_u32 = indices.astype(np.uint32)

    bin_chunks: list[bytes] = []
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    cur_off = 0

    def push_buf(arr: np.ndarray, acc_type: str, comp_type: int, target: int | None = None, with_minmax: bool = False) -> int:
        nonlocal cur_off
        pad = (-cur_off) % 4
        if pad:
            bin_chunks.append(b"\x00" * pad)
            cur_off += pad
        raw = arr.tobytes()
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": cur_off, "byteLength": len(raw)}
        if target is not None:
            bv["target"] = target
        bv_idx = len(buffer_views)
        buffer_views.append(bv)
        bin_chunks.append(raw)
        cur_off += len(raw)
        acc: dict[str, Any] = {
            "bufferView": bv_idx,
            "byteOffset": 0,
            "componentType": comp_type,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if with_minmax and len(arr) > 0:
            acc["min"] = [float(x) for x in arr.min(axis=0)]
            acc["max"] = [float(x) for x in arr.max(axis=0)]
        acc_idx = len(accessors)
        accessors.append(acc)
        return acc_idx

    acc_pos = push_buf(pos_f, "VEC3", 5126, 34962, with_minmax=True)
    acc_norm = push_buf(norm_f, "VEC3", 5126, 34962)
    acc_tan = push_buf(tan_f, "VEC4", 5126, 34962)
    acc_uv = push_buf(uv_f, "VEC2", 5126, 34962)
    acc_jnt = push_buf(jnt_u16, "VEC4", 5123, 34962)
    acc_wgt = push_buf(w_f, "VEC4", 5126, 34962)
    acc_idx = push_buf(idx_u32, "SCALAR", 5125, 34963)

    targets_list: list[dict[str, int]] = []
    target_names: list[str] = []
    for tname, deltas in morph_targets or []:
        d_f = deltas.astype(np.float32)
        acc_d = push_buf(d_f, "VEC3", 5126, 34962, with_minmax=True)
        targets_list.append({"POSITION": acc_d})
        target_names.append(tname)

    prim: dict[str, Any] = {
        "attributes": {
            "POSITION": acc_pos,
            "NORMAL": acc_norm,
            "TANGENT": acc_tan,
            "TEXCOORD_0": acc_uv,
            "JOINTS_0": acc_jnt,
            "WEIGHTS_0": acc_wgt,
        },
        "indices": acc_idx,
        "mode": 4,
    }
    if targets_list:
        prim["targets"] = targets_list

    mesh_obj: dict[str, Any] = {"name": name, "primitives": [prim]}
    if target_names:
        mesh_obj["extras"] = {"targetNames": target_names}

    # Include skeleton hierarchy in nodes + skin so every mesh GLB stays valid glTF
    nodes = [dict(n) for n in skeleton_nodes]
    mesh_node_idx = len(nodes)
    nodes.append({"name": name, "mesh": 0, "skin": 0})
    roots = [i for i, n in enumerate(skeleton_nodes) if not any(i in pn.get("children", []) for pn in skeleton_nodes)]
    roots.append(mesh_node_idx)

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "oasis-quaternius-importer"},
        "scene": 0,
        "scenes": [{"nodes": roots}],
        "nodes": nodes,
        "skins": [{"name": "OasisHumanoid", "joints": list(range(len(skeleton_nodes)))}],
        "meshes": [mesh_obj],
        "buffers": [{"byteLength": cur_off}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    return pack_glb(gltf, b"".join(bin_chunks))


# ---------------------------------------------------------------------------
# Skeleton Builder (65 UE5 Bones + 45 Secondary Bones + Sockets + Aliases)
# ---------------------------------------------------------------------------

def build_retarget_aliases() -> dict[str, str]:
    aliases = {
        "Root": "root",
        "Pelvis": "pelvis",
        "Hips": "pelvis",
        "hips": "pelvis",
        "mixamorig:Hips": "pelvis",
        "Spine0": "spine_01",
        "Spine": "spine_01",
        "spine": "spine_01",
        "Spine1": "spine_02",
        "Chest": "spine_03",
        "chest": "spine_03",
        "UpperChest": "spine_03",
        "upperChest": "spine_03",
        "Spine2": "spine_03",
        "Neck": "neck_01",
        "neck": "neck_01",
        "Head": "head",
        "Clavicle.L": "clavicle_l",
        "leftShoulder": "clavicle_l",
        "LeftShoulder": "clavicle_l",
        "Clavicle.R": "clavicle_r",
        "rightShoulder": "clavicle_r",
        "RightShoulder": "clavicle_r",
        "UpperArm.L": "upperarm_l",
        "leftUpperArm": "upperarm_l",
        "LeftUpperArm": "upperarm_l",
        "LeftArm": "upperarm_l",
        "UpperArm.R": "upperarm_r",
        "rightUpperArm": "upperarm_r",
        "RightUpperArm": "upperarm_r",
        "RightArm": "upperarm_r",
        "Forearm.L": "lowerarm_l",
        "leftLowerArm": "lowerarm_l",
        "LeftLowerArm": "lowerarm_l",
        "LeftForeArm": "lowerarm_l",
        "ShieldNode.L": "lowerarm_l",
        "Forearm.R": "lowerarm_r",
        "rightLowerArm": "lowerarm_r",
        "RightLowerArm": "lowerarm_r",
        "RightForeArm": "lowerarm_r",
        "Hand.L": "hand_l",
        "leftHand": "hand_l",
        "LeftHand": "hand_l",
        "WeaponHand.L": "hand_l",
        "EquipNode.L": "hand_l",
        "Hand.R": "hand_r",
        "rightHand": "hand_r",
        "RightHand": "hand_r",
        "WeaponHand.R": "hand_r",
        "EquipNode.R": "hand_r",
        "Thigh.L": "thigh_l",
        "leftUpperLeg": "thigh_l",
        "LeftUpperLeg": "thigh_l",
        "LeftUpLeg": "thigh_l",
        "Thigh.R": "thigh_r",
        "rightUpperLeg": "thigh_r",
        "RightUpperLeg": "thigh_r",
        "RightUpLeg": "thigh_r",
        "Calf.L": "calf_l",
        "leftLowerLeg": "calf_l",
        "LeftLowerLeg": "calf_l",
        "LeftLeg": "calf_l",
        "Calf.R": "calf_r",
        "rightLowerLeg": "calf_r",
        "RightLowerLeg": "calf_r",
        "RightLeg": "calf_r",
        "Foot.L": "foot_l",
        "leftFoot": "foot_l",
        "LeftFoot": "foot_l",
        "Foot.R": "foot_r",
        "rightFoot": "foot_r",
        "RightFoot": "foot_r",
        "Toe.L": "ball_l",
        "leftToes": "ball_l",
        "LeftToeBase": "ball_l",
        "Toe.R": "ball_r",
        "rightToes": "ball_r",
        "RightToeBase": "ball_r",
        "Breast.L": "breast_l",
        "Breast.R": "breast_r",
        "Glute.L": "glute_l",
        "Glute.R": "glute_r",
        "Belly": "belly",
        "ThighSoft.L": "thigh_soft_l",
        "ThighSoft.R": "thigh_soft_r",
        "Scrotum": "scrotum",
        "Anatomy.1": "anatomy_01",
        "Anatomy.2": "anatomy_02",
        "Anatomy.3": "anatomy_03",
        "WingRoot.L": "wing_root_l",
        "WingMid.L": "wing_mid_l",
        "WingTip.L": "wing_tip_l",
        "WingRoot.R": "wing_root_r",
        "WingMid.R": "wing_mid_r",
        "WingTip.R": "wing_tip_r",
    }
    for i in (1, 2, 3):
        aliases[f"HairFront.L.{i}"] = f"hair_front_l_{i}"
        aliases[f"HairFront.R.{i}"] = f"hair_front_r_{i}"
        aliases[f"HairSide.L.{i}"] = f"hair_side_l_{i}"
        aliases[f"HairSide.R.{i}"] = f"hair_side_r_{i}"
        aliases[f"ClothFront.L.{i}"] = f"cloth_front_l_{i}"
        aliases[f"ClothFront.R.{i}"] = f"cloth_front_r_{i}"
        aliases[f"ClothBack.L.{i}"] = f"cloth_back_l_{i}"
        aliases[f"ClothBack.R.{i}"] = f"cloth_back_r_{i}"
    for i in (1, 2, 3, 4):
        aliases[f"HairBack.{i}"] = f"hair_back_{i}"
    return aliases


def build_default_sockets() -> dict[str, dict[str, Any]]:
    return {
        "right_hand": {
            "name": "right_hand",
            "parent_bone": "hand_r",
            "local_pos": [-0.075, -0.015, 0.020],
            "local_euler_deg": [0.0, 0.0, -90.0],
        },
        "left_hand": {
            "name": "left_hand",
            "parent_bone": "hand_l",
            "local_pos": [0.075, -0.015, 0.020],
            "local_euler_deg": [0.0, 0.0, 90.0],
        },
        "left_shield": {
            "name": "left_shield",
            "parent_bone": "lowerarm_l",
            "local_pos": [0.120, 0.0, 0.0],
            "local_euler_deg": [0.0, 0.0, 90.0],
        },
        "back_sheath": {
            "name": "back_sheath",
            "parent_bone": "spine_03",
            "local_pos": [-0.080, 0.100, -0.140],
            "local_euler_deg": [0.0, 0.0, -35.0],
        },
        "hip_sheath_l": {
            "name": "hip_sheath_l",
            "parent_bone": "pelvis",
            "local_pos": [0.150, -0.020, 0.020],
            "local_euler_deg": [0.0, 0.0, 0.0],
        },
    }


def extract_ue_skeleton(
    char_gltf_path: Path,
    is_female: bool,
    bone_overrides: dict[str, np.ndarray] | None = None,
    leg_wpos: dict[str, np.ndarray] | None = None,
) -> dict[str, Any]:
    """Extract 65 UE5 bind joints with identity rest rotations + 45 Oasis secondary bones."""
    gltf, binb = load_gltf_or_glb(char_gltf_path)
    joints = gltf["skins"][0]["joints"]
    ibm = read_accessor(gltf, binb, gltf["skins"][0]["inverseBindMatrices"])

    node_parent: dict[int, int] = {}
    for pi, n in enumerate(gltf["nodes"]):
        for ci in n.get("children", []):
            node_parent[ci] = pi

    joint_set = set(joints)
    old_to_new: dict[int, int] = {ni: ji for ji, ni in enumerate(joints)}
    names: list[str] = []
    parents: list[str | None] = []
    world_pos: dict[str, np.ndarray] = {}

    def canon(raw: str) -> str:
        return "head" if raw == "Head" else raw

    for ji, ni in enumerate(joints):
        nm = canon(gltf["nodes"][ni]["name"])
        pi = node_parent.get(ni)
        pname = canon(gltf["nodes"][pi]["name"]) if (pi in joint_set) else None
        m_bind = np.linalg.inv(ibm[ji].T)
        wp = m_bind[:3, 3].copy()
        names.append(nm)
        parents.append(pname)
        world_pos[nm] = wp

    # Measure chest, pelvis, crotch from body mesh
    body_mesh = max(gltf["meshes"], key=lambda m: gltf["accessors"][m["primitives"][0]["attributes"]["POSITION"]]["count"])
    body_pos = read_accessor(gltf, binb, body_mesh["primitives"][0]["attributes"]["POSITION"])
    chest_front = body_pos[(body_pos[:, 1] > 1.24) & (body_pos[:, 1] < 1.38) & (np.abs(body_pos[:, 0]) < 0.14) & (body_pos[:, 2] > 0.04)]
    crotch_front = body_pos[(body_pos[:, 1] > 0.84) & (body_pos[:, 1] < 0.94) & (np.abs(body_pos[:, 0]) < 0.05) & (body_pos[:, 2] > 0.01)]
    glute_back = body_pos[(body_pos[:, 1] > 0.84) & (body_pos[:, 1] < 1.00) & (np.abs(body_pos[:, 0]) < 0.14) & (body_pos[:, 2] < -0.05)]
    belly_front = body_pos[(body_pos[:, 1] > 1.02) & (body_pos[:, 1] < 1.15) & (np.abs(body_pos[:, 0]) < 0.10) & (body_pos[:, 2] > 0.03)]

    chest_z = float(np.percentile(chest_front[:, 2], 92)) if len(chest_front) else 0.10
    chest_y = float(np.mean(chest_front[:, 1])) if len(chest_front) else 1.31
    glute_z = float(np.percentile(glute_back[:, 2], 12)) * 0.85 if len(glute_back) else -0.11
    belly_z = float(np.percentile(belly_front[:, 2], 90)) if len(belly_front) else 0.085
    crotch_y = float(np.mean(crotch_front[:, 1])) - 0.015 if len(crotch_front) else 0.88
    crotch_z = float(np.percentile(crotch_front[:, 2], 80)) if len(crotch_front) else 0.055

    spine3 = world_pos["spine_03"]
    pelvis = world_pos["pelvis"]
    head = world_pos["head"]
    th_l = world_pos["thigh_l"]
    th_r = world_pos["thigh_r"]

    extra_bones: list[tuple[str, str, np.ndarray]] = [
        ("breast_l", "spine_03", np.array([0.072, chest_y - 0.02, chest_z - 0.01])),
        ("breast_r", "spine_03", np.array([-0.072, chest_y - 0.02, chest_z - 0.01])),
        ("glute_l", "pelvis", np.array([0.075, pelvis[1] - 0.035, glute_z])),
        ("glute_r", "pelvis", np.array([-0.075, pelvis[1] - 0.035, glute_z])),
        ("belly", "spine_01", np.array([0.0, world_pos["spine_01"][1] + 0.02, belly_z])),
        ("thigh_soft_l", "thigh_l", th_l + np.array([0.015, -0.15, -0.02])),
        ("thigh_soft_r", "thigh_r", th_r + np.array([-0.015, -0.15, -0.02])),
        ("scrotum", "pelvis", np.array([0.0, crotch_y - 0.050, crotch_z + 0.008])),
        ("anatomy_01", "pelvis", np.array([0.0, crotch_y - 0.015, crotch_z + 0.015])),
        ("anatomy_02", "anatomy_01", np.array([0.0, crotch_y - 0.042, crotch_z + 0.048])),
        ("anatomy_03", "anatomy_02", np.array([0.0, crotch_y - 0.068, crotch_z + 0.070])),
        ("wing_root_l", "spine_03", np.array([0.085, spine3[1] + 0.05, spine3[2] - 0.13])),
        ("wing_mid_l", "wing_root_l", np.array([0.42, spine3[1] + 0.20, spine3[2] - 0.21])),
        ("wing_tip_l", "wing_mid_l", np.array([0.84, spine3[1] + 0.42, spine3[2] - 0.25])),
        ("wing_root_r", "spine_03", np.array([-0.085, spine3[1] + 0.05, spine3[2] - 0.13])),
        ("wing_mid_r", "wing_root_r", np.array([-0.42, spine3[1] + 0.20, spine3[2] - 0.21])),
        ("wing_tip_r", "wing_mid_r", np.array([-0.84, spine3[1] + 0.42, spine3[2] - 0.25])),
        # Hair chains aligned cleanly to Quaternius head & Hair_Long bounds
        ("hair_front_l_1", "head", np.array([0.060, head[1] + 0.11, head[2] + 0.06])),
        ("hair_front_l_2", "hair_front_l_1", np.array([0.080, head[1] + 0.02, head[2] + 0.05])),
        ("hair_front_l_3", "hair_front_l_2", np.array([0.085, head[1] - 0.05, head[2] + 0.03])),
        ("hair_front_r_1", "head", np.array([-0.060, head[1] + 0.11, head[2] + 0.06])),
        ("hair_front_r_2", "hair_front_r_1", np.array([-0.080, head[1] + 0.02, head[2] + 0.05])),
        ("hair_front_r_3", "hair_front_r_2", np.array([-0.085, head[1] - 0.05, head[2] + 0.03])),
        ("hair_side_l_1", "head", np.array([0.100, head[1] + 0.10, head[2] - 0.01])),
        ("hair_side_l_2", "hair_side_l_1", np.array([0.110, head[1] + 0.02, head[2] - 0.02])),
        ("hair_side_l_3", "hair_side_l_2", np.array([0.105, head[1] - 0.05, head[2] - 0.03])),
        ("hair_side_r_1", "head", np.array([-0.100, head[1] + 0.10, head[2] - 0.01])),
        ("hair_side_r_2", "hair_side_r_1", np.array([-0.110, head[1] + 0.02, head[2] - 0.02])),
        ("hair_side_r_3", "hair_side_r_2", np.array([-0.105, head[1] - 0.05, head[2] - 0.03])),
        ("hair_back_1", "head", np.array([0.0, head[1] + 0.12, head[2] - 0.085])),
        ("hair_back_2", "hair_back_1", np.array([0.0, head[1] + 0.04, head[2] - 0.125])),
        ("hair_back_3", "hair_back_2", np.array([0.0, head[1] - 0.02, head[2] - 0.135])),
        ("hair_back_4", "hair_back_3", np.array([0.0, head[1] - 0.06, head[2] - 0.145])),
        # Cloth drape chains
        ("cloth_front_l_1", "pelvis", np.array([0.075, pelvis[1] - 0.02, pelvis[2] + 0.09])),
        ("cloth_front_l_2", "cloth_front_l_1", np.array([0.080, pelvis[1] - 0.14, pelvis[2] + 0.10])),
        ("cloth_front_l_3", "cloth_front_l_2", np.array([0.085, pelvis[1] - 0.26, pelvis[2] + 0.11])),
        ("cloth_front_r_1", "pelvis", np.array([-0.075, pelvis[1] - 0.02, pelvis[2] + 0.09])),
        ("cloth_front_r_2", "cloth_front_r_1", np.array([-0.080, pelvis[1] - 0.14, pelvis[2] + 0.10])),
        ("cloth_front_r_3", "cloth_front_r_2", np.array([-0.085, pelvis[1] - 0.26, pelvis[2] + 0.11])),
        ("cloth_back_l_1", "pelvis", np.array([0.075, pelvis[1] - 0.02, pelvis[2] - 0.09])),
        ("cloth_back_l_2", "cloth_back_l_1", np.array([0.080, pelvis[1] - 0.14, pelvis[2] - 0.10])),
        ("cloth_back_l_3", "cloth_back_l_2", np.array([0.085, pelvis[1] - 0.26, pelvis[2] - 0.11])),
        ("cloth_back_r_1", "pelvis", np.array([-0.075, pelvis[1] - 0.02, pelvis[2] - 0.09])),
        ("cloth_back_r_2", "cloth_back_r_1", np.array([-0.080, pelvis[1] - 0.14, pelvis[2] - 0.10])),
        ("cloth_back_r_3", "cloth_back_r_2", np.array([-0.085, pelvis[1] - 0.26, pelvis[2] - 0.11])),
    ]
    extra_dict = {nm: (pname, wp.astype(np.float64)) for nm, pname, wp in extra_bones}
    wing_off: np.ndarray | None = None
    if is_female and leg_wpos is not None:
        wing_off = np.array([
            0.0,
            spine3[1] - leg_wpos["Chest"][1] + 0.015,
            -0.105 - leg_wpos["WingRoot.L"][2],
        ], dtype=np.float64)
        for old_n, new_n in [
            ("WingRoot.L", "wing_root_l"), ("WingMid.L", "wing_mid_l"), ("WingTip.L", "wing_tip_l"),
            ("WingRoot.R", "wing_root_r"), ("WingMid.R", "wing_mid_r"), ("WingTip.R", "wing_tip_r"),
        ]:
            if old_n in leg_wpos and new_n in extra_dict:
                pname = extra_dict[new_n][0]
                extra_dict[new_n] = (pname, leg_wpos[old_n].astype(np.float64) + wing_off)
    if bone_overrides:
        for nm, wp_ov in bone_overrides.items():
            if nm in extra_dict:
                pname = extra_dict[nm][0]
                extra_dict[nm] = (pname, wp_ov.astype(np.float64))

    for nm, pname, _ in extra_bones:
        _, wp = extra_dict[nm]
        names.append(nm)
        parents.append(pname)
        world_pos[nm] = wp

    name_to_idx = {nm: i for i, nm in enumerate(names)}
    nodes: list[dict[str, Any]] = []
    roots: list[int] = []
    for i, nm in enumerate(names):
        pname = parents[i]
        rest_local = world_pos[nm] - world_pos[pname] if pname else world_pos[nm]
        nodes.append({
            "name": nm,
            "children": [],
            "translation": [round(float(x), 6) for x in rest_local],
        })
    for i, pname in enumerate(parents):
        if pname is not None:
            nodes[name_to_idx[pname]]["children"].append(i)
        else:
            roots.append(i)

    skel_gltf = {
        "asset": {"version": "2.0", "generator": "oasis-quaternius-skel"},
        "scene": 0,
        "scenes": [{"nodes": roots}],
        "nodes": nodes,
        "skins": [{"name": "OasisHumanoid", "joints": list(range(len(names)))}],
        "extras": {
            "retarget_aliases": build_retarget_aliases(),
            "sockets": build_default_sockets(),
        },
    }
    return {
        "names": names,
        "parents": parents,
        "world_pos": world_pos,
        "name_to_idx": name_to_idx,
        "nodes": nodes,
        "glb": pack_glb(skel_gltf, b""),
        "landmarks": {
            "chest_z": chest_z,
            "chest_y": chest_y,
            "glute_z": glute_z,
            "belly_z": belly_z,
            "crotch_y": crotch_y,
            "crotch_z": crotch_z,
        },
        "src_gltf": gltf,
        "src_binb": binb,
        "wing_off": wing_off.astype(np.float32) if wing_off is not None else None,
    }


# ---------------------------------------------------------------------------
# Jiggle Skin-Weight Painting & Laplacian Bodyslide Morphs
# ---------------------------------------------------------------------------

def build_adjacency(nv: int, indices: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    tris = indices.reshape(-1, 3)
    edges = np.vstack([
        tris[:, [0, 1]], tris[:, [1, 0]],
        tris[:, [1, 2]], tris[:, [2, 1]],
        tris[:, [2, 0]], tris[:, [0, 2]],
    ])
    return edges[:, 0], edges[:, 1]


def laplacian_smooth_deltas(deltas: np.ndarray, indices: np.ndarray, mask_pin_zero: np.ndarray, iters: int = 8) -> np.ndarray:
    u, v = build_adjacency(len(deltas), indices)
    deg = np.bincount(u, minlength=len(deltas)).astype(np.float32)
    deg = np.maximum(deg, 1.0)[:, None]
    out = deltas.copy()
    for _ in range(iters):
        acc = np.zeros_like(out)
        np.add.at(acc, u, out[v])
        avg = acc / deg
        out = 0.52 * out + 0.48 * avg
        out[mask_pin_zero] = 0.0
    return out


def inject_bone_weight(joints: np.ndarray, weights: np.ndarray, vert_mask: np.ndarray, alpha: np.ndarray, joint_idx: int) -> None:
    """Blend `alpha` of `joint_idx` into vertices matching `vert_mask`."""
    idx_list = np.where(vert_mask & (alpha > 0.015))[0]
    for vi in idx_list:
        a = float(alpha[vi])
        w = weights[vi].copy()
        j = joints[vi].copy()
        # If bone already assigned, boost it
        existing = np.where(j == joint_idx)[0]
        if len(existing):
            slot = int(existing[0])
            other = [k for k in range(4) if k != slot]
            w[other] *= max(0.0, 1.0 - a)
            w[slot] = max(w[slot], a)
        else:
            slot = int(np.argmin(w))
            other = [k for k in range(4) if k != slot]
            w[other] *= max(0.0, 1.0 - a)
            j[slot] = joint_idx
            w[slot] = a
        s = float(np.sum(w))
        if s > 1e-6:
            w /= s
        joints[vi] = j
        weights[vi] = w


def paint_jiggle_weights(pos: np.ndarray, joints: np.ndarray, weights: np.ndarray, skel: dict[str, Any], is_female: bool) -> tuple[np.ndarray, np.ndarray]:
    j_out = joints.copy()
    w_out = weights.astype(np.float32).copy()
    wp = skel["world_pos"]
    n2i = skel["name_to_idx"]

    def paint_ellipsoid(bname: str, center: np.ndarray, radii: np.ndarray, peak: float, front_only: bool | None = None) -> None:
        d = (pos - center[None, :]) / radii[None, :]
        r2 = np.sum(d * d, axis=1)
        m = r2 < 1.0
        if front_only is True:
            m &= pos[:, 2] > (center[2] - radii[2] * 0.65)
        elif front_only is False:
            m &= pos[:, 2] < (center[2] + radii[2] * 0.65)
        # Do not leak onto arms
        m &= np.abs(pos[:, 0]) < 0.21
        alpha = np.where(m, ((1.0 - np.clip(r2, 0.0, 1.0)) ** 2) * peak, 0.0).astype(np.float32)
        inject_bone_weight(j_out, w_out, m, alpha, n2i[bname])

    # Breasts / Pecs
    b_peak = 0.78 if is_female else 0.36
    b_rad = np.array([0.088, 0.090, 0.085]) if is_female else np.array([0.095, 0.075, 0.065])
    paint_ellipsoid("breast_l", wp["breast_l"], b_rad, b_peak, front_only=True)
    paint_ellipsoid("breast_r", wp["breast_r"], b_rad, b_peak, front_only=True)

    # Glutes
    g_peak = 0.72 if is_female else 0.48
    g_rad = np.array([0.105, 0.115, 0.100])
    paint_ellipsoid("glute_l", wp["glute_l"], g_rad, g_peak, front_only=False)
    paint_ellipsoid("glute_r", wp["glute_r"], g_rad, g_peak, front_only=False)

    # Belly
    bel_peak = 0.56 if is_female else 0.40
    paint_ellipsoid("belly", wp["belly"], np.array([0.135, 0.115, 0.095]), bel_peak, front_only=True)

    # Thighs (soft fat/muscle volume)
    th_peak = 0.48 if is_female else 0.32
    paint_ellipsoid("thigh_soft_l", wp["thigh_soft_l"], np.array([0.095, 0.165, 0.095]), th_peak)
    paint_ellipsoid("thigh_soft_r", wp["thigh_soft_r"], np.array([0.095, 0.165, 0.095]), th_peak)

    return j_out, w_out


def sculpt_body_morphs(
    pos: np.ndarray,
    norm: np.ndarray,
    indices: np.ndarray,
    skel: dict[str, Any],
    is_female: bool,
) -> tuple[list[tuple[str, np.ndarray]], dict[str, np.ndarray]]:
    """Sculpt 6 smooth Bodyslide shape keys using Laplacian-smoothed anatomical fields."""
    wp = skel["world_pos"]
    n = len(pos)
    pin_zero = (pos[:, 1] > 1.48) | (pos[:, 1] < 0.08) | (np.abs(pos[:, 0]) > 0.32)

    def gauss_region(center: np.ndarray, radii: np.ndarray) -> np.ndarray:
        d = (pos - center[None, :]) / radii[None, :]
        r2 = np.sum(d * d, axis=1)
        return np.exp(-2.2 * np.clip(r2, 0.0, 5.0))[:, None]

    # Precompute smooth anatomical masks
    limb_torso = ((pos[:, 1] >= 0.72) & (pos[:, 1] <= 1.46) & (np.abs(pos[:, 0]) < 0.24)).astype(np.float32)[:, None]
    y_waist = np.exp(-((pos[:, 1] - 1.12) / 0.10) ** 2)[:, None] * limb_torso
    y_hip = np.exp(-((pos[:, 1] - 0.92) / 0.14) ** 2)[:, None] * limb_torso
    y_chest = np.exp(-((pos[:, 1] - 1.32) / 0.13) ** 2)[:, None] * limb_torso
    y_thighs = (np.exp(-((pos[:, 1] - 0.68) / 0.18) ** 2) * (np.abs(pos[:, 0]) < 0.22))[:, None]
    y_calves = (np.exp(-((pos[:, 1] - 0.35) / 0.14) ** 2) * (np.abs(pos[:, 0]) < 0.22))[:, None]
    y_sh = (np.exp(-((pos[:, 1] - 1.41) / 0.09) ** 2) * (np.abs(pos[:, 0]) > 0.12) * (np.abs(pos[:, 0]) < 0.32))[:, None]

    g_breast_l = gauss_region(wp["breast_l"] + [0.0, 0.0, 0.02], np.array([0.085, 0.085, 0.080])) * (pos[:, 2:3] > 0.01)
    g_breast_r = gauss_region(wp["breast_r"] + [0.0, 0.0, 0.02], np.array([0.085, 0.085, 0.080])) * (pos[:, 2:3] > 0.01)
    g_breasts = g_breast_l + g_breast_r
    g_glutes = (
        gauss_region(wp["glute_l"] + [0.0, 0.0, -0.02], np.array([0.095, 0.110, 0.095]))
        + gauss_region(wp["glute_r"] + [0.0, 0.0, -0.02], np.array([0.095, 0.110, 0.095]))
    ) * (pos[:, 2:3] < -0.03)
    g_belly = gauss_region(wp["belly"] + [0.0, 0.0, 0.015], np.array([0.130, 0.110, 0.095])) * (pos[:, 2:3] > 0.0)

    # Radial horizontal direction away from midline spine
    rad_xz = np.column_stack([pos[:, 0], np.zeros(n), pos[:, 2] - wp["pelvis"][2]])
    rad_len = np.maximum(np.linalg.norm(rad_xz, axis=1, keepdims=True), 1e-4)
    rad_dir = rad_xz / rad_len
    lat_sign = np.sign(pos[:, 0:1])

    def build_key(
        waist_xz: float = 0.0,
        hip_xz: float = 0.0,
        chest_xz: float = 0.0,
        breast_proj: float = 0.0,
        glute_proj: float = 0.0,
        belly_proj: float = 0.0,
        thigh_xz: float = 0.0,
        calf_xz: float = 0.0,
        shoulder_out: float = 0.0,
    ) -> np.ndarray:
        dp = np.zeros_like(pos, dtype=np.float32)
        dp += y_waist * rad_dir * waist_xz
        dp += y_hip * rad_dir * hip_xz
        dp += y_chest * rad_dir * chest_xz
        dp += g_breasts * np.array([[0.0, -0.008 * max(0.0, breast_proj), 1.0]], dtype=np.float32) * breast_proj
        dp += g_breasts * rad_dir * (abs(breast_proj) * 0.25 if breast_proj > 0 else breast_proj * 0.2)
        dp += g_glutes * np.array([[0.0, 0.0, -1.0]], dtype=np.float32) * glute_proj
        dp += g_belly * np.array([[0.0, -0.006 * max(0.0, belly_proj), 1.0]], dtype=np.float32) * belly_proj
        # Thighs & calves radially around each leg center (+/- 0.11 X)
        leg_cx = np.where(pos[:, 0:1] >= 0, wp["thigh_l"][0], wp["thigh_r"][0])
        leg_rad = np.column_stack([pos[:, 0:1] - leg_cx, np.zeros((n, 1)), pos[:, 2:3] - wp["pelvis"][2]])
        leg_rad /= np.maximum(np.linalg.norm(leg_rad, axis=1, keepdims=True), 1e-4)
        dp += y_thighs * leg_rad * thigh_xz
        dp += y_calves * leg_rad * calf_xz
        dp += y_sh * np.column_stack([lat_sign, np.full((n, 1), 0.35), np.zeros((n, 1))]) * shoulder_out
        dp[pin_zero] = 0.0
        return laplacian_smooth_deltas(dp, indices, pin_zero, iters=9).astype(np.float32)

    if is_female:
        specs = [
            ("Petite", dict(waist_xz=-0.018, hip_xz=-0.020, chest_xz=-0.016, breast_proj=-0.018, glute_proj=-0.018, belly_proj=-0.010, thigh_xz=-0.016, calf_xz=-0.008, shoulder_out=-0.010)),
            ("Regular", dict(waist_xz=-0.004, hip_xz=0.004, chest_xz=0.002, breast_proj=0.008, glute_proj=0.008, belly_proj=0.002, thigh_xz=0.004, calf_xz=0.002, shoulder_out=0.000)),
            ("Athletic", dict(waist_xz=-0.016, hip_xz=0.012, chest_xz=0.014, breast_proj=0.014, glute_proj=0.024, belly_proj=-0.008, thigh_xz=0.016, calf_xz=0.010, shoulder_out=0.018)),
            ("Chubby", dict(waist_xz=0.036, hip_xz=0.038, chest_xz=0.026, breast_proj=0.024, glute_proj=0.030, belly_proj=0.042, thigh_xz=0.030, calf_xz=0.014, shoulder_out=0.010)),
            ("Lusty", dict(waist_xz=-0.020, hip_xz=0.028, chest_xz=0.018, breast_proj=0.036, glute_proj=0.034, belly_proj=0.004, thigh_xz=0.022, calf_xz=0.008, shoulder_out=0.008)),
            ("Luscious", dict(waist_xz=-0.014, hip_xz=0.044, chest_xz=0.028, breast_proj=0.056, glute_proj=0.052, belly_proj=0.012, thigh_xz=0.034, calf_xz=0.012, shoulder_out=0.012)),
        ]
    else:
        specs = [
            ("Small", dict(waist_xz=-0.016, hip_xz=-0.016, chest_xz=-0.020, breast_proj=-0.012, glute_proj=-0.012, belly_proj=-0.010, thigh_xz=-0.016, calf_xz=-0.008, shoulder_out=-0.016)),
            ("Regular", dict(waist_xz=0.000, hip_xz=0.004, chest_xz=0.006, breast_proj=0.006, glute_proj=0.006, belly_proj=0.004, thigh_xz=0.006, calf_xz=0.004, shoulder_out=0.006)),
            ("Muscular", dict(waist_xz=-0.014, hip_xz=0.014, chest_xz=0.028, breast_proj=0.024, glute_proj=0.020, belly_proj=-0.004, thigh_xz=0.024, calf_xz=0.014, shoulder_out=0.032)),
            ("Large", dict(waist_xz=0.042, hip_xz=0.036, chest_xz=0.034, breast_proj=0.022, glute_proj=0.028, belly_proj=0.048, thigh_xz=0.032, calf_xz=0.016, shoulder_out=0.022)),
            ("Toned", dict(waist_xz=-0.018, hip_xz=0.010, chest_xz=0.022, breast_proj=0.018, glute_proj=0.016, belly_proj=-0.008, thigh_xz=0.016, calf_xz=0.010, shoulder_out=0.022)),
            ("Heroic", dict(waist_xz=-0.012, hip_xz=0.022, chest_xz=0.044, breast_proj=0.036, glute_proj=0.026, belly_proj=0.004, thigh_xz=0.034, calf_xz=0.018, shoulder_out=0.044)),
        ]

    morphs = [(kname, build_key(**kw)) for kname, kw in specs]
    # Also compute belly/crotch Z offsets per morph key for male genitals sync
    crotch_z_shifts = {}
    if not is_female:
        crotch_mask = (pos[:, 1] > 0.84) & (pos[:, 1] < 0.94) & (np.abs(pos[:, 0]) < 0.05) & (pos[:, 2] > 0.02)
        for kname, dp in morphs:
            shift = dp[crotch_mask].mean(axis=0) if np.any(crotch_mask) else np.zeros(3, dtype=np.float32)
            crotch_z_shifts[kname] = shift.astype(np.float32)
    return morphs, crotch_z_shifts


# ---------------------------------------------------------------------------
# Backup & Secondary Attachments (Male Genitals, Sebile Ears & Wings, Hair)
# ---------------------------------------------------------------------------

def ensure_backups() -> None:
    if BACKUP_DIR.is_dir():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    for rel, src in [
        ("skeleton.glb", CORE_DIR / "meshes" / "actors" / "humanoid" / "skeleton.glb"),
        ("male_genitals.glb", CORE_DIR / "meshes" / "actors" / "humanoid" / "male_genitals.glb"),
        ("ears.glb", SANCTUARY_PKG_DIR / "meshes" / "actors" / "edited" / "actor_sebile" / "ears.glb"),
        ("wings.glb", SANCTUARY_PKG_DIR / "meshes" / "actors" / "edited" / "actor_sebile" / "wings.glb"),
    ]:
        if src.is_file():
            shutil.copy2(src, BACKUP_DIR / rel)


def remap_legacy_attachment_glb(
    backup_glb_path: Path,
    legacy_skel: dict[str, Any],
    new_skel: dict[str, Any],
    bone_map: dict[str, str],
    mesh_name: str,
    world_offset: np.ndarray,
    extra_morph_deltas: list[tuple[str, np.ndarray]] | None = None,
) -> bytes:
    """Reposition and remap joint indices of an existing Oasis rigged attachment GLB onto the new skeleton."""
    gltf, binb = load_gltf_or_glb(backup_glb_path)
    prim = gltf["meshes"][0]["primitives"][0]
    attrs = prim["attributes"]
    pos = read_accessor(gltf, binb, attrs["POSITION"]).astype(np.float32) + world_offset[None, :].astype(np.float32)
    norm = read_accessor(gltf, binb, attrs["NORMAL"]).astype(np.float32)
    uv = read_accessor(gltf, binb, attrs["TEXCOORD_0"]).astype(np.float32) if "TEXCOORD_0" in attrs else np.zeros((len(pos), 2), dtype=np.float32)
    tan = read_accessor(gltf, binb, attrs["TANGENT"]).astype(np.float32) if "TANGENT" in attrs else None
    jnt = read_accessor(gltf, binb, attrs["JOINTS_0"]).astype(np.int32)
    wgt = read_accessor(gltf, binb, attrs["WEIGHTS_0"]).astype(np.float32)
    idx = read_accessor(gltf, binb, prim["indices"]).astype(np.uint32)

    old_names = [n["name"] for n in legacy_skel["nodes"] if "name" in n]
    new_n2i = new_skel["name_to_idx"]
    remapped_j = np.zeros_like(jnt, dtype=np.uint16)
    for k in range(len(jnt)):
        for slot in range(4):
            oj = int(jnt[k, slot])
            if 0 <= oj < len(old_names):
                oname = old_names[oj]
                mapped = bone_map.get(oname) or new_skel["name_to_idx"].get(oname)
                if isinstance(mapped, str):
                    nj = new_n2i[mapped]
                elif isinstance(mapped, int):
                    nj = mapped
                else:
                    nj = 0
                remapped_j[k, slot] = nj

    morphs = extra_morph_deltas or []
    return build_mesh_glb(mesh_name, pos, norm, uv, remapped_j, wgt, idx, new_skel["nodes"], morph_targets=morphs, tangents=tan)


def convert_character_pack(
    char_gltf_path: Path,
    skel: dict[str, Any],
    is_female: bool,
    prefix: str,
    out_dir: Path,
) -> dict[str, np.ndarray]:
    gltf, binb = load_gltf_or_glb(char_gltf_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Identify the 3 meshes by name / count: Eyebrows, Eyes, Body (largest)
    sorted_meshes = sorted(gltf["meshes"], key=lambda m: gltf["accessors"][m["primitives"][0]["attributes"]["POSITION"]]["count"])
    brows_or_eyes = sorted_meshes[:2]
    body_mesh = sorted_meshes[2]
    # Distinguish Eyes vs Eyebrows by X width or material name
    mat_names = [m.get("name", "") for m in gltf.get("materials", [])]
    eyes_m = None
    brows_m = None
    for m in brows_or_eyes:
        mat_idx = m["primitives"][0].get("material", -1)
        mname = mat_names[mat_idx] if 0 <= mat_idx < len(mat_names) else m.get("name", "")
        if "eye" in mname.lower() and "brow" not in mname.lower():
            eyes_m = m
        else:
            brows_m = m
    if eyes_m is None or brows_m is None:
        eyes_m, brows_m = brows_or_eyes[0], brows_or_eyes[1]

    def extract_mesh_arrays(m: dict[str, Any]):
        prim = m["primitives"][0]
        attrs = prim["attributes"]
        pos = read_accessor(gltf, binb, attrs["POSITION"]).astype(np.float32)
        norm = read_accessor(gltf, binb, attrs["NORMAL"]).astype(np.float32)
        uv = read_accessor(gltf, binb, attrs["TEXCOORD_0"]).astype(np.float32)
        jnt = read_accessor(gltf, binb, attrs["JOINTS_0"]).astype(np.uint16)
        wgt = read_accessor(gltf, binb, attrs["WEIGHTS_0"]).astype(np.float32)
        idx = read_accessor(gltf, binb, prim["indices"]).astype(np.uint32)
        return pos, norm, uv, jnt, wgt, idx

    for slot, m in [("brows", brows_m), ("eyes", eyes_m)]:
        p, n, u, j, w, ix = extract_mesh_arrays(m)
        glb = build_mesh_glb(f"{prefix}_{slot}", p, n, u, j, w, ix, skel["nodes"])
        (out_dir / f"{prefix}_{slot}.glb").write_bytes(glb)

    bp, bn, bu, bj, bw, bix = extract_mesh_arrays(body_mesh)
    pj, pw = paint_jiggle_weights(bp, bj, bw, skel, is_female=is_female)
    morphs, extra_shifts = sculpt_body_morphs(bp, bn, bix, skel, is_female=is_female)
    body_glb = build_mesh_glb(f"{prefix}_body", bp, bn, bu, pj, pw, bix, skel["nodes"], morph_targets=morphs)
    (out_dir / f"{prefix}_body.glb").write_bytes(body_glb)
    print(f"Converted {prefix}_body.glb: {len(bp)} verts, {len(bix)//3} tris, morphs={[m[0] for m in morphs]}")
    return extra_shifts


def convert_hair_gltf(
    gltf_path: Path,
    skel: dict[str, Any],
    out_glb_path: Path,
    paint_xpbd_hair: bool = False,
) -> None:
    gltf, binb = load_gltf_or_glb(gltf_path)
    prim = gltf["meshes"][0]["primitives"][0]
    attrs = prim["attributes"]
    pos = read_accessor(gltf, binb, attrs["POSITION"]).astype(np.float32)
    norm = read_accessor(gltf, binb, attrs["NORMAL"]).astype(np.float32)
    uv = read_accessor(gltf, binb, attrs["TEXCOORD_0"]).astype(np.float32) if "TEXCOORD_0" in attrs else np.zeros((len(pos), 2), dtype=np.float32)
    idx = read_accessor(gltf, binb, prim["indices"]).astype(np.uint32)

    head_i = skel["name_to_idx"]["head"]
    jnt = np.zeros((len(pos), 4), dtype=np.uint16)
    jnt[:, 0] = head_i
    wgt = np.zeros((len(pos), 4), dtype=np.float32)
    wgt[:, 0] = 1.0

    if paint_xpbd_hair:
        # Blend lower flowing strands onto XPBD hair_front/side/back chains while keeping scalp on `head`
        wp = skel["world_pos"]
        n2i = skel["name_to_idx"]
        head_y = float(wp["head"][1])
        chains = [
            ("hair_front_l", ["hair_front_l_1", "hair_front_l_2", "hair_front_l_3"]),
            ("hair_front_r", ["hair_front_r_1", "hair_front_r_2", "hair_front_r_3"]),
            ("hair_side_l", ["hair_side_l_1", "hair_side_l_2", "hair_side_l_3"]),
            ("hair_side_r", ["hair_side_r_1", "hair_side_r_2", "hair_side_r_3"]),
            ("hair_back", ["hair_back_1", "hair_back_2", "hair_back_3", "hair_back_4"]),
        ]
        chain_pts = []
        for _, bones in chains:
            for b in bones:
                chain_pts.append((n2i[b], wp[b]))
        for vi in range(len(pos)):
            p = pos[vi]
            if p[1] > head_y + 0.08:
                continue  # Scalp anchored to rigid head
            flex = np.clip((head_y + 0.08 - p[1]) / 0.14, 0.0, 0.85)
            if flex < 0.05:
                continue
            best_bi, best_d = head_i, 9e9
            for bi, bp in chain_pts:
                d = float(np.linalg.norm(p - bp))
                if d < best_d:
                    best_bi, best_d = bi, d
            if best_bi != head_i:
                jnt[vi, 1] = best_bi
                wgt[vi, 0] = 1.0 - flex
                wgt[vi, 1] = flex

    glb = build_mesh_glb(out_glb_path.stem, pos, norm, uv, jnt, wgt, idx, skel["nodes"])
    out_glb_path.write_bytes(glb)


# ---------------------------------------------------------------------------
# Textures
# ---------------------------------------------------------------------------

def copy_and_pack_textures(out_tex_dir: Path) -> None:
    out_tex_dir.mkdir(parents=True, exist_ok=True)
    for src_p, dst_p in [
        (TEX_DIR / "T_Superhero_Male_Ligh.png", out_tex_dir / "male_skin_albedo.png"),
        (TEX_DIR / "T_Superhero_Female_Light_BaseColor.png", out_tex_dir / "female_skin_albedo.png"),
    ]:
        im_arr = np.array(Image.open(src_p).convert("RGB"), dtype=np.float32)
        mean_rgb = np.maximum(im_arr.mean(axis=(0, 1)), 1.0)
        norm_arr = np.clip((im_arr / mean_rgb[None, None, :]) * 228.0, 0.0, 255.0).astype(np.uint8)
        Image.fromarray(norm_arr, mode="RGB").save(dst_p)
    shutil.copy2(TEX_DIR / "T_Superhero_Male_Normal.png", out_tex_dir / "male_skin_normal.png")
    shutil.copy2(TEX_DIR / "T_Superhero_Female_Normal.png", out_tex_dir / "female_skin_normal.png")
    shutil.copy2(TEX_DIR / "T_Eye_Brown.png", out_tex_dir / "eye_brown_d.png")
    shutil.copy2(TEX_DIR / "T_Eye_Normal.png", out_tex_dir / "eye_normal.png")
    shutil.copy2(HAIR_TEX_DIR / "T_Hair_1_BaseColor.png", out_tex_dir / "hair_1_d.png")
    shutil.copy2(HAIR_TEX_DIR / "T_Hair_1_Normal.png", out_tex_dir / "hair_1_n.png")
    shutil.copy2(HAIR_TEX_DIR / "T_Hair_2_BaseColor.png", out_tex_dir / "hair_2_d.png")
    shutil.copy2(HAIR_TEX_DIR / "T_Hair_2_Normal.png", out_tex_dir / "hair_2_n.png")

    for r_src, sss_const, dst_name in [
        (TEX_DIR / "T_Superhero_Male_Roughness.png", 165, "male_skin_sss.png"),
        (TEX_DIR / "T_Superhero_Female_Roughness.png", 185, "female_skin_sss.png"),
    ]:
        r_im = Image.open(r_src).convert("L")
        arr_g = np.array(r_im, dtype=np.uint8)
        arr_rgb = np.zeros((arr_g.shape[0], arr_g.shape[1], 3), dtype=np.uint8)
        arr_rgb[:, :, 0] = sss_const  # R = subsurface
        arr_rgb[:, :, 1] = arr_g      # G = roughness
        arr_rgb[:, :, 2] = 240        # B = AO
        Image.fromarray(arr_rgb, mode="RGB").save(out_tex_dir / dst_name)

    # Synthesize Quaternius-UV violet iris + emissive maps for Sebile
    eye_rgb = np.array(Image.open(TEX_DIR / "T_Eye_Brown.png").convert("RGB"), dtype=np.float32)
    sat = eye_rgb.max(axis=2) - eye_rgb.min(axis=2)
    mean = eye_rgb.mean(axis=2)
    mx = eye_rgb.max(axis=2)
    iris_mask = (sat > 18.0) & (mean > 15.0) & (mx < 235.0)
    luma = 0.299 * eye_rgb[:, :, 0] + 0.587 * eye_rgb[:, :, 1] + 0.114 * eye_rgb[:, :, 2]
    violet_rgb = eye_rgb.copy()
    violet_rgb[iris_mask, 0] = np.clip(luma[iris_mask] * 0.78 + 38.0, 0.0, 255.0)
    violet_rgb[iris_mask, 1] = np.clip(luma[iris_mask] * 0.34 + 10.0, 0.0, 255.0)
    violet_rgb[iris_mask, 2] = np.clip(luma[iris_mask] * 1.15 + 65.0, 0.0, 255.0)
    Image.fromarray(violet_rgb.astype(np.uint8), mode="RGB").save(out_tex_dir / "eye_violet_d.png")

    eye_emissive = np.zeros_like(eye_rgb, dtype=np.uint8)
    eye_emissive[iris_mask] = np.array([95, 42, 145], dtype=np.uint8)
    Image.fromarray(eye_emissive, mode="RGB").save(out_tex_dir / "eye_violet_e.png")


# ---------------------------------------------------------------------------
# UAL1 / UAL2 Animation Extraction & Identity-Rest Conversion
# ---------------------------------------------------------------------------

def load_ual_source(glb_path: Path) -> dict[str, Any]:
    gltf, binb = load_gltf_or_glb(glb_path)
    nodes = gltf["nodes"]
    joints = gltf["skins"][0]["joints"]
    ibm = read_accessor(gltf, binb, gltf["skins"][0]["inverseBindMatrices"])

    node_parent: dict[int, int] = {}
    for pi, n in enumerate(nodes):
        for ci in n.get("children", []):
            node_parent[ci] = pi

    bind_world_q: dict[int, np.ndarray] = {}
    bind_world_p: dict[int, np.ndarray] = {}
    rest_local_t: dict[int, np.ndarray] = {}
    rest_local_q: dict[int, np.ndarray] = {}
    for ji, ni in enumerate(joints):
        m_bind = np.linalg.inv(ibm[ji].T)
        bind_world_p[ni] = m_bind[:3, 3].copy()
        bind_world_q[ni] = mat3_to_q(m_bind[:3, :3])
    for ni, n in enumerate(nodes):
        rest_local_t[ni] = np.array(n.get("translation", [0.0, 0.0, 0.0]), dtype=np.float64)
        rest_local_q[ni] = q_norm(np.array(n.get("rotation", [0.0, 0.0, 0.0, 1.0]), dtype=np.float64))

    def canon(raw: str) -> str:
        return "head" if raw == "Head" else raw

    clips: dict[str, Any] = {}
    for anim in gltf.get("animations", []):
        cname = anim.get("name") or ""
        node_rot: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        node_pos: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        dur = 0.0
        for ch in anim["channels"]:
            ni = ch["target"]["node"]
            path = ch["target"]["path"]
            samp = anim["samplers"][ch["sampler"]]
            times = read_accessor(gltf, binb, samp["input"]).astype(np.float64)
            if len(times):
                dur = max(dur, float(times[-1]))
            vals = read_accessor(gltf, binb, samp["output"]).astype(np.float64)
            if path == "rotation":
                node_rot[ni] = (times, vals)
            elif path == "translation":
                node_pos[ni] = (times, vals)
        clips[cname] = {
            "name": cname,
            "duration_s": max(0.05, dur),
            "node_rot": node_rot,
            "node_pos": node_pos,
        }

    return {
        "nodes": nodes,
        "joints": joints,
        "node_parent": node_parent,
        "bind_world_q": bind_world_q,
        "bind_world_p": bind_world_p,
        "rest_local_t": rest_local_t,
        "rest_local_q": rest_local_q,
        "canon": canon,
        "clips": clips,
    }


def sample_track_vec(times: np.ndarray, vals: np.ndarray, t: float, is_quat: bool) -> np.ndarray:
    if len(times) == 1 or t <= times[0]:
        return q_norm(vals[0]) if is_quat else vals[0]
    if t >= times[-1]:
        return q_norm(vals[-1]) if is_quat else vals[-1]
    idx = int(np.searchsorted(times, t, side="right")) - 1
    idx = max(0, min(len(times) - 2, idx))
    span = max(1e-6, times[idx + 1] - times[idx])
    a = (t - times[idx]) / span
    if is_quat:
        return q_slerp(vals[idx], vals[idx + 1], a)
    return vals[idx] + a * (vals[idx + 1] - vals[idx])


def extract_oasis_clip(
    ual: dict[str, Any],
    clip_name: str,
    oasis_skel: dict[str, Any],
    fps: float = 30.0,
    mirror_lr: bool = False,
    upper_body_mode: str | None = None,  # None | 'all_upper' | 'right_arm_chest' | 'left_arm_chest'
    strip_root_xz: bool = True,
    t_slice: tuple[float, float] | None = None,
    time_scale: float = 1.0,
) -> tuple[float, dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]]]:
    """Convert one UAL clip into exact Oasis identity-rest bone tracks (times, quats, pos_abs_or_None)."""
    clip = ual["clips"][clip_name]
    raw_dur = clip["duration_s"]
    t0, t1 = t_slice if t_slice is not None else (0.0, raw_dur)
    t1 = min(raw_dur, t1)
    span = max(0.05, t1 - t0)
    n_frames = max(3, int(round(span * fps)) + 1)
    src_times = np.linspace(t0, t1, n_frames, dtype=np.float64)
    out_times = np.linspace(0.0, span * time_scale, n_frames, dtype=np.float32)

    nodes = ual["nodes"]
    joints = ual["joints"]
    node_parent = ual["node_parent"]
    bind_world_q = ual["bind_world_q"]
    bind_world_p = ual["bind_world_p"]
    rest_local_t = ual["rest_local_t"]
    rest_local_q = ual["rest_local_q"]
    canon = ual["canon"]

    # Build ordered FK joint list starting above `root` (including scene parent chain if any)
    joint_set = set(joints)
    name_to_node = {canon(nodes[ni]["name"]): ni for ni in joints}
    skel_parents = oasis_skel["parents"]
    skel_names = oasis_skel["names"]
    skel_n2i = oasis_skel["name_to_idx"]
    oasis_rest_local = {
        nm: (oasis_skel["world_pos"][nm] - oasis_skel["world_pos"][skel_parents[skel_n2i[nm]]])
        if skel_parents[skel_n2i[nm]]
        else oasis_skel["world_pos"][nm]
        for nm in skel_names[:len(joints)]
    }

    def allow_bone(bname: str) -> bool:
        if upper_body_mode is None:
            return True
        if upper_body_mode == "all_upper":
            return bname in (
                "spine_01", "spine_02", "spine_03", "neck_01", "head",
                "clavicle_l", "upperarm_l", "lowerarm_l", "hand_l",
                "clavicle_r", "upperarm_r", "lowerarm_r", "hand_r",
            ) or bname.endswith(("_l", "_r")) and not bname.startswith(("thigh_", "calf_", "foot_", "ball_"))
        if upper_body_mode == "right_arm_chest":
            return bname in ("spine_02", "spine_03", "clavicle_r", "upperarm_r", "lowerarm_r", "hand_r") or (
                bname.endswith("_r") and not bname.startswith(("thigh_", "calf_", "foot_", "ball_"))
            )
        if upper_body_mode == "left_arm_chest":
            return bname in ("spine_02", "spine_03", "clavicle_l", "upperarm_l", "lowerarm_l", "hand_l") or (
                bname.endswith("_l") and not bname.startswith(("thigh_", "calf_", "foot_", "ball_"))
            )
        return True

    def swap_lr(nm: str) -> str:
        if nm.endswith("_l"):
            return nm[:-2] + "_r"
        if nm.endswith("_r"):
            return nm[:-2] + "_l"
        return nm

    # Precompute ancestor chain above root in UAL scene (e.g. `Armature` parent of `root`)
    root_ni = name_to_node["root"]
    pre_root_chain = []
    cur = node_parent.get(root_ni)
    while cur is not None:
        pre_root_chain.append(cur)
        cur = node_parent.get(cur)
    pre_root_chain.reverse()

    track_quats: dict[str, list[np.ndarray]] = defaultdict(list)
    track_pos: dict[str, list[np.ndarray]] = defaultdict(list)

    for tf in src_times:
        # Evaluate world (pos, quat) for every joint in UAL
        w_p: dict[int, np.ndarray] = {}
        w_q: dict[int, np.ndarray] = {}
        pre_p = np.zeros(3, dtype=np.float64)
        pre_q = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
        for ni in pre_root_chain:
            lt = sample_track_vec(*clip["node_pos"][ni], tf, False) if ni in clip["node_pos"] else rest_local_t[ni]
            lq = sample_track_vec(*clip["node_rot"][ni], tf, True) if ni in clip["node_rot"] else rest_local_q[ni]
            pre_p = pre_p + q_rot_vec(pre_q, lt)
            pre_q = q_norm(q_mul(pre_q, lq))

        for ni in joints:
            lt = sample_track_vec(*clip["node_pos"][ni], tf, False) if ni in clip["node_pos"] else rest_local_t[ni]
            lq = sample_track_vec(*clip["node_rot"][ni], tf, True) if ni in clip["node_rot"] else rest_local_q[ni]
            pi = node_parent.get(ni)
            if pi in w_q:
                pq, pp = w_q[pi], w_p[pi]
            else:
                pq, pp = pre_q, pre_p
            w_p[ni] = pp + q_rot_vec(pq, lt)
            w_q[ni] = q_norm(q_mul(pq, lq))

        # World delta rotation on Oasis rig: W_oasis(ni) = Q_anim_world(ni) * conj(Q_bind_anim(ni))
        w_oasis: dict[str, np.ndarray] = {}
        for ji, ni in enumerate(joints):
            nm = canon(nodes[ni]["name"])
            w_oasis[nm] = q_norm(q_mul(w_q[ni], q_conj(bind_world_q[ni])))

        # Freeze root node transform & extract vertical pelvis translation delta
        for nm in skel_names[:len(joints)]:
            if nm == "root":
                q_loc = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
                p_abs = None
            else:
                pname = skel_parents[skel_n2i[nm]]
                if pname == "root" or pname is None:
                    q_loc = w_oasis[nm]
                else:
                    q_loc = q_norm(q_mul(q_conj(w_oasis[pname]), w_oasis[nm]))
                p_abs = None
                if nm == "pelvis" and upper_body_mode is None:
                    p_off = w_p[name_to_node["pelvis"]] - bind_world_p[name_to_node["pelvis"]]
                    if strip_root_xz:
                        p_off = np.array([0.0, p_off[1], 0.0], dtype=np.float64)
                    p_abs = oasis_rest_local["pelvis"] + p_off
            dst_nm = swap_lr(nm) if mirror_lr else nm
            if not allow_bone(dst_nm):
                continue
            if mirror_lr:
                q_loc = np.array([q_loc[0], -q_loc[1], -q_loc[2], q_loc[3]], dtype=np.float64)
                if p_abs is not None:
                    delta = p_abs - oasis_rest_local[dst_nm]
                    p_abs = oasis_rest_local[dst_nm] + np.array([-delta[0], delta[1], delta[2]])
            track_quats[dst_nm].append(q_loc)
            if p_abs is not None:
                track_pos[dst_nm].append(p_abs)

    out_tracks: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]] = {}
    for nm, qlist in track_quats.items():
        q_arr = np.array(qlist, dtype=np.float32)
        # Enforce shortest-hemisphere quaternion continuity along time
        for i in range(1, len(q_arr)):
            if float(np.dot(q_arr[i - 1], q_arr[i])) < 0.0:
                q_arr[i] = -q_arr[i]
        # Skip tracks that remain near identity everywhere AND have no translation offset
        max_angle = float(np.max(np.arccos(np.clip(np.abs(q_arr[:, 3]), 0.0, 1.0)) * 2.0))
        p_arr = np.array(track_pos[nm], dtype=np.float32) if nm in track_pos else None
        if max_angle < 0.008 and p_arr is None and nm != "pelvis":
            continue
        out_tracks[nm] = (out_times, q_arr, p_arr)

    return float(out_times[-1]), out_tracks


def write_anim_glb(clip_name: str, looping: bool, oasis_skel: dict[str, Any], tracks: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]], out_path: Path) -> None:
    nodes = [dict(n) for n in oasis_skel["nodes"]]
    roots = [i for i, n in enumerate(nodes) if not any(i in pn.get("children", []) for pn in nodes)]
    n2i = oasis_skel["name_to_idx"]

    bin_chunks: list[bytes] = []
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    samplers: list[dict[str, Any]] = []
    channels: list[dict[str, Any]] = []
    cur_off = 0

    def push_anim_acc(arr: np.ndarray, acc_type: str, with_minmax: bool = False) -> int:
        nonlocal cur_off
        pad = (-cur_off) % 4
        if pad:
            bin_chunks.append(b"\x00" * pad)
            cur_off += pad
        raw = arr.astype(np.float32).tobytes()
        bv_idx = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": cur_off, "byteLength": len(raw)})
        bin_chunks.append(raw)
        cur_off += len(raw)
        acc: dict[str, Any] = {
            "bufferView": bv_idx,
            "byteOffset": 0,
            "componentType": 5126,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if with_minmax:
            acc["min"] = [float(arr.min())]
            acc["max"] = [float(arr.max())]
        acc_idx = len(accessors)
        accessors.append(acc)
        return acc_idx

    for nm, (times, q_arr, p_arr) in sorted(tracks.items()):
        ni = n2i.get(nm)
        if ni is None:
            continue
        t_acc = push_anim_acc(times, "SCALAR", with_minmax=True)
        q_acc = push_anim_acc(q_arr, "VEC4")
        r_samp = len(samplers)
        samplers.append({"input": t_acc, "output": q_acc, "interpolation": "LINEAR"})
        channels.append({"sampler": r_samp, "target": {"node": ni, "path": "rotation"}})
        if p_arr is not None:
            p_acc = push_anim_acc(p_arr, "VEC3")
            p_samp = len(samplers)
            samplers.append({"input": t_acc, "output": p_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": p_samp, "target": {"node": ni, "path": "translation"}})

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "oasis-core-anim"},
        "scene": 0,
        "scenes": [{"nodes": roots}],
        "nodes": nodes,
        "skins": [{"name": "OasisHumanoid", "joints": list(range(len(nodes)))}],
        "animations": [{"name": clip_name, "channels": channels, "samplers": samplers, "extras": {"looping": looping}}],
        "buffers": [{"byteLength": cur_off}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    out_path.write_bytes(pack_glb(gltf, b"".join(bin_chunks)))


def build_all_animations(oasis_skel: dict[str, Any]) -> None:
    ual1 = load_ual_source(UAL1_PATH)
    ual2 = load_ual_source(UAL2_PATH)
    anim_dir = CORE_DIR / "animations"
    yaml_dir = CORE_DIR / "records" / "animations"

    # Mapping of all 50 Oasis animation clip_name -> (ual_source, src_clip, kwargs)
    # Using exact 1H/2H combat moves, shield blocks, locomotion, swimming, crouching, lounging from UAL1 + UAL2
    mapping: dict[str, tuple[dict, str, dict[str, Any]]] = {
        # Base / Idle / Posture
        "idle_breathe": (ual1, "Idle_Loop", {}),
        "halt_settle": (ual1, "Idle_Loop", {"t_slice": (0.0, 0.55)}),
        "groove_dance": (ual1, "Dance_Loop", {}),
        "warm_hands": (ual1, "Fixing_Kneeling", {"t_slice": (0.0, 2.0)}),
        "sit_poolside": (ual1, "Sitting_Idle_Loop", {}),
        "sit_lounge": (ual1, "Sitting_Talking_Loop", {}),
        "rise_front": (ual2, "LayToIdle", {}),
        "rise_back": (ual2, "LayToIdle", {}),
        # Locomotion
        "stroll_fwd": (ual1, "Walk_Loop", {}),
        "stroll_bwd": (ual1, "Walk_Formal_Loop", {}),
        "stroll_left": (ual1, "Walk_Loop", {}),
        "stroll_right": (ual1, "Walk_Loop", {"mirror_lr": True}),
        "jog_fwd": (ual1, "Jog_Fwd_Loop", {}),
        "jog_bwd": (ual1, "Jog_Fwd_Loop", {"t_slice": (0.0, 0.9333)}),
        "jog_left": (ual1, "Jog_Fwd_Loop", {}),
        "jog_right": (ual1, "Jog_Fwd_Loop", {"mirror_lr": True}),
        "dash_fwd": (ual1, "Sprint_Loop", {}),
        "prowl_idle": (ual1, "Crouch_Idle_Loop", {}),
        "prowl_fwd": (ual1, "Crouch_Fwd_Loop", {}),
        "wade_fwd": (ual1, "Walk_Formal_Loop", {}),
        # Jumping
        "hop_launch": (ual1, "Jump_Start", {"t_slice": (0.0, 0.55)}),
        "hop_airborne": (ual1, "Jump_Loop", {}),
        "hop_land": (ual1, "Jump_Land", {"t_slice": (0.0, 0.55)}),
        # Swimming
        "paddle_tread": (ual1, "Swim_Idle_Loop", {}),
        "paddle_fwd": (ual1, "Swim_Fwd_Loop", {}),
        "paddle_bwd": (ual1, "Swim_Fwd_Loop", {}),
        "paddle_left": (ual1, "Swim_Fwd_Loop", {}),
        "paddle_right": (ual1, "Swim_Fwd_Loop", {"mirror_lr": True}),
        # Carry & Block (Upper-body partial masks)
        "short_carry": (ual1, "Sword_Idle", {"upper_body_mode": "right_arm_chest"}),
        "long_carry": (ual2, "Walk_Carry_Loop", {"upper_body_mode": "all_upper"}),
        "shield_carry": (ual2, "Idle_Shield_Loop", {"upper_body_mode": "left_arm_chest"}),
        "shield_block": (ual2, "Shield_OneShot", {"upper_body_mode": "left_arm_chest", "t_slice": (0.18, 0.45)}),
        "bow_carry": (ual1, "Pistol_Aim_Neutral", {"upper_body_mode": "all_upper"}),
        "bow_draw": (ual2, "OverhandThrow", {"upper_body_mode": "all_upper", "t_slice": (0.0, 0.65)}),
        "bow_loose": (ual2, "OverhandThrow", {"upper_body_mode": "all_upper", "t_slice": (0.65, 1.15)}),
        # 1H Right-Hand Attacks (upper-body right arm + chest)
        "attack_rh_jab": (ual1, "Punch_Jab", {"upper_body_mode": "right_arm_chest", "t_slice": (0.0, 0.55)}),
        "attack_rh_swipe_right": (ual2, "Sword_Regular_A", {"upper_body_mode": "right_arm_chest"}),
        "attack_rh_swipe_left": (ual2, "Sword_Regular_B", {"upper_body_mode": "right_arm_chest"}),
        "attack_rh_diag_down": (ual1, "Sword_Attack", {"upper_body_mode": "right_arm_chest", "t_slice": (0.0, 0.70)}),
        "attack_rh_upward": (ual2, "Melee_Hook", {"upper_body_mode": "right_arm_chest"}),
        # 1H Left-Hand Attacks (sagittally mirrored from Right-Hand so left arm & chest drive cleanly!)
        "attack_lh_jab": (ual1, "Punch_Jab", {"upper_body_mode": "left_arm_chest", "mirror_lr": True, "t_slice": (0.0, 0.55)}),
        "attack_lh_swipe_left": (ual2, "Sword_Regular_A", {"upper_body_mode": "left_arm_chest", "mirror_lr": True}),
        "attack_lh_swipe_right": (ual2, "Sword_Regular_B", {"upper_body_mode": "left_arm_chest", "mirror_lr": True}),
        "attack_lh_diag_down": (ual1, "Sword_Attack", {"upper_body_mode": "left_arm_chest", "mirror_lr": True, "t_slice": (0.0, 0.70)}),
        "attack_lh_upward": (ual2, "Melee_Hook", {"upper_body_mode": "left_arm_chest", "mirror_lr": True}),
        # 2H Heavy Attacks (both arms + chest)
        "attack_2h_jab": (ual2, "Shield_Dash", {"upper_body_mode": "all_upper", "t_slice": (0.0, 0.65)}),
        "attack_2h_swipe_right": (ual2, "Sword_Regular_C", {"upper_body_mode": "all_upper", "t_slice": (0.0, 0.85)}),
        "attack_2h_swipe_left": (ual2, "Sword_Regular_C", {"upper_body_mode": "all_upper", "mirror_lr": True, "t_slice": (0.0, 0.85)}),
        "attack_2h_diag_down": (ual2, "Sword_Heavy_Combo", {"upper_body_mode": "all_upper", "t_slice": (0.0, 0.90)}),
        "attack_2h_upward": (ual2, "Sword_Dash", {"upper_body_mode": "all_upper", "t_slice": (0.0, 0.80)}),
    }

    converted_count = 0
    for ypath in sorted(yaml_dir.glob("*.yaml")):
        doc = yaml.safe_load(ypath.read_text(encoding="utf-8"))
        data = doc["data"]
        cname = data["clip_name"]
        looping = bool(data.get("looping", False))
        src_ual, src_clip, kw = mapping[cname]
        dur, tracks = extract_oasis_clip(src_ual, src_clip, oasis_skel, **kw)
        glb_out = CORE_DIR / data["clip_path"]
        write_anim_glb(cname, looping, oasis_skel, tracks, glb_out)
        data["duration_s"] = round(dur, 4)
        ypath.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
        converted_count += 1
    print(f"Converted {converted_count} animation GLBs and updated duration_s in YAML records.")


# ---------------------------------------------------------------------------
# Update Actor Records
# ---------------------------------------------------------------------------

def update_actor_records() -> None:
    visitor_path = CORE_DIR / "records" / "actors" / "core_actor_visitor.yaml"
    v_doc = yaml.safe_load(visitor_path.read_text(encoding="utf-8"))
    vd = v_doc["data"]
    vd["skeleton_path"] = "meshes/actors/humanoid/skeleton.glb"
    vd["skin_albedo_path"] = "textures/actors/humanoid/male_skin_albedo.png"
    vd["skin_normal_path"] = "textures/actors/humanoid/male_skin_normal.png"
    vd["skin_sss_path"] = "textures/actors/humanoid/male_skin_sss.png"
    vd["body_meshes"] = {
        "body": "meshes/actors/humanoid/male_body.glb",
        "genital": "meshes/actors/humanoid/male_genitals.glb",
        "eyes": "meshes/actors/humanoid/male_eyes.glb",
        "brows": "meshes/actors/humanoid/male_brows.glb",
        "hair": "meshes/actors/humanoid/male_hair.glb",
        "facial_hair": "meshes/actors/humanoid/male_beard.glb",
    }
    bp = vd.get("body_parts") or {}
    if "eyes" in bp:
        bp["eyes"]["diffuse_map"] = "textures/actors/humanoid/eye_brown_d.png"
        bp["eyes"]["normal_map"] = "textures/actors/humanoid/eye_normal.png"
    if "brows" in bp:
        bp["brows"]["diffuse_map"] = "textures/actors/humanoid/hair_1_d.png"
        bp["brows"]["pigment_rgb"] = [0.055, 0.025, 0.012]
    if "hair" in bp:
        bp["hair"]["diffuse_map"] = "textures/actors/humanoid/hair_1_d.png"
        bp["hair"]["normal_map"] = "textures/actors/humanoid/hair_1_n.png"
    if "facial_hair" in bp:
        bp["facial_hair"]["diffuse_map"] = "textures/actors/humanoid/hair_1_d.png"
        bp["facial_hair"]["normal_map"] = "textures/actors/humanoid/hair_1_n.png"
    bp.pop("mouth", None)
    visitor_path.write_text(yaml.safe_dump(v_doc, sort_keys=False), encoding="utf-8")

    for seb_path in [
        SANCTUARY_PKG_DIR / "records" / "actors" / "sanctuary_actor_sebile.yaml",
        SANCTUARY_DATA_DIR / "records" / "actors" / "sanctuary_actor_sebile.yaml",
    ]:
        if not seb_path.is_file():
            continue
        s_doc = yaml.safe_load(seb_path.read_text(encoding="utf-8"))
        sd = s_doc["data"]
        sd["skeleton_path"] = "meshes/actors/humanoid/skeleton_female.glb"
        sd["skin_albedo_path"] = "textures/actors/humanoid/female_skin_albedo.png"
        sd["skin_normal_path"] = "textures/actors/humanoid/female_skin_normal.png"
        sd["skin_sss_path"] = "textures/actors/humanoid/female_skin_sss.png"
        sd["body_meshes"] = {
            "body": "meshes/actors/humanoid/female_body.glb",
            "eyes": "meshes/actors/humanoid/female_eyes.glb",
            "brows": "meshes/actors/humanoid/female_brows.glb",
            "hair": "meshes/actors/humanoid/female_hair_long.glb",
            "ears": "meshes/actors/edited/actor_sebile/ears.glb",
            "wings": "meshes/actors/edited/actor_sebile/wings.glb",
        }
        sbp = sd.get("body_parts") or {}
        if "brows" in sbp:
            sbp["brows"]["diffuse_map"] = "textures/actors/humanoid/hair_2_d.png"
            sbp["brows"]["pigment_rgb"] = [0.74, 0.8, 0.94]
        if "hair" in sbp:
            sbp["hair"]["diffuse_map"] = "textures/actors/humanoid/hair_2_d.png"
            sbp["hair"]["normal_map"] = "textures/actors/humanoid/hair_2_n.png"
        if "eyes" in sbp:
            sbp["eyes"]["diffuse_map"] = "textures/actors/humanoid/eye_violet_d.png"
            sbp["eyes"]["emissive_map"] = "textures/actors/humanoid/eye_violet_e.png"
            sbp["eyes"]["normal_map"] = "textures/actors/humanoid/eye_normal.png"
        sbp.pop("mouth", None)
        seb_path.write_text(yaml.safe_dump(s_doc, sort_keys=False), encoding="utf-8")

    # Clean stale unused overrides under data/oasis/plugins/sanctuary.oesp/meshes/actors/edited/actor_sebile
    edited_dir = SANCTUARY_DATA_DIR / "meshes" / "actors" / "edited" / "actor_sebile"
    if edited_dir.is_dir():
        for f in edited_dir.glob("*.glb"):
            if f.name not in ("ears.glb", "wings.glb"):
                f.unlink()


def main() -> None:
    ensure_backups()
    hum_dir = CORE_DIR / "meshes" / "actors" / "humanoid"
    tex_dir = CORE_DIR / "textures" / "actors" / "humanoid"

    # Load legacy Skeleton & male genitals metadata BEFORE building skeletons for 0.000m bone registration
    legacy_gltf, _ = load_gltf_or_glb(BACKUP_DIR / "skeleton.glb")
    leg_wpos: dict[str, np.ndarray] = {}
    leg_nodes = legacy_gltf["nodes"]
    leg_p: dict[int, int] = {}
    for pi, n in enumerate(leg_nodes):
        for ci in n.get("children", []):
            leg_p[ci] = pi
    for i, n in enumerate(leg_nodes):
        tr = np.array(n.get("translation", [0.0, 0.0, 0.0]), dtype=np.float64)
        leg_wpos[n["name"]] = tr + (leg_wpos[leg_nodes[leg_p[i]]["name"]] if i in leg_p else 0.0)

    gen_gltf, gen_binb = load_gltf_or_glb(BACKUP_DIR / "male_genitals.glb")
    gen_pos = read_accessor(gen_gltf, gen_binb, gen_gltf["meshes"][0]["primitives"][0]["attributes"]["POSITION"])
    gen_base_y = float(np.max(gen_pos[:, 1]))
    gen_base_z = float(np.min(gen_pos[:, 2]))
    gen_offset = np.array([0.0, 0.910 - gen_base_y, 0.042 - gen_base_z], dtype=np.float64)
    male_bone_overrides = {
        new_n: leg_wpos[old_n] + gen_offset
        for old_n, new_n in [
            ("Scrotum", "scrotum"),
            ("Anatomy.1", "anatomy_01"),
            ("Anatomy.2", "anatomy_02"),
            ("Anatomy.3", "anatomy_03"),
        ]
        if old_n in leg_wpos
    }

    male_skel = extract_ue_skeleton(
        CHAR_DIR / "Superhero_Male_FullBody.gltf",
        is_female=False,
        bone_overrides=male_bone_overrides,
    )
    female_skel = extract_ue_skeleton(
        CHAR_DIR / "Superhero_Female_FullBody.gltf",
        is_female=True,
        leg_wpos=leg_wpos,
    )
    (hum_dir / "skeleton.glb").write_bytes(male_skel["glb"])
    (hum_dir / "skeleton_female.glb").write_bytes(female_skel["glb"])
    print(f"Wrote skeleton.glb & skeleton_female.glb ({len(male_skel['names'])} joints each)")

    male_crotch_shifts = convert_character_pack(
        CHAR_DIR / "Superhero_Male_FullBody.gltf", male_skel, is_female=False, prefix="male", out_dir=hum_dir
    )
    convert_character_pack(
        CHAR_DIR / "Superhero_Female_FullBody.gltf", female_skel, is_female=True, prefix="female", out_dir=hum_dir
    )

    # Hairstyles
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_SimpleParted.gltf", male_skel, hum_dir / "male_hair.glb", paint_xpbd_hair=False)
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_Beard.gltf", male_skel, hum_dir / "male_beard.glb", paint_xpbd_hair=False)
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_Buzzed.gltf", male_skel, hum_dir / "male_hair_buzzed.glb", paint_xpbd_hair=False)
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_Long.gltf", female_skel, hum_dir / "female_hair_long.glb", paint_xpbd_hair=True)
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_Buns.gltf", female_skel, hum_dir / "female_hair_buns.glb", paint_xpbd_hair=False)
    convert_hair_gltf(HAIR_GLTF_DIR / "Hair_BuzzedFemale.gltf", female_skel, hum_dir / "female_hair_buzzed.glb", paint_xpbd_hair=False)

    # Align male_genitals.glb flush to male crotch & synthesize matching shape keys
    gen_morphs = []
    for kname in ["Small", "Regular", "Muscular", "Large", "Toned", "Heroic"]:
        sh = male_crotch_shifts.get(kname, np.zeros(3, dtype=np.float32))
        gen_morphs.append((kname, np.tile(np.array([0.0, sh[1], sh[2]], dtype=np.float32), (len(gen_pos), 1))))
    gen_map = {
        "Pelvis": "pelvis",
        "Scrotum": "scrotum",
        "Anatomy.1": "anatomy_01",
        "Anatomy.2": "anatomy_02",
        "Anatomy.3": "anatomy_03",
    }
    gen_glb = remap_legacy_attachment_glb(
        BACKUP_DIR / "male_genitals.glb",
        legacy_gltf,
        male_skel,
        gen_map,
        "male_genitals",
        gen_offset.astype(np.float32),
        extra_morph_deltas=gen_morphs,
    )
    (hum_dir / "male_genitals.glb").write_bytes(gen_glb)

    # Remap Sebile fae ears & fairy wings to female_skel head & spine_03/wings
    f_wp = female_skel["world_pos"]
    ear_off = (f_wp["head"] - leg_wpos["Head"] + np.array([0.0, 0.055, -0.015])).astype(np.float32)
    ears_glb = remap_legacy_attachment_glb(
        BACKUP_DIR / "ears.glb", legacy_gltf, female_skel, {"Head": "head"}, "sebile_ears", ear_off
    )
    wing_off = female_skel["wing_off"]
    wing_map = {
        "WingRoot.L": "wing_root_l", "WingMid.L": "wing_mid_l", "WingTip.L": "wing_tip_l",
        "WingRoot.R": "wing_root_r", "WingMid.R": "wing_mid_r", "WingTip.R": "wing_tip_r",
        "Chest": "spine_03",
    }
    wings_glb = remap_legacy_attachment_glb(
        BACKUP_DIR / "wings.glb", legacy_gltf, female_skel, wing_map, "sebile_wings", wing_off
    )
    for dst_base in [SANCTUARY_PKG_DIR, SANCTUARY_DATA_DIR]:
        ed_dir = dst_base / "meshes" / "actors" / "edited" / "actor_sebile"
        ed_dir.mkdir(parents=True, exist_ok=True)
        (ed_dir / "ears.glb").write_bytes(ears_glb)
        (ed_dir / "wings.glb").write_bytes(wings_glb)

    copy_and_pack_textures(tex_dir)
    build_all_animations(male_skel)
    update_actor_records()
    print("Quaternius conversion + actor YAML wiring complete!")


if __name__ == "__main__":
    main()
