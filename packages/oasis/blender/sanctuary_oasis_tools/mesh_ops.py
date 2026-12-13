"""Character mesh/texture GLB export and forge-pack world.opak build operators."""

from __future__ import annotations

import json
import os
import struct
import subprocess
from pathlib import Path
import bpy  # type: ignore[import-not-found]

from . import anim_ops, oasis_io
from .rig_ops import find_or_check_rig


_EXPORTING_ON_SAVE = False
_persistent = getattr(getattr(bpy.app, "handlers", None), "persistent", lambda fn: fn)


def _remap_glb_skin_to_oasis_skeleton(glb_path: Path, skel_path: Path) -> None:
    """Remap glTF skin joint indices in JOINTS_0 to Oasis skeleton.glb bone indices (0..N-1)."""
    if not skel_path.is_file() or not glb_path.is_file():
        return
    bone_index = {str(b["name"]): idx for idx, b in enumerate(oasis_io.parse_skeleton_yaml(skel_path))}
    if not bone_index:
        return
    raw = bytearray(glb_path.read_bytes())
    if len(raw) < 12 or raw[:4] != b"glTF":
        return
    offset = 12
    doc = None
    bin_start = None
    while offset + 8 <= len(raw):
        size, kind = struct.unpack_from("<2I", raw, offset)
        if kind == 0x4E4F534A:
            doc = json.loads(bytes(raw[offset + 8 : offset + 8 + size]).decode("utf-8").rstrip(" \0"))
        elif kind == 0x004E4942:
            bin_start = offset + 8
        offset += 8 + size
    if not doc or bin_start is None:
        return
    skins = doc.get("skins") or []
    nodes = doc.get("nodes") or []
    if not skins or not skins[0].get("joints"):
        return
    joint_map = {
        skin_idx: bone_index.get(str(nodes[node_idx].get("name", "")), 0)
        for skin_idx, node_idx in enumerate(skins[0]["joints"])
        if node_idx < len(nodes)
    }
    changed = False
    for mesh in doc.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            j_acc_idx = (prim.get("attributes") or {}).get("JOINTS_0")
            if j_acc_idx is None:
                continue
            acc = doc["accessors"][j_acc_idx]
            bv = doc["bufferViews"][acc["bufferView"]]
            comp = {5121: "B", 5123: "H", 5125: "I"}.get(acc["componentType"])
            if not comp:
                continue
            fmt = "<" + comp * 4
            item_sz = struct.calcsize("<" + comp) * 4
            stride = int(bv.get("byteStride", item_sz))
            base = bin_start + int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
            for i in range(acc["count"]):
                off = base + i * stride
                j0, j1, j2, j3 = struct.unpack_from(fmt, raw, off)
                struct.pack_into(
                    fmt,
                    raw,
                    off,
                    joint_map.get(j0, j0),
                    joint_map.get(j1, j1),
                    joint_map.get(j2, j2),
                    joint_map.get(j3, j3),
                )
            changed = True
    if changed:
        glb_path.write_bytes(bytes(raw))


