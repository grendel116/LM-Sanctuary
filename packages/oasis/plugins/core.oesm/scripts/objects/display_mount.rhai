/*---
id: core:script_display_mount
display_name: Display Mount
attaches_to: [Object]
events: [on_interact]
writes: [action_display_mount]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "display_slot"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Hang Equipped Weapon"
  - key: offset
    type: vec3
    doc: Local mount node offset (m)
    default: [0.0, 0.0, 0.0]
---*/

fn on_interact(ctx) {
    ctx.set("action_display_mount", #{ prompt: ctx.param("prompt") });
}
