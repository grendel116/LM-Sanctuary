---
name: oasis-engine
title: Oasis Engine, Oasis Builder & Form Authoring
description: Author, override, validate, and compile Oasis Forms, YAML plugins, 3D animations, procedural .glb assets, WGSL shaders, and Rust engine crates.
---
# Oasis Engine & Oasis Builder Guide

Apply these workflows whenever inspecting or editing Oasis Forms (`[Shared Oasis Form: ...]`), plugins (`packages/oasis/plugins/`), Oasis Builder routes/UI (`packages/oasis/{routes,web}/`), or Rust engine crates (`packages/oasis/engine/`).

## 1. Fast Path: Working on Forms with `oasis_engine`
- **Start with `inspect`**:
  - When a `[Shared Oasis Form: ...]` card is attached or an `editor_id` is named, call `oasis_engine(command="inspect", form_or_editor_id="...")` FIRST (before grepping or reading Rust/Python source files).
  - `oasis_engine(command="inspect", form_or_editor_id="sanctuary:item_short_sword")` returns the resolved record, `defining_file`, `winning_file`, `staging_file`, `resolved_vfs_files`, and `mesh_metrics` (GLB bounding box, `dimensions_m`, node/mesh/primitive counts, and `missing_byte_offset_views`).
  - `oasis_engine(command="list_forms", record_type="Animation", query="attack")` lists matching Forms compactly.
- **Imported `.glb` repair vs. revert**:
  - When `winning_file` points to a user-imported `.glb` override (e.g. `staging.oesl/meshes/forged/*.glb`) and the user asks to fix its proportions, scale, or orientation, normalize/repair the imported `.glb` in place (merge multi-mesh primitives, apply scale/rotation, ensure every `bufferView` has `byteOffset`) rather than deleting/reverting the user's import back to the procedural fallback unless the user explicitly asks to revert.
- **Edit or Create Non-Destructively (`staging.oesl`)**:
  - `oasis_engine(command="save_form", form_or_editor_id="<ns:id>", data={...}, keywords=[...], disabled=False)` writes a clean override into `packages/oasis/plugins/staging.oesl/records/{objects,cells}/`, validates & compiles `data/oasis/world.opak` atomically (rolling back on schema or conservation errors), and refreshes the Oasis Builder UI automatically when your turn finishes.
  - Pass `create=True, record_type="Item"|"Object"|"Prefab"|"Actor"|"Monster"|"Skeleton"|"Physics"|"Animation"|"Light"|"Particle"|"Substance"|"Soundscape"|"Sound"|"Weather"|"ColorGrade"|"Wind"|"Shader"` to mint a new Form (`staging:<id>`).
  - `oasis_engine(command="revert_form", form_or_editor_id="<ns:id>")` removes any `staging.oesl` override and restores master values.
  - `oasis_engine(command="update_cell_ref", cell_id="sanctuary:cell_sanctuary_pool", ref_id="...", base_editor_id="...", target_pos=[x,y,z], rotation_deg=[rx,ry,rz], scale=1.0)` places or moves cell references.
- **Direct Master Edits (`file_editor`)**:
  - When asked to permanently modify base masters (`core.oesm`, `sanctuary.oesp`, `shader_preset.oesl`) instead of staging overrides, edit the `defining_file` directly with `file_editor`, then run `oasis_engine(command="compile")` and `oasis_engine(command="headless_smoke", ticks=60)`.

## 2. Architecture & Source Map
- **Plugins (`packages/oasis/plugins/`)**:
  - `loadorder.yaml`: Load order (`core.oesm` -> `sanctuary.oesp` -> `shader_preset.oesl` -> `staging.oesl`).
  - `core.oesm/elements.yaml`: Closed periodic-table element budgets (`H2O`, `CaCO3`, `SiO2`, `Fe`, `Cu`, `C`, `Au`, `N2`, `O2`, `Ex`). Every `Item` part's `material_mg` draws from planetary `ResourcePoolDef` pools (`delta_mg == 0` invariant).
