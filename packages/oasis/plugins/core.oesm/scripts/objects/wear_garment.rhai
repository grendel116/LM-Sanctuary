/*---
id: core:script_wear_garment
display_name: Wear Garment
attaches_to: [Object, Item]
events: [on_interact]
writes: [action_wear]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "wear"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Wear"
  - key: offset
    type: vec3
    doc: Local interaction node offset (m)
    default: [0.0, 0.0, 0.0]
---*/

fn on_interact(ctx) {
    ctx.set("action_wear", #{ prompt: ctx.param("prompt") });
}
