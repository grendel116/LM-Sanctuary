"""Retarget universal Kevin Iglesias Human Melee / Human Archer FBX clips onto OasisHumanoid.

Exports 11 universal combat .glb clips and matching Animation YAML records into
`packages/oasis/plugins/sanctuary.oesp/`, preserving the 4 existing shield clips
(`idle_shield_loop`, `shield_one_shot`, `shield_dash`, `idle_shield_break`).
"""

from __future__ import annotations

import argparse
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from oasis.retarget_ual import (
    _BONE_AIM_SPEC,
    FINGER_BONE_NAMES,
    _fk_hand_world_positions,
    _fk_sole_min_y,
    _m2q,
    _make_orthonormal_basis,
    _mat_mul,
    _mat_t,
    _mirror_world_mat_x,
    _parse_glb,
    _q2m,
    _qaxis_angle,
    _qconj,
    _qmul,
    _qnorm,
    _qrot,
    _qslerp,
    _q_swing_twist,
    _read_accessor,
    _smooth_quats,
    _smooth_vec3,
    _swap_lr_bone_name,
    _vunit,
    build_animation_glb_bytes,
    format_animation_record_yaml,
    load_oasis_skeleton_rest,
    retarget_ual_clip,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LIB_ROOT = REPO_ROOT / "data/oasis/libraries/Animations"
MELEE_ROOT = LIB_ROOT / "Human Melee Animations FREE/Animations/Male/Combat"
ARCHER_ROOT = LIB_ROOT / "Human Archer Animations FREE/Animations/Male/Combat"
UAL1_GLB = LIB_ROOT / "UAL1_Standard.glb"
TEMP_GLB_DIR = REPO_ROOT / "data/tmp/scratch/human_combat_glb"
SANCTUARY_PLUGIN = REPO_ROOT / "packages/oasis/plugins/sanctuary.oesp"

SPINE_WORLD_DELTA_BONES: frozenset[str] = frozenset({
    "Pelvis",
    "Spine0",
    "Spine1",
    "Chest",
    "Neck",
    "Head",
})

# Kevin Iglesias 56-bone B-* rig -> OasisHumanoid 53-bone deformation hierarchy.
# Note: 2-bone source spine (B-spine, B-chest) splits B-spine 50/50 across Spine0 & Spine1.
HUMAN_TO_OASIS_BONES: list[tuple[str, str | None, str]] = [
    ("Pelvis", None, "B-hips"),
    ("Spine0", "Pelvis", "B-spine"),
    ("Spine1", "Spine0", "B-spine"),
    ("Chest", "Spine1", "B-chest"),
    ("Neck", "Chest", "B-neck"),
    ("Head", "Neck", "B-head"),
    ("Clavicle.L", "Chest", "B-shoulder.L"),
    ("UpperArm.L", "Clavicle.L", "B-upperArm.L"),
    ("Forearm.L", "UpperArm.L", "B-forearm.L"),
    ("Hand.L", "Forearm.L", "B-hand.L"),
    ("Clavicle.R", "Chest", "B-shoulder.R"),
    ("UpperArm.R", "Clavicle.R", "B-upperArm.R"),
    ("Forearm.R", "UpperArm.R", "B-forearm.R"),
    ("Hand.R", "Forearm.R", "B-hand.R"),
    ("Thigh.L", "Pelvis", "B-thigh.L"),
    ("Calf.L", "Thigh.L", "B-shin.L"),
    ("Foot.L", "Calf.L", "B-foot.L"),
    ("Toe.L", "Foot.L", "B-toe.L"),
    ("Thigh.R", "Pelvis", "B-thigh.R"),
    ("Calf.R", "Thigh.R", "B-shin.R"),
    ("Foot.R", "Calf.R", "B-foot.R"),
    ("Toe.R", "Foot.R", "B-toe.R"),
] + [
    (
        f"{fn}{si}.{side}",
        f"Hand.{side}" if si == 1 else f"{fn}{si - 1}.{side}",
        f"B-{'indexFinger' if fn == 'Index' else 'middleFinger' if fn == 'Middle' else 'ringFinger' if fn == 'Ring' else fn.lower()}0{si}.{side}",
    )
    for side in ("L", "R")
    for fn in ("Thumb", "Index", "Middle", "Ring", "Pinky")
    for si in (1, 2, 3)
]

_SRC_AIM_CHILD: dict[str, str | None] = {
    "Pelvis": "B-spine",
    "Spine0": "B-chest",
    "Spine1": "B-chest",
    "Chest": "B-neck",
    "Neck": "B-head",
    "Head": None,
    "Clavicle.L": "B-upperArm.L",
    "UpperArm.L": "B-forearm.L",
    "Forearm.L": "B-hand.L",
    "Hand.L": "B-middleFinger01.L",
    "Clavicle.R": "B-upperArm.R",
    "UpperArm.R": "B-forearm.R",
    "Forearm.R": "B-hand.R",
    "Hand.R": "B-middleFinger01.R",
    "Thigh.L": "B-shin.L",
    "Calf.L": "B-foot.L",
    "Foot.L": "B-toe.L",
    "Toe.L": None,
    "Thigh.R": "B-shin.R",
    "Calf.R": "B-foot.R",
    "Foot.R": "B-toe.R",
    "Toe.R": None,
}
for _side in ("L", "R"):
    for _fn in ("Thumb", "Index", "Middle", "Ring", "Pinky"):
        _pfx = "indexFinger" if _fn == "Index" else "middleFinger" if _fn == "Middle" else "ringFinger" if _fn == "Ring" else _fn.lower()
        _SRC_AIM_CHILD[f"{_fn}1.{_side}"] = f"B-{_pfx}02.{_side}"
        _SRC_AIM_CHILD[f"{_fn}2.{_side}"] = f"B-{_pfx}03.{_side}"
        _SRC_AIM_CHILD[f"{_fn}3.{_side}"] = None

SANCTUARY_SKYRIM_COMBAT_CATALOG: list[dict[str, Any]] = [
    dict(local_id=1900, clip_name="combat_idle_1h", fbx=MELEE_ROOT / "1H/HumanM@CombatIdle1H01.fbx", category="Combat", looping=True),
    dict(local_id=1901, clip_name="attack_1h_r", fbx=MELEE_ROOT / "1H/HumanM@Attack1H01_R.fbx", category="Combat", looping=False),
    dict(local_id=1902, clip_name="attack_1h_l", fbx=MELEE_ROOT / "1H/HumanM@Attack1H01_R.fbx", category="Combat", looping=False, mirror_lr=True),
    dict(local_id=1903, clip_name="combat_idle_2h", fbx=MELEE_ROOT / "2H/HumanM@CombatIdle2H01.fbx", category="Combat", looping=True),
    dict(local_id=1904, clip_name="attack_2h", fbx=MELEE_ROOT / "2H/HumanM@Attack2H01.fbx", category="Combat", looping=False),
    dict(local_id=1905, clip_name="attack_2h_rev", fbx=MELEE_ROOT / "2H/HumanM@Attack2H01.fbx", category="Combat", looping=False, mirror_lr=True),
    dict(local_id=1906, clip_name="bow_idle", fbx=ARCHER_ROOT / "Bow/HumanM@BowIdle01.fbx", category="Combat", looping=True),
    dict(local_id=1907, clip_name="bow_draw", fbx=ARCHER_ROOT / "Bow/HumanM@BowShot01 - Load.fbx", category="Combat", looping=False),
    dict(local_id=1908, clip_name="bow_hold", fbx=ARCHER_ROOT / "Bow/HumanM@BowShot01 - Hold.fbx", category="Combat", looping=True),
    dict(local_id=1909, clip_name="bow_release", fbx=ARCHER_ROOT / "Bow/HumanM@BowShot01 - Release.fbx", category="Combat", looping=False),
    dict(local_id=1910, clip_name="combat_stagger", fbx=MELEE_ROOT / "HumanM@CombatDamage01.fbx", category="Combat", looping=False),
    dict(local_id=1915, clip_name="attack_1h_r_2", ual_glb=UAL1_GLB, ual_clip="Sword_Attack", category="Combat", looping=False),
    dict(local_id=1916, clip_name="attack_1h_l_2", ual_glb=UAL1_GLB, ual_clip="Sword_Attack", category="Combat", looping=False, mirror_lr=True),
]


def export_fbx_sources_to_temp_glb(fbx_paths: list[Path], out_dir: Path = TEMP_GLB_DIR, blender_exe: str = "/snap/bin/blender") -> dict[Path, Path]:
    """Convert unique source FBX animations into clean 30 FPS Y-up glTF 2.0 .glb files via headless Blender."""
    out_dir.mkdir(parents=True, exist_ok=True)
    unique_paths = sorted({Path(p).resolve() for p in fbx_paths})
    missing = [str(p) for p in unique_paths if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing source FBX files: {missing}")

    mapping: dict[Path, Path] = {}
    pairs: list[tuple[str, str]] = []
    for p in unique_paths:
        slug = p.stem.replace("@", "_").replace(" ", "_").replace("-", "_")
        dest = (out_dir / f"{slug}.glb").resolve()
        mapping[p] = dest
        pairs.append((str(p), str(dest)))

    script = f"""
import bpy
pairs = {pairs!r}
for src, dst in pairs:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=src)
    scene = bpy.context.scene
    scene.render.fps = 30
    scene.render.fps_base = 1.0
    arms = [o for o in bpy.data.objects if o.type == 'ARMATURE']
    if not arms:
        raise RuntimeError(f'No armature in {{src}}')
    arm = arms[0]
    if arm.animation_data and arm.animation_data.action:
        f0, f1 = arm.animation_data.action.frame_range
        scene.frame_start = int(round(f0))
        scene.frame_end = max(scene.frame_start + 1, int(round(f1)))
    bpy.ops.object.select_all(action='DESELECT')
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.export_scene.gltf(
        filepath=dst,
        export_format='GLB',
        use_selection=True,
        export_yup=True,
        export_animations=True,
        export_force_sampling=True,
        export_sampling_interpolation_fallback='LINEAR',
        export_optimize_animation_size=False,
    )
"""
    with tempfile.NamedTemporaryFile("w", suffix="_fbx2glb.py", dir=str(out_dir), delete=False, encoding="utf-8") as tf:
        tf.write(script)
        script_path = Path(tf.name)
    try:
        subprocess.run([blender_exe, "--background", "--python", str(script_path)], check=True)
    finally:
        script_path.unlink(missing_ok=True)
    return mapping


def _resolve_human_rest_aim(
    dst: str,
    src_name: str,
    src_rest_pos: dict[str, tuple[float, float, float]],
    skel_rest: dict[str, dict[str, Any]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    oc, _, hint = _BONE_AIM_SPEC[dst]
    sc = _SRC_AIM_CHILD.get(dst)
    if oc is not None and oc in skel_rest and sc is not None and sc in src_rest_pos:
        sp0, sp1 = src_rest_pos[src_name], src_rest_pos[sc]
        op0, op1 = skel_rest[dst]["world_pos"], skel_rest[oc]["world_pos"]
        return (
            (sp1[0] - sp0[0], sp1[1] - sp0[1], sp1[2] - sp0[2]),
            (op1[0] - op0[0], op1[1] - op0[1], op1[2] - op0[2]),
            hint,
        )
    if dst == "Head":
        return (0.0, 1.0, 0.0), (0.0, 1.0, 0.0), hint
    if dst in ("Hand.L", "Hand.R"):
        sx = 1.0 if dst.endswith(".L") else -1.0
        return (sx, 0.0, 0.0), (sx, 0.0, 0.0), hint
    if dst in FINGER_BONE_NAMES:
        sx = 1.0 if dst.endswith(".L") else -1.0
        return (sx, 0.0, 0.0), (sx, 0.0, 0.0), hint
    return (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), hint


def retarget_human_glb_clip(
    glb_path: Path,
    *,
    clip_name: str,
    category: str = "Combat",
    looping: bool = False,
    mirror_lr: bool = False,
    smooth_passes: int = 1,
    skeleton_glb: Path | None = None,
    _skel_rest_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Retarget an exported 30 FPS Kevin Iglesias .glb clip onto OasisHumanoid."""
    gltf, bin_chunk = _parse_glb(Path(glb_path).read_bytes())
    skel_rest = _skel_rest_cache if _skel_rest_cache is not None else load_oasis_skeleton_rest(skeleton_glb)

    nodes = gltf.get("nodes") or []
    name_to_idx = {str(n.get("name")): i for i, n in enumerate(nodes) if n.get("name")}
    parent_of: dict[int, int] = {}
    for pi, n in enumerate(nodes):
        for ci in n.get("children") or []:
            parent_of[int(ci)] = pi

    anims = gltf.get("animations") or []
    if not anims:
        raise ValueError(f"No animation found in {glb_path}")
    anim = anims[0]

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

    if not all_times or len(all_times) < 2:
        raise ValueError(f"Clip '{clip_name}' in {glb_path} has fewer than 2 keyframes")

    t0 = all_times[0]
    scaled_times = [round(t - t0, 4) for t in all_times]
    duration_s = round(max(0.05, scaled_times[-1]), 4)

    def _sample_node_local(ni: int, fi: int | None):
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
            if (ni, "scale") in chan_data and ni != root_idx:
                _, vs = chan_data[(ni, "scale")]
                v = vs[min(fi, len(vs) - 1)]
                s = (float(v[0]), float(v[1]), float(v[2]))
        return t, r, s

    root_idx = name_to_idx.get("B-root")

    def _eval_world(ni: int, fi: int | None, cache: dict[int, Any]):
        if ni in cache:
            return cache[ni]
        t, r, s = _sample_node_local(ni, fi)
        if ni == root_idx and fi is None:
            if ni in parent_of:
                _, _, pps = _eval_world(parent_of[ni], fi, cache)
                ws = (s[0] * pps[0], s[1] * pps[1], s[2] * pps[2])
            else:
                ws = s
            cache[ni] = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), ws)
            return cache[ni]
        if ni in parent_of:
            pt, pr, pps = _eval_world(parent_of[ni], fi, cache)
            st = (t[0] * pps[0], t[1] * pps[1], t[2] * pps[2])
            rt = _qrot(pr, st)
            wt = (pt[0] + rt[0], pt[1] + rt[1], pt[2] + rt[2])
            wr = _qnorm(_qmul(pr, r))
            ws = (s[0] * pps[0], s[1] * pps[1], s[2] * pps[2])
        else:
            wt, wr, ws = t, r, s
        cache[ni] = (wt, wr, ws)
        return cache[ni]

    rest_cache: dict[int, Any] = {}
    src_rest_pos: dict[str, tuple[float, float, float]] = {}
    src_rest_rot: dict[str, tuple[float, float, float, float]] = {}
    active_bones: list[tuple[str, str | None, str]] = []
    for dst, parent_dst, src_name in HUMAN_TO_OASIS_BONES:
        if src_name not in name_to_idx or dst not in skel_rest:
            if dst in FINGER_BONE_NAMES:
                continue
            raise ValueError(f"Expected bone '{src_name}' -> '{dst}' missing in {glb_path}")
        wt, wr, _ = _eval_world(name_to_idx[src_name], None, rest_cache)
        src_rest_pos[src_name] = wt
        src_rest_rot[src_name] = wr
        active_bones.append((dst, parent_dst, src_name))

    # Sanity-check source rest facing (+X = Left, +Z = Forward)
    if src_rest_pos["B-toe.L"][2] <= src_rest_pos["B-foot.L"][2]:
        raise RuntimeError(f"Unexpected rest toe orientation in {glb_path}: toe.z={src_rest_pos['B-toe.L'][2]} <= foot.z={src_rest_pos['B-foot.L'][2]}")
    if src_rest_pos["B-upperArm.L"][0] <= src_rest_pos["B-upperArm.R"][0]:
        raise RuntimeError(f"Unexpected rest arm X orientation in {glb_path}")

    b_src_rest: dict[str, Any] = {}
    b_oas_rest_t: dict[str, Any] = {}
    r_oas_rest_world: dict[str, Any] = {}
    r_src_rest_world_inv: dict[str, Any] = {}
    for dst, _, src_name in active_bones:
        s_aim, o_aim, hint = _resolve_human_rest_aim(dst, src_name, src_rest_pos, skel_rest)
        b_src = _make_orthonormal_basis(s_aim, hint)
        b_oas = _make_orthonormal_basis(o_aim, hint)
        b_src_rest[dst] = b_src
        b_oas_rest_t[dst] = _mat_t(b_oas)
        r_oas_rest_world[dst] = _q2m(skel_rest[dst]["world_rot"])
        r_src_rest_world_inv[dst] = _mat_t(_q2m(src_rest_rot[src_name]))

    src_root_rest = _eval_world(root_idx, None, rest_cache)[0] if root_idx is not None else (0.0, 0.0, 0.0)
    src_hip_h = abs(src_rest_pos["B-hips"][1] - src_root_rest[1])
    oasis_hip_h = abs(skel_rest["Pelvis"]["world_pos"][1])
    hip_ratio = (oasis_hip_h / src_hip_h) if src_hip_h > 1e-4 else 1.0

    raw_quats: dict[str, list[tuple[float, float, float, float]]] = {dst: [] for dst, _, _ in active_bones}
    pelvis_offsets: list[list[float]] = []

    for fi in range(len(all_times)):
        fcache: dict[int, Any] = {}
        r_oasis_world: dict[str, Any] = {}

        # Compute split 50/50 B-spine world delta for Spine0 & Spine1
        _, wr_spine, _ = _eval_world(name_to_idx["B-spine"], fi, fcache)
        r_spine_delta = _mat_mul(_q2m(wr_spine), r_src_rest_world_inv["Spine1"])
        q_spine_delta = _m2q(r_spine_delta)
        q_spine_half = _qslerp((0.0, 0.0, 0.0, 1.0), q_spine_delta, 0.5)
        r_spine_half = _q2m(q_spine_half)

        for dst, _, src_name in active_bones:
            if dst == "Spine0":
                r_oasis_world[dst] = _mat_mul(r_spine_half, r_oas_rest_world[dst])
                continue
            if dst == "Spine1":
                r_oasis_world[dst] = _mat_mul(r_spine_delta, r_oas_rest_world[dst])
                continue
            _, wr, _ = _eval_world(name_to_idx[src_name], fi, fcache)
            r_src_delta = _mat_mul(_q2m(wr), r_src_rest_world_inv[dst])
            if dst in SPINE_WORLD_DELTA_BONES:
                r_oasis_world[dst] = _mat_mul(r_src_delta, r_oas_rest_world[dst])
            else:
                b_src_anim = _mat_mul(r_src_delta, b_src_rest[dst])
                r_oasis_world[dst] = _mat_mul(_mat_mul(b_src_anim, b_oas_rest_t[dst]), r_oas_rest_world[dst])

        if mirror_lr:
            r_oasis_world = {
                dst: _mirror_world_mat_x(r_oasis_world[_swap_lr_bone_name(dst)])
                for dst in r_oasis_world
            }

        frame_local: dict[str, tuple[float, float, float, float]] = {}
        for dst, parent_dst, _ in active_bones:
            r_loc = r_oasis_world[dst] if parent_dst is None else _mat_mul(_mat_t(r_oasis_world[parent_dst]), r_oasis_world[dst])
            frame_local[dst] = _m2q(r_loc)

        for side in ("L", "R"):
            farm, hand = f"Forearm.{side}", f"Hand.{side}"
            if farm in frame_local and hand in frame_local:
                _, _, f_tw = _q_swing_twist(frame_local[farm], (1.0, 0.0, 0.0))
                _, _, h_tw = _q_swing_twist(frame_local[hand], (1.0, 0.0, 0.0))
                if abs(h_tw) > 10.0:
                    xfer = h_tw * 0.90
                    if abs(f_tw + xfer) <= 35.0:
                        qx = _qaxis_angle((1.0, 0.0, 0.0), xfer)
                        frame_local[farm] = _qnorm(_qmul(frame_local[farm], qx))
                        frame_local[hand] = _qnorm(_qmul(_qconj(qx), frame_local[hand]))
            thigh, calf = f"Thigh.{side}", f"Calf.{side}"
            if thigh in frame_local and calf in frame_local:
                _, _, c_tw = _q_swing_twist(frame_local[calf], (0.0, 1.0, 0.0))
                if abs(c_tw) > 2.0:
                    qy = _qaxis_angle((0.0, 1.0, 0.0), c_tw * 0.90)
                    frame_local[thigh] = _qnorm(_qmul(frame_local[thigh], qy))
                    frame_local[calf] = _qnorm(_qmul(_qconj(qy), frame_local[calf]))

        fk_pos = _fk_hand_world_positions(frame_local, skel_rest)
        pelv_x, pelv_y = fk_pos["Pelvis"][0], fk_pos["Pelvis"][1]
        for side, sign in (("L", 1.0), ("R", -1.0)):
            hp = fk_pos[f"Hand.{side}"]
            if hp[1] < pelv_y + 0.15:
                hand_out_x = (hp[0] - pelv_x) * sign
                if hand_out_x < 0.1814:
                    abd = min(4.0, (0.1814 - hand_out_x) * 80.0)
                    frame_local[f"UpperArm.{side}"] = _qnorm(
                        _qmul(_qaxis_angle((0.0, 0.0, 1.0), sign * abd), frame_local[f"UpperArm.{side}"])
                    )

        for dst, _, _ in active_bones:
            raw_quats[dst].append(frame_local[dst])

        p_hips = _eval_world(name_to_idx["B-hips"], fi, fcache)[0]
        p_root = _eval_world(root_idx, fi, fcache)[0] if root_idx is not None else (0.0, 0.0, 0.0)
        # In-place combat: preserve vertical hip bounce, zero horizontal XZ drift
        dy = ((p_hips[1] - (p_root[1] - src_root_rest[1])) - src_rest_pos["B-hips"][1]) * hip_ratio
        pelvis_offsets.append([0.0, dy, 0.0])

    final_quats: dict[str, list[tuple[float, float, float, float]]] = {}
    for dst, _, _ in active_bones:
        qs = _smooth_quats(raw_quats[dst], looping=looping, passes=smooth_passes)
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

    pelvis_offsets = _smooth_vec3(pelvis_offsets, looping=looping, passes=smooth_passes)
    if looping and len(pelvis_offsets) >= 2:
        pelvis_offsets[-1] = list(pelvis_offsets[0])

    # Floor-clamp plantar grounding so stance feet stay on ground (y=0.0) without floating
    max_lift = 0.0
    for i in range(len(scaled_times)):
        sy = _fk_sole_min_y({b: final_quats[b][i] for b in final_quats}, pelvis_offsets[i], skel_rest)
        if sy < 0.0:
            pelvis_offsets[i][1] += -sy
            max_lift = max(max_lift, -sy)
    post_sole_ys = [
        _fk_sole_min_y({b: final_quats[b][i] for b in final_quats}, pelvis_offsets[i], skel_rest)
        for i in range(len(scaled_times))
    ]

    tracks: dict[str, list[dict[str, Any]]] = {}
    for dst, _, _ in active_bones:
        kfs: list[dict[str, Any]] = []
        for idx, (t_s, rq) in enumerate(zip(scaled_times, final_quats[dst])):
            if any(not math.isfinite(c) for c in rq):
                raise RuntimeError(f"Non-finite quat in {clip_name}.{dst}[{idx}]")
            entry: dict[str, Any] = {
                "time_s": t_s,
                "rot_quat": [round(c, 6) for c in rq],
            }
            if dst == "Pelvis":
                entry["pos_offset"] = [round(c, 5) for c in pelvis_offsets[idx]]
            kfs.append(entry)
        tracks[dst] = kfs

    return {
        "clip_name": clip_name,
        "category": category,
        "duration_s": duration_s,
        "looping": bool(looping),
        "full_body": True,
        "ground_shift_y": round(max_lift, 5),
        "min_sole_y": round(min(post_sole_ys), 5),
        "max_sole_y": round(max(post_sole_ys), 5),
        "frame_count": len(scaled_times),
        "tracks": tracks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Retarget Human Melee / Archer + UAL1 clips into sanctuary.oesp.")
    ap.add_argument("--plugin-dir", type=Path, default=SANCTUARY_PLUGIN)
    args = ap.parse_args(argv)

    skel_rest = load_oasis_skeleton_rest()
    fbx_map = export_fbx_sources_to_temp_glb([entry["fbx"] for entry in SANCTUARY_SKYRIM_COMBAT_CATALOG if "fbx" in entry])

    anim_dir = args.plugin_dir / "animations"
    rec_dir = args.plugin_dir / "records/animations"
    anim_dir.mkdir(parents=True, exist_ok=True)
    rec_dir.mkdir(parents=True, exist_ok=True)

    for entry in SANCTUARY_SKYRIM_COMBAT_CATALOG:
        mirror = bool(entry.get("mirror_lr", False))
        if "ual_glb" in entry:
            res = retarget_ual_clip(
                entry["ual_glb"],
                entry["ual_clip"],
                clip_name=entry["clip_name"],
                category=entry["category"],
                looping=entry["looping"],
                mirror_lr=mirror,
                _skel_rest_cache=skel_rest,
            )
        else:
            src_glb = fbx_map[Path(entry["fbx"]).resolve()]
            res = retarget_human_glb_clip(
                src_glb,
                clip_name=entry["clip_name"],
                category=entry["category"],
                looping=entry["looping"],
                mirror_lr=mirror,
                _skel_rest_cache=skel_rest,
            )
        glb_bytes = build_animation_glb_bytes(res, _skel_rest_cache=skel_rest)
        (anim_dir / f"{entry['clip_name']}.glb").write_bytes(glb_bytes)
        yaml_text = format_animation_record_yaml(
            local_id=entry["local_id"],
            clip_name=entry["clip_name"],
            category=entry["category"],
            duration_s=res["duration_s"],
            looping=res["looping"],
            full_body=True,
            plugin_id="sanctuary",
        )
        (rec_dir / f"sanctuary_anim_{entry['clip_name']}.yaml").write_text(yaml_text, encoding="utf-8")
        print(
            f"[SANCTUARY_COMBAT] {entry['clip_name']:18s} lid={entry['local_id']} "
            f"frames={res['frame_count']:2d} dur={res['duration_s']:.3f}s loop={res['looping']} "
            f"sole_y=[{res['min_sole_y']:.3f}, {res['max_sole_y']:.3f}] glb={len(glb_bytes)}B"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
