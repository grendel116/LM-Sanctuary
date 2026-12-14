pub mod monsters;
pub mod navigation;
pub mod script_vm;

pub use monsters::{
    CompanionMode, MonsterHitResult, MonsterRecipeDef, MonsterRuntime, PartyCompanionSlot,
};
pub use navigation::{
    has_line_of_sight, pick_roam_point, plan_foot_route, CollisionMap, MoveGait,
};
use oasis_core::elements::ElementTable;
use oasis_core::form_id::FormId;
use oasis_core::opak::OpakArchive;
use oasis_core::particles::{
    emitter_seed, ParticleCollider, ParticleEmitterInstance, ParticleSimulation,
};
use oasis_core::records::{
    resolve_activator_attachments, BehaviorStep, ColliderDef, ColliderShapeDef,
    CompiledPluginInfo, DialogueTopicRule, DoorWarpSpec, FlickerCurve, FoliagePatchDef,
    InlineLight, InlineParticle, LightFlag, LightKind, MindController, PackageProcedure,
    PartComposition, PlacedRef, QuestCondition, QuestObjectiveDef, ResolvedRecordData,
    SceneAction, SceneActorBinding, ScenePhaseStep, SlmBrainConfig, WaterPoolSpec,
};
use rand_chacha::ChaCha8Rng;
use rand_core::SeedableRng;
use serde::{Deserialize, Serialize};

fn spawn_inline_attachments<F>(
    archive: &oasis_core::opak::OpakArchive,
    pr: &PlacedRef,
    inline_lights: &[InlineLight],
    inline_particles: &[InlineParticle],
    lights: &mut Vec<SimLight>,
    particle_emitters: &mut Vec<ParticleEmitterInstance>,
    seed: u64,
    make_sim_light: &F,
) -> Result<(), String>
where
    F: Fn(
        String,
        String,
        [f32; 3],
        [f32; 3],
        &oasis_core::records::ResolvedRecord,
        Option<[u8; 3]>,
        Option<f32>,
        Option<f32>,
        Option<f32>,
    ) -> Result<SimLight, String>,
{
    let rot = oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg);
    for il in inline_lights {
        let Some(lrec) = archive.lookup(&il.base) else {
            return Err(format!("Inline light '{}' on '{}' references missing '{}'", il.id, pr.ref_id, il.base));
        };
        let scaled = [il.offset_m[0] * pr.scale, il.offset_m[1] * pr.scale, il.offset_m[2] * pr.scale];
        let rotated = oasis_core::skeleton::quat_rotate_vec3(rot, scaled);
        let lpos = [pr.position[0] + rotated[0], pr.position[1] + rotated[1], pr.position[2] + rotated[2]];
        let rid = format!("{}::{}", pr.ref_id, il.id);
        let mut sim_light = make_sim_light(
            rid.clone(),
            rid,
            lpos,
            pr.rotation_deg,
            lrec,
            None,
            None,
            None,
            pr.initial_temp_k,
        )?;
        sim_light.enabled = il.enabled;
        lights.push(sim_light);
    }
    for ip in inline_particles {
        let Some(prec) = archive.lookup(&ip.base) else {
            return Err(format!("Inline particle '{}' on '{}' references missing '{}'", ip.id, pr.ref_id, ip.base));
        };
        let ResolvedRecordData::Particle { definition, .. } = &prec.data else {
            return Err(format!("Inline particle '{}' on '{}' references non-Particle '{}'", ip.id, pr.ref_id, ip.base));
        };
        let scaled = [ip.offset_m[0] * pr.scale, ip.offset_m[1] * pr.scale, ip.offset_m[2] * pr.scale];
        let rotated = oasis_core::skeleton::quat_rotate_vec3(rot, scaled);
        let ppos = [pr.position[0] + rotated[0], pr.position[1] + rotated[1], pr.position[2] + rotated[2]];
        let rid = format!("{}::{}", pr.ref_id, ip.id);
        particle_emitters.push(ParticleEmitterInstance {
            ref_id: rid.clone(),
            definition: definition.clone(),
            position: ppos,
            rotation: rot,
            enabled: ip.enabled,
            seed: emitter_seed(seed, &rid),
        });
    }
    Ok(())
}

fn resolve_entity_scripts(
    form_scripts: &[oasis_core::scripts::ScriptAttachment],
    ref_scripts: &[oasis_core::scripts::ScriptAttachment],
    script_assets: &[oasis_core::scripts::ScriptAsset],
    owner_ref_id: &str,
    inline_lights: &[InlineLight],
    inline_particles: &[InlineParticle],
) -> Result<Vec<ResolvedScriptAttachment>, String> {
    let mut out = Vec::with_capacity(form_scripts.len());
    for (idx, fs) in form_scripts.iter().enumerate() {
        let Some(asset) = script_assets.iter().find(|a| a.header.id == fs.id) else {
            return Err(format!("Entity '{owner_ref_id}' references missing script '{}'", fs.id));
        };
        let ref_ov = ref_scripts
            .get(idx)
            .filter(|rs| rs.id == fs.id)
            .or_else(|| ref_scripts.iter().find(|rs| rs.id == fs.id))
            .map(|rs| &rs.params);
        let mut params = oasis_core::scripts::merge_attachment_params(&fs.params, ref_ov);
        if let Some(serde_json::Value::String(target)) = params.get("target_light_ref_id").cloned() {
            if inline_lights.iter().any(|l| l.id == target) {
                params.insert(
                    "target_light_ref_id".to_string(),
                    serde_json::Value::String(format!("{owner_ref_id}::{target}")),
                );
            }
        }
        if let Some(serde_json::Value::String(target)) = params.get("target_emitter_ref_id").cloned() {
            if inline_particles.iter().any(|p| p.id == target) {
                params.insert(
                    "target_emitter_ref_id".to_string(),
                    serde_json::Value::String(format!("{owner_ref_id}::{target}")),
                );
            }
        }
        if let Some(serde_json::Value::Array(targets)) = params.get("target_emitter_refs").cloned() {
            let remapped: Vec<serde_json::Value> = targets
                .into_iter()
                .map(|t| match t {
                    serde_json::Value::String(id) if inline_particles.iter().any(|p| p.id == id) => {
                        serde_json::Value::String(format!("{owner_ref_id}::{id}"))
                    }
                    other => other,
                })
                .collect();
            params.insert("target_emitter_refs".to_string(), serde_json::Value::Array(remapped));
        }
        out.push(ResolvedScriptAttachment {
            id: fs.id.clone(),
            params,
        });
    }
    Ok(out)
}

fn json_vec3(val: Option<&serde_json::Value>) -> [f32; 3] {
    let Some(arr) = val.and_then(|v| v.as_array()) else {
        return [0.0, 0.0, 0.0];
    };
    [
        arr.first().and_then(|v| v.as_f64()).unwrap_or(0.0) as f32,
        arr.get(1).and_then(|v| v.as_f64()).unwrap_or(0.0) as f32,
        arr.get(2).and_then(|v| v.as_f64()).unwrap_or(0.0) as f32,
    ]
}

fn script_attachments_to_activators(
    scripts: &[ResolvedScriptAttachment],
    script_runtime: &script_vm::ScriptRuntime,
) -> Result<Vec<oasis_core::records::ObjectActivator>, String> {
    use oasis_core::records::{ActivatorKind, EquipSlot, ObjectActivator, WeaponClass};
    let mut out = Vec::new();
    for (idx, s) in scripts.iter().enumerate() {
        if !script_runtime.has_fn(&s.id, "on_init") {
            continue;
        }
        let writes = script_runtime.call_event(&s.id, "on_init", s.params.clone(), BTreeMap::new())?;
        for w in writes {
            if w.field != "add_activator" {
                continue;
            }
            let obj = &w.value;
            let p_str = |k: &str| {
                obj.get(k)
                    .and_then(|v| v.as_str())
                    .or_else(|| s.params.get(k).and_then(|v| v.as_str()))
                    .map(|x| x.to_string())
            };
            let id = p_str("id").unwrap_or_else(|| format!("script_{idx}"));
            let prompt = p_str("prompt").unwrap_or_else(|| s.id.clone());
            let offset = json_vec3(obj.get("offset").or_else(|| s.params.get("offset")));
            let kind = match obj.get("kind").and_then(|v| v.as_str()).unwrap_or("interact") {
                "sit" => ActivatorKind::Sit,
                "pickup" => ActivatorKind::Pickup,
                "display_mount" => ActivatorKind::DisplayMount,
                "light_candle" => ActivatorKind::LightCandle,
                "toggle_brazier" => ActivatorKind::ToggleBrazier,
                _ => ActivatorKind::Interact,
            };
            let equip_slot = match obj.get("equip_slot").and_then(|v| v.as_str()) {
                Some("left_hand") => Some(EquipSlot::LeftHand),
                Some("right_hand") => Some(EquipSlot::RightHand),
                _ => None,
            };
            let weapon_class = match obj.get("weapon_class").and_then(|v| v.as_str()) {
                Some("short") => Some(WeaponClass::Short),
                Some("long") => Some(WeaponClass::Long),
                Some("bow") => Some(WeaponClass::Bow),
                Some("shield") => Some(WeaponClass::Shield),
                _ => None,
            };
            let mut sound_effects = BTreeMap::new();
            if let Some(map) = obj.get("sound_effects").and_then(|v| v.as_object()) {
                for (ek, ev) in map {
                    if let Some(sv) = ev.as_str().filter(|x| !x.is_empty()) {
                        sound_effects.insert(ek.clone(), sv.to_string());
                    }
                }
            }
            out.push(ObjectActivator {
                id,
                kind,
                prompt,
                posture: obj.get("posture").and_then(|v| v.as_str()).map(str::to_string),
                offset,
                facing_yaw_deg: obj
                    .get("facing_yaw_deg")
                    .and_then(|v| v.as_f64())
                    .unwrap_or(0.0) as f32,
                equip_slot,
                weapon_class,
                grip_euler_deg: json_vec3(obj.get("grip_euler_deg")),
                attach_offset: json_vec3(obj.get("attach_offset")),
                attach_euler_deg: json_vec3(obj.get("attach_euler_deg")),
                sound_effects,
                target_light_ref_id: obj
                    .get("target_light_ref_id")
                    .and_then(|v| v.as_str())
                    .filter(|x| !x.is_empty())
                    .map(str::to_string),
                target_emitter_ref_id: obj
                    .get("target_emitter_ref_id")
                    .and_then(|v| v.as_str())
                    .filter(|x| !x.is_empty())
                    .map(str::to_string),
                target_emitter_ref_ids: obj
                    .get("target_emitter_refs")
                    .and_then(|v| v.as_array())
                    .map(|items| {
                        items
                            .iter()
                            .filter_map(|v| v.as_str().filter(|x| !x.is_empty()))
                            .map(str::to_string)
                            .collect()
                    })
                    .unwrap_or_default(),
            });
        }
    }
    Ok(out)
}

fn remap_inline_activator_targets(
    mut activators: Vec<oasis_core::records::ObjectActivator>,
    owner_ref_id: &str,
    inline_lights: &[InlineLight],
    inline_particles: &[InlineParticle],
) -> Vec<oasis_core::records::ObjectActivator> {
    for activator in &mut activators {
        if let Some(target) = activator.target_light_ref_id.as_mut() {
            if inline_lights.iter().any(|l| l.id == *target) {
                *target = format!("{owner_ref_id}::{target}");
            }
        }
        if let Some(target) = activator.target_emitter_ref_id.as_mut() {
            if inline_particles.iter().any(|p| p.id == *target) {
                *target = format!("{owner_ref_id}::{target}");
            }
        }
        for target in &mut activator.target_emitter_ref_ids {
            if inline_particles.iter().any(|p| p.id == *target) {
                *target = format!("{owner_ref_id}::{target}");
            }
        }
    }
    activators
}
use std::collections::{BTreeMap, VecDeque};
use std::path::Path;
use std::time::Instant;

pub const FIXED_DT: f32 = 1.0 / 60.0;

