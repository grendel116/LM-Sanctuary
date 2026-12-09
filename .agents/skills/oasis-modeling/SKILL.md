---
name: oasis-modeling
title: Oasis AI-Native 3D Modeling & Texturing Pipeline
description: Generate rooms, outdoor cells, objects, rigged characters, and baked PBR texture atlases for Oasis using 3D New Era AI, Terrain Studio, Blender Lab MCP, and headless Cycles baking into staging.oesl.
---
# Oasis AI-Native 3D Modeling & Texturing Pipeline

Check readiness first:
```bash
python -m oasis.cli modeling-status
```

## One-Shot Prop Pipeline (`build-prop` — Prefer This Over Multi-Turn Manual Steps)
When authoring or revising an Oasis prop/furniture/object from a Blender Python script, write the Blender script once with `file_editor`, then execute the entire **Blender sculpt -> Cycles PBR bake -> Forge import/override -> compile -> headless smoke** pipeline in **one** deterministic command:

```bash
# Replace existing core:* Form mesh + bake PBR maps + compile + 60-tick smoke test:
python -m oasis.cli build-prop --form core:item_<name> --script data/oasis/dcc_staging/objects/<script>.py --glb data/oasis/dcc_staging/objects/<name>.glb --override --bake --smoke-ticks 60

# Mint or update a forged staging:* Item + bake PBR maps + compile + 60-tick smoke test:
python -m oasis.cli build-prop --form staging:item_<name> --script data/oasis/dcc_staging/objects/<script>.py --glb data/oasis/dcc_staging/objects/<name>.glb --item-class Furniture --element AlSi --mass-mg 5000000 --bake --smoke-ticks 60
```

## Tool Selection Matrix (Granular Subcommands When Needed)

| Task | Primary Tool / CLI Command | When to Use |
| :--- | :--- | :--- |
| **Full prop pipeline (1-shot)** | `python -m oasis.cli build-prop` | End-to-end Blender -> PBR bake -> Forge import -> compile -> smoke |
| **Interior room / architecture** | `newera_3d` MCP (`:7878`) -> `python -m oasis.cli import-cell-glb` | Parametric rooms, hallways, clearances, wall openings |
| **Outdoor landscape / terrain** | Terrain Studio (`:5179`) -> `python -m oasis.cli import-cell-glb --exterior` | Heightfields, exterior cells, landscapes |
| **Sculpt / author prop mesh only** | `blender_mcp` (`:9191`) or `python -m oasis.cli run-blender-script` | Geometry, scale, part material names, and UV unwrap |
| **Replace existing `core:*` mesh** | `python -m oasis.cli override-mesh --form ... --glb ...` | Swap geometry on an existing Form while keeping `lights`, `particles`, `scripts`, and `parts` |
| **Add brand-new prop / furniture** | `python -m oasis.cli import-forged-glb --form ... --glb ...` | Create/update `staging:*` Item/Prefab; auto-extracts embedded GLB textures |
| **Generate/bake PBR maps only** | `python -m oasis.cli bake-pbr-maps --form ... --glb ...` | Auto-unwraps missing UVs and bakes `_d.png`, `_n.png`, `_pbr.png` via Cycles GPU |
| **Verify bounds, UVs & maps** | `python -m oasis.cli inspect-glb --form ...` + `headless-smoke --ticks 60` | Check `grounded_y`, `has_uvs`, `embedded_textures`, `mesh_count`, and pool conservation |
| **Rigged character / wearable** | `blender_mcp` + `sanctuary_oasis_tools` (`import_rig` -> `export_glb`) | Skinned meshes bound to `OasisHumanoid` (`skeleton.yaml` joint remap) |

---

## 1. Room / Interior Cell (`3d-new-era-ai` MCP `:7878`)
1. Use `newera_3d` MCP tools to lay out walls, openings, lighting, and clearances in metric centimeters.
2. Export the room shell `.glb` to `data/oasis/dcc_staging/cells/<name>.glb`.
3. Ingest and compile atomically:
   `python -m oasis.cli import-cell-glb --form staging:cell_<name> --display-name "<Title>" --glb data/oasis/dcc_staging/cells/<name>.glb`
4. Verify: `python -m oasis.cli headless-smoke --cell staging:cell_<name> --ticks 60`.

## 2. Outdoor Cell / Landscape (Offline Terrain Studio `:5179`)
1. Export terrain `.glb` from local Terrain Studio (`http://127.0.0.1:5179`) to `data/oasis/dcc_staging/terrain/<name>.glb`.
2. Ingest and compile:
   `python -m oasis.cli import-cell-glb --form staging:cell_<name> --display-name "<Title>" --exterior --glb data/oasis/dcc_staging/terrain/<name>.glb`
3. Populate foliage/props with `python -m oasis.cli update-cell-ref ...` and verify with `headless-smoke`.

## 3. Blender Modeling & Material Rules
1. Model in Blender's native **Z-up** (meters, base at `Z=0`) and let `export_yup=True` convert once — never add a manual `-90°` X rotation. Name Blender materials to match the Oasis Form's `parts:` keys (e.g. `gilded_frame`, `wax`).
2. UV-unwrap meshes before exporting `.glb` (or pass `--bake` to `build-prop` / run `bake-pbr-maps`, which auto-unwraps and re-exports the UV'd mesh).
3. Never hand-write binary GLB chunk stampers (`build-prop`, `override-mesh`, and `import-forged-glb` automatically merge multi-part Blender GLBs, stamp `GlbMeshPart` JSON, extract embedded textures, and ground `min_y = 0`).

## 4. Textures & PBR Baking Details
Oasis `elemental_pbr.wgsl` reads external PNGs from the record's `parts.<name>` (`diffuse_map`, `normal_map`, `pbr_map`, `emissive_map`):
- **`_d.png`:** sRGB Base Color / Albedo (baked via `EMIT` so metals with `Metallic=1.0` never bake black).
- **`_n.png`:** Tangent-space Normal (OpenGL `+X, +Y, +Z`).
- **`_pbr.png`:** Packed PBR — **R = Subsurface weight (`162` = neutral 1.0×)**, **G = Roughness**, **B = Crevice AO**, **A = 255**. (Metallicity is derived from `material_mg` elemental physics.)
- Use `--ao-distance 0.95 --resolution 2048` for room shells; use `--repack-uvs` when combining multiple objects into one atlas.

## 5. Characters & Wearables (`blender_mcp` + `sanctuary_oasis_tools`)
1. Generate/import character or armor mesh via `blender_mcp`.
2. Import the shared rig (`bpy.ops.sanctuary.import_rig()`), align mesh to `OasisHumanoid`, and bind with automatic weights.
3. Export via `bpy.ops.sanctuary.export_glb(...)` (automatically remaps `JOINTS_0` to `skeleton.yaml` indices).
4. Import into Actor slot via `POST /api/oasis/ck/forge3d/import_actor_slot` and verify with `python -m oasis.cli headless-smoke --ticks 60`.
