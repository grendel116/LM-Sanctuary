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

# (oasis_bone, oasis_parent, ual_joint, tpose_z_deg_in_oasis)
UAL_TO_OASIS_BONES: list[tuple[str, str | None, str, float]] = [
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
    speed_scale: float = 1.0,
    pelvis_y_lift_m: float = 0.0,
    pelvis_y_scale: float = 1.0,
    pelvis_bounce_scale: float = 1.0,
    spine_scale: float = 1.0,
    soften: float = 0.88,
    smooth_passes: int = 2,
    reverse: bool = False,
    frame_start: int | None = None,
    frame_end: int | None = None,
    _parsed_cache: tuple[dict[str, Any], bytes] | None = None,
) -> str:
    """Retarget a clip from UAL1_Standard.glb to softened Oasis Animation YAML text."""
    gltf, bin_bytes = _parsed_cache if _parsed_cache is not None else _parse_glb(Path(glb_path).read_bytes())
    anim = next((a for a in gltf.get("animations") or [] if a.get("name") == source_clip), None)
    if anim is None:
        avail = ", ".join(sorted(str(a.get("name") or "") for a in gltf.get("animations") or []))
        raise ValueError(f"Clip '{source_clip}' not found in {glb_path.name}. Available: {avail}")

    nodes = gltf["nodes"]
    parent: dict[int, int] = {c: i for i, n in enumerate(nodes) for c in n.get("children") or []}
    name_to_idx: dict[str, int] = {str(n.get("name")): i for i, n in enumerate(nodes) if n.get("name")}

    ch_data: dict[tuple[int, str], list[Any]] = {}
    times: list[float] = []
    for ch in anim.get("channels") or []:
        t_node = ch["target"].get("node")
        path = ch["target"].get("path")
        if t_node is None or path not in ("translation", "rotation"):
            continue
        samp = anim["samplers"][ch["sampler"]]
        ts = _read_accessor(gltf, bin_bytes, samp["input"])
        vs = _read_accessor(gltf, bin_bytes, samp["output"])
        if len(ts) > len(times):
            times = ts
        ch_data[(int(t_node), str(path))] = vs

    if len(times) < 2:
        raise ValueError(f"Clip '{source_clip}' has fewer than 2 keyframes")

    lo = max(0, int(frame_start)) if frame_start is not None else 0
    hi = min(len(times) - 1, int(frame_end)) if frame_end is not None else (len(times) - 1)
    if hi <= lo:
        raise ValueError(f"Invalid frame range [{lo}..{hi}] for '{source_clip}'")

    frame_indices = list(range(lo, hi + 1))
    if reverse:
        frame_indices.reverse()

    def _eval_world(ni: int, fi: int | None) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]:
        chain: list[int] = []
        cur: int | None = ni
        while cur is not None:
            chain.append(cur)
            cur = parent.get(cur)
        chain.reverse()
        p = (0.0, 0.0, 0.0)
        q = (0.0, 0.0, 0.0, 1.0)
        for c in chain:
            n = nodes[c]
            if fi is None:
                t = tuple(float(v) for v in n.get("translation", (0.0, 0.0, 0.0)))
                r = _qnorm(tuple(float(v) for v in n.get("rotation", (0.0, 0.0, 0.0, 1.0))))
            else:
                tv = ch_data.get((c, "translation"))
                rv = ch_data.get((c, "rotation"))
                t = tuple(float(v) for v in (tv[min(fi, len(tv) - 1)] if tv else n.get("translation", (0.0, 0.0, 0.0))))
                r = _qnorm(tuple(float(v) for v in (rv[min(fi, len(rv) - 1)] if rv else n.get("rotation", (0.0, 0.0, 0.0, 1.0)))))
            rt = _qrot(q, t)
            p = (p[0] + rt[0], p[1] + rt[1], p[2] + rt[2])
            q = _qnorm(_qmul(q, r))
        return p, q

    rest_world = {src: _eval_world(name_to_idx[src], None) for _, _, src, _ in UAL_TO_OASIS_BONES}
    pelvis_rest_p = rest_world["pelvis"][0]

    scale = max(0.1, float(speed_scale))
    t_orig = [float(times[i]) for i in range(lo, hi + 1)]
    scaled_times = [(t - t_orig[0]) / scale for t in t_orig]
    duration_s = scaled_times[-1]

    raw_quats: dict[str, list[tuple[float, float, float, float]]] = {dst: [] for dst, _, _, _ in UAL_TO_OASIS_BONES}
    pelvis_offsets: list[list[float]] = []

    id_q = (0.0, 0.0, 0.0, 1.0)
    sp_s = max(0.1, min(1.0, float(spine_scale)))
    for fi in frame_indices:
        oasis_wrot: dict[str, tuple[float, float, float, float]] = {}
        orig_wrot: dict[str, tuple[float, float, float, float]] = {}
        for dst, par, src, zdeg in UAL_TO_OASIS_BONES:
            _, q_anim = _eval_world(name_to_idx[src], fi)
            _, q_rest = rest_world[src]
            delta = _qnorm(_qmul(q_anim, _qconj(q_rest)))
            qw = _qnorm(_qmul(delta, _q_axis_z(zdeg)))
            orig_wrot[dst] = qw
            if dst in ("Spine0", "Spine1", "Chest") and sp_s < 0.999:
                ql_raw = _qnorm(_qmul(_qconj(orig_wrot[par]), qw))  # type: ignore[index]
                ql = _qslerp(id_q, ql_raw, sp_s)
                oasis_wrot[dst] = _qnorm(_qmul(oasis_wrot[par], ql))  # type: ignore[index]
            elif dst in ("Neck", "Clavicle.L", "Clavicle.R") and sp_s < 0.999:
                # Re-anchor Neck & Clavicles to the straightened Chest so head gaze & arm swing stay natural in world space
                ql = _qnorm(_qmul(_qconj(oasis_wrot[par]), qw))  # type: ignore[index]
                oasis_wrot[dst] = qw
            else:
                oasis_wrot[dst] = qw
                ql = qw if par is None else _qnorm(_qmul(_qconj(oasis_wrot[par]), qw))
            raw_quats[dst].append(ql)
        p_pelv, _ = _eval_world(name_to_idx["pelvis"], fi)
        pelvis_offsets.append([
            (p_pelv[0] - pelvis_rest_p[0]) * _LEG_LEN_RATIO,
            (p_pelv[1] - pelvis_rest_p[1]) * _LEG_LEN_RATIO * float(pelvis_y_scale) + float(pelvis_y_lift_m),
            (p_pelv[2] - pelvis_rest_p[2]) * _LEG_LEN_RATIO,
        ])

    # Apply gentle bounce damping around mean Y on Pelvis, plus temporal smoothing
    if abs(float(pelvis_bounce_scale) - 1.0) > 1e-4 and pelvis_offsets:
        mean_y = sum(p[1] for p in pelvis_offsets) / len(pelvis_offsets)
        bs = float(pelvis_bounce_scale)
        for p in pelvis_offsets:
            p[1] = mean_y + (p[1] - mean_y) * bs
    pelvis_offsets = _smooth_vec3(pelvis_offsets, looping=looping, passes=smooth_passes)

    # Apply gentle mean-pose oscillation softening + temporal smoothing per bone
    soft = max(0.5, min(1.0, float(soften)))
    final_quats: dict[str, list[tuple[float, float, float, float]]] = {}
    for dst, _, _, _ in UAL_TO_OASIS_BONES:
        qs = raw_quats[dst]
        if soft < 0.999:
            bone_soft = soft if dst in _UPPER_BODY_BONES else (0.5 + 0.5 * soft if dst in _ARM_BONES else min(1.0, soft + 0.10))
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
        "  tracks:",
    ]
    for dst, _, _, _ in UAL_TO_OASIS_BONES:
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
