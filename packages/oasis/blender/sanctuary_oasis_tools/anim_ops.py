"""Animation import & export operators (Blender Action <-> Oasis Animation YAML)."""

from __future__ import annotations

from pathlib import Path
import bpy  # type: ignore[import-not-found]
from mathutils import Quaternion, Vector  # type: ignore[import-not-found]

from . import oasis_io, rig_ops
from .rig_ops import find_or_check_rig

FPS = 30.0


def _clear_pose(arm_obj: bpy.types.Object) -> None:
    for pb in arm_obj.pose.bones:
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_mode = "QUATERNION"
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)


def _kf_to_quat_xyzw(kf: dict) -> tuple[float, float, float, float]:
    rq = kf.get("rot_quat")
    if rq is not None and len(rq) == 4:
        return oasis_io.quat_normalize((float(rq[0]), float(rq[1]), float(rq[2]), float(rq[3])))
    deg = kf.get("rot_deg", [0.0, 0.0, 0.0])
    return oasis_io.quat_from_euler_xyz_deg((float(deg[0]), float(deg[1]), float(deg[2])))


class SANCTUARY_OT_import_clip(bpy.types.Operator):
    """Import an Oasis Animation clip onto OasisHumanoid as a Blender Action"""

    bl_idname = "sanctuary.import_clip"
    bl_label = "Import Clip"
    bl_options = {"REGISTER", "UNDO"}

    editor_id_override: bpy.props.StringProperty(
        name="EditorID Override",
        default="",
        options={"HIDDEN"},
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        rig = find_or_check_rig(context)
        if rig is None:
            bpy.ops.sanctuary.import_rig()
            rig = find_or_check_rig(context)
        if rig is None:
            self.report({"ERROR"}, "No OasisHumanoid armature found")
            return {"CANCELLED"}

        repo = Path(context.scene.sanctuary_repo_root)
        rig_ops.ensure_rig_mount_bones_and_ik(context, rig, repo)
        target_key = str(self.editor_id_override or context.scene.sanctuary_clip_name).strip()
        try:
            clip = oasis_io.load_animation_clip_resolved(repo, target_key)
        except Exception as exc:
            self.report({"ERROR"}, f"Clip '{target_key}' not found: {exc}")
            return {"CANCELLED"}

        clip_name = str(clip.get("clip_name") or target_key)
        duration_s = float(clip.get("duration_s", 1.0))

        context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode="POSE")
        _clear_pose(rig)

        if rig.animation_data is None:
            rig.animation_data_create()
        action = bpy.data.actions.get(clip_name) or bpy.data.actions.new(name=clip_name)
        rig.animation_data.action = action

        scene = context.scene
        try:
            scene.sanctuary_clip_name = clip_name
        except Exception:
            pass
        scene.render.fps = int(FPS)
        scene.frame_start = 1
        end_frame = max(2, int(round(duration_s * FPS)) + 1)
        scene.frame_end = end_frame
        scene.frame_set(1)

        # Store Oasis metadata on Action for lossless export
        editor_id = str(clip.get("editor_id") or f"core:anim_{clip_name}")
        def_plugin = str(clip.get("defining_plugin") or "core")
        preview_weapon = str(clip.get("preview_weapon") or "").strip()
        action["oasis_editor_id"] = editor_id
        action["oasis_override"] = str(clip.get("override") or "")
        action["oasis_defining_plugin"] = def_plugin
        action["oasis_clip_name"] = clip_name
        action["oasis_category"] = str(clip.get("category", "Locomotion"))
        action["oasis_duration_s"] = duration_s
        action["oasis_looping"] = bool(clip.get("looping", True))
        action["oasis_full_body"] = bool(clip.get("full_body", True))
        action["oasis_preview_weapon"] = preview_weapon

        tracks = clip.get("tracks", {})
        key_count = 0
        for bone_name, kfs in tracks.items():
            pb = rig.pose.bones.get(bone_name)
            if pb is None:
                continue
            pb.rotation_mode = "QUATERNION"
            prev_q_bl: Quaternion | None = None
            is_connected = bool(rig.data.bones[bone_name].use_connect)
            for kf in kfs:
                t_s = float(kf.get("time_s", 0.0))
                frame = 1 + int(round(t_s * FPS))
                q_xyzw = _kf_to_quat_xyzw(kf)
                po = kf.get("pos_offset") or [0.0, 0.0, 0.0]
                q_bl, loc_bl = rig_ops.oasis_local_to_pose_basis(rig, bone_name, q_xyzw, po)
                if prev_q_bl is not None and q_bl.dot(prev_q_bl) < 0.0:
                    q_bl = -q_bl
                prev_q_bl = q_bl
                pb.rotation_quaternion = q_bl
                pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                if not is_connected and (abs(loc_bl.x) > 1e-6 or abs(loc_bl.y) > 1e-6 or abs(loc_bl.z) > 1e-6):
                    pb.location = loc_bl
                    pb.keyframe_insert(data_path="location", frame=frame)
                key_count += 1

        scene.frame_set(1)
        rig_ops.clear_preview_weapon_props()
        if preview_weapon:
            rig_ops.attach_preview_weapon_prop(context, rig, repo, preview_weapon, clip_name)
        self.report({"INFO"}, f"Imported '{clip_name}' ({len(tracks)} bones, {key_count} keys, {end_frame} frames)")
        return {"FINISHED"}


