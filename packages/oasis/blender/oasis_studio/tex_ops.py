"""Standalone headless Cycles PBR map baker CLI for Oasis Studio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import bpy


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--resolution", type=int, default=1024)
    ap.add_argument("--ao-distance", type=float, default=0.45)
    ap.add_argument("--samples", type=int, default=32)
    ap.add_argument("--repack-uvs", action="store_true")
    ap.add_argument("--export-glb", default="")
    args = ap.parse_args(argv)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    in_path = Path(args.input).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if in_path.suffix.lower() == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(in_path))
    else:
        bpy.ops.import_scene.gltf(filepath=str(in_path), disable_bone_shape=True, merge_vertices=False)

    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No mesh objects found in {in_path}")
    obj = meshes[0]
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    if args.repack_uvs or not obj.data.uv_layers:
        try:
            from .rig_ops import safe_mode_set
        except ImportError:
            from rig_ops import safe_mode_set  # type: ignore[no-redef]
        safe_mode_set(bpy.context, "EDIT", obj)
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(island_margin=0.01)
        safe_mode_set(bpy.context, "OBJECT", obj)

    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = max(4, int(args.samples))

    res = int(args.resolution)
    out_d = out_dir / f"{args.slug}_d.png"
    out_n = out_dir / f"{args.slug}_n.png"
    out_pbr = out_dir / f"{args.slug}_pbr.png"

    def _bake_pass(bake_type: str, out_path: Path, pass_filter: set[str] | None = None) -> None:
        img = bpy.data.images.new(out_path.stem, width=res, height=res, alpha=True)
        img.filepath_raw = str(out_path)
        img.file_format = "PNG"
        for mat in obj.data.materials:
            if not mat or not mat.use_nodes:
                continue
            nt = mat.node_tree
            node = nt.nodes.new("ShaderNodeTexImage")
            node.image = img
            nt.nodes.active = node
        if pass_filter:
            bpy.ops.object.bake(type=bake_type, pass_filter=pass_filter, margin=4)
        else:
            bpy.ops.object.bake(type=bake_type, margin=4)
        img.save()

    _bake_pass("DIFFUSE", out_d, pass_filter={"COLOR"})
    _bake_pass("NORMAL", out_n)
    _bake_pass("ROUGHNESS", out_pbr)

    if args.export_glb:
        bpy.ops.export_scene.gltf(filepath=str(Path(args.export_glb).resolve()), export_format="GLB", use_selection=True)

    print("OASIS_BAKE_RESULT:" + json.dumps({"ok": True, "diffuse": str(out_d), "normal": str(out_n), "pbr": str(out_pbr)}))


if __name__ == "__main__":
    main()
