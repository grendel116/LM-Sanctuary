// Sanctuary Mend
fn spell_config() {
    #{
        magicka_cost: 18.0,
        cooldown_s: 1.0,
        range_m: 1.0,
        cone_cos: 1.0,
    }
}

fn on_cast(ctx) {
    ctx.restore_health(ctx.param("magnitude", 30.0));
}
