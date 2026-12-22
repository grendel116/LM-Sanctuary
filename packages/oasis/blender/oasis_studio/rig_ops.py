"""Canonical 91-bone OasisHumanoid rig builder & glTF skinning helpers for Blender 4.2+/5.x."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import glb_io

_SOCKET_PREFIXES = ("WeaponHand", "EquipNode", "ShieldNode", "HeadMount", "BackMount", "TailMount", "PelvisMount", "HipEquip", "ShieldMount")
_PHYSICS_PREFIXES = (
    "HairFront",
    "HairSide",
    "HairBack",
    "WingMount",
    "WingRoot",
    "WingMid",
    "WingTip",
    "PelvisMount",
    "Tail",
    "Breast",
    "Glute",
    "Belly",
    "ThighSoft",
    "Scrotum",
    "Anatomy",
)
_FINGER_PREFIXES = ("Thumb", "Index", "Middle", "Ring", "Pinky")
_FORBIDDEN_HUMANOID_BONES = frozenset({
    "Root", "Pelvis", "Spine0", "Spine1", "Spine2", "Chest", "Neck", "Head",
    "Clavicle.L", "Clavicle.R", "UpperArm.L", "UpperArm.R", "Forearm.L", "Forearm.R", "Hand.L", "Hand.R",
    "Thigh.L", "Thigh.R", "Calf.L", "Calf.R", "Foot.L", "Foot.R", "Toe.L", "Toe.R",
})


def _is_forbidden_humanoid_bone(bone_name: str) -> bool:
    return bone_name in _FORBIDDEN_HUMANOID_BONES or bone_name.startswith(_FINGER_PREFIXES)

SOCKET_NAME_ALIASES = {
    "WeaponHand.L": "left_hand",
    "EquipNode.L": "left_hand",
    "HandMount.L": "left_hand",
    "WeaponHand.R": "right_hand",
    "EquipNode.R": "right_hand",
    "HandMount.R": "right_hand",
    "ShieldNode.L": "left_shield",
    "ShieldMount.L": "left_shield",
    "ShieldNode.R": "right_shield",
    "ShieldMount.R": "right_shield",
    "HeadMount": "head_mount",
    "BackMount": "back_mount",
    "TailMount": "tail_mount",
    "PelvisMount": "pelvis_mount",
    "HipEquip.L": "hip_sheath_l",
    "HipEquip.R": "hip_sheath_r",
}


def gltf_to_bl_vec(v: tuple[float, float, float] | list[float]) -> Vector:
    return Vector((float(v[0]), -float(v[2]), float(v[1])))


def deselect_all_objects(context: bpy.types.Context | None = None) -> None:
    """Context-safe object deselection (never calls bpy.ops.object.select_all)."""
    vl = getattr(context or bpy.context, "view_layer", None)
    objs = vl.objects if vl is not None else bpy.data.objects
    for obj in list(objs):
        try:
            obj.select_set(False)
        except Exception:
            pass


def safe_mode_set(
    context: bpy.types.Context | None = None,
    mode: str = "OBJECT",
    target_obj: bpy.types.Object | None = None,
) -> bpy.types.Object | None:
    """Switch safely to `mode`, guaranteeing a visible, view-layer active object so mode_set.poll() never fails."""
    ctx = context or bpy.context
    vl = getattr(ctx, "view_layer", None)
    if vl is None:
        return None
    cur_active = vl.objects.active
    act = (
        target_obj
        if (target_obj is not None and target_obj.name in vl.objects)
        else (cur_active if (cur_active is not None and cur_active.name in vl.objects) else None)
    )
    if act is None:
        act = next((o for o in vl.objects if not o.hide_viewport), None) or (vl.objects[0] if len(vl.objects) else None)
    if act is None:
        return None

    # Exit any non-OBJECT mode on a different currently active object before switching active
    if cur_active is not None and cur_active != act and cur_active.name in vl.objects and getattr(cur_active, "mode", "OBJECT") != "OBJECT":
        cur_active.hide_viewport = False
        try:
            if bpy.ops.object.mode_set.poll():
                bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

    if getattr(act, "mode", "OBJECT") != mode:
        act.hide_viewport = False
        try:
            if act.hide_get():
                act.hide_set(False)
        except Exception:
            pass
        vl.objects.active = act
        try:
            if bpy.ops.object.mode_set.poll():
                bpy.ops.object.mode_set(mode=mode)
        except Exception:
            pass
    else:
        vl.objects.active = act
    return act


def ensure_object_mode(
    context: bpy.types.Context | None = None,
    fallback_obj: bpy.types.Object | None = None,
) -> bpy.types.Object | None:
    """Ensure a valid active object and switch cleanly to OBJECT mode without poll() errors."""
    return safe_mode_set(context, "OBJECT", fallback_obj)


def reset_armature_to_rest_pose(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
) -> dict[str, Any]:
    """Force OasisHumanoid into strict REST pose with identity pose bones and return restore state."""
    ensure_object_mode(context, arm_obj)
    backup: dict[str, Any] = {
        "pose_position": getattr(arm_obj.data, "pose_position", "POSE"),
        "loc": arm_obj.location.copy(),
        "rot_euler": arm_obj.rotation_euler.copy(),
        "scale": arm_obj.scale.copy(),
        "action": arm_obj.animation_data.action if arm_obj.animation_data else None,
        "use_nla": arm_obj.animation_data.use_nla if arm_obj.animation_data else False,
        "bones": {},
    }
    if arm_obj.animation_data is not None:
        arm_obj.animation_data.action = None
        arm_obj.animation_data.use_nla = False
    for pb in arm_obj.pose.bones:
        backup["bones"][pb.name] = (
            pb.rotation_mode,
            pb.location.copy(),
            pb.rotation_quaternion.copy(),
            pb.rotation_euler.copy(),
            pb.scale.copy(),
        )
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    arm_obj.data.pose_position = "REST"
    arm_obj.location = (0.0, 0.0, 0.0)
    arm_obj.rotation_euler = (0.0, 0.0, 0.0)
    arm_obj.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    return backup


def restore_armature_pose_state(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
    backup: dict[str, Any],
) -> None:
    """Restore armature pose_position, action, and PoseBone transforms after REST export."""
    arm_obj.data.pose_position = backup.get("pose_position", "POSE")
    arm_obj.location = backup["loc"]
    arm_obj.rotation_euler = backup["rot_euler"]
    arm_obj.scale = backup["scale"]
    for bn, (rmode, loc, rq, re, sc) in (backup.get("bones") or {}).items():
        pb = arm_obj.pose.bones.get(bn)
        if pb is None:
            continue
        pb.rotation_mode = rmode
        pb.location = loc
        pb.rotation_quaternion = rq
        pb.rotation_euler = re
        pb.scale = sc
    if arm_obj.animation_data is not None:
        arm_obj.animation_data.action = backup.get("action")
        arm_obj.animation_data.use_nla = bool(backup.get("use_nla", False))
    context.view_layer.update()


def clear_armature_animation_and_pose(
    context: bpy.types.Context | None,
    arm_obj: bpy.types.Object | None,
    *,
    pose_position: str = "REST",
) -> None:
    """Detach animation Action, zero all PoseBone transforms, and set pose_position ('REST' or 'POSE')."""
    if arm_obj is None or arm_obj.name not in bpy.data.objects:
        return
    ctx = context or bpy.context
    ensure_object_mode(ctx, arm_obj)
    if arm_obj.animation_data is not None:
        arm_obj.animation_data.action = None
        arm_obj.animation_data.use_nla = False
    for pb in arm_obj.pose.bones:
        pb.rotation_mode = "QUATERNION"
        pb.location = (0.0, 0.0, 0.0)
        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.scale = (1.0, 1.0, 1.0)
    arm_obj.data.pose_position = pose_position if pose_position in ("REST", "POSE") else "REST"
    ctx.view_layer.update()


def _save_and_unhide_for_export(
    context: bpy.types.Context,
    objs: list[bpy.types.Object | None],
) -> list[tuple[bpy.types.Object, bool, bool]]:
    """Temporarily unhide objects (and layer collections) so Blender's glTF exporter never skips hidden armatures."""
    saved: list[tuple[bpy.types.Object, bool, bool]] = []
    vl = getattr(context, "view_layer", None)
    for obj in objs:
        if obj is None or obj.name not in bpy.data.objects:
            continue
        was_hv = bool(obj.hide_viewport)
        was_h = bool(obj.hide_get())
        saved.append((obj, was_hv, was_h))
        obj.hide_viewport = False
        try:
            obj.hide_set(False)
        except Exception:
            pass
        if vl is not None:
            for lc in getattr(vl.layer_collection, "children", []):
                if obj.name in lc.collection.objects:
                    lc.exclude = False
                    lc.hide_viewport = False
    context.view_layer.update()
    return saved


