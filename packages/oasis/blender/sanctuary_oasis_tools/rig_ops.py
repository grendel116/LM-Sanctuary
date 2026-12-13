"""Rig and actor GLB mesh import operators for OasisHumanoid."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
import bpy  # type: ignore[import-not-found]
from mathutils import Euler, Matrix, Quaternion, Vector  # type: ignore[import-not-found]

from . import oasis_io

RIG_NAME = "OasisHumanoid"

# Basis change C: Oasis Y-up (x, y, z) -> Blender Z-up (x, -z, y) (proper +90 deg X rotation)
OASIS_TO_BLENDER_MAT = Matrix((
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, -1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))
BLENDER_TO_OASIS_MAT = Matrix((
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 1.0, 0.0),
    (0.0, -1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))

HELD_ITEM_BONES = frozenset({
    "WeaponHand.R",
    "WeaponHand.L",
    "EquipNode.R",
    "EquipNode.L",
    "ShieldNode.L",
})

# Primary anatomical continuation child when a bone branches (Pelvis/Chest/Forearm/Hand)
_CONTINUATION_CHILD = {
    "Pelvis": "Spine0",
    "Spine0": "Spine1",
    "Spine1": "Chest",
    "Chest": "Neck",
    "Neck": "Head",
    "Clavicle.L": "UpperArm.L",
    "UpperArm.L": "Forearm.L",
    "Forearm.L": "Hand.L",
    "Clavicle.R": "UpperArm.R",
    "UpperArm.R": "Forearm.R",
    "Forearm.R": "Hand.R",
    "Thigh.L": "Calf.L",
    "Calf.L": "Foot.L",
    "Thigh.R": "Calf.R",
    "Calf.R": "Foot.R",
}

# Branch roots where `use_connect` stays False so Auto-IK stops cleanly at hips, spine base, shoulders, and chain roots
_IK_CHAIN_ROOTS = frozenset({
    "Root",
    "Pelvis",
    "Spine0",
    "Clavicle.L",
    "Clavicle.R",
    "Thigh.L",
    "Thigh.R",
    "WingRoot.L",
    "WingRoot.R",
    "Breast.L",
    "Breast.R",
    "Glute.L",
    "Glute.R",
    "Belly",
    "ThighSoft.L",
    "ThighSoft.R",
    "Scrotum",
    "Anatomy.1",
    "HairFront.L.1",
    "HairFront.R.1",
    "HairSide.L.1",
    "HairSide.R.1",
    "HairBack.1",
    "ClothFront.L.1",
    "ClothFront.R.1",
    "ClothBack.L.1",
    "ClothBack.R.1",
})

_SOFTBODY_PREFIXES = (
    "Breast",
    "Glute",
    "Belly",
    "ThighSoft",
    "Scrotum",
    "Anatomy",
)

BONE_COLLECTION_ORDER = (
    "Core Rig",
    "Softbody",
    "Hair",
    "Wings",
    "Cloth",
    "Attach / Equip",
)

VISIBLE_COLLECTIONS_BY_MODE: dict[str, set[str]] = {
    "base_body": {"Core Rig"},
    "actor": {"Core Rig"},
    "clothing": {"Core Rig", "Cloth"},
    "wings": {"Core Rig", "Wings"},
    "hair": {"Core Rig", "Hair"},
    "animation": {"Core Rig"},
    "all": set(BONE_COLLECTION_ORDER),
}


def oasis_to_blender_pos(pos: list[float] | tuple[float, float, float]) -> Vector:
    """Convert Oasis Y-up (x, y, z) to Blender Z-up (x, -z, y)."""
    return Vector((float(pos[0]), -float(pos[2]), float(pos[1])))


def classify_bone_collection(name: str) -> str:
    """Classify an OasisHumanoid bone name into one of the 6 rig bone collections."""
    if name.startswith("Wing"):
        return "Wings"
    if name.startswith("Cloth"):
        return "Cloth"
    if name.startswith("Hair"):
        return "Hair"
    if name.startswith(_SOFTBODY_PREFIXES):
        return "Softbody"
    if name in HELD_ITEM_BONES:
        return "Attach / Equip"
    return "Core Rig"


def _is_secondary_bone(name: str) -> bool:
    return classify_bone_collection(name) != "Core Rig"


def organize_rig_bone_collections(
    arm_obj: bpy.types.Object,
    *,
    context_mode: str = "base_body",
) -> dict[str, bool]:
    """Group all OasisHumanoid bones into 6 Bone Collections with context-aware visibility."""
    arm_data = arm_obj.data
    legacy = arm_data.collections.get("Physics / Secondary")
    if legacy is not None:
        arm_data.collections.remove(legacy)

    collections: dict[str, Any] = {}
    for col_name in BONE_COLLECTION_ORDER:
        col = arm_data.collections.get(col_name) or arm_data.collections.new(col_name)
        collections[col_name] = col

    for bone in arm_data.bones:
        target = classify_bone_collection(bone.name)
        for col_name, col in collections.items():
            if col_name == target:
                col.assign(bone)
            else:
                try:
                    col.unassign(bone)
                except Exception:
                    pass

    visible_set = VISIBLE_COLLECTIONS_BY_MODE.get(context_mode, VISIBLE_COLLECTIONS_BY_MODE["base_body"])
    state: dict[str, bool] = {}
    for col_name, col in collections.items():
        vis = col_name in visible_set
        col.is_visible = vis
        state[col_name] = vis
    return state


def find_or_check_rig(context: bpy.types.Context) -> bpy.types.Object | None:
    obj = bpy.data.objects.get(RIG_NAME)
    if obj and obj.type == "ARMATURE":
        return obj
    if context.active_object and context.active_object.type == "ARMATURE":
        return context.active_object
    return None


def bone_oasis_conjugator(arm_obj: bpy.types.Object, bone_name: str) -> Matrix:
    """Return orthogonal 3x3-in-4x4 matrix S_i = Q_rest_bl[i]^T @ C mapping Oasis local delta -> Blender pose matrix_basis."""
    q_rest = arm_obj.data.bones[bone_name].matrix_local.to_3x3().to_4x4()
    return q_rest.transposed() @ OASIS_TO_BLENDER_MAT


def oasis_local_to_pose_basis(
    arm_obj: bpy.types.Object,
    bone_name: str,
    q_xyzw: tuple[float, float, float, float],
    pos_off: tuple[float, float, float] | list[float] = (0.0, 0.0, 0.0),
) -> tuple[Quaternion, Vector]:
    """Convert Oasis Y-up local bone (rot_quat xyzw, pos_offset) into Blender PoseBone (rotation_quaternion, location)."""
    s = bone_oasis_conjugator(arm_obj, bone_name)
    q_oa = Quaternion((float(q_xyzw[3]), float(q_xyzw[0]), float(q_xyzw[1]), float(q_xyzw[2]))).normalized()
    m_oa = Matrix.Translation((float(pos_off[0]), float(pos_off[1]), float(pos_off[2]))) @ q_oa.to_matrix().to_4x4()
    m_bl = s @ m_oa @ s.transposed()
    return m_bl.to_quaternion().normalized(), m_bl.to_translation()


def pose_basis_to_oasis_local(
    arm_obj: bpy.types.Object,
    pb: bpy.types.PoseBone,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float]]:
    """Convert Blender PoseBone matrix_basis into Oasis Y-up local (rot_quat xyzw, pos_offset)."""
    s = bone_oasis_conjugator(arm_obj, pb.name)
    m_oa = s.transposed() @ pb.matrix_basis @ s
    q = m_oa.to_quaternion().normalized()
    loc = m_oa.to_translation()
    return oasis_io.quat_normalize((float(q.x), float(q.y), float(q.z), float(q.w))), (
        float(loc.x),
        float(loc.y),
        float(loc.z),
    )


def apply_edit_bones_ik_layout(edit_bones: bpy.types.ArmatureEditBones) -> None:
    """Point anatomical edit_bone tails to their continuation child and connect IK chains (excluding held item bones)."""
    ebs = list(edit_bones)
    by_name = {eb.name: eb for eb in ebs}
    for eb in ebs:
        if eb.name in HELD_ITEM_BONES or eb.name == "Root":
            eb.tail = eb.head + Vector((0.0, 0.0, 0.08))
            eb.roll = 0.0
            eb.use_connect = False
            continue
        cname = _CONTINUATION_CHILD.get(eb.name)
        if cname is None:
            non_held = [ch for ch in eb.children if ch.name not in HELD_ITEM_BONES]
            if len(non_held) == 1:
                cname = non_held[0].name
        child_eb = by_name.get(cname) if cname else None
        if child_eb is not None and (child_eb.head - eb.head).length > 1e-4:
            eb.tail = child_eb.head.copy()
        elif eb.name.startswith("Hand."):
            eb.tail = eb.head + Vector((0.0, -0.01, -0.09))
        elif eb.name.startswith("Foot."):
            eb.tail = eb.head + Vector((0.0, -0.12, -0.04))
        elif eb.name == "Head":
            eb.tail = eb.head + Vector((0.0, 0.0, 0.16))
        elif eb.parent is not None and (eb.head - eb.parent.head).length > 1e-4:
            eb.tail = eb.head + (eb.head - eb.parent.head).normalized() * 0.08
        else:
            eb.tail = eb.head + Vector((0.0, 0.0, 0.08))
        eb.roll = 0.0

    for eb in ebs:
        if eb.name in HELD_ITEM_BONES or eb.name in _IK_CHAIN_ROOTS or eb.parent is None:
            eb.use_connect = False
        elif (eb.parent.tail - eb.head).length < 1e-5:
            eb.use_connect = True
        else:
            eb.use_connect = False


def compute_attach_node_parent_inverse(rig: bpy.types.Object, bone_name: str) -> Matrix:
    """Return matrix_parent_inverse so AttachNode.matrix_basis stays in Oasis Y-up coordinates regardless of bone orientation."""
    bone = rig.data.bones[bone_name]
    q_rest = bone.matrix_local.to_3x3().to_4x4()
    return Matrix.Translation((0.0, -bone.length, 0.0)) @ q_rest.transposed() @ OASIS_TO_BLENDER_MAT


def ensure_rig_mount_bones_and_ik(context: bpy.types.Context, rig: bpy.types.Object, repo_root: Path) -> bool:
    """Ensure existing .blend OasisHumanoid rigs have all skeleton.glb bones, connected IK chains, and Auto-IK enabled without altering poses."""
    skel_path = oasis_io.resolve_skeleton_path(repo_root)
    if not skel_path.is_file() or rig is None or rig.type != "ARMATURE":
        return False
    bones_def = oasis_io.parse_skeleton_yaml(skel_path)
    if not bones_def:
        return False

    needs_missing = any(str(b["name"]) not in rig.data.bones for b in bones_def)
    needs_connect = not bool(rig.data.bones.get("Hand.R") and rig.data.bones["Hand.R"].use_connect)
    held_wrong = any(bool(rig.data.bones.get(hb) and rig.data.bones[hb].use_connect) for hb in HELD_ITEM_BONES)
    if not needs_missing and not needs_connect and not held_wrong:
        if hasattr(rig.pose, "use_auto_ik"):
            rig.pose.use_auto_ik = True
        return False

    scene = context.scene
    action = rig.animation_data.action if rig.animation_data else None
    saved_frame = int(scene.frame_current)

    # Sample existing Action into rig-orientation-independent Oasis Y-up local keyframes before changing edit_bones!
    sampled_frames: list[int] = []
    sampled_oasis: dict[int, dict[str, tuple[tuple[float, float, float, float], tuple[float, float, float]]]] = {}
    bone_keyed_frames: dict[str, tuple[set[int], set[int]]] = {}
    if action is not None:
        from . import anim_ops

        fcs = anim_ops._iter_action_fcurves(action)
        all_frs: set[int] = {int(scene.frame_start), int(scene.frame_end)}
        for pb in rig.pose.bones:
            r_path = f'pose.bones["{pb.name}"].rotation_quaternion'
            e_path = f'pose.bones["{pb.name}"].rotation_euler'
            l_path = f'pose.bones["{pb.name}"].location'
            r_frs = {int(round(kp.co.x)) for fc in fcs if fc.data_path in (r_path, e_path) for kp in fc.keyframe_points}
            l_frs = {int(round(kp.co.x)) for fc in fcs if fc.data_path == l_path for kp in fc.keyframe_points}
            has_unkeyed_rot = not r_frs and (
                (pb.rotation_mode == "QUATERNION" and pb.rotation_quaternion.normalized().angle > 1e-5)
                or (pb.rotation_mode != "QUATERNION" and pb.rotation_euler.to_quaternion().normalized().angle > 1e-5)
            )
            has_unkeyed_loc = not l_frs and pb.location.length > 1e-5
            if has_unkeyed_rot:
                r_frs = {saved_frame}
            if has_unkeyed_loc:
                l_frs = {saved_frame}
            if r_frs or l_frs:
                bone_keyed_frames[pb.name] = (r_frs, l_frs, has_unkeyed_rot, has_unkeyed_loc)
                all_frs.update(r_frs)
                all_frs.update(l_frs)
        sampled_frames = sorted(all_frs)
        for fr in sampled_frames:
            scene.frame_set(fr)
            sampled_oasis[fr] = {pb.name: pose_basis_to_oasis_local(rig, pb) for pb in rig.pose.bones}
    else:
        sampled_oasis[saved_frame] = {pb.name: pose_basis_to_oasis_local(rig, pb) for pb in rig.pose.bones}

    prev_active = context.view_layer.objects.active
    prev_mode = rig.mode
    context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    world_heads: dict[str, Vector] = {}
    for b in bones_def:
        bname = str(b["name"])
        pname = b.get("parent")
        rest_local = oasis_to_blender_pos(b.get("rest_pos", [0.0, 0.0, 0.0]))
        head = world_heads[pname] + rest_local if pname and pname in world_heads else rest_local
        world_heads[bname] = head
        eb = rig.data.edit_bones.get(bname) or rig.data.edit_bones.new(bname)
        eb.head = head
        if pname and pname in rig.data.edit_bones:
            eb.parent = rig.data.edit_bones[pname]
    apply_edit_bones_ik_layout(rig.data.edit_bones)

    bpy.ops.object.mode_set(mode="POSE")
    if hasattr(rig.pose, "use_auto_ik"):
        rig.pose.use_auto_ik = True

    sec_col = rig.data.collections.get("Physics / Secondary") or rig.data.collections.new("Physics / Secondary")
    main_col = rig.data.collections.get("Core Rig") or rig.data.collections.new("Core Rig")
    for pb in rig.pose.bones:
        pb.rotation_mode = "QUATERNION"
        bone = rig.data.bones[pb.name]
        target_col = sec_col if _is_secondary_bone(pb.name) else main_col
        if pb.name not in [b.name for b in target_col.bones]:
            target_col.assign(bone)

    # Re-write fcurves in the connected bone basis so every posed frame stays 100% identical in world/mesh space
    if action is not None and bone_keyed_frames:
        from . import anim_ops

        for fc in list(anim_ops._iter_action_fcurves(action)):
            if fc.data_path.startswith('pose.bones["'):
                try:
                    action.fcurves.remove(fc)
                except Exception:
                    for layer in getattr(action, "layers", ()):
                        for strip in getattr(layer, "strips", ()):
                            for cb in getattr(strip, "channelbags", ()):
                                if fc in list(getattr(cb, "fcurves", ())):
                                    cb.fcurves.remove(fc)
        for bname, (r_frs, l_frs, unkeyed_rot, unkeyed_loc) in bone_keyed_frames.items():
            pb = rig.pose.bones.get(bname)
            if pb is None:
                continue
            pb.rotation_mode = "QUATERNION"
            prev_q: Quaternion | None = None
            for fr in sorted(r_frs | l_frs):
                q_oa, p_oa = sampled_oasis[fr][bname]
                q_bl, loc_bl = oasis_local_to_pose_basis(rig, bname, q_oa, p_oa)
                if prev_q is not None and q_bl.dot(prev_q) < 0.0:
                    q_bl = -q_bl
                prev_q = q_bl
                if fr in r_frs:
                    pb.rotation_quaternion = q_bl
                    if not unkeyed_rot:
                        pb.keyframe_insert(data_path="rotation_quaternion", frame=fr)
                if fr in l_frs and not rig.data.bones[bname].use_connect:
                    pb.location = loc_bl
                    if not unkeyed_loc:
                        pb.keyframe_insert(data_path="location", frame=fr)
        scene.frame_set(saved_frame)
    else:
        for bname, (q_oa, p_oa) in sampled_oasis[saved_frame].items():
            pb = rig.pose.bones.get(bname)
            if pb is not None:
                q_bl, loc_bl = oasis_local_to_pose_basis(rig, bname, q_oa, p_oa)
                pb.rotation_quaternion = q_bl
                if not rig.data.bones[bname].use_connect:
                    pb.location = loc_bl

    # Refresh AttachNode parent inverse if parented to a bone whose orientation/length changed
    for obj in bpy.data.objects:
        if obj.get("oasis_attach_node") and obj.parent == rig and obj.parent_type == "BONE" and obj.parent_bone in rig.data.bones:
            obj.matrix_parent_inverse = compute_attach_node_parent_inverse(rig, obj.parent_bone)

    if prev_active is not None:
        context.view_layer.objects.active = prev_active
    if prev_mode in ("OBJECT", "POSE") and context.view_layer.objects.active == rig:
        try:
            bpy.ops.object.mode_set(mode=prev_mode)
        except Exception:
            pass
    context.view_layer.update()
    return True


class SANCTUARY_OT_import_rig(bpy.types.Operator):
    """Build or refresh the OasisHumanoid Armature from core.oesm skeleton.glb"""

    bl_idname = "sanctuary.import_rig"
    bl_label = "Import Oasis Humanoid Rig"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        repo = Path(context.scene.sanctuary_repo_root)
        skel_path = oasis_io.resolve_skeleton_path(repo)
        if not skel_path.is_file():
            self.report({"ERROR"}, f"Missing skeleton.glb at {skel_path}")
            return {"CANCELLED"}

        bones = oasis_io.parse_skeleton_yaml(skel_path)
        if not bones:
            self.report({"ERROR"}, "No bones parsed from skeleton.glb")
            return {"CANCELLED"}

        # Remove existing OasisHumanoid if re-importing
        existing = bpy.data.objects.get(RIG_NAME)
        if existing is not None:
            bpy.data.objects.remove(existing, do_unlink=True)

        arm_data = bpy.data.armatures.new(RIG_NAME)
        arm_data.display_type = "OCTAHEDRAL"
        arm_obj = bpy.data.objects.new(RIG_NAME, arm_data)
        context.collection.objects.link(arm_obj)
        context.view_layer.objects.active = arm_obj
        arm_obj.select_set(True)
        context.view_layer.update()
        arm_obj.show_in_front = True

        bpy.ops.object.mode_set(mode="EDIT")
        world_heads: dict[str, Vector] = {}
        ebones: dict[str, bpy.types.EditBone] = {}
        for b in bones:
            name = str(b["name"])
            parent_name = b.get("parent")
            rest_local = oasis_to_blender_pos(b.get("rest_pos", [0.0, 0.0, 0.0]))
            head = world_heads[parent_name] + rest_local if parent_name else rest_local
            world_heads[name] = head

            eb = arm_data.edit_bones.new(name)
            eb.head = head
            eb.tail = head + Vector((0.0, 0.0, 0.08))
            eb.roll = 0.0
            eb.use_connect = False
            if parent_name and parent_name in ebones:
                eb.parent = ebones[parent_name]
            ebones[name] = eb

        apply_edit_bones_ik_layout(arm_data.edit_bones)

        bpy.ops.object.mode_set(mode="POSE")
        if hasattr(arm_obj.pose, "use_auto_ik"):
            arm_obj.pose.use_auto_ik = True
        for pb in arm_obj.pose.bones:
            pb.rotation_mode = "QUATERNION"

        organize_rig_bone_collections(arm_obj, context_mode="base_body")

        bpy.ops.object.mode_set(mode="OBJECT")
        self.report({"INFO"}, f"Imported {RIG_NAME} ({len(bones)} bones)")
        return {"FINISHED"}


def read_glb_skin(path: Path) -> tuple[list[tuple[int, ...]], list[tuple[float, ...]]] | None:
    """Read raw JOINTS_0 and WEIGHTS_0 vertex attributes from an Oasis GLB."""
    raw = path.read_bytes()
    if len(raw) < 12 or raw[:4] != b"glTF":
        return None
    offset = 12
    doc = None
    binary = b""
    while offset + 8 <= len(raw):
        size, kind = struct.unpack_from("<2I", raw, offset)
        offset += 8
        chunk = raw[offset : offset + size]
        offset += size
        if kind == 0x4E4F534A:
            doc = json.loads(chunk.decode("utf-8").rstrip(" \0"))
        elif kind == 0x004E4942:
            binary = chunk
    if not doc or not binary:
        return None
    meshes = doc.get("meshes") or []
    if not meshes:
        return None
    attrs = (meshes[0].get("primitives") or [{}])[0].get("attributes", {})
    if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
        return None

    def _read_vec4(acc_idx: int) -> list[tuple]:
        acc = doc["accessors"][acc_idx]
        bv = doc["bufferViews"][acc["bufferView"]]
        comp = {5121: "B", 5123: "H", 5125: "I", 5126: "f"}[acc["componentType"]]
        item_sz = struct.calcsize("<" + comp) * 4
        stride = int(bv.get("byteStride", item_sz))
        start = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        return [struct.unpack_from("<" + comp * 4, binary, start + i * stride) for i in range(acc["count"])]

    return _read_vec4(attrs["JOINTS_0"]), _read_vec4(attrs["WEIGHTS_0"])


def import_skinned_glb_to_rig(
    context: bpy.types.Context,
    glb_path: Path,
    rig: bpy.types.Object,
    bone_names: list[str],
    *,
    collection: bpy.types.Collection | None = None,
    name_prefix: str = "",
    is_reference_body: bool = False,
) -> list[bpy.types.Object]:
    """Import an Oasis GLB mesh, bind skin weights to `rig`, and optionally mark as ReferenceBody."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    added = [o for o in bpy.data.objects if o not in before]
    skin = read_glb_skin(glb_path)
    imported_meshes: list[bpy.types.Object] = []

    for obj in added:
        if obj.type == "MESH":
            if collection is not None:
                for old_col in list(obj.users_collection):
                    old_col.objects.unlink(obj)
                collection.objects.link(obj)
            if name_prefix:
                obj.name = f"{name_prefix}{obj.name}"
                if getattr(obj, "data", None) is not None:
                    obj.data.name = f"{name_prefix}{obj.data.name}"
            obj.parent = rig
            obj.matrix_parent_inverse.identity()
            if is_reference_body:
                obj["oasis_reference_body"] = True
                obj["oasis_preview_prop"] = True
                obj.color = (0.58, 0.56, 0.64, 0.45)
            else:
                obj.color = (0.86, 0.72, 0.64, 1.0)
            if skin and bone_names and len(obj.vertex_groups) == 0:
                joints, weights = skin
                if len(obj.data.vertices) == len(joints) == len(weights):
                    groups = [obj.vertex_groups.new(name=bn) for bn in bone_names]
                    for vi, (j_row, w_row) in enumerate(zip(joints, weights)):
                        for ji, w in zip(j_row, w_row):
                            if w > 0.0 and ji < len(groups):
                                groups[ji].add([vi], float(w), "REPLACE")
            arm_mods = [m for m in obj.modifiers if m.type == "ARMATURE"]
            mod = arm_mods[0] if arm_mods else obj.modifiers.new(name="OasisArmature", type="ARMATURE")
            mod.object = rig
            imported_meshes.append(obj)

    for obj in added:
        if obj.type == "ARMATURE" and obj != rig:
            bpy.data.objects.remove(obj, do_unlink=True)
        elif obj.type == "EMPTY" and len(obj.children) == 0:
            bpy.data.objects.remove(obj, do_unlink=True)

    return imported_meshes


