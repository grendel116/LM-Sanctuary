use oasis_core::records::{
    ActivatorKind, BehaviorStep, MindController, PackageCondition, PackageProcedure,
};
use oasis_core::skeleton::quat_rotate_vec3;
use oasis_sim::{pick_roam_point, ActorIntent, BehaviorPackageDef, SimEntity, SimLight, SimWorld};
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone)]
pub struct ActiveSpeechBubble {
    pub speaker_name: String,
    pub speech: String,
    pub accent_rgb: [f32; 3],
    pub ttl_s: f32,
}

#[derive(Debug, Clone, Copy)]
pub struct ActiveThoughtMarker {
    pub curious: bool,
    pub special: bool,
    pub ttl_s: f32,
}

#[derive(Debug, Clone, Copy)]
pub struct RectPx {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl RectPx {
    pub fn contains(self, p: [f32; 2]) -> bool {
        p[0] >= self.x && p[0] <= self.x + self.w && p[1] >= self.y && p[1] <= self.y + self.h
    }
}

#[derive(Debug, Clone)]
pub struct DialogueMenuLayout {
    pub composer: RectPx,
    pub send_btn: RectPx,
}

pub fn compute_dialogue_menu_layout(width: u32, height: u32) -> DialogueMenuLayout {
    let sw = width.max(640) as f32;
    let sh = height.max(480) as f32;
    let cw = 640.0f32.min(sw - 48.0);
    let ch = 44.0f32;
    let cx = (sw - cw) * 0.5;
    let cy = sh - 66.0;
    let send_w = 88.0f32;
    let send_h = 28.0f32;
    DialogueMenuLayout {
        composer: RectPx {
            x: cx,
            y: cy,
            w: cw,
            h: ch,
        },
        send_btn: RectPx {
            x: cx + cw - send_w - 10.0,
            y: cy + 8.0,
            w: send_w,
            h: send_h,
        },
    }
}

#[derive(Debug, Clone, Default)]
pub struct DialogueUiState {
    pub partner_ref_id: Option<String>,
    pub partner_display_name: String,
    pub partner_accent_rgb: [f32; 3],
    pub input_buf: String,
    pub awaiting_slm: bool,
    pub pending_req_seq: u64,
    pub active_speech: String,
    pub speaking_elapsed_s: f32,
    pub speaking_duration_s: f32,
    pub composer_focused: bool,
    pub offline_notice: Option<String>,
    pub user_last_bubble: Option<(String, f32)>,
    pub active_topic_id: Option<String>,
}

impl DialogueUiState {
    pub fn is_npc_speaking(&self, hide_while_speaking: bool) -> bool {
        hide_while_speaking
            && (self.awaiting_slm || self.speaking_elapsed_s < self.speaking_duration_s)
    }

    pub fn try_skip_speaking(&mut self) -> bool {
        if self.awaiting_slm || self.speaking_elapsed_s >= self.speaking_duration_s {
            return false;
        }
        if self.speaking_elapsed_s < 0.25 {
            return false;
        }
        self.speaking_elapsed_s = self.speaking_duration_s;
        true
    }

    pub fn revealed_speech(&self) -> &str {
        if self.active_speech.is_empty() || self.speaking_duration_s <= 0.01 {
            return &self.active_speech;
        }
        let frac = (self.speaking_elapsed_s / (self.speaking_duration_s * 0.72)).clamp(0.0, 1.0);
        if frac >= 0.999 {
            return &self.active_speech;
        }
        let target_chars = ((self.active_speech.chars().count() as f32) * frac).ceil() as usize;
        let byte_idx = self
            .active_speech
            .char_indices()
            .nth(target_chars)
            .map(|(i, _)| i)
            .unwrap_or(self.active_speech.len());
        &self.active_speech[..byte_idx]
    }
}

#[derive(Debug, Clone, Default)]
pub struct ActorPackageRuntime {
    pub active_package_id: Option<String>,
    pub active_step_idx: usize,
    pub package_elapsed_s: f32,
    pub slm_timer_s: f32,
    pub sandbox_timer_s: f32,
    pub sandbox_cursor: usize,
    pub dance_remaining_s: f32,
    pub in_flight: bool,
    pub beckon_remaining_s: f32,
    pub beckon_retarget_s: f32,
    pub alert_elapsed_s: f32,
    pub dance_winddown_s: f32,
    pub bt_eval_cooldown_s: f32,
    pub last_eval_in_dialogue: bool,
    pub last_eval_nearby_grooving: bool,
    pub last_eval_alert_ready: bool,
    pub last_eval_winddown_phase: u8,
    pub last_eval_nearby_enemy: bool,
    pub last_procedure: Option<PackageProcedure>,
    pub reactive_override_proc: Option<PackageProcedure>,
    pub reactive_override_state: Option<String>,
    pub reactive_override_remaining_s: f32,
    pub last_thought: Option<String>,
    pub behavior_state: Option<String>,
    pub detection_zone: Option<String>,
    pub(crate) cached_step: Option<ActiveStepOwned>,
}

#[derive(Debug, Clone)]
pub struct SlmDecisionResult {
    pub req_seq: u64,
    pub is_dialogue_turn: bool,
    pub actor_ref_id: String,
    pub speaker: String,
    pub accent_rgb: [f32; 3],
    pub action: String,
    pub speech: String,
    pub offline_notice: Option<String>,
}

pub struct BehaviorSystem {
    pub actors: BTreeMap<String, ActorPackageRuntime>,
    pub bubbles: BTreeMap<String, ActiveSpeechBubble>,
    pub thought_markers: BTreeMap<String, ActiveThoughtMarker>,
    pub dialogue: DialogueUiState,
    pub next_req_seq: u64,
    pub pending_results: Arc<Mutex<Vec<SlmDecisionResult>>>,
}

impl Default for BehaviorSystem {
    fn default() -> Self {
        Self {
            actors: BTreeMap::new(),
            bubbles: BTreeMap::new(),
            thought_markers: BTreeMap::new(),
            dialogue: DialogueUiState::default(),
            next_req_seq: 0,
            pending_results: Arc::new(Mutex::new(Vec::new())),
        }
    }
}

fn parse_hex_rgb(raw: Option<&str>, fallback: [f32; 3]) -> [f32; 3] {
    let Some(s) = raw.map(str::trim).filter(|s| s.starts_with('#') && s.len() == 7) else {
        return fallback;
    };
    let r = u8::from_str_radix(&s[1..3], 16).ok();
    let g = u8::from_str_radix(&s[3..5], 16).ok();
    let b = u8::from_str_radix(&s[5..7], 16).ok();
    match (r, g, b) {
        (Some(r), Some(g), Some(b)) => [r as f32 / 255.0, g as f32 / 255.0, b as f32 / 255.0],
        _ => fallback,
    }
}

#[inline]
fn dist_xz(a: [f32; 3], b: [f32; 3]) -> f32 {
    ((a[0] - b[0]).powi(2) + (a[2] - b[2]).powi(2)).sqrt()
}

pub fn eval_condition(
    cond: &PackageCondition,
    actor: &SimEntity,
    player: &SimEntity,
    entities: &[SimEntity],
    in_dialogue: bool,
    player_weapon_drawn: bool,
) -> bool {
    let dist = dist_xz(actor.position, player.position);
    match cond {
        PackageCondition::InDialogue { value } => in_dialogue == *value,
        PackageCondition::PlayerDistanceMaxM { meters } => dist <= *meters,
        PackageCondition::PlayerDistanceMinM { meters } => dist >= *meters,
        PackageCondition::PlayerPosturePrefix { prefix } => player.posture.starts_with(prefix),
        // Dance contagion: any nearby entity (player included) holds the posture.
        PackageCondition::NearbyActorPosturePrefix { prefix, meters, value } => {
            let nearby = entities.iter().any(|e| {
                e.ref_id != actor.ref_id
                    && dist_xz(e.position, actor.position) <= *meters
                    && e.posture.starts_with(prefix)
            });
            nearby == *value
        }
        PackageCondition::ActorTempBelowK { temp_k } => actor.material.temperature_k < *temp_k,
        PackageCondition::ActorTempAboveK { temp_k } => actor.material.temperature_k > *temp_k,
        PackageCondition::ActorWetnessAbove { ratio } => actor.material.wetness_ratio > *ratio,
        PackageCondition::PlayerWeaponDrawn { value } => player_weapon_drawn == *value,
        PackageCondition::InCombat { value } => oasis_sim::is_entity_in_combat(actor) == *value,
        PackageCondition::NearbyCombatWithinM { meters, value } => {
            let nearby = entities.iter().any(|e| {
                e.ref_id != actor.ref_id
                    && oasis_sim::is_entity_in_combat(e)
                    && dist_xz(e.position, actor.position) <= *meters
            });
            nearby == *value
        }
    }
}

fn compute_clear_battlefield_target(
    actor_pos: [f32; 3],
    entities: &[SimEntity],
    safe_radius_m: f32,
) -> Option<[f32; 3]> {
    let threat = entities
        .iter()
        .filter(|e| oasis_sim::is_entity_in_combat(e))
        .map(|e| (dist_xz(actor_pos, e.position), e.position))
        .filter(|(d, _)| *d <= safe_radius_m)
        .min_by(|a, b| a.0.total_cmp(&b.0))?;
    let dx = actor_pos[0] - threat.1[0];
    let dz = actor_pos[2] - threat.1[2];
    let len = dx.hypot(dz);
    let (nx, nz) = if len > 0.05 {
        (dx / len, dz / len)
    } else {
        (0.0, 1.0)
    };
    let goal_r = safe_radius_m + 1.5;
    Some([
        threat.1[0] + nx * goal_r,
        actor_pos[1],
        threat.1[2] + nz * goal_r,
    ])
}

pub fn match_dialogue_keyword_topic<'a>(
    input: &str,
    topics: &'a [oasis_core::records::DialogueTopicRule],
    active_topic: Option<&str>,
    world_flags: &std::collections::BTreeSet<String>,
) -> Option<&'a oasis_core::records::DialogueTopicRule> {
    let lower = input.to_ascii_lowercase();
    let mut best: Option<(i32, &'a oasis_core::records::DialogueTopicRule)> = None;
    for topic in topics {
        if !topic.require_flags.iter().all(|f| world_flags.contains(f)) {
            continue;
        }
        if topic.exclude_flags.iter().any(|f| world_flags.contains(f)) {
            continue;
        }
        if let Some(parent) = topic.parent_topic.as_deref() {
            if active_topic != Some(parent) {
                continue;
            }
        }
        let matched_len = topic
            .keywords
            .iter()
            .filter_map(|kw| {
                let k = kw.trim().to_ascii_lowercase();
                if !k.is_empty() && lower.contains(&k) {
                    Some(k.len() as i32)
                } else {
                    None
                }
            })
            .max();
        let Some(kw_score) = matched_len else {
            continue;
        };
        let parent_bonus = if topic.parent_topic.is_some() { 1000 } else { 0 };
        let total = parent_bonus + kw_score;
        if best.is_none_or(|(s, _)| total > s) {
            best = Some((total, topic));
        }
    }
    best.map(|(_, t)| t)
}

/// A package plus the first step inside it whose conditions all hold.
#[derive(Debug, Clone)]
pub struct ActiveStep<'a> {
    pub pkg: &'a BehaviorPackageDef,
    pub step_idx: usize,
    pub step: &'a BehaviorStep,
}

/// Owned mirror of [`ActiveStep`] so the `world` borrow ends before the
/// loop mutates entities.
#[derive(Debug, Clone)]
pub(crate) struct ActiveStepOwned {
    pkg: BehaviorPackageDef,
    step_idx: usize,
    step: BehaviorStep,
    state: Option<String>,
    detection_zone: Option<String>,
    thought: Option<String>,
    speech: Option<String>,
}

/// Distance-based Behavior Tree evaluation interval:
/// close actors evaluate every tick; distant actors evaluate far less frequently.
pub fn behavior_eval_interval_s(
    dist_to_player_m: f32,
    inner_m: f32,
    outer_m: f32,
    in_dialogue: bool,
) -> f32 {
    if in_dialogue || dist_to_player_m <= inner_m {
        0.0
    } else if dist_to_player_m <= outer_m {
        0.20
    } else {
        0.85
    }
}

/// Reconcile a neutral `"stay"` SLM action with clear physical intent in the NPC's
/// spoken line or inner thought (e.g. `"My wings are cold. I should find the brazier."`).
pub fn infer_reactive_action_from_speech(
    speech: &str,
    thought: Option<&str>,
    raw_action: &str,
) -> String {
    let trimmed = raw_action.trim();
    if !trimmed.is_empty() && trimmed != "stay" && trimmed != "core:act_stay" {
        return trimmed.to_string();
    }
    let mut combined = speech.to_ascii_lowercase();
    if let Some(t) = thought {
        combined.push(' ');
        combined.push_str(&t.to_ascii_lowercase());
    }
    if combined.contains("cold")
        || combined.contains("brazier")
        || combined.contains("warm")
        || combined.contains("chill")
        || combined.contains("fire")
        || combined.contains("freezing")
    {
        return "core:act_warm".to_string();
    }
    if combined.contains("dance") || combined.contains("groove") || combined.contains("rhythm") {
        return "core:act_dance".to_string();
    }
    if combined.contains("sit down")
        || combined.contains("find a seat")
        || combined.contains("cushion")
        || combined.contains("ledge")
    {
        return "core:act_sit_near".to_string();
    }
    if combined.contains("wade") {
        return "core:act_wade".to_string();
    }
    if combined.contains("come closer") || combined.contains("follow you") {
        return "core:act_come".to_string();
    }
    if trimmed.is_empty() {
        "stay".to_string()
    } else {
        trimmed.to_string()
    }
}

