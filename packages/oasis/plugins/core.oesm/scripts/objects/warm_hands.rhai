/*---
id: core:script_warm_hands
display_name: Warm Hands at Flame
attaches_to: [Object]
events: [on_interact]
writes: [action_warm_hands]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "warm_hands"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Warm Hands at Flame"
  - key: offset
    type: vec3
    doc: Local interaction node offset (m)
    default: [0.0, 0.40, 0.0]
---*/

fn on_interact(ctx) {
    ctx.set("action_warm_hands", #{ prompt: ctx.param("prompt") });
}
