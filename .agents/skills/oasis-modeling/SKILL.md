---
name: oasis-modeling
title: Oasis Blender Modeling & Texturing
description: Blender scripting, Cycles PBR textures, loose GLB overrides, and render-inspection audits.
---
# Oasis Blender Modeling & Texturing Skill

Read the matching pipeline before starting:
- Environments, props, PBR materials, flora, lighting & cell assembly: `docs/oasis/CELL.md`

## Conventions
- Author in Blender **Z-up** meters (`1 unit = 1m`), base resting at `Z = 0`.
- Match Principled BSDF material names to Form `parts:` keys.
- Run all headless Blender scripts and temp GLBs inside `data/tmp/scratch/` (Snap Blender cannot read `/tmp`).

## CLI Workflows
- **Headless script → override:**
  ```bash
  python -m oasis.cli run-blender-script --script data/tmp/scratch/<name>.py --glb data/tmp/scratch/<name>.glb
  python -m oasis.cli override-mesh --form <ns:id> --glb data/tmp/scratch/<name>.glb
  ```
- **Live Blender MCP:** `python -m oasis.cli start-modeling-service --service blender_mcp`
- **Bake PBR maps (`_d`, `_n`, `_pbr`):** `python -m oasis.cli bake-pbr-maps --form <ns:id> --resolution 1024`
- **New Form from GLB:** `python -m oasis.cli import-forged-glb --form <ns:type_slug> --glb <file.glb>`
- **Mandatory inspection & audit:** Always inspect `--form` (not bare `--glb`, which skips `diffuse_map`):
  ```bash
  python -m oasis.cli render-inspection --form <ns:id> --out-dir data/tmp/scratch/inspection/<slug>
  ```
  Require `open_boundary_edges: 0`, `non_manifold_edges: 0`, `degenerate_faces: 0` in `audit.json` and visual score `>= 9.0/10`.

## Meshy Hair Pipeline (Template-Fitted)
1. **Generate actor templates:** `PYTHONPATH=packages .venv/bin/python -m oasis.tools.hair_pipeline --out-dir data/tmp/scratch/hair_templates` (produces `<actor>_torso_up_front.png`).
2. **Paint hair onto actor:** Use `image_to_image` on the established actor template so scalp proportions and face opening match 1:1.
3. **Remove actor mannequin:** Use `image_to_image` (+ connected-component cleanup if needed) to erase the actor body/head, leaving only the isolated aligned wig on a clean solid background.
4. **Mandatory Draft-Image Gate:** Present BOTH draft 2D images (hair-on-actor and actor-removed wig) to the user and get explicit approval **before** calling any Meshy 3D generation tool (`image_to_3d` / `text_to_3d_*`).
5. **Generate, confirm download, ingest:** Run 3D generation, get user confirmation before `download_model`, then auto-fit and XPBD-rig (`hair_chain`) with `oasis.tools.ingest_meshy_hair`.
