"""Oasis Studio — Standalone Zero-MPFB2 Blender 4.2+/5.x Add-on for Oasis Engine.

4 focused tabs in View3D > Sidebar (N-panel) > Oasis Studio:
  1. BodySlide     — Core build + regional bipolar sliders, Sculpt Neck-Seam Lock
  2. Head & Parts  — Focused Face sliders (with elf_ears + synchronous eyes_deltas) & VFS Modular Part Pickers
  3. Outfit Studio — Reference mannequin, 1-click conform + anti-clip morphs, body_shell & XPBD cloth_sim pins
  4. Animation     — Canonical 53-bone clip timeline, Auto Reverse IK & Apply Adjustments to Keyframes
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

try:
    import bpy
    from bpy.props import (
        BoolProperty,
        CollectionProperty,
        EnumProperty,
        FloatProperty,
        StringProperty,
    )
except ImportError:  # Allow importing pure-Python submodules (mini_yaml, glb_io, vfs_io) outside Blender
    bpy = None

if bpy is not None:
    from . import anim_ops, bodyslide_ops, glb_io, mini_yaml, outfit_ops, rig_ops, sync_ops, vfs_io
else:
    from . import glb_io, mini_yaml, vfs_io

bl_info = {
    "name": "Oasis Studio",
    "author": "LM-Sanctuary",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > Oasis Studio",
    "description": "Standalone zero-MPFB2 BodySlide, Head/Parts, Outfit Studio, and Animation suite for Oasis Engine",
    "category": "Rigging",
}

_SUPPRESS_UPDATES = False


@contextlib.contextmanager
def suppress_updates():
    global _SUPPRESS_UPDATES
    prev = _SUPPRESS_UPDATES
    _SUPPRESS_UPDATES = True
    try:
        yield
    finally:
        _SUPPRESS_UPDATES = prev


def _on_core_slider_update(_self, context):
    if _SUPPRESS_UPDATES:
        return
    try:
        bodyslide_ops.apply_core_runtime_sliders(context)
    except Exception as exc:
        print(f"[Oasis Studio] core slider update failed: {exc}")


def _on_regional_slider_update(_self, context):
    if _SUPPRESS_UPDATES:
        return
    try:
        bodyslide_ops.apply_morph_sliders_live(context)
    except Exception as exc:
        print(f"[Oasis Studio] morph slider update failed: {exc}")


def _on_mannequin_toggle(self, context):
    if _SUPPRESS_UPDATES:
        return
    try:
        outfit_ops.set_mannequin_visibility(context, bool(self.show_mannequin))
    except Exception:
        pass


def _on_anim_auto_ik_update(self, context):
    if _SUPPRESS_UPDATES:
        return
    try:
        anim_ops.set_auto_ik_enabled(context, bool(self.anim_auto_ik))
    except Exception as exc:
        print(f"[Oasis Studio] Auto Reverse IK toggle failed: {exc}")


def _on_anim_tune_update(_self, context):
    if _SUPPRESS_UPDATES:
        return
    try:
        anim_ops.apply_additive_posture_preview(context)
    except Exception as exc:
        print(f"[Oasis Studio] additive posture preview failed: {exc}")


def _on_active_tab_changed(self, context):
    if _SUPPRESS_UPDATES:
        return
    prev_tab = str(getattr(self, "prev_tab", "BODYSLIDE") or "BODYSLIDE")
    next_tab = str(getattr(self, "active_tab", "BODYSLIDE") or "BODYSLIDE")
    if prev_tab == next_tab:
        return
    try:
        with suppress_updates():
            self.prev_tab = next_tab
        sync_ops.handle_tab_switch(context, prev_tab, next_tab)
    except Exception as exc:
        print(f"[Oasis Studio] tab switch revert failed ({prev_tab} -> {next_tab}): {exc}")


_ENUM_ITEMS_CACHE: dict[str, list[tuple[str, str, str]]] = {}


def _make_part_enum_items(
    category: str,
    slot_keys: tuple[str, ...] = (),
    legacy_categories: tuple[str, ...] = (),
):
    cache_key = f"{category}:{','.join(slot_keys)}:{','.join(legacy_categories)}"

    def _items(_self, context):
        items = [("__NONE__", "(None)", "Clear slot")]
        seen_vps = {"__NONE__"}
        try:
            scene = getattr(context, "scene", None) or (getattr(bpy.context, "scene", None) if bpy is not None else None)
            if scene is not None:
                ctx = vfs_io.build_vfs_context_from_scene(scene)
                for cat in (category, *legacy_categories):
                    assets = vfs_io.list_vfs_assets(ctx, f"meshes/actors/humanoid/{cat}", suffixes=(".glb",))
                    for a in assets:
                        vp = a["virtual_path"]
                        if vp not in seen_vps:
                            seen_vps.add(vp)
                            items.append((vp, f"{a['name']} [{a['winning_plugin']}]", vp))

                # Ensure any equipped custom-subfolder part in live scene or saved state stays selectable
                if slot_keys:
                    equipped_vps: list[str] = []
                    if bpy is not None:
                        for obj in bpy.data.objects:
                            if obj.type == "MESH" and not obj.get("oasis_reference_body") and str(obj.get("oasis_slot") or "") in slot_keys:
                                vp = str(obj.get("oasis_vpath") or "").strip()
                                if vp:
                                    equipped_vps.append(vp)
                    st = getattr(scene, "oasis_studio", None)
                    raw_saved = getattr(st, "saved_actor_state_json", "") if st is not None else ""
                    if raw_saved:
                        try:
                            saved_bm = json.loads(raw_saved).get("body_meshes") or {}
                            for sk in slot_keys:
                                vp = str(saved_bm.get(sk) or "").strip()
                                if vp:
                                    equipped_vps.append(vp)
                        except Exception:
                            pass
                    for vp in equipped_vps:
                        if vp not in seen_vps:
                            seen_vps.add(vp)
                            items.append((vp, f"{Path(vp).stem} [equipped]", vp))
        except Exception:
            pass
        _ENUM_ITEMS_CACHE[cache_key] = items
        return items

    return _items


def _make_part_swap_cb(slot: str, prop_name: str):
    def _cb(self, context):
        if _SUPPRESS_UPDATES:
            return
        try:
            vpath = getattr(self, prop_name)
            bodyslide_ops.swap_modular_part(context, slot, vpath)
        except Exception as exc:
            print(f"[Oasis Studio] part swap {slot} failed: {exc}")

    return _cb


if bpy is not None:
    class OasisMorphSliderItem(bpy.types.PropertyGroup):
        slider_id: StringProperty(name="ID")
        label: StringProperty(name="Label")
        tab: StringProperty(name="Tab")
        group_id: StringProperty(name="Group ID")
        group_label: StringProperty(name="Group Label")
        pos_target: StringProperty(name="Pos Target")
        neg_target: StringProperty(name="Neg Target")
        min_val: FloatProperty(name="Min", default=-1.0)
        max_val: FloatProperty(name="Max", default=1.0)
        value: FloatProperty(
            name="Value",
            default=0.0,
            min=-1.5,
            max=1.5,
            soft_min=-1.0,
            soft_max=1.0,
            update=_on_regional_slider_update,
        )


    class OasisStudioSceneProps(bpy.types.PropertyGroup):
        repo_root: StringProperty(name="Repo Root", default="")
        loadorder_path: StringProperty(name="Loadorder Override", default="")
        plugin_dirs_json: StringProperty(name="Plugin Dirs JSON", default="")
        server_url: StringProperty(name="Builder URL", default="http://127.0.0.1:5000")
        editor_id: StringProperty(name="Editor ID", default="")
        record_type: StringProperty(name="Record Type", default="Actor")
        actor_editor_id: StringProperty(name="Actor FormID", default="")
        outfit_editor_id: StringProperty(name="Target Item FormID", default="")
        anim_editor_id: StringProperty(name="Animation FormID", default="")
        status_msg: StringProperty(name="Status", default="Ready")
        prev_tab: StringProperty(name="Previous Tab", default="BODYSLIDE")
        saved_actor_state_json: StringProperty(name="Saved Actor State JSON", default="")

        active_tab: EnumProperty(
            name="Tab",
            items=[
                ("BODYSLIDE", "BodySlide", "Actor BodySlide sliders & sculpt seam lock"),
                ("HEAD_PARTS", "Head & Parts", "Focused Face sliders (elf ears, eyes) & modular parts"),
                ("OUTFIT", "Outfit Studio", "Apparel conforming, weights, body_shell & XPBD cloth"),
                ("ANIMATION", "Animation", "Canonical 53-bone timeline, Auto Reverse IK & Keyframe Adjustment Baker"),
            ],
            default="BODYSLIDE",
            update=_on_active_tab_changed,
        )

        # Core runtime sliders
        female: FloatProperty(name="Female", default=0.0, min=0.0, max=1.0, update=_on_core_slider_update)
        actor_scale: FloatProperty(
            name="Scale",
            description="Uniform actor scale multiplier (1.00x = canonical proportions)",
            default=1.0,
            min=0.5,
            max=1.5,
            update=_on_core_slider_update,
        )
        slim: FloatProperty(name="Slim", default=0.0, min=0.0, max=1.0, update=_on_core_slider_update)
        muscular: FloatProperty(name="Muscular", default=0.0, min=0.0, max=1.0, update=_on_core_slider_update)
        large: FloatProperty(name="Large", default=0.0, min=0.0, max=1.0, update=_on_core_slider_update)
        sculpt_lock_active: BoolProperty(name="Sculpt Lock Active", default=False)

        # Dynamic regional morph bank sliders
        sliders: CollectionProperty(type=OasisMorphSliderItem)
        bodyslide_group: StringProperty(name="Group Filter", default="chest_breasts")
        face_group: StringProperty(name="Face Group", default="ears")

        # Modular part pickers
        part_head: EnumProperty(name="Head", items=_make_part_enum_items("heads", ("head",)), update=_make_part_swap_cb("head", "part_head"))
        part_eyes: EnumProperty(name="Eyes", items=_make_part_enum_items("eyes", ("eyes",)), update=_make_part_swap_cb("eyes", "part_eyes"))
        part_hair: EnumProperty(name="Hair", items=_make_part_enum_items("hair", ("hair",)), update=_make_part_swap_cb("hair", "part_hair"))
        part_facial_hair: EnumProperty(
            name="Facial Hair",
            items=_make_part_enum_items("facial_hair", ("facial_hair",)),
            update=_make_part_swap_cb("facial_hair", "part_facial_hair"),
        )
        part_brows: EnumProperty(
            name="Brows",
            items=_make_part_enum_items("brows", ("brows", "eyebrows")),
            update=_make_part_swap_cb("brows", "part_brows"),
        )
        part_head_mount: EnumProperty(
            name="Head Attachment",
            items=_make_part_enum_items("head_mount", ("head_mount",)),
            update=_make_part_swap_cb("head_mount", "part_head_mount"),
        )
        part_back: EnumProperty(
            name="Back",
            items=_make_part_enum_items("back", ("back", "wings"), ("wings",)),
            update=_make_part_swap_cb("back", "part_back"),
        )
        part_tail: EnumProperty(
            name="Tail",
            items=_make_part_enum_items("tail", ("tail",), ("tails",)),
            update=_make_part_swap_cb("tail", "part_tail"),
        )
        part_pelvis: EnumProperty(
            name="Pelvis",
            items=_make_part_enum_items("pelvis", ("pelvis", "pelvis_attachment", "genital"), ("attachments",)),
            update=_make_part_swap_cb("pelvis", "part_pelvis"),
        )

        # Outfit Studio props
        outfit_region: EnumProperty(
            name="Region",
            items=[
                ("auto", "Auto", "Automatic region"),
                ("upper_body", "Upper Body", "Torso top (masks arm weights)"),
                ("lower_body", "Lower Body", "Pants/skirt (splits L/R thighs)"),
                ("waist_wrap", "Waist Wrap", "Waist wrap / towel"),
                ("outfit", "Full Outfit", "Full-body garment"),
                ("swimwear", "Swimwear", "Swimwear / lingerie"),
                ("footwear", "Footwear", "Boots / shoes"),
                ("hair", "Hair", "Head hair"),
                ("head", "Headgear", "Head / mask / ears"),
            ],
            default="auto",
        )
        clearance_mm: FloatProperty(name="Clearance (mm)", default=4.0, min=0.2, max=25.0)
        show_mannequin: BoolProperty(name="Show Mannequin", default=True, update=_on_mannequin_toggle)
        shell_texture_vpath: StringProperty(
            name="Shell Texture VFS", default="textures/actors/humanoid/shells/body_shell_blank.png"
        )
        cloth_enabled: BoolProperty(name="Enable XPBD cloth_sim", default=False)
        cloth_pin_mode: EnumProperty(
            name="Pin Mode",
            items=[
                ("top_ring", "Top Ring", "Pin vertices within pin_threshold of top Z"),
                ("waistband_y", "Waistband Y", "Pin vertices above Y threshold"),
                ("bone_weight", "Bone Weight", "Pin anchor bone vertices"),
            ],
            default="top_ring",
        )
        cloth_pin_threshold: FloatProperty(name="Pin Threshold (m)", default=0.028, min=0.002, max=1.5)
        cloth_structural_compliance: FloatProperty(name="Structural", default=0.000002, min=0.0, max=0.01, precision=6)
        cloth_shear_compliance: FloatProperty(name="Shear", default=0.00006, min=0.0, max=0.05, precision=5)
        cloth_bend_compliance: FloatProperty(name="Bend", default=0.00045, min=0.0, max=0.1, precision=5)
        cloth_damping: FloatProperty(name="Damping", default=0.84, min=0.1, max=0.99)
        cloth_world_velocity_scale: FloatProperty(name="World Vel Scale", default=0.20, min=0.0, max=1.0)
        cloth_thickness_m: FloatProperty(name="Thickness (m)", default=0.0022, min=0.0005, max=0.02, precision=4)
        cloth_colliders_pelvis: BoolProperty(name="Pelvis", default=True)
        cloth_colliders_thighs: BoolProperty(name="Thighs", default=True)
        cloth_colliders_calves: BoolProperty(name="Calves", default=True)
        cloth_colliders_torso: BoolProperty(name="Torso", default=False)
        attach_socket: EnumProperty(
            name="Socket",
            items=[
                ("pelvis_mount", "Pelvis Mount", "Mount at pelvis_mount"),
                ("back_mount", "Back Mount", "Mount at back_mount"),
                ("tail_mount", "Tail Mount", "Mount at tail_mount"),
                ("head_mount", "Head Mount", "Mount at head_mount"),
            ],
            default="pelvis_mount",
        )
        attach_physics_mode: EnumProperty(
            name="Physics",
            items=[
                ("none", "Static", "No sub-rig XPBD physics"),
                ("pelvis_pendulum", "Pelvis Pendulum", "Pendulum & Anatomy.1..3 XPBD chain"),
                ("wings", "Wings", "Wing flapping XPBD chains"),
                ("chain", "Chain", "Generic bone chain XPBD"),
            ],
            default="none",
        )
        match_actor_skin: BoolProperty(
            name="Match Actor Skin",
            description="Stamp use_skin_pigment=true so the attachment inherits the actor's skin_pigment and skin shading",
            default=False,
        )

        # Animation & Auto Reverse IK props
        anim_clip_vpath: StringProperty(name="Clip VFS Path", default="animations/idle_breathe.glb")
        anim_clip_name: StringProperty(name="Clip Name", default="idle_breathe")
        anim_looping: BoolProperty(name="Looping", default=True)
        anim_auto_ik: BoolProperty(
            name="Auto Reverse IK (Grab Hand/Foot)",
            description="Automatically bend parent limbs when grabbing Hand/Foot/Limb bones with G",
            default=True,
            update=_on_anim_auto_ik_update,
        )
        anim_apply_scope: EnumProperty(
            name="Apply Scope",
            items=[
                ("ALL_MODIFIED", "All Modified Bones", "Bake all un-keyed PoseBone & Auto-IK chain adjustments across every frame"),
                ("SELECTED_IK_CHAIN", "Selected Bones + IK Chain", "Bake selected PoseBones and their modified connected parent IK chain"),
            ],
            default="ALL_MODIFIED",
        )
        tune_pelvis_height_cm: FloatProperty(name="Pelvis Height (cm)", default=0.0, min=-25.0, max=25.0, update=_on_anim_tune_update)
        tune_pelvis_pitch_deg: FloatProperty(name="Pelvis Pitch (°)", default=0.0, min=-35.0, max=35.0, update=_on_anim_tune_update)
        tune_spine_chest_pitch_deg: FloatProperty(name="Spine/Chest Pitch (°)", default=0.0, min=-45.0, max=45.0, update=_on_anim_tune_update)
        tune_neck_head_pitch_deg: FloatProperty(name="Neck/Head Pitch (°)", default=0.0, min=-45.0, max=45.0, update=_on_anim_tune_update)
        tune_arm_abduction_deg: FloatProperty(name="Arm Abduction (°)", default=0.0, min=-35.0, max=35.0, update=_on_anim_tune_update)


    class OASIS_OT_load_default_actor(bpy.types.Operator):
        bl_idname = "oasis_studio.load_default_actor"
        bl_label = "Load Humanoid Base"
        bl_description = "Load canonical OasisHumanoid skeleton + base body/head/eyes + CC0 morph bank"

        def execute(self, context):
            res = bodyslide_ops.load_actor_into_scene(context)
            self.report({"INFO"}, f"Loaded humanoid ({res['slider_count']} sliders)")
            return {"FINISHED"}


    class OASIS_OT_reset_sliders(bpy.types.Operator):
        bl_idname = "oasis_studio.reset_sliders"
        bl_label = "Reset Sliders"
        tab: StringProperty(default="")
        group_id: StringProperty(default="")

        def execute(self, context):
            with suppress_updates():
                bodyslide_ops.reset_sliders(context, tab=self.tab or None, group_id=self.group_id or None)
            bodyslide_ops.apply_morph_sliders_live(context)
            return {"FINISHED"}


    class OASIS_OT_toggle_sculpt_lock(bpy.types.Operator):
        bl_idname = "oasis_studio.toggle_sculpt_lock"
        bl_label = "Sculpt Mode (Lock Neck Seam)"
        target_slot: StringProperty(default="head")

        def execute(self, context):
            active, max_gap = bodyslide_ops.toggle_sculpt_lock(context, target_slot=self.target_slot)
            msg = "Entered Sculpt Mode (X-Symmetry ON)" if active else f"Exited Sculpt Mode (neck seam gap={max_gap:.6f}m)"
            context.scene.oasis_studio.status_msg = msg
            self.report({"INFO"}, msg)
            return {"FINISHED"}


    class OASIS_OT_conform_outfit(bpy.types.Operator):
        bl_idname = "oasis_studio.conform_outfit"
        bl_label = "Conform & Batch-Build Morphs"

        def execute(self, context):
            res = outfit_ops.conform_active_outfit(context)
            msg = f"Conformed {res['outfit']} ({len(res['morphs'])} morphs, {res['clearance_mm']}mm clear)"
            context.scene.oasis_studio.status_msg = msg
            self.report({"INFO"}, msg)
            return {"FINISHED"}


    class OASIS_OT_spawn_body_shell(bpy.types.Operator):
        bl_idname = "oasis_studio.spawn_body_shell"
        bl_label = "Add body_shell.glb Layer"

        def execute(self, context):
            obj = outfit_ops.spawn_body_shell_outfit(context)
            context.scene.oasis_studio.status_msg = f"Spawned {obj.name}"
            return {"FINISHED"}


    class OASIS_OT_open_uv_guide(bpy.types.Operator):
        bl_idname = "oasis_studio.open_uv_guide"
        bl_label = "Open body_uv_guide.png"

        def execute(self, context):
            p = outfit_ops.open_uv_guide_image(context)
            self.report({"INFO"}, f"Loaded UV guide: {p.name}")
            return {"FINISHED"}


    class OASIS_OT_export_uv_layout(bpy.types.Operator):
        bl_idname = "oasis_studio.export_uv_layout"
        bl_label = "Export Blank UV Layout (.png)"
        filepath: bpy.props.StringProperty(subtype="FILE_PATH", default="")

        def execute(self, context):
            try:
                p = outfit_ops.export_uv_layout_png(
                    context,
                    out_png_path=self.filepath or None,
                )
                context.scene.oasis_studio.status_msg = f"Exported UV layout: {p.name}"
                self.report({"INFO"}, f"Exported UV layout -> {p}")
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_OT_preview_cloth_pins(bpy.types.Operator):
        bl_idname = "oasis_studio.preview_cloth_pins"
        bl_label = "Preview cloth_sim Pins"

        def execute(self, context):
            n = outfit_ops.preview_cloth_pins(context)
            context.scene.oasis_studio.status_msg = f"Marked {n} pinned cloth vertices"
            self.report({"INFO"}, f"Marked {n} pinned vertices in _oasis_cloth_pinned")
            return {"FINISHED"}


    class OASIS_OT_toggle_weight_paint(bpy.types.Operator):
        bl_idname = "oasis_studio.toggle_weight_paint"
        bl_label = "Toggle Weight Paint"

        def execute(self, context):
            if context.mode == "PAINT_WEIGHT":
                rig_ops.ensure_object_mode(context)
            else:
                target = outfit_ops._find_active_outfit_obj(context) or bodyslide_ops.find_actor_slot_obj("body")
                if target is None:
                    self.report({"ERROR"}, "No mesh found for Weight Paint")
                    return {"CANCELLED"}
                target.select_set(True)
                rig_ops.safe_mode_set(context, "WEIGHT_PAINT", target)
            return {"FINISHED"}


    class OASIS_OT_export_socket_attachment(bpy.types.Operator):
        bl_idname = "oasis_studio.export_socket_attachment"
        bl_label = "Export Socket Attachment"

        def execute(self, context):
            try:
                st = context.scene.oasis_studio
                ctx = vfs_io.build_vfs_context_from_scene(context.scene)
                _pid, plugin_dir, _ = vfs_io.resolve_target_plugin_dir(ctx)
                obj = context.view_layer.objects.active
                if obj is None or obj.type != "MESH" or obj.get("oasis_reference_body"):
                    self.report({"ERROR"}, "Select a non-reference mesh to export as a socket attachment")
                    return {"CANCELLED"}
                local_arm = None
                for mod in obj.modifiers:
                    if mod.type == "ARMATURE" and mod.object is not None and mod.object.name != "OasisHumanoid":
                        local_arm = mod.object
                        break
                if local_arm is None and obj.parent is not None and obj.parent.type == "ARMATURE" and obj.parent.name != "OasisHumanoid":
                    local_arm = obj.parent
                sock_subdir = {
                    "pelvis_mount": "pelvis",
                    "back_mount": "back",
                    "tail_mount": "tail",
                    "head_mount": "head_mount",
                }.get(str(st.attach_socket), "pelvis")
                stem = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in obj.name.lower()) or "attachment"
                out_vp = f"meshes/actors/humanoid/{sock_subdir}/{stem}.glb"
                out_disk = plugin_dir / Path(*out_vp.split("/"))
                rig_ops.export_socket_attachment_to_glb(
                    context,
                    obj,
                    local_arm,
                    out_disk,
                    attach_socket=str(st.attach_socket),
                    physics_mode=str(st.attach_physics_mode),
                    use_skin_pigment=bool(st.match_actor_skin),
                    export_morph=False,
                )
                st.status_msg = f"Exported socket attachment -> {out_vp}"
                self.report({"INFO"}, st.status_msg)
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_OT_load_anim_clip(bpy.types.Operator):
        bl_idname = "oasis_studio.load_anim_clip"
        bl_label = "Load Animation Clip"

        def execute(self, context):
            st = context.scene.oasis_studio
            res = anim_ops.load_animation_into_scene(
                context,
                editor_id=st.editor_id,
                anim_data={"clip_name": st.anim_clip_name, "clip_path": st.anim_clip_vpath, "looping": st.anim_looping},
            )
            st.status_msg = f"Loaded {res['clip_name']} ({res['duration_s']}s)"
            return {"FINISHED"}


    class OASIS_OT_bake_pose_offset_all_frames(bpy.types.Operator):
        bl_idname = "oasis_studio.bake_pose_offset_all_frames"
        bl_label = "Apply Adjustments to Keyframes"
        bl_description = "Propagate live Pose Mode / Auto-IK bone adjustments from the current frame cleanly across all keyframes"
        scope: StringProperty(default="")

        def execute(self, context):
            try:
                res = anim_ops.bake_pose_offset_all_frames(context, scope=self.scope or None)
                n = int(res["bone_count"])
                if n > 0:
                    msg = f"Applied adjustments to {n} bone(s) across all frames"
                else:
                    msg = "No un-keyed pose adjustments detected"
                context.scene.oasis_studio.status_msg = msg
                self.report({"INFO"}, msg)
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_OT_reload_anim_clip(bpy.types.Operator):
        bl_idname = "oasis_studio.reload_anim_clip"
        bl_label = "Reload Unsaved Clip"
        bl_description = "Discard un-exported keyframe/pose edits and reload the clip from disk"

        def execute(self, context):
            try:
                st = context.scene.oasis_studio
                res = anim_ops.load_animation_into_scene(
                    context,
                    editor_id=st.editor_id,
                    anim_data={"clip_name": st.anim_clip_name, "clip_path": st.anim_clip_vpath, "looping": st.anim_looping},
                )
                msg = f"Reloaded {res['clip_name']} from disk"
                st.status_msg = msg
                self.report({"INFO"}, msg)
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_OT_bake_additive_posture(bpy.types.Operator):
        bl_idname = "oasis_studio.bake_additive_posture"
        bl_label = "Bake Additive Offset"

        def execute(self, context):
            with suppress_updates():
                res = anim_ops.bake_additive_posture(context)
            context.scene.oasis_studio.status_msg = f"Baked additive posture onto {res['clip_name']}"
            return {"FINISHED"}


    class OASIS_OT_export_head_attachment(bpy.types.Operator):
        bl_idname = "oasis_studio.export_head_attachment"
        bl_label = "Export & Sync Active Hair / Attachment"
        bl_description = "Bake Object-Mode move/scale/sculpt tweaks on active head hair/attachment into .oesp preserving Hair* sub-rig weights"

        def execute(self, context):
            try:
                sync_ops.export_head_attachment_and_sync(context)
                self.report({"INFO"}, context.scene.oasis_studio.status_msg)
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_OT_export_and_sync(bpy.types.Operator):
        bl_idname = "oasis_studio.export_and_sync"
        bl_label = "Export & Sync to Oasis"

        def execute(self, context):
            try:
                res = sync_ops.export_and_sync(context)
                self.report({"INFO"}, context.scene.oasis_studio.status_msg)
                return {"FINISHED"}
            except Exception as exc:
                context.scene.oasis_studio.status_msg = f"Error: {exc}"
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}


    class OASIS_PT_studio_main(bpy.types.Panel):
        bl_label = "Oasis Studio"
        bl_idname = "OASIS_PT_studio_main"
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = "Oasis Studio"

        def draw(self, context):
            layout = self.layout
            st = context.scene.oasis_studio

            hdr = layout.box()
            hdr.label(text=f"Form: {st.editor_id or '(Standalone)'}", icon="ARMATURE_DATA")
            layout.prop(st, "active_tab", expand=True)

            if st.active_tab == "BODYSLIDE":
                box = layout.box()
                box.label(text="Core Build (Live Runtime Morphs)")
                box.prop(st, "female", slider=True)
                box.prop(st, "actor_scale", text=f"Scale ({st.actor_scale:.2f}x)", slider=True)
                box.prop(st, "slim", slider=True)
                box.prop(st, "muscular", slider=True)
                box.prop(st, "large", slider=True)
                row = box.row(align=True)
                op_s = row.operator("oasis_studio.toggle_sculpt_lock", text="Exit Sculpt & Lock Seam" if st.sculpt_lock_active else "Sculpt Body (Lock Seam)")
                op_s.target_slot = "body"
                op_zb = row.operator("oasis_studio.reset_sliders", text="Zero All Sliders")
                op_zb.tab = "bodyslide"

                pbox = layout.box()
                pbox.label(text="Body Parts")
                for prop_nm in ("part_back", "part_tail", "part_pelvis"):
                    pbox.prop(st, prop_nm)

                groups: list[tuple[str, str]] = []
                seen = set()
                for item in st.sliders:
                    if item.tab == "bodyslide" and item.group_id not in seen:
                        seen.add(item.group_id)
                        groups.append((item.group_id, item.group_label))
                for gid, glabel in groups:
                    gbox = layout.box()
                    gbox.label(text=glabel)
                    for item in st.sliders:
                        if item.tab == "bodyslide" and item.group_id == gid:
                            gbox.prop(item, "value", text=item.label, slider=True)

            elif st.active_tab == "HEAD_PARTS":
                pbox = layout.box()
                pbox.label(text="Head Parts")
                for prop_nm in ("part_head", "part_eyes", "part_hair", "part_facial_hair", "part_brows", "part_head_mount"):
                    pbox.prop(st, prop_nm)
                row = pbox.row(align=True)
                op_h = row.operator("oasis_studio.toggle_sculpt_lock", text="Exit Sculpt & Lock Seam" if st.sculpt_lock_active else "Sculpt Head (Lock Seam)")
                op_h.target_slot = "head"
                op_r = row.operator("oasis_studio.reset_sliders", text="Zero All Sliders")
                op_r.tab = "face"
                pbox.operator("oasis_studio.export_head_attachment", icon="EXPORT")

                groups = []
                seen = set()
                for item in st.sliders:
                    if item.tab == "face" and item.group_id not in seen:
                        seen.add(item.group_id)
                        groups.append((item.group_id, item.group_label))
                for gid, glabel in groups:
                    gbox = layout.box()
                    gbox.label(text=glabel)
                    for item in st.sliders:
                        if item.tab == "face" and item.group_id == gid:
                            gbox.prop(item, "value", text=item.label, slider=True)

            elif st.active_tab == "OUTFIT":
                if not st.outfit_editor_id and st.record_type != "Item":
                    tbox = layout.box()
                    tbox.prop(st, "outfit_editor_id")
                mbox = layout.box()
                mbox.label(text="Reference Mannequin & Fit Test")
                mbox.prop(st, "show_mannequin")
                mbox.prop(st, "female", slider=True)
                mbox.prop(st, "slim", slider=True)
                mbox.prop(st, "muscular", slider=True)
                mbox.prop(st, "large", slider=True)

                cbox = layout.box()
                cbox.label(text="Conforming & Weights")
                cbox.prop(st, "outfit_region")
                cbox.prop(st, "clearance_mm")
                cbox.operator("oasis_studio.conform_outfit", icon="MOD_DATA_TRANSFER")
                row = cbox.row(align=True)
                row.operator("oasis_studio.toggle_weight_paint", icon="WPAINT_HLT")
                row.operator("oasis_studio.spawn_body_shell", icon="MESH_DATA")
                uv_row = cbox.row(align=True)
                uv_row.operator("oasis_studio.open_uv_guide", icon="UV")
                uv_row.operator("oasis_studio.export_uv_layout", icon="EXPORT")

                sbox = layout.box()
                sbox.prop(st, "cloth_enabled")
                if st.cloth_enabled:
                    sbox.prop(st, "cloth_pin_mode")
                    sbox.prop(st, "cloth_pin_threshold")
                    sbox.prop(st, "cloth_damping")
                    sbox.prop(st, "cloth_world_velocity_scale")
                    sbox.prop(st, "cloth_thickness_m")
                    r = sbox.row(align=True)
                    r.prop(st, "cloth_colliders_pelvis", toggle=True)
                    r.prop(st, "cloth_colliders_thighs", toggle=True)
                    r.prop(st, "cloth_colliders_calves", toggle=True)
                    r.prop(st, "cloth_colliders_torso", toggle=True)
                    sbox.operator("oasis_studio.preview_cloth_pins", icon="PINNED")

                abox_att = layout.box()
                abox_att.label(text="Socket Attachment Export")
                abox_att.prop(st, "attach_socket")
                abox_att.prop(st, "attach_physics_mode")
                abox_att.prop(st, "match_actor_skin")
                abox_att.operator("oasis_studio.export_socket_attachment", icon="EXPORT")

            elif st.active_tab == "ANIMATION":
                ikbox = layout.box()
                ikbox.label(text="Interactive Auto Reverse IK")
                ikbox.prop(st, "anim_auto_ik")
                ikbox.label(text="Press G on Hand/Foot to move chain; Scroll Wheel changes chain length", icon="INFO")

                kbox = layout.box()
                kbox.label(text="Apply Pose Adjustments (All Frames)")
                kbox.prop(st, "anim_apply_scope")
                krow = kbox.row(align=True)
                krow.operator("oasis_studio.bake_pose_offset_all_frames", icon="KEYFRAME_HLT")
                krow.operator("oasis_studio.reload_anim_clip", icon="FILE_REFRESH")

                abox = layout.box()
                abox.label(text=f"Clip & Timeline ({st.anim_editor_id or 'auto FormID'})")
                abox.prop(st, "anim_clip_vpath")
                abox.prop(st, "anim_clip_name")
                abox.prop(st, "anim_looping")
                abox.operator("oasis_studio.load_anim_clip", icon="ACTION")

            export_labels = {
                "BODYSLIDE": "Export & Sync Body",
                "HEAD_PARTS": "Export & Sync Head & Parts",
                "OUTFIT": "Export & Sync Outfit",
                "ANIMATION": "Export & Sync Animation",
            }
            fbox = layout.box()
            fbox.operator("oasis_studio.export_and_sync", text=export_labels.get(st.active_tab, "Export & Sync"), icon="EXPORT")
            fbox.label(text=st.status_msg)


    _CLASSES = (
        OasisMorphSliderItem,
        OasisStudioSceneProps,
        OASIS_OT_load_default_actor,
        OASIS_OT_reset_sliders,
        OASIS_OT_toggle_sculpt_lock,
        OASIS_OT_conform_outfit,
        OASIS_OT_spawn_body_shell,
        OASIS_OT_open_uv_guide,
        OASIS_OT_export_uv_layout,
        OASIS_OT_preview_cloth_pins,
        OASIS_OT_toggle_weight_paint,
        OASIS_OT_export_socket_attachment,
        OASIS_OT_load_anim_clip,
        OASIS_OT_bake_pose_offset_all_frames,
        OASIS_OT_reload_anim_clip,
        OASIS_OT_bake_additive_posture,
        OASIS_OT_export_head_attachment,
        OASIS_OT_export_and_sync,
        OASIS_PT_studio_main,
    )


    def register():
        for cls in _CLASSES:
            bpy.utils.register_class(cls)
        bpy.types.Scene.oasis_studio = bpy.props.PointerProperty(type=OasisStudioSceneProps)


    def unregister():
        if hasattr(bpy.types.Scene, "oasis_studio"):
            del bpy.types.Scene.oasis_studio
        for cls in reversed(_CLASSES):
            try:
                bpy.utils.unregister_class(cls)
            except Exception:
                pass

else:
    _CLASSES = ()

    def register():
        pass

    def unregister():
        pass