def _collect_action_keyframe_frames(action: bpy.types.Action, f_start: int, f_end: int) -> set[int]:
    frames: set[int] = set()
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        for fc in fcurves:
            for kp in fc.keyframe_points:
                fr = int(round(kp.co.x))
                if f_start <= fr <= f_end:
                    frames.add(fr)
    layers = getattr(action, "layers", None)
    if layers is not None:
        for layer in layers:
            for strip in getattr(layer, "strips", ()):
                for cb in getattr(strip, "channelbags", ()):
                    for fc in getattr(cb, "fcurves", ()):
                        for kp in fc.keyframe_points:
                            fr = int(round(kp.co.x))
                            if f_start <= fr <= f_end:
                                frames.add(fr)
    return frames


def export_clip_from_scene(scene: bpy.types.Scene, filepath_override: str = "") -> tuple[Path, int, list[str]]:
    """Sample active Action on OasisHumanoid and write Oasis Animation YAML without needing UI context."""
    rig = bpy.data.objects.get(rig_ops.RIG_NAME)
    if rig is None or rig.type != "ARMATURE":
        raise ValueError("No OasisHumanoid armature found")
    if rig.animation_data is None or rig.animation_data.action is None:
        raise ValueError("OasisHumanoid has no active Action to export")

    action = rig.animation_data.action
    clip_name = str(action.get("oasis_clip_name") or scene.sanctuary_clip_name or action.name)
    editor_id = str(action.get("oasis_editor_id") or f"core:anim_{clip_name}")
    override_id = str(action.get("oasis_override") or "") or editor_id
    def_plugin = str(action.get("oasis_defining_plugin") or "core")
    preview_weapon = str(action.get("oasis_preview_weapon") or "").strip()
    repo = Path(scene.sanctuary_repo_root)
    fps = float(scene.render.fps or 30)
    f_start = int(scene.frame_start)
    f_end = max(f_start + 1, int(scene.frame_end))
    duration_s = float(action.get("oasis_duration_s") or ((f_end - f_start) / fps))

    step = max(1, int(getattr(scene, "sanctuary_sample_step", 1)))
    frame_set = set(range(f_start, f_end + 1, step))
    frame_set.add(f_end)
    frame_set.update(_collect_action_keyframe_frames(action, f_start, f_end))
    frames = sorted(frame_set)

    raw_samples: dict[str, list[dict]] = {pb.name: [] for pb in rig.pose.bones}
    prev_quats: dict[str, tuple[float, float, float, float] | None] = {pb.name: None for pb in rig.pose.bones}
    cur_frame_saved = scene.frame_current

    for f in frames:
        scene.frame_set(f)
        t_s = ((f - f_start) / max(1, f_end - f_start)) * duration_s
        for pb in rig.pose.bones:
            q_xyzw, loc = rig_ops.pose_basis_to_oasis_local(rig, pb)
            if rig.data.bones[pb.name].use_connect:
                loc = (0.0, 0.0, 0.0)
            q_xyzw = oasis_io.align_quat_hemisphere(q_xyzw, prev_quats[pb.name])
            prev_quats[pb.name] = q_xyzw
            deg = oasis_io.euler_xyz_deg_from_quat(q_xyzw)
            raw_samples[pb.name].append(
                {
                    "time_s": t_s,
                    "rot_deg": deg,
                    "rot_quat": q_xyzw,
                    "pos_offset": loc,
                }
            )

    scene.frame_set(cur_frame_saved)

    tracks: dict[str, list[dict]] = {}
    for bone_name, kfs in raw_samples.items():
        active = any(
            abs(kf["rot_quat"][0]) > 1e-4
            or abs(kf["rot_quat"][1]) > 1e-4
            or abs(kf["rot_quat"][2]) > 1e-4
            or abs(kf["pos_offset"][0]) > 1e-4
            or abs(kf["pos_offset"][1]) > 1e-4
            or abs(kf["pos_offset"][2]) > 1e-4
            for kf in kfs
        )
        if active:
            tracks[bone_name] = kfs

    if not tracks:
        raise ValueError("No animated bones detected in active Action")

    warnings = oasis_io.validate_clip_sanity(tracks, clip_name)
    plugin_dir = oasis_io.resolve_active_plugin_dir(repo, str(bpy.data.filepath or ""))
    if filepath_override:
        out_path = Path(filepath_override)
    else:
        from oasis.record_io import plugin_record_path

        out_path = plugin_record_path(
            plugin_dir,
            editor_id,
            "Animation",
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)

    target_plugin_id = oasis_io._plugin_manifest_id(plugin_dir)
    meta = {
        "editor_id": editor_id,
        "override": override_id,
        "clip_name": clip_name,
        "category": str(action.get("oasis_category") or "Locomotion"),
        "duration_s": duration_s,
        "looping": bool(action.get("oasis_looping", True)),
        "full_body": bool(action.get("oasis_full_body", True)),
        "preview_weapon": preview_weapon,
    }
    oasis_io.write_animation_override_yaml(
        out_path,
        meta,
        tracks,
        is_override=(def_plugin != target_plugin_id),
        repo_root=repo,
    )
    return out_path, len(tracks), warnings


