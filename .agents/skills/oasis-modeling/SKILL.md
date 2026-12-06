---
name: oasis-modeling
title: Oasis AI-Native 3D Modeling & Texturing Pipeline
description: Generate rooms, outdoor cells, objects, rigged characters, and baked PBR texture atlases for Oasis using 3D New Era AI, Terrain Studio, Blender Lab MCP, and headless Cycles baking into staging.oesl.
---
# Oasis AI-Native 3D Modeling & Texturing Pipeline

Check readiness first:
```python
oasis_engine(command="modeling_status")
```

## Tool Selection Matrix (Which Tool For Which Case)

| Task | Primary Tool / Command | When to Use |
| :--- | :--- | :--- |
| **Interior room / architecture** | `newera_3d` MCP (`:7878`) → `import_cell_glb` (`interior=True`) | Parametric rooms, hallways, clearances, wall openings |
| **Outdoor landscape / terrain** | Terrain Studio (`:5179`) → `import_cell_glb` (`interior=False`) | Heightfields, exterior cells, landscapes |
| **Sculpt / author prop mesh (Pass 1)** | `blender_mcp` (`:9191`) or `run_blender_script` | Geometry, scale, part material names, and UV unwrap (always unwrap before export!) |
| **Replace existing `core:*` mesh** | `override_mesh` | Swap geometry on an existing Form while keeping its `lights`, `particles`, `scripts`, and `parts`; auto-extracts embedded GLB textures |
| **Add brand-new prop / furniture** | `import_forged_glb` | Create a new `staging:*` Item/Prefab; auto-extracts embedded GLB textures |
| **Generate/bake PBR maps (Pass 2)** | `bake_pbr_maps` (or Blender sidebar `Bake Oasis PBR Maps` / Builder UI button) | Auto-unwraps missing UVs and bakes `_d.png`, `_n.png`, `_pbr.png` via Cycles GPU |
| **Verify bounds, UVs & maps** | `inspect_glb` + `headless_smoke(ticks=60)` | Check `grounded_y`, `has_uvs`, `embedded_textures`, `mesh_count`, and pool conservation |
| **Rigged character / wearable** | `blender_mcp` + `sanctuary_oasis_tools` (`import_rig` → `export_glb`) → `import_actor_slot` | Skinned meshes bound to `OasisHumanoid` (`skeleton.yaml` joint remap) |

---

## 1. Room / Interior Cell (`3d-new-era-ai` MCP `:7878`)
1. Use `newera_3d` MCP tools to lay out walls, openings, lighting, and clearances in metric centimeters.
2. Export the room shell `.glb` to `data/oasis/dcc_staging/cells/<name>.glb`.
3. Ingest and compile atomically (auto-extracts embedded GLB textures if present):
   `oasis_engine(command="import_cell_glb", form_or_editor_id="staging:cell_<name>", display_name="<Title>", interior=True, glb_path="data/oasis/dcc_staging/cells/<name>.glb")`
4. Verify with `oasis_engine(command="headless_smoke", cell_id="staging:cell_<name>", ticks=60)`.

## 2. Outdoor Cell / Landscape (Offline Terrain Studio `:5179`)
1. Open local Terrain Studio (`http://127.0.0.1:5179`) or start it via `POST /api/oasis/modeling/start {"service":"terrain_studio"}`.
2. Export terrain `.glb` to `data/oasis/dcc_staging/terrain/<name>.glb`.
3. Ingest and compile:
   `oasis_engine(command="import_cell_glb", form_or_editor_id="staging:cell_<name>", display_name="<Title>", interior=False, glb_path="data/oasis/dcc_staging/terrain/<name>.glb")`
4. Populate foliage/props with `oasis_engine(command="update_cell_ref", ...)` and verify with `headless_smoke`.

