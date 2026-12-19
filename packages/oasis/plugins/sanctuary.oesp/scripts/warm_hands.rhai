// Warm Hands at Brazier Flame
fn on_tick(ctx) {
    if ctx.get("heat_lit") != true {
        return;
    }
    ctx.set("warm_hands_aura", #{
        radius_m: ctx.param("radius_m", 1.25),
        heat_gain_k_per_s: ctx.param("heat_gain_k_per_s", 0.35),
        dry_rate_per_s: ctx.param("dry_rate_per_s", 0.08),
        max_temp_k: ctx.param("max_temp_k", 311.0),
    });
}

fn on_interact(ctx) {
    ctx.warm_hands();
}