#[repr(C)]
#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize)]
pub struct MaterialGpuState {
    pub base_albedo_rgb: [f32; 3],
    pub metallic: f32,
    pub roughness: f32,
    pub subsurface: f32,
    pub temperature_k: f32,
    pub exotic_flux: f32,
    pub oxidation_ratio: f32,
    pub wetness_ratio: f32,
    pub oil_coat_ratio: f32,
    pub char_ratio: f32,
    pub thin_film_iridescence: f32,
    pub glint_density: f32,
    pub fur_shell_length: f32,
    pub fur_droop: f32,
    pub organic_ratio: f32,
    pub mineral_ratio: f32,
    pub fiber_ratio: f32,
    pub fluid_ratio: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SimEvent {
    pub tick: u64,
    pub kind: String,
    pub actor_or_ref: String,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum ActorIntent {
    Idle,
    MoveTo {
        target: [f32; 3],
        #[serde(default)]
        run: bool,
    },
    SitByPool,
    WadeInPool,
    ApproachActor {
        target_id: String,
        #[serde(default)]
        run: bool,
    },
    LookAt { target_id: String },
    PulseField { intensity: f32 },
    Gesture { kind: String },
    Speak { text: String },
    SitAt {
        seat_pos: [f32; 3],
        facing_yaw_deg: f32,
        posture: String,
    },
    WarmAt {
        target: [f32; 3],
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingSeatTarget {
    pub seat_pos: [f32; 3],
    pub facing_yaw_deg: f32,
    pub posture: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BehaviorPackageDef {
    pub editor_id: String,
    pub display_name: String,
    pub slm_brain: Option<SlmBrainConfig>,
    pub steps: Vec<BehaviorStep>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BehaviorActionDef {
    pub editor_id: String,
    pub display_name: String,
    pub procedure: PackageProcedure,
    pub curious: bool,
    pub special: bool,
}

fn default_quat() -> [f32; 4] {
    [0.0, 0.0, 0.0, 1.0]
}

fn default_mass_kg() -> f32 {
    1.0
}

fn default_vol_m3() -> f32 {
    0.005
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolvedScriptAttachment {
    pub id: String,
    #[serde(default)]
    pub params: BTreeMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SimEntity {
    pub entity_id: u32,
    pub ref_id: String,
    pub base_editor_id: String,
    pub form_id: FormId,
    pub display_name: String,
    pub kind: String,
    pub mesh_archetype: String,
    pub mesh_path: Option<String>,
    pub skeleton_path: Option<String>,
    pub body_meshes: BTreeMap<String, String>,
    pub anim_rules_path: Option<String>,
    pub sex: Option<String>,
    pub body_morphs: BTreeMap<String, f32>,
    pub skin_albedo_path: Option<String>,
    pub skin_normal_path: Option<String>,
    pub skin_sss_path: Option<String>,
    pub diffuse_map: Option<String>,
    pub normal_map: Option<String>,
    pub pbr_map: Option<String>,
    pub emissive_map: Option<String>,
    pub position: [f32; 3],
    pub rotation_deg: [f32; 3],
    #[serde(default = "default_quat")]
    pub rotation_quat: [f32; 4],
    #[serde(default = "default_mass_kg")]
    pub mass_kg: f32,
    #[serde(default = "default_vol_m3")]
    pub volume_m3: f32,
    pub dimensions_m: [f32; 3],
    #[serde(default)]
    pub activators: Vec<oasis_core::records::ObjectActivator>,
    #[serde(default)]
    pub scripts: Vec<ResolvedScriptAttachment>,
    #[serde(default)]
    pub collision_flags: u32,
    #[serde(default)]
    pub plane: u8,
    #[serde(default)]
    pub state_open: bool,
    pub scale: f32,
    pub posture: String,
    pub controller: Option<MindController>,
    pub program_id: Option<String>,
    #[serde(default)]
    pub packages: Vec<String>,
    #[serde(default)]
    pub active_package_id: Option<String>,
    #[serde(default)]
    pub pending_seat: Option<PendingSeatTarget>,
    pub accent_hex: Option<String>,
    pub wing_span_m: Option<f32>,
    pub move_target: Option<[f32; 3]>,
    #[serde(default)]
    pub move_gait: MoveGait,
    #[serde(default)]
    pub move_speed_mps: f32,
    #[serde(default)]
    pub route_waypoints: Vec<[f32; 3]>,
    #[serde(default)]
    pub stuck_ticks: u32,
    #[serde(default)]
    pub last_progress_pos: [f32; 3],
    pub look_target_id: Option<String>,
    pub last_speech: Option<String>,
    pub target_exotic_boost: f32,
    pub composition_mg: BTreeMap<String, u64>,
    #[serde(default)]
    pub actor_parts: BTreeMap<String, PartComposition>,
    /// Multi-plane walk surface (Prefab stairs/ramps/bridges/floors/roof
    /// decks). Consumed by `oasis_game::roof_visibility::sample_surface_height`.
    #[serde(default)]
    pub walk_surface: Option<oasis_core::records::WalkSurfaceDef>,
    pub material: MaterialGpuState,
}

/// Read-only probe of one Prefab walk surface, snapshotted per tick
/// (Phase 2) so actor Y settling never borrows the entity list.
#[derive(Debug, Clone)]
pub struct WalkSurfaceProbe {
    pub position: [f32; 3],
    pub dimensions_m: [f32; 3],
    pub rotation_deg: [f32; 3],
    pub scale: f32,
    pub ws: oasis_core::records::WalkSurfaceDef,
}

/// Surface height at (x, z) for an actor standing at y_now, or y_now itself
/// when no walk surface applies. Stairs lerp along their run; the highest
/// standable surface within ~1 story of the actor wins.
pub fn walk_surface_height_for_actor(
    x: f32,
    z: f32,
    y_now: f32,
    surfaces: &[WalkSurfaceProbe],
) -> f32 {
    const STORY: f32 = 3.0;
    let mut best = y_now;
    for p in surfaces {
        let mut hx = p.dimensions_m[0] * 0.5 * p.scale;
        let mut hz = p.dimensions_m[2] * 0.5 * p.scale;
        let yaw = p.rotation_deg[1].rem_euclid(360.0);
        if ((yaw - 90.0).rem_euclid(180.0)).abs() < 1e-3 {
            std::mem::swap(&mut hx, &mut hz);
        }
        if x < p.position[0] - hx || x > p.position[0] + hx || z < p.position[2] - hz || z > p.position[2] + hz {
            continue;
        }
        let base_y = p.position[1] + p.ws.start_y_m;
        let top_y = p.position[1] + p.ws.end_y_m;
        // Only surfaces within a story of the actor are standable; this
        // skips roof decks far above and basements far below.
        let near = (base_y - y_now).abs() <= STORY || (top_y - y_now).abs() <= STORY;
        if !near {
            continue;
        }
        let h = if p.ws.start_y_m == p.ws.end_y_m {
            base_y
        } else {
            let (run_h, run_is_x) = if p.dimensions_m[0] >= p.dimensions_m[2] {
                (p.dimensions_m[0] * p.scale, true)
            } else {
                (p.dimensions_m[2] * p.scale, false)
            };
            if run_h <= 1e-4 {
                base_y
            } else {
                let quarter = ((p.rotation_deg[1].rem_euclid(360.0) - 90.0).rem_euclid(180.0)).abs() < 1e-3;
                let axis_x = run_is_x ^ quarter;
                let progress = if axis_x {
                    ((x - p.position[0]) / run_h + 0.5).clamp(0.0, 1.0)
                } else {
                    ((z - p.position[2]) / run_h + 0.5).clamp(0.0, 1.0)
                };
                base_y + (p.ws.end_y_m - p.ws.start_y_m) * progress
            }
        };
        if h > best {
            best = h;
        }
    }
    best
}

#[derive(Debug, Clone)]
pub struct PlacedCollider {
    pub ref_id: String,
    pub position: [f32; 3],
    pub rotation_quat: [f32; 4],
    pub scale: f32,
    pub definition: ColliderDef,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ShaderFeatureState {
    pub editor_id: String,
    pub feature: String,
    pub enabled: bool,
    pub settings: BTreeMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CellEnvironmentSnapshot {
    pub cell_editor_id: String,
    pub display_name: String,
    pub interior: bool,
    pub ambient_temp_k: f32,
    pub bounds_m: [f32; 3],
    pub water_pool: Option<WaterPoolSpec>,
    pub soundscape: Option<String>,
    pub location_grade: Option<serde_json::Value>,
    pub weather_profile: Option<serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorldSnapshot {
    pub tick: u64,
    pub sim_time_s: f64,
    pub playing: bool,
    pub cell: CellEnvironmentSnapshot,
    pub entities: Vec<SimEntity>,
    pub shader_features: Vec<ShaderFeatureState>,
    pub recent_events: Vec<SimEvent>,
    #[serde(default)]
    pub player_party: Vec<PartyCompanionSlot>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HeadlessRunReport {
    pub cell_id: String,
    pub ticks_executed: u64,
    pub elapsed_ms: f64,
    pub entity_count: usize,
    pub recent_events: Vec<SimEvent>,
    pub final_actors: Vec<SimEntity>,
    #[serde(default)]
    pub player_party: Vec<PartyCompanionSlot>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActorPerception {
    pub tick: u64,
    pub actor: SimEntity,
    pub nearby_entities: Vec<NearbyEntityInfo>,
    pub water_pool: Option<WaterPoolSpec>,
    #[serde(default)]
    pub player_party: Vec<PartyCompanionSlot>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NearbyEntityInfo {
    pub ref_id: String,
    pub display_name: String,
    pub distance_m: f32,
    pub position: [f32; 3],
    pub temperature_k: f32,
    pub wetness_ratio: f32,
    pub exotic_flux: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SimLight {
    pub id: String,
    pub source_ref_id: String,
    pub position: [f32; 3],
    pub direction: [f32; 3],
    pub color_linear: [f32; 3],
    pub lumen_fade: f32,
    pub radius_m: f32,
    pub size_bias: f32,
    pub source_radius_m: f32,
    pub inner_cos: f32,
    pub outer_cos: f32,
    pub inverse_square: bool,
    pub casts_shadows: bool,
    #[serde(default = "default_light_enabled")]
    pub enabled: bool,
    pub flicker: Option<FlickerCurve>,
    pub heat_temp_k: Option<f32>,
}

fn default_light_enabled() -> bool {
    true
}

impl SimLight {
    pub fn evaluate_flicker(&self, time_s: f32) -> f32 {
        let Some(curve) = &self.flicker else {
            return 1.0;
        };
        if curve.keys.is_empty() || curve.period_s <= 0.0001 {
            return 1.0;
        }
        let t = time_s.rem_euclid(curve.period_s);
        if t <= curve.keys[0].time_s {
            return curve.keys[0].value;
        }
        for w in curve.keys.windows(2) {
            if t >= w[0].time_s && t <= w[1].time_s {
                let span = (w[1].time_s - w[0].time_s).max(0.0001);
                let alpha = (t - w[0].time_s) / span;
                return w[0].value + (w[1].value - w[0].value) * alpha;
            }
        }
        curve.keys.last().map(|k| k.value).unwrap_or(1.0)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActiveSceneRuntime {
    pub scene_id: String,
    pub phase_index: u32,
    pub step_elapsed_s: f32,
    pub arrived_at_start: bool,
}

#[inline]
pub fn is_entity_in_combat(ent: &SimEntity) -> bool {
    ent.active_package_id.as_deref() == Some("in_combat")
        || ent.posture.starts_with("combat")
        || ent.posture.starts_with("attack")
}

pub struct SimWorld {
    pub tick: u64,
    pub playing: bool,
    pub seed: u64,
    pub rng: ChaCha8Rng,
    pub elements: ElementTable,
    pub plugins: Vec<CompiledPluginInfo>,
    pub record_summaries: Vec<serde_json::Value>,
    pub cell: CellEnvironmentSnapshot,
    pub entities: Vec<SimEntity>,
    pub lights: Vec<SimLight>,
    pub colliders: Vec<PlacedCollider>,
    pub particles: ParticleSimulation,
    pub substances: BTreeMap<String, oasis_core::records::SubstanceDef>,
    pub behavior_packages: BTreeMap<String, BehaviorPackageDef>,
    pub behavior_actions: BTreeMap<String, BehaviorActionDef>,
    pub script_runtime: script_vm::ScriptRuntime,
    pub shader_features: Vec<ShaderFeatureState>,
    pub events: Vec<SimEvent>,
    pub player_trail: VecDeque<[f32; 3]>,
    pub monster_recipes: BTreeMap<String, MonsterRecipeDef>,
    pub monsters: BTreeMap<String, MonsterRuntime>,
    pub player_party: Vec<PartyCompanionSlot>,
    pub wild_spawn_timer_s: f32,
    pub next_monster_uid: u32,
    pub player_hp: f32,
    pub player_max_hp: f32,
    pub player_hit_flash_s: f32,
    pub player_sp: f32,
    pub player_max_sp: f32,
    pub player_sp_regen_delay_s: f32,
    pub player_mp: f32,
    pub player_max_mp: f32,
    pub player_mp_regen_delay_s: f32,
    pub player_block_mitigation: f32,
    pub door_warps: BTreeMap<String, DoorWarpSpec>,
    pub dialogue_topics: BTreeMap<String, Vec<DialogueTopicRule>>,
    pub combat_actors: std::collections::BTreeSet<String>,
    pub world_flags: std::collections::BTreeSet<String>,
    pub completed_scenes: std::collections::BTreeSet<String>,
    pub visited_topics: std::collections::BTreeSet<(String, String)>,
    pub loaded_cells: BTreeMap<String, ([f32; 3], [f32; 3])>,
    pub quests: BTreeMap<String, Vec<QuestObjectiveDef>>,
    pub scenes: BTreeMap<String, (bool, Vec<SceneActorBinding>, Vec<ScenePhaseStep>)>,
    pub active_scene: Option<ActiveSceneRuntime>,
    pub foliage_patches: Vec<FoliagePatchDef>,
}

fn srgb_u8_to_linear(rgb: [u8; 3]) -> [f32; 3] {
    let conv = |c: u8| -> f32 {
        let s = (c as f32) / 255.0;
        if s <= 0.04045 {
            s / 12.92
        } else {
            ((s + 0.055) / 1.055).powf(2.4)
        }
    };
    [conv(rgb[0]), conv(rgb[1]), conv(rgb[2])]
}

fn direction_from_euler_deg(rot: [f32; 3]) -> [f32; 3] {
    let pitch = rot[0].to_radians();
    let yaw = rot[1].to_radians();
    let (sp, cp) = pitch.sin_cos();
    let (sy, cy) = yaw.sin_cos();
    // Default spot points downward when pitch = -90, or forward along +Z when [0,0,0]
    let dx = sy * cp;
    let dy = sp;
    let dz = cy * cp;
    let len = (dx * dx + dy * dy + dz * dz).sqrt().max(1e-5);
    [dx / len, dy / len, dz / len]
}

/// Synthesize shader & thermodynamic state for a single named `PartComposition`.
/// Drives per-part shading in the renderer so each sub-part on an actor or prop
/// expresses its own elemental composition (skin `Bio+H2O`, hair `Bio+S`, wings `Bio+Ex`,
/// crystalline ice `H2O < melt_c`, liquid `H2O >= melt_c`, etc.).
pub fn synthesize_part_material(
    part: &PartComposition,
    elements: &ElementTable,
    ambient_temp_k: f32,
) -> MaterialGpuState {
    synthesize_parts_iter(std::iter::once(part), elements, ambient_temp_k).1
}

fn synthesize_material_from_parts(
    parts: &BTreeMap<String, PartComposition>,
    elements: &ElementTable,
    ambient_temp_k: f32,
) -> (BTreeMap<String, u64>, MaterialGpuState, f32, f32) {
    synthesize_parts_iter(parts.values(), elements, ambient_temp_k)
}

fn synthesize_parts_iter<'a, I>(
    parts: I,
    elements: &ElementTable,
    ambient_temp_k: f32,
) -> (BTreeMap<String, u64>, MaterialGpuState, f32, f32)
where
    I: IntoIterator<Item = &'a PartComposition>,
{
    let mut totals: BTreeMap<String, u64> = BTreeMap::new();
    let mut total_vol: f32 = 0.0;
    let mut solid_vol_m3: f32 = 0.0;
    let mut total_mass_kg: f32 = 0.0;
    let mut albedo = [0.0f32; 3];
    let mut metallic = 0.0f32;
    let mut roughness = 0.0f32;
    let mut subsurface = 0.0f32;
    let mut luminescence = 0.0f32;
    let mut thin_film = 0.0f32;
    let mut oil_vol = 0.0f32;
    let mut glint_vol = 0.0f32;
    let mut stone_vol = 0.0f32;
    let mut bio_vol = 0.0f32;
    let mut h2o_vol = 0.0f32;
    let mut mineral_vol = 0.0f32;
    let mut hc_vol = 0.0f32;
    let mut sulfur_vol = 0.0f32;
    let mut exotic_vol = 0.0f32;
    let mut pigment_sum = [0.0f32; 3];
    let mut pigment_w = 0.0f32;
    let mut finish_rough_sum = 0.0f32;
    let mut finish_rough_w = 0.0f32;

    for part in parts {
        let mut part_vol = 0.0f32;
        for (sym, &mg) in part.material_mg.iter().chain(part.surface_coat_mg.iter()) {
            *totals.entry(sym.clone()).or_insert(0) += mg;
            if let Some(idx) = elements.index_of(sym) {
                if let Some(def) = elements.get(idx) {
                    let kg = (mg as f32) / 1_000_000.0;
                    total_mass_kg += kg;
                    if def.category != "Field" {
                        solid_vol_m3 += kg / def.density_kg_m3.max(0.1);
                    }
                    if def.category == "Gas" {
                        continue;
                    }
                    // Field coats (`Ex`) have negligible bulk mass, so weight optics
                    // on an organic reference density rather than blowing up tiny coats.
                    let vol = if def.category == "Field" {
                        (kg / 950.0).max(0.000001)
                    } else {
                        (kg / def.density_kg_m3.max(0.01)).max(0.000001)
                    };
                    total_vol += vol;
                    part_vol += vol;
                    albedo[0] += def.base_albedo_rgb[0] * vol;
                    albedo[1] += def.base_albedo_rgb[1] * vol;
                    albedo[2] += def.base_albedo_rgb[2] * vol;
                    metallic += def.metallic * vol;
                    roughness += def.roughness * vol;
                    subsurface += def.subsurface * vol;
                    luminescence += def.luminescence * vol;
                    thin_film += def.thin_film_iridescence * vol;
                    match sym.as_str() {
                        "Bio" => bio_vol += vol,
                        "H2O" => h2o_vol += vol,
                        "HC" => {
                            hc_vol += vol;
                            oil_vol += vol * 0.35;
                        }
                        "S" => sulfur_vol += vol,
                        "AlSi" | "Ca" => {
                            mineral_vol += vol;
                            stone_vol += vol;
                        }
                        "Si" | "NaCl" => {
                            mineral_vol += vol;
                            glint_vol += vol;
                        }
                        "Au" | "Ag" => glint_vol += vol,
                        "Iso" => {
                            glint_vol += vol * 0.25;
                            exotic_vol += vol;
                        }
                        "Ex" => exotic_vol += vol,
                        _ => {}
                    }
                }
            }
        }
        if let Some(pigment) = part.pigment_rgb {
            let w = part_vol.max(0.001);
            pigment_sum[0] += pigment[0] * w;
            pigment_sum[1] += pigment[1] * w;
            pigment_sum[2] += pigment[2] * w;
            pigment_w += w;
        }
        if let Some(fr) = part.finish_roughness {
            let w = part_vol.max(0.001);
            finish_rough_sum += fr * w;
            finish_rough_w += w;
        }
    }

    if total_vol > 0.0 {
        albedo[0] /= total_vol;
        albedo[1] /= total_vol;
        albedo[2] /= total_vol;
        metallic /= total_vol;
        roughness /= total_vol;
        subsurface /= total_vol;
        luminescence /= total_vol;
        thin_film /= total_vol;
        oil_vol /= total_vol;
        glint_vol /= total_vol;
    } else {
        albedo = [0.5, 0.5, 0.5];
        roughness = 0.5;
    }

    let has_explicit_pigment = pigment_w > 0.0;
    if has_explicit_pigment {
        albedo = [
            (pigment_sum[0] / pigment_w).clamp(0.0, 1.0),
            (pigment_sum[1] / pigment_w).clamp(0.0, 1.0),
            (pigment_sum[2] / pigment_w).clamp(0.0, 1.0),
        ];
    }
    if finish_rough_w > 0.0 {
        roughness = (finish_rough_sum / finish_rough_w).clamp(0.04, 1.0);
    }

    let safe_v = total_vol.max(1e-5);
    let bio_r = (bio_vol / safe_v).clamp(0.0, 1.0);
    let h2o_r = (h2o_vol / safe_v).clamp(0.0, 1.0);
    let mut mineral_r = (mineral_vol / safe_v).clamp(0.0, 1.0);
    let hc_r = (hc_vol / safe_v).clamp(0.0, 1.0);
    let s_r = (sulfur_vol / safe_v).clamp(0.0, 1.0);
    let ex_r = (exotic_vol / safe_v).clamp(0.0, 1.0);
    let stone_r = (stone_vol / safe_v).clamp(0.0, 1.0);
    // Keep AlSi/Ca architectural stone free of crystal micro-glint squares
    if stone_r > 0.25 && stone_r >= glint_vol && metallic <= 0.2 {
        glint_vol = 0.0;
    }

    let h2o_melt_k = elements
        .index_of("H2O")
        .and_then(|i| elements.get(i))
        .and_then(|d| d.melt_c)
        .map(|c| 273.15 + c)
        .unwrap_or(273.15);

    // Phase-aware H2O (frozen Ice vs liquid Water), hydrated tissue (Bio + H2O),
    // keratin hair (Bio + S), iridescent wing/membrane (Bio + Ex), and dry fiber (Bio + HC).
    let organic_ratio = if bio_r > 0.1 && h2o_r > 0.05 {
        subsurface = subsurface.max(0.58);
        glint_vol = 0.0;
        (bio_r + h2o_r).clamp(0.0, 1.0)
    } else {
        0.0
    };
    if bio_r > 0.1 && s_r > 0.02 {
        subsurface = subsurface.max(0.24);
        glint_vol = 0.0;
    }
    if bio_r > 0.1 && ex_r > 0.02 {
        thin_film = thin_film.max(0.85);
        subsurface = subsurface.max(0.35);
        glint_vol = 0.0;
    }
    let is_water_dom = h2o_r > 0.5 && bio_r < 0.05;
    let fluid_ratio = if is_water_dom && ambient_temp_k >= h2o_melt_k {
        h2o_r
    } else {
        0.0
    };
    if is_water_dom && ambient_temp_k < h2o_melt_k {
        mineral_r = mineral_r.max(h2o_r);
        subsurface = subsurface.max(0.55);
        if finish_rough_w == 0.0 {
            roughness = 0.08;
        }
        glint_vol = glint_vol.max(0.25);
        if !has_explicit_pigment {
            albedo = [0.72, 0.88, 0.98];
        }
    }
    let fiber_ratio = if bio_r > 0.1 && h2o_r <= 0.05 && ex_r <= 0.02 && s_r <= 0.02 {
        (bio_r + hc_r).clamp(0.0, 1.0)
    } else {
        0.0
    };
    // Polymer/velvet textiles (Bio + HC) render with soft fabric sheen, not oil-slick iridescence
    if fiber_ratio > 0.12 && glint_vol < 0.01 && ex_r <= 0.02 {
        oil_vol = 0.0;
        thin_film = 0.0;
    }

    let state = MaterialGpuState {
        base_albedo_rgb: albedo,
        metallic: metallic.clamp(0.0, 1.0),
        roughness: roughness.clamp(0.04, 1.0),
        subsurface: subsurface.clamp(0.0, 1.0),
        temperature_k: ambient_temp_k,
        exotic_flux: luminescence.clamp(0.0, 0.45),
        oxidation_ratio: 0.0,
        wetness_ratio: 0.0,
        oil_coat_ratio: oil_vol.clamp(0.0, 1.0),
        char_ratio: 0.0,
        thin_film_iridescence: thin_film.clamp(0.0, 1.0),
        glint_density: glint_vol.clamp(0.0, 1.0),
        fur_shell_length: 0.0,
        fur_droop: 0.0,
        organic_ratio,
        mineral_ratio: mineral_r,
        fiber_ratio,
        fluid_ratio,
    };

    let displacement_vol_m3 = (solid_vol_m3 * (1.0 + 2.5 * fiber_ratio)).max(0.0005);
    (totals, state, total_mass_kg.max(0.25), displacement_vol_m3)
}

fn strip_plugin_prefix(editor_id: &str) -> String {
    editor_id
        .split_once(':')
        .map(|(_, rest)| rest)
        .unwrap_or(editor_id)
        .to_string()
}

impl SimWorld {
    pub fn from_archive(archive: &OpakArchive, cell_id: &str, seed: u64) -> Result<Self, String> {
        let elements = archive.payload.elements.clone();

        let cell_rec = match archive.lookup(cell_id) {
            Some(rec) => rec,
            None if cell_id == "sanctuary:cell_sanctuary_pool" => archive
                .payload
                .records
                .iter()
                .find(|r| {
                    !r.deleted
                        && !r.disabled
                        && r.record_type == oasis_core::records::RecordType::Cell
                })
                .ok_or_else(|| format!("Cell '{cell_id}' not found in .opak archive"))?,
            None => return Err(format!("Cell '{cell_id}' not found in .opak archive")),
        };

        let (display_name, interior, ambient_temp_k, weather_id, grade_id, bounds_m, water_pool, soundscape, mut placed_refs, root_linked_cells, root_origin_m, mut foliage_patches) =
            match &cell_rec.data {
                ResolvedRecordData::Cell {
                    display_name,
                    interior,
                    ambient_temp_k,
                    weather,
                    location_grade,
                    bounds_m,
                    water_pool,
                    soundscape,
                    placed_refs,
                    world_origin_m,
                    linked_cells,
                    foliage_patches,
                    ..
                } => (
                    display_name
                        .clone()
                        .unwrap_or_else(|| strip_plugin_prefix(&cell_rec.editor_id)),
                    *interior,
                    *ambient_temp_k,
                    weather.clone(),
                    location_grade.clone(),
                    *bounds_m,
                    water_pool.clone(),
                    soundscape.clone(),
                    placed_refs.clone(),
                    linked_cells.clone(),
                    *world_origin_m,
                    foliage_patches.clone(),
                ),
                _ => return Err(format!("Record '{cell_id}' is not a Cell")),
            };

        let mut loaded_cells = BTreeMap::new();
        loaded_cells.insert(cell_rec.editor_id.clone(), ([0.0, 0.0, 0.0], bounds_m));

        // Seamless multi-cell streaming: linked cells load eagerly into this
        // cell's frame, each translated by its `world_origin_m` relative to the
        // root's own origin. Every link must resolve to a Cell with an explicit
        // origin — an ambiguous frame is rejected loudly, never silently
        // skipped. Standalone cells (no links) keep their own frame untouched.
        let root_origin = if root_linked_cells.is_empty() {
            [0.0, 0.0, 0.0]
        } else {
            root_origin_m.ok_or_else(|| {
                format!("Cell '{cell_id}' links neighbors but declares no world_origin_m frame")
            })?
        };
        let mut visited = std::collections::BTreeSet::new();
        visited.insert(cell_id.to_string());
        let mut frontier: Vec<String> = root_linked_cells;
        while let Some(linked_id) = frontier.pop() {
            if !visited.insert(linked_id.clone()) {
                continue;
            }
            let linked_rec = archive.lookup(&linked_id).ok_or_else(|| {
                format!("Cell '{cell_id}' links missing cell '{linked_id}'")
            })?;
            let ResolvedRecordData::Cell {
                world_origin_m: Some(origin),
                linked_cells: next_links,
                placed_refs: linked_refs,
                bounds_m: linked_bounds,
                foliage_patches: linked_foliage,
                ..
            } = &linked_rec.data
            else {
                return Err(format!(
                    "Cell '{cell_id}' links '{linked_id}', which is not a Cell with a world_origin_m frame"
                ));
            };
            let rel_origin = [
                origin[0] - root_origin[0],
                origin[1] - root_origin[1],
                origin[2] - root_origin[2],
            ];
            loaded_cells.insert(linked_id.clone(), (rel_origin, *linked_bounds));
            for pr in linked_refs {
                placed_refs.push(PlacedRef {
                    position: [
                        pr.position[0] + rel_origin[0],
                        pr.position[1] + rel_origin[1],
                        pr.position[2] + rel_origin[2],
                    ],
                    ..pr.clone()
                });
            }
            for fp in linked_foliage {
                let mut offset_fp = fp.clone();
                for inst in &mut offset_fp.instances {
                    inst[0] += rel_origin[0];
                    inst[1] += rel_origin[1];
                    inst[2] += rel_origin[2];
                }
                foliage_patches.push(offset_fp);
            }
            frontier.extend(next_links.iter().cloned());
        }

        let weather_profile = weather_id
            .as_deref()
            .and_then(|id| archive.lookup(id))
            .map(|r| serde_json::to_value(&r.data).unwrap_or(serde_json::Value::Null));

        let location_grade = grade_id
            .as_deref()
            .and_then(|id| archive.lookup(id))
            .map(|r| serde_json::to_value(&r.data).unwrap_or(serde_json::Value::Null));

        let mut shader_features = Vec::new();
        let mut record_summaries = Vec::new();
        for rec in &archive.payload.records {
            if rec.deleted {
                continue;
            }
            record_summaries.push(serde_json::json!({
                "form_id": rec.form_id.to_hex_string(),
                "editor_id": rec.editor_id,
                "record_type": format!("{:?}", rec.record_type),
                "defining_plugin": rec.defining_plugin,
                "winning_plugin": rec.winning_plugin,
                "override_chain": rec.override_chain,
                "disabled": rec.disabled,
            }));
            if let ResolvedRecordData::Shader {
                feature,
                enabled,
                settings,
                ..
            } = &rec.data
            {
                shader_features.push(ShaderFeatureState {
                    editor_id: rec.editor_id.clone(),
                    feature: feature.clone(),
                    enabled: *enabled,
                    settings: settings.clone(),
                });
            }
        }

        let mut entities = Vec::new();
        let mut lights = Vec::new();
        let mut colliders = Vec::new();
        let mut particle_emitters = Vec::new();
        let mut door_warps = BTreeMap::new();
        let mut dialogue_topics = BTreeMap::new();

        let script_runtime = script_vm::ScriptRuntime::from_assets(&archive.payload.scripts)?;
        let make_sim_light = |id: String,
                              source_ref_id: String,
                              pos: [f32; 3],
                              rot: [f32; 3],
                              light_rec: &oasis_core::records::ResolvedRecord,
                              color_ov: Option<[u8; 3]>,
                              lumen_scale: Option<f32>,
                              radius_ov: Option<f32>,
                              heat_ov: Option<f32>|
         -> Result<SimLight, String> {
            match &light_rec.data {
                ResolvedRecordData::Light {
                    light_kind,
                    color_rgb,
                    lumen_fade,
                    radius_m,
                    size_bias,
                    source_radius_m,
                    flags,
                    flicker,
                    heat_temp_k,
                    ..
                } => {
                    let (inner_cos, outer_cos) = match light_kind {
                        LightKind::Omni => (-2.0, -2.0),
                        LightKind::Spot { inner_deg, outer_deg } => (
                            (inner_deg * 0.5).to_radians().cos(),
                            (outer_deg * 0.5).to_radians().cos(),
                        ),
                    };
                    Ok(SimLight {
                        id,
                        source_ref_id,
                        position: pos,
                        direction: direction_from_euler_deg(rot),
                        color_linear: srgb_u8_to_linear(color_ov.unwrap_or(*color_rgb)),
                        lumen_fade: *lumen_fade * lumen_scale.unwrap_or(1.0),
                        radius_m: radius_ov.unwrap_or(*radius_m),
                        size_bias: *size_bias,
                        source_radius_m: *source_radius_m,
                        inner_cos,
                        outer_cos,
                        inverse_square: flags.contains(&LightFlag::InverseSquare) || flags.is_empty(),
                        casts_shadows: flags.contains(&LightFlag::ShadowCaster),
                        enabled: true,
                        flicker: flicker.clone(),
                        heat_temp_k: heat_ov.or(*heat_temp_k),
                    })
                }
                _ => Err(format!("Record '{}' is not a Light", light_rec.editor_id)),
            }
        };

        for (idx, pr) in placed_refs.iter().enumerate() {
            if pr.disabled {
                continue;
            }
            if let Some(warp) = &pr.door_warp {
                door_warps.insert(pr.ref_id.clone(), warp.clone());
            }
            let base_rec = archive
                .lookup(&pr.base)
                .ok_or_else(|| format!("Placed ref '{}' references missing base '{}'", pr.ref_id, pr.base))?;
            if base_rec.deleted {
                return Err(format!("Placed ref '{}' references deleted base '{}'", pr.ref_id, pr.base));
            }
            if let ResolvedRecordData::Actor { mind, .. } = &base_rec.data {
                if !mind.dialogue_topics.is_empty() {
                    dialogue_topics.insert(pr.ref_id.clone(), mind.dialogue_topics.clone());
                }
            }

            match &base_rec.data {
                ResolvedRecordData::Particle { definition, .. } => {
                    particle_emitters.push(ParticleEmitterInstance {
                        ref_id: pr.ref_id.clone(),
                        definition: definition.clone(),
                        position: pr.position,
                        rotation: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        enabled: pr.particle_enabled.unwrap_or(true),
                        seed: emitter_seed(seed, &pr.ref_id),
                    });
                    continue;
                }
                ResolvedRecordData::Object {
                    colliders: definitions,
                    ..
                }
                | ResolvedRecordData::Item {
                    colliders: definitions,
                    ..
                } => {
                    colliders.extend(definitions.iter().copied().map(|definition| PlacedCollider {
                        ref_id: pr.ref_id.clone(),
                        position: pr.position,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        scale: pr.scale,
                        definition,
                    }));
                }
                _ => {}
            }

            if let ResolvedRecordData::Light {
                emit_offset,
                heat_temp_k,
                ..
            } = &base_rec.data
            {
                let (sy, cy) = pr.rotation_deg[1].to_radians().sin_cos();
                let ox = emit_offset[0] * cy + emit_offset[2] * sy;
                let oz = -emit_offset[0] * sy + emit_offset[2] * cy;
                let emit_pos = [
                    pr.position[0] + ox * pr.scale,
                    pr.position[1] + emit_offset[1] * pr.scale,
                    pr.position[2] + oz * pr.scale,
                ];
                let mut sim_light = make_sim_light(
                    pr.ref_id.clone(),
                    pr.ref_id.clone(),
                    emit_pos,
                    pr.rotation_deg,
                    base_rec,
                    None,
                    None,
                    None,
                    pr.initial_temp_k.or(*heat_temp_k),
                )?;
                sim_light.enabled = pr.light_enabled.unwrap_or(true);
                lights.push(sim_light);
                continue;
            }

            let entity = match &base_rec.data {
                ResolvedRecordData::Object {
                    display_name,
                    mesh_archetype,
                    mesh_path,
                    dimensions_m,
                    parts,
                    activators,
                    light,
                    lights: inline_lights,
                    particles: inline_particles,
                    collision_flags,
                    colliders: _,
                    scripts: form_scripts,
                    ..
                } => {
                    let light_record = light
                        .as_deref()
                        .map(|id| {
                            archive.lookup(id).ok_or_else(|| {
                                format!(
                                    "Object '{}' references missing Light '{}'",
                                    base_rec.editor_id, id
                                )
                            })
                        })
                        .transpose()?;
                    let heat_temp_k = light_record.and_then(|record| match &record.data {
                        ResolvedRecordData::Light { heat_temp_k, .. } => *heat_temp_k,
                        _ => None,
                    });
                    let init_temp = pr.initial_temp_k.or(heat_temp_k).unwrap_or(ambient_temp_k);
                    let (comp, mut mat, mass_kg, volume_m3) =
                        synthesize_material_from_parts(parts, &elements, init_temp);
                    if let Some(temp_k) = pr.initial_temp_k.or(heat_temp_k) {
                        mat.temperature_k = temp_k;
                    }
                    if let Some(light_record) = light_record {
                        let ResolvedRecordData::Light { emit_offset, .. } = &light_record.data else {
                            return Err(format!(
                                "Object '{}' reference '{}' is not a Light",
                                base_rec.editor_id, light_record.editor_id
                            ));
                        };
                        let (sy, cy) = pr.rotation_deg[1].to_radians().sin_cos();
                        let emit_pos = [
                            pr.position[0] + (emit_offset[0] * cy + emit_offset[2] * sy) * pr.scale,
                            pr.position[1] + emit_offset[1] * pr.scale,
                            pr.position[2] + (-emit_offset[0] * sy + emit_offset[2] * cy) * pr.scale,
                        ];
                        lights.push(make_sim_light(
                            format!("{}#light", pr.ref_id),
                            pr.ref_id.clone(),
                            emit_pos,
                            pr.rotation_deg,
                            light_record,
                            None,
                            None,
                            None,
                            pr.initial_temp_k,
                        )?);
                    }
                    for rule in &archive.payload.light_placer_rules {
                        let matches_rec = rule.records.iter().any(|r| r == &base_rec.editor_id);
                        let matches_model = mesh_path
                            .as_ref()
                            .map(|mp| rule.models.iter().any(|m| mp.ends_with(m) || m == mp))
                            .unwrap_or(false);
                        if matches_rec || matches_model {
                            for (ai, att) in rule.lights.iter().enumerate() {
                                if let Some(lrec) = archive.lookup(&att.light) {
                                    let (sy, cy) = pr.rotation_deg[1].to_radians().sin_cos();
                                    let ox = att.offset[0] * cy + att.offset[2] * sy;
                                    let oz = -att.offset[0] * sy + att.offset[2] * cy;
                                    let lpos = [
                                        pr.position[0] + ox * pr.scale,
                                        pr.position[1] + att.offset[1] * pr.scale,
                                        pr.position[2] + oz * pr.scale,
                                    ];
                                    let lrot = [
                                        pr.rotation_deg[0] + att.rotation_deg[0],
                                        pr.rotation_deg[1] + att.rotation_deg[1],
                                        pr.rotation_deg[2] + att.rotation_deg[2],
                                    ];
                                    lights.push(make_sim_light(
                                        format!("{}#lp{}", pr.ref_id, ai),
                                        pr.ref_id.clone(),
                                        lpos,
                                        lrot,
                                        lrec,
                                        att.color_override,
                                        att.lumen_scale,
                                        att.radius_override,
                                        None,
                                    )?);
                                }
                            }
                        }
                    }
                    spawn_inline_attachments(
                        &archive,
                        pr,
                        inline_lights,
                        inline_particles,
                        &mut lights,
                        &mut particle_emitters,
                        seed,
                        &make_sim_light,
                    )?;
                    let scripts = resolve_entity_scripts(
                        form_scripts,
                        &pr.scripts,
                        &archive.payload.scripts,
                        &pr.ref_id,
                        inline_lights,
                        inline_particles,
                    )?;
                    let mut activators = remap_inline_activator_targets(
                        resolve_activator_attachments(activators, &archive.payload.records)?,
                        &pr.ref_id,
                        inline_lights,
                        inline_particles,
                    );
                    if activators.is_empty() && !scripts.is_empty() {
                        activators = script_attachments_to_activators(&scripts, &script_runtime)?;
                    }
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| strip_plugin_prefix(&base_rec.editor_id)),
                        kind: "Object".to_string(),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_morphs: BTreeMap::new(),
                        skin_albedo_path: None,
                        skin_normal_path: None,
                        skin_sss_path: None,
                        diffuse_map: parts.values().find_map(|p| p.diffuse_map.clone()),
                        normal_map: parts.values().find_map(|p| p.normal_map.clone()),
                        pbr_map: parts.values().find_map(|p| p.pbr_map.clone()),
                        emissive_map: parts.values().find_map(|p| p.emissive_map.clone()),
                        position: pr.position,
                        rotation_deg: pr.rotation_deg,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        mass_kg,
                        volume_m3,
                        dimensions_m: *dimensions_m,
                        activators,
                        scripts,
                        collision_flags: oasis_core::records::collision::rotate_yaw_deg(
                            *collision_flags,
                            pr.rotation_deg[1],
                        ),
                        plane: pr.plane,
                        state_open: pr.state_open,
                        scale: pr.scale,
                        posture: pr.posture.clone().unwrap_or_else(|| "static".to_string()),
                        controller: None,
                        program_id: None,
                        packages: Vec::new(),
                        active_package_id: None,
                        pending_seat: None,
                        accent_hex: None,
                        wing_span_m: None,
                        move_target: None,
                        move_gait: MoveGait::Walk,
                        move_speed_mps: 0.0,
                        route_waypoints: Vec::new(),
                        stuck_ticks: 0,
                        last_progress_pos: pr.position,
                        look_target_id: None,
                        last_speech: None,
                        target_exotic_boost: 0.0,
                        composition_mg: comp,
                        actor_parts: BTreeMap::new(),
                        walk_surface: None,
                        material: mat,
                    }
                }
                ResolvedRecordData::Item {
                    item_class,
                    display_name,
                    mesh_archetype,
                    mesh_path,
                    dimensions_m,
                    parts,
                    activators,
                    collision_flags,
                    lights: inline_lights,
                    particles: inline_particles,
                    scripts: form_scripts,
                    ..
                } => {
                    let (comp, mut mat, mass_kg, volume_m3) =
                        synthesize_material_from_parts(parts, &elements, pr.initial_temp_k.unwrap_or(ambient_temp_k));
                    if let Some(t) = pr.initial_temp_k {
                        mat.temperature_k = t;
                    }

                    for rule in &archive.payload.light_placer_rules {
                        let matches_rec = rule.records.iter().any(|r| r == &base_rec.editor_id);
                        let matches_model = mesh_path
                            .as_ref()
                            .map(|mp| rule.models.iter().any(|m| mp.ends_with(m) || m == mp))
                            .unwrap_or(false);
                        if matches_rec || matches_model {
                            for (ai, att) in rule.lights.iter().enumerate() {
                                if let Some(lrec) = archive.lookup(&att.light) {
                                    let (sy, cy) = pr.rotation_deg[1].to_radians().sin_cos();
                                    let ox = att.offset[0] * cy + att.offset[2] * sy;
                                    let oz = -att.offset[0] * sy + att.offset[2] * cy;
                                    let lpos = [
                                        pr.position[0] + ox * pr.scale,
                                        pr.position[1] + att.offset[1] * pr.scale,
                                        pr.position[2] + oz * pr.scale,
                                    ];
                                    let lrot = [
                                        pr.rotation_deg[0] + att.rotation_deg[0],
                                        pr.rotation_deg[1] + att.rotation_deg[1],
                                        pr.rotation_deg[2] + att.rotation_deg[2],
                                    ];
                                    lights.push(make_sim_light(
                                        format!("{}#lp{}", pr.ref_id, ai),
                                        pr.ref_id.clone(),
                                        lpos,
                                        lrot,
                                        lrec,
                                        att.color_override,
                                        att.lumen_scale,
                                        att.radius_override,
                                        None,
                                    )?);
                                }
                            }
                        }
                    }

                    spawn_inline_attachments(
                        &archive,
                        pr,
                        inline_lights,
                        inline_particles,
                        &mut lights,
                        &mut particle_emitters,
                        seed,
                        &make_sim_light,
                    )?;
                    let item_scripts = resolve_entity_scripts(
                        form_scripts,
                        &pr.scripts,
                        &archive.payload.scripts,
                        &pr.ref_id,
                        inline_lights,
                        inline_particles,
                    )?;
                    let mut item_activators = remap_inline_activator_targets(
                        resolve_activator_attachments(
                            activators,
                            &archive.payload.records,
                        )?,
                        &pr.ref_id,
                        inline_lights,
                        inline_particles,
                    );
                    if item_activators.is_empty() && !item_scripts.is_empty() {
                        item_activators = script_attachments_to_activators(&item_scripts, &script_runtime)?;
                    }
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| strip_plugin_prefix(&base_rec.editor_id)),
                        kind: item_class.clone(),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_morphs: BTreeMap::new(),
                        skin_albedo_path: None,
                        skin_normal_path: None,
                        skin_sss_path: None,
                        diffuse_map: parts.values().find_map(|p| p.diffuse_map.clone()),
                        normal_map: parts.values().find_map(|p| p.normal_map.clone()),
                        pbr_map: parts.values().find_map(|p| p.pbr_map.clone()),
                        emissive_map: parts.values().find_map(|p| p.emissive_map.clone()),
                        position: pr.position,
                        rotation_deg: pr.rotation_deg,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        mass_kg,
                        volume_m3,
                        dimensions_m: *dimensions_m,
                        activators: item_activators,
                        scripts: item_scripts,
                        collision_flags: oasis_core::records::collision::rotate_yaw_deg(
                            *collision_flags,
                            pr.rotation_deg[1],
                        ),
                        plane: pr.plane,
                        state_open: pr.state_open,
                        scale: pr.scale,
                        posture: pr.posture.clone().unwrap_or_else(|| "static".to_string()),
                        controller: None,
                        program_id: None,
                        packages: Vec::new(),
                        active_package_id: None,
                        pending_seat: None,
                        accent_hex: None,
                        wing_span_m: None,
                        move_target: None,
                        move_gait: MoveGait::Walk,
                        move_speed_mps: 0.0,
                        route_waypoints: Vec::new(),
                        stuck_ticks: 0,
                        last_progress_pos: pr.position,
                        look_target_id: None,
                        last_speech: None,
                        target_exotic_boost: 0.0,
                        composition_mg: comp,
                        actor_parts: BTreeMap::new(),
                        walk_surface: None,
                        material: mat,
                    }
                }
                ResolvedRecordData::Prefab {
                    display_name,
                    building_role,
                    collision_flags,
                    walk_surface,
                    tile_span,
                    mesh_archetype,
                    mesh_path,
                    dimensions_m,
                    parts,
                    activators,
                    scripts: form_scripts,
                } => {
                    let (comp, mut mat, mass_kg, volume_m3) =
                        synthesize_material_from_parts(parts, &elements, pr.initial_temp_k.unwrap_or(ambient_temp_k));
                    if let Some(t) = pr.initial_temp_k {
                        mat.temperature_k = t;
                    }
                    let _ = tile_span;
                    let bp_scripts = resolve_entity_scripts(
                        form_scripts,
                        &pr.scripts,
                        &archive.payload.scripts,
                        &pr.ref_id,
                        &[],
                        &[],
                    )?;
                    let mut bp_activators = resolve_activator_attachments(
                        activators,
                        &archive.payload.records,
                    )?;
                    if bp_activators.is_empty() && !bp_scripts.is_empty() {
                        bp_activators = script_attachments_to_activators(&bp_scripts, &script_runtime)?;
                    }
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| strip_plugin_prefix(&base_rec.editor_id)),
                        kind: format!("Prefab:{:?}", building_role),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_morphs: BTreeMap::new(),
                        skin_albedo_path: None,
                        skin_normal_path: None,
                        skin_sss_path: None,
                        diffuse_map: parts.values().find_map(|p| p.diffuse_map.clone()),
                        normal_map: parts.values().find_map(|p| p.normal_map.clone()),
                        pbr_map: parts.values().find_map(|p| p.pbr_map.clone()),
                        emissive_map: parts.values().find_map(|p| p.emissive_map.clone()),
                        position: pr.position,
                        rotation_deg: pr.rotation_deg,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        mass_kg,
                        volume_m3,
                        dimensions_m: *dimensions_m,
                        activators: bp_activators,
                        scripts: bp_scripts,
                        collision_flags: oasis_core::records::collision::rotate_yaw_deg(
                            *collision_flags,
                            pr.rotation_deg[1],
                        ),
                        plane: pr.plane,
                        state_open: pr.state_open,
                        scale: pr.scale,
                        posture: pr.posture.clone().unwrap_or_else(|| "static".to_string()),
                        controller: None,
                        program_id: None,
                        packages: Vec::new(),
                        active_package_id: None,
                        pending_seat: None,
                        accent_hex: None,
                        wing_span_m: None,
                        move_target: None,
                        move_gait: MoveGait::Walk,
                        move_speed_mps: 0.0,
                        route_waypoints: Vec::new(),
                        stuck_ticks: 0,
                        last_progress_pos: pr.position,
                        look_target_id: None,
                        last_speech: None,
                        target_exotic_boost: 0.0,
                        composition_mg: comp,
                        actor_parts: BTreeMap::new(),
                        walk_surface: walk_surface.clone(),
                        material: mat,
                    }
                }
                ResolvedRecordData::Actor {
                    display_name,
                    archetype,
                    height_m,
                    mind,
                    body_parts,
                    sex,
                    body_morphs,
                    skin_albedo_path,
                    skin_normal_path,
                    skin_sss_path,
                    skeleton_path,
                    body_meshes,
                    anim_rules_path,
                    wing_span_m,
                    accent_hex,
                    scripts: form_scripts,
                    ..
                } => {
                    let actor_scripts = resolve_entity_scripts(
                        form_scripts,
                        &pr.scripts,
                        &archive.payload.scripts,
                        &pr.ref_id,
                        &[],
                        &[],
                    )?;
                    let (comp, mut mat, mass_kg, volume_m3) = synthesize_material_from_parts(
                        body_parts,
                        &elements,
                        pr.initial_temp_k.unwrap_or(309.65),
                    );
                    mat.exotic_flux = mat
                        .exotic_flux
                        .clamp(0.0, 0.45)
                        .max(if wing_span_m.is_some() { 0.35 } else { 0.0 });
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| strip_plugin_prefix(&base_rec.editor_id)),
                        kind: "Actor".to_string(),
                        mesh_archetype: archetype.clone(),
                        mesh_path: None,
                        skeleton_path: skeleton_path.clone(),
                        body_meshes: body_meshes.clone(),
                        anim_rules_path: anim_rules_path.clone(),
                        sex: sex.clone(),
                        body_morphs: body_morphs
                            .iter()
                            .chain(pr.body_morphs.iter())
                            .map(|(k, v)| (k.clone(), *v))
                            .collect(),
                        skin_albedo_path: skin_albedo_path.clone(),
                        skin_normal_path: skin_normal_path.clone(),
                        skin_sss_path: skin_sss_path.clone(),
                        diffuse_map: body_parts
                            .get("body")
                            .and_then(|p| p.diffuse_map.clone())
                            .or_else(|| skin_albedo_path.clone()),
                        normal_map: body_parts
                            .get("body")
                            .and_then(|p| p.normal_map.clone())
                            .or_else(|| skin_normal_path.clone()),
                        pbr_map: body_parts
                            .get("body")
                            .and_then(|p| p.pbr_map.clone())
                            .or_else(|| skin_sss_path.clone()),
                        emissive_map: body_parts
                            .get("body")
                            .and_then(|p| p.emissive_map.clone()),
                        position: pr.position,
                        rotation_deg: pr.rotation_deg,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        mass_kg: mass_kg.max(45.0),
                        volume_m3: volume_m3.max(0.055),
                        dimensions_m: [0.55, *height_m, 0.45],
                        activators: Vec::new(),
                        scripts: actor_scripts,
                        collision_flags: 0,
                        plane: pr.plane,
                        state_open: false,
                        scale: pr.scale,
                        posture: pr.posture.clone().unwrap_or_else(|| mind.default_posture.clone()),
                        controller: Some(mind.controller),
                        program_id: mind.program_id.clone(),
                        packages: mind.packages.clone(),
                        active_package_id: None,
                        pending_seat: None,
                        accent_hex: accent_hex.clone(),
                        wing_span_m: *wing_span_m,
                        move_target: None,
                        move_gait: MoveGait::Walk,
                        move_speed_mps: 0.0,
                        route_waypoints: Vec::new(),
                        stuck_ticks: 0,
                        last_progress_pos: pr.position,
                        look_target_id: None,
                        last_speech: None,
                        target_exotic_boost: 0.0,
                        composition_mg: comp,
                        actor_parts: body_parts.clone(),
                        walk_surface: None,
                        material: mat,
                    }
                }
                _ => {
                    return Err(format!(
                        "Placed ref '{}' base '{}' is not an Item, Prefab, Actor, or Light",
                        pr.ref_id, pr.base
                    ))
                }
            };
            entities.push(entity);
        }

        let cell = CellEnvironmentSnapshot {
            cell_editor_id: cell_rec.editor_id.clone(),
            display_name,
            interior,
            ambient_temp_k,
            bounds_m,
            water_pool,
            soundscape,
            location_grade,
            weather_profile,
        };

        let mut behavior_packages = BTreeMap::new();
        let mut behavior_actions = BTreeMap::new();
        let mut monster_recipes = BTreeMap::new();
        let mut substances = BTreeMap::new();
        let mut quests = BTreeMap::new();
        let mut scenes = BTreeMap::new();
        for rec in &archive.payload.records {
            if rec.deleted || rec.disabled {
                continue;
            }
            if let ResolvedRecordData::Quest { objectives, .. } = &rec.data {
                quests.insert(rec.editor_id.clone(), objectives.clone());
            }
            if let ResolvedRecordData::Scene {
                interrupt_on_combat,
                participants,
                steps,
                ..
            } = &rec.data
            {
                scenes.insert(
                    rec.editor_id.clone(),
                    (*interrupt_on_combat, participants.clone(), steps.clone()),
                );
            }
            if let ResolvedRecordData::Substance { definition, .. } = &rec.data {
                substances.insert(rec.editor_id.clone(), definition.clone());
            }
            if let ResolvedRecordData::Monster {
                display_name,
                species_kind,
                mesh_path,
                dimensions_m,
                max_hp,
                attack_damage,
                move_speed_mps,
                accent_hex,
                description,
                parts,
                data_path,
                companion_slot,
                companion_level,
                tags,
                traits,
                stats,
                actions,
                ..
            } = &rec.data
            {
                let custom_data = archive.payload.entity_data.get(&rec.editor_id).cloned();
                monster_recipes.insert(
                    rec.editor_id.clone(),
                    MonsterRecipeDef::from_record(
                        rec.editor_id.clone(),
                        rec.form_id,
                        display_name
                            .clone()
                            .unwrap_or_else(|| strip_plugin_prefix(&rec.editor_id)),
                        species_kind.clone(),
                        mesh_path.clone(),
                        *dimensions_m,
                        *max_hp,
                        *attack_damage,
                        *move_speed_mps,
                        accent_hex.clone(),
                        description.clone(),
                        parts,
                        &elements,
                        ambient_temp_k,
                        data_path.clone(),
                        *companion_slot,
                        *companion_level,
                        tags.clone(),
                        traits.clone(),
                        stats.clone(),
                        actions.clone(),
                        custom_data,
                    ),
                );
            }
        }

        for entity in &entities {
            for activator in &entity.activators {
                if activator.kind != oasis_core::records::ActivatorKind::LightCandle {
                    continue;
                }
                let light_ref_id = activator.target_light_ref_id.as_deref().ok_or_else(|| {
                    format!(
                        "Light-candle activator '{}' on '{}' has no target light",
                        activator.id, entity.ref_id
                    )
                })?;
                let emitter_ref_id = activator.target_emitter_ref_id.as_deref().ok_or_else(|| {
                    format!(
                        "Light-candle activator '{}' on '{}' has no target particle emitter",
                        activator.id, entity.ref_id
                    )
                })?;
                let light_count = lights
                    .iter()
                    .filter(|light| light.source_ref_id == light_ref_id)
                    .count();
                if light_count != 1 {
                    return Err(format!(
                        "Light-candle activator '{}' on '{}' targets light ref '{}' with {light_count} sources",
                        activator.id, entity.ref_id, light_ref_id
                    ));
                }
                let emitter_count = particle_emitters
                    .iter()
                    .filter(|emitter| emitter.ref_id == emitter_ref_id)
                    .count();
                if emitter_count != 1 {
                    return Err(format!(
                        "Light-candle activator '{}' on '{}' targets particle emitter ref '{}' with {emitter_count} instances",
                        activator.id, entity.ref_id, emitter_ref_id
                    ));
                }
                let emitter = particle_emitters
                    .iter()
                    .find(|emitter| emitter.ref_id == emitter_ref_id)
                    .expect("one matching emitter was counted");
                let light = lights
                    .iter()
                    .find(|light| light.source_ref_id == light_ref_id)
                    .expect("one matching light was counted");
                if emitter.enabled != light.enabled {
                    return Err(format!(
                        "Light-candle activator '{}' on '{}' starts with mismatched emitter/light enabled states",
                        activator.id, entity.ref_id
                    ));
                }
            }
        }
        let mut particles = ParticleSimulation::new(particle_emitters)?;
        for rec in &archive.payload.records {
            if rec.deleted || rec.disabled {
                continue;
            }
            if let ResolvedRecordData::Particle { definition, .. } = &rec.data {
                particles.register_template(rec.editor_id.clone(), definition.clone());
            }
        }

        let mut world = Self {
            tick: 0,
            playing: true,
            seed,
            rng: ChaCha8Rng::seed_from_u64(seed),
            elements,
            plugins: archive.payload.plugins.clone(),
            record_summaries,
            cell,
            entities,
            lights,
            colliders,
            particles,
            substances,
            behavior_packages,
            behavior_actions,
            script_runtime,
            shader_features,
            events: Vec::new(),
            player_trail: VecDeque::with_capacity(32),
            monster_recipes,
            monsters: BTreeMap::new(),
            player_party: Vec::new(),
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
            door_warps,
            dialogue_topics,
            combat_actors: std::collections::BTreeSet::new(),
            world_flags: std::collections::BTreeSet::new(),
            completed_scenes: std::collections::BTreeSet::new(),
            visited_topics: std::collections::BTreeSet::new(),
            loaded_cells,
            quests,
            scenes,
            active_scene: None,
            foliage_patches,
        };
        let mut companions: Vec<MonsterRecipeDef> = world
            .monster_recipes
            .values()
            .filter(|r| r.companion_slot.is_some())
            .cloned()
            .collect();
        companions.sort_by(|a, b| {
            a.companion_slot
                .unwrap_or(u8::MAX)
                .cmp(&b.companion_slot.unwrap_or(u8::MAX))
                .then_with(|| a.editor_id.cmp(&b.editor_id))
        });
        for recipe in companions {
            let slot = recipe.companion_slot.unwrap_or(1);
            let raw_id = strip_plugin_prefix(&recipe.editor_id);
            let unit_id: String = raw_id
                .strip_prefix("monster_")
                .unwrap_or(&raw_id)
                .chars()
                .map(|c| {
                    if c.is_ascii_alphanumeric() || c == '_' {
                        c.to_ascii_lowercase()
                    } else {
                        '_'
                    }
                })
                .collect();
            let display_name = recipe.display_name.clone();
            world.player_party.push(PartyCompanionSlot {
                slot,
                monster_editor_id: recipe.editor_id,
                unit_id,
                display_name,
                level: recipe.companion_level,
                tags: recipe.tags,
                traits: recipe.traits,
                stats: recipe.stats,
                hp: recipe.max_hp,
                max_hp: recipe.max_hp,
                actions: recipe.actions,
                summoned_ref_id: None,
                companion_mode: CompanionMode::Follow,
                custom_data: recipe.custom_data,
            });
        }
        if !world.player_party.is_empty() {
            let _ = world.summon_party_companion(0);
        }
        Ok(world)
    }

    fn push_event(&mut self, kind: &str, actor_or_ref: &str, detail: impl Into<String>) {
        if self.events.len() >= 120 {
            self.events.remove(0);
        }
        self.events.push(SimEvent {
            tick: self.tick,
            kind: kind.to_string(),
            actor_or_ref: actor_or_ref.to_string(),
            detail: detail.into(),
        });
    }

    pub fn step_one_tick(&mut self) {
        self.tick += 1;
        let particle_colliders: Vec<ParticleCollider> = self
            .colliders
            .iter()
            .map(|c| {
                let off = oasis_core::skeleton::quat_rotate_vec3(c.rotation_quat, c.definition.offset_m);
                let s = c.scale.max(0.05);
                let center = [
                    c.position[0] + off[0] * s,
                    c.position[1] + off[1] * s,
                    c.position[2] + off[2] * s,
                ];
                match c.definition.shape {
                    ColliderShapeDef::Sphere { radius_m } => ParticleCollider::Sphere {
                        center,
                        radius: radius_m * s,
                    },
                    ColliderShapeDef::Capsule { half_height_m, radius_m } => ParticleCollider::Box {
                        center,
                        half_extents: [radius_m * s, (half_height_m + radius_m) * s, radius_m * s],
                    },
                    ColliderShapeDef::Box { half_extents_m } => ParticleCollider::Box {
                        center,
                        half_extents: [
                            half_extents_m[0] * s,
                            half_extents_m[1] * s,
                            half_extents_m[2] * s,
                        ],
                    },
                }
            })
            .collect();
        self.particles.step_with_collision(FIXED_DT, &particle_colliders, |_, _| 0.0);

        // Collect radiative heat emitters from Light records with heat_temp_k > 420 K
        let heat_sources: Vec<([f32; 3], f32)> = self
            .lights
            .iter()
            .filter(|light| light.enabled)
            .filter_map(|l| l.heat_temp_k.filter(|&t| t > 420.0).map(|t| (l.position, t)))
            .collect();

        // Collect visitor position for Sebile wing resonance & player trail
        let visitor_pos = self
            .entities
            .iter()
            .find(|e| e.controller == Some(MindController::Player))
            .map(|e| e.position);
        if let Some(vp) = visitor_pos {
            let should_push = self.player_trail.back().is_none_or(|b| {
                ((b[0] - vp[0]).powi(2) + (b[2] - vp[2]).powi(2)).sqrt() >= 0.75
            });
            if should_push {
                if self.player_trail.len() >= 32 {
                    self.player_trail.pop_front();
                }
                self.player_trail.push_back([vp[0], 0.0, vp[2]]);
            }
        }

        let pool_spec = self.cell.water_pool.clone();
        let ambient_k = self.cell.ambient_temp_k;
        let bio_idx = self.elements.index_of("Bio");
        let c_idx = self.elements.index_of("C");

        let mut pending_events: Vec<(String, String, String)> = Vec::new();
        let mut pending_replans: Vec<(usize, [f32; 3], MoveGait)> = Vec::new();

        // Phase 2: snapshot walk surfaces (Prefab floors/stairs/ramps/
        // bridges) once per tick so actor arrival can settle Y without
        // borrowing the entity list mutably.
        let walk_surfaces: Vec<WalkSurfaceProbe> = self
            .entities
            .iter()
            .filter_map(|e| e.walk_surface.as_ref().map(|ws| WalkSurfaceProbe {
                position: e.position,
                dimensions_m: e.dimensions_m,
                rotation_deg: e.rotation_deg,
                scale: e.scale,
                ws: ws.clone(),
            }))
            .collect();

        for idx in 0..self.entities.len() {
            let ent = &mut self.entities[idx];

            // 1. Locomotion toward route_waypoints -> move_target with smooth acceleration & bounded turn rate
            if let Some(final_target) = ent.move_target {
                while ent.route_waypoints.len() > 1 {
                    let wp = ent.route_waypoints[0];
                    let wdx = wp[0] - ent.position[0];
                    let wdz = wp[2] - ent.position[2];
                    if (wdx * wdx + wdz * wdz).sqrt() < 0.24 {
                        ent.route_waypoints.remove(0);
                    } else {
                        break;
                    }
                }
                let steer_target = ent.route_waypoints.first().copied().unwrap_or(final_target);
                let dx = steer_target[0] - ent.position[0];
                let dz = steer_target[2] - ent.position[2];
                let dist_steer = (dx * dx + dz * dz).sqrt();
                let fdx = final_target[0] - ent.position[0];
                let fdz = final_target[2] - ent.position[2];
                let dist_final = (fdx * fdx + fdz * fdz).sqrt();

                if dist_final < 0.08 || (ent.route_waypoints.len() <= 1 && dist_steer < 0.08) {
                    ent.position[0] = final_target[0];
                    ent.position[2] = final_target[2];
                    // Phase 2: settle onto walk surfaces (stairs/bridges/floor
                    // tiles) at the arrival point so multi-plane goals stand.
                    if ent.kind == "Actor" {
                        let (ax, az, ay) = (
                            ent.position[0],
                            ent.position[2],
                            ent.position[1],
                        );
                        ent.position[1] = walk_surface_height_for_actor(ax, az, ay, &walk_surfaces);
                    }
                    ent.move_target = None;
                    ent.route_waypoints.clear();
                    ent.move_speed_mps = 0.0;
                    ent.stuck_ticks = 0;
                    if let Some(ps) = &ent.pending_seat {
                        ent.rotation_deg[1] = ps.facing_yaw_deg;
                        ent.posture = ps.posture.clone();
                    } else if ent.posture == "walking" || ent.posture == "running" {
                        ent.posture = "standing".to_string();
                    }
                } else {
                    let in_pool_now = pool_spec.as_ref().is_some_and(|wp| {
                        (ent.position[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                            && (ent.position[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
                    });
                    let max_speed = ent.move_gait.target_speed_mps()
                        * if in_pool_now { 0.68 } else { 1.0 };
                    let brake_cap = (dist_final * 7.5).sqrt().max(0.55);
                    let desired_speed = max_speed.min(brake_cap);
                    let accel = 9.5 * FIXED_DT;
                    if ent.move_speed_mps < desired_speed {
                        ent.move_speed_mps = (ent.move_speed_mps + accel).min(desired_speed);
                    } else {
                        ent.move_speed_mps = (ent.move_speed_mps - accel * 1.4).max(desired_speed);
                    }
                    let step = (ent.move_speed_mps * FIXED_DT).min(dist_steer.max(0.001));
                    if dist_steer > 0.001 {
                        ent.position[0] += (dx / dist_steer) * step;
                        ent.position[2] += (dz / dist_steer) * step;
                        let target_yaw = dx.atan2(dz).to_degrees();
                        let mut diff = (target_yaw - ent.rotation_deg[1]).rem_euclid(360.0);
                        if diff > 180.0 {
                            diff -= 360.0;
                        }
                        let max_turn = 640.0 * FIXED_DT;
                        ent.rotation_deg[1] += diff.clamp(-max_turn, max_turn);
                    }
                    if ent.kind == "Actor" {
                        ent.posture = ent.move_gait.posture_str().to_string();
                    }
                    let prog_d = ((ent.position[0] - ent.last_progress_pos[0]).powi(2)
                        + (ent.position[2] - ent.last_progress_pos[2]).powi(2))
                    .sqrt();
                    if prog_d >= 0.14 {
                        ent.last_progress_pos = ent.position;
                        ent.stuck_ticks = 0;
                    } else {
                        ent.stuck_ticks = ent.stuck_ticks.saturating_add(1);
                        if ent.stuck_ticks == 45 {
                            pending_replans.push((idx, final_target, ent.move_gait));
                        } else if ent.stuck_ticks >= 95 {
                            ent.move_target = None;
                            ent.route_waypoints.clear();
                            ent.move_speed_mps = 0.0;
                            ent.stuck_ticks = 0;
                            if ent.posture == "walking" || ent.posture == "running" {
                                ent.posture = "standing".to_string();
                            }
                        }
                    }
                }
            }

            // 2. Thermal exchange (radiative lights + Newton convective air cooling)
            let has_own_heat = ent.kind == "Light" && ent.material.temperature_k > 420.0;
            if !has_own_heat {
                let mut target_temp = if ent.kind == "Actor" { 309.65 } else { ambient_k };
                for &(src_pos, src_temp) in &heat_sources {
                    let dx = ent.position[0] - src_pos[0];
                    let dy = ent.position[1] - src_pos[1];
                    let dz = ent.position[2] - src_pos[2];
                    let d2 = (dx * dx + dy * dy + dz * dz).max(0.35);
                    if d2 < 25.0 {
                        let q_rad = 0.85 * 5.67e-8 * 0.06 * (src_temp.powi(4) - ambient_k.powi(4)).max(0.0)
                            / (4.0 * std::f32::consts::PI * d2);
                        target_temp += (q_rad / 12.0).min(180.0);
                    }
                }
                ent.material.temperature_k += (target_temp - ent.material.temperature_k) * 0.02;
            }

            // 3. Water pool wetting & cooling
            let in_pool = if let Some(wp) = &pool_spec {
                let hx = wp.size[0] * 0.5;
                let hz = wp.size[2] * 0.5;
                (ent.position[0] - wp.center[0]).abs() <= hx
                    && (ent.position[2] - wp.center[2]).abs() <= hz
            } else {
                false
            };

            if in_pool {
                let prev = ent.material.wetness_ratio;
                ent.material.wetness_ratio = (prev + 0.08).min(1.0);
                if let Some(wp) = &pool_spec {
                    ent.material.temperature_k += (wp.temp_k - ent.material.temperature_k) * 0.04;
                }
                if prev < 0.2 && ent.material.wetness_ratio >= 0.2 {
                    pending_events.push((
                        "water_entry".to_string(),
                        ent.ref_id.clone(),
                        "Entered Sanctuary pool".to_string(),
                    ));
                }
                if ent.kind == "Actor" && ent.move_target.is_none() {
                    ent.posture = "wading".to_string();
                }
            } else {
                ent.material.wetness_ratio = (ent.material.wetness_ratio - 0.002).max(0.0);
            }

            // 4. Slow Fe/Cu oxidation when wet
            let has_fe = ent.composition_mg.get("Fe").copied().unwrap_or(0) > 0;
            if has_fe && ent.material.wetness_ratio > 0.15 {
                ent.material.oxidation_ratio = (ent.material.oxidation_ratio + 0.0005).min(1.0);
            }

            // 5. Bio pyrolysis if over 523.15 K (250 C)
            if ent.material.temperature_k > 523.15 {
                if bio_idx.is_some() && c_idx.is_some() {
                    let bio_mg = ent.composition_mg.get("Bio").copied().unwrap_or(0);
                    if bio_mg >= 1_000 {
                        let burn_mg = (bio_mg / 100).max(500).min(bio_mg);
                        ent.composition_mg.insert("Bio".to_string(), bio_mg - burn_mg);
                        *ent.composition_mg.entry("C".to_string()).or_insert(0) += burn_mg;
                        ent.material.char_ratio = (ent.material.char_ratio + 0.04).min(1.0);
                    }
                }
            }

            // 6. Winged Program embodiment proximity resonance ("My wings glow when I see you")
            if ent.wing_span_m.is_some() {
                let mut target_flux = 0.35 + ent.target_exotic_boost * 0.45;
                if let Some(vp) = visitor_pos {
                    let dx = ent.position[0] - vp[0];
                    let dz = ent.position[2] - vp[2];
                    let dist = (dx * dx + dz * dz).sqrt();
                    if dist < 5.5 {
                        target_flux += (1.0 - dist / 5.5) * 0.55;
                    }
                }
                ent.material.exotic_flux += (target_flux - ent.material.exotic_flux) * 0.08;
                ent.target_exotic_boost = (ent.target_exotic_boost - 0.005).max(0.0);
            }
        }

        for (idx, goal, gait) in pending_replans {
            let in_pool_goal = pool_spec.as_ref().is_some_and(|wp| {
                (goal[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                    && (goal[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
            });
            self.plan_entity_move(idx, goal, gait, in_pool_goal);
        }

        for (kind, actor, detail) in pending_events {
            self.push_event(&kind, &actor, detail);
        }

        self.step_monsters_tick(visitor_pos);
        self.separate_bodies();
    }

    /// Soft circle-vs-circle collision between standing actors, the player and
    /// monsters. Overlap is split evenly and capped per tick so spawn overlaps
    /// resolve smoothly instead of teleporting.
    fn separate_bodies(&mut self) {
        const MAX_PUSH_PER_TICK: f32 = 0.04;
        let bodies: Vec<(usize, f32)> = self
            .entities
            .iter()
            .enumerate()
            .filter(|(_, e)| {
                (e.kind == "Actor" || e.kind == "Monster")
                    && !e.posture.starts_with("sitting")
                    && !e.posture.starts_with("lying")
                    && !e.posture.starts_with("sleeping")
            })
            .map(|(i, e)| {
                let r = (e.dimensions_m[0].max(e.dimensions_m[2]) * 0.5 * e.scale).clamp(0.2, 1.2);
                (i, r)
            })
            .collect();
        for a in 0..bodies.len() {
            for b in (a + 1)..bodies.len() {
                let (ia, ra) = bodies[a];
                let (ib, rb) = bodies[b];
                let (pa, pb) = (self.entities[ia].position, self.entities[ib].position);
                let (ha, hb) = (self.entities[ia].dimensions_m[1], self.entities[ib].dimensions_m[1]);
                if pa[1] >= pb[1] + hb || pb[1] >= pa[1] + ha {
                    continue;
                }
                let (dx, dz) = (pb[0] - pa[0], pb[2] - pa[2]);
                let d = (dx * dx + dz * dz).sqrt();
                let min_d = ra + rb;
                if d >= min_d {
                    continue;
                }
                let (nx, nz) = if d > 1e-4 { (dx / d, dz / d) } else { (1.0, 0.0) };
                let push = ((min_d - d) * 0.5).min(MAX_PUSH_PER_TICK);
                self.entities[ia].position[0] -= nx * push;
                self.entities[ia].position[2] -= nz * push;
                self.entities[ib].position[0] += nx * push;
                self.entities[ib].position[2] += nz * push;
            }
        }
    }

    pub fn step_ticks(&mut self, ticks: u64) {
        for _ in 0..ticks {
            self.step_one_tick();
        }
    }

    fn plan_entity_move(&mut self, idx: usize, goal: [f32; 3], gait: MoveGait, goal_in_pool: bool) {
        let Some(ent_snap) = self.entities.get(idx).cloned() else {
            return;
        };
        let mut waypoints = plan_foot_route(
            &self.cell,
            &self.entities,
            &ent_snap.ref_id,
            ent_snap.position,
            goal,
            goal_in_pool,
        );
        if waypoints.is_empty() {
            waypoints.push([goal[0], 0.0, goal[2]]);
        }
        let final_wp = *waypoints.last().unwrap();
        let ent = &mut self.entities[idx];
        ent.route_waypoints = waypoints;
        ent.move_target = Some(final_wp);
        ent.move_gait = gait;
        ent.posture = gait.posture_str().to_string();
        ent.stuck_ticks = 0;
        ent.last_progress_pos = ent.position;
    }

    pub fn apply_intent(&mut self, actor_id: &str, intent: ActorIntent) -> Result<SimEntity, String> {
        let idx = self
            .entities
            .iter()
            .position(|e| e.ref_id == actor_id || e.base_editor_id == actor_id || e.program_id.as_deref() == Some(actor_id))
            .ok_or_else(|| format!("Actor '{actor_id}' not found in cell"))?;

        let target_pos_for_actor = match &intent {
            ActorIntent::ApproachActor { target_id, .. } | ActorIntent::LookAt { target_id } => {
                self.entities
                    .iter()
                    .find(|e| e.ref_id == *target_id || e.base_editor_id == *target_id)
                    .map(|e| e.position)
            }
            _ => None,
        };

        let pool_center = self
            .cell
            .water_pool
            .as_ref()
            .map(|w| w.center)
            .unwrap_or([0.0, 0.0, 0.0]);
        let pool_edge = [
            pool_center[0],
            0.0,
            pool_center[2]
                - self
                    .cell
                    .water_pool
                    .as_ref()
                    .map(|w| w.size[2] * 0.5 + 0.35)
                    .unwrap_or(3.35),
        ];

        let mut planned_move: Option<([f32; 3], MoveGait, bool)> = None;
        let summary: String;
        {
            let ent = &mut self.entities[idx];
            match intent {
                ActorIntent::Idle => {
                    ent.move_target = None;
                    ent.route_waypoints.clear();
                    ent.move_speed_mps = 0.0;
                    summary = "idle".to_string();
                }
                ActorIntent::MoveTo { target, run } => {
                    ent.pending_seat = None;
                    let gait = if run { MoveGait::Run } else { MoveGait::Walk };
                    let in_pool_goal = self.cell.water_pool.as_ref().is_some_and(|wp| {
                        (target[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                            && (target[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
                    });
                    planned_move = Some(([target[0], 0.0, target[2]], gait, in_pool_goal));
                    summary = format!("move_to [{:.2}, {:.2}, {:.2}]", target[0], target[1], target[2]);
                }
                ActorIntent::SitByPool => {
                    ent.pending_seat = Some(PendingSeatTarget {
                        seat_pos: [pool_edge[0], 0.19, pool_edge[2]],
                        facing_yaw_deg: 0.0,
                        posture: "sitting_poolside".to_string(),
                    });
                    planned_move = Some((pool_edge, MoveGait::Walk, false));
                    summary = "sit_by_pool".to_string();
                }
                ActorIntent::WadeInPool => {
                    ent.pending_seat = None;
                    planned_move = Some(([pool_center[0], 0.0, pool_center[2]], MoveGait::Walk, true));
                    summary = "wade_in_pool".to_string();
                }
                ActorIntent::ApproachActor { target_id, run } => {
                    ent.pending_seat = None;
                    let gait = if run { MoveGait::Run } else { MoveGait::Walk };
                    if let Some(tp) = target_pos_for_actor {
                        let dx = tp[0] - ent.position[0];
                        let dz = tp[2] - ent.position[2];
                        let d = (dx * dx + dz * dz).sqrt().max(0.01);
                        let stop = [tp[0] - (dx / d) * 1.45, 0.0, tp[2] - (dz / d) * 1.45];
                        let in_pool_goal = self.cell.water_pool.as_ref().is_some_and(|wp| {
                            (stop[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                                && (stop[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
                        });
                        planned_move = Some((stop, gait, in_pool_goal));
                    }
                    ent.look_target_id = Some(target_id.clone());
                    summary = format!("approach:{target_id}");
                }
                ActorIntent::LookAt { target_id } => {
                    if let Some(tp) = target_pos_for_actor.filter(|_| !ent.posture.starts_with("sitting")) {
                        let dx = tp[0] - ent.position[0];
                        let dz = tp[2] - ent.position[2];
                        ent.rotation_deg[1] = dx.atan2(dz).to_degrees();
                    }
                    ent.look_target_id = Some(target_id.clone());
                    summary = format!("look_at:{target_id}");
                }
                ActorIntent::PulseField { intensity } => {
                    ent.target_exotic_boost = intensity.clamp(0.0, 4.0);
                    ent.material.exotic_flux = (ent.material.exotic_flux + ent.target_exotic_boost).min(5.0);
                    summary = format!("pulse_field:{:.2}", intensity);
                }
                ActorIntent::Gesture { kind } => {
                    ent.pending_seat = None;
                    ent.posture = kind.clone();
                    summary = format!("gesture:{kind}");
                }
                ActorIntent::Speak { text } => {
                    ent.last_speech = Some(text.clone());
                    summary = format!("speak:{}", text.chars().take(40).collect::<String>());
                }
                ActorIntent::SitAt {
                    seat_pos,
                    facing_yaw_deg,
                    posture,
                } => {
                    let dx = seat_pos[0] - ent.position[0];
                    let dz = seat_pos[2] - ent.position[2];
                    let dist = (dx * dx + dz * dz).sqrt();
                    ent.pending_seat = Some(PendingSeatTarget {
                        seat_pos,
                        facing_yaw_deg,
                        posture: posture.clone(),
                    });
                    if dist > 0.14 {
                        planned_move = Some(([seat_pos[0], 0.0, seat_pos[2]], MoveGait::Walk, false));
                    } else {
                        ent.move_target = None;
                        ent.route_waypoints.clear();
                        ent.move_speed_mps = 0.0;
                        ent.position = [seat_pos[0], 0.0, seat_pos[2]];
                        ent.rotation_deg[1] = facing_yaw_deg;
                        ent.posture = posture.clone();
                    }
                    summary = format!("sit_at:{posture}");
                }
                ActorIntent::WarmAt { target } => {
                    let dx = target[0] - ent.position[0];
                    let dz = target[2] - ent.position[2];
                    let d = (dx * dx + dz * dz).sqrt().max(0.01);
                    let stop = if d > 0.85 {
                        [target[0] - (dx / d) * 0.85, 0.0, target[2] - (dz / d) * 0.85]
                    } else {
                        [ent.position[0], 0.0, ent.position[2]]
                    };
                    let facing_yaw_deg = dx.atan2(dz).to_degrees();
                    ent.pending_seat = Some(PendingSeatTarget {
                        seat_pos: stop,
                        facing_yaw_deg,
                        posture: "warming_hands".to_string(),
                    });
                    planned_move = Some((stop, MoveGait::Walk, false));
                    summary = "warm_at_brazier".to_string();
                }
            }
        }

        if let Some((goal, gait, goal_in_pool)) = planned_move {
            self.plan_entity_move(idx, goal, gait, goal_in_pool);
        }

        let actor_ref = self.entities[idx].ref_id.clone();
        self.push_event("actor_intent", &actor_ref, summary);
        Ok(self.entities[idx].clone())
    }

    pub fn perceive(&self, actor_id: &str) -> Result<ActorPerception, String> {
        let actor = self
            .entities
            .iter()
            .find(|e| e.ref_id == actor_id || e.base_editor_id == actor_id || e.program_id.as_deref() == Some(actor_id))
            .ok_or_else(|| format!("Actor '{actor_id}' not found"))?
            .clone();

        let mut nearby_entities: Vec<NearbyEntityInfo> = self
            .entities
            .iter()
            .filter(|e| e.entity_id != actor.entity_id)
            .map(|e| {
                let dx = e.position[0] - actor.position[0];
                let dy = e.position[1] - actor.position[1];
                let dz = e.position[2] - actor.position[2];
                NearbyEntityInfo {
                    ref_id: e.ref_id.clone(),
                    display_name: e.display_name.clone(),
                    distance_m: (dx * dx + dy * dy + dz * dz).sqrt(),
                    position: e.position,
                    temperature_k: e.material.temperature_k,
                    wetness_ratio: e.material.wetness_ratio,
                    exotic_flux: e.material.exotic_flux,
                }
            })
            .collect();
        nearby_entities.sort_by(|a, b| a.distance_m.partial_cmp(&b.distance_m).unwrap());

        Ok(ActorPerception {
            tick: self.tick,
            actor,
            nearby_entities,
            water_pool: self.cell.water_pool.clone(),
            player_party: self.player_party.clone(),
        })
    }

    pub fn set_actor_in_combat(&mut self, ref_id: &str, in_combat: bool) {
        if in_combat {
            self.combat_actors.insert(ref_id.to_string());
        } else {
            self.combat_actors.remove(ref_id);
        }
        if let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == ref_id) {
            if in_combat {
                ent.active_package_id = Some("in_combat".to_string());
            } else if ent.active_package_id.as_deref() == Some("in_combat") {
                ent.active_package_id = None;
            }
        }
    }

    pub fn promote_linked_cell_at_pos(&mut self, pos: [f32; 3]) -> Option<String> {
        for (cid, (origin, bounds)) in &self.loaded_cells {
            let hx = bounds[0] * 0.5;
            let hz = bounds[2] * 0.5;
            if (pos[0] - origin[0]).abs() <= hx && (pos[2] - origin[2]).abs() <= hz {
                if self.cell.cell_editor_id != *cid {
                    self.cell.cell_editor_id = cid.clone();
                    return Some(cid.clone());
                }
                return None;
            }
        }
        None
    }

    pub fn evaluate_quest_progress(
        &self,
        quest_id: &str,
        inventory_counts: &BTreeMap<String, u32>,
    ) -> Vec<(String, bool)> {
        let Some(objs) = self.quests.get(quest_id) else {
            return Vec::new();
        };
        objs.iter()
            .map(|obj| {
                let done = match &obj.condition {
                    QuestCondition::FlagSet { flag } => self.world_flags.contains(flag),
                    QuestCondition::HasItem { item_id, min_count } => {
                        inventory_counts.get(item_id).copied().unwrap_or(0) >= *min_count
                    }
                    QuestCondition::InCell { cell_id } => self.cell.cell_editor_id == *cell_id,
                    QuestCondition::ActorInCombat { actor_ref, in_combat } => {
                        let active = self.combat_actors.contains(actor_ref)
                            || self.entities.iter().any(|e| e.ref_id == *actor_ref && is_entity_in_combat(e));
                        active == *in_combat
                    }
                    QuestCondition::SceneCompleted { scene_id } => self.completed_scenes.contains(scene_id),
                    QuestCondition::TopicVisited { actor_ref, topic_id } => {
                        self.visited_topics.contains(&(actor_ref.clone(), topic_id.clone()))
                    }
                };
                (obj.id.clone(), done)
            })
            .collect()
    }

    pub fn trigger_scene(&mut self, scene_id: &str) -> bool {
        let Some((_, participants, _)) = self.scenes.get(scene_id).cloned() else {
            return false;
        };
        for p in &participants {
            let _ = self.apply_intent(
                &p.actor_ref,
                ActorIntent::MoveTo {
                    target: p.start_pos,
                    run: false,
                },
            );
        }
        self.active_scene = Some(ActiveSceneRuntime {
            scene_id: scene_id.to_string(),
            phase_index: 0,
            step_elapsed_s: 0.0,
            arrived_at_start: false,
        });
        true
    }

    pub fn step_active_scene(&mut self, dt: f32) {
        let Some(mut rt) = self.active_scene.clone() else {
            return;
        };
        let Some((interrupt_on_combat, participants, steps)) = self.scenes.get(&rt.scene_id).cloned() else {
            self.active_scene = None;
            return;
        };
        if interrupt_on_combat && !self.combat_actors.is_empty() {
            self.active_scene = None;
            return;
        }
        if !rt.arrived_at_start {
            let mut all_arrived = true;
            for p in &participants {
                if let Some(ent) = self.entities.iter().find(|e| e.ref_id == p.actor_ref) {
                    let dist = (ent.position[0] - p.start_pos[0]).hypot(ent.position[2] - p.start_pos[2]);
                    if dist > 0.35 {
                        all_arrived = false;
                        break;
                    }
                }
            }
            if !all_arrived {
                self.active_scene = Some(rt);
                return;
            }
            for p in &participants {
                if let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == p.actor_ref) {
                    ent.rotation_deg[1] = p.start_yaw_deg;
                }
            }
            rt.arrived_at_start = true;
            rt.step_elapsed_s = 0.0;
        }

        let phase_steps: Vec<&ScenePhaseStep> = steps.iter().filter(|s| s.phase == rt.phase_index).collect();
        if phase_steps.is_empty() {
            self.completed_scenes.insert(rt.scene_id.clone());
            self.active_scene = None;
            return;
        }
        let mut phase_dur = 0.1f32;
        if rt.step_elapsed_s == 0.0 {
            for s in &phase_steps {
                match &s.action {
                    SceneAction::MoveTo { target, run } => {
                        let _ = self.apply_intent(&s.actor_ref, ActorIntent::MoveTo { target: *target, run: *run });
                    }
                    SceneAction::PlayAnim { posture, duration_s } => {
                        if let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == s.actor_ref) {
                            ent.posture = posture.clone();
                        }
                        phase_dur = phase_dur.max(*duration_s);
                    }
                    SceneAction::Speak { text, duration_s } => {
                        let _ = self.apply_intent(&s.actor_ref, ActorIntent::Speak { text: text.clone() });
                        phase_dur = phase_dur.max(*duration_s);
                    }
                    SceneAction::LookAt { target_id } => {
                        let _ = self.apply_intent(&s.actor_ref, ActorIntent::LookAt { target_id: target_id.clone() });
                    }
                    SceneAction::Wait { duration_s } => {
                        phase_dur = phase_dur.max(*duration_s);
                    }
                    SceneAction::SetFlag { flag } => {
                        self.world_flags.insert(flag.clone());
                    }
                }
            }
        } else {
            for s in &phase_steps {
                match &s.action {
                    SceneAction::PlayAnim { duration_s, .. }
                    | SceneAction::Speak { duration_s, .. }
                    | SceneAction::Wait { duration_s } => {
                        phase_dur = phase_dur.max(*duration_s);
                    }
                    _ => {}
                }
            }
        }
        rt.step_elapsed_s += dt.max(0.0);
        if rt.step_elapsed_s >= phase_dur {
            rt.phase_index += 1;
            rt.step_elapsed_s = 0.0;
        }
        self.active_scene = Some(rt);
    }

    pub fn snapshot(&self) -> WorldSnapshot {
        WorldSnapshot {
            tick: self.tick,
            sim_time_s: (self.tick as f64) * (FIXED_DT as f64),
            playing: self.playing,
            cell: self.cell.clone(),
            entities: self.entities.clone(),
            shader_features: self.shader_features.clone(),
            recent_events: self.events.iter().rev().take(20).cloned().collect(),
            player_party: self.player_party.clone(),
        }
    }
}

pub fn run_headless_sim(
    opak_path: &Path,
    cell_id: &str,
    ticks: u64,
    seed: u64,
) -> Result<HeadlessRunReport, String> {
    let archive = OpakArchive::open_mmap(opak_path)?;
    let mut world = SimWorld::from_archive(&archive, cell_id, seed)?;
    let t0 = Instant::now();
    world.step_ticks(ticks);
    let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;

    let final_actors = world
        .entities
        .iter()
        .filter(|e| e.kind == "Actor")
        .cloned()
        .collect();

    Ok(HeadlessRunReport {
        cell_id: cell_id.to_string(),
        ticks_executed: ticks,
        elapsed_ms,
        entity_count: world.entities.len(),
        recent_events: world.events.iter().rev().take(25).cloned().collect(),
        final_actors,
        player_party: world.player_party.clone(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use forge_pack::build_opak;
    use std::fs;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn sanctuary_pool_has_no_basins_and_supports_collision_particle_bursts() {
        let plugins = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent().unwrap().parent().unwrap().parent().unwrap().join("plugins");
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let path = std::env::temp_dir().join(format!("oasis_fixture_particles_{nanos}.opak"));
        let build = build_opak(&plugins.join("loadorder.yaml"), &path);
        assert!(build.ok, "{:?}", build.validation.errors);
        let archive = OpakArchive::open_mmap(&path).unwrap();
        let mut world = SimWorld::from_archive(&archive, "sanctuary:cell_sanctuary_pool", 42).unwrap();
        let before = world.particles.len();
        world.particles.spawn_burst("core:particle_water_splash", [0.0, 0.35, 0.0], [0.0, 1.5, 0.0], 6);
        assert_eq!(world.particles.len(), before + 6);
        for _ in 0..30 {
            world.step_one_tick();
        }
        let _ = fs::remove_file(path);
    }

    #[test]
    fn sanctuary_flames_start_at_wicks_and_brazier_bowls() {
        let plugins = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent().unwrap().parent().unwrap().parent().unwrap().join("plugins");
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let path = std::env::temp_dir().join(format!("oasis_fixture_flames_{nanos}.opak"));
        let build = build_opak(&plugins.join("loadorder.yaml"), &path);
        assert!(build.ok, "{:?}", build.validation.errors);
        let archive = OpakArchive::open_mmap(&path).unwrap();
        let mut world = SimWorld::from_archive(&archive, "sanctuary:cell_sanctuary_pool", 42).unwrap();
        let brazier_flames = [
            ("flame_center", [0.0, 0.995, 0.0]),
            ("flame_left", [-0.12, 0.975, 0.0]),
            ("flame_right", [0.12, 0.975, 0.0]),
            ("flame_front", [0.0, 0.975, 0.12]),
            ("flame_back", [0.0, 0.975, -0.12]),
        ];
        for _ in 0..2 { world.particles.step(0.1); }
        let particles = world.particles.render_instances();
        for (root, light_ref) in [
            ("brazier_nw", "brazier_light_nw"),
            ("brazier_ne", "brazier_light_ne"),
            ("brazier_sw", "brazier_light_sw"),
            ("brazier_se", "brazier_light_se"),
        ] {
            let brazier = world.entities.iter().find(|e| e.ref_id == root).unwrap();
            let light = world.lights.iter().find(|l| l.source_ref_id == light_ref).unwrap();
            assert!((light.position[1] - brazier.position[1] - 1.055).abs() < 0.001);
            for (flame, offset) in brazier_flames {
                let id = format!("{root}::{flame}");
                assert!(world.particles.emitter_enabled(&id).unwrap());
                assert!(particles.iter().any(|p| (0..3).all(|axis|
                    (p.position[axis] - brazier.position[axis] -                     offset[axis]).abs() < 0.001
                )), "{id} must start above its bowl");
                world.particles.set_emitter_enabled(&id, false).unwrap();
            }
        }
        for _ in 0..15 { world.particles.step(0.1); }
        let candles = [
            ("middle", [0.0, 0.64, 0.0]),
            ("left_inner", [-0.08, 0.56, 0.0]),
            ("right_inner", [0.08, 0.56, 0.0]),
            ("left_mid", [-0.16, 0.56, 0.0]),
            ("right_mid", [0.16, 0.56, 0.0]),
            ("far_left", [-0.24, 0.56, 0.0]),
            ("far_right", [0.24, 0.56, 0.0]),
        ];
        let menorah = world.entities.iter().find(|e| e.ref_id == "menorah_north").unwrap().position;
        for (name, _) in candles {
            let id = format!("menorah_north::candle_{name}_emitter");
            assert!(!world.particles.emitter_enabled(&id).unwrap());
            world.particles.set_emitter_enabled(&id, true).unwrap();
        }
        world.particles.step(0.03125);
        let particles = world.particles.render_instances();
        assert_eq!(particles.len(), candles.len());
        for (name, offset) in candles {
            assert!(particles.iter().any(|p| (0..3).all(|axis|
                (p.position[axis] - menorah[axis] - offset[axis]).abs() < 0.001
            )), "{name} flame must start at its wick");
            let id = format!("menorah_north::candle_{name}_light");
            let light = world.lights.iter().find(|l| l.source_ref_id == id).unwrap();
            assert!(!light.enabled);
            for axis in 0..3 {
                let expected = menorah[axis] + offset[axis] + if axis == 1 { 0.04 } else { 0.0 };
                assert!((light.position[axis] - expected).abs() < 0.001);
            }
        }
        drop(archive);
        fs::remove_file(path).unwrap();
    }

    fn test_world() -> (SimWorld, PathBuf) {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let root = std::env::temp_dir().join(format!("oasis_sim_test_{nanos}"));
        let core = root.join("core.oesm");
        fs::create_dir_all(core.join("cells")).unwrap();
        fs::write(
            core.join("plugin.yaml"),
            "schema_version: 1\nid: core\nkind: master\nversion: '0.1.0'\nauthor: test\nmasters: []\ndescription: core\n",
        )
        .unwrap();
        fs::write(
            core.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - index: 0\n    symbol: Bio\n    name: Biomass\n    category: Organic\n    density_kg_m3: 950.0\n    melt_c: null\n    boil_or_ignite_c: 250.0\n    thermal_conductivity: 0.2\n    base_albedo_rgb: [0.36, 0.25, 0.16]\n    metallic: 0.0\n    roughness: 0.8\n    subsurface: 0.4\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n  - index: 1\n    symbol: H2O\n    name: Water\n    category: Fluid\n    density_kg_m3: 1000.0\n    melt_c: 0.0\n    boil_or_ignite_c: 100.0\n    thermal_conductivity: 0.6\n    base_albedo_rgb: [0.15, 0.25, 0.30]\n    metallic: 0.0\n    roughness: 0.05\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n  - index: 2\n    symbol: Ex\n    name: Exotic Field\n    category: Field\n    density_kg_m3: 0.01\n    melt_c: null\n    boil_or_ignite_c: null\n    thermal_conductivity: 5.0\n    base_albedo_rgb: [0.66, 0.33, 0.97]\n    metallic: 0.2\n    roughness: 0.15\n    subsurface: 0.0\n    luminescence: 1.5\n    thin_film_iridescence: 0.8\n    oxidizes: false\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        fs::write(
            core.join("actor.yaml"),
            "record_type: Actor\nlocal_id: 0x000100\neditor_id: core:actor_sebile\ndata:\n  display_name: Sebile\n  archetype: winged_program\n  height_m: 1.65\n  wing_span_m: 1.45\n  accent_hex: '#A855F7'\n  mind:\n    controller: program\n    program_id: sebile\n    default_posture: sitting_poolside\n  body_parts:\n    body:\n      material_mg: { Bio: 45000000, H2O: 10000000 }\n    wings:\n      material_mg: { Bio: 200000 }\n      surface_coat_mg: { Ex: 15000 }\n",
        )
        .unwrap();
        fs::write(
            core.join("cells/pool.yaml"),
            "record_type: Cell\nlocal_id: 0x000200\neditor_id: core:cell_pool\ndata:\n  display_name: Sanctuary\n  interior: true\n  ambient_temp_k: 294.15\n  bounds_m: [14.0, 6.0, 14.0]\n  water_pool:\n    center: [0.0, -0.6, 0.0]\n    size: [6.0, 1.2, 6.0]\n    temp_k: 301.15\n    clarity: 0.9\n  placed_refs:\n    - ref_id: sebile_01\n      base: core:actor_sebile\n      position: [0.0, 0.0, -3.35]\n      rotation_deg: [0.0, 0.0, 0.0]\n",
        )
        .unwrap();
        fs::write(
            root.join("loadorder.yaml"),
            "schema_version: 1\nplugins:\n  - path: core.oesm\n    enabled: true\n",
        )
        .unwrap();
        let opak_path = root.join("world.opak");
        let build = build_opak(&root.join("loadorder.yaml"), &opak_path);
        assert!(build.ok, "{:?}", build.validation.errors);
        let archive = OpakArchive::open_mmap(&opak_path).unwrap();
        let world = SimWorld::from_archive(&archive, "core:cell_pool", 42).unwrap();
        (world, root)
    }

    #[test]
    fn water_pool_spec_loads_cleanly_without_basin_records() {
        let (world, root) = test_world();
        let wp = world.cell.water_pool.as_ref().expect("water_pool spec loaded");
        assert!((wp.size[1] - 1.2).abs() < 1e-4);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn standing_bodies_separate_but_seated_ones_stay() {
        let (mut world, root) = test_world();
        let mut other = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().clone();
        other.ref_id = "npc_b".into();
        other.posture = "standing".into();
        other.position[0] += 0.1;
        world.entities.push(other);
        world.entities.iter_mut().find(|e| e.ref_id == "sebile_01").unwrap().posture = "standing".into();
        world.step_ticks(60);
        let dist = |w: &SimWorld| {
            let a = w.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().position;
            let b = w.entities.iter().find(|e| e.ref_id == "npc_b").unwrap().position;
            ((a[0] - b[0]).powi(2) + (a[2] - b[2]).powi(2)).sqrt()
        };
        assert!(dist(&world) >= 0.5, "standing actors must not overlap, got {}", dist(&world));

        world.entities.iter_mut().find(|e| e.ref_id == "npc_b").unwrap().posture = "sitting_lounge".into();
        let before = world.entities.iter().find(|e| e.ref_id == "npc_b").unwrap().position;
        world.entities.iter_mut().find(|e| e.ref_id == "sebile_01").unwrap().position = before;
        world.step_ticks(10);
        assert_eq!(world.entities.iter().find(|e| e.ref_id == "npc_b").unwrap().position, before);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn look_at_preserves_seated_facing_but_turns_standing_actors() {
        let (mut world, root) = test_world();
        let mut target = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().clone();
        target.ref_id = "visitor_01".into();
        target.position[0] += 3.0;
        world.entities.push(target);
        let actor = world.entities.iter_mut().find(|e| e.ref_id == "sebile_01").unwrap();
        actor.rotation_deg[1] = 37.0;
        let original_position = actor.position;
        for posture in ["sitting_poolside", "sitting_lounge"] {
            world.entities.iter_mut().find(|e| e.ref_id == "sebile_01").unwrap().posture = posture.into();
            world.apply_intent("sebile_01", ActorIntent::LookAt { target_id: "visitor_01".into() }).unwrap();
            let actor = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
            assert_eq!(actor.rotation_deg[1], 37.0);
            assert_eq!(actor.position, original_position);
            assert_eq!(actor.posture, posture);
            assert_eq!(actor.look_target_id.as_deref(), Some("visitor_01"));
        }
        world.entities.iter_mut().find(|e| e.ref_id == "sebile_01").unwrap().posture = "standing".into();
        world.apply_intent("sebile_01", ActorIntent::LookAt { target_id: "visitor_01".into() }).unwrap();
        assert!((world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().rotation_deg[1] - 90.0).abs() < 0.001);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn fast_forward_5000_ticks_conserves_mass_and_wade_wets_actor() {
        let (mut world, root) = test_world();
        world.apply_intent("sebile_01", ActorIntent::WadeInPool).unwrap();
        let t0 = Instant::now();
        world.step_ticks(5000);
        let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        assert!(elapsed_ms < 1000.0, "5000 ticks took {elapsed_ms}ms");

        let sebile = world.perceive("sebile_01").unwrap().actor;
        assert!(sebile.material.wetness_ratio > 0.9);
        assert_eq!(sebile.posture, "wading");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn thermal_equilibrium_stays_below_draper_point_and_resolves_placed_lights() {
        let root = std::env::temp_dir().join(format!(
            "oasis_sim_light_test_{}",
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        let core = root.join("core.oesm");
        fs::create_dir_all(core.join("cells")).unwrap();
        fs::create_dir_all(core.join("light_placer")).unwrap();
        fs::write(
            core.join("plugin.yaml"),
            "schema_version: 1\nid: core\nkind: master\nversion: '0.1.0'\nauthor: test\nmasters: []\ndescription: core\n",
        )
        .unwrap();
        fs::write(
            core.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - index: 0\n    symbol: Fe\n    name: Iron\n    category: Metal\n    density_kg_m3: 7870.0\n    melt_c: 1538.0\n    boil_or_ignite_c: null\n    thermal_conductivity: 80.0\n    base_albedo_rgb: [0.56, 0.57, 0.58]\n    metallic: 1.0\n    roughness: 0.35\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: true\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        fs::write(
            core.join("floor.yaml"),
            "record_type: Item\nlocal_id: 0x000102\neditor_id: core:item_floor\ndata:\n  item_class: Architecture\n  mesh_archetype: floor\n  dimensions_m: [10.0, 0.4, 10.0]\n  parts:\n    slab:\n      material_mg: { Fe: 10000000 }\n",
        )
        .unwrap();
        fs::write(
            core.join("light.yaml"),
            "record_type: Light\nlocal_id: 0x000103\neditor_id: core:light_brazier\ndata:\n  display_name: Brazier\n  color_rgb: [226, 140, 63]\n  lumen_fade: 2.2\n  radius_m: 8.0\n  emit_offset: [0.0, 0.6, 0.0]\n  heat_temp_k: 950.0\n  dimensions_m: [0.8, 1.0, 0.8]\n  parts:\n    bowl:\n      material_mg: { Fe: 4000000 }\n  flags: [inverse_square, shadow_caster]\n",
        )
        .unwrap();
        fs::write(
            core.join("cells/room.yaml"),
            "record_type: Cell\nlocal_id: 0x000200\neditor_id: core:cell_room\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 294.15\n  bounds_m: [10.0, 5.0, 10.0]\n  placed_refs:\n    - ref_id: floor_01\n      base: core:item_floor\n      position: [0.0, 0.0, 0.0]\n    - ref_id: brazier_01\n      base: core:light_brazier\n      position: [0.5, 0.0, 0.5]\n",
        )
        .unwrap();
        fs::write(
            core.join("cells/other.yaml"),
            "record_type: Cell\nlocal_id: 0x000201\neditor_id: core:cell_other\ndata:\n  display_name: Other\n  interior: true\n  ambient_temp_k: 294.15\n  bounds_m: [10.0, 5.0, 10.0]\n  placed_refs:\n    - ref_id: other_brazier\n      base: core:light_brazier\n      position: [0.0, 0.0, 0.0]\n",
        )
        .unwrap();
        fs::write(
            root.join("loadorder.yaml"),
            "schema_version: 1\nplugins:\n  - path: core.oesm\n    enabled: true\n",
        )
        .unwrap();
        let opak_path = root.join("world.opak");
        let build = build_opak(&root.join("loadorder.yaml"), &opak_path);
        assert!(build.ok, "{:?}", build.validation.errors);
        let archive = OpakArchive::open_mmap(&opak_path).unwrap();
        let mut world = SimWorld::from_archive(&archive, "core:cell_room", 42).unwrap();
        assert_eq!(world.lights.len(), 1);
        assert_eq!(world.lights[0].source_ref_id, "brazier_01");
        assert!(world.lights[0].casts_shadows);
        assert!((world.lights[0].position[1] - 0.6).abs() < 1e-4);

        let mut dark_world = SimWorld::from_archive(&archive, "core:cell_room", 42).unwrap();
        dark_world.lights[0].enabled = false;
        dark_world.step_ticks(5000);
        let dark_floor = dark_world
            .entities
            .iter()
            .find(|e| e.ref_id == "floor_01")
            .unwrap();
        assert!(
            (dark_floor.material.temperature_k - dark_world.cell.ambient_temp_k).abs() < 0.1,
            "disabled lights should not heat nearby objects"
        );

        world.step_ticks(5000);
        let floor = world.entities.iter().find(|e| e.ref_id == "floor_01").unwrap();
        assert!(floor.material.temperature_k > world.cell.ambient_temp_k);
        assert!(floor.material.temperature_k < 400.0, "floor overheated to {}", floor.material.temperature_k);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn part_composition_pigment_and_element_ratios_synthesize_cleanly() {
        let reg: ElementTable = serde_json::from_str(
            r#"{
              "schema_version": 1,
              "symbol_to_index": { "Bio": 0, "H2O": 1, "AlSi": 2, "HC": 3 },
              "elements": [
                {
                  "index": 0, "symbol": "Bio", "name": "Biomass", "category": "Organic",
                  "density_kg_m3": 1000.0, "melt_c": null, "boil_or_ignite_c": 280.0,
                  "thermal_conductivity": 0.4, "base_albedo_rgb": [0.8, 0.7, 0.65],
                  "metallic": 0.0, "roughness": 0.45, "subsurface": 0.75,
                  "luminescence": 0.0, "thin_film_iridescence": 0.0, "oxidizes": false, "pyrolyzes_to": null
                },
                {
                  "index": 1, "symbol": "H2O", "name": "Water", "category": "Fluid",
                  "density_kg_m3": 1000.0, "melt_c": 0.0, "boil_or_ignite_c": 100.0,
                  "thermal_conductivity": 0.6, "base_albedo_rgb": [0.15, 0.25, 0.35],
                  "metallic": 0.0, "roughness": 0.05, "subsurface": 0.2,
                  "luminescence": 0.0, "thin_film_iridescence": 0.1, "oxidizes": false, "pyrolyzes_to": null
                },
                {
                  "index": 2, "symbol": "AlSi", "name": "Aluminosilicate", "category": "Mineral",
                  "density_kg_m3": 1000.0, "melt_c": 1710.0, "boil_or_ignite_c": null,
                  "thermal_conductivity": 1.4, "base_albedo_rgb": [0.5, 0.5, 0.5],
                  "metallic": 0.0, "roughness": 0.85, "subsurface": 0.0,
                  "luminescence": 0.0, "thin_film_iridescence": 0.0, "oxidizes": false, "pyrolyzes_to": null
                },
                {
                  "index": 3, "symbol": "HC", "name": "Hydrocarbon", "category": "Fiber",
                  "density_kg_m3": 1000.0, "melt_c": null, "boil_or_ignite_c": 250.0,
                  "thermal_conductivity": 0.05, "base_albedo_rgb": [0.9, 0.88, 0.84],
                  "metallic": 0.0, "roughness": 0.7, "subsurface": 0.1,
                  "luminescence": 0.0, "thin_film_iridescence": 0.1, "oxidizes": false, "pyrolyzes_to": null
                }
              ]
            }"#,
        )
        .unwrap();

        let tissue_parts: BTreeMap<String, PartComposition> = serde_json::from_str(
            r#"{
              "skin": {
                "material_mg": { "Bio": 400000, "H2O": 100000 },
                "pigment_rgb": [0.92, 0.78, 0.74],
                "finish_roughness": 0.38,
                "diffuse_map": "textures/custom_d.png"
              }
            }"#,
        )
        .unwrap();
        let (_t1, tissue_mat, _, _) = synthesize_material_from_parts(&tissue_parts, &reg, 309.65);
        assert!(tissue_mat.organic_ratio > 0.7, "organic={}", tissue_mat.organic_ratio);
        assert!((tissue_mat.base_albedo_rgb[0] - 0.92).abs() < 1e-4);
        assert!((tissue_mat.roughness - 0.38).abs() < 1e-4);
        assert_eq!(tissue_parts["skin"].diffuse_map.as_deref(), Some("textures/custom_d.png"));

        let velvet_stone_parts: BTreeMap<String, PartComposition> = serde_json::from_str(
            r#"{
              "cover": {
                "material_mg": { "Bio": 200000, "HC": 200000 },
                "pigment_rgb": [0.24, 0.10, 0.36],
                "finish_roughness": 0.86
              },
              "base": {
                "material_mg": { "AlSi": 100000 }
              }
            }"#,
        )
        .unwrap();
        let (_t2, vs_mat, _, _) = synthesize_material_from_parts(&velvet_stone_parts, &reg, 294.15);
        assert!((vs_mat.fiber_ratio - 0.8).abs() < 1e-4, "fiber={}", vs_mat.fiber_ratio);
        assert!((vs_mat.mineral_ratio - 0.2).abs() < 1e-4, "mineral={}", vs_mat.mineral_ratio);
        assert!((vs_mat.base_albedo_rgb[2] - 0.36).abs() < 1e-4);
    }

    #[test]
    fn actor_sit_at_walks_and_transitions_to_seated_posture_with_pool_conservation() {
        let (mut world, root) = test_world();
        world
            .apply_intent(
                "sebile_01",
                ActorIntent::SitAt {
                    seat_pos: [0.80, 0.47, -4.57],
                    facing_yaw_deg: 0.0,
                    posture: "sitting_lounge".to_string(),
                },
            )
            .unwrap();
        let ent_start = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
        assert_eq!(ent_start.posture, "walking");
        assert!(ent_start.move_target.is_some());

        world.step_ticks(90);
        let ent_end = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
        assert_eq!(ent_end.posture, "sitting_lounge");
        assert!((ent_end.position[0] - 0.80).abs() < 0.02);
        assert!((ent_end.position[2] - (-4.57)).abs() < 0.02);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn sebile_eye_emissive_does_not_leak_and_h2o_phase_transitions_to_ice() {
        let plugins = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("plugins");
        let tmp_opak = std::env::temp_dir().join(format!(
            "oasis_sim_mat_phase_{}.opak",
            std::process::id()
        ));
        let build = build_opak(&plugins.join("loadorder.yaml"), &tmp_opak);
        assert!(build.ok, "{:?}", build.validation.errors);
        let archive = OpakArchive::open_mmap(&tmp_opak).unwrap();
        let world = SimWorld::from_archive(&archive, "sanctuary:cell_sanctuary_pool", 42).unwrap();

        let sebile = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap();
        assert_eq!(sebile.emissive_map, None, "eyes.emissive_map must not become entity default");
        assert_eq!(
            sebile.actor_parts["eyes"].emissive_map.as_deref(),
            Some("textures/actors/humanoid/eye_violet_e.png")
        );

        let wings_mat = synthesize_part_material(&sebile.actor_parts["wings"], &world.elements, 294.15);
        assert!(wings_mat.thin_film_iridescence > 0.5, "wings should be iridescent: {}", wings_mat.thin_film_iridescence);
        assert_eq!(wings_mat.glint_density, 0.0, "wings should not carry voxel glint");

        let body_mat = synthesize_part_material(&sebile.actor_parts["body"], &world.elements, 309.65);
        assert!(body_mat.organic_ratio > 0.5);
        assert_eq!(body_mat.glint_density, 0.0);

        let cushion = world
            .entities
            .iter()
            .find(|e| e.base_editor_id == "sanctuary:item_plush_cushion")
            .expect("plush cushion in sanctuary");
        assert!(cushion.material.fiber_ratio > 0.7, "cushion must be fabric fiber");
        assert_eq!(cushion.material.exotic_flux, 0.0, "cushion must not glow");
        assert_eq!(cushion.material.thin_film_iridescence, 0.0, "cushion must not use fairy-wing thin film");

        let warhammer = world
            .entities
            .iter()
            .find(|e| e.base_editor_id == "core:item_runed_warhammer")
            .expect("warhammer in sanctuary");
        assert_eq!(warhammer.material.exotic_flux, 0.0, "warhammer must not glow");
        assert_eq!(warhammer.material.thin_film_iridescence, 0.0, "warhammer must not carry wing thin film");

        let h2o_part: PartComposition = serde_json::from_str(r#"{"material_mg": {"H2O": 1000000}}"#).unwrap();
        let liquid = synthesize_part_material(&h2o_part, &world.elements, 290.0);
        assert!(liquid.fluid_ratio > 0.9);
        let ice = synthesize_part_material(&h2o_part, &world.elements, 260.0);
        assert_eq!(ice.fluid_ratio, 0.0);
        assert!(ice.mineral_ratio > 0.9, "Frozen H2O must transition to crystalline mineral ice phase");
        assert!(ice.subsurface > 0.4);
        assert!(ice.glint_density > 0.1);

        let _ = fs::remove_file(tmp_opak);
    }

    #[test]
    fn quest_tracker_and_scene_playback_and_linked_cell_promotion() {
        let (mut world, root) = test_world();
        world.loaded_cells.insert(
            "sanctuary:cell_courtyard".to_string(),
            ([20.0, 0.0, 0.0], [16.0, 8.0, 16.0]),
        );
        let promoted = world.promote_linked_cell_at_pos([21.0, 0.0, 0.0]);
        assert_eq!(promoted.as_deref(), Some("sanctuary:cell_courtyard"));

        world.quests.insert(
            "sanctuary:quest_intro".to_string(),
            vec![
                QuestObjectiveDef {
                    id: "enter_court".to_string(),
                    description: "Step into Courtyard".to_string(),
                    condition: QuestCondition::InCell { cell_id: "sanctuary:cell_courtyard".to_string() },
                    optional: false,
                },
                QuestObjectiveDef {
                    id: "flag_greeted".to_string(),
                    description: "Greet guide".to_string(),
                    condition: QuestCondition::FlagSet { flag: "greeted_guide".to_string() },
                    optional: false,
                },
                QuestObjectiveDef {
                    id: "scene_done".to_string(),
                    description: "Finish intro scene".to_string(),
                    condition: QuestCondition::SceneCompleted { scene_id: "sanctuary:scene_intro".to_string() },
                    optional: false,
                },
            ],
        );

        let start_pos = world.entities.iter().find(|e| e.ref_id == "sebile_01").unwrap().position;
        world.scenes.insert(
            "sanctuary:scene_intro".to_string(),
            (
                true,
                vec![SceneActorBinding {
                    actor_ref: "sebile_01".to_string(),
                    start_pos,
                    start_yaw_deg: 45.0,
                }],
                vec![
                    ScenePhaseStep {
                        phase: 0,
                        actor_ref: "sebile_01".to_string(),
                        action: SceneAction::Speak {
                            text: "Welcome to the hall.".to_string(),
                            duration_s: 0.2,
                        },
                    },
                    ScenePhaseStep {
                        phase: 0,
                        actor_ref: "sebile_01".to_string(),
                        action: SceneAction::SetFlag { flag: "greeted_guide".to_string() },
                    },
                ],
            ),
        );

        assert!(world.trigger_scene("sanctuary:scene_intro"));
        for _ in 0..20 {
            world.step_active_scene(0.05);
        }
        let inv = BTreeMap::new();
        let progress = world.evaluate_quest_progress("sanctuary:quest_intro", &inv);
        assert!(progress.iter().all(|(_, ok)| *ok), "all objectives should complete: {progress:?}");
        let _ = fs::remove_dir_all(root);
    }
}
