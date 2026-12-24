"""Retarget CC0 Universal Animation Library (UAL1/UAL2) clips onto OasisHumanoid.

Uses exact world-space orthonormal bone-frame alignment (0.0 deg rest-pose error)
from UAL rest frames onto `skeleton.glb` rest frames, with FK plantar grounding.
Exports animation-only glTF 2.0 (.glb) clips directly readable by `oasis-core`
(`AnimationClip::from_glb_bytes`) and `oasis.anim_io`, plus matching `core.oesm`
`Animation` YAML records (and optional inline YAML overrides).
"""

from __future__ import annotations

import argparse
import json
import math
import struct
from pathlib import Path
from typing import Any

# Canonical deformation bone mapping: (oasis_bone, oasis_parent, ual_bone)
UAL_TO_OASIS_BONES: list[tuple[str, str | None, str]] = [
    ("Pelvis", None, "pelvis"),
    ("Spine0", "Pelvis", "spine_01"),
    ("Spine1", "Spine0", "spine_02"),
    ("Chest", "Spine1", "spine_03"),
    ("Neck", "Chest", "neck_01"),
    ("Head", "Neck", "Head"),
    ("Clavicle.L", "Chest", "clavicle_l"),
    ("UpperArm.L", "Clavicle.L", "upperarm_l"),
    ("Forearm.L", "UpperArm.L", "lowerarm_l"),
    ("Hand.L", "Forearm.L", "hand_l"),
    ("Clavicle.R", "Chest", "clavicle_r"),
    ("UpperArm.R", "Clavicle.R", "upperarm_r"),
    ("Forearm.R", "UpperArm.R", "lowerarm_r"),
    ("Hand.R", "Forearm.R", "hand_r"),
    ("Thigh.L", "Pelvis", "thigh_l"),
    ("Calf.L", "Thigh.L", "calf_l"),
    ("Foot.L", "Calf.L", "foot_l"),
    ("Toe.L", "Foot.L", "ball_l"),
    ("Thigh.R", "Pelvis", "thigh_r"),
    ("Calf.R", "Thigh.R", "calf_r"),
    ("Foot.R", "Calf.R", "foot_r"),
    ("Toe.R", "Foot.R", "ball_r"),
] + [
    (f"{fn}{si}.{side}", (f"Hand.{side}" if si == 1 else f"{fn}{si - 1}.{side}"), f"{fn.lower()}_0{si}_{ual_s}")
    for side, ual_s in (("L", "l"), ("R", "r"))
    for fn in ("Thumb", "Index", "Middle", "Ring", "Pinky")
    for si in (1, 2, 3)
]

FINGER_BONE_NAMES: frozenset[str] = frozenset(
    f"{fn}{si}.{side}"
    for side in ("L", "R")
    for fn in ("Thumb", "Index", "Middle", "Ring", "Pinky")
    for si in (1, 2, 3)
)

# Spine/pelvis/head bones transfer pure world rotation delta from rest rather than
# aligning internal joint-to-joint chords (avoids +28 deg forward pelvis tilt from
# MakeHuman's anterior Pelvis pivot offset relative to UAL's rest chord).
SPINE_WORLD_DELTA_BONES: frozenset[str] = frozenset({
    "Pelvis",
    "Spine0",
    "Spine1",
    "Chest",
    "Neck",
    "Head",
})

BONE_MASK_SETS: dict[str, frozenset[str]] = {
    "left_arm": frozenset({
        "Clavicle.L", "UpperArm.L", "Forearm.L", "Hand.L",
        *(b for b in FINGER_BONE_NAMES if b.endswith(".L")),
    }),
    "left_arm_spine": frozenset({
        "Spine1", "Chest", "Clavicle.L", "UpperArm.L", "Forearm.L", "Hand.L",
        *(b for b in FINGER_BONE_NAMES if b.endswith(".L")),
    }),
    "right_arm": frozenset({
        "Spine1", "Chest", "Clavicle.R", "UpperArm.R", "Forearm.R", "Hand.R",
        *(b for b in FINGER_BONE_NAMES if b.endswith(".R")),
    }),
    "upper_body": frozenset({
        "Spine0", "Spine1", "Chest", "Neck", "Head",
        "Clavicle.L", "UpperArm.L", "Forearm.L", "Hand.L",
        "Clavicle.R", "UpperArm.R", "Forearm.R", "Hand.R",
        *FINGER_BONE_NAMES,
    }),
}

DEFAULT_SKELETON_GLB = (
    Path(__file__).resolve().parent
    / "plugins"
    / "core.oesm"
    / "meshes"
    / "actors"
    / "humanoid"
    / "skeleton.glb"
)

# Primary child bone and world hint vector defining each bone's canonical orthonormal basis [aim, orth(hint), cross].
_BONE_AIM_SPEC: dict[str, tuple[str | None, str | None, tuple[float, float, float]]] = {
    "Pelvis":     ("Spine0",     "spine_01",    (0.0, 0.0, 1.0)),
    "Spine0":     ("Spine1",     "spine_02",    (0.0, 0.0, 1.0)),
    "Spine1":     ("Chest",      "spine_03",    (0.0, 0.0, 1.0)),
    "Chest":      ("Neck",       "neck_01",     (0.0, 0.0, 1.0)),
    "Neck":       ("Head",       "Head",        (0.0, 0.0, 1.0)),
    "Head":       (None,         None,          (0.0, 0.0, 1.0)),
    "Clavicle.L": ("UpperArm.L", "upperarm_l",  (0.0, 1.0, 0.0)),
    "UpperArm.L": ("Forearm.L",  "lowerarm_l",  (0.0, 1.0, 0.0)),
    "Forearm.L":  ("Hand.L",     "hand_l",      (0.0, 1.0, 0.0)),
    "Hand.L":     ("Middle1.L",  "middle_01_l", (0.0, 1.0, 0.0)),
    "Clavicle.R": ("UpperArm.R", "upperarm_r",  (0.0, 1.0, 0.0)),
    "UpperArm.R": ("Forearm.R",  "lowerarm_r",  (0.0, 1.0, 0.0)),
    "Forearm.R":  ("Hand.R",     "hand_r",      (0.0, 1.0, 0.0)),
    "Hand.R":     ("Middle1.R",  "middle_01_r", (0.0, 1.0, 0.0)),
    "Thigh.L":    ("Calf.L",     "calf_l",      (0.0, 0.0, 1.0)),
    "Calf.L":     ("Foot.L",     "foot_l",      (0.0, 0.0, 1.0)),
    "Foot.L":     ("Toe.L",      "ball_l",      (0.0, 1.0, 0.0)),
    "Toe.L":      (None,         None,          (0.0, 1.0, 0.0)),
    "Thigh.R":    ("Calf.R",     "calf_r",      (0.0, 0.0, 1.0)),
    "Calf.R":     ("Foot.R",     "foot_r",      (0.0, 0.0, 1.0)),
    "Foot.R":     ("Toe.R",      "ball_r",      (0.0, 1.0, 0.0)),
    "Toe.R":      (None,         None,          (0.0, 1.0, 0.0)),
}
for _side, _us in (("L", "l"), ("R", "r")):
    for _fn in ("Thumb", "Index", "Middle", "Ring", "Pinky"):
        _BONE_AIM_SPEC[f"{_fn}1.{_side}"] = (f"{_fn}2.{_side}", f"{_fn.lower()}_02_{_us}", (0.0, 1.0, 0.0))
        _BONE_AIM_SPEC[f"{_fn}2.{_side}"] = (f"{_fn}3.{_side}", f"{_fn.lower()}_03_{_us}", (0.0, 1.0, 0.0))
        _BONE_AIM_SPEC[f"{_fn}3.{_side}"] = (None, None, (0.0, 1.0, 0.0))