fn procedure_for_slm_action(action: &str) -> Option<PackageProcedure> {
    match action.trim() {
        "core:act_warm" | "warm_at_brazier" => {
            Some(PackageProcedure::WarmAtBrazier { max_dist_m: 14.0 })
        }
        "core:act_dance" | "dance" => Some(PackageProcedure::Dance { duration_s: 12.0 }),
        "join_dance" => Some(PackageProcedure::JoinDance { radius_m: 8.5 }),
        "core:act_sit_ledge" | "sit_poolside" => Some(PackageProcedure::SitNearest {
            max_dist_m: 14.0,
            posture: "sitting_poolside".to_string(),
        }),
        "core:act_sit_chair"
        | "sit_lounge"
        | "core:act_sit_near"
        | "core:act_sit"
        | "sit_near_player" => Some(PackageProcedure::SitNearest {
            max_dist_m: 14.0,
            posture: String::new(),
        }),
        "core:act_wade" | "wade_in_pool" => Some(PackageProcedure::WadeInPool),
        "core:act_come" | "core:act_approach" | "come_to_player" => {
            Some(PackageProcedure::ApproachPlayer { run: false })
        }
        "sanctuary:act_pulse_wings" | "core:act_pulse" | "pulse_wings" => {
            Some(PackageProcedure::PulseField { intensity: 2.6 })
        }
        _ => None,
    }
}

fn is_entity_in_water(world: &SimWorld, entity: &SimEntity) -> bool {
    if entity.posture.starts_with("wading") {
        return true;
    }
    if let Some(wp) = &world.cell.water_pool {
        let hx = wp.size[0] * 0.5;
        let hz = wp.size[2] * 0.5;
        return (entity.position[0] - wp.center[0]).abs() <= hx
            && (entity.position[2] - wp.center[2]).abs() <= hz;
    }
    false
}

fn actor_awareness_bounds(actor: &SimEntity) -> (f32, f32, f32) {
    let mut inner_m = 3.8f32;
    let mut outer_m = 8.5f32;
    let mut alert_s = 1.8f32;
    for s in &actor.scripts {
        if let Some(v) = s.params.get("inner_awareness_m").and_then(|v| v.as_f64()) {
            inner_m = (v as f32).max(0.5);
        }
        if let Some(v) = s.params.get("outer_awareness_m").and_then(|v| v.as_f64()) {
            outer_m = (v as f32).max(inner_m);
        }
        if let Some(v) = s.params.get("alert_duration_s").and_then(|v| v.as_f64()) {
            alert_s = (v as f32).max(0.1);
        }
    }
    (inner_m, outer_m, alert_s)
}

pub(crate) fn find_nearest_enemy(
    world: &SimWorld,
    from_pos: [f32; 3],
    max_dist: f32,
) -> Option<(String, [f32; 3], f32, bool)> {
    world
        .entities
        .iter()
        .filter(|e| e.kind == "Monster")
        .filter_map(|e| {
            let mr = world.monsters.get(&e.ref_id)?;
            if mr.is_companion {
                return None;
            }
            let d = dist_xz(from_pos, e.position);
            (d <= max_dist).then(|| {
                (
                    e.ref_id.clone(),
                    e.position,
                    d,
                    mr.dazed_remaining_s > 0.0,
                )
            })
        })
        .min_by(|a, b| a.2.total_cmp(&b.2))
}

fn eval_actor_mind_script(
    world: &SimWorld,
    actor: &SimEntity,
    player: &SimEntity,
    rt: Option<&ActorPackageRuntime>,
    in_dialogue: bool,
    player_weapon_drawn: bool,
    player_message: Option<&str>,
    event_fn: &str,
) -> Option<ActiveStepOwned> {
    use oasis_core::records::SlmBrainConfig;
    let attached: Vec<_> = actor
        .scripts
        .iter()
        .filter(|s| world.script_runtime.has_fn(&s.id, event_fn))
        .collect();
    if attached.is_empty() {
        return None;
    }

    let (_, outer_m, _) = actor_awareness_bounds(actor);
    let dancer = find_nearest_dancer(
        &world.entities,
        &actor.ref_id,
        actor.position,
        outer_m.max(5.0),
    );
    let nearby_grooving = dancer.is_some();
    let nearby_grooving_dist_m = dancer.map(|(_, d)| d).unwrap_or(999.0);
    let dist_m = dist_xz(actor.position, player.position);
    let nearby_actors_count = world
        .entities
        .iter()
        .filter(|e| {
            e.kind == "Actor"
                && e.ref_id != actor.ref_id
                && dist_xz(actor.position, e.position) <= outer_m
        })
        .count() as i64;
    let in_water = is_entity_in_water(world, actor);
    let alert_elapsed_s = rt.map(|r| r.alert_elapsed_s).unwrap_or(0.0);
    let dance_winddown_s = rt.map(|r| r.dance_winddown_s).unwrap_or(0.0);
    let enemy = find_nearest_enemy(world, actor.position, outer_m.max(10.0));
    let nearby_enemy = enemy.is_some();
    let nearby_enemy_id = enemy.as_ref().map(|e| e.0.as_str()).unwrap_or("");
    let nearby_enemy_dist_m = enemy.as_ref().map(|e| e.2).unwrap_or(999.0);
    let nearby_enemy_dazed = enemy.as_ref().is_some_and(|e| e.3);

    let mut snap = BTreeMap::new();
    snap.insert(("in_dialogue".to_string(), None), serde_json::json!(in_dialogue));
    snap.insert(
        ("nearby_enemy".to_string(), None),
        serde_json::json!(nearby_enemy),
    );
    snap.insert(
        ("nearby_enemy_id".to_string(), None),
        serde_json::json!(nearby_enemy_id),
    );
    snap.insert(
        ("nearby_enemy_dist_m".to_string(), None),
        serde_json::json!(nearby_enemy_dist_m as f64),
    );
    snap.insert(
        ("nearby_enemy_dazed".to_string(), None),
        serde_json::json!(nearby_enemy_dazed),
    );
    snap.insert(
        ("nearby_grooving".to_string(), None),
        serde_json::json!(nearby_grooving),
    );
    snap.insert(
        ("nearby_grooving_dist_m".to_string(), None),
        serde_json::json!(nearby_grooving_dist_m as f64),
    );
    snap.insert(
        ("alert_elapsed_s".to_string(), None),
        serde_json::json!(alert_elapsed_s as f64),
    );
    snap.insert(
        ("dance_winddown_s".to_string(), None),
        serde_json::json!(dance_winddown_s as f64),
    );
    snap.insert(
        ("player_posture".to_string(), None),
        serde_json::json!(player.posture),
    );
    snap.insert(
        ("player_distance_m".to_string(), None),
        serde_json::json!(dist_m as f64),
    );
    snap.insert(("player_held_item".to_string(), None), serde_json::json!(""));
    snap.insert(
        ("player_weapon_drawn".to_string(), None),
        serde_json::json!(player_weapon_drawn),
    );
    snap.insert(
        ("actor_temp_k".to_string(), None),
        serde_json::json!(actor.material.temperature_k as f64),
    );
    snap.insert(
        ("actor_wetness".to_string(), None),
        serde_json::json!(actor.material.wetness_ratio as f64),
    );
    snap.insert(("actor_in_water".to_string(), None), serde_json::json!(in_water));
    snap.insert(
        ("nearby_actors_count".to_string(), None),
        serde_json::json!(nearby_actors_count),
    );
    snap.insert(
        ("player_message".to_string(), None),
        serde_json::json!(player_message.unwrap_or("")),
    );
    if let Some(runtime) = rt {
        if runtime.reactive_override_remaining_s > 0.0 {
            if let Some(ref r_proc) = runtime.reactive_override_proc {
                if let Ok(proc_json) = serde_json::to_value(r_proc) {
                    snap.insert(("reactive_procedure".to_string(), None), proc_json);
                }
            }
            if let Some(ref r_state) = runtime.reactive_override_state {
                snap.insert(
                    ("reactive_state".to_string(), None),
                    serde_json::json!(r_state),
                );
            }
            if let Some(ref r_thought) = runtime.last_thought {
                snap.insert(
                    ("reactive_thought".to_string(), None),
                    serde_json::json!(r_thought),
                );
            }
        }
    }

    let mut proc_val: Option<PackageProcedure> = None;
    let mut slm_directive: Option<String> = None;
    let mut slm_allowed: Option<Vec<String>> = None;
    let mut state_val: Option<String> = None;
    let mut zone_val: Option<String> = None;
    let mut thought_val: Option<String> = None;
    let mut speech_val: Option<String> = None;
    let mut curious = false;
    let mut special = false;
    let mut card_id: Option<String> = None;
    let mut decision_interval_s = 25.0f32;
    let mut primary_script_id = attached[0].id.clone();

    for att in attached {
        let Ok(writes) =
            world
                .script_runtime
                .call_event(&att.id, event_fn, att.params.clone(), snap.clone())
        else {
            continue;
        };
        if let Some(cid) = att.params.get("card_id").and_then(|v| v.as_str()) {
            card_id = Some(cid.to_string());
        }
        if let Some(iv) = att.params.get("decision_interval_s").and_then(|v| v.as_f64()) {
            decision_interval_s = iv as f32;
        }
        primary_script_id = att.id.clone();

        for w in writes {
            match w.field.as_str() {
                "procedure" => {
                    snap.insert(("procedure".to_string(), None), w.value.clone());
                    if let Ok(p) = serde_json::from_value::<PackageProcedure>(w.value) {
                        proc_val = Some(p);
                    }
                }
                "state" => {
                    if let Some(s) = w.value.as_str() {
                        state_val = Some(s.to_string());
                        snap.insert(
                            ("behavior_state".to_string(), None),
                            serde_json::json!(s),
                        );
                    }
                }
                "detection_zone" => {
                    if let Some(s) = w.value.as_str() {
                        zone_val = Some(s.to_string());
                        snap.insert(
                            ("detection_zone".to_string(), None),
                            serde_json::json!(s),
                        );
                    }
                }
                "thought" => {
                    if let Some(s) = w.value.as_str() {
                        thought_val = Some(s.to_string());
                        snap.insert(("thought".to_string(), None), serde_json::json!(s));
                    }
                }
                "speech" => {
                    if let Some(s) = w.value.as_str() {
                        if !s.trim().is_empty() {
                            speech_val = Some(s.to_string());
                            snap.insert(("speech".to_string(), None), serde_json::json!(s));
                        }
                    }
                }
                "slm_directive" => {
                    if let Some(s) = w.value.as_str() {
                        slm_directive = Some(s.to_string());
                    }
                }
                "slm_allowed_actions" => {
                    if let Ok(v) = serde_json::from_value::<Vec<String>>(w.value) {
                        slm_allowed = Some(v);
                    }
                }
                "curious" => curious = w.value.as_bool().unwrap_or(false),
                "special" => special = w.value.as_bool().unwrap_or(false),
                _ => {}
            }
        }
    }

    let procedure = proc_val.unwrap_or(PackageProcedure::DialogueConverse);
    let card_id = card_id.or_else(|| actor.program_id.clone());
    let brain = slm_directive.map(|goal_directive| SlmBrainConfig {
        enabled: true,
        card_id,
        inline_persona: None,
        goal_directive,
        allowed_actions: slm_allowed.unwrap_or_else(|| vec!["core:act_stay".to_string()]),
        action_priorities: BTreeMap::new(),
        decision_interval_s: if in_dialogue { 0.0 } else { decision_interval_s },
        speak_on_enter: false,
    });
    let step = BehaviorStep {
        conditions: Vec::new(),
        procedure,
        slm_brain: brain.clone(),
        curious,
        special,
    };
    let pkg = BehaviorPackageDef {
        editor_id: primary_script_id.clone(),
        display_name: primary_script_id,
        slm_brain: brain,
        steps: vec![step.clone()],
    };
    Some(ActiveStepOwned {
        pkg,
        step_idx: 0,
        step,
        state: state_val,
        detection_zone: zone_val,
        thought: thought_val,
        speech: speech_val,
    })
}

pub fn select_active_step<'a>(
    actor: &SimEntity,
    player: &SimEntity,
    entities: &[SimEntity],
    packages_by_id: &'a BTreeMap<String, BehaviorPackageDef>,
    in_dialogue: bool,
    player_weapon_drawn: bool,
) -> Option<ActiveStep<'a>> {
    for pkg_id in &actor.packages {
        let Some(pkg) = packages_by_id.get(pkg_id) else {
            continue;
        };
        for (step_idx, step) in pkg.steps.iter().enumerate() {
            if step.conditions.iter().all(|c| {
                eval_condition(c, actor, player, entities, in_dialogue, player_weapon_drawn)
            }) {
                return Some(ActiveStep { pkg, step_idx, step });
            }
        }
    }
    None
}

fn find_unoccupied_seat(
    entities: &[SimEntity],
    actor_ref_id: &str,
    near_pos: [f32; 3],
    max_dist: f32,
    preferred_host_ref: Option<&str>,
    preferred_act_id: Option<&str>,
) -> Option<([f32; 3], f32, String)> {
    let mut best: Option<(f32, [f32; 3], f32, String)> = None;
    for ent in entities {
        if let Some(host) = preferred_host_ref {
            if ent.ref_id != host {
                continue;
            }
        }
        for act in &ent.activators {
            if act.kind != ActivatorKind::Sit {
                continue;
            }
            if let Some(aid) = preferred_act_id {
                if act.id != aid {
                    continue;
                }
            }
            let off = quat_rotate_vec3(ent.rotation_quat, act.offset);
            let wpos = [
                ent.position[0] + off[0] * ent.scale,
                ent.position[1] + off[1] * ent.scale,
                ent.position[2] + off[2] * ent.scale,
            ];
            let occupied_by_other = entities.iter().any(|e2| {
                e2.kind == "Actor"
                    && e2.ref_id != actor_ref_id
                    && dist_xz(e2.position, wpos) < 0.56
            });
            if occupied_by_other {
                continue;
            }
            let d = dist_xz(near_pos, wpos);
            if d <= max_dist && best.as_ref().is_none_or(|b| d < b.0) {
                best = Some((
                    d,
                    wpos,
                    ent.rotation_deg[1] + act.facing_yaw_deg,
                    act.posture
                        .clone()
                        .unwrap_or_else(|| "sitting_poolside".to_string()),
                ));
            }
        }
    }
    best.map(|(_, pos, yaw, posture)| (pos, yaw, posture))
}