- **Rust Workspace (`packages/oasis/engine/crates/`)**:
  - `oasis-core`: Record schemas (`records.rs`), binary `.opak` codec (`opak.rs`), skeletal animation & procedural arm/pose layers (`skeleton.rs`: `apply_hand_ready_pose`, `apply_block_pose`, `apply_archer_draw_pose`), procedural `.glb` asset generators (`mesh_gen.rs`), planetary pool conservation (`pools.rs`), XPBD ragdoll/cloth (`xpbd.rs`).
  - `forge-pack`: CLI compiler/validator/asset generator (`validate`, `build`, `inspect`, `init-assets`).
  - `oasis-sim` & `oasis-mcp`: Headless tick runner and MCP tool binary.
  - `oasis-game`: Standalone `winit` + `wgpu` 3D game (`camera.rs`, `game_state.rs` — weapon/equipment bone attachment & `grip_euler_deg`/`grip_offset` transforms around `actor_equipped_draws`, `input.rs`, `renderer.rs`, `selection.rs`, `tween_ui.rs`, `behavior.rs`, `shaders/world.wgsl`).
- **Animations & Equipped Items Quick Map**:
  - Data-driven Animation Forms & `.anim.yaml` clips: discover with `oasis_engine(command="list_forms", record_type="Animation")`, authored with inline `tracks:` in `packages/oasis/plugins/core.oesm/records/animations/*.yaml` (and `.anim.yaml` clips), and selected via `replacer_rules.yaml`. Use `packages/oasis/poses/{makehuman_poses_cc0.json,MakeHumanPoses.glb}` as the 99-pose CC0 reference library (`bones_deg` / `bones_quat` in Oasis humanoid rig space) when authoring new animations.
  - Item grip metadata (`activators[].offset`, `equip_slot`, `weapon_class`, `grip_euler_deg`) lives in `packages/oasis/plugins/{core.oesm,sanctuary.oesp}/records/items/*.yaml`; runtime bone attachment & procedural carry/block layers live in `game_state.rs`, `skeleton.rs`, and `packages/oasis/web/renderer/webgpuViewport.js`.
- **Oasis Builder Backend & Web UI (`packages/oasis/`)**:
  - `routes/oasis.py`, `anim_io.py`, `forge3d.py` (`/api/oasis/ck/*`, `/api/oasis/vfs/*`, `/api/oasis/game/*`).
  - `web/app/oasis.js`, `web/state/oasisStore.js`, `web/panels/{objectWindow,renderViewport,objectPreviewDrawer,ckModalDialogs,cellViewWindow,shadersDock}.js`.

## 3. Core Form `data` Schemas
- **`Item`**: `display_name`, `mesh_path` (`meshes/.../*.glb`), `parts` (`[{id, material_mg: {Fe: 850000}, conductivity}]`), `bounds_half_extents` (`[hx, hy, hz]`), `activators` (`[{id, label, kind: "pickup"|"sit"|"wade"|"cast_spell"|..., offset, radius, equip_slot: "either_hand"|"left_hand"|"right_hand"|"two_handed", grip_offset, grip_euler_deg}]`), `combat` (`{weapon_class, damage, reach_m, stamina_cost, magicka_cost, swing_duration_s}`).
- **`Animation`**: `display_name`, `clip_name`, `duration_s`, `looping`, `clip_path` (optional `.glb`), `tracks` (`[{bone: "UpperArm.R", keys: [{t: 0.0, rot_deg: [rx, ry, rz], pos: [x, y, z]}]}]`). Common rig bone names (`skeleton.yaml`): `Pelvis`, `Spine0`, `Spine1`, `Chest`, `Neck`, `Head`, `Clavicle.L/R`, `UpperArm.L/R`, `Forearm.L/R`, `Hand.L/R`, `WeaponHand.R`, `Thigh.L/R`, `Calf.L/R`, `Foot.L/R`, `WingRoot.L/R`, `WingMid.L/R`, `WingTip.L/R`.
- **`Actor`**: `display_name`, `program_id`, `skeleton_preset`, `height_m`, `body_morphs` (`{Petite: 0.2, Athletic: 0.6}`, one additive shape key per name; per-ref override via `placed_refs[].body_morphs`), `body_meshes`, `Packages`, `stats` (`health_max`, `stamina_max`, `magicka_max`), `starting_Loadout`.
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