## 3. Objects, Props & Furniture — Pass 1: Geometry & UVs (`blender_mcp` or `run_blender_script`)
1. Model in Blender's native **Z-up** (meters, base at `Z=0`) and let `export_yup=True` convert once — never add a manual `-90°` X rotation. Name Blender materials to match the Oasis Form's `parts:` keys (e.g. `gilded_frame`, `wax`).
2. Always UV-unwrap meshes before exporting `.glb` (or run Pass 2 `bake_pbr_maps`, which auto-unwraps and re-exports the UV'd mesh).
3. Generate via `blender_mcp` if reachable, or run a Blender Python script via `oasis_engine(command="run_blender_script", script_path="data/oasis/dcc_staging/objects/<script>.py", glb_path="data/oasis/dcc_staging/objects/<name>.glb")`. Never hand-write binary GLB chunk stampers (`override_mesh` and `import_forged_glb` automatically merge multi-part Blender GLBs, stamp `GlbMeshPart` JSON, extract embedded textures, and ground `min_y = 0`).
4. Apply to Oasis:
   - Replace existing `core:*` mesh (preserving `lights`, `particles`, `scripts`, `parts`):
     `oasis_engine(command="override_mesh", form_or_editor_id="core:item_<name>", glb_path="data/oasis/dcc_staging/objects/<name>.glb")`
   - Create a brand-new forged item:
     `oasis_engine(command="import_forged_glb", form_or_editor_id="staging:item_<name>", item_class="Furniture", primary_element="AlSi", mass_mg=5000000, glb_path="data/oasis/dcc_staging/objects/<name>.glb")`

## 4. Textures & PBR Baking — Pass 2 (`bake_pbr_maps` or Embedded GLB Auto-Extract)
Oasis `elemental_pbr.wgsl` reads external PNGs from the record's `parts.<name>` (`diffuse_map`, `normal_map`, `pbr_map`, `emissive_map`):
- **`_d.png`:** sRGB Base Color / Albedo (baked via `EMIT` so metals with `Metallic=1.0` never bake black).
- **`_n.png`:** Tangent-space Normal (OpenGL `+X, +Y, +Z`).
- **`_pbr.png`:** Packed PBR — **R = Subsurface weight (`162` = neutral 1.0×)**, **G = Roughness**, **B = Crevice AO**, **A = 255**. (Metallicity is derived from `material_mg` elemental physics.)

Choose the texture path:
1. **Already textured `.glb` (TRELLIS or Blender image textures):** Just call `override_mesh`, `import_forged_glb`, `import_cell_glb`, or Builder UI `Import .glb + Maps`. Embedded glTF BaseColor / Normal / MetallicRoughness / Occlusion / Emissive textures are automatically extracted and repacked into Oasis's `_d/_n/_pbr/_e` PNGs.
2. **Procedural Blender materials or untextured sculpt (`.blend` or `.glb`):** Run Cycles GPU baking:
   `oasis_engine(command="bake_pbr_maps", form_or_editor_id="core:item_<name>", glb_path="data/oasis/dcc_staging/objects/<name>.glb", resolution=1024, ao_distance=0.45)`
   (Use `ao_distance=0.95` and `resolution=2048` for room shells; use `repack_uvs=True` when combining multiple objects into one atlas.)
3. Verify with `oasis_engine(command="inspect_glb", form_or_editor_id=...)` (`grounded_y: true`, `has_uvs: true`, `mesh_count: 1`) and `oasis_engine(command="headless_smoke", ticks=60)`.

## 5. Characters & Wearables (`blender_mcp` + `sanctuary_oasis_tools`)
1. Generate/import character or armor mesh via `blender_mcp`.
2. Import the shared rig (`bpy.ops.sanctuary.import_rig()`), align mesh to `OasisHumanoid`, and bind with automatic weights.
3. Export via `bpy.ops.sanctuary.export_glb(...)` (automatically remaps `JOINTS_0` to `skeleton.yaml` indices).
4. Import into Actor slot via `POST /api/oasis/ck/forge3d/import_actor_slot` and verify with `headless_smoke`.
