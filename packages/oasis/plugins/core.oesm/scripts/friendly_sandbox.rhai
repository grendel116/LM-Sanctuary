// Friendly Sandbox Mind
fn on_tick(ctx) {
    if ctx.get("in_dialogue") == true {
        ctx.set("procedure", #{ type: "dialogue_converse" });
        return;
    }
    let radius = ctx.param("roam_radius_m", 6.5);
    ctx.set("procedure", #{
        type: "sandbox",
        radius_m: radius,
        dwell_s: ctx.param("dwell_s", 16.0),
        preferred_refs: ctx.param("preferred_refs", ["floor_01", "lounge_north"]),
        interact_radius_m: radius,
    });
}
