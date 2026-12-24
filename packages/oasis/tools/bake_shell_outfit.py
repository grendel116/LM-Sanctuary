"""Paper-Doll Skin-Tight Outfit Baker Pipeline (Full-Body Head-to-Toe 45-deg A-Pose).

Generates pixel-locked Front + Back orthographic mannequin templates for Imagen
garment painting and bakes painted Front+Back PNGs onto body_shell UV textures with
auto-registration, clay-diff alpha extraction, A-pose calibrated occlusion-safe depth
raycasting, region-aware 360-deg limb/torso seam bridging, and conformed shell export.

Usage:
    PYTHONPATH=packages .venv/bin/python -m oasis.tools.bake_shell_outfit \
        --render-templates --out-dir data/tmp/scratch/outfit_templates

    PYTHONPATH=packages .venv/bin/python -m oasis.tools.bake_shell_outfit \
        --template sebile \
        --painted path/to/painted_front_back.png \
        --out-tex data/oasis/plugins/sanctuary.oesp/textures/actors/humanoid/outfits/my_outfit.png \
        --out-mesh data/oasis/plugins/sanctuary.oesp/meshes/actors/humanoid/outfits/my_outfit_shell.glb
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

_REPO_ROOT = Path(__file__).resolve().parents[3]
ROOT_DIR = _REPO_ROOT
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_PKGS_ROOT = _REPO_ROOT / "packages"
if str(_PKGS_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKGS_ROOT))

# Full-body head-to-toe orthographic framing (meters in Z-up Blender / Y-up glTF)
Z_MIN_M = -0.03
Z_MAX_M = 1.85
ORTHO_SCALE_M = Z_MAX_M - Z_MIN_M  # 1.88 m vertical span
CENTER_Z_M = 0.5 * (Z_MIN_M + Z_MAX_M)  # 0.91 m
PANEL_W = 1024
PANEL_H = 2048
SHEET_W = PANEL_W * 2        # 2048 (2-view compatibility)
SHEET_W_3VIEW = PANEL_W * 3  # 3072 (3-view Front | Side | Back)
SHEET_H = PANEL_H            # 2048
HALF_WIDTH_M = ORTHO_SCALE_M * (float(PANEL_W) / float(PANEL_H)) * 0.5  # 0.47 m -> X in [-0.47, +0.47]
TEX_SIZE = 2048
SUPERSAMPLE = 2

CLAY_HEX = "#B0B0B0"
CLAY_SRGB_U8 = (176, 176, 176)
BG_HEX = "#3A3D42"
BG_SRGB_U8 = (58, 61, 66)

# Calibrated 45-deg style A-pose bringing horizontal T-pose arms down clear of borders and hips
DEFAULT_APOSE_ROTATIONS_Z_DEG: dict[str, float] = {
    "Clavicle.L": -4.0,
    "UpperArm.L": -66.0,
    "Clavicle.R": 4.0,
    "UpperArm.R": 66.0,
}

TEMPLATE_PRESETS: dict[str, tuple[str, str]] = {
    "sebile": ("sanctuary:actor_sebile", "sebile_outfit_3view.png"),
    "core_female": ("core:female", "core_female_outfit_3view.png"),
    "core_male": ("core:male", "core_male_outfit_3view.png"),
}

REG_TORSO = 0
REG_ARM_L = 1
REG_ARM_R = 2
REG_LEG_L = 3
REG_LEG_R = 4


# ---------------------------------------------------------------------------
# GLB Binary, Morph Evaluation & A-Pose LBS Skinning Helpers
# ---------------------------------------------------------------------------

def _read_glb(path: Path) -> tuple[dict[str, Any], bytearray]:
    raw = Path(path).read_bytes()
    if raw[:4] != b"glTF":
        raise ValueError(f"Not a valid GLB file: {path}")
    jlen = struct.unpack_from("<I", raw, 12)[0]
    g = json.loads(raw[20 : 20 + jlen].decode("utf-8"))
    blen = struct.unpack_from("<I", raw, 20 + jlen)[0]
    bdata = bytearray(raw[20 + jlen + 8 : 20 + jlen + 8 + blen])
    return g, bdata


def _write_glb(path: Path, g: dict[str, Any], bdata: bytearray | bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    jbytes = json.dumps(g, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    while len(jbytes) % 4 != 0:
        jbytes += b" "
    bin_bytes = bytes(bdata)
    pad_bin = (-len(bin_bytes)) % 4
    if pad_bin:
        bin_bytes += b"\x00" * pad_bin
    total_len = 12 + 8 + len(jbytes) + 8 + len(bin_bytes)
    hdr = struct.pack("<3I", 0x46546C67, 2, total_len)
    j_hdr = struct.pack("<2I", len(jbytes), 0x4E4F534A)
    b_hdr = struct.pack("<2I", len(bin_bytes), 0x004E4942)
    path.write_bytes(hdr + j_hdr + jbytes + b_hdr + bin_bytes)


def _acc_view(g: dict[str, Any], bdata: bytearray | bytes, acc_idx: int) -> np.ndarray:
    a = g["accessors"][acc_idx]
    dt = {5126: np.float32, 5123: np.uint16, 5121: np.uint8, 5125: np.uint32}[int(a["componentType"])]
    cnt = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[a["type"]]
    count = int(a["count"])
    if "bufferView" not in a:
        out = np.zeros((count, cnt), dtype=dt)
    else:
        bv = g["bufferViews"][a["bufferView"]]
        off = int(bv.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
        out = np.frombuffer(bdata, dtype=dt, count=count * cnt, offset=off).reshape(count, cnt).copy()
    sp = a.get("sparse")
    if isinstance(sp, dict):
        sp_cnt = int(sp["count"])
        sp_idx_info = sp["indices"]
        sp_val_info = sp["values"]
        idx_bv = g["bufferViews"][sp_idx_info["bufferView"]]
        idx_dt = {5121: np.uint8, 5123: np.uint16, 5125: np.uint32}[int(sp_idx_info["componentType"])]
        idx_off = int(idx_bv.get("byteOffset", 0)) + int(sp_idx_info.get("byteOffset", 0))
        sp_idx = np.frombuffer(bdata, dtype=idx_dt, count=sp_cnt, offset=idx_off)
        val_bv = g["bufferViews"][sp_val_info["bufferView"]]
        val_off = int(val_bv.get("byteOffset", 0)) + int(sp_val_info.get("byteOffset", 0))
        sp_val = np.frombuffer(bdata, dtype=dt, count=sp_cnt * cnt, offset=val_off).reshape(sp_cnt, cnt)
        out[sp_idx] = sp_val
    return out


def _compute_welded_normals(pos: np.ndarray, tris: np.ndarray) -> np.ndarray:
    keys = np.round(pos * 10000.0).astype(np.int64)
    _, inv = np.unique(keys, axis=0, return_inverse=True)
    v0 = pos[tris[:, 0]]
    v1 = pos[tris[:, 1]]
    v2 = pos[tris[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    vnorm = np.zeros((len(pos), 3), dtype=np.float64)
    for c in range(3):
        np.add.at(vnorm, tris[:, c], fn)
    welded_sum = np.zeros((int(inv.max()) + 1, 3), dtype=np.float64)
    np.add.at(welded_sum, inv, vnorm)
    nlen = np.linalg.norm(welded_sum, axis=1, keepdims=True)
    return (welded_sum / np.maximum(nlen, 1e-12))[inv].astype(np.float32)


def _quat_xyzw_to_mat3(q: list[float]) -> np.ndarray:
    x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n > 1e-12:
        x, y, z, w = x / n, y / n, z / n, w / n
    return np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ], dtype=np.float64)


def _rot_z_mat3(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _node_local_mat4(nd: dict[str, Any]) -> np.ndarray:
    if "matrix" in nd:
        return np.array(nd["matrix"], dtype=np.float64).reshape(4, 4).T
    t = nd.get("translation", [0.0, 0.0, 0.0])
    q = nd.get("rotation", [0.0, 0.0, 0.0, 1.0])
    s = nd.get("scale", [1.0, 1.0, 1.0])
    m = np.eye(4, dtype=np.float64)
    m[:3, :3] = _quat_xyzw_to_mat3(q) * np.array(s, dtype=np.float64)[None, :]
    m[:3, 3] = np.array(t, dtype=np.float64)
    return m


def _classify_bone_region(name: str) -> int:
    n = name.lower()
    if any(k in n for k in ("upperarm", "forearm", "hand", "thumb", "index", "middle", "ring", "pinky")):
        if n.endswith(".l") or "_l" in n:
            return REG_ARM_L
        if n.endswith(".r") or "_r" in n:
            return REG_ARM_R
    if any(k in n for k in ("thigh", "calf", "foot", "toe", "shin")):
        if n.endswith(".l") or "_l" in n:
            return REG_LEG_L
        if n.endswith(".r") or "_r" in n:
            return REG_LEG_R
    return REG_TORSO


def apply_apose_skinning(
    body_glb: Path | dict[str, Any],
    pos_rest: np.ndarray,
    tris: np.ndarray,
    apose_rotations_z_deg: dict[str, float] | None = None,
    *,
    bdata: bytearray | bytes | None = None,
    jnt_override: np.ndarray | None = None,
    wgt_override: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Deform morphed rest positions via GLB LBS into calibrated A-pose and return (pos, normals, vert_regions)."""
    if isinstance(body_glb, dict):
        g = body_glb
        bdata = bdata or b""
    else:
        g, bdata = _read_glb(body_glb)
    pr = g["meshes"][0]["primitives"][0]
    attrs = pr["attributes"]
    nv = len(pos_rest)

    # Fallback geometric classification if unskinned
    vert_reg = np.full(nv, REG_TORSO, dtype=np.int32)
    geom_leg = pos_rest[:, 1] < 0.85
    vert_reg[geom_leg & (pos_rest[:, 0] >= 0.0)] = REG_LEG_L
    vert_reg[geom_leg & (pos_rest[:, 0] < 0.0)] = REG_LEG_R
    geom_arm = (pos_rest[:, 1] > 1.24) & (np.abs(pos_rest[:, 0]) > 0.20)
    vert_reg[geom_arm & (pos_rest[:, 0] >= 0.0)] = REG_ARM_L
    vert_reg[geom_arm & (pos_rest[:, 0] < 0.0)] = REG_ARM_R

    rot_map = apose_rotations_z_deg if apose_rotations_z_deg is not None else DEFAULT_APOSE_ROTATIONS_Z_DEG
    skins = g.get("skins") or []
    has_weights = (jnt_override is not None and wgt_override is not None) or ("JOINTS_0" in attrs and "WEIGHTS_0" in attrs)
    if not skins or not has_weights:
        wn = _compute_welded_normals(pos_rest, tris).astype(np.float64)
        return pos_rest.copy(), wn, vert_reg

    skin = skins[0]
    nodes = g.get("nodes") or []
    joints_ni = [int(i) for i in skin.get("joints", [])]
    nj = len(joints_ni)
    if nj == 0:
        wn = _compute_welded_normals(pos_rest, tris).astype(np.float64)
        return pos_rest.copy(), wn, vert_reg

    j_arr = jnt_override.astype(np.int32) if jnt_override is not None else _acc_view(g, bdata, attrs["JOINTS_0"]).astype(np.int32)
    w_arr = wgt_override.astype(np.float64) if wgt_override is not None else _acc_view(g, bdata, attrs["WEIGHTS_0"]).astype(np.float64)
    dom_ji = j_arr[np.arange(nv), np.argmax(w_arr, axis=1)]
    joint_reg = np.array([_classify_bone_region(str(nodes[ni].get("name", ""))) for ni in joints_ni], dtype=np.int32)
    dom_reg = joint_reg[np.clip(dom_ji, 0, nj - 1)]
    if bool(np.any((joint_reg == REG_ARM_L) | (joint_reg == REG_ARM_R))):
        arm_mask = ((dom_reg == REG_ARM_L) | (dom_reg == REG_ARM_R)) & (np.abs(pos_rest[:, 0]) > 0.165) & (pos_rest[:, 1] > 1.24)
        vert_reg[arm_mask] = dom_reg[arm_mask]
    if bool(np.any((joint_reg == REG_LEG_L) | (joint_reg == REG_LEG_R))):
        leg_mask = ((dom_reg == REG_LEG_L) | (dom_reg == REG_LEG_R)) & (pos_rest[:, 1] < 0.865)
        vert_reg[leg_mask] = dom_reg[leg_mask]

    if not rot_map:
        wn = _compute_welded_normals(pos_rest, tris).astype(np.float64)
        return pos_rest.copy(), wn, vert_reg

    parent_of: dict[int, int] = {}
    for pi, nd in enumerate(nodes):
        for ci in nd.get("children", []):
            parent_of[int(ci)] = pi

    local_mats = [_node_local_mat4(nd) for nd in nodes]
    rest_world: list[np.ndarray] = [np.eye(4, dtype=np.float64)] * len(nodes)
    computed_r = [False] * len(nodes)

    def get_rest_w(ni: int) -> np.ndarray:
        if computed_r[ni]:
            return rest_world[ni]
        pi = parent_of.get(ni)
        rest_world[ni] = (get_rest_w(pi) @ local_mats[ni]) if pi is not None else local_mats[ni].copy()
        computed_r[ni] = True
        return rest_world[ni]

    for ni in range(len(nodes)):
        get_rest_w(ni)

    posed_world: list[np.ndarray] = [np.eye(4, dtype=np.float64)] * len(nodes)
    computed_p = [False] * len(nodes)

    def get_posed_w(ni: int) -> np.ndarray:
        if computed_p[ni]:
            return posed_world[ni]
        pi = parent_of.get(ni)
        lm = local_mats[ni].copy()
        bname = str(nodes[ni].get("name", ""))
        deg = float(rot_map.get(bname, 0.0))
        if abs(deg) > 1e-6:
            p_rot = rest_world[pi][:3, :3] if pi is not None else np.eye(3, dtype=np.float64)
            rz_loc = p_rot.T @ _rot_z_mat3(deg) @ p_rot
            lm[:3, :3] = rz_loc @ lm[:3, :3]
        posed_world[ni] = (get_posed_w(pi) @ lm) if pi is not None else lm
        computed_p[ni] = True
        return posed_world[ni]

    for ni in range(len(nodes)):
        get_posed_w(ni)

    if skin.get("inverseBindMatrices") is not None:
        ibms_raw = _acc_view(g, bdata, int(skin["inverseBindMatrices"])).astype(np.float64)
        ibms = [ibms_raw[k].reshape(4, 4).T for k in range(nj)]
    else:
        ibms = [np.linalg.inv(rest_world[ni]) for ni in joints_ni]

    skin_mats = np.stack([posed_world[ni] @ ibms[ji] for ji, ni in enumerate(joints_ni)], axis=0)  # (nj, 4, 4)

    w_sum = np.sum(w_arr, axis=1, keepdims=True)
    w_norm = np.where(w_sum > 1e-6, w_arr / np.maximum(w_sum, 1e-6), np.array([[1.0, 0.0, 0.0, 0.0]]))

    pos_h = np.concatenate([pos_rest, np.ones((nv, 1), dtype=np.float64)], axis=1)  # (nv, 4)
    pos_apose = np.zeros((nv, 3), dtype=np.float64)
    for k in range(4):
        jk = np.clip(j_arr[:, k], 0, nj - 1)
        wk = w_norm[:, k : k + 1]
        mk = skin_mats[jk]  # (nv, 4, 4)
        tk = np.einsum("nij,nj->ni", mk, pos_h)[:, :3]
        pos_apose += tk * wk

    wn_apose = _compute_welded_normals(pos_apose, tris).astype(np.float64)
    return pos_apose, wn_apose, vert_reg


