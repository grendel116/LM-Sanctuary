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

_SECONDARY_PREFIXES = (
    "Hair",
    "Cloth",
    "Breast",
    "Glute",
    "Belly",
    "ThighSoft",
    "Anatomy",
    "Scrotum",
    "Wing",
)


def oasis_to_blender_pos(pos: list[float] | tuple[float, float, float]) -> Vector:
    """Convert Oasis Y-up (x, y, z) to Blender Z-up (x, -z, y)."""
    return Vector((float(pos[0]), -float(pos[2]), float(pos[1])))


def _is_secondary_bone(name: str) -> bool:
    return name.startswith(_SECONDARY_PREFIXES)


def find_or_check_rig(context: bpy.types.Context) -> bpy.types.Object | None:
    obj = bpy.data.objects.get(RIG_NAME)
    if obj and obj.type == "ARMATURE":
        return obj
    if context.active_object and context.active_object.type == "ARMATURE":
        return context.active_object
    return None


class SANCTUARY_OT_import_rig(bpy.types.Operator):
    """Build or refresh the OasisHumanoid Armature from core.oesm skeleton.yaml"""

    bl_idname = "sanctuary.import_rig"
    bl_label = "Import Oasis Humanoid Rig"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        repo = Path(context.scene.sanctuary_repo_root)
        skel_path = repo / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "skeleton.yaml"
        if not skel_path.is_file():
            self.report({"ERROR"}, f"Missing skeleton.yaml at {skel_path}")
            return {"CANCELLED"}

        bones = oasis_io.parse_skeleton_yaml(skel_path)
        if not bones:
            self.report({"ERROR"}, "No bones parsed from skeleton.yaml")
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
            # Uniform +Z tail with roll=0 keeps every bone's local frame 1:1 with Oasis (X, Y, Z)
            eb.tail = head + Vector((0.0, 0.0, 0.08))
            eb.roll = 0.0
            eb.use_connect = False
            if parent_name and parent_name in ebones:
                eb.parent = ebones[parent_name]
            ebones[name] = eb

        bpy.ops.object.mode_set(mode="POSE")

        # Separate primary animation bones from secondary physics/hair/cloth chains
        sec_col = arm_data.collections.get("Physics / Secondary") or arm_data.collections.new("Physics / Secondary")
        main_col = arm_data.collections.get("Core Rig") or arm_data.collections.new("Core Rig")
        for pb in arm_obj.pose.bones:
            pb.rotation_mode = "QUATERNION"
            bone = arm_data.bones[pb.name]
            if _is_secondary_bone(pb.name):
                sec_col.assign(bone)
            else:
                main_col.assign(bone)
        sec_col.is_visible = False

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
                core_m / "female_lashes.glb",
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
                core_m / "male_lashes.glb",
                core_m / "male_brows.glb",
                core_m / "male_mouth.glb",
                core_m / "male_genitals.glb",
            ]

        skel_path = repo / "packages" / "oasis" / "plugins" / "core.oesm" / "meshes" / "actors" / "humanoid" / "skeleton.yaml"
        bone_names = [str(b["name"]) for b in oasis_io.parse_skeleton_yaml(skel_path)] if skel_path.is_file() else []

        imported_count = 0
        for gp in glb_paths:
            if not gp.is_file():
                continue
            before = set(bpy.data.objects)
            bpy.ops.import_scene.gltf(filepath=str(gp))
            added = [o for o in bpy.data.objects if o not in before]
            skin = read_glb_skin(gp)
            for obj in added:
                if obj.type == "MESH":
                    obj.parent = rig
                    obj.matrix_parent_inverse.identity()
                    obj.color = (0.86, 0.72, 0.64, 1.0)
                    if skin and bone_names and len(obj.vertex_groups) == 0:
                        joints, weights = skin
                        if len(obj.data.vertices) == len(joints) == len(weights):
                            groups = [obj.vertex_groups.new(name=bn) for bn in bone_names]
                            for vi, (j_row, w_row) in enumerate(zip(joints, weights)):
                                for ji, w in zip(j_row, w_row):
                                    if w > 0.0 and ji < len(groups):
                                        groups[ji].add([vi], float(w), "REPLACE")
                    # Rebind Armature modifier to OasisHumanoid
                    arm_mods = [m for m in obj.modifiers if m.type == "ARMATURE"]
                    mod = arm_mods[0] if arm_mods else obj.modifiers.new(name="OasisArmature", type="ARMATURE")
                    mod.object = rig
                    imported_count += 1
            for obj in added:
                if obj.type == "ARMATURE" and obj != rig:
                    bpy.data.objects.remove(obj, do_unlink=True)
                elif obj.type == "EMPTY" and len(obj.children) == 0:
                    bpy.data.objects.remove(obj, do_unlink=True)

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
    node.matrix_parent_inverse = Matrix.Translation((0.0, -rig.data.bones[bone_name].length, 0.0))
    node.location = Vector(spec["arm_offset"])
    node.rotation_euler = Euler(tuple(math.radians(v) for v in spec["grip_euler_deg"]), "XYZ")

    neg_off_m = Matrix.Translation(-Vector(spec["grip_offset"]))
    c_inv = Matrix((
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, -1.0, 0.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    ))

    prop_obj.parent = node
    prop_obj.parent_type = "OBJECT"
    prop_obj.matrix_parent_inverse = Matrix.Identity(4)
    prop_obj.matrix_basis = neg_off_m @ c_inv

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
    """Ensure legacy locked PreviewProp objects are upgraded to selectable AttachNode empties."""
    existing_node = next((o for o in bpy.data.objects if o.get("oasis_attach_node")), None)
    if existing_node is not None:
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
    """Export the moved/rotated AttachNode_* transform back to staging.oesl.

    Resolves the attach-anchor's owning record via the equip-script id and routes
    every save through the modern Item/Object override writer (no Activator
    records) so the add_activator script carries the updated grip params."""
    node = next((o for o in bpy.data.objects if o.get("oasis_attach_node")), None)
    if node is None:
        return None
    gun_id = str(node.get("oasis_weapon_editor_id") or "").strip()
    script_id = str(node.get("oasis_equip_script_id") or "").strip()
    act_id = str(node.get("oasis_activator_editor_id") or "").strip()
    if not script_id and not act_id:
        return None
    repo = Path(getattr(scene, "sanctuary_repo_root", r"c:\LLM\LM-Sanctuary")).resolve()
    attach_offset = [float(node.location.x), float(node.location.y), float(node.location.z)]
    euler_xyz = node.matrix_basis.to_euler("XYZ")
    deg = [math.degrees(euler_xyz.x), math.degrees(euler_xyz.y), math.degrees(euler_xyz.z)]
    if bool(node.get("oasis_mirror_grip_yz")):
        deg = [deg[0], -deg[1], -deg[2]]
    if script_id:
        return oasis_io.write_weapon_grip_override(repo, gun_id, script_id, attach_offset, deg)
    return oasis_io.write_activator_script_override(repo, act_id, script_id, attach_offset, deg)


class SANCTUARY_OT_save_attach_node(bpy.types.Operator):
    """Save the active weapon/shield attachment node offset and rotation to staging.oesl"""

    bl_idname = "sanctuary.save_attach_node"
    bl_label = "Save Attachment to Staging"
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