class SANCTUARY_OT_import_base_body(bpy.types.Operator):
    """Import only the shared Oasis base body mesh onto OasisHumanoid"""

    bl_idname = "sanctuary.import_base_body"
    bl_label = "Import Base Body"
    bl_options = {"REGISTER", "UNDO"}

    as_reference: bpy.props.BoolProperty(
        name="As Reference Body",
        description="Import as non-exported ReferenceBody for fitting clothing & transferring morphs",
        default=False,
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        repo = Path(context.scene.sanctuary_repo_root)
        rig = find_or_check_rig(context)
        if rig is None:
            bpy.ops.sanctuary.import_rig()
            rig = find_or_check_rig(context)
        if rig is None:
            self.report({"ERROR"}, "Could not create OasisHumanoid rig")
            return {"CANCELLED"}

        preset = getattr(context.scene, "sanctuary_actor_preset", "female")
        rel_vpath = f"meshes/actors/humanoid/{'female' if preset == 'female' else 'male'}_body.glb"
        body_glb = oasis_io.resolve_vfs_file(repo, rel_vpath)
        if body_glb is None or not body_glb.is_file():
            self.report({"ERROR"}, f"Base body mesh not found: {rel_vpath}")
            return {"CANCELLED"}

        skel_path = oasis_io.resolve_skeleton_path(repo)
        bone_names = [str(b["name"]) for b in oasis_io.parse_skeleton_yaml(skel_path)] if skel_path.is_file() else []

        target_col = None
        if self.as_reference:
            for obj in list(bpy.data.objects):
                if obj.get("oasis_reference_body"):
                    bpy.data.objects.remove(obj, do_unlink=True)
            target_col = bpy.data.collections.get("ReferenceBody")
            if target_col is None:
                target_col = bpy.data.collections.new("ReferenceBody")
                context.scene.collection.children.link(target_col)

        imported = import_skinned_glb_to_rig(
            context,
            body_glb,
            rig,
            bone_names,
            collection=target_col,
            name_prefix="Ref_" if self.as_reference else "",
            is_reference_body=bool(self.as_reference),
        )
        context_mode = "clothing" if self.as_reference else "base_body"
        organize_rig_bone_collections(rig, context_mode=context_mode)
        if imported and not self.as_reference:
            context.view_layer.objects.active = imported[0]
            imported[0].select_set(True)
        else:
            context.view_layer.objects.active = rig
        self.report(
            {"INFO"},
            f"Imported {'reference ' if self.as_reference else ''}{preset} base body ({body_glb.name})",
        )
        return {"FINISHED"}


class SANCTUARY_OT_import_actor_meshes(bpy.types.Operator):
    """Import Oasis actor GLB meshes and bind them to OasisHumanoid"""

    bl_idname = "sanctuary.import_actor_meshes"
    bl_label = "Import Actor Meshes (GLB)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        repo = Path(context.scene.sanctuary_repo_root)
        rig = find_or_check_rig(context)
        if rig is None:
            bpy.ops.sanctuary.import_rig()
            rig = find_or_check_rig(context)
        if rig is None:
            self.report({"ERROR"}, "Could not create OasisHumanoid rig")
            return {"CANCELLED"}

        preset = context.scene.sanctuary_actor_preset
        core_m = repo / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid"
        sanc_m = repo / "packages" / "oasis" / "plugins" / "sanctuary.oesp" / "meshes" / "actors" / "sebile"

        if preset == "female":
            glb_paths = [
                core_m / "female_body.glb",
                core_m / "female_head.glb",
                core_m / "female_eyes.glb",
                core_m / "female_brows.glb",
                core_m / "female_mouth.glb",
                sanc_m / "fairy_wings.glb",
                sanc_m / "elven_ears.glb",
            ]
        else:
            glb_paths = [
                core_m / "male_body.glb",
                core_m / "male_head.glb",
                core_m / "male_eyes.glb",
                core_m / "male_brows.glb",
                core_m / "male_mouth.glb",
                core_m / "male_genitals.glb",
            ]

        skel_path = oasis_io.resolve_skeleton_path(repo)
        bone_names = [str(b["name"]) for b in oasis_io.parse_skeleton_yaml(skel_path)] if skel_path.is_file() else []

        imported_count = 0
        for gp in glb_paths:
            if not gp.is_file():
                continue
            imported_count += len(import_skinned_glb_to_rig(context, gp, rig, bone_names))

        organize_rig_bone_collections(rig, context_mode="actor")
        context.view_layer.objects.active = rig
        self.report({"INFO"}, f"Imported {imported_count} {preset} GLB meshes onto {rig.name}")
        return {"FINISHED"}


def clear_preview_weapon_props() -> None:
    """Remove any previously attached Oasis preview weapon/shield objects."""
    to_remove = [obj for obj in list(bpy.data.objects) if obj.get("oasis_preview_prop")]
    for obj in to_remove:
        bpy.data.objects.remove(obj, do_unlink=True)


def attach_preview_weapon_prop(
    context: bpy.types.Context,
    rig: bpy.types.Object,
    repo_root: Path,
    preview_weapon_id: str,
    clip_name: str,
) -> bpy.types.Object | None:
    """Import and bone-parent the clip's equipped preview weapon/shield onto OasisHumanoid."""
    spec = oasis_io.resolve_preview_weapon_spec(repo_root, preview_weapon_id, clip_name)
    if spec is None:
        return None
    bone_name = str(spec["attach_bone"])
    if bone_name not in rig.data.bones:
        return None

    prev_mode = rig.mode
    prev_active = context.view_layer.objects.active
    if prev_mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(spec["mesh_disk_path"]))
    added = [o for o in bpy.data.objects if o not in before]
    mesh_objs = [o for o in added if o.type == "MESH"]
    if not mesh_objs:
        for o in added:
            bpy.data.objects.remove(o, do_unlink=True)
        return None

    # Clean up helper empties/armatures from glTF import and bake any node transforms into world/mesh
    for o in added:
        if o.type != "MESH":
            continue
        mw = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = mw
    for o in added:
        if o.type != "MESH":
            bpy.data.objects.remove(o, do_unlink=True)

    prop_obj = mesh_objs[0]
    if len(mesh_objs) > 1:
        for o in bpy.context.selected_objects:
            o.select_set(False)
        for o in mesh_objs:
            o.select_set(True)
        context.view_layer.objects.active = prop_obj
        bpy.ops.object.join()

    prop_obj.name = f"PreviewProp_{oasis_io.safe_file_stem(preview_weapon_id)}"
    prop_obj["oasis_preview_prop"] = True
    prop_obj.color = tuple(spec["color_rgba"])
    prop_obj.hide_select = False

    node = bpy.data.objects.new(f"AttachNode_{oasis_io.safe_file_stem(preview_weapon_id)}", None)
    node.empty_display_type = "ARROWS"
    node.empty_display_size = 0.16
    node.hide_select = False
    node.rotation_mode = "XYZ"
    node["oasis_attach_node"] = True
    node["oasis_preview_prop"] = True
    node["oasis_weapon_editor_id"] = str(spec["editor_id"])
    node["oasis_activator_editor_id"] = str(spec.get("activator_editor_id") or "")
    node["oasis_equip_script_id"] = str(spec.get("equip_script_id") or "")
    node["oasis_attach_bone"] = bone_name
    node["oasis_mirror_grip_yz"] = bool(spec.get("mirror_grip_yz"))
    node["oasis_clip_name"] = str(clip_name or "")
    context.collection.objects.link(node)

    node.parent = rig
    node.parent_type = "BONE"
    node.parent_bone = bone_name
    node.matrix_parent_inverse = compute_attach_node_parent_inverse(rig, bone_name)
    attach_rot = Euler(tuple(math.radians(v) for v in spec.get("attach_euler_deg", [0.0, 0.0, 0.0])), "XYZ").to_quaternion()
    grip_rot = Euler(tuple(math.radians(v) for v in spec["grip_euler_deg"]), "XYZ").to_quaternion()
    node.location = Vector(spec["arm_offset"])
    node.rotation_euler = (attach_rot @ grip_rot).to_euler("XYZ")

    neg_off_m = Matrix.Translation(-Vector(spec["grip_offset"]))

    prop_obj.parent = node
    prop_obj.parent_type = "OBJECT"
    prop_obj.matrix_parent_inverse = Matrix.Identity(4)
    prop_obj.matrix_basis = neg_off_m @ BLENDER_TO_OASIS_MAT

    context.view_layer.objects.active = rig if prev_active == rig or prev_active is None else prev_active
    if prev_mode != "OBJECT" and context.view_layer.objects.active == rig:
        try:
            bpy.ops.object.mode_set(mode=prev_mode)
        except Exception:
            pass
    return prop_obj