# Curated standard non-combat catalog for core.oesm (strictly movement + sit + dance).
CORE_NONCOMBAT_CATALOG: list[dict[str, Any]] = [
    # --- Canonical Engine Locomotion & Posture (preserved local_ids 1793..1812, 1888..1894) ---
    dict(local_id=1793, clip_name="idle_breathe", pack="ual1", source="Idle_Loop", category="Posture & Idle", looping=True),
    dict(local_id=1797, clip_name="halt_settle", pack="ual1", source="Jump_Land", category="Locomotion", looping=False, speed_scale=1.15),
    dict(local_id=1798, clip_name="stroll_fwd", pack="ual1", source="Walk_Loop", category="Locomotion", looping=True),
    dict(local_id=1799, clip_name="stroll_bwd", pack="ual1", source="Walk_Loop", category="Locomotion", looping=True, reverse=True),
    dict(local_id=1800, clip_name="stroll_left", pack="ual1", source="Walk_Loop", category="Locomotion", looping=True, strafe_yaw_deg=30.0),
    dict(local_id=1801, clip_name="stroll_right", pack="ual1", source="Walk_Loop", category="Locomotion", looping=True, strafe_yaw_deg=-30.0),
    dict(local_id=1802, clip_name="jog_fwd", pack="ual1", source="Jog_Fwd_Loop", category="Locomotion", looping=True),
    dict(local_id=1803, clip_name="jog_bwd", pack="ual1", source="Jog_Fwd_Loop", category="Locomotion", looping=True, reverse=True),
    dict(local_id=1804, clip_name="jog_left", pack="ual1", source="Jog_Fwd_Loop", category="Locomotion", looping=True, strafe_yaw_deg=32.0),
    dict(local_id=1805, clip_name="jog_right", pack="ual1", source="Jog_Fwd_Loop", category="Locomotion", looping=True, strafe_yaw_deg=-32.0),
    dict(local_id=1806, clip_name="dash_fwd", pack="ual1", source="Sprint_Loop", category="Locomotion", looping=True),
    dict(local_id=1807, clip_name="prowl_idle", pack="ual1", source="Crouch_Idle_Loop", category="Locomotion", looping=True),
    dict(local_id=1808, clip_name="prowl_fwd", pack="ual1", source="Crouch_Fwd_Loop", category="Locomotion", looping=True),
    dict(local_id=1809, clip_name="wade_fwd", pack="ual1", source="Walk_Loop", category="Locomotion", looping=True, speed_scale=0.82),
    dict(local_id=1810, clip_name="hop_launch", pack="ual1", source="Jump_Start", category="Locomotion", looping=False, ground_mode="none"),
    dict(local_id=1811, clip_name="hop_airborne", pack="ual1", source="Jump_Loop", category="Locomotion", looping=True, ground_mode="none"),
    dict(local_id=1812, clip_name="hop_land", pack="ual1", source="Jump_Land", category="Locomotion", looping=False),
    dict(local_id=1888, clip_name="paddle_fwd", pack="ual1", source="Swim_Fwd_Loop", category="Swimming", looping=True, ground_mode="none"),
    dict(local_id=1889, clip_name="paddle_bwd", pack="ual1", source="Swim_Fwd_Loop", category="Swimming", looping=True, reverse=True, ground_mode="none"),
    dict(local_id=1890, clip_name="paddle_left", pack="ual1", source="Swim_Fwd_Loop", category="Swimming", looping=True, strafe_yaw_deg=28.0, ground_mode="none"),
    dict(local_id=1891, clip_name="paddle_right", pack="ual1", source="Swim_Fwd_Loop", category="Swimming", looping=True, strafe_yaw_deg=-28.0, ground_mode="none"),
    dict(local_id=1892, clip_name="paddle_tread", pack="ual1", source="Swim_Idle_Loop", category="Swimming", looping=True, ground_mode="none"),
    dict(local_id=1893, clip_name="rise_front", pack="ual2", source="LayToIdle", category="Locomotion", looping=False, ground_mode="floor_clamp"),
    dict(local_id=1894, clip_name="rise_back", pack="ual2", source="LayToIdle", category="Locomotion", looping=False, ground_mode="floor_clamp"),
    # --- Sitting & Dance (1829..1833) ---
    dict(local_id=1829, clip_name="groove_dance", pack="ual1", source="Dance_Loop", category="Emote", looping=True),
    dict(local_id=1830, clip_name="sit_enter", pack="ual1", source="Sitting_Enter", category="Sitting", looping=False),
    dict(local_id=1831, clip_name="sit_idle", pack="ual1", source="Sitting_Idle_Loop", category="Sitting", looping=True),
    dict(local_id=1832, clip_name="sit_talking", pack="ual1", source="Sitting_Talking_Loop", category="Sitting", looping=True),
    dict(local_id=1833, clip_name="sit_exit", pack="ual1", source="Sitting_Exit", category="Sitting", looping=False),
]

# Native full-body Quaternius UAL1/UAL2 Sword & Shield clips (Sanctuary plugin, local_id 1900..1914)
SANCTUARY_COMBAT_CATALOG: list[dict[str, Any]] = [
    dict(local_id=1900, clip_name="sword_idle", pack="ual1", source="Sword_Idle", category="Combat", looping=True),
    dict(local_id=1901, clip_name="sword_attack", pack="ual1", source="Sword_Attack", category="Combat", looping=False),
    dict(local_id=1902, clip_name="sword_regular_a", pack="ual2", source="Sword_Regular_A", category="Combat", looping=False),
    dict(local_id=1903, clip_name="sword_regular_a_rec", pack="ual2", source="Sword_Regular_A_Rec", category="Combat", looping=False),
    dict(local_id=1904, clip_name="sword_regular_b", pack="ual2", source="Sword_Regular_B", category="Combat", looping=False),
    dict(local_id=1905, clip_name="sword_regular_b_rec", pack="ual2", source="Sword_Regular_B_Rec", category="Combat", looping=False),
    dict(local_id=1906, clip_name="sword_regular_c", pack="ual2", source="Sword_Regular_C", category="Combat", looping=False),
    dict(local_id=1907, clip_name="sword_regular_combo", pack="ual2", source="Sword_Regular_Combo", category="Combat", looping=False),
    dict(local_id=1908, clip_name="sword_heavy_combo", pack="ual2", source="Sword_Heavy_Combo", category="Combat", looping=False),
    dict(local_id=1909, clip_name="sword_dash", pack="ual2", source="Sword_Dash", category="Combat", looping=False),
    dict(local_id=1910, clip_name="sword_block", pack="ual2", source="Sword_Block", category="Combat", looping=False),
    dict(local_id=1911, clip_name="idle_shield_loop", pack="ual2", source="Idle_Shield_Loop", category="Combat", looping=True),
    dict(local_id=1912, clip_name="shield_one_shot", pack="ual2", source="Shield_OneShot", category="Combat", looping=False),
    dict(local_id=1913, clip_name="shield_dash", pack="ual2", source="Shield_Dash", category="Combat", looping=False),
    dict(local_id=1914, clip_name="idle_shield_break", pack="ual2", source="Idle_Shield_Break", category="Combat", looping=False),
]

_GLB_MAGIC = 0x46546C67
_GLB_VERSION = 2
_CHUNK_JSON = 0x4E4F534A
_CHUNK_BIN = 0x004E4942


# ---------------------------------------------------------------------------
# Pure Python quaternion & orthonormal 3x3 matrix math (xyzw, right-handed)
# ---------------------------------------------------------------------------

