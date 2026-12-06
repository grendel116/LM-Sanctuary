// Toggle Brazier Flame
fn on_init(ctx) {
    ctx.add_activator(#{
        id: ctx.param("id", "brazier_toggle"),
        kind: "toggle_brazier",
        prompt: ctx.param("prompt", "Toggle Brazier Flame"),
        offset: ctx.param("offset", [0.0, 0.40, 0.0]),
        target_light_ref_id: ctx.param("target_light_ref_id", ""),
        target_emitter_refs: ctx.param("target_emitter_refs", []),
    });
}

fn on_interact(ctx) {
    let lid = ctx.param("target_light_ref_id", "");
    let eids = ctx.param("target_emitter_refs", []);
    let next = !ctx.get("light_enabled", lid);
    for eid in eids {
        ctx.set("emitter_enabled", eid, next);
    }
    ctx.set("light_enabled", lid, next);
}
