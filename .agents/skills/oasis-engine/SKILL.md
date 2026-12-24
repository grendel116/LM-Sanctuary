---
name: oasis-engine
title: Oasis Engine, Oasis Builder & Form Authoring
description: Author, override, validate, inspect, and compile Oasis Forms, plugins, cells, characters, WGSL shaders, and Rust crates.
---
# Oasis Engine & Builder Skill

Canonical docs (read only what the task needs):
- Engine/CLI/plugins/errors: `docs/oasis/DEV.md`
- Cells, `core:fx_stylized_toon`, `floating_flora`, `monster_spawns`, lighting & scene gate: `docs/oasis/CELL.md`

## Core Rules
- **Plugin boundaries:**
  - `packages/oasis/plugins/core.oesm/` is frozen/complete base master source (only touch for minor primitive/engine adjustments).
  - `packages/oasis/plugins/sanctuary.oesp/` is where **all Sanctuary work** goes (records, `.glb` meshes, textures, animations, scripts). Both `.oesm` and `.oesp` are directories, never flat binary files; never create or read `packages/oasis/engine/plugins/`.
  - `data/oasis/plugins/` is where **all future new plugins** (new `.oesp`/`.oesl` plugins and runtime `loadorder.yaml`) go. Scratch goes in `data/tmp/scratch/`.
- **Git forensics first:** When an asset, mesh, or record is missing, reverted, or wrong, run `git log -n 5 --stat --follow -- <path>` (and `git log -n 5 --stat --since="2 days ago"`) before rebuilding or guessing—files may have moved in a recent reorganization.
- **Generic engine only:** Zero hardcoded plugin IDs in Rust crates. Tests under `tests/oasis/` use self-contained synthetic fixtures only.
- **Inspect first:** Run `python -m oasis.cli inspect --form "<ns:id>"` (or `list-forms`) before editing. Repair broken `.glb` assets in place instead of reverting unless asked.
- **Garment-to-body jiggle inheritance:** Any body-covering garment with `jiggle_enabled: false` (e.g., rigid armor or compression suits) or `cloth_sim.enabled: true` automatically suppresses shader jiggle on both the garment and the underlying body. Skin-tight `body_shell_*` outfits that should move with the body keep `cloth_sim.enabled: false` (and `jiggle_enabled` omitted or `true`).
- **Conserve elements:** Every `Item` part `material_mg` obeys `delta_mg == 0` across planetary pools (`core.oesm/elements.yaml`).

## Fast Path (`python -m oasis.cli` / `oasis_engine` MCP)
- Read & audit VFS/Git: `inspect --form <ns:id>`, `list-forms --type <T> --query <q>`, `audit-assets [--query <name>]`, `export-schema`
- Edit: `save-form --form <ns:id> --data '<json>'` (add `--create --type <T>` for new Forms), `revert-form --form <ns:id>`, `update-cell-ref --cell <cell_id> --ref <ref_id> --base <base_id> --pos x,y,z --rot rx,ry,rz --scale 1.0`
- Inspect & audit: `render-inspection --form <ns:id> [--pose <clip>] [--apparel <item,...>] [--resolution N] [--out-dir D]` (MCP: `render_inspection`) → requires `0/0/0` topology in `audit.json` and `>= 9.0/10` visual review before advancing.
- Verify: `validate`, `compile`, `headless-smoke --ticks 60`, `cd packages/oasis/engine && cargo test --workspace && cargo build --release --workspace`, `.venv/bin/python -m pytest tests/oasis/test_engine_and_builder_capabilities.py -q`, `node --test --test-reporter=tap tests/oasis/*.test.js` (`node scripts/buildWeb.js` after `packages/*/web/` edits).
