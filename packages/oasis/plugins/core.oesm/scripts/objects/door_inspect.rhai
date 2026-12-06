/*---
id: core:script_door_inspect
display_name: Door Interact
attaches_to: [Object]
events: [on_interact]
writes: [action_door, play_sfx]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "door"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Inspect Door"
  - key: open_sfx
    type: form_ref
    ref_type: SoundEffect
    doc: Sound effect on open
    default: "core:sfx_door_open"
  - key: close_sfx
    type: form_ref
    ref_type: SoundEffect
    doc: Sound effect on close
    default: "core:sfx_door_close"
  - key: offset
    type: vec3
    doc: Local door node offset (m)
    default: [0.0, 0.0, 0.0]
---*/

fn on_interact(ctx) {
    ctx.set("action_door", #{
        prompt: ctx.param("prompt"),
        open_sfx: ctx.param("open_sfx"),
        close_sfx: ctx.param("close_sfx"),
    });
}