def _export_mesh_objects_to_glb(
    context: bpy.types.Context,
    meshes: list[bpy.types.Object],
    out_path: Path,
    skel_yaml: Path,
) -> Path:
    """Export the given mesh objects (and any parent Armature) to an Oasis-ready GLB."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    view_layer = context.view_layer
    prev_active = view_layer.objects.active
    prev_mode = prev_active.mode if prev_active is not None else "OBJECT"
    prev_selected = [o for o in context.scene.objects if o.select_get()]

    if prev_active is not None and prev_mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass

    restore_hidden: list[tuple[bpy.types.Object, bool, bool]] = []
    try:
        for obj in context.scene.objects:
            obj.select_set(False)

        to_select: list[bpy.types.Object] = list(meshes)
        rig = find_or_check_rig(context)
        if rig is not None and any(m.type == "ARMATURE" for obj in meshes for m in obj.modifiers):
            to_select.append(rig)

        for obj in to_select:
            if obj.hide_viewport or obj.hide_get():
                restore_hidden.append((obj, bool(obj.hide_viewport), bool(obj.hide_get())))
                obj.hide_viewport = False
                obj.hide_set(False)
            obj.select_set(True)
        view_layer.objects.active = meshes[0]

        bpy.ops.export_scene.gltf(
            filepath=str(out_path),
            export_format="GLB",
            use_selection=True,
            export_yup=True,
            export_apply=False,
            export_tangents=True,
            export_normals=True,
            export_texcoords=True,
            export_materials="EXPORT",
            export_skins=True,
            export_morph=True,
            export_morph_normal=True,
            export_animations=False,
        )
        _remap_glb_skin_to_oasis_skeleton(out_path, skel_yaml)
    finally:
        for obj in context.scene.objects:
            try:
                obj.select_set(obj in prev_selected)
            except Exception:
                pass
        for obj, was_vp, was_hide in restore_hidden:
            try:
                obj.hide_viewport = was_vp
                obj.hide_set(was_hide)
            except Exception:
                pass
        if prev_active is not None:
            try:
                view_layer.objects.active = prev_active
                if prev_mode != "OBJECT":
                    bpy.ops.object.mode_set(mode=prev_mode)
            except Exception:
                pass
    return out_path


def export_model_from_scene(scene: bpy.types.Scene) -> list[Path]:
    """Export model or actor slot GLB(s) from a tracked .blend scene into its owning plugin."""
    repo = Path(scene.sanctuary_repo_root)
    plugin_dir = oasis_io.resolve_active_plugin_dir(repo, str(bpy.data.filepath or ""))
    skel_path = oasis_io.resolve_skeleton_path(repo)
    ctx = bpy.context
    exported: list[Path] = []

    raw_slots = scene.get("oasis_actor_slot_paths")
    if raw_slots:
        slot_map = json.loads(str(raw_slots))
        if not isinstance(slot_map, dict):
            return exported
        for slot_name, rel in slot_map.items():
            coll = bpy.data.collections.get(str(slot_name))
            if coll is None:
                continue
            meshes = [
                o for o in coll.all_objects
                if o.type == "MESH" and not o.get("oasis_preview_prop")
            ]
            visible = [o for o in meshes if not o.hide_viewport and not o.hide_get()]
            targets = visible or meshes
            if not targets:
                continue
            out_path = plugin_dir / str(rel).strip().lstrip("/\\")
            out_p = _export_mesh_objects_to_glb(ctx, targets, out_path, skel_path)
            if out_p.is_file():
                os.utime(out_p, None)
            exported.append(out_p)
        return exported

    rel = str(scene.get("oasis_model_glb_relpath") or "").strip().lstrip("/\\")
    if not rel:
        return exported
    meshes = [
        o for o in scene.objects
        if o.type == "MESH" and not o.get("oasis_preview_prop")
    ]
    visible = [o for o in meshes if not o.hide_viewport and not o.hide_get()]
    targets = visible or meshes
    if not targets:
        raise ValueError("No MESH objects in scene to export")
    out_p = _export_mesh_objects_to_glb(ctx, targets, plugin_dir / rel, skel_path)
    if out_p.is_file():
        os.utime(out_p, None)
    exported.append(out_p)
    return exported


@_persistent
def on_save_export_oasis_assets(_dummy=None) -> None:
    """Auto-export tracked Oasis Actor/Model/Outfit GLB(s) when saving a .blend in Blender GUI."""
    global _EXPORTING_ON_SAVE
    if bpy.app.background or _EXPORTING_ON_SAVE:
        return
    scene = getattr(bpy.context, "scene", None)
    if scene is None:
        return
    if not (scene.get("oasis_actor_slot_paths") or scene.get("oasis_model_glb_relpath")):
        return
    _EXPORTING_ON_SAVE = True
    try:
        exported = export_model_from_scene(scene)
        if exported:
            names = ", ".join(p.name for p in exported)
            print(f"[Sanctuary Oasis] Exported on save: {names}", flush=True)
    except Exception as exc:
        print(f"[Sanctuary Oasis] Save export skipped: {exc}", flush=True)
    finally:
        _EXPORTING_ON_SAVE = False


class SANCTUARY_OT_export_glb(bpy.types.Operator):
    """Export selected mesh(es) (and OasisHumanoid rig if skinned) as Oasis-ready GLB"""

    bl_idname = "sanctuary.export_glb"
    bl_label = "Export Selected to GLB"
    bl_options = {"REGISTER"}

    filepath_override: bpy.props.StringProperty(
        name="Override Output Path",
        default="",
        options={"HIDDEN"},
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        selected_meshes = [
            o for o in context.selected_objects if o.type == "MESH" and not o.get("oasis_preview_prop")
        ]
        if not selected_meshes:
            self.report({"ERROR"}, "Select at least one MESH object to export")
            return {"CANCELLED"}

        scene = context.scene
        repo = Path(scene.sanctuary_repo_root)
        if self.filepath_override:
            out_path = Path(self.filepath_override)
        else:
            rel = scene.sanctuary_mesh_export_relpath.strip().lstrip("/\\")
            if not rel:
                rel = f"meshes/custom/{selected_meshes[0].name}.glb"
            plugin_dir = oasis_io.resolve_active_plugin_dir(repo, str(bpy.data.filepath or ""))
            out_path = plugin_dir / rel

        skel_path = oasis_io.resolve_skeleton_path(repo)
        _export_mesh_objects_to_glb(context, selected_meshes, out_path, skel_path)
        self.report({"INFO"}, f"Exported GLB -> {out_path}")
        return {"FINISHED"}


class SANCTUARY_OT_pack_world(bpy.types.Operator):
    """Run forge-pack build on loadorder.yaml to recompile data/oasis/world.opak"""

    bl_idname = "sanctuary.pack_world"
    bl_label = "Pack world.opak"
    bl_options = {"REGISTER"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        rig = bpy.data.objects.get("OasisHumanoid")
        if rig is not None and rig.animation_data and rig.animation_data.action and rig.animation_data.action.get("oasis_editor_id"):
            try:
                anim_ops.export_clip_from_scene(context.scene)
            except Exception as exc:
                self.report({"WARNING"}, f"Skipped clip export: {exc}")
        if context.scene.get("oasis_model_glb_relpath") or context.scene.get("oasis_actor_slot_paths"):
            try:
                export_model_from_scene(context.scene)
            except Exception as exc:
                self.report({"WARNING"}, f"Skipped model export: {exc}")

        repo = Path(context.scene.sanctuary_repo_root)
        exe_name = "forge-pack.exe" if os.name == "nt" else "forge-pack"
        forge_exe = repo / "packages" / "oasis" / "engine" / "target" / "release" / exe_name
        if not forge_exe.is_file():
            forge_exe = repo / "packages" / "oasis" / "engine" / "target" / "debug" / exe_name
        if not forge_exe.is_file():
            self.report({"ERROR"}, f"{exe_name} not found under {repo / 'packages/oasis/engine/target'}")
            return {"CANCELLED"}

        loadorder = repo / "packages" / "oasis" / "plugins" / "loadorder.yaml"
        out_opak = repo / "data" / "oasis" / "world.opak"

        proc = subprocess.run(
            [str(forge_exe), "build", str(loadorder), "--out", str(out_opak), "--json"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=60,
        )
        try:
            payload = json.loads(proc.stdout)
        except Exception:
            payload = {}

        if proc.returncode != 0 or not payload.get("ok"):
            errs = payload.get("validation", {}).get("errors", [])
            msg = errs[0].get("message") if errs else (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
            self.report({"ERROR"}, f"forge-pack failed: {msg}")
            return {"CANCELLED"}

        rec_count = payload.get("validation", {}).get("record_count", "?")
        ms = payload.get("compile_ms", "?")
        self.report({"INFO"}, f"Packed world.opak ({rec_count} records in {ms} ms)")
        return {"FINISHED"}


class SANCTUARY_OT_sculpt_grab_stroke(bpy.types.Operator):
    """Temporarily activate Sculpt Grab brush for Shift+Left-Click drag, then restore previous brush"""

    bl_idname = "sanctuary.sculpt_grab_stroke"
    bl_label = "Sculpt Grab Stroke"
    bl_options = {"INTERNAL"}

    _prev_brush_name: str = ""

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context.mode == "SCULPT"

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        sculpt = getattr(context.tool_settings, "sculpt", None)
        brush = getattr(sculpt, "brush", None) if sculpt else None
        self._prev_brush_name = str(brush.name) if brush else ""
        try:
            bpy.ops.brush.asset_activate(
                asset_library_type="ESSENTIALS",
                relative_asset_identifier="brushes/essentials_brushes-mesh_sculpt.blend/Brush/Grab",
            )
        except Exception:
            pass
        bpy.ops.sculpt.brush_stroke("INVOKE_DEFAULT")
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            if self._prev_brush_name and self._prev_brush_name != "Grab":
                try:
                    bpy.ops.brush.asset_activate(
                        asset_library_type="ESSENTIALS",
                        relative_asset_identifier=f"brushes/essentials_brushes-mesh_sculpt.blend/Brush/{self._prev_brush_name}",
                    )
                except Exception:
                    pass
            return {"FINISHED"}
        if event.type in {"RIGHTMOUSE", "ESC"} and event.value == "PRESS":
            if self._prev_brush_name and self._prev_brush_name != "Grab":
                try:
                    bpy.ops.brush.asset_activate(
                        asset_library_type="ESSENTIALS",
                        relative_asset_identifier=f"brushes/essentials_brushes-mesh_sculpt.blend/Brush/{self._prev_brush_name}",
                    )
                except Exception:
                    pass
            return {"CANCELLED"}
        return {"PASS_THROUGH"}
