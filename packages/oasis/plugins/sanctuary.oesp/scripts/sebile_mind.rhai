// Sebile Sanctuary Mind
fn on_tick(ctx) {
    let dialogue_directive = ctx.param("dialogue_directive", "Sebile enjoys joining Visitor in a dance when invited or when Visitor is dancing. Respond warmly in character and respect direct requests.");
    if ctx.get("in_dialogue") == true {
        ctx.set("procedure", #{ type: "dialogue_converse" });
        ctx.set("slm_directive", dialogue_directive);
        ctx.set("slm_allowed_actions", [
            "core:act_stay", "core:act_sit_ledge", "core:act_sit_chair",
            "core:act_sit_near", "core:act_warm", "core:act_wade",
            "core:act_come", "core:act_dance", "sanctuary:act_pulse_wings"
        ]);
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

    let posture = ctx.get("player_posture");
    let dist = ctx.get("player_distance_m");
    let sit_r = ctx.param("sit_near_radius_m", 6.5);
    if posture != () && posture.starts_with("sitting") && dist <= sit_r {
        ctx.set("procedure", #{
            type: "companion_sit_near_player",
            max_dist_m: sit_r,
        });
        ctx.set("slm_directive", "Visitor just sat down nearby. Sit beside them on an open cushion or ledge and share a brief, warm Sanctuary remark.");
        ctx.set("slm_allowed_actions", ["core:act_sit_near", "core:act_stay", "sanctuary:act_pulse_wings"]);
        return;
    }

    if ctx.get("actor_temp_k") < ctx.param("chill_temp_k", 306.8) {
        ctx.set("procedure", #{
            type: "warm_at_brazier",
            max_dist_m: 8.0,
        });
        ctx.set("slm_directive", "You feel chilled from the cool air or water. Move near an ember brazier to warm up and mention it briefly if Visitor is close.");
        ctx.set("slm_allowed_actions", ["core:act_warm", "core:act_stay"]);
        return;
    }

    ctx.set("procedure", #{
        type: "sandbox",
        radius_m: ctx.param("roam_radius_m", 6.0),
        dwell_s: ctx.param("dwell_s", 16.0),
        preferred_refs: ctx.param("preferred_refs", ["floor_01", "lounge_north"]),
        interact_radius_m: 6.5,
    });
    ctx.set("slm_directive", ctx.param("goal_directive", "Sebile enjoys joining others in a dance when someone nearby is dancing. Otherwise prefer peaceful Sanctuary activities: sitting, warming, wading, or pulsing your wings. Speak only occasionally if Visitor is nearby."));
    ctx.set("slm_allowed_actions", [
        "core:act_stay", "core:act_sit_ledge", "core:act_sit_chair",
        "core:act_wade", "core:act_warm", "sanctuary:act_pulse_wings"
    ]);
}

fn on_dialogue(ctx) {
    let posture = ctx.get("player_posture");
    let held = ctx.get("player_held_item");
    let dist = ctx.get("player_distance_m");
    let msg = ctx.get("player_message");

    let directive = ctx.param("dialogue_directive", "Sebile enjoys joining Visitor in a dance when invited or when Visitor is dancing. Respond warmly in character and respect direct requests.");
    if posture != () && posture != "" {
        directive += " Visitor posture: " + posture + ".";
    }
    if held != () && held != "" {
        directive += " Visitor is holding: " + held + ".";
    }
    if dist != () && dist > 3.5 {
        directive += " Visitor is speaking from across the chamber (" + dist + "m away).";
    }
    if msg != () && msg != "" {
        let lower = msg.to_lower();
        if lower.contains("dance") || lower.contains("groove") {
            directive += " Visitor mentioned dancing — you are eager to join them!";
        } else if lower.contains("sit") || lower.contains("rest") || lower.contains("lounge") {
            directive += " Visitor invited you to sit or rest nearby.";
        } else if lower.contains("warm") || lower.contains("fire") || lower.contains("brazier") || lower.contains("cold") {
            directive += " Visitor mentioned warmth or the braziers.";
        } else if lower.contains("water") || lower.contains("pool") || lower.contains("wade") {
            directive += " Visitor mentioned the pool water.";
        }
    }

    ctx.set("slm_directive", directive);
    ctx.set("slm_allowed_actions", [
        "core:act_stay", "core:act_sit_ledge", "core:act_sit_chair",
        "core:act_sit_near", "core:act_warm", "core:act_wade",
        "core:act_come", "core:act_dance", "sanctuary:act_pulse_wings"
    ]);
}
