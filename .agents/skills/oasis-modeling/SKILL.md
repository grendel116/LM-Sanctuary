---
name: oasis-modeling
title: Oasis Blender 3D Modeling & Texturing
description: Conversational Blender modeling, Blender Lab MCP, Cycles PBR baking, and loose GLB overrides for Oasis.
---
# Oasis Blender 3D Modeling & Texturing

## Coordinate & Material Conventions
- **Units & Up-Axis:** Author in native Blender **Z-up** meters (`1 unit = 1m`) with the mesh base resting at `Z = 0`.
- **Materials:** Assign Principled BSDF materials whose names match the Form record `parts:` keys so textures bind cleanly.
- **Loose `.glb` Overrides:** `OasisVfs` resolves `mesh_path` dynamically from enabled plugins in `loadorder.yaml`. Updating a mesh via `override-mesh` overwrites the loose `.glb` in-place without mutating YAML records.

## Blender Capabilities & CLI Commands

### 1. Headless Blender Script -> Loose `.glb`
Write a temporary Blender script ending with:
```python
import sys, bpy
out_glb = sys.argv[sys.argv.index("--") + 1]
bpy.ops.export_scene.gltf(filepath=out_glb, export_format="GLB", export_apply=True)
```
Then execute and apply to an existing Form (cleaning up temporary files afterward):
```bash
python -m oasis.cli run-blender-script --script <temp.py> --glb <temp.glb>
python -m oasis.cli override-mesh --form <editor_id> --glb <temp.glb>
```

### 2. Live Interactive Modeling via Blender Lab MCP
Start the headless Blender MCP bridge (`http://127.0.0`) when you want to inspect scenes, iterate incrementally, or use `sanctuary_oasis_tools`:
```bash
python -m oasis.cli start-modeling-service --service blender_mcp
```

### 3. Cycles PBR Baking (`_d`, `_n`, `_pbr`)
When an object needs baked Cycles diffuse, normal, and packed PBR (`R=SSS, G=Roughness, B=AO`) atlases:
```bash
python -m oasis.cli bake-pbr-maps --form <editor_id> --resolution 1024
```

### 4. New Asset Import & Cell References
- **Create a brand-new Form from a `.glb`:**
  `python -m oasis.cli import-forged-glb --form staging:item_<slug> --glb <file.glb>`
- **Place or update a reference inside a cell:**
  `python -m oasis.cli update-cell-ref --cell <cell_id> --base <editor_id> --pos x y z`
- **Inspect a Form or `.glb`:**
  `python -m oasis.cli inspect --form <editor_id>`
  `python -m oasis.cli inspect-glb --glb <file.glb>`
