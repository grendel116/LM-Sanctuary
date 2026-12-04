---
name: oasis-engine
title: Oasis Engine, Oasis Builder & Form Authoring
description: Author, override, validate, and compile Oasis Forms, YAML plugins, 3D animations, procedural .glb assets, WGSL shaders, and Rust engine crates.
triggers: [oasis, editor_id, form_id, oesl, oesp, oesm, opak, forge-pack, oasis-core, oasis-sim, oasis-game, oasis_engine, cell_sanctuary_pool, anim_, glb, wgsl, sebile_01, visitor_01]
---
# Oasis Engine & Oasis Builder Guide

Apply these workflows whenever inspecting or editing Oasis Forms (`[Shared Oasis Form: ...]`), plugins (`packages/oasis/plugins/`), Oasis Builder routes/UI (`packages/oasis/{routes,web}/`), or Rust engine crates (`packages/oasis/engine/`).

## 1. Fast Path: Working on Forms with `oasis_engine`
- **Inspect & Discover**:
  - `oasis_engine(command="inspect", form_or_editor_id="sanctuary:item_short_sword")` returns the resolved record, `defining_file`, `winning_file`, `staging_file`, and `resolved_vfs_files`.
  - `oasis_engine(command="list_forms", record_type="Animation", query="attack")` lists matching Forms compactly.
- **Edit or Create Non-Destructively (`staging.oesl`)**:
  - `oasis_engine(command="save_form", form_or_editor_id="<ns:id>", data={...}, keywords=[...], disabled=False)` writes a clean override into `packages/oasis/plugins/staging.oesl/records/{objects,cells}/`, validates & compiles `data/oasis/world.opak` atomically (rolling back on schema or conservation errors), and refreshes the Oasis Builder UI automatically when your turn finishes.
  - Pass `create=True, record_type="Item"|"Actor"|"Animation"|"Light"|"BehaviorPackage"|"Keyword"|"ShaderFeatureOverride"` to mint a new Form (`staging:<id>`).
  - `oasis_engine(command="revert_form", form_or_editor_id="<ns:id>")` removes any `staging.oesl` override and restores master values.
  - `oasis_engine(command="update_cell_ref", cell_id="sanctuary:cell_sanctuary_pool", ref_id="...", base_editor_id="...", target_pos=[x,y,z], rotation_deg=[rx,ry,rz], scale=1.0)` places or moves cell references.
- **Direct Master Edits (`file_editor`)**:
  - When asked to permanently modify base masters (`core.oesm`, `sanctuary.oesp`, `shader_preset.oesl`) instead of staging overrides, edit the `defining_file` directly with `file_editor`, then run `oasis_engine(command="compile")` and `oasis_engine(command="headless_smoke", ticks=60)`.

## 2. Architecture & Source Map
- **Plugins (`packages/oasis/plugins/`)**:
  - `loadorder.yaml`: Load order (`core.oesm` -> `sanctuary.oesp` -> `shader_preset.oesl` -> `staging.oesl`).
  - `core.oesm/elements.yaml`: Closed periodic-table element budgets (`H2O`, `CaCO3`, `SiO2`, `Fe`, `Cu`, `C`, `Au`, `N2`, `O2`, `Ex`). Every `Item` part's `material_mg` draws from planetary `ResourcePoolDef` pools (`delta_mg == 0` invariant).
- **Rust Workspace (`packages/oasis/engine/crates/`)**:
  - `oasis-core`: Record schemas (`model.rs`), load-order merger (`loader.rs`), binary `.opak` codec (`opak.rs`), skeletal animation & procedural meshes (`skeleton.rs`, `mesh_gen.rs`), planetary pool conservation (`sim.rs`), physics/IK (`physics.rs`).
  - `forge-pack`: CLI compiler/validator/asset generator (`validate`, `build`, `inspect`, `init-assets`).
  - `oasis-sim` & `oasis-mcp`: Headless tick runner and MCP tool binary.
  - `oasis-game`: Standalone `winit` + `wgpu` 3D game (`camera.rs`, `game_state.rs`, `input.rs`, `renderer.rs`, `selection.rs`, `tween_ui.rs`, `behavior.rs`, `shaders/world.wgsl`).
- **Oasis Builder Backend & Web UI (`packages/oasis/`)**:
  - `routes/oasis.py`, `anim_io.py`, `forge3d.py` (`/api/oasis/ck/*`, `/api/oasis/vfs/*`, `/api/oasis/game/*`).
  - `web/app/oasis.js`, `web/state/oasisStore.js`, `web/panels/{objectWindow,renderViewport,objectPreviewDrawer,ckModalDialogs,cellViewWindow,shadersDock}.js`.

## 3. Core Form `data` Schemas
- **`Item`**: `display_name`, `mesh_path` (`meshes/.../*.glb`), `parts` (`[{id, material_mg: {Fe: 850000}, conductivity}]`), `bounds_half_extents` (`[hx, hy, hz]`), `activators` (`[{id, label, kind: "pickup"|"sit"|"wade"|"cast_spell"|..., offset, radius, equip_slot: "either_hand"|"left_hand"|"right_hand"|"two_handed", grip_offset, grip_euler_deg}]`), `combat` (`{weapon_class, damage, reach_m, stamina_cost, magicka_cost, swing_duration_s}`).
- **`Animation`**: `display_name`, `clip_name`, `duration_s`, `looping`, `clip_path` (optional `.glb`), `tracks` (`[{bone: "UpperArm.R", keys: [{t: 0.0, rot_deg: [rx, ry, rz], pos: [x, y, z]}]}]`). Common 67-bone rig names: `Hips`, `Spine`, `Spine1`, `Chest`, `Neck`, `Head`, `Shoulder.L/R`, `UpperArm.L/R`, `LowerArm.L/R`, `Hand.L/R`, `WeaponMount.L/R`, `UpperLeg.L/R`, `LowerLeg.L/R`, `Foot.L/R`, `WingUpper.L/R`, `WingLower.L/R`.
- **`Actor`**: `display_name`, `program_id`, `skeleton_preset`, `height_m`, `default_body_preset`, `default_body_weight`, `body_meshes`, `Packages`, `stats` (`health_max`, `stamina_max`, `magicka_max`), `starting_Loadout`.
- **`Light`**: `kind` (`point`|`spot`|`directional`), `color_rgb`, `intensity_lumens`, `radius_m`, `flicker`.

## 4. Build & Verification Commands (`terminal` has `cargo` & `forge-pack` on `PATH`)
- **Rust tests & release build** (if `oasis-game.exe` is running on Windows, move it aside first so linking never fails with `os error 5`):
  - `cd packages/oasis/engine && cargo test --workspace`
  - `mv -f packages/oasis/engine/target/release/oasis-game.exe packages/oasis/engine/target/release/oasis-game.old.exe 2>/dev/null || true; cd packages/oasis/engine && cargo build --release --workspace`
- **Regenerate procedural `.glb` meshes & compile `world.opak`**:
  - `oasis_engine(command="init_assets")` -> `oasis_engine(command="compile")` -> `oasis_engine(command="headless_smoke", ticks=60)`
- **Oasis Builder backend & frontend tests**:
  - `.venv/Scripts/python.exe -m unittest tests/oasis/test_oasis_routes.py`
  - `node --test --test-reporter=tap tests/oasis/oasisScreen.test.js`
  - Rebuild web bundle after editing `packages/*/web/`: `npm.cmd run build` (Windows) or `npm run build`.
