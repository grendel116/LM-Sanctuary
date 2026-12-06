/*---
id: core:spell_force_pulse
display_name: Force Pulse
attaches_to: [Spell]
events: [on_cast]
writes: [cast_impulse]
params:
  - key: magicka_cost
    type: number
    doc: Magicka cost per cast
    default: 14.0
  - key: cooldown_s
    type: number
    doc: Cooldown duration (s)
    default: 0.55
  - key: range_m
    type: number
    doc: Cone reach (m)
    default: 4.0
  - key: cone_cos
    type: number
    doc: Minimum forward dot product for targets in cone
    default: 0.35
  - key: impulse
    type: number
    doc: Horizontal impulse applied to targets
    default: 42.0
  - key: lift
    type: number
    doc: Vertical lift factor
    default: 0.14
  - key: monster_damage
    type: number
    doc: Damage dealt to hostile monsters
    default: 12.0
  - key: burst_scale
    type: number
    doc: Visual burst scale
    default: 0.45
  - key: cast_particle_emitter
    type: form_ref
    ref_type: ParticleEmitter
    doc: Particle emitter spawned on cast
    default: "core:particle_candle_flame"
---*/

fn on_cast(ctx) {
    ctx.set("cast_impulse", #{
        range_m: ctx.param("range_m"),
        cone_cos: ctx.param("cone_cos"),
        impulse: ctx.param("impulse"),
        lift: ctx.param("lift"),
        monster_damage: ctx.param("monster_damage"),
        burst_scale: ctx.param("burst_scale"),
    });
}
