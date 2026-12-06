/*---
id: core:spell_sanctuary_mend
display_name: Sanctuary Mend
attaches_to: [Spell]
events: [on_cast]
writes: [restore_health]
params:
  - key: magicka_cost
    type: number
    doc: Magicka cost per cast
    default: 18.0
  - key: cooldown_s
    type: number
    doc: Cooldown duration (s)
    default: 1.0
  - key: range_m
    type: number
    doc: Self/touch range (m)
    default: 1.0
  - key: cone_cos
    type: number
    doc: Cone cosine
    default: 1.0
  - key: magnitude
    type: number
    doc: Health restored per cast
    default: 30.0
---*/

fn on_cast(ctx) {
    ctx.set("restore_health", ctx.param("magnitude"));
}