def _eval_morph_positions(
    g: dict[str, Any],
    bdata: bytearray | bytes,
    pos_basis: np.ndarray,
    body_morphs: dict[str, float] | None = None,
) -> np.ndarray:
    """Evaluate rest positions under Oasis gender-conditioned morph rules."""
    pr = g["meshes"][0]["primitives"][0]
    tn = [str(x) for x in g["meshes"][0].get("extras", {}).get("targetNames", [])]
    pos = pos_basis.copy()
    morphs = body_morphs or {}
    if tn and morphs and pr.get("targets"):
        w_fem = max(0.0, min(1.0, float(morphs.get("female", 0.0))))
        handled: set[str] = set()
        eff: dict[str, float] = {}
        for bk, fk in (("slim", "female_slim"), ("muscular", "female_muscular"), ("large", "female_large")):
            if fk in tn:
                wb = max(0.0, min(1.0, float(morphs.get(bk, 0.0))))
                wf = max(0.0, min(1.0, float(morphs.get(fk, 0.0))))
                eff[bk] = (1.0 - w_fem) * wb
                eff[fk] = min(1.0, w_fem * wb + wf)
                handled.update((bk, fk))
        for k in tn:
            if k not in handled and k in morphs:
                eff[k] = max(0.0, min(1.0, float(morphs[k])))
        for ti, tname in enumerate(tn):
            w = eff.get(tname, 0.0)
            if w > 1e-6 and "POSITION" in pr["targets"][ti]:
                dp = _acc_view(g, bdata, pr["targets"][ti]["POSITION"]).astype(np.float64)
                pos += dp * w
    return pos


