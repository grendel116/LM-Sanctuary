"""Animation Tab: Canonical 53-Bone Clip Loader, Interactive Auto Reverse IK, All-Frame Pose Offset Baker & GLB Export."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import bpy
import numpy as np
from mathutils import Euler, Quaternion, Vector

from . import glb_io, rig_ops, vfs_io

FPS = 30.0
# In-memory raw baseline tracks per armature name for non-destructive Additive Posture tuning
_BASE_TRACK_CACHE: dict[str, dict[str, Any]] = {}
_POSE_BONE_FC_RE = re.compile(r'^pose\.bones\["(.+?)"\]\.(rotation_quaternion|rotation_euler|location)$')


def _iter_action_fcurves(action: Any) -> list[Any]:
    """Return fcurves list across both Blender 5.x Slotted Actions and Blender 4.x legacy Actions."""
    if action is None:
        return []
    if hasattr(action, "layers") and len(action.layers) > 0:
        out = []
        for layer in action.layers:
            for strip in getattr(layer, "strips", []):
                for cb in getattr(strip, "channelbags", []):
                    out.extend(list(cb.fcurves))
        return out
    if hasattr(action, "fcurves"):
        return list(action.fcurves)
    return []


def _parse_clip_glb(clip_glb_path: Path) -> dict[str, Any]:
    """Read glTF animation channels (rotations in XYZW + translation offsets) and duration."""
    gltf, bb = glb_io.parse_glb(Path(clip_glb_path).read_bytes())
    anims = gltf.get("animations") or []
    if not anims:
        raise ValueError(f"Animation GLB has no animations[]: {clip_glb_path}")
    anim = anims[0]
    nodes = gltf.get("nodes") or []
    samplers = anim.get("samplers") or []

    rot_tracks: dict[str, list[tuple[float, tuple[float, float, float, float]]]] = {}
    pos_tracks: dict[str, list[tuple[float, tuple[float, float, float]]]] = {}
    max_t = 0.0

    for ch in anim.get("channels") or []:
        tgt = ch.get("target") or {}
        ni = tgt.get("node")
        path = tgt.get("path")
        if ni is None or int(ni) >= len(nodes):
            continue
        nd = nodes[int(ni)]
        bn = str(nd.get("name") or "")
        if not bn:
            continue
        samp = samplers[int(ch["sampler"])]
        times = glb_io.read_accessor(gltf, bb, int(samp["input"])).astype(np.float64).ravel()
        if len(times) > 0:
            max_t = max(max_t, float(times[-1]))
        if path == "rotation":
            vals = glb_io.read_accessor(gltf, bb, int(samp["output"])).astype(np.float64)
            rot_tracks[bn] = [
                (float(times[i]), (float(vals[i, 0]), float(vals[i, 1]), float(vals[i, 2]), float(vals[i, 3])))
                for i in range(min(len(times), len(vals)))
            ]
        elif path == "translation":
            vals = glb_io.read_accessor(gltf, bb, int(samp["output"])).astype(np.float64)
            rest = nd.get("translation") or [0.0, 0.0, 0.0]
            pos_tracks[bn] = [
                (
                    float(times[i]),
                    (
                        float(vals[i, 0]) - float(rest[0]),
                        float(vals[i, 1]) - float(rest[1]),
                        float(vals[i, 2]) - float(rest[2]),
                    ),
                )
                for i in range(min(len(times), len(vals)))
            ]

    looping = bool((anim.get("extras") or {}).get("looping", True))
    return {
        "name": str(anim.get("name") or clip_glb_path.stem),
        "duration_s": max(0.05, round(max_t, 4)),
        "looping": looping,
        "rot_tracks": rot_tracks,
        "pos_tracks": pos_tracks,
    }


def _apply_tracks_to_action(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
    clip_name: str,
    rot_tracks: dict[str, list[tuple[float, tuple[float, float, float, float]]]],
    pos_tracks: dict[str, list[tuple[float, tuple[float, float, float]]]],
    duration_s: float,
    *,
    basis_maps: dict[str, dict[str, Any]] | None = None,
) -> bpy.types.Action:
    if basis_maps is None:
        skel_str = str(arm_obj.get("oasis_skeleton_path") or "").strip()
        if skel_str and Path(skel_str).is_file():
            import json
            try:
                mw = json.loads(str(arm_obj.get("oasis_rig_morph_weights_json") or "{}"))
            except Exception:
                mw = {}
            basis_maps = rig_ops.compute_bone_basis_maps(arm_obj, Path(skel_str), mw)
        else:
            basis_maps = {}

    if arm_obj.animation_data is None:
        arm_obj.animation_data_create()
    old_act = arm_obj.animation_data.action
    act = bpy.data.actions.new(name=f"Oasis_{clip_name}")
    arm_obj.animation_data.action = act
    if old_act is not None and old_act.users == 0:
        bpy.data.actions.remove(old_act)

    # Clear current pose
    for pb in arm_obj.pose.bones:
        pb.rotation_mode = "QUATERNION"
        pb.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
        pb.location = Vector((0.0, 0.0, 0.0))

    for bn, kfs in rot_tracks.items():
        pb = arm_obj.pose.bones.get(bn)
        if pb is None:
            continue
        pb.rotation_mode = "QUATERNION"
        bmap = basis_maps.get(bn)
        for t_s, q_xyzw in kfs:
            frame = round(t_s * FPS)
            q_bl, _ = rig_ops.oasis_local_to_pose_basis(arm_obj, bn, q_xyzw, basis_map=bmap)
            pb.rotation_quaternion = q_bl
            pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)

    for bn, kfs in pos_tracks.items():
        pb = arm_obj.pose.bones.get(bn)
        if pb is None:
            continue
        bmap = basis_maps.get(bn)
        id_q = tuple(bmap["rel_rest"].to_quaternion()) if bmap else (1.0, 0.0, 0.0, 0.0)
        q_rest_xyzw = (id_q[1], id_q[2], id_q[3], id_q[0])
        for t_s, off_xyz in kfs:
            frame = round(t_s * FPS)
            _, loc_bl = rig_ops.oasis_local_to_pose_basis(arm_obj, bn, q_rest_xyzw, off_xyz, basis_map=bmap)
            pb.location = loc_bl
            pb.keyframe_insert(data_path="location", frame=frame)

    for fc in _iter_action_fcurves(act):
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"

    context.scene.render.fps = int(FPS)
    context.scene.frame_start = 0
    context.scene.frame_end = max(1, int(round(duration_s * FPS)))
    context.scene.frame_set(0)
    context.view_layer.update()
    return act


def load_animation_into_scene(
    context: bpy.types.Context,
    *,
    editor_id: str = "",
    anim_data: dict[str, Any] | None = None,
    clip_glb_path: Path | None = None,
) -> dict[str, Any]:
    import json
    from . import bodyslide_ops

    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    data = dict(anim_data or {})

    saved: dict[str, Any] = {}
    raw_saved = getattr(st, "saved_actor_state_json", "") or ""
    if raw_saved.strip():
        try:
            saved = json.loads(raw_saved)
        except Exception:
            saved = {}

    skel_vp = str(saved.get("skeleton_path") or "meshes/actors/humanoid/skeleton.glb")
    skel_p = vfs_io.resolve_vfs(ctx, skel_vp) or vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    if skel_p is None:
        raise FileNotFoundError("skeleton.glb not found in VFS")

    existing_arm = bpy.data.objects.get("OasisHumanoid")
    has_live_actor = (
        existing_arm is not None
        and existing_arm.type == "ARMATURE"
        and any(
            o.type == "MESH" and o.get("oasis_slot") and not o.get("oasis_reference_body")
            for o in bpy.data.objects
        )
    )

    if has_live_actor:
        # Unified single rig & stage: reuse active Actor OasisHumanoid & its bound meshes directly (ZERO Preview_* clones)
        rig_ops.ensure_object_mode(context, existing_arm)
        arm = existing_arm
        rig_ops.organize_rig_bone_collections(arm, context_mode="animation")
        for obj in list(bpy.data.objects):
            if obj.type != "MESH" or obj.get("oasis_reference_body"):
                continue
            if obj.get("oasis_attach_socket"):
                continue
            if obj.get("oasis_slot") or obj.get("oasis_equipped_outfit") or obj.get("oasis_outfit_target"):
                rig_ops.ensure_armature_binding(obj, arm, set_parent=True)
    else:
        rig_ops.ensure_object_mode(context)
        for o in list(bpy.data.objects):
            bpy.data.objects.remove(o, do_unlink=True)
        rig_ops.purge_orphan_datablocks()
        arm = rig_ops.build_armature_from_skeleton_glb(context, skel_p, context_mode="animation")
        init_wf = float((saved.get("body_morphs") or {}).get("female", 0.0))

        # Display actor's saved meshes or core base meshes without Preview_* clones
        preview_meshes = dict(saved.get("body_meshes") or {})
        if not preview_meshes:
            preview_meshes = {
                "body": "meshes/actors/humanoid/body_base.glb",
                "head": "meshes/actors/humanoid/heads/head_default.glb",
                "eyes": "meshes/actors/humanoid/eyes/eyes_default.glb",
            }
        for slot, vp in preview_meshes.items():
            if not vp:
                continue
            disk = vfs_io.resolve_vfs(ctx, str(vp))
            if disk is not None and disk.is_file():
                att_meta = rig_ops.read_glb_attachment_meta(disk)
                if att_meta:
                    imp = rig_ops.import_socket_attachment_to_rig(
                        context,
                        disk,
                        arm,
                        skel_p,
                        female_weight=init_wf,
                        name_prefix=f"{slot}_",
                    )
                    primary = imp.get("mesh")
                else:
                    meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix=f"{slot}_")
                    primary = meshes[0] if meshes else None
                if primary is not None:
                    primary["oasis_slot"] = slot
                    primary["oasis_vpath"] = str(vp)
        for entry in saved.get("starting_outfit_meshes") or []:
            vp = str(entry.get("vpath") or "").strip()
            slot = str(entry.get("slot") or "outfit").strip() or "outfit"
            if vp:
                disk = vfs_io.resolve_vfs(ctx, vp)
                if disk is not None and disk.is_file():
                    meshes = rig_ops.import_skinned_glb_to_rig(context, disk, arm, name_prefix=f"outfit_{slot}_")
                    if meshes:
                        meshes[0]["oasis_equipped_outfit"] = slot
                        meshes[0]["oasis_vpath"] = vp
        if saved:
            bodyslide_ops.apply_core_runtime_sliders(context)

    arm.data.pose_position = "POSE"
    rig_ops.sync_armature_rest_for_morphs(context, arm, skel_p, {"female": float(st.female)})
    rig_ops.update_socket_attachment_mounts(context, arm, skel_p, float(st.female))
    arm.data.pose_position = "POSE"
    context.view_layer.update()
    basis_maps = rig_ops.compute_bone_basis_maps(arm, skel_p, {"female": float(st.female)})

    clip_name = str(data.get("clip_name") or (editor_id.split(":", 1)[-1].removeprefix("anim_") if editor_id else "idle_breathe"))
    clip_vp = str(data.get("clip_path") or f"animations/{clip_name}.glb").replace("\\", "/").lstrip("/")
    disk_clip = clip_glb_path or vfs_io.resolve_vfs(ctx, clip_vp)
    if disk_clip is None or not disk_clip.is_file():
        raise FileNotFoundError(f"Animation clip '{clip_vp}' not found in VFS")

    parsed = _parse_clip_glb(disk_clip)
    looping = bool(data["looping"]) if "looping" in data else parsed["looping"]

    matched_anim = vfs_io.find_animation_record_for_clip(ctx, clip_vp, clip_name)
    resolved_anim_id = (
        str(matched_anim["editor_id"])
        if matched_anim is not None
        else (editor_id if (editor_id and st.record_type == "Animation") else "")
    )

    _BASE_TRACK_CACHE[arm.name] = {
        "clip_name": clip_name,
        "duration_s": parsed["duration_s"],
        "looping": looping,
        "rot_tracks": parsed["rot_tracks"],
        "pos_tracks": parsed["pos_tracks"],
    }
    _apply_tracks_to_action(
        context,
        arm,
        clip_name,
        parsed["rot_tracks"],
        parsed["pos_tracks"],
        parsed["duration_s"],
        basis_maps=basis_maps,
    )

    from . import suppress_updates

    with suppress_updates():
        if not saved:
            st.editor_id = resolved_anim_id or editor_id or st.editor_id
            st.record_type = "Animation"
        st.anim_editor_id = resolved_anim_id
        st.anim_clip_vpath = clip_vp
        st.anim_clip_name = clip_name
        st.anim_looping = looping
        st.anim_auto_ik = True
        st.tune_pelvis_height_cm = 0.0
        st.tune_pelvis_pitch_deg = 0.0
        st.tune_spine_chest_pitch_deg = 0.0
        st.tune_neck_head_pitch_deg = 0.0
        st.tune_arm_abduction_deg = 0.0

    rig_ops.deselect_all_objects(context)
    arm.select_set(True)
    rig_ops.safe_mode_set(context, "POSE", arm)
    rig_ops.set_armature_auto_ik(arm, True)

    return {
        "armature": arm.name,
        "clip_name": clip_name,
        "duration_s": parsed["duration_s"],
        "bone_tracks": len(parsed["rot_tracks"]),
        "auto_ik": True,
    }


def set_auto_ik_enabled(context: bpy.types.Context, enabled: bool) -> bool:
    arm = bpy.data.objects.get("OasisHumanoid")
    return rig_ops.set_armature_auto_ik(arm, enabled)


def _index_action_fcurves(action: Any) -> dict[tuple[str, str], dict[int, Any]]:
    indexed: dict[tuple[str, str], dict[int, Any]] = {}
    for fc in _iter_action_fcurves(action):
        dp = str(getattr(fc, "data_path", "") or "")
        m = _POSE_BONE_FC_RE.match(dp)
        if not m:
            continue
        bn, prop = m.group(1), m.group(2)
        indexed.setdefault((bn, prop), {})[int(fc.array_index)] = fc
    return indexed


def _eval_bone_fcurves_at_frame(
    indexed: dict[tuple[str, str], dict[int, Any]],
    bone_name: str,
    frame: float,
    euler_mode: str = "XYZ",
) -> tuple[Quaternion, Vector]:
    qfcs = indexed.get((bone_name, "rotation_quaternion"))
    if qfcs:
        vals = [
            float(qfcs[idx].evaluate(frame)) if idx in qfcs else (1.0 if idx == 0 else 0.0)
            for idx in range(4)
        ]
        q_eval = Quaternion((vals[0], vals[1], vals[2], vals[3]))
        if q_eval.magnitude > 1e-8:
            q_eval.normalize()
        else:
            q_eval = Quaternion((1.0, 0.0, 0.0, 0.0))
    else:
        efcs = indexed.get((bone_name, "rotation_euler"))
        if efcs:
            evals = [float(efcs[idx].evaluate(frame)) if idx in efcs else 0.0 for idx in range(3)]
            mode = euler_mode if euler_mode in ("XYZ", "XZY", "YXZ", "YZX", "ZXY", "ZYX") else "XYZ"
            q_eval = Euler((evals[0], evals[1], evals[2]), mode).to_quaternion().normalized()
        else:
            q_eval = Quaternion((1.0, 0.0, 0.0, 0.0))

    lfcs = indexed.get((bone_name, "location"))
    if lfcs:
        lvals = [float(lfcs[idx].evaluate(frame)) if idx in lfcs else 0.0 for idx in range(3)]
        loc_eval = Vector((lvals[0], lvals[1], lvals[2]))
    else:
        loc_eval = Vector((0.0, 0.0, 0.0))
    return q_eval, loc_eval


def bake_pose_offset_all_frames(
    context: bpy.types.Context,
    *,
    scope: str | None = None,
) -> dict[str, Any]:
    """Bake un-keyed live PoseBone/Auto-IK adjustments at current frame cleanly across all keyframes."""
    st = context.scene.oasis_studio
    arm = bpy.data.objects.get("OasisHumanoid")
    if arm is None or arm.type != "ARMATURE":
        raise RuntimeError("OasisHumanoid armature not found in scene")
    act = arm.animation_data.action if arm.animation_data else None
    if act is None:
        raise RuntimeError("No active Oasis animation Action to adjust")

    context.view_layer.update()
    cur_frame = float(context.scene.frame_current)
    f_start = int(context.scene.frame_start)
    f_end = max(f_start + 1, int(context.scene.frame_end))
    looping = bool(st.anim_looping)
    eff_scope = str(scope or getattr(st, "anim_apply_scope", "ALL_MODIFIED") or "ALL_MODIFIED").upper()

    indexed = _index_action_fcurves(act)

    # Compare live PoseBone transforms (which include interactive Auto-IK rotations on parent limbs)
    # against the stored Action F-Curve evaluation at cur_frame.
    deltas: dict[str, dict[str, Any]] = {}
    for pb in arm.pose.bones:
        q_eval, loc_eval = _eval_bone_fcurves_at_frame(indexed, pb.name, cur_frame, pb.rotation_mode)
        q_curr = (
            pb.rotation_quaternion.normalized()
            if pb.rotation_mode == "QUATERNION"
            else pb.rotation_euler.to_quaternion().normalized()
        )
        if q_curr.dot(q_eval) < 0.0:
            q_curr = -q_curr
        q_delta = (q_curr @ q_eval.inverted()).normalized()
        if q_delta.w < 0.0:
            q_delta = -q_delta
        rot_changed = float(q_delta.angle) > 1e-5 or float((q_curr - q_eval).magnitude) > 1e-5

        loc_curr = pb.location.copy()
        loc_delta = loc_curr - loc_eval
        loc_changed = (not bool(pb.bone.use_connect)) and float(loc_delta.length) > 1e-5

        if rot_changed or loc_changed:
            deltas[pb.name] = {
                "rot_changed": rot_changed,
                "q_delta": q_delta,
                "loc_changed": loc_changed,
                "loc_delta": loc_delta,
            }

    if not deltas:
        return {
            "ok": True,
            "modified_bones": [],
            "bone_count": 0,
            "frame_count": f_end - f_start + 1,
            "scope": eff_scope,
        }

    target_bones = set(deltas.keys())
    if eff_scope == "SELECTED_IK_CHAIN":
        selected_pbs = [
            pb
            for pb in arm.pose.bones
            if getattr(pb, "select", False) or getattr(pb.bone, "select", False)
        ]
        if not selected_pbs:
            selected_pbs = list(getattr(context, "selected_pose_bones", None) or ())
        if selected_pbs:
            chain_bones: set[str] = set()
            for spb in selected_pbs:
                cur = spb
                while cur is not None:
                    chain_bones.add(cur.name)
                    if not cur.bone.use_connect:
                        break
                    cur = cur.parent
            filtered = target_bones & chain_bones
            if filtered:
                target_bones = filtered

    # Evaluate and cache new keyframe values BEFORE writing into the Action
    baked_rot_keys: dict[str, list[tuple[int, Quaternion]]] = {}
    baked_loc_keys: dict[str, list[tuple[int, Vector]]] = {}

    for bn in sorted(target_bones):
        pb = arm.pose.bones[bn]
        d = deltas[bn]
        if d["rot_changed"]:
            qfcs = indexed.get((bn, "rotation_quaternion")) or indexed.get((bn, "rotation_euler")) or {}
            frames = sorted({int(round(kp.co[0])) for fc in qfcs.values() for kp in fc.keyframe_points})
            if not frames:
                frames = list(range(f_start, f_end + 1)) if len(indexed) > 0 else [f_start, f_end]
            elif len(frames) == 1:
                frames = sorted({frames[0], f_end if frames[0] != f_end else f_start})

            samples: list[tuple[int, Quaternion]] = []
            prev_q: Quaternion | None = None
            q_delta = d["q_delta"]
            for fr in frames:
                q_f, _ = _eval_bone_fcurves_at_frame(indexed, bn, float(fr), pb.rotation_mode)
                q_new = (q_delta @ q_f).normalized()
                if prev_q is not None and q_new.dot(prev_q) < 0.0:
                    q_new = -q_new
                prev_q = q_new
                samples.append((fr, q_new))

            if looping and len(samples) >= 2:
                q_last = samples[0][1].copy()
                if q_last.dot(samples[-2][1]) < 0.0:
                    q_last = -q_last
                samples[-1] = (samples[-1][0], q_last)
            baked_rot_keys[bn] = samples

        if d["loc_changed"]:
            lfcs = indexed.get((bn, "location")) or {}
            frames = sorted({int(round(kp.co[0])) for fc in lfcs.values() for kp in fc.keyframe_points})
            if not frames:
                frames = list(range(f_start, f_end + 1)) if len(indexed) > 0 else [f_start, f_end]
            elif len(frames) == 1:
                frames = sorted({frames[0], f_end if frames[0] != f_end else f_start})

            loc_samples: list[tuple[int, Vector]] = []
            loc_delta = d["loc_delta"]
            for fr in frames:
                _, loc_f = _eval_bone_fcurves_at_frame(indexed, bn, float(fr), pb.rotation_mode)
                loc_samples.append((fr, loc_f + loc_delta))
            if looping and len(loc_samples) >= 2:
                loc_samples[-1] = (loc_samples[-1][0], loc_samples[0][1].copy())
            baked_loc_keys[bn] = loc_samples

    # Write updated keyframes cleanly in QUATERNION mode
    for bn, samples in baked_rot_keys.items():
        pb = arm.pose.bones[bn]
        pb.rotation_mode = "QUATERNION"
        for fr, q_new in samples:
            pb.rotation_quaternion = q_new
            pb.keyframe_insert(data_path="rotation_quaternion", frame=fr)

    for bn, loc_samples in baked_loc_keys.items():
        pb = arm.pose.bones[bn]
        for fr, loc_new in loc_samples:
            pb.location = loc_new
            pb.keyframe_insert(data_path="location", frame=fr)

    for fc in _iter_action_fcurves(act):
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"
        try:
            fc.update()
        except Exception:
            pass

    context.scene.frame_set(int(round(cur_frame)))
    context.view_layer.update()

    return {
        "ok": True,
        "modified_bones": sorted(target_bones),
        "bone_count": len(target_bones),
        "frame_count": f_end - f_start + 1,
        "scope": eff_scope,
    }


def _compute_tuned_tracks(
    base: dict[str, Any],
    *,
    pelvis_height_cm: float,
    pelvis_pitch_deg: float,
    spine_chest_pitch_deg: float,
    neck_head_pitch_deg: float,
    arm_abduction_deg: float,
    looping: bool,
) -> tuple[
    dict[str, list[tuple[float, tuple[float, float, float, float]]]],
    dict[str, list[tuple[float, tuple[float, float, float]]]],
]:
    # Additive bone local rotation offsets (Euler XYZ in radians -> Quaternion)
    rot_offsets: dict[str, Quaternion] = {}
    if abs(pelvis_pitch_deg) > 1e-4:
        rot_offsets["Pelvis"] = Euler((math.radians(pelvis_pitch_deg), 0.0, 0.0), "XYZ").to_quaternion()
    if abs(spine_chest_pitch_deg) > 1e-4:
        for bn, frac in (("Spine0", 0.30), ("Spine1", 0.35), ("Chest", 0.35)):
            rot_offsets[bn] = Euler((math.radians(spine_chest_pitch_deg * frac), 0.0, 0.0), "XYZ").to_quaternion()
    if abs(neck_head_pitch_deg) > 1e-4:
        for bn, frac in (("Neck", 0.45), ("Head", 0.55)):
            rot_offsets[bn] = Euler((math.radians(neck_head_pitch_deg * frac), 0.0, 0.0), "XYZ").to_quaternion()
    if abs(arm_abduction_deg) > 1e-4:
        rot_offsets["UpperArm.L"] = Euler((0.0, 0.0, math.radians(-arm_abduction_deg)), "XYZ").to_quaternion()
        rot_offsets["UpperArm.R"] = Euler((0.0, 0.0, math.radians(arm_abduction_deg)), "XYZ").to_quaternion()

    out_rot: dict[str, list[tuple[float, tuple[float, float, float, float]]]] = {}
    dur = float(base["duration_s"])

    all_rot_bones = set(base["rot_tracks"].keys()) | set(rot_offsets.keys())
    for bn in sorted(all_rot_bones):
        kfs = base["rot_tracks"].get(bn)
        if not kfs:
            kfs = [(0.0, (0.0, 0.0, 0.0, 1.0)), (dur, (0.0, 0.0, 0.0, 1.0))]
        dq = rot_offsets.get(bn)
        new_kfs: list[tuple[float, tuple[float, float, float, float]]] = []
        for t_s, q_xyzw in kfs:
            q = Quaternion((q_xyzw[3], q_xyzw[0], q_xyzw[1], q_xyzw[2])).normalized()
            if dq is not None:
                q = (dq @ q).normalized()
            new_kfs.append((t_s, (float(q.x), float(q.y), float(q.z), float(q.w))))
        if looping and len(new_kfs) >= 2:
            q0 = new_kfs[0][1]
            new_kfs[-1] = (new_kfs[-1][0], q0)
        out_rot[bn] = new_kfs

    out_pos: dict[str, list[tuple[float, tuple[float, float, float]]]] = {}
    dy_m = float(pelvis_height_cm) * 0.01
    all_pos_bones = set(base["pos_tracks"].keys()) | ({"Pelvis"} if abs(dy_m) > 1e-5 else set())
    for bn in sorted(all_pos_bones):
        kfs = base["pos_tracks"].get(bn)
        if not kfs:
            kfs = [(0.0, (0.0, 0.0, 0.0)), (dur, (0.0, 0.0, 0.0))]
        new_pkfs = [
            (t_s, (p[0], p[1] + (dy_m if bn == "Pelvis" else 0.0), p[2]))
            for t_s, p in kfs
        ]
        if looping and len(new_pkfs) >= 2:
            new_pkfs[-1] = (new_pkfs[-1][0], new_pkfs[0][1])
        out_pos[bn] = new_pkfs

    return out_rot, out_pos


def apply_additive_posture_preview(context: bpy.types.Context) -> None:
    st = context.scene.oasis_studio
    arm = bpy.data.objects.get("OasisHumanoid")
    if arm is None or arm.name not in _BASE_TRACK_CACHE:
        return
    base = _BASE_TRACK_CACHE[arm.name]
    out_rot, out_pos = _compute_tuned_tracks(
        base,
        pelvis_height_cm=float(st.tune_pelvis_height_cm),
        pelvis_pitch_deg=float(st.tune_pelvis_pitch_deg),
        spine_chest_pitch_deg=float(st.tune_spine_chest_pitch_deg),
        neck_head_pitch_deg=float(st.tune_neck_head_pitch_deg),
        arm_abduction_deg=float(st.tune_arm_abduction_deg),
        looping=bool(st.anim_looping),
    )
    _apply_tracks_to_action(context, arm, base["clip_name"], out_rot, out_pos, base["duration_s"])


def bake_additive_posture(context: bpy.types.Context) -> dict[str, Any]:
    """Commit active Additive Posture offsets into the baseline Action and reset tuner sliders to 0."""
    st = context.scene.oasis_studio
    arm = bpy.data.objects.get("OasisHumanoid")
    if arm is None or arm.name not in _BASE_TRACK_CACHE:
        raise RuntimeError("No loaded Oasis animation clip to bake")
    base = _BASE_TRACK_CACHE[arm.name]
    out_rot, out_pos = _compute_tuned_tracks(
        base,
        pelvis_height_cm=float(st.tune_pelvis_height_cm),
        pelvis_pitch_deg=float(st.tune_pelvis_pitch_deg),
        spine_chest_pitch_deg=float(st.tune_spine_chest_pitch_deg),
        neck_head_pitch_deg=float(st.tune_neck_head_pitch_deg),
        arm_abduction_deg=float(st.tune_arm_abduction_deg),
        looping=bool(st.anim_looping),
    )
    base["rot_tracks"] = out_rot
    base["pos_tracks"] = out_pos
    base["looping"] = bool(st.anim_looping)
    _apply_tracks_to_action(context, arm, base["clip_name"], out_rot, out_pos, base["duration_s"])

    # Reset tuner sliders without re-triggering preview drift
    from . import suppress_updates

    with suppress_updates():
        st.tune_pelvis_height_cm = 0.0
        st.tune_pelvis_pitch_deg = 0.0
        st.tune_spine_chest_pitch_deg = 0.0
        st.tune_neck_head_pitch_deg = 0.0
        st.tune_arm_abduction_deg = 0.0
    return {"clip_name": base["clip_name"], "duration_s": base["duration_s"], "baked": True}


def export_action_to_oasis_glb(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
    out_glb_path: Path,
    skeleton_glb_path: Path,
    clip_name: str,
    *,
    looping: bool = True,
) -> dict[str, Any]:
    """Sample active Blender Action at 30 FPS and write a canonical 91-node Oasis animation .glb."""
    import json
    skel = glb_io.load_skeleton_info(skeleton_glb_path)
    bones = skel["bones"]
    name_to_idx = {b["name"]: i for i, b in enumerate(bones)}
    try:
        active_morphs = json.loads(str(arm_obj.get("oasis_rig_morph_weights_json") or "{}"))
    except Exception:
        active_morphs = {}
    basis_maps = rig_ops.compute_bone_basis_maps(arm_obj, skeleton_glb_path, active_morphs)

    f_start = int(context.scene.frame_start)
    f_end = max(f_start + 1, int(context.scene.frame_end))
    frames = list(range(f_start, f_end + 1))
    times = np.array([(f - f_start) / FPS for f in frames], dtype=np.float32)
    duration_s = float(times[-1])

    rot_samples: dict[str, list[tuple[float, float, float, float]]] = {b["name"]: [] for b in bones}
    pos_samples: dict[str, list[tuple[float, float, float]]] = {b["name"]: [] for b in bones}

    cur_frame = context.scene.frame_current
    try:
        for f in frames:
            context.scene.frame_set(f)
            context.view_layer.update()
            for b in bones:
                bn = b["name"]
                pb = arm_obj.pose.bones.get(bn)
                bmap = basis_maps.get(bn)
                if pb is None:
                    rr = b.get("rest_rot") or [0.0, 0.0, 0.0, 1.0]
                    rot_samples[bn].append((float(rr[0]), float(rr[1]), float(rr[2]), float(rr[3])))
                    pos_samples[bn].append(tuple(b["rest_pos"]))
                    continue
                if bmap is not None:
                    q_gltf, pos_gltf = rig_ops.pose_basis_to_oasis_local(pb, bmap)
                    rot_samples[bn].append(q_gltf)
                    pos_samples[bn].append(pos_gltf)
                else:
                    q = pb.rotation_quaternion.normalized() if pb.rotation_mode == "QUATERNION" else pb.rotation_euler.to_quaternion().normalized()
                    rot_samples[bn].append((float(q.x), float(q.y), float(q.z), float(q.w)))
                    rp = b["rest_pos"]
                    loc = pb.location
                    pos_samples[bn].append((float(rp[0] + loc.x), float(rp[1] + loc.y), float(rp[2] + loc.z)))
    finally:
        context.scene.frame_set(cur_frame)
        context.view_layer.update()

    # Enforce seamless loop closure when looping=True
    max_loop_err = 0.0
    if looping and len(frames) >= 2:
        for bn in rot_samples:
            rot_samples[bn][-1] = rot_samples[bn][0]
            pos_samples[bn][-1] = pos_samples[bn][0]
            q0 = np.array(rot_samples[bn][0], dtype=np.float64)
            q1 = np.array(rot_samples[bn][-1], dtype=np.float64)
            max_loop_err = max(max_loop_err, float(np.linalg.norm(q1 - q0)))

    # Build canonical glTF 2.0 node hierarchy + animation samplers/channels
    children_of: dict[str, list[int]] = {b["name"]: [] for b in bones}
    for b in bones:
        if b["parent"] in children_of:
            children_of[b["parent"]].append(name_to_idx[b["name"]])

    nodes: list[dict[str, Any]] = []
    for b in bones:
        rr = b.get("rest_rot") or [0.0, 0.0, 0.0, 1.0]
        nd: dict[str, Any] = {
            "name": b["name"],
            "translation": [round(float(x), 6) for x in b["rest_pos"]],
            "rotation": [round(float(x), 6) for x in rr],
        }
        if children_of[b["name"]]:
            nd["children"] = children_of[b["name"]]
        nodes.append(nd)

    bin_buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []

    def _push_acc(arr: np.ndarray, acc_type: str, include_minmax: bool = False) -> int:
        while len(bin_buf) % 4 != 0:
            bin_buf.append(0)
        off = len(bin_buf)
        raw = arr.astype("<f4").tobytes()
        bin_buf.extend(raw)
        bv_i = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(raw)})
        acc: dict[str, Any] = {
            "bufferView": bv_i,
            "byteOffset": 0,
            "componentType": 5126,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if include_minmax and arr.size > 0:
            if acc_type == "SCALAR":
                acc["min"] = [float(arr.min())]
                acc["max"] = [float(arr.max())]
            else:
                acc["min"] = [float(x) for x in arr.min(axis=0)]
                acc["max"] = [float(x) for x in arr.max(axis=0)]
        acc_i = len(accessors)
        accessors.append(acc)
        return acc_i

    time_acc = _push_acc(times, "SCALAR", include_minmax=True)
    samplers: list[dict[str, Any]] = []
    channels: list[dict[str, Any]] = []

    for b in bones:
        bn = b["name"]
        ni = name_to_idx[bn]
        r_arr = np.array(rot_samples[bn], dtype=np.float32)
        # Only emit channels that actually animate (or always emit Pelvis)
        rr = b.get("rest_rot") or [0.0, 0.0, 0.0, 1.0]
        id_q = np.array([float(rr[0]), float(rr[1]), float(rr[2]), float(rr[3])], dtype=np.float32)
        if bn == "Pelvis" or float(np.max(np.abs(r_arr - id_q[None, :]))) > 1e-4:
            # Hemisphere-align consecutive quaternions for smooth slerp
            for k in range(1, len(r_arr)):
                if float(np.dot(r_arr[k - 1], r_arr[k])) < 0.0:
                    r_arr[k] = -r_arr[k]
            r_acc = _push_acc(r_arr, "VEC4")
            s_i = len(samplers)
            samplers.append({"input": time_acc, "interpolation": "LINEAR", "output": r_acc})
            channels.append({"sampler": s_i, "target": {"node": ni, "path": "rotation"}})

        p_arr = np.array(pos_samples[bn], dtype=np.float32)
        rp = np.array(b["rest_pos"], dtype=np.float32)
        if bn == "Pelvis" or float(np.max(np.abs(p_arr - rp[None, :]))) > 1e-4:
            p_acc = _push_acc(p_arr, "VEC3")
            s_i = len(samplers)
            samplers.append({"input": time_acc, "interpolation": "LINEAR", "output": p_acc})
            channels.append({"sampler": s_i, "target": {"node": ni, "path": "translation"}})

    gltf = {
        "asset": {"version": "2.0", "generator": "oasis-studio"},
        "scene": 0,
        "scenes": [{"name": "Scene", "nodes": [0]}],
        "nodes": nodes,
        "animations": [
            {
                "name": clip_name,
                "channels": channels,
                "samplers": samplers,
                "extras": {"looping": bool(looping)},
            }
        ],
        "buffers": [{"byteLength": len(bin_buf)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    out_glb_path.parent.mkdir(parents=True, exist_ok=True)
    out_glb_path.write_bytes(glb_io.pack_glb(gltf, bin_buf))
    return {
        "duration_s": round(duration_s, 4),
        "channel_count": len(channels),
        "max_loop_quat_err": round(max_loop_err, 6),
    }


def export_animation_asset(context: bpy.types.Context) -> dict[str, Any]:
    st = context.scene.oasis_studio
    ctx = vfs_io.build_vfs_context_from_scene(context.scene)
    pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
    arm = bpy.data.objects.get("OasisHumanoid")
    skel_p = vfs_io.resolve_vfs(ctx, "meshes/actors/humanoid/skeleton.glb")
    if arm is None or skel_p is None:
        raise RuntimeError("OasisHumanoid armature or skeleton.glb missing")

    clip_name = (st.anim_clip_name or "custom_anim").strip()
    clip_vp = (st.anim_clip_vpath or f"animations/{clip_name}.glb").replace("\\", "/").lstrip("/")

    records = vfs_io.load_vfs_records(ctx)
    matched = vfs_io.find_animation_record_for_clip(ctx, clip_vp, clip_name)
    cand_id = str(getattr(st, "anim_editor_id", "") or "").strip()
    if not cand_id and st.record_type == "Animation":
        cand_id = str(st.editor_id or "").strip()

    if matched is not None:
        target_editor_id = str(matched["editor_id"])
        is_new_record = False
    elif cand_id and (cand_id not in records or records[cand_id].get("record_type") == "Animation"):
        target_editor_id = cand_id
        is_new_record = cand_id not in records
    else:
        raw_stem = Path(clip_vp).stem or clip_name or "custom_anim"
        clean_stem = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw_stem.lower()).strip("_") or "custom"
        target_editor_id = f"{pid}:anim_{clean_stem}"
        existing = records.get(target_editor_id)
        if existing is not None and existing.get("record_type") != "Animation":
            raise ValueError(
                f"Cannot export Animation: minted FormID '{target_editor_id}' conflicts with existing {existing.get('record_type')} record"
            )
        is_new_record = existing is None

    st.anim_editor_id = target_editor_id
    out_disk = plugin_dir / Path(*clip_vp.split("/"))

    res = export_action_to_oasis_glb(
        context, arm, out_disk, skel_p, clip_name, looping=bool(st.anim_looping)
    )
    data_patch: dict[str, Any] = {
        "clip_name": clip_name,
        "clip_path": clip_vp,
        "duration_s": res["duration_s"],
        "looping": bool(st.anim_looping),
    }
    if is_new_record:
        data_patch["full_body"] = True
        data_patch["category"] = "Custom"

    return {
        "plugin_id": pid,
        "target_editor_id": target_editor_id,
        "is_new_record": is_new_record,
        "exported_vpaths": [clip_vp],
        "export_stats": res,
        "data_patch": data_patch,
    }
