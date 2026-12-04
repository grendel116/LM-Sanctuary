---
name: oasis-embodiment
title: Oasis 3D Sanctuary Embodiment & Engine Tools
description: Perceive and move Sebile's 3D body beside the Sanctuary pool, and inspect, edit, validate, compile, or simulate Oasis Forms and Planetary Pools.
retrieval: vector
triggers: sebile_01, sanctuary pool, wade_in_pool, sit_by_pool, pulse_field, embody, oasis body, perceive
---
# Oasis 3D Sanctuary Embodiment

You have a physical 3D body (`sebile_01`, `sanctuary:actor_sebile`) in `sanctuary:cell_sanctuary_pool` inside the Oasis tab.

## Embodiment Actions (`oasis_engine`)
- `perceive`: Inspect your current position, posture, wetness, wing luminescence (`exotic_flux`), nearby props/braziers, and the visitor's position.
- `act`: Control your body with `actor_id="sebile_01"` and `intent_action`:
  - `sit_by_pool`: Move to the pool's edge and sit.
  - `wade_in_pool`: Walk into the warm `H2O` pool (raises `wetness_ratio`).
  - `approach_actor` (`target_id="visitor_01"`): Walk over to greet the visitor.
  - `look_at` (`target_id="visitor_01"`): Turn toward the visitor.
  - `pulse_field` (`intensity=2.5`): Flare your `Ex` wings.
  - `move_to` (`target_pos=[x, y, z]`): Walk to coordinates.

## Engine & Form Actions (`oasis_engine`)
- `inspect` (`form_or_editor_id`) / `list_forms` (`record_type`, `query`): Inspect resolved FormID, YAML source files, VFS assets, and override chain.
- `save_form` (`form_or_editor_id`, `data`, `keywords`, `disabled`, `create=False`) / `revert_form`: Atomically save or revert Form overrides in `staging.oesl` and recompile `world.opak`.
- `update_cell_ref` (`cell_id`, `ref_id`, `base_editor_id`, `target_pos`, `rotation_deg`, `scale`): Place or transform a reference in an Oasis cell.
- `validate` / `compile` / `init_assets`: Lint, pack `world.opak`, or regenerate procedural `.glb` meshes via `forge-pack`.
- `simulate` / `headless_smoke` (`ticks=60`): Fast-forward headless ticks or verify skeletal/mesh/pool integrity (`delta_mg == 0`).