def _evaluate_glb_mesh(
    body_glb: Path,
    body_morphs: dict[str, float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate GLB rest positions + welded normals under Oasis gender-conditioned morph rules."""
    g, bdata = _read_glb(body_glb)
    pr = g["meshes"][0]["primitives"][0]
    pos_basis = _acc_view(g, bdata, pr["attributes"]["POSITION"]).astype(np.float64).copy()
    uv = _acc_view(g, bdata, pr["attributes"]["TEXCOORD_0"]).astype(np.float64).copy()
    tris = _acc_view(g, bdata, pr["indices"]).reshape(-1, 3).astype(np.int32).copy()
    pos = _eval_morph_positions(g, bdata, pos_basis, body_morphs)
    wn_eval = _compute_welded_normals(pos, tris).astype(np.float64)
    return pos, wn_eval, uv, tris, pos_basis


def _extract_neck_collar_sleeve(
    head_glb: Path,
    body_joints: list[str],
    body_targets: list[str],
    max_hops: int = 3,
) -> dict[str, Any]:
    """Extract clean neck collar sleeve (below chin/ears) mapped to empty top UV strip [0.30..0.84, 0.006..0.052]."""
    from collections import defaultdict, deque

    gh, bh = _read_glb(head_glb)
    pr = gh["meshes"][0]["primitives"][0]
    attrs = pr["attributes"]
    pos_h = _acc_view(gh, bh, attrs["POSITION"]).astype(np.float64)
    tris_h = _acc_view(gh, bh, pr["indices"]).reshape(-1, 3).astype(np.int32)
    j_h = _acc_view(gh, bh, attrs["JOINTS_0"]).astype(np.int32) if "JOINTS_0" in attrs else np.zeros((len(pos_h), 4), dtype=np.int32)
    w_h = _acc_view(gh, bh, attrs["WEIGHTS_0"]).astype(np.float32) if "WEIGHTS_0" in attrs else np.tile([1.0, 0.0, 0.0, 0.0], (len(pos_h), 1)).astype(np.float32)

    nodes_h = gh.get("nodes") or []
    skin_joints_h = [str(nodes_h[int(ni)].get("name", "")) for ni in (gh.get("skins") or [{}])[0].get("joints", [])]
    body_jmap = {name: idx for idx, name in enumerate(body_joints)}
    neck_fallback = body_jmap.get("Neck", 0)
    j_remap = np.array([body_jmap.get(nm, neck_fallback) for nm in skin_joints_h], dtype=np.uint8) if skin_joints_h else np.zeros(1, dtype=np.uint8)

    # Welded graph from bottom collar ring (y < 1.56) upward max_hops rings (strictly below chin/jaw)
    pos_q = np.round(pos_h * 10000.0).astype(np.int64)
    pos_groups: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for i, k in enumerate(map(tuple, pos_q)):
        pos_groups[k].append(i)
    w_adj: dict[tuple[int, int, int], set[tuple[int, int, int]]] = defaultdict(set)
    w_ec: dict[tuple[tuple[int, int, int], tuple[int, int, int]], int] = defaultdict(int)
    for a, b, c in tris_h:
        ka, kb, kc = tuple(pos_q[a]), tuple(pos_q[b]), tuple(pos_q[c])
        for u, v in ((ka, kb), (kb, kc), (kc, ka)):
            w_adj[u].add(v)
            w_adj[v].add(u)
            w_ec[(min(u, v), max(u, v))] += 1
    bnd_keys = {k for e, cnt in w_ec.items() if cnt == 1 for k in e}
    col_keys = {k for k in bnd_keys if pos_h[pos_groups[k][0], 1] < 1.56}
    dist: dict[tuple[int, int, int], int] = {k: 0 for k in col_keys}
    dq = deque(col_keys)
    while dq:
        u = dq.popleft()
        if dist[u] >= max_hops:
            continue
        for v in w_adj[u]:
            if v not in dist and pos_h[pos_groups[v][0], 1] <= 1.62:
                dist[v] = dist[u] + 1
                dq.append(v)

    sel_tris = [
        (int(a), int(b), int(c))
        for a, b, c in tris_h
        if tuple(pos_q[a]) in dist
        and tuple(pos_q[b]) in dist
        and tuple(pos_q[c]) in dist
        and float((pos_h[a, 1] + pos_h[b, 1] + pos_h[c, 1]) / 3.0) <= 1.615
    ]
    if not sel_tris:
        raise RuntimeError(f"No neck collar triangles found in {head_glb}")

    # Load head morph targets aligned to body_targets
    ht_names = [str(x) for x in gh["meshes"][0].get("extras", {}).get("targetNames", [])]
    ht_map = {nm: ti for ti, nm in enumerate(ht_names)}
    h_targets_pos: list[np.ndarray] = []
    for b_tname in body_targets:
        ti = ht_map.get(b_tname)
        if ti is not None and ti < len(pr.get("targets") or []) and "POSITION" in pr["targets"][ti]:
            h_targets_pos.append(_acc_view(gh, bh, pr["targets"][ti]["POSITION"]).astype(np.float32))
        else:
            h_targets_pos.append(np.zeros((len(pos_h), 3), dtype=np.float32))

    used_h = sorted({v for t in sel_tris for v in t})
    y_vals = pos_h[used_h, 1]
    y_min_n, y_max_n = float(y_vals.min()), float(y_vals.max())
    y_span = max(y_max_n - y_min_n, 1e-4)

    # Duplicate vertices on the rear centerline seam (|x| < 1e-4, z < 0) per left/right side
    # so back seam splits cleanly at u=0.30 (-pi) vs u=0.84 (+pi) with zero stretched UV tris.
    u_min_box, u_max_box = 0.30, 0.84
    v_min_box, v_max_box = 0.006, 0.052
    out_orig_idx: list[int] = []
    out_uv: list[list[float]] = []
    vert_cache: dict[tuple[int, int], int] = {}

    def get_neck_vert(orig_v: int, side_sign: int) -> int:
        p = pos_h[orig_v]
        is_back_seam = abs(float(p[0])) < 1e-4 and float(p[2]) < 0.0
        key = (orig_v, side_sign if is_back_seam else 0)
        if key in vert_cache:
            return vert_cache[key]
        idx = len(out_orig_idx)
        vert_cache[key] = idx
        out_orig_idx.append(orig_v)
        if is_back_seam:
            theta = math.pi if side_sign >= 0 else -math.pi
        else:
            theta = math.atan2(float(p[0]), float(p[2]))
        u = u_min_box + ((theta + math.pi) / (2.0 * math.pi)) * (u_max_box - u_min_box)
        v = v_min_box + ((y_max_n - float(p[1])) / y_span) * (v_max_box - v_min_box)
        out_uv.append([u, v])
        return idx

    remapped_tris: list[tuple[int, int, int]] = []
    for a, b, c in sel_tris:
        cx = float(pos_h[a, 0] + pos_h[b, 0] + pos_h[c, 0]) / 3.0
        s = 1 if cx >= 0.0 else -1
        remapped_tris.append((get_neck_vert(a, s), get_neck_vert(b, s), get_neck_vert(c, s)))

    oi = np.array(out_orig_idx, dtype=np.int32)
    jnt_mapped = j_remap[np.clip(j_h[oi], 0, len(j_remap) - 1)] if len(skin_joints_h) else j_h[oi].astype(np.uint8)
    targets_out = [{"POSITION": tp[oi]} for tp in h_targets_pos]
    return {
        "pos_basis": pos_h[oi].astype(np.float64),
        "uv": np.array(out_uv, dtype=np.float64),
        "tris": np.array(remapped_tris, dtype=np.int32),
        "jnt": jnt_mapped.astype(np.uint8),
        "wgt": w_h[oi].astype(np.float32),
        "targets": targets_out,
    }


def _build_combined_shell_arrays(
    body_glb: Path,
    head_glb: Path | None = None,
    body_morphs: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Load body GLB + optional neck collar sleeve from head GLB and evaluate morphed positions + welded normals."""
    g, bdata = _read_glb(body_glb)
    pr = g["meshes"][0]["primitives"][0]
    attrs = pr["attributes"]
    pos_basis = _acc_view(g, bdata, attrs["POSITION"]).astype(np.float64).copy()
    uv = _acc_view(g, bdata, attrs["TEXCOORD_0"]).astype(np.float64).copy()
    tris = _acc_view(g, bdata, pr["indices"]).reshape(-1, 3).astype(np.int32).copy()
    jnt = _acc_view(g, bdata, attrs["JOINTS_0"]).astype(np.uint8).copy() if "JOINTS_0" in attrs else np.zeros((len(pos_basis), 4), dtype=np.uint8)
    wgt = _acc_view(g, bdata, attrs["WEIGHTS_0"]).astype(np.float32).copy() if "WEIGHTS_0" in attrs else np.tile([1.0, 0.0, 0.0, 0.0], (len(pos_basis), 1)).astype(np.float32)

    t_names = [str(x) for x in g["meshes"][0].get("extras", {}).get("targetNames", [])]
    targets_out: list[dict[str, np.ndarray]] = []
    for td in pr.get("targets") or []:
        tdict: dict[str, np.ndarray] = {}
        if "POSITION" in td:
            tdict["POSITION"] = _acc_view(g, bdata, td["POSITION"]).astype(np.float32).copy()
        targets_out.append(tdict)

    n_body_verts = len(pos_basis)
    if head_glb is not None and Path(head_glb).is_file():
        nodes = g.get("nodes") or []
        skin_joints = [str(nodes[int(ni)].get("name", "")) for ni in (g.get("skins") or [{}])[0].get("joints", [])]
        neck = _extract_neck_collar_sleeve(Path(head_glb), skin_joints, t_names)
        v_off = len(pos_basis)
        pos_basis = np.vstack([pos_basis, neck["pos_basis"]])
        uv = np.vstack([uv, neck["uv"]])
        tris = np.vstack([tris, neck["tris"] + v_off])
        jnt = np.vstack([jnt, neck["jnt"]])
        wgt = np.vstack([wgt, neck["wgt"]])
        for ti, td in enumerate(targets_out):
            if "POSITION" in td and ti < len(neck["targets"]):
                td["POSITION"] = np.vstack([td["POSITION"], neck["targets"][ti]["POSITION"]])

    # Evaluate morph deltas on combined array using Oasis gender-conditioned blend rules
    pos_eval = pos_basis.copy()
    morphs = body_morphs or {}
    if t_names and morphs and targets_out:
        w_fem = max(0.0, min(1.0, float(morphs.get("female", 0.0))))
        handled: set[str] = set()
        eff: dict[str, float] = {}
        for bk, fk in (("slim", "female_slim"), ("muscular", "female_muscular"), ("large", "female_large")):
            if fk in t_names:
                wb = max(0.0, min(1.0, float(morphs.get(bk, 0.0))))
                wf = max(0.0, min(1.0, float(morphs.get(fk, 0.0))))
                eff[bk] = (1.0 - w_fem) * wb
                eff[fk] = min(1.0, w_fem * wb + wf)
                handled.update((bk, fk))
        for k in t_names:
            if k not in handled and k in morphs:
                eff[k] = max(0.0, min(1.0, float(morphs[k])))
        for ti, tname in enumerate(t_names):
            w = eff.get(tname, 0.0)
            if w > 1e-6 and "POSITION" in targets_out[ti]:
                pos_eval += targets_out[ti]["POSITION"].astype(np.float64) * w

    wn_basis = _compute_welded_normals(pos_basis, tris).astype(np.float64)
    wn_eval = _compute_welded_normals(pos_eval, tris).astype(np.float64)
    return {
        "g": g,
        "bdata": bdata,
        "n_body_verts": n_body_verts,
        "pos_basis": pos_basis,
        "pos_eval": pos_eval,
        "wn_basis": wn_basis,
        "wn_eval": wn_eval,
        "uv": uv,
        "tris": tris,
        "jnt": jnt,
        "wgt": wgt,
        "targets": targets_out,
    }


def _write_skinned_glb(
    out_path: Path,
    g_in: dict[str, Any],
    b_in: bytearray | bytes,
    attrs_data: dict[str, tuple[np.ndarray, int, str]],
    indices: np.ndarray,
    targets_data: list[dict[str, np.ndarray]],
    *,
    roughness: float = 0.42,
) -> Path:
    """Serialize compact 4-byte-aligned GLB preserving skin joints/IBMs & morph targets."""
    g = copy.deepcopy(g_in)
    pr = g["meshes"][0]["primitives"][0]

    new_bin = bytearray()
    new_bvs: list[dict[str, Any]] = []
    new_accs: list[dict[str, Any]] = []

    def push_chunk(
        raw_bytes: bytes,
        comp_type: int,
        acc_type: str,
        count: int,
        *,
        min_v: list[float] | None = None,
        max_v: list[float] | None = None,
        target: int | None = None,
    ) -> int:
        while len(new_bin) % 4 != 0:
            new_bin.append(0)
        off = len(new_bin)
        new_bin.extend(raw_bytes)
        bv_idx = len(new_bvs)
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": off, "byteLength": len(raw_bytes)}
        if target is not None:
            bv["target"] = target
        new_bvs.append(bv)
        acc_idx = len(new_accs)
        acc: dict[str, Any] = {"bufferView": bv_idx, "componentType": comp_type, "count": count, "type": acc_type}
        if min_v is not None:
            acc["min"] = min_v
        if max_v is not None:
            acc["max"] = max_v
        new_accs.append(acc)
        return acc_idx

    for skin in g.get("skins") or []:
        ibm_idx = skin.get("inverseBindMatrices")
        if ibm_idx is not None:
            arr = _acc_view(g_in, b_in, int(ibm_idx)).astype(np.float32)
            skin["inverseBindMatrices"] = push_chunk(arr.tobytes(), 5126, "MAT4", len(arr))

    new_attr_map: dict[str, int] = {}
    for attr_name, (arr, comp_type, acc_type) in attrs_data.items():
        min_v = [float(x) for x in arr.min(axis=0)] if attr_name == "POSITION" else None
        max_v = [float(x) for x in arr.max(axis=0)] if attr_name == "POSITION" else None
        new_attr_map[attr_name] = push_chunk(arr.tobytes(), comp_type, acc_type, len(arr), min_v=min_v, max_v=max_v, target=34962)
    pr["attributes"] = new_attr_map

    idx_u16 = indices.reshape(-1).astype(np.uint16)
    pr["indices"] = push_chunk(idx_u16.tobytes(), 5123, "SCALAR", len(idx_u16), target=34963)

    new_targets: list[dict[str, int]] = []
    for tdict in targets_data:
        tm: dict[str, int] = {}
        for tk, tarr in tdict.items():
            f32 = tarr.astype(np.float32)
            min_v = [float(x) for x in f32.min(axis=0)] if tk == "POSITION" else None
            max_v = [float(x) for x in f32.max(axis=0)] if tk == "POSITION" else None
            tm[tk] = push_chunk(f32.tobytes(), 5126, "VEC3", len(f32), min_v=min_v, max_v=max_v, target=34962)
        new_targets.append(tm)
    pr["targets"] = new_targets

    while len(new_bin) % 4 != 0:
        new_bin.append(0)
    g["bufferViews"] = new_bvs
    g["accessors"] = new_accs
    g["buffers"] = [{"byteLength": len(new_bin)}]
    g["materials"] = [{
        "name": "Mat_OasisShellOutfit",
        "doubleSided": True,
        "alphaMode": "MASK",
        "alphaCutoff": 0.5,
        "pbrMetallicRoughness": {
            "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
            "metallicFactor": 0.0,
            "roughnessFactor": float(roughness),
        },
    }]
    pr["material"] = 0
    _write_glb(out_path, g, new_bin)
    return out_path


def build_conformed_shell(
    body_glb: Path,
    out_shell_glb: Path,
    *,
    head_glb: Path | None = None,
    body_morphs: dict[str, float] | None = None,
    shell_offset_m: float = 0.0012,
    roughness: float = 0.42,
) -> Path:
    """Create a conformed skin-tight shell GLB (with optional neck collar extension) and 53-bone skin intact."""
    comb = _build_combined_shell_arrays(body_glb, head_glb=head_glb, body_morphs=body_morphs)
    new_pos = (comb["pos_basis"] + float(shell_offset_m) * comb["wn_eval"]).astype(np.float32)
    attrs_data: dict[str, tuple[np.ndarray, int, str]] = {
        "POSITION": (new_pos, 5126, "VEC3"),
        "NORMAL": (comb["wn_basis"].astype(np.float32), 5126, "VEC3"),
        "TEXCOORD_0": (comb["uv"].astype(np.float32), 5126, "VEC2"),
    }
    pr_attrs = comb["g"]["meshes"][0]["primitives"][0]["attributes"]
    if "JOINTS_0" in pr_attrs:
        attrs_data["JOINTS_0"] = (comb["jnt"], 5121, "VEC4")
    if "WEIGHTS_0" in pr_attrs:
        attrs_data["WEIGHTS_0"] = (comb["wgt"], 5126, "VEC4")
    return _write_skinned_glb(
        out_shell_glb,
        comb["g"],
        comb["bdata"],
        attrs_data,
        comb["tris"],
        comb["targets"],
        roughness=roughness,
    )


# ---------------------------------------------------------------------------
# Headless Blender Template Renderer
# ---------------------------------------------------------------------------

def _srgb_channel_to_lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _blender_apply_apose_verts(obj: Any, glb_path: Path, morphs: dict[str, float], rot_map: dict[str, float]) -> None:
    """Deform a baked Blender mesh in Z-up space using exact shared glTF A-pose LBS."""
    pos_rest, _, _, tris, _ = _evaluate_glb_mesh(glb_path, morphs)
    pos_apose, _, _ = apply_apose_skinning(glb_path, pos_rest, tris, rot_map)
    if len(pos_apose) == len(obj.data.vertices):
        # Convert glTF (x, y_up, z_fwd) -> Blender (x, -z_fwd, y_up)
        bl_co = np.column_stack([pos_apose[:, 0], -pos_apose[:, 2], pos_apose[:, 1]]).astype(np.float32)
        obj.data.vertices.foreach_set("co", bl_co.reshape(-1))
        obj.data.update()


def _blender_build_armless_side_copy(
    bpy_mod: Any,
    bmesh_mod: Any,
    body_obj: Any,
    vert_reg: np.ndarray,
    clay_mat: Any,
) -> Any:
    """Clone posed body mesh, remove arm vertices/faces, and cap shoulder armholes for Side render."""
    side_mesh = body_obj.data.copy()
    side_mesh.name = f"{body_obj.name}_SideArmless"
    side_obj = bpy_mod.data.objects.new(side_mesh.name, side_mesh)
    bpy_mod.context.scene.collection.objects.link(side_obj)
    side_obj.matrix_world = body_obj.matrix_world.copy()

    bm = bmesh_mod.new()
    bm.from_mesh(side_mesh)
    bm.verts.ensure_lookup_table()
    arm_del = [
        v for i, v in enumerate(bm.verts)
        if i < len(vert_reg) and int(vert_reg[i]) in (REG_ARM_L, REG_ARM_R)
    ]
    if arm_del:
        bmesh_mod.ops.delete(bm, geom=arm_del, context="VERTS")
    bm.verts.ensure_lookup_table()
    bmesh_mod.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4)
    bm.edges.ensure_lookup_table()

    # Cap the two open shoulder armhole loops cleanly via Blender's hole filler
    bnd_edges = [
        e for e in bm.edges
        if e.is_boundary and e.verts[0].co.z > 1.25 and e.verts[1].co.z > 1.25 and abs(e.verts[0].co.x) > 0.06
    ]
    if bnd_edges:
        bmesh_mod.ops.holes_fill(bm, edges=bnd_edges, sides=0)

    bmesh_mod.ops.recalc_face_normals(bm, faces=list(bm.faces))
    bm.to_mesh(side_mesh)
    bm.free()
    side_mesh.materials.clear()
    side_mesh.materials.append(clay_mat)
    for p in side_mesh.polygons:
        p.use_smooth = True
    return side_obj


def _blender_render_worker(manifest_path: Path) -> None:
    import bmesh
    import bpy
    from mathutils import Vector
    from oasis.tools.hair_pipeline import _blender_import_baked

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    views = int(manifest.get("views", 3))
    clay_lin = tuple(_srgb_channel_to_lin(v / 255.0) for v in CLAY_SRGB_U8)
    sheet_w = SHEET_W_3VIEW if views == 3 else SHEET_W

    calibration: dict[str, Any] = {
        "schema_version": 3 if views == 3 else 2,
        "views": views,
        "pose_name": "a_pose_full_body",
        "apose_rotations_z_deg": DEFAULT_APOSE_ROTATIONS_Z_DEG,
        "ortho_scale_m": round(float(ORTHO_SCALE_M), 4),
        "z_min_m": Z_MIN_M,
        "z_max_m": Z_MAX_M,
        "center_z_m": CENTER_Z_M,
        "half_width_m": round(float(HALF_WIDTH_M), 4),
        "panel_width_px": PANEL_W,
        "panel_height_px": PANEL_H,
        "sheet_width_px": sheet_w,
        "sheet_height_px": SHEET_H,
        "clay_hex": CLAY_HEX,
        "bg_hex": BG_HEX,
        "templates": {},
    }

    for entry in manifest["actors"]:
        key = entry["key"]
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.unit_settings.system = "METRIC"
        scene.unit_settings.scale_length = 1.0

        morphs = entry.get("body_morphs") or {}
        apose_rot = entry.get("apose_rotations_z_deg") or DEFAULT_APOSE_ROTATIONS_Z_DEG
        body_path = Path(entry["body_glb"])
        pos_rest, _, _, tris, _ = _evaluate_glb_mesh(body_path, morphs)
        _, _, vert_reg = apply_apose_skinning(body_path, pos_rest, tris, apose_rot)
        body_obj = _blender_import_baked(body_path, f"{key}_body", morphs)
        _blender_apply_apose_verts(body_obj, body_path, morphs, apose_rot)
        objs = [body_obj]

        if entry.get("head_glb"):
            head_path = Path(entry["head_glb"])
            head_obj = _blender_import_baked(head_path, f"{key}_head", morphs)
            _blender_apply_apose_verts(head_obj, head_path, morphs, apose_rot)
            objs.append(head_obj)

        clay_mat = bpy.data.materials.new("OasisOutfitTemplateClay")
        clay_mat.use_nodes = True
        nt = clay_mat.node_tree
        nt.nodes.clear()
        out_n = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.inputs["Base Color"].default_value = (*clay_lin, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.88
        for spec_name in ("Specular IOR Level", "Specular"):
            if spec_name in bsdf.inputs:
                bsdf.inputs[spec_name].default_value = 0.08
        nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])

        for ob in objs:
            ob.data.materials.clear()
            ob.data.materials.append(clay_mat)

        side_obj = _blender_build_armless_side_copy(bpy, bmesh, body_obj, vert_reg, clay_mat) if views == 3 else None
        if side_obj is not None:
            side_obj.hide_render = True

        scene.render.engine = "BLENDER_EEVEE"
        scene.render.film_transparent = True
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.view_settings.view_transform = "Standard"
        if hasattr(scene, "eevee") and hasattr(scene.eevee, "use_raytracing"):
            scene.eevee.use_raytracing = False

        world = bpy.data.worlds.new("OutfitTemplateWorld")
        world.use_nodes = True
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
            bg.inputs["Strength"].default_value = 0.68
        scene.world = world

        tgt = Vector((0.0, 0.0, CENTER_Z_M))
        side_lights: list[Any] = []
        for lname, loc, eng in [
            ("FrontKey", (1.2, -3.2, 2.05), 44.0),
            ("FrontFill", (-1.4, -3.0, 0.65), 30.0),
            ("BackKey", (-1.2, 3.2, 2.05), 44.0),
            ("BackFill", (1.4, 3.0, 0.65), 30.0),
            ("SideKey", (3.2, -1.2, 2.05), 44.0),
            ("SideFill", (3.0, 1.4, 0.65), 30.0),
        ]:
            ld = bpy.data.lights.new(lname, type="AREA")
            ld.energy = eng
            ld.size = 3.2
            ld.color = (1.0, 1.0, 1.0)
            lo = bpy.data.objects.new(lname, ld)
            eye_v = Vector(loc)
            lo.location = eye_v
            lo.rotation_euler = (tgt - eye_v).normalized().to_track_quat("-Z", "Y").to_euler()
            scene.collection.objects.link(lo)
            if lname.startswith("Side"):
                lo.hide_render = True
                side_lights.append(lo)

        cam_data = bpy.data.cameras.new("OrthoOutfitCam")
        cam_data.type = "ORTHO"
        cam_data.sensor_fit = "VERTICAL"
        cam_data.ortho_scale = ORTHO_SCALE_M
        cam_data.clip_start = 0.05
        cam_data.clip_end = 20.0
        cam_obj = bpy.data.objects.new("OrthoOutfitCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj

        for rjob in entry["renders"]:
            is_side = bool(rjob.get("hide_arms"))
            if side_obj is not None:
                body_obj.hide_render = is_side
                side_obj.hide_render = not is_side
            for sl in side_lights:
                sl.hide_render = not is_side
            eye = Vector(rjob["eye"])
            cam_obj.location = eye
            cam_obj.rotation_euler = (tgt - eye).normalized().to_track_quat("-Z", "Y").to_euler()
            scene.render.resolution_x = PANEL_W
            scene.render.resolution_y = PANEL_H
            scene.render.resolution_percentage = 100
            scene.render.filepath = str(rjob["raw_png"])
            bpy.ops.render.render(write_still=True)

        tpl_cal: dict[str, Any] = {
            "actor_spec": entry["spec"],
            "template_png": str(Path(entry["out_png"]).name),
            "views": views,
            "body_glb": str(body_path.resolve()),
            "head_glb": str(Path(entry["head_glb"]).resolve()) if entry.get("head_glb") else None,
            "body_morphs": morphs,
            "apose_rotations_z_deg": apose_rot,
            "front_box_px": [0, 0, PANEL_W, PANEL_H],
            "front_cam_eye_bl": [0.0, -3.5, CENTER_Z_M],
            "x_min_m": round(-HALF_WIDTH_M, 4),
            "x_max_m": round(HALF_WIDTH_M, 4),
            "z_min_m": Z_MIN_M,
            "z_max_m": Z_MAX_M,
        }
        if views == 3:
            tpl_cal.update({
                "side_box_px": [PANEL_W, 0, PANEL_W * 2, PANEL_H],
                "back_box_px": [PANEL_W * 2, 0, SHEET_W_3VIEW, PANEL_H],
                "side_cam_eye_bl": [3.5, 0.0, CENTER_Z_M],
                "back_cam_eye_bl": [0.0, 3.5, CENTER_Z_M],
                "z_side_min_m": round(-HALF_WIDTH_M, 4),
                "z_side_max_m": round(HALF_WIDTH_M, 4),
            })
        else:
            tpl_cal.update({
                "back_box_px": [PANEL_W, 0, SHEET_W, PANEL_H],
                "back_cam_eye_bl": [0.0, 3.5, CENTER_Z_M],
            })
        calibration["templates"][key] = tpl_cal

    cal_path = Path(manifest["calibration_path"])
    cal_path.parent.mkdir(parents=True, exist_ok=True)
    cal_path.write_text(json.dumps(calibration, indent=2), encoding="utf-8")


def render_outfit_templates(
    out_dir: Path,
    *,
    repo_root: Path = ROOT_DIR,
    blender_exe: str | Path | None = None,
    apose_rotations_z_deg: dict[str, float] | None = None,
    views: int = 3,
) -> dict[str, Path]:
    """Render pixel-locked full-body A-pose 3-view (Front|Side|Back) or 2-view templates & calibration JSON."""
    from oasis import forge3d
    from oasis.tools.hair_pipeline import resolve_actor_reference_assets
    from PIL import Image

    if views not in (2, 3):
        raise ValueError(f"views must be 2 or 3, got {views}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dcc = str(blender_exe or forge3d.detect_dcc_executable() or "blender")
    rot_map = dict(apose_rotations_z_deg or DEFAULT_APOSE_ROTATIONS_Z_DEG)

    tmp_dir = out_dir / "_tmp_outfit_work"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        actor_jobs = []
        comp_jobs = []
        output_paths: dict[str, Path] = {}

        for key, (spec, fname_3v) in TEMPLATE_PRESETS.items():
            assets = resolve_actor_reference_assets(spec, repo_root=repo_root)
            fname = fname_3v if views == 3 else fname_3v.replace("_3view.png", "_front_back.png")
            out_png = out_dir / fname
            f_raw = tmp_dir / f"{key}_front.png"
            s_raw = tmp_dir / f"{key}_side.png"
            b_raw = tmp_dir / f"{key}_back.png"
            renders = [{"eye": [0.0, -3.5, CENTER_Z_M], "raw_png": str(f_raw), "hide_arms": False}]
            if views == 3:
                renders.append({"eye": [3.5, 0.0, CENTER_Z_M], "raw_png": str(s_raw), "hide_arms": True})
            renders.append({"eye": [0.0, 3.5, CENTER_Z_M], "raw_png": str(b_raw), "hide_arms": False})
            actor_jobs.append({
                "key": key,
                "out_png": str(out_png),
                "apose_rotations_z_deg": rot_map,
                **assets,
                "renders": renders,
            })
            comp_jobs.append({
                "front_raw": str(f_raw),
                "side_raw": str(s_raw) if views == 3 else None,
                "back_raw": str(b_raw),
                "out_png": str(out_png),
            })
            output_paths[key] = out_png

        cal_path = out_dir / "outfit_template_calibration.json"
        manifest_path = tmp_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({"views": views, "actors": actor_jobs, "calibration_path": str(cal_path)}, indent=2),
            encoding="utf-8",
        )
        cmd = [
            dcc,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            "--blender-worker",
            "--manifest",
            str(manifest_path),
        ]
        res = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Blender outfit template render failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")

        sheet_w = SHEET_W_3VIEW if views == 3 else SHEET_W
        for cjob in comp_jobs:
            fg_f = Image.open(cjob["front_raw"]).convert("RGBA")
            fg_b = Image.open(cjob["back_raw"]).convert("RGBA")
            sheet = Image.new("RGBA", (sheet_w, SHEET_H), (*BG_SRGB_U8, 255))
            sheet.alpha_composite(fg_f, (0, 0))
            if cjob["side_raw"]:
                fg_s = Image.open(cjob["side_raw"]).convert("RGBA")
                sheet.alpha_composite(fg_s, (PANEL_W, 0))
                sheet.alpha_composite(fg_b, (PANEL_W * 2, 0))
            else:
                sheet.alpha_composite(fg_b, (PANEL_W, 0))
            out_png = Path(cjob["out_png"])
            out_png.parent.mkdir(parents=True, exist_ok=True)
            sheet.convert("RGB").save(out_png)

        output_paths["calibration"] = cal_path
        return output_paths
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Depth Buffer & Anatomical Region Helpers
# ---------------------------------------------------------------------------

def _rasterize_ortho_depth_buffers(
    pos: np.ndarray,
    tris: np.ndarray,
    *,
    width: int = PANEL_W,
    height: int = PANEL_H,
    x_min: float = -HALF_WIDTH_M,
    x_max: float = HALF_WIDTH_M,
    y_min: float = Z_MIN_M,
    y_max: float = Z_MAX_M,
) -> tuple[np.ndarray, np.ndarray]:
    """Rasterize Front (+Z_gltf max) and Back (-Z_gltf min) orthographic depth maps."""
    z_front = np.full((height, width), -1e6, dtype=np.float32)
    z_back = np.full((height, width), +1e6, dtype=np.float32)

    sx = float(width) / (x_max - x_min)
    sy = float(height) / (y_max - y_min)

    tri_p = pos[tris]
    valid_tri = (tri_p[:, :, 1].max(axis=1) >= y_min - 0.05) & (tri_p[:, :, 1].min(axis=1) <= y_max + 0.05)
    for ti in np.where(valid_tri)[0]:
        p0, p1, p2 = tri_p[ti]
        fx0, fy0 = (p0[0] - x_min) * sx, (y_max - p0[1]) * sy
        fx1, fy1 = (p1[0] - x_min) * sx, (y_max - p1[1]) * sy
        fx2, fy2 = (p2[0] - x_min) * sx, (y_max - p2[1]) * sy
        area = (fx1 - fx0) * (fy2 - fy0) - (fy1 - fy0) * (fx2 - fx0)
        if abs(area) < 1e-6:
            continue
        bx0 = max(0, int(math.floor(min(fx0, fx1, fx2))))
        bx1 = min(width - 1, int(math.ceil(max(fx0, fx1, fx2))))
        by0 = max(0, int(math.floor(min(fy0, fy1, fy2))))
        by1 = min(height - 1, int(math.ceil(max(fy0, fy1, fy2))))
        if bx1 < bx0 or by1 < by0:
            continue
        xs = np.arange(bx0, bx1 + 1, dtype=np.float64) + 0.5
        ys = np.arange(by0, by1 + 1, dtype=np.float64) + 0.5
        gx, gy = np.meshgrid(xs, ys)
        inv_a = 1.0 / area
        w0 = ((fx1 - gx) * (fy2 - gy) - (fy1 - gy) * (fx2 - gx)) * inv_a
        w1 = ((fx2 - gx) * (fy0 - gy) - (fy2 - gy) * (fx0 - gx)) * inv_a
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -0.01) & (w1 >= -0.01) & (w2 >= -0.01)
        if not np.any(inside):
            continue
        z_interp = (w0[inside] * p0[2] + w1[inside] * p1[2] + w2[inside] * p2[2]).astype(np.float32)

        sub_f = z_front[by0 : by1 + 1, bx0 : bx1 + 1]
        sub_f[inside] = np.maximum(sub_f[inside], z_interp)

        rx0 = width - 1 - bx1
        rx1 = width - 1 - bx0
        inside_b = inside[:, ::-1]
        z_interp_b = np.full_like(inside, -1e6, dtype=np.float32)
        z_interp_b[inside] = z_interp
        z_b_vals = z_interp_b[:, ::-1][inside_b]
        sub_b = z_back[by0 : by1 + 1, rx0 : rx1 + 1]
        sub_b[inside_b] = np.minimum(sub_b[inside_b], z_b_vals)

    return z_front, z_back