def ensure_editable_attach_node(
    context: bpy.types.Context,
    rig: bpy.types.Object,
    repo_root: Path,
) -> bpy.types.Object | None:
    """Ensure rig has connected IK chains + Auto-IK and legacy locked PreviewProp objects are upgraded to selectable AttachNode empties."""
    ensure_rig_mount_bones_and_ik(context, rig, repo_root)
    existing_node = next((o for o in bpy.data.objects if o.get("oasis_attach_node")), None)
    if existing_node is not None:
        if existing_node.parent == rig and existing_node.parent_type == "BONE" and existing_node.parent_bone in rig.data.bones:
            existing_node.matrix_parent_inverse = compute_attach_node_parent_inverse(rig, existing_node.parent_bone)
        existing_node.hide_select = False
        for child in existing_node.children:
            child.hide_select = False
        return existing_node

    action = rig.animation_data.action if rig.animation_data else None
    if action is None:
        return None
    preview_weapon = str(action.get("oasis_preview_weapon") or "").strip()
    if not preview_weapon:
        return None
    clip_name = str(action.get("oasis_clip_name") or action.name or "").strip()
    clear_preview_weapon_props()
    attach_preview_weapon_prop(context, rig, repo_root, preview_weapon, clip_name)
    return next((o for o in bpy.data.objects if o.get("oasis_attach_node")), None)


