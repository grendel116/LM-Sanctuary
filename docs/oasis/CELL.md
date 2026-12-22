# Oasis Cell Pipeline

Build a complete Oasis cell from concept to verified `world.opak` using a hybrid **Blender + Meshy** asset pipeline calibrated against `/home/davy/LLM/LM-Sanctuary/data/oasis/assets` (`OASIS_ASSETS_DIR` — stylized nature, prop, RPG item, furniture, building, and monster packs plus `Shaders/Godot_BoTW_Toon_Shader/` and `Universal Animation Library[Standard]/`).
- CLI, plugin rules & error codes: [DEV.md](DEV.md)

## Rules
- **Engine first:** Add missing features as generic protocols in `packages/oasis/engine/` with synthetic tests. Never hardcode plugin IDs.
- **Lock bounds early:** Set chamber size, openings, floor/water levels, and anchors in the `Cell` YAML before modeling.
- **Watertight meshes (`0/0/0`):** Every GLB and full scene must pass `audit.json` at `0` open / `0` non-manifold / `0` degenerate edges.
- **Visual gate (`>= 9.0 / 10`):** Render `--form <ns:id>` (never bare `--glb`, which drops `diffuse_map`) and review `three_quarter.png`, `closeup.png`, `wireframe.png`, and `audit.json` after each round.
- **Keep `packages/` clean:** Write scratch scripts, raw Meshy GLBs, and renders to `data/tmp/scratch/`. Install finished assets in `data/oasis/plugins/<active_plugin>/`.

## Protocols
- **`core:fx_stylized_toon`** (`Shader` override; off by default): Lineless stepped ramp, cool shadow tint, skin blush, fresnel rim, thin-film iridescence, translucent wings, caustic water with limb ripples. Keys: `shadow_size`, `shadow_blend`, `shadow_tint_rgb`, `rim_strength`, `skin_blush_strength`, `water_caustic_strength`.
- **`water_pool.floating_flora`**: `FloatingFloraSpec` (`id`, `mesh_path`, `count <= 512`, `scale_range`, `drift_speed_mps`, `bob_amplitude_m`, `wake_push_radius_m`, `pigment_rgb`). Deterministic drift/bob; wading actors push flora outward.
- **`Cell.monster_spawns`**: `CellMonsterSpawnRule` (`monster_id`, `interval_range_s` default `[60, 120]`, `max_alive`, `spawn_zone` `pool|cell`, `aggro_companions`). Replaces legacy fixed timer; companions join/leave `combat_actors` with the threat.
- **`render-inspection` / `render_inspection` MCP**: Writes `three_quarter.png`, `closeup.png`, `wireframe.png`, `audit.json`. Run Blender from `data/tmp/scratch/` (Snap Blender cannot read `/tmp`).

## Stages
1. **Concept & layout:** Approve concept views and lock `Cell` bounds, floor/water heights, doors, and light anchors.
2. **Protocols & tests:** Check `oasis.cli export-schema`; add missing engine protocols with synthetic-fixture tests.
3. **Materials & lighting:**
   - Matte surface recipe (e.g., stone, plaster, wood): pair surface grain/variation in `diffuse_map` with a tangent `normal_map` and `finish_roughness: 0.85–0.92` (`Specular IOR Level` drops to `0.22` when `rough >= 0.80` in [inspection.py](../../packages/oasis/inspection.py)).
   - Balance cool ambient/sky fill (`ambient_rgb`, `interior_top_lux`) with warm bounce (`interior_bottom_lux`) and warm practical lights (`lumen_fade`, `radius_m`).