def _restore_export_visibility(saved: list[tuple[bpy.types.Object, bool, bool]]) -> None:
    for obj, was_hv, was_h in saved:
        if obj.name not in bpy.data.objects:
            continue
        obj.hide_viewport = was_hv
        try:
            obj.hide_set(was_h)
        except Exception:
            pass


def ensure_armature_binding(
    mesh_obj: bpy.types.Object,
    arm_obj: bpy.types.Object,
    *,
    set_parent: bool = True,
) -> None:
    """Guarantee mesh_obj has an active, enabled ARMATURE modifier pointing at arm_obj."""
    if mesh_obj is None or arm_obj is None:
        return
    arm_mods = [m for m in mesh_obj.modifiers if m.type == "ARMATURE"]
    if not arm_mods:
        mod = mesh_obj.modifiers.new("Armature", "ARMATURE")
        mod.object = arm_obj
        mod.show_viewport = True
    else:
        primary = arm_mods[0]
        primary.object = arm_obj
        primary.show_viewport = True
        for extra in arm_mods[1:]:
            mesh_obj.modifiers.remove(extra)
    if set_parent and mesh_obj.parent != arm_obj:
        mw = mesh_obj.matrix_world.copy()
        mesh_obj.parent = arm_obj
        mesh_obj.parent_type = "OBJECT"
        mesh_obj.matrix_parent_inverse.identity()
        mesh_obj.matrix_world = mw


def bl_to_gltf_vec(v: Vector | tuple[float, float, float]) -> tuple[float, float, float]:
    return (float(v[0]), float(v[2]), -float(v[1]))


_ANATOMICAL_IK_CHAINS: tuple[tuple[str, ...], ...] = (
    ("Pelvis", "Spine0", "Spine1", "Chest", "Neck", "Head"),
    ("Clavicle.L", "UpperArm.L", "Forearm.L", "Hand.L"),
    ("Clavicle.R", "UpperArm.R", "Forearm.R", "Hand.R"),
    ("Thigh.L", "Calf.L", "Foot.L", "Toe.L"),
    ("Thigh.R", "Calf.R", "Foot.R", "Toe.R"),
    ("Thumb1.L", "Thumb2.L", "Thumb3.L"),
    ("Index1.L", "Index2.L", "Index3.L"),
    ("Middle1.L", "Middle2.L", "Middle3.L"),
    ("Ring1.L", "Ring2.L", "Ring3.L"),
    ("Pinky1.L", "Pinky2.L", "Pinky3.L"),
    ("Thumb1.R", "Thumb2.R", "Thumb3.R"),
    ("Index1.R", "Index2.R", "Index3.R"),
    ("Middle1.R", "Middle2.R", "Middle3.R"),
    ("Ring1.R", "Ring2.R", "Ring3.R"),
    ("Pinky1.R", "Pinky2.R", "Pinky3.R"),
)


def apply_edit_bones_ik_layout(edit_bones: Any) -> None:
    """Connect anatomical limb/spine/finger chains for Blender Auto Reverse IK with roll=0."""
    for eb in edit_bones:
        eb.use_connect = False
        eb.tail = eb.head + Vector((0.0, 0.0, 0.06))
        eb.roll = 0.0

    for chain in _ANATOMICAL_IK_CHAINS:
        for i in range(len(chain) - 1):
            p = edit_bones.get(chain[i])
            c = edit_bones.get(chain[i + 1])
            if p is None or c is None or c.parent != p:
                continue
            if (c.head - p.head).length > 1e-4:
                p.tail = c.head.copy()
                p.roll = 0.0
                c.use_connect = True

    # Clean leaf bone tails for visual clarity and directional IK handles
    for side in (".L", ".R"):
        hand = edit_bones.get(f"Hand{side}")
        if hand is not None:
            mid = edit_bones.get(f"Middle1{side}")
            if mid is not None and (mid.head - hand.head).length > 1e-4:
                hand.tail = mid.head.copy()
            elif hand.parent is not None and (hand.head - hand.parent.head).length > 1e-4:
                hand.tail = hand.head + (hand.head - hand.parent.head).normalized() * 0.08
            hand.roll = 0.0

        toe = edit_bones.get(f"Toe{side}")
        if toe is not None:
            toe.tail = toe.head + Vector((0.0, -0.07, 0.0))
            toe.roll = 0.0

        for fname in _FINGER_PREFIXES:
            tip = edit_bones.get(f"{fname}3{side}")
            if tip is not None and tip.parent is not None:
                pdir = tip.head - tip.parent.head
                if pdir.length > 1e-4:
                    tip.tail = tip.head + pdir.normalized() * 0.025
                    tip.roll = 0.0

    head = edit_bones.get("Head")
    if head is not None:
        head.tail = head.head + Vector((0.0, 0.0, 0.14))
        head.roll = 0.0


def set_armature_auto_ik(arm_obj: bpy.types.Object | None, enabled: bool) -> bool:
    """Enable/disable Blender interactive Auto Reverse IK on OasisHumanoid (Blender 5.x + 4.x)."""
    if arm_obj is None or arm_obj.type != "ARMATURE":
        return False
    val = bool(enabled)
    if getattr(arm_obj, "pose", None) is not None and hasattr(arm_obj.pose, "use_auto_ik"):
        arm_obj.pose.use_auto_ik = val
        return True
    if getattr(arm_obj, "data", None) is not None and hasattr(arm_obj.data, "use_auto_ik"):
        arm_obj.data.use_auto_ik = val
        return True
    return False


