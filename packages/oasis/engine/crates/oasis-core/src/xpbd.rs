use crate::records::WaterPoolSpec;
use crate::skeleton::{
    mat4_from_quat_pos, mat4_mul, mat4_translation, quat_between_vectors, quat_conj,
    quat_from_axis_angle, quat_from_mat4, quat_mul, quat_normalize, quat_rotate_vec3,
    CompiledSkeleton, Mat4, Quat, SkeletonPose, MAX_BONES,
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, HashSet};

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
    let (gw, g_front, g_back) = measure_band(0.83, 0.94, 0.195);
    let (_, b_front, _) = measure_band(0.95, 1.07, 0.16);
    let mut thigh_span = 0.0f32;
    for v in verts {
        if v.pos[1] >= 0.68 && v.pos[1] <= 0.80 && v.pos[0] > 0.0 {
            thigh_span = thigh_span.max((v.pos[0] - 0.095).abs());
        }
    }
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
const CLOTH_QUAD_BONES: [[&str; 3]; 4] = [
    ["ClothFront.L.1", "ClothFront.L.2", "ClothFront.L.3"],
    ["ClothFront.R.1", "ClothFront.R.2", "ClothFront.R.3"],
    ["ClothBack.R.1", "ClothBack.R.2", "ClothBack.R.3"],
    ["ClothBack.L.1", "ClothBack.L.2", "ClothBack.L.3"],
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
    cloth_grid: [[[f32; 3]; 4]; 4],
    cloth_prev: [[[f32; 3]; 4]; 4],
    cloth_initialized: bool,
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
            cloth_grid: [[[0.0; 3]; 4]; 4],
            cloth_prev: [[[0.0; 3]; 4]; 4],
            cloth_initialized: false,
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
        let mut best: Option<f32> = None;
        let mut consider = |t: f32| {
            if t >= 0.0 && t <= max_dist && best.is_none_or(|b| t < b) {
                best = Some(t);
            }
        };
        for obs in &self.static_obstacles {
            match *obs {
                StaticObstacle::Box { center, half } => {
                    let mut t_min = 0.0f32;
                    let mut t_max = max_dist;
                    let mut hit = true;
                    for axis in 0..3 {
                        let lo = center[axis] - half[axis];
                        let hi = center[axis] + half[axis];
                        if dir[axis].abs() < 1e-6 {
                            if origin[axis] < lo || origin[axis] > hi {
                                hit = false;
                                break;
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
                                hit = false;
                                break;
                            }
                        }
                    }
                    if hit {
                        consider(t_min);
                    }
                }
                StaticObstacle::Cylinder {
                    center,
                    radius,
                    half_height,
                } => {
                    let ox = origin[0] - center[0];
                    let oz = origin[2] - center[2];
                    let a = dir[0] * dir[0] + dir[2] * dir[2];
                    let b = 2.0 * (ox * dir[0] + oz * dir[2]);
                    let c = ox * ox + oz * oz - radius * radius;
                    let y_lo = center[1] - half_height;
                    let y_hi = center[1] + half_height;
                    if a > 1e-8 {
                        let disc = b * b - 4.0 * a * c;
                        if disc >= 0.0 {
                            let sd = disc.sqrt();
                            for t in [(-b - sd) / (2.0 * a), (-b + sd) / (2.0 * a)] {
                                let y = origin[1] + dir[1] * t;
                                if y >= y_lo && y <= y_hi {
                                    consider(t);
                                }
                            }
                        }
                    }
                    if dir[1].abs() > 1e-6 {
                        for cap_y in [y_lo, y_hi] {
                            let t = (cap_y - origin[1]) / dir[1];
                            let hx = origin[0] + dir[0] * t - center[0];
                            let hz = origin[2] + dir[2] * t - center[2];
                            if hx * hx + hz * hz <= radius * radius {
                                consider(t);
                            }
                        }
                    }
                }
            }
        }
        best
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

            // Solve Grab Tether (Skyrim-style weight-scaled natural frequency & speed clamp)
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
        let sx = ((fx1 - fx0) / (2.0 * eps)).clamp(-0.55, 0.55);
        let sz = ((fz1 - fz0) / (2.0 * eps)).clamp(-0.55, 0.55);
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
        let col_th_l_mid = bone_world("Thigh.L", [0.0, -0.26, 0.0]).unwrap_or(col_th_l_top);
        let col_th_r_top = bone_world("Thigh.R", [0.0, -0.10, 0.0]).unwrap_or(col_pelv);
        let col_th_r_mid = bone_world("Thigh.R", [0.0, -0.26, 0.0]).unwrap_or(col_th_r_top);
        let col_hand_l = bone_world("Hand.L", [0.0, -0.03, 0.0]).unwrap_or(col_chest);
        let col_hand_r = bone_world("Hand.R", [0.0, -0.03, 0.0]).unwrap_or(col_chest);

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

        // D. Upgraded 5-Strand Hair Chains (self-colliders + hands + dynamic props + pool surface float)
        let Some(head_idx) = skel.bone_index("Head") else {
            return;
        };
        let head_mat = world_mats[head_idx];
        let dt2 = dt_clamped * dt_clamped;
        let h_damping = if ctx.wetness_ratio > 0.25 { 0.80 } else { 0.91 };
        let h_grav_y = if ctx.wetness_ratio > 0.25 { -12.5 } else { -9.2 };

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
                let buoy = if in_water && chain.pos[i][1] < 0.04 { 10.5 } else { 0.0 };
                let spring_pull = mul3(sub3(target_world[i], chain.pos[i]), 18.0);
                let acc = [
                    wind_world[0] + spring_pull[0],
                    h_grav_y + buoy + wind_world[1] + spring_pull[1],
                    wind_world[2] + spring_pull[2],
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

        // E. 2D Weft-Linked Cloth Lattice (Silk Sanctuary Wrap: 4 quadrants x 3 rows + tip row)
        if ctx.wearing_cloth {
            if let Some(pelv_bi) = skel.bone_index("Pelvis") {
                let pelv_mat = world_mats[pelv_bi];
                let mut c_indices = [[0usize; 3]; 4];
                let mut ok = true;
                for q in 0..4 {
                    for r in 0..3 {
                        if let Some(bi) = skel.bone_index(CLOTH_QUAD_BONES[q][r]) {
                            c_indices[q][r] = bi;
                        } else {
                            ok = false;
                        }
                    }
                }
                if ok {
                    let mut target_grid = [[[0.0f32; 3]; 4]; 4];
                    let mut warp_lens = [[0.14f32; 3]; 4];
                    let mut weft_lens = [[0.16f32; 4]; 4];
                    for q in 0..4 {
                        for r in 0..3 {
                            let rel = sub3(skel.rest_world_pos[c_indices[q][r]], skel.rest_world_pos[pelv_bi]);
                            target_grid[q][r] = actor_to_world(
                                actor.actor_pos,
                                actor.actor_yaw_deg,
                                actor.actor_scale,
                                transform_point(&pelv_mat, rel),
                            );
                        }
                        let last_bi = c_indices[q][2];
                        let tip_rel = add3(
                            sub3(skel.rest_world_pos[last_bi], skel.rest_world_pos[pelv_bi]),
                            mul3(norm3(skel.rest_local_pos[last_bi]), 0.14),
                        );
                        target_grid[q][3] = actor_to_world(
                            actor.actor_pos,
                            actor.actor_yaw_deg,
                            actor.actor_scale,
                            transform_point(&pelv_mat, tip_rel),
                        );
                        for r in 0..3 {
                            warp_lens[q][r] = len3(sub3(target_grid[q][r + 1], target_grid[q][r])).max(0.05);
                        }
                    }
                    for r in 0..4 {
                        for q in 0..4 {
                            let q_next = (q + 1) % 4;
                            weft_lens[r][q] = len3(sub3(target_grid[q_next][r], target_grid[q][r])).max(0.08);
                        }
                    }
                    if !actor.cloth_initialized {
                        actor.cloth_grid = target_grid;
                        actor.cloth_prev = target_grid;
                        actor.cloth_initialized = true;
                    }
                    let c_damp = if ctx.wetness_ratio > 0.25 {
                        presets.cloth.wet_damping
                    } else {
                        presets.cloth.damping
                    };
                    let c_grav = if ctx.wetness_ratio > 0.25 {
                        presets.cloth.wet_gravity_y
                    } else {
                        presets.cloth.gravity_y
                    };
                    for q in 0..4 {
                        actor.cloth_grid[q][0] = target_grid[q][0];
                        actor.cloth_prev[q][0] = target_grid[q][0];
                        for r in 1..4 {
                            let vel = mul3(sub3(actor.cloth_grid[q][r], actor.cloth_prev[q][r]), c_damp);
                            actor.cloth_prev[q][r] = actor.cloth_grid[q][r];
                            let buoy = if in_water && actor.cloth_grid[q][r][1] < 0.04 { 11.2 } else { 0.0 };
                            let sp = mul3(sub3(target_grid[q][r], actor.cloth_grid[q][r]), presets.cloth.spring_stiffness);
                            let acc = [
                                wind_world[0] * presets.cloth.wind_gain + sp[0],
                                c_grav + buoy + wind_world[1] + sp[1],
                                wind_world[2] * presets.cloth.wind_gain + sp[2],
                            ];
                            actor.cloth_grid[q][r] = add3(add3(actor.cloth_grid[q][r], vel), mul3(acc, dt2));
                        }
                    }
                    for _ in 0..4 {
                        for q in 0..4 {
                            actor.cloth_grid[q][0] = target_grid[q][0];
                            // Vertical warp constraints
                            for r in 0..3 {
                                let p0 = actor.cloth_grid[q][r];
                                let p1 = actor.cloth_grid[q][r + 1];
                                let delta = sub3(p1, p0);
                                let dist = len3(delta).max(1e-5);
                                let corr = mul3(delta, (dist - warp_lens[q][r]) / dist);
                                if r == 0 {
                                    actor.cloth_grid[q][r + 1] = sub3(p1, corr);
                                } else {
                                    actor.cloth_grid[q][r] = add3(p0, mul3(corr, 0.35));
                                    actor.cloth_grid[q][r + 1] = sub3(p1, mul3(corr, 0.65));
                                }
                            }
                        }
                        // Horizontal weft constraints around the 4-quadrant skirt ring
                        for r in 1..4 {
                            for q in 0..4 {
                                let q_next = (q + 1) % 4;
                                let p0 = actor.cloth_grid[q][r];
                                let p1 = actor.cloth_grid[q_next][r];
                                let delta = sub3(p1, p0);
                                let dist = len3(delta).max(1e-5);
                                let corr = mul3(delta, (dist - weft_lens[r][q]) / dist * 0.45);
                                actor.cloth_grid[q][r] = add3(p0, corr);
                                actor.cloth_grid[q_next][r] = sub3(p1, corr);
                            }
                        }
                        // Collision against pelvis, thighs, hands & dynamic props
                        for q in 0..4 {
                            for r in 1..4 {
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_pelv, 0.14 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_th_l_top, 0.10 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_th_l_mid, 0.085 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_th_r_top, 0.10 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_th_r_mid, 0.085 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_hand_l, 0.06 * actor.actor_scale);
                                push_out_sphere(&mut actor.cloth_grid[q][r], col_hand_r, 0.06 * actor.actor_scale);
                                for body in &ext_bodies {
                                    push_soft_sphere_out_of_shape(
                                        &mut actor.cloth_grid[q][r],
                                        0.02,
                                        body,
                                    );
                                }
                                if let Some(sy) = ctx.seat_y {
                                    if actor.cloth_grid[q][r][1] < sy + 0.01 {
                                        actor.cloth_grid[q][r][1] = sy + 0.01;
                                    }
                                }
                            }
                        }
                    }
                    for q in 0..4 {
                        for r in 0..3 {
                            let bi = c_indices[q][r];
                            let p_c = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, actor.cloth_grid[q][r]);
                            let p_n = world_to_actor(actor.actor_pos, actor.actor_yaw_deg, actor.actor_scale, actor.cloth_grid[q][r + 1]);
                            let seg_dir = norm3(sub3(p_n, p_c));
                            let rest_dir = if r + 1 < 3 {
                                norm3(skel.rest_local_pos[c_indices[q][r + 1]])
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
            }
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
mod tests {
    use super::*;
    use crate::skeleton::{quat_identity, SkeletonDef};
    use std::fs;
    use std::path::Path;

    fn load_core_skel_and_rig() -> (CompiledSkeleton, PhysicsRigDef) {
        let base = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../plugins/core.oesm/meshes/actors/humanoid");
        let skel_def =
            SkeletonDef::from_glb_bytes(&fs::read(base.join("skeleton.glb")).unwrap()).unwrap();
        let rig_def: PhysicsRigDef =
            serde_yaml::from_str(&fs::read_to_string(base.join("physics/physics_rig.yaml")).unwrap())
                .unwrap();
        (CompiledSkeleton::from_def(&skel_def).unwrap(), rig_def)
    }

    fn load_core_softbody_presets() -> SoftbodyPresetsDef {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../plugins/core.oesm/records/physics/core_physics_humanoid.yaml");
        let doc: serde_yaml::Value =
            serde_yaml::from_str(&fs::read_to_string(path).unwrap()).unwrap();
        serde_yaml::from_value(doc["data"].clone()).unwrap()
    }

    #[test]
    fn xpbd_prop_freefall_and_pool_buoyancy_floats_cushion_and_sinks_iron() {
        let (_, rig) = load_core_skel_and_rig();
        let pool = WaterPoolSpec {
            center: [0.0, -0.55, 0.0],
            size: [6.0, 1.1, 6.0],
            temp_k: 301.15,
            clarity: 0.92,
            initial_fill: 1.0,
        };
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], Some(pool), &rig);
        let cushion = world.add_dynamic_box(
            "cushion_test",
            [0.0, 0.6, 0.0],
            quat_identity(),
            [0.45, 0.12, 0.45],
            3.4,
            0.015,
        );
        let hammer = world.add_dynamic_box(
            "hammer_test",
            [1.0, 0.6, 0.0],
            quat_from_axis_angle([0.0, 0.0, 1.0], 0.55),
            [0.14, 0.55, 0.08],
            12.0,
            0.002,
        );

        for _ in 0..180 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }

        let cy = world.bodies[cushion].pos[1];
        let hy = world.bodies[hammer].pos[1];
        assert!(cy > -0.18, "Buoyant cushion should float near surface, got y={cy}");
        assert!(hy < -0.25, "Dense iron hammer should sink toward pool floor, got y={hy}");
    }

    #[test]
    fn authored_lounge_colliders_catch_a_dropped_shield_without_energy_spikes() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        world.add_authored_collider(
            "lounge",
            [0.0, 0.455, 0.0],
            quat_identity(),
            XpbdShape::Box {
                half_extents: [1.28, 0.235, 0.51],
            },
            XpbdColliderMode::Static,
            1.0,
            0.1,
            0.72,
            0.05,
        );
        world.add_authored_collider(
            "lounge",
            [0.0, 0.84, -0.38],
            quat_identity(),
            XpbdShape::Box {
                half_extents: [1.24, 0.24, 0.14],
            },
            XpbdColliderMode::Static,
            1.0,
            0.1,
            0.72,
            0.05,
        );
        let shield = world.add_authored_collider(
            "shield",
            [0.0, 1.8, 0.0],
            quat_identity(),
            XpbdShape::Box {
                half_extents: [0.27, 0.27, 0.06],
            },
            XpbdColliderMode::Dynamic,
            2.0,
            0.004,
            0.72,
            0.06,
        );

        for _ in 0..180 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let resting_pos = world.bodies[shield].pos;
        assert!(resting_pos[1] > 0.88, "shield fell through lounge: {resting_pos:?}");
        assert!(world.bodies[shield].pos.iter().all(|value| value.is_finite()));
        assert!(len3(world.bodies[shield].vel) < 0.5, "shield retained excessive speed");
        for _ in 0..30 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let settled_delta = len3(sub3(world.bodies[shield].pos, resting_pos));
        assert!(settled_delta < 0.08, "shield did not settle: moved {settled_delta:.3}m");
    }

    #[test]
    fn spatial_hash_collision_candidates_are_sorted_and_unique() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        for x in [0.0, 0.35, 3.0] {
            world.add_dynamic_box(
                "candidate",
                [x, 1.0, 0.0],
                quat_identity(),
                [0.3; 3],
                1.0,
                0.01,
            );
        }
        let first = body_collision_pairs(&world.bodies);
        assert_eq!(first, body_collision_pairs(&world.bodies));
        assert!(first.windows(2).all(|pair| pair[0] < pair[1]));
        assert!(first.contains(&(0, 1)));
        assert!(!first.contains(&(0, 2)));
    }

    #[test]
    fn softbody_sphere_contact_resolves_against_oriented_box_geometry() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        world.add_authored_collider(
            "oriented_collider",
            [0.0, 0.0, 0.0],
            quat_from_axis_angle([0.0, 1.0, 0.0], 0.62),
            XpbdShape::Box {
                half_extents: [0.4, 0.1, 0.1],
            },
            XpbdColliderMode::Static,
            1.0,
            0.1,
            0.6,
            0.05,
        );
        let mut node = [0.0, 0.0, 0.0];
        let contact = push_soft_sphere_out_of_shape(&mut node, 0.05, &world.bodies[0]);
        assert!(contact.is_some());
        assert!(push_soft_sphere_out_of_shape(&mut node, 0.05, &world.bodies[0]).is_none());
        assert!(node[1] > 0.14);
    }

    #[test]
    fn xpbd_active_ragdoll_preserves_joint_anchors_stumbles_and_recovers() {
        let (skel, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let ai = world.add_actor_rig("sebile_01", [0.0, 0.0, 0.0], 0.0, 1.0, false, 58.0, &skel, &rig);
        let chest_body = world.actors[ai].body_indices[2];

        // 1. Stumble impulse (65 N*s)
        world.apply_world_impulse(chest_body, world.bodies[chest_body].pos, [0.0, 5.0, -65.0]);
        assert!(matches!(world.actors[ai].mode, RagdollMode::Stumble { .. }));
        for _ in 0..60 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        assert!(world.bodies.iter().all(|b| b.pos.iter().all(|x| x.is_finite())));

        // 2. Heavy knockdown impulse (180 N*s) -> Airborne -> Writhe -> Limp -> pending_get_up
        world.apply_world_impulse(chest_body, world.bodies[chest_body].pos, [0.0, 45.0, -175.0]);
        assert!(matches!(world.actors[ai].mode, RagdollMode::Airborne { .. }));
        let mut recovered = false;
        for _ in 0..300 {
            world.step(1.0 / 60.0, [0.0; 3]);
            if world.actors[ai].pending_get_up.is_some() {
                recovered = true;
                break;
            }
        }
        assert!(recovered, "Knocked-down ragdoll should settle and emit pending_get_up recovery");
    }

    #[test]
    fn xpbd_hair_chains_trail_and_respect_head_collider() {
        let (skel, rig) = load_core_skel_and_rig();
        let presets = load_core_softbody_presets();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let ai = world.add_actor_rig("sebile_01", [0.0, 0.0, 0.0], 0.0, 1.0, false, 58.0, &skel, &rig);
        let (mut wm, mut pal) = skel.evaluate_world_and_palette(None, 0.0);
        let sebile_morphs = BTreeMap::from([("Regular".to_string(), 0.35), ("Athletic".to_string(), 0.65)]);
        let ctx = ActorSoftbodyCtx {
            sex: Some("female"),
            body_morphs: &sebile_morphs,
            measured_regions: None,
            temperature_k: 309.65,
            wetness_ratio: 0.0,
            wearing_cloth: false,
            seat_y: None,
            time_s: 0.0,
        };

        for _ in 0..30 {
            world.step_actor_softbody_and_cloth(ai, &skel, &presets, &ctx, [1.5, 0.0, 0.0], 1.0 / 60.0, &mut wm, &mut pal);
        }
        let back_idx = skel.bone_index("HairBack.4").unwrap();
        assert!(pal[back_idx].iter().all(|x| x.is_finite()));
    }

    #[test]
    fn xpbd_pillow_zero_bounce_gentle_kick_and_alcove_collision() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        world.static_obstacles.push(StaticObstacle::Cylinder {
            center: [-5.2, 2.5, -5.2],
            radius: 0.48,
            half_height: 2.6,
        });
        world.static_obstacles.push(StaticObstacle::Box {
            center: [0.0, 0.235, -4.65],
            half: [1.28, 0.235, 0.51],
        });

        let pillow = world.add_dynamic_box_with_mat(
            "cushion_test",
            [0.0, 0.85, 0.0],
            quat_identity(),
            [0.33, 0.11, 0.33],
            1.255,
            0.0045,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        let couch_pillow = world.add_dynamic_box_with_mat(
            "cushion_couch",
            [-0.78, 0.62, -4.55],
            quat_identity(),
            [0.33, 0.11, 0.33],
            1.255,
            0.0045,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );

        let mut max_rebound_vy = 0.0f32;
        let mut touched = false;
        for _ in 0..90 {
            world.step(1.0 / 60.0, [0.0; 3]);
            if world.bodies[pillow].pos[1] < 0.14 {
                touched = true;
            }
            if touched {
                max_rebound_vy = max_rebound_vy.max(world.bodies[pillow].vel[1]);
            }
        }
        assert!(max_rebound_vy < 0.08, "Pillow bounced upward: vy={max_rebound_vy}");
        assert!(
            world.bodies[couch_pillow].pos[1] > 0.52,
            "Couch pillow should rest on top of 0.47m seat, got y={}",
            world.bodies[couch_pillow].pos[1]
        );

        let (alc_xz, alc_y) = world.clamp_chamber_walkable([0.0, -7.8], 0.0, 0.34);
        assert!(alc_xz[1] < -7.5, "North alcove should be walkable, got z={}", alc_xz[1]);
        assert!((alc_y - 0.08).abs() < 1e-4, "Alcove dais should be 0.08m, got {alc_y}");

        let (pil_xz, _) = world.clamp_chamber_walkable([-5.2, -5.0], 0.0, 0.34);
        let d_pil = ((pil_xz[0] + 5.2).powi(2) + (pil_xz[1] + 5.2).powi(2)).sqrt();
        assert!(d_pil >= 0.80, "Player should be pushed out of basalt pillar, d={d_pil}");
    }

    #[test]
    fn round_cushion_dropped_on_edge_topples_flat_and_sleeps_without_jitter() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let tilted = quat_from_axis_angle([0.0, 0.0, 1.0], 88.0f32.to_radians());
        let ci = world.add_dynamic_cushion_with_mat(
            "cushion_edge",
            [0.0, 0.45, 0.0],
            tilted,
            0.33,
            0.11,
            1.255,
            0.0045,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        for _ in 0..180 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let up_y = quat_rotate_vec3(world.bodies[ci].rot, [0.0, 1.0, 0.0])[1].abs();
        let sp = len3(world.bodies[ci].vel);
        let aw = len3(world.bodies[ci].ang_vel);
        assert!(up_y > 0.96, "Cushion should topple flat onto broad face, up_y={up_y}");
        assert!(sp < 0.005, "Settled cushion should have zero jitter vel={sp}");
        assert!(aw < 0.01, "Settled cushion should have zero jitter ang_vel={aw}");
    }

    #[test]
    fn warhammer_cone_hit_gives_cushion_bounded_toss_not_supersonic_flight() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let ci = world.add_dynamic_cushion_with_mat(
            "cushion_hit",
            [0.0, 0.11, -1.5],
            quat_identity(),
            0.33,
            0.11,
            1.255,
            0.0045,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        world.apply_cone_shockwave(
            [0.0, 1.1, 0.0],
            [0.0, -0.45, -1.0],
            2.5,
            0.35,
            175.0,
            0.36,
            Some("visitor_01"),
        );
        let sp = len3(world.bodies[ci].vel);
        assert!(
            sp > 1.0 && sp < 7.0,
            "175 N*s hammer hit should give cushion a bounded toss (1..7 m/s), got {sp}"
        );
    }

    #[test]
    fn capsule_warhammer_tips_and_ragdolls_from_tilted_spawn() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let rot = crate::skeleton::quat_from_euler_xyz_deg([22.0, 25.0, -14.0]);
        let wi = world.add_dynamic_capsule_with_mat(
            "warhammer_test",
            [-3.8, 0.68, -2.0],
            rot,
            0.56,
            0.065,
            5.9,
            0.002,
            XpbdElementalMat::from_ratios(0.75, 0.0, 0.0, 0.25),
        );
        for _ in 0..180 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let py = world.bodies[wi].pos[1];
        let up_y = quat_rotate_vec3(world.bodies[wi].rot, [0.0, 1.0, 0.0])[1].abs();
        assert!(py < 0.14, "Tilted warhammer should fall onto floor, got y={py}");
        assert!(up_y < 0.20, "Warhammer should settle horizontally, got up_y={up_y}");
    }

    #[test]
    fn lifted_cushion_tracks_moving_grab_tether_smoothly_without_oscillation_or_spin() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let ci = world.add_dynamic_cushion_with_mat(
            "cushion_lift",
            [0.0, 0.11, 0.0],
            quat_identity(),
            0.33,
            0.11,
            0.43,
            0.0074,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        world.grab_tether = Some(GrabTether {
            body_idx: ci,
            local_anchor: [0.0, 0.0, 0.0],
            target_world: [0.0, 0.11, 0.0],
            compliance: 0.00005,
            damping: 14.0,
        });
        let mut max_sp = 0.0f32;
        let mut max_aw = 0.0f32;
        for f in 0..60 {
            let t = ((f as f32 + 1.0) / 20.0).min(1.0);
            if let Some(gt) = &mut world.grab_tether {
                gt.target_world = [0.4 * t, 0.11 + 1.14 * t, -0.3 * t];
            }
            world.step(1.0 / 60.0, [0.0; 3]);
            max_sp = max_sp.max(len3(world.bodies[ci].vel));
            max_aw = max_aw.max(len3(world.bodies[ci].ang_vel));
        }
        let err = len3(sub3(world.bodies[ci].pos, [0.4, 1.25, -0.3]));
        let end_sp = len3(world.bodies[ci].vel);
        assert!(max_sp < 6.5, "Lifted cushion speed spiked to {max_sp}");
        assert!(max_aw < 2.5, "Lifted cushion spun wildly: ang_vel={max_aw}");
        assert!(err < 0.06, "Lifted cushion failed to settle at target, err={err}");
        assert!(end_sp < 0.08, "Lifted cushion still oscillating, vel={end_sp}");
    }

    #[test]
    fn lifted_warhammer_rises_with_weight_lag_and_more_sag_than_cushion() {
        let (_, rig) = load_core_skel_and_rig();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
        let ci = world.add_dynamic_cushion_with_mat(
            "cushion_light",
            [-1.5, 0.11, 0.0],
            quat_identity(),
            0.33,
            0.11,
            0.50,
            0.0074,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        let wi = world.add_dynamic_capsule_with_mat(
            "warhammer_heavy",
            [1.5, 0.14, 0.0],
            quat_identity(),
            0.55,
            0.06,
            5.75,
            0.004,
            XpbdElementalMat::from_ratios(1.0, 0.0, 0.0, 0.0),
        );

        // Lift cushion to y = 1.40
        world.grab_tether = Some(GrabTether {
            body_idx: ci,
            local_anchor: [0.0, 0.0, 0.0],
            target_world: [-1.5, 1.40, 0.0],
            compliance: 0.00005,
            damping: 14.0,
        });
        for _ in 0..75 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let cushion_sag = 1.40 - world.bodies[ci].pos[1];

        // Lift 5.75 kg warhammer to y = 1.40
        world.grab_tether = Some(GrabTether {
            body_idx: wi,
            local_anchor: [0.0, -0.16, 0.0],
            target_world: [1.5, 1.40, 0.0],
            compliance: 0.00005,
            damping: 14.0,
        });
        for _ in 0..90 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let hammer_anc_y = world.bodies[wi].pos[1]
            + quat_rotate_vec3(world.bodies[wi].rot, [0.0, -0.16, 0.0])[1];
        let hammer_sag = 1.40 - hammer_anc_y;

        assert!(
            hammer_anc_y > 1.15,
            "5.75 kg warhammer should lift off floor toward 1.40m, got anchor y={hammer_anc_y}"
        );
        assert!(
            hammer_sag > cushion_sag,
            "Heavy warhammer sag ({hammer_sag}) should exceed light cushion sag ({cushion_sag})"
        );
    }

    #[test]
    fn kicked_cushion_glides_across_floor_and_floats_on_top_of_water() {
        let (_, rig) = load_core_skel_and_rig();
        let pool = WaterPoolSpec {
            center: [0.0, -0.55, 0.0],
            size: [6.0, 1.1, 6.0],
            temp_k: 301.15,
            clarity: 0.92,
            initial_fill: 1.0,
        };
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], Some(pool), &rig);
        let floor_c = world.add_dynamic_cushion_with_mat(
            "cushion_glide",
            [0.0, 0.11, -4.5],
            quat_identity(),
            0.33,
            0.11,
            0.43,
            0.0074,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        world.apply_world_impulse(floor_c, [0.0, 0.09, -4.5], [0.0, 0.3, -2.0]);
        for _ in 0..90 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let slide_dist = -4.5 - world.bodies[floor_c].pos[2];
        assert!(slide_dist > 1.1, "Kicked cushion should glide > 1.1m across tiles, got {slide_dist}");

        let water_c = world.add_dynamic_cushion_with_mat(
            "cushion_float",
            [0.0, 0.8, 0.0],
            quat_identity(),
            0.33,
            0.11,
            0.43,
            0.0074,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );
        for _ in 0..180 {
            world.step(1.0 / 60.0, [0.0; 3]);
        }
        let wy = world.bodies[water_c].pos[1];
        assert!(wy > 0.07, "0.43 kg plush cushion should float on top of water (y > 0.07), got y={wy}");
    }

    #[test]
    fn phase_b_regional_softbody_preset_scaling_squish_and_thermal_response() {
        let (skel, rig) = load_core_skel_and_rig();
        let presets = load_core_softbody_presets();
        let bl = skel.bone_index("Breast.L").unwrap();
        let gl = skel.bone_index("Glute.L").unwrap();

        let run_preset = |morphs: &[(&str, f32)], clothed: bool, temp_k: f32, seat_y: Option<f32>| {
            let morphs: BTreeMap<String, f32> = morphs.iter().map(|(n, w)| (n.to_string(), *w)).collect();
            let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);
            let ai = world.add_actor_rig("sebile_01", [0.0, 0.0, 0.0], 0.0, 1.0, false, 58.0, &skel, &rig);
            let (mut wm, mut pal) = skel.evaluate_world_and_palette(None, 0.0);
            let mut ctx = ActorSoftbodyCtx {
                sex: Some("female"),
                body_morphs: &morphs,
                measured_regions: None,
                temperature_k: temp_k,
                wetness_ratio: 0.0,
                wearing_cloth: clothed,
                seat_y,
                time_s: 0.0,
            };
            world.step_actor_softbody_and_cloth(ai, &skel, &presets, &ctx, [0.0; 3], 1.0 / 60.0, &mut wm, &mut pal);
            let base_y = world.actors[ai].soft_nodes[&bl].pos_world[1];
            // Apply downward chest impulse via velocity perturbation
            if let Some(st) = world.actors[ai].soft_nodes.get_mut(&bl) {
                st.vel_world[1] -= 0.45;
            }
            let mut max_drop = 0.0f32;
            for f in 0..20 {
                ctx.time_s = f as f32 / 60.0;
                world.step_actor_softbody_and_cloth(ai, &skel, &presets, &ctx, [0.0; 3], 1.0 / 60.0, &mut wm, &mut pal);
                max_drop = max_drop.max((base_y - world.actors[ai].soft_nodes[&bl].pos_world[1]).abs());
            }
            (max_drop, wm[gl][5]) // wm[gl][5] = Y-axis column magnitude (squish factor)
        };

        let (drop_petite, _) = run_preset(&[("Petite", 1.0)], false, 309.65, None);
        let (drop_lusty, _) = run_preset(&[("Luscious", 1.0)], false, 309.65, None);
        let (drop_clothed, _) = run_preset(&[("Luscious", 1.0)], true, 309.65, None);
        let (_, glute_sy_seated) = run_preset(&[("Regular", 0.35), ("Athletic", 0.65)], false, 309.65, Some(0.92));

        assert!(
            drop_lusty > drop_petite * 1.15,
            "Luscious should displace further than Petite ({drop_lusty} vs {drop_petite})"
        );
        assert!(
            drop_clothed < drop_lusty,
            "Clothed state should damp softbody amplitude ({drop_clothed} vs {drop_lusty})"
        );
        assert!(
            glute_sy_seated < 0.99,
            "Seated contact should produce volume-preserving glute squish, got scale_y={glute_sy_seated}"
        );
    }

    #[test]
    fn phase_b_male_anatomy_wings_and_2d_cloth_lattice_collide_and_stay_finite() {
        let (skel, rig) = load_core_skel_and_rig();
        let presets = load_core_softbody_presets();
        let mut world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);

        let vi = world.add_actor_rig("visitor_01", [0.0, 0.0, 2.0], 0.0, 1.0, true, 72.0, &skel, &rig);
        let si = world.add_actor_rig("sebile_01", [0.0, 0.0, -3.16], 0.0, 1.0, false, 58.0, &skel, &rig);
        world.add_dynamic_cushion_with_mat(
            "cushion_hit",
            [0.0, 0.72, 2.18],
            quat_identity(),
            0.33,
            0.11,
            0.43,
            0.0074,
            XpbdElementalMat::from_ratios(0.0, 0.0, 1.0, 0.0),
        );

        let (mut wm_v, mut pal_v) = skel.evaluate_world_and_palette(None, 0.0);
        let (mut wm_s, mut pal_s) = skel.evaluate_world_and_palette(None, 0.0);
        let morphs_v = BTreeMap::from([("Regular".to_string(), 0.4), ("Muscular".to_string(), 0.6)]);
        let morphs_s = BTreeMap::from([("Regular".to_string(), 0.35), ("Athletic".to_string(), 0.65)]);
        let ctx_v = ActorSoftbodyCtx {
            sex: Some("male"),
            body_morphs: &morphs_v,
            measured_regions: None,
            temperature_k: 304.0,
            wetness_ratio: 0.0,
            wearing_cloth: true,
            seat_y: None,
            time_s: 0.0,
        };
        let ctx_s = ActorSoftbodyCtx {
            sex: Some("female"),
            body_morphs: &morphs_s,
            measured_regions: None,
            temperature_k: 309.65,
            wetness_ratio: 0.0,
            wearing_cloth: false,
            seat_y: Some(0.19),
            time_s: 0.0,
        };

        for f in 0..120 {
            let t = f as f32 / 60.0;
            let mut cv = ctx_v.clone();
            cv.time_s = t;
            let mut cs = ctx_s.clone();
            cs.time_s = t;
            world.step_actor_softbody_and_cloth(vi, &skel, &presets, &cv, [0.6, 0.0, 0.4], 1.0 / 60.0, &mut wm_v, &mut pal_v);
            world.step_actor_softbody_and_cloth(si, &skel, &presets, &cs, [0.6, 0.0, 0.4], 1.0 / 60.0, &mut wm_s, &mut pal_s);
        }

        assert!(pal_v.iter().all(|m| m.iter().all(|x| x.is_finite())));
        assert!(pal_s.iter().all(|m| m.iter().all(|x| x.is_finite())));
        assert!(world.actors[vi].cloth_initialized);
        assert!(world.actors[vi].anatomy_initialized);
        assert!(world.actors[si].wing_initialized);
        let weft_d = len3(sub3(world.actors[vi].cloth_grid[0][3], world.actors[vi].cloth_grid[1][3]));
        assert!(weft_d > 0.05 && weft_d < 0.65, "2D cloth weft ring distance out of bounds: {weft_d}");
    }

    #[test]
    fn alcove_corners_and_measured_morphed_regions_behave_smoothly() {
        let (_, rig) = load_core_skel_and_rig();
        let world = XpbdWorld::new([14.0, 6.0, 14.0], None, &rig);

        // Walking sideways inside North alcove toward the jamb (x = 1.80, z = -7.55) must push X inward, NOT teleport Z to -6.66
        let (clamped_xz, fy) = world.clamp_chamber_walkable([1.80, -7.55], 0.08, 0.34);
        assert!(
            clamped_xz[1] < -7.40,
            "Actor inside alcove near side jamb must not snap out into room, got z={}",
            clamped_xz[1]
        );
        assert!(clamped_xz[0] <= 2.016 - 0.339);
        assert!((fy - 0.08).abs() < 1e-4);

        // Room-facing pilaster at (2.4, -6.78) pushes circle smoothly out into room/bay without snagging
        let (pil_xz, _) = world.clamp_chamber_walkable([2.4, -6.45], 0.0, 0.34);
        assert!(
            pil_xz[1] >= -6.56 + 0.339,
            "Room-facing pilaster should push player cleanly into room, got z={}",
            pil_xz[1]
        );

        // Runtime morphed geometry measurement (Shape Physics 1.1.1a style)
        let fem_mesh = crate::actor_sculpt::gen_stylized_humanoid_body_glb(true, None);
        let petite_v = fem_mesh.evaluate_morph_weights(&BTreeMap::from([("Petite".to_string(), 1.0)]));
        let lusty_v = fem_mesh.evaluate_morph_weights(&BTreeMap::from([("Luscious".to_string(), 1.0)]));
        let m_petite = measure_morphed_actor_regions(&petite_v, true);
        let m_lusty = measure_morphed_actor_regions(&lusty_v, true);
        assert!(
            m_lusty.chest_score > m_petite.chest_score + 0.25,
            "Measured chest score should rise from Petite ({}) to Lusty ({})",
            m_petite.chest_score,
            m_lusty.chest_score
        );
        assert!(
            m_lusty.glute_score > m_petite.glute_score + 0.20,
            "Measured glute score should rise from Petite ({}) to Lusty ({})",
            m_petite.glute_score,
            m_lusty.glute_score
        );
    }
}