def export_attach_node_from_scene(scene: bpy.types.Scene) -> Path | None:
    """Export the moved/rotated AttachNode_* transform to the active/owning plugin."""
    node = next((o for o in bpy.data.objects if o.get("oasis_attach_node")), None)
    if node is None:
        return None
    gun_id = str(node.get("oasis_weapon_editor_id") or "").strip()
    script_id = str(node.get("oasis_equip_script_id") or "").strip()
    act_id = str(node.get("oasis_activator_editor_id") or "").strip()
    if not script_id and not act_id:
        return None
    repo = Path(getattr(scene, "sanctuary_repo_root", str(Path(__file__).resolve().parents[4]))).resolve()
    plugin_dir = oasis_io.resolve_active_plugin_dir(repo, str(bpy.data.filepath or ""))
    attach_offset = [float(node.location.x), float(node.location.y), float(node.location.z)]
    euler_xyz = node.matrix_basis.to_euler("XYZ")
    deg = [math.degrees(euler_xyz.x), math.degrees(euler_xyz.y), math.degrees(euler_xyz.z)]
    if bool(node.get("oasis_mirror_grip_yz")):
        deg = [deg[0], -deg[1], -deg[2]]
    if script_id:
        return oasis_io.write_weapon_grip_override(repo, gun_id, script_id, attach_offset, deg, plugin_dir=plugin_dir)
    return oasis_io.write_activator_script_override(repo, act_id, script_id, attach_offset, deg, plugin_dir=plugin_dir)


class SANCTUARY_OT_save_attach_node(bpy.types.Operator):
    """Save the active weapon/shield attachment node offset and rotation to the active plugin"""

    bl_idname = "sanctuary.save_attach_node"
    bl_label = "Save Attachment to Active Plugin"
    bl_options = {"REGISTER"}

    def execute(self, context: bpy.types.Context):
        try:
            out_path = export_attach_node_from_scene(context.scene)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if out_path is None:
            self.report({"WARNING"}, "No editable AttachNode found in scene")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Saved attachment override: {out_path.name}")
        return {"FINISHED"}