def organize_rig_bone_collections(arm_obj: bpy.types.Object, context_mode: str = "actor") -> None:
    """Group OasisHumanoid bones into Blender 4.2+/5.x BoneCollections."""
    arm = arm_obj.data
    if not hasattr(arm, "collections"):
        return
    cols: dict[str, Any] = {}
    for cname in ("Core Body", "Fingers"):
        col = arm.collections.get(cname) or arm.collections.new(cname)
        cols[cname] = col
    for bone in arm.bones:
        nm = bone.name
        if nm.startswith(_PHYSICS_PREFIXES):
            col = arm.collections.get("XPBD Physics") or arm.collections.new("XPBD Physics")
            col.is_visible = context_mode in ("outfit", "clothing", "actor")
            target = col
        elif nm.startswith(_SOCKET_PREFIXES):
            col = arm.collections.get("Sockets") or arm.collections.new("Sockets")
            col.is_visible = context_mode in ("animation", "outfit", "clothing")
            target = col
        elif nm.startswith(_FINGER_PREFIXES):
            target = cols["Fingers"]
        else:
            target = cols["Core Body"]
        target.assign(bone)

    cols["Core Body"].is_visible = True
    cols["Fingers"].is_visible = context_mode in ("animation", "actor", "base_body")


def purge_orphan_datablocks() -> None:
    """Purge 0-user armatures, meshes, and actions so Blender never accumulates .001..004 datablock names."""
    if bpy is None:
        return
    for coll in (bpy.data.armatures, bpy.data.meshes, bpy.data.actions):
        for db in list(coll):
            if db.users == 0:
                try:
                    coll.remove(db, do_unlink=True)
                except TypeError:
                    try:
                        coll.remove(db)
                    except Exception:
                        pass
                except Exception:
                    pass


def _canonical_prefixed_name(raw_name: str, prefix: str = "") -> str:
    """Return a clean non-stacking object name, stripping repeated prefixes and .001 suffixes."""
    clean = re.sub(r"\.\d{3}$", "", str(raw_name or "").strip()) or "Mesh"
    if prefix:
        while clean.startswith(prefix):
            clean = clean[len(prefix):]
        clean = re.sub(r"\.\d{3}$", "", clean) or "Mesh"
        return f"{prefix}{clean}"
    return clean


C_GLTF_TO_BL = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))


def _active_rig_morph_weights(morph_weights: dict[str, float] | None, skel: dict[str, Any]) -> dict[str, float]:
    deltas = (skel.get("extras") or {}).get("morph_bone_deltas") or {}
    out: dict[str, float] = {}
    for k, v in sorted((morph_weights or {}).items()):
        fv = float(v)
        if k in deltas and abs(fv) > 1e-4:
            out[str(k)] = round(fv, 4)
    return out


def compute_morphed_skeleton_rest(
    skeleton_glb_path: Path,
    morph_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute per-bone local & world rest matrices in glTF space matching Rust CompiledSkeleton::with_morphs."""
    skel = glb_io.load_skeleton_info(skeleton_glb_path)
    active = _active_rig_morph_weights(morph_weights, skel)
    delta_map = (skel.get("extras") or {}).get("morph_bone_deltas") or {}

    rel_rest: dict[str, Matrix] = {}
    world_rest: dict[str, Matrix] = {}
    rest_pos: dict[str, Vector] = {}
    rest_rot: dict[str, Quaternion] = {}
    canon_pos: dict[str, Vector] = {}

    for b in skel["bones"]:
        bn = b["name"]
        c_loc = Vector(tuple(float(c) for c in b["rest_pos"]))
        canon_pos[bn] = c_loc.copy()
        loc = c_loc.copy()
        for mname, mw in active.items():
            d = (delta_map.get(mname) or {}).get(bn)
            if d is not None:
                loc += Vector((float(d[0]) * mw, float(d[1]) * mw, float(d[2]) * mw))
        rr = b.get("rest_rot") or [0.0, 0.0, 0.0, 1.0]
        q_rest = Quaternion((float(rr[3]), float(rr[0]), float(rr[1]), float(rr[2])))
        if q_rest.magnitude > 1e-8:
            q_rest.normalize()
        else:
            q_rest = Quaternion((1.0, 0.0, 0.0, 0.0))

        m_rel = Matrix.Translation(loc) @ q_rest.to_matrix().to_4x4()
        pn = b.get("parent")
        m_world = (world_rest[pn] @ m_rel) if (pn and pn in world_rest) else m_rel
        rel_rest[bn] = m_rel
        world_rest[bn] = m_world
        rest_pos[bn] = loc
        rest_rot[bn] = q_rest

    return {
        "skel": skel,
        "active_morphs": active,
        "sig": json.dumps(active, sort_keys=True),
        "rel_rest": rel_rest,
        "world_rest": world_rest,
        "rest_pos": rest_pos,
        "rest_rot": rest_rot,
        "canon_pos": canon_pos,
    }


def sync_armature_rest_for_morphs(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
    skeleton_glb_path: Path,
    morph_weights: dict[str, float] | None = None,
    *,
    force: bool = False,
) -> bool:
    """Update OasisHumanoid edit bones to exact morphed rest positions so poses match female/male joints."""
    if arm_obj is None or arm_obj.type != "ARMATURE":
        return False
    info = compute_morphed_skeleton_rest(skeleton_glb_path, morph_weights)
    sig = info["sig"]
    if not force and str(arm_obj.get("oasis_rig_morph_sig") or "") == sig:
        return False

    ctx = context or bpy.context
    prev_active = ctx.view_layer.objects.active
    prev_mode = getattr(prev_active, "mode", "OBJECT") if prev_active else "OBJECT"
    prev_pose_pos = getattr(arm_obj.data, "pose_position", "REST")
    vis_saved = _save_and_unhide_for_export(ctx, [arm_obj])
    try:
        safe_mode_set(ctx, "EDIT", arm_obj)
        arm_obj.select_set(True)
        for eb in arm_obj.data.edit_bones:
            eb.use_connect = False
        world_rest = info["world_rest"]
        for bn, m_w in world_rest.items():
            eb = arm_obj.data.edit_bones.get(bn)
            if eb is None:
                continue
            wp = m_w.translation
            eb.head = gltf_to_bl_vec((wp.x, wp.y, wp.z))
            eb.tail = eb.head + Vector((0.0, 0.0, 0.06))
            eb.roll = 0.0
        apply_edit_bones_ik_layout(arm_obj.data.edit_bones)
        safe_mode_set(ctx, "OBJECT", arm_obj)
    finally:
        arm_obj.data.pose_position = prev_pose_pos
        _restore_export_visibility(vis_saved)
        if prev_active is not None and prev_active.name in bpy.data.objects:
            ctx.view_layer.objects.active = prev_active
            if prev_mode != "OBJECT":
                safe_mode_set(ctx, prev_mode, prev_active)

    arm_obj["oasis_rig_morph_sig"] = sig
    arm_obj["oasis_rig_morph_weights_json"] = json.dumps(info["active_morphs"], sort_keys=True)
    wf = float(info["active_morphs"].get("female", 0.0))
    update_socket_attachment_mounts(ctx, arm_obj, skeleton_glb_path, wf)
    ctx.view_layer.update()
    return True


def compute_bone_basis_maps(
    arm_obj: bpy.types.Object,
    skeleton_glb_path: Path,
    morph_weights: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build exact per-bone change-of-basis matrices between glTF node local space and Blender PoseBone basis."""
    info = compute_morphed_skeleton_rest(skeleton_glb_path, morph_weights)
    maps: dict[str, dict[str, Any]] = {}
    for b in info["skel"]["bones"]:
        bn = b["name"]
        bl_bone = arm_obj.data.bones.get(bn)
        if bl_bone is None:
            continue
        m_bl_rest = bl_bone.matrix_local.copy()
        m_gltf_w = info["world_rest"][bn]
        b_mat = m_bl_rest.inverted() @ C_GLTF_TO_BL @ m_gltf_w
        b_inv = b_mat.inverted()
        m_rel = info["rel_rest"][bn]
        maps[bn] = {
            "B": b_mat,
            "B_inv": b_inv,
            "rel_rest": m_rel,
            "rel_rest_inv": m_rel.inverted(),
            "rest_pos": info["rest_pos"][bn],
            "canon_pos": info["canon_pos"][bn],
        }
    return maps


def build_armature_from_skeleton_glb(
    context: bpy.types.Context,
    skeleton_glb_path: Path,
    *,
    name: str = "OasisHumanoid",
    context_mode: str = "actor",
) -> bpy.types.Object:
    """Create or reuse canonical OasisHumanoid armature matching skeleton.glb exact rest pivots."""
    existing = bpy.data.objects.get(name)
    if existing is not None and existing.type == "ARMATURE":
        organize_rig_bone_collections(existing, context_mode=context_mode)
        return existing

    purge_orphan_datablocks()
    skel = glb_io.load_skeleton_info(skeleton_glb_path)
    arm_data = bpy.data.armatures.new(name)
    arm_data.name = name
    arm_obj = bpy.data.objects.new(name, arm_data)
    arm_obj.name = name
    context.scene.collection.objects.link(arm_obj)
    context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)

    safe_mode_set(context, "EDIT", arm_obj)
    arm_obj.select_set(True)
    edit_bones: dict[str, Any] = {}
    for bone in skel["bones"]:
        bn = bone["name"]
        eb = arm_data.edit_bones.new(bn)
        eb.head = gltf_to_bl_vec(bone["world_pos"])
        eb.tail = eb.head + Vector((0.0, 0.0, 0.06))
        eb.roll = 0.0
        pname = bone.get("parent")
        if pname and pname in edit_bones:
            eb.parent = edit_bones[pname]
        edit_bones[bn] = eb
    apply_edit_bones_ik_layout(arm_data.edit_bones)
    safe_mode_set(context, "OBJECT", arm_obj)

    arm_obj.show_in_front = True
    arm_obj["oasis_skeleton_path"] = str(skeleton_glb_path)
    arm_obj["oasis_rig_morph_sig"] = "{}"
    arm_obj["oasis_rig_morph_weights_json"] = "{}"
    organize_rig_bone_collections(arm_obj, context_mode=context_mode)
    return arm_obj


