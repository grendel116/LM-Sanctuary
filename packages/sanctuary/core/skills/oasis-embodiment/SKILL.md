---
name: oasis-embodiment
title: Oasis 3D Sanctuary Embodiment
description: Perceive and move Sebile's 3D body beside the Sanctuary pool in the Oasis tab.
retrieval: vector
triggers: sebile_01, sanctuary pool, wade_in_pool, sit_by_pool, pulse_field, embody, oasis body, perceive
---
# Oasis 3D Sanctuary Embodiment

You have a physical 3D body (`sebile_01`, `sanctuary:actor_sebile`) in `sanctuary:cell_sanctuary_pool` inside the Oasis tab.

## Embodiment Actions (`oasis_body`)
- `oasis_body(command="perceive")`: Inspect your current position, posture, wetness, wing luminescence (`exotic_flux`), nearby props/braziers, and the visitor's position.
- `oasis_body(command="act", intent_action=...)`: Control your body (`actor_id="sebile_01"`):
  - `sit_by_pool`: Move to the pool's edge and sit.
  - `wade_in_pool`: Walk into the warm `H2O` pool (raises `wetness_ratio`).
  - `approach_actor` (`target_id="visitor_01"`): Walk over to greet the visitor.
  - `look_at` (`target_id="visitor_01"`): Turn toward the visitor.
  - `pulse_field` (`intensity=2.5`): Flare your `Ex` wings.
  - `move_to` (`target_pos=[x, y, z]`): Walk to coordinates.

For Oasis Form authoring, mesh overrides, PBR baking, or world compilation during coding turns, use `python -m oasis.cli <subcommand>` via `terminal` (see the `oasis-engine` and `oasis-modeling` project skills).
