// Friendly Sandbox Mind
fn on_tick(ctx) {
    if ctx.get("in_dialogue") == true {
        ctx.set("procedure", #{ type: "dialogue_converse" });
        return;
    }

    if ctx.get("nearby_grooving") == true {
        ctx.set("procedure", #{
            type: "join_dance",
            radius_m: ctx.param("join_dance_radius_m", 5.0),
        });
        ctx.set("curious", true);
        ctx.set("special", true);
        return;
    }

    if ctx.get("actor_temp_k") < ctx.param("chill_temp_k", 306.8) {
        ctx.set("procedure", #{
            type: "warm_at_brazier",
            max_dist_m: ctx.param("warm_radius_m", 8.0),
        });
        return;
    }

    let radius = ctx.param("roam_radius_m", 6.5);
    let prefs = ctx.param("preferred_refs", []);
    ctx.set("procedure", #{
        type: "sandbox",
        radius_m: radius,
        dwell_s: ctx.param("dwell_s", 16.0),
        preferred_refs: prefs,
        interact_radius_m: radius,
    });
}
