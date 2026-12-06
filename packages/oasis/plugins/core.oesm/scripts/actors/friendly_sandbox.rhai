/*---
id: core:script_friendly_sandbox
display_name: Friendly Sandbox Mind
attaches_to: [Actor]
events: [on_tick]
reads: [in_dialogue]
writes: [procedure]
params:
  - key: roam_radius_m
    type: number
    doc: Roam radius around spawn (m)
    default: 6.5
  - key: dwell_s
    type: number
    doc: Dwell time at each sandbox point (s)
    default: 16.0
  - key: preferred_refs
    type: array
    doc: Preferred ref_ids to visit
    default: ["floor_01", "lounge_north"]
---*/

fn on_tick(ctx) {
    if ctx.get("in_dialogue") == true {
        ctx.set("procedure", #{ type: "dialogue_converse" });
        return;
    }
    ctx.set("procedure", #{
        type: "sandbox",
        radius_m: ctx.param("roam_radius_m"),
        dwell_s: ctx.param("dwell_s"),
        preferred_refs: ctx.param("preferred_refs"),
        interact_radius_m: ctx.param("roam_radius_m"),
    });
}