fn find_nearest_interactable(
    entities: &[SimEntity],
    actor_ref_id: &str,
    from_pos: [f32; 3],
    max_dist: f32,
) -> Option<(String, [f32; 3])> {
    let mut best: Option<(f32, String, [f32; 3])> = None;
    for ent in entities {
        if ent.ref_id == actor_ref_id || ent.ref_id == "visitor_01" {
            continue;
        }
        for act in &ent.activators {
            if !matches!(act.kind, ActivatorKind::Interact | ActivatorKind::Sit | ActivatorKind::Pickup) {
                continue;
            }
            let off = quat_rotate_vec3(ent.rotation_quat, act.offset);
            let pos = [
                ent.position[0] + off[0] * ent.scale,
                ent.position[1] + off[1] * ent.scale,
                ent.position[2] + off[2] * ent.scale,
            ];
            let d = dist_xz(from_pos, pos);
            if d <= max_dist && best.as_ref().is_none_or(|b| d < b.0) {
                best = Some((d, ent.ref_id.clone(), pos));
            }
        }
    }
    best.map(|(_, host_ref, pos)| (host_ref, pos))
}

fn find_nearest_dancer(
    entities: &[SimEntity],
    actor_ref_id: &str,
    from_pos: [f32; 3],
    max_dist: f32,
) -> Option<(String, f32)> {
    entities
        .iter()
        .filter(|ent| ent.ref_id != actor_ref_id && ent.posture.starts_with("grooving"))
        .filter_map(|ent| {
            let distance = dist_xz(from_pos, ent.position);
            (distance <= max_dist).then(|| (ent.ref_id.clone(), distance))
        })
        .min_by(|a, b| a.1.total_cmp(&b.1))
}

/// Nearest actual heat source: an enabled light whose record carries `heat_temp_k`
/// above 420 K (ember brazier 950 K, wall sconce 680 K). Unlit braziers emit no
/// SimLight, disabled lights and glow-only lights carry no heat.
pub(crate) fn find_nearest_heat_light(lights: &[SimLight], from_pos: [f32; 3], max_dist: f32) -> Option<[f32; 3]> {
    lights
        .iter()
        .filter(|l| l.enabled && l.heat_temp_k.is_some_and(|t| t > 420.0))
        .filter_map(|l| {
            let d = dist_xz(from_pos, l.position);
            if d <= max_dist {
                Some((d, l.position))
            } else {
                None
            }
        })
        .min_by(|a, b| a.0.total_cmp(&b.0))
        .map(|(_, p)| p)
}

fn spawn_slm_decide_async(
    req_seq: u64,
    is_dialogue_turn: bool,
    sanctuary_url: String,
    payload_json: String,
    actor_ref_id: String,
    default_speaker: String,
    default_accent: [f32; 3],
    fallback_speech: Option<String>,
    sink: Arc<Mutex<Vec<SlmDecisionResult>>>,
) {
    thread::spawn(move || {
        let push_err = |msg: String| {
            if let Ok(mut guard) = sink.lock() {
                if let Some(ref fb) = fallback_speech {
                    guard.push(SlmDecisionResult {
                        req_seq,
                        is_dialogue_turn,
                        actor_ref_id: actor_ref_id.clone(),
                        speaker: default_speaker.clone(),
                        accent_rgb: default_accent,
                        action: "stay".to_string(),
                        speech: fb.clone(),
                        offline_notice: None,
                    });
                } else {
                    guard.push(SlmDecisionResult {
                        req_seq,
                        is_dialogue_turn,
                        actor_ref_id: actor_ref_id.clone(),
                        speaker: default_speaker.clone(),
                        accent_rgb: default_accent,
                        action: "stay".to_string(),
                        speech: String::new(),
                        offline_notice: Some(msg),
                    });
                }
            }
        };
        let trimmed = sanctuary_url
            .trim_start_matches("http://")
            .trim_start_matches("https://");
        let host_port = trimmed.split('/').next().unwrap_or("127.0.0.1:5000");
        let mut stream = match TcpStream::connect(host_port) {
            Ok(s) => s,
            Err(_) => {
                push_err(format!("Sanctuary bridge ({host_port}) unreachable."));
                return;
            }
        };
        let _ = stream.set_read_timeout(Some(Duration::from_secs(24)));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(4)));
        // Use HTTP/1.0 so Flask/Waitress never wraps JSON in Transfer-Encoding: chunked
        let req = format!(
            "POST /api/oasis/slm/decide HTTP/1.0\r\nHost: {host_port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            payload_json.len(),
            payload_json
        );
        if let Err(e) = stream.write_all(req.as_bytes()) {
            push_err(format!("Failed sending SLM request: {e}"));
            return;
        }
        let mut raw = String::new();
        if let Err(e) = stream.read_to_string(&mut raw) {
            push_err(format!("SLM response timed out: {e}"));
            return;
        }
        let body = raw
            .split_once("\r\n\r\n")
            .map(|(_, b)| b)
            .or_else(|| raw.split_once("\n\n").map(|(_, b)| b))
            .unwrap_or(&raw)
            .trim();
        let json_slice = match (body.find('{'), body.rfind('}')) {
            (Some(s), Some(e)) if e > s => &body[s..=e],
            _ => body,
        };
        match serde_json::from_str::<serde_json::Value>(json_slice) {
            Ok(v) => {
                if v.get("ok").and_then(|b| b.as_bool()) == Some(false) {
                    let err_msg = v
                        .get("error")
                        .and_then(|s| s.as_str())
                        .unwrap_or("SLM sidecar error");
                    push_err(format!("SLM error: {err_msg}"));
                    return;
                }
                let speaker = v
                    .get("speaker")
                    .and_then(|s| s.as_str())
                    .unwrap_or(&default_speaker)
                    .to_string();
                let accent = parse_hex_rgb(
                    v.get("theme")
                        .and_then(|t| t.get("primary_accent"))
                        .and_then(|s| s.as_str()),
                    default_accent,
                );
                let action = v
                    .get("action")
                    .and_then(|s| s.as_str())
                    .unwrap_or("stay")
                    .to_string();
                let speech = v
                    .get("speech")
                    .and_then(|s| s.as_str())
                    .unwrap_or("")
                    .to_string();
                let offline_notice = v
                    .get("offline_notice")
                    .and_then(|s| s.as_str())
                    .map(str::to_string);
                let final_speech = if speech.trim().is_empty() {
                    fallback_speech.clone().unwrap_or(speech)
                } else {
                    speech
                };
                let final_notice = if !final_speech.trim().is_empty() {
                    None
                } else {
                    offline_notice
                };
                if let Ok(mut guard) = sink.lock() {
                    guard.push(SlmDecisionResult {
                        req_seq,
                        is_dialogue_turn,
                        actor_ref_id,
                        speaker,
                        accent_rgb: accent,
                        action,
                        speech: final_speech,
                        offline_notice: final_notice,
                    });
                }
            }
            Err(e) => {
                push_err(format!("Invalid SLM JSON response: {e}"));
            }
        }
    });
}

impl BehaviorSystem {
    pub fn open_dialogue(&mut self, world: &SimWorld, actor_ref_id: &str, sanctuary_url: &str) {
        let actor = world.entities.iter().find(|e| e.ref_id == actor_ref_id);
        self.dialogue.partner_ref_id = Some(actor_ref_id.to_string());
        self.dialogue.partner_display_name = actor
            .map(|a| a.display_name.clone())
            .unwrap_or_else(|| actor_ref_id.to_string());
        self.dialogue.partner_accent_rgb = parse_hex_rgb(
            actor.and_then(|a| a.accent_hex.as_deref()),
            [0.659, 0.333, 0.969],
        );
        self.dialogue.input_buf.clear();
        self.dialogue.active_speech.clear();
        self.dialogue.speaking_elapsed_s = 0.0;
        self.dialogue.speaking_duration_s = 0.0;
        self.dialogue.offline_notice = None;
        self.dialogue.composer_focused = true;
        self.dialogue.active_topic_id = None;
        self.trigger_slm_for_actor(world, actor_ref_id, sanctuary_url, None, "talk_open");
    }

    pub fn close_dialogue(&mut self) {
        self.dialogue.partner_ref_id = None;
        self.dialogue.input_buf.clear();
        self.dialogue.awaiting_slm = false;
        self.dialogue.active_speech.clear();
        self.dialogue.speaking_elapsed_s = 0.0;
        self.dialogue.speaking_duration_s = 0.0;
        self.dialogue.offline_notice = None;
        self.dialogue.composer_focused = false;
        self.dialogue.active_topic_id = None;
    }

    pub fn submit_player_message(&mut self, world: &mut SimWorld, sanctuary_url: &str) {
        let Some(actor_ref_id) = self.dialogue.partner_ref_id.clone() else {
            return;
        };
        let msg = self.dialogue.input_buf.trim().to_string();
        self.dialogue.input_buf.clear();
        if msg.is_empty() {
            return;
        }
        self.dialogue.composer_focused = true;
        self.dialogue.offline_notice = None;
        self.dialogue.user_last_bubble = Some((msg.clone(), 5.5));
        if let Some(topic) = world.dialogue_topics.get(&actor_ref_id).and_then(|topics| {
            match_dialogue_keyword_topic(
                &msg,
                topics,
                self.dialogue.active_topic_id.as_deref(),
                &world.world_flags,
            )
            .cloned()
        }) {
            self.dialogue.active_topic_id = Some(topic.id.clone());
            world.visited_topics.insert((actor_ref_id.clone(), topic.id.clone()));
            for flag in &topic.set_flags {
                world.world_flags.insert(flag.clone());
            }
            if let Some(scene_id) = &topic.trigger_scene {
                world.trigger_scene(scene_id);
            }
            let dur = ((topic.response.chars().count() as f32) / 14.0).clamp(1.8, 7.0);
            self.dialogue.awaiting_slm = false;
            self.dialogue.active_speech = topic.response.clone();
            self.dialogue.speaking_elapsed_s = 0.0;
            self.dialogue.speaking_duration_s = dur;
            let speaker = self.dialogue.partner_display_name.clone();
            let accent = self.dialogue.partner_accent_rgb;
            self.bubbles.insert(
                actor_ref_id,
                ActiveSpeechBubble {
                    speaker_name: speaker,
                    speech: topic.response,
                    accent_rgb: accent,
                    ttl_s: dur + 1.5,
                },
            );
            return;
        }
        self.trigger_slm_for_actor(world, &actor_ref_id, sanctuary_url, Some(msg), "player_chat");
    }

    pub fn on_left_click(
        &mut self,
        world: &mut SimWorld,
        sanctuary_url: &str,
        cursor_pos: [f32; 2],
        width: u32,
        height: u32,
        hide_while_speaking: bool,
    ) -> bool {
        if self.dialogue.partner_ref_id.is_none() {
            return false;
        }
        if self.dialogue.is_npc_speaking(hide_while_speaking) {
            self.dialogue.try_skip_speaking();
            return false;
        }
        let layout = compute_dialogue_menu_layout(width, height);
        if layout.send_btn.contains(cursor_pos) {
            if !self.dialogue.input_buf.trim().is_empty() {
                self.submit_player_message(world, sanctuary_url);
            }
            return false;
        }
        if layout.composer.contains(cursor_pos) {
            self.dialogue.composer_focused = true;
        }
        false
    }

