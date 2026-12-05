pub mod monsters;
pub mod navigation;

pub use monsters::{
    MonsterAllegiance, MonsterHitResult, MonsterRecipeDef, MonsterRuntime, PartyMonster,
    SiphonSource, SiphonTickOutcome, MAX_PARTY_SIZE, MAX_SUMMONED_PARTY,
};
pub use navigation::{
    has_line_of_sight, pick_roam_point, plan_foot_route, CollisionMap, MoveGait,
};
use oasis_core::elements::ElementTable;
use oasis_core::form_id::FormId;
use oasis_core::opak::OpakArchive;
use oasis_core::pools::{PoolAuditReport, PoolBucket, ResourcePools};
use oasis_core::records::{
    resolve_activator_attachments, BehaviorStep, CompiledPluginInfo, FlickerCurve, LightFlag,
    LightKind, MindController, PackageProcedure, PartComposition, ResolvedRecordData,
    SlmBrainConfig, WaterPoolSpec,
};
use rand_chacha::ChaCha8Rng;
use rand_core::SeedableRng;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, VecDeque};
use std::fs;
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
    pub body_preset: Option<String>,
    pub body_weight: f32,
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
    pub material: MaterialGpuState,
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
    pub pools_audit: PoolAuditReport,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HeadlessRunReport {
    pub cell_id: String,
    pub ticks_executed: u64,
    pub elapsed_ms: f64,
    pub entity_count: usize,
    pub pools_audit: PoolAuditReport,
    pub recent_events: Vec<SimEvent>,
    pub final_actors: Vec<SimEntity>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ActorPerception {
    pub tick: u64,
    pub actor: SimEntity,
    pub nearby_entities: Vec<NearbyEntityInfo>,
    pub water_pool: Option<WaterPoolSpec>,
    pub pools_conserved: bool,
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
    pub flicker: Option<FlickerCurve>,
    pub heat_temp_k: Option<f32>,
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

pub struct SimWorld {
    pub tick: u64,
    pub playing: bool,
    pub seed: u64,
    pub rng: ChaCha8Rng,
    pub elements: ElementTable,
    pub pools: ResourcePools,
    pub plugins: Vec<CompiledPluginInfo>,
    pub record_summaries: Vec<serde_json::Value>,
    pub cell: CellEnvironmentSnapshot,
    pub entities: Vec<SimEntity>,
    pub lights: Vec<SimLight>,
    pub behavior_packages: BTreeMap<String, BehaviorPackageDef>,
    pub behavior_actions: BTreeMap<String, BehaviorActionDef>,
    pub shader_features: Vec<ShaderFeatureState>,
    pub events: Vec<SimEvent>,
    pub player_trail: VecDeque<[f32; 3]>,
    pub monster_recipes: BTreeMap<String, MonsterRecipeDef>,
    pub player_elements_mg: BTreeMap<String, u64>,
    pub party: Vec<PartyMonster>,
    pub monsters: BTreeMap<String, MonsterRuntime>,
    pub prop_initial_mg: BTreeMap<String, u64>,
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

fn synthesize_material_from_parts(
    parts: &BTreeMap<String, PartComposition>,
    elements: &ElementTable,
    ambient_temp_k: f32,
) -> (BTreeMap<String, u64>, MaterialGpuState, f32, f32) {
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
    let mut bio_vol = 0.0f32;
    let mut h2o_vol = 0.0f32;
    let mut mineral_vol = 0.0f32;
    let mut hc_vol = 0.0f32;
    let mut pigment_sum = [0.0f32; 3];
    let mut pigment_w = 0.0f32;
    let mut finish_rough_sum = 0.0f32;
    let mut finish_rough_w = 0.0f32;

    for part in parts.values() {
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
                    if def.category == "Gas" || def.category == "Field" {
                        continue;
                    }
                    let vol = (kg / def.density_kg_m3.max(0.01)).max(0.0001);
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
                        "AlSi" | "Si" | "Ca" => {
                            mineral_vol += vol;
                            if sym == "Si" {
                                glint_vol += vol;
                            }
                        }
                        "NaCl" | "Au" | "Ag" | "Ex" => glint_vol += vol,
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

    if pigment_w > 0.0 {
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
    let mineral_r = (mineral_vol / safe_v).clamp(0.0, 1.0);
    let hc_r = (hc_vol / safe_v).clamp(0.0, 1.0);
    // Hydrated tissue (Bio + H2O), dry fiber/velvet (Bio + HC), pure water (H2O fluid)
    let organic_ratio = if bio_r > 0.1 && h2o_r > 0.05 { (bio_r + h2o_r).clamp(0.0, 1.0) } else { 0.0 };
    let fiber_ratio = if bio_r > 0.1 && h2o_r <= 0.05 { (bio_r + hc_r).clamp(0.0, 1.0) } else { 0.0 };
    let fluid_ratio = if h2o_r > 0.6 && bio_r < 0.05 { h2o_r } else { 0.0 };
    // Polymer/velvet textiles (Bio + HC) should render with soft fabric sheen, not oil-slick iridescence
    if fiber_ratio > 0.12 && glint_vol < 0.01 {
        oil_vol = 0.0;
        thin_film = 0.0;
    }

    let state = MaterialGpuState {
        base_albedo_rgb: albedo,
        metallic: metallic.clamp(0.0, 1.0),
        roughness: roughness.clamp(0.04, 1.0),
        subsurface: subsurface.clamp(0.0, 1.0),
        temperature_k: ambient_temp_k,
        exotic_flux: luminescence,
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

impl SimWorld {
    pub fn from_archive(archive: &OpakArchive, cell_id: &str, seed: u64) -> Result<Self, String> {
        let elements = archive.payload.elements.clone();
        let mut pools = ResourcePools::from_elements(&elements).map_err(|e| e.to_string())?;

        let cell_rec = archive
            .lookup(cell_id)
            .ok_or_else(|| format!("Cell '{cell_id}' not found in .opak archive"))?;

        let (display_name, interior, ambient_temp_k, weather_id, grade_id, bounds_m, water_pool, soundscape, placed_refs) =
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
                } => (
                    display_name.clone(),
                    *interior,
                    *ambient_temp_k,
                    weather.clone(),
                    location_grade.clone(),
                    *bounds_m,
                    water_pool.clone(),
                    soundscape.clone(),
                    placed_refs.clone(),
                ),
                _ => return Err(format!("Record '{cell_id}' is not a Cell")),
            };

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
            if let ResolvedRecordData::ShaderFeatureOverride {
                feature,
                enabled,
                settings,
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
            let base_rec = archive
                .lookup(&pr.base)
                .ok_or_else(|| format!("Placed ref '{}' references missing base '{}'", pr.ref_id, pr.base))?;
            if base_rec.deleted {
                return Err(format!("Placed ref '{}' references deleted base '{}'", pr.ref_id, pr.base));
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
                lights.push(make_sim_light(
                    pr.ref_id.clone(),
                    pr.ref_id.clone(),
                    emit_pos,
                    pr.rotation_deg,
                    base_rec,
                    None,
                    None,
                    None,
                    pr.initial_temp_k.or(*heat_temp_k),
                )?);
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
                    collision_flags,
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
                    for (sym, &mg) in &comp {
                        if let Some(el_idx) = elements.index_of(sym) {
                            pools
                                .transfer(el_idx, PoolBucket::Ambient, PoolBucket::Build, mg, &format!("spawn:{}", pr.ref_id))
                                .map_err(|e| e.to_string())?;
                        }
                    }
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
                    let activators =
                        resolve_activator_attachments(activators, &archive.payload.records)?;
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name.clone().unwrap_or_else(|| pr.ref_id.clone()),
                        kind: "Object".to_string(),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_preset: None,
                        body_weight: 0.5,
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
                    ..
                } => {
                    let (comp, mut mat, mass_kg, volume_m3) =
                        synthesize_material_from_parts(parts, &elements, pr.initial_temp_k.unwrap_or(ambient_temp_k));
                    for (sym, &mg) in &comp {
                        if let Some(el_idx) = elements.index_of(sym) {
                            pools
                                .transfer(el_idx, PoolBucket::Ambient, PoolBucket::Build, mg, &format!("spawn:{}", pr.ref_id))
                                .map_err(|e| e.to_string())?;
                        }
                    }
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

                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name.clone().unwrap_or_else(|| pr.ref_id.clone()),
                        kind: item_class.clone(),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_preset: None,
                        body_weight: 0.5,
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
                        activators: resolve_activator_attachments(
                            activators,
                            &archive.payload.records,
                        )?,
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
                        material: mat,
                    }
                }
                ResolvedRecordData::BuildingPiece {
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
                } => {
                    let (comp, mut mat, mass_kg, volume_m3) =
                        synthesize_material_from_parts(parts, &elements, pr.initial_temp_k.unwrap_or(ambient_temp_k));
                    for (sym, &mg) in &comp {
                        if let Some(el_idx) = elements.index_of(sym) {
                            pools
                                .transfer(el_idx, PoolBucket::Ambient, PoolBucket::Build, mg, &format!("spawn:{}", pr.ref_id))
                                .map_err(|e| e.to_string())?;
                        }
                    }
                    if let Some(t) = pr.initial_temp_k {
                        mat.temperature_k = t;
                    }
                    let _ = (walk_surface, tile_span);
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name.clone().unwrap_or_else(|| pr.ref_id.clone()),
                        kind: format!("BuildingPiece:{:?}", building_role),
                        mesh_archetype: mesh_archetype.clone(),
                        mesh_path: mesh_path.clone(),
                        skeleton_path: None,
                        body_meshes: BTreeMap::new(),
                        anim_rules_path: None,
                        sex: None,
                        body_preset: None,
                        body_weight: 0.5,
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
                        activators: resolve_activator_attachments(
                            activators,
                            &archive.payload.records,
                        )?,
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
                    body_preset,
                    body_weight,
                    skin_albedo_path,
                    skin_normal_path,
                    skin_sss_path,
                    skeleton_path,
                    body_meshes,
                    anim_rules_path,
                    wing_span_m,
                    accent_hex,
                } => {
                    let (comp, mut mat, mass_kg, volume_m3) = synthesize_material_from_parts(
                        body_parts,
                        &elements,
                        pr.initial_temp_k.unwrap_or(309.65),
                    );
                    for (sym, &mg) in &comp {
                        if let Some(el_idx) = elements.index_of(sym) {
                            pools
                                .transfer(el_idx, PoolBucket::Ambient, PoolBucket::Bound, mg, &format!("spawn:{}", pr.ref_id))
                                .map_err(|e| e.to_string())?;
                        }
                    }
                    mat.exotic_flux = mat.exotic_flux.max(if wing_span_m.is_some() { 1.2 } else { 0.0 });
                    SimEntity {
                        entity_id: (idx as u32) + 1,
                        ref_id: pr.ref_id.clone(),
                        base_editor_id: base_rec.editor_id.clone(),
                        form_id: base_rec.form_id,
                        display_name: display_name.clone(),
                        kind: "Actor".to_string(),
                        mesh_archetype: archetype.clone(),
                        mesh_path: None,
                        skeleton_path: skeleton_path.clone(),
                        body_meshes: body_meshes.clone(),
                        anim_rules_path: anim_rules_path.clone(),
                        sex: sex.clone(),
                        body_preset: pr.body_preset.clone().or_else(|| body_preset.clone()),
                        body_weight: pr.body_weight.or(*body_weight).unwrap_or(0.5),
                        skin_albedo_path: skin_albedo_path.clone(),
                        skin_normal_path: skin_normal_path.clone(),
                        skin_sss_path: skin_sss_path.clone(),
                        diffuse_map: body_parts.values().find_map(|p| p.diffuse_map.clone()).or_else(|| skin_albedo_path.clone()),
                        normal_map: body_parts.values().find_map(|p| p.normal_map.clone()).or_else(|| skin_normal_path.clone()),
                        pbr_map: body_parts.values().find_map(|p| p.pbr_map.clone()).or_else(|| skin_sss_path.clone()),
                        emissive_map: body_parts.values().find_map(|p| p.emissive_map.clone()),
                        position: pr.position,
                        rotation_deg: pr.rotation_deg,
                        rotation_quat: oasis_core::skeleton::quat_from_euler_xyz_deg(pr.rotation_deg),
                        mass_kg: mass_kg.max(45.0),
                        volume_m3: volume_m3.max(0.055),
                        dimensions_m: [0.55, *height_m, 0.45],
                        activators: Vec::new(),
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
                        material: mat,
                    }
                }
                _ => {
                    return Err(format!(
                        "Placed ref '{}' base '{}' is not an Item, BuildingPiece, Actor, or Light",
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
        for rec in &archive.payload.records {
            if rec.deleted || rec.disabled {
                continue;
            }
            if let ResolvedRecordData::BehaviorPackage {
                display_name,
                slm_brain,
                steps,
            } = &rec.data
            {
                behavior_packages.insert(
                    rec.editor_id.clone(),
                    BehaviorPackageDef {
                        editor_id: rec.editor_id.clone(),
                        display_name: display_name.clone(),
                        slm_brain: slm_brain.clone(),
                        steps: steps.clone(),
                    },
                );
            } else if let ResolvedRecordData::BehaviorAction {
                display_name,
                procedure,
                curious,
                special,
            } = &rec.data
            {
                behavior_actions.insert(
                    rec.editor_id.clone(),
                    BehaviorActionDef {
                        editor_id: rec.editor_id.clone(),
                        display_name: display_name.clone(),
                        procedure: procedure.clone(),
                        curious: *curious,
                        special: *special,
                    },
                );
            } else if let ResolvedRecordData::MonsterRecipe {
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
            } = &rec.data
            {
                monster_recipes.insert(
                    rec.editor_id.clone(),
                    MonsterRecipeDef::from_record(
                        rec.editor_id.clone(),
                        rec.form_id,
                        display_name.clone(),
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
                    ),
                );
            }
        }

        let prop_initial_mg = entities
            .iter()
            .filter(|e| e.kind != "Actor")
            .map(|e| (e.ref_id.clone(), e.composition_mg.values().copied().sum()))
            .collect();

        Ok(Self {
            tick: 0,
            playing: true,
            seed,
            rng: ChaCha8Rng::seed_from_u64(seed),
            elements,
            pools,
            plugins: archive.payload.plugins.clone(),
            record_summaries,
            cell,
            entities,
            lights,
            behavior_packages,
            behavior_actions,
            shader_features,
            events: Vec::new(),
            player_trail: VecDeque::with_capacity(32),
            monster_recipes,
            player_elements_mg: BTreeMap::new(),
            party: Vec::new(),
            monsters: BTreeMap::new(),
            prop_initial_mg,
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
        })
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

        // Collect radiative heat emitters from Light records with heat_temp_k > 420 K
        let heat_sources: Vec<([f32; 3], f32)> = self
            .lights
            .iter()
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
        let mut pending_pyrolysis: Vec<(usize, u64, String)> = Vec::new();
        let mut pending_replans: Vec<(usize, [f32; 3], MoveGait)> = Vec::new();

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

            // 5. Bio pyrolysis if over 523.15 K (250 C), conserving exact mg in ResourcePools
            if ent.material.temperature_k > 523.15 {
                if let (Some(b_i), Some(_c_i)) = (bio_idx, c_idx) {
                    let bio_mg = ent.composition_mg.get("Bio").copied().unwrap_or(0);
                    if bio_mg >= 1_000 {
                        let burn_mg = (bio_mg / 100).max(500).min(bio_mg);
                        ent.composition_mg.insert("Bio".to_string(), bio_mg - burn_mg);
                        *ent.composition_mg.entry("C".to_string()).or_insert(0) += burn_mg;
                        ent.material.char_ratio = (ent.material.char_ratio + 0.04).min(1.0);
                        pending_pyrolysis.push((b_i, burn_mg, ent.ref_id.clone()));
                    }
                }
            }

            // 6. Winged Program embodiment proximity resonance ("My wings glow when I see you")
            if ent.wing_span_m.is_some() {
                let mut target_flux = 1.15 + ent.target_exotic_boost;
                if let Some(vp) = visitor_pos {
                    let dx = ent.position[0] - vp[0];
                    let dz = ent.position[2] - vp[2];
                    let dist = (dx * dx + dz * dz).sqrt();
                    if dist < 5.5 {
                        target_flux += (1.0 - dist / 5.5) * 1.8;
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

        for (b_i, burn_mg, ref_id) in pending_pyrolysis {
            let bucket = PoolBucket::Build;
            let _ = self
                .pools
                .transfer(b_i, bucket, PoolBucket::Waste, burn_mg, &format!("pyrolysis:{ref_id}"));
        }

        for (kind, actor, detail) in pending_events {
            self.push_event(&kind, &actor, detail);
        }

        self.step_monsters_tick(visitor_pos);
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
                    if let Some(tp) = target_pos_for_actor {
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
            pools_conserved: self.pools.audit().all_conserved,
        })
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
            pools_audit: self.pools.audit(),
        }
    }
}

pub fn run_headless_sim(
    opak_path: &Path,
    cell_id: &str,
    ticks: u64,
    seed: u64,
    pools_out: Option<&Path>,
) -> Result<HeadlessRunReport, String> {
    let archive = OpakArchive::open_mmap(opak_path)?;
    let mut world = SimWorld::from_archive(&archive, cell_id, seed)?;
    let t0 = Instant::now();
    world.step_ticks(ticks);
    let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;

    if let Some(out_path) = pools_out {
        if let Some(parent) = out_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let serialized = serde_json::to_string_pretty(&world.pools).map_err(|e| e.to_string())?;
        fs::write(out_path, serialized).map_err(|e| e.to_string())?;
    }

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
        pools_audit: world.pools.audit(),
        recent_events: world.events.iter().rev().take(25).cloned().collect(),
        final_actors,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use forge_pack::build_opak;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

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
            "schema_version: 1\ngenesis_ambient_kg:\n  Bio: 1000\n  H2O: 5000\n  Ex: 10\nelements:\n  - index: 0\n    symbol: Bio\n    name: Biomass\n    category: Organic\n    density_kg_m3: 950.0\n    melt_c: null\n    boil_or_ignite_c: 250.0\n    thermal_conductivity: 0.2\n    base_albedo_rgb: [0.36, 0.25, 0.16]\n    metallic: 0.0\n    roughness: 0.8\n    subsurface: 0.4\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n  - index: 1\n    symbol: H2O\n    name: Water\n    category: Fluid\n    density_kg_m3: 1000.0\n    melt_c: 0.0\n    boil_or_ignite_c: 100.0\n    thermal_conductivity: 0.6\n    base_albedo_rgb: [0.15, 0.25, 0.30]\n    metallic: 0.0\n    roughness: 0.05\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n  - index: 2\n    symbol: Ex\n    name: Exotic Field\n    category: Field\n    density_kg_m3: 0.01\n    melt_c: null\n    boil_or_ignite_c: null\n    thermal_conductivity: 5.0\n    base_albedo_rgb: [0.66, 0.33, 0.97]\n    metallic: 0.2\n    roughness: 0.15\n    subsurface: 0.0\n    luminescence: 1.5\n    thin_film_iridescence: 0.8\n    oxidizes: false\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        fs::write(
            core.join("actor.yaml"),
            "record_type: Actor\nlocal_id: 0x000100\neditor_id: core:actor_sebile\nkeywords: []\ndata:\n  display_name: Sebile\n  archetype: winged_program\n  height_m: 1.65\n  wing_span_m: 1.45\n  accent_hex: '#A855F7'\n  mind:\n    controller: program\n    program_id: sebile\n    default_posture: sitting_poolside\n  body_parts:\n    body:\n      material_mg: { Bio: 45000000, H2O: 10000000 }\n    wings:\n      material_mg: { Bio: 200000 }\n      surface_coat_mg: { Ex: 15000 }\n",
        )
        .unwrap();
        fs::write(
            core.join("cells/pool.yaml"),
            "record_type: Cell\nlocal_id: 0x000200\neditor_id: core:cell_pool\nkeywords: []\ndata:\n  display_name: Sanctuary\n  interior: true\n  ambient_temp_k: 294.15\n  bounds_m: [14.0, 6.0, 14.0]\n  water_pool:\n    center: [0.0, -0.6, 0.0]\n    size: [6.0, 1.2, 6.0]\n    temp_k: 301.15\n    clarity: 0.9\n  placed_refs:\n    - ref_id: sebile_01\n      base: core:actor_sebile\n      position: [0.0, 0.0, -3.35]\n      rotation_deg: [0.0, 0.0, 0.0]\n",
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
    fn fast_forward_5000_ticks_conserves_mass_and_wade_wets_actor() {
        let (mut world, root) = test_world();
        world.apply_intent("sebile_01", ActorIntent::WadeInPool).unwrap();
        let t0 = Instant::now();
        world.step_ticks(5000);
        let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        assert!(elapsed_ms < 1000.0, "5000 ticks took {elapsed_ms}ms");
        let audit = world.pools.audit();
        assert!(audit.all_conserved);
        assert_eq!(audit.total_delta_mg, 0);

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
            "schema_version: 1\ngenesis_ambient_kg:\n  Fe: 5000\nelements:\n  - index: 0\n    symbol: Fe\n    name: Iron\n    category: Metal\n    density_kg_m3: 7870.0\n    melt_c: 1538.0\n    boil_or_ignite_c: null\n    thermal_conductivity: 80.0\n    base_albedo_rgb: [0.56, 0.57, 0.58]\n    metallic: 1.0\n    roughness: 0.35\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: true\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        fs::write(
            core.join("floor.yaml"),
            "record_type: Item\nlocal_id: 0x000102\neditor_id: core:item_floor\nkeywords: []\ndata:\n  item_class: Architecture\n  mesh_archetype: floor\n  dimensions_m: [10.0, 0.4, 10.0]\n  parts:\n    slab:\n      material_mg: { Fe: 10000000 }\n",
        )
        .unwrap();
        fs::write(
            core.join("light.yaml"),
            "record_type: Light\nlocal_id: 0x000103\neditor_id: core:light_brazier\nkeywords: []\ndata:\n  display_name: Brazier\n  color_rgb: [226, 140, 63]\n  lumen_fade: 2.2\n  radius_m: 8.0\n  emit_offset: [0.0, 0.6, 0.0]\n  heat_temp_k: 950.0\n  dimensions_m: [0.8, 1.0, 0.8]\n  parts:\n    bowl:\n      material_mg: { Fe: 4000000 }\n  flags: [inverse_square, shadow_caster]\n",
        )
        .unwrap();
        fs::write(
            core.join("cells/room.yaml"),
            "record_type: Cell\nlocal_id: 0x000200\neditor_id: core:cell_room\nkeywords: []\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 294.15\n  bounds_m: [10.0, 5.0, 10.0]\n  placed_refs:\n    - ref_id: floor_01\n      base: core:item_floor\n      position: [0.0, 0.0, 0.0]\n    - ref_id: brazier_01\n      base: core:light_brazier\n      position: [0.5, 0.0, 0.5]\n",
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
        assert!((world.lights[0].position[1] - 0.6).abs() < 1e-4);

        world.step_ticks(5000);
        let floor = world.entities.iter().find(|e| e.ref_id == "floor_01").unwrap();
        assert!(floor.material.temperature_k < 400.0, "floor overheated to {}", floor.material.temperature_k);
        assert!(world.pools.audit().all_conserved);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn part_composition_pigment_and_element_ratios_synthesize_cleanly() {
        let reg: ElementTable = serde_json::from_str(
            r#"{
              "schema_version": 1,
              "genesis_ambient_kg": { "Bio": 1000, "H2O": 1000, "AlSi": 1000, "HC": 1000 },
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
        assert!(world.pools.audit().all_conserved);
        let _ = fs::remove_dir_all(root);
    }
}
