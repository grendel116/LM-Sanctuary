/*---
id: core:script_eagle_eye_bonus
display_name: Eagle Eye Arrow Recovery
attaches_to: [Item]
events: [on_use]
writes: [stat_bonus]
params:
  - key: stat_bonus_key
    type: string
    doc: Stat bonus key to buff
    default: "arrow_recovery_chance"
  - key: magnitude
    type: number
    doc: Bonus magnitude
    default: 0.25
  - key: duration_s
    type: number
    doc: Buff duration (s)
    default: 120.0
---*/

fn on_use(ctx) {
    ctx.set("stat_bonus", #{
        key: ctx.param("stat_bonus_key"),
        magnitude: ctx.param("magnitude"),
        duration_s: ctx.param("duration_s"),
    });
}
