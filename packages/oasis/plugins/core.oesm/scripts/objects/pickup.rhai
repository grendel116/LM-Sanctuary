/*---
id: core:script_pickup
display_name: Pick Up Item
attaches_to: [Object, Item]
events: [on_interact]
writes: [action_pickup, play_sfx]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "pickup"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Pick Up"
  - key: offset
    type: vec3
    doc: Local pickup node offset (m)
    default: [0.0, 0.0, 0.0]
  - key: pickup_sfx
    type: form_ref
    ref_type: SoundEffect
    doc: Optional sound effect played on pickup
    default: ""
---*/

fn on_interact(ctx) {
    ctx.set("action_pickup", #{ prompt: ctx.param("prompt") });
    let sfx = ctx.param("pickup_sfx");
    if sfx != "" {
        ctx.set("play_sfx", sfx);
    }
}