    fn trigger_slm_for_actor(
        &mut self,
        world: &SimWorld,
        actor_ref_id: &str,
        sanctuary_url: &str,
        player_message: Option<String>,
        trigger: &str,
    ) {
        let Some(actor) = world.entities.iter().find(|e| e.ref_id == actor_ref_id) else {
            return;
        };
        let is_dialogue_turn = self.dialogue.partner_ref_id.as_deref() == Some(actor_ref_id)
            && matches!(trigger, "talk_open" | "player_chat");
        let player = world.entities.iter().find(|e| e.ref_id == "visitor_01");
        // Winning package + step brain (step-level over package-level), kept
        // in sync with the runtime-tracked active step so SLM goals follow the
        // behavior that is actually executing.
        let rt_snapshot = self.actors.get(actor_ref_id).cloned();
        let active_owned = eval_actor_mind_script(
            world,
            actor,
            player.unwrap_or(actor),
            rt_snapshot.as_ref(),
            is_dialogue_turn,
            false,
            player_message.as_deref(),
            if is_dialogue_turn { "on_dialogue" } else { "on_tick" },
        )
        .or_else(|| {
            select_active_step(
                actor,
                player.unwrap_or(actor),
                &world.entities,
                &world.behavior_packages,
                is_dialogue_turn,
                false,
            )
            .map(|a| ActiveStepOwned {
                pkg: a.pkg.clone(),
                step_idx: a.step_idx,
                step: a.step.clone(),
                state: None,
                detection_zone: None,
                thought: None,
                speech: None,
            })
        });
        let fallback_pkg = || {
            actor
                .active_package_id
                .as_ref()
                .and_then(|id| world.behavior_packages.get(id))
                .or_else(|| {
                    actor
                        .packages
                        .first()
                        .and_then(|id| world.behavior_packages.get(id))
                })
        };
        let (active_state, active_zone, active_thought, scripted_speech, pkg, brain) = match active_owned {
            Some(a) => {
                let brain = a
                    .step
                    .slm_brain
                    .clone()
                    .filter(|b| b.enabled)
                    .or_else(|| a.pkg.slm_brain.clone().filter(|b| b.enabled));
                (a.state, a.detection_zone, a.thought, a.speech, Some(a.pkg), brain)
            }
            None => match fallback_pkg() {
                Some(p) => (
                    rt_snapshot.as_ref().and_then(|r| r.behavior_state.clone()),
                    rt_snapshot.as_ref().and_then(|r| r.detection_zone.clone()),
                    rt_snapshot.as_ref().and_then(|r| r.last_thought.clone()),
                    None,
                    Some(p.clone()),
                    p.slm_brain.clone().filter(|b| b.enabled),
                ),
                None => (None, None, None, None, None, None),
            },
        };
        let actor_accent = parse_hex_rgb(actor.accent_hex.as_deref(), [0.659, 0.333, 0.969]);
        if is_dialogue_turn {
            if let Some(ref sp) = scripted_speech {
                self.dialogue.active_speech = sp.clone();
                self.dialogue.offline_notice = None;
                self.dialogue.speaking_elapsed_s = 0.0;
                let char_count = sp.chars().count();
                self.dialogue.speaking_duration_s =
                    (char_count as f32 * 0.034).clamp(1.4, 4.8);
                let ttl = (5.0 + sp.len() as f32 * 0.055).clamp(6.0, 12.5);
                self.bubbles.insert(
                    actor_ref_id.to_string(),
                    ActiveSpeechBubble {
                        speaker_name: actor.display_name.clone(),
                        speech: sp.clone(),
                        accent_rgb: actor_accent,
                        ttl_s: ttl,
                    },
                );
            }
        }
        let (pkg_id, goal, allowed, action_priorities, card_id, inline_persona) = match (&pkg, &brain) {
            (Some(p), Some(b)) => (
                p.editor_id.clone(),
                b.goal_directive.clone(),
                if b.allowed_actions.is_empty() {
                    vec!["stay".to_string()]
                } else {
                    b.allowed_actions.clone()
                },
                b.action_priorities.clone(),
                b.card_id.clone().or_else(|| actor.program_id.clone()),
                b.inline_persona.clone(),
            ),
            (Some(_), None) => {
                if is_dialogue_turn {
                    self.dialogue.awaiting_slm = false;
                }
                return;
            }
            (None, _) => (
                "dialogue".to_string(),
                "Respond warmly and in character.".to_string(),
                vec!["stay".to_string(), "pulse_wings".to_string()],
                Default::default(),
                actor.program_id.clone(),
                None,
            ),
        };

        let player = world.entities.iter().find(|e| e.ref_id == "visitor_01");
        // Rich perception: nearby interactables (display names!) so the SLM can
        // name real objects ("the dark pool", "the ember brazier") and propose
        // concrete things to do instead of echoing the visitor's question back.
        let nearby: Vec<serde_json::Value> = world
            .entities
            .iter()
            .filter(|e| e.ref_id != actor_ref_id && e.ref_id != "visitor_01")
            .map(|e| (dist_xz(actor.position, e.position), e))
            .filter(|(d, _)| *d <= 12.0)
            .collect::<Vec<_>>()
            .into_iter()
            .take(8)
            .map(|(d, e)| {
                serde_json::json!({
                    "name": e.display_name,
                    "kind": e.kind,
                    "dist_m": (d * 10.0).round() / 10.0,
                })
            })
            .collect();
        let action_menu: Vec<serde_json::Value> = allowed
            .iter()
            .map(|a| {
                serde_json::json!({
                    "id": a,
                    "label": world
                        .behavior_actions
                        .get(a)
                        .map(|def| def.display_name.as_str())
                        .unwrap_or(a),
                })
            })
            .collect();
        let perception = serde_json::json!({
            "place": world.cell.display_name,
            "state": active_state.unwrap_or_else(|| "wander".to_string()),
            "awareness_zone": active_zone.unwrap_or_else(|| "none".to_string()),
            "thought": active_thought.unwrap_or_default(),
            "actor_posture": actor.posture,
            "actor_temp_k": (actor.material.temperature_k * 10.0).round() / 10.0,
            "actor_wetness": (actor.material.wetness_ratio * 100.0).round() / 100.0,
            "visitor_posture": player.map(|p| p.posture.as_str()).unwrap_or("standing"),
            "visitor_dist_m": player.map(|p| (dist_xz(actor.position, p.position) * 10.0).round() / 10.0).unwrap_or(0.0),
            "nearby": nearby,
            "actions": action_menu,
        });
        let payload = serde_json::json!({
            "actor_id": actor_ref_id,
            "actor_name": actor.display_name,
            "user_name": "Visitor",
            "card_id": card_id,
            "inline_persona": inline_persona,
            "package_id": pkg_id,
            "goal_directive": goal,
            "allowed_actions": allowed,
            "action_priorities": action_priorities,
            "perception": perception,
            "player_message": player_message,
            "trigger": trigger,
        })
        .to_string();

        self.next_req_seq = self.next_req_seq.wrapping_add(1);
        let req_seq = self.next_req_seq;
        let rt = self.actors.entry(actor_ref_id.to_string()).or_default();
        rt.in_flight = true;
        if is_dialogue_turn {
            self.dialogue.awaiting_slm = true;
            self.dialogue.pending_req_seq = req_seq;
        }
        spawn_slm_decide_async(
            req_seq,
            is_dialogue_turn,
            sanctuary_url.to_string(),
            payload,
            actor_ref_id.to_string(),
            actor.display_name.clone(),
            actor_accent,
            scripted_speech,
            Arc::clone(&self.pending_results),
        );
    }

    pub fn beckon_actor(&mut self, world: &mut SimWorld, actor_ref_id: &str, sanctuary_url: &str) {
        let in_flight = {
            let rt = self.actors.entry(actor_ref_id.to_string()).or_default();
            rt.beckon_remaining_s = 14.0;
            rt.beckon_retarget_s = 0.0;
            rt.in_flight
        };
        let _ = world.apply_intent(
            actor_ref_id,
            ActorIntent::ApproachActor {
                target_id: "visitor_01".to_string(),
                run: true,
            },
        );
        let _ = world.apply_intent(actor_ref_id, ActorIntent::PulseField { intensity: 2.2 });
        if !in_flight {
            self.trigger_slm_for_actor(
                world,
                actor_ref_id,
                sanctuary_url,
                Some("Come over here!".to_string()),
                "beckon",
            );
        }
    }

    pub fn step(
        &mut self,
        world: &mut SimWorld,
        sanctuary_url: &str,
        player_weapon_drawn: bool,
        dt: f32,
    ) {
        // 1. Decay active speech bubbles & user sent bubble
        self.bubbles.retain(|_, b| {
            b.ttl_s -= dt;
            b.ttl_s > 0.0
        });
        self.thought_markers.retain(|_, marker| {
            marker.ttl_s -= dt;
            marker.ttl_s > 0.0
        });
        if let Some((_, rem)) = &mut self.dialogue.user_last_bubble {
            *rem -= dt;
            if *rem <= 0.0 {
                self.dialogue.user_last_bubble = None;
            }
        }
        if self.dialogue.partner_ref_id.is_some()
            && !self.dialogue.awaiting_slm
            && self.dialogue.speaking_elapsed_s < self.dialogue.speaking_duration_s
        {
            self.dialogue.speaking_elapsed_s =
                (self.dialogue.speaking_elapsed_s + dt).min(self.dialogue.speaking_duration_s);
        }

        // 2. Drain completed SLM decisions from background HTTP worker
        let drained: Vec<SlmDecisionResult> = {
            if let Ok(mut guard) = self.pending_results.lock() {
                std::mem::take(&mut *guard)
            } else {
                Vec::new()
            }
        };
        for res in drained {
            if let Some(rt) = self.actors.get_mut(&res.actor_ref_id) {
                rt.in_flight = false;
            }
            if self.dialogue.partner_ref_id.as_deref() == Some(&res.actor_ref_id)
                && res.is_dialogue_turn
                && res.req_seq == self.dialogue.pending_req_seq
            {
                self.dialogue.awaiting_slm = false;
                if !res.speech.trim().is_empty() || self.dialogue.active_speech.trim().is_empty() {
                    self.dialogue.active_speech = res.speech.clone();
                    self.dialogue.offline_notice = res.offline_notice.clone();
                    self.dialogue.speaking_elapsed_s = 0.0;
                    let char_count = res.speech.chars().count();
                    self.dialogue.speaking_duration_s = if char_count == 0 {
                        0.0
                    } else {
                        (char_count as f32 * 0.034).clamp(1.4, 4.8)
                    };
                }
            }
            if !res.speech.is_empty() {
                let text_len = res.speech.len();
                let ttl = (5.0 + text_len as f32 * 0.055).clamp(6.0, 12.5);
                self.bubbles.insert(
                    res.actor_ref_id.clone(),
                    ActiveSpeechBubble {
                        speaker_name: res.speaker.clone(),
                        speech: res.speech.clone(),
                        accent_rgb: res.accent_rgb,
                        ttl_s: ttl,
                    },
                );
            }
            let current_thought = self
                .actors
                .get(&res.actor_ref_id)
                .and_then(|r| r.last_thought.as_deref())
                .map(|s| s.to_string());
            let resolved_action = infer_reactive_action_from_speech(
                &res.speech,
                current_thought.as_deref(),
                &res.action,
            );
            let (dance_duration_s, cues) =
                apply_slm_action(world, &res.actor_ref_id, &resolved_action);
            let override_proc = procedure_for_slm_action(&resolved_action);
            let rt_entry = self.actors.entry(res.actor_ref_id.clone()).or_default();
            rt_entry.dance_remaining_s = dance_duration_s.unwrap_or(0.0);
            if let Some(proc_override) = override_proc {
                rt_entry.reactive_override_proc = Some(proc_override);
                rt_entry.reactive_override_state = Some("react".to_string());
                rt_entry.reactive_override_remaining_s = 16.0;
                if !res.speech.is_empty() {
                    rt_entry.last_thought = Some(res.speech.clone());
                }
                rt_entry.bt_eval_cooldown_s = 0.0;
            } else if resolved_action == "stay" || resolved_action == "core:act_stay" {
                rt_entry.reactive_override_proc = None;
                rt_entry.reactive_override_state = None;
                rt_entry.reactive_override_remaining_s = 0.0;
            }
            if let Some(cues) = cues {
                self.thought_markers.insert(
                    res.actor_ref_id.clone(),
                    ActiveThoughtMarker {
                        curious: cues.curious,
                        special: cues.special,
                        ttl_s: 1.6,
                    },
                );
            }
        }

        // 3. Evaluate BehaviorPackage stacks for all NPCs with MindController::Program / LocalSlm
        let Some(player) = world.entities.iter().find(|e| e.ref_id == "visitor_01").cloned() else {
            return;
        };
        let npc_ids: Vec<String> = world
            .entities
            .iter()
            .filter(|e| {
                e.ref_id != "visitor_01"
                    && matches!(
                        e.controller,
                        Some(MindController::Program | MindController::LocalSlm)
                    )
                    && (!e.packages.is_empty() || !e.scripts.is_empty())
            })
            .map(|e| e.ref_id.clone())
            .collect();

        for actor_id in npc_ids {
            let Some(actor) = world.entities.iter().find(|e| e.ref_id == actor_id).cloned() else {
                continue;
            };
            let in_dialogue = self.dialogue.partner_ref_id.as_deref() == Some(actor_id.as_str());
            let beckon_step = {
                let rt = self.actors.entry(actor_id.clone()).or_default();
                if in_dialogue {
                    rt.beckon_remaining_s = 0.0;
                }
                if rt.beckon_remaining_s > 0.0 {
                    rt.beckon_remaining_s = (rt.beckon_remaining_s - dt).max(0.0);
                    rt.beckon_retarget_s -= dt;
                    let repath = rt.beckon_retarget_s <= 0.0;
                    if repath {
                        rt.beckon_retarget_s = 0.40;
                    }
                    Some(repath)
                } else {
                    None
                }
            };
            if let Some(repath) = beckon_step {
                let dist_to_player = dist_xz(actor.position, player.position);
                if dist_to_player > 1.95 {
                    if repath {
                        let _ = world.apply_intent(
                            &actor_id,
                            ActorIntent::ApproachActor {
                                target_id: "visitor_01".to_string(),
                                run: true,
                            },
                        );
                    }
                } else if actor.move_target.is_none() {
                    let _ = world.apply_intent(
                        &actor_id,
                        ActorIntent::LookAt {
                            target_id: "visitor_01".to_string(),
                        },
                    );
                }
                continue;
            }
            let (inner_m, outer_m, alert_duration_s) = actor_awareness_bounds(&actor);
            let dist_to_player = dist_xz(actor.position, player.position);
            let nearby_grooving =
                find_nearest_dancer(&world.entities, &actor.ref_id, actor.position, outer_m)
                    .is_some();
            let nearby_enemy = find_nearest_enemy(world, actor.position, outer_m).is_some();
            let in_water_now = is_entity_in_water(world, &actor);

            let (active_opt, rt_snapshot_opt) = {
                let rt = self.actors.entry(actor_id.clone()).or_default();
                if nearby_grooving {
                    rt.alert_elapsed_s += dt;
                    if rt.alert_elapsed_s >= alert_duration_s || actor.posture.starts_with("grooving")
                    {
                        rt.dance_winddown_s = 2.2;
                    }
                } else {
                    rt.alert_elapsed_s = 0.0;
                    rt.dance_winddown_s = (rt.dance_winddown_s - dt).max(0.0);
                }
                rt.reactive_override_remaining_s =
                    (rt.reactive_override_remaining_s - dt).max(0.0);
                let warm_done = matches!(
                    rt.reactive_override_proc,
                    Some(PackageProcedure::WarmAtBrazier { .. })
                ) && actor.material.temperature_k >= 309.5
                    && !in_water_now;
                if rt.reactive_override_remaining_s <= 0.0 || warm_done {
                    rt.reactive_override_proc = None;
                    rt.reactive_override_state = None;
                    rt.reactive_override_remaining_s = 0.0;
                }
                rt.bt_eval_cooldown_s = (rt.bt_eval_cooldown_s - dt).max(0.0);
                let alert_ready = nearby_grooving && rt.alert_elapsed_s >= alert_duration_s;
                let winddown_phase = if nearby_grooving || rt.dance_winddown_s <= 0.0 {
                    0
                } else if rt.dance_winddown_s > 0.8 {
                    2
                } else {
                    1
                };
                let need_eval = rt.cached_step.is_none()
                    || rt.bt_eval_cooldown_s <= 0.0
                    || in_dialogue != rt.last_eval_in_dialogue
                    || nearby_grooving != rt.last_eval_nearby_grooving
                    || alert_ready != rt.last_eval_alert_ready
                    || winddown_phase != rt.last_eval_winddown_phase
                    || nearby_enemy != rt.last_eval_nearby_enemy
                    || rt.active_package_id.is_none();
                if need_eval {
                    rt.bt_eval_cooldown_s =
                        behavior_eval_interval_s(dist_to_player, inner_m, outer_m, in_dialogue);
                    rt.last_eval_in_dialogue = in_dialogue;
                    rt.last_eval_nearby_grooving = nearby_grooving;
                    rt.last_eval_alert_ready = alert_ready;
                    rt.last_eval_winddown_phase = winddown_phase;
                    rt.last_eval_nearby_enemy = nearby_enemy;
                    (None, Some(rt.clone()))
                } else {
                    (rt.cached_step.clone(), None)
                }
            };

            let evaluated = if let Some(cached) = active_opt {
                Some(cached)
            } else {
                let rt_ref = rt_snapshot_opt.as_ref();
                let res = eval_actor_mind_script(
                    world,
                    &actor,
                    &player,
                    rt_ref,
                    in_dialogue,
                    player_weapon_drawn,
                    None,
                    "on_tick",
                )
                .or_else(|| {
                    select_active_step(
                        &actor,
                        &player,
                        &world.entities,
                        &world.behavior_packages,
                        in_dialogue,
                        player_weapon_drawn,
                    )
                    .map(|a| ActiveStepOwned {
                        pkg: a.pkg.clone(),
                        step_idx: a.step_idx,
                        step: a.step.clone(),
                        state: None,
                        detection_zone: None,
                        thought: None,
                        speech: None,
                    })
                });
                if let Some(rt) = self.actors.get_mut(&actor_id) {
                    rt.cached_step = res.clone();
                    if let Some(ref evaluated_step) = res {
                        rt.behavior_state = evaluated_step.state.clone();
                        rt.detection_zone = evaluated_step.detection_zone.clone();
                        if evaluated_step.thought.is_some() {
                            rt.last_thought = evaluated_step.thought.clone();
                        }
                    }
                }
                res
            };

            let Some(active) = evaluated
            else {
                // No eligible step anywhere: leave any contagion posture
                // (e.g. grooving) and drop the active package.
                let was_grooving = actor.posture.starts_with("grooving");
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_id) {
                    if was_grooving {
                        ent.posture = "standing".to_string();
                    }
                    ent.active_package_id = None;
                }
                if let Some(rt) = self.actors.get_mut(&actor_id) {
                    rt.active_package_id = None;
                    rt.active_step_idx = 0;
                    rt.last_procedure = None;
                    rt.cached_step = None;
                }
                continue;
            };

            let (changed, should_trigger_slm, sandbox_step, dance_remaining_s) = {
                let rt = self.actors.entry(actor_id.clone()).or_default();
                rt.dance_remaining_s = (rt.dance_remaining_s - dt).max(0.0);
                let dance_remaining_s = rt.dance_remaining_s;
                let changed = rt.active_package_id.as_deref() != Some(active.pkg.editor_id.as_str())
                    || rt.active_step_idx != active.step_idx
                    || rt.last_procedure.as_ref() != Some(&active.step.procedure);
                if changed {
                    rt.active_package_id = Some(active.pkg.editor_id.clone());
                    rt.active_step_idx = active.step_idx;
                    rt.last_procedure = Some(active.step.procedure.clone());
                    rt.package_elapsed_s = 0.0;
                    rt.slm_timer_s = 0.0;
                    rt.sandbox_timer_s = 0.0;
                } else {
                    rt.package_elapsed_s += dt;
                    rt.slm_timer_s += dt;
                    rt.sandbox_timer_s += dt;
                }
                let brain = active
                    .step
                    .slm_brain
                    .as_ref()
                    .filter(|b| b.enabled)
                    .or_else(|| active.pkg.slm_brain.as_ref().filter(|b| b.enabled));
                let brain_trigger = if let Some(b) = brain {
                    if b.enabled && !rt.in_flight {
                        if changed && b.speak_on_enter {
                            Some("package_enter")
                        } else if b.decision_interval_s > 0.5 && rt.slm_timer_s >= b.decision_interval_s {
                            rt.slm_timer_s = 0.0;
                            if dist_xz(actor.position, player.position) <= 6.5 {
                                Some("periodic")
                            } else {
                                None
                            }
                        } else {
                            None
                        }
                    } else {
                        None
                    }
                } else {
                    None
                };
                let mut sb_idx = None;
                if let PackageProcedure::Sandbox { dwell_s, .. } = &active.step.procedure {
                    if !changed && rt.sandbox_timer_s >= *dwell_s {
                        rt.sandbox_timer_s = 0.0;
                        sb_idx = Some(rt.sandbox_cursor);
                        rt.sandbox_cursor = rt.sandbox_cursor.wrapping_add(1);
                    }
                }
                (changed, brain_trigger, sb_idx, dance_remaining_s)
            };

            if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_id) {
                // Leaving a dance-contagion step resets the posture it forced.
                if ent.posture.starts_with("grooving")
                    && !matches!(
                        active.step.procedure,
                        PackageProcedure::SetPosture { .. }
                            | PackageProcedure::Dance { .. }
                            | PackageProcedure::JoinDance { .. }
                    )
                    && dance_remaining_s <= 0.0
                {
                    ent.posture = "standing".to_string();
                }
                ent.active_package_id = Some(active.pkg.editor_id.clone());
            }

