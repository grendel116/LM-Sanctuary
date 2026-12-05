use crate::form_id::FormId;
use crate::pools::PoolBucket;
use crate::xpbd::{AnatomyChainSpec, ClothLatticeSpec, ClothedMultipliers, RegionPresetPair, WingChainSpec};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PluginKind {
    Master,
    Plugin,
    Light,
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
    pub plugins: Vec<LoadOrderEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PluginManifest {
    pub schema_version: u32,
    pub id: String,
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
    Keyword,
    ResourcePoolDef,
    Item,
    Actor,
    Skeleton,
    BodyPreset,
    BodyPhysics,
    Animation,
    MonsterRecipe,
    BehaviorPackage,
    BehaviorAction,
    Light,
    Cell,
    WeatherProfile,
    LocationGrade,
    WindProfile,
    ShaderFeatureOverride,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct KeywordPatch {
    #[serde(default)]
    pub add: Vec<String>,
    #[serde(default)]
    pub remove: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(untagged)]
pub enum KeywordsAuthoring {
    List(Vec<String>),
    Patch(KeywordPatch),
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
    pub keywords: Option<KeywordsAuthoring>,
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
    pub prompt: String,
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
pub struct MindConfig {
    pub controller: MindController,
    #[serde(default)]
    pub program_id: Option<String>,
    pub default_posture: String,
    #[serde(default)]
    pub packages: Vec<String>,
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
    JoinDance { radius_m: f32 },
    ApproachPlayer { run: bool },
    PulseField { intensity: f32 },
    Sandbox {
        radius_m: f32,
        dwell_s: f32,
        #[serde(default)]
        preferred_refs: Vec<String>,
        #[serde(default = "default_sandbox_interact_radius_m")]
        interact_radius_m: f32,
    },
    /// Force the actor's posture directly (e.g. `grooving`) so NPC dance
    /// contagion uses the same mechanism the player's Key G path uses.
    SetPosture { posture: String },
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
    #[serde(default)]
    pub body_preset: Option<String>,
    #[serde(default)]
    pub body_weight: Option<f32>,
    #[serde(default)]
    pub disabled: bool,
}

fn default_scale() -> f32 {
    1.0
}

fn default_size_bias() -> f32 {
    0.04
}

fn default_source_radius() -> f32 {
    0.12
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ResolvedRecordData {
    Keyword {
        label: String,
        #[serde(default)]
        color_hex: Option<String>,
    },
    ResourcePoolDef {
        bucket: PoolBucket,
        label: String,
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
        activators: Vec<ObjectActivator>,
        #[serde(default)]
        creation_rule: Option<CreationRule>,
    },
    Actor {
        display_name: String,
        archetype: String,
        height_m: f32,
        mind: MindConfig,
        body_parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        sex: Option<String>,
        #[serde(default)]
        body_preset: Option<String>,
        #[serde(default)]
        body_weight: Option<f32>,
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
    },
    Skeleton {
        #[serde(default)]
        display_name: Option<String>,
        skeleton_path: String,
    },
    BodyPreset {
        #[serde(default)]
        display_name: Option<String>,
        body_mesh_path: String,
        #[serde(default)]
        morph_targets: Vec<String>,
    },
    BodyPhysics {
        schema_version: u32,
        clothed_multipliers: ClothedMultipliers,
        regions: BTreeMap<String, RegionPresetPair>,
        preset_scores: BTreeMap<String, ([f32; 4], [f32; 4])>,
        anatomy_chain: AnatomyChainSpec,
        wings: WingChainSpec,
        cloth: ClothLatticeSpec,
    },
    Animation {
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
    MonsterRecipe {
        display_name: String,
        species_kind: String,
        mesh_path: String,
        dimensions_m: [f32; 3],
        max_hp: f32,
        attack_damage: f32,
        move_speed_mps: f32,
        accent_hex: String,
        description: String,
        parts: BTreeMap<String, PartComposition>,
    },
    BehaviorPackage {
        display_name: String,
        /// Fallback brain applied to every step that has none of its own.
        #[serde(default)]
        slm_brain: Option<SlmBrainConfig>,
        /// Ordered priority stack; first step whose conditions hold runs.
        /// Required (no default) so pre-`steps` flat packages fail loudly
        /// at compile instead of silently doing nothing.
        steps: Vec<BehaviorStep>,
    },
    BehaviorAction {
        display_name: String,
        procedure: PackageProcedure,
        #[serde(default)]
        curious: bool,
        #[serde(default)]
        special: bool,
    },
    Light {
        display_name: String,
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
        #[serde(default)]
        mesh_archetype: Option<String>,
        #[serde(default)]
        mesh_path: Option<String>,
        #[serde(default)]
        dimensions_m: Option<[f32; 3]>,
        #[serde(default)]
        parts: BTreeMap<String, PartComposition>,
        #[serde(default)]
        activators: Vec<ObjectActivator>,
    },
    Cell {
        display_name: String,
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
        placed_refs: Vec<PlacedRef>,
    },
    WeatherProfile {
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
    LocationGrade {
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
    WindProfile {
        mesh_archetype: String,
        bend_sensitivity: f32,
        trunk_gust_influence: f32,
        transient_wind_influence: f32,
        leaf_transient_flutter_max: f32,
    },
    ShaderFeatureOverride {
        feature: String,
        enabled: bool,
        #[serde(default)]
        settings: BTreeMap<String, serde_json::Value>,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolvedRecord {
    pub form_id: FormId,
    pub editor_id: String,
    pub record_type: RecordType,
    pub disabled: bool,
    pub deleted: bool,
    pub keywords: Vec<String>,
    pub defining_plugin: String,
    pub winning_plugin: String,
    pub override_chain: Vec<String>,
    pub data: ResolvedRecordData,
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
    use super::ResolvedRecordData;

    #[test]
    fn behavior_action_cues_are_independent_and_default_off() {
        for (curious, special) in [
            (false, false),
            (true, false),
            (false, true),
            (true, true),
        ] {
            let data = serde_json::json!({
                "kind": "behavior_action",
                "display_name": "Test action",
                "procedure": { "type": "idle" },
                "curious": curious,
                "special": special,
            });
            let parsed: ResolvedRecordData = serde_json::from_value(data).unwrap();
            assert!(matches!(
                parsed,
                ResolvedRecordData::BehaviorAction {
                    curious: parsed_curious,
                    special: parsed_special,
                    ..
                } if parsed_curious == curious && parsed_special == special
            ));
        }

        let legacy = serde_json::json!({
            "kind": "behavior_action",
            "display_name": "Legacy action",
            "procedure": { "type": "idle" },
        });
        assert!(matches!(
            serde_json::from_value::<ResolvedRecordData>(legacy).unwrap(),
            ResolvedRecordData::BehaviorAction {
                curious: false,
                special: false,
                ..
            }
        ));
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