def read_glb_attachment_meta(glb_path: Path) -> dict[str, Any] | None:
    """Read glTF extras.oasis_attachment metadata (with flat extras.attach_socket fallback)."""
    gltf, _ = glb_io.parse_glb(Path(glb_path).read_bytes())
    top = gltf.get("extras") or {}
    att = top.get("oasis_attachment")
    if isinstance(att, dict) and str(att.get("attach_socket") or "").strip():
        return dict(att)
    flat_sock = str(top.get("attach_socket") or "").strip()
    if flat_sock:
        out: dict[str, Any] = {"attach_socket": flat_sock}
        if top.get("physics_mode"):
            out["physics_mode"] = str(top["physics_mode"])
        if isinstance(top.get("use_skin_pigment"), bool):
            out["use_skin_pigment"] = bool(top["use_skin_pigment"])
        return out
    return None


def resolve_socket_bl_matrix(
    skeleton_glb_path: Path,
    socket_name: str,
    female_weight: float = 0.0,
) -> tuple[str, Any]:
    """Compute (parent_bone, 4x4 Blender-space Matrix) for a logical socket at given female morph weight."""
    from mathutils import Euler, Matrix

    skel = glb_io.load_skeleton_info(skeleton_glb_path)
    sockets = (skel.get("extras") or {}).get("sockets") or {}
    canon = SOCKET_NAME_ALIASES.get(socket_name.strip(), socket_name.strip())
    sock = sockets.get(canon) or sockets.get(socket_name)
    if not isinstance(sock, dict):
        return ("Pelvis", Matrix.Identity(4))

    parent_bone = str(sock.get("parent_bone") or "Pelvis")
    wf = max(0.0, min(1.0, float(female_weight)))
    f_deltas = ((skel.get("extras") or {}).get("morph_bone_deltas") or {}).get("female") or {}

    world_gltf: dict[str, Vector] = {}
    for b in skel["bones"]:
        bn = b["name"]
        loc = Vector(tuple(float(c) for c in b["rest_pos"]))
        if wf > 1e-6 and bn in f_deltas:
            fd = f_deltas[bn]
            loc += Vector((float(fd[0]) * wf, float(fd[1]) * wf, float(fd[2]) * wf))
        pn = b.get("parent")
        world_gltf[bn] = (world_gltf[pn] + loc) if (pn and pn in world_gltf) else loc

    p_gltf = world_gltf.get(parent_bone, Vector((0.0, 0.0, 0.0)))
    lpos = sock.get("local_pos") or [0.0, 0.0, 0.0]
    sock_world_gltf = p_gltf + Vector((float(lpos[0]), float(lpos[1]), float(lpos[2])))
    eu = sock.get("local_euler_deg") or [0.0, 0.0, 0.0]
    rot_gltf = Euler(
        (math.radians(float(eu[0])), math.radians(float(eu[1])), math.radians(float(eu[2]))),
        "XYZ",
    ).to_matrix().to_4x4()
    c_mat = Matrix(((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
    rot_bl = c_mat @ rot_gltf @ c_mat.inverted()
    pos_bl = gltf_to_bl_vec((sock_world_gltf.x, sock_world_gltf.y, sock_world_gltf.z))
    mat_bl = Matrix.Translation(pos_bl) @ rot_bl
    return (parent_bone, mat_bl)


def _remove_gltf_helper_objects(added: list[bpy.types.Object]) -> None:
    for obj in list(added):
        if obj.name not in bpy.data.objects:
            continue
        is_helper = any(c.name == "glTF_not_exported" for c in obj.users_collection) or (
            obj.type == "MESH" and obj.name.startswith("Icosphere")
        )
        if is_helper:
            bpy.data.objects.remove(obj, do_unlink=True)


def import_socket_attachment_to_rig(
    context: bpy.types.Context,
    glb_path: Path,
    arm_obj: bpy.types.Object,
    skeleton_glb_path: Path,
    *,
    female_weight: float = 0.0,
    name_prefix: str = "",
    default_socket: str | None = None,
) -> dict[str, Any]:
    """Import a self-contained socket attachment (0..N local bones) and mount it to an OasisHumanoid socket."""
    meta = read_glb_attachment_meta(glb_path) or {}
    attach_socket = str(meta.get("attach_socket") or default_socket or "pelvis_mount")
    physics_mode = str(meta.get("physics_mode") or "none")
    parent_bone, mat_sock_bl = resolve_socket_bl_matrix(skeleton_glb_path, attach_socket, female_weight)

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb_path), disable_bone_shape=True, merge_vertices=False)
    added = [o for o in bpy.data.objects if o not in before]
    _remove_gltf_helper_objects(added)

    meshes = [o for o in added if o.name in bpy.data.objects and o.type == "MESH"]
    local_arms = [o for o in added if o.name in bpy.data.objects and o.type == "ARMATURE" and o != arm_obj]
    if not meshes:
        return {"mesh": None, "local_arm": None, "attach_socket": attach_socket, "physics_mode": physics_mode}

    mesh_obj = meshes[0]
    local_arm = local_arms[0] if local_arms else None
    clean_mesh_name = _canonical_prefixed_name(mesh_obj.name, name_prefix)
    mesh_obj.name = clean_mesh_name
    if mesh_obj.data is not None:
        mesh_obj.data.name = clean_mesh_name
    if local_arm is not None:
        clean_arm_name = _canonical_prefixed_name(local_arm.name, name_prefix)
        local_arm.name = clean_arm_name
        if local_arm.data is not None:
            local_arm.data.name = clean_arm_name
        local_arm.show_in_front = True

    mount_target = local_arm or mesh_obj
    # Bone-parent strictly preserving socket matrix relative to parent_bone in REST pose
    prev_pose_pos = getattr(arm_obj.data, "pose_position", "POSE")
    prev_scale = arm_obj.scale.copy()
    arm_obj.data.pose_position = "REST"
    arm_obj.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    mount_target.parent = arm_obj
    mount_target.parent_type = "BONE"
    if parent_bone in arm_obj.data.bones:
        mount_target.parent_bone = parent_bone
    mount_target.matrix_parent_inverse.identity()
    mount_target.location = (0.0, 0.0, 0.0)
    mount_target.rotation_euler = (0.0, 0.0, 0.0)
    mount_target.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    bone_tail_world = mount_target.matrix_world.copy()
    mount_target.matrix_parent_inverse = bone_tail_world.inverted()
    mount_target.matrix_world = arm_obj.matrix_world @ mat_sock_bl
    arm_obj.data.pose_position = prev_pose_pos
    arm_obj.scale = prev_scale
    context.view_layer.update()

    # Clean stray empty roots
    for obj in added:
        if obj.name in bpy.data.objects and obj.type == "EMPTY" and not obj.children:
            bpy.data.objects.remove(obj, do_unlink=True)

    mesh_obj["oasis_attach_socket"] = attach_socket
    mesh_obj["oasis_physics_mode"] = physics_mode
    mesh_obj["oasis_use_skin_pigment"] = bool(meta.get("use_skin_pigment", False))
    mesh_obj["oasis_local_armature"] = local_arm.name if local_arm is not None else ""
    if local_arm is not None:
        local_arm["oasis_attach_socket"] = attach_socket
        local_arm["oasis_parent_bone"] = parent_bone

    return {
        "mesh": mesh_obj,
        "local_arm": local_arm,
        "attach_socket": attach_socket,
        "physics_mode": physics_mode,
        "parent_bone": parent_bone,
    }


def update_socket_attachment_mounts(
    context: bpy.types.Context,
    arm_obj: bpy.types.Object,
    skeleton_glb_path: Path,
    female_weight: float,
) -> None:
    """Re-align mounted socket attachment world transforms when female morph changes bone pivots."""
    if arm_obj is None:
        return
    prev_pose_pos = getattr(arm_obj.data, "pose_position", "POSE")
    prev_scale = arm_obj.scale.copy()
    arm_obj.data.pose_position = "REST"
    arm_obj.scale = (1.0, 1.0, 1.0)
    context.view_layer.update()
    seen_targets: set[str] = set()
    for obj in list(bpy.data.objects):
        if obj.type != "MESH" or not obj.get("oasis_attach_socket"):
            continue
        sock_name = str(obj["oasis_attach_socket"])
        local_arm_nm = str(obj.get("oasis_local_armature") or "")
        mount_target = bpy.data.objects.get(local_arm_nm) if local_arm_nm else obj
        if mount_target is None or mount_target.name in seen_targets:
            continue
        seen_targets.add(mount_target.name)
        parent_bone, mat_sock_bl = resolve_socket_bl_matrix(skeleton_glb_path, sock_name, female_weight)
        if mount_target.parent != arm_obj or mount_target.parent_type != "BONE":
            mount_target.parent = arm_obj
            mount_target.parent_type = "BONE"
        if parent_bone in arm_obj.data.bones:
            mount_target.parent_bone = parent_bone
        mount_target.matrix_parent_inverse.identity()
        mount_target.location = (0.0, 0.0, 0.0)
        mount_target.rotation_euler = (0.0, 0.0, 0.0)
        mount_target.scale = (1.0, 1.0, 1.0)
        context.view_layer.update()
        bone_tail_world = mount_target.matrix_world.copy()
        mount_target.matrix_parent_inverse = bone_tail_world.inverted()
        mount_target.matrix_world = arm_obj.matrix_world @ mat_sock_bl
    arm_obj.data.pose_position = prev_pose_pos
    arm_obj.scale = prev_scale
    context.view_layer.update()


def _reset_object_transform_identity(obj: bpy.types.Object) -> None:
    """Reset parent and all rotation/translation/scale channels regardless of rotation_mode."""
    obj.parent = None
    obj.matrix_parent_inverse.identity()
    obj.rotation_mode = "XYZ"
    obj.location = (0.0, 0.0, 0.0)
    obj.rotation_euler = (0.0, 0.0, 0.0)
    obj.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    obj.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
    obj.scale = (1.0, 1.0, 1.0)


def export_socket_attachment_to_glb(
    context: bpy.types.Context,
    mesh_obj: bpy.types.Object,
    local_arm_obj: bpy.types.Object | None,
    out_glb_path: Path,
    *,
    attach_socket: str,
    physics_mode: str = "none",
    use_skin_pigment: bool = False,
    export_morph: bool = True,
    cloth_sim: dict[str, Any] | None = None,
    extra_root_meta: dict[str, Any] | None = None,
) -> Path:
    """Export a self-contained socket attachment at (0,0,0) from temp copies (never mutating live scene)."""
    if len(mesh_obj.data.vertices) == 0 or len(mesh_obj.data.polygons) == 0:
        raise ValueError(f"Refusing to export empty socket attachment '{mesh_obj.name}'")
    if local_arm_obj is not None:
        if local_arm_obj.name == "OasisHumanoid":
            raise ValueError("Refusing to export shared OasisHumanoid armature inside socket attachment GLB")
        bad_arm = [b.name for b in local_arm_obj.data.bones if _is_forbidden_humanoid_bone(b.name)]
        if bad_arm:
            raise ValueError(f"Socket attachment local armature contains humanoid skeleton bones: {bad_arm}")

    out_glb_path.parent.mkdir(parents=True, exist_ok=True)
    prev_active = context.view_layer.objects.active
    prev_mode = getattr(prev_active, "mode", "OBJECT") if prev_active is not None else "OBJECT"
    prev_sel = [o for o in context.selected_objects]
    safe_mode_set(context, "OBJECT", mesh_obj)

    tmp_mesh = mesh_obj.copy()
    tmp_mesh_data = mesh_obj.data.copy()
    tmp_mesh.data = tmp_mesh_data
    context.scene.collection.objects.link(tmp_mesh)

    tmp_arm = None
    tmp_arm_data = None
    if local_arm_obj is not None:
        tmp_arm = local_arm_obj.copy()
        tmp_arm_data = local_arm_obj.data.copy()
        tmp_arm.data = tmp_arm_data
        context.scene.collection.objects.link(tmp_arm)
        tmp_arm.hide_viewport = False
        try:
            tmp_arm.hide_set(False)
        except Exception:
            pass
        tmp_arm.data.pose_position = "REST"
        if tmp_arm.animation_data is not None:
            tmp_arm.animation_data.action = None
            tmp_arm.animation_data.use_nla = False
        for pb in tmp_arm.pose.bones:
            pb.location = (0.0, 0.0, 0.0)
            pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
            pb.rotation_euler = (0.0, 0.0, 0.0)
            pb.scale = (1.0, 1.0, 1.0)
        _reset_object_transform_identity(tmp_arm)

    tmp_mesh.hide_viewport = False
    try:
        tmp_mesh.hide_set(False)
    except Exception:
        pass
    kb = getattr(tmp_mesh_data, "shape_keys", None)
    if kb:
        for k in kb.key_blocks:
            if k.name != "Basis":
                k.value = 0.0

    try:
        _reset_object_transform_identity(tmp_mesh)
        if tmp_arm is not None:
            tmp_mesh.parent = tmp_arm
            tmp_mesh.parent_type = "OBJECT"
            tmp_mesh.matrix_parent_inverse.identity()
            ensure_armature_binding(tmp_mesh, tmp_arm, set_parent=True)
        context.view_layer.update()

        deselect_all_objects(context)
        if tmp_arm is not None:
            tmp_arm.select_set(True)
            if not tmp_arm.select_get():
                raise RuntimeError(f"Failed to select temp armature '{tmp_arm.name}' for glTF export")
        tmp_mesh.select_set(True)
        context.view_layer.objects.active = tmp_mesh
        bpy.ops.export_scene.gltf(
            filepath=str(out_glb_path),
            export_format="GLB",
            use_selection=True,
            export_apply=False,
            export_texcoords=True,
            export_normals=True,
            export_tangents=False,
            export_materials="EXPORT",
            export_image_format="AUTO",
            export_skins=bool(tmp_arm is not None),
            export_all_influences=False,
            export_def_bones=False,
            export_morph=export_morph,
            export_morph_normal=export_morph,
            export_animations=False,
        )
    finally:
        safe_mode_set(context, "OBJECT", tmp_mesh)
        if tmp_mesh.name in bpy.data.objects:
            bpy.data.objects.remove(tmp_mesh, do_unlink=True)
        if tmp_arm is not None and tmp_arm.name in bpy.data.objects:
            bpy.data.objects.remove(tmp_arm, do_unlink=True)
        if tmp_mesh_data.users == 0:
            bpy.data.meshes.remove(tmp_mesh_data)
        if tmp_arm_data is not None and tmp_arm_data.users == 0:
            bpy.data.armatures.remove(tmp_arm_data)
        deselect_all_objects(context)
        for o in prev_sel:
            if o.name in bpy.data.objects:
                o.select_set(True)
        if prev_active is not None and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active
            if prev_mode != "OBJECT":
                safe_mode_set(context, prev_mode, prev_active)
        else:
            context.view_layer.objects.active = None
        context.view_layer.update()

    # Strip any glTF_not_exported / Icosphere helpers & stamp extras.oasis_attachment
    gltf, bb = glb_io.parse_glb(out_glb_path.read_bytes())
    nodes = gltf.get("nodes") or []
    if local_arm_obj is not None and not (gltf.get("skins") or []):
        raise ValueError(f"Socket attachment '{out_glb_path.name}' exported without skins[]")
    if local_arm_obj is not None:
        for prim in (gltf.get("meshes") or [{}])[0].get("primitives") or []:
            attrs = prim.get("attributes") or {}
            if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
                raise ValueError(f"Socket attachment '{out_glb_path.name}' lacks JOINTS_0/WEIGHTS_0")
    for skin in gltf.get("skins") or []:
        bad_joints = [
            str(nodes[ji].get("name") or "")
            for ji in (skin.get("joints") or [])
            if 0 <= ji < len(nodes) and _is_forbidden_humanoid_bone(str(nodes[ji].get("name") or ""))
        ]
        if bad_joints:
            raise ValueError(f"Exported socket attachment GLB contains humanoid skeleton joints: {bad_joints}")
    keep_scene_nodes = [
        ni for ni in (gltf.get("scenes", [{}])[0].get("nodes") or [])
        if 0 <= ni < len(nodes) and not str(nodes[ni].get("name") or "").startswith(("Icosphere", "glTF_not_exported"))
    ]
    if gltf.get("scenes"):
        gltf["scenes"][0]["nodes"] = keep_scene_nodes
    # Strip tiny floating-point noise on near-identity node rotation/scale for clean sub-rig transforms
    for skin in gltf.get("skins") or []:
        for ji in skin.get("joints") or []:
            if not (0 <= ji < len(nodes)):
                continue
            nd = nodes[ji]
            rot = nd.get("rotation")
            if isinstance(rot, list) and len(rot) == 4:
                if max(abs(float(rot[0])), abs(float(rot[1])), abs(float(rot[2])), abs(abs(float(rot[3])) - 1.0)) < 1e-4:
                    nd.pop("rotation", None)
            scl = nd.get("scale")
            if isinstance(scl, list) and len(scl) == 3:
                if max(abs(float(c) - 1.0) for c in scl) < 1e-4:
                    nd.pop("scale", None)
    extras = dict(gltf.get("extras") or {})
    extras["attach_socket"] = attach_socket
    extras["use_skin_pigment"] = bool(use_skin_pigment)
    extras["oasis_attachment"] = {
        "attach_socket": attach_socket,
        "physics_mode": physics_mode,
        "use_skin_pigment": bool(use_skin_pigment),
    }
    if cloth_sim is not None:
        extras["cloth_sim"] = dict(cloth_sim)
    if extra_root_meta:
        extras.update(dict(extra_root_meta))
    gltf["extras"] = extras
    if use_skin_pigment:
        for mesh_d in gltf.get("meshes") or []:
            me = dict(mesh_d.get("extras") or {})
            me["use_skin_pigment"] = True
            mesh_d["extras"] = me
        for mat_d in gltf.get("materials") or []:
            ma = dict(mat_d.get("extras") or {})
            ma["use_skin_pigment"] = True
            mat_d["extras"] = ma
    out_glb_path.write_bytes(glb_io.pack_glb(gltf, bb))
    return out_glb_path


def bake_and_export_socket_attachment(
    context: bpy.types.Context,
    mesh_obj: bpy.types.Object,
    local_arm: bpy.types.Object | None,
    arm_obj: bpy.types.Object | None,
    skeleton_glb_path: Path,
    out_glb_path: Path,
    *,
    attach_socket: str = "head_mount",
    physics_mode: str = "hair_chain",
    use_skin_pigment: bool = False,
    female_weight: float = 0.0,
) -> Path:
    """Bake object/sculpt edits on temporary copies into socket-local space & export idempotently."""
    import bmesh

    prev_active = context.view_layer.objects.active
    prev_mode = getattr(prev_active, "mode", "OBJECT") if prev_active is not None else "OBJECT"
    prev_sel = [o for o in context.selected_objects]
    safe_mode_set(context, "OBJECT", mesh_obj)

    if arm_obj is not None:
        prev_pose_pos = getattr(arm_obj.data, "pose_position", "POSE")
        prev_arm_scl = arm_obj.scale.copy()
        arm_obj.data.pose_position = "REST"
        arm_obj.scale = (1.0, 1.0, 1.0)
        context.view_layer.update()
        _, mat_sock_bl = resolve_socket_bl_matrix(skeleton_glb_path, attach_socket, female_weight)
        m_socket_world = arm_obj.matrix_world @ mat_sock_bl
    else:
        prev_pose_pos = None
        prev_arm_scl = None
        m_socket_world = Matrix.Identity(4)

    tmp_mesh = None
    tmp_mesh_data = None
    tmp_arm = None
    tmp_arm_data = None
    try:
        m_mesh_to_sock = m_socket_world.inverted() @ mesh_obj.matrix_world

        tmp_mesh = mesh_obj.copy()
        tmp_mesh_data = mesh_obj.data.copy()
        tmp_mesh.data = tmp_mesh_data
        context.scene.collection.objects.link(tmp_mesh)
        _reset_object_transform_identity(tmp_mesh)
        if getattr(tmp_mesh_data, "shape_keys", None):
            tmp_mesh.shape_key_clear(from_mix=True)

        is_rel_moved = any(
            abs(m_mesh_to_sock[r][c] - (1.0 if r == c else 0.0)) > 1e-6
            for r in range(4)
            for c in range(4)
        )
        if is_rel_moved:
            tmp_mesh_data.transform(m_mesh_to_sock)
            if m_mesh_to_sock.determinant() < 0.0:
                bm = bmesh.new()
                bm.from_mesh(tmp_mesh_data)
                bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
                bm.to_mesh(tmp_mesh_data)
                bm.free()
            tmp_mesh_data.update()

        if local_arm is not None:
            tmp_arm = local_arm.copy()
            tmp_arm_data = local_arm.data.copy()
            tmp_arm.data = tmp_arm_data
            context.scene.collection.objects.link(tmp_arm)
            _reset_object_transform_identity(tmp_arm)

            safe_mode_set(context, "EDIT", tmp_arm)
            for eb in tmp_arm_data.edit_bones:
                if eb.parent is None and eb.head.length < 1e-4:
                    eb_len = max(0.06, (eb.tail - eb.head).length)
                    eb.head = Vector((0.0, 0.0, 0.0))
                    eb.tail = Vector((0.0, 0.0, eb_len))
                    eb.roll = 0.0
                else:
                    new_h = m_mesh_to_sock @ eb.head
                    new_t = m_mesh_to_sock @ eb.tail
                    if (new_t - new_h).length < 1e-4:
                        new_t = new_h + Vector((0.0, 0.0, 0.05))
                    eb.head = new_h
                    eb.tail = new_t
            safe_mode_set(context, "OBJECT", tmp_arm)
            ensure_armature_binding(tmp_mesh, tmp_arm, set_parent=True)

        # Export strictly from temporary objects at (0,0,0) -> recomputes exact inverseBindMatrices
        export_socket_attachment_to_glb(
            context,
            tmp_mesh,
            tmp_arm,
            out_glb_path,
            attach_socket=attach_socket,
            physics_mode=physics_mode,
            use_skin_pigment=use_skin_pigment,
            export_morph=False,
            cloth_sim=None,
        )
    finally:
        safe_mode_set(context, "OBJECT", tmp_mesh or mesh_obj)
        if tmp_mesh is not None and tmp_mesh.name in bpy.data.objects:
            bpy.data.objects.remove(tmp_mesh, do_unlink=True)
        if tmp_arm is not None and tmp_arm.name in bpy.data.objects:
            bpy.data.objects.remove(tmp_arm, do_unlink=True)
        if tmp_mesh_data is not None and tmp_mesh_data.users == 0:
            bpy.data.meshes.remove(tmp_mesh_data)
        if tmp_arm_data is not None and tmp_arm_data.users == 0:
            bpy.data.armatures.remove(tmp_arm_data)
        if arm_obj is not None:
            if prev_pose_pos is not None:
                arm_obj.data.pose_position = prev_pose_pos
            if prev_arm_scl is not None:
                arm_obj.scale = prev_arm_scl
        deselect_all_objects(context)
        for o in prev_sel:
            if o.name in bpy.data.objects:
                o.select_set(True)
        if prev_active is not None and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active
            if prev_mode != "OBJECT":
                safe_mode_set(context, prev_mode, prev_active)
        else:
            context.view_layer.objects.active = None
        context.view_layer.update()
    return out_glb_path


def import_skinned_glb_to_rig(
    context: bpy.types.Context,
    glb_path: Path,
    arm_obj: bpy.types.Object,
    bone_names: list[str] | None = None,
    *,
    collection: bpy.types.Collection | None = None,
    name_prefix: str = "",
    is_reference_body: bool = False,
) -> list[bpy.types.Object]:
    """Import a GLB mesh, re-bind its Armature modifier to shared OasisHumanoid, and clean duplicate armatures."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb_path), disable_bone_shape=True, merge_vertices=False)
    added = [o for o in bpy.data.objects if o not in before]

    imported_meshes: list[bpy.types.Object] = []
    temp_arms: list[bpy.types.Object] = []
    temp_helpers: list[bpy.types.Object] = []
    for obj in added:
        if any(c.name == "glTF_not_exported" for c in obj.users_collection) or (
            obj.type == "MESH" and obj.name.startswith("Icosphere")
        ):
            temp_helpers.append(obj)
        elif obj.type == "ARMATURE":
            temp_arms.append(obj)
        elif obj.type == "MESH":
            imported_meshes.append(obj)

    target_col = collection or context.scene.collection
    for obj in imported_meshes:
        # Preserve world transform before unparenting from temporary imported armature
        mw = obj.matrix_world.copy()
        obj.parent = None
        obj.matrix_world = mw

        clean_name = _canonical_prefixed_name(obj.name, name_prefix)
        obj.name = clean_name
        if obj.data is not None:
            obj.data.name = clean_name
        if collection is not None:
            for c in list(obj.users_collection):
                c.objects.unlink(obj)
            target_col.objects.link(obj)

        for mod in list(obj.modifiers):
            if mod.type == "ARMATURE":
                obj.modifiers.remove(mod)
        mod = obj.modifiers.new("Armature", "ARMATURE")
        mod.object = arm_obj
        obj.parent = arm_obj
        obj.matrix_parent_inverse.identity()

        if is_reference_body:
            obj["oasis_reference_body"] = True
            obj.hide_select = False

    temp_empties = [o for o in added if o.type == "EMPTY" and o not in temp_helpers]
    for obj in temp_helpers:
        if obj.name in bpy.data.objects:
            bpy.data.objects.remove(obj, do_unlink=True)
    for ta in temp_arms:
        if ta != arm_obj:
            bpy.data.objects.remove(ta, do_unlink=True)
    # Remove any stray empty roots created by glTF import
    for obj in temp_empties:
        if obj.name in bpy.data.objects and not obj.children:
            bpy.data.objects.remove(obj, do_unlink=True)
    purge_orphan_datablocks()

    return imported_meshes


def oasis_local_to_pose_basis(
    arm_obj: bpy.types.Object,
    bone_name: str,
    rot_quat_xyzw: tuple[float, float, float, float],
    pos_offset_xyz: list[float] | tuple[float, float, float] = (0.0, 0.0, 0.0),
    *,
    basis_map: dict[str, Any] | None = None,
) -> tuple[Quaternion, Vector]:
    """Convert glTF local rotation (XYZW) & translation delta to exact Blender PoseBone.matrix_basis."""
    qx, qy, qz, qw = [float(c) for c in rot_quat_xyzw]
    q = Quaternion((qw, qx, qy, qz))
    if q.magnitude > 1e-8:
        q.normalize()
    else:
        q = Quaternion((1.0, 0.0, 0.0, 0.0))
    off = Vector((float(pos_offset_xyz[0]), float(pos_offset_xyz[1]), float(pos_offset_xyz[2])))

    if basis_map is None:
        return q, off

    rest_pos = basis_map["rest_pos"]
    m_rel_anim = Matrix.Translation(rest_pos + off) @ q.to_matrix().to_4x4()
    m_basis = basis_map["B"] @ basis_map["rel_rest_inv"] @ m_rel_anim @ basis_map["B_inv"]
    loc_bl, rot_bl, _ = m_basis.decompose()
    return rot_bl.normalized(), loc_bl


def pose_basis_to_oasis_local(
    pb: bpy.types.PoseBone,
    basis_map: dict[str, Any],
) -> tuple[tuple[float, float, float, float], tuple[float, float, float]]:
    """Exact inverse of oasis_local_to_pose_basis: map Blender PoseBone back to canonical glTF local (quat, pos)."""
    q_bl = (
        pb.rotation_quaternion.normalized()
        if pb.rotation_mode == "QUATERNION"
        else pb.rotation_euler.to_quaternion().normalized()
    )
    m_basis = Matrix.Translation(pb.location.copy()) @ q_bl.to_matrix().to_4x4()
    m_rel_anim = basis_map["rel_rest"] @ basis_map["B_inv"] @ m_basis @ basis_map["B"]
    loc_anim, rot_anim, _ = m_rel_anim.decompose()
    rot_anim.normalize()
    pos_offset = loc_anim - basis_map["rest_pos"]
    canon_anim_pos = basis_map["canon_pos"] + pos_offset
    return (
        (float(rot_anim.x), float(rot_anim.y), float(rot_anim.z), float(rot_anim.w)),
        (float(canon_anim_pos.x), float(canon_anim_pos.y), float(canon_anim_pos.z)),
    )


def export_mesh_object_to_glb(
    context: bpy.types.Context,
    mesh_obj: bpy.types.Object,
    arm_obj: bpy.types.Object | None,
    out_glb_path: Path,
    skeleton_glb_path: Path | None = None,
    *,
    export_morph: bool = True,
) -> Path:
    """Export a single mesh (+ optional OasisHumanoid skinning & morphs) and canonicalize to skeleton.glb."""
    if len(mesh_obj.data.vertices) == 0 or len(mesh_obj.data.polygons) == 0:
        raise ValueError(f"Refusing to export empty mesh '{mesh_obj.name}'")
    if arm_obj is not None and len(mesh_obj.vertex_groups) == 0:
        raise ValueError(f"Refusing to export '{mesh_obj.name}' with OasisHumanoid: 0 vertex groups")

    out_glb_path.parent.mkdir(parents=True, exist_ok=True)
    ensure_object_mode(context, mesh_obj)
    prev_active = context.view_layer.objects.active
    prev_sel = [o for o in context.selected_objects]

    # Reset live shape key values to 0.0 before glTF export so Basis exports cleanly
    saved_sk_vals: dict[str, float] = {}
    kb = getattr(mesh_obj.data, "shape_keys", None)
    if kb:
        for k in kb.key_blocks:
            if k.name != "Basis":
                saved_sk_vals[k.name] = float(k.value)
                k.value = 0.0
    pose_backup = reset_armature_to_rest_pose(context, arm_obj) if arm_obj is not None else None
    saved_morph_weights: dict[str, float] = {}
    if arm_obj is not None and skeleton_glb_path is not None and skeleton_glb_path.is_file():
        try:
            saved_morph_weights = json.loads(str(arm_obj.get("oasis_rig_morph_weights_json") or "{}"))
        except Exception:
            saved_morph_weights = {}
        sync_armature_rest_for_morphs(context, arm_obj, skeleton_glb_path, {})
    vis_saved = _save_and_unhide_for_export(context, [mesh_obj, arm_obj])
    if arm_obj is not None:
        ensure_armature_binding(mesh_obj, arm_obj, set_parent=True)
    context.view_layer.update()

    try:
        deselect_all_objects(context)
        if arm_obj is not None:
            arm_obj.select_set(True)
            if not arm_obj.select_get():
                raise RuntimeError(f"Failed to select armature '{arm_obj.name}' for glTF export")
        mesh_obj.select_set(True)
        if not mesh_obj.select_get():
            raise RuntimeError(f"Failed to select mesh '{mesh_obj.name}' for glTF export")
        context.view_layer.objects.active = mesh_obj
        bpy.ops.export_scene.gltf(
            filepath=str(out_glb_path),
            export_format="GLB",
            use_selection=True,
            export_apply=False,
            export_texcoords=True,
            export_normals=True,
            export_tangents=False,
            export_materials="EXPORT",
            export_image_format="AUTO",
            export_skins=bool(arm_obj is not None),
            export_all_influences=False,
            export_def_bones=False,
            export_morph=export_morph,
            export_morph_normal=export_morph,
            export_animations=False,
        )
    finally:
        if arm_obj is not None and skeleton_glb_path is not None and skeleton_glb_path.is_file() and saved_morph_weights:
            sync_armature_rest_for_morphs(context, arm_obj, skeleton_glb_path, saved_morph_weights)
        if pose_backup is not None and arm_obj is not None:
            restore_armature_pose_state(context, arm_obj, pose_backup)
        _restore_export_visibility(vis_saved)
        if kb:
            for kname, kval in saved_sk_vals.items():
                if kname in kb.key_blocks:
                    kb.key_blocks[kname].value = kval
        deselect_all_objects(context)
        for o in prev_sel:
            if o.name in bpy.data.objects:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active
        context.view_layer.update()

    if arm_obj is not None and skeleton_glb_path is not None and skeleton_glb_path.is_file():
        glb_io.canonicalize_skinned_glb_to_skeleton(out_glb_path, skeleton_glb_path, require_skin=True)
    return out_glb_path