class SANCTUARY_OT_export_clip(bpy.types.Operator):
    """Sample active Action on OasisHumanoid and export Oasis Animation YAML"""

    bl_idname = "sanctuary.export_clip"
    bl_label = "Export Clip to Oasis YAML"
    bl_options = {"REGISTER"}

    filepath_override: bpy.props.StringProperty(
        name="Override Output Path",
        default="",
        options={"HIDDEN"},
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        try:
            out_path, bone_count, warnings = export_clip_from_scene(
                context.scene,
                filepath_override=self.filepath_override,
            )
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        for w in warnings:
            self.report({"WARNING"}, w)
        clip_name = context.scene.sanctuary_clip_name
        self.report({"INFO"}, f"Exported '{clip_name}' ({bone_count} bones) -> {out_path.name}")
        return {"FINISHED"}


def _iter_action_fcurves(action: bpy.types.Action) -> list[bpy.types.FCurve]:
    out: list[bpy.types.FCurve] = []
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        out.extend(list(fcurves))
    layers = getattr(action, "layers", None)
    if layers is not None:
        for layer in layers:
            for strip in getattr(layer, "strips", ()):
                for cb in getattr(strip, "channelbags", ()):
                    out.extend(list(getattr(cb, "fcurves", ())))
    return out


class SANCTUARY_OT_offset_bone_keys(bpy.types.Operator):
    """Apply current 3D pose delta of selected bone(s) across their selected (or all) keyframes"""

    bl_idname = "sanctuary.offset_bone_keys"
    bl_label = "Apply Relative Offset (Shift+I)"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        rig = find_or_check_rig(context)
        if rig is None or rig.animation_data is None or rig.animation_data.action is None:
            return False
        return bool(context.selected_pose_bones or context.active_pose_bone)

    def execute(self, context: bpy.types.Context) -> set[str]:
        rig = find_or_check_rig(context)
        if rig is None or rig.animation_data is None or rig.animation_data.action is None:
            self.report({"ERROR"}, "No OasisHumanoid armature with active Action")
            return {"CANCELLED"}

        scene = context.scene
        action = rig.animation_data.action
        f_cur = float(scene.frame_current)
        selected_bones = list(
            context.selected_pose_bones
            or ([context.active_pose_bone] if context.active_pose_bone else [])
        )
        if not selected_bones:
            self.report({"ERROR"}, "Select at least one Pose Bone")
            return {"CANCELLED"}

        fcurves = _iter_action_fcurves(action)
        updated_bones = 0
        updated_keys = 0

        for pb in selected_bones:
            q_posed = (
                pb.rotation_quaternion.normalized()
                if pb.rotation_mode == "QUATERNION"
                else pb.rotation_euler.to_quaternion().normalized()
            )
            loc_posed = Vector(pb.location)

            rot_path = f'pose.bones["{pb.name}"].rotation_quaternion'
            loc_path = f'pose.bones["{pb.name}"].location'
            rot_fcs = {fc.array_index: fc for fc in fcurves if fc.data_path == rot_path}
            loc_fcs = {fc.array_index: fc for fc in fcurves if fc.data_path == loc_path}

            if len(rot_fcs) == 4:
                q_orig_cur = Quaternion((
                    rot_fcs[0].evaluate(f_cur),
                    rot_fcs[1].evaluate(f_cur),
                    rot_fcs[2].evaluate(f_cur),
                    rot_fcs[3].evaluate(f_cur),
                )).normalized()
            else:
                q_orig_cur = Quaternion((1.0, 0.0, 0.0, 0.0))

            loc_orig_cur = Vector((
                loc_fcs[0].evaluate(f_cur) if 0 in loc_fcs else 0.0,
                loc_fcs[1].evaluate(f_cur) if 1 in loc_fcs else 0.0,
                loc_fcs[2].evaluate(f_cur) if 2 in loc_fcs else 0.0,
            ))

            dq = (q_posed @ q_orig_cur.inverted()).normalized()
            dloc = loc_posed - loc_orig_cur
            has_rot_delta = dq.angle > 1e-4
            has_loc_delta = dloc.length > 1e-5
            if not has_rot_delta and not has_loc_delta:
                continue

            all_frames: set[int] = set()
            sel_frames: set[int] = set()
            for fc in list(rot_fcs.values()) + list(loc_fcs.values()):
                for kp in fc.keyframe_points:
                    fr = int(round(kp.co.x))
                    all_frames.add(fr)
                    if kp.select_control_point:
                        sel_frames.add(fr)

            if not all_frames:
                pb.rotation_mode = "QUATERNION"
                pb.rotation_quaternion = q_posed
                pb.location = loc_posed
                seed_frames = [int(scene.frame_start)]
                if bool(action.get("oasis_looping", True)) and int(scene.frame_end) != int(scene.frame_start):
                    seed_frames.append(int(scene.frame_end))
                for fr in seed_frames:
                    if has_rot_delta:
                        pb.keyframe_insert(data_path="rotation_quaternion", frame=fr)
                    if has_loc_delta:
                        pb.keyframe_insert(data_path="location", frame=fr)
                updated_bones += 1
                updated_keys += len(seed_frames)
                continue

            target_frames = sel_frames if len(sel_frames) >= 2 else all_frames

            if has_rot_delta:
                if len(rot_fcs) < 4:
                    pb.rotation_mode = "QUATERNION"
                    pb.rotation_quaternion = q_posed
                    for fr in sorted(target_frames):
                        pb.keyframe_insert(data_path="rotation_quaternion", frame=fr)
                    fcurves = _iter_action_fcurves(action)
                    rot_fcs = {fc.array_index: fc for fc in fcurves if fc.data_path == rot_path}
                else:
                    rot_frames = {
                        int(round(kp.co.x))
                        for fc in rot_fcs.values()
                        for kp in fc.keyframe_points
                    }
                    new_quats: dict[int, Quaternion] = {}
                    for fr in sorted(target_frames):
                        q_old = Quaternion((
                            rot_fcs[0].evaluate(float(fr)),
                            rot_fcs[1].evaluate(float(fr)),
                            rot_fcs[2].evaluate(float(fr)),
                            rot_fcs[3].evaluate(float(fr)),
                        )).normalized()
                        new_quats[fr] = (dq @ q_old).normalized()

                    prev_q: Quaternion | None = None
                    aligned_quats: dict[int, Quaternion] = {}
                    for fr in sorted(rot_frames):
                        q_f = new_quats.get(fr)
                        if q_f is None:
                            q_f = Quaternion((
                                rot_fcs[0].evaluate(float(fr)),
                                rot_fcs[1].evaluate(float(fr)),
                                rot_fcs[2].evaluate(float(fr)),
                                rot_fcs[3].evaluate(float(fr)),
                            )).normalized()
                        if prev_q is not None and q_f.dot(prev_q) < 0.0:
                            q_f = -q_f
                        prev_q = q_f
                        aligned_quats[fr] = q_f

                    for idx in range(4):
                        fc = rot_fcs[idx]
                        for kp in fc.keyframe_points:
                            fr = int(round(kp.co.x))
                            if fr in aligned_quats:
                                kp.co.y = aligned_quats[fr][idx]
                        fc.update()

            if has_loc_delta:
                if len(loc_fcs) < 3:
                    for fr in sorted(target_frames):
                        loc_old = Vector((
                            loc_fcs[0].evaluate(float(fr)) if 0 in loc_fcs else 0.0,
                            loc_fcs[1].evaluate(float(fr)) if 1 in loc_fcs else 0.0,
                            loc_fcs[2].evaluate(float(fr)) if 2 in loc_fcs else 0.0,
                        ))
                        pb.location = loc_old + dloc
                        pb.keyframe_insert(data_path="location", frame=fr)
                    fcurves = _iter_action_fcurves(action)
                    loc_fcs = {fc.array_index: fc for fc in fcurves if fc.data_path == loc_path}
                else:
                    for idx in range(3):
                        fc = loc_fcs[idx]
                        for kp in fc.keyframe_points:
                            fr = int(round(kp.co.x))
                            if fr in target_frames:
                                kp.co.y += dloc[idx]
                        fc.update()

            updated_bones += 1
            updated_keys += len(target_frames)

        if updated_bones == 0:
            self.report(
                {"WARNING"},
                "Rotate or move the bone in the 3D Viewport first (without pressing I), then press Shift+I",
            )
            return {"CANCELLED"}

        scene.frame_set(scene.frame_current)
        self.report({"INFO"}, f"Applied relative offset to {updated_bones} bone(s) across {updated_keys} key(s)")
        return {"FINISHED"}
