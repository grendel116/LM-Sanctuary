/*---
id: core:script_light_candle
display_name: Toggle Menorah Candle
attaches_to: [Object, Item]
events: [on_interact]
reads: [light_enabled]
writes: [light_enabled, emitter_enabled]
params:
  - key: id
    type: string
    doc: Activator node identifier
    required: true
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Toggle Menorah Candle"
  - key: offset
    type: vec3
    doc: Local candle wick offset (m)
    default: [0.0, 0.64, 0.0]
  - key: target_light_ref_id
    type: string
    doc: Inline light id to toggle
    required: true
  - key: target_emitter_ref_id
    type: string
    doc: Inline particle emitter id to toggle
    required: true
---*/

fn on_interact(ctx) {
    let lid = ctx.param("target_light_ref_id");
    let eid = ctx.param("target_emitter_ref_id");
    let next = !ctx.get("light_enabled", lid);
    ctx.set("light_enabled", lid, next);
    ctx.set("emitter_enabled", eid, next);
}