def _qnorm(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def _qconj(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (-q[0], -q[1], -q[2], q[3])


def _qmul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def _qrot(q: tuple[float, float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def _qaxis_angle(axis: tuple[float, float, float], deg: float) -> tuple[float, float, float, float]:
    ax, ay, az = axis
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if n < 1e-12 or abs(deg) < 1e-9:
        return (0.0, 0.0, 0.0, 1.0)
    half = math.radians(deg) * 0.5
    s = math.sin(half) / n
    return (ax * s, ay * s, az * s, math.cos(half))


def _qslerp(a: tuple[float, float, float, float], b: tuple[float, float, float, float], t: float) -> tuple[float, float, float, float]:
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
        dot = -dot
    if dot > 0.9995:
        return _qnorm((
            a[0] + t * (b[0] - a[0]),
            a[1] + t * (b[1] - a[1]),
            a[2] + t * (b[2] - a[2]),
            a[3] + t * (b[3] - a[3]),
        ))
    theta = math.acos(max(-1.0, min(1.0, dot)))
    s = math.sin(theta)
    w1 = math.sin((1.0 - t) * theta) / s
    w2 = math.sin(t * theta) / s
    return _qnorm((
        w1 * a[0] + w2 * b[0],
        w1 * a[1] + w2 * b[1],
        w1 * a[2] + w2 * b[2],
        w1 * a[3] + w2 * b[3],
    ))


def _q2m(q: tuple[float, float, float, float]) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    x, y, z, w = _qnorm(q)
    return (
        (1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)),
        (2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)),
        (2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)),
    )


def _m2q(m: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]) -> tuple[float, float, float, float]:
    m00, m01, m02 = m[0]
    m10, m11, m12 = m[1]
    m20, m21, m22 = m[2]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = 2.0 * math.sqrt(tr + 1.0)
        return _qnorm(((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s))
    if m00 > m11 and m00 > m22:
        s = 2.0 * math.sqrt(max(1e-12, 1.0 + m00 - m11 - m22))
        return _qnorm((0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s))
    if m11 > m22:
        s = 2.0 * math.sqrt(max(1e-12, 1.0 + m11 - m00 - m22))
        return _qnorm(((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s))
    s = 2.0 * math.sqrt(max(1e-12, 1.0 + m22 - m00 - m11))
    return _qnorm(((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s))


def _mat_mul(
    a: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
    b: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    return tuple(
        tuple(a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c] for c in range(3))
        for r in range(3)
    )  # type: ignore[return-value]


def _mat_t(
    a: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    return (
        (a[0][0], a[1][0], a[2][0]),
        (a[0][1], a[1][1], a[2][1]),
        (a[0][2], a[1][2], a[2][2]),
    )


def _mirror_world_mat_x(
    m: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Reflect a 3x3 world rotation matrix across the X=0 sagittal plane: M*R*M with M=diag(-1,1,1)."""
    return (
        (m[0][0], -m[0][1], -m[0][2]),
        (-m[1][0], m[1][1], m[1][2]),
        (-m[2][0], m[2][1], m[2][2]),
    )


def _swap_lr_bone_name(bone_name: str) -> str:
    if bone_name.endswith(".L"):
        return bone_name[:-2] + ".R"
    if bone_name.endswith(".R"):
        return bone_name[:-2] + ".L"
    return bone_name


def _vunit(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n < 1e-8:
        return (0.0, 1.0, 0.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _make_orthonormal_basis(
    aim: tuple[float, float, float],
    hint_ref: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Build right-handed 3x3 basis [e0=unit(aim), e1=orth(hint_ref), e2=cross(e0,e1)]."""
    e0 = _vunit(aim)
    dot_h = hint_ref[0] * e0[0] + hint_ref[1] * e0[1] + hint_ref[2] * e0[2]
    h = (hint_ref[0] - dot_h * e0[0], hint_ref[1] - dot_h * e0[1], hint_ref[2] - dot_h * e0[2])
    if h[0] * h[0] + h[1] * h[1] + h[2] * h[2] < 1e-8:
        alt = (0.0, 0.0, 1.0) if abs(e0[2]) < 0.9 else (1.0, 0.0, 0.0)
        dot_a = alt[0] * e0[0] + alt[1] * e0[1] + alt[2] * e0[2]
        h = (alt[0] - dot_a * e0[0], alt[1] - dot_a * e0[1], alt[2] - dot_a * e0[2])
    e1 = _vunit(h)
    e2 = (
        e0[1] * e1[2] - e0[2] * e1[1],
        e0[2] * e1[0] - e0[0] * e1[2],
        e0[0] * e1[1] - e0[1] * e1[0],
    )
    return (
        (e0[0], e1[0], e2[0]),
        (e0[1], e1[1], e2[1]),
        (e0[2], e1[2], e2[2]),
    )


def _q_to_euler_xyz_deg(q: tuple[float, float, float, float]) -> tuple[float, float, float]:
    x, y, z, w = _qnorm(q)
    r00 = 1.0 - 2.0 * (y * y + z * z)
    r10 = 2.0 * (x * y + w * z)
    r20 = 2.0 * (x * z - w * y)
    r21 = 2.0 * (y * z + w * x)
    r22 = 1.0 - 2.0 * (x * x + y * y)
    ry = math.asin(max(-1.0, min(1.0, -r20)))
    if abs(math.cos(ry)) > 1e-5:
        rx = math.atan2(r21, r22)
        rz = math.atan2(r10, r00)
    else:
        r11 = 1.0 - 2.0 * (x * x + z * z)
        r12 = 2.0 * (y * z - w * x)
        rx = math.atan2(-r12, r11)
        rz = 0.0
    return (math.degrees(rx), math.degrees(ry), math.degrees(rz))


def _q_swing_twist(
    q: tuple[float, float, float, float],
    axis: tuple[float, float, float],
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float], float]:
    """Decompose q = twist * swing where twist rotates around `axis`. Returns (swing, twist, twist_deg)."""
    qn = _qnorm(q)
    ax, ay, az = axis
    an = math.sqrt(ax * ax + ay * ay + az * az)
    ax, ay, az = ax / an, ay / an, az / an
    proj = qn[0] * ax + qn[1] * ay + qn[2] * az
    tw = (ax * proj, ay * proj, az * proj, qn[3])
    tn = math.sqrt(tw[0] * tw[0] + tw[1] * tw[1] + tw[2] * tw[2] + tw[3] * tw[3])
    if tn < 1e-8:
        twist = (0.0, 0.0, 0.0, 1.0)
    else:
        twist = (tw[0] / tn, tw[1] / tn, tw[2] / tn, tw[3] / tn)
        if twist[3] < 0.0:
            twist = (-twist[0], -twist[1], -twist[2], -twist[3])
    sin_half = twist[0] * ax + twist[1] * ay + twist[2] * az
    twist_deg = math.degrees(2.0 * math.atan2(sin_half, twist[3]))
    swing = _qnorm(_qmul(_qconj(twist), qn))
    return swing, twist, twist_deg


def _smooth_quats(
    qs: list[tuple[float, float, float, float]],
    *,
    looping: bool,
    passes: int = 1,
) -> list[tuple[float, float, float, float]]:
    if passes <= 0 or len(qs) < 3:
        return list(qs)
    cur = list(qs)
    n = len(cur)
    period = n - 1 if looping and n > 2 else n
    for _ in range(passes):
        nxt = list(cur)
        for i in range(n):
            if not looping and (i == 0 or i == n - 1):
                continue
            ip = (i - 1) % period if looping else max(0, i - 1)
            in_ = (i + 1) % period if looping else min(n - 1, i + 1)
            qa, qb, qc = cur[ip], cur[i], cur[in_]
            if sum(x * y for x, y in zip(qa, qb)) < 0.0:
                qa = (-qa[0], -qa[1], -qa[2], -qa[3])
            if sum(x * y for x, y in zip(qc, qb)) < 0.0:
                qc = (-qc[0], -qc[1], -qc[2], -qc[3])
            nxt[i] = _qnorm((
                0.25 * qa[0] + 0.50 * qb[0] + 0.25 * qc[0],
                0.25 * qa[1] + 0.50 * qb[1] + 0.25 * qc[1],
                0.25 * qa[2] + 0.50 * qb[2] + 0.25 * qc[2],
                0.25 * qa[3] + 0.50 * qb[3] + 0.25 * qc[3],
            ))
        if looping and n >= 2:
            nxt[-1] = nxt[0]
        cur = nxt
    return cur


def _smooth_vec3(
    vs: list[list[float]],
    *,
    looping: bool,
    passes: int = 1,
) -> list[list[float]]:
    if passes <= 0 or len(vs) < 3:
        return [list(v) for v in vs]
    cur = [list(v) for v in vs]
    n = len(cur)
    period = n - 1 if looping and n > 2 else n
    for _ in range(passes):
        nxt = [list(v) for v in cur]
        for i in range(n):
            if not looping and (i == 0 or i == n - 1):
                continue
            ip = (i - 1) % period if looping else max(0, i - 1)
            in_ = (i + 1) % period if looping else min(n - 1, i + 1)
            nxt[i] = [
                0.25 * cur[ip][k] + 0.50 * cur[i][k] + 0.25 * cur[in_][k]
                for k in range(3)
            ]
        if looping and n >= 2:
            nxt[-1] = list(nxt[0])
        cur = nxt
    return cur


# ---------------------------------------------------------------------------
# GLB parsing & canonical skeleton reader
# ---------------------------------------------------------------------------

def _parse_glb(raw: bytes) -> tuple[dict[str, Any], bytes]:
    if len(raw) < 20:
        raise ValueError("GLB file too short")
    magic, version, _total = struct.unpack_from("<3I", raw, 0)
    if magic != _GLB_MAGIC or version != _GLB_VERSION:
        raise ValueError(f"Unsupported GLB header magic=0x{magic:x} version={version}")
    pos = 12
    gltf: dict[str, Any] | None = None
    bin_chunk = b""
    while pos + 8 <= len(raw):
        clen, ctype = struct.unpack_from("<2I", raw, pos)
        pos += 8
        chunk = raw[pos : pos + clen]
        pos += clen
        if ctype == _CHUNK_JSON:
            gltf = json.loads(chunk.decode("utf-8"))
        elif ctype == _CHUNK_BIN:
            bin_chunk = chunk
    if gltf is None:
        raise ValueError("GLB missing JSON chunk")
    return gltf, bin_chunk


def _pack_glb(gltf: dict[str, Any], bin_data: bytearray) -> bytes:
    while len(bin_data) % 4 != 0:
        bin_data.append(0)
    gltf["buffers"] = [{"byteLength": len(bin_data)}]
    json_bytes = bytearray(json.dumps(gltf, separators=(",", ":")).encode("utf-8"))
    while len(json_bytes) % 4 != 0:
        json_bytes.append(0x20)
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_data)
    return (
        struct.pack("<3I", _GLB_MAGIC, _GLB_VERSION, total_len)
        + struct.pack("<2I", len(json_bytes), _CHUNK_JSON)
        + bytes(json_bytes)
        + struct.pack("<2I", len(bin_data), _CHUNK_BIN)
        + bytes(bin_data)
    )


def _read_accessor(gltf: dict[str, Any], bin_chunk: bytes, acc_idx: int) -> list[Any]:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    count = int(acc["count"])
    comp = int(acc["componentType"])
    typ = str(acc["type"])
    k = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[typ]
    fmt_char = {5126: "f", 5123: "H", 5125: "I", 5121: "B"}[comp]
    elem_sz = struct.calcsize(fmt_char)
    off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    stride = int(bv.get("byteStride") or (k * elem_sz))
    out: list[Any] = []
    for i in range(count):
        vals = struct.unpack_from(f"<{k}{fmt_char}", bin_chunk, off + i * stride)
        out.append(vals[0] if k == 1 else vals)
    return out


def list_glb_clips(glb_path: Path) -> list[str]:
    gltf, _ = _parse_glb(Path(glb_path).read_bytes())
    return [str(a.get("name") or f"clip_{i}") for i, a in enumerate(gltf.get("animations") or [])]


def load_oasis_skeleton_rest(skeleton_glb: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read local rest TRS, parent links, and world rest position/rotation from skeleton.glb."""
    path = Path(skeleton_glb) if skeleton_glb is not None else DEFAULT_SKELETON_GLB
    gltf, _ = _parse_glb(path.read_bytes())
    nodes = gltf.get("nodes") or []
    parent_of: dict[int, int] = {}
    for pi, n in enumerate(nodes):
        for ci in n.get("children") or []:
            parent_of[int(ci)] = pi

    world_cache: dict[int, tuple[tuple[float, float, float], tuple[float, float, float, float]]] = {}

    def _wtrs(i: int) -> tuple[tuple[float, float, float], tuple[float, float, float, float]]:
        if i in world_cache:
            return world_cache[i]
        t = tuple(float(v) for v in (nodes[i].get("translation") or (0.0, 0.0, 0.0)))
        r = _qnorm(tuple(float(v) for v in (nodes[i].get("rotation") or (0.0, 0.0, 0.0, 1.0))))
        if i in parent_of:
            pt, pr = _wtrs(parent_of[i])
            rt = _qrot(pr, t)
            wp = (pt[0] + rt[0], pt[1] + rt[1], pt[2] + rt[2])
            wr = _qnorm(_qmul(pr, r))
        else:
            wp, wr = t, r
        world_cache[i] = (wp, wr)
        return world_cache[i]

    out: dict[str, dict[str, Any]] = {}
    for i, n in enumerate(nodes):
        name = str(n.get("name") or "").strip()
        if not name:
            continue
        pi = parent_of.get(i)
        pname = str(nodes[pi].get("name") or "").strip() if pi is not None else None
        t = tuple(float(v) for v in (n.get("translation") or (0.0, 0.0, 0.0)))
        r = _qnorm(tuple(float(v) for v in (n.get("rotation") or (0.0, 0.0, 0.0, 1.0))))
        wp, wr = _wtrs(i)
        out[name] = {
            "parent": pname,
            "translation": t,
            "rotation": r,
            "world_pos": wp,
            "world_rot": wr,
        }
    return out


# ---------------------------------------------------------------------------
# First-principles world orthonormal bone-frame retargeting & FK grounding
# ---------------------------------------------------------------------------

def _fk_sole_min_y(
    frame_quats: dict[str, tuple[float, float, float, float]],
    pelvis_offset: list[float],
    skel_rest: dict[str, dict[str, Any]],
) -> float:
    """Compute exact minimum plantar sole Y (meters) for one posed frame on skeleton.glb."""
    pelvis_rest = skel_rest["Pelvis"]["world_pos"]
    pelvis_p = (
        pelvis_rest[0] + pelvis_offset[0],
        pelvis_rest[1] + pelvis_offset[1],
        pelvis_rest[2] + pelvis_offset[2],
    )
    pelvis_q = frame_quats["Pelvis"]

    min_y = 1e9
    for side in ("L", "R"):
        thigh = f"Thigh.{side}"
        calf = f"Calf.{side}"
        foot = f"Foot.{side}"
        toe = f"Toe.{side}"

        t_thigh = skel_rest[thigh]["translation"]
        t_calf = skel_rest[calf]["translation"]
        t_foot = skel_rest[foot]["translation"]
        t_toe = skel_rest[toe]["translation"]

        rest_foot_h = skel_rest[foot]["world_pos"][1]
        rest_toe_h = skel_rest[toe]["world_pos"][1]

        dp = _qrot(pelvis_q, t_thigh)
        p_thigh = (pelvis_p[0] + dp[0], pelvis_p[1] + dp[1], pelvis_p[2] + dp[2])
        q_thigh = _qmul(pelvis_q, frame_quats[thigh])

        dp = _qrot(q_thigh, t_calf)
        p_calf = (p_thigh[0] + dp[0], p_thigh[1] + dp[1], p_thigh[2] + dp[2])
        q_calf = _qmul(q_thigh, frame_quats[calf])

        dp = _qrot(q_calf, t_foot)
        p_foot = (p_calf[0] + dp[0], p_calf[1] + dp[1], p_calf[2] + dp[2])
        q_foot = _qmul(q_calf, frame_quats[foot])

        dp = _qrot(q_foot, t_toe)
        p_toe = (p_foot[0] + dp[0], p_foot[1] + dp[1], p_foot[2] + dp[2])
        q_toe = _qmul(q_foot, frame_quats.get(toe, (0.0, 0.0, 0.0, 1.0)))

        foot_down = _qrot(q_foot, (0.0, -1.0, 0.0))
        down_dot = max(0.0, -foot_down[1])
        heel_drop = 0.045 + (rest_foot_h - 0.045) * down_dot
        heel_y = p_foot[1] - heel_drop
        heel_back_off = _qrot(q_foot, (0.0, -heel_drop, -0.042 * down_dot))
        heel_back_y = p_foot[1] + heel_back_off[1]
        ball_y = p_toe[1] - rest_toe_h
        tip_off = _qrot(q_toe, (0.0, 0.0, 0.068))
        tip_y = p_toe[1] + tip_off[1] - rest_toe_h
        min_y = min(min_y, heel_y, heel_back_y, ball_y, tip_y)
    return min_y


def _fk_hand_world_positions(
    frame_quats: dict[str, tuple[float, float, float, float]],
    skel_rest: dict[str, dict[str, Any]],
) -> dict[str, tuple[float, float, float]]:
    """Evaluate FK world positions (relative to Root=0) for Pelvis and Hand.L/R."""
    pelv_p = skel_rest["Pelvis"]["world_pos"]
    q_pelv = frame_quats["Pelvis"]
    q_w: dict[str, tuple[float, float, float, float]] = {"Pelvis": q_pelv}
    p_w: dict[str, tuple[float, float, float]] = {"Pelvis": pelv_p}
    chain = (
        ("Spine0", "Pelvis"),
        ("Spine1", "Spine0"),
        ("Chest", "Spine1"),
        ("Clavicle.L", "Chest"),
        ("UpperArm.L", "Clavicle.L"),
        ("Forearm.L", "UpperArm.L"),
        ("Hand.L", "Forearm.L"),
        ("Clavicle.R", "Chest"),
        ("UpperArm.R", "Clavicle.R"),
        ("Forearm.R", "UpperArm.R"),
        ("Hand.R", "Forearm.R"),
    )
    for bn, pn in chain:
        dp = _qrot(q_w[pn], skel_rest[bn]["translation"])
        pp = p_w[pn]
        p_w[bn] = (pp[0] + dp[0], pp[1] + dp[1], pp[2] + dp[2])
        q_w[bn] = _qnorm(_qmul(q_w[pn], frame_quats[bn]))
    return p_w


def _resolve_bone_rest_aim(
    dst: str,
    ual_name: str,
    ual_rest_pos: dict[str, tuple[float, float, float]],
    skel_rest: dict[str, dict[str, Any]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """Return (ual_aim, oasis_aim, hint_ref) for building orthonormal bone-frame rest bases."""
    oc, uc, hint = _BONE_AIM_SPEC[dst]
    if oc is not None and oc in skel_rest and uc is not None and uc in ual_rest_pos:
        up0, up1 = ual_rest_pos[ual_name], ual_rest_pos[uc]
        op0, op1 = skel_rest[dst]["world_pos"], skel_rest[oc]["world_pos"]
        return (
            (up1[0] - up0[0], up1[1] - up0[1], up1[2] - up0[2]),
            (op1[0] - op0[0], op1[1] - op0[1], op1[2] - op0[2]),
            hint,
        )
    if dst == "Head":
        return (0.0, 1.0, 0.0), (0.0, 1.0, 0.0), hint
    if dst in ("Hand.L", "Hand.R"):
        sx = 1.0 if dst.endswith(".L") else -1.0
        return (sx, 0.0, 0.0), (sx, 0.0, 0.0), hint
    if dst in FINGER_BONE_NAMES:
        # Leaf finger segment (3): inherit parent segment (2->3) rest aim direction
        parent_dst = skel_rest[dst]["parent"]
        if parent_dst and parent_dst in _BONE_AIM_SPEC:
            p_ual = next(u for d, _, u in UAL_TO_OASIS_BONES if d == parent_dst)
            return _resolve_bone_rest_aim(parent_dst, p_ual, ual_rest_pos, skel_rest)
        sx = 1.0 if dst.endswith(".L") else -1.0
        return (sx, 0.0, 0.0), (sx, 0.0, 0.0), hint
    return (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), hint


def retarget_ual_clip(
    glb_path: Path,
    source_clip: str,
    *,
    clip_name: str,
    category: str = "Locomotion",
    looping: bool = True,
    full_body: bool = True,
    speed_scale: float = 1.0,
    smooth_passes: int = 0,
    reverse: bool = False,
    strafe_yaw_deg: float = 0.0,
    ground_mode: str = "clip",
    root_motion: bool = False,
    mirror_lr: bool = False,
    bone_mask: str | None = None,
    time_slice: tuple[float, float] | None = None,
    skeleton_glb: Path | None = None,
    _parsed_cache: tuple[dict[str, Any], bytes] | None = None,
    _skel_rest_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Retarget a UAL1/UAL2 clip onto OasisHumanoid using exact orthonormal bone-frame alignment."""
    if bone_mask is not None:
        if bone_mask not in BONE_MASK_SETS:
            raise ValueError(f"Unknown bone_mask '{bone_mask}'")
        ground_mode = "none"
        root_motion = False

    gltf, bin_chunk = _parsed_cache if _parsed_cache is not None else _parse_glb(Path(glb_path).read_bytes())
    skel_rest = _skel_rest_cache if _skel_rest_cache is not None else load_oasis_skeleton_rest(skeleton_glb)

    nodes = gltf.get("nodes") or []
    name_to_idx = {str(n.get("name")): i for i, n in enumerate(nodes) if n.get("name")}
    parent_of: dict[int, int] = {}
    for pi, n in enumerate(nodes):
        for ci in n.get("children") or []:
            parent_of[int(ci)] = pi

    anims = gltf.get("animations") or []
    anim = next((a for a in anims if a.get("name") == source_clip), None)
    if anim is None:
        raise ValueError(f"Clip '{source_clip}' not found in {glb_path}")

    chan_data: dict[tuple[int, str], tuple[list[float], list[Any]]] = {}
    all_times: list[float] | None = None
    for ch in anim.get("channels") or []:
        tgt = ch.get("target") or {}
        ni = tgt.get("node")
        path = tgt.get("path")
        if ni is None or path not in ("translation", "rotation", "scale"):
            continue
        samp = anim["samplers"][ch["sampler"]]
        ts = [float(t) for t in _read_accessor(gltf, bin_chunk, samp["input"])]
        vs = _read_accessor(gltf, bin_chunk, samp["output"])
        chan_data[(int(ni), str(path))] = (ts, vs)
        if all_times is None or len(ts) > len(all_times):
            all_times = ts

    if not all_times:
        raise ValueError(f"Clip '{source_clip}' has no keyframes")

    n_frames = len(all_times)
    spd = max(0.1, float(speed_scale))
    frame_indices = list(range(n_frames - 1, -1, -1)) if reverse else list(range(n_frames))
    if time_slice is not None and len(frame_indices) >= 2:
        s_frac = max(0.0, min(1.0, float(time_slice[0])))
        e_frac = max(0.0, min(1.0, float(time_slice[1])))
        i0 = int(round(s_frac * (len(frame_indices) - 1)))
        i1 = int(round(e_frac * (len(frame_indices) - 1)))
        if i1 <= i0:
            i1 = min(len(frame_indices) - 1, i0 + 1)
            i0 = max(0, i1 - 1)
        frame_indices = frame_indices[i0 : i1 + 1]
    if reverse:
        t_start = all_times[frame_indices[0]]
        scaled_times = [round((t_start - all_times[fi]) / spd, 4) for fi in frame_indices]
    else:
        t0 = all_times[frame_indices[0]]
        scaled_times = [round((all_times[fi] - t0) / spd, 4) for fi in frame_indices]
    duration_s = round(max(0.05, scaled_times[-1]), 4)

    def _sample_node_local(ni: int, fi: int | None) -> tuple[tuple[float, float, float], tuple[float, float, float, float], tuple[float, float, float]]:
        node = nodes[ni]
        t = tuple(float(v) for v in (node.get("translation") or (0.0, 0.0, 0.0)))
        r = _qnorm(tuple(float(v) for v in (node.get("rotation") or (0.0, 0.0, 0.0, 1.0))))
        s = tuple(float(v) for v in (node.get("scale") or (1.0, 1.0, 1.0)))
        if fi is not None:
            if (ni, "translation") in chan_data:
                _, vs = chan_data[(ni, "translation")]
                v = vs[min(fi, len(vs) - 1)]
                t = (float(v[0]), float(v[1]), float(v[2]))
            if (ni, "rotation") in chan_data:
                _, vs = chan_data[(ni, "rotation")]
                v = vs[min(fi, len(vs) - 1)]
                r = _qnorm((float(v[0]), float(v[1]), float(v[2]), float(v[3])))
            if (ni, "scale") in chan_data:
                _, vs = chan_data[(ni, "scale")]
                v = vs[min(fi, len(vs) - 1)]
                s = (float(v[0]), float(v[1]), float(v[2]))
        return t, r, s

    def _eval_world(ni: int, fi: int | None, cache: dict[int, tuple[tuple[float, float, float], tuple[float, float, float, float]]]):
        if ni in cache:
            return cache[ni]
        t, r, s = _sample_node_local(ni, fi)
        if ni in parent_of:
            pt, pr = _eval_world(parent_of[ni], fi, cache)
            _, _, pps = _sample_node_local(parent_of[ni], fi)
            st = (t[0] * pps[0], t[1] * pps[1], t[2] * pps[2])
            rt = _qrot(pr, st)
            wt = (pt[0] + rt[0], pt[1] + rt[1], pt[2] + rt[2])
            wr = _qnorm(_qmul(pr, r))
        else:
            wt, wr = t, r
        cache[ni] = (wt, wr)
        return cache[ni]

    # Precompute rest world poses & orthonormal rest bone bases for both UAL and Oasis
    rest_cache: dict[int, Any] = {}
    ual_rest_pos: dict[str, tuple[float, float, float]] = {}
    ual_rest_rot: dict[str, tuple[float, float, float, float]] = {}
    active_bones: list[tuple[str, str | None, str]] = []
    for dst, parent_dst, ual_name in UAL_TO_OASIS_BONES:
        if ual_name not in name_to_idx or dst not in skel_rest:
            if dst in FINGER_BONE_NAMES:
                continue
            raise ValueError(f"Expected bone '{ual_name}' -> '{dst}' missing in rig")
        wt, wr = _eval_world(name_to_idx[ual_name], None, rest_cache)
        ual_rest_pos[ual_name] = wt
        ual_rest_rot[ual_name] = wr
        active_bones.append((dst, parent_dst, ual_name))

    b_ual_rest: dict[str, Any] = {}
    b_oas_rest_t: dict[str, Any] = {}
    r_oas_rest_world: dict[str, Any] = {}
    r_ual_rest_world_inv: dict[str, Any] = {}
    for dst, _, ual_name in active_bones:
        u_aim, o_aim, hint = _resolve_bone_rest_aim(dst, ual_name, ual_rest_pos, skel_rest)
        b_ual = _make_orthonormal_basis(u_aim, hint)
        b_oas = _make_orthonormal_basis(o_aim, hint)
        b_ual_rest[dst] = b_ual
        b_oas_rest_t[dst] = _mat_t(b_oas)
        r_oas_rest_world[dst] = _q2m(skel_rest[dst]["world_rot"])
        r_ual_rest_world_inv[dst] = _mat_t(_q2m(ual_rest_rot[ual_name]))

    root_idx = name_to_idx.get("root")
    ual_root_rest_pos = _eval_world(root_idx, None, rest_cache)[0] if root_idx is not None else (0.0, 0.0, 0.0)

    # Scale root/pelvis translation by hip height ratio
    ual_hip_h = abs(ual_rest_pos["pelvis"][1] - ual_root_rest_pos[1])
    oasis_hip_h = abs(skel_rest["Pelvis"]["world_pos"][1])
    hip_ratio = (oasis_hip_h / ual_hip_h) if ual_hip_h > 1e-4 else 1.0

    raw_quats: dict[str, list[tuple[float, float, float, float]]] = {dst: [] for dst, _, _ in active_bones}
    pelvis_offsets: list[list[float]] = []
    root_offsets: list[list[float]] = []

    for fi in frame_indices:
        fcache: dict[int, Any] = {}
        r_oasis_world: dict[str, Any] = {}
        for dst, _, ual_name in active_bones:
            _, wr = _eval_world(name_to_idx[ual_name], fi, fcache)
            r_ual_delta = _mat_mul(_q2m(wr), r_ual_rest_world_inv[dst])
            if dst in SPINE_WORLD_DELTA_BONES:
                # Pure world rotation delta from rest preserves sculpted upright spine/pelvis posture.
                r_oas_target = _mat_mul(r_ual_delta, r_oas_rest_world[dst])
            else:
                # Exact world delta applied to UAL bone basis, then projected to Oasis bone basis:
                # R_oasis_world(t) = (R_ual_world(t) * R_ual_rest^T * B_ual_rest) * B_oasis_rest^T * R_oasis_rest_world
                b_ual_anim = _mat_mul(r_ual_delta, b_ual_rest[dst])
                r_oas_target = _mat_mul(_mat_mul(b_ual_anim, b_oas_rest_t[dst]), r_oas_rest_world[dst])
            r_oasis_world[dst] = r_oas_target

        if mirror_lr:
            r_oasis_world = {
                dst: _mirror_world_mat_x(r_oasis_world[_swap_lr_bone_name(dst)])
                for dst in r_oasis_world
            }

        frame_local: dict[str, tuple[float, float, float, float]] = {}
        for dst, parent_dst, _ in active_bones:
            r_loc = r_oasis_world[dst] if parent_dst is None else _mat_mul(_mat_t(r_oasis_world[parent_dst]), r_oasis_world[dst])
            frame_local[dst] = _m2q(r_loc)

        # World-preserving LBS counter-twist distribution (0.00 deg world aim error):
        # Transfers opposite-sign wrist X-twist up to Forearm (when Forearm twist remains <= 35 deg)
        # and transfers knee axial Y-twist from Calf up into Thigh.
        for side in ("L", "R"):
            farm, hand = f"Forearm.{side}", f"Hand.{side}"
            if farm in frame_local and hand in frame_local:
                _, _, f_tw_deg = _q_swing_twist(frame_local[farm], (1.0, 0.0, 0.0))
                _, _, h_tw_deg = _q_swing_twist(frame_local[hand], (1.0, 0.0, 0.0))
                if abs(h_tw_deg) > 10.0:
                    xfer = h_tw_deg * 0.90
                    if abs(f_tw_deg + xfer) <= 35.0:
                        qx = _qaxis_angle((1.0, 0.0, 0.0), xfer)
                        frame_local[farm] = _qnorm(_qmul(frame_local[farm], qx))
                        frame_local[hand] = _qnorm(_qmul(_qconj(qx), frame_local[hand]))
            thigh, calf = f"Thigh.{side}", f"Calf.{side}"
            if thigh in frame_local and calf in frame_local:
                _, _, c_tw_deg = _q_swing_twist(frame_local[calf], (0.0, 1.0, 0.0))
                if abs(c_tw_deg) > 2.0:
                    qy = _qaxis_angle((0.0, 1.0, 0.0), c_tw_deg * 0.90)
                    frame_local[thigh] = _qnorm(_qmul(frame_local[thigh], qy))
                    frame_local[calf] = _qnorm(_qmul(_qconj(qy), frame_local[calf]))

        # Minimal narrow-shoulder body-clearance guard: ONLY if hanging Hand.L/R is inside hip_outer_x + 2cm
        fk_pos = _fk_hand_world_positions(frame_local, skel_rest)
        pelv_x = fk_pos["Pelvis"][0]
        pelv_y = fk_pos["Pelvis"][1]
        for side, sign in (("L", 1.0), ("R", -1.0)):
            hand_p = fk_pos[f"Hand.{side}"]
            if hand_p[1] < pelv_y + 0.15:
                hand_out_x = (hand_p[0] - pelv_x) * sign
                if hand_out_x < 0.1814:
                    abd_deg = min(4.0, (0.1814 - hand_out_x) * 80.0)
                    frame_local[f"UpperArm.{side}"] = _qnorm(
                        _qmul(_qaxis_angle((0.0, 0.0, 1.0), sign * abd_deg), frame_local[f"UpperArm.{side}"])
                    )

        for dst, _, _ in active_bones:
            raw_quats[dst].append(frame_local[dst])

        p_pelv = _eval_world(name_to_idx["pelvis"], fi, fcache)[0]
        p_root = _eval_world(root_idx, fi, fcache)[0] if root_idx is not None else (0.0, 0.0, 0.0)
        root_delta = [
            (p_root[0] - ual_root_rest_pos[0]) * hip_ratio,
            (p_root[1] - ual_root_rest_pos[1]) * hip_ratio,
            (p_root[2] - ual_root_rest_pos[2]) * hip_ratio,
        ]
        p_pelv_rel = (
            p_pelv[0] - (p_root[0] - ual_root_rest_pos[0]),
            p_pelv[1] - (p_root[1] - ual_root_rest_pos[1]),
            p_pelv[2] - (p_root[2] - ual_root_rest_pos[2]),
        )
        po = [
            (p_pelv_rel[0] - ual_rest_pos["pelvis"][0]) * hip_ratio,
            (p_pelv_rel[1] - ual_rest_pos["pelvis"][1]) * hip_ratio,
            (p_pelv_rel[2] - ual_rest_pos["pelvis"][2]) * hip_ratio,
        ]
        if mirror_lr:
            root_delta[0] = -root_delta[0]
            po[0] = -po[0]
        pelvis_offsets.append(po)
        root_offsets.append(root_delta)

    # Optional diagonal strafe yaw (rotate Pelvis + counter-rotate Spine/Chest/Neck so upper body faces forward)
    if abs(float(strafe_yaw_deg)) > 1e-4:
        yaw = float(strafe_yaw_deg)
        q_pelv_yaw = _qaxis_angle((0.0, 1.0, 0.0), yaw)
        q_sp0 = _qaxis_angle((0.0, 1.0, 0.0), -0.30 * yaw)
        q_sp1 = _qaxis_angle((0.0, 1.0, 0.0), -0.35 * yaw)
        q_ch = _qaxis_angle((0.0, 1.0, 0.0), -0.25 * yaw)
        q_nk = _qaxis_angle((0.0, 1.0, 0.0), -0.10 * yaw)
        for idx in range(len(frame_indices)):
            raw_quats["Pelvis"][idx] = _qnorm(_qmul(q_pelv_yaw, raw_quats["Pelvis"][idx]))
            raw_quats["Spine0"][idx] = _qnorm(_qmul(q_sp0, raw_quats["Spine0"][idx]))
            raw_quats["Spine1"][idx] = _qnorm(_qmul(q_sp1, raw_quats["Spine1"][idx]))
            raw_quats["Chest"][idx] = _qnorm(_qmul(q_ch, raw_quats["Chest"][idx]))
            raw_quats["Neck"][idx] = _qnorm(_qmul(q_nk, raw_quats["Neck"][idx]))
            px, py, pz = pelvis_offsets[idx]
            rx, ry, rz = _qrot(q_pelv_yaw, (px, py, pz))
            pelvis_offsets[idx] = [rx, ry, rz]

    # Clean resting palmar curl fallback ONLY when a clip genuinely has zero finger rotation tracks/motion
    _fallback_z = {
        ("Index", "1"): 12.0, ("Index", "2"): 18.0, ("Index", "3"): 10.0,
        ("Middle", "1"): 15.0, ("Middle", "2"): 22.0, ("Middle", "3"): 12.0,
        ("Ring", "1"): 18.0, ("Ring", "2"): 26.0, ("Ring", "3"): 14.0,
        ("Pinky", "1"): 22.0, ("Pinky", "2"): 28.0, ("Pinky", "3"): 16.0,
    }
    for dst, _, ual_name in active_bones:
        if dst not in FINGER_BONE_NAMES:
            continue
        has_track = (name_to_idx[ual_name], "rotation") in chan_data
        qs = raw_quats[dst]
        max_ang = max(2.0 * math.degrees(math.acos(max(-1.0, min(1.0, abs(q[3]))))) for q in qs)
        if not has_track and max_ang < 1.0:
            side = dst[-1]
            sgn = 1.0 if side == "L" else -1.0
            base = dst[:-2]
            fn, seg = base[:-1], base[-1]
            if fn == "Thumb":
                e_deg = {"1": (4.0, 6.0, -3.0), "2": (8.0, 10.0, 2.0), "3": (12.0, 8.0, 6.0)}[seg]
                q_fb = _qnorm(_qmul(_qaxis_angle((0.0, 0.0, 1.0), sgn * e_deg[2]), _qmul(_qaxis_angle((0.0, 1.0, 0.0), sgn * e_deg[1]), _qaxis_angle((1.0, 0.0, 0.0), e_deg[0]))))
            else:
                zdeg = _fallback_z.get((fn, seg), 16.0)
                q_fb = _qaxis_angle((0.0, 0.0, 1.0), -sgn * zdeg)
            raw_quats[dst] = [q_fb for _ in qs]

    # Temporal smoothing + hemisphere-locked slerp continuity + exact loop closure
    final_quats: dict[str, list[tuple[float, float, float, float]]] = {}
    for dst, _, _ in active_bones:
        qs = _smooth_quats(raw_quats[dst], looping=looping, passes=smooth_passes)
        locked: list[tuple[float, float, float, float]] = []
        for q in qs:
            if locked and sum(a * b for a, b in zip(locked[-1], q)) < 0.0:
                q = (-q[0], -q[1], -q[2], -q[3])
            locked.append(q)
        if looping and len(locked) >= 2:
            if time_slice is not None and len(locked) >= 5:
                # Blend last 20% of sliced loop cleanly back into frame 0 to prevent seam pops
                tail = max(2, len(locked) // 5)
                q0 = locked[0]
                for ti in range(tail):
                    idx = len(locked) - tail + ti
                    alpha = (ti + 1) / tail
                    locked[idx] = _qslerp(locked[idx], q0, alpha)
            else:
                q0 = locked[0]
                if sum(a * b for a, b in zip(locked[-2], q0)) < 0.0:
                    q0 = (-q0[0], -q0[1], -q0[2], -q0[3])
                locked[-1] = q0
        final_quats[dst] = locked

    pelvis_offsets = _smooth_vec3(pelvis_offsets, looping=looping, passes=smooth_passes)
    if looping and len(pelvis_offsets) >= 2:
        pelvis_offsets[-1] = list(pelvis_offsets[0])

    # FK automatic foot grounding
    ground_shift_y = 0.0
    if ground_mode == "clip":
        sole_ys = [
            _fk_sole_min_y({b: final_quats[b][i] for b in final_quats}, pelvis_offsets[i], skel_rest)
            for i in range(len(scaled_times))
        ]
        min_sole_y = min(sole_ys)
        ground_shift_y = -min_sole_y
        for po in pelvis_offsets:
            po[1] += ground_shift_y
    elif ground_mode == "floor_clamp":
        max_lift = 0.0
        for i in range(len(scaled_times)):
            sy = _fk_sole_min_y({b: final_quats[b][i] for b in final_quats}, pelvis_offsets[i], skel_rest)
            if sy < 0.0:
                pelvis_offsets[i][1] += -sy
                max_lift = max(max_lift, -sy)
        ground_shift_y = max_lift

    post_sole_ys = [
        _fk_sole_min_y({b: final_quats[b][i] for b in final_quats}, pelvis_offsets[i], skel_rest)
        for i in range(len(scaled_times))
    ]

    tracks: dict[str, list[dict[str, Any]]] = {}
    if root_motion and any(any(abs(c) > 1e-4 for c in ro) for ro in root_offsets):
        tracks["Root"] = [
            {
                "time_s": t_s,
                "rot_quat": [0.0, 0.0, 0.0, 1.0],
                "pos_offset": [round(c, 5) for c in ro],
            }
            for t_s, ro in zip(scaled_times, root_offsets)
        ]

    for dst, _, _ in active_bones:
        kfs: list[dict[str, Any]] = []
        for idx, (t_s, rq) in enumerate(zip(scaled_times, final_quats[dst])):
            entry: dict[str, Any] = {
                "time_s": t_s,
                "rot_quat": [round(c, 6) for c in rq],
            }
            if dst == "Pelvis":
                entry["pos_offset"] = [round(c, 5) for c in pelvis_offsets[idx]]
            kfs.append(entry)
        tracks[dst] = kfs

    if bone_mask is not None:
        mask_set = BONE_MASK_SETS[bone_mask]
        tracks = {b: kfs for b, kfs in tracks.items() if b in mask_set}

    return {
        "clip_name": clip_name,
        "category": category,
        "duration_s": duration_s,
        "looping": bool(looping),
        "full_body": bool(full_body),
        "ground_shift_y": round(ground_shift_y, 5),
        "min_sole_y": round(min(post_sole_ys), 5),
        "max_sole_y": round(max(post_sole_ys), 5),
        "frame_count": len(scaled_times),
        "tracks": tracks,
    }


# ---------------------------------------------------------------------------
# Animation-only glTF 2.0 (.glb) & YAML serializers
# ---------------------------------------------------------------------------

def build_animation_glb_bytes(
    retargeted: dict[str, Any],
    *,
    skeleton_glb: Path | None = None,
    _skel_rest_cache: dict[str, dict[str, Any]] | None = None,
) -> bytes:
    """Serialize a retargeted animation dict into an animation-only glTF 2.0 .glb.

    Matches `oasis-core`'s `AnimationClip::from_glb_bytes` and `oasis.anim_io.parse_animation_glb_bytes`
    with explicit `byteOffset` on every `bufferView` and `accessor`.
    """
    skel_rest = _skel_rest_cache if _skel_rest_cache is not None else load_oasis_skeleton_rest(skeleton_glb)
    tracks = retargeted["tracks"]
    ordered_bones = ["Root"] + [dst for dst, _, _ in UAL_TO_OASIS_BONES if dst in skel_rest and (dst in tracks or dst not in FINGER_BONE_NAMES)]
    bone_to_node = {name: idx for idx, name in enumerate(ordered_bones)}

    children_map: dict[int, list[int]] = {i: [] for i in range(len(ordered_bones))}
    nodes: list[dict[str, Any]] = []
    for i, name in enumerate(ordered_bones):
        info = skel_rest[name]
        parent_name = info["parent"]
        if parent_name in bone_to_node:
            children_map[bone_to_node[parent_name]].append(i)
        t = info["translation"]
        r = info.get("rotation", (0.0, 0.0, 0.0, 1.0))
        nodes.append({
            "name": name,
            "translation": [round(float(t[0]), 6), round(float(t[1]), 6), round(float(t[2]), 6)],
            "rotation": [round(float(r[0]), 6), round(float(r[1]), 6), round(float(r[2]), 6), round(float(r[3]), 6)],
        })
    for i, chs in children_map.items():
        if chs:
            nodes[i]["children"] = chs

    bin_data = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []

    def _append_bytes(payload: bytes) -> int:
        while len(bin_data) % 4 != 0:
            bin_data.append(0)
        off = len(bin_data)
        bin_data.extend(payload)
        bv_idx = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(payload)})
        return bv_idx

    first_keys = next(iter(tracks.values()))
    shared_times = [float(k["time_s"]) for k in first_keys]
    t_bv = _append_bytes(struct.pack(f"<{len(shared_times)}f", *shared_times))
    shared_t_acc = len(accessors)
    accessors.append({
        "bufferView": t_bv,
        "byteOffset": 0,
        "componentType": 5126,
        "count": len(shared_times),
        "type": "SCALAR",
        "min": [min(shared_times)],
        "max": [max(shared_times)],
    })

    samplers: list[dict[str, Any]] = []
    channels: list[dict[str, Any]] = []

    for bone_name, keys in tracks.items():
        if bone_name not in bone_to_node or not keys:
            continue
        node_idx = bone_to_node[bone_name]
        times = [float(k["time_s"]) for k in keys]
        if times == shared_times:
            t_acc = shared_t_acc
        else:
            tbv = _append_bytes(struct.pack(f"<{len(times)}f", *times))
            t_acc = len(accessors)
            accessors.append({
                "bufferView": tbv,
                "byteOffset": 0,
                "componentType": 5126,
                "count": len(times),
                "type": "SCALAR",
                "min": [min(times)],
                "max": [max(times)],
            })

        rot_floats: list[float] = []
        for k in keys:
            q = _qnorm(tuple(float(c) for c in k["rot_quat"]))
            rot_floats.extend(q)
        r_bv = _append_bytes(struct.pack(f"<{len(rot_floats)}f", *rot_floats))
        r_acc = len(accessors)
        accessors.append({
            "bufferView": r_bv,
            "byteOffset": 0,
            "componentType": 5126,
            "count": len(times),
            "type": "VEC4",
        })
        r_samp = len(samplers)
        samplers.append({"input": t_acc, "output": r_acc, "interpolation": "LINEAR"})
        channels.append({"sampler": r_samp, "target": {"node": node_idx, "path": "rotation"}})

        if any("pos_offset" in k and any(abs(float(c)) > 1e-5 for c in k["pos_offset"]) for k in keys):
            rest_t = skel_rest[bone_name]["translation"]
            pos_floats: list[float] = []
            for k in keys:
                po = k.get("pos_offset") or (0.0, 0.0, 0.0)
                pos_floats.extend([
                    float(rest_t[0]) + float(po[0]),
                    float(rest_t[1]) + float(po[1]),
                    float(rest_t[2]) + float(po[2]),
                ])
            p_bv = _append_bytes(struct.pack(f"<{len(pos_floats)}f", *pos_floats))
            p_acc = len(accessors)
            accessors.append({
                "bufferView": p_bv,
                "byteOffset": 0,
                "componentType": 5126,
                "count": len(times),
                "type": "VEC3",
            })
            p_samp = len(samplers)
            samplers.append({"input": t_acc, "output": p_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": p_samp, "target": {"node": node_idx, "path": "translation"}})

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "oasis.retarget_ual"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": nodes,
        "buffers": [{"byteLength": len(bin_data)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "animations": [{
            "name": retargeted["clip_name"],
            "samplers": samplers,
            "channels": channels,
            "extras": {"looping": bool(retargeted["looping"])},
        }],
    }
    return _pack_glb(gltf, bin_data)


def format_animation_record_yaml(
    *,
    local_id: int,
    clip_name: str,
    category: str,
    duration_s: float,
    looping: bool,
    full_body: bool = True,
    clip_path: str | None = None,
    plugin_id: str = "core",
) -> str:
    """Format a canonical Animation YAML record pointing at clip_path."""
    vpath = clip_path or f"animations/{clip_name}.glb"
    return (
        "record_type: Animation\n"
        f"local_id: {int(local_id)}\n"
        f"editor_id: {plugin_id}:anim_{clip_name}\n"
        "data:\n"
        f"  clip_name: {clip_name}\n"
        f"  category: {category}\n"
        f"  duration_s: {duration_s:.4f}\n"
        f"  looping: {'true' if looping else 'false'}\n"
        f"  full_body: {'true' if full_body else 'false'}\n"
        f"  clip_path: {vpath}\n"
    )


def retarget_ual_clip_to_yaml(
    glb_path: Path,
    source_clip: str,
    override_editor_id: str,
    clip_name: str,
    category: str = "Locomotion",
    looping: bool = True,
    full_body: bool = True,
    speed_scale: float = 1.0,
    smooth_passes: int = 0,
    reverse: bool = False,
    strafe_yaw_deg: float = 0.0,
    ground_mode: str = "clip",
    skeleton_glb: Path | None = None,
    _parsed_cache: tuple[dict[str, Any], bytes] | None = None,
) -> str:
    """Backward-compatible inline Animation YAML override serializer."""
    res = retarget_ual_clip(
        glb_path,
        source_clip,
        clip_name=clip_name,
        category=category,
        looping=looping,
        full_body=full_body,
        speed_scale=speed_scale,
        smooth_passes=smooth_passes,
        reverse=reverse,
        strafe_yaw_deg=strafe_yaw_deg,
        ground_mode=ground_mode,
        skeleton_glb=skeleton_glb,
        _parsed_cache=_parsed_cache,
    )
    lines = [
        'record_type: "Animation"',
        f'override: "{override_editor_id}"',
        "data:",
        f'  clip_name: "{res["clip_name"]}"',
        f'  category: "{res["category"]}"',
        f"  duration_s: {res['duration_s']:.4f}",
        f"  looping: {'true' if res['looping'] else 'false'}",
        f"  full_body: {'true' if res['full_body'] else 'false'}",
        "  tracks:",
    ]
    for bone, kfs in res["tracks"].items():
        lines.append(f"    {bone}:")
        for kf in kfs:
            rq = kf["rot_quat"]
            rd = _q_to_euler_xyz_deg(tuple(rq))
            base = (
                f"      - {{ time_s: {kf['time_s']:.4f}, "
                f"rot_deg: [{rd[0]:.2f}, {rd[1]:.2f}, {rd[2]:.2f}], "
                f"rot_quat: [{rq[0]:.6f}, {rq[1]:.6f}, {rq[2]:.6f}, {rq[3]:.6f}]"
            )
            if "pos_offset" in kf:
                po = kf["pos_offset"]
                base += f", pos_offset: [{po[0]:.5f}, {po[1]:.5f}, {po[2]:.5f}]"
            lines.append(base + " }")
    return "\n".join(lines) + "\n"


def retarget_core_noncombat_library(
    ual1_glb: Path,
    ual2_glb: Path,
    core_plugin_dir: Path,
    *,
    skeleton_glb: Path | None = None,
    catalog: list[dict[str, Any]] | None = None,
    plugin_id: str = "core",
) -> list[dict[str, Any]]:
    """Batch-retarget UAL1+UAL2 clips into a plugin's animations/ GLBs + Animation YAML records."""
    if skeleton_glb is not None:
        skel_path = Path(skeleton_glb)
    else:
        candidate = Path(core_plugin_dir) / "meshes" / "actors" / "humanoid" / "skeleton.glb"
        skel_path = candidate if candidate.exists() else DEFAULT_SKELETON_GLB
    skel_rest = load_oasis_skeleton_rest(skel_path)
    parsed_by_pack = {
        "ual1": _parse_glb(Path(ual1_glb).read_bytes()),
        "ual2": _parse_glb(Path(ual2_glb).read_bytes()),
    }
    glb_by_pack = {"ual1": Path(ual1_glb), "ual2": Path(ual2_glb)}

    anim_dir = Path(core_plugin_dir) / "animations"
    rec_dir = Path(core_plugin_dir) / "records" / "animations"
    anim_dir.mkdir(parents=True, exist_ok=True)
    rec_dir.mkdir(parents=True, exist_ok=True)

    entries = catalog if catalog is not None else CORE_NONCOMBAT_CATALOG
    report: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()

    for spec in entries:
        lid = int(spec["local_id"])
        cname = str(spec["clip_name"])
        if lid in seen_ids:
            raise ValueError(f"Duplicate local_id {lid} in animation catalog")
        if cname in seen_names:
            raise ValueError(f"Duplicate clip_name '{cname}' in animation catalog")
        seen_ids.add(lid)
        seen_names.add(cname)

        pack = str(spec["pack"])
        ret = retarget_ual_clip(
            glb_by_pack[pack],
            str(spec["source"]),
            clip_name=cname,
            category=str(spec.get("category", "Locomotion")),
            looping=bool(spec.get("looping", True)),
            full_body=bool(spec.get("full_body", True)),
            speed_scale=float(spec.get("speed_scale", 1.0)),
            smooth_passes=int(spec.get("smooth_passes", 0)),
            reverse=bool(spec.get("reverse", False)),
            strafe_yaw_deg=float(spec.get("strafe_yaw_deg", 0.0)),
            ground_mode=str(spec.get("ground_mode", "clip")),
            root_motion=bool(spec.get("root_motion", False)),
            mirror_lr=bool(spec.get("mirror_lr", False)),
            bone_mask=spec.get("bone_mask"),
            time_slice=spec.get("time_slice"),
            skeleton_glb=skel_path,
            _parsed_cache=parsed_by_pack[pack],
            _skel_rest_cache=skel_rest,
        )
        glb_bytes = build_animation_glb_bytes(ret, skeleton_glb=skel_path, _skel_rest_cache=skel_rest)
        glb_out = anim_dir / f"{cname}.glb"
        glb_out.write_bytes(glb_bytes)

        yaml_text = format_animation_record_yaml(
            local_id=lid,
            clip_name=cname,
            category=ret["category"],
            duration_s=ret["duration_s"],
            looping=ret["looping"],
            full_body=ret["full_body"],
            clip_path=f"animations/{cname}.glb",
            plugin_id=plugin_id,
        )
        rec_out = rec_dir / f"{plugin_id}_anim_{cname}.yaml"
        rec_out.write_text(yaml_text, encoding="utf-8")

        report.append({
            "local_id": lid,
            "editor_id": f"{plugin_id}:anim_{cname}",
            "clip_name": cname,
            "source": f"{pack}:{spec['source']}",
            "duration_s": ret["duration_s"],
            "looping": ret["looping"],
            "frames": ret["frame_count"],
            "ground_shift_y": ret["ground_shift_y"],
            "min_sole_y": ret["min_sole_y"],
            "glb_bytes": len(glb_bytes),
        })
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Retarget UAL1/UAL2 clips onto OasisHumanoid.")
    ap.add_argument("--glb", help="Path to single source UAL .glb")
    ap.add_argument("--ual1", help="Path to UAL1_Standard.glb (for --batch-core)")
    ap.add_argument("--ual2", help="Path to UAL2_Standard.glb (for --batch-core)")
    ap.add_argument("--skeleton", default=str(DEFAULT_SKELETON_GLB), help="Path to canonical skeleton.glb")
    ap.add_argument("--list", action="store_true", help="List clips in --glb and exit")
    ap.add_argument("--batch-core", help="Batch-retarget all non-combat UAL1+UAL2 clips into core.oesm dir")
    ap.add_argument("--batch-sanctuary", help="Batch-retarget all Sanctuary combat/warming clips into sanctuary.oesp dir")
    ap.add_argument("--clip", help="Single source clip name")
    ap.add_argument("--clip-name", help="Target Oasis clip_name")
    ap.add_argument("--category", default="Locomotion")
    ap.add_argument("--speed-scale", type=float, default=1.0)
    ap.add_argument("--smooth-passes", type=int, default=0)
    ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--strafe-yaw", type=float, default=0.0)
    ap.add_argument("--ground-mode", choices=("clip", "none"), default="clip")
    ap.add_argument("--root-motion", action="store_true")
    ap.add_argument("--no-loop", action="store_true")
    ap.add_argument("--out-glb", help="Output animation-only .glb path")
    ap.add_argument("--out-yaml", help="Output inline YAML override path")
    ap.add_argument("--override", help="Override EditorID (when using --out-yaml)")
    args = ap.parse_args()

    skel_path = Path(args.skeleton)
    if args.list:
        if not args.glb:
            ap.error("--glb is required with --list")
        for name in list_glb_clips(Path(args.glb)):
            print(name)
        return 0

    if args.batch_core:
        if not (args.ual1 and args.ual2):
            ap.error("--ual1 and --ual2 are required with --batch-core")
        rep = retarget_core_noncombat_library(
            Path(args.ual1),
            Path(args.ual2),
            Path(args.batch_core),
            skeleton_glb=skel_path,
            catalog=CORE_NONCOMBAT_CATALOG,
            plugin_id="core",
        )
        print(json.dumps({"ok": True, "count": len(rep), "clips": rep}, indent=2))
        return 0

    if args.batch_sanctuary:
        if not (args.ual1 and args.ual2):
            ap.error("--ual1 and --ual2 are required with --batch-sanctuary")
        rep = retarget_core_noncombat_library(
            Path(args.ual1),
            Path(args.ual2),
            Path(args.batch_sanctuary),
            skeleton_glb=skel_path,
            catalog=SANCTUARY_COMBAT_CATALOG,
            plugin_id="sanctuary",
        )
        print(json.dumps({"ok": True, "count": len(rep), "clips": rep}, indent=2))
        return 0

    if not (args.glb and args.clip and args.clip_name and (args.out_glb or args.out_yaml)):
        ap.error("Provide --glb, --clip, --clip-name, and --out-glb/--out-yaml (or use --batch-core / --list)")

    ret = retarget_ual_clip(
        Path(args.glb),
        args.clip,
        clip_name=args.clip_name,
        category=args.category,
        looping=not args.no_loop,
        speed_scale=args.speed_scale,
        smooth_passes=args.smooth_passes,
        reverse=args.reverse,
        strafe_yaw_deg=args.strafe_yaw,
        ground_mode=args.ground_mode,
        root_motion=args.root_motion,
        skeleton_glb=skel_path,
    )
    if args.out_glb:
        out_p = Path(args.out_glb)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        raw = build_animation_glb_bytes(ret, skeleton_glb=skel_path)
        out_p.write_bytes(raw)
        print(f"WROTE {out_p} ({len(raw)} bytes, min_sole_y={ret['min_sole_y']})")
    if args.out_yaml:
        out_y = Path(args.out_yaml)
        out_y.parent.mkdir(parents=True, exist_ok=True)
        ytxt = retarget_ual_clip_to_yaml(
            Path(args.glb),
            args.clip,
            override_editor_id=args.override or f"core:anim_{args.clip_name}",
            clip_name=args.clip_name,
            category=args.category,
            looping=not args.no_loop,
            speed_scale=args.speed_scale,
            smooth_passes=args.smooth_passes,
            reverse=args.reverse,
            strafe_yaw_deg=args.strafe_yaw,
            ground_mode=args.ground_mode,
            skeleton_glb=skel_path,
        )
        out_y.write_text(ytxt, encoding="utf-8")
        print(f"WROTE {out_y} ({len(ytxt)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
