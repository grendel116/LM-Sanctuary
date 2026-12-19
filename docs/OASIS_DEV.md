# Oasis Developer Guide

Repeatable command sequences, plugin contract, and building rules for the **Oasis** 3D engine, **Oasis Builder**, and local-LLM-assisted authoring in LM-Sanctuary.

For broader system context, see [ARCHITECTURE.md](ARCHITECTURE.md) and [REPO_MAP.md](REPO_MAP.md).

---

## 1. Architecture at a Glance

| Layer | Path | Role |
|---|---|---|
| Rust Engine Workspace | `packages/oasis/engine/` | `oasis-core`, `forge-pack`, `oasis-sim`, `oasis-mcp`, `oasis-game` |
| Base Plugins (Immutable) | `packages/oasis/plugins/` | Git-tracked masters/plugins (`core.oesm`, `sanctuary.oesp`) + `loadorder.yaml` |
| User Plugin Overlay (Writable) | `data/oasis/plugins/<active_plugin>/` | Non-destructive Form overrides, new Forms, `.glb` / `.blend` uploads |
| Compiled Archive | `data/oasis/world.opak` | Deterministic binary archive built from merged load order |
| Python CLI & Bridge | `packages/oasis/{cli.py,vfs.py,anim_io.py,forge3d.py,modeling_bridge.py,slm_sidecar.py}` | Form authoring, Blender/Cycles pipeline, VFS resolution, Actor SLM sidecar |
| Oasis Builder UI | `packages/oasis/web/` + `packages/oasis/routes/oasis.py` | Browser-based Creation-Kit-style editor & WebGPU preview |
| Engine & Builder Tests | `tests/oasis/` | Synthetic-fixture tests only (see [§5](#5-testing-scope--verification)) |

---

## 2. Command Sequences

Run Python (`PYTHONPATH=packages .venv/bin/python -m oasis.cli ...`) and `forge-pack` commands from the **repo root** unless noted otherwise.

> **Cwd trap:** Running commands from `packages/oasis/engine/` breaks relative `../../plugins` paths. Always pass `packages/oasis/plugins/loadorder.yaml` (the **file path**, not the directory) to `forge-pack`.

### 2.1 Rust Engine Build & Verification

```bash
# Build all workspace crates (always use --workspace, not -p alone)
cd packages/oasis/engine && cargo build --workspace
cd packages/oasis/engine && cargo build --release --workspace

# Run Rust workspace tests
cd packages/oasis/engine && cargo test --workspace
```

On Windows, move aside a running `oasis-game.exe` before a release rebuild, and verify binary timestamps after building.

### 2.2 Validate, Compile & Smoke Test

```bash
# Fast path via Python CLI (resolves active overlay + compiles data/oasis/world.opak)
python -m oasis.cli validate
python -m oasis.cli compile
python -m oasis.cli headless-smoke --ticks 60
python -m oasis.cli simulate --cell sanctuary:cell_sanctuary_pool --ticks 120
```

Direct Rust binaries (replace `<target>` with `debug` or `release`):

```bash
# forge-pack (always pass loadorder.yaml file path)
./packages/oasis/engine/target/<target>/forge-pack schema --json
./packages/oasis/engine/target/<target>/forge-pack init-plugin data/oasis/plugins/my_mod.oesp --id my_mod --kind plugin --masters core --loadorder data/oasis/plugins/loadorder.yaml
./packages/oasis/engine/target/<target>/forge-pack validate packages/oasis/plugins/loadorder.yaml --json
./packages/oasis/engine/target/<target>/forge-pack build packages/oasis/plugins/loadorder.yaml --out data/oasis/world.opak --json
./packages/oasis/engine/target/<target>/forge-pack inspect data/oasis/world.opak <form_or_editor_id> --json
./packages/oasis/engine/target/<target>/forge-pack init-assets packages/oasis/plugins

# oasis-sim (deterministic headless tick runner or HTTP daemon; --state-dir stores saves/*.osav)
./packages/oasis/engine/target/<target>/oasis-sim run --opak data/oasis/world.opak --cell <cell_id> --ticks 60 --seed 42
./packages/oasis/engine/target/<target>/oasis-sim serve --opak data/oasis/world.opak --cell <cell_id> --state-dir data/oasis --port 5190

# oasis-game (rebuilds .opak automatically if source mtime is newer; F5 quicksave / F9 quickload)
./packages/oasis/engine/target/<target>/oasis-game --opak data/oasis/world.opak --cell <cell_id> --headless-smoke 120
```

`oasis-game` flags: `--plugins <dir>` (auto-prefers `data/oasis/plugins` if its `loadorder.yaml` exists, else `packages/oasis/plugins`), `--opak <path>`, `--cell <id>`, `--sanctuary-url <url>` (default `http://127.0.0.1:5000`), `--ipc-port <port>` (default `5191`), `--headless-smoke <frames>`.

### 2.3 Form Authoring & Asset Pipeline (`python -m oasis.cli`)

**Schema & plugin scaffolding (`python -m oasis.cli`):**

```bash
python -m oasis.cli export-schema
python -m oasis.cli init-plugin --id my_mod --masters core --register
```

**Inspect first (read-only):**

```bash
python -m oasis.cli list-forms --type Animation --query attack
python -m oasis.cli inspect --form "<ns:id>"
python -m oasis.cli inspect-glb --form "<ns:id>"   # or --glb path/to/model.glb
```

**Non-destructive edits in `data/oasis/plugins/<active_plugin>/`:**

```bash
# Override an existing Form (writes override YAML, validates, compiles world.opak)
python -m oasis.cli save-form --form "<ns:id>" --data '<json>'
python -m oasis.cli save-form --form "<ns:id>" --data-file data/tmp/scratch/form.json

# Mint a new Form in the active plugin
python -m oasis.cli save-form --form "<ns:id>" --create --type Item --data-file data/tmp/scratch/item.json

# Revert an override back to base plugin values
python -m oasis.cli revert-form --form "<ns:id>"

# Place or move a cell reference
python -m oasis.cli update-cell-ref --cell <cell_id> --ref <ref_id> --base <editor_id> --pos x,y,z --rot rx,ry,rz --scale 1.0
```

**Blender / Cycles PBR / GLB pipeline:**

```bash
python -m oasis.cli modeling-status
python -m oasis.cli run-blender-script --script <path.py> --glb <out.glb>
python -m oasis.cli override-mesh --form "<ns:id>" --glb <in.glb>
python -m oasis.cli import-forged-glb --form "<ns:id>" --glb <in.glb> --item-class Furniture --element AlSi --mass-mg 5000000
python -m oasis.cli import-cell-glb --glb <in.glb> --cell <cell_id>
python -m oasis.cli bake-pbr-maps --form "<ns:id>" --glb <in.glb> --resolution 1024
python -m oasis.cli build-prop --form "<ns:id>" --script <gen.py> --glb <out.glb> --bake --smoke-ticks 60
python -m oasis.cli conform-clothing --clothing <cloth.glb> --body <body.glb> [--transfer-weights]
```

**Perception & actor intent:**

```bash
python -m oasis.cli perceive --actor <actor_id> --cell <cell_id>
python -m oasis.cli act --actor <actor_id> --action idle [--target-pos x,y,z] [--target-id <id>] [--text "..."]
```

### 2.4 Frontend Rebuild & Tests

```bash
# Required after editing packages/*/web/
node scripts/buildWeb.js

# Backend tests (use .venv/Scripts/python.exe on Windows)
.venv/bin/python -m pytest tests/oasis/test_engine_and_builder_capabilities.py -q

# Frontend tests
node --test --test-reporter=tap tests/oasis/builderCapabilities.test.js
```

---

## 3. Two-Tier Plugin Contract

### 3.1 Immutable Base + Writable Overlay

1. **`packages/oasis/plugins/`** contains git-tracked base plugins (`core.oesm`, `sanctuary.oesp`) and the canonical `loadorder.yaml`. Never write runtime edits, uploads, or caches here.
2. **`data/oasis/plugins/`** overlays `packages/oasis/plugins/` at runtime (with an optional `data/oasis/plugins/loadorder.yaml`). All user overrides, new Forms, `.glb` uploads, and `.blend` exports live under `data/oasis/plugins/<active_plugin>/`.
3. `oasis_core::vfs::resolve_plugin_roots` checks the `data/oasis/plugins` suffix and loads `packages/oasis/plugins` first, then `data/oasis/plugins` on top — later entries win per virtual asset path and Form override.

### 3.2 `loadorder.yaml` & `plugin.yaml`

`loadorder.yaml`:

```yaml
schema_version: 1
active_plugin: sanctuary.oesp
plugins:
  - path: core.oesm
    enabled: true
  - path: sanctuary.oesp
    enabled: true
```

`plugin.yaml` (required inside every plugin directory):

```yaml
schema_version: 1
id: "sanctuary"          # namespace prefix for editor_ids ("sanctuary:...")
kind: "plugin"           # "master" (.oesm) or "plugin" (.oesp)
version: "0.1.0"
author: "LM-Sanctuary"
masters: ["core"]        # dependencies must appear earlier in loadorder.yaml
description: "..."
```

### 3.3 Virtual Filesystem (VFS) Asset Roots

`oasis-core` scans these subdirectories inside each plugin root. Paths must be normalized relative paths (no empty segments, `.`, or `..`):

`meshes/`, `animations/`, `textures/`, `shaders/`, `materials/`, `light_placer/`, `scripts/`, `sound/`, `interface/`, `data/`

Direct Blender-compatible `.glb` conventions:
- **Meshes:** `meshes/**/*.glb` (referenced via `mesh_path`)
- **Humanoid Skeleton:** `meshes/actors/humanoid/skeleton.glb` (`core:actor_skeleton_humanoid`)
- **Animations:** `animations/<clip_name>.glb` (referenced via `clip_path` on `Animation` Forms)
- Common `skeleton.glb` bones: `Pelvis`, `Spine0`, `Spine1`, `Chest`, `Neck`, `Head`, `Clavicle.L/R`, `UpperArm.L/R`, `Forearm.L/R`, `Hand.L/R`, `WeaponHand.L/R`, `EquipNode.L/R`, `ShieldNode.L`, `Thigh.L/R`, `Calf.L/R`, `Foot.L/R`, `WingRoot.L/R`, `WingMid.L/R`, `WingTip.L/R`.

### 3.4 Record Schema (`AuthoringRecord`)

Every YAML file under `records/**` deserializes with `#[serde(deny_unknown_fields)]`:

| Field | Required | Notes |
|---|---|---|
| `record_type` | Yes | One of the 23 `RecordType` variants below |
| `local_id` | New defs | Unique `u32` within the defining plugin |
| `editor_id` | New defs | Namespaced ID (`<ns>:<name>`), unique across load order |
| `override` | Overrides | Target `editor_id` or FormID to patch (must match `record_type`) |
| `disabled` | No | Optional `bool` |
| `deleted` | No | Optional `bool` (prefer `disabled: true` over deleting referenced records) |
| `data` | Yes | JSON/YAML object matching the `record_type` schema |

Valid `RecordType` variants: `Object`, `Item`, `Actor`, `Skeleton`, `Physics`, `Animation`, `Monster`, `Light`, `Particle`, `Substance`, `Soundscape`, `Sound`, `Prefab`, `Cell`, `Weather`, `Grade`, `Wind`, `Shader`, `Article`, `Map`, `Board`, `Quest`, `Scene`.

**Example `Item` record:**

```yaml
record_type: Item
local_id: 1026
editor_id: core:item_aegis_shield
data:
  item_class: Weapon
  mesh_path: meshes/weapons/sanctuary_aegis_shield.glb
  dimensions_m: [0.54, 0.54, 0.12]
  colliders:
    - mode: dynamic
      friction: 0.72
      restitution: 0.06
      shape: { kind: box, half_extents_m: [0.27, 0.27, 0.06] }
  parts:
    body:
      material_mg: { Bio: 1150000, Cu: 650000 }
```

**Example `Animation` record:**

```yaml
record_type: Animation
local_id: 1806
editor_id: core:anim_dash_fwd
data:
  clip_name: dash_fwd
  category: Locomotion
  duration_s: 0.6061
  looping: true
  full_body: true
  clip_path: animations/dash_fwd.glb
```

### 3.5 Conservation & Material Invariant

`packages/oasis/plugins/core.oesm/elements.yaml` defines closed element budgets (`H2O`, `CaCO3`, `SiO2`, `Fe`, `Cu`, `C`, `Au`, `N2`, `O2`, `Ex`, etc.). Every `Item` part's `material_mg` draws from planetary `ResourcePoolDef` pools (`delta_mg == 0` invariant). Unknown elements fail validation with `E_ELEMENT_UNKNOWN`.

### 3.6 Core Engine Protocols & System Configs

- **Interface configs (`core.oesm/interface/`):**
  - `controls.yaml` (`bindings` keyboard map + optional `gamepad` map; `quicksave: F5`, `quickload: F9`)
  - `dialogue_camera.yaml`, `selection.yaml`
  - `audio_mixer.yaml` (`master`, `sfx`, `ambient`, `dialogue`, `ui` gains in `[0.0, 2.0]`)
  - `physics_config.yaml` (`tick_hz`, `gravity_mps2`, `solver_iterations`, `sleep_linear_threshold`, `sleep_angular_threshold`)
- **Save/Load Delta Protocol (`.osav`):**
  - Versioned JSON delta (`SaveDelta`, `schema_version: 1`) written atomically under `<state_dir>/saves/<slot>.osav` (default `data/oasis/saves/quicksave.osav`). Persists `cell_id`, `tick`, `player_hp/sp/mp`, entity transforms, spawned/despawned refs, light states, `world_flags`, `quest_stages`, `inventories`, `completed_scenes`, and `visited_topics`.
  - Triggered via `F5` / `F9` in `oasis-game`, `POST /world/{save,load}` on `oasis-game` IPC (`:5191`), or `POST /sim/{save,load}` on `oasis-sim serve` (`:5190`).
- **Multi-Cell Transitions & Live `.opak` Hot-Reload:**
  - `SimWorld::transition_to_cell` / `GameSession::transition_to_cell` loads the target `Cell` from `.opak` while preserving cross-cell state (vitals, flags, quest stages, inventories, completed scenes, visited topics, tick). Exposed via door warps, Rhai `ctx.load_cell(...)`, `POST /sim/transition_cell`, and `POST /world/transition_cell`.
  - `POST /world/reload` reloads `world.opak` and VFS assets live in `oasis-game` while preserving runtime delta state.
- **Generic Rhai Host API (`oasis-sim/src/script_vm.rs`):**
  - `core.oesm/scripts/` holds only universal interaction templates (`sit`, `pickup`, `door_inspect`, `friendly_sandbox`); game-specific scripts belong in game plugins (e.g. `sanctuary.oesp/scripts/`).
  - Engine primitives available on `ctx`: `script_id()`, `param(k[, default])`, `get(field[, target])`, `set(field[, target], val)`, `add_activator(spec)`, `play_sfx(id)`, `spawn_entity(base, pos[, rot_deg])`, `despawn_entity(ref)` / `despawn(ref)`, `teleport(ref, pos)` / `set_pos(ref, pos)`, `find_refs(pos, radius_m)`, `emit(event, payload)`, `schedule_timer(id, delay_s, script_id, fn[, params])`, `cancel_timer(id)`, `set_quest_stage(qid, stage)`, `get_quest_stage(qid)`, `set_flag(flag, bool)`, `has_flag(flag)`, `load_cell(cell_id[, pos, yaw_deg])`, `notify(msg[, dur_s])`, `play_anim(ref, clip)`, `set_light(ref, bool)`, `set_weather(weather_id)`, `give_item(ref, item, qty)`, `take_item(ref, item, qty)`, `transfer_item(from, to, item, qty)`, `item_count(ref, item)`. (Note: `spawn` is a reserved keyword in Rhai, so use `spawn_entity`.)

### 3.6b Stylized Rendering, Flora, Spawns & Apparel Protocols

All are engine-generic: no plugin IDs are hardcoded in the crates, and each has synthetic-fixture tests.

- **`StylizedToon` shader feature** (`core:fx_stylized_toon`, ships `enabled: false`; a plugin enables it with a `Shader` override record). Soft stepped diffuse ramp with a cool shadow tint, skin blush, fresnel rim, thin-film iridescence, translucent wings, cel-banded caustic water with limb-ripple rings, and submerged caustics. No ink outlines. `TruePBR` is unchanged when it is off. Settings: `shadow_size`, `shadow_blend`, `shadow_tint_rgb`, `rim_strength`, `skin_blush_strength`, `water_caustic_strength`.
- **`water_pool.floating_flora`** (`FloatingFloraSpec`: `id`, `mesh_path`, `count<=512`, `scale_range`, `drift_speed_mps`, `bob_amplitude_m`, `wake_push_radius_m`, `pigment_rgb`). Buoyant, deterministic drift and bob. Actors and monsters wading in the pool push the flora away.
- **`Cell.monster_spawns`** (`CellMonsterSpawnRule`: `monster_id`, `interval_range_s` default `[60,120]`, `max_alive`, `spawn_zone` `pool|cell`, `aggro_companions`). When present it replaces the legacy 300s timer. Companion `Actor`s enter and leave `combat_actors` with the threat.
- **Actor outfits**: `Actor.starting_outfit: [item_id]`, and `Item.apparel_slot` plus `Item.worn_mesh_path`. Apparel is skinned to the wearer's skeleton and morph-conformed to the wearer's `body_morphs`. Rhai: `equip_apparel(actor, item)`, `unequip_apparel(actor, slot)`, `wearing_apparel(actor, slot)`. Persisted in `.osav` (`equipped_apparel`). Validation: `E_DANGLING_REF`, `E_REF_TYPE_MISMATCH`, `E_ASSET_MISSING`.
- **Inspection renders**: `PYTHONPATH=packages .venv/bin/python -m oasis.cli render-inspection (--form <id> | --glb <file.glb>) [--pose <clip>] [--apparel <item,...>] [--resolution N] [--out-dir D]` writes `three_quarter.png`, `closeup.png`, `wireframe.png` and `audit.json` (`open_boundary_edges`, `non_manifold_edges`, `disconnected_islands`, `degenerate_faces`, vertex and triangle counts). Also exposed as the `render_inspection` MCP tool. Run headless Blender from `data/tmp/scratch/`. The Snap build cannot read `/tmp`. `--glb` takes `.glb` only.
- **Art review gate**: after each modeling or texturing round, render `--form` (not bare `--glb`, which skips `diffuse_map`) and review all three views plus `audit.json`. Geometry audits must read 0/0/0. Visual score must be >= 9/10 before moving on.

### 3.7 Validation Error Codes (`forge-pack`)

| Category | Codes |
|---|---|
| Load order & manifests | `E_LOADORDER_IO`, `E_PLUGIN_IO`, `E_PLUGIN_MISSING`, `E_DUPLICATE_PLUGIN`, `E_MISSING_MASTER`, `E_MASTER_ORDER`, `E_CYCLIC_MASTER` |
| IDs & overrides | `E_FORM_ID`, `E_RECORD_ID_MISSING`, `E_DUPLICATE_LOCAL_ID`, `E_DUPLICATE_EDITOR_ID`, `E_DUPLICATE_OVERRIDE`, `E_OVERRIDE_TYPE_MISMATCH`, `E_DANGLING_REF`, `E_REF_TYPE_MISMATCH`, `E_UDR_DELETED_REF`, `E_FULL_SLOT_OVERFLOW` |
| Schema & data | `E_PARSE_ERROR`, `E_SCHEMA_INVALID`, `E_DATA_JSON_INVALID`, `E_RECORD_IO`, `E_PBR_BOUNDS`, `E_SUBSTANCE_INVALID`, `E_PARTICLE_INVALID`, `E_RECIPE_EMPTY`, `E_GM_ONLY_LEAK` |
| Colliders & animations | `E_COLLIDER_INVALID`, `E_COLLIDER_DYNAMIC_COUNT`, `E_ANIM_CLIP_NAME`, `E_ANIM_DURATION` |
| Lights & scripts | `E_LIGHT_ID_OVERFLOW`, `E_LIGHT_SLOT_OVERFLOW`, `E_LIGHT_TYPE`, `E_LIGHT_PLACER_IO`, `E_SCRIPT_HEADER`, `E_SCRIPT_IO`, `E_SCRIPT_MISSING`, `E_SCRIPT_SYNTAX` |
| Elements & VFS | `E_ELEMENTS`, `E_ELEMENTS_IO`, `E_ELEMENTS_MISSING`, `E_ELEMENT_UNKNOWN`, `E_ASSET_MISSING`, `E_ASSET_PATH`, `E_VFS` |

---

## 4. Building Rules (Humans & Local LLMs)

1. **`packages/` is immutable at runtime.** Write overrides, new Forms, `.glb` uploads, and `.blend` exports strictly to `data/oasis/plugins/<active_plugin>/`. Scratch scripts and temp JSON go in `data/tmp/scratch/`.
2. **Inspect before editing.** Run `python -m oasis.cli inspect --form "<ns:id>"` to check `defining_file`, `winning_file`, `active_file`, and `mesh_metrics` (`dimensions_m`, `missing_byte_offset_views`).
3. **Repair imported `.glb` overrides in place.** If `winning_file` points to a user `.glb` override with scale/orientation issues, normalize/repair it in place (`missing_byte_offset_views == 0`, ground Y) rather than reverting to base unless explicitly asked.
4. **Edit base plugins only on explicit request.** When permanently changing `core.oesm` or `sanctuary.oesp`, edit `defining_file` directly, then run `python -m oasis.cli compile && python -m oasis.cli headless-smoke --ticks 60`.
5. **Fail loud and validate every mutation.** Never leave an uncompiled edit; `save-form` validates and compiles `data/oasis/world.opak` atomically. After manual YAML edits, run `python -m oasis.cli validate` and `compile`.
6. **Rebuild web bundle after UI edits.** Any change under `packages/oasis/web/` requires `node scripts/buildWeb.js`.
7. **Keep `cargo build --workspace` consistent.** Never rely on `cargo build -p <crate>` alone when cross-crate changes occur.

---

## 5. Testing Scope & Verification

Oasis is a **general-purpose 3D game engine and builder**. All automated tests under `tests/oasis/` MUST:
- Exercise only **engine mechanics** (asset compilation, VFS/GLB loading, skeletal rigs, XPBD physics, camera/input, Rhai VM) and **Oasis Builder** capabilities.
- Use **self-contained synthetic fixtures** (temp plugin dirs, generated minimal records/GLBs).
- **Never** assert against specific shipped plugins (`core.oesm`, `sanctuary.oesp`), characters, items, cells, or game builds.

---

## 6. Local LLM & MCP Tooling

### 6.1 `oasis-mcp` (Authoring / Build Tools)

`packages/oasis/engine/crates/oasis-mcp` exposes deterministic stdio MCP tools for local or remote coding agents:

| Tool | Required Args | Purpose |
|---|---|---|
| `export_schema` | *(none)* | Export single-source-of-truth Oasis JSON schema, Rhai API & error codes |
| `init_plugin` | `plugin_dir`, `id` | Scaffold a new plugin (`plugin.yaml` + VFS dirs; optional `loadorder_path`) |
| `save_form` | `plugin_dir`, `record_type`, `editor_id`, `data` | Create or override a YAML Form record (refuses `packages/` by default) |
| `revert_form` | `plugin_dir`, `editor_id` | Remove an override/record YAML from a writable plugin dir |
| `update_cell_ref` | `plugin_dir`, `cell_id`, `ref_id` | Insert or update a `PlacedRef` in a Cell YAML |
| `inspect_glb` | `glb_path` | Inspect `.glb` bounds, mesh/vertex counts, morph targets & animations |
| `validate_records` | `loadorder_path` | Validate YAML plugins, load order, FormIDs, and material bounds |
| `pack_plugins` | `loadorder_path`, `output_opak` | Compile plugins into deterministic `.opak` archive |
| `inspect_form` | `opak_path`, `form_or_editor_id` | Inspect compiled record + override provenance |
| `run_headless_sim` | `opak_path`, `cell_id`, `ticks` (`seed` opt.) | Run 60 Hz headless sim + conservation audit |
| `list_vfs_assets` | `opak_path` | List resolved VFS assets and override provenance |

### 6.2 Recommended Local-LLM Authoring Loop

1. `inspect` / `list-forms` (or MCP `inspect_form` / `list_vfs_assets`) to gather ground-truth paths and schemas.
2. Draft the minimal JSON/YAML patch or Blender script under `data/tmp/scratch/`.
3. Apply via `python -m oasis.cli save-form` / `build-prop` / `override-mesh` (writes strictly to `data/oasis/plugins/<active_plugin>/`).
4. Verify with `validate`, `compile`, and `headless-smoke --ticks 60` (or MCP `run_headless_sim`).
5. Inspect reported error codes (`E_*`) directly and fix root causes rather than bypassing validation.

### 6.3 Runtime Actor SLM Sidecar (`slm_sidecar.py`)

In-world Actor dialogue/behavior uses a dedicated lightweight `llama-server` sidecar on `127.0.0.1:8082` (`OASIS_SLM_PORT`). By security contract, it reads **only** public `chara_card_v3` JSON, `theme.json`, and live 3D perception with a transient in-RAM ring buffer — zero access to the `.kdbx` vault or Sanctuary session files.