def _rasterize_ortho_side_depth_buffer(
    pos: np.ndarray,
    tris: np.ndarray,
    *,
    width: int = PANEL_W,
    height: int = PANEL_H,
    z_min: float = -HALF_WIDTH_M,
    z_max: float = HALF_WIDTH_M,
    y_min: float = Z_MIN_M,
    y_max: float = Z_MAX_M,
) -> np.ndarray:
    """Rasterize Side (+X camera facing -X, px=(z_max-z)*sx so Front +Z is LEFT, Back -Z is RIGHT) max X depth."""
    x_side = np.full((height, width), -1e6, dtype=np.float32)
    sx = float(width) / (z_max - z_min)
    sy = float(height) / (y_max - y_min)

    tri_p = pos[tris]
    valid_tri = (tri_p[:, :, 1].max(axis=1) >= y_min - 0.05) & (tri_p[:, :, 1].min(axis=1) <= y_max + 0.05)
    for ti in np.where(valid_tri)[0]:
        p0, p1, p2 = tri_p[ti]
        fx0, fy0 = (z_max - p0[2]) * sx, (y_max - p0[1]) * sy
        fx1, fy1 = (z_max - p1[2]) * sx, (y_max - p1[1]) * sy
        fx2, fy2 = (z_max - p2[2]) * sx, (y_max - p2[1]) * sy
        area = (fx1 - fx0) * (fy2 - fy0) - (fy1 - fy0) * (fx2 - fx0)
        if abs(area) < 1e-6:
            continue
        bx0 = max(0, int(math.floor(min(fx0, fx1, fx2))))
        bx1 = min(width - 1, int(math.ceil(max(fx0, fx1, fx2))))
        by0 = max(0, int(math.floor(min(fy0, fy1, fy2))))
        by1 = min(height - 1, int(math.ceil(max(fy0, fy1, fy2))))
        if bx1 < bx0 or by1 < by0:
            continue
        xs = np.arange(bx0, bx1 + 1, dtype=np.float64) + 0.5
        ys = np.arange(by0, by1 + 1, dtype=np.float64) + 0.5
        gx, gy = np.meshgrid(xs, ys)
        inv_a = 1.0 / area
        w0 = ((fx1 - gx) * (fy2 - gy) - (fy1 - gy) * (fx2 - gx)) * inv_a
        w1 = ((fx2 - gx) * (fy0 - gy) - (fy2 - gy) * (fx0 - gx)) * inv_a
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -0.01) & (w1 >= -0.01) & (w2 >= -0.01)
        if not np.any(inside):
            continue
        x_interp = (w0[inside] * p0[0] + w1[inside] * p1[0] + w2[inside] * p2[0]).astype(np.float32)
        sub = x_side[by0 : by1 + 1, bx0 : bx1 + 1]
        sub[inside] = np.maximum(sub[inside], x_interp)
    return x_side


# ---------------------------------------------------------------------------
# Auto-Registration & Mannequin-Diff Extraction
# ---------------------------------------------------------------------------

