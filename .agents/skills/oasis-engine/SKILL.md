---
name: oasis-engine
title: Oasis Engine, Oasis Builder & Form Authoring
description: Author, override, validate, and compile Oasis Forms, two-tier plugins, Blender-native .glb assets/animations, WGSL shaders, and Rust engine crates.
---
# Oasis Engine & Oasis Builder Guide

Apply these workflows whenever inspecting or editing Oasis Forms (`[Shared Oasis Form: ...]`), plugins (`packages/oasis/plugins/` + `data/oasis/plugins/`), Oasis Builder routes/UI (`packages/oasis/{routes,web}/`), or Rust engine crates (`packages/oasis/engine/`).

## 1. Two-Tier Plugin & Direct GLB Architecture
- **Two-tier plugins (immutable source + writable user layer):**
  - `packages/oasis/plugins/{core.oesm,sanctuary.oesp}` are git-tracked base plugins (`loadorder.yaml`: `core.oesm` -> `sanctuary.oesp`). Never write runtime edits into `packages/`.
  - `data/oasis/plugins/<active_plugin>/` overlays `packages/oasis/plugins/` at runtime (with an optional `data/oasis/plugins/loadorder.yaml`). All non-destructive Form overrides, new Forms, `.glb` uploads, and `.blend` exports write strictly under `data/oasis/plugins/<active_plugin>/`.
- **Direct Blender-compatible `.glb` assets:**
  - **Meshes:** `meshes/**/*.glb` (`mesh_path`)
  - **Skeleton:** `meshes/actors/humanoid/skeleton.glb` (`core:actor_skeleton_humanoid`)
  - **Animations:** `animations/<clip_name>.glb` (`clip_path` on `Animation` Forms) loaded natively by Rust (`oasis-core`/`oasis-game`), Python (`anim_io.py`), Blender, and the WebGPU preview (`glbLoader.js`).

## 2. Fast Path: Working on Forms with `python -m oasis.cli`
- **Inspect first** (read-only):
  - `python -m oasis.cli inspect --form "<ns:id>"` returns the resolved record, `defining_file`, `winning_file`, `active_file`, `resolved_vfs_files`, and `mesh_metrics` (`dimensions_m`, node/mesh/primitive counts, `missing_byte_offset_views`).
  - `python -m oasis.cli list-forms --type Animation --query attack` lists matching Forms compactly.
- **Edit or Create Non-Destructively (`data/oasis/plugins/<active_plugin>/`)**:
  - `python -m oasis.cli save-form --form "<ns:id>" --data '<json>'` (or `--data-file <path.json>`) writes a clean override into `data/oasis/plugins/<active_plugin>/records/...`, validates & compiles `data/oasis/world.opak` atomically, and refreshes Oasis Builder.
  - Add `--create --type Item|Object|Prefab|Actor|Monster|Skeleton|Physics|Animation|Light|Particle|Substance|Soundscape|Sound|Weather|Grade|Wind|Shader` to mint a new Form in the active plugin.
  - `python -m oasis.cli revert-form --form "<ns:id>"` removes the active plugin override and restores base values.
  - `python -m oasis.cli update-cell-ref --cell sanctuary:cell_sanctuary_pool --ref <ref_id> --base <editor_id> --pos x,y,z --rot rx,ry,rz --scale 1.0` places or moves cell references.
- **Imported `.glb` repair vs. revert:** When `winning_file` points to a user `.glb` override and proportions/scale/orientation need fixes, normalize/repair the `.glb` in place (`missing_byte_offset_views == 0`, ground Y) rather than reverting to base unless asked.
- **Direct Base Master Edits:** Only when asked to permanently modify base plugins (`core.oesm`, `sanctuary.oesp`), edit `defining_file` directly, then run `python -m oasis.cli compile && python -m oasis.cli headless-smoke --ticks 60`.

## 3. Architecture & Source Map
- **Plugins & Conservation (`packages/oasis/plugins/`):**
  - `core.oesm/elements.yaml`: Closed periodic-table element budgets (`H2O`, `CaCO3`, `SiO2`, `Fe`, `Cu`, `C`, `Au`, `N2`, `O2`, `Ex`). Every `Item` part's `material_mg` draws from planetary `ResourcePoolDef` pools (`delta_mg == 0` invariant).