4. **Environment & props:**
   - **Track A — Architectural shell & exact colliders (Blender Python):** Model chamber walls, floors, arches, doorways, trim, and water pools procedurally in Blender to match locked `Cell` YAML dimensions (`Z = 0` ground).
   - **Track B — Organic props, furniture, flora, weapons & creatures (Meshy MCP):** Do **not** sculpt complex organic/hero meshes from scratch in Python.
     1. **Concept ref:** Save a clean 2D concept image on a neutral background to `data/tmp/scratch/refs/<id>.png`, then upload via `meshy.create_upload` (`purpose: "image"`).
     2. **Generate:** Call `meshy.image_to_3d` (`ai_model: "meshy-smart-topology-latest"` or `"meshy-t2.5"`, `topology: "triangle"`, `texture_model: "meshy-n1"` for stylized art or `"meshy-7"` for PBR, `target_polycount <= 15000`), poll `meshy.get_task`, and save via `meshy.download_model` to `data/tmp/scratch/raw/<id>_raw.glb`.
     3. **Sanitize & ground:** Run `packages/oasis/blender/sanitize_meshy.py` via Blender from `data/tmp/scratch/` (`remove_doubles`, `dissolve_degenerate`, `fill_holes`, `recalc_face_normals`, scale to `--height` / `--dimensions`, center X/Y at `0`, ground min Z at `0`) so `audit.json` passes `0/0/0`.
     4. **Install & calibrate:** Import via `oasis.cli import-forged-glb` (or `override-mesh` for existing Forms). If matte Meshy assets render glossy, patch `finish_roughness: 0.85–0.92` via `oasis.cli save-form` rather than regenerating on Meshy.
     5. **Gate:** Run `render-inspection --form <ns:id>` and require `0/0/0` in `audit.json` plus `score >= 9.0` from `art-direction-critic`.
5. **Assemble & calibrate:** Place actors, props, lights, optional water, flora, and spawn rules in the `Cell` YAML; clear seated actors/props from raised rims. In [inspection.py](../../packages/oasis/inspection.py): disable `visible_glossy` and `visible_transmission` on overhead studio `_add_area` lights, add subtle noise bump to water, and scale `placed_lights` energy (`* 3.2`) for warm contrast.
6. **Full-scene review:**
   ```bash
   PYTHONPATH=packages .venv/bin/python -m oasis.cli compile
   PYTHONPATH=packages .venv/bin/python -m oasis.cli render-inspection \
     --form <ns:cell_id> --resolution 1280 --out-dir data/tmp/scratch/inspection/<cell_slug>
   ```
   Review with `art-direction-critic` → strict minified JSON `{"score":0.0,"pass":false,"summary":"...","issues":["..."]}` (`pass: true` iff `score >= 9.0`). Kill the subagent right after scoring.
7. **Verify:**
   ```bash
   cd packages/oasis/engine && cargo test --workspace && cargo build --release --workspace && ls -la target/release/oasis-game target/release/forge-pack
   PYTHONPATH=packages .venv/bin/python -m oasis.cli validate && PYTHONPATH=packages .venv/bin/python -m oasis.cli compile && PYTHONPATH=packages .venv/bin/python -m oasis.cli headless-smoke --ticks 60
   .venv/bin/python -m pytest tests/oasis/test_engine_and_builder_capabilities.py -q && node --test --test-reporter=tap tests/oasis/*.test.js
   ```

## Common Traps

| Problem | Cause | Fix |
|---|---|---|
| White rectangle glare on water | Studio lights hit glossy/transmission rays | Disable `visible_glossy` and `visible_transmission` on `_add_area` lights |
| Matte surfaces / Meshy props look like plastic | Low roughness, flat diffuse, no normals | Pair grain `diffuse_map` + tangent `normal_map`, or override `finish_roughness: 0.85–0.92` |
| Meshy GLB fails `audit.json` or floats | Uncleaned raw mesh / arbitrary origin | Run `sanitize_meshy.py` (`fill_holes`, `dissolve_degenerate`, ground `Z = 0`) before `import-forged-glb` |
| Blender cannot open `/tmp/...` | Snap sandbox | Run and write under `data/tmp/scratch/` |
| `forge-pack` fails in `engine/` | Broken relative plugin path | Pass `packages/oasis/plugins/loadorder.yaml` |

## Key Files
- Engine tools: [inspection.py](../../packages/oasis/inspection.py), [cli.py](../../packages/oasis/cli.py), [sanitize_meshy.py](../../packages/oasis/blender/sanitize_meshy.py)

