// Eagle Eye Arrow Recovery
fn on_use(ctx) {
    ctx.add_stat_bonus(
        ctx.param("stat_bonus_key", "arrow_recovery_chance"),
        ctx.param("magnitude", 0.25),
        ctx.param("duration_s", 120.0),
    );
}
