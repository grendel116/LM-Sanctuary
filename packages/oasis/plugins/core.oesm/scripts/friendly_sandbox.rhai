// Friendly Sandbox Mind Template
// Adaptable behavioral template with archetype tag, concentric awareness zones,
// movement configuration, optional overrides, explicit states, and staged dance contagion.
fn as_f(v) {
    if type_of(v) == "i64" { v.to_float() } else { v }
}

fn on_tick(ctx) {
    let archetype = ctx.param("archetype", "friendly");
    let outer_r = as_f(ctx.param("outer_awareness_m", 8.5));
    let inner_r = as_f(ctx.param("inner_awareness_m", 3.8));
    let move_speed = ctx.param("move_speed", "walk");
    let use_run = move_speed == "run";
    let roam_r = as_f(ctx.param("roam_radius_m", 6.5));
    let dwell_s = as_f(ctx.param("dwell_s", 16.0));
    let flock_r = as_f(ctx.param("flock_radius_m", 4.5));
    let social_dist = as_f(ctx.param("social_distance_m", 1.8));
    let alert_dur_s = as_f(ctx.param("alert_duration_s", 1.8));
    let join_dance_r = as_f(ctx.param("join_dance_radius_m", outer_r));
    let sit_near_r = as_f(ctx.param("sit_near_radius_m", 6.5));
    let chill_k = as_f(ctx.param("chill_temp_k", 306.8));
    let warm_r = as_f(ctx.param("warm_radius_m", 10.0));
    let follow_player = ctx.param("follow_player", false);
    let prefs = ctx.param("preferred_refs", []);
    let override_state = ctx.param("override_state", "");
    let override_proc = ctx.param("override_procedure", ());

    let dist = as_f(ctx.get("player_distance_m"));
    let zone = if dist <= inner_r {
        "inner"
    } else if dist <= outer_r {
        "outer"
    } else {
        "none"
    };
    ctx.set("archetype", archetype);
    ctx.set("detection_zone", zone);

    // 0. Active dialogue -> socialize (always takes immediate priority)
    if ctx.get("in_dialogue") == true {
        ctx.set("state", "socialize");
        ctx.set("procedure", #{ type: "dialogue_converse" });
        return;
    }

    // 1. Optional static or LLM reactive override
    if override_proc != () {
        let st = override_state;
        if st == "" { st = "react"; }
        ctx.set("state", st);
        ctx.set("procedure", override_proc);
        ctx.set("special", true);
        return;
    }
    let reactive_proc = ctx.get("reactive_procedure");
    if reactive_proc != () {
        let rst = ctx.get("reactive_state");
        if rst == () || rst == "" { rst = "react"; }
        ctx.set("state", rst);
        ctx.set("procedure", reactive_proc);
        ctx.set("special", true);
        return;
    }

    // 2. Enemy monster or armed threat -> combat posture
    let enemy_dist = as_f(ctx.get("nearby_enemy_dist_m"));
    let enemy_near = ctx.get("nearby_enemy") == true && enemy_dist <= outer_r;
    if enemy_near || (ctx.get("player_weapon_drawn") == true && zone == "inner") {
        ctx.set("state", "combat");
        ctx.set("procedure", #{ type: "pulse_field", intensity: 2.6 });
        ctx.set("curious", false);
        ctx.set("special", true);
        return;
    }

    // 3. Staged dance contagion inside awareness zone: alert (curious) -> react (dancing)
    let dancer_dist = as_f(ctx.get("nearby_grooving_dist_m"));
    if ctx.get("nearby_grooving") == true && dancer_dist <= join_dance_r {
        let alert_elapsed = as_f(ctx.get("alert_elapsed_s"));
        if alert_elapsed < alert_dur_s {
            ctx.set("state", "alert");
            ctx.set("procedure", #{ type: "observe_dancer", radius_m: join_dance_r });
            ctx.set("curious", true);
            ctx.set("special", false);
        } else {
            ctx.set("state", "react");
            ctx.set("procedure", #{ type: "join_dance", radius_m: join_dance_r });
            ctx.set("curious", false);
            ctx.set("special", true);
        }
        return;
    }

    // 3b. Graceful wind-down after nearby dancer stops: finish beat -> brief settle idle
    let winddown_s = as_f(ctx.get("dance_winddown_s"));
    if winddown_s > 0.8 {
        ctx.set("state", "react");
        ctx.set("procedure", #{ type: "dance", duration_s: 2.2 });
        ctx.set("curious", false);
        ctx.set("special", false);
        return;
    }
    if winddown_s > 0.0 {
        ctx.set("state", "idle");
        ctx.set("procedure", #{ type: "idle" });
        ctx.set("curious", false);
        ctx.set("special", false);
        return;
    }

    // 4. Thermal discomfort -> react by seeking warmth
    let temp_k = as_f(ctx.get("actor_temp_k"));
    if temp_k < chill_k {
        ctx.set("state", "react");
        ctx.set("procedure", #{ type: "warm_at_brazier", max_dist_m: warm_r });
        ctx.set("special", true);
        return;
    }

    // 5. Companion follow inside outer awareness
    if follow_player == true && zone == "outer" {
        ctx.set("state", "follow");
        ctx.set("procedure", #{ type: "approach_player", run: use_run });
        return;
    }

    // 6. Socialize when player sits nearby or another friendly actor enters inner zone
    let posture = ctx.get("player_posture");
    if posture != () && posture.starts_with("sitting") && dist <= sit_near_r {
        ctx.set("state", "socialize");
        ctx.set("procedure", #{ type: "companion_sit_near_player", max_dist_m: sit_near_r });
        return;
    }
    if archetype == "friendly" && zone == "inner" && ctx.get("nearby_actors_count") >= 1 {
        ctx.set("state", "socialize");
        ctx.set("procedure", #{
            type: "flock_socialize",
            radius_m: flock_r,
            social_distance_m: social_dist,
        });
        return;
    }

    // 7. Explicit idle override or fallback wander
    if override_state == "idle" || roam_r <= 0.05 {
        ctx.set("state", "idle");
        ctx.set("procedure", #{ type: "idle" });
        return;
    }

    ctx.set("state", "wander");
    ctx.set("procedure", #{
        type: "sandbox",
        radius_m: roam_r,
        dwell_s: dwell_s,
        preferred_refs: prefs,
        interact_radius_m: roam_r,
        run: use_run,
    });
}
