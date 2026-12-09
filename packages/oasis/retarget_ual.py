"""Retarget CC0 Universal Animation Library (UAL1_Standard.glb) clips onto OasisHumanoid YAML.

Supports temporal smoothing, gentle mean-pose amplitude softening, pelvis bounce damping,
frame-range trimming, time reversal, and batch retargeting for Oasis core animations.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from pathlib import Path
from typing import Any

# (oasis_bone, oasis_parent, src_joint_or_pair, tpose_z_deg_in_oasis)
UAL_TO_OASIS_BONES: list[tuple[str, str | None, Any, float]] = [
    ("Pelvis", None, "pelvis", 0.0),
    ("Spine0", "Pelvis", "spine_01", 0.0),
    ("Spine1", "Spine0", "spine_02", 0.0),
    ("Chest", "Spine1", "spine_03", 0.0),
    ("Neck", "Chest", "neck_01", 0.0),
    ("Head", "Neck", "Head", 0.0),
    ("Clavicle.L", "Chest", "clavicle_l", 0.0),
    ("UpperArm.L", "Clavicle.L", "upperarm_l", 90.0),
    ("Forearm.L", "UpperArm.L", "lowerarm_l", 90.0),
    ("Hand.L", "Forearm.L", "hand_l", 90.0),
    ("Clavicle.R", "Chest", "clavicle_r", 0.0),
    ("UpperArm.R", "Clavicle.R", "upperarm_r", -90.0),
    ("Forearm.R", "UpperArm.R", "lowerarm_r", -90.0),
    ("Hand.R", "Forearm.R", "hand_r", -90.0),
    ("Thigh.L", "Pelvis", "thigh_l", 0.0),
    ("Calf.L", "Thigh.L", "calf_l", 0.0),
    ("Foot.L", "Calf.L", "foot_l", 0.0),
    ("Thigh.R", "Pelvis", "thigh_r", 0.0),
    ("Calf.R", "Thigh.R", "calf_r", 0.0),
    ("Foot.R", "Calf.R", "foot_r", 0.0),
]

HUMANM_TO_OASIS_BONES: list[tuple[str, str | None, Any, float]] = [
    ("Pelvis", None, "B-hips", 0.0),
    ("Spine0", "Pelvis", "B-spine", 0.0),
    ("Spine1", "Spine0", ("B-spine", "B-chest"), 0.0),
    ("Chest", "Spine1", "B-chest", 0.0),
    ("Neck", "Chest", "B-neck", 0.0),
    ("Head", "Neck", "B-head", 0.0),
    ("Clavicle.L", "Chest", "B-shoulder.L", 0.0),
    ("UpperArm.L", "Clavicle.L", "B-upperArm.L", 90.0),
    ("Forearm.L", "UpperArm.L", "B-forearm.L", 90.0),
    ("Hand.L", "Forearm.L", "B-hand.L", 90.0),
    ("Clavicle.R", "Chest", "B-shoulder.R", 0.0),
    ("UpperArm.R", "Clavicle.R", "B-upperArm.R", -90.0),
    ("Forearm.R", "UpperArm.R", "B-forearm.R", -90.0),
    ("Hand.R", "Forearm.R", "B-hand.R", -90.0),
    ("Thigh.L", "Pelvis", "B-thigh.L", 0.0),
    ("Calf.L", "Thigh.L", "B-shin.L", 0.0),
    ("Foot.L", "Calf.L", "B-foot.L", 0.0),
    ("Thigh.R", "Pelvis", "B-thigh.R", 0.0),
    ("Calf.R", "Thigh.R", "B-shin.R", 0.0),
    ("Foot.R", "Calf.R", "B-foot.R", 0.0),
]

_LOWER_BODY_BONES = {"Pelvis", "Thigh.L", "Calf.L", "Foot.L", "Thigh.R", "Calf.R", "Foot.R"}
_PLANTED_STANDING_DEGS: dict[str, tuple[float, float, float]] = {
    "Pelvis": (0.0, 0.0, 0.0),
    "Thigh.L": (-2.0, 2.0, 2.5),
    "Calf.L": (4.0, 0.0, 0.0),
    "Foot.L": (-2.0, -2.0, -2.5),
    "Thigh.R": (-2.0, -2.0, -2.5),
    "Calf.R": (4.0, 0.0, 0.0),
    "Foot.R": (-2.0, 2.0, 2.5),
}

_LEG_LEN_RATIO = 0.78 / 0.829  # Oasis (0.40+0.38) / UAL1 (0.400+0.429)
_UPPER_BODY_BONES = {"Pelvis", "Spine0", "Spine1", "Chest", "Neck", "Head", "Clavicle.L", "Clavicle.R"}
_ARM_BONES = {"UpperArm.L", "Forearm.L", "Hand.L", "UpperArm.R", "Forearm.R", "Hand.R"}

# Curated batch mapping: UAL1_Standard.glb -> Oasis core Animation overrides in staging.oesl
OASIS_UAL_BATCH: list[dict[str, Any]] = [
    dict(
        override="core:anim_idle_breathe", clip_name="idle_breathe", source="Idle_Loop",
        category="Posture & Idle", looping=True, full_body=True,
        speed_scale=0.90, pelvis_lift=0.044, spine_scale=0.35, soften=0.84, smooth_passes=2,
    ),
    dict(
        override="core:anim_stroll_fwd", clip_name="stroll_fwd", source="Walk_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=1.12, pelvis_lift=0.032, pelvis_bounce_scale=0.85, spine_scale=0.40, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_stroll_bwd", clip_name="stroll_bwd", source="Walk_Loop",
        category="Locomotion", looping=True, full_body=True, reverse=True,
        speed_scale=1.05, pelvis_lift=0.032, pelvis_bounce_scale=0.85, spine_scale=0.35, soften=0.85, smooth_passes=2,
    ),
    dict(
        override="core:anim_wade_fwd", clip_name="wade_fwd", source="Walk_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=0.82, pelvis_lift=0.025, pelvis_bounce_scale=0.80, spine_scale=0.38, soften=0.84, smooth_passes=3,
    ),
    dict(
        override="core:anim_jog_fwd", clip_name="jog_fwd", source="Jog_Fwd_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=1.10, pelvis_lift=0.060, pelvis_bounce_scale=0.72, spine_scale=0.36, soften=0.85, smooth_passes=2,
    ),
    dict(
        override="core:anim_jog_bwd", clip_name="jog_bwd", source="Jog_Fwd_Loop",
        category="Locomotion", looping=True, full_body=True, reverse=True,
        speed_scale=1.05, pelvis_lift=0.060, pelvis_bounce_scale=0.72, spine_scale=0.30, soften=0.84, smooth_passes=2,
    ),
    dict(
        override="core:anim_dash_fwd", clip_name="dash_fwd", source="Sprint_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=1.10, pelvis_lift=0.045, pelvis_bounce_scale=0.80, spine_scale=0.45, soften=0.88, smooth_passes=2,
    ),
    dict(
        override="core:anim_prowl_idle", clip_name="prowl_idle", source="Crouch_Idle_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=0.95, pelvis_y_scale=0.68, spine_scale=0.35, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_prowl_fwd", clip_name="prowl_fwd", source="Crouch_Fwd_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=1.45, pelvis_y_scale=0.68, pelvis_bounce_scale=0.82, spine_scale=0.38, soften=0.88, smooth_passes=2,
    ),
    dict(
        override="core:anim_hop_launch", clip_name="hop_launch", source="Jump_Start",
        category="Locomotion", looping=False, full_body=True, frame_start=0, frame_end=15,
        speed_scale=1.10, pelvis_y_scale=0.72, pelvis_lift=0.040, spine_scale=0.42, soften=0.88, smooth_passes=2,
    ),
    dict(
        override="core:anim_hop_airborne", clip_name="hop_airborne", source="Jump_Loop",
        category="Locomotion", looping=True, full_body=True,
        speed_scale=1.20, pelvis_lift=0.045, spine_scale=0.45, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_hop_land", clip_name="hop_land", source="Jump_Land",
        category="Locomotion", looping=False, full_body=False, frame_start=0, frame_end=24,
        speed_scale=1.65, pelvis_y_scale=0.65, pelvis_lift=0.025, spine_scale=0.38, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_groove_dance", clip_name="groove_dance", source="Dance_Loop",
        category="Emote", looping=True, full_body=True,
        speed_scale=0.88, pelvis_lift=0.035, pelvis_bounce_scale=0.85, spine_scale=0.70, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_paddle_fwd", clip_name="paddle_fwd", source="Swim_Fwd_Loop",
        category="Swimming", looping=True, full_body=True,
        speed_scale=1.05, pelvis_lift=1.020, spine_scale=1.0, soften=0.88, smooth_passes=2,
    ),
    dict(
        override="core:anim_paddle_bwd", clip_name="paddle_bwd", source="Swim_Fwd_Loop",
        category="Swimming", looping=True, full_body=True, reverse=True,
        speed_scale=0.95, pelvis_lift=1.020, spine_scale=1.0, soften=0.86, smooth_passes=2,
    ),
    dict(
        override="core:anim_paddle_tread", clip_name="paddle_tread", source="Swim_Idle_Loop",
        category="Swimming", looping=True, full_body=True,
        speed_scale=1.15, pelvis_lift=1.220, pelvis_bounce_scale=0.80, spine_scale=0.75, soften=0.86, smooth_passes=2,
    ),
]


def _qmul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _qconj(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (-q[0], -q[1], -q[2], q[3])


def _qnorm(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    length = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]) or 1.0
    return (q[0] / length, q[1] / length, q[2] / length, q[3] / length)


def _qslerp(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    t: float,
) -> tuple[float, float, float, float]:
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
        dot = -dot
    if dot > 0.9995:
        return _qnorm((
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
            a[3] + (b[3] - a[3]) * t,
        ))
    theta = math.acos(max(-1.0, min(1.0, dot)))
    s = math.sin(theta)
    w0 = math.sin((1.0 - t) * theta) / s
    w1 = math.sin(t * theta) / s
    return _qnorm((
        a[0] * w0 + b[0] * w1,
        a[1] * w0 + b[1] * w1,
        a[2] * w0 + b[2] * w1,
        a[3] * w0 + b[3] * w1,
    ))


def _qmean(quats: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    ref = quats[0]
    sx = sy = sz = sw = 0.0
    for q in quats:
        if sum(a * b for a, b in zip(ref, q)) < 0.0:
            q = (-q[0], -q[1], -q[2], -q[3])
        sx += q[0]
        sy += q[1]
        sz += q[2]
        sw += q[3]
    return _qnorm((sx, sy, sz, sw))


def _qrot(q: tuple[float, float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
    vx, vy, vz = v
    qx, qy, qz, qw = q
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + qy * tz - qz * ty,
        vy + qw * ty + qz * tx - qx * tz,
        vz + qw * tz + qx * ty - qy * tx,
    )


def _q_axis_z(deg: float) -> tuple[float, float, float, float]:
    h = math.radians(deg) * 0.5
    return (0.0, 0.0, math.sin(h), math.cos(h))


def _q_from_euler_xyz_deg(deg: tuple[float, float, float]) -> tuple[float, float, float, float]:
    hx, hy, hz = math.radians(deg[0]) * 0.5, math.radians(deg[1]) * 0.5, math.radians(deg[2]) * 0.5
    qx = (math.sin(hx), 0.0, 0.0, math.cos(hx))
    qy = (0.0, math.sin(hy), 0.0, math.cos(hy))
    qz = (0.0, 0.0, math.sin(hz), math.cos(hz))
    return _qnorm(_qmul(qz, _qmul(qy, qx)))


def _mirror_bone_lr(name: str) -> str:
    if ".L" in name:
        return name.replace(".L", ".R")
    if ".R" in name:
        return name.replace(".R", ".L")
    return name


def _q_to_euler_xyz_deg(q: tuple[float, float, float, float]) -> list[float]:
    x, y, z, w = q
    rx = math.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
    ry = math.asin(max(-1.0, min(1.0, 2.0 * (w * y - z * x))))
    rz = math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
    return [round(math.degrees(rx), 2), round(math.degrees(ry), 2), round(math.degrees(rz), 2)]


def _parse_glb(raw: bytes) -> tuple[dict[str, Any], bytes]:
    jlen, _ = struct.unpack_from("<2I", raw, 12)
    gltf = json.loads(raw[20 : 20 + jlen].decode("utf-8").rstrip(" \0"))
    blen, _ = struct.unpack_from("<2I", raw, 20 + jlen)
    bin_bytes = raw[28 + jlen : 28 + jlen + blen]
    return gltf, bin_bytes


def _read_accessor(gltf: dict[str, Any], bin_bytes: bytes, idx: int) -> list[Any]:
    acc = gltf["accessors"][idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    cnt = int(acc["count"])
    ncomp = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[acc["type"]]
    vals = struct.unpack_from(f"<{cnt * ncomp}f", bin_bytes, off)
    if ncomp == 1:
        return list(vals)
    return [vals[i * ncomp : (i + 1) * ncomp] for i in range(cnt)]


def list_glb_clips(glb_path: Path) -> list[str]:
    gltf, _ = _parse_glb(Path(glb_path).read_bytes())
    return sorted(str(a.get("name") or "") for a in gltf.get("animations") or [])


def _smooth_quats(
    quats: list[tuple[float, float, float, float]],
    *,
    looping: bool,
    passes: int,
) -> list[tuple[float, float, float, float]]:
    if passes <= 0 or len(quats) < 3:
        return quats
    cur = list(quats)
    # For looping clips where last == first, smooth over the unique cycle N-1 then re-close.
    n = len(cur) - 1 if looping else len(cur)
    if n < 3:
        return cur
    for _ in range(passes):
        nxt = list(cur)
        for i in range(n):
            if not looping and (i == 0 or i == n - 1):
                continue
            qp = cur[(i - 1) % n]
            qc = cur[i]
            qn = cur[(i + 1) % n]
            if sum(a * b for a, b in zip(qc, qp)) < 0.0:
                qp = (-qp[0], -qp[1], -qp[2], -qp[3])
            if sum(a * b for a, b in zip(qc, qn)) < 0.0:
                qn = (-qn[0], -qn[1], -qn[2], -qn[3])
            nxt[i] = _qnorm(tuple(0.22 * qp[k] + 0.56 * qc[k] + 0.22 * qn[k] for k in range(4)))
        if looping:
            nxt[n] = nxt[0]
        cur = nxt
    return cur


def _smooth_vec3(
    vecs: list[list[float]],
    *,
    looping: bool,
    passes: int,
) -> list[list[float]]:
    if passes <= 0 or len(vecs) < 3:
        return vecs
    cur = [list(v) for v in vecs]
    n = len(cur) - 1 if looping else len(cur)
    if n < 3:
        return cur
    for _ in range(passes):
        nxt = [list(v) for v in cur]
        for i in range(n):
            if not looping and (i == 0 or i == n - 1):
                continue
            vp = cur[(i - 1) % n]
            vc = cur[i]
            vn = cur[(i + 1) % n]
            nxt[i] = [0.22 * vp[k] + 0.56 * vc[k] + 0.22 * vn[k] for k in range(3)]
        if looping:
            nxt[n] = list(nxt[0])
        cur = nxt
    return cur


def retarget_ual_clip_to_yaml(
    *,
    glb_path: Path,
    source_clip: str,
    override_editor_id: str,
    clip_name: str,
    category: str = "Locomotion",
    looping: bool = True,
    full_body: bool = True,
    preview_weapon: str | None = None,
    target_duration_s: float | None = None,
    speed_scale: float = 1.0,
    pelvis_y_lift_m: float = 0.0,
    pelvis_y_scale: float = 1.0,
    pelvis_bounce_scale: float = 1.0,
    spine_scale: float = 1.0,
    soften: float = 0.88,
    arm_soften: float | None = None,
    smooth_passes: int = 2,
    reverse: bool = False,
    mirror_lr: bool = False,
    static_feet: str | None = None,
    static_pelvis_offset: tuple[float, float, float] | None = None,
    include_bones: set[str] | None = None,
    custom_frames: list[tuple[str | None, int]] | None = None,
    blend_pose_clip: tuple[str, int, float] | None = None,
    frame_start: int | None = None,
    frame_end: int | None = None,
    bone_map: list[tuple[str, str | None, Any, float]] | None = None,
    _parsed_cache: tuple[dict[str, Any], bytes] | None = None,
) -> str:
    """Retarget a GLB animation clip (UAL1/UAL2 or HumanM) to softened Oasis Animation YAML text."""
    gltf, bin_bytes = _parsed_cache if _parsed_cache is not None else _parse_glb(Path(glb_path).read_bytes())
    nodes = gltf["nodes"]
    parent: dict[int, int] = {c: i for i, n in enumerate(nodes) for c in n.get("children") or []}
    name_to_idx: dict[str, int] = {str(n.get("name")): i for i, n in enumerate(nodes) if n.get("name")}
    active_map = bone_map if bone_map is not None else (
        HUMANM_TO_OASIS_BONES if "B-hips" in name_to_idx else UAL_TO_OASIS_BONES
    )

    def _load_clip_channels(cname: str | None) -> tuple[dict[tuple[int, str], list[Any]], list[float]]:
        anims = gltf.get("animations") or []
        anim = (
            anims[0]
            if (not cname and anims)
            else next((a for a in anims if a.get("name") == cname or (cname and cname in str(a.get("name") or ""))), None)
        )
        if anim is None:
            avail = ", ".join(sorted(str(a.get("name") or "") for a in anims))
            raise ValueError(f"Clip '{cname}' not found in {glb_path.name}. Available: {avail}")
        cd: dict[tuple[int, str], list[Any]] = {}
        ts_best: list[float] = []
        for ch in anim.get("channels") or []:
            t_node = ch["target"].get("node")
            path = ch["target"].get("path")
            if t_node is None or path not in ("translation", "rotation"):
                continue
            samp = anim["samplers"][ch["sampler"]]
            ts = _read_accessor(gltf, bin_bytes, samp["input"])
            vs = _read_accessor(gltf, bin_bytes, samp["output"])
            if len(ts) > len(ts_best):
                ts_best = ts
            cd[(int(t_node), str(path))] = vs
        if len(ts_best) < 2:
            raise ValueError(f"Clip '{cname}' has fewer than 2 keyframes")
        return cd, ts_best

    base_cd, times = _load_clip_channels(source_clip)
    clip_cache: dict[str | None, tuple[dict[tuple[int, str], list[Any]], list[float]]] = {
        source_clip: (base_cd, times),
        None: (base_cd, times),
    }

    if custom_frames is not None:
        seq_frames = list(custom_frames)
    else:
        lo = max(0, int(frame_start)) if frame_start is not None else 0
        hi = min(len(times) - 1, int(frame_end)) if frame_end is not None else (len(times) - 1)
        if hi <= lo:
            raise ValueError(f"Invalid frame range [{lo}..{hi}] for '{source_clip}'")
        seq_frames = [(None, i) for i in range(lo, hi + 1)]
    if reverse:
        seq_frames.reverse()

    def _eval_world(
        ni: int,
        fi: int | None,
        cd: dict[tuple[int, str], list[Any]] | None = None,
    ) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]:
        chain: list[int] = []
        cur: int | None = ni
        while cur is not None:
            chain.append(cur)
            cur = parent.get(cur)
        chain.reverse()
        p = (0.0, 0.0, 0.0)
        q = (0.0, 0.0, 0.0, 1.0)
        s = (1.0, 1.0, 1.0)
        use_cd = base_cd if cd is None else cd
        for c in chain:
            n = nodes[c]
            ns = tuple(float(v) for v in n.get("scale", (1.0, 1.0, 1.0)))
            if fi is None:
                t = tuple(float(v) for v in n.get("translation", (0.0, 0.0, 0.0)))
                r = _qnorm(tuple(float(v) for v in n.get("rotation", (0.0, 0.0, 0.0, 1.0))))
            else:
                tv = use_cd.get((c, "translation"))
                rv = use_cd.get((c, "rotation"))
                t = tuple(float(v) for v in (tv[min(fi, len(tv) - 1)] if tv else n.get("translation", (0.0, 0.0, 0.0))))
                r = _qnorm(tuple(float(v) for v in (rv[min(fi, len(rv) - 1)] if rv else n.get("rotation", (0.0, 0.0, 0.0, 1.0)))))
            rt = _qrot(q, (t[0] * s[0], t[1] * s[1], t[2] * s[2]))
            p = (p[0] + rt[0], p[1] + rt[1], p[2] + rt[2])
            q = _qnorm(_qmul(q, r))
            s = (s[0] * ns[0], s[1] * ns[1], s[2] * ns[2])
        return p, q

    src_joint_names: set[str] = set()
    for _, _, src, _ in active_map:
        if isinstance(src, tuple):
            src_joint_names.update(src)
        else:
            src_joint_names.add(src)
    rest_world = {sn: _eval_world(name_to_idx[sn], None) for sn in src_joint_names}
    pelvis_src = str(active_map[0][2])
    pelvis_rest_p = rest_world[pelvis_src][0]

    n_out = len(seq_frames)
    if target_duration_s is not None and target_duration_s > 0.0:
        duration_s = float(target_duration_s)
        scaled_times = [duration_s * i / max(1, n_out - 1) for i in range(n_out)]
    elif custom_frames is not None:
        dt_est = (float(times[-1]) - float(times[0])) / max(1, len(times) - 1)
        scale = max(0.1, float(speed_scale))
        duration_s = dt_est * max(1, n_out - 1) / scale
        scaled_times = [duration_s * i / max(1, n_out - 1) for i in range(n_out)]
    else:
        scale = max(0.1, float(speed_scale))
        t_orig = [float(times[fi]) for _, fi in seq_frames]
        t0, t1 = min(t_orig), max(t_orig)
        duration_s = (t1 - t0) / scale
        scaled_times = [duration_s * i / max(1, n_out - 1) for i in range(n_out)]

    raw_quats: dict[str, list[tuple[float, float, float, float]]] = {dst: [] for dst, _, _, _ in active_map}
    pelvis_offsets: list[list[float]] = []

    id_q = (0.0, 0.0, 0.0, 1.0)
    sp_s = max(0.1, min(1.0, float(spine_scale)))
    lock_standing_pelvis = static_feet == "planted"

    def _eval_frame_pose(cd: dict[tuple[int, str], list[Any]], fi: int) -> tuple[dict[str, tuple[float, float, float, float]], list[float]]:
        oasis_wrot: dict[str, tuple[float, float, float, float]] = {}
        orig_wrot: dict[str, tuple[float, float, float, float]] = {}
        frame_local: dict[str, tuple[float, float, float, float]] = {}
        for dst, par, src, zdeg in active_map:
            if lock_standing_pelvis and dst in _LOWER_BODY_BONES:
                ql_p = _q_from_euler_xyz_deg(_PLANTED_STANDING_DEGS[dst])
                oasis_wrot[dst] = ql_p if par is None else _qnorm(_qmul(oasis_wrot[par], ql_p))
                orig_wrot[dst] = oasis_wrot[dst]
                frame_local[dst] = ql_p
                continue
            if isinstance(src, tuple):
                _, qa0 = _eval_world(name_to_idx[src[0]], fi, cd)
                _, qa1 = _eval_world(name_to_idx[src[1]], fi, cd)
                d0 = _qnorm(_qmul(qa0, _qconj(rest_world[src[0]][1])))
                d1 = _qnorm(_qmul(qa1, _qconj(rest_world[src[1]][1])))
                delta = _qslerp(d0, d1, 0.5)
            else:
                _, q_anim = _eval_world(name_to_idx[src], fi, cd)
                _, q_rest = rest_world[src]
                delta = _qnorm(_qmul(q_anim, _qconj(q_rest)))
            qw = _qnorm(_qmul(delta, _q_axis_z(zdeg)))
            orig_wrot[dst] = qw
            if lock_standing_pelvis and dst in ("Spine0", "Spine1", "Chest"):
                # Distribute absorbed hip yaw smoothly up the torso when Pelvis is planted facing +Z
                share = 0.38 * sp_s if dst == "Spine0" else (0.68 * sp_s if dst == "Spine1" else min(1.0, 0.92 * sp_s + 0.08))
                qw_s = _qslerp(id_q, qw, share)
                ql = _qnorm(_qmul(_qconj(oasis_wrot[par]), qw_s))  # type: ignore[index]
                oasis_wrot[dst] = qw_s
            elif dst in ("Spine0", "Spine1", "Chest") and sp_s < 0.999:
                ql_raw = _qnorm(_qmul(_qconj(orig_wrot[par]), qw))  # type: ignore[index]
                ql = _qslerp(id_q, ql_raw, sp_s)
                oasis_wrot[dst] = _qnorm(_qmul(oasis_wrot[par], ql))  # type: ignore[index]
            elif dst in ("Neck", "Clavicle.L", "Clavicle.R") and (sp_s < 0.999 or lock_standing_pelvis):
                ql = _qnorm(_qmul(_qconj(oasis_wrot[par]), qw))  # type: ignore[index]
                oasis_wrot[dst] = qw
            else:
                oasis_wrot[dst] = qw
                ql = qw if par is None else _qnorm(_qmul(_qconj(oasis_wrot[par]), qw))
            frame_local[dst] = ql
        if lock_standing_pelvis:
            po = [0.0, 0.0, 0.0]
        else:
            p_pelv, _ = _eval_world(name_to_idx[pelvis_src], fi, cd)
            po = [
                (p_pelv[0] - pelvis_rest_p[0]) * _LEG_LEN_RATIO,
                (p_pelv[1] - pelvis_rest_p[1]) * _LEG_LEN_RATIO * float(pelvis_y_scale) + float(pelvis_y_lift_m),
                (p_pelv[2] - pelvis_rest_p[2]) * _LEG_LEN_RATIO,
            ]
        return frame_local, po

    blend_ref_local: dict[str, tuple[float, float, float, float]] | None = None
    blend_ref_weight = 0.0
    if blend_pose_clip is not None:
        b_name, b_fi, b_w = blend_pose_clip
        if b_name not in clip_cache:
            clip_cache[b_name] = _load_clip_channels(b_name)
        blend_ref_local, _ = _eval_frame_pose(clip_cache[b_name][0], b_fi)
        blend_ref_weight = max(0.0, min(1.0, float(b_w)))

    for sub_clip, fi in seq_frames:
        if sub_clip not in clip_cache:
            clip_cache[sub_clip] = _load_clip_channels(sub_clip)
        cd, _ = clip_cache[sub_clip]
        flocal, po = _eval_frame_pose(cd, fi)
        if blend_ref_local is not None and blend_ref_weight > 1e-4:
            for dst in flocal:
                if dst not in _LOWER_BODY_BONES:
                    flocal[dst] = _qslerp(flocal[dst], blend_ref_local[dst], blend_ref_weight)
        for dst, _, _, _ in active_map:
            raw_quats[dst].append(flocal[dst])
        pelvis_offsets.append(po)

    if mirror_lr:
        mirrored_raw: dict[str, list[tuple[float, float, float, float]]] = {}
        for dst, qs in raw_quats.items():
            mdst = _mirror_bone_lr(dst)
            mirrored_raw[mdst] = [(q[0], -q[1], -q[2], q[3]) for q in qs]
        raw_quats = mirrored_raw
        pelvis_offsets = [[-po[0], po[1], po[2]] for po in pelvis_offsets]

    if static_pelvis_offset is not None:
        pelvis_offsets = [list(static_pelvis_offset) for _ in pelvis_offsets]
    elif static_feet in ("planted", "seated"):
        mean_po = [
            sum(p[k] for p in pelvis_offsets) / max(1, len(pelvis_offsets))
            for k in range(3)
        ]
        pelvis_offsets = [list(mean_po) for _ in pelvis_offsets]
    else:
        if abs(float(pelvis_bounce_scale) - 1.0) > 1e-4 and pelvis_offsets:
            mean_y = sum(p[1] for p in pelvis_offsets) / len(pelvis_offsets)
            bs = float(pelvis_bounce_scale)
            for p in pelvis_offsets:
                p[1] = mean_y + (p[1] - mean_y) * bs
        pelvis_offsets = _smooth_vec3(pelvis_offsets, looping=looping, passes=smooth_passes)

    # Apply gentle mean-pose oscillation softening + temporal smoothing per bone
    soft = max(0.35, min(1.0, float(soften)))
    final_quats: dict[str, list[tuple[float, float, float, float]]] = {}
    for dst, _, _, _ in active_map:
        qs = raw_quats[dst]
        if static_feet == "planted" and dst in _LOWER_BODY_BONES:
            q_fixed = _q_from_euler_xyz_deg(_PLANTED_STANDING_DEGS[dst])
            final_quats[dst] = [q_fixed for _ in qs]
            continue
        if static_feet == "seated" and dst in _LOWER_BODY_BONES:
            mq_seat = _qmean(qs[:-1] if looping and len(qs) > 2 else qs)
            final_quats[dst] = [mq_seat for _ in qs]
            continue
        if soft < 0.999 or arm_soften is not None:
            if dst in _ARM_BONES and arm_soften is not None:
                bone_soft = max(0.25, min(1.0, float(arm_soften)))
            elif dst in _UPPER_BODY_BONES:
                bone_soft = soft
            elif dst in _ARM_BONES:
                bone_soft = 0.5 + 0.5 * soft
            else:
                bone_soft = min(1.0, soft + 0.10)
            mq = _qmean(qs[:-1] if looping and len(qs) > 2 else qs)
            qs = [_qslerp(mq, q, bone_soft) for q in qs]
        qs = _smooth_quats(qs, looping=looping, passes=smooth_passes)
        # Hemisphere-lock consecutive frames for smooth quat_slerp in Rust
        locked: list[tuple[float, float, float, float]] = []
        for q in qs:
            if locked and sum(a * b for a, b in zip(locked[-1], q)) < 0.0:
                q = (-q[0], -q[1], -q[2], -q[3])
            locked.append(q)
        if looping and len(locked) >= 2:
            q0 = locked[0]
            if sum(a * b for a, b in zip(locked[-2], q0)) < 0.0:
                q0 = (-q0[0], -q0[1], -q0[2], -q0[3])
            locked[-1] = q0
        final_quats[dst] = locked

    if looping and len(pelvis_offsets) >= 2:
        pelvis_offsets[-1] = list(pelvis_offsets[0])

    lines = [
        'record_type: "Animation"',
        f'override: "{override_editor_id}"',
        "data:",
        f'  clip_name: "{clip_name}"',
        f'  category: "{category}"',
        f"  duration_s: {duration_s:.4f}",
        f"  looping: {'true' if looping else 'false'}",
        f"  full_body: {'true' if full_body else 'false'}",
    ]
    if preview_weapon:
        lines.append(f'  preview_weapon: "{preview_weapon}"')
    lines.append("  tracks:")
    for dst, _, _, _ in active_map:
        if include_bones is not None and dst not in include_bones:
            continue
        lines.append(f"    {dst}:")
        for idx, (t_s, rq) in enumerate(zip(scaled_times, final_quats[dst])):
            rd = _q_to_euler_xyz_deg(rq)
            base = (
                f"      - {{ time_s: {t_s:.4f}, "
                f"rot_deg: [{rd[0]:.2f}, {rd[1]:.2f}, {rd[2]:.2f}], "
                f"rot_quat: [{rq[0]:.6f}, {rq[1]:.6f}, {rq[2]:.6f}, {rq[3]:.6f}]"
            )
            if dst == "Pelvis":
                po = pelvis_offsets[idx]
                base += f", pos_offset: [{po[0]:.4f}, {po[1]:.4f}, {po[2]:.4f}]"
            lines.append(base + " }")
    return "\n".join(lines) + "\n"


def retarget_batch_to_staging(glb_path: Path, staging_dir: Path) -> list[dict[str, Any]]:
    """Batch-retarget all curated UAL1 clips into `staging_dir/records/objects/`."""
    parsed = _parse_glb(Path(glb_path).read_bytes())
    out_dir = Path(staging_dir) / "records" / "objects"
    out_dir.mkdir(parents=True, exist_ok=True)
    anim_blend_dir = Path(staging_dir) / "animations"
    results: list[dict[str, Any]] = []
    for spec in OASIS_UAL_BATCH:
        stem = spec["override"].replace(":", "_")
        yaml_text = retarget_ual_clip_to_yaml(
            glb_path=glb_path,
            source_clip=spec["source"],
            override_editor_id=spec["override"],
            clip_name=spec["clip_name"],
            category=spec["category"],
            looping=spec["looping"],
            full_body=spec["full_body"],
            speed_scale=spec.get("speed_scale", 1.0),
            pelvis_y_lift_m=spec.get("pelvis_lift", 0.0),
            pelvis_y_scale=spec.get("pelvis_y_scale", 1.0),
            pelvis_bounce_scale=spec.get("pelvis_bounce_scale", 1.0),
            spine_scale=spec.get("spine_scale", 1.0),
            soften=spec.get("soften", 0.88),
            smooth_passes=spec.get("smooth_passes", 2),
            reverse=spec.get("reverse", False),
            frame_start=spec.get("frame_start"),
            frame_end=spec.get("frame_end"),
            _parsed_cache=parsed,
        )
        out_path = out_dir / f"{stem}.yaml"
        out_path.write_text(yaml_text, encoding="utf-8")
        # Clear any stale .blend cache for overridden clips so Blender rebuilds from fresh YAML
        for ext in (".blend", ".blend1"):
            stale = anim_blend_dir / f"{stem}{ext}"
            if stale.is_file():
                stale.unlink()
        results.append({
            "override": spec["override"],
            "source": spec["source"],
            "reverse": bool(spec.get("reverse", False)),
            "path": str(out_path),
            "bytes": len(yaml_text),
        })
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="Retarget UAL1_Standard.glb clip(s) into Oasis Animation YAML.")
    ap.add_argument("--glb", required=True, help="Path to UAL1_Standard.glb")
    ap.add_argument("--list", action="store_true", help="List available clips in the GLB and exit")
    ap.add_argument("--batch-staging", help="Batch-retarget all curated clips into staging.oesl directory")
    ap.add_argument("--clip", help="Source animation name in GLB (e.g. Jog_Fwd_Loop)")
    ap.add_argument("--override", help="Target Oasis EditorID (e.g. core:anim_jog_fwd)")
    ap.add_argument("--clip-name", help="Target Oasis clip_name (e.g. jog_fwd)")
    ap.add_argument("--category", default="Locomotion")
    ap.add_argument("--speed-scale", type=float, default=1.0)
    ap.add_argument("--pelvis-lift", type=float, default=0.0)
    ap.add_argument("--pelvis-y-scale", type=float, default=1.0)
    ap.add_argument("--pelvis-bounce-scale", type=float, default=1.0)
    ap.add_argument("--soften", type=float, default=0.88)
    ap.add_argument("--smooth-passes", type=int, default=2)
    ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--no-loop", action="store_true")
    ap.add_argument("--out", help="Output YAML path")
    args = ap.parse_args()

    glb_path = Path(args.glb)
    if args.list:
        for name in list_glb_clips(glb_path):
            print(name)
        return 0
    if args.batch_staging:
        res = retarget_batch_to_staging(glb_path, Path(args.batch_staging))
        print(json.dumps({"ok": True, "count": len(res), "clips": res}, indent=2))
        return 0
    if not (args.clip and args.override and args.clip_name and args.out):
        ap.error("--clip, --override, --clip-name, and --out are required unless --list or --batch-staging is set")

    yaml_text = retarget_ual_clip_to_yaml(
        glb_path=glb_path,
        source_clip=args.clip,
        override_editor_id=args.override,
        clip_name=args.clip_name,
        category=args.category,
        looping=not args.no_loop,
        speed_scale=args.speed_scale,
        pelvis_y_lift_m=args.pelvis_lift,
        pelvis_y_scale=args.pelvis_y_scale,
        pelvis_bounce_scale=args.pelvis_bounce_scale,
        soften=args.soften,
        smooth_passes=args.smooth_passes,
        reverse=args.reverse,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml_text, encoding="utf-8")
    print(f"WROTE {out_path} ({len(yaml_text)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