            if changed {
                let join_dance =
                    matches!(&active.step.procedure, PackageProcedure::JoinDance { .. });
                let cues = BehaviorCueFlags {
                    curious: active.step.curious,
                    special: active.step.special && !join_dance,
                };
                if cues.curious || cues.special {
                    self.thought_markers.insert(
                        actor_id.clone(),
                        ActiveThoughtMarker {
                            curious: cues.curious,
                            special: cues.special,
                            ttl_s: 1.6,
                        },
                    );
                }
            }

            if let Some(cues) = execute_package_procedure(
                world,
                &actor,
                &player,
                &active.step.procedure,
                changed,
                sandbox_step,
                active.step.special,
            ) {
                self.thought_markers.insert(
                    actor_id.clone(),
                    ActiveThoughtMarker {
                        curious: cues.curious,
                        special: cues.special,
                        ttl_s: 1.6,
                    },
                );
            }

            if let Some(trigger_kind) = should_trigger_slm {
                self.trigger_slm_for_actor(world, &actor_id, sanctuary_url, None, trigger_kind);
            }
        }
    }
}

fn execute_package_procedure(
    world: &mut SimWorld,
    actor: &SimEntity,
    player: &SimEntity,
    proc: &PackageProcedure,
    changed: bool,
    sandbox_step: Option<usize>,
    special_on_commit: bool,
) -> Option<BehaviorCueFlags> {
    match proc {
        PackageProcedure::Idle => {
            let _ = world.apply_intent(&actor.ref_id, ActorIntent::Idle);
        }
        PackageProcedure::DialogueConverse => {
            if actor.move_target.is_some() {
                let _ = world.apply_intent(&actor.ref_id, ActorIntent::Idle);
            }
            let _ = world.apply_intent(
                &actor.ref_id,
                ActorIntent::LookAt {
                    target_id: "visitor_01".to_string(),
                },
            );
        }
        PackageProcedure::CompanionSitNearPlayer { max_dist_m } => {
            if actor.move_target.is_none() {
                if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                    &world.entities,
                    &actor.ref_id,
                    player.position,
                    *max_dist_m,
                    None,
                    None,
                ) {
                    if !actor.posture.starts_with("sitting") || dist_xz(actor.position, seat_pos) > 0.35 {
                        let _ = world.apply_intent(
                            &actor.ref_id,
                            ActorIntent::SitAt {
                                seat_pos,
                                facing_yaw_deg: yaw,
                                posture,
                            },
                        );
                    }
                }
            }
        }
        PackageProcedure::SitNearest { max_dist_m, posture } => {
            if actor.move_target.is_none() {
                if let Some((seat_pos, yaw, resolved_posture)) = find_unoccupied_seat(
                    &world.entities,
                    &actor.ref_id,
                    actor.position,
                    *max_dist_m,
                    None,
                    None,
                ) {
                    let resolved_posture = if posture.is_empty() {
                        resolved_posture
                    } else {
                        posture.clone()
                    };
                    let _ = world.apply_intent(
                        &actor.ref_id,
                        ActorIntent::SitAt {
                            seat_pos,
                            facing_yaw_deg: yaw,
                            posture: resolved_posture,
                        },
                    );
                }
            }
        }
        PackageProcedure::SitAtActivator {
            target_ref,
            activator_id,
            posture,
        } => {
            if changed && actor.move_target.is_none() {
                if let Some((seat_pos, yaw, act_posture)) = find_unoccupied_seat(
                    &world.entities,
                    &actor.ref_id,
                    actor.position,
                    18.0,
                    Some(target_ref.as_str()),
                    activator_id.as_deref(),
                ) {
                    let _ = world.apply_intent(
                        &actor.ref_id,
                        ActorIntent::SitAt {
                            seat_pos,
                            facing_yaw_deg: yaw,
                            posture: if posture.is_empty() { act_posture } else { posture.clone() },
                        },
                    );
                }
            }
        }
        PackageProcedure::WarmAtBrazier { max_dist_m } => {
            if changed || actor.move_target.is_none() {
                if let Some(bpos) = find_nearest_heat_light(&world.lights, actor.position, *max_dist_m) {
                    if dist_xz(actor.position, bpos) > 1.35 {
                        let _ = world.apply_intent(&actor.ref_id, ActorIntent::WarmAt { target: bpos });
                    }
                }
            }
        }
        PackageProcedure::WadeInPool => {
            if changed {
                let _ = world.apply_intent(&actor.ref_id, ActorIntent::WadeInPool);
            }
        }
        PackageProcedure::Dance { duration_s: _ } => {
            if changed {
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor.ref_id) {
                    ent.posture = "grooving".to_string();
                }
            }
        }
        PackageProcedure::ObserveDancer { radius_m } => {
            if actor.posture.starts_with("grooving") {
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor.ref_id) {
                    ent.posture = "standing".to_string();
                }
            }
            if actor.move_target.is_some() {
                let _ = world.apply_intent(&actor.ref_id, ActorIntent::Idle);
            }
            if let Some((target_id, _)) = find_nearest_dancer(
                &world.entities,
                &actor.ref_id,
                actor.position,
                *radius_m,
            ) {
                let _ = world.apply_intent(&actor.ref_id, ActorIntent::LookAt { target_id });
            }
        }
        PackageProcedure::JoinDance { radius_m } => {
            if let Some((target_id, distance)) = find_nearest_dancer(
                &world.entities,
                &actor.ref_id,
                actor.position,
                *radius_m,
            ) {
                if distance > 1.55 {
                    if actor.move_target.is_none()
                        || actor.look_target_id.as_deref() != Some(target_id.as_str())
                    {
                        let _ = world.apply_intent(
                            &actor.ref_id,
                            ActorIntent::ApproachActor {
                                target_id,
                                run: false,
                            },
                        );
                    }
                } else if actor.move_target.is_none() {
                    let _ = world.apply_intent(
                        &actor.ref_id,
                        ActorIntent::LookAt {
                            target_id: target_id.clone(),
                        },
                    );
                    if !actor.posture.starts_with("grooving") {
                        if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor.ref_id) {
                            ent.posture = "grooving".to_string();
                        }
                        if special_on_commit {
                            return Some(BehaviorCueFlags {
                                curious: false,
                                special: true,
                            });
                        }
                    }
                }
            }
        }
        PackageProcedure::FlockSocialize {
            radius_m,
            social_distance_m,
        } => {
            let neighbor = world
                .entities
                .iter()
                .filter(|e| e.kind == "Actor" && e.ref_id != actor.ref_id)
                .map(|e| (dist_xz(actor.position, e.position), e.ref_id.clone()))
                .filter(|(d, _)| *d <= *radius_m)
                .min_by(|a, b| a.0.total_cmp(&b.0));
            if let Some((distance, target_id)) = neighbor {
                if distance > (*social_distance_m + 0.65) {
                    if actor.move_target.is_none()
                        || actor.look_target_id.as_deref() != Some(target_id.as_str())
                    {
                        let _ = world.apply_intent(
                            &actor.ref_id,
                            ActorIntent::ApproachActor {
                                target_id,
                                run: false,
                            },
                        );
                    }
                } else if actor.move_target.is_none() {
                    let _ = world.apply_intent(&actor.ref_id, ActorIntent::LookAt { target_id });
                }
            }
        }
        PackageProcedure::ApproachPlayer { run } => {
            let _ = world.apply_intent(
                &actor.ref_id,
                ActorIntent::ApproachActor {
                    target_id: "visitor_01".to_string(),
                    run: *run,
                },
            );
        }
        PackageProcedure::PulseField { intensity } => {
            if changed || actor.target_exotic_boost < 0.35 {
                let _ = world.apply_intent(
                    &actor.ref_id,
                    ActorIntent::PulseField {
                        intensity: *intensity,
                    },
                );
            }
            if let Some((enemy_id, enemy_pos, dist, is_dazed)) =
                find_nearest_enemy(world, actor.position, 10.0)
            {
                let dx = actor.position[0] - enemy_pos[0];
                let dz = actor.position[2] - enemy_pos[2];
                let len = (dx * dx + dz * dz).sqrt().max(0.01);
                let away_dir = [dx / len, 0.0, dz / len];
                if actor.look_target_id.as_deref() != Some(enemy_id.as_str()) {
                    let _ = world.apply_intent(
                        &actor.ref_id,
                        ActorIntent::LookAt {
                            target_id: enemy_id.clone(),
                        },
                    );
                } else if !actor.posture.starts_with("sitting") {
                    if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor.ref_id) {
                        ent.rotation_deg[1] = (-dx).atan2(-dz).to_degrees();
                    }
                }
                if changed && dist < 1.85 && actor.move_target.is_none() {
                    let _ = world.apply_intent(
                        &actor.ref_id,
                        ActorIntent::MoveTo {
                            target: [
                                enemy_pos[0] + away_dir[0] * 2.6,
                                0.0,
                                enemy_pos[2] + away_dir[2] * 2.6,
                            ],
                            run: true,
                        },
                    );
                }
                if changed && !is_dazed && dist <= 4.5 {
                    let push_dir = [-away_dir[0], 0.0, -away_dir[2]];
                    let _ = world.apply_damage_to_monster(&enemy_id, 15.0, push_dir);
                }
            }
        }
        PackageProcedure::Sandbox {
            radius_m,
            preferred_refs,
            interact_radius_m,
            run,
            ..
        } => {
            if let Some(cursor) = sandbox_step {
                if actor.move_target.is_none() {
                    match cursor % 3 {
                        0 => {
                        if let Some((target, _yaw)) = pick_roam_point(
                            &world.cell,
                            &world.entities,
                            &actor.ref_id,
                            actor.position,
                            *radius_m,
                            cursor / 3,
                        ) {
                            let _ = world.apply_intent(
                                &actor.ref_id,
                                ActorIntent::MoveTo { target, run: *run },
                            );
                        }
                        }
                        1 => {
                        // Empty preferred_refs: pick the closest unoccupied
                        // seat anywhere (first found wins), so generic
                        // packages work in any cell without hardcoded refs.
                        let host_ref = preferred_refs
                            .get((cursor / 3) % preferred_refs.len().max(1))
                            .map(|s| s.as_str());
                        if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                            &world.entities,
                            &actor.ref_id,
                            actor.position,
                            18.0,
                            host_ref,
                            None,
                        ) {
                            if dist_xz(actor.position, seat_pos) > 0.35 {
                                let _ = world.apply_intent(
                                    &actor.ref_id,
                                    ActorIntent::SitAt {
                                        seat_pos,
                                        facing_yaw_deg: yaw,
                                        posture,
                                    },
                                );
                            }
                        } else if let Some(h_ref) = host_ref {
                            if let Some(target_ent) = world
                                .entities
                                .iter()
                                .find(|e| {
                                    e.ref_id == h_ref
                                        && e.scripts.iter().any(|s| s.id == "core:warm_hands")
                                })
                                .map(|e| e.position)
                            {
                                if find_nearest_heat_light(&world.lights, target_ent, 1.25).is_some()
                                    && dist_xz(actor.position, target_ent) > 1.2
                                {
                                    let _ = world.apply_intent(
                                        &actor.ref_id,
                                        ActorIntent::WarmAt { target: target_ent },
                                    );
                                }
                            }
                        }
                        }
                        _ => {
                            if let Some((host_ref, target)) = find_nearest_interactable(
                                &world.entities,
                                &actor.ref_id,
                                actor.position,
                                *interact_radius_m,
                            ) {
                                let is_warm_fixture = world.entities.iter().any(|e| {
                                    e.ref_id == host_ref
                                        && e.scripts.iter().any(|s| s.id == "core:warm_hands")
                                }) && find_nearest_heat_light(&world.lights, target, 1.25).is_some();
                                if is_warm_fixture {
                                    let _ = world.apply_intent(
                                        &actor.ref_id,
                                        ActorIntent::WarmAt { target },
                                    );
                                } else {
                                    let _ = world.apply_intent(
                                        &actor.ref_id,
                                        ActorIntent::ApproachActor {
                                            target_id: host_ref.clone(),
                                            run: *run,
                                        },
                                    );
                                    if dist_xz(actor.position, target) <= 0.8 {
                                        let _ = world.apply_intent(
                                            &actor.ref_id,
                                            ActorIntent::LookAt {
                                                target_id: host_ref.clone(),
                                            },
                                        );
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        // Dance contagion: force the actor into the posture (e.g. `grooving`);
        // the step's conditions keep it alive while someone nearby dances.
        PackageProcedure::SetPosture { posture } => {
            if changed {
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor.ref_id) {
                    ent.posture = posture.clone();
                }
            }
        }
        PackageProcedure::ClearBattlefield { safe_radius_m } => {
            if let Some(target) = compute_clear_battlefield_target(actor.position, &world.entities, *safe_radius_m) {
                let _ = world.apply_intent(&actor.ref_id, ActorIntent::MoveTo { target, run: true });
            }
        }
    }
        None
}

#[derive(Debug, Clone, Copy)]
pub struct BehaviorCueFlags {
    pub curious: bool,
    pub special: bool,
}

pub fn apply_slm_action(
    world: &mut SimWorld,
    actor_ref_id: &str,
    action: &str,
) -> (Option<f32>, Option<BehaviorCueFlags>) {
    let Some(actor) = world.entities.iter().find(|e| e.ref_id == actor_ref_id).cloned() else {
        return (None, None);
    };
    let player_pos = world
        .entities
        .iter()
        .find(|e| e.ref_id == "visitor_01")
        .map(|p| p.position)
        .unwrap_or(actor.position);

    if let Some(behavior_action) = world.behavior_actions.get(action).cloned() {
        let cues = if behavior_action.curious || behavior_action.special {
            Some(BehaviorCueFlags {
                curious: behavior_action.curious,
                special: behavior_action.special,
            })
        } else {
            None
        };
        match behavior_action.procedure {
            PackageProcedure::Idle => {
                let _ = world.apply_intent(actor_ref_id, ActorIntent::Idle);
            }
            PackageProcedure::ApproachPlayer { run } => {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::ApproachActor {
                        target_id: "visitor_01".to_string(),
                        run,
                    },
                );
            }
            PackageProcedure::PulseField { intensity } => {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::PulseField { intensity },
                );
            }
            PackageProcedure::SitNearest { max_dist_m, posture } => {
                if let Some((seat_pos, yaw, resolved_posture)) = find_unoccupied_seat(
                    &world.entities,
                    actor_ref_id,
                    actor.position,
                    max_dist_m,
                    None,
                    None,
                ) {
                    let _ = world.apply_intent(
                        actor_ref_id,
                        ActorIntent::SitAt {
                            seat_pos,
                            facing_yaw_deg: yaw,
                            posture: if posture.is_empty() {
                                resolved_posture
                            } else {
                                posture
                            },
                        },
                    );
                }
            }
            PackageProcedure::WarmAtBrazier { max_dist_m } => {
                if let Some(bpos) = find_nearest_heat_light(&world.lights, actor.position, max_dist_m) {
                    let _ = world.apply_intent(actor_ref_id, ActorIntent::WarmAt { target: bpos });
                }
            }
            PackageProcedure::WadeInPool => {
                let _ = world.apply_intent(actor_ref_id, ActorIntent::WadeInPool);
            }
            PackageProcedure::Dance { duration_s } => {
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_ref_id) {
                    ent.posture = "grooving".to_string();
                    return (Some(duration_s.max(0.0)), cues);
                }
            }
            PackageProcedure::ObserveDancer { radius_m } => {
                if let Some((target_id, _)) =
                    find_nearest_dancer(&world.entities, actor_ref_id, actor.position, radius_m)
                {
                    let _ = world.apply_intent(actor_ref_id, ActorIntent::LookAt { target_id });
                }
            }
            PackageProcedure::JoinDance { radius_m } => {
                if let Some((target_id, _)) =
                    find_nearest_dancer(&world.entities, actor_ref_id, actor.position, radius_m)
                {
                    let _ = world.apply_intent(
                        actor_ref_id,
                        ActorIntent::ApproachActor {
                            target_id,
                            run: false,
                        },
                    );
                }
            }
            PackageProcedure::FlockSocialize { radius_m, .. } => {
                if let Some((_, target_id)) = world
                    .entities
                    .iter()
                    .filter(|e| e.kind == "Actor" && e.ref_id != actor_ref_id)
                    .map(|e| (dist_xz(actor.position, e.position), e.ref_id.clone()))
                    .filter(|(d, _)| *d <= radius_m)
                    .min_by(|a, b| a.0.total_cmp(&b.0))
                {
                    let _ = world.apply_intent(actor_ref_id, ActorIntent::LookAt { target_id });
                }
            }
            PackageProcedure::Sandbox {
                radius_m,
                preferred_refs,
                interact_radius_m,
                ..
            } => {
                let cursor = (world.tick / 60) as usize;
                match cursor % 3 {
                    0 => {
                        if let Some((target, _yaw)) = pick_roam_point(
                            &world.cell,
                            &world.entities,
                            actor_ref_id,
                            actor.position,
                            radius_m,
                            cursor / 3,
                        ) {
                            let _ = world.apply_intent(
                                actor_ref_id,
                                ActorIntent::MoveTo { target, run: false },
                            );
                        }
                    }
                    1 => {
                        let host_ref = preferred_refs
                            .get((cursor / 3) % preferred_refs.len().max(1))
                            .map(|s| s.as_str());
                        if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                            &world.entities,
                            actor_ref_id,
                            actor.position,
                            radius_m,
                            host_ref,
                            None,
                        ) {
                            let _ = world.apply_intent(
                                actor_ref_id,
                                ActorIntent::SitAt {
                                    seat_pos,
                                    facing_yaw_deg: yaw,
                                    posture,
                                },
                            );
                        }
                    }
                    _ => {
                        if let Some((host_ref, _target)) = find_nearest_interactable(
                            &world.entities,
                            actor_ref_id,
                            actor.position,
                            interact_radius_m,
                        ) {
                            let _ = world.apply_intent(
                                actor_ref_id,
                                ActorIntent::ApproachActor {
                                    target_id: host_ref,
                                    run: false,
                                },
                            );
                        }
                    }
                }
            }
            PackageProcedure::SitAtActivator {
                target_ref,
                activator_id,
                posture,
            } => {
                if let Some((seat_pos, yaw, resolved_posture)) = find_unoccupied_seat(
                    &world.entities,
                    actor_ref_id,
                    actor.position,
                    18.0,
                    Some(target_ref.as_str()),
                    activator_id.as_deref(),
                ) {
                    let _ = world.apply_intent(
                        actor_ref_id,
                        ActorIntent::SitAt {
                            seat_pos,
                            facing_yaw_deg: yaw,
                            posture: if posture.is_empty() {
                                resolved_posture
                            } else {
                                posture
                            },
                        },
                    );
                }
            }
            PackageProcedure::CompanionSitNearPlayer { max_dist_m } => {
                if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                    &world.entities,
                    actor_ref_id,
                    player_pos,
                    max_dist_m,
                    None,
                    None,
                ) {
                    let _ = world.apply_intent(
                        actor_ref_id,
                        ActorIntent::SitAt {
                            seat_pos,
                            facing_yaw_deg: yaw,
                            posture,
                        },
                    );
                }
            }
            PackageProcedure::SetPosture { posture } => {
                if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_ref_id) {
                    ent.posture = posture;
                }
            }
            PackageProcedure::ClearBattlefield { safe_radius_m } => {
                if let Some(target) = compute_clear_battlefield_target(actor.position, &world.entities, safe_radius_m) {
                    let _ = world.apply_intent(actor_ref_id, ActorIntent::MoveTo { target, run: true });
                }
            }
            PackageProcedure::DialogueConverse => {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::LookAt {
                        target_id: "visitor_01".to_string(),
                    },
                );
            }
        }
        return (None, cues);
    }

    match action {
        "core:act_sit_chair" | "sit_lounge" => {
            if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                &world.entities,
                actor_ref_id,
                actor.position,
                18.0,
                Some("lounge_north"),
                None,
            )
            .or_else(|| {
                find_unoccupied_seat(&world.entities, actor_ref_id, actor.position, 18.0, None, None)
            }) {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::SitAt {
                        seat_pos,
                        facing_yaw_deg: yaw,
                        posture,
                    },
                );
            }
        }
        "core:act_sit_ledge" | "sit_poolside" => {
            if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                &world.entities,
                actor_ref_id,
                actor.position,
                18.0,
                Some("floor_01"),
                None,
            )
            .or_else(|| {
                find_unoccupied_seat(&world.entities, actor_ref_id, actor.position, 18.0, None, None)
            }) {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::SitAt {
                        seat_pos,
                        facing_yaw_deg: yaw,
                        posture,
                    },
                );
            }
        }
        "core:act_sit_near" | "core:act_sit" | "sit_near_player" => {
            if let Some((seat_pos, yaw, posture)) =
                find_unoccupied_seat(&world.entities, actor_ref_id, player_pos, 10.0, None, None)
            {
                let _ = world.apply_intent(
                    actor_ref_id,
                    ActorIntent::SitAt {
                        seat_pos,
                        facing_yaw_deg: yaw,
                        posture,
                    },
                );
            }
        }
        "core:act_warm" | "warm_at_brazier" => {
            if let Some(bpos) = find_nearest_heat_light(&world.lights, actor.position, 14.0) {
                let _ = world.apply_intent(actor_ref_id, ActorIntent::WarmAt { target: bpos });
            }
        }
        "core:act_wade" | "wade_in_pool" => {
            let _ = world.apply_intent(actor_ref_id, ActorIntent::WadeInPool);
        }
        "core:act_dance" | "dance" | "join_dance" => {
            if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_ref_id) {
                ent.posture = "grooving".to_string();
                return (
                    Some(12.0),
                    Some(BehaviorCueFlags {
                        curious: false,
                        special: true,
                    }),
                );
            }
        }
        "roam_sanctuary" => {
            if let Some((target, _yaw)) = pick_roam_point(
                &world.cell,
                &world.entities,
                actor_ref_id,
                actor.position,
                6.5,
                (world.tick / 60) as usize,
            ) {
                let _ = world.apply_intent(actor_ref_id, ActorIntent::MoveTo { target, run: false });
            }
        }
        "core:act_come" | "core:act_approach" | "come_to_player" => {
            let _ = world.apply_intent(
                actor_ref_id,
                ActorIntent::ApproachActor {
                    target_id: "visitor_01".to_string(),
                    run: false,
                },
            );
        }
        "sanctuary:act_pulse_wings" | "core:act_pulse" | "pulse_wings" => {
            let _ = world.apply_intent(actor_ref_id, ActorIntent::PulseField { intensity: 2.6 });
            return (
                None,
                Some(BehaviorCueFlags {
                    curious: false,
                    special: true,
                }),
            );
        }
        "look_at_player" => {
            let _ = world.apply_intent(
                actor_ref_id,
                ActorIntent::LookAt {
                    target_id: "visitor_01".to_string(),
                },
            );
        }
        _ => {}
    }
    (None, None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use oasis_core::form_id::FormId;
    use oasis_core::records::ObjectActivator;

    #[test]
    fn find_nearest_heat_light_skips_unlit_and_glow() {
        let mk = |id: &str, pos: [f32; 3], heat: Option<f32>| oasis_sim::SimLight {
            id: id.to_string(),
            source_ref_id: id.to_string(),
            position: pos,
            direction: [0.0, -1.0, 0.0],
            color_linear: [1.0, 1.0, 1.0],
            lumen_fade: 1.0,
            radius_m: 6.0,
            size_bias: 0.0,
            source_radius_m: 0.1,
            inner_cos: -2.0,
            outer_cos: -2.0,
            inverse_square: true,
            casts_shadows: false,
            enabled: true,
            flicker: None,
            heat_temp_k: heat,
        };
        // Unlit braziers emit no SimLight at all; glow-only lights carry no heat.
        let lights = vec![
            mk("pool_glow_01", [2.0, 0.2, 2.0], None),
            mk("sconce_west", [-1.0, 1.3, 0.0], Some(680.0)),
            mk("sconce_east", [3.0, 1.3, 0.0], Some(680.0)),
        ];
        assert_eq!(
            find_nearest_heat_light(&lights, [0.0, 0.0, 0.0], 14.0),
            Some([-1.0, 1.3, 0.0])
        );
        assert_eq!(find_nearest_heat_light(&lights, [0.0, 0.0, 0.0], 0.5), None);
        let mut extinguished = lights.clone();
        extinguished[1].enabled = false;
        assert_eq!(
            find_nearest_heat_light(&extinguished, [0.0, 0.0, 0.0], 14.0),
            Some([3.0, 1.3, 0.0])
        );
    }

    use oasis_core::skeleton::quat_identity;
    use oasis_sim::MaterialGpuState;

    fn test_mat() -> MaterialGpuState {
        MaterialGpuState {
            base_albedo_rgb: [0.5, 0.5, 0.5],
            metallic: 0.0,
            roughness: 0.5,
            subsurface: 0.0,
            temperature_k: 309.65,
            exotic_flux: 1.0,
            oxidation_ratio: 0.0,
            wetness_ratio: 0.0,
            oil_coat_ratio: 0.0,
            char_ratio: 0.0,
            thin_film_iridescence: 0.0,
            glint_density: 0.0,
            fur_shell_length: 0.0,
            fur_droop: 0.0,
            organic_ratio: 0.8,
            mineral_ratio: 0.0,
            fiber_ratio: 0.0,
            fluid_ratio: 0.2,
        }
    }

    fn test_actor(ref_id: &str, pos: [f32; 3], posture: &str, packages: Vec<String>) -> SimEntity {
        SimEntity {
            entity_id: 1,
            ref_id: ref_id.to_string(),
            base_editor_id: format!("sanctuary:{ref_id}"),
            form_id: FormId(1),
            display_name: ref_id.to_string(),
            kind: "Actor".to_string(),
            mesh_archetype: "test".to_string(),
            mesh_path: None,
            skeleton_path: None,
            body_meshes: BTreeMap::new(),
            anim_rules_path: None,
            sex: None,
            body_morphs: Default::default(),
            skin_albedo_path: None,
            skin_normal_path: None,
            skin_sss_path: None,
            diffuse_map: None,
            normal_map: None,
            pbr_map: None,
            emissive_map: None,
            position: pos,
            rotation_deg: [0.0, 0.0, 0.0],
            rotation_quat: quat_identity(),
            mass_kg: 58.0,
            volume_m3: 0.06,
            dimensions_m: [0.5, 1.68, 0.4],
            activators: vec![],
            scripts: vec![],
            collision_flags: 0,
            plane: 0,
            state_open: false,
            scale: 1.0,
            posture: posture.to_string(),
            controller: Some(MindController::Program),
            program_id: Some("sebile".to_string()),
            packages,
            active_package_id: None,
            pending_seat: None,
            accent_hex: Some("#A855F7".to_string()),
            wing_span_m: Some(1.45),
            move_target: None,
            move_gait: oasis_sim::MoveGait::Walk,
            move_speed_mps: 0.0,
            route_waypoints: Vec::new(),
            stuck_ticks: 0,
            last_progress_pos: pos,
            look_target_id: None,
            last_speech: None,
            target_exotic_boost: 0.0,
            composition_mg: BTreeMap::new(),
            actor_parts: BTreeMap::new(),
            walk_surface: None,
            material: test_mat(),
        }
    }

    #[test]
    fn friendly_sandbox_finds_nearby_interactables() {
        let actor = test_actor("friendly_01", [0.0, 0.0, 0.0], "standing", vec![]);
        let mut portal = test_actor("portal_01", [4.0, 0.0, 0.0], "standing", vec![]);
        portal.kind = "Architecture".to_string();
        portal.activators = vec![ObjectActivator {
            id: "portal_gate".to_string(),
            kind: ActivatorKind::Interact,
            offset: [0.0, 0.0, 0.0],
            facing_yaw_deg: 0.0,
            attach_offset: [0.0, 0.0, 0.0],
            attach_euler_deg: [0.0, 0.0, 0.0],
            posture: None,
            equip_slot: None,
            weapon_class: None,
            grip_euler_deg: [0.0, 0.0, 0.0],
            sound_effects: BTreeMap::new(),
            target_light_ref_id: None,
            target_emitter_ref_id: None,
target_emitter_ref_ids: Vec::new(),
            prompt: "Inspect sealed portal".to_string(),
        }];

        let found = find_nearest_interactable(
            &[actor, portal],
            "friendly_01",
            [0.0, 0.0, 0.0],
            18.0,
        );

        assert_eq!(found, Some(("portal_01".to_string(), [4.0, 0.0, 0.0])));
    }

    #[test]
    fn join_dance_targets_the_nearest_other_dancer() {
        let actor = test_actor("friendly_01", [0.0, 0.0, 0.0], "standing", vec![]);
        let near = test_actor("near_01", [2.0, 0.0, 0.0], "grooving", vec![]);
        let far = test_actor("far_01", [4.0, 0.0, 0.0], "grooving", vec![]);

        assert_eq!(
            find_nearest_dancer(&[actor, near, far], "friendly_01", [0.0, 0.0, 0.0], 5.0),
            Some(("near_01".to_string(), 2.0))
        );
    }

    #[test]
    fn behavior_step_stack_selects_dialogue_companion_warm_dance_and_sandbox() {
        let brain = || None;
        let mk_pkg = |editor: &str, steps: Vec<BehaviorStep>| {
            (
                editor.to_string(),
                BehaviorPackageDef {
                    editor_id: editor.to_string(),
                    display_name: editor.to_string(),
                    slm_brain: brain(),
                    steps,
                },
            )
        };
        let step = |conds: Vec<PackageCondition>, proc: PackageProcedure| BehaviorStep {
            conditions: conds,
            procedure: proc,
            curious: false,
            special: false,
            slm_brain: None,
        };
        let pkg_list = vec!["sanctuary:pkg_sebile_package".to_string()];
        let pkgs: BTreeMap<String, BehaviorPackageDef> = vec![mk_pkg(
            "sanctuary:pkg_sebile_package",
            vec![
                step(
                    vec![PackageCondition::InDialogue { value: true }],
                    PackageProcedure::DialogueConverse,
                ),
                step(
                    vec![PackageCondition::PlayerPosturePrefix {
                        prefix: "grooving".to_string(),
                    }],
                    PackageProcedure::JoinDance { radius_m: 5.0 },
                ),
                step(
                    vec![
                        PackageCondition::PlayerPosturePrefix {
                            prefix: "sitting".to_string(),
                        },
                        PackageCondition::PlayerDistanceMaxM { meters: 6.5 },
                    ],
                    PackageProcedure::CompanionSitNearPlayer { max_dist_m: 6.5 },
                ),
                step(
                    vec![PackageCondition::ActorTempBelowK { temp_k: 306.8 }],
                    PackageProcedure::WarmAtBrazier { max_dist_m: 8.0 },
                ),
                step(vec![], PackageProcedure::Sandbox {
                    radius_m: 6.0,
                    dwell_s: 22.0,
                    preferred_refs: vec!["pool_rim_01".to_string()],
                    interact_radius_m: 6.0,
                    run: false,
                }),
            ],
        )]
        .into_iter()
        .collect();

        let mut sebile = test_actor("sebile_01", [0.0, 0.0, -3.16], "sitting_poolside", pkg_list);
        let mut visitor = test_actor("visitor_01", [0.0, 0.0, -4.5], "standing", vec![]);
        let ents = vec![sebile.clone(), visitor.clone()];

        // 1. Default warm + standing visitor -> Sandbox (last, empty conditions)
        let p1 = select_active_step(&sebile, &visitor, &ents, &pkgs, false, false).unwrap();
        assert_eq!(p1.pkg.editor_id, "sanctuary:pkg_sebile_package");
        assert!(matches!(p1.step.procedure, PackageProcedure::Sandbox { .. }));

        // 2. Chilled Sebile -> Warm Up beats Sandbox
        sebile.material.temperature_k = 305.0;
        let ents2 = vec![sebile.clone(), visitor.clone()];
        let p2 = select_active_step(&sebile, &visitor, &ents2, &pkgs, false, false).unwrap();
        assert!(matches!(p2.step.procedure, PackageProcedure::WarmAtBrazier { .. }));

        // 3. Visitor sits nearby -> Companion Sit beats Warm Up
        visitor.posture = "sitting_lounge".to_string();
        let ents3 = vec![sebile.clone(), visitor.clone()];
        let p3 = select_active_step(&sebile, &visitor, &ents3, &pkgs, false, false).unwrap();
        assert!(matches!(
            p3.step.procedure,
            PackageProcedure::CompanionSitNearPlayer { .. }
        ));

        // 4. Player grooves -> dance contagion beats Companion Sit
        visitor.posture = "grooving".to_string();
        let ents4 = vec![sebile.clone(), visitor.clone()];
        let p4 = select_active_step(&sebile, &visitor, &ents4, &pkgs, false, false).unwrap();
        assert!(matches!(
            p4.step.procedure,
            PackageProcedure::JoinDance { .. }
        ));

        // 5. Dialogue active -> Dialogue Converse beats everything
        let p5 = select_active_step(&sebile, &visitor, &ents4, &pkgs, true, false).unwrap();
        assert!(matches!(p5.step.procedure, PackageProcedure::DialogueConverse));
    }

    #[test]
    fn friendly_sandbox_dances_when_anyone_nearby_grooves_and_yields_when_they_stop() {
        let step = |conds: Vec<PackageCondition>, proc: PackageProcedure| BehaviorStep {
            conditions: conds,
            procedure: proc,
            curious: false,
            special: false,
            slm_brain: None,
        };
        let pkgs: BTreeMap<String, BehaviorPackageDef> = vec![
            (
                "core:pkg_friendly_sandbox".to_string(),
                BehaviorPackageDef {
                    editor_id: "core:pkg_friendly_sandbox".to_string(),
                    display_name: "Friendly Sandbox".to_string(),
                    slm_brain: None,
                    steps: vec![
                        step(
                            vec![PackageCondition::NearbyActorPosturePrefix {
                                prefix: "grooving".to_string(),
                                meters: 5.0,
                                value: true,
                            }],
                            PackageProcedure::JoinDance { radius_m: 5.0 },
                        ),
                        step(vec![], PackageProcedure::Sandbox {
                            radius_m: 5.0,
                            dwell_s: 18.0,
                            preferred_refs: vec![],
                            interact_radius_m: 6.0,
                            run: false,
                        }),
                    ],
                },
            ),
        ]
        .into_iter()
        .collect();

        let sebile = test_actor("sebile_01", [0.0, 0.0, -3.16], "standing", vec!["core:pkg_friendly_sandbox".to_string()]);
        let mut visitor = test_actor("visitor_01", [0.0, 0.0, -4.0], "standing", vec![]);
        let mut other = test_actor("other_01", [2.0, 0.0, -3.0], "standing", vec![]);

        // Player grooves nearby -> contagion step wins
        visitor.posture = "grooving".to_string();
        let ents = vec![sebile.clone(), visitor.clone(), other.clone()];
        let sel = select_active_step(&sebile, &visitor, &ents, &pkgs, false, false).unwrap();
        assert!(matches!(
            sel.step.procedure,
            PackageProcedure::JoinDance { .. }
        ));

        // A NON-player NPC grooving also triggers it (any-entity condition)
        visitor.posture = "standing".to_string();
        other.posture = "grooving".to_string();
        let ents2 = vec![sebile.clone(), visitor.clone(), other.clone()];
        let sel2 = select_active_step(&sebile, &visitor, &ents2, &pkgs, false, false).unwrap();
        assert!(matches!(
            sel2.step.procedure,
            PackageProcedure::JoinDance { .. }
        ));

        // Nobody grooving -> falls through to sandbox step
        other.posture = "standing".to_string();
        let ents3 = vec![sebile.clone(), visitor.clone(), other.clone()];
        let sel3 = select_active_step(&sebile, &visitor, &ents3, &pkgs, false, false).unwrap();
        assert!(matches!(sel3.step.procedure, PackageProcedure::Sandbox { .. }));
    }

    #[test]
    fn dialogue_hides_menu_while_speaking_skips_on_click_and_closes_cleanly() {
        let mut beh = BehaviorSystem::default();
        beh.dialogue.partner_ref_id = Some("sebile_01".to_string());
        beh.dialogue.partner_display_name = "Sebile".to_string();
        beh.dialogue.active_speech = "Hello, Visitor. Let us sit by the pool.".to_string();
        beh.dialogue.speaking_duration_s = 2.0;
        beh.dialogue.speaking_elapsed_s = 0.10;
        beh.dialogue.composer_focused = true;

        // Phase 1: composer hidden while speaking, and < 0.25s ignores accidental skip
        assert!(beh.dialogue.is_npc_speaking(true));
        assert!(!beh.dialogue.try_skip_speaking());

        // Past 0.25s threshold -> skip succeeds and reveals pure-typing composer
        beh.dialogue.speaking_elapsed_s = 0.35;
        assert!(beh.dialogue.try_skip_speaking());
        assert!(!beh.dialogue.is_npc_speaking(true));

        let layout = compute_dialogue_menu_layout(1600, 900);
        assert!(layout.composer.w >= 300.0);
        assert!(layout.send_btn.x > layout.composer.x);
    }

    #[test]
    fn behavior_eval_interval_scales_with_player_distance() {
        assert_eq!(behavior_eval_interval_s(2.0, 3.8, 8.5, false), 0.0);
        assert_eq!(behavior_eval_interval_s(6.0, 3.8, 8.5, false), 0.20);
        assert_eq!(behavior_eval_interval_s(15.0, 3.8, 8.5, false), 0.85);
        assert_eq!(behavior_eval_interval_s(25.0, 3.8, 8.5, true), 0.0);
    }

    #[test]
    fn reactive_speech_grounding_infers_warm_for_cold_wings() {
        assert_eq!(
            infer_reactive_action_from_speech(
                "My wings are cold. I should find the brazier.",
                None,
                "stay",
            ),
            "core:act_warm"
        );
        assert_eq!(
            infer_reactive_action_from_speech(
                "What a quiet chamber.",
                Some("My wings are cold. I should find the brazier."),
                "core:act_stay",
            ),
            "core:act_warm"
        );
        assert_eq!(
            infer_reactive_action_from_speech(
                "Look at those ripples.",
                None,
                "core:act_dance",
            ),
            "core:act_dance"
        );
    }

    #[test]
    fn friendly_sandbox_and_sebile_mind_compose_alert_react_and_cold_brazier() {
        use oasis_core::elements::{ElementDef, ElementTable, ElementsFile};
        use oasis_core::particles::ParticleSimulation;
        use oasis_core::scripts::{derive_script_header, hash_script_source, ScriptAsset};
        use oasis_sim::script_vm::ScriptRuntime;
        use oasis_sim::{CellEnvironmentSnapshot, ResolvedScriptAttachment};
        use rand_chacha::rand_core::SeedableRng;
        use rand_chacha::ChaCha8Rng;
        use std::collections::VecDeque;

        let fs_src = include_str!("../../../../plugins/core.oesm/scripts/friendly_sandbox.rhai");
        let sm_src = include_str!("../../../../plugins/sanctuary.oesp/scripts/sebile_mind.rhai");
        let mk = |plugin: &str, stem: &str, src: &str| {
            let mut asset = ScriptAsset {
                header: derive_script_header(
                    plugin,
                    stem,
                    src,
                    vec!["on_tick".into(), "on_dialogue".into()],
                )
                .unwrap(),
                source: src.to_string(),
                plugin_id: plugin.to_string(),
                rel_path: format!("scripts/{stem}.rhai"),
                blake3: hash_script_source(src),
            };
            asset.header.events = vec!["on_tick".into(), "on_dialogue".into()];
            asset
        };
        let rt = ScriptRuntime::from_assets(&[
            mk("core", "friendly_sandbox", fs_src),
            mk("sanctuary", "sebile_mind", sm_src),
        ])
        .expect("scripts compile");
        let elements = ElementTable::from_file_spec(ElementsFile {
            schema_version: 1,
            elements: vec![ElementDef {
                index: 0,
                symbol: "Bio".to_string(),
                name: "Biomass".to_string(),
                category: "Organic".to_string(),
                density_kg_m3: 950.0,
                melt_c: None,
                boil_or_ignite_c: Some(250.0),
                thermal_conductivity: 0.2,
                base_albedo_rgb: [0.36, 0.25, 0.16],
                metallic: 0.0,
                roughness: 0.8,
                subsurface: 0.4,
                luminescence: 0.0,
                thin_film_iridescence: 0.0,
                oxidizes: false,
                pyrolyzes_to: None,
            }],
        })
        .expect("elements");

        let mut sebile = test_actor("sebile_01", [0.0, 0.0, -3.0], "standing", vec![]);
        sebile.scripts = vec![
            ResolvedScriptAttachment {
                id: "core:friendly_sandbox".to_string(),
                params: BTreeMap::new(),
            },
            ResolvedScriptAttachment {
                id: "sanctuary:sebile_mind".to_string(),
                params: BTreeMap::new(),
            },
        ];
        let mut visitor = test_actor("visitor_01", [0.0, 0.0, -5.0], "grooving", vec![]);

        let mut world = oasis_sim::SimWorld {
            tick: 0,
            playing: true,
            seed: 1,
            rng: ChaCha8Rng::seed_from_u64(1),
            elements,
            plugins: Vec::new(),
            record_summaries: Vec::new(),
            cell: CellEnvironmentSnapshot {
                cell_editor_id: "sanctuary:cell_sanctuary_pool".to_string(),
                display_name: "Sanctuary".to_string(),
                interior: true,
                ambient_temp_k: 294.0,
                bounds_m: [14.0, 6.0, 14.0],
                water_pool: None,
                soundscape: None,
                location_grade: None,
                weather_profile: None,
            },
            entities: vec![sebile.clone(), visitor.clone()],
            lights: Vec::new(),
            colliders: Vec::new(),
            particles: ParticleSimulation::new(Vec::new()).unwrap(),
            substances: BTreeMap::new(),
            behavior_packages: BTreeMap::new(),
            behavior_actions: BTreeMap::new(),
            script_runtime: rt,
            shader_features: Vec::new(),
            events: Vec::new(),
            player_trail: VecDeque::new(),
            monster_recipes: BTreeMap::new(),
            monsters: BTreeMap::new(),
            wild_spawn_timer_s: 300.0,
            next_monster_uid: 0,
            player_hp: 100.0,
            player_max_hp: 100.0,
            player_hit_flash_s: 0.0,
            player_sp: 100.0,
            player_max_sp: 100.0,
            player_sp_regen_delay_s: 0.0,
            player_mp: 100.0,
            player_max_mp: 100.0,
            player_mp_regen_delay_s: 0.0,
            player_block_mitigation: 0.0,
            player_party: Vec::new(),
            door_warps: BTreeMap::new(),
            dialogue_topics: BTreeMap::new(),
            combat_actors: std::collections::BTreeSet::new(),
            world_flags: std::collections::BTreeSet::new(),
            completed_scenes: std::collections::BTreeSet::new(),
            visited_topics: std::collections::BTreeSet::new(),
            loaded_cells: BTreeMap::new(),
            quests: BTreeMap::new(),
            scenes: BTreeMap::new(),
            active_scene: None,
            foliage_patches: Vec::new(),
        };

        // Phase 1: visitor dances -> alert state with ObserveDancer & curious = true
        let mut pkg_rt = ActorPackageRuntime::default();
        pkg_rt.alert_elapsed_s = 0.5;
        let s1 = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("mind eval alert");
        assert_eq!(s1.state.as_deref(), Some("alert"));
        assert!(s1.step.curious);
        assert!(matches!(s1.step.procedure, PackageProcedure::ObserveDancer { .. }));

        // Phase 2: past alert_duration_s -> react state with JoinDance & special = true
        pkg_rt.alert_elapsed_s = 2.0;
        let s2 = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("mind eval react");
        assert_eq!(s2.state.as_deref(), Some("react"));
        assert!(s2.step.special);
        assert!(matches!(s2.step.procedure, PackageProcedure::JoinDance { .. }));

        // Phase 3: standing wet in cold water -> thought mentions cold wings & WarmAtBrazier wins
        visitor.posture = "standing".to_string();
        sebile.posture = "wading".to_string();
        sebile.material.wetness_ratio = 0.65;
        sebile.material.temperature_k = 307.2;
        world.entities = vec![sebile.clone(), visitor.clone()];
        let s3 = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            None,
            false,
            false,
            None,
            "on_tick",
        )
        .expect("mind eval cold wings");
        assert_eq!(s3.state.as_deref(), Some("react"));
        assert!(matches!(
            s3.step.procedure,
            PackageProcedure::WarmAtBrazier { .. }
        ));
        assert!(s3
            .thought
            .as_deref()
            .unwrap_or("")
            .contains("wings are cold"));

        // Phase 4: graceful dance wind-down when visitor stops dancing
        visitor.posture = "standing".to_string();
        sebile.posture = "standing".to_string();
        sebile.material.wetness_ratio = 0.0;
        sebile.material.temperature_k = 309.65;
        world.entities = vec![sebile.clone(), visitor.clone()];

        pkg_rt.alert_elapsed_s = 0.0;
        pkg_rt.dance_winddown_s = 1.6;
        let wd_dance = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("wind-down finish dance");
        assert_eq!(wd_dance.state.as_deref(), Some("react"));
        assert!(matches!(wd_dance.step.procedure, PackageProcedure::Dance { .. }));

        pkg_rt.dance_winddown_s = 0.4;
        let wd_settle = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("wind-down settle");
        assert_eq!(wd_settle.state.as_deref(), Some("idle"));
        assert!(matches!(wd_settle.step.procedure, PackageProcedure::Idle));

        pkg_rt.dance_winddown_s = 0.0;
        let wd_done = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("post wind-down");
        assert_ne!(wd_done.state.as_deref(), Some("react"));

        // Phase 5: Pool Slime nearby triggers combat state & defensive PulseField
        let mut slime = test_actor("slime_01", [0.0, 0.0, -1.5], "standing", vec![]);
        slime.kind = "Monster".to_string();
        world.monsters.insert(
            "slime_01".to_string(),
            oasis_sim::MonsterRuntime {
                recipe_id: "core:monster_pool_slime".to_string(),
                hp: 60.0,
                max_hp: 60.0,
                attack_damage: 8.0,
                dazed_remaining_s: 0.0,
                attack_cooldown_s: 0.0,
                hop_phase: 0.0,
                jump_attack_timer_s: 0.0,
                jump_attack_dir: [0.0, 0.0],
                jump_attack_hit_dealt: false,
                is_companion: false,
                companion_mode: oasis_sim::CompanionMode::Follow,
                sandbox_dwell_s: 0.0,
                sandbox_step: 0,
            },
        );
        world.entities.push(slime);
        let combat_eval = eval_actor_mind_script(
            &world,
            &sebile,
            &visitor,
            Some(&pkg_rt),
            false,
            false,
            None,
            "on_tick",
        )
        .expect("enemy combat eval");
        assert_eq!(combat_eval.state.as_deref(), Some("combat"));
        assert!(matches!(
            combat_eval.step.procedure,
            PackageProcedure::PulseField { .. }
        ));
        assert!(combat_eval
            .thought
            .as_deref()
            .unwrap_or("")
            .contains("pool slime"));
    }

    #[test]
    fn keyword_dialogue_navigation_and_battlefield_clearing() {
        use oasis_core::records::DialogueTopicRule;
        let topics = vec![
            DialogueTopicRule {
                id: "rumors".to_string(),
                keywords: vec!["rumor".to_string(), "news".to_string()],
                require_flags: vec![],
                exclude_flags: vec![],
                parent_topic: None,
                response: "Caravans speak of lights on the ridge.".to_string(),
                script: None,
                set_flags: vec!["heard_ridge_rumor".to_string()],
                trigger_scene: None,
            },
            DialogueTopicRule {
                id: "ridge_detail".to_string(),
                keywords: vec!["lights".to_string(), "ridge".to_string()],
                require_flags: vec!["heard_ridge_rumor".to_string()],
                exclude_flags: vec![],
                parent_topic: Some("rumors".to_string()),
                response: "Take the north gate if you mean to investigate.".to_string(),
                script: None,
                set_flags: vec![],
                trigger_scene: Some("core:scene_north_gate".to_string()),
            },
        ];
        let mut flags = std::collections::BTreeSet::new();
        let m1 = match_dialogue_keyword_topic("Heard any rumors today?", &topics, None, &flags)
            .expect("should match rumors");
        assert_eq!(m1.id, "rumors");
        flags.insert("heard_ridge_rumor".to_string());
        let m2 = match_dialogue_keyword_topic("Tell me about those lights", &topics, Some("rumors"), &flags)
            .expect("should navigate into child topic");
        assert_eq!(m2.id, "ridge_detail");

        let bystander = test_actor("bystander_01", [1.0, 0.0, 0.0], "standing", vec![]);
        let mut fighter = test_actor("fighter_01", [0.0, 0.0, 0.0], "combat_ready", vec![]);
        fighter.active_package_id = Some("in_combat".to_string());
        let entities = vec![bystander.clone(), fighter.clone()];
        assert!(eval_condition(
            &PackageCondition::NearbyCombatWithinM { meters: 5.0, value: true },
            &bystander,
            &bystander,
            &entities,
            false,
            false,
        ));
        let retreat = compute_clear_battlefield_target(bystander.position, &entities, 6.0)
            .expect("retreat vector away from combat");
        assert!(retreat[0] >= 7.0, "expected x >= 7.0, got {retreat:?}");
    }
}
