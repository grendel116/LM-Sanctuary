---
name: oasis-modeling
title: Oasis AI-Native 3D Modeling Pipeline
description: Generate rooms, outdoor cells, objects, and rigged characters for Oasis using 3D New Era AI, Terrain Studio, Blender Lab MCP, and snowzurfer/blender-tools (TRELLIS) via Sanctuary Local or /v1.
---
# Oasis AI-Native 3D Modeling Pipeline

Check readiness first:
```python
oasis_engine(command="modeling_status")
```

## 1. Room / Interior Cell (`3d-new-era-ai` MCP `:7878`)
1. Use `newera_3d` MCP tools to lay out walls, openings, lighting, and clearances in metric centimeters.
2. Export the room shell `.glb` to `data/oasis/dcc_staging/cells/<name>.glb`.
3. Ingest and compile atomically:
   `oasis_engine(command="import_cell_glb", form_or_editor_id="staging:cell_<name>", display_name="<Title>", interior=True, glb_path="data/oasis/dcc_staging/cells/<name>.glb")`
4. Verify with `oasis_engine(command="headless_smoke", cell_id="staging:cell_<name>", ticks=60)`.

## 2. Outdoor Cell / Landscape (Offline Terrain Studio `:5179`)
1. Open local Terrain Studio (`http://127.0.0.1:5179`) or start it via `POST /api/oasis/modeling/start {"service":"terrain_studio"}`.
2. Export terrain `.glb` to `data/oasis/dcc_staging/terrain/<name>.glb`.
3. Ingest and compile:
   `oasis_engine(command="import_cell_glb", form_or_editor_id="staging:cell_<name>", display_name="<Title>", interior=False, glb_path="data/oasis/dcc_staging/terrain/<name>.glb")`
4. Populate foliage/props with `oasis_engine(command="update_cell_ref", ...)` and verify with `headless_smoke`.

## 3. Objects, Props & Furniture (`blender_mcp` `:9191` + TRELLIS)
1. Use `blender_mcp` to generate the mesh via `snowzurfer/blender-tools` (TRELLIS) if running, or clean parametric `bpy` geometry + PBR material.
2. Ground pivot to `Y=0` (Oasis Y-up, meters) and export via `bpy.ops.sanctuary.export_glb(filepath_override="data/oasis/dcc_staging/objects/<name>.glb")`.
3. Ingest and compile:
   `oasis_engine(command="import_forged_glb", form_or_editor_id="staging:item_<name>", item_class="Furniture", primary_element="SiO2", mass_mg=5000000, glb_path="data/oasis/dcc_staging/objects/<name>.glb")`
4. Verify with `oasis_engine(command="headless_smoke", ticks=60)`.

## 4. Characters & Wearables (`blender_mcp` + `sanctuary_oasis_tools`)
1. Generate/import character or armor mesh via `blender_mcp`.
2. Import the shared rig (`bpy.ops.sanctuary.import_rig()`), align mesh to `OasisHumanoid`, and bind with automatic weights.
3. Export via `bpy.ops.sanctuary.export_glb(...)` (automatically remaps `JOINTS_0` to `skeleton.yaml` indices).
4. Import into Actor slot via `POST /api/oasis/ck/forge3d/import_actor_slot` and verify with `headless_smoke`.
