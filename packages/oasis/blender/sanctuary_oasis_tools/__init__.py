"""Sanctuary Oasis Tools — Blender 4.2+/5.3 Extension."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
import bpy  # type: ignore[import-not-found]
from . import anim_ops, mesh_ops, morph_ops, oasis_io, rig_ops, tex_ops


def _find_presets_dir(repo_root: str | Path | None = None) -> Path | None:
    local = Path(__file__).resolve().parent.parent / "presets"
    if local.is_dir():
        return local
    if repo_root:
        cand = Path(str(repo_root)) / "packages" / "oasis" / "blender" / "presets"
        if cand.is_dir():
            return cand
    return None


def _sync_preset_file(src: Path, dst: Path) -> bool:
    if not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst.read_bytes() == src.read_bytes():
        return False
    shutil.copy2(src, dst)
    return True


def apply_sanctuary_ui_presets(repo_root: str | Path | None = None) -> None:
    """Sync and activate Sanctuary Blender theme and Sanctuary_Native keyconfig."""
    scripts_dir = bpy.utils.user_resource("SCRIPTS")
    theme_path = os.path.join(scripts_dir, "presets", "interface_theme", "Sanctuary.xml")
    kc_path = os.path.join(scripts_dir, "presets", "keyconfig", "Sanctuary_Native.py")
    stale_kc = Path(scripts_dir) / "presets" / "keyconfig" / "Skyrim_Native.py"
    if stale_kc.is_file():
        stale_kc.unlink(missing_ok=True)

    presets_dir = _find_presets_dir(repo_root)
    theme_synced = False
    kc_synced = False
    if presets_dir is not None:
        theme_synced = _sync_preset_file(presets_dir / "Sanctuary.xml", Path(theme_path))
        kc_synced = _sync_preset_file(presets_dir / "Sanctuary_Native.py", Path(kc_path))

    if bpy.app.background:
        return

    prefs = bpy.context.preferences
    wm = bpy.context.window_manager
    changed = False

    if os.path.isfile(theme_path):
        cur_theme = getattr(prefs.themes[0], "filepath", "") if prefs.themes else ""
        if theme_synced or os.path.normpath(cur_theme or "") != os.path.normpath(theme_path):
            try:
                bpy.ops.script.execute_preset(
                    filepath=theme_path,
                    menu_idname="USERPREF_MT_interface_theme_presets",
                )
                changed = True
            except Exception:
                pass

    if os.path.isfile(kc_path):
        active_pref_kc = getattr(getattr(prefs, "keymap", None), "active_keyconfig", "")
        active_wm_kc = getattr(getattr(wm.keyconfigs, "active", None), "name", "")
        if kc_synced or active_pref_kc != "Sanctuary_Native" or active_wm_kc != "Sanctuary_Native":
            try:
                bpy.ops.preferences.keyconfig_activate(filepath=kc_path)
                if kc_synced or active_pref_kc != "Sanctuary_Native":
                    changed = True
            except Exception:
                pass

    if changed:
        try:
            bpy.ops.wm.save_userpref()
        except Exception:
            pass


def _deferred_apply_presets() -> None:
    scene = getattr(bpy.context, "scene", None)
    repo_root = getattr(scene, "sanctuary_repo_root", None) if scene is not None else None
    apply_sanctuary_ui_presets(repo_root)
    return None


_CLIP_ENUM_CACHE: list[tuple[str, str, str]] = [("idle_breathe", "idle_breathe", "Default idle clip")]
_MORPH_ENUM_CACHE: list[tuple[str, str, str]] = [
    ("NONE", "(No Body Morphs)", "Import a base or reference body first"),
]


def _clip_enum_items(self, context) -> list[tuple[str, str, str]]:
    global _CLIP_ENUM_CACHE
    try:
        repo = Path(context.scene.sanctuary_repo_root)
        plugins_dir = repo / "packages" / "oasis" / "plugins"
        clips = oasis_io.list_animation_clips(plugins_dir)
        if clips:
            _CLIP_ENUM_CACHE = [
                (
                    str(c["clip_name"]),
                    f"{c['clip_name']}  [{c.get('category', 'Clip')}]",
                    f"{c.get('editor_id', '')} ({c.get('duration_s', 1.0)}s)",
                )
                for c in clips
            ]
    except Exception:
        pass
    return _CLIP_ENUM_CACHE


def _morph_enum_items(self, context) -> list[tuple[str, str, str]]:
    global _MORPH_ENUM_CACHE
    try:
        body_obj = morph_ops.find_reference_body(context)
        if body_obj is not None and getattr(body_obj.data, "shape_keys", None):
            blocks = body_obj.data.shape_keys.key_blocks[1:]
            if blocks:
                _MORPH_ENUM_CACHE = [
                    (str(kb.name), str(kb.name), f"Preview {kb.name} across body & clothing")
                    for kb in blocks
                ]
                return _MORPH_ENUM_CACHE
    except Exception:
        pass
    _MORPH_ENUM_CACHE = [("NONE", "(No Body Morphs)", "Import a base or reference body first")]
    return _MORPH_ENUM_CACHE


class SANCTUARY_PT_main_panel(bpy.types.Panel):
    """Sanctuary Oasis Tools sidebar in the 3D Viewport"""

    bl_label = "Sanctuary Oasis"
    bl_idname = "SANCTUARY_PT_main_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Sanctuary"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        scene = context.scene

        box_repo = layout.box()
        box_repo.label(text="1. Repo & Rig", icon="ARMATURE_DATA")
        box_repo.prop(scene, "sanctuary_repo_root", text="Repo")
        box_repo.operator("sanctuary.import_rig", icon="OUTLINER_OB_ARMATURE")
        rig = rig_ops.find_or_check_rig(context)
        if rig is not None and rig.pose is not None and hasattr(rig.pose, "use_auto_ik"):
            box_repo.prop(rig.pose, "use_auto_ik", text="Auto IK (Hands / Feet / Spine)")
        if rig is not None and getattr(rig.data, "collections", None):
            vis_box = box_repo.box()
            vis_box.label(text="Rig Bone Visibility", icon="BONE_DATA")
            for pair_row in (
                (("Core Rig", "Core"), ("Softbody", "Softbody"), ("Hair", "Hair")),
                (("Wings", "Wings"), ("Cloth", "Cloth"), ("Attach / Equip", "Equip")),
            ):
                r_vis = vis_box.row(align=True)
                for col_name, short_lbl in pair_row:
                    coll = rig.data.collections.get(col_name)
                    if coll is not None:
                        r_vis.prop(coll, "is_visible", text=short_lbl, toggle=True)
        row = box_repo.row(align=True)
        row.prop(scene, "sanctuary_actor_preset", text="")
        row.operator("sanctuary.import_actor_meshes", text="Import Meshes", icon="MESH_DATA")
        op_base = box_repo.operator("sanctuary.import_base_body", text="Base Body", icon="OUTLINER_OB_MESH")
        op_base.as_reference = False

        box_outfit = layout.box()
        box_outfit.label(text="Outfit & Morph Studio", icon="MOD_CLOTH")
        op_ref = box_outfit.operator("sanctuary.import_base_body", text="Import Ref Body", icon="OUTLINER_OB_MESH")
        op_ref.as_reference = True
        row_w = box_outfit.row(align=True)
        row_w.prop(scene, "sanctuary_transfer_weights", text="Transfer Weights")
        row_w.prop(scene, "sanctuary_preserve_cloth_weights", text="Preserve Cloth*")
        box_outfit.operator("sanctuary.conform_clothing", text="Conform Clothing to Body", icon="MOD_MESHDEFORM")
        row_p = box_outfit.row(align=True)
        row_p.prop(scene, "sanctuary_morph_preview_name", text="")
        row_p.prop(scene, "sanctuary_morph_preview_weight", text="Weight", slider=True)

        box_anim = layout.box()
        box_anim.label(text="2. Animations (YAML)", icon="ACTION")
        box_anim.prop(scene, "sanctuary_clip_name", text="Clip")
        row_a = box_anim.row(align=True)
        row_a.operator("sanctuary.import_clip", text="Import Clip", icon="IMPORT")
        row_a.operator("sanctuary.export_clip", text="Export Clip", icon="EXPORT")
        box_anim.operator("sanctuary.offset_bone_keys", text="Apply Relative Offset (Shift+I)", icon="KEYFRAME_HLT")
        box_anim.operator("sanctuary.save_attach_node", text="Save Attachment to Plugin", icon="EMPTY_ARROWS")
        box_anim.prop(scene, "sanctuary_sample_step", text="Sample Step (frames)")

        box_mesh = layout.box()
        box_mesh.label(text="3. Meshes & PBR Textures", icon="MESH_CUBE")
        box_mesh.prop(scene, "sanctuary_mesh_export_relpath", text="Asset Path")
        box_mesh.operator("sanctuary.export_glb", icon="EXPORT")
        row_b = box_mesh.row(align=True)
        row_b.prop(scene, "sanctuary_bake_resolution", text="Size")
        row_b.prop(scene, "sanctuary_bake_ao_distance", text="AO (m)")
        box_mesh.operator("sanctuary.bake_pbr_maps", icon="RENDER_STILL")

        box_pack = layout.box()
        box_pack.label(text="4. Build & Test in Game", icon="PACKAGE")
        box_pack.operator("sanctuary.pack_world", icon="FILE_REFRESH")


_CLASSES = (
    rig_ops.SANCTUARY_OT_import_rig,
    rig_ops.SANCTUARY_OT_import_base_body,
    rig_ops.SANCTUARY_OT_import_actor_meshes,
    rig_ops.SANCTUARY_OT_save_attach_node,
    morph_ops.SANCTUARY_OT_conform_clothing,
    anim_ops.SANCTUARY_OT_import_clip,
    anim_ops.SANCTUARY_OT_export_clip,
    anim_ops.SANCTUARY_OT_offset_bone_keys,
    mesh_ops.SANCTUARY_OT_export_glb,
    tex_ops.SANCTUARY_OT_bake_pbr_maps,
    mesh_ops.SANCTUARY_OT_pack_world,
    mesh_ops.SANCTUARY_OT_sculpt_grab_stroke,
    SANCTUARY_PT_main_panel,
)


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sanctuary_repo_root = bpy.props.StringProperty(
        name="LM-Sanctuary Repo Root",
        subtype="DIR_PATH",
        default=str(Path(__file__).resolve().parents[4]),
    )
    bpy.types.Scene.sanctuary_actor_preset = bpy.props.EnumProperty(
        name="Actor Preset",
        items=[
            ("female", "Female (Sebile)", "Import female body/head + Sebile wings & ears"),
            ("male", "Male (Visitor)", "Import male body/head/genitals"),
        ],
        default="female",
    )
    bpy.types.Scene.sanctuary_clip_name = bpy.props.EnumProperty(
        name="Oasis Clip",
        items=_clip_enum_items,
    )
    bpy.types.Scene.sanctuary_sample_step = bpy.props.IntProperty(
        name="Sample Step",
        description="Frame interval when sampling Blender Action to Oasis YAML",
        default=1,
        min=1,
        max=10,
    )
    bpy.types.Scene.sanctuary_mesh_export_relpath = bpy.props.StringProperty(
        name="Plugin GLB Path",
        description="Relative path inside the active Oasis plugin/",
        default="meshes/actors/humanoid/female_body.glb",
    )
    bpy.types.Scene.sanctuary_bake_resolution = bpy.props.EnumProperty(
        name="Bake Resolution",
        description="Pixel size of baked Oasis Diffuse, Normal, and PBR (R=SSS, G=Roughness, B=AO) PNGs",
        items=[
            ("512", "512", "Fast prop atlas (512x512)"),
            ("1024", "1024", "Standard prop atlas (1024x1024)"),
            ("2048", "2048", "Hero / room atlas (2048x2048)"),
        ],
        default="1024",
    )
    bpy.types.Scene.sanctuary_bake_ao_distance = bpy.props.FloatProperty(
        name="AO Distance (m)",
        description="Crevice ambient occlusion ray distance in meters (0.45 props, 0.95 rooms)",
        default=0.45,
        min=0.05,
        max=5.0,
    )
    bpy.types.Scene.sanctuary_transfer_weights = bpy.props.BoolProperty(
        name="Transfer Weights",
        description="Transfer top-4 vertex weights from reference body to clothing",
        default=True,
    )
    bpy.types.Scene.sanctuary_preserve_cloth_weights = bpy.props.BoolProperty(
        name="Preserve Cloth* Weights",
        description="Keep existing Cloth* simulation vertex weights untouched when conforming",
        default=True,
    )
    bpy.types.Scene.sanctuary_morph_preview_name = bpy.props.EnumProperty(
        name="Preview Morph",
        description="Body Shape Key to preview across body and conformed clothing",
        items=_morph_enum_items,
        update=morph_ops.sync_morph_preview,
    )
    bpy.types.Scene.sanctuary_morph_preview_weight = bpy.props.FloatProperty(
        name="Preview Weight",
        description="Live morph preview weight (0..1)",
        default=0.0,
        min=0.0,
        max=1.0,
        update=morph_ops.sync_morph_preview,
    )
    handlers = getattr(bpy.app, "handlers", None)
    if handlers is not None and hasattr(handlers, "save_post"):
        if mesh_ops.on_save_export_oasis_assets not in handlers.save_post:
            handlers.save_post.append(mesh_ops.on_save_export_oasis_assets)
    if not bpy.app.background and hasattr(bpy.app, "timers"):
        if not bpy.app.timers.is_registered(_deferred_apply_presets):
            bpy.app.timers.register(_deferred_apply_presets, first_interval=0.15)


def unregister() -> None:
    handlers = getattr(bpy.app, "handlers", None)
    if handlers is not None and hasattr(handlers, "save_post"):
        while mesh_ops.on_save_export_oasis_assets in handlers.save_post:
            handlers.save_post.remove(mesh_ops.on_save_export_oasis_assets)
    if hasattr(bpy.app, "timers"):
        try:
            if bpy.app.timers.is_registered(_deferred_apply_presets):
                bpy.app.timers.unregister(_deferred_apply_presets)
        except Exception:
            pass
    for prop in (
        "sanctuary_morph_preview_weight",
        "sanctuary_morph_preview_name",
        "sanctuary_preserve_cloth_weights",
        "sanctuary_transfer_weights",
        "sanctuary_bake_ao_distance",
        "sanctuary_bake_resolution",
        "sanctuary_mesh_export_relpath",
        "sanctuary_sample_step",
        "sanctuary_clip_name",
        "sanctuary_actor_preset",
        "sanctuary_repo_root",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    for cls in reversed(_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
