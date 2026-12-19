// Toggle Menorah Candle
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "candle"),
        kind: "light_candle",
        prompt: ctx.param("prompt", "Toggle Menorah Candle"),
        offset: ctx.param("offset", [0.0, 0.64, 0.0]),
        target_light_ref_id: ctx.param("target_light_ref_id", ""),
        target_emitter_ref_id: ctx.param("target_emitter_ref_id", ""),
    });
}

fn on_interact(ctx) {
    let lid = ctx.param("target_light_ref_id", "");
    let eid = ctx.param("target_emitter_ref_id", "");
    let next = !ctx.get("light_enabled", lid);
    ctx.set("light_enabled", lid, next);
    ctx.set("emitter_enabled", eid, next);
}