- **Rust Workspace (`packages/oasis/engine/crates/`):**
  - `oasis-core`: Record schemas (`records.rs`), binary `.opak` codec (`opak.rs`), skeletal GLB loader & procedural arm/pose layers (`skeleton.rs`), procedural `.glb` generators (`mesh_gen.rs`), conservation (`pools.rs`), XPBD (`xpbd.rs`).
  - `forge-pack`: CLI compiler/validator/asset generator (`validate`, `build`, `inspect`, `init-assets`).
  - `oasis-sim` & `oasis-mcp`: Headless tick runner and MCP binary.
  - `oasis-game`: Standalone `winit` + `wgpu` 3D game (`camera.rs`, `game_state.rs`, `input.rs`, `renderer.rs`, `selection.rs`, `tween_ui.rs`, `behavior.rs`, `shaders/world.wgsl`).
- **Animations & Equipped Items Quick Map:**
  - `Animation` Forms point directly via `clip_path: animations/<clip_name>.glb`; selection rules live in `meshes/actors/humanoid/animations/replacer_rules.yaml`. Use `packages/oasis/poses/{makehuman_poses_cc0.json,MakeHumanPoses.glb}` for CC0 pose reference.
  - Item grip metadata (`scripts` params: `equip_slot`, `weapon_class`, `offset`, `attach_offset`, `grip_euler_deg`) lives in `records/items/*.yaml`; runtime bone attachment lives in `game_state.rs`, `skeleton.rs`, and `packages/oasis/web/renderer/webgpuViewport.js`.
- **Oasis Builder (`packages/oasis/`):** `cli.py`, `routes/oasis.py`, `anim_io.py`, `forge3d.py`, `modeling_bridge.py`, `web/app/oasis.js`, `web/state/oasisStore.js`, `web/panels/{objectWindow,renderViewport,objectPreviewDrawer,ckModalDialogs,cellViewWindow,shadersDock}.js`.

## 4. Core Form `data` Schemas
- **`Item`**: `display_name`, `mesh_path` (`meshes/.../*.glb`), `parts` (`[{id, material_mg: {Fe: 850000}, conductivity}]` or dict), `bounds_half_extents` (`[hx, hy, hz]`), `scripts` / `activators`.
- **`Animation`**: `clip_name`, `category`, `duration_s`, `looping`, `full_body`, `preview_weapon`, `clip_path` (`animations/<clip_name>.glb`). Common `skeleton.glb` bones: `Pelvis`, `Spine0`, `Spine1`, `Chest`, `Neck`, `Head`, `Clavicle.L/R`, `UpperArm.L/R`, `Forearm.L/R`, `Hand.L/R`, `WeaponHand.L/R`, `EquipNode.L/R`, `ShieldNode.L`, `Thigh.L/R`, `Calf.L/R`, `Foot.L/R`, `WingRoot.L/R`, `WingMid.L/R`, `WingTip.L/R`.
- **`Actor`**: `display_name`, `program_id`, `skeleton_path` (`meshes/actors/humanoid/skeleton.glb`), `height_m`, `body_morphs` (`{Petite: 0.2, Athletic: 0.6}`), `body_meshes`, `Packages`, `stats`, `starting_Loadout`.
- **`Light`**: `light_kind`, `color_rgb`, `lumen_fade`, `radius_m`, `emit_offset`, `heat_temp_k`.

## 5. Build & Verification Commands
- **Rust tests & release build:** `cd packages/oasis/engine && cargo test --workspace` / `cargo build --release --workspace` (on Windows, move aside running `oasis-game.exe` first).
- **Compile & smoke test:** `python -m oasis.cli compile && python -m oasis.cli headless-smoke --ticks 60`
- **Backend & frontend tests:** `python -m pytest tests/oasis/ -q` and `node --test --test-reporter=tap tests/oasis/*.test.js` (run `node scripts/buildWeb.js` after editing `packages/*/web/`).

- **Oasis Engine Testing Scope:** Oasis is a general-purpose 3D game engine and builder. Tests MUST ONLY exercise engine mechanics (asset compilation, VFS/GLB loading, skeletal rigs, XPBD physics, camera/input, Rhai VM) and Oasis Builder capabilities using self-contained synthetic fixtures. Never write tests against specific plugins (`core.oesm`, `sanctuary.oesp`), characters, items, cells, or game builds.
