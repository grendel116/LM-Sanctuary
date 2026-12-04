use oasis_core::records::{ActivatorKind, MindController, PackageCondition, PackageProcedure};
use oasis_core::skeleton::quat_rotate_vec3;
use oasis_sim::{pick_roam_point, ActorIntent, BehaviorPackageDef, SimEntity, SimWorld};
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone)]
pub struct ActiveSpeechBubble {
    pub actor_ref_id: String,
    pub speaker_name: String,
    pub speech: String,
    pub accent_rgb: [f32; 3],
    pub ttl_s: f32,
    pub max_ttl_s: f32,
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
    pub package_elapsed_s: f32,
    pub slm_timer_s: f32,
    pub sandbox_timer_s: f32,
    pub sandbox_cursor: usize,
    pub in_flight: bool,
    pub beckon_remaining_s: f32,
    pub beckon_retarget_s: f32,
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
    pub dialogue: DialogueUiState,
    pub next_req_seq: u64,
    pub pending_results: Arc<Mutex<Vec<SlmDecisionResult>>>,
}

impl Default for BehaviorSystem {
    fn default() -> Self {
        Self {
            actors: BTreeMap::new(),
            bubbles: BTreeMap::new(),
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
    in_dialogue: bool,
    player_weapon_drawn: bool,
) -> bool {
    let dist = dist_xz(actor.position, player.position);
    match cond {
        PackageCondition::InDialogue { value } => in_dialogue == *value,
        PackageCondition::PlayerDistanceMaxM { meters } => dist <= *meters,
        PackageCondition::PlayerDistanceMinM { meters } => dist >= *meters,
        PackageCondition::PlayerPosturePrefix { prefix } => player.posture.starts_with(prefix),
        PackageCondition::ActorTempBelowK { temp_k } => actor.material.temperature_k < *temp_k,
        PackageCondition::ActorTempAboveK { temp_k } => actor.material.temperature_k > *temp_k,
        PackageCondition::ActorWetnessAbove { ratio } => actor.material.wetness_ratio > *ratio,
        PackageCondition::PlayerWeaponDrawn { value } => player_weapon_drawn == *value,
    }
}

pub fn select_active_package<'a>(
    actor: &SimEntity,
    player: &SimEntity,
    packages_by_id: &'a BTreeMap<String, BehaviorPackageDef>,
    in_dialogue: bool,
    player_weapon_drawn: bool,
) -> Option<&'a BehaviorPackageDef> {
    for pkg_id in &actor.packages {
        let Some(pkg) = packages_by_id.get(pkg_id) else {
            continue;
        };
        if pkg
            .conditions
            .iter()
            .all(|c| eval_condition(c, actor, player, in_dialogue, player_weapon_drawn))
        {
            return Some(pkg);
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

fn find_nearest_brazier(entities: &[SimEntity], from_pos: [f32; 3], max_dist: f32) -> Option<[f32; 3]> {
    entities
        .iter()
        .filter(|e| e.kind == "Light" && e.material.temperature_k > 420.0)
        .filter_map(|e| {
            let d = dist_xz(from_pos, e.position);
            if d <= max_dist {
                Some((d, e.position))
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
    sink: Arc<Mutex<Vec<SlmDecisionResult>>>,
) {
    thread::spawn(move || {
        let push_err = |msg: String| {
            if let Ok(mut guard) = sink.lock() {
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
                if let Ok(mut guard) = sink.lock() {
                    guard.push(SlmDecisionResult {
                        req_seq,
                        is_dialogue_turn,
                        actor_ref_id,
                        speaker,
                        accent_rgb: accent,
                        action,
                        speech,
                        offline_notice,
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
    }

    pub fn submit_player_message(&mut self, world: &SimWorld, sanctuary_url: &str) {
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
        let pkg = if is_dialogue_turn {
            player
                .and_then(|pl| {
                    select_active_package(actor, pl, &world.behavior_packages, true, false)
                })
                .or_else(|| {
                    actor
                        .active_package_id
                        .as_ref()
                        .and_then(|id| world.behavior_packages.get(id))
                })
        } else {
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
        let (pkg_id, goal, allowed, card_id, inline_persona) = match pkg {
            Some(p) => match &p.slm_brain {
                Some(b) if b.enabled => (
                    p.editor_id.clone(),
                    b.goal_directive.clone(),
                    if b.allowed_actions.is_empty() {
                        vec!["stay".to_string()]
                    } else {
                        b.allowed_actions.clone()
                    },
                    b.card_id.clone().or_else(|| actor.program_id.clone()),
                    b.inline_persona.clone(),
                ),
                _ => return,
            },
            None => (
                "dialogue".to_string(),
                "Respond warmly and in character.".to_string(),
                vec!["stay".to_string(), "pulse_wings".to_string()],
                actor.program_id.clone(),
                None,
            ),
        };

        let player = world.entities.iter().find(|e| e.ref_id == "visitor_01");
        let perception = serde_json::json!({
            "actor_posture": actor.posture,
            "actor_temp_k": (actor.material.temperature_k * 10.0).round() / 10.0,
            "actor_wetness": (actor.material.wetness_ratio * 100.0).round() / 100.0,
            "visitor_posture": player.map(|p| p.posture.as_str()).unwrap_or("standing"),
            "visitor_dist_m": player.map(|p| (dist_xz(actor.position, p.position) * 10.0).round() / 10.0).unwrap_or(0.0),
        });
        let payload = serde_json::json!({
            "actor_id": actor_ref_id,
            "card_id": card_id,
            "inline_persona": inline_persona,
            "package_id": pkg_id,
            "goal_directive": goal,
            "allowed_actions": allowed,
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
            parse_hex_rgb(actor.accent_hex.as_deref(), [0.659, 0.333, 0.969]),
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
            if !res.speech.is_empty() {
                let text_len = res.speech.len();
                let ttl = (5.0 + text_len as f32 * 0.055).clamp(6.0, 12.5);
                self.bubbles.insert(
                    res.actor_ref_id.clone(),
                    ActiveSpeechBubble {
                        actor_ref_id: res.actor_ref_id.clone(),
                        speaker_name: res.speaker.clone(),
                        speech: res.speech.clone(),
                        accent_rgb: res.accent_rgb,
                        ttl_s: ttl,
                        max_ttl_s: ttl,
                    },
                );
            }
            apply_slm_action(world, &res.actor_ref_id, &res.action);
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
                    && !e.packages.is_empty()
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
            let Some(pkg) = select_active_package(
                &actor,
                &player,
                &world.behavior_packages,
                in_dialogue,
                player_weapon_drawn,
            )
            .cloned() else {
                continue;
            };

            let (changed, should_trigger_slm, sandbox_step) = {
                let rt = self.actors.entry(actor_id.clone()).or_default();
                let changed = rt.active_package_id.as_deref() != Some(pkg.editor_id.as_str());
                if changed {
                    rt.active_package_id = Some(pkg.editor_id.clone());
                    rt.package_elapsed_s = 0.0;
                    rt.slm_timer_s = 0.0;
                    rt.sandbox_timer_s = 0.0;
                } else {
                    rt.package_elapsed_s += dt;
                    rt.slm_timer_s += dt;
                    rt.sandbox_timer_s += dt;
                }
                let brain_trigger = if let Some(b) = &pkg.slm_brain {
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
                if let PackageProcedure::Sandbox { dwell_s, .. } = &pkg.procedure {
                    if !changed && rt.sandbox_timer_s >= *dwell_s {
                        rt.sandbox_timer_s = 0.0;
                        sb_idx = Some(rt.sandbox_cursor);
                        rt.sandbox_cursor = rt.sandbox_cursor.wrapping_add(1);
                    }
                }
                (changed, brain_trigger, sb_idx)
            };

            if let Some(ent) = world.entities.iter_mut().find(|e| e.ref_id == actor_id) {
                ent.active_package_id = Some(pkg.editor_id.clone());
            }

            execute_package_procedure(
                world,
                &actor,
                &player,
                &pkg.procedure,
                changed,
                sandbox_step,
            );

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
) {
    match proc {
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
            if changed && actor.move_target.is_none() {
                if let Some(bpos) = find_nearest_brazier(&world.entities, actor.position, *max_dist_m) {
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
        PackageProcedure::Sandbox {
            radius_m,
            preferred_refs,
            ..
        } => {
            if let Some(cursor) = sandbox_step {
                if actor.move_target.is_none() {
                    if cursor % 2 == 0 {
                        if let Some((target, _yaw)) = pick_roam_point(
                            &world.cell,
                            &world.entities,
                            &actor.ref_id,
                            actor.position,
                            *radius_m,
                            cursor / 2,
                        ) {
                            let _ = world.apply_intent(
                                &actor.ref_id,
                                ActorIntent::MoveTo { target, run: false },
                            );
                        }
                    } else if !preferred_refs.is_empty() {
                        let host = &preferred_refs[(cursor / 2) % preferred_refs.len()];
                        if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                            &world.entities,
                            &actor.ref_id,
                            actor.position,
                            18.0,
                            Some(host.as_str()),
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
                        }
                    }
                }
            }
        }
    }
}

pub fn apply_slm_action(world: &mut SimWorld, actor_ref_id: &str, action: &str) {
    let Some(actor) = world.entities.iter().find(|e| e.ref_id == actor_ref_id).cloned() else {
        return;
    };
    let player_pos = world
        .entities
        .iter()
        .find(|e| e.ref_id == "visitor_01")
        .map(|p| p.position)
        .unwrap_or(actor.position);

    match action {
        "sit_lounge" => {
            if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                &world.entities,
                actor_ref_id,
                actor.position,
                18.0,
                Some("lounge_north"),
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
        "sit_poolside" => {
            if let Some((seat_pos, yaw, posture)) = find_unoccupied_seat(
                &world.entities,
                actor_ref_id,
                actor.position,
                18.0,
                Some("pool_rim_01"),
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
        "sit_near_player" => {
            if let Some((seat_pos, yaw, posture)) =
                find_unoccupied_seat(&world.entities, actor_ref_id, player_pos, 6.5, None, None)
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
        "warm_at_brazier" => {
            if let Some(bpos) = find_nearest_brazier(&world.entities, actor.position, 14.0) {
                let _ = world.apply_intent(actor_ref_id, ActorIntent::WarmAt { target: bpos });
            }
        }
        "wade_in_pool" => {
            let _ = world.apply_intent(actor_ref_id, ActorIntent::WadeInPool);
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
        "come_to_player" => {
            let _ = world.apply_intent(
                actor_ref_id,
                ActorIntent::ApproachActor {
                    target_id: "visitor_01".to_string(),
                    run: true,
                },
            );
        }
        "pulse_wings" => {
            let _ = world.apply_intent(actor_ref_id, ActorIntent::PulseField { intensity: 2.6 });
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
}

#[cfg(test)]
mod tests {
    use super::*;
    use oasis_core::form_id::FormId;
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
            body_preset: None,
            body_weight: 0.5,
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
            material: test_mat(),
        }
    }

    #[test]
    fn behavior_package_priority_stack_selects_dialogue_companion_warm_and_sandbox() {
        let pkg_list = vec![
            "sanctuary:pkg_sebile_dialogue".to_string(),
            "sanctuary:pkg_sebile_companion_sit".to_string(),
            "sanctuary:pkg_sebile_warm_up".to_string(),
            "sanctuary:pkg_sebile_poolside_sandbox".to_string(),
        ];
        let pkgs: BTreeMap<String, BehaviorPackageDef> = vec![
            (
                "sanctuary:pkg_sebile_dialogue".to_string(),
                BehaviorPackageDef {
                    editor_id: "sanctuary:pkg_sebile_dialogue".to_string(),
                    display_name: "Converse".to_string(),
                    conditions: vec![PackageCondition::InDialogue { value: true }],
                    procedure: PackageProcedure::DialogueConverse,
                    slm_brain: None,
                },
            ),
            (
                "sanctuary:pkg_sebile_companion_sit".to_string(),
                BehaviorPackageDef {
                    editor_id: "sanctuary:pkg_sebile_companion_sit".to_string(),
                    display_name: "Companion Sit".to_string(),
                    conditions: vec![
                        PackageCondition::PlayerPosturePrefix {
                            prefix: "sitting".to_string(),
                        },
                        PackageCondition::PlayerDistanceMaxM { meters: 6.5 },
                    ],
                    procedure: PackageProcedure::CompanionSitNearPlayer { max_dist_m: 6.5 },
                    slm_brain: None,
                },
            ),
            (
                "sanctuary:pkg_sebile_warm_up".to_string(),
                BehaviorPackageDef {
                    editor_id: "sanctuary:pkg_sebile_warm_up".to_string(),
                    display_name: "Warm Up".to_string(),
                    conditions: vec![PackageCondition::ActorTempBelowK { temp_k: 306.8 }],
                    procedure: PackageProcedure::WarmAtBrazier { max_dist_m: 8.0 },
                    slm_brain: None,
                },
            ),
            (
                "sanctuary:pkg_sebile_poolside_sandbox".to_string(),
                BehaviorPackageDef {
                    editor_id: "sanctuary:pkg_sebile_poolside_sandbox".to_string(),
                    display_name: "Sandbox".to_string(),
                    conditions: vec![],
                    procedure: PackageProcedure::Sandbox {
                        radius_m: 6.0,
                        dwell_s: 22.0,
                        preferred_refs: vec!["pool_rim_01".to_string()],
                    },
                    slm_brain: None,
                },
            ),
        ]
        .into_iter()
        .collect();

        let mut sebile = test_actor("sebile_01", [0.0, 0.0, -3.16], "sitting_poolside", pkg_list);
        let mut visitor = test_actor("visitor_01", [0.0, 0.0, -4.5], "standing", vec![]);

        // 1. Default warm + standing visitor -> Sandbox
        let p1 = select_active_package(&sebile, &visitor, &pkgs, false, false).unwrap();
        assert_eq!(p1.editor_id, "sanctuary:pkg_sebile_poolside_sandbox");

        // 2. Chilled Sebile -> Warm Up
        sebile.material.temperature_k = 305.0;
        let p2 = select_active_package(&sebile, &visitor, &pkgs, false, false).unwrap();
        assert_eq!(p2.editor_id, "sanctuary:pkg_sebile_warm_up");

        // 3. Visitor sits nearby -> Companion Sit outprioritizes Warm Up
        visitor.posture = "sitting_lounge".to_string();
        let p3 = select_active_package(&sebile, &visitor, &pkgs, false, false).unwrap();
        assert_eq!(p3.editor_id, "sanctuary:pkg_sebile_companion_sit");

        // 4. Dialogue active -> Dialogue Converse outprioritizes everything
        let p4 = select_active_package(&sebile, &visitor, &pkgs, true, false).unwrap();
        assert_eq!(p4.editor_id, "sanctuary:pkg_sebile_dialogue");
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
}
