/*---
id: core:script_equip_weapon
display_name: Equip Weapon or Shield
attaches_to: [Item]
events: [on_interact]
writes: [action_equip, play_sfx]
params:
  - key: id
    type: string
    doc: Activator node identifier
    default: "grip"
  - key: prompt
    type: string
    doc: Interaction prompt shown when focused
    default: "Equip"
  - key: equip_slot
    type: enum
    doc: Target hand slot
    enum_values: [right_hand, left_hand]
    default: "right_hand"
  - key: weapon_class
    type: enum
    doc: Weapon handling class
    enum_values: [short, long, bow, shield]
    default: "short"
  - key: grip_euler_deg
    type: vec3
    doc: Grip rotation Euler angles (deg)
    default: [90.0, 0.0, 0.0]
  - key: attach_offset
    type: vec3
    doc: Hand bone attachment offset (m)
    default: [0.0, 0.0, 0.0]
  - key: loose_sfx
    type: form_ref
    ref_type: SoundEffect
    doc: Optional bow loose sound effect
    default: ""
  - key: offset
    type: vec3
    doc: Local equip node offset (m)
    default: [0.0, 0.0, 0.0]
---*/

fn on_interact(ctx) {
    ctx.set("action_equip", #{
        prompt: ctx.param("prompt"),
        equip_slot: ctx.param("equip_slot"),
        weapon_class: ctx.param("weapon_class"),
    });
}
