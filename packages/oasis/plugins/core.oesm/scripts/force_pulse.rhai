// Force Pulse
fn spell_config() {
    #{
        magicka_cost: 14.0,
        cooldown_s: 0.55,
        range_m: 4.0,
        cone_cos: 0.35,
        impulse: 42.0,
        lift: 0.14,
        monster_damage: 12.0,
        burst_scale: 0.45,
    }
}

fn on_cast(ctx) {
    ctx.cast_impulse(#{
        range_m: ctx.param("range_m", 4.0),
        cone_cos: ctx.param("cone_cos", 0.35),
        impulse: ctx.param("impulse", 42.0),
        lift: ctx.param("lift", 0.14),
        monster_damage: ctx.param("monster_damage", 12.0),
        burst_scale: ctx.param("burst_scale", 0.45),
    });
}
