"""Oasis PBR texture atlas baker (Cycles GPU/CPU) for Blender UI and headless CLI.

Produces the 3 PNG maps expected by Oasis `elemental_pbr.wgsl`:
  - `{slug}_d.png`   : Base Color / Albedo (sRGB RGBA8, baked via EMIT so metals never bake black)
  - `{slug}_n.png`   : Tangent-space Normal (Non-Color RGBA8, OpenGL +X +Y +Z)
  - `{slug}_pbr.png` : Packed PBR (R=162 neutral SSS, G=Roughness, B=Crevice AO, A=255)

Can be invoked as a Blender operator (`bpy.ops.sanctuary.bake_pbr_maps`) or headless:
  blender -b --factory-startup -P tex_ops.py -- --input prop.glb --out-dir out/ --slug prop
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import bpy  # type: ignore[import-not-found]

_NEUTRAL_SSS_FLOAT = 162.0 / 255.0  # 0.65 + (162/255)*0.55 ~= 1.0 in elemental_pbr.wgsl
_TMP_NODE_PREFIX = "__oasis_bake_"


def _configure_cycles_device(scene: bpy.types.Scene, samples: int) -> str:
    scene.render.engine = "CYCLES"
    scene.cycles.samples = max(4, int(samples))
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.use_denoising = False
    scene.cycles.max_bounces = 2
    scene.cycles.diffuse_bounces = 1
    scene.cycles.glossy_bounces = 1
    scene.render.bake.margin = 8
    scene.render.bake.margin_type = "EXTEND"
    scene.render.bake.use_clear = True
    scene.render.bake.use_selected_to_active = False

    backend_used = "CPU"
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev_type in ("HIP", "OPTIX", "CUDA", "METAL"):
            try:
                prefs.compute_device_type = dev_type
                prefs.get_devices()
                gpu_devs = [d for d in prefs.devices if d.type == dev_type]
                if gpu_devs:
                    for d in prefs.devices:
                        d.use = d.type == dev_type
                    scene.cycles.device = "GPU"
                    backend_used = dev_type
                    break
            except Exception:
                continue
        if backend_used == "CPU":
            scene.cycles.device = "CPU"
    except Exception:
        scene.cycles.device = "CPU"
    return backend_used


def _ensure_uv_atlas(objects: list[bpy.types.Object], *, force_repack: bool = False) -> bool:
    """Ensure all target meshes have UVs; Smart UV Project together when missing or repacking."""
    needs_uv = force_repack or any(not o.data.uv_layers for o in objects)
    if not needs_uv:
        return False

    bpy.ops.object.select_all(action="DESELECT")
    for o in objects:
        if not o.data.uv_layers:
            o.data.uv_layers.new(name="UVMap")
        o.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(
        angle_limit=math.radians(66.0),
        island_margin=0.015,
        area_weight=0.0,
        correct_aspect=True,
        scale_to_bounds=True,
    )
    bpy.ops.object.mode_set(mode="OBJECT")
    return True


def _ensure_materials(objects: list[bpy.types.Object]) -> list[bpy.types.Material]:
    mats: list[bpy.types.Material] = []
    seen: set[int] = set()
    for obj in objects:
        if not obj.data.materials:
            m = bpy.data.materials.new(name=f"{obj.name}_mat")
            m.use_nodes = True
            obj.data.materials.append(m)
        for slot in obj.material_slots:
            m = slot.material
            if m is None:
                continue
            if not m.use_nodes:
                m.use_nodes = True
            if id(m) not in seen:
                seen.add(id(m))
                mats.append(m)
    return mats


def _find_output_and_bsdf(nt: bpy.types.NodeTree) -> tuple[bpy.types.Node, bpy.types.Node | None]:
    out_node = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None)
    if out_node is None:
        out_node = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out_node is None:
        out_node = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    return out_node, bsdf


def _set_bake_target(mats: list[bpy.types.Material], img: bpy.types.Image) -> None:
    for m in mats:
        nt = m.node_tree
        tex = nt.nodes.get(f"{_TMP_NODE_PREFIX}target")
        if tex is None:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.name = f"{_TMP_NODE_PREFIX}target"
        tex.image = img
        for n in nt.nodes:
            n.select = False
        tex.select = True
        nt.nodes.active = tex


def _save_image_png(img: bpy.types.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.filepath_raw = str(path)
    img.file_format = "PNG"
    img.save()


def bake_selected_to_oasis_pbr(
    objects: list[bpy.types.Object],
    out_dir: Path,
    slug: str,
    *,
    resolution: int = 1024,
    ao_distance: float = 0.45,
    samples: int = 32,
    force_repack_uvs: bool = False,
    export_glb_path: Path | None = None,
) -> dict[str, Any]:
    """Bake diffuse, tangent normal, and Oasis-packed PBR (R=SSS, G=Roughness, B=AO) PNGs."""
    mesh_objs = [o for o in objects if o and o.type == "MESH"]
    if not mesh_objs:
        raise ValueError("Select at least one MESH object to bake Oasis PBR maps")

    res = max(128, min(4096, int(resolution)))
    scene = bpy.context.scene
    prev_engine = scene.render.engine
    prev_samples = getattr(scene.cycles, "samples", 32)
    prev_cm = scene.view_settings.view_transform

    uvs_generated = _ensure_uv_atlas(mesh_objs, force_repack=force_repack_uvs or len(mesh_objs) > 1)
    mats = _ensure_materials(mesh_objs)
    backend = _configure_cycles_device(scene, samples)

    # Save original material output links so we restore the .blend cleanly in finally
    saved_surface: list[tuple[bpy.types.NodeTree, bpy.types.Node, bpy.types.NodeSocket | None]] = []
    for m in mats:
        nt = m.node_tree
        out_node, _ = _find_output_and_bsdf(nt)
        surf_in = out_node.inputs["Surface"]
        orig_from = surf_in.links[0].from_socket if surf_in.is_linked else None
        saved_surface.append((nt, out_node, orig_from))

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    diff_path = out_dir / f"{slug}_d.png"
    norm_path = out_dir / f"{slug}_n.png"
    pbr_path = out_dir / f"{slug}_pbr.png"

    tmp_imgs: list[bpy.types.Image] = []
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for o in mesh_objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = mesh_objs[0]

        # 1. Albedo / Base Color via EMIT (handles metals Metallic=1.0 without baking black!)
        diff_img = bpy.data.images.new(f"{_TMP_NODE_PREFIX}d", width=res, height=res, alpha=True, float_buffer=False)
        diff_img.colorspace_settings.name = "sRGB"
        tmp_imgs.append(diff_img)
        for m in mats:
            nt = m.node_tree
            out_node, bsdf = _find_output_and_bsdf(nt)
            emit = nt.nodes.new("ShaderNodeEmission")
            emit.name = f"{_TMP_NODE_PREFIX}emit_d"
            if bsdf is not None:
                bc_in = bsdf.inputs["Base Color"]
                if bc_in.is_linked:
                    nt.links.new(bc_in.links[0].from_socket, emit.inputs["Color"])
                else:
                    emit.inputs["Color"].default_value = tuple(bc_in.default_value)
            else:
                emit.inputs["Color"].default_value = (0.75, 0.75, 0.75, 1.0)
            nt.links.new(emit.outputs["Emission"], out_node.inputs["Surface"])
        _set_bake_target(mats, diff_img)
        bpy.ops.object.bake(type="EMIT")
        _save_image_png(diff_img, diff_path)

        # Restore original shaders for Normal & Roughness passes
        for nt, out_node, orig_from in saved_surface:
            if orig_from is not None:
                nt.links.new(orig_from, out_node.inputs["Surface"])

        # 2. Tangent-space Normal (OpenGL +X, +Y, +Z)
        norm_img = bpy.data.images.new(f"{_TMP_NODE_PREFIX}n", width=res, height=res, alpha=True, float_buffer=False)
        norm_img.colorspace_settings.name = "Non-Color"
        tmp_imgs.append(norm_img)
        scene.render.bake.normal_space = "TANGENT"
        scene.render.bake.normal_r = "POS_X"
        scene.render.bake.normal_g = "POS_Y"
        scene.render.bake.normal_b = "POS_Z"
        _set_bake_target(mats, norm_img)
        bpy.ops.object.bake(type="NORMAL")
        _save_image_png(norm_img, norm_path)

        # 3. Roughness pass (linear)
        rough_img = bpy.data.images.new(f"{_TMP_NODE_PREFIX}r", width=res, height=res, alpha=False, float_buffer=True)
        rough_img.colorspace_settings.name = "Non-Color"
        tmp_imgs.append(rough_img)
        _set_bake_target(mats, rough_img)
        bpy.ops.object.bake(type="ROUGHNESS")

        # 4. Crevice AO via ShaderNodeAmbientOcclusion -> EMIT (safe for enclosed interiors!)
        ao_img = bpy.data.images.new(f"{_TMP_NODE_PREFIX}ao", width=res, height=res, alpha=False, float_buffer=True)
        ao_img.colorspace_settings.name = "Non-Color"
        tmp_imgs.append(ao_img)
        for m in mats:
            nt = m.node_tree
            out_node, _ = _find_output_and_bsdf(nt)
            ao_node = nt.nodes.new("ShaderNodeAmbientOcclusion")
            ao_node.name = f"{_TMP_NODE_PREFIX}ao_node"
            ao_node.samples = 16
            ao_node.inputs["Distance"].default_value = max(0.05, float(ao_distance))
            emit_ao = nt.nodes.new("ShaderNodeEmission")
            emit_ao.name = f"{_TMP_NODE_PREFIX}emit_ao"
            nt.links.new(ao_node.outputs["AO"], emit_ao.inputs["Color"])
            nt.links.new(emit_ao.outputs["Emission"], out_node.inputs["Surface"])
        _set_bake_target(mats, ao_img)
        bpy.ops.object.bake(type="EMIT")

        # 5. Pack Oasis PBR: R=162/255 (neutral SSS), G=Roughness, B=AO, A=1.0
        pbr_img = bpy.data.images.new(f"{_TMP_NODE_PREFIX}pbr", width=res, height=res, alpha=True, float_buffer=False)
        pbr_img.colorspace_settings.name = "Non-Color"
        tmp_imgs.append(pbr_img)
        try:
            import numpy as np  # Blender ships numpy

            n_px = res * res
            r_arr = np.empty(n_px * 4, dtype=np.float32)
            ao_arr = np.empty(n_px * 4, dtype=np.float32)
            rough_img.pixels.foreach_get(r_arr)
            ao_img.pixels.foreach_get(ao_arr)
            out_arr = np.empty((n_px, 4), dtype=np.float32)
            out_arr[:, 0] = _NEUTRAL_SSS_FLOAT
            out_arr[:, 1] = np.clip(r_arr[0::4], 0.0, 1.0)
            out_arr[:, 2] = np.clip(ao_arr[0::4], 0.0, 1.0)
            out_arr[:, 3] = 1.0
            pbr_img.pixels.foreach_set(out_arr.ravel())
        except Exception:
            r_px = list(rough_img.pixels)
            ao_px = list(ao_img.pixels)
            packed = [0.0] * (res * res * 4)
            for i in range(0, res * res * 4, 4):
                packed[i] = _NEUTRAL_SSS_FLOAT
                packed[i + 1] = min(1.0, max(0.0, r_px[i]))
                packed[i + 2] = min(1.0, max(0.0, ao_px[i]))
                packed[i + 3] = 1.0
            pbr_img.pixels.foreach_set(packed)
        pbr_img.update()
        _save_image_png(pbr_img, pbr_path)
    finally:
        # Restore every material tree and clean up temporary nodes & images
        for nt, out_node, orig_from in saved_surface:
            for link in list(out_node.inputs["Surface"].links):
                nt.links.remove(link)
            if orig_from is not None:
                nt.links.new(orig_from, out_node.inputs["Surface"])
            for node in list(nt.nodes):
                if node.name.startswith(_TMP_NODE_PREFIX):
                    nt.nodes.remove(node)
        for img in tmp_imgs:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass
        scene.render.engine = prev_engine
        try:
            scene.cycles.samples = prev_samples
            scene.view_settings.view_transform = prev_cm
        except Exception:
            pass

    exported_glb: str | None = None
    if export_glb_path is not None:
        export_glb_path = Path(export_glb_path)
        export_glb_path.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        for o in mesh_objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = mesh_objs[0]
        bpy.ops.export_scene.gltf(
            filepath=str(export_glb_path),
            export_format="GLB",
            use_selection=True,
            export_yup=True,
            export_apply=True,
            export_normals=True,
            export_tangents=True,
            export_texcoords=True,
            export_materials="EXPORT",
            export_animations=False,
        )
        exported_glb = str(export_glb_path)

    return {
        "ok": True,
        "backend": backend,
        "resolution": res,
        "uvs_generated": uvs_generated,
        "diffuse_path": str(diff_path),
        "normal_path": str(norm_path),
        "pbr_path": str(pbr_path),
        "exported_glb": exported_glb,
    }


class SANCTUARY_OT_bake_pbr_maps(bpy.types.Operator):
    """Bake Oasis Diffuse, Normal, and packed PBR (R=SSS, G=Roughness, B=AO) PNG maps for selected meshes"""

    bl_idname = "sanctuary.bake_pbr_maps"
    bl_label = "Bake Oasis PBR Maps"
    bl_options = {"REGISTER"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        selected_meshes = [
            o for o in context.selected_objects if o.type == "MESH" and not o.get("oasis_preview_prop")
        ]
        if not selected_meshes:
            self.report({"ERROR"}, "Select at least one MESH object to bake PBR maps")
            return {"CANCELLED"}

        scene = context.scene
        repo = Path(scene.sanctuary_repo_root)
        slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in selected_meshes[0].name) or "asset"
        from . import oasis_io

        plugin_dir = oasis_io.resolve_active_plugin_dir(repo, str(bpy.data.filepath or ""))
        out_dir = plugin_dir / "textures" / "forged"
        res = int(getattr(scene, "sanctuary_bake_resolution", "1024"))
        ao_dist = float(getattr(scene, "sanctuary_bake_ao_distance", 0.45))

        try:
            info = bake_selected_to_oasis_pbr(
                selected_meshes,
                out_dir,
                slug,
                resolution=res,
                ao_distance=ao_dist,
                samples=32,
            )
        except Exception as exc:
            self.report({"ERROR"}, f"PBR bake failed: {exc}")
            return {"CANCELLED"}

        self.report(
            {"INFO"},
            f"Baked {res}px Oasis PBR ({info['backend']}) -> {out_dir / f'{slug}_{{d,n,pbr}}.png'}",
        )
        return {"FINISHED"}


def _cli_main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Headless Oasis Cycles PBR Atlas Baker")
    parser.add_argument("--input", required=True, help="Input .blend or .glb path")
    parser.add_argument("--out-dir", required=True, help="Directory for {slug}_{d,n,pbr}.png")
    parser.add_argument("--slug", required=True, help="Output file prefix slug")
    parser.add_argument("--resolution", type=int, default=1024)
    parser.add_argument("--ao-distance", type=float, default=0.45)
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--repack-uvs", action="store_true")
    parser.add_argument("--export-glb", default="", help="Optional path to re-export UV-unwrapped .glb")
    args = parser.parse_args(argv)

    inp = Path(args.input).resolve()
    if not inp.is_file():
        raise FileNotFoundError(f"Input file not found: {inp}")

    if inp.suffix.lower() == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(inp))
    elif inp.suffix.lower() in (".glb", ".gltf"):
        bpy.ops.object.select_all(action="SELECT")
        bpy.ops.object.delete(use_global=False)
        bpy.ops.import_scene.gltf(filepath=str(inp))
    else:
        raise ValueError(f"Unsupported input format for PBR bake: {inp.suffix} (expected .blend or .glb)")

    mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    result = bake_selected_to_oasis_pbr(
        mesh_objs,
        Path(args.out_dir),
        args.slug,
        resolution=args.resolution,
        ao_distance=args.ao_distance,
        samples=args.samples,
        force_repack_uvs=bool(args.repack_uvs),
        export_glb_path=Path(args.export_glb) if args.export_glb else None,
    )
    print("OASIS_BAKE_RESULT:" + json.dumps(result, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raw_argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    sys.exit(_cli_main(raw_argv))
