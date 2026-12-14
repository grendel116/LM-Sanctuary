use crate::form_id::FormId;
use crate::xpbd::{AnatomyChainSpec, ClothLatticeSpec, ClothedMultipliers, RegionPresetPair, WingChainSpec};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PluginKind {
    Master,
    Plugin,
    Light,
    Adaptive,
}

fn default_plugin_kind() -> PluginKind {
    PluginKind::Adaptive
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ColliderShapeDef {
    Sphere { radius_m: f32 },
    Capsule { half_height_m: f32, radius_m: f32 },
    Box { half_extents_m: [f32; 3] },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ColliderMode {
    Static,
    Dynamic,
    Kinematic,
}

fn default_collider_mode() -> ColliderMode {
    ColliderMode::Static
}

fn default_collider_friction() -> f32 {
    0.6
}

fn default_collider_restitution() -> f32 {
    0.05
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ColliderDef {
    #[serde(default)]
    pub offset_m: [f32; 3],
    #[serde(default)]
    pub rotation_deg: [f32; 3],
    #[serde(default = "default_collider_mode")]
    pub mode: ColliderMode,
    #[serde(default = "default_collider_friction")]
    pub friction: f32,
    #[serde(default = "default_collider_restitution")]
    pub restitution: f32,
    pub shape: ColliderShapeDef,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ParticleCollisionPolicy {
    None,
    Collide,
    KillOnHit,
    Stick,
}

impl Default for ParticleCollisionPolicy {
    fn default() -> Self {
        Self::None
    }
}

fn default_particle_restitution() -> f32 {
    0.25
}

fn default_particle_friction() -> f32 {
    0.6
}

fn default_particle_radius() -> f32 {
    0.02
}

fn default_one_f32() -> f32 {
    1.0
}

fn default_ammo_count() -> u32 {
    20
}

fn default_arrow_recovery_chance() -> f32 {
    0.10
}

fn default_consumable_max_stack() -> u32 {
    3
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConsumableKind {
    Potion,
    SpellBook,
    Poison,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ConsumableSpec {
    pub kind: ConsumableKind,
    #[serde(default)]
    pub effects: Vec<EffectEntry>,
    #[serde(default)]
    pub stat_bonus_key: Option<String>,
    #[serde(default)]
    pub teaches_spell_id: Option<String>,
    #[serde(default = "default_consumable_max_stack")]
    pub max_hold_stack: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AmmoSpec {
    pub projectile_id: String,
    #[serde(default = "default_ammo_count")]
    pub count: u32,
    #[serde(default = "default_arrow_recovery_chance")]
    pub recovery_chance: f32,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SubstanceState {
    Fluid,
    Granular,
}

/// Matter that rests as a per-container volume and becomes simulated
/// particles when disturbed. `material_mg_per_liter` draws from the same
/// element pools as every other Form.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SubstanceDef {
    pub state: SubstanceState,
    pub density_kg_m3: f32,
    pub color_rgba: [f32; 4],
    pub particle_radius_m: f32,
    pub material_mg_per_liter: BTreeMap<String, u64>,
    /// Fluid: dynamic viscosity in Pa*s (water ~0.001, honey ~10).
    #[serde(default)]
    pub viscosity_pa_s: f32,
    /// Fluid: surface tension in N/m (water ~0.072).
    #[serde(default)]
    pub surface_tension_n_m: f32,
    /// Granular: angle of repose in degrees.
    #[serde(default)]
    pub friction_angle_deg: f32,
    /// Granular: 0 = dry sand, 1 = tightly packed clay.
    #[serde(default)]
    pub cohesion: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ParticleEmitterDef {
    pub emission_rate_hz: f32,
    pub lifetime_s: f32,
    pub initial_velocity_mps: [f32; 3],
    #[serde(default)]
    pub velocity_spread_mps: [f32; 3],
    #[serde(default)]
    pub acceleration_mps2: [f32; 3],
    pub size_start_m: f32,
    pub size_end_m: f32,
    pub color_start_rgba: [f32; 4],
    pub color_end_rgba: [f32; 4],
    #[serde(default)]
    pub emissive: f32,
    #[serde(default)]
    pub temperature_k: f32,
    #[serde(default)]
    pub collision_policy: ParticleCollisionPolicy,
    #[serde(default)]
    pub gravity_scale: f32,
    #[serde(default = "default_particle_restitution")]
    pub restitution: f32,
    #[serde(default = "default_particle_friction")]
    pub friction: f32,
    #[serde(default)]
    pub drag: f32,
    #[serde(default = "default_particle_radius")]
    pub particle_radius_m: f32,
    #[serde(default)]
    pub substance: Option<String>,
    #[serde(default)]
    pub impact_emitter: Option<String>,
    pub max_particles: usize,
}

impl Default for ParticleEmitterDef {
    fn default() -> Self {
        Self {
            emission_rate_hz: 24.0,
            lifetime_s: 1.0,
            initial_velocity_mps: [0.0, 1.0, 0.0],
            velocity_spread_mps: [0.1, 0.1, 0.1],
            acceleration_mps2: [0.0, 0.0, 0.0],
            size_start_m: 0.04,
            size_end_m: 0.01,
            color_start_rgba: [1.0, 1.0, 1.0, 1.0],
            color_end_rgba: [1.0, 1.0, 1.0, 0.0],
            emissive: 0.0,
            temperature_k: 293.15,
            collision_policy: ParticleCollisionPolicy::None,
            gravity_scale: 0.0,
            restitution: default_particle_restitution(),
            friction: default_particle_friction(),
            drag: 0.0,
            particle_radius_m: default_particle_radius(),
            substance: None,
            impact_emitter: None,
            max_particles: 32,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct EffectEntry {
    pub effect_id: String,
    #[serde(default = "default_one_f32")]
    pub magnitude: f32,
    #[serde(default)]
    pub area_m: f32,
    #[serde(default)]
    pub duration_s: f32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MagicEffectArchetype {
    Impulse,
    DamageHealth,
    RestoreHealth,
    RestoreStamina,
    RestoreMagicka,
    Light,
    Telekinesis,
    Status,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MagicEffectDelivery {
    SelfOnly,
    Touch,
    Cone,
    Projectile,
    Area,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LoadOrderEntry {
    pub path: String,
    pub enabled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LoadOrderFile {
    pub schema_version: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub active_plugin: Option<String>,
    pub plugins: Vec<LoadOrderEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PluginManifest {
    pub schema_version: u32,
    pub id: String,
    #[serde(default = "default_plugin_kind")]
    pub kind: PluginKind,
    pub version: String,
    pub author: String,
    #[serde(default)]
    pub masters: Vec<String>,
    pub description: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AnimKeyframeRecord {
    pub time_s: f32,
    #[serde(default)]
    pub rot_deg: [f32; 3],
    #[serde(default)]
    pub rot_quat: Option<[f32; 4]>,
    #[serde(default)]
    pub pos_offset: [f32; 3],
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum RecordType {
    Object,
    Item,
    Actor,
    Skeleton,
    Physics,
    Animation,
    Monster,
    Light,
    Particle,
    Substance,
    Soundscape,
    Sound,
    Prefab,
    Cell,
    Weather,
    Grade,
    Wind,
    Shader,
    Article,
    Map,
    Board,
    Quest,
    Scene,
}

/// Authoring YAML record (either a new definition or a subrecord-level override).
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AuthoringRecord {
    pub record_type: RecordType,
    pub local_id: Option<u32>,
    pub editor_id: Option<String>,
    #[serde(rename = "override")]
    pub override_target: Option<String>,
    #[serde(default)]
    pub disabled: Option<bool>,
    #[serde(default)]
    pub deleted: Option<bool>,
    pub data: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PartComposition {
    pub material_mg: BTreeMap<String, u64>,
    #[serde(default)]
    pub surface_coat_mg: BTreeMap<String, u64>,
    #[serde(default)]
    pub pigment_rgb: Option<[f32; 3]>,
    #[serde(default)]
    pub finish_roughness: Option<f32>,
    #[serde(default)]
    pub diffuse_map: Option<String>,
    #[serde(default)]
    pub normal_map: Option<String>,
    #[serde(default)]
    pub pbr_map: Option<String>,
    #[serde(default)]
    pub emissive_map: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActivatorKind {
    Sit,
    Pickup,
    Interact,
    DisplayMount,
    LightCandle,
    ToggleBrazier,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum EquipSlot {
    RightHand,
    LeftHand,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum WeaponClass {
    Short,
    Long,
    Bow,
    Shield,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ObjectActivator {
    pub id: String,
    pub kind: ActivatorKind,
    #[serde(default)]
    pub offset: [f32; 3],
    #[serde(default)]
    pub facing_yaw_deg: f32,
    #[serde(default)]
    pub posture: Option<String>,
    #[serde(default)]
    pub equip_slot: Option<EquipSlot>,
    #[serde(default)]
    pub weapon_class: Option<WeaponClass>,
    #[serde(default)]
    pub grip_euler_deg: [f32; 3],
    #[serde(default)]
    pub attach_offset: [f32; 3],
    #[serde(default)]
    pub attach_euler_deg: [f32; 3],
    #[serde(default)]
    pub sound_effects: BTreeMap<String, String>,
    #[serde(default)]
    pub target_light_ref_id: Option<String>,
    #[serde(default)]
    pub target_emitter_ref_id: Option<String>,
    #[serde(default)]
    pub target_emitter_ref_ids: Vec<String>,
    pub prompt: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ActivatorAttachment {
    pub id: String,
    pub activator: String,
    #[serde(default)]
    pub offset: [f32; 3],
    #[serde(default)]
    pub facing_yaw_deg: f32,
    #[serde(default)]
    pub attach_offset: [f32; 3],
    #[serde(default)]
    pub attach_euler_deg: [f32; 3],
    #[serde(default)]
    pub target_light_ref_id: Option<String>,
    #[serde(default)]
    pub target_emitter_ref_id: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct CreationRule {
    #[serde(default)]
    pub requires_local_pool: Vec<String>,
    #[serde(default)]
    pub waste_byproduct_mg: BTreeMap<String, u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MindController {
    Reflex,
    Player,
    Program,
    LocalSlm,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct DialogueTopicRule {
    pub id: String,
    #[serde(default)]
    pub keywords: Vec<String>,
    #[serde(default)]
    pub require_flags: Vec<String>,
    #[serde(default)]
    pub exclude_flags: Vec<String>,
    #[serde(default)]
    pub parent_topic: Option<String>,
    pub response: String,
    #[serde(default)]
    pub script: Option<String>,
    #[serde(default)]
    pub set_flags: Vec<String>,
    #[serde(default)]
    pub trigger_scene: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MindConfig {
    pub controller: MindController,
    #[serde(default)]
    pub program_id: Option<String>,
    pub default_posture: String,
    #[serde(default)]
    pub packages: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub dialogue_topics: Vec<DialogueTopicRule>,
}

fn default_decision_interval_s() -> f32 {
    18.0
}

fn default_true() -> bool {
    true
}

fn default_sandbox_interact_radius_m() -> f32 {
    6.0
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum PackageCondition {
    InDialogue { value: bool },
    PlayerDistanceMaxM { meters: f32 },
    PlayerDistanceMinM { meters: f32 },
    PlayerPosturePrefix { prefix: String },
    /// True when ANY nearby entity (player included) holds a posture prefix —
    /// the dance-contagion condition. `value: false` inverts it so a
    /// long-running step can yield to a higher dance step.
    NearbyActorPosturePrefix {
        prefix: String,
        meters: f32,
        #[serde(default = "default_true")]
        value: bool,
    },
    ActorTempBelowK { temp_k: f32 },
    ActorTempAboveK { temp_k: f32 },
    ActorWetnessAbove { ratio: f32 },
    PlayerWeaponDrawn { value: bool },
    InCombat { value: bool },
    NearbyCombatWithinM {
        meters: f32,
        #[serde(default = "default_true")]
        value: bool,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum PackageProcedure {
    Idle,
    DialogueConverse,
    CompanionSitNearPlayer { max_dist_m: f32 },
    SitNearest {
        max_dist_m: f32,
        #[serde(default)]
        posture: String,
    },
    SitAtActivator {
        target_ref: String,
        #[serde(default)]
        activator_id: Option<String>,
        posture: String,
    },
    WarmAtBrazier { max_dist_m: f32 },
    WadeInPool,
    Dance { duration_s: f32 },
    ObserveDancer { radius_m: f32 },
    JoinDance { radius_m: f32 },
    FlockSocialize {
        radius_m: f32,
        social_distance_m: f32,
    },
    ApproachPlayer { run: bool },
    PulseField { intensity: f32 },
    Sandbox {
        radius_m: f32,
        dwell_s: f32,
        #[serde(default)]
        preferred_refs: Vec<String>,
        #[serde(default = "default_sandbox_interact_radius_m")]
        interact_radius_m: f32,
        #[serde(default)]
        run: bool,
    },
    /// Force the actor's posture directly (e.g. `grooving`) so NPC dance
    /// contagion uses the same mechanism the player's Key G path uses.
    SetPosture { posture: String },
    ClearBattlefield { safe_radius_m: f32 },
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct BehaviorStep {
    /// All conditions must hold for this step to run.
    #[serde(default)]
    pub conditions: Vec<PackageCondition>,
    pub procedure: PackageProcedure,
    #[serde(default)]
    pub curious: bool,
    #[serde(default)]
    pub special: bool,
    /// Per-step SLM brain; falls back to the package-level brain when absent.
    #[serde(default)]
    pub slm_brain: Option<SlmBrainConfig>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SlmBrainConfig {
    pub enabled: bool,
    #[serde(default)]
    pub card_id: Option<String>,
    #[serde(default)]
    pub inline_persona: Option<String>,
    pub goal_directive: String,
    #[serde(default)]
    pub allowed_actions: Vec<String>,
    #[serde(default)]
    pub action_priorities: BTreeMap<String, i32>,
    #[serde(default = "default_decision_interval_s")]
    pub decision_interval_s: f32,
    #[serde(default)]
    pub speak_on_enter: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct WaterPoolSpec {
    pub center: [f32; 3],
    pub size: [f32; 3],
    pub temp_k: f32,
    pub clarity: f32,
    /// 0.0 = empty, 1.0 = full; fluid emitters fill it from there.
    #[serde(default = "full_pool")]
    pub initial_fill: f32,
}

fn full_pool() -> f32 {
    1.0
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum LightKind {
    Omni,
    Spot {
        #[serde(default = "default_spot_inner")]
        inner_deg: f32,
        #[serde(default = "default_spot_outer")]
        outer_deg: f32,
    },
}

impl Default for LightKind {
    fn default() -> Self {
        Self::Omni
    }
}

fn default_spot_inner() -> f32 {
    24.0
}

fn default_spot_outer() -> f32 {
    48.0
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LightFlag {
    InverseSquare,
    ShadowCaster,
    PortalStrict,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct FlickerKey {
    pub time_s: f32,
    pub value: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct FlickerCurve {
    pub period_s: f32,
    pub keys: Vec<FlickerKey>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct LightAttachment {
    pub light: String,
    #[serde(default)]
    pub offset: [f32; 3],
    #[serde(default)]
    pub rotation_deg: [f32; 3],
    #[serde(default)]
    pub color_override: Option<[u8; 3]>,
    #[serde(default)]
    pub lumen_scale: Option<f32>,
    #[serde(default)]
    pub radius_override: Option<f32>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct LightPlacerRule {
    #[serde(default)]
    pub models: Vec<String>,
    #[serde(default)]
    pub records: Vec<String>,
    pub lights: Vec<LightAttachment>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct LightPlacerFile {
    pub schema_version: u32,
    pub rules: Vec<LightPlacerRule>,
}

fn default_warp_trigger_radius_m() -> f32 {
    1.4
}

fn default_wind_strength() -> f32 {
    0.25
}

fn default_trample_radius() -> f32 {
    0.85
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct DoorWarpSpec {
    pub target_cell: String,
    #[serde(default)]
    pub target_spawn_ref: Option<String>,
    #[serde(default)]
    pub target_pos: Option<[f32; 3]>,
    #[serde(default)]
    pub target_yaw_deg: Option<f32>,
    #[serde(default = "default_warp_trigger_radius_m")]
    pub trigger_radius_m: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct FoliagePatchDef {
    pub id: String,
    pub mesh_path: String,
    #[serde(default)]
    pub shader_path: Option<String>,
    #[serde(default = "default_wind_strength")]
    pub wind_strength: f32,
    #[serde(default = "default_trample_radius")]
    pub trample_radius_m: f32,
    #[serde(default)]
    pub instances: Vec<[f32; 4]>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorldClockPhase {
    Morning,
    Day,
    Night,
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct ClockLightingState {
    pub phase: WorldClockPhase,
    pub time_of_day_h: f32,
    pub ambient_top: [f32; 3],
    pub ambient_bottom: [f32; 3],
    pub exposure: f32,
    pub night_emissive_boost: f32,
    pub sun_dir: [f32; 3],
    pub sun_color: [f32; 3],
}

pub fn clock_phase_of_hour(hour: f32) -> WorldClockPhase {
    let h = hour.rem_euclid(24.0);
    if (4.0..10.0).contains(&h) {
        WorldClockPhase::Morning
    } else if (10.0..18.0).contains(&h) {
        WorldClockPhase::Day
    } else {
        WorldClockPhase::Night
    }
}

pub fn evaluate_clock_lighting(
    time_of_day_h: f32,
    base_top: [f32; 3],
    base_bottom: [f32; 3],
    base_exposure: f32,
) -> ClockLightingState {
    let h = time_of_day_h.rem_euclid(24.0);
    let phase = clock_phase_of_hour(h);
    let (top_mul, bot_mul, exp_mul, night_emissive_boost, sun_dir, sun_color) = match phase {
        WorldClockPhase::Morning => (
            [1.18, 1.04, 0.92],
            [0.95, 0.85, 0.78],
            1.04,
            0.35,
            [-0.75, 0.42, 0.50],
            [1.0, 0.84, 0.68],
        ),
        WorldClockPhase::Day => (
            [1.35, 1.38, 1.42],
            [1.10, 1.08, 1.05],
            1.08,
            0.0,
            [-0.28, 0.88, 0.38],
            [1.0, 0.98, 0.94],
        ),
        WorldClockPhase::Night => (
            [0.62, 0.68, 1.05],
            [0.52, 0.56, 0.84],
            0.94,
            1.35,
            [0.35, 0.52, -0.78],
            [0.42, 0.54, 0.92],
        ),
    };
    ClockLightingState {
        phase,
        time_of_day_h: h,
        ambient_top: [base_top[0] * top_mul[0], base_top[1] * top_mul[1], base_top[2] * top_mul[2]],
        ambient_bottom: [base_bottom[0] * bot_mul[0], base_bottom[1] * bot_mul[1], base_bottom[2] * bot_mul[2]],
        exposure: base_exposure * exp_mul,
        night_emissive_boost,
        sun_dir,
        sun_color,
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SpatialShaderTraits {
    pub is_spatial: bool,
    pub wind_speed: f32,
    pub wind_strength: f32,
    pub trample_radius_m: f32,
    pub toony_factor: f32,
    pub albedo_tint: Option<[f32; 3]>,
    pub roughness_override: Option<f32>,
}

impl Default for SpatialShaderTraits {
    fn default() -> Self {
        Self {
            is_spatial: true,
            wind_speed: 2.2,
            wind_strength: 0.25,
            trample_radius_m: 0.85,
            toony_factor: 0.0,
            albedo_tint: None,
            roughness_override: None,
        }
    }
}

pub fn parse_spatial_shader_traits(source: &str) -> SpatialShaderTraits {
    let mut out = SpatialShaderTraits::default();
    let parse_f32_after = |line: &str, name: &str| -> Option<f32> {
        if !line.contains(name) {
            return None;
        }
        let eq = line.split_once('=')?.1;
        let tok = eq.split(';').next()?.trim();
        tok.parse::<f32>().ok().filter(|v| v.is_finite())
    };
    for raw in source.lines() {
        let line = raw.trim();
        if line.starts_with("//") || line.is_empty() {
            continue;
        }
        if line.contains("shader_type") {
            out.is_spatial = line.contains("spatial");
        }
        if let Some(v) = parse_f32_after(line, "wind_speed") {
            out.wind_speed = v.clamp(0.0, 20.0);
        }
        if let Some(v) = parse_f32_after(line, "wind_strength") {
            out.wind_strength = v.clamp(0.0, 3.0);
        }
        if let Some(v) = parse_f32_after(line, "trample_radius") {
            out.trample_radius_m = v.clamp(0.0, 6.0);
        }
        if let Some(v) = parse_f32_after(line, "toony") {
            out.toony_factor = v.clamp(0.0, 1.0);
        }
        if line.contains("ROUGHNESS") {
            if let Some(v) = parse_f32_after(line, "ROUGHNESS") {
                out.roughness_override = Some(v.clamp(0.04, 1.0));
            }
        }
        if line.contains("ALBEDO") && line.contains("vec3") {
            if let (Some(l), Some(r)) = (line.find("vec3"), line.rfind(')')) {
                let inner = &line[l..r];
                if let Some((_, args)) = inner.split_once('(') {
                    let nums: Vec<f32> = args
                        .split(',')
                        .filter_map(|s| s.trim().parse::<f32>().ok())
                        .collect();
                    if nums.len() >= 3 {
                        out.albedo_tint = Some([
                            nums[0].clamp(0.0, 1.0),
                            nums[1].clamp(0.0, 1.0),
                            nums[2].clamp(0.0, 1.0),
                        ]);
                    }
                }
            }
        }
    }
    out
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum QuestCondition {
    FlagSet { flag: String },
    HasItem { item_id: String, #[serde(default = "default_min_count")] min_count: u32 },
    InCell { cell_id: String },
    ActorInCombat { actor_ref: String, in_combat: bool },
    SceneCompleted { scene_id: String },
    TopicVisited { actor_ref: String, topic_id: String },
}

fn default_min_count() -> u32 {
    1
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct QuestObjectiveDef {
    pub id: String,
    pub description: String,
    pub condition: QuestCondition,
    #[serde(default)]
    pub optional: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SceneActorBinding {
    pub actor_ref: String,
    pub start_pos: [f32; 3],
    #[serde(default)]
    pub start_yaw_deg: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SceneAction {
    MoveTo { target: [f32; 3], #[serde(default)] run: bool },
    PlayAnim { posture: String, #[serde(default = "default_scene_wait")] duration_s: f32 },
    Speak { text: String, #[serde(default = "default_scene_wait")] duration_s: f32 },
    LookAt { target_id: String },
    Wait { duration_s: f32 },
    SetFlag { flag: String },
}

fn default_scene_wait() -> f32 {
    2.5
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ScenePhaseStep {
    pub phase: u32,
    pub actor_ref: String,
    pub action: SceneAction,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct PlacedRef {
    pub ref_id: String,
    pub base: String,
    pub position: [f32; 3],
    #[serde(default)]
    pub rotation_deg: [f32; 3],
    #[serde(default = "default_scale")]
    pub scale: f32,
    #[serde(default)]
    pub initial_temp_k: Option<f32>,
    #[serde(default)]
    pub posture: Option<String>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub body_morphs: BTreeMap<String, f32>,
    #[serde(default)]
    pub disabled: bool,
    #[serde(default)]
    pub plane: u8,
    #[serde(default)]
    pub is_roof: bool,
    #[serde(default)]
    pub state_open: bool,
    #[serde(default)]
    pub light_enabled: Option<bool>,
    #[serde(default)]
    pub particle_enabled: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub door_warp: Option<DoorWarpSpec>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub scripts: Vec<crate::scripts::ScriptAttachment>,
}

fn default_scale() -> f32 {
    1.0
}

fn default_tile_span() -> [u8; 2] {
    [1, 1]
}

/// 32-bit collision bitmask for building pieces and solid items.
pub mod collision {
    pub const SOLID_OBJECT: u32 = 1 << 0;
    pub const BLOCKS_PROJECTILE: u32 = 1 << 1;
    pub const WALL_NORTH: u32 = 1 << 2;
    pub const WALL_EAST: u32 = 1 << 3;
    pub const WALL_SOUTH: u32 = 1 << 4;
    pub const WALL_WEST: u32 = 1 << 5;
    pub const FLOOR_DECORATION: u32 = 1 << 6;
    pub const BLOCKS_ACTORS_ONLY: u32 = 1 << 7;

    /// All bits defined above; validation rejects anything outside this mask.
    pub const ALL: u32 = SOLID_OBJECT
        | BLOCKS_PROJECTILE
        | WALL_NORTH
        | WALL_EAST
        | WALL_SOUTH
        | WALL_WEST
        | FLOOR_DECORATION
        | BLOCKS_ACTORS_ONLY;

    /// Directional wall bits in rotation order N -> E -> S -> W.
    const WALL_RING: [u32; 4] = [WALL_NORTH, WALL_EAST, WALL_SOUTH, WALL_WEST];

    /// Quantize a yaw to a 0..=3 quadrant (0=N, 1=E, 2=S, 3=W).
    /// Odd quadrants swap a shape's X/Z half-extents.
    pub fn yaw_quadrant(yaw_deg: f32) -> usize {
        ((yaw_deg.rem_euclid(360.0) / 90.0).round() as i64).rem_euclid(4) as usize
    }

    /// Rotate directional WALL_* bits by yaw (quantized to 90-degree quadrants).
    /// Non-directional bits pass through unchanged.
    pub fn rotate_yaw_deg(flags: u32, yaw_deg: f32) -> u32 {
        let quadrant = yaw_quadrant(yaw_deg);
        let mut out = flags & !WALL_RING.iter().copied().fold(0, |a, b| a | b);
        for (i, bit) in WALL_RING.iter().copied().enumerate() {
            if flags & bit != 0 {
                out |= WALL_RING[(i + quadrant) % 4];
            }
        }
        out
    }

    /// Nav grid blocks when the piece is a solid obstacle or actor-only blocker,
    /// unless placed with `state_open` (open doorways stop blocking).
    pub fn blocks_nav(flags: u32, state_open: bool) -> bool {
        !state_open && (flags & (SOLID_OBJECT | BLOCKS_ACTORS_ONLY)) != 0
    }

    /// Line of sight blocks when the piece stops projectiles, unless open.
    pub fn blocks_los(flags: u32, state_open: bool) -> bool {
        !state_open && (flags & BLOCKS_PROJECTILE) != 0
    }
}

/// Building role for a `BuildingPiece`. Snake_case in YAML/JSON.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum BuildingRole {
    Floor,
    Wall,
    WallWindow,
    WallDoorway,
    Pillar,
    Roof,
    Stair,
    Ramp,
    Bridge,
    Trim,
}

/// Multi-plane walk surface definition (Phase 1: schema only;
/// consumed by stair/ramp pathing in a later phase).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct WalkSurfaceDef {
    pub start_y_m: f32,
    pub end_y_m: f32,
    /// Signed plane shift when crossing this surface end to end.
    pub plane_delta: i8,
}

fn default_size_bias() -> f32 {
    0.04
}

fn default_source_radius() -> f32 {
    0.12
}

fn default_sound_volume() -> f32 {
    1.0
}

fn default_crossfade_s() -> f32 {
    2.0
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct InlineLight {
    pub id: String,
    pub base: String,
    #[serde(default)]
    pub offset_m: [f32; 3],
    #[serde(default = "default_true")]
    pub enabled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct InlineParticle {
    pub id: String,
    pub base: String,
    #[serde(default)]
    pub offset_m: [f32; 3],
    #[serde(default = "default_true")]
    pub enabled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct CodexBlock {
    pub id: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub mentions: Vec<String>,
    #[serde(default)]
    pub visibility: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct MapPinSpec {
    pub id: String,
    pub label: String,
    #[serde(default)]
    pub pos_norm: [f32; 2],
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub world_pos_m: Option<[f32; 3]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_id: Option<String>,
    #[serde(default)]
    pub visibility: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct BoardNodeSpec {
    pub id: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub pos: [f32; 2],
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_id: Option<String>,
    #[serde(default)]
    pub visibility: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct BoardEdgeSpec {
    pub from: String,
    pub to: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default)]
    pub visibility: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ResolvedRecordData {
    Object {
        #[serde(default)]
        display_name: Option<String>,
        mesh_archetype: String,
        #[serde(default)]
        mesh_path: Option<String>,
        dimensions_m: [f32; 3],
        #[serde(default)]
        parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        activators: Vec<ActivatorAttachment>,
        #[serde(default)]
        light: Option<String>,
        #[serde(default)]
        lights: Vec<InlineLight>,
        #[serde(default)]
        particles: Vec<InlineParticle>,
        #[serde(default)]
        collision_flags: u32,
        #[serde(default)]
        colliders: Vec<ColliderDef>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        scripts: Vec<crate::scripts::ScriptAttachment>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        codex_id: Option<String>,
    },
    Item {
        item_class: String,
        #[serde(default)]
        display_name: Option<String>,
        mesh_archetype: String,
        #[serde(default)]
        mesh_path: Option<String>,
        dimensions_m: [f32; 3],
        parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        activators: Vec<ActivatorAttachment>,
        /// Data-driven collision mask (replaces hardcoded nav checks by editor id).
        #[serde(default)]
        collision_flags: u32,
        #[serde(default)]
        creation_rule: Option<CreationRule>,
        #[serde(default)]
        colliders: Vec<ColliderDef>,
        #[serde(default)]
        ammo: Option<AmmoSpec>,
        #[serde(default)]
        consumable: Option<ConsumableSpec>,
        #[serde(default)]
        lights: Vec<InlineLight>,
        #[serde(default)]
        particles: Vec<InlineParticle>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        scripts: Vec<crate::scripts::ScriptAttachment>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        codex_id: Option<String>,
    },
    Prefab {
        #[serde(default)]
        display_name: Option<String>,
        building_role: BuildingRole,
        /// Required: which bits this piece blocks with. Fail loud on omission.
        collision_flags: u32,
        #[serde(default)]
        walk_surface: Option<WalkSurfaceDef>,
        /// Tiles covered on the 2.0m grid, [width, depth].
        #[serde(default = "default_tile_span")]
        tile_span: [u8; 2],
        mesh_archetype: String,
        #[serde(default)]
        mesh_path: Option<String>,
        dimensions_m: [f32; 3],
        #[serde(default)]
        parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        activators: Vec<ActivatorAttachment>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        scripts: Vec<crate::scripts::ScriptAttachment>,
    },
    Actor {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        archetype: String,
        height_m: f32,
        mind: MindConfig,
        body_parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        sex: Option<String>,
        #[serde(default)]
        body_morphs: BTreeMap<String, f32>,
        #[serde(default)]
        skin_albedo_path: Option<String>,
        #[serde(default)]
        skin_normal_path: Option<String>,
        #[serde(default)]
        skin_sss_path: Option<String>,
        #[serde(default)]
        skeleton_path: Option<String>,
        #[serde(default)]
        body_meshes: BTreeMap<String, String>,
        #[serde(default)]
        anim_rules_path: Option<String>,
        #[serde(default)]
        wing_span_m: Option<f32>,
        #[serde(default)]
        accent_hex: Option<String>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        scripts: Vec<crate::scripts::ScriptAttachment>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        codex_id: Option<String>,
    },
    Skeleton {
        #[serde(default)]
        display_name: Option<String>,
        skeleton_path: String,
    },
    Physics {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        schema_version: u32,
        clothed_multipliers: ClothedMultipliers,
        regions: BTreeMap<String, RegionPresetPair>,
        morph_scores: BTreeMap<String, [f32; 4]>,
        anatomy_chain: AnatomyChainSpec,
        wings: WingChainSpec,
        cloth: ClothLatticeSpec,
    },
    Animation {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        clip_name: String,
        #[serde(default)]
        category: String,
        duration_s: f32,
        #[serde(default)]
        looping: bool,
        #[serde(default)]
        full_body: bool,
        #[serde(default)]
        preview_weapon: Option<String>,
        #[serde(default)]
        clip_path: Option<String>,
        #[serde(default)]
        tracks: BTreeMap<String, Vec<AnimKeyframeRecord>>,
    },
    Monster {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        species_kind: String,
        mesh_path: String,
        dimensions_m: [f32; 3],
        max_hp: f32,
        attack_damage: f32,
        move_speed_mps: f32,
        accent_hex: String,
        description: String,
        parts: BTreeMap<String, PartComposition>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        data_path: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        companion_slot: Option<u8>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        companion_level: Option<u16>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        tags: Vec<String>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        traits: Vec<String>,
        #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
        stats: BTreeMap<String, i64>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        actions: Vec<String>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        scripts: Vec<crate::scripts::ScriptAttachment>,
    },
    Light {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default)]
        light_kind: LightKind,
        color_rgb: [u8; 3],
        lumen_fade: f32,
        radius_m: f32,
        #[serde(default = "default_size_bias")]
        size_bias: f32,
        #[serde(default = "default_source_radius")]
        source_radius_m: f32,
        #[serde(default)]
        flags: Vec<LightFlag>,
        #[serde(default)]
        flicker: Option<FlickerCurve>,
        #[serde(default)]
        emit_offset: [f32; 3],
        #[serde(default)]
        heat_temp_k: Option<f32>,
    },
    Particle {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        definition: ParticleEmitterDef,
    },
    Substance {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        definition: SubstanceDef,
    },
    Soundscape {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default)]
        ambient_clip_path: Option<String>,
        #[serde(default)]
        music_clip_path: Option<String>,
        #[serde(default = "default_sound_volume")]
        volume: f32,
        #[serde(default = "default_crossfade_s")]
        crossfade_s: f32,
    },
    Sound {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        clip_path: String,
        #[serde(default)]
        pitch_jitter: f32,
        max_distance_m: f32,
        volume: f32,
        category: String,
    },
    Cell {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        interior: bool,
        ambient_temp_k: f32,
        #[serde(default)]
        weather: Option<String>,
        #[serde(default)]
        location_grade: Option<String>,
        bounds_m: [f32; 3],
        #[serde(default)]
        water_pool: Option<WaterPoolSpec>,
        #[serde(default)]
        soundscape: Option<String>,
        #[serde(default)]
        placed_refs: Vec<PlacedRef>,
        /// Position of this cell's local origin in the shared seamless world
        /// frame. The loading cell's own frame is the anchor ([0,0,0]); linked
        /// cells are translated by their `world_origin_m` so neighbors share
        /// one continuous coordinate space with no teleport or fade.
        #[serde(default)]
        world_origin_m: Option<[f32; 3]>,
        /// Neighbor Cell editor_ids that stream into the same SimWorld.
        #[serde(default)]
        linked_cells: Vec<String>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        foliage_patches: Vec<FoliagePatchDef>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        codex_id: Option<String>,
    },
    Weather {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        sky_rayleigh: f32,
        sky_mie: f32,
        #[serde(default)]
        precipitation_element: Option<String>,
        #[serde(default)]
        precipitation_phase: Option<String>,
        precipitation_rate: f32,
        wind_speed_mps: f32,
        gust_variance: f32,
    },
    Grade {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        exposure: f32,
        bloom_threshold: f32,
        bloom_intensity: f32,
        fog_density: f32,
        ambient_rgb: [f32; 3],
        #[serde(default)]
        interior_top_lux: Option<[f32; 3]>,
        #[serde(default)]
        interior_bottom_lux: Option<[f32; 3]>,
        accent_rgb: [f32; 3],
        contrast: f32,
    },
    Wind {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        mesh_archetype: String,
        bend_sensitivity: f32,
        trunk_gust_influence: f32,
        transient_wind_influence: f32,
        leaf_transient_flutter_max: f32,
    },
    Shader {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        feature: String,
        enabled: bool,
        #[serde(default)]
        settings: BTreeMap<String, serde_json::Value>,
    },
    Article {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        codex_id: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        summary: Option<String>,
        #[serde(default)]
        tags: Vec<String>,
        #[serde(default)]
        blocks: Vec<CodexBlock>,
    },
    Map {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        cell_id: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        image_path: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        bounds_world_m: Option<[f32; 4]>,
        #[serde(default)]
        pins: Vec<MapPinSpec>,
    },
    Board {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default)]
        nodes: Vec<BoardNodeSpec>,
        #[serde(default)]
        edges: Vec<BoardEdgeSpec>,
    },
    Quest {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        summary: Option<String>,
        #[serde(default)]
        stage_order: u32,
        #[serde(default)]
        objectives: Vec<QuestObjectiveDef>,
    },
    Scene {
        #[serde(default, skip_serializing_if = "Option::is_none")]
        display_name: Option<String>,
        #[serde(default)]
        interrupt_on_combat: bool,
        #[serde(default)]
        participants: Vec<SceneActorBinding>,
        #[serde(default)]
        steps: Vec<ScenePhaseStep>,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolvedRecord {
    pub form_id: FormId,
    pub editor_id: String,
    pub record_type: RecordType,
    pub disabled: bool,
    pub deleted: bool,
    pub defining_plugin: String,
    pub winning_plugin: String,
    pub override_chain: Vec<String>,
    pub data: ResolvedRecordData,
}

pub fn resolve_activator_attachments(
    _attachments: &[ActivatorAttachment],
    _records: &[ResolvedRecord],
) -> Result<Vec<ObjectActivator>, String> {
    Ok(Vec::new())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ControlScheme {
    pub schema_version: u32,
    pub bindings: BTreeMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SelectionPriorityConfig {
    pub angle_mult: f32,
    pub dist_mult: f32,
    pub type_mult: f32,
    pub direct_ray_bonus: f32,
    pub sticky_previous_bonus: f32,
    pub actor_bonus: f32,
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::collision::*;

    #[test]
    fn collision_rotate_yaw_pinned() {
        // Facing north (no rotation): NORTH stays NORTH.
        assert_eq!(rotate_yaw_deg(WALL_NORTH, 0.0), WALL_NORTH);
        // 90 deg yaw: N -> E -> S -> W ring.
        assert_eq!(rotate_yaw_deg(WALL_NORTH, 90.0), WALL_EAST);
        assert_eq!(rotate_yaw_deg(WALL_NORTH, 180.0), WALL_SOUTH);
        assert_eq!(rotate_yaw_deg(WALL_NORTH, 270.0), WALL_WEST);
        // Negative yaw wraps too.
        assert_eq!(rotate_yaw_deg(WALL_NORTH, -90.0), WALL_WEST);
        // Non-directional bits pass through; directional rotate alongside.
        let combo = SOLID_OBJECT | WALL_NORTH | WALL_WEST;
        assert_eq!(rotate_yaw_deg(combo, 90.0), SOLID_OBJECT | WALL_EAST | WALL_NORTH);
    }

    #[test]
    fn collision_blockers_and_state_open() {
        assert!(blocks_nav(SOLID_OBJECT, false));
        assert!(blocks_nav(BLOCKS_ACTORS_ONLY, false));
        assert!(!blocks_nav(FLOOR_DECORATION, false));
        assert!(!blocks_nav(SOLID_OBJECT, true)); // open doorway passes
        assert!(!blocks_los(SOLID_OBJECT, false)); // solid but shoot-through perPhase 1 semantics
        assert!(blocks_los(BLOCKS_PROJECTILE, false));
        assert!(!blocks_los(BLOCKS_PROJECTILE, true));
    }

    #[test]
    fn prefab_roundtrip() {
        let data = serde_json::json!({
            "kind": "prefab",
            "display_name": "Wall Segment",
            "building_role": "wall",
            "collision_flags": SOLID_OBJECT | BLOCKS_PROJECTILE | WALL_NORTH,
            "tile_span": [1, 1],
            "mesh_archetype": "box",
            "mesh_path": "meshes/architecture/wall_segment_2m.glb",
            "dimensions_m": [2.0, 3.0, 0.28],
            "parts": {}
        });
        let parsed: ResolvedRecordData = serde_json::from_value(data.clone()).unwrap();
        match &parsed {
            ResolvedRecordData::Prefab {
                building_role,
                collision_flags,
                walk_surface,
                ..
            } => {
                assert_eq!(*building_role, super::BuildingRole::Wall);
                assert_eq!(*collision_flags, SOLID_OBJECT | BLOCKS_PROJECTILE | WALL_NORTH);
                assert!(walk_surface.is_none());
            }
            other => panic!("wrong variant: {other:?}"),
        }
        // Round-trip through JSON keeps the shape (defaults always serialize).
        let back: serde_json::Value = serde_json::to_value(&parsed).unwrap();
        assert_eq!(back["kind"], "prefab");
        assert_eq!(back["collision_flags"], 7);
        assert_eq!(back["tile_span"], serde_json::json!([1, 1]));
        assert_eq!(back["walk_surface"], serde_json::Value::Null);
    }

    #[test]
    fn walk_surface_deny_unknown() {
        let bad = serde_json::json!({
            "start_y_m": 0.0, "end_y_m": 3.0, "plane_delta": 1, "nonsense": 1
        });
        assert!(serde_json::from_value::<super::WalkSurfaceDef>(bad).is_err());
        let good = serde_json::json!({ "start_y_m": 0.0, "end_y_m": 3.0, "plane_delta": 1 });
        assert!(serde_json::from_value::<super::WalkSurfaceDef>(good).is_ok());
    }

    #[test]
    fn soundscape_sound_effect_and_cell_audio_refs_roundtrip() {
        let soundscape: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "soundscape",
            "ambient_clip_path": "sound/ambience/pool_water.wav",
            "music_clip_path": null,
        }))
        .unwrap();
        assert!(matches!(
            &soundscape,
            ResolvedRecordData::Soundscape {
                volume,
                crossfade_s,
                ..
            } if *volume == 1.0 && *crossfade_s == 2.0
        ));
        let soundscape_roundtrip: serde_json::Value =
            serde_json::from_value(serde_json::to_value(soundscape).unwrap()).unwrap();
        assert_eq!(soundscape_roundtrip["kind"], "soundscape");
        assert_eq!(
            soundscape_roundtrip["ambient_clip_path"],
            "sound/ambience/pool_water.wav"
        );

        let effect: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "sound",
            "clip_path": "sound/effects/barefoot_slap.wav",
            "pitch_jitter": 0.04,
            "max_distance_m": 18.0,
            "volume": 0.5,
            "category": "footstep",
        }))
        .unwrap();
        assert!(matches!(
            &effect,
            ResolvedRecordData::Sound { category, .. } if category == "footstep"
        ));

        let cell: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "cell",
            "display_name": "Sanctuary Pool",
            "interior": true,
            "ambient_temp_k": 294.15,
            "bounds_m": [14.0, 6.0, 14.0],
            "soundscape": "sanctuary:soundscape_sanctuary_pool",
            "placed_refs": [],
        }))
        .unwrap();
        assert!(matches!(
            cell,
            ResolvedRecordData::Cell { soundscape: Some(id), .. }
                if id == "sanctuary:soundscape_sanctuary_pool"
        ));
    }

    #[test]
    fn actor_body_morphs_roundtrip() {
        let actor: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "actor",
            "display_name": "Seam Check",
            "archetype": "humanoid",
            "height_m": 1.7,
            "mind": {"controller": "reflex", "default_posture": "standing"},
            "body_parts": {},
            "body_morphs": {"Regular": 0.35, "Athletic": 0.65}
        }))
        .unwrap();
        let roundtrip = serde_json::to_value(actor).unwrap();
        assert!((roundtrip["body_morphs"]["Athletic"].as_f64().unwrap() - 0.65).abs() < 1e-5);
    }

    #[test]
    fn object_and_activator_forms_roundtrip_and_resolve() {
        let object: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "object",
            "display_name": "Lounge",
            "mesh_archetype": "lounge",
            "mesh_path": "meshes/furniture/lounge.glb",
            "dimensions_m": [2.56, 0.86, 1.02],
            "activators": [{
                "id": "seat_left",
                "activator": "core:activator_sit_lounge",
                "offset": [-0.8, 0.11, 0.16]
            }],
            "parts": {}
        }))
        .unwrap();
        let object_roundtrip: serde_json::Value =
            serde_json::from_value(serde_json::to_value(object).unwrap()).unwrap();
        assert_eq!(
            object_roundtrip["activators"][0]["activator"],
            "core:activator_sit_lounge"
        );
    }

    #[test]
    fn codex_article_map_board_and_item_codex_id_parse() {
        let article: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "article",
            "display_name": "Sanctuary Lore",
            "codex_id": "codex:oasis_article:lore",
            "blocks": [{ "id": "b1", "kind": "paragraph", "text": "Hello", "mentions": [], "visibility": ["player"] }]
        }))
        .unwrap();
        assert!(matches!(article, ResolvedRecordData::Article { .. }));

        let map: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "map",
            "display_name": "Pool Atlas",
            "cell_id": "sanctuary:cell_sanctuary_pool",
            "bounds_world_m": [-16.0, -16.0, 16.0, 16.0],
            "pins": [{ "id": "p1", "label": "Gate", "pos_norm": [0.5, 0.2], "target_id": "codex:oasis_article:lore", "visibility": ["player"] }]
        }))
        .unwrap();
        assert!(matches!(map, ResolvedRecordData::Map { .. }));

        let board: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "board",
            "display_name": "Clues",
            "nodes": [{ "id": "n1", "label": "Node 1", "pos": [10.0, 20.0], "visibility": ["player"] }],
            "edges": [{ "from": "n1", "to": "n1", "visibility": ["player"] }]
        }))
        .unwrap();
        assert!(matches!(board, ResolvedRecordData::Board { .. }));

        let quest: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "quest",
            "display_name": "Test Quest",
            "objectives": [{ "id": "obj1", "description": "Visit Hall", "condition": { "type": "in_cell", "cell_id": "core:hall" } }]
        }))
        .unwrap();
        assert!(matches!(quest, ResolvedRecordData::Quest { .. }));

        let scene: ResolvedRecordData = serde_json::from_value(serde_json::json!({
            "kind": "scene",
            "display_name": "Opening",
            "participants": [{ "actor_ref": "npc_01", "start_pos": [1.0, 0.0, 2.0], "start_yaw_deg": 90.0 }],
            "steps": [{ "phase": 0, "actor_ref": "npc_01", "action": { "kind": "speak", "text": "Welcome.", "duration_s": 2.0 } }]
        }))
        .unwrap();
        assert!(matches!(scene, ResolvedRecordData::Scene { .. }));

        let night = evaluate_clock_lighting(22.0, [0.1, 0.1, 0.2], [0.05, 0.05, 0.08], 1.0);
        assert_eq!(night.phase, WorldClockPhase::Night);
        assert!(night.night_emissive_boost > 1.0);

        let traits = parse_spatial_shader_traits("shader_type spatial;\nuniform float wind_strength = 0.45;\nuniform float trample_radius = 1.2;\nROUGHNESS = 0.55;\nALBEDO = vec3(0.2, 0.7, 0.3);");
        assert!(traits.is_spatial);
        assert!((traits.wind_strength - 0.45).abs() < 1e-4);
        assert!((traits.trample_radius_m - 1.2).abs() < 1e-4);
        assert_eq!(traits.roughness_override, Some(0.55));
        assert_eq!(traits.albedo_tint, Some([0.2, 0.7, 0.3]));
    }
}

impl Default for SelectionPriorityConfig {
    fn default() -> Self {
        Self {
            angle_mult: 5.0,
            dist_mult: 1.0,
            type_mult: 0.35,
            direct_ray_bonus: 0.55,
            sticky_previous_bonus: 0.14,
            actor_bonus: 0.22,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SelectionWidgetConfig {
    pub enabled_3d_first_person: bool,
    pub enabled_3d_third_person: bool,
    pub show_activation_button: bool,
    pub show_item_info: bool,
    pub show_divider: bool,
    pub opacity: f32,
    pub z_offset_m: f32,
    pub z_offset_first_person_m: f32,
    pub z_offset_actor_m: f32,
    pub size_min: f32,
    pub size_max: f32,
    pub fade_speed: f32,
}

impl Default for SelectionWidgetConfig {
    fn default() -> Self {
        Self {
            enabled_3d_first_person: true,
            enabled_3d_third_person: true,
            show_activation_button: true,
            show_item_info: true,
            show_divider: false,
            opacity: 0.72,
            z_offset_m: 0.16,
            z_offset_first_person_m: 0.05,
            z_offset_actor_m: 0.24,
            size_min: 0.65,
            size_max: 1.15,
            fade_speed: 10.0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SelectionConfig {
    pub schema_version: u32,
    pub enabled_first_person: bool,
    pub enabled_third_person: bool,
    pub enabled_weapons_drawn: bool,
    pub max_interaction_range_m: f32,
    pub max_angle_dif_third_person: f32,
    pub max_angle_dif_first_person: f32,
    pub hide_furniture_while_sneaking: bool,
    pub cycle_modifier_key: String,
    pub continuous_cycle: bool,
    pub traces_horizontal: u32,
    pub traces_vertical: u32,
    pub priority: SelectionPriorityConfig,
    pub widget: SelectionWidgetConfig,
}

impl Default for SelectionConfig {
    fn default() -> Self {
        Self {
            schema_version: 1,
            enabled_first_person: true,
            enabled_third_person: true,
            enabled_weapons_drawn: true,
            max_interaction_range_m: 2.35,
            max_angle_dif_third_person: 0.48,
            max_angle_dif_first_person: 0.18,
            hide_furniture_while_sneaking: true,
            cycle_modifier_key: "AltLeft".to_string(),
            continuous_cycle: true,
            traces_horizontal: 3,
            traces_vertical: 3,
            priority: SelectionPriorityConfig::default(),
            widget: SelectionWidgetConfig::default(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DialogueCameraConfig {
    pub schema_version: u32,
    pub lock_on: bool,
    pub camera_speed: f32,
    pub force_first_person: bool,
    pub head_tracking: bool,
    pub hide_menu_while_speaking: bool,
    pub first_person_zoom_units: f32,
    pub first_person_height_offset_m: f32,
    pub third_person_zoom_units: f32,
    pub default_world_fov_deg: f32,
    pub default_first_fov_deg: f32,
    pub over_shoulder_pos_m: [f32; 3],
}

impl Default for DialogueCameraConfig {
    fn default() -> Self {
        Self {
            schema_version: 1,
            lock_on: true,
            camera_speed: 500.0,
            force_first_person: true,
            head_tracking: true,
            hide_menu_while_speaking: true,
            first_person_zoom_units: 40.0,
            first_person_height_offset_m: -0.03,
            third_person_zoom_units: 65.0,
            default_world_fov_deg: 80.0,
            default_first_fov_deg: 80.0,
            over_shoulder_pos_m: [0.30, 0.0, 0.0],
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompiledPluginInfo {
    pub id: String,
    pub kind: PluginKind,
    pub version: String,
    pub author: String,
    pub masters: Vec<String>,
    pub slot_display: String,
    pub full_slot: Option<u8>,
    pub light_slot: Option<u16>,
    pub record_count: usize,
}
