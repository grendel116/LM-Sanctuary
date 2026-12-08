"""Sanctuary Oasis Tools — Blender 4.2+/5.3 Extension."""

from __future__ import annotations

from pathlib import Path
import bpy  # type: ignore[import-not-found]
from bpy.app.handlers import persistent  # type: ignore[import-not-found]

from . import anim_ops, mesh_ops, oasis_io, rig_ops, tex_ops


_SAVING_YAML_GUARD = False


@persistent
def _on_blend_saved(_dummy) -> None:
    global _SAVING_YAML_GUARD
    if _SAVING_YAML_GUARD:
        return
    blend_fp = str(bpy.data.filepath or "").replace("\\", "/")
    scene = getattr(bpy.context, "scene", None) or (bpy.data.scenes[0] if bpy.data.scenes else None)
    if scene is None:
        return
    if "/staging.oesl/animations/" in blend_fp:
        rig = bpy.data.objects.get("OasisHumanoid")
        if rig is None or not rig.animation_data or not rig.animation_data.action:
            return
        if not rig.animation_data.action.get("oasis_editor_id"):
            return
        _SAVING_YAML_GUARD = True
        try:
            anim_ops.export_clip_from_scene(scene)
            rig_ops.export_attach_node_from_scene(scene)
        except Exception:
            pass
        finally:
            _SAVING_YAML_GUARD = False
    elif "/staging.oesl/meshes/blends/" in blend_fp and (
        scene.get("oasis_model_glb_relpath") or scene.get("oasis_actor_slot_paths")
    ):
        _SAVING_YAML_GUARD = True
        try:
            mesh_ops.export_model_from_scene(scene)
        except Exception as exc:
            print(f"[sanctuary_oasis_tools] Model auto-export failed: {exc}")
        finally:
            _SAVING_YAML_GUARD = False

_CLIP_ENUM_CACHE: list[tuple[str, str, str]] = [("idle_breathe", "idle_breathe", "Default idle clip")]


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
        row = box_repo.row(align=True)
        row.prop(scene, "sanctuary_actor_preset", text="")
        row.operator("sanctuary.import_actor_meshes", text="Import Meshes", icon="MESH_DATA")

        box_anim = layout.box()
        box_anim.label(text="2. Animations (YAML)", icon="ACTION")
        box_anim.prop(scene, "sanctuary_clip_name", text="Clip")
        row_a = box_anim.row(align=True)
        row_a.operator("sanctuary.import_clip", text="Import Clip", icon="IMPORT")
        row_a.operator("sanctuary.export_clip", text="Export Override", icon="EXPORT")
        box_anim.operator("sanctuary.offset_bone_keys", text="Apply Relative Offset (Shift+I)", icon="KEYFRAME_HLT")
        box_anim.operator("sanctuary.save_attach_node", text="Save Attachment to Staging", icon="EMPTY_ARROWS")
        box_anim.prop(scene, "sanctuary_sample_step", text="Sample Step (frames)")

        box_mesh = layout.box()
        box_mesh.label(text="3. Meshes & PBR Textures", icon="MESH_CUBE")
        box_mesh.prop(scene, "sanctuary_mesh_export_relpath", text="Staging Path")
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
    rig_ops.SANCTUARY_OT_import_actor_meshes,
    rig_ops.SANCTUARY_OT_save_attach_node,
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
        default=r"c:\LLM\LM-Sanctuary",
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
        name="Staging GLB Path",
        description="Relative path inside packages/oasis/plugins/staging.oesl/",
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
    if _on_blend_saved not in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.append(_on_blend_saved)


def unregister() -> None:
    if _on_blend_saved in bpy.app.handlers.save_post:
        bpy.app.handlers.save_post.remove(_on_blend_saved)
    for prop in (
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
