/*---
id: core:script_sit
display_name: Sit Marker
attaches_to: [Object, Item]
events: [on_interact]
writes: [action_sit]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "seat"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Sit"
  - key: posture
    type: enum
    doc: Target seated posture name
    enum_values: [sitting, sitting_lounge, sitting_poolside]
    default: "sitting"
  - key: offset
    type: vec3
    doc: Local seat node offset (m)
    default: [0.0, 0.0, 0.0]
  - key: facing_yaw_deg
    type: number
    doc: Optional facing yaw in degrees
    default: 0.0
---*/

fn on_interact(ctx) {
    ctx.set("action_sit", #{
        prompt: ctx.param("prompt"),
        posture: ctx.param("posture"),
        offset: ctx.param("offset"),
    });
}
