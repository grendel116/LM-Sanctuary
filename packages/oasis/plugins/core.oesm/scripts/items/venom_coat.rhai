/*---
id: core:script_venom_coat
display_name: Venom Weapon Coating
attaches_to: [Item]
events: [on_use]
writes: [weapon_poison]
params:
  - key: damage
    type: number
    doc: Poison damage applied to equipped weapon
    default: 14.0
---*/

fn on_use(ctx) {
    ctx.set("weapon_poison", ctx.param("damage"));
}