def _row_width_profile(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute per-row (has_fg, center_x, width) from a binary (H, W) silhouette mask."""
    h, w = mask.shape
    has = mask.any(axis=1)
    cx = np.zeros(h, dtype=np.float64)
    wd = np.zeros(h, dtype=np.float64)
    cols = np.arange(w, dtype=np.float64)
    for y in np.where(has)[0]:
        xs = cols[mask[y]]
        cx[y] = 0.5 * (xs[0] + xs[-1])
        wd[y] = xs[-1] - xs[0]
    return has, cx, wd


def _register_half_to_ref(
    paint_rgb: np.ndarray,
    ref_mask: np.ndarray,
) -> np.ndarray:
    """Register painted RGB half (H, W, 3) cleanly to reference full-body A-pose silhouette mask."""
    import cv2
    from PIL import Image

    h, w = ref_mask.shape
    if paint_rgb.shape[:2] != (h, w):
        paint_rgb = np.array(
            Image.fromarray(paint_rgb).resize((w, h), Image.Resampling.BILINEAR),
            dtype=np.uint8,
        )

    border = np.vstack([
        paint_rgb[:16, :].reshape(-1, 3),
        paint_rgb[-16:, :].reshape(-1, 3),
        paint_rgb[:, :12].reshape(-1, 3),
        paint_rgb[:, -12:].reshape(-1, 3),
    ]).astype(np.float64)
    bg_est = np.median(border, axis=0)
    d_bg = np.linalg.norm(paint_rgb.astype(np.float64) - bg_est[None, None, :], axis=2)
    m_paint = d_bg > 22.0
    num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(m_paint.astype(np.uint8), connectivity=8)
    clean = np.zeros_like(m_paint)
    for cid in range(1, num_cc):
        if stats[cid, cv2.CC_STAT_AREA] >= 150:
            clean[labels == cid] = True
    m_paint = clean

    has_r, cx_r, wd_r = _row_width_profile(ref_mask)
    has_p, cx_p, wd_p = _row_width_profile(m_paint)
    if not np.any(has_r) or not np.any(has_p):
        return paint_rgb

    r_rows = np.where(has_r & (wd_r < 0.98 * w) & (wd_r > 20.0))[0]
    p_rows = np.where(has_p & (wd_p < 0.98 * w) & (wd_p > 20.0))[0]
    if len(r_rows) < 20 or len(p_rows) < 20:
        return paint_rgb

    r_wd_norm = wd_r / np.maximum(np.median(wd_r[r_rows]), 1.0)
    p_wd_norm = wd_p / np.maximum(np.median(wd_p[p_rows]), 1.0)

    r_top = float(np.where(has_r)[0][0])
    p_top = float(np.where(has_p)[0][0])
    ty0 = r_top - p_top

    best_score = -1e9
    best_sy, best_ty = 1.0, ty0
    sample_ys = np.arange(0, h, 8, dtype=np.float64)
    r_samp = np.interp(sample_ys, np.arange(h), r_wd_norm * has_r.astype(np.float64))

    for sy in np.linspace(0.90, 1.12, 23):
        base_ty = r_top - sy * p_top
        for dty in np.linspace(-64.0, 64.0, 33):
            ty = base_ty + dty
            src_y = (sample_ys - ty) / sy
            valid_y = (src_y >= 0.0) & (src_y <= h - 1.0)
            p_samp = np.where(
                valid_y,
                np.interp(np.clip(src_y, 0.0, h - 1.0), np.arange(h), p_wd_norm * has_p.astype(np.float64)),
                0.0,
            )
            diff = np.abs(r_samp - p_samp).mean()
            score = -diff - 0.015 * abs(dty) / 64.0
            if score > best_score:
                best_score = score
                best_sy, best_ty = float(sy), float(ty)

    src_y_rows = (r_rows.astype(np.float64) - best_ty) / best_sy
    in_b = (src_y_rows >= 0) & (src_y_rows < h - 1)
    r_eval = r_rows[in_b]
    p_idx = np.clip(np.round(src_y_rows[in_b]).astype(int), 0, h - 1)
    both_fg = has_p[p_idx] & (wd_p[p_idx] < 0.98 * w) & (wd_p[p_idx] > 20.0)
    if np.sum(both_fg) >= 20:
        sx = float(np.clip(np.median(wd_r[r_eval[both_fg]] / wd_p[p_idx[both_fg]]), 0.88, 1.14))
        tx = float(np.median(cx_r[r_eval[both_fg]] - sx * cx_p[p_idx[both_fg]]))
    else:
        sx, tx = best_sy, float(np.median(cx_r[r_rows]) - best_sy * np.median(cx_p[p_rows]))

    if abs(sx - 1.0) < 0.008 and abs(best_sy - 1.0) < 0.008 and abs(tx) < 2.0 and abs(best_ty) < 2.0:
        return paint_rgb

    mat = np.array([[sx, 0.0, tx], [0.0, best_sy, best_ty]], dtype=np.float32)
    return cv2.warpAffine(
        paint_rgb,
        mat,
        (w, h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=BG_SRGB_U8,
    )


def register_and_extract_garment(
    painted_path: Path,
    ref_front_mask: np.ndarray,
    ref_back_mask: np.ndarray,
    ref_template_rgb: np.ndarray | None = None,
    ref_side_mask: np.ndarray | None = None,
    mirror_alpha: str = "none",
) -> tuple[np.ndarray, np.ndarray]:
    """Load painted Front+Back (or 3-view Front|Side|Back) PNG, auto-register panels, and extract (rgb_f32, alpha_f32)."""
    import cv2
    from PIL import Image

    im = Image.open(painted_path)
    arr = np.array(im.convert("RGBA"), dtype=np.uint8)
    has_pre_alpha = bool(im.mode == "RGBA" and np.mean(arr[:, :, 3] < 245) > 0.20)
    is_3view = ref_side_mask is not None
    target_w = SHEET_W_3VIEW if is_3view else SHEET_W

    if arr.shape[:2] != (SHEET_H, target_w):
        arr = np.array(
            Image.fromarray(arr, mode="RGBA").resize((target_w, SHEET_H), Image.Resampling.BILINEAR),
            dtype=np.uint8,
        )

    if has_pre_alpha:
        return arr[:, :, :3].astype(np.float32) / 255.0, arr[:, :, 3].astype(np.float32) / 255.0

    if is_3view and ref_side_mask is not None:
        f_rgb = arr[:, :PANEL_W, :3]
        s_rgb = arr[:, PANEL_W : PANEL_W * 2, :3]
        b_rgb = arr[:, PANEL_W * 2 :, :3]
        f_rgb_reg = _register_half_to_ref(f_rgb, ref_front_mask)
        s_rgb_reg = _register_half_to_ref(s_rgb, ref_side_mask)
        b_rgb_reg = _register_half_to_ref(b_rgb, ref_back_mask)
        reg_rgb = np.hstack([f_rgb_reg, s_rgb_reg, b_rgb_reg])
        ref_mask_full = np.hstack([ref_front_mask, ref_side_mask, ref_back_mask])
    else:
        f_rgb, b_rgb = arr[:, :PANEL_W, :3], arr[:, PANEL_W:, :3]
        f_rgb_reg = _register_half_to_ref(f_rgb, ref_front_mask)
        b_rgb_reg = _register_half_to_ref(b_rgb, ref_back_mask)
        reg_rgb = np.hstack([f_rgb_reg, b_rgb_reg])
        ref_mask_full = np.hstack([ref_front_mask, ref_back_mask])
    sil_mask = cv2.dilate(ref_mask_full.astype(np.uint8), np.ones((5, 5), np.uint8), iterations=1) > 0

    rgb_f = reg_rgb.astype(np.float64)
    if ref_template_rgb is None or ref_template_rgb.shape != reg_rgb.shape:
        ref_t = np.full_like(rgb_f, np.array(CLAY_SRGB_U8, dtype=np.float64)[None, None, :])
    else:
        ref_t = ref_template_rgb.astype(np.float64)

    chroma = np.max(rgb_f, axis=2) - np.min(rgb_f, axis=2)
    lum_p = rgb_f.mean(axis=2)
    lum_t = ref_t.mean(axis=2)

    skin_cand = ref_mask_full & (chroma < 20.0) & (np.abs(lum_p - lum_t) < 42.0) & (lum_t > 65.0)
    matched_ref = ref_t.copy()
    if np.sum(skin_cand) >= 500:
        for ch in range(3):
            x_r = ref_t[:, :, ch][skin_cand]
            y_p = rgb_f[:, :, ch][skin_cand]
            med_x = float(np.median(x_r))
            med_y = float(np.median(y_p))
            std_x = float(np.std(x_r)) + 1e-6
            slope = float(np.clip(np.cov(x_r, y_p)[0, 1] / (std_x * std_x), 0.75, 1.30))
            bias = med_y - slope * med_x
            matched_ref[:, :, ch] = np.clip(slope * ref_t[:, :, ch] + bias, 0.0, 255.0)

    # Dilate interior template clay RGB outward across 8px border so minor silhouette shifts compare clay vs clay
    clay_fill = ref_mask_full.copy()
    for _ in range(8):
        grown = np.zeros_like(clay_fill)
        acc = np.zeros_like(matched_ref)
        cnt = np.zeros(clay_fill.shape, dtype=np.float64)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            s_y0, s_y1 = max(0, -dy), matched_ref.shape[0] - max(0, dy)
            s_x0, s_x1 = max(0, -dx), matched_ref.shape[1] - max(0, dx)
            d_y0, d_y1 = max(0, dy), matched_ref.shape[0] - max(0, -dy)
            d_x0, d_x1 = max(0, dx), matched_ref.shape[1] - max(0, -dx)
            ok = clay_fill[s_y0:s_y1, s_x0:s_x1]
            acc[d_y0:d_y1, d_x0:d_x1][ok] += matched_ref[s_y0:s_y1, s_x0:s_x1][ok]
            cnt[d_y0:d_y1, d_x0:d_x1][ok] += 1.0
        grow = (~clay_fill) & (cnt > 0)
        if not np.any(grow):
            break
        matched_ref[grow] = acc[grow] / cnt[grow, None]
        clay_fill[grow] = True

    d_clay = np.linalg.norm(rgb_f - matched_ref, axis=2)
    signed_lum_diff = lum_p - matched_ref.mean(axis=2)
    # Suppress achromatic clay/bg-edge shadows on silhouettes while keeping colored, true bright-white highlights, and pure-black garments
    achromatic_white = (chroma < 13.5) & (lum_p >= 195.0) & (signed_lum_diff >= 26.0)
    achromatic_black = (chroma < 13.5) & (lum_p <= 52.0) & (-signed_lum_diff >= 42.0)
    is_neutral_clay = (chroma < 13.5) & (~achromatic_white) & (~achromatic_black)
    score = np.where(is_neutral_clay, 0.0, np.maximum(d_clay / 22.0, chroma / 18.0))

    bg_est = np.median(
        np.vstack([rgb_f[:16, :, :].reshape(-1, 3), rgb_f[-16:, :, :].reshape(-1, 3)]),
        axis=0,
    )
    d_bg = np.linalg.norm(rgb_f - bg_est[None, None, :], axis=2)
    in_fg = sil_mask & ((d_bg > 18.0) | ref_mask_full)

    alpha = np.where(in_fg, np.clip((score - 0.78) / 0.42, 0.0, 1.0), 0.0).astype(np.float32)

    # Restore enclosed/bridged metallic & silver specular highlights inside painted garments
    garment_core = alpha > 0.45
    h_ncc, h_lbl, h_st, _ = cv2.connectedComponentsWithStats((~garment_core).astype(np.uint8), connectivity=4)
    enclosed_hole = np.zeros_like(garment_core)
    for hid in range(1, h_ncc):
        x0_h = int(h_st[hid, cv2.CC_STAT_LEFT])
        y0_h = int(h_st[hid, cv2.CC_STAT_TOP])
        w_h = int(h_st[hid, cv2.CC_STAT_WIDTH])
        h_h = int(h_st[hid, cv2.CC_STAT_HEIGHT])
        touches_border = (x0_h == 0) or (y0_h == 0) or (x0_h + w_h >= garment_core.shape[1]) or (y0_h + h_h >= garment_core.shape[0])
        if (not touches_border) and int(h_st[hid, cv2.CC_STAT_AREA]) <= 350:
            enclosed_hole[h_lbl == hid] = True
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    closed_tight = cv2.morphologyEx(garment_core.astype(np.uint8), cv2.MORPH_CLOSE, k_close) > 0
    bridge_spec = in_fg & closed_tight & (alpha < 0.85) & (d_clay >= 10.0)
    alpha = np.where(in_fg & enclosed_hole, 1.0, alpha).astype(np.float32)
    alpha = np.where(bridge_spec, np.maximum(alpha, np.clip((d_clay - 6.0) / 10.0, 0.0, 1.0)), alpha).astype(np.float32)

    bin_a = (alpha > 0.30).astype(np.uint8)
    num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(bin_a, connectivity=8)
    keep = np.zeros_like(bin_a, dtype=bool)
    for cid in range(1, num_cc):
        if stats[cid, cv2.CC_STAT_AREA] >= 12:
            keep[labels == cid] = True
    keep_edge = cv2.dilate(keep.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1) > 0
    alpha = np.where(keep_edge & (alpha >= 0.12), alpha, 0.0).astype(np.float32)

    # Zero-halo clay color de-matting on anti-aliased transition border pixels
    aa_edge = (alpha > 0.08) & (alpha < 0.96)
    a3 = np.maximum(alpha[:, :, None], 0.35)
    rgb_clean = np.where(
        aa_edge[:, :, None],
        np.clip((rgb_f - (1.0 - alpha[:, :, None]) * matched_ref) / a3, 0.0, 255.0),
        rgb_f,
    )

    if mirror_alpha in ("right", "left"):
        half_w = PANEL_W // 2
        f_a_sub = alpha[:, :PANEL_W]
        b_start = (PANEL_W * 2) if (is_3view and ref_side_mask is not None) else PANEL_W
        b_a_sub = alpha[:, b_start : b_start + PANEL_W]
        if mirror_alpha == "right":
            # Image-left (x < 512) is character Right (-X) in Front; image-right (x >= 512) is character Right (-X) in Back
            f_a_sub[:, half_w:] = f_a_sub[:, :half_w][:, ::-1]
            b_a_sub[:, :half_w] = b_a_sub[:, half_w:][:, ::-1]
        else:
            f_a_sub[:, :half_w] = f_a_sub[:, half_w:][:, ::-1]
            b_a_sub[:, half_w:] = b_a_sub[:, :half_w][:, ::-1]

    return (rgb_clean / 255.0).astype(np.float32), alpha


# ---------------------------------------------------------------------------
# UV Texture Baking (4x Supersampled + A-Pose Raycast + Region-Aware Seam Wrap)
# ---------------------------------------------------------------------------

def _bilinear_sample(arr: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
    h, w = arr.shape[:2]
    x = np.clip(px, 0.0, float(w - 1))
    y = np.clip(py, 0.0, float(h - 1))
    x0 = np.floor(x).astype(np.int32)
    y0 = np.floor(y).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = (x - x0).astype(np.float32)
    fy = (y - y0).astype(np.float32)
    if arr.ndim == 2:
        v00, v10, v01, v11 = arr[y0, x0], arr[y0, x1], arr[y1, x0], arr[y1, x1]
        return ((1 - fx) * (1 - fy) * v00 + fx * (1 - fy) * v10 + (1 - fx) * fy * v01 + fx * fy * v11).astype(np.float32)
    fx = fx[:, None]
    fy = fy[:, None]
    v00, v10, v01, v11 = arr[y0, x0], arr[y0, x1], arr[y1, x0], arr[y1, x1]
    return ((1 - fx) * (1 - fy) * v00 + fx * (1 - fy) * v10 + (1 - fx) * fy * v01 + fx * fy * v11).astype(np.float32)


def _compute_side_edge_columns(ref_mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-row [left_interior_x, right_interior_x] inside a region silhouette (inset 2px inward)."""
    h, w = ref_mask.shape
    left_x = np.full(h, -1.0, dtype=np.float32)
    right_x = np.full(h, -1.0, dtype=np.float32)
    cols = np.arange(w)
    for y in range(h):
        xs = cols[ref_mask[y]]
        if len(xs) >= 8:
            left_x[y] = float(min(xs[-1], xs[0] + 2))
            right_x[y] = float(max(xs[0], xs[-1] - 2))
    return left_x, right_x


def _dilate_uv_gutter_and_rgb(rgba_u8: np.ndarray, uv_hit_mask: np.ndarray, gutter_px: int = 3, rgb_px: int = 8) -> np.ndarray:
    """Bleed RGBA into UV-empty gutter (preventing cutout seam cracks), then dilate RGB-only past alpha edges."""
    out = rgba_u8.copy()
    filled_g = uv_hit_mask.copy()
    for _ in range(gutter_px):
        grow_mask = ~filled_g
        if not np.any(grow_mask):
            break
        acc = np.zeros(out.shape, dtype=np.int32)
        cnt = np.zeros(filled_g.shape, dtype=np.int32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            s_y0, s_y1 = max(0, -dy), out.shape[0] - max(0, dy)
            s_x0, s_x1 = max(0, -dx), out.shape[1] - max(0, dx)
            d_y0, d_y1 = max(0, dy), out.shape[0] - max(0, -dy)
            d_x0, d_x1 = max(0, dx), out.shape[1] - max(0, -dx)
            nbr_ok = filled_g[s_y0:s_y1, s_x0:s_x1]
            acc[d_y0:d_y1, d_x0:d_x1][nbr_ok] += out[s_y0:s_y1, s_x0:s_x1][nbr_ok]
            cnt[d_y0:d_y1, d_x0:d_x1][nbr_ok] += 1
        grow = grow_mask & (cnt > 0)
        if not np.any(grow):
            break
        out[grow] = (acc[grow] // cnt[grow, None]).astype(np.uint8)
        filled_g[grow] = True
    return _dilate_rgb_only(out, radius_px=rgb_px)


def _dilate_rgb_only(rgba_u8: np.ndarray, radius_px: int = 8) -> np.ndarray:
    """Seed RGB dilation from confident opaque texels so AA edges and gutters inherit pure garment RGB."""
    out = rgba_u8.copy()
    filled = out[:, :, 3] >= 165
    if not np.any(filled):
        filled = out[:, :, 3] > 0
    rgb = out[:, :, :3].copy()
    for _ in range(radius_px):
        if np.all(filled):
            break
        acc = np.zeros(rgb.shape, dtype=np.int32)
        cnt = np.zeros(filled.shape, dtype=np.int32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            s_y0, s_y1 = max(0, -dy), rgb.shape[0] - max(0, dy)
            s_x0, s_x1 = max(0, -dx), rgb.shape[1] - max(0, dx)
            d_y0, d_y1 = max(0, dy), rgb.shape[0] - max(0, -dy)
            d_x0, d_x1 = max(0, dx), rgb.shape[1] - max(0, -dx)
            nbr_ok = filled[s_y0:s_y1, s_x0:s_x1]
            acc[d_y0:d_y1, d_x0:d_x1][nbr_ok] += rgb[s_y0:s_y1, s_x0:s_x1][nbr_ok]
            cnt[d_y0:d_y1, d_x0:d_x1][nbr_ok] += 1
        grow = (~filled) & (cnt > 0)
        if not np.any(grow):
            break
        rgb[grow] = (acc[grow] // cnt[grow, None]).astype(np.uint8)
        filled[grow] = True
    out[:, :, :3] = rgb
    return out


def render_uv_guide_png(shell_glb: Path, out_png: Path, tex_size: int = TEX_SIZE) -> Path:
    """Render a crisp 2048x2048 UV layout guide PNG showing all shell islands (including neck sleeve)."""
    from PIL import Image, ImageDraw

    g, bdata = _read_glb(shell_glb)
    pr = g["meshes"][0]["primitives"][0]
    uv = _acc_view(g, bdata, pr["attributes"]["TEXCOORD_0"]).astype(np.float64)
    tris = _acc_view(g, bdata, pr["indices"]).reshape(-1, 3).astype(np.int32)

    img = Image.new("RGB", (tex_size, tex_size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    s = float(tex_size - 1)
    for i0, i1, i2 in tris:
        pts = [
            (uv[i0, 0] * s, uv[i0, 1] * s),
            (uv[i1, 0] * s, uv[i1, 1] * s),
            (uv[i2, 0] * s, uv[i2, 1] * s),
        ]
        draw.polygon(pts, fill=(238, 240, 244), outline=(42, 46, 54))
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return out_png


def bake_shell_outfit(
    *,
    body_glb: Path,
    painted_path: Path,
    out_tex_path: Path,
    body_morphs: dict[str, float] | None = None,
    template_png_path: Path | None = None,
    out_shell_glb: Path | None = None,
    shell_offset_m: float = 0.0012,
    shell_roughness: float = 0.42,
    proj_bounds: dict[str, Any] | None = None,
    apose_rotations_z_deg: dict[str, float] | None = None,
    head_glb: Path | None = None,
    mirror_alpha: str = "none",
) -> dict[str, Any]:
    """Bake A-pose painted 3-view (Front|Side|Back) or 2-view (Front|Back) PNG onto (body + neck) shell UV space."""
    from PIL import Image

    pb = proj_bounds or {}
    x_min = float(pb.get("x_min_m", -HALF_WIDTH_M))
    x_max = float(pb.get("x_max_m", HALF_WIDTH_M))
    y_min = float(pb.get("z_min_m", Z_MIN_M))
    y_max = float(pb.get("z_max_m", Z_MAX_M))
    rot_map = apose_rotations_z_deg or pb.get("apose_rotations_z_deg") or DEFAULT_APOSE_ROTATIONS_Z_DEG

    eff_head_glb = head_glb
    if eff_head_glb is None and pb.get("head_glb"):
        cand_h = Path(str(pb["head_glb"]))
        if cand_h.is_file():
            eff_head_glb = cand_h

    comb = _build_combined_shell_arrays(body_glb, head_glb=eff_head_glb, body_morphs=body_morphs)
    pos_rest = comb["pos_eval"]
    uv = comb["uv"]
    tris = comb["tris"]
    n_body_verts = int(comb["n_body_verts"])

    if out_shell_glb is not None:
        build_conformed_shell(
            body_glb,
            out_shell_glb,
            head_glb=eff_head_glb,
            body_morphs=body_morphs,
            shell_offset_m=shell_offset_m,
            roughness=shell_roughness,
        )

    # Evaluate exact A-pose geometry across combined (body + neck sleeve) for projection & occlusion
    pos_apose, wn_apose, vert_reg = apply_apose_skinning(
        comb["g"],
        pos_rest,
        tris,
        rot_map,
        bdata=comb["bdata"],
        jnt_override=comb["jnt"],
        wgt_override=comb["wgt"],
    )
    if len(pos_apose) > n_body_verts:
        vert_reg[n_body_verts:] = REG_TORSO

    with Image.open(painted_path) as pim:
        p_w, p_h = pim.size
    is_3view = (float(p_w) / max(float(p_h), 1.0)) >= 1.30

    z_front_buf, z_back_buf = _rasterize_ortho_depth_buffers(
        pos_apose,
        tris,
        width=PANEL_W,
        height=PANEL_H,
        x_min=x_min,
        x_max=x_max,
        y_min=y_min,
        y_max=y_max,
    )
    geo_front_mask = z_front_buf > -1e5
    geo_back_mask = z_back_buf < 1e5

    keep_side_tri = (
        (vert_reg[tris[:, 0]] != REG_ARM_L)
        & (vert_reg[tris[:, 0]] != REG_ARM_R)
        & (vert_reg[tris[:, 1]] != REG_ARM_L)
        & (vert_reg[tris[:, 1]] != REG_ARM_R)
        & (vert_reg[tris[:, 2]] != REG_ARM_L)
        & (vert_reg[tris[:, 2]] != REG_ARM_R)
    )
    x_side_buf = _rasterize_ortho_side_depth_buffer(
        pos_apose,
        tris[keep_side_tri],
        width=PANEL_W,
        height=PANEL_H,
        z_min=float(pb.get("z_side_min_m", x_min)),
        z_max=float(pb.get("z_side_max_m", x_max)),
        y_min=y_min,
        y_max=y_max,
    ) if is_3view else None
    geo_side_mask = (x_side_buf > -1e5) if x_side_buf is not None else None

    target_sheet_w = SHEET_W_3VIEW if is_3view else SHEET_W
    ref_t_rgb = None
    if template_png_path is not None and Path(template_png_path).is_file():
        t_im = Image.open(template_png_path).convert("RGB")
        if (float(t_im.size[0]) / max(float(t_im.size[1]), 1.0) >= 1.30) == is_3view:
            if t_im.size != (target_sheet_w, SHEET_H):
                t_im = t_im.resize((target_sheet_w, SHEET_H), Image.Resampling.BILINEAR)
            ref_t_rgb = np.array(t_im, dtype=np.uint8)

    # Combine full head silhouette into alignment masks when head_glb was rendered in template
    align_front_mask = geo_front_mask
    align_back_mask = geo_back_mask
    align_side_mask = geo_side_mask
    if eff_head_glb is not None and eff_head_glb.is_file():
        h_pos, _, _, h_tris, _ = _evaluate_glb_mesh(eff_head_glb, body_morphs)
        h_apose, _, _ = apply_apose_skinning(eff_head_glb, h_pos, h_tris, rot_map)
        hz_f, hz_b = _rasterize_ortho_depth_buffers(
            h_apose,
            h_tris,
            width=PANEL_W,
            height=PANEL_H,
            x_min=x_min,
            x_max=x_max,
            y_min=y_min,
            y_max=y_max,
        )
        align_front_mask = align_front_mask | (hz_f > -1e5)
        align_back_mask = align_back_mask | (hz_b < 1e5)
        if align_side_mask is not None:
            hx_s = _rasterize_ortho_side_depth_buffer(
                h_apose,
                h_tris,
                width=PANEL_W,
                height=PANEL_H,
                z_min=float(pb.get("z_side_min_m", x_min)),
                z_max=float(pb.get("z_side_max_m", x_max)),
                y_min=y_min,
                y_max=y_max,
            )
            align_side_mask = align_side_mask | (hx_s > -1e5)

    paint_rgb, paint_alpha = register_and_extract_garment(
        painted_path,
        align_front_mask,
        align_back_mask,
        ref_template_rgb=ref_t_rgb,
        ref_side_mask=align_side_mask,
        mirror_alpha=mirror_alpha,
    )
    if is_3view:
        f_rgb, s_rgb, b_rgb = paint_rgb[:, :PANEL_W, :], paint_rgb[:, PANEL_W : PANEL_W * 2, :], paint_rgb[:, PANEL_W * 2 :, :]
        f_alp, s_alp, b_alp = paint_alpha[:, :PANEL_W], paint_alpha[:, PANEL_W : PANEL_W * 2], paint_alpha[:, PANEL_W * 2 :]
    else:
        f_rgb, b_rgb = paint_rgb[:, :PANEL_W, :], paint_rgb[:, PANEL_W:, :]
        f_alp, b_alp = paint_alpha[:, :PANEL_W], paint_alpha[:, PANEL_W:]
        s_rgb = s_alp = None

    # Per-region silhouette edge lookup tables (5 anatomical regions)
    # Use majority vertex vote so shoulder/hip seam triangles stay unbroken inside REG_TORSO without pulling limb triangles in.
    tri_vert_reg = vert_reg[tris]
    tri_reg = np.max(tri_vert_reg, axis=1)
    tri_reg[np.sum(tri_vert_reg == REG_TORSO, axis=1) >= 2] = REG_TORSO
    f_left_edges = np.full((5, PANEL_H), -1.0, dtype=np.float32)
    f_right_edges = np.full((5, PANEL_H), -1.0, dtype=np.float32)
    b_left_edges = np.full((5, PANEL_H), -1.0, dtype=np.float32)
    b_right_edges = np.full((5, PANEL_H), -1.0, dtype=np.float32)
    for r_id in range(5):
        rmask = tri_reg == r_id
        if not np.any(rmask):
            continue
        rz_f, rz_b = _rasterize_ortho_depth_buffers(
            pos_apose,
            tris[rmask],
            width=PANEL_W,
            height=PANEL_H,
            x_min=x_min,
            x_max=x_max,
            y_min=y_min,
            y_max=y_max,
        )
        f_left_edges[r_id], f_right_edges[r_id] = _compute_side_edge_columns(rz_f > -1e5)
        b_left_edges[r_id], b_right_edges[r_id] = _compute_side_edge_columns(rz_b < 1e5)

    # Rasterize rest UVs into 4096x4096 (2x2 supersampled) A-pose world/normal/region buffers
    hi_res = TEX_SIZE * SUPERSAMPLE
    pos_buf = np.zeros((hi_res, hi_res, 3), dtype=np.float32)
    nrm_buf = np.zeros((hi_res, hi_res, 3), dtype=np.float32)
    reg_buf = np.zeros((hi_res, hi_res), dtype=np.int32)
    hit_mask = np.zeros((hi_res, hi_res), dtype=bool)

    tri_p = pos_apose[tris]
    cand = np.where((tri_p[:, :, 1].max(axis=1) >= y_min - 0.03) & (tri_p[:, :, 1].min(axis=1) <= y_max + 0.03))[0]
    for ti in cand:
        i0, i1, i2 = tris[ti]
        uv0, uv1, uv2 = uv[i0] * hi_res, uv[i1] * hi_res, uv[i2] * hi_res
        p0, p1, p2 = pos_apose[i0], pos_apose[i1], pos_apose[i2]
        n0, n1, n2 = wn_apose[i0], wn_apose[i1], wn_apose[i2]

        area = (uv1[0] - uv0[0]) * (uv2[1] - uv0[1]) - (uv1[1] - uv0[1]) * (uv2[0] - uv0[0])
        if abs(area) < 1e-6:
            continue
        x0 = max(0, int(math.floor(min(uv0[0], uv1[0], uv2[0])) - 1))
        x1 = min(hi_res - 1, int(math.ceil(max(uv0[0], uv1[0], uv2[0])) + 1))
        y0 = max(0, int(math.floor(min(uv0[1], uv1[1], uv2[1])) - 1))
        y1 = min(hi_res - 1, int(math.ceil(max(uv0[1], uv1[1], uv2[1])) + 1))
        if x1 < x0 or y1 < y0:
            continue

        xs = np.arange(x0, x1 + 1, dtype=np.float64) + 0.5
        ys = np.arange(y0, y1 + 1, dtype=np.float64) + 0.5
        gx, gy = np.meshgrid(xs, ys)
        inv_a = 1.0 / area
        w0 = ((uv1[0] - gx) * (uv2[1] - gy) - (uv1[1] - gy) * (uv2[0] - gx)) * inv_a
        w1 = ((uv2[0] - gx) * (uv0[1] - gy) - (uv2[1] - gy) * (uv0[0] - gx)) * inv_a
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -0.002) & (w1 >= -0.002) & (w2 >= -0.002)
        if not np.any(inside):
            continue

        iw0 = np.clip(w0[inside], 0.0, 1.0)[:, None]
        iw1 = np.clip(w1[inside], 0.0, 1.0)[:, None]
        iw2 = np.clip(w2[inside], 0.0, 1.0)[:, None]
        iw_sum = np.maximum(iw0 + iw1 + iw2, 1e-8)
        pts_3d = (iw0 * p0 + iw1 * p1 + iw2 * p2) / iw_sum
        nrm_3d = iw0 * n0 + iw1 * n1 + iw2 * n2
        nrm_3d = nrm_3d / np.maximum(np.linalg.norm(nrm_3d, axis=1, keepdims=True), 1e-8)

        pos_buf[y0 : y1 + 1, x0 : x1 + 1][inside] = pts_3d.astype(np.float32)
        nrm_buf[y0 : y1 + 1, x0 : x1 + 1][inside] = nrm_3d.astype(np.float32)
        reg_buf[y0 : y1 + 1, x0 : x1 + 1][inside] = int(tri_reg[ti])
        hit_mask[y0 : y1 + 1, x0 : x1 + 1][inside] = True

    hy, hx = np.where(hit_mask)
    P = pos_buf[hy, hx]
    N = nrm_buf[hy, hx]
    R = reg_buf[hy, hx]

    sx = float(PANEL_W) / (x_max - x_min)
    sy = float(PANEL_H) / (y_max - y_min)

    in_frame = (P[:, 0] >= x_min) & (P[:, 0] <= x_max) & (P[:, 1] >= y_min) & (P[:, 1] <= y_max)
    px_f = (P[:, 0] - x_min) * sx
    px_b = (x_max - P[:, 0]) * sx
    py = (y_max - P[:, 1]) * sy

    ix_f = np.clip(np.round(px_f - 0.5).astype(np.int32), 0, PANEL_W - 1)
    ix_b = np.clip(np.round(px_b - 0.5).astype(np.int32), 0, PANEL_W - 1)
    iy = np.clip(np.round(py - 0.5).astype(np.int32), 0, PANEL_H - 1)

    import cv2

    k3 = np.ones((3, 3), np.uint8)
    z_front_vis = cv2.erode(np.where(geo_front_mask, z_front_buf, np.float32(1e6)), k3)
    z_front_vis = np.where(geo_front_mask, np.minimum(z_front_buf, z_front_vis), z_front_buf)
    z_back_vis = cv2.dilate(np.where(geo_back_mask, z_back_buf, np.float32(-1e6)), k3)
    z_back_vis = np.where(geo_back_mask, np.maximum(z_back_buf, z_back_vis), z_back_buf)

    # Smooth curvature-aware grazing visibility (never reject whole triangles by flat normal)
    grazing_tol = 0.012 + 0.045 * (1.0 - np.clip(np.abs(N[:, 2]), 0.0, 1.0))
    vis_front = in_frame & (N[:, 2] > 0.02) & (P[:, 2] >= z_front_vis[iy, ix_f] - grazing_tol)
    vis_back = in_frame & (N[:, 2] < -0.02) & (P[:, 2] <= z_back_vis[iy, ix_b] + grazing_tol)

    # Strict upper medial inner-thigh guard (prevents cross-leg contamination while preserving inner sleeves)
    sign_x = np.where(P[:, 0] >= 0.0, 1.0, -1.0)
    outward_x = N[:, 0] * sign_x
    medial_guard = (
        (P[:, 1] >= 0.66) & (P[:, 1] < 0.875) & (np.abs(P[:, 0]) < 0.115) & (outward_x < -0.18)
    )

    cf_rgb = _bilinear_sample(f_rgb, px_f, py)
    cf_a = _bilinear_sample(f_alp, px_f, py)
    cb_rgb = _bilinear_sample(b_rgb, px_b, py)
    cb_a = _bilinear_sample(b_alp, px_b, py)

    # Precompute inward torso-strap continuity per (side_sign, row) using 9..16px interior depth
    # so true Front<->Back wrapping garments bridge continuously across |N.z| < 0.35 while
    # narrow silhouette-edge details (<= 8px deep) never smear horizontally onto bare skin.
    inward_f_ok = np.ones((2, PANEL_H), dtype=bool)
    inward_b_ok = np.ones((2, PANEL_H), dtype=bool)
    for y_row in range(PANEL_H):
        y0_w = max(0, y_row - 8)
        y1_w = min(PANEL_H, y_row + 9)
        for s_idx, is_pos in enumerate((False, True)):
            fe = int(f_right_edges[REG_TORSO, y_row] if is_pos else f_left_edges[REG_TORSO, y_row])
            be = int(b_left_edges[REG_TORSO, y_row] if is_pos else b_right_edges[REG_TORSO, y_row])
            if fe < 0:
                inward_f_ok[s_idx, y_row] = False
            else:
                fx0, fx1 = (max(0, fe - 16), max(0, fe - 8)) if is_pos else (min(PANEL_W, fe + 9), min(PANEL_W, fe + 17))
                inward_f_ok[s_idx, y_row] = bool(fx1 > fx0 and np.max(f_alp[y0_w:y1_w, fx0:fx1]) > 0.30)
            if be < 0:
                inward_b_ok[s_idx, y_row] = False
            else:
                bx0, bx1 = (min(PANEL_W, be + 9), min(PANEL_W, be + 17)) if is_pos else (max(0, be - 16), max(0, be - 8))
                inward_b_ok[s_idx, y_row] = bool(bx1 > bx0 and np.max(b_alp[y0_w:y1_w, bx0:bx1]) > 0.30)
    inward_wrap_ok = inward_f_ok & inward_b_ok

    # Region-aware meridian silhouette wrap for continuous Front<->Back straps/sleeves/waistbands:
    # Engage strictly near the grazing silhouette meridian (|N.z| < 0.35) AND ONLY where BOTH Front & Back silhouettes carry fabric,
    # preventing single-sided features (cup side borders, dangling tie tails) from smearing horizontally across bare side skin.
    pos_nx = N[:, 0] >= 0.0
    px_f_edge = np.where(pos_nx, f_right_edges[R, iy], f_left_edges[R, iy])
    px_b_edge = np.where(pos_nx, b_left_edges[R, iy], b_right_edges[R, iy])

    # Avoid bridging medial upper armpit or inner upper thigh
    abs_nx = np.abs(N[:, 0])
    is_torso_outward = (R != REG_TORSO) | (outward_x > 0.22)
    torso_cont = (R != REG_TORSO) | inward_wrap_ok[pos_nx.astype(np.int32), iy]
    edge_valid = (
        in_frame
        & (~medial_guard)
        & is_torso_outward
        & torso_cont
        & (P[:, 1] >= y_min + 0.02)
        & (P[:, 1] <= y_max - 0.02)
        & (abs_nx > 0.22)
        & (np.abs(N[:, 2]) < 0.35)
        & (px_f_edge >= 0.0)
        & (px_b_edge >= 0.0)
    )
    # Sample front & back rim edges vertically (up to ±8px on torso, ±5px on limbs) to join offset Front<->Back seams cleanly
    sf_rgb = _bilinear_sample(f_rgb, np.where(edge_valid, px_f_edge, 0.0), py)
    sf_a = _bilinear_sample(f_alp, np.where(edge_valid, px_f_edge, 0.0), py)
    sb_rgb = _bilinear_sample(b_rgb, np.where(edge_valid, px_b_edge, 0.0), py)
    sb_a = _bilinear_sample(b_alp, np.where(edge_valid, px_b_edge, 0.0), py)
    for dy_rim in (-8.0, -5.0, -3.0, -1.5, 1.5, 3.0, 5.0, 8.0):
        dy_ok = edge_valid if abs(dy_rim) <= 5.0 else (edge_valid & (R == REG_TORSO))
        py_alt = np.clip(py + dy_rim, 0.0, float(PANEL_H - 1))
        iy_alt = np.clip(np.round(py_alt - 0.5).astype(np.int32), 0, PANEL_H - 1)
        px_f_alt = np.where(pos_nx, f_right_edges[R, iy_alt], f_left_edges[R, iy_alt])
        px_b_alt = np.where(pos_nx, b_left_edges[R, iy_alt], b_right_edges[R, iy_alt])
        alt_fa = _bilinear_sample(f_alp, np.where(dy_ok & (px_f_alt >= 0), px_f_alt, 0.0), py_alt)
        alt_ba = _bilinear_sample(b_alp, np.where(dy_ok & (px_b_alt >= 0), px_b_alt, 0.0), py_alt)
        take_f = dy_ok & (px_f_alt >= 0) & (sf_a < 0.5) & (alt_fa > sf_a + 0.15)
        take_b = dy_ok & (px_b_alt >= 0) & (sb_a < 0.5) & (alt_ba > sb_a + 0.15)
        if np.any(take_f):
            sf_rgb[take_f] = _bilinear_sample(f_rgb, px_f_alt[take_f], py_alt[take_f])
            sf_a[take_f] = alt_fa[take_f]
        if np.any(take_b):
            sb_rgb[take_b] = _bilinear_sample(b_rgb, px_b_alt[take_b], py_alt[take_b])
            sb_a[take_b] = alt_ba[take_b]

    t_fb = np.clip(0.5 + N[:, 2] / 0.70, 0.0, 1.0).astype(np.float32)
    bridge_w_sum = t_fb * sf_a + (1.0 - t_fb) * sb_a
    side_rgb = (
        (t_fb * sf_a)[:, None] * sf_rgb + ((1.0 - t_fb) * sb_a)[:, None] * sb_rgb
    ) / np.maximum(bridge_w_sum[:, None], 1e-6)
    both_straps = (sf_a > 0.25) & (sb_a > 0.25)
    side_a = np.where(both_straps, t_fb * sf_a + (1.0 - t_fb) * sb_a, 0.0)

    w_side = np.where(
        edge_valid & both_straps,
        np.clip((abs_nx - 0.22) / 0.25, 0.0, 1.0) * np.clip((0.35 - np.abs(N[:, 2])) / 0.15, 0.0, 1.0),
        0.0,
    ).astype(np.float32)

    # Generic 2D Silhouette-Rim Grazing Guard: gate silhouette-adjacent pixels (< 6.5px torso rim)
    # on shallow grazing walls (|N.z| < 0.22) unless continuously bridged Front<->Back,
    # eliminating lateral ribcage/hip edge smears while preserving convex front breast/chest curvature.
    dist_f = cv2.distanceTransform(geo_front_mask.astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    dist_b = cv2.distanceTransform(geo_back_mask.astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    d_sil_f = _bilinear_sample(dist_f, px_f, py)
    d_sil_b = _bilinear_sample(dist_b, px_b, py)
    half_w_row = np.maximum(4.0, 0.5 * np.maximum(0.0, f_right_edges[R, iy] - f_left_edges[R, iy]))
    rim_px = np.where((R == REG_TORSO) | (half_w_row >= 45.0), 6.5, 0.0).astype(np.float32)
    limb_cont = (
        (R != REG_TORSO)
        & (px_f_edge >= 0.0)
        & (px_b_edge >= 0.0)
        & (_bilinear_sample(f_alp, np.maximum(0.0, px_f_edge), py) > 0.25)
        & (_bilinear_sample(b_alp, np.maximum(0.0, px_b_edge), py) > 0.25)
    )
    is_continuous_wrap = ((R == REG_TORSO) & torso_cont) | limb_cont
    shallow_grazing = (rim_px > 0.0) & (np.abs(N[:, 2]) < 0.22) & (~is_continuous_wrap)
    rim_gate_f = np.where(shallow_grazing, np.clip((d_sil_f - 4.5) / 2.0, 0.0, 1.0), 1.0).astype(np.float32)
    rim_gate_b = np.where(shallow_grazing, np.clip((d_sil_b - 4.5) / 2.0, 0.0, 1.0), 1.0).astype(np.float32)

    wf = np.where(vis_front & (~medial_guard), np.clip((N[:, 2] - 0.02) / 0.18, 0.0, 1.0), 0.0).astype(np.float32)
    wb = np.where(vis_back & (~medial_guard), np.clip((-N[:, 2] - 0.02) / 0.18, 0.0, 1.0), 0.0).astype(np.float32)

    if is_3view and s_rgb is not None and s_alp is not None and x_side_buf is not None and geo_side_mask is not None:
        z_s_min = float(pb.get("z_side_min_m", x_min))
        z_s_max = float(pb.get("z_side_max_m", x_max))
        sx_s = float(PANEL_W) / (z_s_max - z_s_min)
        px_s = (z_s_max - P[:, 2]) * sx_s
        ix_s = np.clip(np.round(px_s - 0.5).astype(np.int32), 0, PANEL_W - 1)

        x_side_vis = cv2.erode(np.where(geo_side_mask, x_side_buf, np.float32(1e6)), k3)
        x_side_vis = np.where(geo_side_mask, np.minimum(x_side_buf, x_side_vis), x_side_buf)
        tol_side = 0.014 + 0.045 * (1.0 - np.clip(np.abs(N[:, 0]), 0.0, 1.0))
        vis_side = (
            in_frame
            & (P[:, 2] >= z_s_min)
            & (P[:, 2] <= z_s_max)
            & (outward_x > 0.04)
            & (np.abs(P[:, 0]) >= x_side_vis[iy, ix_s] - tol_side)
        )
        cs_rgb = _bilinear_sample(s_rgb, px_s, py)
        cs_a = _bilinear_sample(s_alp, px_s, py)

        is_arm = (R == REG_ARM_L) | (R == REG_ARM_R)
        wf_3 = np.where(vis_front & (~medial_guard), np.maximum(N[:, 2], 0.0) ** 6, 0.0).astype(np.float32)
        wb_3 = np.where(vis_back & (~medial_guard), np.maximum(-N[:, 2], 0.0) ** 6, 0.0).astype(np.float32)
        ws_3 = np.where(vis_side & (~is_arm) & (~medial_guard), np.maximum(outward_x, 0.0) ** 6, 0.0).astype(np.float32)

        # Keep cylindrical Front<->Back seam bridging on hidden A-pose arms
        wf_arm = wf * (1.0 - w_side)
        wb_arm = wb * (1.0 - w_side)
        tot_arm = wf_arm + wb_arm + w_side
        rgb_arm = (
            wf_arm[:, None] * cf_rgb + wb_arm[:, None] * cb_rgb + w_side[:, None] * side_rgb
        ) / np.maximum(tot_arm[:, None], 1e-6)
        a_arm = np.where(
            tot_arm > 1e-5,
            (wf_arm * cf_a + wb_arm * cb_a + w_side * side_a) / np.maximum(tot_arm, 1e-6),
            0.0,
        ).astype(np.float32)

        tot_3 = wf_3 + wb_3 + ws_3
        tot_rgb_w3 = wf_3 * cf_a + wb_3 * cb_a + ws_3 * cs_a
        rgb_3 = np.where(
            tot_rgb_w3[:, None] > 1e-6,
            ((wf_3 * cf_a)[:, None] * cf_rgb + (wb_3 * cb_a)[:, None] * cb_rgb + (ws_3 * cs_a)[:, None] * cs_rgb)
            / np.maximum(tot_rgb_w3[:, None], 1e-6),
            (wf_3[:, None] * cf_rgb + wb_3[:, None] * cb_rgb + ws_3[:, None] * cs_rgb)
            / np.maximum(tot_3[:, None], 1e-6),
        )
        a_3 = np.where(
            tot_3 > 1e-5,
            (wf_3 * cf_a + wb_3 * cb_a + ws_3 * cs_a) / np.maximum(tot_3, 1e-6),
            0.0,
        ).astype(np.float32)

        out_rgb_pts = np.where(is_arm[:, None], rgb_arm, rgb_3)
        out_a_pts = np.where(is_arm, a_arm, a_3).astype(np.float32)
    else:
        wf_eff = wf * (1.0 - w_side)
        wb_eff = wb * (1.0 - w_side)
        tot_w = wf_eff + wb_eff + w_side
        cf_a_eff = cf_a * rim_gate_f
        cb_a_eff = cb_a * rim_gate_b
        out_rgb_pts = (
            wf_eff[:, None] * cf_rgb + wb_eff[:, None] * cb_rgb + w_side[:, None] * side_rgb
        ) / np.maximum(tot_w[:, None], 1e-6)
        out_a_pts = np.where(
            tot_w > 1e-5,
            (wf_eff * cf_a_eff + wb_eff * cb_a_eff + w_side * side_a) / np.maximum(tot_w, 1e-6),
            0.0,
        ).astype(np.float32)
    out_a_pts = np.where(medial_guard, 0.0, out_a_pts).astype(np.float32)

    rgb_hi = np.zeros((hi_res, hi_res, 3), dtype=np.float32)
    alp_hi = np.zeros((hi_res, hi_res), dtype=np.float32)
    rgb_hi[hy, hx] = np.clip(out_rgb_pts, 0.0, 1.0)
    alp_hi[hy, hx] = np.clip(out_a_pts, 0.0, 1.0)

    alp_blocks = alp_hi.reshape(TEX_SIZE, SUPERSAMPLE, TEX_SIZE, SUPERSAMPLE).transpose(0, 2, 1, 3).reshape(TEX_SIZE, TEX_SIZE, 4)
    rgb_blocks = rgb_hi.reshape(TEX_SIZE, SUPERSAMPLE, TEX_SIZE, SUPERSAMPLE, 3).transpose(0, 2, 1, 3, 4).reshape(TEX_SIZE, TEX_SIZE, 4, 3)
    hit_blocks = hit_mask.reshape(TEX_SIZE, SUPERSAMPLE, TEX_SIZE, SUPERSAMPLE).transpose(0, 2, 1, 3).reshape(TEX_SIZE, TEX_SIZE, 4)
    uv_hit_2048 = hit_blocks.any(axis=2)

    hit_cnt = np.maximum(hit_blocks.sum(axis=2), 1)
    alp_mean = np.where(uv_hit_2048, (alp_blocks * hit_blocks).sum(axis=2) / hit_cnt, 0.0)
    w_cov_sum = np.maximum(alp_blocks.sum(axis=2, keepdims=True), 1e-6)
    rgb_mean = np.sum(rgb_blocks * alp_blocks[:, :, :, None], axis=2) / w_cov_sum

    rgba_u8 = np.zeros((TEX_SIZE, TEX_SIZE, 4), dtype=np.uint8)
    rgba_u8[:, :, :3] = np.clip(np.round(rgb_mean * 255.0), 0, 255).astype(np.uint8)
    rgba_u8[:, :, 3] = np.clip(np.round(alp_mean * 255.0), 0, 255).astype(np.uint8)
    rgba_u8 = _dilate_uv_gutter_and_rgb(rgba_u8, uv_hit_2048, gutter_px=3, rgb_px=8)

    out_tex_path = Path(out_tex_path)
    out_tex_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba_u8, mode="RGBA").save(out_tex_path)

    return {
        "ok": True,
        "views": 3 if is_3view else 2,
        "has_neck_sleeve": len(pos_apose) > n_body_verts,
        "out_tex": str(out_tex_path),
        "out_mesh": str(out_shell_glb) if out_shell_glb is not None else None,
        "size": [TEX_SIZE, TEX_SIZE],
        "opaque_px": int(np.sum(rgba_u8[:, :, 3] >= 128)),
        "aa_edge_px": int(np.sum((rgba_u8[:, :, 3] > 0) & (rgba_u8[:, :, 3] < 128))),
    }


def _resolve_template_inputs(
    template: str,
    calibration_path: Path | None,
    repo_root: Path = ROOT_DIR,
) -> tuple[Path, dict[str, float], Path | None, dict[str, Any] | None]:
    if calibration_path is not None and calibration_path.is_file():
        cal = json.loads(calibration_path.read_text(encoding="utf-8"))
        entry = (cal.get("templates") or {}).get(template)
        if entry:
            tpl_png = calibration_path.parent / str(entry.get("template_png", ""))
            return (
                Path(entry["body_glb"]),
                {str(k): float(v) for k, v in (entry.get("body_morphs") or {}).items()},
                tpl_png if tpl_png.is_file() else None,
                entry,
            )

    from oasis.tools.hair_pipeline import resolve_actor_reference_assets

    preset = TEMPLATE_PRESETS.get(template)
    spec = preset[0] if preset else template
    assets = resolve_actor_reference_assets(spec, repo_root=repo_root)
    return Path(assets["body_glb"]), assets.get("body_morphs") or {}, None, None


def main(argv: list[str] | None = None) -> int:
    if "--blender-worker" in sys.argv:
        p = argparse.ArgumentParser()
        p.add_argument("--blender-worker", action="store_true")
        p.add_argument("--manifest", required=True)
        args = p.parse_args(sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
        _blender_render_worker(Path(args.manifest))
        return 0

    p = argparse.ArgumentParser(description="Paper-Doll Outfit Template Renderer & Shell UV Baker.")
    p.add_argument("--render-templates", action="store_true", help="Render full-body A-pose outfit templates.")
    p.add_argument("--views", type=int, choices=(2, 3), default=3, help="Template panel layout: 3 (Front|Side|Back) or 2 (Front|Back).")
    p.add_argument("--out-dir", default="data/tmp/scratch/outfit_templates", help="Output dir for --render-templates.")
    p.add_argument("--template", help="Template key ('sebile', 'core_female', 'core_male') or Actor FormID.")
    p.add_argument("--calibration", default="data/tmp/scratch/outfit_templates/outfit_template_calibration.json", help="Calibration JSON path.")
    p.add_argument("--painted", help="Path to painted PNG (3-view Front|Side|Back or 2-view Front|Back).")
    p.add_argument("--out-tex", help="Output 2048x2048 RGBA PNG path.")
    p.add_argument("--out-mesh", help="Optional output path for conformed skin-tight shell GLB.")
    p.add_argument("--shell-offset-mm", type=float, default=1.2, help="Outward normal offset in mm when writing --out-mesh.")
    p.add_argument("--roughness", type=float, default=0.42, help="Material roughnessFactor when writing --out-mesh.")
    p.add_argument("--mirror-alpha", choices=("none", "right", "left"), default="none", help="Optionally mirror one side's Front/Back silhouette alpha onto the other while keeping side RGB colors.")
    args = p.parse_args(argv)

    if args.render_templates:
        out_dir = Path(args.out_dir)
        if not out_dir.is_absolute():
            out_dir = (ROOT_DIR / out_dir).resolve()
        paths = render_outfit_templates(out_dir, repo_root=ROOT_DIR, views=int(args.views))
        print(json.dumps({k: str(v) for k, v in paths.items()}, indent=2))
        return 0

    if not args.template or not args.painted or not args.out_tex:
        p.error("--template, --painted, and --out-tex are required unless --render-templates is set")

    cal_path = Path(args.calibration)
    if not cal_path.is_absolute():
        cal_path = (ROOT_DIR / cal_path).resolve()
    painted = Path(args.painted)
    if not painted.is_absolute():
        painted = (ROOT_DIR / painted).resolve()
    out_tex = Path(args.out_tex)
    if not out_tex.is_absolute():
        out_tex = (ROOT_DIR / out_tex).resolve()
    out_mesh = Path(args.out_mesh) if args.out_mesh else None
    if out_mesh is not None and not out_mesh.is_absolute():
        out_mesh = (ROOT_DIR / out_mesh).resolve()

    body_glb, body_morphs, tpl_png, proj_bounds = _resolve_template_inputs(args.template, cal_path, repo_root=ROOT_DIR)
    res = bake_shell_outfit(
        body_glb=body_glb,
        painted_path=painted,
        out_tex_path=out_tex,
        body_morphs=body_morphs,
        template_png_path=tpl_png,
        out_shell_glb=out_mesh,
        shell_offset_m=float(args.shell_offset_mm) * 0.001,
        shell_roughness=float(args.roughness),
        proj_bounds=proj_bounds,
        mirror_alpha=str(args.mirror_alpha),
    )
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
