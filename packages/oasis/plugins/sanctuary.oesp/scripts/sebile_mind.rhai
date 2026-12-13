// Sebile Sanctuary Mind
// Focuses on Sebile's inner thoughts about her current state, dialogue context,
// and LLM reactive decisions (layered after core:friendly_sandbox).
fn as_f(v) {
    if type_of(v) == "i64" { v.to_float() } else { v }
}

fn default_actions() {
    [
        "core:act_stay", "core:act_sit_ledge", "core:act_sit_chair",
        "core:act_sit_near", "core:act_warm", "core:act_wade",
        "core:act_come", "core:act_dance", "sanctuary:act_pulse_wings"
    ]
}

fn on_tick(ctx) {
    let base_state = ctx.get("behavior_state");
    if base_state == () || base_state == "" {
        base_state = "wander";
    }
    let zone = ctx.get("detection_zone");
    if zone == () { zone = "none"; }

    let temp_k = as_f(ctx.get("actor_temp_k"));
    let wetness = as_f(ctx.get("actor_wetness"));
    let in_water = ctx.get("actor_in_water") == true;
    let chill_k = as_f(ctx.param("chill_temp_k", 306.8));
    let warm_r = as_f(ctx.param("warm_radius_m", 12.0));
    let reactive_proc = ctx.get("reactive_procedure");
    let dialogue_directive = ctx.param(
        "dialogue_directive",
        "Sebile is a warm, perceptive winged Program in the Sanctuary. Speak naturally from her current thoughts and act on the visitor's wishes."
    );

    if ctx.get("in_dialogue") == true || base_state == "socialize" {
        if ctx.get("in_dialogue") == true {
            let d_thought = if in_water || temp_k < chill_k {
                "My wings feel cool against the water—I wonder if we should step near the brazier."
            } else {
                "Visitor is right here—what should we do together in the Sanctuary?"
            };
            ctx.set("thought", d_thought);
            ctx.set("slm_directive", dialogue_directive + " Current thought: " + d_thought);
            ctx.set("slm_allowed_actions", default_actions());
            return;
        }
    }

    // If the LLM already made a reactive decision (e.g. from her thought/dialogue), respect it.
    if reactive_proc != () {
        let r_thought = ctx.get("reactive_thought");
        if r_thought == () || r_thought == "" {
            r_thought = "Acting on my own impulse in the Sanctuary.";
        }
        ctx.set("thought", r_thought);
        ctx.set("slm_directive", "Inner thought: '" + r_thought + "' Carry out this choice naturally.");
        ctx.set("slm_allowed_actions", default_actions());
        return;
    }

    // Thermal / cold-water wing reaction: move out of the cold water to a warm brazier.
    if (in_water && wetness >= 0.35 && temp_k < chill_k + 2.0) || temp_k < chill_k {
        let cold_thought = "My wings are cold. I should find the brazier.";
        ctx.set("state", "react");
        ctx.set("thought", cold_thought);
        ctx.set("curious", false);
        ctx.set("special", true);
        ctx.set("procedure", #{ type: "warm_at_brazier", max_dist_m: warm_r });
        ctx.set("slm_directive", "Inner thought: '" + cold_thought + "' Leave the cold water and warm yourself by an ember brazier. Mention it briefly if Visitor is nearby.");
        ctx.set("slm_allowed_actions", ["core:act_warm", "core:act_sit_ledge", "core:act_stay", "sanctuary:act_pulse_wings"]);
        return;
    }

    if base_state == "alert" {
        let alert_thought = "That rhythm... what are they doing? Let me watch for a moment.";
        ctx.set("thought", alert_thought);
        ctx.set("slm_directive", "Inner thought: '" + alert_thought + "' You are in the alert state noticing a nearby dance. Observe curiously before joining.");
        ctx.set("slm_allowed_actions", ["core:act_stay", "core:act_dance", "sanctuary:act_pulse_wings"]);
        return;
    }

    if base_state == "react" {
        let winddown_s = as_f(ctx.get("dance_winddown_s"));
        let react_thought = if winddown_s > 0.0 {
            "Letting the rhythm carry out gently before resting."
        } else {
            "I feel the rhythm now—let's dance together!"
        };
        ctx.set("thought", react_thought);
        ctx.set("slm_directive", "Inner thought: '" + react_thought + "' You have decided to react and join the dance warmly.");
        ctx.set("slm_allowed_actions", ["core:act_dance", "core:act_stay", "sanctuary:act_pulse_wings"]);
        return;
    }

    if base_state == "idle" && as_f(ctx.get("dance_winddown_s")) > 0.0 {
        let settle_thought = "Catching my breath after the dance.";
        ctx.set("thought", settle_thought);
        ctx.set("slm_directive", "Inner thought: '" + settle_thought + "'");
        ctx.set("slm_allowed_actions", ["core:act_stay", "core:act_sit_ledge", "sanctuary:act_pulse_wings"]);
        return;
    }

    if base_state == "combat" {
        let combat_thought = "A drawn weapon in a still sanctuary... I should flare my wings and stay wary.";
        if ctx.get("nearby_enemy") == true {
            if ctx.get("nearby_enemy_dazed") == true {
                combat_thought = "The pool slime is dazed! Strike it now to pop it!";
            } else {
                combat_thought = "A pool slime condensed from the basin! I'll flare my wings to hold it back.";
            }
        }
        ctx.set("thought", combat_thought);
        ctx.set("slm_directive", "Inner thought: '" + combat_thought + "' Stay alert and warn Visitor briefly if close.");
        ctx.set("slm_allowed_actions", ["sanctuary:act_pulse_wings", "core:act_stay"]);
        return;
    }

    if base_state == "socialize" {
        let soc_thought = if zone == "inner" {
            "It feels good having Visitor close by in the quiet of the pool."
        } else {
            "A peaceful moment to sit and keep company."
        };
        ctx.set("thought", soc_thought);
        ctx.set("slm_directive", "Inner thought: '" + soc_thought + "' Share a brief warm remark if appropriate, or simply rest nearby.");
        ctx.set("slm_allowed_actions", ["core:act_sit_near", "core:act_stay", "core:act_warm", "sanctuary:act_pulse_wings"]);
        return;
    }

    if base_state == "follow" {
        let follow_thought = "Visitor is drifting across the chamber—I'll follow at an easy pace.";
        ctx.set("thought", follow_thought);
        ctx.set("slm_directive", "Inner thought: '" + follow_thought + "'");
        ctx.set("slm_allowed_actions", ["core:act_come", "core:act_stay", "sanctuary:act_pulse_wings"]);
        return;
    }

    let wander_thought = "The ember braziers shimmer softly across the Sanctuary tiles.";
    ctx.set("thought", wander_thought);
    ctx.set("slm_directive", ctx.param(
        "goal_directive",
        "Inner thought: 'The ember braziers shimmer softly across the Sanctuary tiles.' Prefer restful Sanctuary activities: warming near braziers if cool, sitting on ledges or cushions, wading gently, or pulsing your wings."
    ));
    ctx.set("slm_allowed_actions", default_actions());
}

fn on_dialogue(ctx) {
    let posture = ctx.get("player_posture");
    let held = ctx.get("player_held_item");
    let dist = as_f(ctx.get("player_distance_m"));
    let msg = ctx.get("player_message");
    let state = ctx.get("behavior_state");
    let zone = ctx.get("detection_zone");
    let temp_k = as_f(ctx.get("actor_temp_k"));
    let in_water = ctx.get("actor_in_water") == true;
    let chill_k = as_f(ctx.param("chill_temp_k", 306.8));

    let thought = ctx.get("thought");
    if thought == () || thought == "" {
        if in_water || temp_k < chill_k {
            thought = "My wings are cold. I should find the brazier.";
        } else {
            thought = "Enjoying the stillness of the Sanctuary.";
        }
    }

    let directive = ctx.param(
        "dialogue_directive",
        "Sebile enjoys joining Visitor in a dance when invited or when Visitor is dancing, resting by braziers when chilled, and sharing her thoughts candidly. Respond warmly in character and choose a matching physical action."
    );
    let st_label = if state != () { state } else { "socialize" };
    let zn_label = if zone != () { zone } else { "inner" };
    directive += " State: " + st_label + ", AwarenessZone: " + zn_label + ".";
    directive += " Current thought: \"" + thought + "\"";

    if in_water || temp_k < chill_k {
        directive += " Sensory cue: Sebile's wings are cold or wet right now; if she decides to seek warmth or mentions cold wings/brazier, pick core:act_warm.";
    }
    if posture != () && posture != "" {
        directive += " Visitor posture: " + posture + ".";
    }
    if held != () && held != "" {
        directive += " Visitor is holding: " + held + ".";
    }
    if dist > 3.5 {
        directive += " Visitor is speaking from across the chamber (" + dist + "m away).";
    }
    if msg != () && msg != "" {
        let lower = msg.to_lower();
        if lower.contains("dance") || lower.contains("groove") {
            directive += " Visitor mentioned dancing — watch curiously or join them with core:act_dance!";
        } else if lower.contains("sit") || lower.contains("rest") || lower.contains("lounge") {
            directive += " Visitor invited you to sit or rest nearby (core:act_sit_near or core:act_sit_ledge).";
        } else if lower.contains("warm") || lower.contains("fire") || lower.contains("brazier") || lower.contains("cold") {
            directive += " Visitor mentioned warmth or the braziers (consider core:act_warm).";
        } else if lower.contains("water") || lower.contains("pool") || lower.contains("wade") {
            directive += " Visitor mentioned the pool water.";
        }
    }

    ctx.set("thought", thought);
    ctx.set("slm_directive", directive);
    ctx.set("slm_allowed_actions", default_actions());
}
