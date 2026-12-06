/*---
id: sanctuary:script_sebile_mind
display_name: Sebile Sanctuary Mind
attaches_to: [Actor]
events: [on_tick, on_dialogue]
reads: [in_dialogue, nearby_grooving, player_posture, player_distance_m, player_held_item, actor_temp_k, player_message]
writes: [procedure, slm_directive, slm_allowed_actions, curious, special]
params:
  - key: card_id
    type: string
    doc: Character card identifier for SLM
    default: "sebile"
  - key: decision_interval_s
    type: number
    doc: Autonomous SLM decision cadence (s)
    default: 25.0
  - key: chill_temp_k
    type: number
    doc: Temperature threshold below which Sebile warms at a brazier (K)
    default: 306.8
  - key: join_dance_radius_m
    type: number
    doc: Radius to join nearby dancing actors (m)
    default: 5.0
  - key: sit_near_radius_m
    type: number
    doc: Radius to sit near a seated visitor (m)
    default: 6.5
  - key: roam_radius_m
    type: number
    doc: Sandbox roam radius (m)
    default: 6.0
  - key: dwell_s
    type: number
    doc: Dwell duration per sandbox point (s)
    default: 16.0
  - key: preferred_refs
    type: array
    doc: Preferred Sanctuary refs to visit
    default: ["floor_01", "lounge_north"]
  - key: goal_directive
    type: string
    doc: Autonomous SLM goal directive
    default: "Sebile enjoys joining others in a dance when someone nearby is dancing. Otherwise prefer peaceful Sanctuary activities: sitting, warming, wading, or pulsing your wings. Speak only occasionally if Visitor is nearby."
  - key: dialogue_directive
    type: string
    doc: Dialogue SLM goal directive
    default: "Sebile enjoys joining Visitor in a dance when invited or when Visitor is dancing. Respond warmly in character and respect direct requests."
---*/

fn on_tick(ctx) {
    if ctx.get("in_dialogue") == true {
        ctx.set("procedure", #{ type: "dialogue_converse" });
        ctx.set("slm_directive", ctx.param("dialogue_directive"));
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
            radius_m: ctx.param("join_dance_radius_m"),
        });
        ctx.set("curious", true);
        ctx.set("special", true);
        return;
    }

    let posture = ctx.get("player_posture");
    let dist = ctx.get("player_distance_m");
    let sit_r = ctx.param("sit_near_radius_m");
    if posture != () && posture.starts_with("sitting") && dist <= sit_r {
        ctx.set("procedure", #{
            type: "companion_sit_near_player",
            max_dist_m: sit_r,
        });
        ctx.set("slm_directive", "Visitor just sat down nearby. Sit beside them on an open cushion or ledge and share a brief, warm Sanctuary remark.");
        ctx.set("slm_allowed_actions", ["core:act_sit_near", "core:act_stay", "sanctuary:act_pulse_wings"]);
        return;
    }

    if ctx.get("actor_temp_k") < ctx.param("chill_temp_k") {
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
        radius_m: ctx.param("roam_radius_m"),
        dwell_s: ctx.param("dwell_s"),
        preferred_refs: ctx.param("preferred_refs"),
        interact_radius_m: 6.5,
    });
    ctx.set("slm_directive", ctx.param("goal_directive"));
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

    let directive = ctx.param("dialogue_directive");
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
