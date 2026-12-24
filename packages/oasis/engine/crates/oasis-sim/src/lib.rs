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
    resolve_activator_attachments, BehaviorStep, CellMonsterSpawnRule, ColliderDef,
    ColliderShapeDef, CompiledPluginInfo, DialogueTopicRule, DoorWarpSpec, FlickerCurve,
    FoliagePatchDef, InlineLight, InlineParticle, LightFlag, LightKind, MindController,
    PackageProcedure, PartComposition, PlacedRef, QuestCondition, QuestObjectiveDef,
    ResolvedRecordData, SceneAction, SceneActorBinding, ScenePhaseStep, SlmBrainConfig,
    WaterPoolSpec,
};
use rand_chacha::ChaCha8Rng;
use rand_core::{RngCore, SeedableRng};
use serde::{Deserialize, Serialize};

pub(crate) fn rng_f32_01(rng: &mut ChaCha8Rng) -> f32 {
    (rng.next_u32() as f64 / (u32::MAX as f64)) as f32
}

pub(crate) fn rng_range_f32(rng: &mut ChaCha8Rng, min: f32, max: f32) -> f32 {
    if max <= min {
        min
    } else {
        min + (max - min) * rng_f32_01(rng)
    }
}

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

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct FloatingFloraInstance {
    pub id: String,
    pub spec_id: String,
    pub mesh_path: String,
    pub position: [f32; 3],
    pub velocity_xz: [f32; 2],
    pub yaw_deg: f32,
    pub scale: f32,
    pub phase: f32,
    pub bob_amplitude_m: f32,
    pub wake_push_radius_m: f32,
    pub pigment_rgb: [f32; 3],
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct EquippedApparelSlot {
    pub slot: String,
    pub item_id: String,
    pub mesh_path: String,
    pub pigment_rgb: [f32; 3],
    #[serde(default)]
    pub metallic: f32,
    pub finish_roughness: f32,
    pub thin_film: f32,
    #[serde(default)]
    pub emissive: f32,
    pub diffuse_map: Option<String>,
    #[serde(default)]
    pub emissive_map: Option<String>,
    #[serde(default)]
    pub hide_slots: Vec<String>,
    #[serde(default)]
    pub cloth_sim: Option<oasis_core::records::ClothSimConfig>,
    #[serde(default)]
    pub jiggle_enabled: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ApparelCatalogEntry {
    pub item_id: String,
    pub slot: String,
    pub mesh_path: String,
    pub pigment_rgb: [f32; 3],
    #[serde(default)]
    pub metallic: f32,
    pub finish_roughness: f32,
    pub thin_film: f32,
    #[serde(default)]
    pub emissive: f32,
    pub diffuse_map: Option<String>,
    #[serde(default)]
    pub emissive_map: Option<String>,
    #[serde(default)]
    pub hide_slots: Vec<String>,
    #[serde(default)]
    pub cloth_sim: Option<oasis_core::records::ClothSimConfig>,
    #[serde(default)]
    pub jiggle_enabled: Option<bool>,
}

impl ApparelCatalogEntry {
    pub fn to_equipped_slot(&self) -> EquippedApparelSlot {
        EquippedApparelSlot {
            slot: self.slot.clone(),
            item_id: self.item_id.clone(),
            mesh_path: self.mesh_path.clone(),
            pigment_rgb: self.pigment_rgb,
            metallic: self.metallic,
            finish_roughness: self.finish_roughness,
            thin_film: self.thin_film,
            emissive: self.emissive,
            diffuse_map: self.diffuse_map.clone(),
            emissive_map: self.emissive_map.clone(),
            hide_slots: self.hide_slots.clone(),
            cloth_sim: self.cloth_sim.clone(),
            jiggle_enabled: self.jiggle_enabled,
        }
    }
}

/// Computes the set of `Actor.body_meshes` slot names masked by currently equipped apparel.
pub fn hidden_body_mesh_slots(
    equipped: &BTreeMap<String, EquippedApparelSlot>,
) -> std::collections::BTreeSet<String> {
    fn insert_slot_with_alias(set: &mut std::collections::BTreeSet<String>, raw: &str) {
        let s = raw.trim();
        if s.is_empty() {
            return;
        }
        set.insert(s.to_string());
        match s {
            "brows" | "eyebrows" => {
                set.insert("brows".to_string());
                set.insert("eyebrows".to_string());
            }
            "back" | "wings" => {
                set.insert("back".to_string());
                set.insert("wings".to_string());
            }
            "pelvis" | "pelvis_attachment" | "genital" => {
                set.insert("pelvis".to_string());
                set.insert("pelvis_attachment".to_string());
                set.insert("genital".to_string());
            }
            _ => {}
        }
    }

    let mut hidden = std::collections::BTreeSet::new();
    for eq in equipped.values() {
        insert_slot_with_alias(&mut hidden, &eq.slot);
        if matches!(
            eq.slot.as_str(),
            "lower_body" | "outfit" | "swimwear"
        ) {
            insert_slot_with_alias(&mut hidden, "pelvis");
        }
        for hs in &eq.hide_slots {
            insert_slot_with_alias(&mut hidden, hs);
        }
    }
    hidden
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
    #[serde(default)]
    pub body_mesh_skin_overrides: BTreeMap<String, bool>,
    #[serde(default)]
    pub body_mesh_cloth_overrides: BTreeMap<String, oasis_core::records::ClothSimConfig>,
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
    pub actor_scale: Option<f32>,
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
    #[serde(default)]
    pub equipped_apparel: BTreeMap<String, EquippedApparelSlot>,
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

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ScheduledTimer {
    pub timer_id: String,
    pub remaining_s: f32,
    pub script_id: String,
    pub fn_name: String,
    #[serde(default)]
    pub params: BTreeMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct CellTransitionRequest {
    pub target_cell: String,
    pub spawn_pos: Option<[f32; 3]>,
    pub yaw_deg: Option<f32>,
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
    pub player_ref_id: String,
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
    pub quest_stages: BTreeMap<String, i64>,
    pub inventories: BTreeMap<String, BTreeMap<String, u32>>,
    pub scheduled_timers: Vec<ScheduledTimer>,
    pub pending_cell_transition: Option<CellTransitionRequest>,
    pub pending_notifications: Vec<(String, f32)>,
    pub pending_anim_triggers: BTreeMap<String, String>,
    pub pending_sfx: Vec<String>,
    pub custom_events: Vec<(String, serde_json::Value)>,
    pub spawned_records: Vec<oasis_core::save::SavedSpawnedEntity>,
    pub despawned_refs: std::collections::BTreeSet<String>,
    pub next_spawn_uid: u32,
    pub scenes: BTreeMap<String, (bool, Vec<SceneActorBinding>, Vec<ScenePhaseStep>)>,
    pub active_scene: Option<ActiveSceneRuntime>,
    pub foliage_patches: Vec<FoliagePatchDef>,
    pub floating_flora: Vec<FloatingFloraInstance>,
    pub cell_monster_spawns: Vec<(CellMonsterSpawnRule, f32)>,
    pub apparel_catalog: BTreeMap<String, ApparelCatalogEntry>,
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

        let (display_name, interior, ambient_temp_k, weather_id, grade_id, bounds_m, water_pool, soundscape, mut placed_refs, root_linked_cells, root_origin_m, mut foliage_patches, cell_monster_spawn_rules) =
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
                    monster_spawns,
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
                    monster_spawns.clone(),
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
        let mut referenced_outfit_items = std::collections::HashSet::new();
        for rec in &archive.payload.records {
            if !rec.deleted && !rec.disabled {
                if let ResolvedRecordData::Actor {
                    starting_outfit, ..
                } = &rec.data
                {
                    for item_id in starting_outfit {
                        referenced_outfit_items.insert(item_id.clone());
                    }
                }
            }
        }
        let mut apparel_catalog = BTreeMap::new();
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
            if !rec.disabled {
                if let ResolvedRecordData::Item {
                    mesh_path,
                    parts,
                    apparel_slot,
                    worn_mesh_path,
                    hide_slots,
                    cloth_sim,
                    jiggle_enabled,
                    ..
                } = &rec.data
                {
                    let is_apparel = apparel_slot.is_some()
                        || worn_mesh_path.is_some()
                        || referenced_outfit_items.contains(&rec.editor_id);
                    if is_apparel {
                        if let Some(resolved_mesh) = worn_mesh_path
                            .clone()
                            .filter(|s| !s.trim().is_empty())
                            .or_else(|| mesh_path.clone().filter(|s| !s.trim().is_empty()))
                        {
                            let slot = apparel_slot
                                .clone()
                                .filter(|s| !s.trim().is_empty())
                                .unwrap_or_else(|| "outfit".to_string());
                            let (_, mat, _, _) =
                                synthesize_material_from_parts(parts, &elements, ambient_temp_k);
                            let diffuse_map = parts.values().find_map(|p| p.diffuse_map.clone());
                            let emissive_map = parts.values().find_map(|p| p.emissive_map.clone());
                            let emissive = mat
                                .exotic_flux
                                .max(if emissive_map.is_some() { 0.35 } else { 0.0 });
                            apparel_catalog.insert(
                                rec.editor_id.clone(),
                                ApparelCatalogEntry {
                                    item_id: rec.editor_id.clone(),
                                    slot,
                                    mesh_path: resolved_mesh,
                                    pigment_rgb: mat.base_albedo_rgb,
                                    metallic: mat.metallic,
                                    finish_roughness: mat.roughness,
                                    thin_film: mat.thin_film_iridescence,
                                    emissive,
                                    diffuse_map,
                                    emissive_map,
                                    hide_slots: hide_slots.clone(),
                                    cloth_sim: cloth_sim.clone(),
                                    jiggle_enabled: *jiggle_enabled,
                                },
                            );
                        }
                    }
                }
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
                        body_mesh_skin_overrides: BTreeMap::new(),
body_mesh_cloth_overrides: BTreeMap::new(),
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
                        actor_scale: None,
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
                        equipped_apparel: BTreeMap::new(),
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
                        body_mesh_skin_overrides: BTreeMap::new(),
body_mesh_cloth_overrides: BTreeMap::new(),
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
                        actor_scale: None,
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
                        equipped_apparel: BTreeMap::new(),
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
                        body_mesh_skin_overrides: BTreeMap::new(),
body_mesh_cloth_overrides: BTreeMap::new(),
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
                        actor_scale: None,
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
                        equipped_apparel: BTreeMap::new(),
                        walk_surface: walk_surface.clone(),
                        material: mat,
                    }
                }
                ResolvedRecordData::Actor {
                    display_name,
                    archetype,
                    height_m,
                    scale: base_actor_scale,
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
                    starting_outfit,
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
                    let mut starting_apparel = BTreeMap::new();
                    for outfit_item_id in starting_outfit {
                        if let Some(entry) = apparel_catalog.get(outfit_item_id) {
                            starting_apparel.insert(entry.slot.clone(), entry.to_equipped_slot());
                        }
                    }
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
                        body_meshes: body_meshes
                            .iter()
                            .map(|(k, v)| (k.clone(), v.path().to_string()))
                            .collect(),
                        body_mesh_skin_overrides: body_meshes
                            .iter()
                            .filter_map(|(k, v)| v.use_skin_pigment().map(|u| (k.clone(), u)))
                            .collect(),
                        body_mesh_cloth_overrides: body_meshes
                            .iter()
                            .filter_map(|(k, v)| v.cloth_sim().cloned().map(|c| (k.clone(), c)))
                            .collect(),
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
                        actor_scale: *base_actor_scale,
                        activators: Vec::new(),
                        scripts: actor_scripts,
                        collision_flags: 0,
                        plane: pr.plane,
                        state_open: false,
                        scale: pr.scale,
                        posture: pr.posture.clone().unwrap_or_else(|| mind.default_posture.clone()),
                        controller: Some(if pr.is_player { oasis_core::records::MindController::Player } else { mind.controller }),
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
                        equipped_apparel: starting_apparel,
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

        let mut rng = ChaCha8Rng::seed_from_u64(seed);
        let mut floating_flora = Vec::new();
        if let Some(pool) = &cell.water_pool {
            let surface_y = pool.center[1] + pool.size[1] * 0.5;
            let hx = (pool.size[0] * 0.5 - 0.35).max(0.05);
            let hz = (pool.size[2] * 0.5 - 0.35).max(0.05);
            let (min_x, max_x) = (pool.center[0] - hx, pool.center[0] + hx);
            let (min_z, max_z) = (pool.center[2] - hz, pool.center[2] + hz);
            for spec in &pool.floating_flora {
                let pigment = spec.pigment_rgb.unwrap_or([1.0, 1.0, 1.0]);
                let drift = spec.drift_speed_mps.max(0.0);
                for idx in 0..spec.count {
                    let x = rng_range_f32(&mut rng, min_x, max_x);
                    let z = rng_range_f32(&mut rng, min_z, max_z);
                    let angle = rng_range_f32(&mut rng, 0.0, std::f32::consts::TAU);
                    let yaw_deg = rng_range_f32(&mut rng, 0.0, 360.0);
                    let scale = rng_range_f32(&mut rng, spec.scale_range[0], spec.scale_range[1]);
                    let phase = rng_range_f32(&mut rng, 0.0, std::f32::consts::TAU);
                    let y = surface_y + phase.sin() * spec.bob_amplitude_m;
                    floating_flora.push(FloatingFloraInstance {
                        id: format!("{}_{}", spec.id, idx),
                        spec_id: spec.id.clone(),
                        mesh_path: spec.mesh_path.clone(),
                        position: [x, y, z],
                        velocity_xz: [angle.cos() * drift, angle.sin() * drift],
                        yaw_deg,
                        scale,
                        phase,
                        bob_amplitude_m: spec.bob_amplitude_m,
                        wake_push_radius_m: spec.wake_push_radius_m,
                        pigment_rgb: pigment,
                    });
                }
            }
        }
        let mut cell_monster_spawns = Vec::with_capacity(cell_monster_spawn_rules.len());
        for rule in cell_monster_spawn_rules {
            let t0 = rng_range_f32(&mut rng, rule.interval_range_s[0], rule.interval_range_s[1]);
            cell_monster_spawns.push((rule, t0));
        }

        let player_ref_id = entities.iter().find(|e| e.kind == "Actor" && e.controller == Some(oasis_core::records::MindController::Player)).or_else(|| entities.iter().find(|e| e.kind == "Actor" && e.ref_id == "visitor_01")).map(|e| e.ref_id.clone()).unwrap_or_else(|| "visitor_01".to_string());
        let mut world = Self {
            player_ref_id,
            tick: 0,
            playing: true,
            seed,
            rng,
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
            quest_stages: BTreeMap::new(),
            inventories: BTreeMap::new(),
            scheduled_timers: Vec::new(),
            pending_cell_transition: None,
            pending_notifications: Vec::new(),
            pending_anim_triggers: BTreeMap::new(),
            pending_sfx: Vec::new(),
            custom_events: Vec::new(),
            spawned_records: Vec::new(),
            despawned_refs: std::collections::BTreeSet::new(),
            next_spawn_uid: 1,
            scenes,
            active_scene: None,
            foliage_patches,
            floating_flora,
            cell_monster_spawns,
            apparel_catalog,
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
        self.step_scheduled_timers(FIXED_DT);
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
        self.step_floating_flora();
    }

    fn step_floating_flora(&mut self) {
        if self.floating_flora.is_empty() {
            return;
        }
        let Some(pool) = self.cell.water_pool.clone() else {
            return;
        };
        let surface_y = pool.center[1] + pool.size[1] * 0.5;
        let pool_hx = pool.size[0] * 0.5;
        let pool_hz = pool.size[2] * 0.5;
        let bound_hx = (pool_hx - 0.35).max(0.05);
        let bound_hz = (pool_hz - 0.35).max(0.05);
        let (min_x, max_x) = (pool.center[0] - bound_hx, pool.center[0] + bound_hx);
        let (min_z, max_z) = (pool.center[2] - bound_hz, pool.center[2] + bound_hz);

        let waders: Vec<[f32; 3]> = self
            .entities
            .iter()
            .filter(|e| {
                (e.kind == "Actor" || e.kind == "Monster")
                    && (e.position[0] - pool.center[0]).abs() <= pool_hx
                    && (e.position[2] - pool.center[2]).abs() <= pool_hz
            })
            .map(|e| e.position)
            .collect();

        for flora in &mut self.floating_flora {
            let drift_speed = pool
                .floating_flora
                .iter()
                .find(|s| s.id == flora.spec_id)
                .map(|s| s.drift_speed_mps.max(0.0))
                .unwrap_or(0.05);

            for wp in &waders {
                let dx = flora.position[0] - wp[0];
                let dz = flora.position[2] - wp[2];
                let dist = (dx * dx + dz * dz).sqrt();
                let r = flora.wake_push_radius_m;
                if r > 1e-4 && dist < r {
                    let (nx, nz) = if dist > 1e-4 {
                        (dx / dist, dz / dist)
                    } else {
                        (flora.phase.cos(), flora.phase.sin())
                    };
                    let falloff = 1.0 - (dist / r);
                    let push_accel = 2.6 * falloff;
                    flora.velocity_xz[0] += nx * push_accel * FIXED_DT;
                    flora.velocity_xz[1] += nz * push_accel * FIXED_DT;
                }
            }

            let speed = (flora.velocity_xz[0].powi(2) + flora.velocity_xz[1].powi(2)).sqrt();
            let swirl = flora.phase * 0.35;
            let (target_vx, target_vz) = if speed > 1e-4 {
                (
                    (flora.velocity_xz[0] / speed) * drift_speed,
                    (flora.velocity_xz[1] / speed) * drift_speed,
                )
            } else {
                (swirl.cos() * drift_speed, swirl.sin() * drift_speed)
            };
            let drag = (2.4 * FIXED_DT).min(1.0);
            flora.velocity_xz[0] += (target_vx - flora.velocity_xz[0]) * drag;
            flora.velocity_xz[1] += (target_vz - flora.velocity_xz[1]) * drag;

            flora.position[0] += flora.velocity_xz[0] * FIXED_DT;
            flora.position[2] += flora.velocity_xz[1] * FIXED_DT;

            if flora.position[0] < min_x {
                flora.position[0] = min_x + (min_x - flora.position[0]).min(bound_hx);
                flora.velocity_xz[0] = flora.velocity_xz[0].abs();
            } else if flora.position[0] > max_x {
                flora.position[0] = max_x - (flora.position[0] - max_x).min(bound_hx);
                flora.velocity_xz[0] = -flora.velocity_xz[0].abs();
            }
            if flora.position[2] < min_z {
                flora.position[2] = min_z + (min_z - flora.position[2]).min(bound_hz);
                flora.velocity_xz[1] = flora.velocity_xz[1].abs();
            } else if flora.position[2] > max_z {
                flora.position[2] = max_z - (flora.position[2] - max_z).min(bound_hz);
                flora.velocity_xz[1] = -flora.velocity_xz[1].abs();
            }

            flora.phase = (flora.phase + FIXED_DT * 2.1).rem_euclid(std::f32::consts::TAU);
            flora.position[1] = surface_y + flora.phase.sin() * flora.bob_amplitude_m;
            flora.yaw_deg =
                (flora.yaw_deg + FIXED_DT * 6.0 * (flora.phase * 0.5).cos()).rem_euclid(360.0);
        }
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

    pub fn build_script_snapshot(&self) -> BTreeMap<(String, Option<String>), serde_json::Value> {
        let mut snap = BTreeMap::new();
        let refs_json: Vec<serde_json::Value> = self
            .entities
            .iter()
            .map(|e| {
                serde_json::json!({
                    "ref_id": e.ref_id,
                    "base_editor_id": e.base_editor_id,
                    "kind": e.kind,
                    "position": e.position,
                })
            })
            .collect();
        snap.insert(("__refs".to_string(), None), serde_json::Value::Array(refs_json));
        snap.insert(
            ("cell_id".to_string(), None),
            serde_json::json!(self.cell.cell_editor_id),
        );
        snap.insert(("tick".to_string(), None), serde_json::json!(self.tick));
        for (qid, stage) in &self.quest_stages {
            snap.insert(("quest_stage".to_string(), Some(qid.clone())), serde_json::json!(stage));
        }
        for flag in &self.world_flags {
            snap.insert(("world_flag".to_string(), Some(flag.clone())), serde_json::json!(true));
        }
        for (owner, bag) in &self.inventories {
            for (item_id, qty) in bag {
                snap.insert(
                    ("item_count".to_string(), Some(format!("{owner}::{item_id}"))),
                    serde_json::json!(qty),
                );
            }
        }
        for l in &self.lights {
            snap.insert(
                ("light_enabled".to_string(), Some(l.source_ref_id.clone())),
                serde_json::json!(l.enabled),
            );
        }
        for ent in &self.entities {
            for (slot, eq) in &ent.equipped_apparel {
                snap.insert(
                    (
                        "wearing_apparel".to_string(),
                        Some(format!("{}::{}", ent.ref_id, slot)),
                    ),
                    serde_json::json!(eq.item_id),
                );
            }
        }
        snap
    }

    pub fn equip_actor_apparel(&mut self, actor_ref: &str, item_id: &str) -> bool {
        let Some(entry) = self.apparel_catalog.get(item_id).cloned() else {
            return false;
        };
        let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == actor_ref) else {
            return false;
        };
        ent.equipped_apparel
            .insert(entry.slot.clone(), entry.to_equipped_slot());
        true
    }

    pub fn unequip_actor_apparel(&mut self, actor_ref: &str, slot: &str) -> bool {
        let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == actor_ref) else {
            return false;
        };
        ent.equipped_apparel.remove(slot).is_some()
    }

    pub fn apply_script_writes(&mut self, writes: &[script_vm::ScriptWrite]) {
        for w in writes {
            match w.field.as_str() {
                "spawn_entity" => {
                    let base = w
                        .value
                        .get("base")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string();
                    if base.is_empty() {
                        continue;
                    }
                    let pos = json_vec3(w.value.get("position"));
                    let rot = json_vec3(w.value.get("rotation_deg"));
                    let uid = self.next_spawn_uid;
                    self.next_spawn_uid = self.next_spawn_uid.saturating_add(1);
                    let ref_id = format!("spawned_{uid}");
                    self.spawn_runtime_entity(ref_id, base, pos, rot, 1.0);
                }
                "despawn_entity" => {
                    if let Some(rid) = w.target.as_deref() {
                        self.entities.retain(|e| e.ref_id != rid);
                        self.spawned_records.retain(|s| s.ref_id != rid);
                        self.despawned_refs.insert(rid.to_string());
                        self.push_event("script_despawn", rid, "Despawned by script");
                    }
                }
                "teleport_entity" => {
                    if let Some(rid) = w.target.as_deref() {
                        let pos = json_vec3(Some(&w.value));
                        if let Some(ent) = self.entities.iter_mut().find(|e| e.ref_id == rid) {
                            ent.position = pos;
                            ent.move_target = None;
                            ent.route_waypoints.clear();
                            self.push_event(
                                "script_teleport",
                                rid,
                                format!("Teleported to [{:.2}, {:.2}, {:.2}]", pos[0], pos[1], pos[2]),
                            );
                        }
                    }
                }
                "emit_event" => {
                    if let Some(name) = w.target.as_deref() {
                        if self.custom_events.len() >= 128 {
                            self.custom_events.remove(0);
                        }
                        self.custom_events.push((name.to_string(), w.value.clone()));
                        self.push_event("script_event", name, w.value.to_string());
                    }
                }
                "schedule_timer" => {
                    if let Some(tid) = w.target.as_deref() {
                        let delay_s = w
                            .value
                            .get("delay_s")
                            .and_then(|v| v.as_f64())
                            .unwrap_or(0.0) as f32;
                        let script_id = w
                            .value
                            .get("script_id")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        let fn_name = w
                            .value
                            .get("fn_name")
                            .and_then(|v| v.as_str())
                            .unwrap_or("on_timer")
                            .to_string();
                        let params = w
                            .value
                            .get("params")
                            .and_then(|v| v.as_object())
                            .map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect())
                            .unwrap_or_default();
                        if !script_id.is_empty() {
                            self.scheduled_timers.retain(|t| t.timer_id != tid);
                            self.scheduled_timers.push(ScheduledTimer {
                                timer_id: tid.to_string(),
                                remaining_s: delay_s.max(0.0),
                                script_id,
                                fn_name,
                                params,
                            });
                        }
                    }
                }
                "cancel_timer" => {
                    if let Some(tid) = w.target.as_deref() {
                        self.scheduled_timers.retain(|t| t.timer_id != tid);
                    }
                }
                "quest_stage" => {
                    if let Some(qid) = w.target.as_deref() {
                        if let Some(stage) = w.value.as_i64() {
                            self.quest_stages.insert(qid.to_string(), stage);
                            self.push_event("quest_stage", qid, format!("Stage -> {stage}"));
                        }
                    }
                }
                "world_flag" => {
                    if let Some(flag) = w.target.as_deref() {
                        if w.value.as_bool().unwrap_or(false) {
                            self.world_flags.insert(flag.to_string());
                        } else {
                            self.world_flags.remove(flag);
                        }
                    }
                }
                "load_cell" => {
                    if let Some(target_cell) = w.target.as_deref() {
                        let spawn_pos = w
                            .value
                            .get("position")
                            .and_then(|v| v.as_array())
                            .filter(|a| a.len() >= 3)
                            .map(|a| {
                                [
                                    a[0].as_f64().unwrap_or(0.0) as f32,
                                    a[1].as_f64().unwrap_or(0.0) as f32,
                                    a[2].as_f64().unwrap_or(0.0) as f32,
                                ]
                            });
                        let yaw_deg = w
                            .value
                            .get("yaw_deg")
                            .and_then(|v| v.as_f64())
                            .map(|v| v as f32);
                        self.pending_cell_transition = Some(CellTransitionRequest {
                            target_cell: target_cell.to_string(),
                            spawn_pos,
                            yaw_deg,
                        });
                    }
                }
                "notify" => {
                    if let Some(msg) = w.value.get("message").and_then(|v| v.as_str()) {
                        let dur = w
                            .value
                            .get("duration_s")
                            .and_then(|v| v.as_f64())
                            .unwrap_or(2.2) as f32;
                        if self.pending_notifications.len() >= 32 {
                            self.pending_notifications.remove(0);
                        }
                        self.pending_notifications.push((msg.to_string(), dur));
                    }
                }
                "play_anim" => {
                    if let (Some(rid), Some(clip)) = (w.target.as_deref(), w.value.as_str()) {
                        self.pending_anim_triggers
                            .insert(rid.to_string(), clip.to_string());
                    }
                }
                "light_enabled" => {
                    if let (Some(lid), Some(en)) = (w.target.as_deref(), w.value.as_bool()) {
                        for l in &mut self.lights {
                            if l.source_ref_id == lid || l.id == lid {
                                l.enabled = en;
                            }
                        }
                    }
                }
                "set_weather" => {
                    if let Some(wid) = w.value.as_str() {
                        self.cell.weather_profile = Some(serde_json::json!({ "editor_id": wid }));
                        self.push_event("weather_change", wid, "Updated by script");
                    }
                }
                "give_item" => {
                    if let Some(owner) = w.target.as_deref() {
                        let item_id = w.value.get("item_id").and_then(|v| v.as_str()).unwrap_or("");
                        let qty = w.value.get("qty").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                        if !item_id.is_empty() && qty > 0 {
                            let entry = self
                                .inventories
                                .entry(owner.to_string())
                                .or_default()
                                .entry(item_id.to_string())
                                .or_insert(0);
                            *entry = entry.saturating_add(qty);
                        }
                    }
                }
                "take_item" => {
                    if let Some(owner) = w.target.as_deref() {
                        let item_id = w.value.get("item_id").and_then(|v| v.as_str()).unwrap_or("");
                        let qty = w.value.get("qty").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                        if !item_id.is_empty() && qty > 0 {
                            if let Some(bag) = self.inventories.get_mut(owner) {
                                if let Some(cur) = bag.get_mut(item_id) {
                                    *cur = cur.saturating_sub(qty);
                                    if *cur == 0 {
                                        bag.remove(item_id);
                                    }
                                }
                            }
                        }
                    }
                }
                "transfer_item" => {
                    if let Some(from_ref) = w.target.as_deref() {
                        let to_ref = w.value.get("to_ref").and_then(|v| v.as_str()).unwrap_or("");
                        let item_id = w.value.get("item_id").and_then(|v| v.as_str()).unwrap_or("");
                        let req_qty = w.value.get("qty").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                        if !to_ref.is_empty() && !item_id.is_empty() && req_qty > 0 {
                            let moved = if let Some(bag) = self.inventories.get_mut(from_ref) {
                                let avail = bag.get(item_id).copied().unwrap_or(0);
                                let m = avail.min(req_qty);
                                if m > 0 {
                                    let left = avail - m;
                                    if left == 0 {
                                        bag.remove(item_id);
                                    } else {
                                        bag.insert(item_id.to_string(), left);
                                    }
                                }
                                m
                            } else {
                                0
                            };
                            if moved > 0 {
                                let dst = self
                                    .inventories
                                    .entry(to_ref.to_string())
                                    .or_default()
                                    .entry(item_id.to_string())
                                    .or_insert(0);
                                *dst = dst.saturating_add(moved);
                            }
                        }
                    }
                }
                "play_sfx" => {
                    if let Some(sfx) = w.value.as_str() {
                        if !sfx.is_empty() {
                            if self.pending_sfx.len() >= 64 {
                                self.pending_sfx.remove(0);
                            }
                            self.pending_sfx.push(sfx.to_string());
                        }
                    }
                }
                "equip_apparel" => {
                    if let Some(actor_ref) = w.target.as_deref() {
                        let item_id = w
                            .value
                            .get("item_id")
                            .and_then(|v| v.as_str())
                            .or_else(|| w.value.as_str())
                            .unwrap_or("");
                        if !item_id.is_empty() {
                            self.equip_actor_apparel(actor_ref, item_id);
                        }
                    }
                }
                "unequip_apparel" => {
                    if let Some(actor_ref) = w.target.as_deref() {
                        let slot = w
                            .value
                            .get("slot")
                            .and_then(|v| v.as_str())
                            .or_else(|| w.value.as_str())
                            .unwrap_or("");
                        if !slot.is_empty() {
                            self.unequip_actor_apparel(actor_ref, slot);
                        }
                    }
                }
                _ => {}
            }
        }
    }

    fn spawn_runtime_entity(
        &mut self,
        ref_id: String,
        base_editor_id: String,
        position: [f32; 3],
        rotation_deg: [f32; 3],
        scale: f32,
    ) {
        let next_eid = self
            .entities
            .iter()
            .map(|e| e.entity_id)
            .max()
            .unwrap_or(0)
            .saturating_add(1);
        let rot_q = oasis_core::skeleton::quat_from_euler_xyz_deg(rotation_deg);
        let ent = SimEntity {
            entity_id: next_eid,
            ref_id: ref_id.clone(),
            base_editor_id: base_editor_id.clone(),
            form_id: FormId(0),
            display_name: base_editor_id.clone(),
            kind: "Object".to_string(),
            mesh_archetype: String::new(),
            mesh_path: None,
            skeleton_path: None,
            body_meshes: BTreeMap::new(),
            body_mesh_skin_overrides: BTreeMap::new(),
body_mesh_cloth_overrides: BTreeMap::new(),
            anim_rules_path: None,
            sex: None,
            body_morphs: BTreeMap::new(),
            skin_albedo_path: None,
            skin_normal_path: None,
            skin_sss_path: None,
            diffuse_map: None,
            normal_map: None,
            pbr_map: None,
            emissive_map: None,
            position,
            rotation_deg,
            rotation_quat: rot_q,
            mass_kg: 1.0,
            volume_m3: 0.1,
            dimensions_m: [0.5, 0.5, 0.5],
            actor_scale: None,
            activators: Vec::new(),
            scripts: Vec::new(),
            collision_flags: 0,
            plane: 0,
            state_open: false,
            scale,
            posture: String::new(),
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
            last_progress_pos: position,
            look_target_id: None,
            last_speech: None,
            target_exotic_boost: 0.0,
            composition_mg: BTreeMap::new(),
            actor_parts: BTreeMap::new(),
            equipped_apparel: BTreeMap::new(),
            walk_surface: None,
            material: MaterialGpuState {
                base_albedo_rgb: [0.7, 0.7, 0.7],
                roughness: 0.6,
                temperature_k: 293.15,
                ..MaterialGpuState::default()
            },
        };
        self.entities.push(ent);
        self.despawned_refs.remove(&ref_id);
        self.spawned_records.retain(|s| s.ref_id != ref_id);
        self.spawned_records.push(oasis_core::save::SavedSpawnedEntity {
            ref_id: ref_id.clone(),
            base_editor_id,
            position,
            rotation_deg,
            scale,
        });
        self.push_event("script_spawn", &ref_id, "Spawned by script");
    }

    fn step_scheduled_timers(&mut self, dt: f32) {
        if self.scheduled_timers.is_empty() {
            return;
        }
        let mut ready = Vec::new();
        let mut remaining = Vec::with_capacity(self.scheduled_timers.len());
        for mut t in std::mem::take(&mut self.scheduled_timers) {
            t.remaining_s -= dt;
            if t.remaining_s <= 0.0 {
                ready.push(t);
            } else {
                remaining.push(t);
            }
        }
        self.scheduled_timers = remaining;
        if ready.is_empty() {
            return;
        }
        let snap = self.build_script_snapshot();
        let mut all_writes = Vec::new();
        for t in ready {
            if !self.script_runtime.has_fn(&t.script_id, &t.fn_name) {
                continue;
            }
            if let Ok(writes) =
                self.script_runtime
                    .call_event(&t.script_id, &t.fn_name, t.params, snap.clone())
            {
                all_writes.extend(writes);
            }
        }
        if !all_writes.is_empty() {
            self.apply_script_writes(&all_writes);
        }
    }

    pub fn capture_save_delta(&self) -> oasis_core::save::SaveDelta {
        let mut entity_transforms = BTreeMap::new();
        for ent in &self.entities {
            entity_transforms.insert(
                ent.ref_id.clone(),
                oasis_core::save::SavedEntityTransform {
                    position: ent.position,
                    rotation_deg: ent.rotation_deg,
                    scale: ent.scale,
                    posture: ent.posture.clone(),
                },
            );
        }
        let mut light_states = BTreeMap::new();
        for l in &self.lights {
            light_states.insert(l.source_ref_id.clone(), l.enabled);
        }
        let mut equipped_apparel = BTreeMap::new();
        for ent in &self.entities {
            if ent.kind == "Actor" || !ent.equipped_apparel.is_empty() {
                let slots: BTreeMap<String, String> = ent
                    .equipped_apparel
                    .iter()
                    .map(|(slot, eq)| (slot.clone(), eq.item_id.clone()))
                    .collect();
                equipped_apparel.insert(ent.ref_id.clone(), slots);
            }
        }
        oasis_core::save::SaveDelta {
            schema_version: oasis_core::save::SAVE_SCHEMA_VERSION,
            cell_id: self.cell.cell_editor_id.clone(),
            tick: self.tick,
            seed: self.seed,
            player_ref_id: self.player_ref_id.clone(),
            player_hp: self.player_hp,
            player_sp: self.player_sp,
            player_mp: self.player_mp,
            entity_transforms,
            spawned_entities: self.spawned_records.clone(),
            despawned_refs: self.despawned_refs.iter().cloned().collect(),
            light_states,
            world_flags: self.world_flags.iter().cloned().collect(),
            quest_stages: self.quest_stages.clone(),
            inventories: self.inventories.clone(),
            completed_scenes: self.completed_scenes.iter().cloned().collect(),
            visited_topics: self.visited_topics.iter().cloned().collect(),
            equipped_apparel,
        }
    }

    pub fn apply_save_delta(&mut self, delta: &oasis_core::save::SaveDelta) -> Result<(), String> {
        delta.validate()?;
        self.tick = delta.tick;
        self.player_hp = delta.player_hp.clamp(0.0, self.player_max_hp);
        self.player_sp = delta.player_sp.clamp(0.0, self.player_max_sp);
        self.player_mp = delta.player_mp.clamp(0.0, self.player_max_mp);
        self.world_flags = delta.world_flags.iter().cloned().collect();
        self.quest_stages = delta.quest_stages.clone();
        self.inventories = delta.inventories.clone();
        self.completed_scenes = delta.completed_scenes.iter().cloned().collect();
        self.visited_topics = delta.visited_topics.iter().cloned().collect();
        self.despawned_refs = delta.despawned_refs.iter().cloned().collect();
        if !self.despawned_refs.is_empty() {
            let dead = &self.despawned_refs;
            self.entities.retain(|e| !dead.contains(&e.ref_id));
        }
        for sp in &delta.spawned_entities {
            if !self.entities.iter().any(|e| e.ref_id == sp.ref_id) {
                self.spawn_runtime_entity(
                    sp.ref_id.clone(),
                    sp.base_editor_id.clone(),
                    sp.position,
                    sp.rotation_deg,
                    sp.scale,
                );
            }
        }
        for ent in &mut self.entities {
            if let Some(tr) = delta.entity_transforms.get(&ent.ref_id) {
                ent.position = tr.position;
                ent.rotation_deg = tr.rotation_deg;
                ent.rotation_quat = oasis_core::skeleton::quat_from_euler_xyz_deg(tr.rotation_deg);
                ent.scale = tr.scale;
                if !tr.posture.is_empty() {
                    ent.posture = tr.posture.clone();
                }
                ent.move_target = None;
                ent.route_waypoints.clear();
            }
            if let Some(saved_slots) = delta.equipped_apparel.get(&ent.ref_id) {
                ent.equipped_apparel.clear();
                for (slot, item_id) in saved_slots {
                    if let Some(entry) = self.apparel_catalog.get(item_id) {
                        let mut eq = entry.to_equipped_slot();
                        eq.slot = slot.clone();
                        ent.equipped_apparel.insert(slot.clone(), eq);
                    }
                }
            }
        }
        for l in &mut self.lights {
            if let Some(&en) = delta.light_states.get(&l.source_ref_id) {
                l.enabled = en;
            }
        }
        let cid = self.cell.cell_editor_id.clone();
        self.push_event("save_loaded", &cid, format!("Restored tick {}", self.tick));
        Ok(())
    }

    /// Transition cleanly to another Cell in the compiled `.opak` archive while
    /// preserving cross-cell state (player vitals, flags, quest stages,
    /// inventories, completed scenes, visited topics, and simulation tick).
    pub fn transition_to_cell(
        &mut self,
        archive: &OpakArchive,
        target_cell: &str,
        spawn_pos: Option<[f32; 3]>,
        yaw_deg: Option<f32>,
    ) -> Result<(), String> {
        let mut next = SimWorld::from_archive(archive, target_cell, self.seed)?;
        next.tick = self.tick;
        next.playing = self.playing;
        next.player_hp = self.player_hp.clamp(0.0, next.player_max_hp);
        next.player_sp = self.player_sp.clamp(0.0, next.player_max_sp);
        next.player_mp = self.player_mp.clamp(0.0, next.player_max_mp);
        next.world_flags = self.world_flags.clone();
        next.quest_stages = self.quest_stages.clone();
        next.inventories = self.inventories.clone();
        next.completed_scenes = self.completed_scenes.clone();
        next.visited_topics = self.visited_topics.clone();
        if let Some(prev_player_apparel) = self
            .entities
            .iter()
            .find(|e| e.ref_id == self.player_ref_id)
            .map(|e| e.equipped_apparel.clone())
        {
            if let Some(next_player) = next
                .entities
                .iter_mut()
                .find(|e| e.ref_id == next.player_ref_id)
            {
                next_player.equipped_apparel = prev_player_apparel;
            }
        }
        if let Some(pos) = spawn_pos {
            if let Some(p) = next
                .entities
                .iter_mut()
                .find(|e| e.ref_id == next.player_ref_id)
            {
                p.position = pos;
                if let Some(yaw) = yaw_deg {
                    p.rotation_deg[1] = yaw;
                    p.rotation_quat = oasis_core::skeleton::quat_from_euler_xyz_deg(p.rotation_deg);
                }
            }
        }
        next.push_event(
            "cell_transition",
            &next.player_ref_id.clone(),
            format!("{} -> {}", self.cell.cell_editor_id, target_cell),
        );
        *self = next;
        Ok(())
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
mod protocol_tests {
    use super::*;
    use oasis_core::scripts::{derive_script_header, ScriptAsset};

    fn make_synthetic_two_cell_opak(root: &Path) -> std::path::PathBuf {
        let plug = root.join("synth_proto.oesm");
        std::fs::create_dir_all(plug.join("records/cells")).unwrap();
        std::fs::create_dir_all(plug.join("scripts")).unwrap();
        std::fs::write(
            plug.join("plugin.yaml"),
            "schema_version: 1\nid: synth_proto\nkind: master\nversion: 0.1.0\nauthor: Test\ndescription: Synthetic protocol fixture\n",
        ).unwrap();
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        ).unwrap();
        for (lid, eid, name) in [
            (256u32, "synth_proto:cell_a", "Cell A"),
            (257u32, "synth_proto:cell_b", "Cell B"),
        ] {
            std::fs::write(
                plug.join(format!("records/cells/{}.yaml", eid.replace(':', "_"))),
                format!(
                    "record_type: Cell\nlocal_id: {lid}\neditor_id: {eid}\ndata:\n  display_name: {name}\n  interior: true\n  ambient_temp_k: 293.15\n  bounds_m: [10.0, 4.0, 10.0]\n  placed_refs: []\n"
                ),
            )
            .unwrap();
        }
        let lo = root.join("loadorder.yaml");
        std::fs::write(
            &lo,
            "schema_version: 1\nactive_plugin: synth_proto.oesm\nplugins:\n  - path: synth_proto.oesm\n    enabled: true\n",
        )
        .unwrap();
        let opak = root.join("proto.opak");
        let rep = forge_pack::build_opak(&lo, &opak);
        assert!(rep.ok, "build failed: {:?}", rep.validation.errors);
        opak
    }

    #[test]
    fn generic_rhai_host_api_save_delta_and_cell_transition_work() {
        let root = std::env::temp_dir().join(format!("oasis_sim_proto_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let opak = make_synthetic_two_cell_opak(&root);
        let archive = OpakArchive::open_mmap(&opak).unwrap();
        let mut world = SimWorld::from_archive(&archive, "synth_proto:cell_a", 7).unwrap();

        let src = r#"
// Protocol Smoke Script
fn on_interact(ctx) {
    ctx.spawn_entity("synth_proto:dummy", [2.0, 0.0, 3.0], [0.0, 45.0, 0.0]);
    ctx.set_flag("lever_pulled", true);
    ctx.set_quest_stage("synth_proto:q_main", 10);
    ctx.give_item("player", "synth_proto:key", 2);
    ctx.transfer_item("player", "chest_01", "synth_proto:key", 1);
    ctx.emit("door_signal", #{ power: 1 });
    ctx.notify("Mechanism engaged", 1.5);
    ctx.schedule_timer("t_next", 0.05, "synth_proto:proto_test", "on_timer");
    ctx.load_cell("synth_proto:cell_b", [1.0, 0.0, 1.0], 90.0);
}

fn on_timer(ctx) {
    if ctx.has_flag("lever_pulled") && ctx.get_quest_stage("synth_proto:q_main") == 10 {
        let near = ctx.find_refs([2.0, 0.0, 3.0], 1.0);
        if near.len() > 0 {
            ctx.teleport(near[0], [5.0, 0.0, 5.0]);
        }
        ctx.set_quest_stage("synth_proto:q_main", 20);
    }
}
"#;
        let hdr = derive_script_header(
            "synth_proto",
            "proto_test",
            src,
            vec!["on_interact".into(), "on_timer".into()],
        )
        .unwrap();
        world.script_runtime = script_vm::ScriptRuntime::from_assets(&[ScriptAsset {
            header: hdr,
            plugin_id: "synth_proto".to_string(),
            rel_path: "scripts/proto_test.rhai".to_string(),
            blake3: oasis_core::scripts::hash_script_source(src),
            source: src.to_string(),
        }])
        .unwrap();

        let snap = world.build_script_snapshot();
        let writes = world
            .script_runtime
            .call_event("synth_proto:proto_test", "on_interact", BTreeMap::new(), snap)
            .unwrap();
        world.apply_script_writes(&writes);

        assert!(world.world_flags.contains("lever_pulled"));
        assert_eq!(world.quest_stages.get("synth_proto:q_main"), Some(&10));
        assert_eq!(world.inventories["player"]["synth_proto:key"], 1);
        assert_eq!(world.inventories["chest_01"]["synth_proto:key"], 1);
        assert_eq!(world.custom_events.len(), 1);
        assert_eq!(world.pending_notifications.len(), 1);
        assert!(world.pending_cell_transition.is_some());

        // Advance 10 ticks (~0.16s) so scheduled timer fires and teleports spawned entity
        world.step_ticks(10);
        assert_eq!(world.quest_stages.get("synth_proto:q_main"), Some(&20));
        let spawned = world.entities.iter().find(|e| e.ref_id == "spawned_1").unwrap();
        assert_eq!(spawned.position, [5.0, 0.0, 5.0]);

        // SaveDelta capture & restore roundtrip
        let save_file = root.join("slot.osav");
        let delta = world.capture_save_delta();
        delta.save_to_path(&save_file).unwrap();
        let reloaded_delta = oasis_core::save::SaveDelta::load_from_path(&save_file).unwrap();
        let mut restored = SimWorld::from_archive(&archive, "synth_proto:cell_a", 7).unwrap();
        restored.apply_save_delta(&reloaded_delta).unwrap();
        assert_eq!(restored.quest_stages.get("synth_proto:q_main"), Some(&20));
        assert!(restored.entities.iter().any(|e| e.ref_id == "spawned_1" && e.position == [5.0, 0.0, 5.0]));

        // Cell transition preserves cross-cell state
        let req = world.pending_cell_transition.take().unwrap();
        world
            .transition_to_cell(&archive, &req.target_cell, req.spawn_pos, req.yaw_deg)
            .unwrap();
        assert_eq!(world.cell.cell_editor_id, "synth_proto:cell_b");
        assert!(world.world_flags.contains("lever_pulled"));
        assert_eq!(world.quest_stages.get("synth_proto:q_main"), Some(&20));
        assert_eq!(world.inventories["chest_01"]["synth_proto:key"], 1);

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn floating_flora_wake_monster_spawn_rules_and_apparel_protocols_work() {
        let root = std::env::temp_dir().join(format!("oasis_sim_m234_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth_m234.oesm");
        for sub in [
            "records/cells",
            "records/actors",
            "records/items",
            "records/monsters",
            "meshes/props",
            "scripts",
        ] {
            std::fs::create_dir_all(plug.join(sub)).unwrap();
        }
        std::fs::write(
            plug.join("plugin.yaml"),
            "schema_version: 1\nid: synth_m234\nkind: master\nversion: 0.1.0\nauthor: Test\nmasters: []\ndescription: Synthetic M234 fixture\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        let box_glb = oasis_core::mesh_gen::gen_plush_cushion_glb().to_glb_bytes();
        for name in ["petal.glb", "tunic_worn.glb", "robe_worn.glb", "blob.glb"] {
            std::fs::write(plug.join("meshes/props").join(name), &box_glb).unwrap();
        }
        std::fs::write(
            plug.join("records/items/tunic.yaml"),
            "record_type: Item\nlocal_id: 101\neditor_id: synth_m234:item_tunic\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.6, 0.2]\n  parts:\n    cloth:\n      material_mg: { Si: 12000 }\n      pigment_rgb: [0.2, 0.4, 0.8]\n  apparel_slot: outfit\n  worn_mesh_path: meshes/props/tunic_worn.glb\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/items/robe.yaml"),
            "record_type: Item\nlocal_id: 102\neditor_id: synth_m234:item_robe\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.8, 0.2]\n  parts:\n    cloth:\n      material_mg: { Si: 15000 }\n      pigment_rgb: [0.8, 0.2, 0.3]\n  apparel_slot: outfit\n  worn_mesh_path: meshes/props/robe_worn.glb\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/actors/hero.yaml"),
            "record_type: Actor\nlocal_id: 201\neditor_id: synth_m234:actor_hero\ndata:\n  archetype: humanoid\n  height_m: 1.7\n  mind:\n    controller: reflex\n    default_posture: standing\n    packages: []\n  body_parts:\n    body:\n      material_mg: { Si: 50000 }\n  starting_outfit:\n    - synth_m234:item_tunic\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/monsters/blob.yaml"),
            "record_type: Monster\nlocal_id: 301\neditor_id: synth_m234:monster_blob\ndata:\n  species_kind: slime\n  mesh_path: meshes/props/blob.glb\n  dimensions_m: [0.5, 0.4, 0.5]\n  max_hp: 20.0\n  attack_damage: 4.0\n  move_speed_mps: 2.0\n  accent_hex: \"#44BBFF\"\n  description: Synthetic basin blob\n  parts:\n    body:\n      material_mg: { Si: 20000 }\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/cells/pool.yaml"),
            "record_type: Cell\nlocal_id: 401\neditor_id: synth_m234:cell_pool\ndata:\n  interior: true\n  ambient_temp_k: 298.15\n  bounds_m: [14.0, 4.0, 14.0]\n  water_pool:\n    center: [0.0, -0.4, 0.0]\n    size: [8.0, 0.8, 8.0]\n    temp_k: 308.0\n    clarity: 0.9\n    floating_flora:\n      - id: petals\n        mesh_path: meshes/props/petal.glb\n        count: 6\n        drift_speed_mps: 0.0\n        wake_push_radius_m: 1.2\n  monster_spawns:\n    - monster_id: synth_m234:monster_blob\n      interval_range_s: [60.0, 120.0]\n      max_alive: 2\n      spawn_zone: pool\n      aggro_companions: true\n  placed_refs:\n    - ref_id: player_01\n      base: synth_m234:actor_hero\n      position: [0.0, 0.0, 0.0]\n      is_player: true\n    - ref_id: companion_01\n      base: synth_m234:actor_hero\n      position: [4.5, 0.0, 4.5]\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/cells/annex.yaml"),
            "record_type: Cell\nlocal_id: 402\neditor_id: synth_m234:cell_annex\ndata:\n  interior: true\n  ambient_temp_k: 295.0\n  bounds_m: [10.0, 4.0, 10.0]\n  placed_refs:\n    - ref_id: player_01\n      base: synth_m234:actor_hero\n      position: [0.0, 0.0, 0.0]\n      is_player: true\n",
        )
        .unwrap();

        let lo = root.join("loadorder.yaml");
        std::fs::write(
            &lo,
            "schema_version: 1\nactive_plugin: synth_m234.oesm\nplugins:\n  - path: synth_m234.oesm\n    enabled: true\n",
        )
        .unwrap();
        let opak = root.join("m234.opak");
        let rep = forge_pack::build_opak(&lo, &opak);
        assert!(rep.ok, "build failed: {:?}", rep.validation.errors);

        let archive = OpakArchive::open_mmap(&opak).unwrap();
        let mut world = SimWorld::from_archive(&archive, "synth_m234:cell_pool", 42).unwrap();

        // 1. FloatingFloraSpec seeded inside pool XZ bounds & wake repulsion pushes outward
        assert_eq!(world.floating_flora.len(), 6);
        assert!(world.floating_flora.iter().all(|f| {
            f.position[0].abs() <= 4.0 - 0.35 + 1e-4 && f.position[2].abs() <= 4.0 - 0.35 + 1e-4
        }));
        world.floating_flora[0].position = [0.25, 0.0, 0.0];
        world.floating_flora[0].velocity_xz = [0.0, 0.0];
        let d_before = (world.floating_flora[0].position[0].powi(2)
            + world.floating_flora[0].position[2].powi(2))
        .sqrt();
        world.step_ticks(12);
        let d_after = (world.floating_flora[0].position[0].powi(2)
            + world.floating_flora[0].position[2].powi(2))
        .sqrt();
        assert!(
            d_after > d_before,
            "expected radial wake repulsion outward ({d_after} <= {d_before})"
        );

        // 2. CellMonsterSpawnRule 60-120s timer spawns inside pool, caps at max_alive=2, & aggros companions
        assert_eq!(world.cell_monster_spawns.len(), 1);
        assert!((60.0..=120.0).contains(&world.cell_monster_spawns[0].1));
        assert!(world.monsters.is_empty());
        assert!(!world.combat_actors.contains("companion_01"));

        // Step past 120s (121 * 60 = 7260 ticks) -> 1st spawn must fire, companion enters combat
        world.step_ticks(121 * 60);
        assert!(
            !world.monsters.is_empty() && world.monsters.len() <= 2,
            "expected 1..=2 monsters after 121s, got {}",
            world.monsters.len()
        );
        assert!(world.combat_actors.contains("companion_01"));
        assert!(!world.combat_actors.contains("player_01"));

        // Step another 260s -> hits cap max_alive=2 and never exceeds 2
        world.step_ticks(260 * 60);
        assert_eq!(world.monsters.len(), 2);

        // Defeat all spawned monsters -> companion_01 clears from combat_actors
        let mids: Vec<String> = world.monsters.keys().cloned().collect();
        for mid in mids {
            world.apply_damage_to_monster(&mid, 100.0, [0.0, 0.0, 1.0]); // daze
            world.apply_damage_to_monster(&mid, 100.0, [0.0, 0.0, 1.0]); // defeat
        }
        assert!(world.monsters.is_empty());
        assert!(!world.combat_actors.contains("companion_01"));

        // 3. Actor starting_outfit + Rhai equip_apparel / unequip_apparel / wearing_apparel + SaveDelta + transition
        let player = world.entities.iter().find(|e| e.ref_id == "player_01").unwrap();
        assert_eq!(
            player.equipped_apparel.get("outfit").map(|s| s.item_id.as_str()),
            Some("synth_m234:item_tunic")
        );

        let src = r#"
fn on_wardrobe(ctx) {
    if ctx.wearing_apparel("player_01", "outfit") == "synth_m234:item_tunic" {
        ctx.equip_apparel("player_01", "synth_m234:item_robe");
    }
    ctx.unequip_apparel("companion_01", "outfit");
}
"#;
        let hdr = derive_script_header(
            "synth_m234",
            "wardrobe_test",
            src,
            vec!["on_wardrobe".into()],
        )
        .unwrap();
        world.script_runtime = script_vm::ScriptRuntime::from_assets(&[ScriptAsset {
            header: hdr,
            plugin_id: "synth_m234".to_string(),
            rel_path: "scripts/wardrobe_test.rhai".to_string(),
            blake3: oasis_core::scripts::hash_script_source(src),
            source: src.to_string(),
        }])
        .unwrap();

        let snap = world.build_script_snapshot();
        let writes = world
            .script_runtime
            .call_event("synth_m234:wardrobe_test", "on_wardrobe", BTreeMap::new(), snap)
            .unwrap();
        world.apply_script_writes(&writes);

        assert_eq!(
            world
                .entities
                .iter()
                .find(|e| e.ref_id == "player_01")
                .unwrap()
                .equipped_apparel
                .get("outfit")
                .map(|s| s.item_id.as_str()),
            Some("synth_m234:item_robe")
        );
        assert!(world
            .entities
            .iter()
            .find(|e| e.ref_id == "companion_01")
            .unwrap()
            .equipped_apparel
            .is_empty());

        // SaveDelta roundtrip preserves swapped & unequipped apparel
        let save_path = root.join("wardrobe.osav");
        let delta = world.capture_save_delta();
        delta.save_to_path(&save_path).unwrap();
        let loaded = oasis_core::save::SaveDelta::load_from_path(&save_path).unwrap();
        let mut restored = SimWorld::from_archive(&archive, "synth_m234:cell_pool", 42).unwrap();
        restored.apply_save_delta(&loaded).unwrap();
        assert_eq!(
            restored
                .entities
                .iter()
                .find(|e| e.ref_id == "player_01")
                .unwrap()
                .equipped_apparel
                .get("outfit")
                .map(|s| s.item_id.as_str()),
            Some("synth_m234:item_robe")
        );
        assert!(restored
            .entities
            .iter()
            .find(|e| e.ref_id == "companion_01")
            .unwrap()
            .equipped_apparel
            .is_empty());

        // Cell transition preserves player_ref_id apparel
        world
            .transition_to_cell(&archive, "synth_m234:cell_annex", None, None)
            .unwrap();
        assert_eq!(
            world
                .entities
                .iter()
                .find(|e| e.ref_id == "player_01")
                .unwrap()
                .equipped_apparel
                .get("outfit")
                .map(|s| s.item_id.as_str()),
            Some("synth_m234:item_robe")
        );

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn hidden_body_mesh_slots_and_material_plumbing_work_deterministically() {
        let mut equipped = BTreeMap::new();
        assert!(hidden_body_mesh_slots(&equipped).is_empty());

        equipped.insert(
            "lower_body".to_string(),
            EquippedApparelSlot {
                slot: "lower_body".to_string(),
                item_id: "synth:item_wrap".to_string(),
                mesh_path: "meshes/props/wrap_worn.glb".to_string(),
                pigment_rgb: [0.2, 0.8, 0.9],
                metallic: 0.72,
                finish_roughness: 0.18,
                thin_film: 0.85,
                emissive: 0.25,
                diffuse_map: None,
                emissive_map: None,
                hide_slots: vec!["footwear".to_string()],
                cloth_sim: None,
                jiggle_enabled: None,
            },
        );
        let hidden = hidden_body_mesh_slots(&equipped);
        assert!(hidden.contains("lower_body"));
        assert!(hidden.contains("pelvis"));
        assert!(hidden.contains("pelvis_attachment"));
        assert!(hidden.contains("genital"));
        assert!(hidden.contains("footwear"));
        assert!(!hidden.contains("head"));

        // Brows/eyebrows alias masking + same-slot collision masking
        let mut head_eq = BTreeMap::new();
        head_eq.insert(
            "eyebrows".to_string(),
            EquippedApparelSlot {
                slot: "eyebrows".to_string(),
                item_id: "synth:item_brows".to_string(),
                mesh_path: "meshes/props/brows.glb".to_string(),
                pigment_rgb: [0.9, 0.9, 0.9],
                metallic: 0.0,
                finish_roughness: 0.4,
                thin_film: 0.0,
                emissive: 0.0,
                diffuse_map: None,
                emissive_map: None,
                hide_slots: vec![],
                cloth_sim: None,
                jiggle_enabled: None,
            },
        );
        let hidden_head = hidden_body_mesh_slots(&head_eq);
        assert!(hidden_head.contains("eyebrows"));
        assert!(hidden_head.contains("brows"));
        assert!(!hidden_head.contains("pelvis"));
        assert!(!hidden_head.contains("pelvis_attachment"));

        // Loose waist_wrap without explicit hide_slots keeps pelvis visible underneath
        let mut wrap_eq = BTreeMap::new();
        wrap_eq.insert(
            "waist_wrap".to_string(),
            EquippedApparelSlot {
                slot: "waist_wrap".to_string(),
                item_id: "synth:item_waist_wrap".to_string(),
                mesh_path: "meshes/props/wrap_worn.glb".to_string(),
                pigment_rgb: [0.95, 0.95, 0.92],
                metallic: 0.0,
                finish_roughness: 0.75,
                thin_film: 0.0,
                emissive: 0.0,
                diffuse_map: None,
                emissive_map: None,
                hide_slots: vec![],
                cloth_sim: None,
                jiggle_enabled: None,
            },
        );
        let hidden_wrap = hidden_body_mesh_slots(&wrap_eq);
        assert!(hidden_wrap.contains("waist_wrap"));
        assert!(!hidden_wrap.contains("pelvis"));
        assert!(!hidden_wrap.contains("pelvis_attachment"));
        assert!(!hidden_wrap.contains("genital"));
    }
}

