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
