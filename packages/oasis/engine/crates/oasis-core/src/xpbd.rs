use crate::glb_mesh::{GlbMesh, GlbVertex};
use crate::records::{ClothSimConfig, WaterPoolSpec};
use crate::skeleton::{
    mat4_from_quat_pos, mat4_identity, mat4_inverse, mat4_mul, mat4_translation,
    quat_between_vectors, quat_conj, quat_from_axis_angle, quat_from_mat4, quat_identity,
    quat_mul, quat_normalize, quat_rotate_vec3, quat_slerp, CompiledSkeleton, Mat4, Quat,
    SkeletonPose, MAX_BONES,
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

pub const MAX_LIFT_MASS_KG: f32 = 22.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RigThresholds {
    pub flinch_impulse_ns: f32,
    pub stumble_impulse_ns: f32,
    pub knockdown_impulse_ns: f32,
    pub auto_recover_delay_s: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RigBodyDef {
    pub name: String,
    pub bone: String,
    pub offset: [f32; 3],
    pub half_height: f32,
    pub radius: f32,
    pub mass_share: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RigJointDef {
    pub name: String,
    pub parent_body: String,
    pub child_body: String,
    pub swing1_deg: f32,
    pub swing2_deg: f32,
    pub twist_min_deg: f32,
    pub twist_max_deg: f32,
    pub muscle_stiffness: f32,
    pub muscle_damping: f32,
    pub max_torque: f32,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ImpactSpringDef {
    pub stiffness: f32,
    pub damping: f32,
}

impl Default for ImpactSpringDef {
    fn default() -> Self {
        Self {
            stiffness: 140.0,
            damping: 9.0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PhysicsRigDef {
    pub schema_version: u32,
    pub substeps: usize,
    pub thresholds: RigThresholds,
    #[serde(default)]
    pub impact_spring: ImpactSpringDef,
    pub bodies: Vec<RigBodyDef>,
    pub joints: Vec<RigJointDef>,
    #[serde(default)]
    pub non_colliding_pairs: Vec<[String; 2]>,
}

#[derive(Debug, Clone, Copy)]
pub enum XpbdShape {
    Capsule { half_height: f32, radius: f32 },
    Box { half_extents: [f32; 3] },
    RoundCushion { radius: f32, half_thickness: f32 },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum XpbdColliderMode {
    Static,
    Dynamic,
    Kinematic,
}

#[derive(Debug, Clone, Copy)]
pub struct XpbdElementalMat {
    pub restitution: f32,
    pub friction: f32,
    pub lin_damp: f32,
    pub ang_damp: f32,
}

impl XpbdElementalMat {
    pub fn from_ratios(metallic: f32, mineral_r: f32, fiber_r: f32, _organic_r: f32) -> Self {
        if fiber_r > 0.35 {
            Self {
                restitution: 0.02,
                friction: 0.42,
                lin_damp: 0.75,
                ang_damp: 2.6,
            }
        } else if metallic > 0.45 {
            Self {
                restitution: 0.14,
                friction: 0.48,
                lin_damp: 0.15,
                ang_damp: 0.45,
            }
        } else if mineral_r > 0.35 {
            Self {
                restitution: 0.05,
                friction: 0.78,
                lin_damp: 0.30,
                ang_damp: 0.85,
            }
        } else {
            Self {
                restitution: 0.04,
                friction: 0.72,
                lin_damp: 0.55,
                ang_damp: 2.2,
            }
        }
    }
}

#[derive(Debug, Clone)]
pub struct XpbdRigidBody {
    pub pos: [f32; 3],
    pub prev_pos: [f32; 3],
    pub vel: [f32; 3],
    pub rot: Quat,
    pub prev_rot: Quat,
    pub ang_vel: [f32; 3],
    pub inv_mass: f32,
    pub inv_inertia_local: [f32; 3],
    pub shape: XpbdShape,
    pub friction: f32,
    pub restitution: f32,
    pub lin_damp: f32,
    pub ang_damp: f32,
    pub volume_m3: f32,
    pub kinematic: bool,
    pub active: bool,
    pub sleep_frames: u16,
    pub owner_actor: Option<usize>,
    pub rig_part_idx: Option<usize>,
    pub ref_id: Option<String>,
}

#[derive(Debug, Clone)]
pub struct XpbdArticulatedJoint {
    pub parent_body: usize,
    pub child_body: usize,
    pub parent_anchor_local: [f32; 3],
    pub child_anchor_local: [f32; 3],
    pub rest_rel_rot: Quat,
    pub target_rel_rot: Quat,
    pub swing1_rad: f32,
    pub swing2_rad: f32,
    pub twist_min_rad: f32,
    pub twist_max_rad: f32,
    pub muscle_stiffness: f32,
    pub muscle_damping: f32,
    pub max_torque: f32,
}

#[derive(Debug, Clone)]
pub enum StaticObstacle {
    Box { center: [f32; 3], half: [f32; 3] },
    Cylinder { center: [f32; 3], radius: f32, half_height: f32 },
}

#[derive(Debug, Clone)]
pub struct GrabTether {
    pub body_idx: usize,
    pub local_anchor: [f32; 3],
    pub target_world: [f32; 3],
    pub compliance: f32,
    pub damping: f32,
}

#[derive(Debug, Clone)]
pub enum RagdollMode {
    Animated,
    Stumble {
        timer_s: f32,
        step_phase: f32,
    },
    Airborne {
        timer_s: f32,
    },
    Writhe {
        timer_s: f32,
        duration_s: f32,
    },
    Limp {
        settle_s: f32,
    },
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ClothedMultipliers {
    pub amplitude_scale: f32,
    pub stiffness_scale: f32,
    pub damping_scale: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct RegionSpringSpec {
    pub stiffness_lin: [f32; 3],
    pub stiffness_quad: [f32; 3],
    pub damping: f32,
    pub gravity_sag: f32,
    #[serde(default)]
    pub min_offset_m: Option<[f32; 3]>,
    pub max_offset_m: [f32; 3],
    pub collider_radius_m: f32,
    pub squish_gain: f32,
}

/// Measured morphed mesh geometry metrics (`ShapePhysicsGeometry` + `ShapeUnifiedRules` style)
/// driving regional softbody proportion scaling (`depth_to_width` & volume scores in `0.0..1.0`).
#[derive(Debug, Clone, Copy, Default)]
pub struct MeasuredActorRegions {
    pub chest_score: f32,
    pub chest_depth_to_width: f32,
    pub glute_score: f32,
    pub glute_depth_to_width: f32,
    pub belly_score: f32,
    pub thigh_score: f32,
    pub hip_half_width_m: f32,
    pub hip_depth_front_m: f32,
    pub hip_depth_back_m: f32,
    pub thigh_radius_m: f32,
}

pub fn measure_morphed_actor_regions(
    verts: &[crate::glb_mesh::GlbVertex],
    female: bool,
) -> MeasuredActorRegions {
    let measure_band = |y_lo: f32, y_hi: f32, x_lim: f32| -> (f32, f32, f32) {
        let mut max_x = 0.01f32;
        let mut min_z = 0.0f32;
        let mut max_z = 0.0f32;
        for v in verts {
            let [x, y, z] = v.pos;
            if y >= y_lo && y <= y_hi && x.abs() <= x_lim {
                max_x = max_x.max(x.abs());
                min_z = min_z.min(z);
                max_z = max_z.max(z);
            }
        }
        let width = (max_x * 2.0).max(0.02);
        let depth = (max_z - min_z).max(0.02);
        (width, max_z.max(0.0), (-min_z).max(0.0) + depth * 0.0)
    };
    let (cw, c_front, c_back) = measure_band(1.19, 1.32, 0.165);
    let (gw, g_front, g_back) = measure_band(0.76, 0.94, 0.21);
    let (_, b_front, _) = measure_band(0.95, 1.07, 0.16);
    let mut thigh_span = 0.0f32;
    let mut thigh_l_min_x = f32::INFINITY;
    let mut thigh_l_max_x = f32::NEG_INFINITY;
    for v in verts {
        if v.pos[1] >= 0.55 && v.pos[1] <= 0.78 && v.pos[0] > 0.005 && v.pos[0] < 0.24 {
            thigh_span = thigh_span.max((v.pos[0] - 0.105).abs());
            thigh_l_min_x = thigh_l_min_x.min(v.pos[0]);
            thigh_l_max_x = thigh_l_max_x.max(v.pos[0]);
        }
    }
    let hip_half_width_m = (gw * 0.5).clamp(0.145, 0.24);
    let hip_depth_front_m = g_front.clamp(0.095, 0.22);
    let hip_depth_back_m = g_back.clamp(0.080, 0.22);
    let thigh_radius_m = if thigh_l_max_x > thigh_l_min_x {
        ((thigh_l_max_x - thigh_l_min_x) * 0.5).clamp(0.075, 0.15)
    } else {
        thigh_span.clamp(0.075, 0.15)
    };
    let chest_dtw = (c_front + c_back).max(0.02) / cw;
    let glute_dtw = (g_front + g_back).max(0.02) / gw;
    let chest_min = if female { 0.122 } else { 0.112 };
    let chest_span = if female { 0.068 } else { 0.045 };
    let chest_score = ((c_front - chest_min) / chest_span).clamp(0.05, 1.0);
    let glute_score = ((g_back - 0.118) / 0.048).clamp(0.05, 1.0);
    let belly_score = ((b_front - 0.088) / 0.055 + 0.18).clamp(0.05, 1.0);
    let thigh_score = ((thigh_span - 0.072) / 0.032 + 0.25).clamp(0.05, 1.0);
    MeasuredActorRegions {
        chest_score,
        chest_depth_to_width: chest_dtw,
        glute_score,
        glute_depth_to_width: glute_dtw,
        belly_score,
        thigh_score,
        hip_half_width_m,
        hip_depth_front_m,
        hip_depth_back_m,
        thigh_radius_m,
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct RegionPresetPair {
    pub small: RegionSpringSpec,
    pub large: RegionSpringSpec,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct AnatomyChainSpec {
    pub spring_stiffness: f32,
    pub damping: f32,
    pub gravity_y: f32,
    pub buoyancy_acc: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct WingChainSpec {
    pub spring_stiffness: f32,
    pub damping: f32,
    pub gravity_y: f32,
    pub flutter_hz: f32,
    pub flutter_amp_m: f32,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct ClothLatticeSpec {
    pub spring_stiffness: f32,
    pub damping: f32,
    pub wet_damping: f32,
    pub gravity_y: f32,
    pub wet_gravity_y: f32,
    pub wind_gain: f32,
    #[serde(default = "default_cloth_weft_compliance")]
    pub weft_compliance: [f32; 3],
    #[serde(default = "default_cloth_substeps")]
    pub substeps: u32,
}

fn default_cloth_weft_compliance() -> [f32; 3] {
    [0.25, 0.45, 0.70]
}

fn default_cloth_substeps() -> u32 {
    2
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct HairChainSpec {
    pub spring_stiffness: f32,
    pub damping: f32,
    pub wet_damping: f32,
    pub gravity_y: f32,
    pub wet_gravity_y: f32,
    pub buoyancy_acc: f32,
    pub wind_gain: f32,
}

impl Default for HairChainSpec {
    fn default() -> Self {
        Self {
            spring_stiffness: 12.5,
            damping: 0.925,
            wet_damping: 0.80,
            gravity_y: -9.2,
            wet_gravity_y: -12.5,
            buoyancy_acc: 10.5,
            wind_gain: 1.35,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct SoftbodyPresetsDef {
    pub schema_version: u32,
    pub clothed_multipliers: ClothedMultipliers,
    pub regions: BTreeMap<String, RegionPresetPair>,
    pub morph_scores: BTreeMap<String, [f32; 4]>,
    pub anatomy_chain: AnatomyChainSpec,
    pub wings: WingChainSpec,
    pub cloth: ClothLatticeSpec,
    #[serde(default)]
    pub hair: HairChainSpec,
}

impl SoftbodyPresetsDef {
    /// Neutral body plus each morph's offset from neutral, scaled by its weight (matches the additive mesh morphs).
    pub fn region_scores(&self, morphs: &BTreeMap<String, f32>) -> [f32; 4] {
        const NEUTRAL: [f32; 4] = [0.25, 0.25, 0.20, 0.25];
        let mut out = NEUTRAL;
        for (name, weight) in morphs {
            let Some(scores) = self.morph_scores.get(name) else { continue };
            let w = weight.clamp(0.0, 1.0);
            for i in 0..4 {
                out[i] += (scores[i] - NEUTRAL[i]) * w;
            }
        }
        out.map(|s| s.clamp(0.0, 1.0))
    }

    pub fn interpolate_region(&self, key: &str, score: f32, clothed: bool) -> RegionSpringSpec {
        let t = score.clamp(0.0, 1.0);
        let pair = self.regions.get(key).or_else(|| self.regions.values().next());
        let Some(pair) = pair else {
            return RegionSpringSpec {
                stiffness_lin: [180.0, 150.0, 190.0],
                stiffness_quad: [2400.0, 2200.0, 2500.0],
                damping: 8.0,
                gravity_sag: 0.2,
                min_offset_m: Some([0.016, 0.025, 0.016]),
                max_offset_m: [0.02, 0.025, 0.02],
                collider_radius_m: 0.055,
                squish_gain: 2.5,
            };
        };
        let lerp = |a: f32, b: f32| a + (b - a) * t;
        let lerp3 = |a: [f32; 3], b: [f32; 3]| [lerp(a[0], b[0]), lerp(a[1], b[1]), lerp(a[2], b[2])];
        let min_s = pair.small.min_offset_m.unwrap_or(pair.small.max_offset_m);
        let min_l = pair.large.min_offset_m.unwrap_or(pair.large.max_offset_m);
        let mut min_off = lerp3(min_s, min_l);
        let mut max_off = lerp3(pair.small.max_offset_m, pair.large.max_offset_m);
        if clothed {
            let m = &self.clothed_multipliers;
            for i in 0..3 {
                min_off[i] *= m.amplitude_scale;
                max_off[i] *= m.amplitude_scale;
            }
        }
        let mut out = RegionSpringSpec {
            stiffness_lin: lerp3(pair.small.stiffness_lin, pair.large.stiffness_lin),
            stiffness_quad: lerp3(pair.small.stiffness_quad, pair.large.stiffness_quad),
            damping: lerp(pair.small.damping, pair.large.damping),
            gravity_sag: lerp(pair.small.gravity_sag, pair.large.gravity_sag),
            min_offset_m: Some(min_off),
            max_offset_m: max_off,
            collider_radius_m: lerp(pair.small.collider_radius_m, pair.large.collider_radius_m),
            squish_gain: lerp(pair.small.squish_gain, pair.large.squish_gain),
        };
        if clothed {
            let m = &self.clothed_multipliers;
            for i in 0..3 {
                out.stiffness_lin[i] *= m.stiffness_scale;
            }
            out.damping *= m.damping_scale;
        }
        out
    }
}

#[derive(Debug, Clone)]
pub struct ActorSoftbodyCtx<'a> {
    pub sex: Option<&'a str>,
    pub body_morphs: &'a BTreeMap<String, f32>,
    pub measured_regions: Option<MeasuredActorRegions>,
    pub temperature_k: f32,
    pub wetness_ratio: f32,
    pub wearing_cloth: bool,
    pub seat_y: Option<f32>,
    pub time_s: f32,
}

#[derive(Debug, Clone, Default)]
struct SoftbodyNodeState {
    pos_world: [f32; 3],
    vel_world: [f32; 3],
    initialized: bool,
}

#[derive(Debug, Clone, Default)]
struct XpbdHairChain {
    pos: Vec<[f32; 3]>,
    prev_pos: Vec<[f32; 3]>,
}

#[derive(Debug, Clone, Default)]
pub struct AttachmentSubRigState {
    pub attach_socket: String,
    pub mount_actor_mat: Mat4,
    pub palette: Vec<Mat4>,
    chains: Vec<XpbdHairChain>,
    soft_nodes: BTreeMap<usize, SoftbodyNodeState>,
    initialized: bool,
    prev_mount_world: Mat4,
    has_prev_mount: bool,
}

#[derive(Debug, Clone, Default)]
struct ShaderJiggleState {
    prev_chest_world: [f32; 3],
    prev_chest_vel: [f32; 3],
    chest_off_local: [f32; 3],
    chest_vel_local: [f32; 3],
    prev_pelvis_world: [f32; 3],
    prev_pelvis_vel: [f32; 3],
    pelvis_off_local: [f32; 3],
    pelvis_vel_local: [f32; 3],
    prev_head_world: [f32; 3],
    prev_head_vel: [f32; 3],
    head_off_local: [f32; 3],
    head_vel_local: [f32; 3],
    initialized: bool,
}

const HAIR_CHAIN_BONES: [&[&str]; 5] = [
    &["HairFront.L.1", "HairFront.L.2", "HairFront.L.3"],
    &["HairFront.R.1", "HairFront.R.2", "HairFront.R.3"],
    &["HairSide.L.1", "HairSide.L.2", "HairSide.L.3"],
    &["HairSide.R.1", "HairSide.R.2", "HairSide.R.3"],
    &["HairBack.1", "HairBack.2", "HairBack.3", "HairBack.4"],
];

const ANATOMY_CHAIN_BONES: [&str; 3] = ["Anatomy.1", "Anatomy.2", "Anatomy.3"];
const WING_CHAIN_BONES: [(&str, [&str; 2]); 2] = [
    ("WingRoot.L", ["WingMid.L", "WingTip.L"]),
    ("WingRoot.R", ["WingMid.R", "WingTip.R"]),
];

#[derive(Debug, Clone)]
pub struct ActorPhysicsInstance {
    pub ref_id: String,
    pub actor_pos: [f32; 3],
    pub actor_yaw_deg: f32,
    pub actor_scale: f32,
    pub is_player: bool,
    pub body_indices: Vec<usize>,
    pub bone_to_body: BTreeMap<usize, usize>,
    pub joint_indices: Vec<usize>,
    pub bone_local_offsets: Vec<[f32; 3]>,
    pub mode: RagdollMode,
    pub impact_offset: [f32; 3],
    pub impact_vel: [f32; 3],
    pub held_mass_kg: f32,
    pub pending_get_up: Option<(bool, SkeletonPose, [f32; 3], f32)>,
    hair_chains: [XpbdHairChain; 5],
    hair_initialized: bool,
    soft_nodes: BTreeMap<usize, SoftbodyNodeState>,
    anatomy_chain: XpbdHairChain,
    anatomy_initialized: bool,
    wing_chains: [XpbdHairChain; 2],
    wing_initialized: bool,
    pub cloth_surfaces: BTreeMap<String, XpbdClothSurface>,
    pub attachment_states: BTreeMap<String, AttachmentSubRigState>,
    shader_jiggle: ShaderJiggleState,
    pub shader_jiggle_debug: ([f32; 3], [f32; 3]),
    pub head_shader_jiggle_debug: [f32; 3],
}

#[derive(Debug, Clone)]
pub struct XpbdClothSurface {
    pub morph_key: String,
    attach_socket: Option<String>,
    sim_count: usize,
    orig_vert_count: usize,
    sim_pos: Vec<[f32; 3]>,
    sim_prev: Vec<[f32; 3]>,
    sim_rest_pos: Vec<[f32; 3]>,
    sim_inv_mass: Vec<f32>,
    anchor_idx: Vec<usize>,
    anchor_rest_dist: Vec<f32>,
    sim_joints: Vec<[u16; 4]>,
    sim_weights: Vec<[f32; 4]>,
    sim_normals: Vec<[f32; 3]>,
    orig_to_sim: Vec<usize>,
    sim_tris: Vec<[usize; 3]>,
    rim_edges: Vec<[usize; 2]>,
    structural_edges: Vec<(usize, usize, f32)>,
    shear_edges: Vec<(usize, usize, f32)>,
    bend_edges: Vec<(usize, usize, f32)>,
    sim_adj_norm: Vec<[f32; 3]>,
    config: ClothSimConfig,
    prev_actor_pos: [f32; 3],
    prev_actor_yaw_deg: f32,
    prev_actor_vel: [f32; 3],
    initialized: bool,
    pub cpu_vertices: Vec<GlbVertex>,
    pub indices: Vec<u32>,
}

impl XpbdClothSurface {
    pub fn new(
        morphed_mesh: &GlbMesh,
        skel: &CompiledSkeleton,
        config: &ClothSimConfig,
        morph_key: String,
    ) -> Self {
        let orig_vert_count = morphed_mesh.vertices.len();
        let mut sim_map: HashMap<(i32, i32, i32), usize> = HashMap::with_capacity(orig_vert_count);
        let mut orig_to_sim = Vec::with_capacity(orig_vert_count);
        let mut sim_rest_pos = Vec::new();
        let mut sim_joints = Vec::new();
        let mut sim_weights = Vec::new();

        for v in &morphed_mesh.vertices {
            let key = (
                (v.pos[0] * 10000.0).round() as i32,
                (v.pos[1] * 10000.0).round() as i32,
                (v.pos[2] * 10000.0).round() as i32,
            );
            let si = match sim_map.get(&key).copied() {
                Some(idx) => idx,
                None => {
                    let idx = sim_rest_pos.len();
                    sim_map.insert(key, idx);
                    sim_rest_pos.push(v.pos);
                    sim_joints.push(v.joints);
                    sim_weights.push(v.weights);
                    idx
                }
            };
            orig_to_sim.push(si);
        }
        let sim_count = sim_rest_pos.len();
        let max_y = sim_rest_pos
            .iter()
            .map(|p| p[1])
            .fold(f32::NEG_INFINITY, f32::max);

        let anchor_bones: [Option<usize>; 4] = [
            skel.bone_index("Pelvis"),
            skel.bone_index("Spine0"),
            skel.bone_index("Spine1"),
            skel.bone_index("Chest"),
        ];
        let mut sim_inv_mass = vec![1.0f32; sim_count];
        if let Some(mask) = morphed_mesh.cloth_pin_mask.as_ref().filter(|m| m.len() == orig_vert_count) {
            for (oi, &is_pinned) in mask.iter().enumerate() {
                if is_pinned {
                    sim_inv_mass[orig_to_sim[oi]] = 0.0;
                }
            }
        } else {
            for i in 0..sim_count {
                let y = sim_rest_pos[i][1];
                let pinned = match config.pin_mode.as_str() {
                    "bone_weight" => {
                        let mut anchor_w = 0.0f32;
                        for k in 0..4 {
                            let ji = sim_joints[i][k] as usize;
                            if anchor_bones.iter().any(|b| *b == Some(ji)) {
                                anchor_w += sim_weights[i][k];
                            }
                        }
                        anchor_w >= config.pin_threshold
                    }
                    "top_ring" => y >= max_y - config.pin_threshold.max(0.012),
                    _ => y >= config.pin_threshold,
                };
                if pinned {
                    sim_inv_mass[i] = 0.0;
                }
            }
        }

        // Nearest pinned waist anchor + rest distance per sim vertex (prevents rubbery taffy-stretching)
        let mut anchor_idx = Vec::with_capacity(sim_count);
        let mut anchor_rest_dist = Vec::with_capacity(sim_count);
        for i in 0..sim_count {
            if sim_inv_mass[i] <= 0.0 {
                anchor_idx.push(i);
                anchor_rest_dist.push(0.0);
                continue;
            }
            let mut best_a = i;
            let mut best_d = f32::INFINITY;
            for j in 0..sim_count {
                if sim_inv_mass[j] <= 0.0 {
                    let d = len3(sub3(sim_rest_pos[i], sim_rest_pos[j]));
                    if d < best_d {
                        best_d = d;
                        best_a = j;
                    }
                }
            }
            anchor_idx.push(best_a);
            anchor_rest_dist.push(if best_d.is_finite() { best_d } else { 0.0 });
        }

        // Collect unique triangles in simulation-vertex space + track original-vertex boundary half-edges
        let mut sim_tris = Vec::with_capacity(morphed_mesh.indices.len() / 3);
        let mut tri_edge_map: HashMap<(usize, usize), Vec<usize>> = HashMap::new();
        let mut orig_edge_pairs: HashMap<(usize, usize), Vec<(usize, usize)>> = HashMap::new();

        for tri in morphed_mesh.indices.chunks_exact(3) {
            let i0 = tri[0] as usize;
            let i1 = tri[1] as usize;
            let i2 = tri[2] as usize;
            if i0 >= orig_vert_count || i1 >= orig_vert_count || i2 >= orig_vert_count {
                continue;
            }
            let s0 = orig_to_sim[i0];
            let s1 = orig_to_sim[i1];
            let s2 = orig_to_sim[i2];
            if s0 == s1 || s1 == s2 || s2 == s0 {
                continue;
            }
            sim_tris.push([s0, s1, s2]);
            for &(sa, sb, sc, oa, ob) in &[
                (s0, s1, s2, i0, i1),
                (s1, s2, s0, i1, i2),
                (s2, s0, s1, i2, i0),
            ] {
                let ek = (sa.min(sb), sa.max(sb));
                tri_edge_map.entry(ek).or_default().push(sc);
                orig_edge_pairs.entry(ek).or_default().push((oa, ob));
            }
        }

        let mut structural_edges = Vec::new();
        let mut shear_edges = Vec::new();
        let mut bend_edges = Vec::new();
        let mut existing_edges: HashSet<(usize, usize)> = HashSet::new();
        let mut rim_edges = Vec::new();

        for (&(a, b), opps) in &tri_edge_map {
            let d = len3(sub3(sim_rest_pos[a], sim_rest_pos[b]));
            if d <= 1e-5 {
                continue;
            }
            existing_edges.insert((a, b));
            if opps.len() == 1 {
                if let Some(pairs) = orig_edge_pairs.get(&(a, b)) {
                    for &(oa, ob) in pairs {
                        rim_edges.push([oa, ob]);
                    }
                }
            }
            // Detect quad-split diagonal shear edges via right-angle check at opposite vertices
            let is_shear = opps.len() == 2 && {
                let c = opps[0];
                let d_v = opps[1];
                let dot_c = dot3(
                    norm3(sub3(sim_rest_pos[a], sim_rest_pos[c])),
                    norm3(sub3(sim_rest_pos[b], sim_rest_pos[c])),
                )
                .abs();
                let dot_d = dot3(
                    norm3(sub3(sim_rest_pos[a], sim_rest_pos[d_v])),
                    norm3(sub3(sim_rest_pos[b], sim_rest_pos[d_v])),
                )
                .abs();
                dot_c < 0.35 && dot_d < 0.35
            };
            if is_shear {
                if sim_inv_mass[a] > 0.0 || sim_inv_mass[b] > 0.0 {
                    shear_edges.push((a, b, d));
                }
            } else if sim_inv_mass[a] > 0.0 || sim_inv_mass[b] > 0.0 {
                structural_edges.push((a, b, d));
            }
        }

        for (&(a, b), opps) in &tri_edge_map {
            if opps.len() == 2 {
                let c = opps[0];
                let d_v = opps[1];
                if c != d_v {
                    let bk = (c.min(d_v), c.max(d_v));
                    if (sim_inv_mass[bk.0] > 0.0 || sim_inv_mass[bk.1] > 0.0) && !existing_edges.contains(&bk) {
                        let d = len3(sub3(sim_rest_pos[bk.0], sim_rest_pos[bk.1]));
                        if d > 1e-5 {
                            existing_edges.insert(bk);
                            let dot_ab_cd = dot3(
                                norm3(sub3(sim_rest_pos[b], sim_rest_pos[a])),
                                norm3(sub3(sim_rest_pos[d_v], sim_rest_pos[c])),
                            )
                            .abs();
                            if dot_ab_cd < 0.45 && shear_edges.iter().any(|&(sa, sb, _)| sa == a && sb == b) {
                                shear_edges.push((bk.0, bk.1, d));
                            } else {
                                bend_edges.push((bk.0, bk.1, d));
                            }
                        }
                    }
                }
            }
        }

        // Thick pre-solidified ribbons (thickness_m <= 1e-5): add opposing-normal cross-ties
        // within 1.0 cm across FREE vertices only (skip pinned shell vertices for fast init/step).
        if config.thickness_m <= 1e-5 && !sim_tris.is_empty() && sim_inv_mass.iter().any(|&w| w > 0.0) {
            let mut rest_n = vec![[0.0f32; 3]; sim_count];
            for &[s0, s1, s2] in &sim_tris {
                let fn_raw = cross3(
                    sub3(sim_rest_pos[s1], sim_rest_pos[s0]),
                    sub3(sim_rest_pos[s2], sim_rest_pos[s0]),
                );
                rest_n[s0] = add3(rest_n[s0], fn_raw);
                rest_n[s1] = add3(rest_n[s1], fn_raw);
                rest_n[s2] = add3(rest_n[s2], fn_raw);
            }
            for n in &mut rest_n {
                *n = norm3(*n);
            }
            for i in 0..sim_count {
                if sim_inv_mass[i] <= 0.0 {
                    continue;
                }
                let mut best_j = None;
                let mut best_d = 0.010f32;
                for j in 0..sim_count {
                    if i == j {
                        continue;
                    }
                    if dot3(rest_n[i], rest_n[j]) >= -0.5 {
                        continue;
                    }
                    let d = len3(sub3(sim_rest_pos[i], sim_rest_pos[j]));
                    if d > 1e-4 && d < best_d {
                        best_d = d;
                        best_j = Some(j);
                    }
                }
                if let Some(j) = best_j {
                    let ek = (i.min(j), i.max(j));
                    if existing_edges.insert(ek) {
                        structural_edges.push((ek.0, ek.1, best_d));
                    }
                }
            }
        }

        // Pre-allocate outer/inner + perimeter rim buffers for zero-alloc simulation updates
        let two_sided = config.thickness_m > 1e-5 && !morphed_mesh.indices.is_empty();
        let total_verts = if two_sided {
            orig_vert_count * 2 + rim_edges.len() * 4
        } else {
            orig_vert_count
        };
        let mut cpu_vertices = Vec::with_capacity(total_verts);
        cpu_vertices.extend_from_slice(&morphed_mesh.vertices);
        let mut indices = morphed_mesh.indices.clone();

        if two_sided {
            for v in &morphed_mesh.vertices {
                let mut inner = *v;
                inner.norm = [-v.norm[0], -v.norm[1], -v.norm[2]];
                inner.tangent[3] = -v.tangent[3];
                cpu_vertices.push(inner);
            }
            for tri in morphed_mesh.indices.chunks_exact(3) {
                let o = orig_vert_count as u32;
                indices.extend_from_slice(&[tri[0] + o, tri[2] + o, tri[1] + o]);
            }
            for &[oa, ob] in &rim_edges {
                let base = cpu_vertices.len() as u32;
                let va = morphed_mesh.vertices[oa];
                let vb = morphed_mesh.vertices[ob];
                cpu_vertices.push(va);
                cpu_vertices.push(vb);
                cpu_vertices.push(vb);
                cpu_vertices.push(va);
                indices.extend_from_slice(&[base, base + 2, base + 1, base, base + 3, base + 2]);
            }
        }

        Self {
            morph_key,
            attach_socket: morphed_mesh.attach_socket.clone(),
            sim_count,
            orig_vert_count,
            sim_pos: sim_rest_pos.clone(),
            sim_prev: sim_rest_pos.clone(),
            sim_rest_pos,
            sim_inv_mass,
            anchor_idx,
            anchor_rest_dist,
            sim_joints,
            sim_weights,
            sim_normals: vec![[0.0, 0.0, 1.0]; sim_count],
            orig_to_sim,
            sim_tris,
            rim_edges,
            structural_edges,
            shear_edges,
            bend_edges,
            sim_adj_norm: vec![[0.0; 3]; sim_count],
            config: config.clone(),
            prev_actor_pos: [0.0; 3],
            prev_actor_yaw_deg: 0.0,
            prev_actor_vel: [0.0; 3],
            initialized: false,
            cpu_vertices,
            indices,
        }
    }

    pub fn pinned_and_free_counts(&self) -> (usize, usize) {
        let pinned = self.sim_inv_mass.iter().filter(|&&w| w <= 0.0).count();
        (pinned, self.sim_count.saturating_sub(pinned))
    }

    pub fn is_orig_pinned(&self, oi: usize) -> bool {
        self.orig_to_sim
            .get(oi)
            .and_then(|&si| self.sim_inv_mass.get(si))
            .is_none_or(|&w| w <= 0.0)
    }

    pub fn skin_lock_and_free_swing(&self, palette: &[Mat4; MAX_BONES]) -> (f32, f32) {
        let mut max_pinned_skin_err_m = 0.0f32;
        let mut max_free_rest_disp_m = 0.0f32;
        for oi in 0..self.orig_vert_count.min(self.cpu_vertices.len()) {
            let si = self.orig_to_sim[oi];
            let skinned = Self::skin_point(
                self.sim_rest_pos[si],
                self.sim_joints[si],
                self.sim_weights[si],
                palette,
            );
            let d = len3(sub3(self.cpu_vertices[oi].pos, skinned));
            if self.sim_inv_mass[si] <= 0.0 {
                max_pinned_skin_err_m = max_pinned_skin_err_m.max(d);
            } else {
                max_free_rest_disp_m = max_free_rest_disp_m.max(d);
            }
        }
        (max_pinned_skin_err_m, max_free_rest_disp_m)
    }

    #[inline]
    fn skin_point(rest_pos: [f32; 3], joints: [u16; 4], weights: [f32; 4], palette: &[Mat4; MAX_BONES]) -> [f32; 3] {
        let mut out = [0.0f32; 3];
        let mut w_sum = 0.0f32;
        for k in 0..4 {
            let w = weights[k];
            if w <= 1e-6 {
                continue;
            }
            let ji = joints[k] as usize;
            if ji < MAX_BONES {
                let tp = transform_point(&palette[ji], rest_pos);
                out[0] += tp[0] * w;
                out[1] += tp[1] * w;
                out[2] += tp[2] * w;
                w_sum += w;
            }
        }
        if w_sum > 1e-4 && (w_sum - 1.0).abs() > 1e-3 {
            let inv = 1.0 / w_sum;
            out[0] *= inv;
            out[1] *= inv;
            out[2] *= inv;
        } else if w_sum <= 1e-4 {
            return rest_pos;
        }
        out
    }

    pub fn step(
        &mut self,
        skel: &CompiledSkeleton,
        world_mats: &[Mat4; MAX_BONES],
        palette: &[Mat4; MAX_BONES],
        measured: Option<MeasuredActorRegions>,
        actor_pos: [f32; 3],
        actor_yaw_deg: f32,
        actor_scale: f32,
        wind_world: [f32; 3],
        seat_y: Option<f32>,
        wetness: f32,
        in_water: bool,
        dt: f32,
    ) {
        if self.sim_count == 0 {
            return;
        }
        let dt_clamped = dt.clamp(0.001, 0.035);
        let scale = actor_scale.max(0.05);

        let delta_pos = sub3(actor_pos, self.prev_actor_pos);
        let mut delta_yaw_deg = (actor_yaw_deg - self.prev_actor_yaw_deg) % 360.0;
        if delta_yaw_deg > 180.0 {
            delta_yaw_deg -= 360.0;
        } else if delta_yaw_deg < -180.0 {
            delta_yaw_deg += 360.0;
        }
        let d_world = len3(delta_pos);
        let d_yaw = delta_yaw_deg.abs();
        let wvs = self.config.world_velocity_scale.clamp(0.0, 1.0);
        let socket_mat_actor = self
            .attach_socket
            .as_deref()
            .and_then(|sock| skel.socket_world_matrix(world_mats, sock));
        let eval_rest_actor = |i: usize| -> [f32; 3] {
            if let Some(sm) = socket_mat_actor.as_ref() {
                transform_point(sm, self.sim_rest_pos[i])
            } else {
                Self::skin_point(self.sim_rest_pos[i], self.sim_joints[i], self.sim_weights[i], palette)
            }
        };
        let snapped = !self.initialized || d_world > 0.5 || d_yaw > 45.0;
        let (cur_vel, inertial_acc) = if snapped {
            for i in 0..self.sim_count {
                let p_actor = eval_rest_actor(i);
                let p_world = actor_to_world(actor_pos, actor_yaw_deg, scale, p_actor);
                self.sim_pos[i] = p_world;
                self.sim_prev[i] = p_world;
            }
            self.initialized = true;
            self.prev_actor_vel = [0.0; 3];
            ([0.0; 3], [0.0; 3])
        } else {
            let cv = mul3(delta_pos, 1.0 / dt_clamped);
            let mut acc = mul3(sub3(cv, self.prev_actor_vel), -wvs / dt_clamped);
            let alen = len3(acc);
            if alen > 25.0 {
                acc = mul3(acc, 25.0 / alen);
            }
            self.prev_actor_vel = cv;
            (cv, acc)
        };
        let frame_pivot = self.prev_actor_pos;
        self.prev_actor_pos = actor_pos;
        self.prev_actor_yaw_deg = actor_yaw_deg;

        // Build morphed analytical colliders directly in WORLD SPACE
        let bone_world = |name: &str, off: [f32; 3]| -> Option<[f32; 3]> {
            let bi = skel.bone_index(name)?;
            Some(actor_to_world(
                actor_pos,
                actor_yaw_deg,
                scale,
                transform_point(&world_mats[bi], off),
            ))
        };

        let use_pelvis = self.config.collider_groups.iter().any(|g| g == "pelvis");
        let use_thighs = self.config.collider_groups.iter().any(|g| g == "thighs");
        let use_calves = self.config.collider_groups.iter().any(|g| g == "calves");
        let use_torso = self.config.collider_groups.iter().any(|g| g == "torso");
        let use_head = self.config.collider_groups.iter().any(|g| g == "head");
        let use_neck = self.config.collider_groups.iter().any(|g| g == "neck");
        let use_chest = self.config.collider_groups.iter().any(|g| g == "chest");
        let use_arms = self.config.collider_groups.iter().any(|g| g == "arms");

        let hip_hw = measured.map(|m| m.hip_half_width_m).filter(|v| *v > 0.05).unwrap_or(0.1614);
        let hip_front = measured.map(|m| m.hip_depth_front_m).filter(|v| *v > 0.04).unwrap_or(0.1226);
        let hip_back = measured.map(|m| m.hip_depth_back_m).filter(|v| *v > 0.04).unwrap_or(0.080);
        let th_r = measured.map(|m| m.thigh_radius_m).filter(|v| *v > 0.04).unwrap_or(0.0705);

        let actor_yaw_q = quat_from_axis_angle([0.0, 1.0, 0.0], actor_yaw_deg.to_radians());
        let orient_world = |bone_name: &str| -> ([f32; 4], [f32; 4]) {
            let rw = skel
                .bone_index(bone_name)
                .map(|bi| quat_normalize(quat_mul(actor_yaw_q, quat_normalize(quat_from_mat4(&world_mats[bi])))))
                .unwrap_or(actor_yaw_q);
            (rw, quat_conj(rw))
        };

        // Pelvis ellipsoid & thigh capsules scale outward padding by cloth thickness
        let pelv_pad = if self.config.thickness_m > 1e-4 { 0.018 } else { 0.0025 };
        let pelv_depth_pad = if self.config.thickness_m > 1e-4 { 0.024 } else { 0.003 };
        let thigh_pad_a = if self.config.thickness_m > 1e-4 { 0.020 } else { 0.003 };
        let thigh_pad_b = if self.config.thickness_m > 1e-4 { 0.016 } else { 0.003 };

        // Pelvis ellipsoid axes & world-oriented center
        let pelv_center = bone_world("Pelvis", [0.0, -0.005, (hip_front - hip_back) * 0.5])
            .unwrap_or([actor_pos[0], actor_pos[1] + 0.93 * scale, actor_pos[2] + 0.02 * scale]);
        let (pelv_rot_world, pelv_inv_rot_world) = orient_world("Pelvis");
        let pelv_axes = [
            (hip_hw + pelv_pad) * scale,
            0.120 * scale,
            ((hip_front + hip_back) * 0.5 + pelv_depth_pad).max(0.100) * scale,
        ];

        // Flesh-centered left/right glute-hip + thigh capsules in world space
        let thigh_ra = (th_r.max(0.070) + thigh_pad_a) * scale;
        let thigh_rb = ((th_r * 0.80).max(0.056) + thigh_pad_b) * scale;
        let th_l_a = bone_world("Thigh.L", [-0.012, -0.02, 0.036]);
        let th_l_b = bone_world("Calf.L", [-0.008, 0.02, 0.022]);
        let th_r_a = bone_world("Thigh.R", [0.012, -0.02, 0.036]);
        let th_r_b = bone_world("Calf.R", [0.008, 0.02, 0.022]);
        let glute_l = bone_world("Pelvis", [hip_hw * 0.52, -0.055, -0.020]);
        let glute_r = bone_world("Pelvis", [-hip_hw * 0.52, -0.055, -0.020]);
        let glute_r_rad = (th_r * 0.88).max(0.066) * scale;

        let calf_l_a = bone_world("Calf.L", [0.0, -0.02, -0.004]);
        let calf_l_b = bone_world("Foot.L", [0.0, 0.04, 0.0]);
        let calf_r_a = bone_world("Calf.R", [0.0, -0.02, -0.004]);
        let calf_r_b = bone_world("Foot.R", [0.0, 0.04, 0.0]);

        let spine_a = bone_world("Pelvis", [0.0, 0.05, 0.0]);
        let spine_b = bone_world("Chest", [0.0, 0.06, -0.01]);

        let head_center = bone_world("Head", [0.0, 0.068, 0.006]);
        let (head_rot_world, head_inv_rot_world) = orient_world("Head");
        let head_axes = [0.078 * scale, 0.094 * scale, 0.100 * scale];
        let jaw_a = bone_world("Head", [0.0, 0.025, 0.025]);
        let jaw_b = bone_world("Head", [0.0, -0.042, 0.048]);
        let neck_a = bone_world("Neck", [0.0, -0.015, 0.0]);
        let neck_b = bone_world("Head", [0.0, 0.008, 0.004]);
        let chest_center = bone_world("Chest", [0.0, 0.145, 0.008]);
        let (chest_rot_world, chest_inv_rot_world) = orient_world("Chest");
        let chest_axes = [0.152 * scale, 0.145 * scale, 0.108 * scale];
        let clav_l_a = bone_world("Neck", [0.030, -0.045, 0.0]);
        let clav_l_b = bone_world("UpperArm.L", [0.0, 0.005, 0.0]);
        let clav_r_a = bone_world("Neck", [-0.030, -0.045, 0.0]);
        let clav_r_b = bone_world("UpperArm.R", [0.0, 0.005, 0.0]);
        let arm_l_a = bone_world("UpperArm.L", [0.0, 0.0, 0.0]);
        let arm_l_b = bone_world("Forearm.L", [0.0, 0.0, 0.0]);
        let arm_r_a = bone_world("UpperArm.R", [0.0, 0.0, 0.0]);
        let arm_r_b = bone_world("Forearm.R", [0.0, 0.0, 0.0]);

        let grav_scale = if in_water { 0.08 } else { 1.0 + wetness.clamp(0.0, 1.0) * 0.35 };
        let grav_world = [0.0, -9.81 * grav_scale, 0.0];
        let drag = (if in_water { 0.78 } else { self.config.damping }).clamp(0.55, 0.99);

        let substeps: usize = 7;
        let sub_dt = dt_clamped / substeps as f32;
        let sub_dt2 = sub_dt * sub_dt;
        let inv_dt2 = 1.0 / sub_dt2;
        let alpha_struct = self.config.structural_compliance.max(0.0) * inv_dt2;
        let alpha_shear = self.config.shear_compliance.max(0.0) * inv_dt2;
        let alpha_bend = self.config.bend_compliance.max(0.0) * inv_dt2;
        let seat_world_min = seat_y.map(|sy_w| sy_w + 0.006 * scale);
        let floor_world_min = actor_pos[1] + 0.006 * scale;
        let step_t = if snapped { [0.0; 3] } else { mul3(delta_pos, 1.0 / substeps as f32) };
        let step_yaw_rad = if snapped { 0.0 } else { delta_yaw_deg.to_radians() / substeps as f32 };
        let (sy_s, cy_s) = step_yaw_rad.sin_cos();

        let push_capsule = |p: &mut [f32; 3], a: [f32; 3], b: [f32; 3], ra: f32, rb: f32| {
            let ab = sub3(b, a);
            let ab2 = dot3(ab, ab);
            let t = if ab2 > 1e-6 {
                (dot3(sub3(*p, a), ab) / ab2).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let closest = add3(a, mul3(ab, t));
            let rad = ra + (rb - ra) * t;
            let dvec = sub3(*p, closest);
            let d = len3(dvec);
            if d < rad {
                let n = if d > 1e-5 { [dvec[0] / d, dvec[1] / d, dvec[2] / d] } else { [0.0, 0.0, 1.0] };
                *p = add3(closest, mul3(n, rad));
            }
        };

        let push_ellipsoid = |p: &mut [f32; 3], center: [f32; 3], inv_rot: [f32; 4], rot: [f32; 4], axes: [f32; 3]| -> bool {
            let loc = quat_rotate_vec3(inv_rot, sub3(*p, center));
            let qx = loc[0] / axes[0].max(1e-4);
            let qy = loc[1] / axes[1].max(1e-4);
            let qz = loc[2] / axes[2].max(1e-4);
            let q2 = qx * qx + qy * qy + qz * qz;
            if q2 < 1.0 && q2 > 1e-8 {
                let q = q2.sqrt();
                let surf_loc = [loc[0] / q, loc[1] / q, loc[2] / q];
                *p = add3(center, quat_rotate_vec3(rot, surf_loc));
                return true;
            }
            false
        };

        for sub in 0..substeps {
            // Advance actor-carried frame smoothly per substep so pinned anchors and free particles
            // move cleanly together without crack-the-whip spikes, while world_velocity_scale drives
            // inertial lag and gentle running air drag.
            let sub_pivot = add3(frame_pivot, mul3(step_t, sub as f32));
            let carry_step = |pt: [f32; 3]| -> [f32; 3] {
                let rx = pt[0] - sub_pivot[0];
                let ry = pt[1] - sub_pivot[1];
                let rz = pt[2] - sub_pivot[2];
                let rot_x = rx * cy_s + rz * sy_s;
                let rot_z = -rx * sy_s + rz * cy_s;
                [sub_pivot[0] + rot_x + step_t[0], sub_pivot[1] + ry + step_t[1], sub_pivot[2] + rot_z + step_t[2]]
            };
            let sub_frac = (sub + 1) as f32 / substeps as f32;

            // 1. Pinned anchors interpolated per substep + Verlet integration for free vertices
            for i in 0..self.sim_count {
                if self.sim_inv_mass[i] <= 0.0 {
                    let p_actor = eval_rest_actor(i);
                    let p_target = actor_to_world(actor_pos, actor_yaw_deg, scale, p_actor);
                    let p_carried = carry_step(self.sim_pos[i]);
                    let rem = 1.0 / ((substeps - sub) as f32).max(1.0);
                    let p_world = if snapped {
                        p_target
                    } else {
                        let _ = sub_frac;
                        add3(p_carried, mul3(sub3(p_target, p_carried), rem))
                    };
                    self.sim_pos[i] = p_world;
                    self.sim_prev[i] = p_world;
                    continue;
                }
                if !snapped {
                    self.sim_pos[i] = carry_step(self.sim_pos[i]);
                    self.sim_prev[i] = carry_step(self.sim_prev[i]);
                }
                let p = self.sim_pos[i];
                let mut v = sub3(p, self.sim_prev[i]);
                let vel_mps = mul3(v, 1.0 / sub_dt);
                let rel_vel = add3(vel_mps, mul3(cur_vel, wvs));
                let aero = mul3(sub3(wind_world, rel_vel), 1.15 * sub_dt2);
                let ext = add3(mul3(add3(grav_world, inertial_acc), sub_dt2), aero);
                v = add3(mul3(v, drag.powf(1.0 / substeps as f32)), ext);
                let max_step = 0.015 * scale;
                let vl = len3(v);
                if vl > max_step {
                    v = mul3(v, max_step / vl);
                }
                self.sim_prev[i] = p;
                self.sim_pos[i] = add3(p, v);
            }

            // 2. XPBD distance constraints (3 Gauss-Seidel passes)
            for _iter in 0..3 {
                for &(a, b, rest_len) in &self.structural_edges {
                    let wa = self.sim_inv_mass[a];
                    let wb = self.sim_inv_mass[b];
                    let w_sum = wa + wb;
                    if w_sum <= 1e-6 {
                        continue;
                    }
                    let diff = sub3(self.sim_pos[a], self.sim_pos[b]);
                    let d = len3(diff);
                    if d <= 1e-6 {
                        continue;
                    }
                    let lambda = (d - rest_len * scale) / (d * (w_sum + alpha_struct));
                    if wa > 0.0 {
                        self.sim_pos[a] = sub3(self.sim_pos[a], mul3(diff, wa * lambda));
                    }
                    if wb > 0.0 {
                        self.sim_pos[b] = add3(self.sim_pos[b], mul3(diff, wb * lambda));
                    }
                }
                for &(a, b, rest_len) in &self.shear_edges {
                    let wa = self.sim_inv_mass[a];
                    let wb = self.sim_inv_mass[b];
                    let w_sum = wa + wb;
                    if w_sum <= 1e-6 {
                        continue;
                    }
                    let diff = sub3(self.sim_pos[a], self.sim_pos[b]);
                    let d = len3(diff);
                    if d <= 1e-6 {
                        continue;
                    }
                    let lambda = (d - rest_len * scale) / (d * (w_sum + alpha_shear));
                    if wa > 0.0 {
                        self.sim_pos[a] = sub3(self.sim_pos[a], mul3(diff, wa * lambda));
                    }
                    if wb > 0.0 {
                        self.sim_pos[b] = add3(self.sim_pos[b], mul3(diff, wb * lambda));
                    }
                }
                for &(a, b, rest_len) in &self.bend_edges {
                    let wa = self.sim_inv_mass[a];
                    let wb = self.sim_inv_mass[b];
                    let w_sum = wa + wb;
                    if w_sum <= 1e-6 {
                        continue;
                    }
                    let diff = sub3(self.sim_pos[a], self.sim_pos[b]);
                    let d = len3(diff);
                    if d <= 1e-6 {
                        continue;
                    }
                    let lambda = (d - rest_len * scale) / (d * (w_sum + alpha_bend));
                    if wa > 0.0 {
                        self.sim_pos[a] = sub3(self.sim_pos[a], mul3(diff, wa * lambda));
                    }
                    if wb > 0.0 {
                        self.sim_pos[b] = add3(self.sim_pos[b], mul3(diff, wb * lambda));
                    }
                }
            }

            // Soft tether clamp (<= 1.12x rest distance from nearest pinned waist anchor) without velocity spike
            for i in 0..self.sim_count {
                if self.sim_inv_mass[i] <= 0.0 {
                    continue;
                }
                let ai = self.anchor_idx[i];
                if ai < self.sim_count {
                    let max_d = (self.anchor_rest_dist[i] * scale * 1.12).max(0.02 * scale);
                    let diff = sub3(self.sim_pos[i], self.sim_pos[ai]);
                    let d = len3(diff);
                    if d > max_d && d > 1e-6 {
                        self.sim_pos[i] = add3(self.sim_pos[ai], mul3(diff, max_d / d));
                    }
                }
            }

            // 3. Final analytical world-space body collision projection + zero normal bounce & post-substep velocity cap
            let max_post_disp = 1.8 * scale * sub_dt;
            for i in 0..self.sim_count {
                if self.sim_inv_mass[i] <= 0.0 {
                    continue;
                }
                let p_pre_col = self.sim_pos[i];
                let mut p = p_pre_col;
                let prev = self.sim_prev[i];
                let mut collided = false;

                if use_thighs {
                    if let (Some(a), Some(b)) = (th_l_a, th_l_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, thigh_ra, thigh_rb);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                    if let (Some(a), Some(b)) = (th_r_a, th_r_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, thigh_ra, thigh_rb);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                }
                if use_pelvis {
                    if let (Some(gl), Some(ta)) = (glute_l, th_l_a) {
                        let before = p;
                        push_capsule(&mut p, gl, ta, glute_r_rad, thigh_ra);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                    if let (Some(gr), Some(ta)) = (glute_r, th_r_a) {
                        let before = p;
                        push_capsule(&mut p, gr, ta, glute_r_rad, thigh_ra);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                    if push_ellipsoid(&mut p, pelv_center, pelv_inv_rot_world, pelv_rot_world, pelv_axes) {
                        collided = true;
                    }
                }
                if use_calves {
                    if let (Some(a), Some(b)) = (calf_l_a, calf_l_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, 0.056 * scale, 0.040 * scale);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                    if let (Some(a), Some(b)) = (calf_r_a, calf_r_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, 0.056 * scale, 0.040 * scale);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                }
                if use_torso {
                    if let (Some(a), Some(b)) = (spine_a, spine_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, 0.145 * scale, 0.165 * scale);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                }
                if use_head {
                    if let Some(hc) = head_center {
                        if push_ellipsoid(&mut p, hc, head_inv_rot_world, head_rot_world, head_axes) {
                            collided = true;
                        }
                    }
                    if let (Some(a), Some(b)) = (jaw_a, jaw_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, 0.064 * scale, 0.052 * scale);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                }
                if use_neck {
                    if let (Some(a), Some(b)) = (neck_a, neck_b) {
                        let before = p;
                        push_capsule(&mut p, a, b, 0.055 * scale, 0.050 * scale);
                        if len3(sub3(p, before)) > 1e-5 { collided = true; }
                    }
                }
                if use_chest {
                    if let Some(cc) = chest_center {
                        if push_ellipsoid(&mut p, cc, chest_inv_rot_world, chest_rot_world, chest_axes) {
                            collided = true;
                        }
                    }
                    for (ca, cb) in [(clav_l_a, clav_l_b), (clav_r_a, clav_r_b)] {
                        if let (Some(a), Some(b)) = (ca, cb) {
                            let before = p;
                            push_capsule(&mut p, a, b, 0.054 * scale, 0.058 * scale);
                            if len3(sub3(p, before)) > 1e-5 { collided = true; }
                        }
                    }
                }
                if use_arms {
                    for (aa, ab) in [(arm_l_a, arm_l_b), (arm_r_a, arm_r_b)] {
                        if let (Some(a), Some(b)) = (aa, ab) {
                            let before = p;
                            push_capsule(&mut p, a, b, 0.054 * scale, 0.042 * scale);
                            if len3(sub3(p, before)) > 1e-5 { collided = true; }
                        }
                    }
                }
                if let Some(sy_w) = seat_world_min {
                    if p[1] < sy_w {
                        p[1] = sy_w;
                        collided = true;
                    }
                }
                if p[1] < floor_world_min {
                    p[1] = floor_world_min;
                    collided = true;
                }
                if collided {
                    let push = sub3(p, p_pre_col);
                    let push_len = len3(push);
                    let v_rem = sub3(p_pre_col, prev);
                    if push_len > 1e-6 {
                        let n = mul3(push, 1.0 / push_len);
                        let vn = dot3(v_rem, n);
                        let v_tan = sub3(v_rem, mul3(n, vn));
                        self.sim_prev[i] = sub3(p, mul3(v_tan, 0.50));
                    } else {
                        self.sim_prev[i] = sub3(p, mul3(v_rem, 0.50));
                    }
                }
                self.sim_pos[i] = p;
                let v_post = sub3(self.sim_pos[i], self.sim_prev[i]);
                let vl = len3(v_post);
                if vl > max_post_disp {
                    self.sim_prev[i] = sub3(self.sim_pos[i], mul3(v_post, max_post_disp / vl));
                }
            }
        }

        // Recompute smooth vertex normals in world space, then transform back to ACTOR-LOCAL space
        // so renderer's model_matrix draw with palette_offset = -1.0 applies actor transform ONCE.
        for n in &mut self.sim_adj_norm {
            *n = [0.0; 3];
        }
        for &[s0, s1, s2] in &self.sim_tris {
            let e1 = sub3(self.sim_pos[s1], self.sim_pos[s0]);
            let e2 = sub3(self.sim_pos[s2], self.sim_pos[s0]);
            let fn_raw = cross3(e1, e2);
            self.sim_adj_norm[s0] = add3(self.sim_adj_norm[s0], fn_raw);
            self.sim_adj_norm[s1] = add3(self.sim_adj_norm[s1], fn_raw);
            self.sim_adj_norm[s2] = add3(self.sim_adj_norm[s2], fn_raw);
        }
        let (sy, cy) = actor_yaw_deg.to_radians().sin_cos();
        for i in 0..self.sim_count {
            let nw = norm3(self.sim_adj_norm[i]);
            self.sim_normals[i] = [nw[0] * cy - nw[2] * sy, nw[1], nw[0] * sy + nw[2] * cy];
        }

        let two_sided = self.config.thickness_m > 1e-5 && self.cpu_vertices.len() > self.orig_vert_count;
        let half_t = if two_sided { 0.5 * self.config.thickness_m } else { 0.0 };

        for oi in 0..self.orig_vert_count {
            let si = self.orig_to_sim[oi];
            let p_local = world_to_actor(actor_pos, actor_yaw_deg, scale, self.sim_pos[si]);
            let n = self.sim_normals[si];
            let outer_p = if two_sided { add3(p_local, mul3(n, half_t)) } else { p_local };
            self.cpu_vertices[oi].pos = outer_p;
            self.cpu_vertices[oi].norm = n;
            if two_sided {
                let ii = self.orig_vert_count + oi;
                self.cpu_vertices[ii].pos = sub3(p_local, mul3(n, half_t));
                self.cpu_vertices[ii].norm = [-n[0], -n[1], -n[2]];
            }
        }
        if two_sided {
            let rim_start = self.orig_vert_count * 2;
            for (ri, &[oa, ob]) in self.rim_edges.iter().enumerate() {
                let base = rim_start + ri * 4;
                if base + 3 >= self.cpu_vertices.len() {
                    break;
                }
                let p_oa_out = self.cpu_vertices[oa].pos;
                let p_ob_out = self.cpu_vertices[ob].pos;
                let p_ob_in = self.cpu_vertices[self.orig_vert_count + ob].pos;
                let p_oa_in = self.cpu_vertices[self.orig_vert_count + oa].pos;
                let rim_n = norm3(cross3(sub3(p_ob_out, p_oa_out), sub3(p_oa_in, p_oa_out)));
                self.cpu_vertices[base].pos = p_oa_out;
                self.cpu_vertices[base + 1].pos = p_ob_out;
                self.cpu_vertices[base + 2].pos = p_ob_in;
                self.cpu_vertices[base + 3].pos = p_oa_in;
                for k in 0..4 {
                    self.cpu_vertices[base + k].norm = rim_n;
                }
            }
        }
    }
}

impl ActorPhysicsInstance {
    pub fn is_ragdolled(&self) -> bool {
        !matches!(self.mode, RagdollMode::Animated { .. })
    }
}

pub struct XpbdWorld {
    pub gravity: [f32; 3],
    pub substeps: usize,
    pub thresholds: RigThresholds,
    pub impact_spring: ImpactSpringDef,
    pub bounds_m: [f32; 3],
    pub water_pool: Option<WaterPoolSpec>,
    pub sanctuary_alcoves: bool,
    pub bodies: Vec<XpbdRigidBody>,
    pub joints: Vec<XpbdArticulatedJoint>,
    pub static_obstacles: Vec<StaticObstacle>,
    pub actors: Vec<ActorPhysicsInstance>,
    pub grab_tether: Option<GrabTether>,
    excluded_rig_pairs: HashSet<(usize, usize)>,
}

#[inline]
fn add3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

#[inline]
fn sub3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

#[inline]
fn mul3(a: [f32; 3], s: f32) -> [f32; 3] {
    [a[0] * s, a[1] * s, a[2] * s]
}

#[inline]
fn lerp3(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] {
    [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    ]
}

#[inline]
fn dot3(a: [f32; 3], b: [f32; 3]) -> f32 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

#[inline]
fn cross3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]
}

#[inline]
fn len3(a: [f32; 3]) -> f32 {
    dot3(a, a).sqrt()
}

#[inline]
fn norm3(a: [f32; 3]) -> [f32; 3] {
    let l = len3(a);
    if l > 1e-6 {
        [a[0] / l, a[1] / l, a[2] / l]
    } else {
        [0.0, 1.0, 0.0]
    }
}

#[inline]
fn transform_point(m: &Mat4, p: [f32; 3]) -> [f32; 3] {
    [
        m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
        m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
        m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
    ]
}

fn actor_to_world(actor_pos: [f32; 3], yaw_deg: f32, scale: f32, p: [f32; 3]) -> [f32; 3] {
    let (sy, cy) = yaw_deg.to_radians().sin_cos();
    let sx = p[0] * scale;
    let sy_p = p[1] * scale;
    let sz = p[2] * scale;
    [
        actor_pos[0] + sx * cy + sz * sy,
        actor_pos[1] + sy_p,
        actor_pos[2] - sx * sy + sz * cy,
    ]
}

fn world_to_actor(actor_pos: [f32; 3], yaw_deg: f32, scale: f32, w: [f32; 3]) -> [f32; 3] {
    let inv_s = 1.0 / scale.max(0.05);
    let dx = (w[0] - actor_pos[0]) * inv_s;
    let dy = (w[1] - actor_pos[1]) * inv_s;
    let dz = (w[2] - actor_pos[2]) * inv_s;
    let (sy, cy) = yaw_deg.to_radians().sin_cos();
    [dx * cy - dz * sy, dy, dx * sy + dz * cy]
}

fn box_inv_inertia(mass: f32, half: [f32; 3]) -> [f32; 3] {
    let m = mass.max(0.1);
    let ix = (m / 3.0) * (half[1] * half[1] + half[2] * half[2]);
    let iy = (m / 3.0) * (half[0] * half[0] + half[2] * half[2]);
    let iz = (m / 3.0) * (half[0] * half[0] + half[1] * half[1]);
    [1.0 / ix.max(1e-4), 1.0 / iy.max(1e-4), 1.0 / iz.max(1e-4)]
}

fn capsule_inv_inertia(mass: f32, half_h: f32, r: f32) -> [f32; 3] {
    let m = mass.max(0.1);
    let h = half_h * 2.0 + r;
    let i_perp = (m / 12.0) * (3.0 * r * r + h * h);
    let i_axis = 0.5 * m * r * r;
    [
        1.0 / i_perp.max(1e-4),
        1.0 / i_axis.max(1e-4),
        1.0 / i_perp.max(1e-4),
    ]
}

fn inv_inertia_world_vec(body: &XpbdRigidBody, n: [f32; 3]) -> [f32; 3] {
    let n_loc = quat_rotate_vec3(quat_conj(body.rot), n);
    let il = body.inv_inertia_local;
    let res_loc = [n_loc[0] * il[0], n_loc[1] * il[1], n_loc[2] * il[2]];
    quat_rotate_vec3(body.rot, res_loc)
}

fn generalize_inv_mass(body: &XpbdRigidBody, r_world: [f32; 3], n: [f32; 3]) -> f32 {
    if body.kinematic || body.inv_mass <= 0.0 {
        return 0.0;
    }
    let rxn = cross3(r_world, n);
    let iw_rxn = inv_inertia_world_vec(body, rxn);
    body.inv_mass + dot3(rxn, iw_rxn)
}

fn apply_body_pos_correction(
    body: &mut XpbdRigidBody,
    r_world: [f32; 3],
    corr: [f32; 3],
) {
    if body.kinematic || body.inv_mass <= 0.0 {
        return;
    }
    body.pos = add3(body.pos, mul3(corr, body.inv_mass));
    let tau = cross3(r_world, corr);
    let dw = inv_inertia_world_vec(body, tau);
    let dq = [
        0.5 * (dw[0] * body.rot[3] + dw[1] * body.rot[2] - dw[2] * body.rot[1]),
        0.5 * (dw[1] * body.rot[3] + dw[2] * body.rot[0] - dw[0] * body.rot[2]),
        0.5 * (dw[2] * body.rot[3] + dw[0] * body.rot[1] - dw[1] * body.rot[0]),
        0.5 * (-dw[0] * body.rot[0] - dw[1] * body.rot[1] - dw[2] * body.rot[2]),
    ];
    body.rot = quat_normalize([
        body.rot[0] + dq[0],
        body.rot[1] + dq[1],
        body.rot[2] + dq[2],
        body.rot[3] + dq[3],
    ]);
}

fn seg_seg_closest(p1: [f32; 3], q1: [f32; 3], p2: [f32; 3], q2: [f32; 3]) -> ([f32; 3], [f32; 3]) {
    let d1 = sub3(q1, p1);
    let d2 = sub3(q2, p2);
    let r = sub3(p1, p2);
    let a = dot3(d1, d1);
    let e = dot3(d2, d2);
    let f = dot3(d2, r);

    let (s, t) = if a <= 1e-6 && e <= 1e-6 {
        (0.0, 0.0)
    } else if a <= 1e-6 {
        (0.0, (f / e).clamp(0.0, 1.0))
    } else {
        let c = dot3(d1, r);
        if e <= 1e-6 {
            ((-c / a).clamp(0.0, 1.0), 0.0)
        } else {
            let b = dot3(d1, d2);
            let denom = a * e - b * b;
            let mut s_v = if denom.abs() > 1e-6 {
                ((b * f - c * e) / denom).clamp(0.0, 1.0)
            } else {
                0.0
            };
            let mut t_v = (b * s_v + f) / e;
            if t_v < 0.0 {
                t_v = 0.0;
                s_v = (-c / a).clamp(0.0, 1.0);
            } else if t_v > 1.0 {
                t_v = 1.0;
                s_v = ((b - c) / a).clamp(0.0, 1.0);
            }
            (s_v, t_v)
        }
    };
    (add3(p1, mul3(d1, s)), add3(p2, mul3(d2, t)))
}

fn body_bounding_radius(b: &XpbdRigidBody) -> f32 {
    match b.shape {
        XpbdShape::Capsule { half_height, radius } => half_height + radius,
        XpbdShape::Box { half_extents } => len3(half_extents),
        XpbdShape::RoundCushion { radius, half_thickness } => {
            (radius * radius + half_thickness * half_thickness).sqrt()
        }
    }
}

fn body_collision_pairs(bodies: &[XpbdRigidBody]) -> Vec<(usize, usize)> {
    let cell_size = 1.0f32;
    let mut grid: BTreeMap<[i32; 3], Vec<usize>> = BTreeMap::new();
    for (index, body) in bodies.iter().enumerate().filter(|(_, body)| body.active) {
        let radius = body_bounding_radius(body);
        let min = [
            ((body.pos[0] - radius) / cell_size).floor() as i32,
            ((body.pos[1] - radius) / cell_size).floor() as i32,
            ((body.pos[2] - radius) / cell_size).floor() as i32,
        ];
        let max = [
            ((body.pos[0] + radius) / cell_size).floor() as i32,
            ((body.pos[1] + radius) / cell_size).floor() as i32,
            ((body.pos[2] + radius) / cell_size).floor() as i32,
        ];
        for x in min[0]..=max[0] {
            for y in min[1]..=max[1] {
                for z in min[2]..=max[2] {
                    grid.entry([x, y, z]).or_default().push(index);
                }
            }
        }
    }

    let mut pairs = BTreeSet::new();
    for indices in grid.values() {
        for (offset, &i) in indices.iter().enumerate() {
            for &j in &indices[offset + 1..] {
                pairs.insert((i.min(j), i.max(j)));
            }
        }
    }
    pairs.into_iter().collect()
}

fn push_out_sphere(p: &mut [f32; 3], center: [f32; 3], radius: f32) {
    let d = sub3(*p, center);
    let dist = len3(d);
    if dist < radius {
        let n = if dist > 1e-5 {
            mul3(d, 1.0 / dist)
        } else {
            [0.0, 0.0, -1.0]
        };
        *p = add3(center, mul3(n, radius));
    }
}

fn push_out_capsule(p: &mut [f32; 3], a: [f32; 3], b: [f32; 3], radius: f32) {
    push_out_tapered_capsule(p, a, b, radius, radius);
}

#[allow(dead_code)]
fn push_out_tapered_capsule(p: &mut [f32; 3], a: [f32; 3], b: [f32; 3], ra: f32, rb: f32) {
    let ab = sub3(b, a);
    let ab2 = dot3(ab, ab).max(1e-8);
    let t = (dot3(sub3(*p, a), ab) / ab2).clamp(0.0, 1.0);
    let closest = add3(a, mul3(ab, t));
    let r = ra + (rb - ra) * t;
    push_out_sphere(p, closest, r);
}

/// Push a 2D circle `(x, z, r)` smoothly out of an axis-aligned solid wall/pilaster box
/// `[min_x..max_x, min_z..max_z]` with Euclidean corner rounding (no axis-snap teleporting).
fn push_circle_out_of_aabb_xz(
    x: &mut f32,
    z: &mut f32,
    min_x: f32,
    max_x: f32,
    min_z: f32,
    max_z: f32,
    r: f32,
) {
    let cx = (*x).clamp(min_x, max_x);
    let cz = (*z).clamp(min_z, max_z);
    let dx = *x - cx;
    let dz = *z - cz;
    let d2 = dx * dx + dz * dz;
    if d2 > 1e-8 {
        if d2 < r * r {
            let d = d2.sqrt();
            *x = cx + (dx / d) * r;
            *z = cz + (dz / d) * r;
        }
    } else if *x > min_x && *x < max_x && *z > min_z && *z < max_z {
        let dl = *x - min_x;
        let dr = max_x - *x;
        let df = *z - min_z;
        let db = max_z - *z;
        let m = dl.min(dr).min(df).min(db);
        if (m - dl).abs() < 1e-5 {
            *x = min_x - r;
        } else if (m - dr).abs() < 1e-5 {
            *x = max_x + r;
        } else if (m - df).abs() < 1e-5 {
            *z = min_z - r;
        } else {
            *z = max_z + r;
        }
    }
}

/// Exact surface contact between a world sphere `(pt, r)` and an oriented rigid body (`Box` or `RoundCushion`).
/// Returns `Some((pt_on_sphere_center, surface_pt_on_body, normal_from_sphere_to_body, penetration))` when intersecting.
fn sphere_vs_oriented_shape_contact(
    pt: [f32; 3],
    r_sphere: f32,
    body: &XpbdRigidBody,
) -> Option<([f32; 3], [f32; 3], [f32; 3], f32)> {
    let inv_q = quat_conj(body.rot);
    let loc = quat_rotate_vec3(inv_q, sub3(pt, body.pos));
    match body.shape {
        XpbdShape::Box { half_extents: h } => {
            let clamped = [
                loc[0].clamp(-h[0], h[0]),
                loc[1].clamp(-h[1], h[1]),
                loc[2].clamp(-h[2], h[2]),
            ];
            let diff_loc = sub3(loc, clamped);
            let d2 = dot3(diff_loc, diff_loc);
            if d2 > 1e-9 {
                let d = d2.sqrt();
                if d >= r_sphere {
                    return None;
                }
                let n_from_body = quat_rotate_vec3(body.rot, mul3(diff_loc, 1.0 / d));
                let surf_w = add3(body.pos, quat_rotate_vec3(body.rot, clamped));
                // Normal pointing from sphere toward body
                Some((pt, surf_w, mul3(n_from_body, -1.0), r_sphere - d))
            } else {
                // Sphere center inside OBB: exit via shallowest face
                let mut best_axis = 0usize;
                let mut best_pen = h[0] - loc[0].abs();
                let mut best_sign = if loc[0] >= 0.0 { 1.0f32 } else { -1.0 };
                for ax in 1..3 {
                    let p = h[ax] - loc[ax].abs();
                    if p < best_pen {
                        best_pen = p;
                        best_axis = ax;
                        best_sign = if loc[ax] >= 0.0 { 1.0 } else { -1.0 };
                    }
                }
                let mut face_loc = loc;
                face_loc[best_axis] = best_sign * h[best_axis];
                let mut n_loc = [0.0f32; 3];
                n_loc[best_axis] = best_sign;
                let n_from_body = quat_rotate_vec3(body.rot, n_loc);
                let surf_w = add3(body.pos, quat_rotate_vec3(body.rot, face_loc));
                Some((pt, surf_w, mul3(n_from_body, -1.0), r_sphere + best_pen))
            }
        }
        XpbdShape::RoundCushion {
            radius,
            half_thickness,
        } => {
            // Flat beveled cylinder core: radial core (radius - bevel) x height (half_thickness - bevel) + bevel margin
            let bevel = (half_thickness * 0.45).min(radius * 0.25);
            let core_r = (radius - bevel).max(0.02);
            let core_y = (half_thickness - bevel).max(0.005);
            let r_xz = (loc[0] * loc[0] + loc[2] * loc[2]).sqrt();
            let (cx, cz) = if r_xz > core_r && r_xz > 1e-6 {
                (loc[0] * (core_r / r_xz), loc[2] * (core_r / r_xz))
            } else {
                (loc[0], loc[2])
            };
            let cy = loc[1].clamp(-core_y, core_y);
            let core_pt = [cx, cy, cz];
            let diff_loc = sub3(loc, core_pt);
            let d = len3(diff_loc);
            let eff_r = r_sphere + bevel;
            if d >= eff_r {
                return None;
            }
            let n_loc = if d > 1e-5 {
                mul3(diff_loc, 1.0 / d)
            } else if loc[1] >= 0.0 {
                [0.0, 1.0, 0.0]
            } else {
                [0.0, -1.0, 0.0]
            };
            let surf_loc = add3(core_pt, mul3(n_loc, bevel));
            let n_from_body = quat_rotate_vec3(body.rot, n_loc);
            let surf_w = add3(body.pos, quat_rotate_vec3(body.rot, surf_loc));
            Some((pt, surf_w, mul3(n_from_body, -1.0), eff_r - d))
        }
        XpbdShape::Capsule { half_height, radius } => {
            let up = quat_rotate_vec3(body.rot, [0.0, half_height, 0.0]);
            let (ca, cb) = seg_seg_closest(pt, pt, sub3(body.pos, up), add3(body.pos, up));
            let diff = sub3(cb, ca);
            let d = len3(diff);
            let min_d = r_sphere + radius;
            if d >= min_d || d < 1e-6 {
                return None;
            }
            Some((ca, cb, mul3(diff, 1.0 / d), min_d - d))
        }
    }
}

fn push_soft_sphere_out_of_shape(
    position: &mut [f32; 3],
    radius: f32,
    body: &XpbdRigidBody,
) -> Option<([f32; 3], f32)> {
    let (_, _, normal_to_body, penetration) =
        sphere_vs_oriented_shape_contact(*position, radius, body)?;
    *position = sub3(*position, mul3(normal_to_body, penetration));
    Some((normal_to_body, penetration))
}

/// Deep body-pair narrowphase supporting Capsule, Oriented Box (OBB), and flat beveled RoundCushion.
fn body_pair_closest_contact(
    bi: &XpbdRigidBody,
    bj: &XpbdRigidBody,
) -> Option<([f32; 3], [f32; 3], [f32; 3], f32)> {
    match (bi.shape, bj.shape) {
        (
            XpbdShape::Capsule {
                half_height: ha,
                radius: ra,
            },
            XpbdShape::Capsule {
                half_height: hb,
                radius: rb,
            },
        ) => {
            let up_a = quat_rotate_vec3(bi.rot, [0.0, ha, 0.0]);
            let up_b = quat_rotate_vec3(bj.rot, [0.0, hb, 0.0]);
            let (ca, cb) = seg_seg_closest(sub3(bi.pos, up_a), add3(bi.pos, up_a), sub3(bj.pos, up_b), add3(bj.pos, up_b));
            let diff = sub3(cb, ca);
            let d = len3(diff);
            let min_d = ra + rb;
            if d >= min_d || d < 1e-6 {
                None
            } else {
                Some((ca, cb, mul3(diff, 1.0 / d), min_d - d))
            }
        }
        (XpbdShape::Capsule { half_height, radius }, _) => {
            let up = quat_rotate_vec3(bi.rot, [0.0, half_height, 0.0]);
            let samples = [
                sub3(bi.pos, up),
                sub3(bi.pos, mul3(up, 0.5)),
                bi.pos,
                add3(bi.pos, mul3(up, 0.5)),
                add3(bi.pos, up),
            ];
            let mut best: Option<([f32; 3], [f32; 3], [f32; 3], f32)> = None;
            for s in samples {
                if let Some(hit) = sphere_vs_oriented_shape_contact(s, radius, bj) {
                    if best.as_ref().is_none_or(|b| hit.3 > b.3) {
                        best = Some(hit);
                    }
                }
            }
            best
        }
        (_, XpbdShape::Capsule { .. }) => {
            let (cb, ca, n_ji, pen) = body_pair_closest_contact(bj, bi)?;
            Some((ca, cb, mul3(n_ji, -1.0), pen))
        }
        _ => {
            // Oriented Box / RoundCushion vs Oriented Box / RoundCushion: sample key rim/corner spheres of bi against bj and vice-versa
            let mut best: Option<([f32; 3], [f32; 3], [f32; 3], f32)> = None;
            let sample_body = |src: &XpbdRigidBody| -> (Vec<[f32; 3]>, f32) {
                match src.shape {
                    XpbdShape::RoundCushion {
                        radius,
                        half_thickness,
                    } => {
                        let r_core = (radius - half_thickness).max(0.04);
                        let mut pts = Vec::with_capacity(9);
                        pts.push(src.pos);
                        for k in 0..8 {
                            let ang = (k as f32) * std::f32::consts::FRAC_PI_4;
                            let (sa, ca) = ang.sin_cos();
                            pts.push(add3(
                                src.pos,
                                quat_rotate_vec3(src.rot, [ca * r_core, 0.0, sa * r_core]),
                            ));
                        }
                        (pts, half_thickness)
                    }
                    XpbdShape::Box { half_extents: h } => {
                        let r_c = h[0].min(h[1]).min(h[2]).max(0.025);
                        let hx = (h[0] - r_c).max(0.0);
                        let hy = (h[1] - r_c).max(0.0);
                        let hz = (h[2] - r_c).max(0.0);
                        let mut pts = Vec::with_capacity(9);
                        pts.push(src.pos);
                        for sx in [-1.0f32, 1.0] {
                            for sy in [-1.0f32, 1.0] {
                                for sz in [-1.0f32, 1.0] {
                                    pts.push(add3(
                                        src.pos,
                                        quat_rotate_vec3(src.rot, [sx * hx, sy * hy, sz * hz]),
                                    ));
                                }
                            }
                        }
                        (pts, r_c)
                    }
                    XpbdShape::Capsule { radius, .. } => (vec![src.pos], radius),
                }
            };
            let (pts_i, r_i) = sample_body(bi);
            for p in pts_i {
                if let Some(hit) = sphere_vs_oriented_shape_contact(p, r_i, bj) {
                    if best.as_ref().is_none_or(|b| hit.3 > b.3) {
                        best = Some(hit);
                    }
                }
            }
            let (pts_j, r_j) = sample_body(bj);
            for p in pts_j {
                if let Some((cb, ca, n_ji, pen)) = sphere_vs_oriented_shape_contact(p, r_j, bi) {
                    let flipped = (ca, cb, mul3(n_ji, -1.0), pen);
                    if best.as_ref().is_none_or(|b| flipped.3 > b.3) {
                        best = Some(flipped);
                    }
                }
            }
            best
        }
    }
}

#[inline]
fn ray_box_interval(origin: [f32; 3], dir: [f32; 3], center: [f32; 3], half: [f32; 3]) -> Option<(f32, f32)> {
    let mut t_min = -f32::INFINITY;
    let mut t_max = f32::INFINITY;
    for axis in 0..3 {
        let lo = center[axis] - half[axis];
        let hi = center[axis] + half[axis];
        if dir[axis].abs() < 1e-6 {
            if origin[axis] < lo || origin[axis] > hi {
                return None;
            }
        } else {
            let inv = 1.0 / dir[axis];
            let mut t0 = (lo - origin[axis]) * inv;
            let mut t1 = (hi - origin[axis]) * inv;
            if t0 > t1 {
                std::mem::swap(&mut t0, &mut t1);
            }
            t_min = t_min.max(t0);
            t_max = t_max.min(t1);
            if t_min > t_max {
                return None;
            }
        }
    }
    Some((t_min, t_max))
}

#[inline]
fn ray_cylinder_interval(
    origin: [f32; 3],
    dir: [f32; 3],
    center: [f32; 3],
    radius: f32,
    half_height: f32,
) -> Option<(f32, f32)> {
    let ox = origin[0] - center[0];
    let oz = origin[2] - center[2];
    let a = dir[0] * dir[0] + dir[2] * dir[2];
    let (txz_lo, txz_hi) = if a <= 1e-8 {
        if ox * ox + oz * oz > radius * radius {
            return None;
        }
        (-f32::INFINITY, f32::INFINITY)
    } else {
        let b = 2.0 * (ox * dir[0] + oz * dir[2]);
        let c = ox * ox + oz * oz - radius * radius;
        let disc = b * b - 4.0 * a * c;
        if disc < 0.0 {
            return None;
        }
        let sd = disc.sqrt();
        let inv_2a = 0.5 / a;
        ((-b - sd) * inv_2a, (-b + sd) * inv_2a)
    };
    let y_lo = center[1] - half_height;
    let y_hi = center[1] + half_height;
    let (ty_lo, ty_hi) = if dir[1].abs() < 1e-6 {
        if origin[1] < y_lo || origin[1] > y_hi {
            return None;
        }
        (-f32::INFINITY, f32::INFINITY)
    } else {
        let inv = 1.0 / dir[1];
        let t0 = (y_lo - origin[1]) * inv;
        let t1 = (y_hi - origin[1]) * inv;
        if t0 <= t1 { (t0, t1) } else { (t1, t0) }
    };
    let t_enter = txz_lo.max(ty_lo);
    let t_exit = txz_hi.min(ty_hi);
    if t_enter <= t_exit {
        Some((t_enter, t_exit))
    } else {
        None
    }
}

/// Raycast a segment `[origin, origin + dir * max_dist]` against static obstacles inflated by `pad`.
/// When `origin` already lies in the padding margin (`t_enter < 0`) and exits into open space without
/// hitting the unpadded solid, the margin is ignored so outward-facing cameras are not pinned to `0.0`.
pub fn raycast_static_obstacles_padded(
    obstacles: &[StaticObstacle],
    origin: [f32; 3],
    dir: [f32; 3],
    max_dist: f32,
    pad: f32,
) -> Option<f32> {
    let pad = pad.max(0.0);
    let mut best: Option<f32> = None;
    let mut consider = |t: f32| {
        if t >= 0.0 && t <= max_dist && best.is_none_or(|b| t < b) {
            best = Some(t);
        }
    };
    for obs in obstacles {
        let padded = match *obs {
            StaticObstacle::Box { center, half } => ray_box_interval(
                origin,
                dir,
                center,
                [half[0] + pad, half[1] + pad, half[2] + pad],
            ),
            StaticObstacle::Cylinder {
                center,
                radius,
                half_height,
            } => ray_cylinder_interval(origin, dir, center, radius + pad, half_height + pad),
        };
        let Some((t_enter, t_exit)) = padded else {
            continue;
        };
        if t_exit < 0.0 || t_enter > max_dist {
            continue;
        }
        if t_enter >= 0.0 {
            consider(t_enter);
        } else if pad <= 1e-6 {
            consider(0.0);
        } else {
            let raw = match *obs {
                StaticObstacle::Box { center, half } => ray_box_interval(origin, dir, center, half),
                StaticObstacle::Cylinder {
                    center,
                    radius,
                    half_height,
                } => ray_cylinder_interval(origin, dir, center, radius, half_height),
            };
            if let Some((raw_enter, raw_exit)) = raw {
                if raw_exit >= 0.0 && raw_enter <= max_dist {
                    consider((raw_enter - pad).max(0.0));
                }
            }
        }
    }
    best
}

impl XpbdWorld {
    pub fn new(bounds_m: [f32; 3], water_pool: Option<WaterPoolSpec>, rig: &PhysicsRigDef) -> Self {
        let mut excluded = HashSet::new();
        let name_to_part: BTreeMap<String, usize> = rig
            .bodies
            .iter()
            .enumerate()
            .map(|(i, b)| (b.name.clone(), i))
            .collect();
        for pair in &rig.non_colliding_pairs {
            if let (Some(&a), Some(&b)) = (name_to_part.get(&pair[0]), name_to_part.get(&pair[1])) {
                excluded.insert((a.min(b), a.max(b)));
            }
        }
        let sanctuary_alcoves = water_pool.is_some()
            || ((bounds_m[0] - 14.0).abs() < 1e-3 && (bounds_m[2] - 14.0).abs() < 1e-3);
        Self {
            gravity: [0.0, -9.81, 0.0],
            substeps: rig.substeps.max(4),
            thresholds: rig.thresholds.clone(),
            impact_spring: rig.impact_spring,
            bounds_m,
            water_pool,
            sanctuary_alcoves,
            bodies: Vec::new(),
            joints: Vec::new(),
            static_obstacles: Vec::new(),
            actors: Vec::new(),
            grab_tether: None,
            excluded_rig_pairs: excluded,
        }
    }

    pub fn add_dynamic_box(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        half_extents: [f32; 3],
        mass_kg: f32,
        volume_m3: f32,
    ) -> usize {
        self.add_dynamic_box_with_mat(
            ref_id,
            pos,
            rot,
            half_extents,
            mass_kg,
            volume_m3,
            XpbdElementalMat::from_ratios(0.0, 0.0, 0.0, 0.0),
        )
    }

    pub fn add_dynamic_box_with_mat(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        half_extents: [f32; 3],
        mass_kg: f32,
        volume_m3: f32,
        mat: XpbdElementalMat,
    ) -> usize {
        let idx = self.bodies.len();
        let m = mass_kg.max(0.25);
        self.bodies.push(XpbdRigidBody {
            pos,
            prev_pos: pos,
            vel: [0.0; 3],
            rot: quat_normalize(rot),
            prev_rot: quat_normalize(rot),
            ang_vel: [0.0; 3],
            inv_mass: 1.0 / m,
            inv_inertia_local: box_inv_inertia(m, half_extents),
            shape: XpbdShape::Box { half_extents },
            friction: mat.friction,
            restitution: mat.restitution,
            lin_damp: mat.lin_damp,
            ang_damp: mat.ang_damp,
            volume_m3,
            kinematic: false,
            active: true,
            sleep_frames: 0,
            owner_actor: None,
            rig_part_idx: None,
            ref_id: Some(ref_id.to_string()),
        });
        idx
    }

    pub fn add_authored_collider(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        shape: XpbdShape,
        mode: XpbdColliderMode,
        mass_kg: f32,
        volume_m3: f32,
        friction: f32,
        restitution: f32,
    ) -> usize {
        let dynamic = mode == XpbdColliderMode::Dynamic;
        let mass = mass_kg.max(0.25);
        let q = quat_normalize(rot);
        let inv_inertia_local = if dynamic {
            match shape {
                XpbdShape::Box { half_extents } => box_inv_inertia(mass, half_extents),
                XpbdShape::Capsule {
                    half_height,
                    radius,
                } => capsule_inv_inertia(mass, half_height, radius),
                XpbdShape::RoundCushion {
                    radius,
                    half_thickness,
                } => box_inv_inertia(mass, [radius * 0.85, half_thickness, radius * 0.85]),
            }
        } else {
            [0.0; 3]
        };
        let idx = self.bodies.len();
        self.bodies.push(XpbdRigidBody {
            pos,
            prev_pos: pos,
            vel: [0.0; 3],
            rot: q,
            prev_rot: q,
            ang_vel: [0.0; 3],
            inv_mass: if dynamic { 1.0 / mass } else { 0.0 },
            inv_inertia_local,
            shape,
            friction,
            restitution,
            lin_damp: 0.25,
            ang_damp: 0.6,
            volume_m3,
            kinematic: mode == XpbdColliderMode::Kinematic,
            active: true,
            sleep_frames: 0,
            owner_actor: None,
            rig_part_idx: None,
            ref_id: Some(ref_id.to_string()),
        });
        idx
    }

    pub fn add_dynamic_capsule_with_mat(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        half_height: f32,
        radius: f32,
        mass_kg: f32,
        volume_m3: f32,
        mat: XpbdElementalMat,
    ) -> usize {
        let idx = self.bodies.len();
        let m = mass_kg.max(0.25);
        let q = quat_normalize(rot);
        self.bodies.push(XpbdRigidBody {
            pos,
            prev_pos: pos,
            vel: [0.0; 3],
            rot: q,
            prev_rot: q,
            ang_vel: [0.0; 3],
            inv_mass: 1.0 / m,
            inv_inertia_local: capsule_inv_inertia(m, half_height, radius),
            shape: XpbdShape::Capsule { half_height, radius },
            friction: mat.friction,
            restitution: mat.restitution,
            lin_damp: mat.lin_damp,
            ang_damp: mat.ang_damp,
            volume_m3,
            kinematic: false,
            active: true,
            sleep_frames: 0,
            owner_actor: None,
            rig_part_idx: None,
            ref_id: Some(ref_id.to_string()),
        });
        idx
    }

    pub fn add_dynamic_cushion_with_mat(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        radius: f32,
        half_thickness: f32,
        mass_kg: f32,
        volume_m3: f32,
        mat: XpbdElementalMat,
    ) -> usize {
        let idx = self.bodies.len();
        let m = mass_kg.max(0.25);
        let q = quat_normalize(rot);
        self.bodies.push(XpbdRigidBody {
            pos,
            prev_pos: pos,
            vel: [0.0; 3],
            rot: q,
            prev_rot: q,
            ang_vel: [0.0; 3],
            inv_mass: 1.0 / m,
            inv_inertia_local: box_inv_inertia(m, [radius * 0.85, half_thickness, radius * 0.85]),
            shape: XpbdShape::RoundCushion { radius, half_thickness },
            friction: mat.friction,
            restitution: mat.restitution,
            lin_damp: mat.lin_damp,
            ang_damp: mat.ang_damp,
            volume_m3,
            kinematic: false,
            active: true,
            sleep_frames: 0,
            owner_actor: None,
            rig_part_idx: None,
            ref_id: Some(ref_id.to_string()),
        });
        idx
    }

    pub fn drop_prop_at(
        &mut self,
        ref_id: &str,
        pos: [f32; 3],
        rot: Quat,
        lin_vel: [f32; 3],
        ang_vel: [f32; 3],
    ) {
        let q = quat_normalize(rot);
        for b in &mut self.bodies {
            if b.owner_actor.is_none() && b.ref_id.as_deref() == Some(ref_id) {
                b.active = true;
                b.sleep_frames = 0;
                b.pos = pos;
                b.prev_pos = pos;
                b.rot = q;
                b.prev_rot = q;
                b.vel = lin_vel;
                b.ang_vel = ang_vel;
            }
        }
    }

    pub fn add_actor_rig(
        &mut self,
        ref_id: &str,
        actor_pos: [f32; 3],
        actor_yaw_deg: f32,
        actor_scale: f32,
        is_player: bool,
        total_mass_kg: f32,
        skel: &CompiledSkeleton,
        rig: &PhysicsRigDef,
    ) -> usize {
        let actor_idx = self.actors.len();
        let (_, world_rots, _) = skel.pose_to_world_and_palette(&SkeletonPose::from_rest(skel));
        let yaw_q = quat_from_axis_angle([0.0, 1.0, 0.0], actor_yaw_deg.to_radians());
        let mut body_indices = Vec::with_capacity(rig.bodies.len());
        let mut bone_to_body = BTreeMap::new();
        let mut bone_local_offsets = Vec::with_capacity(rig.bodies.len());
        let mut part_name_to_body = BTreeMap::new();

        for (pi, bdef) in rig.bodies.iter().enumerate() {
            let bi = skel.bone_index(&bdef.bone).unwrap_or(0);
            let rw = skel.rest_world_pos[bi];
            let local_off = [
                bdef.offset[0] * actor_scale,
                bdef.offset[1] * actor_scale,
                bdef.offset[2] * actor_scale,
            ];
            let p_actor = [rw[0] + bdef.offset[0], rw[1] + bdef.offset[1], rw[2] + bdef.offset[2]];
            let p_world = actor_to_world(actor_pos, actor_yaw_deg, actor_scale, p_actor);
            let q_world = quat_normalize(quat_mul(yaw_q, world_rots[bi]));
            let m = (total_mass_kg * bdef.mass_share).max(0.5);
            let r = bdef.radius * actor_scale;
            let hh = bdef.half_height * actor_scale;
            let vol = std::f32::consts::PI * r * r * (2.0 * hh + (4.0 / 3.0) * r);

            let body_idx = self.bodies.len();
            self.bodies.push(XpbdRigidBody {
                pos: p_world,
                prev_pos: p_world,
                vel: [0.0; 3],
                rot: q_world,
                prev_rot: q_world,
                ang_vel: [0.0; 3],
                inv_mass: 1.0 / m,
                inv_inertia_local: capsule_inv_inertia(m, hh, r),
                shape: XpbdShape::Capsule {
                    half_height: hh,
                    radius: r,
                },
                friction: 0.72,
                restitution: 0.05,
                lin_damp: 0.45,
                ang_damp: 1.2,
                volume_m3: vol * 1.06,
                kinematic: true,
                active: true,
                sleep_frames: 0,
                owner_actor: Some(actor_idx),
                rig_part_idx: Some(pi),
                ref_id: Some(ref_id.to_string()),
            });
            body_indices.push(body_idx);
            bone_to_body.insert(bi, body_idx);
            bone_local_offsets.push(local_off);
            part_name_to_body.insert(bdef.name.clone(), (body_idx, bi, bdef.offset));
        }

        let mut joint_indices = Vec::new();
        for jdef in &rig.joints {
            let (Some(&(p_body, _p_bi, _)), Some(&(c_body, c_bi, c_off))) = (
                part_name_to_body.get(&jdef.parent_body),
                part_name_to_body.get(&jdef.child_body),
            ) else {
                continue;
            };
            let j_world_actor = skel.rest_world_pos[c_bi];
            let j_world = actor_to_world(actor_pos, actor_yaw_deg, actor_scale, j_world_actor);
            let pb = &self.bodies[p_body];
            let cb = &self.bodies[c_body];
            let p_anc = quat_rotate_vec3(quat_conj(pb.rot), sub3(j_world, pb.pos));
            let c_anc = quat_rotate_vec3(
                quat_conj(cb.rot),
                sub3(
                    j_world,
                    actor_to_world(
                        actor_pos,
                        actor_yaw_deg,
                        actor_scale,
                        [
                            j_world_actor[0] + c_off[0],
                            j_world_actor[1] + c_off[1],
                            j_world_actor[2] + c_off[2],
                        ],
                    ),
                ),
            );
            let rest_rel = quat_normalize(quat_mul(quat_conj(pb.rot), cb.rot));
            let ji = self.joints.len();
            self.joints.push(XpbdArticulatedJoint {
                parent_body: p_body,
                child_body: c_body,
                parent_anchor_local: p_anc,
                child_anchor_local: c_anc,
                rest_rel_rot: rest_rel,
                target_rel_rot: rest_rel,
                swing1_rad: jdef.swing1_deg.to_radians(),
                swing2_rad: jdef.swing2_deg.to_radians(),
                twist_min_rad: jdef.twist_min_deg.to_radians(),
                twist_max_rad: jdef.twist_max_deg.to_radians(),
                muscle_stiffness: jdef.muscle_stiffness,
                muscle_damping: jdef.muscle_damping,
                max_torque: jdef.max_torque,
            });
            joint_indices.push(ji);
        }

        self.actors.push(ActorPhysicsInstance {
            ref_id: ref_id.to_string(),
            actor_pos,
            actor_yaw_deg,
            actor_scale,
            is_player,
            body_indices,
            bone_to_body,
            joint_indices,
            bone_local_offsets,
            mode: RagdollMode::Animated,
            impact_offset: [0.0; 3],
            impact_vel: [0.0; 3],
            held_mass_kg: 0.0,
            pending_get_up: None,
            hair_chains: std::array::from_fn(|_| XpbdHairChain::default()),
            hair_initialized: false,
            soft_nodes: BTreeMap::new(),
            anatomy_chain: XpbdHairChain::default(),
            anatomy_initialized: false,
            wing_chains: std::array::from_fn(|_| XpbdHairChain::default()),
            wing_initialized: false,
            cloth_surfaces: BTreeMap::new(),
            attachment_states: BTreeMap::new(),
            shader_jiggle: ShaderJiggleState::default(),
            shader_jiggle_debug: ([0.0; 3], [0.0; 3]),
            head_shader_jiggle_debug: [0.0; 3],
        });
        actor_idx
    }

    pub fn set_prop_active(&mut self, ref_id: &str, active: bool) {
        for b in &mut self.bodies {
            if b.owner_actor.is_none() && b.ref_id.as_deref() == Some(ref_id) {
                b.active = active;
                if active {
                    b.sleep_frames = 0;
                }
            }
        }
    }

    pub fn sync_actor_animation_targets(
        &mut self,
        actor_idx: usize,
        actor_pos: [f32; 3],
        actor_yaw_deg: f32,
        actor_scale: f32,
        world_mats: &[Mat4; MAX_BONES],
        world_rots: &[Quat; MAX_BONES],
        dt: f32,
    ) {
        let Some(actor) = self.actors.get_mut(actor_idx) else {
            return;
        };
        actor.actor_pos = actor_pos;
        actor.actor_yaw_deg = actor_yaw_deg;
        actor.actor_scale = actor_scale;
        let yaw_q = quat_from_axis_angle([0.0, 1.0, 0.0], actor_yaw_deg.to_radians());

        let mass_factor = 1.0 + (actor.held_mass_kg / 6.0).clamp(0.0, 2.5);
        let k = self.impact_spring.stiffness / mass_factor.sqrt();
        let c = self.impact_spring.damping / mass_factor.powf(0.25);
        let flinch = if matches!(actor.mode, RagdollMode::Animated) {
            for axis in 0..3 {
                let acc = -k * actor.impact_offset[axis] - c * actor.impact_vel[axis];
                actor.impact_vel[axis] += acc * dt;
                actor.impact_offset[axis] = (actor.impact_offset[axis] + actor.impact_vel[axis] * dt).clamp(-0.35, 0.35);
            }
            actor.impact_offset
        } else {
            actor.impact_offset = [0.0; 3];
            actor.impact_vel = [0.0; 3];
            [0.0; 3]
        };

        let is_animated = matches!(actor.mode, RagdollMode::Animated);
        let body_bone_pairs: Vec<(usize, usize, [f32; 3])> = actor
            .bone_to_body
            .iter()
            .zip(actor.bone_local_offsets.iter())
            .map(|((&bi, &body_idx), &off)| (bi, body_idx, off))
            .collect();

        for (bi, body_idx, off) in &body_bone_pairs {
            let _ = off;
            let body = &mut self.bodies[*body_idx];
            if is_animated {
                body.kinematic = true;
                let bone_p_actor = [world_mats[*bi][12], world_mats[*bi][13], world_mats[*bi][14]];
                let q_world = quat_normalize(quat_mul(yaw_q, world_rots[*bi]));
                let off_world = match body.rig_part_idx {
                    Some(_) => {
                        let p0 = actor_to_world(actor_pos, actor_yaw_deg, actor_scale, bone_p_actor);
                        let local_off_world = quat_rotate_vec3(
                            q_world,
                            [
                                0.0,
                                match body.shape {
                                    XpbdShape::Capsule { half_height, .. } => {
                                        if *bi <= 6 { half_height * 0.65 } else { -half_height * 1.1 }
                                    }
                                    _ => 0.0,
                                },
                                0.0,
                            ],
                        );
                        add3(p0, local_off_world)
                    }
                    None => actor_to_world(actor_pos, actor_yaw_deg, actor_scale, bone_p_actor),
                };
                let new_p = add3(off_world, mul3(flinch, if *bi >= 4 && *bi <= 6 { 1.0 } else { 0.35 }));
                body.vel = mul3(sub3(new_p, body.pos), 1.0 / dt.max(0.001));
                body.prev_pos = body.pos;
                body.pos = new_p;
                body.prev_rot = body.rot;
                body.rot = q_world;
            } else {
                body.kinematic = false;
            }
        }

        // Update joint target relative rotations from animated pose
        for &ji in &actor.joint_indices {
            let j = &mut self.joints[ji];
            let Some(p_bi) = actor
                .bone_to_body
                .iter()
                .find_map(|(&bi, &bidx)| (bidx == j.parent_body).then_some(bi))
            else {
                continue;
            };
            let Some(c_bi) = actor
                .bone_to_body
                .iter()
                .find_map(|(&bi, &bidx)| (bidx == j.child_body).then_some(bi))
            else {
                continue;
            };
            j.target_rel_rot = quat_normalize(quat_mul(quat_conj(world_rots[p_bi]), world_rots[c_bi]));
        }
    }

    pub fn raycast_grab_target(
        &self,
        ray_origin: [f32; 3],
        ray_dir_in: [f32; 3],
        max_dist: f32,
        ignore_actor_ref: Option<&str>,
    ) -> Option<(usize, [f32; 3], f32)> {
        let dir = norm3(ray_dir_in);
        let mut best: Option<(usize, [f32; 3], f32)> = None;
        for (idx, b) in self.bodies.iter().enumerate() {
            if !b.active {
                continue;
            }
            if let Some(ign) = ignore_actor_ref {
                if b.ref_id.as_deref() == Some(ign) {
                    continue;
                }
            }
            let r = body_bounding_radius(b) + 0.08;
            let oc = sub3(b.pos, ray_origin);
            let proj = dot3(oc, dir);
            if proj < 0.1 || proj > max_dist {
                continue;
            }
            let perp2 = dot3(oc, oc) - proj * proj;
            if perp2 <= r * r {
                let hit_pt = add3(ray_origin, mul3(dir, proj));
                if best.map(|(_, _, bd)| proj < bd).unwrap_or(true) {
                    let local_anc = quat_rotate_vec3(quat_conj(b.rot), sub3(hit_pt, b.pos));
                    best = Some((idx, local_anc, proj));
                }
            }
        }
        best
    }

    pub fn raycast_static_obstacles(
        &self,
        origin: [f32; 3],
        dir: [f32; 3],
        max_dist: f32,
    ) -> Option<f32> {
        raycast_static_obstacles_padded(&self.static_obstacles, origin, dir, max_dist, 0.0)
    }


    pub fn add_actor_impact(&mut self, actor_idx: usize, impulse_local: [f32; 3]) {
        if let Some(actor) = self.actors.get_mut(actor_idx) {
            for axis in 0..3 {
                actor.impact_vel[axis] = (actor.impact_vel[axis] + impulse_local[axis]).clamp(-2.5, 2.5);
            }
        }
    }

    pub fn set_actor_held_mass(&mut self, actor_idx: usize, mass_kg: f32) {
        if let Some(actor) = self.actors.get_mut(actor_idx) {
            actor.held_mass_kg = mass_kg.max(0.0);
        }
    }

    pub fn actor_impact_offset(&self, actor_idx: usize) -> [f32; 3] {
        self.actors
            .get(actor_idx)
            .map(|a| a.impact_offset)
            .unwrap_or([0.0; 3])
    }

    pub fn trigger_actor_ragdoll(&mut self, actor_idx: usize, fall_vel: [f32; 3], _duration_s: f32) {
        let Some(actor) = self.actors.get_mut(actor_idx) else {
            return;
        };
        if !matches!(actor.mode, RagdollMode::Animated) {
            return;
        }
        actor.mode = RagdollMode::Stumble {
            timer_s: 0.0,
            step_phase: 0.0,
        };
        actor.impact_offset = [0.0; 3];
        actor.impact_vel = [0.0; 3];
        for (i, &bi) in actor.body_indices.iter().enumerate() {
            let b = &mut self.bodies[bi];
            b.kinematic = false;
            b.vel = add3(b.vel, fall_vel);
            if i == 2 || i == 3 {
                // Slight forward/side tumble on Chest/Head so a big fall pitches into a real ragdoll
                b.vel = add3(b.vel, [0.8, -1.5, 2.4]);
            }
        }
    }

    pub fn apply_world_impulse(
        &mut self,
        body_idx: usize,
        world_pt: [f32; 3],
        impulse_ns: [f32; 3],
    ) {
        let Some(b) = self.bodies.get(body_idx) else {
            return;
        };
        if !b.active {
            return;
        }
        let imp_mag = len3(impulse_ns);
        if let Some(actor_idx) = b.owner_actor {
            if let Some(actor) = self.actors.get_mut(actor_idx) {
                if actor.is_player {
                    return;
                }
                match &mut actor.mode {
                    RagdollMode::Animated => {
                        if imp_mag < self.thresholds.stumble_impulse_ns {
                            let dir = norm3(impulse_ns);
                            let scale = (imp_mag / self.thresholds.stumble_impulse_ns).clamp(0.15, 1.0);
                            actor.impact_vel = add3(actor.impact_vel, mul3(dir, 1.6 * scale));
                            return;
                        } else if imp_mag < self.thresholds.knockdown_impulse_ns {
                            actor.mode = RagdollMode::Stumble {
                                timer_s: 0.0,
                                step_phase: 0.0,
                            };
                        } else {
                            actor.mode = RagdollMode::Airborne { timer_s: 0.0 };
                        }
                        for &bi in &actor.body_indices {
                            self.bodies[bi].kinematic = false;
                        }
                    }
                    RagdollMode::Stumble { .. } | RagdollMode::Writhe { .. } | RagdollMode::Limp { .. } => {
                        if imp_mag >= self.thresholds.knockdown_impulse_ns * 0.65 {
                            actor.mode = RagdollMode::Airborne { timer_s: 0.0 };
                        }
                    }
                    _ => {}
                }
            }
        }

        let b = &mut self.bodies[body_idx];
        if b.kinematic || b.inv_mass <= 0.0 {
            return;
        }
        b.sleep_frames = 0;
        b.vel = add3(b.vel, mul3(impulse_ns, b.inv_mass));
        let r = sub3(world_pt, b.pos);
        let dw = inv_inertia_world_vec(b, cross3(r, impulse_ns));
        b.ang_vel = add3(b.ang_vel, dw);
    }

    pub fn apply_cone_shockwave(
        &mut self,
        origin: [f32; 3],
        dir_in: [f32; 3],
        range_m: f32,
        cos_half: f32,
        base_impulse_ns: f32,
        lift: f32,
        ignore_actor_ref: Option<&str>,
    ) {
        let dir = norm3(dir_in);
        let mut hits: Vec<(usize, [f32; 3], [f32; 3])> = Vec::new();
        // One primary body hit per actor (Chest/Pelvis), plus all props in cone
        let mut hit_actors = HashSet::new();

        for (idx, b) in self.bodies.iter().enumerate() {
            if !b.active {
                continue;
            }
            if let Some(ign) = ignore_actor_ref {
                if b.ref_id.as_deref() == Some(ign) {
                    continue;
                }
            }
            if let Some(ai) = b.owner_actor {
                if b.rig_part_idx != Some(2) && b.rig_part_idx != Some(0) {
                    continue;
                }
                if hit_actors.contains(&ai) {
                    continue;
                }
            }
            let to_b = sub3(b.pos, origin);
            let dist = len3(to_b);
            if dist > range_m || dist < 0.05 {
                continue;
            }
            let u = mul3(to_b, 1.0 / dist);
            if dot3(u, dir) < cos_half {
                continue;
            }
            if let Some(ai) = b.owner_actor {
                hit_actors.insert(ai);
            }
            let falloff = (1.0 - (dist / range_m) * 0.55).clamp(0.35, 1.0);
            let body_mass = (1.0 / b.inv_mass.max(1e-4)).max(0.25);
            let mass_scale = if b.owner_actor.is_some() {
                1.0
            } else {
                (body_mass / 22.0).clamp(0.018, 1.0)
            };
            let imp_dir = norm3([u[0], (u[1] + lift).max(lift), u[2]]);
            let hit_pt = if b.owner_actor.is_some() {
                b.pos
            } else {
                [b.pos[0], b.pos[1] + 0.03, b.pos[2]]
            };
            hits.push((idx, hit_pt, mul3(imp_dir, base_impulse_ns * falloff * mass_scale)));
        }
        for (idx, pt, imp) in hits {
            self.apply_world_impulse(idx, pt, imp);
        }
    }

    pub fn step(&mut self, dt_frame: f32, _wind_world: [f32; 3]) {
        let dt_clamped = dt_frame.clamp(0.001, 0.04);
        let h = dt_clamped / self.substeps as f32;

        // 1. Update actor Delirium state timers & motor gain
        let mut actor_motor_gains = vec![0.0f32; self.actors.len()];
        for (ai, actor) in self.actors.iter_mut().enumerate() {
            let pelvis_b = actor.body_indices.first().copied();
            let (pelvis_up_y, pelvis_speed) = pelvis_b
                .map(|bi| {
                    let b = &self.bodies[bi];
                    (quat_rotate_vec3(b.rot, [0.0, 1.0, 0.0])[1], len3(b.vel))
                })
                .unwrap_or((1.0, 0.0));

            let is_grabbed = self
                .grab_tether
                .as_ref()
                .and_then(|g| self.bodies.get(g.body_idx))
                .and_then(|b| b.owner_actor)
                == Some(ai);

            match &mut actor.mode {
                RagdollMode::Animated => {
                    actor_motor_gains[ai] = 0.0;
                }
                RagdollMode::Stumble { timer_s, step_phase } => {
                    *timer_s += dt_clamped;
                    *step_phase += dt_clamped * 9.0;
                    actor_motor_gains[ai] = 1.0;
                    if pelvis_up_y < 0.40 {
                        actor.mode = RagdollMode::Airborne { timer_s: 0.0 };
                    } else if *timer_s > 0.65 && pelvis_speed < 0.7 && !is_grabbed {
                        actor.mode = RagdollMode::Animated;
                    }
                }
                RagdollMode::Airborne { timer_s } => {
                    *timer_s += dt_clamped;
                    actor_motor_gains[ai] = 0.42;
                    let near_ground = pelvis_b
                        .map(|bi| self.bodies[bi].pos[1] < 0.72)
                        .unwrap_or(false);
                    if near_ground && *timer_s > 0.18 && pelvis_speed < 3.5 {
                        actor.mode = RagdollMode::Writhe {
                            timer_s: 0.0,
                            duration_s: 0.75,
                        };
                    }
                }
                RagdollMode::Writhe {
                    timer_s,
                    duration_s,
                } => {
                    *timer_s += dt_clamped;
                    actor_motor_gains[ai] = 0.25;
                    if *timer_s >= *duration_s {
                        actor.mode = RagdollMode::Limp { settle_s: 0.0 };
                    }
                }
                RagdollMode::Limp { settle_s } => {
                    actor_motor_gains[ai] = 0.04;
                    if pelvis_speed < 0.45 && !is_grabbed {
                        *settle_s += dt_clamped;
                    } else {
                        *settle_s = 0.0;
                    }
                    if *settle_s >= self.thresholds.auto_recover_delay_s {
                        actor_motor_gains[ai] = -1.0; // Flag recovery snapshot below
                    }
                }
            }
        }

        // Handle limp -> get-up recovery snapshot
        for (ai, gain) in actor_motor_gains.iter_mut().enumerate() {
            if *gain < 0.0 {
                *gain = 0.0;
                let actor = &mut self.actors[ai];
                let mut snap = SkeletonPose {
                    local_pos: [[0.0; 3]; MAX_BONES],
                    local_rot: [crate::skeleton::quat_identity(); MAX_BONES],
                };
                for (&bi, &body_idx) in &actor.bone_to_body {
                    let b = &self.bodies[body_idx];
                    snap.local_rot[bi] = b.rot;
                }
                let pelvis_b = actor.body_indices[0];
                let p_pos = self.bodies[pelvis_b].pos;
                let fwd = quat_rotate_vec3(self.bodies[pelvis_b].rot, [0.0, 0.0, 1.0]);
                let is_front = fwd[1] < 0.0;
                let yaw = fwd[0].atan2(fwd[2]).to_degrees();
                actor.pending_get_up = Some((is_front, snap, [p_pos[0], 0.0, p_pos[2]], yaw));
                actor.mode = RagdollMode::Animated;
                actor.impact_offset = [0.0; 3];
                actor.impact_vel = [0.0; 3];
                for &bi in &actor.body_indices {
                    self.bodies[bi].kinematic = true;
                }
            }
        }

        // 2. XPBD Sub-steps (8 x 60Hz = 480Hz)
        let grabbed_idx = self.grab_tether.as_ref().map(|g| g.body_idx);
        if let Some(gi) = grabbed_idx {
            if let Some(gb) = self.bodies.get_mut(gi) {
                gb.sleep_frames = 0;
            }
        }
        for _ in 0..self.substeps {
            // Predict dynamic bodies
            for (bi, b) in self.bodies.iter_mut().enumerate() {
                if !b.active || b.kinematic || b.inv_mass <= 0.0 {
                    continue;
                }
                if b.owner_actor.is_none() && b.sleep_frames >= 18 && grabbed_idx != Some(bi) {
                    b.prev_pos = b.pos;
                    b.prev_rot = b.rot;
                    continue;
                }
                b.prev_pos = b.pos;
                b.prev_rot = b.rot;

                // Gravity
                let mut acc = self.gravity;
                // Archimedes buoyancy + quadratic water drag inside water_pool
                if let Some(wp) = &self.water_pool {
                    let half_x = wp.size[0] * 0.5;
                    let half_z = wp.size[2] * 0.5;
                    let water_surface_y = 0.04f32;
                    let r_eff = match b.shape {
                        XpbdShape::Capsule { half_height, radius } => half_height + radius,
                        XpbdShape::Box { half_extents } => half_extents[1],
                        XpbdShape::RoundCushion { half_thickness, .. } => half_thickness,
                    }
                    .max(0.08);
                    if (b.pos[0] - wp.center[0]).abs() <= half_x
                        && (b.pos[2] - wp.center[2]).abs() <= half_z
                        && b.pos[1] - r_eff < water_surface_y
                    {
                        let sub = ((water_surface_y - (b.pos[1] - r_eff)) / (2.0 * r_eff)).clamp(0.0, 1.0);
                        let buoy_force = 1000.0 * b.volume_m3 * sub * 9.81;
                        acc[1] += buoy_force * b.inv_mass;
                        // Fluid damping
                        b.vel[0] *= (1.0 - 3.2 * sub * h).max(0.5);
                        b.vel[1] *= (1.0 - 7.5 * sub * h).max(0.4);
                        b.vel[2] *= (1.0 - 3.2 * sub * h).max(0.5);
                        b.ang_vel = mul3(b.ang_vel, (1.0 - 6.0 * sub * h).max(0.4));
                    }
                }

                b.vel = add3(b.vel, mul3(acc, h));
                if b.lin_damp > 0.0 {
                    b.vel = mul3(b.vel, (1.0 - b.lin_damp * h).max(0.5));
                }
                if b.ang_damp > 0.0 {
                    b.ang_vel = mul3(b.ang_vel, (1.0 - b.ang_damp * h).max(0.3));
                }
                b.pos = add3(b.pos, mul3(b.vel, h));

                let w = b.ang_vel;
                let dq = [
                    0.5 * h * (w[0] * b.rot[3] + w[1] * b.rot[2] - w[2] * b.rot[1]),
                    0.5 * h * (w[1] * b.rot[3] + w[2] * b.rot[0] - w[0] * b.rot[2]),
                    0.5 * h * (w[2] * b.rot[3] + w[0] * b.rot[1] - w[1] * b.rot[0]),
                    0.5 * h * (-w[0] * b.rot[0] - w[1] * b.rot[1] - w[2] * b.rot[2]),
                ];
                b.rot = quat_normalize([
                    b.rot[0] + dq[0],
                    b.rot[1] + dq[1],
                    b.rot[2] + dq[2],
                    b.rot[3] + dq[3],
                ]);
            }

            // Solve Grab Tether (Weight-scaled natural frequency & speed clamp)
            if let Some(tether) = &self.grab_tether {
                if let Some(b) = self.bodies.get(tether.body_idx) {
                    if b.active && !b.kinematic && b.inv_mass > 0.0 {
                        let r_w = quat_rotate_vec3(b.rot, tether.local_anchor);
                        let p_w = add3(b.pos, r_w);
                        let err_raw = sub3(tether.target_world, p_w);
                        let err_len = len3(err_raw);
                        let body_mass = (1.0 / b.inv_mass).max(0.25);
                        let max_speed = (6.0 / (1.0 + body_mass / 7.5)).clamp(1.6, 6.0);
                        let max_step_err = (max_speed * h).max(0.006);
                        let err = if err_len > max_step_err {
                            mul3(err_raw, max_step_err / err_len)
                        } else {
                            err_raw
                        };
                        let eff_comp = tether.compliance * (1.5 / body_mass) * (1.0 + body_mass / 6.0);
                        let w_inv = generalize_inv_mass(b, r_w, norm3(err_raw));
                        let alpha = eff_comp / (h * h);
                        let b_mut = &mut self.bodies[tether.body_idx];
                        b_mut.sleep_frames = 0;
                        if err_len > 1e-5 && w_inv + alpha > 1e-8 {
                            let corr = mul3(err, 1.0 / (w_inv + alpha));
                            apply_body_pos_correction(b_mut, r_w, corr);
                        }
                    }
                }
            }

            // Solve Articulated Ragdoll Joints (position + cone limits + PD motor)
            let j_len = self.joints.len();
            for ji in 0..j_len {
                let j = self.joints[ji].clone();
                let pb = &self.bodies[j.parent_body];
                let cb = &self.bodies[j.child_body];
                if !pb.active || !cb.active || (pb.kinematic && cb.kinematic) {
                    continue;
                }
                let r1 = quat_rotate_vec3(pb.rot, j.parent_anchor_local);
                let r2 = quat_rotate_vec3(cb.rot, j.child_anchor_local);
                let p1 = add3(pb.pos, r1);
                let p2 = add3(cb.pos, r2);
                let dp = sub3(p2, p1);
                let d_len = len3(dp);
                if d_len > 1e-6 {
                    let n = mul3(dp, 1.0 / d_len);
                    let w1 = generalize_inv_mass(pb, r1, n);
                    let w2 = generalize_inv_mass(cb, r2, n);
                    let w_sum = w1 + w2;
                    if w_sum > 1e-8 {
                        let corr = mul3(dp, 1.0 / w_sum);
                        if !self.bodies[j.parent_body].kinematic {
                            apply_body_pos_correction(&mut self.bodies[j.parent_body], r1, corr);
                        }
                        if !self.bodies[j.child_body].kinematic {
                            apply_body_pos_correction(&mut self.bodies[j.child_body], r2, mul3(corr, -1.0));
                        }
                    }
                }

                // Angular motor toward target_rel_rot + cone clamp
                let owner = self.bodies[j.child_body].owner_actor;
                let gain = owner.and_then(|ai| actor_motor_gains.get(ai).copied()).unwrap_or(0.5);
                let pb_rot = self.bodies[j.parent_body].rot;
                let cb_rot = self.bodies[j.child_body].rot;
                let desired_child = quat_normalize(quat_mul(pb_rot, j.target_rel_rot));
                let mut err_q = quat_mul(desired_child, quat_conj(cb_rot));
                if err_q[3] < 0.0 {
                    err_q = [-err_q[0], -err_q[1], -err_q[2], -err_q[3]];
                }
                let sin_half = len3([err_q[0], err_q[1], err_q[2]]);
                let ang = 2.0 * sin_half.atan2(err_q[3].max(1e-6));
                if ang > 1e-4 && gain > 0.001 {
                    let axis = mul3([err_q[0], err_q[1], err_q[2]], 1.0 / sin_half);
                    let stiffness = j.muscle_stiffness * gain;
                    let alpha = 1.0 / (stiffness * h * h).max(1.0);
                    let w_rot = (self.bodies[j.parent_body].inv_inertia_local[0]
                        + self.bodies[j.child_body].inv_inertia_local[0])
                        .max(1e-4);
                    let d_ang = (ang / (1.0 + alpha * w_rot)).min(j.max_torque * h * h * 0.05);
                    let dq_axis = quat_from_axis_angle(axis, d_ang * 0.5);
                    if !self.bodies[j.child_body].kinematic {
                        self.bodies[j.child_body].rot =
                            quat_normalize(quat_mul(dq_axis, self.bodies[j.child_body].rot));
                    }
                }
            }

            // Solve Environment & Body-Body Collisions
            let had_support = self.solve_environment_collisions();
            self.solve_body_pair_collisions();

            // Update velocities from XPBD position/rotation deltas
            let inv_h = 1.0 / h;
            for (bi, b) in self.bodies.iter_mut().enumerate() {
                if !b.active || b.kinematic || b.inv_mass <= 0.0 {
                    continue;
                }
                if b.owner_actor.is_none() && b.sleep_frames >= 18 && grabbed_idx != Some(bi) {
                    b.vel = [0.0; 3];
                    b.ang_vel = [0.0; 3];
                    continue;
                }
                b.vel = mul3(sub3(b.pos, b.prev_pos), inv_h);
                let mut dq = quat_mul(b.rot, quat_conj(b.prev_rot));
                if dq[3] < 0.0 {
                    dq = [-dq[0], -dq[1], -dq[2], -dq[3]];
                }
                b.ang_vel = [
                    dq[0] * 2.0 * inv_h,
                    dq[1] * 2.0 * inv_h,
                    dq[2] * 2.0 * inv_h,
                ];
                if let Some(tether) = &self.grab_tether {
                    if tether.body_idx == bi {
                        let lin_keep = (1.0 - tether.damping * h).clamp(0.0, 1.0);
                        let ang_keep = (1.0 - tether.damping * 2.2 * h).clamp(0.0, 1.0);
                        b.vel = mul3(b.vel, lin_keep);
                        b.ang_vel = mul3(b.ang_vel, ang_keep);
                    }
                }
                let supported = had_support.get(bi).copied().unwrap_or(false);
                if supported {
                    if b.vel[1] > 0.0 {
                        b.vel[1] *= b.restitution;
                    }
                    let v_xz = (b.vel[0] * b.vel[0] + b.vel[2] * b.vel[2]).sqrt();
                    let dv_fric = b.friction * 9.81 * h;
                    if v_xz <= dv_fric.max(0.015) {
                        b.vel[0] = 0.0;
                        b.vel[2] = 0.0;
                    } else {
                        let s = (v_xz - dv_fric) / v_xz;
                        b.vel[0] *= s;
                        b.vel[2] *= s;
                    }
                    let aw_len = len3(b.ang_vel);
                    let dw_fric = b.friction * 14.0 * h;
                    if aw_len <= dw_fric.max(0.03) {
                        b.ang_vel = [0.0; 3];
                    } else {
                        b.ang_vel = mul3(b.ang_vel, (aw_len - dw_fric) / aw_len);
                    }
                }
                if b.owner_actor.is_none() && grabbed_idx != Some(bi) {
                    let cushion_flat = match b.shape {
                        XpbdShape::RoundCushion { .. } => {
                            quat_rotate_vec3(b.rot, [0.0, 1.0, 0.0])[1].abs() > 0.85
                        }
                        _ => true,
                    };
                    if supported && cushion_flat && len3(b.vel) < 0.045 && len3(b.ang_vel) < 0.09 {
                        b.sleep_frames = b.sleep_frames.saturating_add(1);
                        if b.sleep_frames >= 18 {
                            b.vel = [0.0; 3];
                            b.ang_vel = [0.0; 3];
                            b.prev_pos = b.pos;
                            b.prev_rot = b.rot;
                        }
                    } else {
                        b.sleep_frames = 0;
                    }
                }
                // Gentle safety velocity cap
                let sp = len3(b.vel);
                if sp > 18.0 {
                    b.vel = mul3(b.vel, 18.0 / sp);
                }
                let aw = len3(b.ang_vel);
                if aw > 24.0 {
                    b.ang_vel = mul3(b.ang_vel, 24.0 / aw);
                }
            }
        }

        // 3. Regional soft-tissue, anatomy, wings, hair & 2D cloth are stepped per actor
        // once final skeleton world_mats are evaluated in `step_actor_softbody_and_cloth`.
    }

    /// Exact Sanctuary chamber + 3 arched alcoves (`North`, `West`, `East`) + pool basin + coping
    /// + `static_obstacles` walkable boundary and floor height query.
    pub fn clamp_chamber_walkable(&self, pos_xz: [f32; 2], y_cur: f32, radius: f32) -> ([f32; 2], f32) {
        Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            pos_xz,
            y_cur,
            radius,
        )
    }

    /// Query exact walkable support height and surface normal at `(x, z)` for foot/ankle IK.
    pub fn support_height_and_normal(&self, x: f32, z: f32, y_cur: f32) -> (f32, [f32; 3]) {
        let (_, fy) = Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            [x, z],
            y_cur,
            0.04,
        );
        let eps = 0.06f32;
        let (_, fx1) = Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            [x + eps, z],
            y_cur,
            0.04,
        );
        let (_, fx0) = Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            [x - eps, z],
            y_cur,
            0.04,
        );
        let (_, fz1) = Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            [x, z + eps],
            y_cur,
            0.04,
        );
        let (_, fz0) = Self::clamp_chamber_walkable_raw(
            self.bounds_m,
            self.water_pool.as_ref(),
            self.sanctuary_alcoves,
            &self.static_obstacles,
            [x, z - eps],
            y_cur,
            0.04,
        );
        // Reject vertical step/coping cliff edges (>3.5cm over 12cm span) so flat floor seams
        // never synthesize a 29-degree slope normal that snaps the ankle.
        let dx_h = fx1 - fx0;
        let dz_h = fz1 - fz0;
        let sx = if dx_h.abs() > 0.035 {
            0.0
        } else {
            (dx_h / (2.0 * eps)).clamp(-0.55, 0.55)
        };
        let sz = if dz_h.abs() > 0.035 {
            0.0
        } else {
            (dz_h / (2.0 * eps)).clamp(-0.55, 0.55)
        };
        (fy, norm3([-sx, 1.0, -sz]))
    }

    fn clamp_chamber_walkable_raw(
        bounds_m: [f32; 3],
        water_pool: Option<&WaterPoolSpec>,
        sanctuary_alcoves: bool,
        static_obstacles: &[StaticObstacle],
        pos_xz: [f32; 2],
        y_cur: f32,
        radius: f32,
    ) -> ([f32; 2], f32) {
        let mut x = pos_xz[0];
        let mut z = pos_xz[1];
        let mut floor_y = 0.0f32;

        if sanctuary_alcoves {
            let wall_half = 7.0f32;
            let alc_outer = 8.25f32;
            let bay_half = 2.016f32;

            // Solid perimeter wall & alcove AABBs with smooth Euclidean corner push-out (no teleport snaps)
            let wall_boxes: [([f32; 2], [f32; 2]); 10] = [
                // Solid South wall behind sealed stone door
                ([-9.5, wall_half], [9.5, 9.5]),
                // North wall left/right flanks + alcove back wall
                ([-9.5, -9.5], [-bay_half, -wall_half]),
                ([bay_half, -9.5], [9.5, -wall_half]),
                ([-bay_half - 0.5, -9.5], [bay_half + 0.5, -alc_outer]),
                // West wall north/south flanks + alcove back wall
                ([-9.5, -9.5], [-wall_half, -bay_half]),
                ([-9.5, bay_half], [-wall_half, 9.5]),
                ([-9.5, -bay_half - 0.5], [-alc_outer, bay_half + 0.5]),
                // East wall north/south flanks + alcove back wall
                ([wall_half, -9.5], [9.5, -bay_half]),
                ([wall_half, bay_half], [9.5, 9.5]),
                ([alc_outer, -bay_half - 0.5], [9.5, bay_half + 0.5]),
            ];
            for (mn, mx) in wall_boxes {
                push_circle_out_of_aabb_xz(&mut x, &mut z, mn[0], mx[0], mn[1], mx[1], radius);
            }

            // Protruding room-facing pilasters flanking the 3 bays on all 4 walls (matches gen_chamber_floor_glb)
            for &px in &[-6.78f32, -2.4, 2.4, 6.78] {
                let hw = if px.abs() > 6.0 { 0.22 } else { 0.24 };
                // North & South wall pilasters
                push_circle_out_of_aabb_xz(&mut x, &mut z, px - hw, px + hw, -7.0, -6.56, radius);
                push_circle_out_of_aabb_xz(&mut x, &mut z, px - hw, px + hw, 6.56, 7.0, radius);
                // West & East wall pilasters
                push_circle_out_of_aabb_xz(&mut x, &mut z, -7.0, -6.56, px - hw, px + hw, radius);
                push_circle_out_of_aabb_xz(&mut x, &mut z, 6.56, 7.0, px - hw, px + hw, radius);
            }

            // Alcove raised dais step (+0.08m)
            if z < -wall_half || x < -wall_half || x > wall_half {
                floor_y = floor_y.max(0.08);
            }
        } else {
            let hx = (bounds_m[0] * 0.5 - radius).max(0.5);
            let hz = (bounds_m[2] * 0.5 - radius).max(0.5);
            x = x.clamp(-hx, hx);
            z = z.clamp(-hz, hz);
        }
        // Pool basin & coping rim
        if let Some(wp) = water_pool {
            let dx = (x - wp.center[0]).abs();
            let dz = (z - wp.center[2]).abs();
            let d_inf = dx.max(dz);
            let half_p = wp.size[0] * 0.5;
            if dx <= half_p - 0.06 && dz <= half_p - 0.06 {
                floor_y = -0.55;
            } else if d_inf >= half_p - 0.06 && d_inf <= half_p + 0.42 {
                floor_y = floor_y.max(0.19);
            }
        }

        // Static obstacles (pillars, braziers, poolside lounge)
        for obs in static_obstacles {
            match *obs {
                StaticObstacle::Cylinder {
                    center,
                    radius: cr,
                    half_height,
                } => {
                    let top_y = center[1] + half_height;
                    let bot_y = center[1] - half_height;
                    if y_cur >= bot_y - 0.1 && y_cur < top_y - 0.18 {
                        let dx = x - center[0];
                        let dz = z - center[2];
                        let dist = (dx * dx + dz * dz).sqrt();
                        let min_d = cr + radius;
                        if dist < min_d {
                            let (nx, nz) = if dist > 1e-4 {
                                (dx / dist, dz / dist)
                            } else {
                                (0.0, 1.0)
                            };
                            x = center[0] + nx * min_d;
                            z = center[2] + nz * min_d;
                        }
                    } else if y_cur >= top_y - 0.18 {
                        let dx = x - center[0];
                        let dz = z - center[2];
                        if dx * dx + dz * dz <= (cr + radius * 0.5).powi(2) {
                            floor_y = floor_y.max(top_y);
                        }
                    }
                }
                StaticObstacle::Box { center, half } => {
                    let top_y = center[1] + half[1];
                    let bot_y = center[1] - half[1];
                    let dx = x - center[0];
                    let dz = z - center[2];
                    if y_cur >= top_y - 0.20
                        && dx.abs() <= half[0] + radius * 0.35
                        && dz.abs() <= half[2] + radius * 0.35
                    {
                        floor_y = floor_y.max(top_y);
                    } else if y_cur >= bot_y - 0.20 && y_cur < top_y - 0.20 {
                        push_circle_out_of_aabb_xz(
                            &mut x,
                            &mut z,
                            center[0] - half[0],
                            center[0] + half[0],
                            center[2] - half[2],
                            center[2] + half[2],
                            radius,
                        );
                    }
                }
            }
        }

        ([x, z], floor_y)
    }

    fn solve_environment_collisions(&mut self) -> Vec<bool> {
        let mut had_support = vec![false; self.bodies.len()];
        let hy = self.bounds_m[1] - 0.12;
        let sub_h = (1.0 / 60.0) / self.substeps.max(1) as f32;
        let obstacles = self.static_obstacles.clone();
        let pool = self.water_pool.clone();

        let bounds_m = self.bounds_m;
        let sanctuary_alcoves = self.sanctuary_alcoves;

        let support_at = |x: f32, z: f32, y_pt: f32| -> f32 {
            let mut fy: f32 = if sanctuary_alcoves && (z < -7.0 || x < -7.0 || x > 7.0) { 0.08 } else { 0.0 };
            if let Some(wp) = &pool {
                let dx = (x - wp.center[0]).abs();
                let dz = (z - wp.center[2]).abs();
                let d_inf = dx.max(dz);
                let half_p = wp.size[0] * 0.5;
                if dx <= half_p - 0.06 && dz <= half_p - 0.06 {
                    fy = -0.55;
                } else if d_inf >= half_p - 0.06 && d_inf <= half_p + 0.42 {
                    fy = fy.max(0.19);
                }
            }
            for obs in &obstacles {
                if let StaticObstacle::Box { center, half } = *obs {
                    let top_y = center[1] + half[1];
                    if y_pt >= top_y - 0.18
                        && (x - center[0]).abs() <= half[0]
                        && (z - center[2]).abs() <= half[2]
                    {
                        fy = fy.max(top_y);
                    }
                }
            }
            fy
        };

        let apply_floor_contact = |b: &mut XpbdRigidBody, c_w: [f32; 3], pen_y: f32, weight: f32| {
            let r_w = sub3(c_w, b.pos);
            let w = generalize_inv_mass(b, r_w, [0.0, 1.0, 0.0]);
            if w > 1e-8 {
                let imp = [0.0, (pen_y * 0.85 * weight) / w, 0.0];
                apply_body_pos_correction(b, r_w, imp);
            }
        };

        for (bi, b) in self.bodies.iter_mut().enumerate() {
            if !b.active || b.kinematic || b.inv_mass <= 0.0 {
                continue;
            }
            if b.owner_actor.is_none() && b.sleep_frames >= 18 {
                continue;
            }
            let r = match b.shape {
                XpbdShape::Capsule { radius, .. } => radius,
                XpbdShape::Box { half_extents } => half_extents[1].min(half_extents[0]).max(0.08),
                XpbdShape::RoundCushion { half_thickness, .. } => half_thickness.max(0.08),
            };
            let ([cx, cz], _) = Self::clamp_chamber_walkable_raw(
                bounds_m,
                pool.as_ref(),
                sanctuary_alcoves,
                &obstacles,
                [b.pos[0], b.pos[2]],
                b.pos[1] - r,
                r,
            );
            if (cx - b.pos[0]).abs() > 1e-5 || (cz - b.pos[2]).abs() > 1e-5 {
                let wall_delta = [cx - b.pos[0], 0.0, cz - b.pos[2]];
                b.pos[0] = cx;
                b.pos[2] = cz;
                b.prev_pos[0] += wall_delta[0];
                b.prev_pos[2] += wall_delta[2];
            }

            match b.shape {
                XpbdShape::Capsule { half_height, radius } => {
                    let up = quat_rotate_vec3(b.rot, [0.0, half_height, 0.0]);
                    let mut hits: Vec<([f32; 3], f32)> = Vec::new();
                    for pt in [sub3(b.pos, up), b.pos, add3(b.pos, up)] {
                        let fy = support_at(pt[0], pt[2], pt[1] - radius);
                        if pt[1] - radius < fy {
                            hits.push(([pt[0], pt[1] - radius, pt[2]], fy + radius - pt[1]));
                        }
                    }
                    if !hits.is_empty() {
                        had_support[bi] = true;
                        let w_share = 1.0 / (hits.len() as f32);
                        for (c_w, pen_y) in hits {
                            apply_floor_contact(b, c_w, pen_y, w_share);
                        }
                    }
                }
                XpbdShape::Box { half_extents } => {
                    let mut pen_corners: Vec<([f32; 3], f32)> = Vec::new();
                    for sx in [-1.0f32, 1.0] {
                        for sy in [-1.0f32, 1.0] {
                            for sz in [-1.0f32, 1.0] {
                                let c_loc = [
                                    sx * half_extents[0],
                                    sy * half_extents[1],
                                    sz * half_extents[2],
                                ];
                                let c_w = add3(b.pos, quat_rotate_vec3(b.rot, c_loc));
                                let fy = support_at(c_w[0], c_w[2], c_w[1]);
                                if c_w[1] < fy {
                                    pen_corners.push((c_w, fy - c_w[1]));
                                }
                            }
                        }
                    }
                    if !pen_corners.is_empty() {
                        had_support[bi] = true;
                        let inv_cnt = 1.0 / (pen_corners.len() as f32);
                        for (c_w, pen_y) in pen_corners {
                            apply_floor_contact(b, c_w, pen_y, inv_cnt);
                        }
                    }
                }
                XpbdShape::RoundCushion { radius, half_thickness } => {
                    let r_sphere = half_thickness * 0.96;
                    let ring_r = (radius - r_sphere).max(0.02);
                    let mut hits: Vec<([f32; 3], f32)> = Vec::new();
                    // Center sphere
                    let fy_c = support_at(b.pos[0], b.pos[2], b.pos[1] - half_thickness);
                    if b.pos[1] - half_thickness < fy_c {
                        hits.push((
                            [b.pos[0], b.pos[1] - half_thickness, b.pos[2]],
                            fy_c + half_thickness - b.pos[1],
                        ));
                    }
                    // 8 perimeter rim spheres
                    for k in 0..8 {
                        let ang = (k as f32) * std::f32::consts::FRAC_PI_4;
                        let (sa, ca) = ang.sin_cos();
                        let s_w = add3(b.pos, quat_rotate_vec3(b.rot, [ring_r * ca, 0.0, ring_r * sa]));
                        let fy = support_at(s_w[0], s_w[2], s_w[1] - r_sphere);
                        if s_w[1] - r_sphere < fy {
                            hits.push(([s_w[0], s_w[1] - r_sphere, s_w[2]], fy + r_sphere - s_w[1]));
                        }
                    }
                    if !hits.is_empty() {
                        had_support[bi] = true;
                        let inv_cnt = 1.0 / (hits.len() as f32);
                        for (c_w, pen_y) in hits {
                            apply_floor_contact(b, c_w, pen_y, inv_cnt);
                        }
                        // Prevent exact-90° edge balance on a round cushion
                        let up_w = quat_rotate_vec3(b.rot, [0.0, 1.0, 0.0]);
                        if up_w[1].abs() < 0.25 {
                            let h_ax = if up_w[0].abs() + up_w[2].abs() > 1e-4 {
                                norm3([-up_w[2], 0.0, up_w[0]])
                            } else {
                                [1.0, 0.0, 0.0]
                            };
                            let dq = quat_from_axis_angle(h_ax, 2.4 * sub_h);
                            b.rot = quat_normalize(quat_mul(dq, b.rot));
                        }
                    }
                }
            }

            if b.pos[1] > hy - r {
                b.pos[1] = hy - r;
            }
        }
        had_support
    }

    fn solve_body_pair_collisions(&mut self) {
        let candidate_pairs = body_collision_pairs(&self.bodies);
        let sub_h = (1.0 / 60.0) / self.substeps as f32;
        for (i, j) in candidate_pairs {
                let bi = &self.bodies[i];
                let bj = &self.bodies[j];
                if !bi.active || !bj.active || (bi.kinematic && bj.kinematic) {
                    continue;
                }
                if let (Some(ai), Some(aj)) = (bi.owner_actor, bj.owner_actor) {
                    if ai == aj {
                        if let (Some(pi), Some(pj)) = (bi.rig_part_idx, bj.rig_part_idx) {
                            let key = (pi.min(pj), pi.max(pj));
                            if pi == pj || self.excluded_rig_pairs.contains(&key) {
                                continue;
                            }
                        }
                    }
                }
                let r_sum = body_bounding_radius(bi) + body_bounding_radius(bj);
                let d_cent = sub3(bj.pos, bi.pos);
                if dot3(d_cent, d_cent) > r_sum * r_sum {
                    continue;
                }
                let Some((ca, cb, n_dir, pen)) = body_pair_closest_contact(bi, bj) else {
                    continue;
                };
                if pen <= 1e-6 {
                    continue;
                }
                let r_a = sub3(ca, bi.pos);
                let r_b = sub3(cb, bj.pos);

                // Kinematic actor limb vs dynamic prop: shift prev_pos alongside pos so
                // depenetration never creates 480Hz rocket kicks; impart bounded momentum instead!
                if bi.kinematic != bj.kinematic {
                    let (kin_idx, dyn_idx, push_dir) = if bi.kinematic {
                        (i, j, n_dir)
                    } else {
                        (j, i, mul3(n_dir, -1.0))
                    };
                    if self.bodies[dyn_idx].inv_mass <= 0.0 {
                        let depen = mul3(push_dir, -pen);
                        let kin_b = &mut self.bodies[kin_idx];
                        kin_b.pos = add3(kin_b.pos, depen);
                        kin_b.prev_pos = add3(kin_b.prev_pos, depen);
                        continue;
                    }
                    let kin_vel = self.bodies[kin_idx].vel;
                    let dyn_b = &mut self.bodies[dyn_idx];
                    dyn_b.sleep_frames = 0;
                    let dyn_mass = (1.0 / dyn_b.inv_mass.max(1e-4)).max(0.25);
                    let depen = mul3(push_dir, pen);
                    dyn_b.pos = add3(dyn_b.pos, depen);
                    dyn_b.prev_pos = add3(dyn_b.prev_pos, depen);
                    let v_rel = dot3(sub3(kin_vel, dyn_b.vel), push_dir);
                    if v_rel > 0.05 {
                        let dv = (v_rel * (3.5 / (3.5 + dyn_mass))).min(3.8);
                        dyn_b.prev_pos = sub3(dyn_b.prev_pos, mul3(push_dir, dv * sub_h));
                    }
                    continue;
                }

                let wa = generalize_inv_mass(bi, r_a, n_dir);
                let wb = generalize_inv_mass(bj, r_b, n_dir);
                let w_sum = wa + wb;
                if w_sum <= 1e-8 {
                    continue;
                }
                self.bodies[i].sleep_frames = 0;
                self.bodies[j].sleep_frames = 0;
                let corr = mul3(n_dir, pen / w_sum);
                apply_body_pos_correction(&mut self.bodies[i], r_a, mul3(corr, -1.0));
                apply_body_pos_correction(&mut self.bodies[j], r_b, corr);
        }
    }

    pub fn write_actor_palette_from_ragdoll(
        &self,
        actor_idx: usize,
        skel: &CompiledSkeleton,
        world_mats: &mut [Mat4; MAX_BONES],
        palette: &mut [Mat4; MAX_BONES],
    ) {
        let Some(actor) = self.actors.get(actor_idx) else {
            return;
        };
        if !actor.is_ragdolled() {
            return;
        }
        let inv_scale = 1.0 / actor.actor_scale.max(0.05);
        let (sy, cy) = actor.actor_yaw_deg.to_radians().sin_cos();
        let inv_yaw = quat_from_axis_angle([0.0, 1.0, 0.0], -actor.actor_yaw_deg.to_radians());

        for (&bi, &body_idx) in &actor.bone_to_body {
            let b = &self.bodies[body_idx];
            let d = sub3(b.pos, actor.actor_pos);
            let p_actor = [
                (d[0] * cy - d[2] * sy) * inv_scale,
                d[1] * inv_scale,
                (d[0] * sy + d[2] * cy) * inv_scale,
            ];
            let q_actor = quat_normalize(quat_mul(inv_yaw, b.rot));
            let m = mat4_from_quat_pos(q_actor, p_actor);
            world_mats[bi] = m;
            let rw = skel.rest_world_pos[bi];
            palette[bi] = mat4_mul(&m, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
        }
        // Propagate children (like WingRoot, WeaponHand.R) from updated parent world_mats
        for bi in 0..skel.names.len() {
            if actor.bone_to_body.contains_key(&bi) {
                continue;
            }
            if let Some(pi) = skel.parent_indices[bi] {
                if pi < bi {
                    let local_m = mat4_translation(skel.rest_local_pos[bi]);
                    let wm = mat4_mul(&world_mats[pi], &local_m);
                    world_mats[bi] = wm;
                    let rw = skel.rest_world_pos[bi];
                    palette[bi] = mat4_mul(&wm, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
                }
            }
        }
    }

    pub fn step_actor_softbody_and_cloth(
        &mut self,
        actor_idx: usize,
        skel: &CompiledSkeleton,
        presets: &SoftbodyPresetsDef,
        ctx: &ActorSoftbodyCtx<'_>,
        wind_world: [f32; 3],
        dt: f32,
        world_mats: &mut [Mat4; MAX_BONES],
        palette: &mut [Mat4; MAX_BONES],
    ) {
        let Some(actor_snap) = self.actors.get(actor_idx).cloned() else {
            return;
        };
        let dt_clamped = dt.clamp(0.001, 0.04);

        let mut ext_bodies = Vec::new();
        for b in &self.bodies {
            if !b.active {
                continue;
            }
            if let Some(ai) = b.owner_actor {
                if ai == actor_idx {
                    continue;
                }
                // Other actor forearms/hands/chest
                if matches!(b.rig_part_idx, Some(2) | Some(5) | Some(7)) {
                    ext_bodies.push(b.clone());
                }
            } else {
                ext_bodies.push(b.clone());
            }
        }

        let bone_world = |name: &str, local_off: [f32; 3]| -> Option<[f32; 3]> {
            let bi = skel.bone_index(name)?;
            let p_actor = transform_point(&world_mats[bi], local_off);
            Some(actor_to_world(
                actor_snap.actor_pos,
                actor_snap.actor_yaw_deg,
                actor_snap.actor_scale,
                p_actor,
            ))
        };

        let col_head = bone_world("Head", [0.0, 0.01, -0.005]).unwrap_or(actor_snap.actor_pos);
        let col_neck = bone_world("Neck", [0.0, 0.04, -0.01]).unwrap_or(col_head);
        let col_chest = bone_world("Chest", [0.0, 0.04, -0.02]).unwrap_or(col_head);
        let col_clav_l = bone_world("Clavicle.L", [0.06, -0.01, 0.0]).unwrap_or(col_chest);
        let col_clav_r = bone_world("Clavicle.R", [-0.06, -0.01, 0.0]).unwrap_or(col_chest);
        let col_pelv = bone_world("Pelvis", [0.0, 0.0, 0.0]).unwrap_or(actor_snap.actor_pos);
        let col_th_l_top = bone_world("Thigh.L", [0.0, -0.10, 0.0]).unwrap_or(col_pelv);
        let _col_th_l_mid = bone_world("Thigh.L", [0.0, -0.26, 0.0]).unwrap_or(col_th_l_top);
        let col_th_r_top = bone_world("Thigh.R", [0.0, -0.10, 0.0]).unwrap_or(col_pelv);
        let _col_th_r_mid = bone_world("Thigh.R", [0.0, -0.26, 0.0]).unwrap_or(col_th_r_top);
        let hand_dir_l = skel.limb_rest_dir("Forearm.L", "Hand.L", [1.0, 0.0, 0.0]);
        let hand_dir_r = skel.limb_rest_dir("Forearm.R", "Hand.R", [-1.0, 0.0, 0.0]);
        let col_hand_l = bone_world("Hand.L", [hand_dir_l[0] * 0.03, hand_dir_l[1] * 0.03, hand_dir_l[2] * 0.03]).unwrap_or(col_chest);
        let col_hand_r = bone_world("Hand.R", [hand_dir_r[0] * 0.03, hand_dir_r[1] * 0.03, hand_dir_r[2] * 0.03]).unwrap_or(col_chest);

        let is_female = ctx.sex == Some("female");
        let mut scores = presets.region_scores(ctx.body_morphs);
        // Blend preset scores with measured morphed geometry & depth-to-width proportion rules (Shape Physics 1.1.1a)
        if let Some(m) = ctx.measured_regions {
            let chest_prop_boost = ((m.chest_depth_to_width - 0.78) * 0.45).clamp(-0.08, 0.16);
            let glute_prop_boost = ((m.glute_depth_to_width - 0.72) * 0.40).clamp(-0.06, 0.14);
            scores[0] = (scores[0] * 0.60 + m.chest_score * 0.40 + chest_prop_boost).clamp(0.0, 1.0);
            scores[1] = (scores[1] * 0.60 + m.glute_score * 0.40 + glute_prop_boost).clamp(0.0, 1.0);
            scores[2] = (scores[2] * 0.60 + m.belly_score * 0.40).clamp(0.0, 1.0);
            scores[3] = (scores[3] * 0.60 + m.thigh_score * 0.40).clamp(0.0, 1.0);
        }
        let thermal_stiff = if ctx.temperature_k < 306.5 {
            1.25
        } else if ctx.temperature_k >= 309.5 {
            0.88
        } else {
            1.0
        };
        let shiver_amp = if ctx.temperature_k < 306.5 {
            ((306.5 - ctx.temperature_k) / 6.0).clamp(0.0, 1.0) * 0.45
        } else {
            0.0
        };
        let in_water = self.water_pool.as_ref().is_some_and(|wp| {
            (actor_snap.actor_pos[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                && (actor_snap.actor_pos[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
        });

        let actor = &mut self.actors[actor_idx];

        // A. Regional CBPC Soft-Tissue Nodes
        let chest_key = if is_female { "chest_female" } else { "chest_male" };
        let soft_specs: [(&str, &str, f32, bool); 8] = [
            ("Breast.L", chest_key, scores[0], false),
            ("Breast.R", chest_key, scores[0], false),
            ("Glute.L", "glutes", scores[1], true),
            ("Glute.R", "glutes", scores[1], true),
            ("Belly", "belly", scores[2], false),
            ("ThighSoft.L", "thighs", scores[3], true),
            ("ThighSoft.R", "thighs", scores[3], true),
            ("Scrotum", "scrotum", scores[1], false),
        ];

        for (bi_idx, &(bname, rkey, score, seat_support)) in soft_specs.iter().enumerate() {
            if bname == "Scrotum" && is_female {
                continue;
            }
            let Some(bi) = skel.bone_index(bname) else {
                continue;
            };
            let Some(pi) = skel.parent_indices[bi] else {
                continue;
            };
            let spec = presets.interpolate_region(rkey, score, ctx.wearing_cloth);
            let parent_m = world_mats[pi];
            let target_actor = transform_point(&parent_m, skel.rest_local_pos[bi]);
            let target_world = actor_to_world(
                actor.actor_pos,
                actor.actor_yaw_deg,
                actor.actor_scale,
                target_actor,
            );

            let state = actor.soft_nodes.entry(bi).or_default();
            if !state.initialized {
                state.pos_world = target_world;
                state.vel_world = [0.0; 3];
                state.initialized = true;
            }

            let yaw_rad = actor.actor_yaw_deg.to_radians();
            let parent_q_world = quat_normalize(quat_mul(
                quat_from_axis_angle([0.0, 1.0, 0.0], yaw_rad),
                quat_from_mat4(&parent_m),
            ));
            let inv_parent_q = quat_conj(parent_q_world);
            let sub_n = 4usize;
            let h_sub = dt_clamped / sub_n as f32;
            let mut max_pen_m = 0.0f32;

            for si in 0..sub_n {
                let d_world = sub3(state.pos_world, target_world);
                let d_loc = quat_rotate_vec3(inv_parent_q, d_world);
                let a_loc = [
                    -(spec.stiffness_lin[0] * thermal_stiff * d_loc[0]
                        + spec.stiffness_quad[0] * d_loc[0] * d_loc[0].abs()),
                    -(spec.stiffness_lin[1] * thermal_stiff * d_loc[1]
                        + spec.stiffness_quad[1] * d_loc[1] * d_loc[1].abs()),
                    -(spec.stiffness_lin[2] * thermal_stiff * d_loc[2]
                        + spec.stiffness_quad[2] * d_loc[2] * d_loc[2].abs()),
                ];
                let mut acc_world = quat_rotate_vec3(parent_q_world, a_loc);
                acc_world[1] -= 9.81 * spec.gravity_sag;
                if in_water && state.pos_world[1] < 0.04 {
                    let sub_f = ((0.04 - state.pos_world[1]) / 0.12).clamp(0.0, 1.0);
                    acc_world[1] += 12.2 * sub_f;
                    state.vel_world = mul3(state.vel_world, (1.0 - 4.5 * sub_f * h_sub).max(0.4));
                }
                if shiver_amp > 0.0 {
                    let ph = (ctx.time_s + si as f32 * h_sub) * 69.0 + (bi_idx as f32) * 1.3;
                    acc_world[0] += ph.sin() * shiver_amp;
                    acc_world[1] += (ph * 1.17).cos() * shiver_amp * 0.6;
                }
                state.vel_world = add3(state.vel_world, mul3(acc_world, h_sub));
                let damp = (1.0 - spec.damping * h_sub).max(0.25);
                state.vel_world = mul3(state.vel_world, damp);
                state.pos_world = add3(state.pos_world, mul3(state.vel_world, h_sub));

                for body in &ext_bodies {
                    if let Some((normal_to_body, penetration)) =
                        push_soft_sphere_out_of_shape(
                            &mut state.pos_world,
                            spec.collider_radius_m,
                            body,
                        )
                    {
                        max_pen_m = max_pen_m.max(penetration);
                        let normal_speed = dot3(state.vel_world, normal_to_body);
                        if normal_speed > 0.0 {
                            let normal_velocity = mul3(normal_to_body, normal_speed);
                            let tangent_velocity = sub3(state.vel_world, normal_velocity);
                            state.vel_world = add3(
                                mul3(normal_velocity, -body.restitution),
                                mul3(
                                    tangent_velocity,
                                    (1.0 - body.friction * h_sub).clamp(0.0, 1.0),
                                ),
                            );
                        }
                    }
                }
                // Own-hand contact against chest, glutes, and thighs
                for hc in [col_hand_l, col_hand_r] {
                    let diff = sub3(state.pos_world, hc);
                    let dist = len3(diff);
                    let min_d = 0.042 * actor.actor_scale + spec.collider_radius_m;
                    if dist < min_d && dist > 1e-5 {
                        let pen = min_d - dist;
                        max_pen_m = max_pen_m.max(pen);
                        let n = mul3(diff, 1.0 / dist);
                        state.pos_world = add3(state.pos_world, mul3(n, pen));
                        let vn = dot3(state.vel_world, n);
                        if vn < 0.0 {
                            state.vel_world = sub3(state.vel_world, mul3(n, vn));
                        }
                    }
                }
                // Seat contact squish for glutes & posterior thighs
                if seat_support {
                    if let Some(sy) = ctx.seat_y {
                        let floor_contact_y = sy + spec.collider_radius_m * 0.55;
                        if state.pos_world[1] < floor_contact_y {
                            let pen = floor_contact_y - state.pos_world[1];
                            max_pen_m = max_pen_m.max(pen);
                            state.pos_world[1] = floor_contact_y;
                            if state.vel_world[1] < 0.0 {
                                state.vel_world[1] = 0.0;
                            }
                        }
                    }
                }

                // Asymmetric physiological region bounds (mirroring medial/lateral X for .L vs .R nodes)
                let d_after = quat_rotate_vec3(inv_parent_q, sub3(state.pos_world, target_world));
                let min_o = spec.min_offset_m.unwrap_or(spec.max_offset_m);
                let max_o = spec.max_offset_m;
                let (x_lo, x_hi) = if bname.ends_with(".R") {
                    (-max_o[0], min_o[0])
                } else {
                    (-min_o[0], max_o[0])
                };
                let clamped_loc = [
                    d_after[0].clamp(x_lo, x_hi),
                    d_after[1].clamp(-min_o[1], max_o[1]),
                    d_after[2].clamp(-min_o[2], max_o[2]),
                ];
                state.pos_world = add3(target_world, quat_rotate_vec3(parent_q_world, clamped_loc));
            }

            let p_actor_final = world_to_actor(
                actor.actor_pos,
                actor.actor_yaw_deg,
                actor.actor_scale,
                state.pos_world,
            );
            let comp = (max_pen_m * spec.squish_gain).clamp(0.0, 0.22);
            let s_par = 1.0 - comp;
            let s_perp = 1.0 / s_par.sqrt();
            let mut bm = mat4_from_quat_pos(quat_from_mat4(&parent_m), p_actor_final);
            for k in 0..3 {
                bm[k] *= s_perp;
                bm[4 + k] *= s_par;
                bm[8 + k] *= s_perp;
            }
            world_mats[bi] = bm;
            let rw = skel.rest_world_pos[bi];
            palette[bi] = mat4_mul(&bm, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
        }

        // B. Articulated Male Anatomy Chain (Anatomy.1 -> Anatomy.2 -> Anatomy.3)
        if !is_female {
            let mut a_indices = Vec::with_capacity(3);
            for name in ANATOMY_CHAIN_BONES {
                if let Some(bi) = skel.bone_index(name) {
                    a_indices.push(bi);
                }
            }
            if let (Some(pelv_bi), true) = (skel.bone_index("Pelvis"), a_indices.len() == 3) {
                let pelv_mat = world_mats[pelv_bi];
                let n_nodes = a_indices.len() + 1;
                let mut target_w = Vec::with_capacity(n_nodes);
                let mut seg_lens = Vec::with_capacity(a_indices.len());
                for &bi in &a_indices {
                    let rel = sub3(skel.rest_world_pos[bi], skel.rest_world_pos[pelv_bi]);
                    target_w.push(actor_to_world(
                        actor.actor_pos,
                        actor.actor_yaw_deg,
                        actor.actor_scale,
                        transform_point(&pelv_mat, rel),
                    ));
                }
                let last_bi = *a_indices.last().unwrap();
                let tip_rel = add3(
                    sub3(skel.rest_world_pos[last_bi], skel.rest_world_pos[pelv_bi]),
                    mul3(norm3(skel.rest_local_pos[last_bi]), 0.03),
                );
                target_w.push(actor_to_world(
                    actor.actor_pos,
                    actor.actor_yaw_deg,
                    actor.actor_scale,
                    transform_point(&pelv_mat, tip_rel),
                ));
                for i in 0..a_indices.len() {
                    seg_lens.push(len3(sub3(target_w[i + 1], target_w[i])).max(0.02));
                }
                if !actor.anatomy_initialized || actor.anatomy_chain.pos.len() != n_nodes {
                    actor.anatomy_chain.pos = target_w.clone();
                    actor.anatomy_chain.prev_pos = target_w.clone();
                    actor.anatomy_initialized = true;
                }
                actor.anatomy_chain.pos[0] = target_w[0];
                actor.anatomy_chain.prev_pos[0] = target_w[0];
                let dt2 = dt_clamped * dt_clamped;
                for i in 1..n_nodes {
                    let vel = mul3(
                        sub3(actor.anatomy_chain.pos[i], actor.anatomy_chain.prev_pos[i]),
                        presets.anatomy_chain.damping,
                    );
                    actor.anatomy_chain.prev_pos[i] = actor.anatomy_chain.pos[i];
                    let buoy = if in_water && actor.anatomy_chain.pos[i][1] < 0.04 {
                        presets.anatomy_chain.buoyancy_acc
                    } else {
                        0.0
                    };
                    let sp = mul3(
                        sub3(target_w[i], actor.anatomy_chain.pos[i]),
                        presets.anatomy_chain.spring_stiffness,
                    );
                    let acc = [
                        sp[0],
                        presets.anatomy_chain.gravity_y + buoy + sp[1],
                        sp[2],
                    ];
                    actor.anatomy_chain.pos[i] =
                        add3(add3(actor.anatomy_chain.pos[i], vel), mul3(acc, dt2));
                }
                for _ in 0..4 {
                    actor.anatomy_chain.pos[0] = target_w[0];
                    for i in 0..a_indices.len() {
                        let p0 = actor.anatomy_chain.pos[i];
                        let p1 = actor.anatomy_chain.pos[i + 1];
                        let delta = sub3(p1, p0);
                        let dist = len3(delta).max(1e-5);
                        let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                        if i == 0 {
                            actor.anatomy_chain.pos[i + 1] = sub3(p1, corr);
                        } else {
                            actor.anatomy_chain.pos[i] = add3(p0, mul3(corr, 0.35));
                            actor.anatomy_chain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                        }
                    }
                    for i in 1..n_nodes {
                        push_out_sphere(&mut actor.anatomy_chain.pos[i], col_th_l_top, 0.088 * actor.actor_scale);
                        push_out_sphere(&mut actor.anatomy_chain.pos[i], col_th_r_top, 0.088 * actor.actor_scale);
                        for body in &ext_bodies {
                            push_soft_sphere_out_of_shape(
                                &mut actor.anatomy_chain.pos[i],
                                0.022,
                                body,
                            );
                        }
                    }
                }
                for (k, &bi) in a_indices.iter().enumerate() {
                    let p_c = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, actor.anatomy_chain.pos[k]);
                    let p_n = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, actor.anatomy_chain.pos[k + 1]);
                    let seg_dir = norm3(sub3(p_n, p_c));
                    let rest_dir = if k + 1 < a_indices.len() {
                        norm3(skel.rest_local_pos[a_indices[k + 1]])
                    } else {
                        norm3(skel.rest_local_pos[bi])
                    };
                    let mut bwm = mat4_from_quat_pos(quat_between_vectors(rest_dir, seg_dir), p_c);
                    bwm[12] = p_c[0];
                    bwm[13] = p_c[1];
                    bwm[14] = p_c[2];
                    world_mats[bi] = bwm;
                    let rw = skel.rest_world_pos[bi];
                    palette[bi] = mat4_mul(&bwm, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
                }
            }
        }

        // C. Aero-Elastic Fairy Wing Chains (WingMid/WingTip)
        for (wi, (root_name, child_names)) in WING_CHAIN_BONES.iter().enumerate() {
            let Some(root_bi) = skel.bone_index(root_name) else {
                continue;
            };
            let mut w_indices = Vec::with_capacity(2);
            for cn in child_names {
                if let Some(bi) = skel.bone_index(cn) {
                    w_indices.push(bi);
                }
            }
            if w_indices.len() != 2 {
                continue;
            }
            let root_mat = world_mats[root_bi];
            let n_nodes = w_indices.len() + 1;
            let mut target_w = Vec::with_capacity(n_nodes);
            let mut seg_lens = Vec::with_capacity(w_indices.len());
            for &bi in &w_indices {
                let rel = sub3(skel.rest_world_pos[bi], skel.rest_world_pos[root_bi]);
                target_w.push(actor_to_world(
                    actor.actor_pos,
                    actor.actor_yaw_deg,
                    actor.actor_scale,
                    transform_point(&root_mat, rel),
                ));
            }
            let last_bi = *w_indices.last().unwrap();
            let tip_rel = add3(
                sub3(skel.rest_world_pos[last_bi], skel.rest_world_pos[root_bi]),
                mul3(norm3(skel.rest_local_pos[last_bi]), 0.16),
            );
            target_w.push(actor_to_world(
                actor.actor_pos,
                actor.actor_yaw_deg,
                actor.actor_scale,
                transform_point(&root_mat, tip_rel),
            ));
            for i in 0..w_indices.len() {
                seg_lens.push(len3(sub3(target_w[i + 1], target_w[i])).max(0.05));
            }
            let wchain = &mut actor.wing_chains[wi];
            if !actor.wing_initialized || wchain.pos.len() != n_nodes {
                wchain.pos = target_w.clone();
                wchain.prev_pos = target_w.clone();
            }
            wchain.pos[0] = target_w[0];
            wchain.prev_pos[0] = target_w[0];
            let dt2 = dt_clamped * dt_clamped;
            let w_damp = if ctx.wetness_ratio > 0.25 {
                presets.wings.damping * 0.90
            } else {
                presets.wings.damping
            };
            let flutter = (ctx.time_s * presets.wings.flutter_hz * std::f32::consts::TAU
                + wi as f32 * 0.6)
                .sin()
                * presets.wings.flutter_amp_m;
            for i in 1..n_nodes {
                let vel = mul3(sub3(wchain.pos[i], wchain.prev_pos[i]), w_damp);
                wchain.prev_pos[i] = wchain.pos[i];
                let t_flut = [target_w[i][0], target_w[i][1] + flutter * i as f32, target_w[i][2]];
                let sp = mul3(sub3(t_flut, wchain.pos[i]), presets.wings.spring_stiffness);
                let acc = [
                    wind_world[0] * 1.2 + sp[0],
                    presets.wings.gravity_y + wind_world[1] + sp[1],
                    wind_world[2] * 1.2 + sp[2],
                ];
                wchain.pos[i] = add3(add3(wchain.pos[i], vel), mul3(acc, dt2));
            }
            for _ in 0..3 {
                wchain.pos[0] = target_w[0];
                for i in 0..w_indices.len() {
                    let p0 = wchain.pos[i];
                    let p1 = wchain.pos[i + 1];
                    let delta = sub3(p1, p0);
                    let dist = len3(delta).max(1e-5);
                    let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                    if i == 0 {
                        wchain.pos[i + 1] = sub3(p1, corr);
                    } else {
                        wchain.pos[i] = add3(p0, mul3(corr, 0.35));
                        wchain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                    }
                }
            }
            for (k, &bi) in w_indices.iter().enumerate() {
                let p_c = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, wchain.pos[k]);
                let p_n = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, wchain.pos[k + 1]);
                let seg_dir = norm3(sub3(p_n, p_c));
                let rest_dir = if k + 1 < w_indices.len() {
                    norm3(skel.rest_local_pos[w_indices[k + 1]])
                } else {
                    norm3(skel.rest_local_pos[bi])
                };
                let mut bwm = mat4_from_quat_pos(quat_between_vectors(rest_dir, seg_dir), p_c);
                bwm[12] = p_c[0];
                bwm[13] = p_c[1];
                bwm[14] = p_c[2];
                world_mats[bi] = bwm;
                let rw = skel.rest_world_pos[bi];
                palette[bi] = mat4_mul(&bwm, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
            }
        }
        actor.wing_initialized = true;

        // D. Legacy humanoid hair chains (if present on skeleton)
        if let Some(head_idx) = skel.bone_index("Head") {
        let head_mat = world_mats[head_idx];
        let dt2 = dt_clamped * dt_clamped;
        let h_damping = if ctx.wetness_ratio > 0.25 {
            presets.hair.wet_damping
        } else {
            presets.hair.damping
        };
        let h_grav_y = if ctx.wetness_ratio > 0.25 {
            presets.hair.wet_gravity_y
        } else {
            presets.hair.gravity_y
        };

        for (ci, chain_names) in HAIR_CHAIN_BONES.iter().enumerate() {
            let mut b_indices = Vec::with_capacity(chain_names.len());
            for name in *chain_names {
                if let Some(bi) = skel.bone_index(name) {
                    b_indices.push(bi);
                }
            }
            if b_indices.is_empty() {
                continue;
            }
            let n_nodes = b_indices.len() + 1;
            let mut target_world = Vec::with_capacity(n_nodes);
            let mut seg_lens = Vec::with_capacity(b_indices.len());
            for &bi in &b_indices {
                let rel_head = sub3(skel.rest_world_pos[bi], skel.rest_world_pos[head_idx]);
                let p_actor = transform_point(&head_mat, rel_head);
                target_world.push(actor_to_world(
                    actor.actor_pos,
                    actor.actor_yaw_deg,
                    actor.actor_scale,
                    p_actor,
                ));
            }
            let last_bi = *b_indices.last().unwrap();
            let last_dir_local = norm3(skel.rest_local_pos[last_bi]);
            let tip_rel_head = add3(
                sub3(skel.rest_world_pos[last_bi], skel.rest_world_pos[head_idx]),
                mul3(last_dir_local, 0.12),
            );
            target_world.push(actor_to_world(
                actor.actor_pos,
                actor.actor_yaw_deg,
                actor.actor_scale,
                transform_point(&head_mat, tip_rel_head),
            ));
            for i in 0..b_indices.len() {
                seg_lens.push(len3(sub3(target_world[i + 1], target_world[i])).max(0.03));
            }

            let chain = &mut actor.hair_chains[ci];
            if !actor.hair_initialized || chain.pos.len() != n_nodes {
                chain.pos = target_world.clone();
                chain.prev_pos = target_world.clone();
            }
            chain.pos[0] = target_world[0];
            chain.prev_pos[0] = target_world[0];

            for i in 1..n_nodes {
                let vel = mul3(sub3(chain.pos[i], chain.prev_pos[i]), h_damping);
                chain.prev_pos[i] = chain.pos[i];
                let buoy = if in_water && chain.pos[i][1] < 0.04 {
                    presets.hair.buoyancy_acc
                } else {
                    0.0
                };
                let spring_pull = mul3(sub3(target_world[i], chain.pos[i]), presets.hair.spring_stiffness);
                let acc = [
                    wind_world[0] * presets.hair.wind_gain + spring_pull[0],
                    h_grav_y + buoy + wind_world[1] * presets.hair.wind_gain + spring_pull[1],
                    wind_world[2] * presets.hair.wind_gain + spring_pull[2],
                ];
                chain.pos[i] = add3(add3(chain.pos[i], vel), mul3(acc, dt2));
            }

            for _ in 0..4 {
                chain.pos[0] = target_world[0];
                for i in 0..b_indices.len() {
                    let p0 = chain.pos[i];
                    let p1 = chain.pos[i + 1];
                    let delta = sub3(p1, p0);
                    let dist = len3(delta).max(1e-5);
                    let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                    if i == 0 {
                        chain.pos[i + 1] = sub3(p1, corr);
                    } else {
                        chain.pos[i] = add3(p0, mul3(corr, 0.35));
                        chain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                    }
                }
                for i in 1..n_nodes {
                    push_out_sphere(&mut chain.pos[i], col_head, 0.118 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_neck, 0.070 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_chest, 0.155 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_clav_l, 0.095 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_clav_r, 0.095 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_hand_l, 0.055 * actor.actor_scale);
                    push_out_sphere(&mut chain.pos[i], col_hand_r, 0.055 * actor.actor_scale);
                    for body in &ext_bodies {
                        push_soft_sphere_out_of_shape(&mut chain.pos[i], 0.015, body);
                    }
                }
            }

            for (k, &bi) in b_indices.iter().enumerate() {
                let p_cur_actor = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, chain.pos[k]);
                let p_nxt_actor = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, chain.pos[k + 1]);
                let seg_dir = norm3(sub3(p_nxt_actor, p_cur_actor));
                let rest_dir = if k + 1 < b_indices.len() {
                    norm3(skel.rest_local_pos[b_indices[k + 1]])
                } else {
                    norm3(skel.rest_local_pos[bi])
                };
                let mut bone_wm = mat4_from_quat_pos(quat_between_vectors(rest_dir, seg_dir), p_cur_actor);
                bone_wm[12] = p_cur_actor[0];
                bone_wm[13] = p_cur_actor[1];
                bone_wm[14] = p_cur_actor[2];
                world_mats[bi] = bone_wm;
                let rw = skel.rest_world_pos[bi];
                palette[bi] = mat4_mul(&bone_wm, &mat4_translation([-rw[0], -rw[1], -rw[2]]));
            }
        }
        actor.hair_initialized = true;
        }

        // E. Bone-Free Cartoony Shader Spring Jiggle packed into joint_palettes[base + 125..=126]
        let chest_bi = skel.bone_index("Chest");
        let pelv_bi = skel.bone_index("Pelvis");
        let head_bi = skel.bone_index("Head");
        let chest_w = chest_bi
            .map(|i| {
                let m = &world_mats[i];
                let p_actor = [
                    m[4] * 0.01 + m[8] * 0.12 + m[12],
                    m[5] * 0.01 + m[9] * 0.12 + m[13],
                    m[6] * 0.01 + m[10] * 0.12 + m[14],
                ];
                actor_to_world(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, p_actor)
            })
            .unwrap_or(col_chest);
        let pelv_w = pelv_bi
            .map(|i| {
                let m = &world_mats[i];
                let p_actor = [
                    m[4] * -0.03 + m[8] * -0.04 + m[12],
                    m[5] * -0.03 + m[9] * -0.04 + m[13],
                    m[6] * -0.03 + m[10] * -0.04 + m[14],
                ];
                actor_to_world(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, p_actor)
            })
            .unwrap_or(col_pelv);
        let head_w = head_bi
            .map(|i| {
                let m = &world_mats[i];
                let p_actor = [
                    m[4] * -0.04 + m[8] * -0.08 + m[12],
                    m[5] * -0.04 + m[9] * -0.08 + m[13],
                    m[6] * -0.04 + m[10] * -0.08 + m[14],
                ];
                actor_to_world(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, p_actor)
            })
            .unwrap_or_else(|| actor_to_world(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, [0.0, 1.55, -0.08]));

        let inv_yaw_q = quat_conj(quat_from_axis_angle(
            [0.0, 1.0, 0.0],
            actor.actor_yaw_deg.to_radians(),
        ));
        let step_spring_jiggle = |prev_p: &mut [f32; 3],
                                  prev_v: &mut [f32; 3],
                                  off_loc: &mut [f32; 3],
                                  vel_loc: &mut [f32; 3],
                                  cur_p: [f32; 3],
                                  omega: f32,
                                  zeta: f32,
                                  max_xz: f32,
                                  max_y: f32,
                                  reset: bool| {
            if reset {
                *prev_p = cur_p;
                *prev_v = [0.0; 3];
                *off_loc = [0.0; 3];
                *vel_loc = [0.0; 3];
                return;
            }
            let raw_vel = mul3(sub3(cur_p, *prev_p), 1.0 / dt_clamped);
            let acc_w = mul3(sub3(raw_vel, *prev_v), 1.0 / dt_clamped);
            *prev_p = cur_p;
            *prev_v = raw_vel;
            let mut acc_l = quat_rotate_vec3(inv_yaw_q, acc_w);
            let alen = len3(acc_l);
            if !alen.is_finite() {
                acc_l = [0.0; 3];
            } else if alen > 18.0 {
                acc_l = mul3(acc_l, 18.0 / alen);
            }
            let sub_n = 4usize;
            let h = dt_clamped / sub_n as f32;
            let k_s = omega * omega;
            let k_d = 2.0 * zeta * omega;
            for _ in 0..sub_n {
                for a in 0..3 {
                    let f = -k_s * off_loc[a] - k_d * vel_loc[a] - acc_l[a] * 0.52;
                    vel_loc[a] += f * h;
                    off_loc[a] += vel_loc[a] * h;
                    if !vel_loc[a].is_finite() || !off_loc[a].is_finite() {
                        vel_loc[a] = 0.0;
                        off_loc[a] = 0.0;
                    }
                }
            }
            off_loc[0] = off_loc[0].clamp(-max_xz, max_xz);
            off_loc[1] = off_loc[1].clamp(-max_y, max_y);
            off_loc[2] = off_loc[2].clamp(-max_xz, max_xz);
        };

        let jump_chest = !actor.shader_jiggle.initialized
            || len3(sub3(chest_w, actor.shader_jiggle.prev_chest_world)) > 0.50;
        let jump_pelvis = !actor.shader_jiggle.initialized
            || len3(sub3(pelv_w, actor.shader_jiggle.prev_pelvis_world)) > 0.50;
        let jump_head = !actor.shader_jiggle.initialized
            || len3(sub3(head_w, actor.shader_jiggle.prev_head_world)) > 0.50;
        let jiggle = &mut actor.shader_jiggle;
        let (mut prev_cw, mut prev_cv, mut c_off, mut c_vel) = (
            jiggle.prev_chest_world,
            jiggle.prev_chest_vel,
            jiggle.chest_off_local,
            jiggle.chest_vel_local,
        );
        step_spring_jiggle(
            &mut prev_cw,
            &mut prev_cv,
            &mut c_off,
            &mut c_vel,
            chest_w,
            11.5,
            0.28,
            0.021,
            0.024,
            jump_chest,
        );
        let (mut prev_pw, mut prev_pv, mut p_off, mut p_vel) = (
            jiggle.prev_pelvis_world,
            jiggle.prev_pelvis_vel,
            jiggle.pelvis_off_local,
            jiggle.pelvis_vel_local,
        );
        step_spring_jiggle(
            &mut prev_pw,
            &mut prev_pv,
            &mut p_off,
            &mut p_vel,
            pelv_w,
            10.5,
            0.34,
            0.019,
            0.022,
            jump_pelvis,
        );
        let (mut prev_hw, mut prev_hv, mut h_off, mut h_vel) = (
            jiggle.prev_head_world,
            jiggle.prev_head_vel,
            jiggle.head_off_local,
            jiggle.head_vel_local,
        );
        step_spring_jiggle(
            &mut prev_hw,
            &mut prev_hv,
            &mut h_off,
            &mut h_vel,
            head_w,
            13.5,
            0.30,
            0.018,
            0.015,
            jump_head,
        );
        jiggle.prev_chest_world = prev_cw;
        jiggle.prev_chest_vel = prev_cv;
        jiggle.chest_off_local = c_off;
        jiggle.chest_vel_local = c_vel;
        jiggle.prev_pelvis_world = prev_pw;
        jiggle.prev_pelvis_vel = prev_pv;
        jiggle.pelvis_off_local = p_off;
        jiggle.pelvis_vel_local = p_vel;
        jiggle.prev_head_world = prev_hw;
        jiggle.prev_head_vel = prev_hv;
        jiggle.head_off_local = h_off;
        jiggle.head_vel_local = h_vel;
        jiggle.initialized = true;
        actor.shader_jiggle_debug = (c_off, p_off);
        actor.head_shader_jiggle_debug = h_off;

        let w_f = ctx
            .body_morphs
            .get("female")
            .copied()
            .unwrap_or(if is_female { 1.0 } else { 0.0 })
            .clamp(0.0, 1.0);
        let w_l = ctx.body_morphs.get("large").copied().unwrap_or(0.0).clamp(0.0, 1.0);
        let w_m = ctx.body_morphs.get("muscular").copied().unwrap_or(0.0).clamp(0.0, 1.0);
        let cloth_mult = if ctx.wearing_cloth { 0.85 } else { 1.0 };
        let chest_amp = (0.16 + 0.84 * w_f + 0.32 * w_l + 0.14 * w_m).clamp(0.0, 1.25) * cloth_mult;
        let pelv_amp = (0.22 + 0.52 * w_f + 0.42 * w_l).clamp(0.0, 1.20) * cloth_mult;

        let neck_bi = skel.bone_index("Neck");
        let chest_center = chest_bi
            .map(|i| [skel.rest_world_pos[i][0], skel.rest_world_pos[i][1] + 0.01, skel.rest_world_pos[i][2] + 0.12])
            .unwrap_or([0.0, 1.24, 0.10]);
        let pelv_center = pelv_bi
            .map(|i| [skel.rest_world_pos[i][0], skel.rest_world_pos[i][1] - 0.03, skel.rest_world_pos[i][2] - 0.04])
            .unwrap_or([0.0, 0.94, -0.03]);
        let neck_pin_hi = neck_bi
            .map(|i| skel.rest_world_pos[i][1] - 0.10)
            .unwrap_or(chest_center[1] + 0.16)
            .min(chest_center[1] + 0.16);
        if MAX_BONES > 125 {
            let wind_l = quat_rotate_vec3(inv_yaw_q, wind_world);
            palette[125] = [
                h_off[0], h_off[1], h_off[2], 1.0,
                wind_l[0], wind_l[1], wind_l[2], 0.004,
                0.035, -0.15, 0.045, 0.0,
                0.0, 0.0, 0.0, 1.0,
            ];
        }
        if MAX_BONES > 126 {
            palette[126] = [
                c_off[0], c_off[1], c_off[2], chest_amp,
                p_off[0], p_off[1], p_off[2], pelv_amp,
                chest_center[0], chest_center[1], chest_center[2], neck_pin_hi,
                pelv_center[0], pelv_center[1], pelv_center[2], 1.0,
            ];
        }
    }

    pub fn set_static_socket_attachment(
        &mut self,
        actor_idx: usize,
        slot_key: &str,
        attach_socket: &str,
        actor_skel: &CompiledSkeleton,
        wm: &[Mat4; MAX_BONES],
    ) {
        let Some(actor) = self.actors.get_mut(actor_idx) else {
            return;
        };
        let mount_actor_mat = actor_skel
            .socket_world_matrix(wm, attach_socket)
            .unwrap_or_else(mat4_identity);
        let state = actor.attachment_states.entry(slot_key.to_string()).or_default();
        state.attach_socket = attach_socket.to_string();
        state.mount_actor_mat = mount_actor_mat;
        state.palette.clear();
        state.initialized = true;
    }

    pub fn step_actor_attachment_subrig(
        &mut self,
        actor_idx: usize,
        slot_key: &str,
        attach_socket: &str,
        physics_mode: Option<&str>,
        actor_skel: &CompiledSkeleton,
        sub_skel: &CompiledSkeleton,
        presets: &SoftbodyPresetsDef,
        ctx: &ActorSoftbodyCtx<'_>,
        wind_world: [f32; 3],
        dt: f32,
        wm: &[Mat4; MAX_BONES],
    ) {
        let Some(actor_snap) = self.actors.get(actor_idx).cloned() else {
            return;
        };
        let dt_clamped = dt.clamp(0.001, 0.04);
        let mount_actor_mat = actor_skel
            .socket_world_matrix(wm, attach_socket)
            .unwrap_or_else(mat4_identity);
        let yaw_q = quat_from_axis_angle([0.0, 1.0, 0.0], actor_snap.actor_yaw_deg.to_radians());
        let mut actor_world_mat = mat4_from_quat_pos(yaw_q, actor_snap.actor_pos);
        for k in 0..12 {
            actor_world_mat[k] *= actor_snap.actor_scale;
        }
        let mount_world = mat4_mul(&actor_world_mat, &mount_actor_mat);
        let mount_world_inv = mat4_inverse(&mount_world).unwrap_or_else(mat4_identity);

        let nb = sub_skel.names.len();
        let mut sub_local_wm = vec![mat4_identity(); nb];
        for i in 0..nb {
            let lm = mat4_from_quat_pos(sub_skel.rest_local_rot[i], sub_skel.rest_local_pos[i]);
            sub_local_wm[i] = match sub_skel.parent_indices[i] {
                Some(pi) => mat4_mul(&sub_local_wm[pi], &lm),
                None => lm,
            };
        }

        let bone_world_actor = |name: &str, local_off: [f32; 3]| -> Option<[f32; 3]> {
            let bi = actor_skel.bone_index(name)?;
            Some(actor_to_world(
                actor_snap.actor_pos,
                actor_snap.actor_yaw_deg,
                actor_snap.actor_scale,
                transform_point(&wm[bi], local_off),
            ))
        };
        let col_head = bone_world_actor("Head", [0.0, 0.01, -0.005]).unwrap_or(actor_snap.actor_pos);
        let col_head_base = bone_world_actor("Head", [0.0, -0.01, 0.005]).unwrap_or(col_head);
        let col_head_top = bone_world_actor("Head", [0.0, 0.085, 0.005]).unwrap_or(col_head);
        let col_neck_bot = bone_world_actor("Neck", [0.0, -0.04, 0.005]).unwrap_or(col_head);
        let col_neck_top = bone_world_actor("Head", [0.0, -0.01, 0.005])
            .or_else(|| bone_world_actor("Neck", [0.0, 0.07, 0.005]))
            .unwrap_or(col_head);
        let col_chest = bone_world_actor("Chest", [0.0, 0.04, -0.02]).unwrap_or(col_head);
        let col_chest_hi = bone_world_actor("Chest", [0.0, 0.08, 0.025]).unwrap_or(col_chest);
        let col_chest_lo = bone_world_actor("Spine1", [0.0, 0.01, 0.015])
            .or_else(|| bone_world_actor("Chest", [0.0, -0.04, 0.02]))
            .unwrap_or(col_chest);
        let col_clav_l = bone_world_actor("Clavicle.L", [0.0, 0.0, 0.0]);
        let col_clav_r = bone_world_actor("Clavicle.R", [0.0, 0.0, 0.0]);
        let col_sh_l = bone_world_actor("UpperArm.L", [0.0, 0.0, 0.0]);
        let col_sh_r = bone_world_actor("UpperArm.R", [0.0, 0.0, 0.0]);
        let col_uarm_l = bone_world_actor("UpperArm.L", [0.0, -0.06, 0.0]);
        let col_uarm_r = bone_world_actor("UpperArm.R", [0.0, -0.06, 0.0]);
        let col_pelv = bone_world_actor("Pelvis", [0.0, 0.0, 0.0]).unwrap_or(actor_snap.actor_pos);
        let col_th_l_top = bone_world_actor("Thigh.L", [0.0, -0.10, 0.0]).unwrap_or(col_pelv);
        let col_th_r_top = bone_world_actor("Thigh.R", [0.0, -0.10, 0.0]).unwrap_or(col_pelv);
        let in_water = self.water_pool.as_ref().is_some_and(|wp| {
            (actor_snap.actor_pos[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                && (actor_snap.actor_pos[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
        });

        let has_hair_bones = sub_skel.names.iter().any(|n| n.starts_with("Hair"));
        let eff_mode = physics_mode.unwrap_or_else(|| {
            if sub_skel.bone_index("WingRoot.L").is_some() {
                "wings"
            } else if sub_skel.bone_index("Anatomy.1").is_some() || sub_skel.bone_index("Scrotum").is_some() {
                "pelvis_pendulum"
            } else if (attach_socket == "head_mount" || has_hair_bones) && nb > 1 {
                "hair_chain"
            } else if nb > 1 {
                "chain"
            } else {
                "static"
            }
        });
        let is_hair_chain = eff_mode == "hair_chain" || ((attach_socket == "head_mount" || has_hair_bones) && eff_mode == "chain");

        let rest_sub_wm = sub_local_wm.clone();
        let rest_world_rot: Vec<Quat> = rest_sub_wm
            .iter()
            .map(|m| quat_normalize(quat_from_mat4(m)))
            .collect();

        let scores = presets.region_scores(ctx.body_morphs);
        let is_female = ctx.sex == Some("female");
        let actor = &mut self.actors[actor_idx];
        let state = actor.attachment_states.entry(slot_key.to_string()).or_default();
        state.attach_socket = attach_socket.to_string();
        state.mount_actor_mat = mount_actor_mat;
        if state.palette.len() != nb {
            state.palette.resize(nb, mat4_identity());
        }
        let (snap_reset, mount_delta) = if !state.has_prev_mount {
            (true, mat4_identity())
        } else {
            let prev_t = [
                state.prev_mount_world[12],
                state.prev_mount_world[13],
                state.prev_mount_world[14],
            ];
            let cur_t = [mount_world[12], mount_world[13], mount_world[14]];
            if len3(sub3(cur_t, prev_t)) > 0.35 {
                (true, mat4_identity())
            } else {
                let prev_inv = mat4_inverse(&state.prev_mount_world).unwrap_or_else(mat4_identity);
                (false, mat4_mul(&mount_world, &prev_inv))
            }
        };

        let dt2 = dt_clamped * dt_clamped;
        if eff_mode == "wings" {
            if state.chains.len() != 2 {
                state.chains = vec![XpbdHairChain::default(); 2];
                state.initialized = false;
            }
            for (wi, (root_name, child_names)) in WING_CHAIN_BONES.iter().enumerate() {
                let Some(root_bi) = sub_skel.bone_index(root_name) else {
                    continue;
                };
                let mut w_indices = Vec::with_capacity(2);
                for cn in child_names {
                    if let Some(bi) = sub_skel.bone_index(cn) {
                        w_indices.push(bi);
                    }
                }
                if w_indices.is_empty() {
                    continue;
                }
                let n_nodes = w_indices.len() + 2; // root + WingMid + WingTip + virtual tip
                let mut target_w = Vec::with_capacity(n_nodes);
                target_w.push(transform_point(&mount_world, sub_skel.rest_world_pos[root_bi]));
                for &bi in &w_indices {
                    target_w.push(transform_point(&mount_world, sub_skel.rest_world_pos[bi]));
                }
                let last_bi = *w_indices.last().unwrap();
                let tip_sock = add3(
                    sub_skel.rest_world_pos[last_bi],
                    mul3(norm3(sub_skel.rest_local_pos[last_bi]), 0.16),
                );
                target_w.push(transform_point(&mount_world, tip_sock));

                let mut seg_lens = Vec::with_capacity(n_nodes - 1);
                for i in 0..(n_nodes - 1) {
                    seg_lens.push(len3(sub3(target_w[i + 1], target_w[i])).max(0.05));
                }
                let wchain = &mut state.chains[wi];
                if !state.initialized || wchain.pos.len() != n_nodes {
                    wchain.pos = target_w.clone();
                    wchain.prev_pos = target_w.clone();
                }
                wchain.pos[0] = target_w[0];
                wchain.prev_pos[0] = target_w[0];
                let w_damp = if ctx.wetness_ratio > 0.25 {
                    presets.wings.damping * 0.90
                } else {
                    presets.wings.damping
                };
                let flutter = (ctx.time_s * presets.wings.flutter_hz * std::f32::consts::TAU
                    + wi as f32 * 0.6)
                    .sin()
                    * presets.wings.flutter_amp_m.max(0.015);
                for i in 1..n_nodes {
                    let vel = mul3(sub3(wchain.pos[i], wchain.prev_pos[i]), w_damp);
                    wchain.prev_pos[i] = wchain.pos[i];
                    let t_flut = [
                        target_w[i][0],
                        target_w[i][1] + flutter * i as f32,
                        target_w[i][2] - flutter * 0.6 * i as f32,
                    ];
                    let sp = mul3(sub3(t_flut, wchain.pos[i]), presets.wings.spring_stiffness);
                    let acc = [
                        wind_world[0] * 1.2 + sp[0],
                        presets.wings.gravity_y + wind_world[1] + sp[1],
                        wind_world[2] * 1.2 + sp[2],
                    ];
                    wchain.pos[i] = add3(add3(wchain.pos[i], vel), mul3(acc, dt2));
                }
                for _ in 0..3 {
                    wchain.pos[0] = target_w[0];
                    for i in 0..(n_nodes - 1) {
                        let p0 = wchain.pos[i];
                        let p1 = wchain.pos[i + 1];
                        let delta = sub3(p1, p0);
                        let dist = len3(delta).max(1e-5);
                        let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                        if i == 0 {
                            wchain.pos[i + 1] = sub3(p1, corr);
                        } else {
                            wchain.pos[i] = add3(p0, mul3(corr, 0.35));
                            wchain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                        }
                    }
                }
                let mut chain_bis = vec![root_bi];
                chain_bis.extend_from_slice(&w_indices);
                for (k, &bi) in chain_bis.iter().enumerate() {
                    let p_c = transform_point(&mount_world_inv, wchain.pos[k]);
                    let p_n = transform_point(&mount_world_inv, wchain.pos[k + 1]);
                    let seg_dir = norm3(sub3(p_n, p_c));
                    let rest_dir = if k + 1 < chain_bis.len() {
                        norm3(sub_skel.rest_local_pos[chain_bis[k + 1]])
                    } else {
                        norm3(sub_skel.rest_local_pos[bi])
                    };
                    let mut bwm = mat4_from_quat_pos(quat_between_vectors(rest_dir, seg_dir), p_c);
                    bwm[12] = p_c[0];
                    bwm[13] = p_c[1];
                    bwm[14] = p_c[2];
                    sub_local_wm[bi] = bwm;
                }
            }
            state.initialized = true;
        } else if eff_mode == "pelvis_pendulum" {
            let scale = actor_snap.actor_scale.max(0.05);

            if let Some(sc_bi) = sub_skel.bone_index("Scrotum") {
                if !is_female {
                    let spec = presets.interpolate_region("scrotum", scores[1], ctx.wearing_cloth);
                    let target_w = transform_point(&mount_world, sub_skel.rest_world_pos[sc_bi]);
                    let snode = state.soft_nodes.entry(sc_bi).or_default();
                    let v_mount = if !snode.initialized || snap_reset {
                        [0.0; 3]
                    } else {
                        mul3(
                            sub3(transform_point(&mount_delta, snode.pos_world), snode.pos_world),
                            1.0 / dt_clamped,
                        )
                    };
                    if !snode.initialized || snap_reset {
                        snode.pos_world = target_w;
                        snode.vel_world = v_mount;
                        snode.initialized = true;
                    }
                    let inv_m_q = quat_conj(quat_normalize(quat_from_mat4(&mount_world)));
                    let m_q = quat_normalize(quat_from_mat4(&mount_world));
                    let h_sub = dt_clamped / 2.0;
                    for _ in 0..2 {
                        let d_loc = quat_rotate_vec3(inv_m_q, sub3(snode.pos_world, target_w));
                        let a_loc = [
                            -(spec.stiffness_lin[0] * d_loc[0] + spec.stiffness_quad[0] * d_loc[0] * d_loc[0].abs()),
                            -(spec.stiffness_lin[1] * d_loc[1] + spec.stiffness_quad[1] * d_loc[1] * d_loc[1].abs()),
                            -(spec.stiffness_lin[2] * d_loc[2] + spec.stiffness_quad[2] * d_loc[2] * d_loc[2].abs()),
                        ];
                        let mut acc_w = quat_rotate_vec3(m_q, a_loc);
                        acc_w[1] -= 9.81 * spec.gravity_sag;
                        let mut v_rel = sub3(snode.vel_world, v_mount);
                        v_rel = mul3(add3(v_rel, mul3(acc_w, h_sub)), (1.0f32 - spec.damping * h_sub).max(0.25f32));
                        let vr_len = len3(v_rel);
                        let max_vr = 1.8 * scale;
                        if vr_len > max_vr {
                            v_rel = mul3(v_rel, max_vr / vr_len);
                        }
                        snode.vel_world = add3(v_mount, v_rel);
                        snode.pos_world = add3(snode.pos_world, mul3(snode.vel_world, h_sub));
                        push_out_sphere(&mut snode.pos_world, col_th_l_top, 0.088 * scale);
                        push_out_sphere(&mut snode.pos_world, col_th_r_top, 0.088 * scale);
                    }
                    let max_x = 0.024 * scale;
                    let max_dn = 0.028 * scale;
                    let max_up = 0.022 * scale;
                    let max_z = 0.024 * scale;
                    let d_loc = quat_rotate_vec3(inv_m_q, sub3(snode.pos_world, target_w));
                    let d_clamped = [
                        d_loc[0].clamp(-max_x, max_x),
                        d_loc[1].clamp(-max_dn, max_up),
                        d_loc[2].clamp(-max_z, max_z),
                    ];
                    if len3(sub3(d_loc, d_clamped)) > 1e-6 {
                        snode.pos_world = add3(target_w, quat_rotate_vec3(m_q, d_clamped));
                        snode.vel_world = add3(v_mount, mul3(sub3(snode.vel_world, v_mount), 0.5));
                    }
                    let p_sock = transform_point(&mount_world_inv, snode.pos_world);
                    let rest_dir = norm3(sub_skel.rest_local_pos[sc_bi]);
                    let cur_dir = norm3(p_sock);
                    let raw_q = if len3(sub3(cur_dir, rest_dir)) > 1e-4 {
                        quat_between_vectors(rest_dir, cur_dir)
                    } else {
                        quat_identity()
                    };
                    let theta = 2.0 * raw_q[3].clamp(-1.0, 1.0).abs().acos();
                    let max_sc_rad = 34.0_f32.to_radians();
                    let q_sc = if theta > max_sc_rad && theta > 1e-5 {
                        quat_slerp(quat_identity(), raw_q, max_sc_rad / theta)
                    } else {
                        raw_q
                    };
                    let mut bwm = mat4_from_quat_pos(q_sc, p_sock);
                    bwm[12] = p_sock[0];
                    bwm[13] = p_sock[1];
                    bwm[14] = p_sock[2];
                    sub_local_wm[sc_bi] = bwm;
                }
            }
            let mut a_indices = Vec::new();
            for name in ANATOMY_CHAIN_BONES {
                if let Some(bi) = sub_skel.bone_index(name) {
                    a_indices.push(bi);
                }
            }
            if !a_indices.is_empty() && !is_female {
                if state.chains.is_empty() {
                    state.chains.push(XpbdHairChain::default());
                }
                let n_nodes = a_indices.len() + 1;
                let mut target_w = Vec::with_capacity(n_nodes);
                for &bi in &a_indices {
                    target_w.push(transform_point(&mount_world, sub_skel.rest_world_pos[bi]));
                }
                let last_bi = *a_indices.last().unwrap();
                let tip_sock = add3(
                    sub_skel.rest_world_pos[last_bi],
                    mul3(norm3(sub_skel.rest_local_pos[last_bi]), 0.03),
                );
                target_w.push(transform_point(&mount_world, tip_sock));
                let mut seg_lens = Vec::with_capacity(a_indices.len());
                for i in 0..a_indices.len() {
                    seg_lens.push(len3(sub3(target_w[i + 1], target_w[i])).max(0.02));
                }
                let achain = &mut state.chains[0];
                if !state.initialized || snap_reset || achain.pos.len() != n_nodes {
                    achain.pos = target_w.clone();
                    achain.prev_pos = target_w.clone();
                }
                achain.pos[0] = target_w[0];
                achain.prev_pos[0] = target_w[0];
                let max_step_v = 0.032 * scale;
                for i in 1..n_nodes {
                    let step_m = if snap_reset {
                        [0.0; 3]
                    } else {
                        sub3(transform_point(&mount_delta, achain.pos[i]), achain.pos[i])
                    };
                    let step_w = sub3(achain.pos[i], achain.prev_pos[i]);
                    let mut rel_step = mul3(sub3(step_w, step_m), presets.anatomy_chain.damping);
                    let v_len = len3(rel_step);
                    if v_len > max_step_v {
                        rel_step = mul3(rel_step, max_step_v / v_len);
                    }
                    let next_step = add3(step_m, rel_step);
                    achain.prev_pos[i] = achain.pos[i];
                    let buoy = if in_water && achain.pos[i][1] < 0.04 {
                        presets.anatomy_chain.buoyancy_acc
                    } else {
                        0.0
                    };
                    let sp = mul3(sub3(target_w[i], achain.pos[i]), presets.anatomy_chain.spring_stiffness);
                    let acc = [sp[0], presets.anatomy_chain.gravity_y + buoy + sp[1], sp[2]];
                    achain.pos[i] = add3(add3(achain.pos[i], next_step), mul3(acc, dt2));
                }
                for _ in 0..4 {
                    achain.pos[0] = target_w[0];
                    for i in 0..a_indices.len() {
                        let p0 = achain.pos[i];
                        let p1 = achain.pos[i + 1];
                        let delta = sub3(p1, p0);
                        let dist = len3(delta).max(1e-5);
                        let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                        if i == 0 {
                            achain.pos[i + 1] = sub3(p1, corr);
                        } else {
                            achain.pos[i] = add3(p0, mul3(corr, 0.35));
                            achain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                        }
                    }
                    for i in 1..n_nodes {
                        push_out_sphere(&mut achain.pos[i], col_th_l_top, 0.088 * scale);
                        push_out_sphere(&mut achain.pos[i], col_th_r_top, 0.088 * scale);
                    }
                }
                // Strict per-segment angular cone clamp around rest direction
                let max_cone_rad = [36.0_f32.to_radians(), 42.0_f32.to_radians(), 48.0_f32.to_radians()];
                for i in 0..a_indices.len() {
                    let p_c = transform_point(&mount_world_inv, achain.pos[i]);
                    let p_n = transform_point(&mount_world_inv, achain.pos[i + 1]);
                    let seg_dir = norm3(sub3(p_n, p_c));
                    let rest_dir = if i + 1 < a_indices.len() {
                        norm3(sub3(
                            sub_skel.rest_world_pos[a_indices[i + 1]],
                            sub_skel.rest_world_pos[a_indices[i]],
                        ))
                    } else {
                        norm3(sub_skel.rest_local_pos[a_indices[i]])
                    };
                    let ang = dot3(seg_dir, rest_dir).clamp(-1.0, 1.0).acos();
                    let limit = max_cone_rad[i.min(2)];
                    if ang > limit && ang > 1e-5 {
                        let q_full = quat_between_vectors(rest_dir, seg_dir);
                        let q_lim = quat_slerp(quat_identity(), q_full, limit / ang);
                        let clamped_dir = norm3(quat_rotate_vec3(q_lim, rest_dir));
                        let p_n_clamped = add3(p_c, mul3(clamped_dir, seg_lens[i]));
                        achain.pos[i + 1] = transform_point(&mount_world, p_n_clamped);
                        let step_m_n = if snap_reset {
                            [0.0; 3]
                        } else {
                            sub3(transform_point(&mount_delta, achain.pos[i + 1]), achain.pos[i + 1])
                        };
                        let cur_step = sub3(achain.pos[i + 1], achain.prev_pos[i + 1]);
                        let damped_rel = mul3(sub3(cur_step, step_m_n), 0.65);
                        achain.prev_pos[i + 1] = sub3(achain.pos[i + 1], add3(step_m_n, damped_rel));
                    }
                }
                for (k, &bi) in a_indices.iter().enumerate() {
                    let p_c = transform_point(&mount_world_inv, achain.pos[k]);
                    let p_n = transform_point(&mount_world_inv, achain.pos[k + 1]);
                    let seg_dir = norm3(sub3(p_n, p_c));
                    let rest_dir = if k + 1 < a_indices.len() {
                        norm3(sub_skel.rest_local_pos[a_indices[k + 1]])
                    } else {
                        norm3(sub_skel.rest_local_pos[bi])
                    };
                    let mut bwm = mat4_from_quat_pos(quat_between_vectors(rest_dir, seg_dir), p_c);
                    bwm[12] = p_c[0];
                    bwm[13] = p_c[1];
                    bwm[14] = p_c[2];
                    sub_local_wm[bi] = bwm;
                }
            }
            state.initialized = true;
        } else if (eff_mode == "chain" || eff_mode == "hair_chain") && nb > 1 {
            // Sub-rig chain discovery (hair_chain locks, tails, ponytails, capes) branching from root bone(s)
            let mut chains_bis: Vec<Vec<usize>> = Vec::new();
            let mut children_of = vec![Vec::<usize>::new(); nb];
            let mut root_bis: Vec<usize> = Vec::new();
            for (bi, pi) in sub_skel.parent_indices.iter().enumerate() {
                match pi {
                    Some(p) => children_of[*p].push(bi),
                    None => root_bis.push(bi),
                }
            }
            for r_bi in root_bis {
                for &start_bi in &children_of[r_bi] {
                    let mut ch = vec![start_bi];
                    let mut cur = start_bi;
                    while let Some(&nxt) = children_of[cur].first() {
                        ch.push(nxt);
                        cur = nxt;
                    }
                    chains_bis.push(ch);
                }
            }
            if state.chains.len() != chains_bis.len() {
                state.chains = vec![XpbdHairChain::default(); chains_bis.len()];
                state.initialized = false;
            }
            let scale = actor_snap.actor_scale.max(0.05);
            let hair_damp = if in_water {
                (presets.hair.damping * 0.88).clamp(0.70, 0.96)
            } else {
                presets.hair.damping
            };
            let grav_y = if in_water { presets.hair.gravity_y * 0.15 } else { presets.hair.gravity_y };
            let imp_world = quat_rotate_vec3(yaw_q, actor_snap.impact_vel);
            let breeze_scale = if in_water { 0.35 } else { 1.0 };
            let max_cone_rad = if is_hair_chain {
                [26.0_f32.to_radians(), 34.0_f32.to_radians(), 42.0_f32.to_radians(), 48.0_f32.to_radians()]
            } else {
                [22.0_f32.to_radians(), 28.0_f32.to_radians(), 34.0_f32.to_radians(), 38.0_f32.to_radians()]
            };

            for (ci, b_indices) in chains_bis.iter().enumerate() {
                let n_nodes = b_indices.len() + 1;
                let mut target_w = Vec::with_capacity(n_nodes);
                for &bi in b_indices {
                    target_w.push(transform_point(&mount_world, sub_skel.rest_world_pos[bi]));
                }
                let last_bi = *b_indices.last().unwrap();
                let prev_sock_pos = if b_indices.len() >= 2 {
                    sub_skel.rest_world_pos[b_indices[b_indices.len() - 2]]
                } else if let Some(pi) = sub_skel.parent_indices[last_bi] {
                    sub_skel.rest_world_pos[pi]
                } else {
                    [0.0; 3]
                };
                let tip_dir_raw = sub3(sub_skel.rest_world_pos[last_bi], prev_sock_pos);
                let tip_len = if b_indices.len() >= 2 {
                    len3(tip_dir_raw).clamp(0.06, 0.12)
                } else {
                    0.10
                };
                let tip_dir = if len3(tip_dir_raw) > 1e-5 {
                    norm3(tip_dir_raw)
                } else {
                    [0.0, -1.0, 0.0]
                };
                let tip_sock = add3(sub_skel.rest_world_pos[last_bi], mul3(tip_dir, tip_len));
                target_w.push(transform_point(&mount_world, tip_sock));

                let mut seg_lens = Vec::with_capacity(b_indices.len());
                for i in 0..b_indices.len() {
                    seg_lens.push(len3(sub3(target_w[i + 1], target_w[i])).max(0.03));
                }
                let chain = &mut state.chains[ci];
                if !state.initialized || snap_reset || chain.pos.len() != n_nodes {
                    chain.pos = target_w.clone();
                    chain.prev_pos = target_w.clone();
                } else {
                    for i in 1..n_nodes {
                        let frac = if is_hair_chain {
                            (i - 1) as f32 / (n_nodes - 2).max(1) as f32
                        } else {
                            0.0
                        };
                        let carry = if is_hair_chain {
                            0.42 + (0.08 - 0.42) * frac
                        } else {
                            0.50
                        };
                        let carried = transform_point(&mount_delta, chain.pos[i]);
                        chain.pos[i] = lerp3(chain.pos[i], carried, carry);
                        let carried_prev = transform_point(&mount_delta, chain.prev_pos[i]);
                        chain.prev_pos[i] = lerp3(chain.prev_pos[i], carried_prev, carry);
                    }
                }
                chain.pos[0] = target_w[0];
                chain.prev_pos[0] = target_w[0];
                for i in 1..n_nodes {
                    let frac = if is_hair_chain {
                        (i - 1) as f32 / (n_nodes - 2).max(1) as f32
                    } else {
                        0.0
                    };
                    let link_damp = if is_hair_chain {
                        (hair_damp + frac * 0.030).clamp(0.70, 0.96)
                    } else {
                        hair_damp
                    };
                    let link_stiff = if is_hair_chain {
                        presets.hair.spring_stiffness * (0.92 + (0.18 - 0.92) * frac)
                    } else {
                        presets.hair.spring_stiffness
                    };
                    let vel = mul3(sub3(chain.pos[i], chain.prev_pos[i]), link_damp);
                    chain.prev_pos[i] = chain.pos[i];
                    let sp = mul3(sub3(target_w[i], chain.pos[i]), link_stiff);
                    let (wind_mul, amb_x, amb_z, tug_mul) = if is_hair_chain {
                        let w1 = (ctx.time_s * 0.47 * std::f32::consts::TAU + ci as f32 * 1.15 - frac * 1.35).sin();
                        let w2 = (ctx.time_s * 0.79 * std::f32::consts::TAU + ci as f32 * 2.05 - frac * 1.85).cos();
                        let link_breeze = (0.35 + 0.65 * frac) * breeze_scale;
                        (
                            presets.hair.wind_gain * (0.65 + 0.55 * frac),
                            (w1 * 0.55 + w2 * 0.25) * link_breeze,
                            (w2 * 0.45 - w1 * 0.20) * link_breeze,
                            4.0 + 7.0 * frac,
                        )
                    } else {
                        (presets.hair.wind_gain, 0.0, 0.0, 0.0)
                    };
                    let acc = [
                        wind_world[0] * wind_mul + sp[0] + amb_x - imp_world[0] * tug_mul,
                        grav_y + wind_world[1] * wind_mul + sp[1],
                        wind_world[2] * wind_mul + sp[2] + amb_z - imp_world[2] * tug_mul,
                    ];
                    chain.pos[i] = add3(add3(chain.pos[i], vel), mul3(acc, dt2));
                }
                let n_iters = if is_hair_chain { 4 } else { 3 };
                for _ in 0..n_iters {
                    chain.pos[0] = target_w[0];
                    for i in 0..b_indices.len() {
                        let p0 = chain.pos[i];
                        let p1 = chain.pos[i + 1];
                        let delta = sub3(p1, p0);
                        let dist = len3(delta).max(1e-5);
                        let corr = mul3(delta, (dist - seg_lens[i]) / dist);
                        if i == 0 {
                            chain.pos[i + 1] = sub3(p1, corr);
                        } else {
                            chain.pos[i] = add3(p0, mul3(corr, 0.35));
                            chain.pos[i + 1] = sub3(p1, mul3(corr, 0.65));
                        }
                    }
                    for i in 1..n_nodes {
                        if is_hair_chain {
                            push_out_capsule(&mut chain.pos[i], col_head_base, col_head_top, 0.090 * scale);
                            push_out_capsule(&mut chain.pos[i], col_neck_bot, col_neck_top, 0.058 * scale);
                            push_out_capsule(&mut chain.pos[i], col_chest_lo, col_chest_hi, 0.112 * scale);
                            if let (Some(cl), Some(sh_l)) = (col_clav_l, col_sh_l) {
                                push_out_capsule(&mut chain.pos[i], cl, sh_l, 0.065 * scale);
                            }
                            if let (Some(sh_l), Some(ua_l)) = (col_sh_l, col_uarm_l) {
                                push_out_capsule(&mut chain.pos[i], sh_l, ua_l, 0.068 * scale);
                            } else if let Some(sh_l) = col_sh_l {
                                push_out_sphere(&mut chain.pos[i], sh_l, 0.070 * scale);
                            }
                            if let (Some(cr), Some(sh_r)) = (col_clav_r, col_sh_r) {
                                push_out_capsule(&mut chain.pos[i], cr, sh_r, 0.065 * scale);
                            }
                            if let (Some(sh_r), Some(ua_r)) = (col_sh_r, col_uarm_r) {
                                push_out_capsule(&mut chain.pos[i], sh_r, ua_r, 0.068 * scale);
                            } else if let Some(sh_r) = col_sh_r {
                                push_out_sphere(&mut chain.pos[i], sh_r, 0.070 * scale);
                            }
                        } else {
                            push_out_sphere(&mut chain.pos[i], col_chest, 0.145 * scale);
                            push_out_sphere(&mut chain.pos[i], col_th_l_top, 0.088 * scale);
                            push_out_sphere(&mut chain.pos[i], col_th_r_top, 0.088 * scale);
                        }
                    }
                }
                for (k, &bi) in b_indices.iter().enumerate() {
                    let p_c = transform_point(&mount_world_inv, chain.pos[k]);
                    let p_n = transform_point(&mount_world_inv, chain.pos[k + 1]);
                    let mut seg_dir = norm3(sub3(p_n, p_c));
                    let rest_dir = if k + 1 < b_indices.len() {
                        let d = sub3(sub_skel.rest_world_pos[b_indices[k + 1]], sub_skel.rest_world_pos[bi]);
                        if len3(d) > 1e-5 { norm3(d) } else { tip_dir }
                    } else {
                        tip_dir
                    };
                    if is_hair_chain {
                        let ang = dot3(seg_dir, rest_dir).clamp(-1.0, 1.0).acos();
                        let limit = max_cone_rad[k.min(max_cone_rad.len() - 1)];
                        if ang > limit && ang > 1e-5 {
                            let q_full = quat_between_vectors(rest_dir, seg_dir);
                            let q_lim = quat_slerp(quat_identity(), q_full, limit / ang);
                            seg_dir = norm3(quat_rotate_vec3(q_lim, rest_dir));
                            let p_n_clamped = add3(p_c, mul3(seg_dir, seg_lens[k]));
                            chain.pos[k + 1] = transform_point(&mount_world, p_n_clamped);
                            chain.prev_pos[k + 1] = lerp3(chain.prev_pos[k + 1], chain.pos[k + 1], 0.35);
                        }
                    }
                    let q_rot = quat_normalize(quat_mul(quat_between_vectors(rest_dir, seg_dir), rest_world_rot[bi]));
                    let mut bwm = mat4_from_quat_pos(q_rot, p_c);
                    bwm[12] = p_c[0];
                    bwm[13] = p_c[1];
                    bwm[14] = p_c[2];
                    sub_local_wm[bi] = bwm;
                }
            }
            state.initialized = true;
        } else {
            state.initialized = true;
        }
        state.prev_mount_world = mount_world;
        state.has_prev_mount = true;

        for bi in 0..nb {
            state.palette[bi] = mat4_mul(&sub_local_wm[bi], &sub_skel.inv_bind_mats[bi]);
        }
    }

    pub fn actor_shadow_capsules(&self, actor_idx: usize, palette_offset: f32) -> [[f32; 8]; 2] {
        let Some(actor) = self.actors.get(actor_idx) else {
            return [[0.0; 8]; 2];
        };
        let pelv = actor
            .body_indices
            .first()
            .map(|&bi| self.bodies[bi].pos)
            .unwrap_or(actor.actor_pos);
        let chest = actor
            .body_indices
            .get(2)
            .map(|&bi| self.bodies[bi].pos)
            .unwrap_or([pelv[0], pelv[1] + 0.45, pelv[2]]);
        let head = actor
            .body_indices
            .get(3)
            .map(|&bi| self.bodies[bi].pos)
            .unwrap_or([chest[0], chest[1] + 0.30, chest[2]]);
        [
            [pelv[0], pelv[1] - 0.3, pelv[2], 0.22, chest[0], chest[1], chest[2], palette_offset],
            [chest[0], chest[1], chest[2], 0.14, head[0], head[1] + 0.08, head[2], palette_offset],
        ]
    }
}

/// Convert a unit quaternion into `quat_from_mat4` helper compatibility if needed.
#[allow(dead_code)]
fn _unused_quat_from_mat4(m: &Mat4) -> Quat {
    quat_from_mat4(m)
}

#[cfg(test)]
mod cloth_tests {
    use super::*;
    use crate::skeleton::{BoneDef, SkeletonDef};

    fn make_cloth_test_skeleton() -> CompiledSkeleton {
        CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.935, 0.0] },
                BoneDef { name: "Spine0".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine0".into()), rest_pos: [0.0, 0.27, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [-0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.L".into(), parent: Some("Calf.L".into()), rest_pos: [-0.014, -0.436, -0.012] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.R".into(), parent: Some("Calf.R".into()), rest_pos: [0.014, -0.436, -0.012] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap()
    }

    fn make_synthetic_wrap_mesh(skel: &CompiledSkeleton) -> GlbMesh {
        let cols = 16usize;
        let rows = 8usize;
        let pelv_bi = skel.bone_index("Pelvis").unwrap() as u16;
        let mut verts = Vec::new();
        for r in 0..rows {
            let fy = r as f32 / (rows - 1) as f32;
            let y = 0.99 - fy * 0.38;
            for c in 0..cols {
                let theta = (c as f32 / cols as f32) * std::f32::consts::TAU;
                let rx = 0.172;
                let rz = if theta.cos() >= 0.0 { 0.132 } else { 0.090 };
                let x = theta.sin() * rx;
                let z = theta.cos() * rz + 0.015;
                verts.push(GlbVertex {
                    pos: [x, y, z],
                    norm: norm3([x, 0.0, z]),
                    uv: [c as f32 / cols as f32, fy],
                    joints: [pelv_bi, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        let mut indices = Vec::new();
        for r in 0..(rows - 1) {
            for c in 0..cols {
                let c_next = (c + 1) % cols;
                let a = (r * cols + c) as u32;
                let b = (r * cols + c_next) as u32;
                let d = ((r + 1) * cols + c) as u32;
                let e = ((r + 1) * cols + c_next) as u32;
                indices.extend_from_slice(&[a, d, b, b, d, e]);
            }
        }
        GlbMesh {
            vertices: verts,
            indices,
            morph_targets: Vec::new(),
            skin_joints: Vec::new(),
            parts: Vec::new(),
            skin_remapped: true,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        }
    }

    fn make_synthetic_slit_wrap_mesh(skel: &CompiledSkeleton) -> GlbMesh {
        let cols = 16usize;
        let rows = 8usize;
        let pelv_bi = skel.bone_index("Pelvis").unwrap() as u16;
        let mut verts = Vec::new();
        for r in 0..rows {
            let fy = r as f32 / (rows - 1) as f32;
            let y = 0.99 - fy * 0.41;
            for c in 0..cols {
                let u = c as f32 / (cols - 1) as f32;
                let theta = 0.14 + u * (std::f32::consts::TAU - 0.28);
                let rx = 0.185;
                let rz = if theta.cos() >= 0.0 { 0.145 } else { 0.115 };
                let x = theta.sin() * rx;
                let z = theta.cos() * rz + 0.015;
                verts.push(GlbVertex {
                    pos: [x, y, z],
                    norm: norm3([x, 0.0, z]),
                    uv: [u, fy],
                    joints: [pelv_bi, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        let mut indices = Vec::new();
        for r in 0..(rows - 1) {
            for c in 0..(cols - 1) {
                let a = (r * cols + c) as u32;
                let b = (r * cols + c + 1) as u32;
                let d = ((r + 1) * cols + c) as u32;
                let e = ((r + 1) * cols + c + 1) as u32;
                indices.extend_from_slice(&[a, d, b, b, d, e]);
            }
        }
        GlbMesh {
            vertices: verts,
            indices,
            morph_targets: Vec::new(),
            skin_joints: Vec::new(),
            parts: Vec::new(),
            skin_remapped: true,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        }
    }

    #[test]
    fn off_origin_walking_actor_cloth_stays_bound_and_clears_hips() {
        let skel = make_cloth_test_skeleton();
        let mesh = make_synthetic_wrap_mesh(&skel);
        let cfg = ClothSimConfig {
            enabled: true,
            pin_mode: "waistband_y".to_string(),
            pin_threshold: 0.968,
            structural_compliance: 0.00001,
            shear_compliance: 0.0002,
            bend_compliance: 0.004,
            damping: 0.92,
            thickness_m: 0.0022,
            world_velocity_scale: 0.22,
            collider_groups: vec!["pelvis".into(), "thighs".into(), "calves".into()],
        };
        let mut surface = XpbdClothSurface::new(&mesh, &skel, &cfg, "base".to_string());
        let measured = MeasuredActorRegions {
            hip_half_width_m: 0.1614,
            hip_depth_front_m: 0.1226,
            hip_depth_back_m: 0.0797,
            thigh_radius_m: 0.0705,
            ..Default::default()
        };

        let thigh_l = skel.bone_index("Thigh.L").unwrap();
        let thigh_r = skel.bone_index("Thigh.R").unwrap();
        let pelv_bi = skel.bone_index("Pelvis").unwrap();
        let mut actor_pos = [6.0f32, 0.0, -8.0];
        let yaw_deg = 90.0f32;

        for tick in 0..120 {
            actor_pos[0] += 0.025;
            let phase = (tick as f32) * 0.12;
            let mut pose = SkeletonPose::from_rest(&skel);
            pose.local_rot[thigh_l] = quat_from_axis_angle([1.0, 0.0, 0.0], (phase.sin() * 35.0).to_radians());
            pose.local_rot[thigh_r] = quat_from_axis_angle([1.0, 0.0, 0.0], (-phase.sin() * 35.0).to_radians());
            let step = skel.pose_to_world_and_palette(&pose);
            surface.step(
                &skel,
                &step.0,
                &step.2,
                Some(measured),
                actor_pos,
                yaw_deg,
                1.0,
                [0.0, 0.0, 2.0],
                None,
                0.0,
                false,
                1.0 / 60.0,
            );
        }

        let phase = 119.0f32 * 0.12;
        let mut pose = SkeletonPose::from_rest(&skel);
        pose.local_rot[thigh_l] = quat_from_axis_angle([1.0, 0.0, 0.0], (phase.sin() * 35.0).to_radians());
        pose.local_rot[thigh_r] = quat_from_axis_angle([1.0, 0.0, 0.0], (-phase.sin() * 35.0).to_radians());
        let step = skel.pose_to_world_and_palette(&pose);
        let pelv_local = transform_point(&step.0[pelv_bi], [0.0; 3]);
        let pelv_world = actor_to_world(actor_pos, yaw_deg, 1.0, pelv_local);

        for v in &surface.cpu_vertices {
            assert!(v.pos.iter().all(|c| c.is_finite()), "non-finite actor-local cloth pos");
            let d_local = len3(sub3(v.pos, pelv_local));
            assert!(d_local < 0.55, "actor-local vertex stretched past 0.55m: d_local={d_local}");
            let pw = actor_to_world(actor_pos, yaw_deg, 1.0, v.pos);
            let d_world = len3(sub3(pw, pelv_world));
            assert!(d_world < 0.55, "world vertex drifted past 0.55m: d_world={d_world}");
        }
        for i in 0..surface.sim_count {
            if surface.sim_inv_mass[i] > 0.0 {
                let d_anchor = len3(sub3(surface.sim_pos[i], surface.sim_pos[surface.anchor_idx[i]]));
                let max_allowed = (surface.anchor_rest_dist[i] * 1.22).max(0.03);
                assert!(d_anchor <= max_allowed, "particle {i} stretched {d_anchor} > {max_allowed}");
            }
        }
        // Assert zero pelvis ellipsoid penetration in actor-local output
        let pelv_center = transform_point(&step.0[pelv_bi], [0.0, -0.005, (0.1226 - 0.0797) * 0.5]);
        for v in &surface.cpu_vertices[..mesh.vertices.len()] {
            let dp = sub3(v.pos, pelv_center);
            let q = ((dp[0] / (0.1614 + 0.007)).powi(2) + (dp[1] / 0.120).powi(2) + (dp[2] / ((0.1226 + 0.0797) * 0.5 + 0.008)).powi(2)).sqrt();
            assert!(q >= 0.99, "cloth penetrated pelvis ellipsoid: q={q}");
        }
    }

    #[test]
    fn per_vertex_xpbd_cloth_drapes_snugly_and_clears_moving_thigh() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.935, 0.0] },
                BoneDef { name: "Spine0".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine0".into()), rest_pos: [0.0, 0.27, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [-0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.L".into(), parent: Some("Calf.L".into()), rest_pos: [-0.014, -0.436, -0.012] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.109, 0.0, -0.003] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.011, -0.428, 0.029] },
                BoneDef { name: "Foot.R".into(), parent: Some("Calf.R".into()), rest_pos: [0.014, -0.436, -0.012] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        // Synthetic waist wrap: 16 cols around cylinder (radius 0.168 front/side, 0.105 back), 8 rows from y=0.98 down to y=0.63
        let cols = 16usize;
        let rows = 8usize;
        let pelv_bi = skel.bone_index("Pelvis").unwrap() as u16;
        let mut verts = Vec::new();
        for r in 0..rows {
            let fy = r as f32 / (rows - 1) as f32;
            let y = 0.98 - fy * 0.35;
            for c in 0..cols {
                let theta = (c as f32 / cols as f32) * std::f32::consts::TAU;
                let rx = 0.172;
                let rz = if theta.cos() >= 0.0 { 0.132 } else { 0.090 };
                let x = theta.sin() * rx;
                let z = theta.cos() * rz + 0.015;
                verts.push(GlbVertex {
                    pos: [x, y, z],
                    norm: norm3([x, 0.0, z]),
                    uv: [c as f32 / cols as f32, fy],
                    joints: [pelv_bi, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        let mut indices = Vec::new();
        for r in 0..(rows - 1) {
            for c in 0..cols {
                let c_next = (c + 1) % cols;
                let a = (r * cols + c) as u32;
                let b = (r * cols + c_next) as u32;
                let d = ((r + 1) * cols + c) as u32;
                let e = ((r + 1) * cols + c_next) as u32;
                indices.extend_from_slice(&[a, d, b, b, d, e]);
            }
        }
        let mesh = GlbMesh {
            vertices: verts,
            indices,
            morph_targets: Vec::new(),
            skin_joints: Vec::new(),
            parts: Vec::new(),
            skin_remapped: true,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: None,
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: None,
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        let cfg = ClothSimConfig {
            enabled: true,
            pin_mode: "waistband_y".to_string(),
            pin_threshold: 0.955,
            structural_compliance: 0.00001,
            shear_compliance: 0.0002,
            bend_compliance: 0.004,
            damping: 0.92,
            thickness_m: 0.0022,
            world_velocity_scale: 0.22,
            collider_groups: vec!["pelvis".into(), "thighs".into(), "calves".into()],
        };
        let mut surface = XpbdClothSurface::new(&mesh, &skel, &cfg, "base".to_string());
        let measured = MeasuredActorRegions {
            hip_half_width_m: 0.1614,
            hip_depth_front_m: 0.1226,
            hip_depth_back_m: 0.0797,
            thigh_radius_m: 0.0705,
            ..Default::default()
        };

        let mut pose = SkeletonPose::from_rest(&skel);
        let thigh_r = skel.bone_index("Thigh.R").unwrap();
        pose.local_rot[thigh_r] = quat_from_axis_angle([1.0, 0.0, 0.0], -70.0_f32.to_radians());

        for _ in 0..120 {
            let step = skel.pose_to_world_and_palette(&pose);
            surface.step(
                &skel,
                &step.0,
                &step.2,
                Some(measured),
                [0.0; 3],
                0.0,
                1.0,
                [0.0; 3],
                None,
                0.0,
                false,
                1.0 / 60.0,
            );
        }

        // Verify vertices stay finite, outer vertices are pushed clear of raised right thigh, and two-sided thickness created
        assert!(surface.cpu_vertices.len() > mesh.vertices.len(), "expected two-sided extruded shell + rim");
        assert!(surface.cpu_vertices.iter().all(|v| v.pos.iter().all(|c| c.is_finite())));
        let step = skel.pose_to_world_and_palette(&pose);
        let a = transform_point(&step.0[thigh_r], [0.015, -0.02, 0.030]);
        let calf_r = skel.bone_index("Calf.R").unwrap();
        let b = transform_point(&step.0[calf_r], [0.010, 0.02, 0.016]);
        let ab = sub3(b, a);
        let ab2 = dot3(ab, ab);
        let mut min_clearance = f32::INFINITY;
        for v in &surface.cpu_vertices[..mesh.vertices.len()] {
            if v.pos[1] < 0.94 && v.pos[0] < 0.0 {
                let t = (dot3(sub3(v.pos, a), ab) / ab2).clamp(0.0, 1.0);
                let cp = add3(a, mul3(ab, t));
                let rad = (0.0705 + 0.009) + ((0.0705 * 0.78 + 0.007) - (0.0705 + 0.009)) * t;
                min_clearance = min_clearance.min(len3(sub3(v.pos, cp)) - rad);
            }
        }
        assert!(min_clearance > -0.003, "cloth penetrated raised right thigh: {min_clearance}");
    }

    #[test]
    fn sprint_cloth_2400_ticks_zero_rss_growth_and_no_tutu_jitter() {
        fn read_vm_rss_kb() -> Option<usize> {
            use std::io::Read;
            let mut file = std::fs::File::open("/proc/self/status").ok()?;
            let mut buf = [0u8; 4096];
            let n = file.read(&mut buf).ok()?;
            let status = std::str::from_utf8(&buf[..n]).ok()?;
            for line in status.lines() {
                if let Some(rest) = line.strip_prefix("VmRSS:") {
                    return rest
                        .split_whitespace()
                        .next()
                        .and_then(|num| num.parse::<usize>().ok());
                }
            }
            None
        }
        let _ = read_vm_rss_kb();

        let skel = make_cloth_test_skeleton();
        let mesh = make_synthetic_slit_wrap_mesh(&skel);
        let orig_n = mesh.vertices.len();
        let min_rest_y = mesh.vertices.iter().map(|v| v.pos[1]).fold(f32::INFINITY, f32::min);
        let max_rest_y = mesh.vertices.iter().map(|v| v.pos[1]).fold(f32::NEG_INFINITY, f32::max);
        let hem_cutoff = min_rest_y + (max_rest_y - min_rest_y) * 0.25;
        let hem_indices: Vec<usize> = mesh
            .vertices
            .iter()
            .enumerate()
            .filter_map(|(i, v)| (v.pos[1] <= hem_cutoff).then_some(i))
            .collect();
        let free_indices: Vec<usize> = mesh
            .vertices
            .iter()
            .enumerate()
            .filter_map(|(i, v)| (v.pos[1] < 0.96).then_some(i))
            .collect();

        let cfg = ClothSimConfig {
            enabled: true,
            pin_mode: "waistband_y".to_string(),
            pin_threshold: 0.968,
            structural_compliance: 0.000002,
            shear_compliance: 0.00006,
            bend_compliance: 0.00045,
            damping: 0.84,
            thickness_m: 0.0022,
            world_velocity_scale: 0.20,
            collider_groups: vec!["pelvis".into(), "thighs".into(), "calves".into()],
        };
        let mut surface = XpbdClothSurface::new(&mesh, &skel, &cfg, "base".to_string());
        let measured = MeasuredActorRegions {
            hip_half_width_m: 0.1614,
            hip_depth_front_m: 0.1226,
            hip_depth_back_m: 0.0797,
            thigh_radius_m: 0.0705,
            ..Default::default()
        };

        let thigh_l = skel.bone_index("Thigh.L").unwrap();
        let thigh_r = skel.bone_index("Thigh.R").unwrap();
        let pelv_bi = skel.bone_index("Pelvis").unwrap();
        let dt = 1.0f32 / 60.0f32;
        let mut actor_pos = [0.0f32, 0.0, 0.0];

        let mut prev_pos: Vec<[f32; 3]> = vec![[0.0; 3]; orig_n];
        let mut prev_vel: Vec<[f32; 3]> = vec![[0.0; 3]; orig_n];
        let mut rss_300_kb = None;
        let mut caps_300 = (0usize, 0usize, 0usize);
        let mut max_hem_pelv_diff = f32::NEG_INFINITY;
        let mut dv_sum = 0.0f64;
        let mut dv_count = 0usize;
        let mut max_dv = 0.0f32;
        let mut max_pelv_dist = 0.0f32;

        for tick in 0..2400usize {
            let yaw_deg = ((tick as f32) * 0.35) % 360.0;
            let (sy, cy) = yaw_deg.to_radians().sin_cos();
            let speed = 5.2f32;
            actor_pos[0] += sy * speed * dt;
            actor_pos[2] += cy * speed * dt;

            let phase = (tick as f32) * 0.11;
            let mut pose = SkeletonPose::from_rest(&skel);
            pose.local_rot[thigh_l] = quat_from_axis_angle([1.0, 0.0, 0.0], (phase.sin() * 38.0).to_radians());
            pose.local_rot[thigh_r] = quat_from_axis_angle([1.0, 0.0, 0.0], (-phase.sin() * 38.0).to_radians());
            let step = skel.pose_to_world_and_palette(&pose);
            surface.step(
                &skel,
                &step.0,
                &step.2,
                Some(measured),
                actor_pos,
                yaw_deg,
                1.0,
                [0.0; 3],
                None,
                0.0,
                false,
                dt,
            );

            assert!(surface.cpu_vertices.iter().all(|v| v.pos.iter().all(|c| c.is_finite())));
            if tick == 300 {
                rss_300_kb = read_vm_rss_kb();
                caps_300 = (
                    surface.sim_pos.capacity(),
                    surface.cpu_vertices.capacity(),
                    surface.indices.capacity(),
                );
            }
            if tick > 300 {
                let pelv_local = [step.0[pelv_bi][12], step.0[pelv_bi][13], step.0[pelv_bi][14]];
                for &hi in &hem_indices {
                    max_hem_pelv_diff = max_hem_pelv_diff.max(surface.cpu_vertices[hi].pos[1] - pelv_local[1]);
                }
                for &fi in &free_indices {
                    let p = surface.cpu_vertices[fi].pos;
                    max_pelv_dist = max_pelv_dist.max(len3(sub3(p, pelv_local)));
                    let v = mul3(sub3(p, prev_pos[fi]), 1.0 / dt);
                    if tick > 302 {
                        let dv = len3(sub3(v, prev_vel[fi]));
                        dv_sum += dv as f64;
                        dv_count += 1;
                        max_dv = max_dv.max(dv);
                    }
                    prev_vel[fi] = v;
                }
            }
            for i in 0..orig_n {
                prev_pos[i] = surface.cpu_vertices[i].pos;
            }
        }

        let caps_2400 = (
            surface.sim_pos.capacity(),
            surface.cpu_vertices.capacity(),
            surface.indices.capacity(),
        );
        assert_eq!(caps_2400, caps_300, "cloth capacities grew during sprint loop");
        if let (Some(r300), Some(r2400)) = (rss_300_kb, read_vm_rss_kb()) {
            assert!(
                r2400 <= r300,
                "RSS grew during 2400-tick sprint cloth test: tick300={r300}kB tick2400={r2400}kB"
            );
        }
        assert!(
            max_hem_pelv_diff <= -0.12,
            "tutu blowout: hem rose to Pelvis_Y + {max_hem_pelv_diff:.3}m (must stay <= -0.12m)"
        );
        let mean_dv = (dv_sum / dv_count.max(1) as f64) as f32;
        assert!(mean_dv < 0.45, "excessive cloth velocity jitter: mean_dv={mean_dv:.3} m/s");
        assert!(max_dv < 2.5, "excessive single-frame snap: max_dv={max_dv:.3} m/s");
        assert!(max_pelv_dist < 0.55, "cloth stretched away from Pelvis: {max_pelv_dist:.3}m");
    }

    #[test]
    fn subrig_attachments_flutter_pendulum_and_shader_jiggle_stay_bounded() {
        use crate::skeleton::BoneSocket;
        let actor_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.96, 0.0] },
                BoneDef { name: "Spine0".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine0".into()), rest_pos: [0.0, 0.25, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.10, -0.02, 0.0] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.10, -0.02, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::from([
                ("back_mount".into(), BoneSocket { name: "back_mount".into(), parent_bone: "Chest".into(), local_pos: [0.0, 0.17, -0.125], local_euler_deg: [0.0, 0.0, 0.0] }),
                ("pelvis_mount".into(), BoneSocket { name: "pelvis_mount".into(), parent_bone: "Pelvis".into(), local_pos: [0.0, -0.062, 0.082], local_euler_deg: [0.0, 0.0, 0.0] }),
            ]),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let wing_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "WingMount".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "WingRoot.L".into(), parent: Some("WingMount".into()), rest_pos: [0.09, 0.0, 0.0] },
                BoneDef { name: "WingMid.L".into(), parent: Some("WingRoot.L".into()), rest_pos: [0.30, 0.12, -0.08] },
                BoneDef { name: "WingTip.L".into(), parent: Some("WingMid.L".into()), rest_pos: [0.38, 0.18, -0.04] },
                BoneDef { name: "WingRoot.R".into(), parent: Some("WingMount".into()), rest_pos: [-0.09, 0.0, 0.0] },
                BoneDef { name: "WingMid.R".into(), parent: Some("WingRoot.R".into()), rest_pos: [-0.30, 0.12, -0.08] },
                BoneDef { name: "WingTip.R".into(), parent: Some("WingMid.R".into()), rest_pos: [-0.38, 0.18, -0.04] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let pelvis_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "PelvisRoot".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Scrotum".into(), parent: Some("PelvisRoot".into()), rest_pos: [0.0, -0.026, 0.004] },
                BoneDef { name: "Anatomy.1".into(), parent: Some("PelvisRoot".into()), rest_pos: [0.0, -0.008, 0.020] },
                BoneDef { name: "Anatomy.2".into(), parent: Some("Anatomy.1".into()), rest_pos: [0.0, -0.020, 0.015] },
                BoneDef { name: "Anatomy.3".into(), parent: Some("Anatomy.2".into()), rest_pos: [0.0, -0.020, 0.012] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let rig = PhysicsRigDef {
            schema_version: 1,
            substeps: 2,
            thresholds: RigThresholds {
                flinch_impulse_ns: 10.0,
                stumble_impulse_ns: 20.0,
                knockdown_impulse_ns: 40.0,
                auto_recover_delay_s: 2.0,
            },
            impact_spring: ImpactSpringDef::default(),
            bodies: Vec::new(),
            joints: Vec::new(),
            non_colliding_pairs: Vec::new(),
        };
        let mut world = XpbdWorld::new([16.0, 8.0, 16.0], None, &rig);
        let ai = world.add_actor_rig("synth_actor", [0.0, 0.0, 0.0], 0.0, 1.0, false, 70.0, &actor_skel, &rig);
        let presets = SoftbodyPresetsDef {
            schema_version: 1,
            clothed_multipliers: ClothedMultipliers {
                amplitude_scale: 0.56,
                stiffness_scale: 1.52,
                damping_scale: 1.24,
            },
            regions: BTreeMap::new(),
            morph_scores: BTreeMap::new(),
            anatomy_chain: AnatomyChainSpec {
                spring_stiffness: 28.0,
                damping: 0.89,
                gravity_y: -9.6,
                buoyancy_acc: 11.5,
            },
            wings: WingChainSpec {
                spring_stiffness: 44.0,
                damping: 0.88,
                gravity_y: -1.6,
                flutter_hz: 1.6,
                flutter_amp_m: 0.018,
            },
            cloth: ClothLatticeSpec {
                spring_stiffness: 22.0,
                damping: 0.88,
                wet_damping: 0.78,
                gravity_y: -9.4,
                wet_gravity_y: -13.2,
                wind_gain: 1.35,
                weft_compliance: [0.25, 0.45, 0.70],
                substeps: 2,
            },
            hair: HairChainSpec::default(),
        };
        let morphs = BTreeMap::from([("female".into(), 1.0)]);
        let pose = SkeletonPose::from_rest(&actor_skel);
        let (mut wm, _, mut pal) = actor_skel.pose_to_world_and_palette(&pose);

        for tick in 0..90 {
            let t = tick as f32 / 60.0;
            world.actors[ai].actor_pos = [0.0, (t * 8.0).sin() * 0.04, t * 2.5];
            let ctx = ActorSoftbodyCtx {
                sex: Some("female"),
                body_morphs: &morphs,
                measured_regions: None,
                temperature_k: 309.65,
                wetness_ratio: 0.0,
                wearing_cloth: false,
                seat_y: None,
                time_s: t,
            };
            world.step_actor_softbody_and_cloth(ai, &actor_skel, &presets, &ctx, [0.4, 0.0, 0.0], 1.0 / 60.0, &mut wm, &mut pal);
            world.step_actor_attachment_subrig(ai, "back", "back_mount", Some("wings"), &actor_skel, &wing_skel, &presets, &ctx, [0.4, 0.0, 0.0], 1.0 / 60.0, &wm);
            let m_ctx = ActorSoftbodyCtx { sex: Some("male"), body_morphs: &BTreeMap::new(), ..ctx };
            world.step_actor_attachment_subrig(ai, "pelvis", "pelvis_mount", Some("pelvis_pendulum"), &actor_skel, &pelvis_skel, &presets, &m_ctx, [0.0; 3], 1.0 / 60.0, &wm);
        }

        let (c_j, p_j) = world.actors[ai].shader_jiggle_debug;
        assert!(c_j.iter().all(|v| v.is_finite()) && len3(c_j) > 1e-4 && len3(c_j) <= 0.03);
        assert!(p_j.iter().all(|v| v.is_finite()) && len3(p_j) > 1e-4 && len3(p_j) <= 0.03);
        assert!(pal[126][3] > 0.8 && pal[126][7] > 0.5);

        let w_att = &world.actors[ai].attachment_states["back"];
        assert_eq!(w_att.palette.len(), 7);
        assert!(w_att.palette[2].iter().all(|v| v.is_finite()));
        assert!((w_att.palette[2][13]).abs() > 1e-4, "expected active wing flutter");

        let p_att = &world.actors[ai].attachment_states["pelvis"];
        assert_eq!(p_att.palette.len(), 5);
        assert!(p_att.palette[2].iter().all(|v| v.is_finite()));
    }

    #[test]
    fn pelvis_pendulum_motion_is_subtle_and_bounded_during_sprint_and_turns() {
        let actor_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.97, 0.02] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.095, -0.01, -0.01] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.095, -0.01, -0.01] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::from([(
                "pelvis_mount".into(),
                crate::skeleton::BoneSocket {
                    name: "pelvis_mount".into(),
                    parent_bone: "Pelvis".into(),
                    local_pos: [0.0, -0.062, 0.082],
                    local_euler_deg: [0.0, 0.0, 0.0],
                },
            )]),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let pelvis_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "PelvisRoot".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Scrotum".into(), parent: Some("PelvisRoot".into()), rest_pos: [0.0, -0.026, 0.004] },
                BoneDef { name: "Anatomy.1".into(), parent: Some("PelvisRoot".into()), rest_pos: [0.0, -0.008, 0.020] },
                BoneDef { name: "Anatomy.2".into(), parent: Some("Anatomy.1".into()), rest_pos: [0.0, -0.020, 0.015] },
                BoneDef { name: "Anatomy.3".into(), parent: Some("Anatomy.2".into()), rest_pos: [0.0, -0.020, 0.012] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let rig = PhysicsRigDef {
            schema_version: 1,
            substeps: 2,
            thresholds: RigThresholds {
                flinch_impulse_ns: 10.0,
                stumble_impulse_ns: 20.0,
                knockdown_impulse_ns: 40.0,
                auto_recover_delay_s: 2.0,
            },
            impact_spring: ImpactSpringDef::default(),
            bodies: Vec::new(),
            joints: Vec::new(),
            non_colliding_pairs: Vec::new(),
        };
        let mut world = XpbdWorld::new([32.0, 8.0, 32.0], None, &rig);
        let ai = world.add_actor_rig("synth_male", [0.0, 0.0, 0.0], 0.0, 1.0, false, 75.0, &actor_skel, &rig);
        let presets = SoftbodyPresetsDef {
            schema_version: 1,
            clothed_multipliers: ClothedMultipliers {
                amplitude_scale: 0.56,
                stiffness_scale: 1.52,
                damping_scale: 1.24,
            },
            regions: BTreeMap::from([(
                "scrotum".into(),
                RegionPresetPair {
                    small: RegionSpringSpec {
                        stiffness_lin: [115.0, 95.0, 115.0],
                        stiffness_quad: [2050.0, 1850.0, 2050.0],
                        damping: 6.2,
                        gravity_sag: 0.14,
                        min_offset_m: Some([0.012, 0.014, 0.012]),
                        max_offset_m: [0.012, 0.012, 0.012],
                        collider_radius_m: 0.045,
                        squish_gain: 2.6,
                    },
                    large: RegionSpringSpec {
                        stiffness_lin: [85.0, 70.0, 85.0],
                        stiffness_quad: [1750.0, 1600.0, 1750.0],
                        damping: 5.4,
                        gravity_sag: 0.18,
                        min_offset_m: Some([0.015, 0.018, 0.015]),
                        max_offset_m: [0.015, 0.015, 0.015],
                        collider_radius_m: 0.052,
                        squish_gain: 3.2,
                    },
                },
            )]),
            morph_scores: BTreeMap::new(),
            anatomy_chain: AnatomyChainSpec {
                spring_stiffness: 75.0,
                damping: 0.91,
                gravity_y: -0.95,
                buoyancy_acc: 3.5,
            },
            wings: WingChainSpec {
                spring_stiffness: 44.0,
                damping: 0.88,
                gravity_y: -1.6,
                flutter_hz: 1.6,
                flutter_amp_m: 0.018,
            },
            cloth: ClothLatticeSpec {
                spring_stiffness: 22.0,
                damping: 0.88,
                wet_damping: 0.78,
                gravity_y: -9.4,
                wet_gravity_y: -13.2,
                wind_gain: 1.35,
                weft_compliance: [0.25, 0.45, 0.70],
                substeps: 2,
            },
            hair: HairChainSpec::default(),
        };

        let morphs = BTreeMap::new();
        let pose = SkeletonPose::from_rest(&actor_skel);
        let (wm, _, _) = actor_skel.pose_to_world_and_palette(&pose);
        let ident = mat4_identity();
        let max_pal_delta = |pal: &[Mat4]| -> f32 {
            pal.iter()
                .flat_map(|m| m.iter().zip(ident.iter()))
                .map(|(a, b)| (a - b).abs())
                .fold(0.0f32, f32::max)
        };

        // Phase A: standing still for 60 ticks settles gently (0.02 < delta < 0.24)
        for tick in 0..60 {
            let ctx = ActorSoftbodyCtx {
                sex: Some("male"),
                body_morphs: &morphs,
                measured_regions: None,
                temperature_k: 309.65,
                wetness_ratio: 0.0,
                wearing_cloth: false,
                seat_y: None,
                time_s: tick as f32 / 60.0,
            };
            world.step_actor_attachment_subrig(ai, "pelvis", "pelvis_mount", Some("pelvis_pendulum"), &actor_skel, &pelvis_skel, &presets, &ctx, [0.0; 3], 1.0 / 60.0, &wm);
        }
        let rest_delta = max_pal_delta(&world.actors[ai].attachment_states["pelvis"].palette);
        assert!(rest_delta > 0.02 && rest_delta < 0.24, "rest pelvis_pendulum outside gentle range: {rest_delta}");

        // Phase B: steady forward jog + 180 deg rapid yaw turns stays lively and bounded (not pinned to stop)
        let mut peak_sprint_delta = 0.0f32;
        let mut min_tip_y = f32::INFINITY;
        let mut max_tip_y = f32::NEG_INFINITY;
        for tick in 0..120 {
            let t = tick as f32 / 60.0;
            world.actors[ai].actor_pos[2] += 4.5 / 60.0;
            world.actors[ai].actor_pos[1] = (t * 14.0).sin() * 0.045;
            world.actors[ai].actor_yaw_deg = if (tick / 20) % 2 == 1 { 180.0 } else { 0.0 };
            let ctx = ActorSoftbodyCtx {
                sex: Some("male"),
                body_morphs: &morphs,
                measured_regions: None,
                temperature_k: 309.65,
                wetness_ratio: 0.0,
                wearing_cloth: false,
                seat_y: None,
                time_s: 1.0 + t,
            };
            world.step_actor_attachment_subrig(ai, "pelvis", "pelvis_mount", Some("pelvis_pendulum"), &actor_skel, &pelvis_skel, &presets, &ctx, [0.0; 3], 1.0 / 60.0, &wm);
            let p_att = &world.actors[ai].attachment_states["pelvis"];
            assert!(p_att.palette.iter().flatten().all(|v| v.is_finite()), "non-finite pelvis palette");
            peak_sprint_delta = peak_sprint_delta.max(max_pal_delta(&p_att.palette));
            if (2..20).contains(&tick) {
                let tip_loc = transform_point(&p_att.palette[4], pelvis_skel.rest_world_pos[4]);
                min_tip_y = min_tip_y.min(tip_loc[1]);
                max_tip_y = max_tip_y.max(tip_loc[1]);
            }
        }
        assert!(max_tip_y - min_tip_y > 0.004, "pelvis_pendulum frozen against stop during jog: dy={}", max_tip_y - min_tip_y);
        assert!(peak_sprint_delta > 0.08, "pelvis_pendulum too stiff: {peak_sprint_delta}");
        assert!(peak_sprint_delta < 0.85, "pelvis_pendulum flung wildly: {peak_sprint_delta}");
    }

    #[test]
    fn test_socket_pinned_hair_cloth_head_mount() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.93, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.29, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.32, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.11, 0.01] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Chest".into()), rest_pos: [0.13, 0.23, -0.05] },
                BoneDef { name: "Forearm.L".into(), parent: Some("UpperArm.L".into()), rest_pos: [0.28, 0.0, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Chest".into()), rest_pos: [-0.13, 0.23, -0.05] },
                BoneDef { name: "Forearm.R".into(), parent: Some("UpperArm.R".into()), rest_pos: [-0.28, 0.0, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::from([(
                "head_mount".to_string(),
                crate::skeleton::BoneSocket {
                    name: "head_mount".to_string(),
                    parent_bone: "Head".to_string(),
                    local_pos: [0.0, 0.08, 0.0],
                    local_euler_deg: [0.0, 0.0, 0.0],
                },
            )]),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();
        let neck_bi = skel.bone_index("Neck").expect("Neck");
        let head_bi = skel.bone_index("Head").expect("Head");

        // Build synthetic two-zone head_mount hair mesh:
        // rows 0..2 (y in [-0.07, +0.06]): pinned crown cap; rows 3..7 (y down to -0.38): draping back curtain & locks
        let cols = 7usize;
        let rows = 8usize;
        let mut verts = Vec::new();
        for r in 0..rows {
            let fy = r as f32 / (rows - 1) as f32;
            let y = 0.06 - fy * 0.44;
            let z_rad = if r <= 2 { -0.105 } else { -0.125 - (fy - 0.3) * 0.04 };
            for c in 0..cols {
                let u = (c as f32 / (cols - 1) as f32) * 2.0 - 1.0;
                let x = u * 0.10;
                verts.push(GlbVertex {
                    pos: [x, y, z_rad],
                    norm: [0.0, 0.0, -1.0],
                    uv: [u * 0.5 + 0.5, fy],
                    joints: [0, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                    ..Default::default()
                });
            }
        }
        let mut indices = Vec::new();
        for r in 0..(rows - 1) {
            for c in 0..(cols - 1) {
                let a = (r * cols + c) as u32;
                let b = (r * cols + c + 1) as u32;
                let d = ((r + 1) * cols + c) as u32;
                let e = ((r + 1) * cols + c + 1) as u32;
                indices.extend_from_slice(&[a, d, b, b, d, e]);
            }
        }
        let cfg = ClothSimConfig {
            enabled: true,
            pin_mode: "socket_y".to_string(),
            pin_threshold: -0.080,
            structural_compliance: 0.00001,
            shear_compliance: 0.00008,
            bend_compliance: 0.0018,
            damping: 0.91,
            thickness_m: 0.0,
            world_velocity_scale: 0.25,
            collider_groups: vec!["head".into(), "neck".into(), "chest".into(), "arms".into()],
        };
        let mesh = GlbMesh {
            vertices: verts.clone(),
            indices,
            morph_targets: Vec::new(),
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: false,
            attach_socket: Some("head_mount".into()),
            physics_mode: None,
            use_skin_pigment: Some(false),
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: Some(cfg.clone()),
            cloth_pin_mask: None,
            local_skeleton: None,
        };
        let mut cloth = XpbdClothSurface::new(&mesh, &skel, &cfg, "hair_test".to_string());
        let (n_pin, n_free) = cloth.pinned_and_free_counts();
        assert!(n_pin >= cols * 2 && n_free >= cols * 4, "pin={n_pin} free={n_free}");

        // Also verify per-vertex cloth_pin_mask overrides Y-threshold when present
        let mut custom_mask = vec![false; verts.len()];
        custom_mask[verts.len() - 1] = true; // explicitly pin lowest bottom-right tip!
        let mut masked_mesh = mesh.clone();
        masked_mesh.cloth_pin_mask = Some(custom_mask);
        let masked_cloth = XpbdClothSurface::new(&masked_mesh, &skel, &cfg, "hair_masked".to_string());
        assert_eq!(masked_cloth.pinned_and_free_counts(), (1, verts.len() - 1));

        let mut pose = SkeletonPose::from_rest(&skel);
        let actor_pos = [2.0, 0.0, -1.5];
        let mut max_pin_err = 0.0f32;
        let mut min_free_sway = 0.0f32;
        for tick in 0..180 {
            let t = tick as f32 / 60.0;
            let yaw = (t * 4.5).sin() * 0.61; // +-35 deg head turn
            let pitch = (t * 2.2).cos() * 0.26; // +-15 deg nod
            pose.local_rot[head_bi] = quat_normalize(quat_mul(
                quat_from_axis_angle([0.0, 1.0, 0.0], yaw),
                quat_from_axis_angle([1.0, 0.0, 0.0], pitch),
            ));
            let (wm, _, pal) = skel.pose_to_world_and_palette(&pose);
            cloth.step(
                &skel,
                &wm,
                &pal,
                None,
                actor_pos,
                15.0,
                1.0,
                [0.2, 0.0, 0.3],
                None,
                0.0,
                false,
                1.0 / 60.0,
            );
            let sock_m = skel.socket_world_matrix(&wm, "head_mount").expect("head_mount");
            let neck_p = transform_point(&wm[neck_bi], [0.0; 3]);
            for (vi, v) in verts.iter().enumerate() {
                let p_out = cloth.cpu_vertices[vi].pos;
                assert!(p_out.iter().all(|c| c.is_finite()), "non-finite vert {vi} tick {tick}");
                let p_att = transform_point(&sock_m, v.pos);
                let dist = len3(sub3(p_out, p_att));
                if v.pos[1] >= -0.080 {
                    max_pin_err = max_pin_err.max(dist);
                } else {
                    if tick > 15 {
                        min_free_sway = min_free_sway.max(dist);
                        assert!(dist < 0.60, "free tip exploded: {dist}");
                    }
                    let d_neck = len3(sub3(p_out, neck_p));
                    assert!(d_neck >= 0.045, "penetrated neck capsule: {d_neck}");
                }
            }
        }
        assert!(max_pin_err < 1e-4, "pinned crown drifted: {max_pin_err}");
        assert!(min_free_sway > 0.005, "free hair tips barely moved: {min_free_sway}");
    }

    #[test]
    fn test_hybrid_skinned_bikini_cord_xpbd_lock_swing_and_collision() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.93, 0.0] },
                BoneDef { name: "Spine0".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.12, 0.0] },
                BoneDef { name: "Thigh.L".into(), parent: Some("Pelvis".into()), rest_pos: [0.09, -0.06, 0.0] },
                BoneDef { name: "Calf.L".into(), parent: Some("Thigh.L".into()), rest_pos: [0.0, -0.40, 0.0] },
                BoneDef { name: "Thigh.R".into(), parent: Some("Pelvis".into()), rest_pos: [-0.09, -0.06, 0.0] },
                BoneDef { name: "Calf.R".into(), parent: Some("Thigh.R".into()), rest_pos: [0.0, -0.40, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();
        let pelv_bi = skel.bone_index("Pelvis").unwrap();
        let pelv_j = pelv_bi as u16;

        let mut verts = Vec::new();
        let mut idx = Vec::new();
        let mut pin_mask = Vec::new();

        // Pinned shell patch (16 verts around pelvis)
        for j in 0..4 {
            for i in 0..4 {
                let x = -0.06 + (i as f32) * 0.04;
                let y = 0.92 + (j as f32) * 0.03;
                verts.push(GlbVertex {
                    pos: [x, y, 0.12],
                    norm: [0.0, 0.0, 1.0],
                    tangent: [1.0, 0.0, 0.0, 1.0],
                    uv: [0.5, 0.5],
                    joints: [pelv_j, 0, 0, 0],
                    weights: [1.0, 0.0, 0.0, 0.0],
                });
                pin_mask.push(true);
            }
        }
        for j in 0..3 {
            for i in 0..3 {
                let a = (j * 4 + i) as u32;
                let b = a + 1;
                let c = a + 4;
                let d = c + 1;
                idx.extend_from_slice(&[a, b, c, b, d, c]);
            }
        }

        // Two 5.2cm 6-sided beveled hip cord tails at +/-0.17m (Ring 0 pinned, Rings 1..6 free)
        for sign in [-1.0f32, 1.0f32] {
            let base_v = verts.len() as u32;
            let rings = 7usize;
            let segs = 6usize;
            let rad = 0.00125f32;
            for r in 0..rings {
                let frac = r as f32 / (rings - 1) as f32;
                let y = 1.02 - frac * 0.052;
                let x0 = sign * (0.168 + 0.008 * frac);
                let z0 = 0.015f32;
                for s in 0..segs {
                    let ang = std::f32::consts::TAU * (s as f32) / (segs as f32);
                    let nx = ang.cos();
                    let nz = ang.sin();
                    verts.push(GlbVertex {
                        pos: [x0 + nx * rad, y, z0 + nz * rad],
                        norm: [nx, 0.0, nz],
                        tangent: [1.0, 0.0, 0.0, 1.0],
                        uv: [0.02, 0.02],
                        joints: [pelv_j, 0, 0, 0],
                        weights: [1.0, 0.0, 0.0, 0.0],
                    });
                    pin_mask.push(r == 0);
                }
            }
            for r in 0..(rings - 1) {
                for s in 0..segs {
                    let sn = (s + 1) % segs;
                    let a = base_v + (r * segs + s) as u32;
                    let b = base_v + (r * segs + sn) as u32;
                    let c = base_v + ((r + 1) * segs + s) as u32;
                    let d = base_v + ((r + 1) * segs + sn) as u32;
                    idx.extend_from_slice(&[a, c, b, b, c, d]);
                }
            }
        }

        let cfg = ClothSimConfig {
            enabled: true,
            pin_mode: "bone_weight".to_string(),
            pin_threshold: 0.99,
            structural_compliance: 0.000001,
            shear_compliance: 0.00002,
            bend_compliance: 0.0008,
            damping: 0.88,
            world_velocity_scale: 0.35,
            thickness_m: 0.0,
            collider_groups: vec!["pelvis".into(), "thighs".into()],
        };
        let mesh = GlbMesh {
            vertices: verts,
            indices: idx,
            morph_targets: Vec::new(),
            parts: Vec::new(),
            skin_joints: Vec::new(),
            skin_remapped: true,
            attach_socket: None,
            physics_mode: None,
            use_skin_pigment: Some(false),
            base_color_factor: None,
            metallic_factor: None,
            roughness_factor: None,
            cloth_sim: Some(cfg.clone()),
            cloth_pin_mask: Some(pin_mask),
            local_skeleton: None,
        };
        let mut surf = XpbdClothSurface::new(&mesh, &skel, &cfg, "hybrid_bikini_cords".into());
        let (n_pin, n_free) = surf.pinned_and_free_counts();
        assert!(n_pin >= 16 + 12 && n_free >= 60);

        let mut pose = SkeletonPose::from_rest(&skel);
        let mut max_pin_err = 0.0f32;
        let mut max_free_disp = 0.0f32;
        for tick in 0..60 {
            let t = tick as f32 / 60.0;
            let hip_yaw = (t * 5.0).sin() * 0.25;
            pose.local_rot[pelv_bi] = quat_from_axis_angle([0.0, 1.0, 0.0], hip_yaw);
            let actor_pos = [(t * 3.0).sin() * 0.15, 0.0, 0.0];
            let (wm, _, pal) = skel.pose_to_world_and_palette(&pose);
            surf.step(
                &skel,
                &wm,
                &pal,
                None,
                actor_pos,
                0.0,
                1.0,
                [1.8, 0.0, 0.5],
                None,
                0.0,
                false,
                1.0 / 60.0,
            );
            let (pin_e, free_d) = surf.skin_lock_and_free_swing(&pal);
            max_pin_err = max_pin_err.max(pin_e);
            max_free_disp = max_free_disp.max(free_d);
            // Verify zero penetration into Pelvis ellipsoid
            let pelv_c = transform_point(&wm[pelv_bi], [0.0, -0.005, 0.0213]);
            for oi in 0..surf.orig_vert_count {
                let p = surf.cpu_vertices[oi].pos;
                assert!(p.iter().all(|c| c.is_finite()));
                let qx = (p[0] - pelv_c[0]) / (0.1614 + 0.0025);
                let qy = (p[1] - pelv_c[1]) / 0.120;
                let qz = (p[2] - pelv_c[2]) / 0.1043;
                let si = surf.orig_to_sim[oi];
                if surf.sim_inv_mass[si] > 0.0 {
                    // Check free cord vertices never penetrate deep into pelvis ellipsoid
                    let r2 = qx * qx + qy * qy + qz * qz;
                    assert!(r2 > 0.90, "cord penetrated pelvis ellipsoid: r2={r2}");
                }
            }
        }
        assert!(max_pin_err < 0.0005, "pinned shell drifted: {max_pin_err}");
        assert!(max_free_disp > 0.005, "free cord tails barely swung: {max_free_disp}");
    }

    #[test]
    fn test_head_mount_hair_subrig_rest_identity_and_collision() {
        let actor_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.93, 0.0] },
                BoneDef { name: "Spine1".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.22, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine1".into()), rest_pos: [0.0, 0.14, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.22, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.11, 0.01] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Chest".into()), rest_pos: [0.18, 0.16, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Chest".into()), rest_pos: [-0.18, 0.16, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::from([(
                "head_mount".to_string(),
                crate::skeleton::BoneSocket {
                    name: "head_mount".to_string(),
                    parent_bone: "Head".to_string(),
                    local_pos: [0.0, 0.08, 0.0],
                    local_euler_deg: [0.0, 0.0, 0.0],
                },
            )]),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        // Blender-style rotated sub-rig bones: child translations point along local +Y
        // while rest_rotations aim the chains downward (-Y in socket space)
        let rot_down = quat_normalize(quat_from_axis_angle([1.0, 0.0, 0.0], std::f32::consts::PI));
        let hair_sub_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "HairRoot".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "HairFront.L.1".into(), parent: Some("HairRoot".into()), rest_pos: [0.08, -0.09, 0.08] },
                BoneDef { name: "HairFront.L.2".into(), parent: Some("HairFront.L.1".into()), rest_pos: [0.0, 0.16, 0.0] },
                BoneDef { name: "HairFront.R.1".into(), parent: Some("HairRoot".into()), rest_pos: [-0.08, -0.09, 0.08] },
                BoneDef { name: "HairFront.R.2".into(), parent: Some("HairFront.R.1".into()), rest_pos: [0.0, 0.16, 0.0] },
                BoneDef { name: "HairBack.1".into(), parent: Some("HairRoot".into()), rest_pos: [0.0, -0.08, -0.10] },
                BoneDef { name: "HairBack.2".into(), parent: Some("HairBack.1".into()), rest_pos: [0.0, 0.16, 0.0] },
                BoneDef { name: "HairBack.3".into(), parent: Some("HairBack.2".into()), rest_pos: [0.0, 0.18, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::from([
                ("HairFront.L.1".into(), rot_down),
                ("HairFront.R.1".into(), rot_down),
                ("HairBack.1".into(), rot_down),
            ]),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let rig = PhysicsRigDef {
            schema_version: 1,
            substeps: 2,
            thresholds: RigThresholds {
                flinch_impulse_ns: 10.0,
                stumble_impulse_ns: 20.0,
                knockdown_impulse_ns: 40.0,
                auto_recover_delay_s: 2.0,
            },
            impact_spring: ImpactSpringDef::default(),
            bodies: Vec::new(),
            joints: Vec::new(),
            non_colliding_pairs: Vec::new(),
        };
        let mut world = XpbdWorld::new([16.0, 8.0, 16.0], None, &rig);
        let ai = world.add_actor_rig("hair_test", [0.0, 0.0, 0.0], 0.0, 1.0, false, 70.0, &actor_skel, &rig);
        let presets = SoftbodyPresetsDef {
            schema_version: 1,
            clothed_multipliers: ClothedMultipliers {
                amplitude_scale: 0.56,
                stiffness_scale: 1.52,
                damping_scale: 1.24,
            },
            regions: BTreeMap::new(),
            morph_scores: BTreeMap::new(),
            anatomy_chain: AnatomyChainSpec {
                spring_stiffness: 28.0,
                damping: 0.89,
                gravity_y: -9.6,
                buoyancy_acc: 11.5,
            },
            wings: WingChainSpec {
                spring_stiffness: 44.0,
                damping: 0.88,
                gravity_y: -1.6,
                flutter_hz: 1.6,
                flutter_amp_m: 0.018,
            },
            cloth: ClothLatticeSpec {
                spring_stiffness: 22.0,
                damping: 0.88,
                wet_damping: 0.78,
                gravity_y: -9.4,
                wet_gravity_y: -13.2,
                wind_gain: 1.35,
                weft_compliance: [0.25, 0.45, 0.70],
                substeps: 2,
            },
            hair: HairChainSpec::default(),
        };
        let morphs = BTreeMap::from([("female".to_string(), 1.0)]);
        let mut pose = SkeletonPose::from_rest(&actor_skel);
        let head_bi = actor_skel.bone_index("Head").unwrap();
        let (wm_rest, _, _) = actor_skel.pose_to_world_and_palette(&pose);

        // Step 1 frame at rest with 0 wind -> palette must stay near identity (zero 180-deg flip)
        let ctx0 = ActorSoftbodyCtx {
            sex: Some("female"),
            body_morphs: &morphs,
            measured_regions: None,
            temperature_k: 309.65,
            wetness_ratio: 0.0,
            wearing_cloth: false,
            seat_y: None,
            time_s: 0.0,
        };
        world.step_actor_attachment_subrig(
            ai, "hair", "head_mount", Some("hair_chain"),
            &actor_skel, &hair_sub_skel, &presets, &ctx0, [0.0; 3], 1.0 / 60.0, &wm_rest,
        );
        let ident = mat4_identity();
        let max_mat_err = |mats: &[Mat4]| -> f32 {
            mats.iter().flat_map(|m| m.iter().zip(ident.iter()).map(|(a, b)| (a - b).abs())).fold(0.0f32, f32::max)
        };
        let att0 = &world.actors[ai].attachment_states["hair"];
        let rest_err = max_mat_err(&att0.palette);
        assert!(rest_err < 0.08, "Blender-rotated subrig flipped at rest: rest_err={rest_err}");
        let root_err = max_mat_err(&att0.palette[0..1]);
        assert!(root_err < 1e-5, "HairRoot did not stay locked at identity: {root_err}");

        // Step 120 frames with head yaw + strong forward wind blowing hair back against head/neck/chest colliders
        let chest_col_center = transform_point(&wm_rest[actor_skel.bone_index("Chest").unwrap()], [0.0, 0.08, 0.025]);
        let neck_col_center = transform_point(&wm_rest[actor_skel.bone_index("Neck").unwrap()], [0.0, 0.02, 0.005]);
        for tick in 0..120 {
            let t = (tick + 1) as f32 / 60.0;
            pose.local_rot[head_bi] = quat_from_axis_angle([0.0, 1.0, 0.0], (t * 4.0).sin() * 0.25);
            let (wm, _, _) = actor_skel.pose_to_world_and_palette(&pose);
            let ctx = ActorSoftbodyCtx { time_s: t, ..ctx0 };
            world.step_actor_attachment_subrig(
                ai, "hair", "head_mount", Some("hair_chain"),
                &actor_skel, &hair_sub_skel, &presets, &ctx, [0.4, 0.0, 1.8], 1.0 / 60.0, &wm,
            );
            let att = &world.actors[ai].attachment_states["hair"];
            assert!(att.palette.iter().flatten().all(|v| v.is_finite()), "non-finite hair subrig palette");
            assert!(max_mat_err(&att.palette[0..1]) < 1e-5, "HairRoot unlocked during motion");
        }
        // Back chain nodes (index 2) must stay outside neck & chest collision spheres despite forward wind
        let back_chain = &world.actors[ai].attachment_states["hair"].chains[2];
        for &p in &back_chain.pos[1..] {
            assert!(len3(sub3(p, neck_col_center)) >= 0.055, "HairBack penetrated Neck sphere");
            assert!(len3(sub3(p, chest_col_center)) >= 0.106, "HairBack penetrated Chest sphere");
        }
    }

    #[test]
    fn test_hair_subrig_local_tip_flow_idle_and_impulse() {
        let actor_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.93, 0.0] },
                BoneDef { name: "Spine1".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.22, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Spine1".into()), rest_pos: [0.0, 0.14, 0.0] },
                BoneDef { name: "Clavicle.L".into(), parent: Some("Chest".into()), rest_pos: [0.06, 0.14, 0.0] },
                BoneDef { name: "UpperArm.L".into(), parent: Some("Clavicle.L".into()), rest_pos: [0.12, 0.02, 0.0] },
                BoneDef { name: "Clavicle.R".into(), parent: Some("Chest".into()), rest_pos: [-0.06, 0.14, 0.0] },
                BoneDef { name: "UpperArm.R".into(), parent: Some("Clavicle.R".into()), rest_pos: [-0.12, 0.02, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.22, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.11, 0.01] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::from([(
                "head_mount".to_string(),
                crate::skeleton::BoneSocket {
                    name: "head_mount".to_string(),
                    parent_bone: "Head".to_string(),
                    local_pos: [0.0, 0.08, 0.0],
                    local_euler_deg: [0.0, 0.0, 0.0],
                },
            )]),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let rot_down = quat_normalize(quat_from_axis_angle([1.0, 0.0, 0.0], std::f32::consts::PI));
        let hair_sub_skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "HairRoot".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "HairBack.1".into(), parent: Some("HairRoot".into()), rest_pos: [0.0, -0.06, -0.08] },
                BoneDef { name: "HairBack.2".into(), parent: Some("HairBack.1".into()), rest_pos: [0.0, 0.10, 0.0] },
                BoneDef { name: "HairBack.3".into(), parent: Some("HairBack.2".into()), rest_pos: [0.0, 0.10, 0.0] },
                BoneDef { name: "HairBack.4".into(), parent: Some("HairBack.3".into()), rest_pos: [0.0, 0.10, 0.0] },
                BoneDef { name: "HairFront.L.1".into(), parent: Some("HairRoot".into()), rest_pos: [0.075, -0.055, 0.025] },
                BoneDef { name: "HairFront.L.2".into(), parent: Some("HairFront.L.1".into()), rest_pos: [0.0, 0.08, 0.0] },
                BoneDef { name: "HairFront.L.3".into(), parent: Some("HairFront.L.2".into()), rest_pos: [0.0, 0.08, 0.0] },
                BoneDef { name: "HairFront.R.1".into(), parent: Some("HairRoot".into()), rest_pos: [-0.075, -0.055, 0.025] },
                BoneDef { name: "HairFront.R.2".into(), parent: Some("HairFront.R.1".into()), rest_pos: [0.0, 0.08, 0.0] },
                BoneDef { name: "HairFront.R.3".into(), parent: Some("HairFront.R.2".into()), rest_pos: [0.0, 0.08, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::from([
                ("HairBack.1".into(), rot_down),
                ("HairFront.L.1".into(), rot_down),
                ("HairFront.R.1".into(), rot_down),
            ]),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();

        let rig = PhysicsRigDef {
            schema_version: 1,
            substeps: 2,
            thresholds: RigThresholds {
                flinch_impulse_ns: 10.0,
                stumble_impulse_ns: 20.0,
                knockdown_impulse_ns: 40.0,
                auto_recover_delay_s: 2.0,
            },
            impact_spring: ImpactSpringDef::default(),
            bodies: Vec::new(),
            joints: Vec::new(),
            non_colliding_pairs: Vec::new(),
        };
        let mut world = XpbdWorld::new([16.0, 8.0, 16.0], None, &rig);
        let ai = world.add_actor_rig("hair_flow", [0.0, 0.0, 0.0], 0.0, 1.0, false, 65.0, &actor_skel, &rig);
        let presets = SoftbodyPresetsDef {
            schema_version: 1,
            clothed_multipliers: ClothedMultipliers {
                amplitude_scale: 0.56,
                stiffness_scale: 1.52,
                damping_scale: 1.24,
            },
            regions: BTreeMap::new(),
            morph_scores: BTreeMap::new(),
            anatomy_chain: AnatomyChainSpec {
                spring_stiffness: 28.0,
                damping: 0.89,
                gravity_y: -9.6,
                buoyancy_acc: 11.5,
            },
            wings: WingChainSpec {
                spring_stiffness: 44.0,
                damping: 0.88,
                gravity_y: -1.6,
                flutter_hz: 1.6,
                flutter_amp_m: 0.018,
            },
            cloth: ClothLatticeSpec {
                spring_stiffness: 22.0,
                damping: 0.88,
                wet_damping: 0.78,
                gravity_y: -9.4,
                wet_gravity_y: -13.2,
                wind_gain: 1.35,
                weft_compliance: [0.25, 0.45, 0.70],
                substeps: 2,
            },
            hair: HairChainSpec::default(),
        };
        let morphs = BTreeMap::from([("female".to_string(), 1.0)]);
        let ctx0 = ActorSoftbodyCtx {
            sex: Some("female"),
            body_morphs: &morphs,
            measured_regions: None,
            temperature_k: 309.65,
            wetness_ratio: 0.0,
            wearing_cloth: false,
            seat_y: None,
            time_s: 0.0,
        };
        let tip_samples = [
            (hair_sub_skel.bone_index("HairBack.4").unwrap(), [0.0, -0.45, -0.14]),
            (hair_sub_skel.bone_index("HairFront.L.3").unwrap(), [0.074, -0.28, 0.03]),
            (hair_sub_skel.bone_index("HairFront.R.3").unwrap(), [-0.074, -0.28, 0.03]),
        ];
        let mut pose = SkeletonPose::from_rest(&actor_skel);
        let head_bi = actor_skel.bone_index("Head").unwrap();
        let chest_bi = actor_skel.bone_index("Chest").unwrap();
        let ident = mat4_identity();
        let mut idle_min = [[f32::MAX; 3]; 3];
        let mut idle_max = [[f32::MIN; 3]; 3];

        // Phase 1: Calm idle_breathe + 0 external wind (ambient sanctuary breeze + subtle chest breath)
        for tick in 0..180 {
            let t = (tick + 1) as f32 / 60.0;
            pose.local_rot[chest_bi] = quat_from_axis_angle([1.0, 0.0, 0.0], (t * 1.4).sin() * 0.025);
            let (wm, _, _) = actor_skel.pose_to_world_and_palette(&pose);
            let ctx = ActorSoftbodyCtx { time_s: t, ..ctx0 };
            world.step_actor_attachment_subrig(
                ai, "hair", "head_mount", Some("hair_chain"),
                &actor_skel, &hair_sub_skel, &presets, &ctx, [0.0; 3], 1.0 / 60.0, &wm,
            );
            let att = &world.actors[ai].attachment_states["hair"];
            assert!(att.palette[0].iter().zip(ident.iter()).all(|(a, b)| (a - b).abs() < 1e-5), "HairRoot must remain identity");
            if tick >= 20 {
                for (si, &(bi, rest_p)) in tip_samples.iter().enumerate() {
                    let p_loc = transform_point(&att.palette[bi], rest_p);
                    assert!(p_loc.iter().all(|c| c.is_finite()), "non-finite idle tip vert");
                    for a in 0..3 {
                        idle_min[si][a] = idle_min[si][a].min(p_loc[a]);
                        idle_max[si][a] = idle_max[si][a].max(p_loc[a]);
                    }
                }
            }
        }
        let mut max_idle_p2p = 0.0f32;
        for si in 0..3 {
            let span = len3(sub3(idle_max[si], idle_min[si]));
            max_idle_p2p = max_idle_p2p.max(span);
        }
        assert!(
            max_idle_p2p >= 0.008,
            "Calm idle local tip oscillation too small: {max_idle_p2p:.4}m (< 0.008m)"
        );

        // Phase 2: Walk + head-turn + Hold F tug impulse -> large smooth tip swing >= 0.035m with 0 capsule penetration
        world.add_actor_impact(ai, [0.45, 0.0, -0.55]);
        let mut max_imp_disp = 0.0f32;
        for tick in 0..90 {
            let t = 3.0 + (tick + 1) as f32 / 60.0;
            world.actors[ai].actor_pos[2] += 1.4 / 60.0;
            for ax in 0..3 {
                world.actors[ai].impact_vel[ax] *= 0.92;
            }
            pose.local_rot[head_bi] = quat_from_axis_angle([0.0, 1.0, 0.0], (t * 6.0).sin() * 0.45);
            let (wm, _, _) = actor_skel.pose_to_world_and_palette(&pose);
            let ctx = ActorSoftbodyCtx { time_s: t, ..ctx0 };
            world.step_actor_attachment_subrig(
                ai, "hair", "head_mount", Some("hair_chain"),
                &actor_skel, &hair_sub_skel, &presets, &ctx, [0.0, 0.0, -0.6], 1.0 / 60.0, &wm,
            );
            let att = &world.actors[ai].attachment_states["hair"];
            for &(bi, rest_p) in &tip_samples {
                let p_loc = transform_point(&att.palette[bi], rest_p);
                assert!(p_loc.iter().all(|c| c.is_finite()), "non-finite impulse tip vert");
                max_imp_disp = max_imp_disp.max(len3(sub3(p_loc, rest_p)));
            }
            let chest_hi = add3(world.actors[ai].actor_pos, transform_point(&wm[chest_bi], [0.0, 0.08, 0.025]));
            for &p in &att.chains[0].pos[1..] {
                assert!(len3(sub3(p, chest_hi)) >= 0.106, "HairBack penetrated chest capsule during impulse");
            }
        }
        assert!(
            max_imp_disp >= 0.035,
            "Walk/turn/tug local tip swing too small: {max_imp_disp:.4}m (< 0.035m)"
        );
    }

    #[test]
    fn raycast_static_obstacles_padded_stops_before_box_and_ignores_exiting_margin() {
        let obstacles = vec![
            StaticObstacle::Box {
                center: [0.0, 1.5, 4.0],
                half: [0.9, 1.5, 0.2],
            },
            StaticObstacle::Cylinder {
                center: [3.0, 1.5, 0.0],
                radius: 0.4,
                half_height: 1.5,
            },
        ];
        // Exterior hit stops `pad` in front of the box face at z = 3.80 -> 3.62
        let hit = raycast_static_obstacles_padded(&obstacles, [0.0, 1.5, 1.0], [0.0, 0.0, 1.0], 5.0, 0.18)
            .expect("expected padded box hit");
        assert!((hit - 2.62).abs() < 1e-4, "unexpected hit distance {hit}");

        // Starting inside the padding margin (z = 3.70) and moving INTO the box must clamp at 0.0
        let into = raycast_static_obstacles_padded(&obstacles, [0.0, 1.5, 3.70], [0.0, 0.0, 1.0], 2.0, 0.18)
            .expect("expected hit heading into solid from margin");
        assert!(into < 1e-4, "expected immediate clamp heading into box, got {into}");

        // Starting inside the padding margin (z = 3.70) and moving AWAY into open space must NOT hit
        let away = raycast_static_obstacles_padded(&obstacles, [0.0, 1.5, 3.70], [0.0, 0.0, -1.0], 2.6, 0.18);
        assert!(away.is_none(), "expected no hit moving away from box into open space, got {away:?}");

        // Cylinder exterior hit stops `pad` before cylinder perimeter (x = 2.60 - 0.15 = 2.45)
        let cyl = raycast_static_obstacles_padded(&obstacles, [0.0, 1.5, 0.0], [1.0, 0.0, 0.0], 4.0, 0.15)
            .expect("expected padded cylinder hit");
        assert!((cyl - 2.45).abs() < 1e-4, "unexpected cylinder hit {cyl}");
    }

    #[test]
    fn head_shader_jiggle_responds_to_acceleration_and_settles_bounded() {
        let skel = CompiledSkeleton::from_def(&SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Root".into(), parent: None, rest_pos: [0.0, 0.0, 0.0] },
                BoneDef { name: "Pelvis".into(), parent: Some("Root".into()), rest_pos: [0.0, 0.96, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.34, 0.0] },
                BoneDef { name: "Neck".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.18, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Neck".into()), rest_pos: [0.0, 0.10, 0.0] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        })
        .unwrap();
        let rig = PhysicsRigDef {
            schema_version: 1,
            substeps: 2,
            thresholds: RigThresholds {
                flinch_impulse_ns: 10.0,
                stumble_impulse_ns: 20.0,
                knockdown_impulse_ns: 40.0,
                auto_recover_delay_s: 2.0,
            },
            impact_spring: ImpactSpringDef::default(),
            bodies: Vec::new(),
            joints: Vec::new(),
            non_colliding_pairs: Vec::new(),
        };
        let mut world = XpbdWorld::new([16.0, 8.0, 16.0], None, &rig);
        let ai = world.add_actor_rig("synth_hair_actor", [0.0, 0.0, 0.0], 0.0, 1.0, false, 70.0, &skel, &rig);
        let presets = SoftbodyPresetsDef {
            schema_version: 1,
            clothed_multipliers: ClothedMultipliers {
                amplitude_scale: 0.56,
                stiffness_scale: 1.52,
                damping_scale: 1.24,
            },
            regions: BTreeMap::new(),
            morph_scores: BTreeMap::new(),
            anatomy_chain: AnatomyChainSpec {
                spring_stiffness: 28.0,
                damping: 0.89,
                gravity_y: -9.6,
                buoyancy_acc: 11.5,
            },
            wings: WingChainSpec {
                spring_stiffness: 44.0,
                damping: 0.88,
                gravity_y: -1.8,
                flutter_hz: 2.2,
                flutter_amp_m: 0.04,
            },
            cloth: ClothLatticeSpec {
                spring_stiffness: 22.0,
                damping: 0.88,
                wet_damping: 0.78,
                gravity_y: -9.4,
                wet_gravity_y: -13.2,
                wind_gain: 1.35,
                weft_compliance: [0.25, 0.45, 0.70],
                substeps: 2,
            },
            hair: HairChainSpec::default(),
        };
        let empty_morphs = BTreeMap::new();
        let mut pose = SkeletonPose::from_rest(&skel);
        let head_bi = skel.bone_index("Head").unwrap();
        let mut max_head_jiggle = 0.0f32;
        for step in 0..45 {
            let t = step as f32 / 60.0;
            world.actors[ai].actor_pos[2] = t * t * 3.0;
            pose.local_rot[head_bi] = quat_from_axis_angle([0.0, 1.0, 0.0], (t * 8.0).sin() * 0.40);
            let (mut wm, _, mut pal) = skel.pose_to_world_and_palette(&pose);
            let ctx = ActorSoftbodyCtx {
                sex: Some("male"),
                body_morphs: &empty_morphs,
                measured_regions: None,
                temperature_k: 309.65,
                wetness_ratio: 0.0,
                wearing_cloth: false,
                seat_y: None,
                time_s: t,
            };
            world.step_actor_softbody_and_cloth(ai, &skel, &presets, &ctx, [0.4, 0.0, -0.5], 1.0 / 60.0, &mut wm, &mut pal);
            let off = world.actors[ai].head_shader_jiggle_debug;
            assert!(off.iter().all(|v| v.is_finite()), "non-finite head jiggle: {off:?}");
            let mag = len3(off);
            assert!(mag <= 0.025, "head jiggle exceeded cap: {mag}");
            assert!((pal[125][0] - off[0]).abs() < 1e-6 && (pal[125][3] - 1.0).abs() < 1e-6);
            max_head_jiggle = max_head_jiggle.max(mag);
        }
        assert!(max_head_jiggle > 0.002, "head jiggle failed to respond: {max_head_jiggle}");

        pose.local_rot[head_bi] = quat_identity();
        for step in 0..120 {
            let (mut wm, _, mut pal) = skel.pose_to_world_and_palette(&pose);
            let ctx = ActorSoftbodyCtx {
                sex: Some("male"),
                body_morphs: &empty_morphs,
                measured_regions: None,
                temperature_k: 309.65,
                wetness_ratio: 0.0,
                wearing_cloth: false,
                seat_y: None,
                time_s: 1.0 + step as f32 / 60.0,
            };
            world.step_actor_softbody_and_cloth(ai, &skel, &presets, &ctx, [0.0, 0.0, 0.0], 1.0 / 60.0, &mut wm, &mut pal);
        }
        let settled = len3(world.actors[ai].head_shader_jiggle_debug);
        assert!(settled < 0.002, "head jiggle failed to settle: {settled}");
    }
}

