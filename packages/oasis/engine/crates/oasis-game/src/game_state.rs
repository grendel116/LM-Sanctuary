use crate::behavior::BehaviorSystem;
use crate::camera::PlayerCamera;
use crate::input::{GameAction, InputState};
use crate::selection::{
    display_mount_anchor, display_mount_occupant_ref, evaluate_selection, SelectionAction,
    SelectionState,
};
use oasis_core::glb_mesh::GlbMesh;
use oasis_core::opak::OpakArchive;
use oasis_core::reactions::{ReactionEvent, ReactionPlayer, ReactionsDef};
use oasis_core::records::{
    ActivatorKind, ColliderMode, ColliderShapeDef, ControlScheme, DialogueCameraConfig, EquipSlot,
    MindController, ResolvedRecord, ResolvedRecordData, SelectionConfig, WeaponClass,
};
use oasis_core::skeleton::{
    apply_directional_lean, apply_foot_ik_detailed, apply_foot_ik_locked, apply_look_at_ik, apply_look_at_ik_with_spine,
    apply_tdm_headtrack, is_left_arm_bone, is_upper_body_bone, mat4_from_trs, mat4_identity, mat4_mul, quat_from_euler_xyz_deg,
    quat_from_mat4, quat_mul, quat_normalize, quat_rotate_vec3, quat_slerp, AnimEvalContext, AnimGraphPlayer, AnimationClip,
    CompiledSkeleton, Mat4, MeleeAttackKind, ReplacerRulesFile, SkeletonDef, MAX_BONES,
};
use oasis_core::texture_gen::decode_png_rgba8;
use oasis_core::vfs::OasisVfs;
use oasis_core::xpbd::{
    measure_morphed_actor_regions, ActorSoftbodyCtx, GrabTether, MeasuredActorRegions,
    PhysicsRigDef, SoftbodyPresetsDef, StaticObstacle, XpbdColliderMode, XpbdElementalMat,
    XpbdShape, XpbdWorld,
};
use oasis_sim::{ActorIntent, PlacedCollider, SimWorld, FIXED_DT};
use std::collections::{BTreeMap, BTreeSet};
use std::io::Write;
use std::net::TcpStream;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::thread;

const GRAB_MIN_REACH_M: f32 = 0.8;
const GRAB_MAX_REACH_M: f32 = 2.4;

const HEAVY_WEAPON_MASS_KG: f32 = 3.5;

fn stone_door_jamb_boxes(pos: [f32; 3], yaw_deg: f32, s: f32) -> [([f32; 3], [f32; 3]); 2] {
    let yaw_q = oasis_core::records::collision::yaw_quadrant(yaw_deg);
    let mut half = [0.20 * s, 1.59 * s, 0.21 * s];
    if yaw_q % 2 == 1 {
        half.swap(0, 2);
    }
    [-1.05f32, 1.05].map(|side| {
        let mut center = [pos[0], pos[1] + 1.59 * s, pos[2]];
        if yaw_q % 2 == 1 {
            center[2] += side * s;
        } else {
            center[0] += side * s;
        }
        (center, half)
    })
}

fn stone_door_leaf_box(pos: [f32; 3], yaw_deg: f32, s: f32) -> ([f32; 3], [f32; 3]) {
    let yaw_q = oasis_core::records::collision::yaw_quadrant(yaw_deg);
    let mut half = [0.92 * s, 1.59 * s, 0.21 * s];
    if yaw_q % 2 == 1 {
        half.swap(0, 2);
    }
    ([pos[0], pos[1] + 1.59 * s, pos[2]], half)
}

fn resolve_placed_collider(collider: &PlacedCollider) -> ([f32; 3], [f32; 4], XpbdShape) {
    let def = collider.definition;
    let local_offset = [
        def.offset_m[0] * collider.scale,
        def.offset_m[1] * collider.scale,
        def.offset_m[2] * collider.scale,
    ];
    let rotated_offset = quat_rotate_vec3(collider.rotation_quat, local_offset);
    let position = [
        collider.position[0] + rotated_offset[0],
        collider.position[1] + rotated_offset[1],
        collider.position[2] + rotated_offset[2],
    ];
    let rotation = quat_normalize(quat_mul(
        collider.rotation_quat,
        quat_from_euler_xyz_deg(def.rotation_deg),
    ));
    let shape = match def.shape {
        ColliderShapeDef::Sphere { radius_m } => XpbdShape::Capsule {
            half_height: 0.0,
            radius: radius_m * collider.scale,
        },
        ColliderShapeDef::Capsule {
            half_height_m,
            radius_m,
        } => XpbdShape::Capsule {
            half_height: half_height_m * collider.scale,
            radius: radius_m * collider.scale,
        },
        ColliderShapeDef::Box { half_extents_m } => XpbdShape::Box {
            half_extents: half_extents_m.map(|extent| extent * collider.scale),
        },
    };
    (position, rotation, shape)
}

pub struct SkinTextureImage {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

pub struct LoadedAssets {
    pub meshes: BTreeMap<String, GlbMesh>,
    pub textures: BTreeMap<String, SkinTextureImage>,
    pub skeleton: CompiledSkeleton,
    pub skeletons: BTreeMap<String, CompiledSkeleton>,
    pub spells: BTreeMap<String, SpellDef>,
    pub magic_effects: BTreeMap<String, oasis_core::records::MagicEffectArchetype>,
    pub ammo_items: BTreeMap<String, oasis_core::records::AmmoSpec>,
    pub consumables: BTreeMap<String, ConsumableAsset>,
    pub archive_articles: BTreeMap<String, ArchiveArticleAsset>,
    pub world_maps: Vec<WorldMapAsset>,
    pub item_archive_ids: BTreeMap<String, String>,
    pub physics_rig: PhysicsRigDef,
    pub softbody_presets: SoftbodyPresetsDef,
    pub reactions: ReactionsDef,
    pub clips: BTreeMap<String, AnimationClip>,
    pub rules: ReplacerRulesFile,
    pub shader_wgsl: String,
    pub shadow_wgsl: String,
    pub post_wgsl: String,
    pub hud_wgsl: String,
    pub controls: Option<ControlScheme>,
    pub selection_cfg: SelectionConfig,
    pub dialogue_cam_cfg: DialogueCameraConfig,
    pub audio_mixer: oasis_core::config::AudioMixerConfig,
    pub physics_config: oasis_core::config::PhysicsConfig,
}

#[derive(Debug, Clone)]
pub struct ConsumableAsset {
    pub display_name: String,
    pub spec: oasis_core::records::ConsumableSpec,
    pub scripts: Vec<oasis_core::scripts::ScriptAttachment>,
}

#[derive(Debug, Clone)]
pub struct ArchiveArticleAsset {
    pub editor_id: String,
    pub display_name: String,
    pub archive_id: Option<String>,
    pub summary: Option<String>,
    pub tags: Vec<String>,
    pub blocks: Vec<oasis_core::records::ArchiveBlock>,
}

#[derive(Debug, Clone)]
pub struct WorldMapAsset {
    pub editor_id: String,
    pub display_name: Option<String>,
    pub cell_id: Option<String>,
    pub image_path: Option<String>,
    pub bounds_world_m: Option<[f32; 4]>,
    pub pins: Vec<oasis_core::records::MapPinSpec>,
}

#[derive(Debug, Clone)]
pub struct TimedStatBonus {
    pub key: String,
    pub magnitude: f32,
    pub remaining_s: f32,
}

#[derive(Debug, Clone)]
pub struct WeaponPoisonStack {
    pub item_id: String,
    pub charges: u32,
    pub max_charges: u32,
    pub bonus_damage: f32,
}

#[derive(Debug, Clone)]
pub struct SpellDef {
    pub magicka_cost: f32,
    pub cooldown_s: f32,
    pub range_m: f32,
    pub cone_cos: f32,
    pub impulse: f32,
    pub lift: f32,
    pub monster_damage: f32,
    pub burst_scale: f32,
    pub effects: Vec<oasis_core::records::EffectEntry>,
}

pub const FORCE_PULSE_SPELL_ID: &str = "sanctuary:force_pulse";

#[derive(Debug, Clone)]
#[allow(dead_code)]
pub struct EquippedWeapon {
    pub ref_id: String,
    pub base_editor_id: String,
    pub mesh_path: String,
    pub slot: EquipSlot,
    pub class: WeaponClass,
    pub grip_offset: [f32; 3],
    pub grip_euler_deg: [f32; 3],
    pub attach_offset: [f32; 3],
    pub attach_euler_deg: [f32; 3],
    pub mass_kg: f32,
}

impl EquippedWeapon {
    pub fn is_shield(&self) -> bool {
        self.class == WeaponClass::Shield
    }

    pub fn is_heavy(&self) -> bool {
        self.class == WeaponClass::Long
            || (!self.is_shield() && self.mass_kg >= HEAVY_WEAPON_MASS_KG)
    }

    pub fn requires_two_hands(&self) -> bool {
        self.is_heavy() || self.class == WeaponClass::Bow
    }

    pub fn class_prefix(&self) -> &'static str {
        if self.class == WeaponClass::Bow {
            return "bow";
        }
        if self.is_heavy() {
            return "long";
        }
        match self.class {
            WeaponClass::Short => "short",
            WeaponClass::Long => "long",
            WeaponClass::Bow => "bow",
            WeaponClass::Shield => "short",
        }
    }

    pub fn hold_clip_name(&self) -> &'static str {
        if self.class == WeaponClass::Bow {
            return "bow_idle";
        }
        if self.is_heavy() {
            return "combat_idle_2h";
        }
        match self.class {
            WeaponClass::Short => "combat_idle_1h",
            WeaponClass::Long => "combat_idle_2h",
            WeaponClass::Bow => "bow_idle",
            WeaponClass::Shield => "idle_shield_loop",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EquipHand {
    Left,
    Right,
    TwoHand,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PowerAttackDir {
    Standing,
    Forward,
    Backward,
    Left,
    Right,
    Sprint,
}

impl PowerAttackDir {
    pub fn from_inputs(sprinting: bool, fwd: f32, strafe: f32) -> Self {
        if sprinting {
            Self::Sprint
        } else if fwd > 0.3 {
            Self::Forward
        } else if fwd < -0.3 {
            Self::Backward
        } else if strafe < -0.3 {
            Self::Left
        } else if strafe > 0.3 {
            Self::Right
        } else {
            Self::Standing
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BowDrawPhase {
    Idle,
    Drawing,
    Holding,
    Releasing,
}

#[derive(Debug, Clone)]
pub enum HandItem {
    SpellForcePulse,
    Weapon(EquippedWeapon),
}

#[derive(Debug, Clone)]
pub struct EquippedDraw {
    pub ref_id: String,
    pub mesh_path: String,
    pub world_mat: Mat4,
}

#[derive(Debug, Clone)]
pub struct SpellOrbDraw {
    pub pos: [f32; 3],
    pub hand: EquipHand,
    pub pulse: f32,
}

#[derive(Debug, Clone, Default)]
pub struct PlayerHands {
    pub left: Option<HandItem>,
    pub right: Option<HandItem>,
    pub two_handed: Option<EquippedWeapon>,
    pub sheathed: bool,
}

impl PlayerHands {
    pub fn equip_to_hand(&mut self, item: HandItem, hand: EquipHand) {
        if let HandItem::Weapon(w) = &item {
            if w.is_shield() {
                self.two_handed = None;
                self.sheathed = false;
                if matches!(&self.right, Some(HandItem::Weapon(rw)) if rw.ref_id == w.ref_id) {
                    self.right = None;
                }
                self.left = Some(item);
                return;
            }
            if w.requires_two_hands() || hand == EquipHand::TwoHand {
                self.left = None;
                self.right = None;
                self.two_handed = Some(w.clone());
                self.sheathed = false;
                return;
            }
        }
        self.two_handed = None;
        self.sheathed = false;
        match hand {
            EquipHand::Left => {
                if let HandItem::Weapon(w) = &item {
                    if matches!(&self.right, Some(HandItem::Weapon(rw)) if rw.ref_id == w.ref_id) {
                        self.right = None;
                    }
                }
                self.left = Some(item);
            }
            EquipHand::Right | EquipHand::TwoHand => {
                if let HandItem::Weapon(w) = &item {
                    if matches!(&self.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id) {
                        self.left = None;
                    }
                }
                self.right = Some(item);
            }
        }
    }

    pub fn toggle_spell_in_hand(&mut self, hand: EquipHand) -> bool {
        let h = if hand == EquipHand::Left { EquipHand::Left } else { EquipHand::Right };
        if !self.sheathed {
            if h == EquipHand::Left && matches!(self.left, Some(HandItem::SpellForcePulse)) {
                self.left = None;
                return false;
            }
            if h == EquipHand::Right && matches!(self.right, Some(HandItem::SpellForcePulse)) {
                self.right = None;
                return false;
            }
        }
        self.equip_to_hand(HandItem::SpellForcePulse, h);
        true
    }

    pub fn toggle_weapon_in_hand(&mut self, w: EquippedWeapon, hand: EquipHand) -> bool {
        if w.is_shield() {
            if !self.sheathed
                && matches!(&self.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id)
            {
                self.left = None;
                return false;
            }
            self.equip_to_hand(HandItem::Weapon(w), EquipHand::Left);
            return true;
        }
        if w.requires_two_hands() || hand == EquipHand::TwoHand {
            if !self.sheathed && self.two_handed.as_ref().is_some_and(|tw| tw.ref_id == w.ref_id) {
                self.sheathed = true;
                return false;
            }
            self.equip_to_hand(HandItem::Weapon(w), EquipHand::TwoHand);
            return true;
        }
        if !self.sheathed {
            if hand == EquipHand::Left
                && matches!(&self.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id)
            {
                self.left = None;
                return false;
            }
            if hand == EquipHand::Right
                && matches!(&self.right, Some(HandItem::Weapon(rw)) if rw.ref_id == w.ref_id)
            {
                self.right = None;
                return false;
            }
        }
        let target = if hand == EquipHand::Left { EquipHand::Left } else { EquipHand::Right };
        self.equip_to_hand(HandItem::Weapon(w), target);
        true
    }

    /// SkyUI `[F]` key selection on a Spell:
    /// 1st press = Left Click (`RH`), 2nd press = adds other hand (`LH+RH`), 3rd press = unequip.
    pub fn press_f_on_spell(&mut self) -> (EquipHand, bool) {
        let in_r = !self.sheathed && matches!(self.right, Some(HandItem::SpellForcePulse));
        let in_l = !self.sheathed && matches!(self.left, Some(HandItem::SpellForcePulse));
        if !in_r {
            self.equip_to_hand(HandItem::SpellForcePulse, EquipHand::Right);
            (EquipHand::Right, true)
        } else if !in_l {
            self.equip_to_hand(HandItem::SpellForcePulse, EquipHand::Left);
            (EquipHand::Left, true)
        } else {
            self.left = None;
            self.right = None;
            (EquipHand::TwoHand, false)
        }
    }

    /// SkyUI `[F]` key selection on a Weapon/Shield:
    /// Shield -> always `LH`; 2H -> toggles `2H`; 1H -> 1st press `RH` (Left Click), 2nd press `LH`, 3rd unequip.
    pub fn press_f_on_weapon(&mut self, w: EquippedWeapon) -> (EquipHand, bool) {
        if w.is_shield() {
            let eq = self.toggle_weapon_in_hand(w, EquipHand::Left);
            return (EquipHand::Left, eq);
        }
        if w.requires_two_hands() {
            let eq = self.toggle_weapon_in_hand(w, EquipHand::TwoHand);
            return (EquipHand::TwoHand, eq);
        }
        let in_r = !self.sheathed
            && matches!(&self.right, Some(HandItem::Weapon(rw)) if rw.ref_id == w.ref_id);
        let in_l = !self.sheathed
            && matches!(&self.left, Some(HandItem::Weapon(lw)) if lw.ref_id == w.ref_id);
        if !in_r && !in_l {
            self.equip_to_hand(HandItem::Weapon(w), EquipHand::Right);
            (EquipHand::Right, true)
        } else if in_r {
            self.equip_to_hand(HandItem::Weapon(w), EquipHand::Left);
            (EquipHand::Left, true)
        } else {
            self.left = None;
            (EquipHand::Left, false)
        }
    }

    pub fn has_shield_drawn(&self) -> bool {
        !self.sheathed && matches!(&self.left, Some(HandItem::Weapon(w)) if w.is_shield())
    }

    pub fn can_block_on_rmb(&self) -> bool {
        if self.sheathed {
            return false;
        }
        if let Some(tw) = &self.two_handed {
            return tw.class != WeaponClass::Bow;
        }
        if self.has_shield_drawn() {
            return true;
        }
        self.left.is_none()
            && matches!(&self.right, Some(HandItem::Weapon(w)) if !w.is_shield())
    }

    pub fn remove_weapon_ref(&mut self, ref_id: &str) {
        if self.two_handed.as_ref().is_some_and(|w| w.ref_id == ref_id) {
            self.two_handed = None;
        }
        if matches!(&self.left, Some(HandItem::Weapon(w)) if w.ref_id == ref_id) {
            self.left = None;
        }
        if matches!(&self.right, Some(HandItem::Weapon(w)) if w.ref_id == ref_id) {
            self.right = None;
        }
    }

    pub fn has_anything_assigned(&self) -> bool {
        self.two_handed.is_some() || self.left.is_some() || self.right.is_some()
    }

    pub fn has_anything_drawn(&self) -> bool {
        !self.sheathed && self.has_anything_assigned()
    }

    pub fn primary_drawn_weapon(&self) -> Option<&EquippedWeapon> {
        if self.sheathed {
            return None;
        }
        if let Some(tw) = &self.two_handed {
            return Some(tw);
        }
        if let Some(HandItem::Weapon(rw)) = &self.right {
            return Some(rw);
        }
        if let Some(HandItem::Weapon(lw)) = &self.left {
            return Some(lw);
        }
        None
    }

    pub fn drawn_weapon_mass_kg(&self) -> f32 {
        if self.sheathed {
            return 0.0;
        }
        if let Some(tw) = &self.two_handed {
            return tw.mass_kg;
        }
        let lm = match &self.left {
            Some(HandItem::Weapon(w)) => w.mass_kg,
            _ => 0.0,
        };
        let rm = match &self.right {
            Some(HandItem::Weapon(w)) => w.mass_kg,
            _ => 0.0,
        };
        lm + rm
    }

    pub fn is_weapon_drawn(&self, ref_id: &str) -> bool {
        !self.sheathed
            && (self.two_handed.as_ref().is_some_and(|w| w.ref_id == ref_id)
                || matches!(&self.left, Some(HandItem::Weapon(w)) if w.ref_id == ref_id)
                || matches!(&self.right, Some(HandItem::Weapon(w)) if w.ref_id == ref_id))
    }
}

#[derive(Debug, Clone)]
pub struct TdmState {
    pub player_walking: bool,
    pub player_move_dir: &'static str,
    pub smooth_yaw_rad: f32,
    pub last_written_yaw_deg: f32,
    pub yaw_vel_rad_s: f32,
    pub lean_roll_rad: f32,
    pub lean_pitch_rad: f32,
    pub headtrack_yaw_rad: f32,
    pub headtrack_pitch_rad: f32,
    pub was_moving: bool,
    pub was_grounded: bool,
    pub was_sprinting_or_running: bool,
    pub combo_step_r: u8,
    pub combo_step_l: u8,
    pub combo_step_2h: u8,
    pub combo_window_s: f32,
    pub swing_total_s: f32,
    pub bow_aim_pitch_rad: f32,
    pub bow_aim_weight: f32,
    pub bow_aim_yaw_residual_rad: f32,
    pub block_yaw_residual_rad: f32,
    pub tip_active: bool,
    pub tip_target_yaw: f32,
}

impl Default for TdmState {
    fn default() -> Self {
        Self {
            player_walking: false,
            player_move_dir: "forward",
            smooth_yaw_rad: std::f32::consts::PI,
            last_written_yaw_deg: 180.0,
            yaw_vel_rad_s: 0.0,
            lean_roll_rad: 0.0,
            lean_pitch_rad: 0.0,
            headtrack_yaw_rad: 0.0,
            headtrack_pitch_rad: 0.0,
            was_moving: false,
            was_grounded: true,
            was_sprinting_or_running: false,
            combo_step_r: 0,
            combo_step_l: 0,
            combo_step_2h: 0,
            combo_window_s: 0.0,
            swing_total_s: 0.55,
            bow_aim_pitch_rad: 0.0,
            bow_aim_weight: 0.0,
            bow_aim_yaw_residual_rad: 0.0,
            block_yaw_residual_rad: 0.0,
            tip_active: false,
            tip_target_yaw: 0.0,
        }
    }
}

#[inline]
fn shortest_angle_diff_rad(from: f32, to: f32) -> f32 {
    let mut d = (to - from).rem_euclid(std::f32::consts::TAU);
    if d > std::f32::consts::PI {
        d -= std::f32::consts::TAU;
    }
    d
}

fn smooth_camera_head_local(current: [f32; 3], target: [f32; 3], dt: f32) -> [f32; 3] {
    let alpha = (1.0 - (-10.0 * dt).exp()).clamp(0.0, 1.0);
    [
        current[0] + (target[0] - current[0]) * alpha,
        current[1] + (target[1] - current[1]) * alpha,
        current[2] + (target[2] - current[2]) * alpha,
    ]
}

fn lock_world_foot_targets(
    locks: &mut [Option<[f32; 2]>; 2],
    ideal_world_xz: [[f32; 2]; 2],
) -> [[f32; 2]; 2] {
    for i in 0..2 {
        if locks[i].is_none() {
            locks[i] = Some(ideal_world_xz[i]);
        }
    }
    [
        locks[0].unwrap_or(ideal_world_xz[0]),
        locks[1].unwrap_or(ideal_world_xz[1]),
    ]
}

fn foot_contact_impacts(
    previous_contacts: &mut [Option<bool>; 2],
    foot_clearances: [f32; 2],
) -> [bool; 2] {
    const PLANT_CLEARANCE_M: f32 = 0.010;
    const LIFT_CLEARANCE_M: f32 = 0.025;
    let mut impacts = [false; 2];
    for i in 0..2 {
        let next_contact = match previous_contacts[i] {
            Some(true) => foot_clearances[i] < LIFT_CLEARANCE_M,
            Some(false) => {
                let planted = foot_clearances[i] <= PLANT_CLEARANCE_M;
                impacts[i] = planted;
                planted
            }
            None => foot_clearances[i] <= PLANT_CLEARANCE_M,
        };
        previous_contacts[i] = Some(next_contact);
    }
    impacts
}

#[derive(Debug, Clone)]
pub struct PopBurst {
    pub pos: [f32; 3],
    pub age_s: f32,
    pub duration_s: f32,
    pub color_rgb: [f32; 3],
    pub scale: f32,
}

#[derive(Debug, Clone)]
pub struct FlyingArrow {
    pub pos: [f32; 3],
    pub vel: [f32; 3],
    pub dir: [f32; 3],
    pub age_s: f32,
    pub stuck: bool,
    pub power: f32,
    pub projectile_id: String,
    pub recoverable: bool,
    pub recovery_chance: f32,
}

#[derive(Debug, Clone, Copy, Default)]
pub struct ActorWadeState {
    pub was_in_pool: bool,
    pub prev_pos: [f32; 3],
    pub timer_s: f32,
    pub prev_wet: bool,
}

#[derive(Debug, Clone, Copy)]
struct WarmHandsAura {
    position: [f32; 3],
    radius_m: f32,
    heat_gain_k_per_s: f32,
    dry_rate_per_s: f32,
    max_temp_k: f32,
}

pub struct GameSession {
    pub world: SimWorld,
    pub assets: LoadedAssets,
    pub audio: crate::audio::AudioEngine,
    pub input: InputState,
    pub camera: PlayerCamera,
    pub player_vel_y: f32,
    pub player_grounded: bool,
    pub player_moving: bool,
    pub player_sprinting: bool,
    /// Phase 2: manual override forcing every plane visible (roof debug).
    pub roofs_hidden: bool,
    pub hands: PlayerHands,
    pub player_wearing_wrap: bool,
    pub picked_up_items: BTreeSet<String>,
    pub hidden_objects: BTreeSet<String>,
    pub tdm: TdmState,
    pub selection: SelectionState,
    pub behavior: BehaviorSystem,
    pub active_prompt: Option<String>,
    pub sanctuary_url: String,
    pub time_s: f32,
    pub sim_tick_accum_s: f32,
    pub xpbd: XpbdWorld,
    pub anim_players: BTreeMap<String, AnimGraphPlayer>,
    pub reaction_players: BTreeMap<String, ReactionPlayer>,
    pub actor_measured_regions: BTreeMap<String, MeasuredActorRegions>,
    pub actor_palettes: BTreeMap<String, [Mat4; MAX_BONES]>,
    pub actor_head_world: BTreeMap<String, [f32; 3]>,
    pub first_person_head_local: [f32; 3],
    pub actor_equipped_draws: Vec<EquippedDraw>,
    pub actor_spell_orbs: Vec<SpellOrbDraw>,
    pub viewport_size: [u32; 2],
    pub activate_hold_s: f32,
    pub activate_consumed_grab: bool,
    pub grab_latched: bool,
    pub grab_dist: f32,
    pub player_was_in_pool: bool,
    pub wade_prev_pos: [f32; 3],
    pub wade_timer_s: f32,
    pub actor_wade_states: BTreeMap<String, ActorWadeState>,
    pub actor_water_ripple: BTreeMap<String, f32>,
    actor_prev_world_pos: BTreeMap<String, [f32; 3]>,
    pub active_seat_y: BTreeMap<String, f32>,
    pub active_seat_yaw_deg: BTreeMap<String, f32>,
    pub cloth_morph_key_buf: String,
    pub cloth_full_key_buf: String,
    pub morphed_skeleton_cache: BTreeMap<String, CompiledSkeleton>,
    pub status_flash: Option<(String, f32)>,
    /// Runtime [E]-toggled open state per stone-door ref (collision rebuilds
    /// read these; placement YAML `state_open` seeds the initial value).
    pub door_open_states: BTreeMap<String, bool>,
    pub lmb_hold_s: f32,
    pub rmb_hold_s: f32,
    pub swing_timer_s: f32,
    pub swing_hit_applied: bool,
    pub swing_is_heavy: bool,
    pub swing_weapon_mass_kg: f32,
    pub active_swing_kind: MeleeAttackKind,
    pub active_swing_hand: EquipHand,
    pub active_swing_is_bash: bool,
    pub power_attack_dir: PowerAttackDir,
    pub melee_queued: Option<(EquipHand, bool)>,
    pub bow_phase: BowDrawPhase,
    pub bow_draw_s: f32,
    pub bow_cancelled_wait_release: bool,
    pub block_weight: f32,
    pub bump_cooldown_s: f32,
    pub last_impact_vy: f32,
    pub prev_player_wet: bool,
    pub pop_bursts: Vec<PopBurst>,
    pub last_player_hand_world: [f32; 3],
    pub last_player_left_hand_world: [f32; 3],
    pub last_player_heart_world: [f32; 3],
    pub flying_arrows: Vec<FlyingArrow>,
    pub nocked_arrow: Option<([f32; 3], [f32; 3])>,
    pub tween_ui: crate::tween_ui::TweenUiState,
    pub inventory_weapons: Vec<EquippedWeapon>,
    pub ammo_inventory: BTreeMap<String, u32>,
    pub arrow_recovery_bonus: f32,
    pub consumable_inventory: BTreeMap<String, u32>,
    pub active_stat_bonuses: Vec<TimedStatBonus>,
    pub known_spells: Vec<String>,
    pub weapon_poisons: BTreeMap<String, WeaponPoisonStack>,
    pub spell_cooldown_s: f32,
    pub left_cast_pulse_s: f32,
    pub right_cast_pulse_s: f32,
    pub time_of_day_h: f32,
    pub opak_path: std::path::PathBuf,
    pub loadorder_path: std::path::PathBuf,
    pub save_dir: std::path::PathBuf,
    pub opak_mtime: Option<std::time::SystemTime>,
    pub assets_generation: u64,
    pub audio_enabled: bool,
    foot_contact_states: BTreeMap<String, [Option<bool>; 2]>,
    object_open_audio_states: BTreeMap<String, bool>,
}

pub fn actor_visual_scale(ent: &oasis_sim::SimEntity) -> f32 {
    if ent.kind == "Actor" {
        if let Some(asc) = ent.actor_scale {
            return ent.scale * asc.clamp(0.5, 1.5);
        }
        if ent.dimensions_m[1] > 0.4
            && ent
                .body_meshes
                .values()
                .any(|p| p.contains("actors/humanoid/body_base.glb"))
        {
            let fem = ent
                .body_morphs
                .get("female")
                .copied()
                .unwrap_or(0.0)
                .clamp(0.0, 1.0);
            let base_h = 1.803 - 0.101 * fem;
            return ent.scale * (ent.dimensions_m[1] / base_h).clamp(0.5, 1.5);
        }
    }
    ent.scale
}

impl LoadedAssets {
    pub fn skeleton_for(&self, path: Option<&str>) -> &CompiledSkeleton {
        path.and_then(|p| self.skeletons.get(p))
            .unwrap_or(&self.skeleton)
    }

    pub fn load_from_vfs(
        vfs: &OasisVfs,
        records: &[ResolvedRecord],
        scripts: &[oasis_core::scripts::ScriptAsset],
        load_textures: bool,
    ) -> Result<Self, String> {
        let glb_bytes = vfs.read_bytes("meshes/actors/humanoid/skeleton.glb")?;
        let skel_def = SkeletonDef::from_glb_bytes(&glb_bytes)?;
        let skeleton = CompiledSkeleton::from_def(&skel_def)?;

        let rig_raw =
            vfs.read_to_string("meshes/actors/humanoid/physics/physics_rig.yaml")?;
        let physics_rig: PhysicsRigDef = serde_yaml::from_str(&rig_raw)
            .map_err(|e| format!("Invalid physics_rig.yaml: {e}"))?;

        let mut softbody_presets: Option<SoftbodyPresetsDef> = None;
        let mut body_physics_count = 0usize;
        let mut spells = BTreeMap::new();
        let magic_effects = BTreeMap::new();
        let mut ammo_items = BTreeMap::new();
        let mut consumables = BTreeMap::new();
        let mut archive_articles = BTreeMap::new();
        let mut world_maps = Vec::new();
        let mut item_archive_ids = BTreeMap::new();
        for rec in records.iter().filter(|r| !r.deleted) {
            match &rec.data {
                ResolvedRecordData::Physics {
                    schema_version,
                    clothed_multipliers,
                    regions,
                    morph_scores,
                    anatomy_chain,
                    wings,
                    cloth,
                    hair,
                    ..
                } => {
                    body_physics_count += 1;
                    softbody_presets = Some(SoftbodyPresetsDef {
                        schema_version: *schema_version,
                        clothed_multipliers: clothed_multipliers.clone(),
                        regions: regions.clone(),
                        morph_scores: morph_scores.clone(),
                        anatomy_chain: anatomy_chain.clone(),
                        wings: wings.clone(),
                        cloth: cloth.clone(),
                        hair: hair.clone(),
                    });
                }
                ResolvedRecordData::Item {
                    display_name,
                    ammo,
                    consumable,
                    scripts,
                    archive_id,
                    ..
                } => {
                    if let Some(cid) = archive_id {
                        item_archive_ids.insert(rec.editor_id.clone(), cid.clone());
                    }
                    if let Some(ammo_spec) = ammo {
                        ammo_items.insert(rec.editor_id.clone(), ammo_spec.clone());
                    }
                    if let Some(cons_spec) = consumable {
                        consumables.insert(
                            rec.editor_id.clone(),
                            ConsumableAsset {
                                display_name: display_name
                                    .clone()
                                    .unwrap_or_else(|| {
                                        rec.editor_id
                                            .split_once(':')
                                            .map(|(_, r)| r.to_string())
                                            .unwrap_or_else(|| rec.editor_id.clone())
                                    }),
                                spec: cons_spec.clone(),
                                scripts: scripts.clone(),
                            },
                        );
                    }
                }
                ResolvedRecordData::Article {
                    display_name,
                    archive_id,
                    summary,
                    tags,
                    blocks,
                } => {
                    let asset = ArchiveArticleAsset {
                        editor_id: rec.editor_id.clone(),
                        display_name: display_name
                            .clone()
                            .unwrap_or_else(|| rec.editor_id.clone()),
                        archive_id: archive_id.clone(),
                        summary: summary.clone(),
                        tags: tags.clone(),
                        blocks: blocks.clone(),
                    };
                    if let Some(cid) = archive_id {
                        archive_articles.entry(cid.clone()).or_insert_with(|| asset.clone());
                    }
                    archive_articles.insert(rec.editor_id.clone(), asset);
                }
                ResolvedRecordData::Map {
                    display_name,
                    cell_id,
                    image_path,
                    bounds_world_m,
                    pins,
                } => {
                    world_maps.push(WorldMapAsset {
                        editor_id: rec.editor_id.clone(),
                        display_name: display_name.clone(),
                        cell_id: cell_id.clone(),
                        image_path: image_path.clone(),
                        bounds_world_m: *bounds_world_m,
                        pins: pins.clone(),
                    });
                }
                _ => {}
            }
        }
        let spell_rt = oasis_sim::script_vm::ScriptRuntime::from_assets(scripts)?;
        for s_asset in scripts {
            if s_asset.header.events.iter().any(|e| e == "on_cast") {
                let cfg = if s_asset.header.events.iter().any(|e| e == "spell_config") {
                    spell_rt
                        .call_zero_arg_json(&s_asset.header.id, "spell_config")
                        .ok()
                } else {
                    None
                };
                let p_f32 = |key: &str, fallback: f32| -> f32 {
                    cfg.as_ref()
                        .and_then(|v| v.get(key))
                        .and_then(|v| v.as_f64())
                        .map(|v| v as f32)
                        .unwrap_or(fallback)
                };
                spells.insert(
                    s_asset.header.id.clone(),
                    SpellDef {
                        magicka_cost: p_f32("magicka_cost", 14.0),
                        cooldown_s: p_f32("cooldown_s", 0.55),
                        range_m: p_f32("range_m", 4.0),
                        cone_cos: p_f32("cone_cos", 0.35),
                        impulse: p_f32("impulse", 0.0),
                        lift: p_f32("lift", 0.0),
                        monster_damage: p_f32("monster_damage", 0.0),
                        burst_scale: p_f32("burst_scale", 0.45),
                        effects: Vec::new(),
                    },
                );
            }
        }
        if body_physics_count > 1 {
            return Err(format!(
                "Multiple Physics forms found ({body_physics_count}); exactly one must exist"
            ));
        }
        let softbody_presets = softbody_presets
            .ok_or_else(|| "No Physics form found in compiled world pack".to_string())?;

        let react_raw =
            vfs.read_to_string("meshes/actors/humanoid/physics/reactions.yaml")?;
        let reactions: ReactionsDef = serde_yaml::from_str(&react_raw)
            .map_err(|e| format!("Invalid reactions.yaml: {e}"))?;

        let rules_raw =
            vfs.read_to_string("meshes/actors/humanoid/animations/replacer_rules.yaml")?;
        let rules: ReplacerRulesFile = serde_yaml::from_str(&rules_raw)
            .map_err(|e| format!("Invalid replacer_rules.yaml: {e}"))?;

        let mut referenced_meshes = std::collections::BTreeSet::new();
        for canon in [
            "meshes/actors/humanoid/body_base.glb",
            "meshes/actors/humanoid/body_shell.glb",
            "meshes/actors/humanoid/heads/head_default.glb",
            "meshes/actors/humanoid/eyes/eyes_default.glb",
        ] {
            referenced_meshes.insert(canon.to_string());
        }
        for rec in records.iter().filter(|r| !r.deleted && !r.disabled) {
            match &rec.data {
                ResolvedRecordData::Actor { body_meshes, .. } => {
                    for vp in body_meshes.values() {
                        let t = vp.path().trim();
                        if !t.is_empty() {
                            referenced_meshes.insert(t.to_string());
                        }
                    }
                }
                ResolvedRecordData::Item { mesh_path, worn_mesh_path, .. } => {
                    for opt in [mesh_path.as_deref(), worn_mesh_path.as_deref()] {
                        if let Some(t) = opt.map(str::trim).filter(|s| !s.is_empty()) {
                            referenced_meshes.insert(t.to_string());
                        }
                    }
                }
                ResolvedRecordData::Object { mesh_path, .. }
                | ResolvedRecordData::Prefab { mesh_path, .. } => {
                    if let Some(t) = mesh_path.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                        referenced_meshes.insert(t.to_string());
                    }
                }
                ResolvedRecordData::Monster { mesh_path, .. } => {
                    let t = mesh_path.trim();
                    if !t.is_empty() {
                        referenced_meshes.insert(t.to_string());
                    }
                }
                ResolvedRecordData::Cell { water_pool: Some(wp), .. } => {
                    for flora in &wp.floating_flora {
                        let t = flora.mesh_path.trim();
                        if !t.is_empty() {
                            referenced_meshes.insert(t.to_string());
                        }
                    }
                }
                _ => {}
            }
        }

        let mut clips = BTreeMap::new();
        let mut meshes = BTreeMap::new();
        let mut textures = BTreeMap::new();
        let mut skeletons = BTreeMap::new();
        skeletons.insert("meshes/actors/humanoid/skeleton.glb".to_string(), skeleton.clone());

        for summary in vfs.manifest() {
            let vp = &summary.virtual_path;
            if vp.ends_with("/skeleton.glb") {
                continue;
            } else if vp.contains("/skeleton_") && vp.ends_with(".glb") {
                let bytes = vfs.read_bytes(vp)?;
                let extra_def = SkeletonDef::from_glb_bytes(&bytes)?;
                let extra_skel = CompiledSkeleton::from_def(&extra_def)?;
                skeletons.insert(vp.clone(), extra_skel);
            } else if (vp.starts_with("animations/") && vp.ends_with(".glb")) || vp.ends_with(".anim.glb") {
                let bytes = vfs.read_bytes(vp)?;
                let fname = Path::new(vp)
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("anim");
                let loaded = AnimationClip::from_glb_bytes(&bytes, &skeleton, false)?;
                for mut c in loaded {
                    if c.name.starts_with("anim_") {
                        c.name = fname.to_string();
                    }
                    clips.insert(c.name.clone(), c);
                }
            } else if vp.ends_with(".glb") {
                if vp.starts_with("meshes/actors/") && !referenced_meshes.contains(vp.as_str()) {
                    continue;
                }
                let bytes = vfs.read_bytes(vp)?;
                let parsed = GlbMesh::from_glb_bytes_for_skeleton(&bytes, &skeleton)?;
                meshes.insert(vp.clone(), parsed);
            } else if load_textures && vp.ends_with(".png") {
                let bytes = vfs.read_bytes(vp)?;
                let (width, height, rgba) = decode_png_rgba8(&bytes)?;
                textures.insert(
                    vp.clone(),
                    SkinTextureImage {
                        width,
                        height,
                        rgba,
                    },
                );
            }
        }

        for rec in records.iter().filter(|r| !r.deleted && !r.disabled) {
            match &rec.data {
                ResolvedRecordData::Cell {
                    water_pool: Some(wp),
                    ..
                } => {
                    for flora in &wp.floating_flora {
                        let mp = flora.mesh_path.trim();
                        if !mp.is_empty() && !meshes.contains_key(mp) {
                            let bytes = vfs.read_bytes(mp)?;
                            meshes.insert(mp.to_string(), GlbMesh::from_glb_bytes_for_skeleton(&bytes, &skeleton)?);
                        }
                    }
                }
                ResolvedRecordData::Item {
                    worn_mesh_path,
                    parts,
                    ..
                } => {
                    if let Some(wmp) = worn_mesh_path.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                        if !meshes.contains_key(wmp) {
                            let bytes = vfs.read_bytes(wmp)?;
                            meshes.insert(wmp.to_string(), GlbMesh::from_glb_bytes_for_skeleton(&bytes, &skeleton)?);
                        }
                    }
                    if load_textures {
                        for part in parts.values() {
                            if let Some(dmap) = part.diffuse_map.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
                                if !textures.contains_key(dmap) {
                                    let bytes = vfs.read_bytes(dmap)?;
                                    let (width, height, rgba) = decode_png_rgba8(&bytes)?;
                                    textures.insert(
                                        dmap.to_string(),
                                        SkinTextureImage {
                                            width,
                                            height,
                                            rgba,
                                        },
                                    );
                                }
                            }
                        }
                    }
                }
                _ => {}
            }
        }

        let shader_wgsl = vfs.read_to_string("shaders/elemental_pbr.wgsl")?;
        let shadow_wgsl = vfs.read_to_string("shaders/shadow_depth.wgsl")?;
        let post_wgsl = vfs.read_to_string("shaders/post_tonemap.wgsl")?;
        let hud_wgsl = vfs.read_to_string("shaders/hud_overlay.wgsl")?;
        let controls = vfs
            .read_to_string("interface/controls.yaml")
            .ok()
            .and_then(|raw| serde_yaml::from_str::<ControlScheme>(&raw).ok());
        let selection_cfg = match vfs.read_to_string("interface/selection.yaml") {
            Ok(raw) => serde_yaml::from_str::<SelectionConfig>(&raw)
                .map_err(|e| format!("Invalid interface/selection.yaml: {e}"))?,
            Err(_) => SelectionConfig::default(),
        };
        let dialogue_cam_cfg = match vfs.read_to_string("interface/dialogue_camera.yaml") {
            Ok(raw) => serde_yaml::from_str::<DialogueCameraConfig>(&raw)
                .map_err(|e| format!("Invalid interface/dialogue_camera.yaml: {e}"))?,
            Err(_) => DialogueCameraConfig::default(),
        };
        let audio_mixer = match vfs.read_to_string("interface/audio_mixer.yaml") {
            Ok(raw) => oasis_core::config::AudioMixerConfig::from_yaml_str(&raw)?,
            Err(_) => oasis_core::config::AudioMixerConfig::default(),
        };
        let physics_config = match vfs.read_to_string("interface/physics_config.yaml") {
            Ok(raw) => oasis_core::config::PhysicsConfig::from_yaml_str(&raw)?,
            Err(_) => oasis_core::config::PhysicsConfig::default(),
        };

        Ok(Self {
            meshes,
            textures,
            skeleton,
            skeletons,
            spells,
            magic_effects,
            ammo_items,
            consumables,
            archive_articles,
            world_maps,
            item_archive_ids,
            physics_rig,
            softbody_presets,
            reactions,
            clips,
            rules,
            shader_wgsl,
            shadow_wgsl,
            post_wgsl,
            hud_wgsl,
            controls,
            selection_cfg,
            dialogue_cam_cfg,
            audio_mixer,
            physics_config,
        })
    }

    pub fn ensure_mesh_loaded(&mut self, vfs: &OasisVfs, vp: &str) -> Result<(), String> {
        let key = vp.trim();
        if key.is_empty() || self.meshes.contains_key(key) {
            return Ok(());
        }
        let bytes = vfs.read_bytes(key)?;
        let parsed = GlbMesh::from_glb_bytes_for_skeleton(&bytes, &self.skeleton)?;
        self.meshes.insert(key.to_string(), parsed);
        Ok(())
    }

    pub fn apply_animation_records(
        &mut self,
        vfs: &OasisVfs,
        records: &[oasis_core::records::ResolvedRecord],
    ) -> Result<(), String> {
        for rec in records {
            if rec.deleted || rec.disabled {
                continue;
            }
            if let oasis_core::records::ResolvedRecordData::Animation {
                clip_name,
                duration_s,
                looping,
                clip_path,
                tracks,
                ..
            } = &rec.data
            {
                if !tracks.is_empty() {
                    let mut converted = BTreeMap::new();
                    for (bone, keys) in tracks {
                        converted.insert(
                            bone.clone(),
                            keys.iter()
                                .map(|k| oasis_core::skeleton::BoneKeyframe {
                                    time_s: k.time_s,
                                    rot_deg: k.rot_deg,
                                    rot_quat: k.rot_quat,
                                    pos_offset: k.pos_offset,
                                })
                                .collect(),
                        );
                    }
                    self.clips.insert(
                        clip_name.clone(),
                        AnimationClip {
                            schema_version: 1,
                            name: clip_name.clone(),
                            duration_s: *duration_s,
                            looping: *looping,
                            tracks: converted,
                        },
                    );
                } else if let Some(cp) = clip_path {
                    if !self.clips.contains_key(clip_name) {
                        if cp.ends_with(".glb") {
                            let bytes = vfs.read_bytes(cp)?;
                            let loaded =
                                AnimationClip::from_glb_bytes(&bytes, &self.skeleton, *looping)?;
                            if let Some(mut first) = loaded.into_iter().next() {
                                first.name = clip_name.clone();
                                first.looping = *looping;
                                self.clips.insert(clip_name.clone(), first);
                            }
                        }
                    } else if let Some(existing) = self.clips.get_mut(clip_name) {
                        existing.looping = *looping;
                    }
                }
            }
        }
        Ok(())
    }
}

fn post_activate_program_async(sanctuary_url: String, body_json: String) {
    thread::spawn(move || {
        let trimmed = sanctuary_url
            .trim_start_matches("http://")
            .trim_start_matches("https://");
        let host_port = trimmed.split('/').next().unwrap_or("127.0.0.1:5000");
        if let Ok(mut stream) = TcpStream::connect(host_port) {
            let req = format!(
                "POST /api/oasis/game/activate_program HTTP/1.1\r\nHost: {host_port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body_json.len(),
                body_json
            );
            let _ = stream.write_all(req.as_bytes());
        }
    });
}

impl GameSession {
    pub fn new(
        opak_path: &Path,
        loadorder_path: &Path,
        cell_id: &str,
        sanctuary_url: String,
    ) -> Result<Self, String> {
        Self::new_with_audio(opak_path, loadorder_path, cell_id, sanctuary_url, false)
    }

    pub fn new_with_audio(
        opak_path: &Path,
        loadorder_path: &Path,
        cell_id: &str,
        sanctuary_url: String,
        enable_audio: bool,
    ) -> Result<Self, String> {
        let archive = OpakArchive::open_mmap(opak_path)?;
        let world = SimWorld::from_archive(&archive, cell_id, 42)?;
        let vfs = OasisVfs::from_loadorder(loadorder_path)?;
        let mut audio = crate::audio::AudioEngine::load(
            &vfs,
            &archive.payload.records,
            enable_audio,
        )?;
        audio.transition_to(world.cell.soundscape.as_deref())?;
        let mut assets = LoadedAssets::load_from_vfs(
            &vfs,
            &archive.payload.records,
            &archive.payload.scripts,
            enable_audio,
        )?;
        assets.apply_animation_records(&vfs, &archive.payload.records)?;

        for ent in world.entities.iter().filter(|e| e.kind == "Actor" && !e.body_morphs.is_empty()) {
            let body_path = ent
                .body_meshes
                .get("body")
                .ok_or_else(|| format!("Actor '{}' has body_morphs but no 'body' mesh", ent.ref_id))?;
            let mesh = assets
                .meshes
                .get(body_path)
                .ok_or_else(|| format!("Actor '{}' body mesh '{body_path}' not in VFS", ent.ref_id))?;
            for (name, weight) in &ent.body_morphs {
                if !weight.is_finite() || !(0.0..=1.0).contains(weight) {
                    return Err(format!("Actor '{}' body_morphs '{name}' weight {weight} outside 0..=1", ent.ref_id));
                }
                if !mesh.morph_targets.iter().any(|t| t.name == *name) {
                    let available: Vec<&str> = mesh.morph_targets.iter().map(|t| t.name.as_str()).collect();
                    return Err(format!(
                        "Actor '{}' body_morphs '{name}' not found in '{body_path}' (available: {})",
                        ent.ref_id,
                        available.join(", ")
                    ));
                }
            }
        }

        let mut xpbd = XpbdWorld::new(
            world.cell.bounds_m,
            world.cell.water_pool.clone(),
            &assets.physics_rig,
        );
        xpbd.sanctuary_alcoves = world.cell.cell_editor_id == "sanctuary:cell_sanctuary_pool";
        let mut anim_players = BTreeMap::new();
        let mut reaction_players = BTreeMap::new();
        let mut active_seat_y = BTreeMap::new();
        let mut actor_measured_regions = BTreeMap::new();
        let mut actor_wade_states = BTreeMap::new();

        for ent in &world.entities {
            if ent.kind == "Actor" {
                let is_player = ent.ref_id == world.player_ref_id.as_str();
                actor_wade_states.insert(
                    ent.ref_id.clone(),
                    ActorWadeState {
                        was_in_pool: false,
                        prev_pos: ent.position,
                        timer_s: 0.0,
                        prev_wet: false,
                    },
                );
                let actor_skel = assets.skeleton_for(ent.skeleton_path.as_deref());
                xpbd.add_actor_rig(
                    &ent.ref_id,
                    ent.position,
                    ent.rotation_deg[1],
                    ent.scale,
                    is_player,
                    ent.mass_kg,
                    actor_skel,
                    &assets.physics_rig,
                );
                if let Some(body_path) = ent.body_meshes.get("body") {
                    if let Some(mesh) = assets.meshes.get(body_path) {
                        let morphed = mesh.evaluate_morph_weights(&ent.body_morphs);
                        let is_female = ent.sex.as_deref() == Some("female");
                        actor_measured_regions.insert(
                            ent.ref_id.clone(),
                            measure_morphed_actor_regions(&morphed, is_female),
                        );
                    }
                }
                anim_players.insert(ent.ref_id.clone(), AnimGraphPlayer::default());
                reaction_players.insert(ent.ref_id.clone(), ReactionPlayer::new());
                if !is_player && ent.posture.starts_with("sitting") {
                    active_seat_y.insert(ent.ref_id.clone(), 0.19);
                }
            } else if world.colliders.iter().any(|collider| collider.ref_id == ent.ref_id) {
                for collider in world
                    .colliders
                    .iter()
                    .filter(|collider| collider.ref_id == ent.ref_id)
                {
                    let def = collider.definition;
                    let (position, rotation, shape) = resolve_placed_collider(collider);
                    let mode = match def.mode {
                        ColliderMode::Static => XpbdColliderMode::Static,
                        ColliderMode::Dynamic => XpbdColliderMode::Dynamic,
                        ColliderMode::Kinematic => XpbdColliderMode::Kinematic,
                    };
                    xpbd.add_authored_collider(
                        &ent.ref_id,
                        position,
                        rotation,
                        shape,
                        mode,
                        ent.mass_kg,
                        ent.volume_m3,
                        def.friction,
                        def.restitution,
                    );
                    if mode == XpbdColliderMode::Static {
                        match shape {
                            XpbdShape::Box { half_extents } => {
                                let axes = [
                                    quat_rotate_vec3(rotation, [1.0, 0.0, 0.0]),
                                    quat_rotate_vec3(rotation, [0.0, 1.0, 0.0]),
                                    quat_rotate_vec3(rotation, [0.0, 0.0, 1.0]),
                                ];
                                let half = std::array::from_fn(|axis| {
                                    axes[0][axis].abs() * half_extents[0]
                                        + axes[1][axis].abs() * half_extents[1]
                                        + axes[2][axis].abs() * half_extents[2]
                                });
                                xpbd.static_obstacles.push(StaticObstacle::Box {
                                    center: position,
                                    half,
                                });
                            }
                            XpbdShape::Capsule {
                                half_height,
                                radius,
                            } => xpbd.static_obstacles.push(StaticObstacle::Cylinder {
                                center: position,
                                radius,
                                half_height: half_height + radius,
                            }),
                            XpbdShape::RoundCushion { radius, half_thickness } => {
                                xpbd.static_obstacles.push(StaticObstacle::Cylinder {
                                    center: position,
                                    radius,
                                    half_height: half_thickness,
                                });
                            }
                        }
                    }
                }
            } else if ent.base_editor_id == "sanctuary:object_basalt_pillar" {
                xpbd.static_obstacles.push(StaticObstacle::Cylinder {
                    center: ent.position,
                    radius: 0.48 * ent.scale,
                    half_height: 2.6 * ent.scale,
                });
            } else if ent.base_editor_id == "sanctuary:object_ember_brazier" {
                xpbd.static_obstacles.push(StaticObstacle::Cylinder {
                    center: [ent.position[0], ent.position[1] + 0.52 * ent.scale, ent.position[2]],
                    radius: 0.36 * ent.scale,
                    half_height: 0.52 * ent.scale,
                });
            } else if ent.base_editor_id == "sanctuary:object_stone_door" {
                // Flanking stone jambs always block; the gate leaves block only
                // while the door is shut. Toggling [E] swings the leaves and
                // lets the player walk straight through the doorway — the
                // opening is a collision change, not a teleport.
                for (center, half) in stone_door_jamb_boxes(ent.position, ent.rotation_deg[1], ent.scale) {
                    xpbd.static_obstacles.push(StaticObstacle::Box { center, half });
                }
                if !ent.state_open {
                    let (center, half) = stone_door_leaf_box(ent.position, ent.rotation_deg[1], ent.scale);
                    xpbd.static_obstacles.push(StaticObstacle::Box { center, half });
                }
            } else if (ent.kind == "Object" || ent.kind.starts_with("Prefab:"))
                && oasis_core::records::collision::blocks_nav(ent.collision_flags, ent.state_open)
            {
                let yaw_q = oasis_core::records::collision::yaw_quadrant(ent.rotation_deg[1]);
                let (mut hx, mut hz) = (
                    ent.dimensions_m[0] * 0.5 * ent.scale,
                    ent.dimensions_m[2] * 0.5 * ent.scale,
                );
                if yaw_q % 2 == 1 {
                    std::mem::swap(&mut hx, &mut hz);
                }
                let hy = ent.dimensions_m[1] * 0.5 * ent.scale;
                xpbd.static_obstacles.push(StaticObstacle::Box {
                    center: [ent.position[0], ent.position[1] + hy, ent.position[2]],
                    half: [hx.max(0.08), hy.max(0.08), hz.max(0.08)],
                });
            } else if ent
                .activators
                .iter()
                .any(|a| a.kind == ActivatorKind::Pickup)
            {
                let xmat = XpbdElementalMat::from_ratios(
                    ent.material.metallic,
                    ent.material.mineral_ratio,
                    ent.material.fiber_ratio,
                    ent.material.organic_ratio,
                );
                let is_shield_prop = ent
                    .activators
                    .iter()
                    .any(|a| a.weapon_class == Some(WeaponClass::Shield));
                if !is_shield_prop
                    && (ent.activators.iter().any(|a| a.equip_slot.is_some())
                        || ent.dimensions_m[1] > ent.dimensions_m[0] * 2.2)
                {
                    let half_h = (ent.dimensions_m[1] * 0.42 * ent.scale).max(0.15);
                    let radius = (ent.dimensions_m[0] * 0.24 * ent.scale).max(0.045);
                    xpbd.add_dynamic_capsule_with_mat(
                        &ent.ref_id,
                        ent.position,
                        ent.rotation_quat,
                        half_h,
                        radius,
                        ent.mass_kg,
                        ent.volume_m3,
                        xmat,
                    );
                } else if ent.base_editor_id == "sanctuary:item_plush_cushion"
                    || ent.dimensions_m[1] < ent.dimensions_m[0] * 0.55
                {
                    let radius = (ent.dimensions_m[0] * 0.5 * ent.scale).max(0.12);
                    let half_thick = (ent.dimensions_m[1] * 0.5 * ent.scale).max(0.05);
                    xpbd.add_dynamic_cushion_with_mat(
                        &ent.ref_id,
                        ent.position,
                        ent.rotation_quat,
                        radius,
                        half_thick,
                        ent.mass_kg,
                        ent.volume_m3,
                        xmat,
                    );
                } else {
                    let half = [
                        (ent.dimensions_m[0] * 0.5 * ent.scale).max(0.06),
                        (ent.dimensions_m[1] * 0.5 * ent.scale).max(0.06),
                        (ent.dimensions_m[2] * 0.5 * ent.scale).max(0.06),
                    ];
                    xpbd.add_dynamic_box_with_mat(
                        &ent.ref_id,
                        ent.position,
                        ent.rotation_quat,
                        half,
                        ent.mass_kg,
                        ent.volume_m3,
                        xmat,
                    );
                }
            }
        }

        let mounted_display_items = world
            .entities
            .iter()
            .filter_map(|mount| {
                let anchor = display_mount_anchor(mount)?;
                display_mount_occupant_ref(&world.entities, anchor, &BTreeSet::new())
            })
            .collect::<BTreeSet<_>>();
        for ref_id in mounted_display_items {
            xpbd.set_prop_active(&ref_id, false);
        }

        let input = InputState::from_control_scheme(assets.controls.as_ref());
        let object_open_audio_states: BTreeMap<String, bool> = world
            .entities
            .iter()
            .map(|entity| (entity.ref_id.clone(), entity.state_open))
            .collect();
        let door_open_states_init: BTreeMap<String, bool> = world
            .entities
            .iter()
            .filter(|e| e.base_editor_id == "sanctuary:object_stone_door" && e.state_open)
            .map(|e| (e.ref_id.clone(), true))
            .collect();
        let has_sanctuary_kit = assets.consumables.contains_key("core:item_potion_health")
            || world.cell.cell_editor_id.starts_with("sanctuary:");
        let knows_force_pulse =
            has_sanctuary_kit && assets.spells.contains_key(FORCE_PULSE_SPELL_ID);
        let mut tween_ui = crate::tween_ui::TweenUiState::default();
        if knows_force_pulse {
            tween_ui.quick_slots[0] = Some(crate::tween_ui::QuickBinding::SpellForcePulse {
                hand: EquipHand::Right,
            });
            tween_ui.active_quick_slot = Some(0);
        }
        Ok(Self {
            world,
            assets,
            audio,
            input,
            camera: PlayerCamera::default(),
            player_vel_y: 0.0,
            player_grounded: true,
            player_moving: false,
            player_sprinting: false,
            roofs_hidden: false,
            hands: PlayerHands::default(),
            player_wearing_wrap: false,
            picked_up_items: BTreeSet::new(),
            hidden_objects: BTreeSet::new(),
            tdm: TdmState::default(),
            selection: SelectionState::default(),
            behavior: BehaviorSystem::default(),
            active_prompt: None,
            sanctuary_url,
            time_s: 0.0,
            sim_tick_accum_s: 0.0,
            xpbd,
            anim_players,
            reaction_players,
            actor_measured_regions,
            actor_palettes: BTreeMap::new(),
            actor_head_world: BTreeMap::new(),
            first_person_head_local: [0.0, 1.57, 0.0],
            actor_equipped_draws: Vec::new(),
            actor_spell_orbs: Vec::new(),
            viewport_size: [1600, 900],
            activate_hold_s: 0.0,
            activate_consumed_grab: false,
            grab_latched: false,
            grab_dist: 1.6,
            player_was_in_pool: false,
            wade_prev_pos: [0.0; 3],
            wade_timer_s: 0.0,
            actor_wade_states,
            actor_water_ripple: BTreeMap::new(),
            actor_prev_world_pos: BTreeMap::new(),
            active_seat_y,
            active_seat_yaw_deg: BTreeMap::new(),
            cloth_morph_key_buf: String::with_capacity(64),
            cloth_full_key_buf: String::with_capacity(128),
            morphed_skeleton_cache: BTreeMap::new(),
            status_flash: None,
            door_open_states: door_open_states_init,
            lmb_hold_s: 0.0,
            rmb_hold_s: 0.0,
            swing_timer_s: 0.0,
            swing_hit_applied: false,
            swing_is_heavy: false,
            swing_weapon_mass_kg: 2.0,
            active_swing_kind: MeleeAttackKind::SwipeRight,
            active_swing_hand: EquipHand::Right,
            active_swing_is_bash: false,
            power_attack_dir: PowerAttackDir::Standing,
            melee_queued: None,
            bow_phase: BowDrawPhase::Idle,
            bow_draw_s: 0.0,
            bow_cancelled_wait_release: false,
            block_weight: 0.0,
            bump_cooldown_s: 0.0,
            last_impact_vy: 0.0,
            prev_player_wet: false,
            pop_bursts: Vec::new(),
            last_player_hand_world: [0.0, 1.05, 0.0],
            last_player_left_hand_world: [0.0, 1.05, 0.0],
            last_player_heart_world: [0.0, 1.28, 4.2],
            flying_arrows: Vec::new(),
            nocked_arrow: None,
            tween_ui,
            inventory_weapons: Vec::new(),
            ammo_inventory: if has_sanctuary_kit {
                BTreeMap::from([("core:proj_wooden_arrow".to_string(), 5)])
            } else {
                BTreeMap::new()
            },
            arrow_recovery_bonus: 0.0,
            consumable_inventory: if has_sanctuary_kit {
                BTreeMap::from([
                    ("core:item_potion_health".to_string(), 2),
                    ("core:item_potion_magic".to_string(), 2),
                    ("core:item_potion_stamina".to_string(), 2),
                    ("core:item_potion_eagle_eye".to_string(), 1),
                    ("core:item_spellbook_mend".to_string(), 1),
                    ("core:item_poison_venom".to_string(), 3),
                ])
            } else {
                BTreeMap::new()
            },
            active_stat_bonuses: Vec::new(),
            known_spells: if knows_force_pulse {
                vec![FORCE_PULSE_SPELL_ID.to_string()]
            } else {
                Vec::new()
            },
            weapon_poisons: BTreeMap::new(),
            spell_cooldown_s: 0.0,
            left_cast_pulse_s: 0.0,
            right_cast_pulse_s: 0.0,
            time_of_day_h: 12.0,
            opak_path: opak_path.to_path_buf(),
            loadorder_path: loadorder_path.to_path_buf(),
            save_dir: opak_path
                .parent()
                .map(|p| p.join("saves"))
                .unwrap_or_else(|| std::path::PathBuf::from("data/oasis/saves")),
            opak_mtime: std::fs::metadata(opak_path).and_then(|m| m.modified()).ok(),
            assets_generation: 0,
            audio_enabled: enable_audio,
            foot_contact_states: BTreeMap::new(),
            object_open_audio_states,
        })
    }

    fn slot_path(&self, slot: &str) -> std::path::PathBuf {
        let clean: String = slot
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
            .collect();
        let name = if clean.is_empty() { "quicksave" } else { &clean };
        self.save_dir.join(format!("{name}.osav"))
    }

    pub fn quicksave(&mut self, slot: &str) -> Result<std::path::PathBuf, String> {
        let path = self.slot_path(slot);
        let delta = self.world.capture_save_delta();
        delta.save_to_path(&path)?;
        self.status_flash = Some((format!("Saved ({slot})"), 1.6));
        Ok(path)
    }

    pub fn quickload(&mut self, slot: &str) -> Result<(), String> {
        let path = self.slot_path(slot);
        let delta = oasis_core::save::SaveDelta::load_from_path(&path)?;
        if self.world.cell.cell_editor_id != delta.cell_id {
            self.transition_to_cell(&delta.cell_id, None, None)?;
        }
        self.world.apply_save_delta(&delta)?;
        self.status_flash = Some((format!("Loaded ({slot})"), 1.6));
        Ok(())
    }

    pub fn transition_to_cell(
        &mut self,
        target_cell: &str,
        spawn_pos: Option<[f32; 3]>,
        yaw_deg: Option<f32>,
    ) -> Result<(), String> {
        let archive = OpakArchive::open_mmap(&self.opak_path)?;
        self.world
            .transition_to_cell(&archive, target_cell, spawn_pos, yaw_deg)?;
        let _ = self.audio.transition_to(self.world.cell.soundscape.as_deref());
        if self.audio_enabled && self.assets.textures.is_empty() {
            if let Ok(vfs) = OasisVfs::from_loadorder(&self.loadorder_path) {
                for summary in vfs.manifest() {
                    let vp = &summary.virtual_path;
                    if vp.ends_with(".png") {
                        if let Ok(bytes) = vfs.read_bytes(vp) {
                            if let Ok((width, height, rgba)) = decode_png_rgba8(&bytes) {
                                self.assets.textures.insert(
                                    vp.clone(),
                                    SkinTextureImage { width, height, rgba },
                                );
                            }
                        }
                    }
                }
            }
        }
        self.assets_generation = self.assets_generation.wrapping_add(1);
        self.selection.focused = None;
        self.grab_latched = false;
        self.status_flash = Some((format!("Entered {target_cell}"), 2.0));
        Ok(())
    }

    pub fn reload_opak(&mut self) -> Result<String, String> {
        let delta = self.world.capture_save_delta();
        let archive = OpakArchive::open_mmap(&self.opak_path)?;
        let vfs = OasisVfs::from_loadorder(&self.loadorder_path)?;
        let mut assets = LoadedAssets::load_from_vfs(
            &vfs,
            &archive.payload.records,
            &archive.payload.scripts,
            self.audio_enabled,
        )?;
        assets.apply_animation_records(&vfs, &archive.payload.records)?;
        let mut fresh_world =
            SimWorld::from_archive(&archive, &delta.cell_id, self.world.seed)?;
        fresh_world.apply_save_delta(&delta)?;
        self.world = fresh_world;
        self.assets = assets;
        self.morphed_skeleton_cache.clear();
        self.assets_generation = self.assets_generation.wrapping_add(1);
        self.opak_mtime = std::fs::metadata(&self.opak_path)
            .and_then(|m| m.modified())
            .ok();
        let _ = self.audio.transition_to(self.world.cell.soundscape.as_deref());
        self.status_flash = Some(("Reloaded world.opak".to_string(), 1.8));
        Ok(self.world.cell.cell_editor_id.clone())
    }

    fn reset_melee_combo(&mut self) {
        self.tdm.combo_step_r = 0;
        self.tdm.combo_step_l = 0;
        self.tdm.combo_step_2h = 0;
        self.tdm.combo_window_s = 0.0;
    }

    fn equipped_weapon_for_hand(&self, hand: EquipHand) -> Option<EquippedWeapon> {
        match hand {
            EquipHand::TwoHand => self.hands.two_handed.clone(),
            EquipHand::Left => match &self.hands.left {
                Some(HandItem::Weapon(w)) if !w.is_shield() => Some(w.clone()),
                _ => None,
            },
            EquipHand::Right => match &self.hands.right {
                Some(HandItem::Weapon(w)) if !w.is_shield() => Some(w.clone()),
                _ => None,
            },
        }
    }

    fn start_melee_swing(
        &mut self,
        hand: EquipHand,
        eq: &EquippedWeapon,
        wants_power: bool,
        p_dir: PowerAttackDir,
        _was_chained: bool,
    ) {
        let stam_cost = if eq.is_heavy() { 28.0 } else { 22.0 };
        let actual_power = wants_power && self.world.player_sp > 0.5;
        if actual_power {
            self.world.player_sp = (self.world.player_sp - stam_cost).max(0.0);
            self.world.player_sp_regen_delay_s = 0.70;
        }
        self.swing_is_heavy = actual_power;
        self.active_swing_is_bash = false;
        self.power_attack_dir = if actual_power {
            p_dir
        } else {
            PowerAttackDir::Standing
        };
        self.melee_queued = None;
        self.swing_weapon_mass_kg = eq.mass_kg;
        self.active_swing_hand = hand;

        let (clip_name, kind, base_speed) = if eq.is_heavy() || hand == EquipHand::TwoHand {
            let step = self.tdm.combo_step_2h;
            self.tdm.combo_step_2h = (step + 1) % 2;
            if step == 1 {
                ("attack_2h_rev", MeleeAttackKind::SwipeLeft, 1.0_f32)
            } else {
                ("attack_2h", MeleeAttackKind::SwipeRight, 1.0_f32)
            }
        } else if hand == EquipHand::Left {
            let step = self.tdm.combo_step_l;
            self.tdm.combo_step_l = (step + 1) % 2;
            if step == 1 {
                ("attack_1h_l_2", MeleeAttackKind::SwipeRight, 1.48_f32)
            } else {
                ("attack_1h_l", MeleeAttackKind::SwipeLeft, 1.32_f32)
            }
        } else {
            let step = self.tdm.combo_step_r;
            self.tdm.combo_step_r = (step + 1) % 2;
            if step == 1 {
                ("attack_1h_r_2", MeleeAttackKind::SwipeLeft, 1.48_f32)
            } else {
                ("attack_1h_r", MeleeAttackKind::SwipeRight, 1.32_f32)
            }
        };

        let anim_speed = if actual_power {
            if matches!(clip_name, "attack_1h_r_2" | "attack_1h_l_2") {
                0.95_f32
            } else {
                0.80_f32
            }
        } else {
            base_speed
        };
        self.active_swing_kind = if actual_power
            && matches!(self.power_attack_dir, PowerAttackDir::Forward | PowerAttackDir::Sprint)
        {
            MeleeAttackKind::SprintJab
        } else {
            kind
        };
        let raw_dur = self
            .assets
            .clips
            .get(clip_name)
            .map(|c| c.duration_s)
            .unwrap_or(1.1);
        let clip_dur = (raw_dur / anim_speed).clamp(0.36, 1.45);
        self.tdm.swing_total_s = clip_dur;
        self.swing_timer_s = clip_dur;
        self.tdm.combo_window_s = 0.65;
        self.swing_hit_applied = false;
        if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
            // Smooth 0.09s overlay fade-in so chained strikes flow seamlessly instead of popping
            ap.trigger_action_chained(clip_name, !self.player_moving, false, false);
            ap.set_overlay_speed(anim_speed);
        }
        if actual_power || eq.is_heavy() {
            if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                let w_scale = 1.0 + (eq.mass_kg / 8.0).clamp(0.0, 0.9);
                let mult = if actual_power { 1.0 } else { 0.65 };
                if let Some(imp) =
                    rp.trigger(&self.assets.reactions, ReactionEvent::HeavySwing, w_scale * mult, [0.0, 0.0, 1.0])
                {
                    if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                        self.xpbd.add_actor_impact(pai, imp);
                    }
                }
            }
        }
    }

    pub fn add_ammo(&mut self, projectile_id: &str, count: u32) -> u32 {
        let entry = self.ammo_inventory.entry(projectile_id.to_string()).or_insert(0);
        *entry = entry.saturating_add(count);
        *entry
    }

    pub fn effective_arrow_recovery_chance(&self, base_chance: f32) -> f32 {
        let timed: f32 = self
            .active_stat_bonuses
            .iter()
            .filter(|b| b.key == "arrow_recovery_chance")
            .map(|b| b.magnitude)
            .sum();
        (base_chance + self.arrow_recovery_bonus + timed).clamp(0.0, 1.0)
    }

    pub fn use_consumable_on_player(&mut self, item_id: &str) -> Result<String, String> {
        let have = self.consumable_inventory.get(item_id).copied().unwrap_or(0);
        if have == 0 {
            return Err(format!("No '{item_id}' in inventory"));
        }
        let asset = self
            .assets
            .consumables
            .get(item_id)
            .ok_or_else(|| format!("Unknown consumable '{item_id}'"))?
            .clone();

        let (msg, sfx_cat) = match asset.spec.kind {
            oasis_core::records::ConsumableKind::Potion => {
                if !asset.scripts.is_empty() {
                    for att in &asset.scripts {
                        if !self.world.script_runtime.has_fn(&att.id, "on_use") {
                            continue;
                        }
                        let writes = self.world.script_runtime.call_event(
                            &att.id,
                            "on_use",
                            att.params.clone(),
                            BTreeMap::new(),
                        )?;
                        for w in writes {
                            match w.field.as_str() {
                                "restore_pool" => {
                                    let pool = w.value.get("pool").and_then(|v| v.as_str()).unwrap_or("health");
                                    let mag = w.value.get("magnitude").and_then(|v| v.as_f64()).unwrap_or(0.0) as f32;
                                    match pool {
                                        "magicka" => {
                                            self.world.player_mp = (self.world.player_mp + mag).min(self.world.player_max_mp);
                                        }
                                        "stamina" => {
                                            self.world.player_sp = (self.world.player_sp + mag).min(self.world.player_max_sp);
                                        }
                                        _ => {
                                            self.world.player_hp = (self.world.player_hp + mag).min(self.world.player_max_hp);
                                        }
                                    }
                                }
                                "stat_bonus" => {
                                    let key = w.value.get("key").and_then(|v| v.as_str()).unwrap_or("").to_string();
                                    let mag = w.value.get("magnitude").and_then(|v| v.as_f64()).unwrap_or(0.0) as f32;
                                    let dur = w.value.get("duration_s").and_then(|v| v.as_f64()).unwrap_or(0.0) as f32;
                                    if !key.is_empty() && dur > 0.0 {
                                        self.active_stat_bonuses.push(TimedStatBonus {
                                            key,
                                            magnitude: mag,
                                            remaining_s: dur,
                                        });
                                    }
                                }
                                _ => {}
                            }
                        }
                    }
                } else {
                    for entry in &asset.spec.effects {
                        match self.assets.magic_effects.get(&entry.effect_id) {
                            Some(oasis_core::records::MagicEffectArchetype::RestoreHealth) => {
                                self.world.player_hp =
                                    (self.world.player_hp + entry.magnitude).min(self.world.player_max_hp);
                            }
                            Some(oasis_core::records::MagicEffectArchetype::RestoreMagicka) => {
                                self.world.player_mp =
                                    (self.world.player_mp + entry.magnitude).min(self.world.player_max_mp);
                            }
                            Some(oasis_core::records::MagicEffectArchetype::RestoreStamina) => {
                                self.world.player_sp =
                                    (self.world.player_sp + entry.magnitude).min(self.world.player_max_sp);
                            }
                            _ => {
                                if let Some(key) = &asset.spec.stat_bonus_key {
                                    if entry.duration_s > 0.0 {
                                        self.active_stat_bonuses.push(TimedStatBonus {
                                            key: key.clone(),
                                            magnitude: entry.magnitude,
                                            remaining_s: entry.duration_s,
                                        });
                                    }
                                }
                            }
                        }
                    }
                }
                (format!("Drank {}", asset.display_name), "potion_drink")
            }
            oasis_core::records::ConsumableKind::SpellBook => {
                let mut learned: Option<String> = None;
                for att in &asset.scripts {
                    if !self.world.script_runtime.has_fn(&att.id, "on_use") {
                        continue;
                    }
                    let writes = self.world.script_runtime.call_event(
                        &att.id,
                        "on_use",
                        att.params.clone(),
                        BTreeMap::new(),
                    )?;
                    if let Some(id_val) = writes
                        .into_iter()
                        .find(|w| w.field == "teach_spell")
                        .and_then(|w| w.value.as_str().map(|s| s.to_string()))
                    {
                        learned = Some(id_val);
                        break;
                    }
                }
                let spell_id = match learned.or_else(|| asset.spec.teaches_spell_id.clone()) {
                    Some(id) => id,
                    None => return Err(format!("SpellBook '{item_id}' has no teaches_spell_id")),
                };
                if self.known_spells.iter().any(|s| s == &spell_id) {
                    return Err(format!("Already know spell '{spell_id}'"));
                }
                self.known_spells.push(spell_id.clone());
                (format!("Learned {spell_id} (tome consumed)"), "page_turn")
            }
            oasis_core::records::ConsumableKind::Poison => {
                let weapon = self
                    .hands
                    .primary_drawn_weapon()
                    .ok_or_else(|| "Equip a weapon first to apply poison".to_string())?
                    .clone();
                let mut script_dmg: Option<f32> = None;
                for att in &asset.scripts {
                    if !self.world.script_runtime.has_fn(&att.id, "on_use") {
                        continue;
                    }
                    let writes = self.world.script_runtime.call_event(
                        &att.id,
                        "on_use",
                        att.params.clone(),
                        BTreeMap::new(),
                    )?;
                    if let Some(v) = writes
                        .into_iter()
                        .find(|w| w.field == "weapon_poison")
                        .and_then(|w| w.value.as_f64())
                        .map(|v| v as f32)
                    {
                        script_dmg = Some(v);
                        break;
                    }
                }
                let bonus_dmg = script_dmg
                    .or_else(|| asset.spec.effects.first().map(|e| e.magnitude))
                    .unwrap_or(10.0);
                let max_charges = asset.spec.max_hold_stack.max(1);
                let stack = self
                    .weapon_poisons
                    .entry(weapon.ref_id.clone())
                    .or_insert(WeaponPoisonStack {
                        item_id: item_id.to_string(),
                        charges: 0,
                        max_charges,
                        bonus_damage: bonus_dmg,
                    });
                if stack.charges >= stack.max_charges {
                    return Err(format!(
                        "Weapon already coated with max poison charges ({}/{})",
                        stack.charges, stack.max_charges
                    ));
                }
                stack.item_id = item_id.to_string();
                stack.charges += 1;
                stack.bonus_damage = bonus_dmg;
                (
                    format!("Coated weapon with {} ({}/{})", asset.display_name, stack.charges, stack.max_charges),
                    "equip",
                )
            }
        };

        if have <= 1 {
            self.consumable_inventory.remove(item_id);
        } else {
            self.consumable_inventory.insert(item_id.to_string(), have - 1);
        }
        self.spawn_pop_burst(self.last_player_heart_world, true, 0.80);
        let p_pos = self.current_player_pos();
        let _ = self.audio.play_category(sfx_cat, p_pos, p_pos);
        Ok(msg)
    }

    pub fn spawn_hand_pop(&mut self, hand: EquipHand, is_pickup: bool, scale: f32) {
        match hand {
            EquipHand::Left => {
                self.spawn_pop_burst(self.last_player_left_hand_world, is_pickup, scale);
            }
            EquipHand::Right => {
                self.spawn_pop_burst(self.last_player_hand_world, is_pickup, scale);
            }
            EquipHand::TwoHand => {
                self.spawn_pop_burst(self.last_player_left_hand_world, is_pickup, scale * 0.92);
                self.spawn_pop_burst(self.last_player_hand_world, is_pickup, scale * 0.92);
            }
        }
    }

    pub fn spawn_active_hands_pop(&mut self, is_pickup: bool, scale: f32) {
        if self.hands.two_handed.is_some() {
            self.spawn_hand_pop(EquipHand::TwoHand, is_pickup, scale);
            return;
        }
        let has_l = self.hands.left.is_some();
        let has_r = self.hands.right.is_some();
        if has_l {
            self.spawn_hand_pop(EquipHand::Left, is_pickup, scale);
        }
        if has_r {
            self.spawn_hand_pop(EquipHand::Right, is_pickup, scale);
        }
    }

    fn hang_weapon_on_display_mount(&mut self, mount_ref_id: &str, weapon: &EquippedWeapon) {
        if !self.hands.is_weapon_drawn(&weapon.ref_id) {
            self.status_flash = Some(("Draw the weapon before hanging it".to_string(), 1.4));
            return;
        }

        let mount_pose = self
            .world
            .entities
            .iter()
            .find(|ent| ent.ref_id == mount_ref_id)
            .and_then(|mount| {
                display_mount_anchor(mount).map(|anchor| (anchor, mount.rotation_deg))
            });
        let Some((anchor, rotation_deg)) = mount_pose else {
            self.status_flash = Some(("This display mount is unavailable".to_string(), 1.4));
            return;
        };
        if display_mount_occupant_ref(&self.world.entities, anchor, &self.picked_up_items)
            .is_some_and(|occupant| occupant != weapon.ref_id)
        {
            self.status_flash = Some(("This display mount is occupied".to_string(), 1.4));
            return;
        }

        let Some(item_idx) = self
            .world
            .entities
            .iter()
            .position(|ent| ent.ref_id == weapon.ref_id && ent.kind == "Weapon")
        else {
            self.status_flash = Some(("This weapon is unavailable".to_string(), 1.4));
            return;
        };
        let display_name = self.world.entities[item_idx].display_name.clone();
        let rotation_quat = quat_from_euler_xyz_deg(rotation_deg);
        let item = &mut self.world.entities[item_idx];
        item.position = anchor;
        item.rotation_deg = rotation_deg;
        item.rotation_quat = rotation_quat;

        let pop_hand = if self
            .hands
            .two_handed
            .as_ref()
            .is_some_and(|held| held.ref_id == weapon.ref_id)
        {
            Some(EquipHand::TwoHand)
        } else if matches!(
            &self.hands.left,
            Some(HandItem::Weapon(held)) if held.ref_id == weapon.ref_id
        ) {
            Some(EquipHand::Left)
        } else if matches!(
            &self.hands.right,
            Some(HandItem::Weapon(held)) if held.ref_id == weapon.ref_id
        ) {
            Some(EquipHand::Right)
        } else {
            None
        };
        self.hands.remove_weapon_ref(&weapon.ref_id);
        self.inventory_weapons
            .retain(|entry| entry.ref_id != weapon.ref_id);
        self.picked_up_items.remove(&weapon.ref_id);
        self.xpbd.set_prop_active(&weapon.ref_id, false);
        if let Some(hand) = pop_hand {
            self.spawn_hand_pop(hand, false, 1.05);
        }
        self.status_flash = Some((format!("Hung {display_name} on the mount"), 1.4));
    }

    /// Toggle a stone door's open state: flips the entity flag (collision
    /// reads it) and records runtime state for the toggle handler. Placement
    /// YAML may seed a door with `state_open: true`.
    pub fn set_door_open(&mut self, ref_id: &str, open: bool) -> bool {
        let Some((p, yaw_deg, s)) = self
            .world
            .entities
            .iter_mut()
            .find(|e| e.ref_id == ref_id)
            .map(|ent| {
                ent.state_open = open;
                (ent.position, ent.rotation_deg[1], ent.scale)
            })
        else {
            return false;
        };
        self.door_open_states.insert(ref_id.to_string(), open);
        let (leaf_center, leaf_half) = stone_door_leaf_box(p, yaw_deg, s);
        self.xpbd.static_obstacles.retain(|obs| {
            !matches!(
                *obs,
                StaticObstacle::Box { center, half }
                    if (center[0] - leaf_center[0]).abs() < 1e-3
                        && (center[1] - leaf_center[1]).abs() < 1e-3
                        && (center[2] - leaf_center[2]).abs() < 1e-3
                        && (half[0] - leaf_half[0]).abs() < 1e-3
                        && (half[2] - leaf_half[2]).abs() < 1e-3
            )
        });
        if !open {
            self.xpbd.static_obstacles.push(StaticObstacle::Box {
                center: leaf_center,
                half: leaf_half,
            });
        }
        open
    }

    pub fn spawn_pop_burst(&mut self, pos: [f32; 3], is_pickup: bool, scale: f32) {
        if self.pop_bursts.len() >= 8 {
            self.pop_bursts.remove(0);
        }
        self.pop_bursts.push(PopBurst {
            pos,
            age_s: 0.0,
            duration_s: 0.28,
            color_rgb: if is_pickup {
                [1.0, 0.88, 0.52]
            } else {
                [0.62, 0.92, 1.0]
            },
            scale,
        });
        if scale >= 0.3 {
            let listener = self.current_player_pos();
            let _ = self.audio.play_category("pop", pos, listener);
        }
    }

    pub(crate) fn camera_forward(&self) -> [f32; 3] {
        let (sy, cy) = self.camera.yaw.sin_cos();
        let (sp, cp) = self.camera.pitch.sin_cos();
        [sy * cp, sp, cy * cp]
    }

    pub(crate) fn current_player_pos(&self) -> [f32; 3] {
        self.world
            .entities
            .iter()
            .find(|e| e.ref_id == self.world.player_ref_id.as_str())
            .map(|e| e.position)
            .unwrap_or([0.0, 0.0, 4.2])
    }

    fn toggle_candle_emitter(
        &mut self,
        light_ref_id: &str,
        emitter_ref_id: &str,
    ) -> Result<bool, String> {
        let matches = self
            .world
            .lights
            .iter()
            .enumerate()
            .filter_map(|(index, light)| (light.source_ref_id == light_ref_id).then_some(index))
            .collect::<Vec<_>>();
        if matches.len() != 1 {
            return Err(format!(
                "Expected one light from '{light_ref_id}', found {}",
                matches.len()
            ));
        }

        let enabled = !self.world.lights[matches[0]].enabled;
        self.world
            .particles
            .set_emitter_enabled(emitter_ref_id, enabled)?;
        self.world.lights[matches[0]].enabled = enabled;
        Ok(enabled)
    }

    pub(crate) fn toggle_brazier(
        &mut self,
        light_ref_id: &str,
        emitter_ref_ids: &[String],
    ) -> Result<bool, String> {
        let enabled = self.toggle_candle_emitter(light_ref_id, emitter_ref_ids.first().ok_or(
            "Brazier toggle needs at least one target emitter ref",
        )?)?;
        for emitter_ref_id in &emitter_ref_ids[1..] {
            self.world
                .particles
                .set_emitter_enabled(emitter_ref_id, enabled)?;
        }
        Ok(enabled)
    }

    /// Run every interact-script attached to an entity and consume writes:
    /// light_enabled / emitter_enabled route through the light+emitter toggles,
    /// action_warm_hands warms the player only when facing the heat anchor.
    pub(crate) fn run_activator_scripts(&mut self, host_ref_id: &str, warm_anchor: Option<[f32; 3]>) {
        let Some(host) = self.world.entities.iter().find(|e| e.ref_id == host_ref_id) else {
            return;
        };
        let atts = host.scripts.clone();
        for att in atts {
            if !self.world.script_runtime.has_fn(&att.id, "on_interact") {
                continue;
            }
            let Ok(writes) = self
                .world
                .script_runtime
                .call_event(&att.id, "on_interact", att.params.clone(), BTreeMap::new())
            else {
                continue;
            };
            for w in &writes {
                self.apply_activator_write(w, Some(host_ref_id), warm_anchor);
            }
        }
    }

    pub(crate) fn wear_or_toggle_world_item(&mut self, ref_id: &str) {
        let (base_id, label) = self
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == ref_id)
            .map(|e| (Some(e.base_editor_id.clone()), e.display_name.clone()))
            .unwrap_or_else(|| (None, ref_id.to_string()));
        let catalog_entry = base_id
            .as_deref()
            .and_then(|bid| self.world.apparel_catalog.get(bid))
            .cloned();
        let player_ref = self.world.player_ref_id.clone();

        if let Some(entry) = catalog_entry {
            let already_worn = self
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == player_ref)
                .and_then(|e| e.equipped_apparel.get(&entry.slot))
                .is_some_and(|s| s.item_id == entry.item_id);
            if already_worn {
                self.world.unequip_actor_apparel(&player_ref, &entry.slot);
                self.picked_up_items.remove(ref_id);
                self.xpbd.set_prop_active(ref_id, true);
                if ref_id == "silk_wrap_01" {
                    self.player_wearing_wrap = false;
                }
                self.status_flash = Some((format!("Removed {label}"), 1.4));
            } else {
                self.world.equip_actor_apparel(&player_ref, &entry.item_id);
                self.picked_up_items.insert(ref_id.to_string());
                self.xpbd.set_prop_active(ref_id, false);
                if ref_id == "silk_wrap_01" {
                    self.player_wearing_wrap = true;
                }
                let pop_pos = self.last_player_hand_world;
                self.spawn_pop_burst(pop_pos, true, 0.9);
                self.status_flash = Some((format!("Wore {label}"), 1.4));
            }
        } else {
            self.picked_up_items.insert(ref_id.to_string());
            self.xpbd.set_prop_active(ref_id, false);
            if ref_id == "silk_wrap_01" {
                self.player_wearing_wrap = true;
            }
            let pop_pos = self.last_player_hand_world;
            self.spawn_pop_burst(pop_pos, true, 0.9);
            self.status_flash = Some((format!("Picked up {label}"), 1.4));
        }
    }

    /// Apply script writes: `emitter_enabled`/`light_enabled` (target ref)
    /// toggles lights + bound ::flame emitters, `action_warm_hands` warms the
    /// player only when they face the lit heat anchor, `action_wear` equips/toggles apparel.
    pub(crate) fn apply_activator_write(
        &mut self,
        w: &oasis_sim::script_vm::ScriptWrite,
        host_ref_id: Option<&str>,
        warm_anchor: Option<[f32; 3]>,
    ) {
        match (w.field.as_str(), w.target.as_deref(), w.value.as_bool()) {
            ("action_warm_hands", _, _) => self.warm_hands_at(warm_anchor),
            ("action_wear", target_opt, _) => {
                if let Some(ref_id) = target_opt.or(host_ref_id) {
                    self.wear_or_toggle_world_item(ref_id);
                }
            }
            ("light_enabled" | "emitter_enabled", Some(ref_id), _) => {
                // Both script fields carry a ref on the same fixture root; the
                // lone toggle drives light + every ::flame / ::flames emitter.
                let root = if w.field == "emitter_enabled" {
                    ref_id
                        .strip_suffix("::flame")
                        .or_else(|| ref_id.strip_suffix("::flames"))
                        .unwrap_or(ref_id)
                } else {
                    ref_id
                };
                if let Err(error) = self.toggle_light_and_emitters(root) {
                    eprintln!("[oasis-activator] {error}");
                }
            }
            _ => {
                self.world.apply_script_writes(std::slice::from_ref(w));
                if let Some((msg, dur)) = self.world.pending_notifications.pop() {
                    self.status_flash = Some((msg, dur));
                }
                if let Some(req) = self.world.pending_cell_transition.take() {
                    if let Err(err) = self.transition_to_cell(
                        &req.target_cell,
                        req.spawn_pos,
                        req.yaw_deg,
                    ) {
                        eprintln!("[oasis-cell] transition failed: {err}");
                        self.status_flash = Some((format!("Cell transition failed: {err}"), 2.2));
                    }
                }
            }
        }
    }

    /// Toggle the light + every ::flame / ::flames emitter bound to the same
    /// root ref by one of the existing light toggles.
    fn toggle_light_and_emitters(&mut self, root_ref_id: &str) -> Result<bool, String> {
        let emitter_ids = self
            .world
            .particles
            .emitter_ref_ids()
            .into_iter()
            .filter(|e| {
                e.strip_suffix("::flame")
                    .or_else(|| e.strip_suffix("::flames"))
                    .map(|root| root == root_ref_id)
                    .unwrap_or(false)
            })
            .collect::<Vec<_>>();
        if emitter_ids.len() > 1 {
            self.toggle_brazier(root_ref_id, &emitter_ids)
        } else {
            self.toggle_candle_emitter(
                root_ref_id,
                emitter_ids.first().map(|s| s.as_str()).unwrap_or(root_ref_id),
            )
        }
    }

    /// Player forward is (sin yaw, cos yaw) matching placement code; facing
    /// means dot(forward, dir_to_target) > 0.35 (~within 70° of head-on).
    fn faces_target(player_pos: [f32; 3], player_yaw_rad: f32, target: [f32; 3]) -> bool {
        let dx = target[0] - player_pos[0];
        let dz = target[2] - player_pos[2];
        let dist = (dx * dx + dz * dz).sqrt();
        dist < 1e-4 || (player_yaw_rad.sin() * dx + player_yaw_rad.cos() * dz) / dist > 0.35
    }

    fn collect_warm_hands_auras(&self) -> Vec<WarmHandsAura> {
        let mut out = Vec::new();
        for ent in &self.world.entities {
            if ent.kind == "Actor" || ent.scripts.is_empty() {
                continue;
            }
            let has_tick_script = ent
                .scripts
                .iter()
                .any(|s| self.world.script_runtime.has_fn(&s.id, "on_tick"));
            if !has_tick_script {
                continue;
            }
            let bound_light_lit = ent.scripts.iter().any(|s| {
                s.params
                    .get("target_light_ref_id")
                    .and_then(|v| v.as_str())
                    .filter(|id| !id.is_empty())
                    .is_some_and(|tid| {
                        self.world.lights.iter().any(|l| {
                            l.source_ref_id == tid
                                && l.enabled
                                && l.heat_temp_k.is_some_and(|t| t > 420.0)
                        })
                    })
            });
            let nearby_heat =
                crate::behavior::find_nearest_heat_light(&self.world.lights, ent.position, 1.25);
            let heat_lit = bound_light_lit || nearby_heat.is_some();
            let mut snap = BTreeMap::new();
            snap.insert(("heat_lit".to_string(), None), serde_json::json!(heat_lit));
            for s in &ent.scripts {
                if !self.world.script_runtime.has_fn(&s.id, "on_tick") {
                    continue;
                }
                let Ok(writes) = self.world.script_runtime.call_event(
                    &s.id,
                    "on_tick",
                    s.params.clone(),
                    snap.clone(),
                ) else {
                    continue;
                };
                for w in writes {
                    if w.field != "warm_hands_aura" {
                        continue;
                    }
                    let radius_m = w
                        .value
                        .get("radius_m")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(1.25) as f32;
                    let heat_gain = w
                        .value
                        .get("heat_gain_k_per_s")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(0.35) as f32;
                    let dry_rate = w
                        .value
                        .get("dry_rate_per_s")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(0.08) as f32;
                    let max_temp = w
                        .value
                        .get("max_temp_k")
                        .and_then(|v| v.as_f64())
                        .unwrap_or(311.0) as f32;
                    out.push(WarmHandsAura {
                        position: nearby_heat.unwrap_or(ent.position),
                        radius_m: radius_m.max(0.25),
                        heat_gain_k_per_s: heat_gain.max(0.0),
                        dry_rate_per_s: dry_rate.max(0.0),
                        max_temp_k: max_temp,
                    });
                }
            }
        }
        out
    }

    fn find_facing_warm_aura<'a>(
        auras: &'a [WarmHandsAura],
        pos: [f32; 3],
        yaw_rad: f32,
    ) -> Option<&'a WarmHandsAura> {
        auras
            .iter()
            .filter(|a| {
                let dx = a.position[0] - pos[0];
                let dz = a.position[2] - pos[2];
                (dx * dx + dz * dz).sqrt() <= a.radius_m
                    && Self::faces_target(pos, yaw_rad, a.position)
            })
            .min_by(|a, b| {
                let da = (a.position[0] - pos[0]).hypot(a.position[2] - pos[2]);
                let db = (b.position[0] - pos[0]).hypot(b.position[2] - pos[2]);
                da.total_cmp(&db)
            })
    }

    fn warm_hands_at(&mut self, warm_anchor: Option<[f32; 3]>) {
        // Truthful warmth: require an active core:warm_hands brazier aura within
        // tight range AND the actor facing it. Candles have no warm_hands aura.
        let player_pos = self.current_player_pos();
        let player_yaw = self
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == self.world.player_ref_id.as_str())
            .map(|e| e.rotation_deg[1].to_radians())
            .unwrap_or(0.0);
        let auras = self.collect_warm_hands_auras();
        let matched = warm_anchor.and_then(|anchor| {
            auras.iter().find(|a| {
                let adx = a.position[0] - anchor[0];
                let adz = a.position[2] - anchor[2];
                let pdx = a.position[0] - player_pos[0];
                let pdz = a.position[2] - player_pos[2];
                (adx * adx + adz * adz).sqrt() <= (a.radius_m + 0.5)
                    && (pdx * pdx + pdz * pdz).sqrt() <= a.radius_m
                    && Self::faces_target(player_pos, player_yaw, a.position)
            })
        });
        let Some(aura) = matched.copied() else {
            self.status_flash =
                Some(("The embers are cold unless you face the fire.".to_string(), 1.6));
            return;
        };
        if let Some(player) = self
            .world
            .entities
            .iter_mut()
            .find(|e| e.ref_id == self.world.player_ref_id.as_str())
        {
            let dx = aura.position[0] - player.position[0];
            let dz = aura.position[2] - player.position[2];
            if dx * dx + dz * dz > 1e-4 {
                player.rotation_deg[1] = dx.atan2(dz).to_degrees();
            }
            player.posture = "warming_hands".to_string();
            player.material.temperature_k =
                (player.material.temperature_k + 0.6).min(aura.max_temp_k);
        }
    }

    fn update_object_audio(&mut self) {
        let listener_pos = self.current_player_pos();
        let mut transitions = Vec::new();
        for entity in &self.world.entities {
            let previous = self
                .object_open_audio_states
                .insert(entity.ref_id.clone(), entity.state_open);
            if previous.is_some_and(|was_open| was_open != entity.state_open) {
                transitions.push((
                    entity.base_editor_id.clone(),
                    if entity.state_open { "open" } else { "close" },
                    entity.position,
                ));
            }
        }
        for (base_editor_id, event, position) in transitions {
            if let Err(error) = self
                .audio
                .play_activator_effect(&base_editor_id, event, position, listener_pos)
            {
                eprintln!("[oasis-audio] {error}");
            }
        }
    }

    pub fn camera_head_pos(&self) -> [f32; 3] {
        let Some(ent) = self.world.entities.iter().find(|e| e.ref_id == self.world.player_ref_id.as_str()) else {
            return [0.0, 1.57, 4.2];
        };
        if self.camera.is_first_person_view() {
            // Anchor X/Z directly to entity position so strafe/walk head-bone sway never jitters the camera;
            // shift purely forward along view yaw when sneaking so the lens clears the crouched torso/head.
            let sneak_fwd = if self.input.sneaking { 0.22 } else { 0.0 };
            let (sy, cy) = self.camera.yaw.sin_cos();
            return [
                ent.position[0] + sy * sneak_fwd,
                ent.position[1] + self.first_person_head_local[1],
                ent.position[2] + cy * sneak_fwd,
            ];
        }
        if self.actor_head_world.contains_key(self.world.player_ref_id.as_str()) {
            let rot = quat_from_euler_xyz_deg(ent.rotation_deg);
            let off = quat_rotate_vec3(rot, self.first_person_head_local);
            return [
                ent.position[0] + off[0],
                ent.position[1] + off[1],
                ent.position[2] + off[2],
            ];
        }
        let mut y = ent.position[1] + if self.input.sneaking { 1.24 } else { 1.57 };
        if let Some(&seat_y) = self.active_seat_y.get(self.world.player_ref_id.as_str()) {
            y += (seat_y + 0.085) - 0.90;
        }
        [ent.position[0], y, ent.position[2]]
    }

    pub fn close_dialogue_all(&mut self) {
        self.behavior.close_dialogue();
        self.camera.exit_dialogue(&self.assets.dialogue_cam_cfg);
    }

    pub fn on_dialogue_left_click(&mut self) {
        let closed = self.behavior.on_left_click(
            &mut self.world,
            &self.sanctuary_url,
            self.input.cursor_pos,
            self.viewport_size[0],
            self.viewport_size[1],
            self.assets.dialogue_cam_cfg.hide_menu_while_speaking,
        );
        if closed {
            self.camera.exit_dialogue(&self.assets.dialogue_cam_cfg);
        }
    }

    #[allow(dead_code)]
    pub fn on_dialogue_pov_key(&mut self, down: bool) {
        let player_head = self.camera_head_pos();
        let room_half = self.world.cell.bounds_m[0] * 0.5;
        self.camera.on_dialogue_pov_key(
            down,
            player_head,
            room_half,
            &self.assets.dialogue_cam_cfg,
        );
    }

    pub fn on_dialogue_pov_scroll(&mut self, scroll: f32) {
        let player_head = self.camera_head_pos();
        let room_half = self.world.cell.bounds_m[0] * 0.5;
        self.camera.on_dialogue_scroll_zoom(
            scroll,
            player_head,
            room_half,
            &self.assets.dialogue_cam_cfg,
        );
    }

    fn ground_non_player_actors(&mut self, dt: f32) {
        let max_step = (2.0 * dt).max(0.0);
        let pool_spec = self.world.cell.water_pool.clone();
        let surface_entities: Vec<oasis_sim::SimEntity> = self
            .world
            .entities
            .iter()
            .filter(|e| e.walk_surface.is_some())
            .cloned()
            .collect();
        let warm_auras = self.collect_warm_hands_auras();
        for ent in self.world.entities.iter_mut().filter(|ent| {
            ent.kind == "Actor"
                && ent.controller != Some(MindController::Player)
                && !ent.posture.starts_with("sitting")
        }) {
            // Any compatible non-player actor standing right next to and facing a
            // lit core:warm_hands fixture enters/keeps warming_hands and dries off.
            let can_warm = ent.move_target.is_none()
                && (ent.posture == "standing" || ent.posture == "warming_hands");
            let facing_aura = can_warm
                .then(|| {
                    Self::find_facing_warm_aura(
                        &warm_auras,
                        ent.position,
                        ent.rotation_deg[1].to_radians(),
                    )
                })
                .flatten();
            if let Some(aura) = facing_aura {
                ent.posture = "warming_hands".to_string();
                ent.material.temperature_k =
                    (ent.material.temperature_k + aura.heat_gain_k_per_s * dt).min(aura.max_temp_k);
                ent.material.wetness_ratio =
                    (ent.material.wetness_ratio - aura.dry_rate_per_s * dt).max(0.0);
            } else if ent.posture == "warming_hands" {
                ent.posture = "standing".to_string();
            }
            if self
                .xpbd
                .actors
                .iter()
                .any(|actor| actor.ref_id == ent.ref_id && actor.is_ragdolled())
            {
                continue;
            }
            let (_, support_y) = self.xpbd.clamp_chamber_walkable(
                [ent.position[0], ent.position[2]],
                ent.position[1],
                0.34,
            );
            let surface_y = crate::roof_visibility::sample_surface_height(
                ent.position[0],
                ent.position[2],
                crate::roof_visibility::plane_of_y_floor(ent.position[1]),
                pool_spec.as_ref(),
                &surface_entities,
            );
            let target_y = if surface_y > 0.0 {
                surface_y.max(support_y)
            } else {
                support_y
            };
            ent.position[1] += (target_y - ent.position[1]).clamp(-max_step, max_step);
        }
    }

    pub fn step_frame(&mut self, dt: f32) {
        self.time_s += dt;
        let dt = dt.clamp(0.001, 0.05);
        self.bump_cooldown_s = (self.bump_cooldown_s - dt).max(0.0);
        self.spell_cooldown_s = (self.spell_cooldown_s - dt).max(0.0);
        self.left_cast_pulse_s = (self.left_cast_pulse_s - dt * 2.1).max(0.0);
        self.right_cast_pulse_s = (self.right_cast_pulse_s - dt * 2.1).max(0.0);
        let dialogue_locked = self.camera.is_gameplay_input_locked();

        if !dialogue_locked {
            for (act, screen) in [
                (GameAction::TweenMenu, crate::tween_ui::MenuScreen::TweenHub),
                (GameAction::Bag, crate::tween_ui::MenuScreen::Bag),
                (GameAction::WorldInfo, crate::tween_ui::MenuScreen::WorldInfo),
                (GameAction::Social, crate::tween_ui::MenuScreen::Social),
                (GameAction::WorldMap, crate::tween_ui::MenuScreen::WorldMap),
                (GameAction::Favorites, crate::tween_ui::MenuScreen::QuickFavorites),
            ] {
                if self.input.take_pressed(act) {
                    self.tween_ui.open_or_toggle(screen);
                    let p_pos = self.current_player_pos();
                    let _ = self.audio.play_category(
                        if self.tween_ui.is_open() { "ui_open" } else { "ui_close" },
                        p_pos,
                        p_pos,
                    );
                }
            }
            if !self.tween_ui.is_open() {
                for (slot, act) in [
                    (0usize, GameAction::Quick1),
                    (1usize, GameAction::Quick2),
                    (2usize, GameAction::Quick3),
                    (3usize, GameAction::Quick4),
                ] {
                    if self.input.take_pressed(act) {
                        crate::tween_ui::activate_quick_slot(self, slot);
                    }
                }
                if self.input.take_pressed(GameAction::Party) && !self.world.player_party.is_empty() {
                    if let Ok(msg) = self.world.cycle_party_companion_state(0) {
                        let burst_pos = self
                            .world
                            .player_party
                            .first()
                            .and_then(|s| s.summoned_ref_id.as_ref())
                            .and_then(|rid| self.world.entities.iter().find(|e| e.ref_id == *rid))
                            .map(|e| [e.position[0], e.position[1] + 0.35, e.position[2]])
                            .unwrap_or_else(|| self.current_player_pos());
                        self.spawn_pop_burst(burst_pos, true, 0.72);
                        self.status_flash = Some((msg, 1.8));
                    }
                }
            }
        }
        let ui_locked = dialogue_locked || self.tween_ui.is_open();

        if !ui_locked {
            if self.input.take_pressed(GameAction::TogglePov) {
                self.camera.toggle_pov();
            }
            if self.xpbd.grab_tether.is_some() && self.input.scroll_delta.abs() > 0.01 {
                self.grab_dist = (self.grab_dist + self.input.scroll_delta * 0.25)
                    .clamp(GRAB_MIN_REACH_M, GRAB_MAX_REACH_M);
            } else if self
                .input
                .is_key_name_held(&self.assets.selection_cfg.cycle_modifier_key)
                && self.input.scroll_delta.abs() > 0.01
            {
                self.selection.apply_cycle_scroll(self.input.scroll_delta);
            } else {
                self.camera.apply_scroll(self.input.scroll_delta);
            }
            if self.input.cursor_locked {
                self.camera.apply_mouse_look(self.input.mouse_delta);
            }
        } else {
            let _ = self.input.take_pressed(GameAction::TogglePov);
            let _ = self.input.take_pressed(GameAction::Jump);
            let _ = self.input.take_pressed(GameAction::ReadyWeapon);
            let _ = self.input.take_pressed(GameAction::Activate);
            self.input.lmb_held = false;
            self.input.lmb_pressed = false;
            self.input.lmb_released = false;
            self.input.rmb_held = false;
            self.input.rmb_pressed = false;
            self.input.rmb_released = false;
            self.lmb_hold_s = 0.0;
            self.rmb_hold_s = 0.0;
            self.swing_timer_s = 0.0;
            self.block_weight = 0.0;
            self.world.player_block_mitigation = 0.0;
        }
        self.camera.update_zoom(dt);

        let player_ragdolled = self
            .xpbd
            .actors
            .iter()
            .find(|a| a.is_player)
            .is_some_and(|a| a.is_ragdolled());

        // Player movement relative to camera yaw
        let mut fwd = 0.0f32;
        let mut strafe = 0.0f32;
        if !ui_locked {
            if self.input.is_held(GameAction::Forward) || self.input.auto_move {
                fwd += 1.0;
            }
            if self.input.is_held(GameAction::Back) {
                fwd -= 1.0;
            }
            if self.input.is_held(GameAction::StrafeRight) {
                strafe += 1.0;
            }
            if self.input.is_held(GameAction::StrafeLeft) {
                strafe -= 1.0;
            }
        }

        let mag = (fwd * fwd + strafe * strafe).sqrt();
        for bonus in &mut self.active_stat_bonuses {
            bonus.remaining_s -= dt;
        }
        self.active_stat_bonuses.retain(|b| b.remaining_s > 0.0);
        self.player_moving = mag > 0.01;
        let walking = (!self.input.always_run) ^ self.input.is_held(GameAction::WalkHold);
        self.tdm.player_walking = walking;
        self.player_sprinting =
            self.player_moving && self.input.is_held(GameAction::Sprint) && !self.input.sneaking;

        if !ui_locked
            && !player_ragdolled
            && self.input.take_pressed(GameAction::Jump)
            && self.player_grounded
            && self.world.try_spend_stamina(10.0)
        {
            self.player_vel_y = 5.4;
            self.player_grounded = false;
            if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                ap.trigger_action("hop_launch", true);
            }
        }

        let pool_spec = self.world.cell.water_pool.clone();
        let bounds = self.world.cell.bounds_m;

        for b in &mut self.pop_bursts {
            b.age_s += dt;
        }
        self.pop_bursts.retain(|b| b.age_s < b.duration_s);

        let player_pos = if player_ragdolled {
            self.xpbd
                .actors
                .iter()
                .find(|a| a.is_player)
                .and_then(|a| a.body_indices.first().copied())
                .map(|bi| self.xpbd.bodies[bi].pos)
                .unwrap_or([0.0, 0.9, 4.2])
        } else {
            self.world
                .entities
                .iter()
                .find(|e| e.ref_id == self.world.player_ref_id.as_str())
                .map(|e| e.position)
                .unwrap_or([0.0, 0.9, 4.2])
        };
        // Phase 2: unified pool wading splash bursts across all actors (player & NPCs)
        let mut player_in_pool = false;
        let actor_splash_probes: Vec<(String, [f32; 3])> = self
            .world
            .entities
            .iter()
            .filter(|e| e.kind == "Actor")
            .map(|e| {
                let is_rag = self
                    .xpbd
                    .actors
                    .iter()
                    .any(|a| a.ref_id == e.ref_id && a.is_ragdolled());
                let pos = if is_rag {
                    self.xpbd
                        .actors
                        .iter()
                        .find(|a| a.ref_id == e.ref_id)
                        .and_then(|a| a.body_indices.first().copied())
                        .map(|bi| self.xpbd.bodies[bi].pos)
                        .unwrap_or(e.position)
                } else {
                    e.position
                };
                (e.ref_id.clone(), pos)
            })
            .collect();
        let wade_dt = dt.max(1e-3);
        for (ref_id, pos) in &actor_splash_probes {
            let in_pool = crate::roof_visibility::sample_surface_height(
                pos[0],
                pos[2],
                crate::roof_visibility::plane_of_y_floor(pos[1]),
                pool_spec.as_ref(),
                &self.world.entities,
            ) < -0.1
                && pos[1] < -0.15;
            let st = self
                .actor_wade_states
                .entry(ref_id.clone())
                .or_insert(ActorWadeState {
                    was_in_pool: false,
                    prev_pos: *pos,
                    timer_s: 0.0,
                    prev_wet: false,
                });
            let (mx, mz) = (pos[0] - st.prev_pos[0], pos[2] - st.prev_pos[2]);
            let step_len = (mx * mx + mz * mz).sqrt();
            let wade_speed = step_len / wade_dt;
            st.prev_pos = *pos;
            st.timer_s -= dt;
            let entered = in_pool && !st.was_in_pool;
            let wading = in_pool && !entered && wade_speed > 0.4 && st.timer_s <= 0.0;
            if wading {
                st.timer_s = 0.12;
            }
            if entered || wading {
                let (dx, dz) = if step_len > 1e-4 {
                    (mx / step_len, mz / step_len)
                } else {
                    (0.0, 0.0)
                };
                let (burst_origin, base_vel, count) = if entered {
                    (
                        [pos[0] + dx * 0.25, -0.02, pos[2] + dz * 0.25],
                        [dx * 0.6, 1.5, dz * 0.6],
                        14,
                    )
                } else {
                    let speed = wade_speed.min(3.0);
                    (
                        [pos[0] + dx * 0.42, -0.02, pos[2] + dz * 0.42],
                        [dx * speed * 1.15, 0.85, dz * speed * 1.15],
                        8,
                    )
                };
                self.world.particles.spawn_burst(
                    "core:particle_water_splash",
                    burst_origin,
                    base_vel,
                    count,
                );
            }
            st.was_in_pool = in_pool;
            if ref_id == self.world.player_ref_id.as_str() {
                player_in_pool = in_pool;
                self.player_was_in_pool = in_pool;
                self.wade_prev_pos = st.prev_pos;
                self.wade_timer_s = st.timer_s;
            }
        }
        let cam_head_pos = if player_ragdolled {
            [player_pos[0], player_pos[1] + 0.35, player_pos[2]]
        } else {
            self.camera_head_pos()
        };
        let (cam_eye, sight_dir) =
            self.camera
                .sight_ray_with_obstacles(cam_head_pos, bounds, &self.xpbd.static_obstacles);
        let cam_fwd = self.camera_forward();
        // Telekinetic reach is measured from the player's chest, not the (3rd person) camera.
        let grab_origin = [player_pos[0], player_pos[1] + 1.2, player_pos[2]];

        if !ui_locked && self.input.take_pressed(GameAction::ReadyWeapon) {
            if self.hands.has_anything_drawn() {
                self.spawn_active_hands_pop(false, 1.0);
                let was_drawing = matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding);
                self.hands.sheathed = true;
                self.reset_melee_combo();
                self.melee_queued = None;
                self.bow_phase = BowDrawPhase::Idle;
                self.bow_draw_s = 0.0;
                self.lmb_hold_s = 0.0;
                self.nocked_arrow = None;
                if was_drawing && self.input.lmb_held {
                    self.bow_cancelled_wait_release = true;
                }
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    if ap.overlay_hold_end || ap.overlay_loop || was_drawing {
                        ap.clear_overlay();
                    }
                }
                if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                    self.xpbd.add_actor_impact(pai, [cam_fwd[0] * 0.08, -0.06, cam_fwd[2] * 0.08]);
                }
            } else {
                let max_r = self.assets.selection_cfg.max_interaction_range_m;
                let near_weapon = self.world.entities.iter().filter_map(|w| {
                    if self.picked_up_items.contains(&w.ref_id) {
                        return None;
                    }
                    let act = w.activators.iter().find(|a| {
                        a.kind == ActivatorKind::Pickup
                            && a.equip_slot.is_some()
                            && a.weapon_class.is_some()
                    })?;
                    let dx = w.position[0] - player_pos[0];
                    let dz = w.position[2] - player_pos[2];
                    let d = (dx * dx + dz * dz).sqrt();
                    if d <= max_r {
                        Some((d, EquippedWeapon {
                            ref_id: w.ref_id.clone(),
                            base_editor_id: w.base_editor_id.clone(),
                            mesh_path: w.mesh_path.clone().unwrap_or_default(),
                            slot: act.equip_slot?,
                            class: act.weapon_class?,
                            grip_offset: act.offset,
                            grip_euler_deg: act.grip_euler_deg,
                            attach_offset: act.attach_offset,
                            attach_euler_deg: act.attach_euler_deg,
                            mass_kg: w.mass_kg,
                        }))
                    } else {
                        None
                    }
                }).min_by(|a, b| a.0.total_cmp(&b.0));

                if let Some((_, eq)) = near_weapon {
                    self.picked_up_items.insert(eq.ref_id.clone());
                    if !self.inventory_weapons.iter().any(|w| w.ref_id == eq.ref_id) {
                        self.inventory_weapons.push(eq.clone());
                    }
                    self.xpbd.set_prop_active(&eq.ref_id, false);
                    let target_hand = if eq.is_shield() {
                        EquipHand::Left
                    } else if eq.requires_two_hands() {
                        EquipHand::TwoHand
                    } else if matches!(self.hands.right, Some(HandItem::Weapon(_))) && self.hands.left.is_none() {
                        EquipHand::Left
                    } else {
                        EquipHand::Right
                    };
                    self.hands.equip_to_hand(HandItem::Weapon(eq), target_hand);
                    self.spawn_hand_pop(target_hand, true, 1.05);
                    if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                        self.xpbd.add_actor_impact(pai, [0.0, 0.14, 0.0]);
                    }
                } else if self.hands.has_anything_assigned() {
                    self.hands.sheathed = false;
                    self.spawn_active_hands_pop(true, 1.0);
                } else {
                    self.status_flash = Some((
                        "Pick up a weapon with [F] or equip in Bag [B]".to_string(),
                        1.5,
                    ));
                }
            }
        }

        // Unified 1st & 3rd person selection evaluation
        evaluate_selection(
            &mut self.selection,
            &self.assets.selection_cfg,
            &self.world,
            &self.xpbd,
            &self.camera,
            player_pos,
            cam_head_pos,
            self.input.sneaking,
            self.hands.primary_drawn_weapon(),
            &self.picked_up_items,
            &self.assets.ammo_items,
            &self.flying_arrows,
            &self.world.player_ref_id,
            dt,
        );

        if let Some((msg, rem)) = &mut self.status_flash {
            *rem -= dt;
            if *rem <= 0.0 {
                self.status_flash = None;
            } else {
                self.active_prompt = Some(msg.clone());
            }
        }
        if self.status_flash.is_none() {
            self.active_prompt = self
                .selection
                .focused
                .as_ref()
                .map(|f| f.window_prompt.clone());
        }

        // Unified Hold-[F] Toggle Lift vs Tap-[F] Activate
        let pressed_activate = if ui_locked {
            false
        } else {
            self.input.take_pressed(GameAction::Activate)
        };
        let mut pending_actor_tug: Option<(usize, String, [f32; 3])> = None;
        if ui_locked {
            self.selection.hold_progress = 0.0;
            self.activate_hold_s = 0.0;
            self.activate_consumed_grab = false;
        } else if self.grab_latched {
            self.selection.hold_progress = 0.0;
            let mut grabbed_actor_info: Option<(usize, String, [f32; 3], bool)> = None;
            let mut drop_pop: Option<[f32; 3]> = None;
            if let Some(tether) = &mut self.xpbd.grab_tether {
                tether.target_world = [
                    grab_origin[0] + sight_dir[0] * self.grab_dist,
                    (grab_origin[1] + sight_dir[1] * self.grab_dist).max(0.10),
                    grab_origin[2] + sight_dir[2] * self.grab_dist,
                ];
                let target_w = tether.target_world;
                let owner_actor = self
                    .xpbd
                    .bodies
                    .get(tether.body_idx)
                    .and_then(|b| b.owner_actor);
                if let Some(actor_idx) = owner_actor.filter(|&ai| !self.xpbd.actors[ai].is_player) {
                    self.active_prompt =
                        Some("[F] Let Go | [Wheel] Distance".to_string());
                    let a = &self.xpbd.actors[actor_idx];
                    grabbed_actor_info =
                        Some((actor_idx, a.ref_id.clone(), target_w, a.is_ragdolled()));
                } else {
                    self.active_prompt =
                        Some("[F] Drop Object | [Wheel] Distance".to_string());
                }
                if pressed_activate {
                    drop_pop = Some(target_w);
                }
            } else {
                self.grab_latched = false;
            }
            if let Some(drop_pop_pos) = drop_pop {
                self.xpbd.grab_tether = None;
                self.grab_latched = false;
                self.activate_consumed_grab = true;
                self.spawn_pop_burst(drop_pop_pos, false, 0.85);
            } else if let Some((actor_idx, actor_ref, target_w, is_ragdolled)) = grabbed_actor_info {
                if !is_ragdolled {
                    if let Some(ent_pos) = self
                        .world
                        .entities
                        .iter()
                        .find(|e| e.ref_id == actor_ref)
                        .map(|e| e.position)
                    {
                        let player_to_actor = (ent_pos[0] - player_pos[0]).hypot(ent_pos[2] - player_pos[2]);
                        let tether_stretch = (target_w[0] - ent_pos[0]).hypot(target_w[2] - ent_pos[2]);
                        if player_to_actor > 2.6 || tether_stretch > 2.0 {
                            self.xpbd.grab_tether = None;
                            self.grab_latched = false;
                            self.spawn_pop_burst(ent_pos, false, 0.45);
                        } else {
                            pending_actor_tug = Some((actor_idx, actor_ref, target_w));
                        }
                    }
                }
            }
            if !self.input.is_held(GameAction::Activate) {
                self.activate_hold_s = 0.0;
                self.activate_consumed_grab = false;
            }
        } else if self.input.is_held(GameAction::Activate) {
            let two_hands_occupied = !self.hands.sheathed && self.hands.two_handed.is_some();
            self.activate_hold_s += dt;
            self.selection.hold_progress = if self.activate_consumed_grab || two_hands_occupied {
                0.0
            } else {
                (self.activate_hold_s / 0.22).clamp(0.0, 1.0)
            };
            if self.activate_hold_s >= 0.22 && !self.activate_consumed_grab && !two_hands_occupied {
                let mut latched = false;
                if let Some(focused) = &self.selection.focused {
                    if let Some(body_idx) = focused.lift_body_idx {
                        let b = &self.xpbd.bodies[body_idx];
                        let pickup_anc = focused.lift_local_anchor;
                        let anc_w_off = quat_rotate_vec3(b.rot, pickup_anc);
                        let anc_w = [
                            b.pos[0] + anc_w_off[0],
                            b.pos[1] + anc_w_off[1],
                            b.pos[2] + anc_w_off[2],
                        ];
                        self.grab_dist = ((anc_w[0] - grab_origin[0]).powi(2)
                            + (anc_w[1] - grab_origin[1]).powi(2)
                            + (anc_w[2] - grab_origin[2]).powi(2))
                        .sqrt()
                        .clamp(GRAB_MIN_REACH_M, GRAB_MAX_REACH_M);
                        self.xpbd.grab_tether = Some(GrabTether {
                            body_idx,
                            local_anchor: pickup_anc,
                            target_world: [
                                grab_origin[0] + sight_dir[0] * self.grab_dist,
                                (grab_origin[1] + sight_dir[1] * self.grab_dist).max(0.10),
                                grab_origin[2] + sight_dir[2] * self.grab_dist,
                            ],
                            compliance: 0.00005,
                            damping: 14.0,
                        });
                        self.grab_latched = true;
                        self.activate_consumed_grab = true;
                        latched = true;
                        self.spawn_pop_burst(anc_w, true, 0.85);
                    }
                }
                if !latched {
                    let max_r = self.assets.selection_cfg.max_interaction_range_m;
                    let cam_to_p = ((player_pos[0] - cam_eye[0]) * sight_dir[0]
                        + (player_pos[1] + 1.02 - cam_eye[1]) * sight_dir[1]
                        + (player_pos[2] - cam_eye[2]) * sight_dir[2])
                        .max(0.0);
                    let grab_start = [
                        cam_eye[0] + sight_dir[0] * cam_to_p,
                        cam_eye[1] + sight_dir[1] * cam_to_p,
                        cam_eye[2] + sight_dir[2] * cam_to_p,
                    ];
                    if let Some((body_idx, local_anc, _hit_dist)) = self
                        .xpbd
                        .raycast_grab_target(grab_start, sight_dir, max_r, Some(self.world.player_ref_id.as_str()))
                    {
                        let b = &self.xpbd.bodies[body_idx];
                        let body_mass = (1.0 / b.inv_mass.max(1e-4)).max(0.25);
                        if body_mass <= oasis_core::xpbd::MAX_LIFT_MASS_KG || b.owner_actor.is_some() {
                            let anc_w_off = quat_rotate_vec3(b.rot, local_anc);
                            let anc_w = [
                                b.pos[0] + anc_w_off[0],
                                b.pos[1] + anc_w_off[1],
                                b.pos[2] + anc_w_off[2],
                            ];
                            self.grab_dist = ((anc_w[0] - grab_origin[0]).powi(2)
                                + (anc_w[1] - grab_origin[1]).powi(2)
                                + (anc_w[2] - grab_origin[2]).powi(2))
                            .sqrt()
                            .clamp(GRAB_MIN_REACH_M, GRAB_MAX_REACH_M);
                            self.xpbd.grab_tether = Some(GrabTether {
                                body_idx,
                                local_anchor: local_anc,
                                target_world: [
                                    grab_origin[0] + sight_dir[0] * self.grab_dist,
                                    (grab_origin[1] + sight_dir[1] * self.grab_dist).max(0.10),
                                    grab_origin[2] + sight_dir[2] * self.grab_dist,
                                ],
                                compliance: 0.00005,
                                damping: 14.0,
                            });
                            self.grab_latched = true;
                            self.activate_consumed_grab = true;
                            self.spawn_pop_burst(anc_w, true, 0.85);
                        }
                    }
                }
            }
        } else {
            self.selection.hold_progress = 0.0;
            if self.activate_hold_s > 0.0 && !self.activate_consumed_grab {
                if let Some(action) = self.selection.focused.as_ref().map(|f| f.action.clone()) {
                    match action {
                        SelectionAction::Program(ref_id) => {
                            if self.camera.in_dialogue() {
                                self.close_dialogue_all();
                            } else if let Some(seb_info) = self
                                .world
                                .entities
                                .iter()
                                .find(|e| e.ref_id == ref_id)
                                .map(|s| (s.position, s.posture.clone()))
                            {
                                let fallback_h = if seb_info.1.starts_with("sitting") {
                                    1.20
                                } else {
                                    1.52
                                };
                                let head_w = self
                                    .actor_head_world
                                    .get(&ref_id)
                                    .copied()
                                    .unwrap_or([
                                        seb_info.0[0],
                                        seb_info.0[1] + fallback_h,
                                        seb_info.0[2],
                                    ]);
                                self.camera.enter_dialogue(
                                    head_w,
                                    cam_head_pos,
                                    bounds[0] * 0.5,
                                    &self.assets.dialogue_cam_cfg,
                                );
                                let _ = self.world.apply_intent(
                                    &ref_id,
                                    ActorIntent::LookAt {
                                        target_id: self.world.player_ref_id.clone(),
                                    },
                                );
                                let _ = self.world.apply_intent(
                                    &ref_id,
                                    ActorIntent::PulseField { intensity: 2.4 },
                                );
                                self.behavior.open_dialogue(&self.world, &ref_id, &self.sanctuary_url);
                                let payload = serde_json::json!({
                                    "program_id": "sebile",
                                    "actor_id": ref_id,
                                    "player_pos": player_pos,
                                    "sebile_posture": seb_info.1,
                                })
                                .to_string();
                                post_activate_program_async(self.sanctuary_url.clone(), payload);
                            }
                        }
                        SelectionAction::EquipWeapon(eq) => {
                            self.picked_up_items.insert(eq.ref_id.clone());
                            if !self.inventory_weapons.iter().any(|w| w.ref_id == eq.ref_id) {
                                self.inventory_weapons.push(eq.clone());
                            }
                            self.xpbd.set_prop_active(&eq.ref_id, false);
                            let target_hand = if eq.is_shield() {
                                EquipHand::Left
                            } else if eq.requires_two_hands() {
                                EquipHand::TwoHand
                            } else if matches!(self.hands.right, Some(HandItem::Weapon(_)))
                                && self.hands.left.is_none()
                            {
                                EquipHand::Left
                            } else {
                                EquipHand::Right
                            };
                            self.hands.equip_to_hand(HandItem::Weapon(eq), target_hand);
                            self.spawn_hand_pop(target_hand, true, 1.05);
                            if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                                self.xpbd.add_actor_impact(pai, [0.0, 0.14, 0.0]);
                            }
                        }
                        SelectionAction::DisplayMount {
                            mount_ref_id,
                            weapon,
                        } => self.hang_weapon_on_display_mount(&mount_ref_id, &weapon),
                        SelectionAction::Sit {
                            seat_pos,
                            yaw_deg,
                            posture,
                        } => {
                            if let Some(player) =
                                self.world.entities.iter_mut().find(|e| e.ref_id == self.world.player_ref_id.as_str())
                            {
                                player.position = [seat_pos[0], 0.0, seat_pos[2]];
                                player.rotation_deg[1] = yaw_deg;
                                player.posture = posture;
                                player.move_target = None;
                                self.active_seat_y.insert(self.world.player_ref_id.clone(), seat_pos[1]);
                                self.active_seat_yaw_deg
                                    .insert(self.world.player_ref_id.clone(), yaw_deg);
                                self.tdm.smooth_yaw_rad = yaw_deg.to_radians();
                                self.tdm.last_written_yaw_deg = yaw_deg;
                                self.tdm.yaw_vel_rad_s = 0.0;
                            }
                        }
                        SelectionAction::ActionScript {
                            host_ref_id,
                            warm_anchor,
                        } => {
                            self.run_activator_scripts(&host_ref_id, warm_anchor);
                        }
                        SelectionAction::PickupWearable(ref_id) => {
                            self.wear_or_toggle_world_item(&ref_id);
                        }
                        SelectionAction::PickupAmmo {
                            ref_id,
                            projectile_id,
                            display_name,
                            count,
                        } => {
                            self.picked_up_items.insert(ref_id.clone());
                            self.xpbd.set_prop_active(&ref_id, false);
                            let total = self.add_ammo(&projectile_id, count);
                            if let Err(error) = self.audio.play_activator_effect(
                                "core:item_wooden_arrow_quiver",
                                "pickup",
                                player_pos,
                                player_pos,
                            ) {
                                eprintln!("[oasis-audio] {error}");
                            }
                            self.spawn_pop_burst(player_pos, true, 0.85);
                            self.status_flash = Some((
                                format!("Picked up {display_name} (+{count} -> {total})"),
                                1.8,
                            ));
                        }
                        SelectionAction::RecoverArrow {
                            arrow_index,
                            projectile_id,
                        } => {
                            if arrow_index < self.flying_arrows.len() && self.flying_arrows[arrow_index].recoverable {
                                self.flying_arrows.remove(arrow_index);
                                let total = self.add_ammo(&projectile_id, 1);
                                self.spawn_pop_burst(player_pos, true, 0.65);
                                self.status_flash = Some((format!("Recovered Arrow ({total})"), 1.4));
                            }
                        }
                        SelectionAction::ToggleCandle {
                            light_ref_id,
                            emitter_ref_id,
                        } => match self.toggle_candle_emitter(&light_ref_id, &emitter_ref_id) {
                            Ok(true) => {
                                self.status_flash =
                                    Some(("Menorah candle lit".to_string(), 1.4));
                            }
                            Ok(false) => {
                                self.status_flash =
                                    Some(("Menorah candle extinguished".to_string(), 1.4));
                            }
                            Err(error) => {
                                eprintln!("[oasis-candle] {error}");
                                self.status_flash =
                                    Some((format!("Candle toggle failed: {error}"), 2.0));
                            }
                        },
                        SelectionAction::ToggleBrazier {
                            light_ref_id,
                            emitter_ref_ids,
                        } => match self.toggle_brazier(&light_ref_id, &emitter_ref_ids) {
                            Ok(true) => {
                                self.status_flash = Some(("The brazier blazes to life".to_string(), 1.4));
                            }
                            Ok(false) => {
                                self.status_flash =
                                    Some(("The brazier settles to embers".to_string(), 1.4));
                            }
                            Err(error) => {
                                eprintln!("[oasis-brazier] {error}");
                                self.status_flash =
                                    Some((format!("Brazier toggle failed: {error}"), 2.0));
                            }
                        },
                        SelectionAction::InspectGate => {
                            let near_warp = self.world.door_warps.iter().find(|(rid, warp)| {
                                self.world.entities.iter().any(|e| {
                                    e.ref_id == **rid
                                        && (e.position[0] - player_pos[0]).hypot(e.position[2] - player_pos[2]) <= warp.trigger_radius_m + 1.5
                                })
                            });
                            if let Some(warp) = near_warp.map(|(_, w)| w.clone()) {
                                if let Err(err) = self.transition_to_cell(
                                    &warp.target_cell,
                                    warp.target_pos,
                                    warp.target_yaw_deg,
                                ) {
                                    self.status_flash =
                                        Some((format!("Warp Gate -> {} ({err})", warp.target_cell), 2.2));
                                }
                            } else {
                                self.status_flash = Some((
                                    "The heavy stone gate to the Interior Castle is sealed shut.".to_string(),
                                    2.2,
                                ));
                            }
                        }
                        SelectionAction::LiftOnly => {
                            self.status_flash =
                                Some(("Hold [F] briefly to lift".to_string(), 1.1));
                        }
                    }
                }
            }
            self.activate_hold_s = 0.0;
            self.activate_consumed_grab = false;
        }

        // Pure Camera Crosshair Ray (strictly distinct from `self.selection.focused`!)
        let cam_to_player = ((player_pos[0] - cam_eye[0]) * sight_dir[0]
            + (player_pos[1] + 1.25 - cam_eye[1]) * sight_dir[1]
            + (player_pos[2] - cam_eye[2]) * sight_dir[2])
            .max(0.0);
        let fwd_ray_start = [
            cam_eye[0] + sight_dir[0] * (cam_to_player + 0.35),
            cam_eye[1] + sight_dir[1] * (cam_to_player + 0.35),
            cam_eye[2] + sight_dir[2] * (cam_to_player + 0.35),
        ];
        // Room slab intersection along sight_dir so 3rd-person parallax converges on walls/floor
        let mut room_hit_t = 28.0f32;
        let half_x = bounds[0] * 0.5;
        let half_z = bounds[2] * 0.5;
        if sight_dir[0].abs() > 1e-4 {
            let tx = ((sight_dir[0].signum() * half_x) - fwd_ray_start[0]) / sight_dir[0];
            if tx > 0.2 {
                room_hit_t = room_hit_t.min(tx);
            }
        }
        if sight_dir[2].abs() > 1e-4 {
            let tz = ((sight_dir[2].signum() * half_z) - fwd_ray_start[2]) / sight_dir[2];
            if tz > 0.2 {
                room_hit_t = room_hit_t.min(tz);
            }
        }
        if sight_dir[1].abs() > 1e-4 {
            let target_y = if sight_dir[1] < 0.0 { 0.0 } else { bounds[1] };
            let ty = (target_y - fwd_ray_start[1]) / sight_dir[1];
            if ty > 0.2 {
                room_hit_t = room_hit_t.min(ty);
            }
        }
        let prop_hit_t = self
            .xpbd
            .raycast_grab_target(fwd_ray_start, sight_dir, room_hit_t, Some(self.world.player_ref_id.as_str()))
            .map(|(_, _, hd)| hd)
            .unwrap_or(room_hit_t);
        let conv_t = prop_hit_t.min(room_hit_t).max(4.0);
        let crosshair_world = [
            fwd_ray_start[0] + sight_dir[0] * conv_t,
            fwd_ray_start[1] + sight_dir[1] * conv_t,
            fwd_ray_start[2] + sight_dir[2] * conv_t,
        ];

        // Melee attacks, blocks & spells always go directly along the camera facing direction
        let combat_dir = sight_dir;
        let combat_yaw = self.camera.yaw;

        // Bow aiming converges from the bow hand directly onto the camera crosshair target
        let (csy, ccy) = self.camera.yaw.sin_cos();
        let bow_origin = if self.tdm.bow_aim_weight > 0.25 {
            self.last_player_left_hand_world
        } else {
            [player_pos[0], player_pos[1] + 1.34, player_pos[2]]
        };
        let bdx = crosshair_world[0] - bow_origin[0];
        let bdy = crosshair_world[1] - bow_origin[1];
        let bdz = crosshair_world[2] - bow_origin[2];
        let blen = (bdx * bdx + bdy * bdy + bdz * bdz).sqrt();
        let fwd_dot = bdx * sight_dir[0] + bdy * sight_dir[1] + bdz * sight_dir[2];
        let arrow_dir = if blen > 1e-3 && fwd_dot > 0.65 * blen {
            [bdx / blen, bdy / blen, bdz / blen]
        } else {
            sight_dir
        };
        let bhoriz = (bdx * bdx + bdz * bdz).sqrt();
        let horiz_fwd = bdx * csy + bdz * ccy;
        let arrow_yaw = if sight_dir[1].abs() < 0.72 && bhoriz > 0.85 && horiz_fwd > 0.75 * bhoriz {
            bdx.atan2(bdz)
        } else {
            self.camera.yaw
        };

        // Skyrim Readied Combat Routing:
        // - Left Click (LMB) = Right Hand (RH) or 2H Weapon / Bow Draw
        // - Right Click (RMB) = Left Hand (LH) Spell/1H Weapon, Bow Cancel, OR Block (Shield / 2H / single RH 1H)
        let is_bow_equipped = !self.hands.sheathed
            && self
                .hands
                .two_handed
                .as_ref()
                .is_some_and(|w| w.class == WeaponClass::Bow);
        if !is_bow_equipped {
            if matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding) {
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    if ap.overlay_hold_end || ap.overlay_loop {
                        ap.clear_overlay();
                    }
                }
            }
            self.bow_phase = BowDrawPhase::Idle;
            self.bow_draw_s = 0.0;
            self.bow_cancelled_wait_release = false;
        }
        let blocking_now = !ui_locked
            && !player_ragdolled
            && self.input.rmb_held
            && self.swing_timer_s <= 0.0
            && self.hands.can_block_on_rmb();
        if blocking_now || (self.player_sprinting && !self.world.try_spend_stamina(12.0 * dt)) {
            self.player_sprinting = false;
        }
        let blk_target = if blocking_now { 1.0 } else { 0.0 };
        self.block_weight += (blk_target - self.block_weight) * (14.0 * dt).min(1.0);
        self.world.player_block_mitigation = if blocking_now {
            if self.hands.has_shield_drawn() {
                0.72
            } else {
                0.55
            }
        } else {
            0.0
        };

        if self.swing_timer_s <= 0.0 && self.tdm.combo_window_s > 0.0 {
            self.tdm.combo_window_s = (self.tdm.combo_window_s - dt).max(0.0);
            if self.tdm.combo_window_s <= 0.0 {
                self.reset_melee_combo();
            }
        }

        let attack_dir_now = PowerAttackDir::from_inputs(self.player_sprinting, fwd, strafe);
        let mut launch_melee: Option<(EquipHand, EquippedWeapon, bool, PowerAttackDir, bool)> = None;

        self.nocked_arrow = None;
        if ui_locked || !self.hands.has_anything_drawn() {
            self.lmb_hold_s = 0.0;
            self.rmb_hold_s = 0.0;
            self.swing_timer_s = 0.0;
            self.swing_is_heavy = false;
            self.active_swing_is_bash = false;
            self.melee_queued = None;
            self.reset_melee_combo();
            self.bow_phase = BowDrawPhase::Idle;
            self.bow_draw_s = 0.0;
            self.bow_cancelled_wait_release = false;
        } else if blocking_now && self.input.lmb_pressed && self.swing_timer_s <= 0.0 {
            if self.hands.has_shield_drawn() {
                let _ = self.world.try_spend_stamina(12.0);
                self.lmb_hold_s = 0.0;
                self.rmb_hold_s = 0.0;
                self.melee_queued = None;
                self.swing_is_heavy = false;
                self.active_swing_is_bash = true;
                self.swing_weapon_mass_kg = match &self.hands.left {
                    Some(HandItem::Weapon(w)) => w.mass_kg,
                    _ => 4.0,
                };
                self.active_swing_kind = MeleeAttackKind::SprintJab;
                self.active_swing_hand = EquipHand::Left;
                let clip_dur = self
                    .assets
                    .clips
                    .get("shield_dash")
                    .map(|c| c.duration_s.clamp(0.38, 1.25))
                    .unwrap_or(0.65);
                self.tdm.swing_total_s = clip_dur;
                self.swing_timer_s = clip_dur;
                self.swing_hit_applied = false;
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    ap.trigger_action("shield_dash", !self.player_moving);
                }
            } else if let Some(eq) = self.hands.primary_drawn_weapon().cloned() {
                // Skyrim 1H / 2H Weapon Bash while blocking
                let _ = self.world.try_spend_stamina(15.0);
                self.lmb_hold_s = 0.0;
                self.rmb_hold_s = 0.0;
                self.melee_queued = None;
                self.swing_is_heavy = false;
                self.active_swing_is_bash = true;
                self.swing_weapon_mass_kg = eq.mass_kg;
                self.active_swing_kind = MeleeAttackKind::SprintJab;
                self.active_swing_hand = if self.hands.two_handed.is_some() {
                    EquipHand::TwoHand
                } else {
                    EquipHand::Right
                };
                let bash_clip = if eq.is_heavy() { "attack_2h" } else { "attack_1h_r" };
                let speed = 1.45_f32;
                let clip_dur = self
                    .assets
                    .clips
                    .get(bash_clip)
                    .map(|c| (c.duration_s / speed).clamp(0.32, 0.55))
                    .unwrap_or(0.42);
                self.tdm.swing_total_s = clip_dur;
                self.swing_timer_s = clip_dur;
                self.swing_hit_applied = false;
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    ap.trigger_action(bash_clip, !self.player_moving);
                    ap.set_overlay_speed(speed);
                }
            }
        } else if let Some(eq) = self.hands.two_handed.clone() {
            self.rmb_hold_s = 0.0;
            if blocking_now {
                self.melee_queued = None;
            }
            match eq.class {
                WeaponClass::Long | WeaponClass::Short | WeaponClass::Shield => {
                    if self.swing_timer_s > 0.0 {
                        self.lmb_hold_s = 0.0;
                        let total = self.tdm.swing_total_s.max(0.2);
                        let elapsed = total - self.swing_timer_s;
                        if elapsed >= total * 0.25 && self.input.lmb_pressed && !blocking_now {
                            self.melee_queued = Some((EquipHand::TwoHand, false));
                        }
                    } else if self.input.lmb_held && !blocking_now {
                        self.lmb_hold_s += dt;
                    } else if (self.lmb_hold_s > 0.0 || self.input.lmb_pressed) && !blocking_now {
                        let wants_power = self.lmb_hold_s >= 0.24;
                        self.lmb_hold_s = 0.0;
                        launch_melee = Some((EquipHand::TwoHand, eq, wants_power, attack_dir_now, false));
                    } else {
                        self.lmb_hold_s = 0.0;
                    }
                }
                WeaponClass::Bow => {
                    let bow_draw_dur = self
                        .assets
                        .clips
                        .get("bow_draw")
                        .map(|c| c.duration_s.clamp(0.35, 1.4))
                        .unwrap_or(0.67);
                    let arrow_count = self
                        .ammo_inventory
                        .get("core:proj_wooden_arrow")
                        .copied()
                        .unwrap_or(0);

                    if self.input.rmb_pressed
                        && matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding)
                    {
                        // RMB cancels drawn bow without firing or consuming an arrow
                        self.bow_phase = BowDrawPhase::Idle;
                        self.bow_draw_s = 0.0;
                        self.lmb_hold_s = 0.0;
                        self.bow_cancelled_wait_release = true;
                        self.nocked_arrow = None;
                        if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                            ap.clear_overlay();
                        }
                    } else if !self.input.lmb_held {
                        if self.bow_cancelled_wait_release {
                            self.bow_cancelled_wait_release = false;
                            self.bow_draw_s = 0.0;
                            self.lmb_hold_s = 0.0;
                        } else if matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding)
                            && self.swing_timer_s <= 0.0
                        {
                            let power = (self.bow_draw_s / bow_draw_dur).clamp(0.35, 1.0);
                            self.swing_is_heavy = power >= 0.7;
                            let _ = self.world.try_spend_stamina(8.0 * power);
                            let clip_dur = self
                                .assets
                                .clips
                                .get("bow_release")
                                .map(|c| c.duration_s.clamp(0.28, 0.85))
                                .unwrap_or(0.55);
                            self.tdm.swing_total_s = clip_dur;
                            self.swing_timer_s = clip_dur;
                            self.swing_hit_applied = true;
                            self.bow_phase = BowDrawPhase::Releasing;
                            self.bow_draw_s = 0.0;
                            self.lmb_hold_s = 0.0;
                            if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                                ap.trigger_action("bow_release", !self.player_moving);
                            }
                            if let Err(error) = self.audio.play_activator_effect(
                                &eq.base_editor_id,
                                "loose",
                                self.last_player_left_hand_world,
                                player_pos,
                            ) {
                                eprintln!("[oasis-audio] {error}");
                            }
                            if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                                if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::MoveStop, 0.75, [0.0, 0.0, 1.0]) {
                                    if let Some(pai) = self.xpbd.actors.iter().position(|a| a.is_player) {
                                        self.xpbd.add_actor_impact(pai, imp);
                                    }
                                }
                            }
                            if arrow_count > 0 {
                                self.ammo_inventory.insert("core:proj_wooden_arrow".to_string(), arrow_count - 1);
                                let arrow_speed = 16.0 + 18.0 * power;
                                let spawn_pos = self.last_player_left_hand_world;
                                if self.flying_arrows.len() >= 16 {
                                    self.flying_arrows.remove(0);
                                }
                                self.flying_arrows.push(FlyingArrow {
                                    pos: spawn_pos,
                                    vel: [
                                        arrow_dir[0] * arrow_speed,
                                        arrow_dir[1] * arrow_speed,
                                        arrow_dir[2] * arrow_speed,
                                    ],
                                    dir: arrow_dir,
                                    age_s: 0.0,
                                    stuck: false,
                                    power,
                                    projectile_id: "core:proj_wooden_arrow".to_string(),
                                    recoverable: false,
                                    recovery_chance: 0.10,
                                });
                                self.spawn_pop_burst(spawn_pos, true, 0.50);
                            }
                        } else if self.bow_phase == BowDrawPhase::Releasing && self.swing_timer_s <= 0.0 {
                            self.bow_phase = BowDrawPhase::Idle;
                        }
                    } else if self.input.lmb_held
                        && self.swing_timer_s <= 0.0
                        && !self.bow_cancelled_wait_release
                    {
                        if self.bow_phase == BowDrawPhase::Idle || self.bow_phase == BowDrawPhase::Releasing {
                            if arrow_count == 0 {
                                if self.input.lmb_pressed {
                                    self.status_flash = Some(("Out of Arrows — find a Quiver!".to_string(), 1.5));
                                }
                                self.bow_cancelled_wait_release = true;
                            } else {
                                self.bow_phase = BowDrawPhase::Drawing;
                                self.bow_draw_s = 0.0;
                                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                                    ap.trigger_action_hold_end("bow_draw", !self.player_moving);
                                }
                            }
                        }
                        if matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding) {
                            self.bow_draw_s += dt;
                            self.lmb_hold_s = self.bow_draw_s;
                            if self.bow_phase == BowDrawPhase::Drawing && self.bow_draw_s >= bow_draw_dur {
                                self.bow_phase = BowDrawPhase::Holding;
                                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                                    ap.trigger_overlay_loop("bow_hold", !self.player_moving, true);
                                }
                            }
                            let pull_01 = (self.bow_draw_s / bow_draw_dur).clamp(0.0, 1.0);
                            let back_shift = 0.04 + 0.16 * pull_01;
                            let hand = self.last_player_left_hand_world;
                            self.nocked_arrow = Some((
                                [
                                    hand[0] - arrow_dir[0] * back_shift,
                                    hand[1] - arrow_dir[1] * back_shift,
                                    hand[2] - arrow_dir[2] * back_shift,
                                ],
                                arrow_dir,
                            ));
                        }
                    }
                }
            }
        } else {
            if blocking_now {
                self.melee_queued = None;
            }
            let right_slot = self.hands.right.clone();
            let left_slot = self.hands.left.clone();

            let mut fire_spell_hand: Option<EquipHand> = None;

            // Left Click (LMB) -> Right Hand (RH)
            if let Some(item) = right_slot {
                match item {
                    HandItem::SpellForcePulse => {
                        self.lmb_hold_s = 0.0;
                        if self.input.lmb_pressed && self.spell_cooldown_s <= 0.0 {
                            fire_spell_hand = Some(EquipHand::Right);
                        }
                    }
                    HandItem::Weapon(eq) if !eq.is_shield() => {
                        if self.swing_timer_s > 0.0 {
                            self.lmb_hold_s = 0.0;
                            let total = self.tdm.swing_total_s.max(0.2);
                            let elapsed = total - self.swing_timer_s;
                            if elapsed >= total * 0.25 && self.input.lmb_pressed {
                                self.melee_queued = Some((EquipHand::Right, false));
                            }
                        } else if self.input.lmb_held {
                            self.lmb_hold_s += dt;
                        } else if self.lmb_hold_s > 0.0 || self.input.lmb_pressed {
                            let wants_power = self.lmb_hold_s >= 0.24;
                            self.lmb_hold_s = 0.0;
                            launch_melee = Some((EquipHand::Right, eq, wants_power, attack_dir_now, false));
                        } else {
                            self.lmb_hold_s = 0.0;
                        }
                    }
                    HandItem::Weapon(_) => {
                        self.lmb_hold_s = 0.0;
                    }
                }
            } else {
                self.lmb_hold_s = 0.0;
            }

            // Right Click (RMB) -> Block (if shield / empty offhand) OR Left Hand (LH) Spell / 1H Weapon
            if blocking_now {
                self.rmb_hold_s = 0.0;
            } else if let Some(item) = left_slot {
                match item {
                    HandItem::SpellForcePulse => {
                        self.rmb_hold_s = 0.0;
                        if self.input.rmb_pressed
                            && self.spell_cooldown_s <= 0.0
                            && fire_spell_hand.is_none()
                        {
                            fire_spell_hand = Some(EquipHand::Left);
                        }
                    }
                    HandItem::Weapon(eq) if !eq.is_shield() => {
                        if self.swing_timer_s > 0.0 {
                            self.rmb_hold_s = 0.0;
                            let total = self.tdm.swing_total_s.max(0.2);
                            let elapsed = total - self.swing_timer_s;
                            if elapsed >= total * 0.25 && self.input.rmb_pressed {
                                self.melee_queued = Some((EquipHand::Left, false));
                            }
                        } else if self.input.rmb_held {
                            self.rmb_hold_s += dt;
                        } else if (self.rmb_hold_s > 0.0 || self.input.rmb_pressed)
                            && launch_melee.is_none()
                        {
                            let wants_power = self.rmb_hold_s >= 0.24;
                            self.rmb_hold_s = 0.0;
                            launch_melee = Some((EquipHand::Left, eq, wants_power, attack_dir_now, false));
                        } else {
                            self.rmb_hold_s = 0.0;
                        }
                    }
                    HandItem::Weapon(_) => {
                        self.rmb_hold_s = 0.0;
                    }
                }
            } else {
                self.rmb_hold_s = 0.0;
            }

            if let Some(hand) = fire_spell_hand {
                let Some(spell) = self.assets.spells.get(FORCE_PULSE_SPELL_ID).cloned() else {
                    self.status_flash = Some(("Spell unavailable".to_string(), 1.1));
                    return;
                };
                if !self.world.try_spend_magic(spell.magicka_cost) {
                    self.status_flash = Some(("Not enough Magic".to_string(), 1.1));
                } else {
                    self.spell_cooldown_s = spell.cooldown_s;
                    if hand == EquipHand::Left {
                        self.left_cast_pulse_s = 1.0;
                    } else {
                        self.right_cast_pulse_s = 1.0;
                    }
                    if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                        let clip_name = if hand == EquipHand::Left {
                            "spell_cast_lh"
                        } else {
                            "spell_cast_rh"
                        };
                        ap.trigger_action(clip_name, false);
                    }
                    let mut impulse = spell.impulse;
                    let mut monster_damage = spell.monster_damage;
                    if self.world.script_runtime.has_fn(FORCE_PULSE_SPELL_ID, "on_cast") {
                        if let Ok(writes) = self.world.script_runtime.call_event(
                            FORCE_PULSE_SPELL_ID,
                            "on_cast",
                            BTreeMap::new(),
                            BTreeMap::new(),
                        ) {
                            for w in writes {
                                if w.field == "cast_impulse" {
                                    if let Some(v) = w.value.get("impulse").and_then(|x| x.as_f64()) {
                                        impulse = v as f32;
                                    }
                                    if let Some(v) = w.value.get("monster_damage").and_then(|x| x.as_f64()) {
                                        monster_damage = v as f32;
                                    }
                                } else if w.field == "restore_health" {
                                    if let Some(v) = w.value.as_f64() {
                                        self.world.player_hp =
                                            (self.world.player_hp + v as f32).min(self.world.player_max_hp);
                                    }
                                }
                            }
                        }
                    }
                    for entry in &spell.effects {
                        match self.assets.magic_effects.get(&entry.effect_id) {
                            Some(oasis_core::records::MagicEffectArchetype::Impulse) => {
                                impulse = entry.magnitude;
                            }
                            Some(oasis_core::records::MagicEffectArchetype::DamageHealth) => {
                                monster_damage = entry.magnitude;
                            }
                            Some(oasis_core::records::MagicEffectArchetype::RestoreHealth) => {
                                self.world.player_hp =
                                    (self.world.player_hp + entry.magnitude).min(self.world.player_max_hp);
                            }
                            _ => {}
                        }
                    }
                    let _ = self.audio.play_category("spell_cast", player_pos, player_pos);
                    self.xpbd.apply_cone_shockwave(
                        [player_pos[0], player_pos[1] + 0.85, player_pos[2]],
                        combat_dir,
                        spell.range_m,
                        spell.cone_cos,
                        impulse,
                        spell.lift,
                        Some(self.world.player_ref_id.as_str()),
                    );
                    let hits = self.world.damage_monsters_in_cone(
                        player_pos,
                        combat_dir,
                        spell.range_m,
                        spell.cone_cos,
                        monster_damage,
                    );
                    for h in hits {
                        if h.defeated {
                            self.spawn_pop_burst(h.pos, true, 1.85);
                            self.spawn_pop_burst([h.pos[0], h.pos[1] + 0.26, h.pos[2]], false, 1.45);
                            let _ = self.audio.play_category("pop_pickup", h.pos, player_pos);
                            self.status_flash = Some((format!("{} defeated!", h.display_name), 2.2));
                        } else {
                            self.spawn_pop_burst(h.pos, true, spell.burst_scale * 1.2);
                            if h.became_dazed {
                                self.status_flash = Some((format!("{} is Dazed!", h.display_name), 2.0));
                            }
                        }
                    }
                    let origin = if hand == EquipHand::Left {
                        self.last_player_left_hand_world
                    } else {
                        self.last_player_hand_world
                    };
                    self.spawn_pop_burst(
                        [
                            origin[0] + combat_dir[0] * 0.45,
                            origin[1] + combat_dir[1] * 0.45,
                            origin[2] + combat_dir[2] * 0.45,
                        ],
                        true,
                        spell.burst_scale,
                    );
                }
            }
        }

        if let Some((hand, eq, wants_power, p_dir, was_chained)) = launch_melee {
            self.start_melee_swing(hand, &eq, wants_power, p_dir, was_chained);
        }

        // Skyrim upper-body movement freedom: unlock legs on any frame while moving during swings or bow draw
        if self.player_moving && (self.swing_timer_s > 0.0 || matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding)) {
            if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                ap.set_overlay_full_body(false);
            }
        }

        if self.swing_timer_s > 0.0 {
            self.swing_timer_s = (self.swing_timer_s - dt).max(0.0);
            let total = self.tdm.swing_total_s.max(0.2);
            let elapsed = total - self.swing_timer_s;
            let hit_frac = if self.active_swing_is_bash {
                0.34
            } else if self.swing_weapon_mass_kg >= HEAVY_WEAPON_MASS_KG {
                0.42
            } else {
                0.38
            };
            if !self.swing_hit_applied && elapsed >= total * hit_frac {
                self.swing_hit_applied = true;
                let w_mass = self.swing_weapon_mass_kg.max(1.0);
                let heft = (w_mass / 5.5).sqrt().clamp(0.45, 1.8);
                let is_lunge = self.swing_is_heavy
                    && matches!(self.power_attack_dir, PowerAttackDir::Forward | PowerAttackDir::Sprint);
                let is_wide = self.swing_is_heavy
                    && matches!(self.power_attack_dir, PowerAttackDir::Left | PowerAttackDir::Right);
                let base_imp = if self.active_swing_is_bash {
                    110.0
                } else if self.swing_is_heavy {
                    180.0
                } else {
                    88.0
                } * heft;
                let reach = if self.active_swing_is_bash {
                    2.15
                } else if is_lunge {
                    3.05
                } else if w_mass >= HEAVY_WEAPON_MASS_KG {
                    2.85
                } else {
                    2.55
                };
                let cone_cos = if self.active_swing_is_bash {
                    0.25
                } else if is_wide {
                    -0.10
                } else if is_lunge {
                    0.30
                } else {
                    0.15
                };
                self.xpbd.apply_cone_shockwave(
                    [player_pos[0], player_pos[1] + 0.85, player_pos[2]],
                    combat_dir,
                    reach - 0.15,
                    cone_cos,
                    base_imp,
                    if self.swing_is_heavy || self.active_swing_is_bash { 0.30 } else { 0.16 },
                    Some(self.world.player_ref_id.as_str()),
                );
                let is_2h = w_mass >= HEAVY_WEAPON_MASS_KG;
                let base_light = if is_2h { 34.0 } else { 24.0 };
                let mut melee_dmg = if self.active_swing_is_bash {
                    10.0
                } else if self.swing_is_heavy {
                    match self.power_attack_dir {
                        PowerAttackDir::Forward | PowerAttackDir::Sprint => base_light * 1.85,
                        PowerAttackDir::Left | PowerAttackDir::Right => base_light * 1.65,
                        PowerAttackDir::Standing | PowerAttackDir::Backward => base_light * 1.75,
                    }
                } else {
                    base_light
                };
                if !self.active_swing_is_bash {
                    if let Some(w) = self.hands.primary_drawn_weapon().map(|w| w.ref_id.clone()) {
                        if let Some(poison) = self.weapon_poisons.get_mut(&w) {
                            if poison.charges > 0 {
                                poison.charges -= 1;
                                melee_dmg += poison.bonus_damage;
                                if poison.charges == 0 {
                                    self.weapon_poisons.remove(&w);
                                }
                            }
                        }
                    }
                }
                let hits = self.world.damage_monsters_in_cone(
                    [player_pos[0], player_pos[1] + 0.6, player_pos[2]],
                    combat_dir,
                    reach,
                    cone_cos,
                    melee_dmg,
                );
                if !hits.is_empty() {
                    if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                        ap.trigger_hit_stop(if self.swing_is_heavy || self.active_swing_is_bash { 0.065 } else { 0.038 });
                    }
                }
                for h in hits {
                    if h.defeated {
                        self.spawn_pop_burst(h.pos, true, 1.85);
                        self.spawn_pop_burst([h.pos[0], h.pos[1] + 0.26, h.pos[2]], false, 1.45);
                        let _ = self.audio.play_category("pop_pickup", h.pos, player_pos);
                        self.status_flash = Some((format!("{} defeated!", h.display_name), 2.2));
                    } else {
                        self.spawn_pop_burst(h.pos, false, 0.85);
                        if h.became_dazed {
                            self.status_flash = Some((format!("{} is Dazed!", h.display_name), 2.0));
                        }
                    }
                }
            }
            let chain_ready = self.swing_hit_applied
                && self.melee_queued.is_some()
                && elapsed >= total * 0.58;
            if self.swing_timer_s <= 0.0 || chain_ready {
                let queued = self.melee_queued.take();
                self.swing_is_heavy = false;
                self.active_swing_is_bash = false;
                if self.bow_phase == BowDrawPhase::Releasing && self.swing_timer_s <= 0.0 {
                    self.bow_phase = BowDrawPhase::Idle;
                }
                if let Some((q_hand, q_power)) = queued {
                    if let Some(eq) = self.equipped_weapon_for_hand(q_hand) {
                        self.start_melee_swing(q_hand, &eq, q_power, attack_dir_now, true);
                    }
                }
            }
        }

        // Step flying arrows (ballistic arc, swept XPBD impact, floor/wall stick)
        let mut arrow_impacts: Vec<([f32; 3], f32)> = Vec::new();
        let mut arrow_stick_positions: Vec<[f32; 3]> = Vec::new();
        let mut defeated_monster_bursts: Vec<(String, [f32; 3])> = Vec::new();
        let recovery_bonus: f32 = self.arrow_recovery_bonus
            + self
                .active_stat_bonuses
                .iter()
                .filter(|b| b.key == "arrow_recovery_chance")
                .map(|b| b.magnitude)
                .sum::<f32>();
        let tick_mix = self.world.tick;
        let roll_arrow_sticky = |pos: [f32; 3], base_chance: f32| -> bool {
            let effective = (base_chance + recovery_bonus).clamp(0.0, 1.0);
            let hash = tick_mix
                .wrapping_mul(6364136223846793005)
                .wrapping_add((pos[0].to_bits() as u64) ^ (pos[2].to_bits() as u64).rotate_left(17));
            let roll = ((hash >> 40) as f32) / ((1u64 << 24) as f32);
            roll < effective
        };
        for arr in &mut self.flying_arrows {
            arr.age_s += dt;
            if arr.stuck {
                continue;
            }
            arr.vel[1] -= 9.81 * dt;
            let seg = [arr.vel[0] * dt, arr.vel[1] * dt, arr.vel[2] * dt];
            let seg_len = (seg[0] * seg[0] + seg[1] * seg[1] + seg[2] * seg[2]).sqrt();
            if seg_len > 1e-4 {
                let seg_dir = [seg[0] / seg_len, seg[1] / seg_len, seg[2] / seg_len];
                arr.dir = seg_dir;
                if let Some(hit) = self.world.damage_monster_near_point(
                    arr.pos,
                    0.58,
                    26.0 + 28.0 * arr.power,
                    arr.dir,
                ) {
                    arr.stuck = true;
                    arr.vel = [0.0; 3];
                    if roll_arrow_sticky(hit.pos, arr.recovery_chance) {
                        arr.recoverable = true;
                        arrow_stick_positions.push(hit.pos);
                    } else {
                        arrow_impacts.push((hit.pos, 0.42));
                    }
                    if hit.defeated {
                        defeated_monster_bursts.push((hit.display_name.clone(), hit.pos));
                        self.status_flash = Some((format!("{} defeated!", hit.display_name), 2.2));
                    } else if hit.became_dazed {
                        self.status_flash = Some((format!("{} is Dazed!", hit.display_name), 2.0));
                    }
                    continue;
                }
                if let Some((body_idx, _, hit_dist)) =
                    self.xpbd
                        .raycast_grab_target(arr.pos, seg_dir, seg_len + 0.08, Some(self.world.player_ref_id.as_str()))
                {
                    let hit_pt = [
                        arr.pos[0] + seg_dir[0] * hit_dist,
                        arr.pos[1] + seg_dir[1] * hit_dist,
                        arr.pos[2] + seg_dir[2] * hit_dist,
                    ];
                    arr.pos = hit_pt;
                    arr.stuck = true;
                    arr.vel = [0.0; 3];
                    let imp = 38.0 + 75.0 * arr.power;
                    self.xpbd.apply_world_impulse(
                        body_idx,
                        hit_pt,
                        [
                            seg_dir[0] * imp,
                            (seg_dir[1] + 0.12) * imp,
                            seg_dir[2] * imp,
                        ],
                    );
                    if roll_arrow_sticky(hit_pt, arr.recovery_chance) {
                        arr.recoverable = true;
                        arrow_stick_positions.push(hit_pt);
                    } else {
                        arrow_impacts.push((hit_pt, 0.38));
                    }
                    continue;
                }
                if let Some(hit_dist) =
                    self.xpbd
                        .raycast_static_obstacles(arr.pos, seg_dir, seg_len + 0.06)
                {
                    let hit_pt = [
                        arr.pos[0] + seg_dir[0] * hit_dist,
                        arr.pos[1] + seg_dir[1] * hit_dist,
                        arr.pos[2] + seg_dir[2] * hit_dist,
                    ];
                    arr.pos = hit_pt;
                    arr.stuck = true;
                    arr.vel = [0.0; 3];
                    if roll_arrow_sticky(hit_pt, arr.recovery_chance) {
                        arr.recoverable = true;
                        arrow_stick_positions.push(hit_pt);
                    } else {
                        arrow_impacts.push((hit_pt, 0.36));
                    }
                    continue;
                }
            }
            arr.pos[0] += seg[0];
            arr.pos[1] += seg[1];
            arr.pos[2] += seg[2];
            let floor_h = crate::roof_visibility::sample_surface_height(
                arr.pos[0],
                arr.pos[2],
                crate::roof_visibility::plane_of_y_floor(arr.pos[1]),
                pool_spec.as_ref(),
                &self.world.entities,
            );
            if arr.pos[1] <= floor_h + 0.03
                || (arr.age_s > 0.04
                    && (arr.pos[0].abs() >= bounds[0] * 0.5 - 0.08
                        || arr.pos[2].abs() >= bounds[2] * 0.5 - 0.08
                        || arr.pos[1] >= bounds[1] - 0.08))
            {
                arr.pos[1] = arr.pos[1].max(floor_h + 0.03).min(bounds[1] - 0.08);
                arr.stuck = true;
                arr.vel = [0.0; 3];
                if roll_arrow_sticky(arr.pos, arr.recovery_chance) {
                    arr.recoverable = true;
                    arrow_stick_positions.push(arr.pos);
                } else {
                    arrow_impacts.push((arr.pos, 0.34));
                }
            }
        }
        let listener_now = self.current_player_pos();
        for sp in arrow_stick_positions {
            let _ = self.audio.play_category("arrow_impact", sp, listener_now);
        }
        for (hp, sc) in arrow_impacts {
            let _ = self.audio.play_category("arrow_impact", hp, listener_now);
            self.spawn_pop_burst(hp, true, sc);
            self.world.particles.spawn_burst(
                "core:particle_arrow_poof",
                hp,
                [0.0, 0.25, 0.0],
                10,
            );
        }
        for (disp, pos) in defeated_monster_bursts {
            self.spawn_pop_burst(pos, true, 1.85);
            self.spawn_pop_burst([pos[0], pos[1] + 0.26, pos[2]], false, 1.45);
            let _ = self.audio.play_category("pop_pickup", pos, listener_now);
            self.status_flash = Some((format!("{disp} defeated!"), 2.2));
        }
        self.flying_arrows.retain(|a| (!a.stuck || a.recoverable) && a.age_s < 12.0);

        // Apply True Directional Movement (TDM) 360Â° locomotion, banking & collisions to visitor_01
        let actor_start_positions: BTreeMap<String, [f32; 3]> = self.world.entities.iter()
            .filter(|ent| ent.kind == "Actor")
            .map(|ent| (ent.ref_id.clone(), ent.position))
            .collect();
        if let Some((actor_idx, actor_ref, target_w)) = pending_actor_tug {
            if let Some(ent_pos) = self
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == actor_ref)
                .map(|e| e.position)
            {
                let dx = target_w[0] - ent_pos[0];
                let dz = target_w[2] - ent_pos[2];
                let dist = (dx * dx + dz * dz).sqrt();
                if dist > 0.12 {
                    let nx = dx / dist;
                    let nz = dz / dist;
                    self.xpbd
                        .add_actor_impact(actor_idx, [nx * 0.35, 0.0, nz * 0.35]);
                    if dist > 0.25 {
                        let step_speed = ((dist - 0.25) * 1.6).min(1.25);
                        let mut cand_x = ent_pos[0] + nx * step_speed * dt;
                        let mut cand_z = ent_pos[2] + nz * step_speed * dt;
                        let pdx = cand_x - player_pos[0];
                        let pdz = cand_z - player_pos[2];
                        let pdist = (pdx * pdx + pdz * pdz).sqrt();
                        if pdist < 0.68 && pdist > 1e-4 {
                            cand_x = player_pos[0] + (pdx / pdist) * 0.68;
                            cand_z = player_pos[2] + (pdz / pdist) * 0.68;
                        }
                        let ([cx, cz], _) = self.xpbd.clamp_chamber_walkable(
                            [cand_x, cand_z],
                            ent_pos[1],
                            0.34,
                        );
                        if dist > 0.65 && self.active_seat_y.contains_key(&actor_ref) {
                            self.active_seat_y.remove(&actor_ref);
                            self.active_seat_yaw_deg.remove(&actor_ref);
                        }
                        if let Some(ent) =
                            self.world.entities.iter_mut().find(|e| e.ref_id == actor_ref)
                        {
                            ent.position[0] = cx;
                            ent.position[2] = cz;
                            let target_yaw = dx.atan2(dz);
                            let cur_yaw = ent.rotation_deg[1].to_radians();
                            let yaw_diff = shortest_angle_diff_rad(cur_yaw, target_yaw);
                            let max_turn = 4.5 * dt;
                            ent.rotation_deg[1] =
                                (cur_yaw + yaw_diff.clamp(-max_turn, max_turn)).to_degrees();
                            if dist > 0.65 && ent.posture.starts_with("sitting") {
                                ent.posture = "standing".to_string();
                            }
                        }
                        self.xpbd.actors[actor_idx].actor_pos[0] = cx;
                        self.xpbd.actors[actor_idx].actor_pos[2] = cz;
                    }
                }
            }
        }
        let mut chamber_floor_y: f32 = 0.0;
        let player_warm_auras = self.collect_warm_hands_auras();
        if !player_ragdolled {
        if let Some(player) = self.world.entities.iter_mut().find(|e| e.ref_id == self.world.player_ref_id.as_str()) {
            player.move_target = None;
            if (player.rotation_deg[1] - self.tdm.last_written_yaw_deg).abs() > 0.05 {
                self.tdm.smooth_yaw_rad = player.rotation_deg[1].to_radians();
            }

            let (sy, cy) = self.camera.yaw.sin_cos();
            let right = [-cy, sy];
            let mut move_x = sy * fwd + right[0] * strafe;
            let mut move_z = cy * fwd + right[1] * strafe;
            let mlen = (move_x * move_x + move_z * move_z).sqrt();
            let in_pool = player_in_pool;

            let bow_aiming = matches!(self.bow_phase, BowDrawPhase::Drawing | BowDrawPhase::Holding);
            let bow_tracking = matches!(
                self.bow_phase,
                BowDrawPhase::Drawing | BowDrawPhase::Holding | BowDrawPhase::Releasing
            );

            self.tdm.player_move_dir = if !self.camera.first_person
                && !bow_aiming
                && !blocking_now
                && self.swing_timer_s <= 0.0
            {
                "forward"
            } else if fwd.abs() >= strafe.abs() {
                if fwd >= 0.0 { "forward" } else { "backward" }
            } else if strafe >= 0.0 {
                "right"
            } else {
                "left"
            };

            let prev_yaw = self.tdm.smooth_yaw_rad;
            let base_turn = 10.5f32;
            let aim_alpha = 1.0 - (-18.0 * dt).exp();
            let target_bow_w = if bow_aiming { 1.0 } else { 0.0 };
            let target_bow_p = if bow_aiming {
                arrow_dir[1].clamp(-0.82, 0.82).asin()
            } else {
                0.0
            };
            self.tdm.bow_aim_weight += (target_bow_w - self.tdm.bow_aim_weight) * aim_alpha;
            self.tdm.bow_aim_pitch_rad += (target_bow_p - self.tdm.bow_aim_pitch_rad) * aim_alpha;

            let seated_yaw_opt = if mlen <= 0.001 && self.player_grounded {
                self.active_seat_yaw_deg.get(self.world.player_ref_id.as_str()).copied()
            } else {
                None
            };
            if let Some(seat_yaw_deg) = seated_yaw_opt {
                if self.camera.first_person && !self.camera.in_dialogue() {
                    let seat_yaw_rad = seat_yaw_deg.to_radians();
                    let diff = shortest_angle_diff_rad(seat_yaw_rad, self.camera.yaw);
                    if diff.abs() > 2.05 {
                        self.camera.yaw = seat_yaw_rad + 2.05 * diff.signum();
                    }
                }
            }

            if mlen > 0.001 || !self.player_grounded || self.camera.first_person || bow_tracking {
                self.tdm.tip_active = false;
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    ap.foot_lock_world_xz = [None, None];
                    ap.foot_step_t = [1.0, 1.0];
                }
            }

            let (desired_yaw, rot_speed) = if let Some(seat_yaw_deg) = seated_yaw_opt {
                (seat_yaw_deg.to_radians(), 1000.0)
            } else if self.camera.first_person {
                (self.camera.yaw, 1000.0)
            } else if bow_tracking {
                self.tdm.tip_active = false;
                (arrow_yaw, -1.0)
            } else if blocking_now {
                let aim_yaw = combat_yaw;
                if mlen > 0.001 {
                    (aim_yaw, base_turn * 3.5)
                } else {
                    const TIP_LIMIT_RAD: f32 = 0.92;
                    let raw_diff = shortest_angle_diff_rad(prev_yaw, aim_yaw);
                    if !self.tdm.tip_active && raw_diff.abs() > TIP_LIMIT_RAD {
                        self.tdm.tip_active = true;
                        self.tdm.tip_target_yaw = aim_yaw;
                        let lead = if raw_diff > 0.0 { 0 } else { 1 };
                        let trail = 1 - lead;
                        if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                            for fi in 0..2 {
                                if let Some(locked) = ap.foot_lock_world_xz[fi] {
                                    ap.foot_step_from_xz[fi] = locked;
                                }
                            }
                            ap.foot_step_t[lead] = 0.0;
                            ap.foot_step_t[trail] = -0.35;
                        }
                    }
                    if self.tdm.tip_active {
                        if shortest_angle_diff_rad(self.tdm.tip_target_yaw, aim_yaw).abs() > 0.35 {
                            self.tdm.tip_target_yaw = aim_yaw;
                        }
                        let feet_settled = self
                            .anim_players
                            .get(self.world.player_ref_id.as_str())
                            .is_none_or(|ap| ap.foot_step_t[0] >= 1.0 && ap.foot_step_t[1] >= 1.0);
                        if shortest_angle_diff_rad(self.tdm.smooth_yaw_rad, self.tdm.tip_target_yaw)
                            .abs()
                            < 0.05
                            && feet_settled
                        {
                            self.tdm.tip_active = false;
                        }
                        (self.tdm.tip_target_yaw, 4.6)
                    } else {
                        (prev_yaw, 0.0)
                    }
                }
            } else if self.left_cast_pulse_s > 0.15 || self.right_cast_pulse_s > 0.15 {
                (combat_yaw, base_turn * 3.5)
            } else if self.swing_timer_s > 0.0 {
                let prog = 1.0 - (self.swing_timer_s / self.tdm.swing_total_s.max(0.2));
                let mult = if prog < 0.28 {
                    6.0
                } else if prog < 0.65 {
                    1.2
                } else {
                    0.0
                };
                (combat_yaw, base_turn * mult)
            } else if self.input.auto_move {
                (self.camera.yaw, base_turn * 2.0)
            } else if mlen > 0.001 {
                let target_yaw = move_x.atan2(move_z);
                let mult = if !self.player_grounded {
                    if in_pool { 2.0 } else { 0.35 }
                } else if in_pool {
                    0.65
                } else if self.player_sprinting {
                    2.0
                } else if !walking && !self.input.sneaking {
                    1.5
                } else {
                    1.2
                };
                (target_yaw, base_turn * mult)
            } else {
                (prev_yaw, 0.0)
            };

            let yaw_diff = shortest_angle_diff_rad(prev_yaw, desired_yaw);
            if rot_speed >= 999.0 {
                self.tdm.smooth_yaw_rad = desired_yaw;
                self.tdm.yaw_vel_rad_s = 0.0;
            } else if rot_speed < 0.0 {
                let step = yaw_diff * (1.0 - (-14.0 * dt).exp());
                self.tdm.smooth_yaw_rad = prev_yaw + step;
                self.tdm.yaw_vel_rad_s = step / dt;
            } else if rot_speed > 0.0 {
                let max_step = rot_speed * dt;
                let step = yaw_diff.clamp(-max_step, max_step);
                self.tdm.smooth_yaw_rad = prev_yaw + step;
                self.tdm.yaw_vel_rad_s = step / dt;
            } else {
                self.tdm.yaw_vel_rad_s = 0.0;
            }
            self.tdm.bow_aim_yaw_residual_rad = if bow_aiming || self.tdm.bow_aim_weight > 0.02 {
                shortest_angle_diff_rad(self.tdm.smooth_yaw_rad, arrow_yaw)
            } else {
                0.0
            };
            self.tdm.block_yaw_residual_rad = if blocking_now && !bow_aiming {
                shortest_angle_diff_rad(self.tdm.smooth_yaw_rad, combat_yaw).clamp(-1.05, 1.05)
            } else {
                0.0
            };
            player.rotation_deg[1] = self.tdm.smooth_yaw_rad.to_degrees();
            self.tdm.last_written_yaw_deg = player.rotation_deg[1];

            let mut speed_norm = 0.0f32;
            if mlen > 0.001 {
                self.active_seat_y.remove(self.world.player_ref_id.as_str());
                self.active_seat_yaw_deg.remove(self.world.player_ref_id.as_str());
                move_x /= mlen;
                move_z /= mlen;
                let mut speed: f32 = if self.player_sprinting {
                    speed_norm = 1.0;
                    5.4
                } else if self.input.sneaking || walking {
                    speed_norm = 0.35;
                    1.6
                } else {
                    speed_norm = 0.65;
                    3.85
                };
                if in_pool {
                    speed *= 0.68;
                }
                if blocking_now {
                    speed = (speed * 0.62).min(1.6);
                } else if bow_aiming {
                    speed *= 0.65;
                } else if self.swing_timer_s > 0.0 && self.swing_is_heavy {
                    speed *= 0.85;
                }
                if self.player_grounded && !self.camera.first_person && yaw_diff.abs() > 2.35 && speed_norm > 0.5 {
                    speed *= 0.45;
                }
                player.position[0] += move_x * speed * dt;
                player.position[2] += move_z * speed * dt;
                player.posture = if in_pool && !self.player_grounded {
                    "swimming".to_string()
                } else if self.input.sneaking {
                    "sneaking".to_string()
                } else {
                    "standing".to_string()
                };
            } else if in_pool && !self.player_grounded {
                player.posture = "swimming".to_string();
            } else if player.posture == "swimming" && !in_pool {
                player.posture = "standing".to_string();
            } else if self.input.is_held(GameAction::Groove)
                && self.player_grounded
                && self.swing_timer_s <= 0.0
                && !self.active_seat_y.contains_key(self.world.player_ref_id.as_str())
            {
                player.posture = "grooving".to_string();
            } else if player.posture == "grooving" {
                player.posture = "standing".to_string();
            } else if player.posture == "warming_hands" {
                let active_aura = Self::find_facing_warm_aura(
                    &player_warm_auras,
                    player.position,
                    player.rotation_deg[1].to_radians(),
                );
                if !self.player_grounded || self.swing_timer_s > 0.0 || active_aura.is_none() {
                    player.posture = "standing".to_string();
                } else if let Some(aura) = active_aura {
                    player.material.temperature_k =
                        (player.material.temperature_k + aura.heat_gain_k_per_s * dt).min(aura.max_temp_k);
                    player.material.wetness_ratio =
                        (player.material.wetness_ratio - aura.dry_rate_per_s * dt).max(0.0);
                }
            } else if player.posture == "standing" && self.player_grounded && self.swing_timer_s <= 0.0 {
                if let Some(aura) = Self::find_facing_warm_aura(
                    &player_warm_auras,
                    player.position,
                    player.rotation_deg[1].to_radians(),
                ) {
                    // Stand right next to and facing a lit core:warm_hands brazier.
                    player.posture = "warming_hands".to_string();
                    player.material.temperature_k =
                        (player.material.temperature_k + aura.heat_gain_k_per_s * dt).min(aura.max_temp_k);
                    player.material.wetness_ratio =
                        (player.material.wetness_ratio - aura.dry_rate_per_s * dt).max(0.0);
                }
            }

            let max_lean = 10.0f32.to_radians();
            let target_roll = if self.player_grounded && !self.camera.first_person {
                (-self.tdm.yaw_vel_rad_s * 0.055 * speed_norm * 2.0).clamp(-max_lean, max_lean)
            } else {
                0.0
            };
            let target_pitch = if self.player_grounded && self.player_moving {
                if self.player_sprinting { 0.08 } else if !walking && !blocking_now { 0.04 } else { 0.0 }
            } else {
                0.0
            };
            let lean_alpha = (4.0 * dt).min(1.0);
            self.tdm.lean_roll_rad += (target_roll - self.tdm.lean_roll_rad) * lean_alpha;
            self.tdm.lean_pitch_rad += (target_pitch - self.tdm.lean_pitch_rad) * lean_alpha;

            if self.player_grounded
                && self.swing_timer_s > 0.0
                && self.swing_is_heavy
                && matches!(self.power_attack_dir, PowerAttackDir::Forward | PowerAttackDir::Sprint)
            {
                let prog = 1.0 - (self.swing_timer_s / self.tdm.swing_total_s.max(0.2));
                if prog < 0.42 {
                    let l_spd = if self.power_attack_dir == PowerAttackDir::Sprint { 4.4_f32 } else { 3.2_f32 };
                    player.position[0] += combat_dir[0] * l_spd * dt;
                    player.position[2] += combat_dir[2] * l_spd * dt;
                }
            }
            if !self.player_grounded {
                self.active_seat_y.remove(self.world.player_ref_id.as_str());
                self.active_seat_yaw_deg.remove(self.world.player_ref_id.as_str());
            }

            let is_sitting = self.active_seat_y.contains_key(self.world.player_ref_id.as_str());
            let ([cx, cz], cfy) = if is_sitting {
                ([player.position[0], player.position[2]], 0.0)
            } else {
                self.xpbd
                    .clamp_chamber_walkable([player.position[0], player.position[2]], player.position[1], 0.34)
            };
            chamber_floor_y = cfy;
            player.position[0] = cx;
            player.position[2] = cz;
        }
        }

        // Phase 2: Prefab walk surfaces (stairs/ramps/bridges/floor
        // tiles) raise the support height above the chamber floor. The
        // chamber keeps XZ clamping; the highest standable surface wins.
        // The sampler reads all entities immutably, so it runs on a position
        // snapshot; only the final Y write takes a mutable borrow.
        if !player_ragdolled {
            let ppos = self
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == self.world.player_ref_id.as_str())
                .map(|e| e.position)
                .unwrap_or_default();
            let base_plane = crate::roof_visibility::plane_of_y_floor(ppos[1]);
            let surface_y = crate::roof_visibility::sample_surface_height(
                ppos[0],
                ppos[2],
                base_plane,
                pool_spec.as_ref(),
                &self.world.entities,
            );
            let floor_y = surface_y.max(chamber_floor_y);

            let grav = if floor_y < -0.1 && ppos[1] < -0.15 {
                -2.2
            } else {
                -13.5
            };
            self.player_vel_y += grav * dt;
            if floor_y < -0.1 && ppos[1] < -0.15 {
                self.player_vel_y *= (1.0 - 4.5 * dt).max(0.2);
            }
            let mut new_y = ppos[1] + self.player_vel_y * dt;
            if new_y <= floor_y {
                self.last_impact_vy = (-self.player_vel_y).max(0.0);
                new_y = floor_y;
                self.player_vel_y = 0.0;
                self.player_grounded = true;
            }
            if let Some(player) = self.world.entities.iter_mut().find(|e| e.ref_id == self.world.player_ref_id.as_str()) {
                player.position[1] = new_y;
            }
        }

        // Landing, Big-Fall Ragdoll, Pivot & Move-Stop triggers (WaterEntry & foot-kicks run uniformly for all actors after behavior/grounding)
        let player_ai_opt = self.xpbd.actors.iter().position(|a| a.is_player);
        let held_mass_kg = self.hands.drawn_weapon_mass_kg();
        if let Some(pai) = player_ai_opt {
            self.xpbd.set_actor_held_mass(pai, held_mass_kg);
        }
        let weight_scale = 1.0 + (held_mass_kg / 8.0).clamp(0.0, 0.9);

        if self.tdm.yaw_vel_rad_s.abs() > 3.5 && self.player_grounded {
            if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                if !rp.has_active(ReactionEvent::TurnPivot) {
                    let turn_sign = self.tdm.yaw_vel_rad_s.signum();
                    if let Some(mut imp) = rp.trigger(
                        &self.assets.reactions,
                        ReactionEvent::TurnPivot,
                        0.85 * weight_scale,
                        [turn_sign, 0.0, 0.4],
                    ) {
                        imp[0] *= turn_sign;
                        if let Some(pai) = player_ai_opt {
                            self.xpbd.add_actor_impact(pai, imp);
                        }
                    }
                }
            }
        }

        if !self.tdm.was_grounded && self.player_grounded {
            let impact_vy = self.last_impact_vy;
            self.last_impact_vy = 0.0;
            if impact_vy > 8.5 {
                if let Some(pai) = player_ai_opt {
                    self.xpbd.trigger_actor_ragdoll(pai, [0.0, -impact_vy * 0.45, 0.0], 0.85);
                }
            } else {
                if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
                    ap.trigger_action("hop_land", false);
                }
                if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                    let scale = (impact_vy / 5.5).clamp(0.45, 1.6) * weight_scale;
                    if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::JumpLand, scale, [0.0, -0.3, 1.0]) {
                        if let Some(pai) = player_ai_opt {
                            self.xpbd.add_actor_impact(pai, imp);
                        }
                    }
                }
            }
        } else if let Some(ap) = self.anim_players.get_mut(self.world.player_ref_id.as_str()) {
            if self.tdm.was_sprinting_or_running
                && !self.player_moving
                && self.player_grounded
                && self.swing_timer_s <= 0.0
                && !ap.is_action_active()
            {
                ap.trigger_action("halt_settle", true);
                ap.overlay_weight = 0.25;
                if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                    if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::MoveStop, weight_scale, [0.0, 0.0, 1.0]) {
                        if let Some(pai) = player_ai_opt {
                            self.xpbd.add_actor_impact(pai, imp);
                        }
                    }
                }
            } else if self.player_moving && ap.overlay_clip.as_deref() == Some("halt_settle") {
                ap.clear_overlay();
            }
        }
        self.tdm.was_moving = self.player_moving;
        self.tdm.was_grounded = self.player_grounded;

        // Sprinting body-bump against other actors
        if self.player_sprinting && self.bump_cooldown_s <= 0.0 {
            let p_now = self
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == self.world.player_ref_id.as_str())
                .map(|e| (e.position, e.rotation_deg[1].to_radians()))
                .unwrap_or(([0.0; 3], 0.0));
            for (ai, actor) in self.xpbd.actors.iter().enumerate() {
                if actor.is_player || actor.is_ragdolled() {
                    continue;
                }
                let dx = actor.actor_pos[0] - p_now.0[0];
                let dz = actor.actor_pos[2] - p_now.0[2];
                let d = (dx * dx + dz * dz).sqrt();
                if d < 0.82 && d > 0.05 {
                    let chest_b = actor.body_indices[2];
                    let ref_id = actor.ref_id.clone();
                    let pt = self.xpbd.bodies[chest_b].pos;
                    self.xpbd
                        .apply_world_impulse(chest_b, pt, [dx / d * 14.0, 1.5, dz / d * 14.0]);
                    if let Some(rp) = self.reaction_players.get_mut(&ref_id) {
                        if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::BodyBump, 1.1, [-dx / d, 0.2, -dz / d]) {
                            self.xpbd.add_actor_impact(ai, imp);
                        }
                    }
                    if let Some(rp) = self.reaction_players.get_mut(self.world.player_ref_id.as_str()) {
                        if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::BodyBump, 0.8, [dx / d, 0.1, dz / d]) {
                            if let Some(pai) = player_ai_opt {
                                self.xpbd.add_actor_impact(pai, imp);
                            }
                        }
                    }
                    let _ = self.audio.play_category("bump", pt, p_now.0);
                    self.bump_cooldown_s = 1.0;
                    break;
                }
            }
        }

        self.behavior.step(
            &mut self.world,
            &self.sanctuary_url,
            self.hands.primary_drawn_weapon().is_some(),
            dt,
        );
        self.sim_tick_accum_s = (self.sim_tick_accum_s + dt).min(FIXED_DT * 4.0);
        while self.sim_tick_accum_s + 1e-6 >= FIXED_DT {
            self.sim_tick_accum_s = (self.sim_tick_accum_s - FIXED_DT).max(0.0);
            self.world.step_one_tick();
        }
        self.ground_non_player_actors(dt);

        // Unified Water Entry reactions across all actors (player & NPCs)
        let wet_probes: Vec<(String, usize, bool)> = self
            .xpbd
            .actors
            .iter()
            .enumerate()
            .filter_map(|(ai, a)| {
                self.world
                    .entities
                    .iter()
                    .find(|e| e.ref_id == a.ref_id)
                    .map(|e| {
                        let wet = crate::roof_visibility::sample_surface_height(
                            e.position[0],
                            e.position[2],
                            crate::roof_visibility::plane_of_y_floor(e.position[1]),
                            pool_spec.as_ref(),
                            &self.world.entities,
                        ) < -0.1;
                        (a.ref_id.clone(), ai, wet)
                    })
            })
            .collect();
        for (ref_id, ai, now_wet) in wet_probes {
            let st = self.actor_wade_states.entry(ref_id.clone()).or_default();
            if !st.prev_wet && now_wet {
                if let Some(rp) = self.reaction_players.get_mut(&ref_id) {
                    if let Some(imp) = rp.trigger(&self.assets.reactions, ReactionEvent::WaterEntry, 1.0, [0.0, 0.2, 1.0]) {
                        self.xpbd.add_actor_impact(ai, imp);
                    }
                }
            }
            st.prev_wet = now_wet;
            if ref_id == self.world.player_ref_id.as_str() {
                self.prev_player_wet = now_wet;
            }
        }

        // Unified walking/sprinting foot-kick on floor props (all actors)
        let actor_kick_probes: Vec<([f32; 3], f32, bool)> = self
            .world
            .entities
            .iter()
            .filter(|e| e.kind == "Actor" && !e.posture.starts_with("sitting"))
            .filter_map(|e| {
                if e.ref_id == self.world.player_ref_id.as_str() {
                    if !self.player_moving {
                        return None;
                    }
                    let p_speed = if self.player_sprinting { 5.4 } else { 3.2 };
                    Some((e.position, p_speed, self.player_sprinting))
                } else {
                    let start = actor_start_positions.get(&e.ref_id).copied().unwrap_or(e.position);
                    let h_speed = (e.position[0] - start[0]).hypot(e.position[2] - start[2]) / dt;
                    if h_speed <= 0.2 && e.move_speed_mps <= 0.2 {
                        return None;
                    }
                    let sprinting = e.move_gait == oasis_sim::MoveGait::Run && h_speed >= 4.0;
                    Some((e.position, h_speed.max(e.move_speed_mps).max(2.0), sprinting))
                }
            })
            .collect();
        if !actor_kick_probes.is_empty() {
            let grabbed_bi = self.xpbd.grab_tether.as_ref().map(|g| g.body_idx);
            let mut kicks: Vec<(usize, [f32; 3], [f32; 3])> = Vec::new();
            for (a_pos, a_speed, is_sprint) in actor_kick_probes {
                for (bi, b) in self.xpbd.bodies.iter().enumerate() {
                    if !b.active || b.kinematic || b.owner_actor.is_some() || grabbed_bi == Some(bi) {
                        continue;
                    }
                    if b.pos[1] < a_pos[1] - 0.15 || b.pos[1] > a_pos[1] + 0.65 {
                        continue;
                    }
                    let prop_r = match b.shape {
                        oasis_core::xpbd::XpbdShape::RoundCushion { .. } => 0.32,
                        _ => 0.18,
                    };
                    let dx = b.pos[0] - a_pos[0];
                    let dz = b.pos[2] - a_pos[2];
                    let d_xz = (dx * dx + dz * dz).sqrt();
                    if d_xz < 0.34 + prop_r && d_xz > 1e-4 {
                        let nx = dx / d_xz;
                        let nz = dz / d_xz;
                        let v_along = b.vel[0] * nx + b.vel[2] * nz;
                        if v_along < a_speed * 0.85 {
                            let body_mass = (1.0 / b.inv_mass.max(1e-4)).max(0.25);
                            let kick_ns = (if is_sprint { 3.4 } else { 1.7 }) * body_mass.clamp(0.35, 3.5);
                            kicks.push((
                                bi,
                                [b.pos[0], b.pos[1] - 0.02, b.pos[2]],
                                [nx * kick_ns, 0.22 * kick_ns, nz * kick_ns],
                            ));
                        }
                    }
                }
            }
            for (bi, pt, imp) in kicks {
                self.xpbd.apply_world_impulse(bi, pt, imp);
            }
        }
        if self.audio.active_soundscape_id() != self.world.cell.soundscape.as_deref() {
            if let Err(error) = self.audio.transition_to(self.world.cell.soundscape.as_deref()) {
                eprintln!("[oasis-audio] {error}");
            }
        }
        self.update_object_audio();
        for ent in &self.world.entities {
            if ent.kind == "Actor" && ent.ref_id != self.world.player_ref_id.as_str() {
                if ent.posture.starts_with("sitting") {
                    let seat_y = ent
                        .pending_seat
                        .as_ref()
                        .map(|ps| ps.seat_pos[1])
                        .unwrap_or_else(|| {
                            if ent.posture == "sitting_lounge" {
                                0.49
                            } else {
                                0.19
                            }
                        });
                    self.active_seat_y.insert(ent.ref_id.clone(), seat_y);
                } else {
                    self.active_seat_y.remove(&ent.ref_id);
                }
            }
        }
        if self.behavior.dialogue.partner_ref_id.is_none() && self.camera.in_dialogue() {
            self.camera.exit_dialogue(&self.assets.dialogue_cam_cfg);
        }
        if let Some(pid) = self.behavior.dialogue.partner_ref_id.clone() {
            if let Some(ent) = self.world.entities.iter().find(|e| e.ref_id == pid) {
                let fallback_head = [
                    ent.position[0],
                    ent.position[1] + if ent.posture.starts_with("sitting") { 1.20 } else { 1.52 },
                    ent.position[2],
                ];
                let head_w = self.actor_head_world.get(&pid).copied().unwrap_or(fallback_head);
                self.camera.dialogue.target_head_world = Some(head_w);
            }
        }
        {
            let (p_sit, mut p_yaw) = self
                .world
                .entities
                .iter()
                .find(|e| e.ref_id == self.world.player_ref_id.as_str())
                .map(|e| (e.posture.starts_with("sitting"), e.rotation_deg[1]))
                .unwrap_or((false, 180.0));
            let player_head = self.camera_head_pos();
            let room_half = self.world.cell.bounds_m[0] * 0.5;
            self.camera.step_dialogue(
                player_head,
                p_sit,
                &mut p_yaw,
                room_half,
                &self.assets.dialogue_cam_cfg,
                dt,
            );
            if self.camera.in_dialogue() && !p_sit {
                if let Some(p_ent) = self.world.entities.iter_mut().find(|e| e.ref_id == self.world.player_ref_id.as_str()) {
                    p_ent.rotation_deg[1] = p_yaw;
                }
            }
        }
        self.input.clear_frame_deltas();

        // Evaluate quaternion AnimGraph + Foot IK + Look-At IK, then sync XPBD targets
        let wind_world = [
            (self.time_s * 1.1).sin() * 0.22,
            0.0,
            (self.time_s * 0.85).cos() * 0.18,
        ];

        let player_now = self
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == self.world.player_ref_id.as_str())
            .map(|e| e.position)
            .unwrap_or([0.0; 3]);
        self.world.step_active_scene(dt);
        if let Some(promoted) = self.world.promote_linked_cell_at_pos(player_now) {
            self.status_flash = Some((format!("Entered {promoted}"), 1.8));
        }
        let sebile_now = self
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "sebile_01")
            .map(|e| e.position);
        let horizontal_speed = |ref_id: &str, position: [f32; 3]| {
            actor_start_positions.get(ref_id).map_or(0.0, |start| {
                (position[0] - start[0]).hypot(position[2] - start[2]) / dt
            })
        };
        self.tdm.was_sprinting_or_running = !self.input.sneaking
            && horizontal_speed(self.world.player_ref_id.as_str(), player_now) >= 2.7;

        let primary_weap = self.hands.primary_drawn_weapon().cloned();
        let right_hold_clip = if self.hands.sheathed {
            None
        } else if let Some(tw) = &self.hands.two_handed {
            Some(tw.hold_clip_name())
        } else if let Some(HandItem::Weapon(rw)) = &self.hands.right {
            Some(rw.hold_clip_name())
        } else {
            None
        };

        let mut cached_world_mats: Vec<([Mat4; MAX_BONES], [Mat4; MAX_BONES], f32)> = Vec::new();
        let mut footstep_events = Vec::new();
        for (ai, ent) in self
            .world
            .entities
            .iter()
            .filter(|e| e.kind == "Actor")
            .enumerate()
        {
            let is_player = ent.ref_id == self.world.player_ref_id.as_str();
            let speed = horizontal_speed(&ent.ref_id, ent.position);
            let moving = speed > 0.05;
            let sneaking = if is_player {
                self.input.sneaking
            } else {
                ent.posture == "sneaking"
            };
            let ap = self.anim_players.entry(ent.ref_id.clone()).or_default();
            let was_jogging = ap.active_clip.starts_with("jog_");
            let walking_now = speed < if was_jogging { 2.55 } else { 2.85 };
            let wants_sprint = if is_player {
                self.player_sprinting
            } else {
                ent.move_gait == oasis_sim::MoveGait::Run
            };
            let sprinting = wants_sprint
                && speed >= if ap.active_clip == "dash_fwd" { 4.5 } else { 4.7 };
            let airborne_now = if is_player { !self.player_grounded && ent.posture != "swimming" } else { false };
            let weapon_type = if is_player {
                primary_weap
                    .as_ref()
                    .map(|e| e.class_prefix())
                    .unwrap_or("unarmed")
            } else {
                "unarmed"
            };
            let move_dir = if is_player { self.tdm.player_move_dir } else { "forward" };
            let wet = self.world.cell.water_pool.as_ref().is_some_and(|wp| {
                (ent.position[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                    && (ent.position[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
            });

            let desired_clip = self
                .assets
                .rules
                .select_clip(&AnimEvalContext {
                    actor_id: &ent.base_editor_id,
                    posture: &ent.posture,
                    weapon_type,
                    moving,
                    walking: walking_now,
                    sprinting,
                    sneaking,
                    wet,
                    airborne: airborne_now,
                    move_dir,
                })
                .unwrap_or("idle_breathe")
                .to_string();

            if is_player {
                ap.set_hold_clip(right_hold_clip);
            }
            ap.set_base_clip(&desired_clip);
            let is_ragdolled = self.xpbd.actors.get(ai).is_some_and(|a| a.is_ragdolled());
            let use_stationary_foot_lock = !moving
                && !(is_player && self.player_moving)
                && !(is_player
                    && matches!(
                        self.bow_phase,
                        BowDrawPhase::Drawing | BowDrawPhase::Holding | BowDrawPhase::Releasing
                    ))
                && !airborne_now
                && !is_ragdolled
                && !(is_player && self.camera.first_person)
                && !ent.posture.starts_with("sitting")
                && !ap.clip_drives_foot_locomotion();
            if use_stationary_foot_lock {
                ap.foot_lock_blend = (ap.foot_lock_blend + dt / 0.12).min(1.0);
            } else {
                ap.foot_lock_blend = (ap.foot_lock_blend - dt / 0.12).max(0.0);
                if ap.foot_lock_blend <= 1e-4 {
                    ap.foot_lock_world_xz = [None, None];
                    ap.foot_step_t = [1.0, 1.0];
                }
            }
            let base_skel = self.assets.skeleton_for(ent.skeleton_path.as_deref());
            let actor_skel: &CompiledSkeleton = if base_skel.has_active_morph_deltas(&ent.body_morphs) {
                let mut mkey = String::from(ent.skeleton_path.as_deref().unwrap_or("default"));
                for (mn, &mw) in &ent.body_morphs {
                    if mw.abs() > 1e-4 && base_skel.morph_bone_deltas.contains_key(mn) {
                        use std::fmt::Write;
                        let q = (mw * 1000.0).round() as i32;
                        let _ = write!(mkey, "|{mn}={q}");
                    }
                }
                if !self.morphed_skeleton_cache.contains_key(&mkey) {
                    if self.morphed_skeleton_cache.len() >= 64 {
                        self.morphed_skeleton_cache.clear();
                    }
                    self.morphed_skeleton_cache
                        .insert(mkey.clone(), base_skel.with_morphs(&ent.body_morphs));
                }
                self.morphed_skeleton_cache.get(&mkey).unwrap_or(base_skel)
            } else {
                base_skel
            };
            let mut pose = ap.step_and_evaluate(actor_skel, &self.assets.clips, dt);

            if is_player && self.block_weight > 0.005 {
                if self.hands.has_shield_drawn() {
                    if let Some(clip) = self.assets.clips.get("idle_shield_loop") {
                        pose.blend_clip_tracks_filtered(
                            actor_skel,
                            clip,
                            self.time_s,
                            self.block_weight,
                            is_left_arm_bone,
                        );
                    }
                } else {
                    let guard_name = if self
                        .hands
                        .primary_drawn_weapon()
                        .is_some_and(|w| w.is_heavy())
                    {
                        "combat_idle_2h"
                    } else {
                        "combat_idle_1h"
                    };
                    if let Some(clip) = self.assets.clips.get(guard_name) {
                        pose.blend_clip_tracks_filtered(
                            actor_skel,
                            clip,
                            self.time_s,
                            self.block_weight,
                            is_upper_body_bone,
                        );
                    }
                }
            }

            if is_player && self.tdm.bow_aim_weight > 0.005 {
                pose.apply_aim_yaw_pitch(
                    actor_skel,
                    self.tdm.bow_aim_yaw_residual_rad.clamp(-0.95, 0.95),
                    self.tdm.bow_aim_pitch_rad,
                    self.tdm.bow_aim_weight,
                );
            }
            if is_player && self.player_grounded && matches!(ent.posture.as_str(), "standing" | "sneaking") {
                apply_directional_lean(
                    actor_skel,
                    &mut pose,
                    self.tdm.lean_roll_rad,
                    self.tdm.lean_pitch_rad,
                );
            }

            // Apply XPBD impact spring + procedural reaction behaviours (player & Sebile)
            if !self.xpbd.actors.get(ai).is_some_and(|a| a.is_ragdolled()) {
                let mut weights = self
                    .reaction_players
                    .entry(ent.ref_id.clone())
                    .or_default()
                    .step_and_weights(dt);
                if is_player && self.hands.has_anything_drawn() {
                    weights.arms_spread = 0.0;
                }
                let imp_off = self.xpbd.actor_impact_offset(ai);
                pose.apply_impact_spring(actor_skel, imp_off, &weights);
            }

            // Align seated Pelvis height flush onto the active Sit activator surface
            let actor_s = actor_visual_scale(ent).max(0.05);
            if ent.posture.starts_with("sitting") {
                if let (Some(&seat_y), Some(pelv_i)) = (
                    self.active_seat_y.get(&ent.ref_id),
                    actor_skel.bone_index("Pelvis"),
                ) {
                    pose.local_pos[pelv_i][1] =
                        ((seat_y - ent.position[1]) / actor_s) + 0.085;
                }
            }

            // Analytical Two-Bone Foot/Ankle IK with surface-normal alignment, world-XZ foot lock & turn shuffle
            let mut ik_foot_clearances: Option<[f32; 2]> = None;
            let mut ik_foot_world_pos = [[0.0f32; 3]; 2];
            if !airborne_now
                && !is_ragdolled
                && !ent.posture.starts_with("sitting")
                && !ap.clip_overrides_foot_ik()
            {
                let (pre_wm, _, _) = actor_skel.pose_to_world_and_palette(&pose);
                let (sy, cy) = ent.rotation_deg[1].to_radians().sin_cos();
                let s = actor_s;
                let fl = actor_skel
                    .bone_index("Foot.L")
                    .map(|i| [pre_wm[i][12], pre_wm[i][14]])
                    .unwrap_or([0.095, 0.02]);
                let fr = actor_skel
                    .bone_index("Foot.R")
                    .map(|i| [pre_wm[i][12], pre_wm[i][14]])
                    .unwrap_or([-0.095, 0.02]);
                let to_world_xz = |local_xz: [f32; 2]| -> [f32; 2] {
                    [
                        ent.position[0] + (local_xz[0] * cy + local_xz[1] * sy) * s,
                        ent.position[2] + (-local_xz[0] * sy + local_xz[1] * cy) * s,
                    ]
                };
                let ideal_world_xz = [to_world_xz(fl), to_world_xz(fr)];

                let (ground_world_xz, lock_actor_xz, lift_y) = if ap.foot_lock_blend > 1e-4 {
                    let step_goal_world_xz = if ap.active_clip == "groove_dance" {
                        let foot_bind = |name: &str, fallback: [f32; 2]| {
                            actor_skel.bone_index(name).map_or(fallback, |i| {
                                let r = actor_skel.rest_world_pos[i];
                                [r[0], r[2]]
                            })
                        };
                        [
                            to_world_xz(foot_bind("Foot.L", [0.095, 0.02])),
                            to_world_xz(foot_bind("Foot.R", [-0.095, 0.02])),
                        ]
                    } else {
                        ideal_world_xz
                    };
                    if use_stationary_foot_lock {
                        lock_world_foot_targets(&mut ap.foot_lock_world_xz, step_goal_world_xz);
                    }

                    let shuffle_threshold = 0.11 * s;
                    let mut lift = [0.0f32, 0.0f32];
                    let mut targets_w = [step_goal_world_xz[0], step_goal_world_xz[1]];
                    for fi in 0..2 {
                        let iw = step_goal_world_xz[fi];
                        if use_stationary_foot_lock && ap.foot_step_t[fi] >= 1.0 && ap.foot_step_t[1 - fi] >= 0.45 {
                            let locked = ap.foot_lock_world_xz[fi].unwrap_or(iw);
                            if (locked[0] - iw[0]).hypot(locked[1] - iw[1]) > shuffle_threshold {
                                ap.foot_step_from_xz[fi] = locked;
                                ap.foot_step_t[fi] = 0.0;
                            }
                        }
                        let locked_pos = if ap.foot_step_t[fi] < 1.0 {
                            ap.foot_step_t[fi] = (ap.foot_step_t[fi] + dt / 0.22).min(1.0);
                            let t = ap.foot_step_t[fi];
                            if t <= 0.0 {
                                ap.foot_lock_world_xz[fi].unwrap_or(iw)
                            } else {
                                let u = t * t * (3.0 - 2.0 * t);
                                let from = ap.foot_step_from_xz[fi];
                                lift[fi] = (std::f32::consts::PI * t).sin() * 0.085 * ap.foot_lock_blend;
                                let pos = [
                                    from[0] + (iw[0] - from[0]) * u,
                                    from[1] + (iw[1] - from[1]) * u,
                                ];
                                if t >= 1.0 {
                                    ap.foot_lock_world_xz[fi] = Some(iw);
                                }
                                pos
                            }
                        } else {
                            ap.foot_lock_world_xz[fi].unwrap_or(iw)
                        };
                        let b = ap.foot_lock_blend;
                        targets_w[fi] = [
                            iw[0] + (locked_pos[0] - iw[0]) * b,
                            iw[1] + (locked_pos[1] - iw[1]) * b,
                        ];
                    }
                    let actor_xz = targets_w.map(|tw| {
                        let dx = tw[0] - ent.position[0];
                        let dz = tw[1] - ent.position[2];
                        Some([
                            (dx * cy - dz * sy) / s,
                            (dx * sy + dz * cy) / s,
                        ])
                    });
                    (targets_w, Some(actor_xz), lift)
                } else {
                    (ideal_world_xz, None, [0.0; 2])
                };

                let base_plane = crate::roof_visibility::plane_of_y_floor(ent.position[1]);
                let sample_foot = |fx: f32, fz: f32| -> (f32, [f32; 3]) {
                    let (xh, xn) = self.xpbd.support_height_and_normal(fx, fz, ent.position[1] + 0.12);
                    if let Some((wh, wn)) = crate::roof_visibility::sample_walk_surface_height_and_normal(
                        fx,
                        fz,
                        base_plane,
                        &self.world.entities,
                    ) {
                        if wh >= xh - 1e-4 {
                            return (wh, wn);
                        }
                    }
                    (xh, xn)
                };
                let (hl, raw_wnl) = sample_foot(ground_world_xz[0][0], ground_world_xz[0][1]);
                let (hr, raw_wnr) = sample_foot(ground_world_xz[1][0], ground_world_xz[1][1]);
                let n_alpha = (1.0 - (-12.0 * dt.clamp(0.001, 0.1)).exp()).clamp(0.0, 1.0);
                for (fi, raw_n) in [(0usize, raw_wnl), (1usize, raw_wnr)] {
                    let prev_n = ap.foot_normal_smooth[fi];
                    let mx = prev_n[0] + (raw_n[0] - prev_n[0]) * n_alpha;
                    let my = prev_n[1] + (raw_n[1] - prev_n[1]) * n_alpha;
                    let mz = prev_n[2] + (raw_n[2] - prev_n[2]) * n_alpha;
                    let ml = (mx * mx + my * my + mz * mz).sqrt().max(1e-5);
                    ap.foot_normal_smooth[fi] = [mx / ml, my / ml, mz / ml];
                }
                let wnl = ap.foot_normal_smooth[0];
                let wnr = ap.foot_normal_smooth[1];
                let lnl = [wnl[0] * cy - wnl[2] * sy, wnl[1], wnl[0] * sy + wnl[2] * cy];
                let lnr = [wnr[0] * cy - wnr[2] * sy, wnr[1], wnr[0] * sy + wnr[2] * cy];
                ik_foot_world_pos = [
                    [ground_world_xz[0][0], hl, ground_world_xz[0][1]],
                    [ground_world_xz[1][0], hr, ground_world_xz[1][1]],
                ];

                ik_foot_clearances = if let Some(lock_xz) = lock_actor_xz {
                    Some(apply_foot_ik_locked(
                        actor_skel,
                        &mut pose,
                        [(hl - ent.position[1]) / s, (hr - ent.position[1]) / s],
                        [lnl, lnr],
                        lock_xz,
                        lift_y,
                        &mut ap.pelvis_ik_y,
                        dt,
                    ))
                } else {
                    Some(apply_foot_ik_detailed(
                        actor_skel,
                        &mut pose,
                        [(hl - ent.position[1]) / s, (hr - ent.position[1]) / s],
                        [lnl, lnr],
                        &mut ap.pelvis_ik_y,
                        dt,
                    ))
                };
            }

            // Head/Neck Look-At IK (Sebile glances at Visitor when near; Visitor turns head slightly with camera or twists torso when blocking)
            if !self.xpbd.actors.get(ai).is_some_and(|a| a.is_ragdolled()) {
                if !is_player {
                    let dx = player_now[0] - ent.position[0];
                    let dz = player_now[2] - ent.position[2];
                    if dx * dx + dz * dz < 25.0 {
                        let (sy, cy) = ent.rotation_deg[1].to_radians().sin_cos();
                        let local_t = [
                            dx * cy - dz * sy,
                            player_now[1] + 1.56 - ent.position[1],
                            dx * sy + dz * cy,
                        ];
                        if ent.posture.starts_with("sitting") {
                            apply_look_at_ik_with_spine(actor_skel, &mut pose, local_t, 0.85);
                        } else {
                            apply_look_at_ik(actor_skel, &mut pose, local_t, 0.85);
                        }
                    }
                } else if !self.camera.is_first_person_view() && self.tdm.block_yaw_residual_rad.abs() > 0.01 {
                    apply_tdm_headtrack(
                        actor_skel,
                        &mut pose,
                        self.tdm.block_yaw_residual_rad,
                        0.0,
                        true,
                    );
                } else if !self.camera.is_first_person_view() && self.tdm.bow_aim_weight < 0.10 {
                    let (mut target_yaw, mut target_pitch) = (0.0f32, 0.0f32);
                    if let Some(seb_p) = sebile_now {
                        let dx = seb_p[0] - ent.position[0];
                        let dz = seb_p[2] - ent.position[2];
                        let d2 = dx * dx + dz * dz;
                        if d2 < 20.25 && !self.player_sprinting {
                            let (sy, cy) = ent.rotation_deg[1].to_radians().sin_cos();
                            let lx = dx * cy - dz * sy;
                            let lz = dx * sy + dz * cy;
                            if lz > 0.1 {
                                let dy = (seb_p[1] + 1.38) - (ent.position[1] + 1.56);
                                let horiz = (lx * lx + lz * lz).sqrt().max(0.1);
                                target_yaw = lx.atan2(lz).clamp(-0.95, 0.95) * 0.75;
                                target_pitch = (-dy).atan2(horiz).clamp(-0.50, 0.50) * 0.75;
                            }
                        }
                    }
                    let ht_alpha = (6.0 * dt).min(1.0);
                    self.tdm.headtrack_yaw_rad += (target_yaw - self.tdm.headtrack_yaw_rad) * ht_alpha;
                    self.tdm.headtrack_pitch_rad += (target_pitch - self.tdm.headtrack_pitch_rad) * ht_alpha;
                    apply_tdm_headtrack(
                        actor_skel,
                        &mut pose,
                        self.tdm.headtrack_yaw_rad,
                        self.tdm.headtrack_pitch_rad,
                        true,
                    );
                }
            }

            let (world_mats, world_rots, palette) =
                actor_skel.pose_to_world_and_palette(&pose);
            if let Some(raw_clearances) = ik_foot_clearances {
                let clearances = if is_player && !self.player_grounded {
                    [f32::INFINITY; 2]
                } else {
                    raw_clearances
                };
                let impacts = foot_contact_impacts(
                    self.foot_contact_states
                        .entry(ent.ref_id.clone())
                        .or_insert([None, None]),
                    clearances,
                );
                for foot_i in 0..2 {
                    if impacts[foot_i] {
                        let category = if ent.posture == "wading"
                            || ik_foot_world_pos[foot_i][1] < -0.15
                        {
                            "wade"
                        } else {
                            "footstep"
                        };
                        footstep_events.push((category, ik_foot_world_pos[foot_i]));
                    }
                }
            } else {
                self.foot_contact_states.remove(&ent.ref_id);
            }
            self.xpbd.sync_actor_animation_targets(
                ai,
                ent.position,
                ent.rotation_deg[1],
                actor_visual_scale(ent),
                &world_mats,
                &world_rots,
                dt,
            );
            cached_world_mats.push((world_mats, palette, ent.material.wetness_ratio));
        }

        for (category, position) in footstep_events {
            if let Err(error) = self.audio.play_category(category, position, player_now) {
                eprintln!("[oasis-audio] {error}");
            }
        }

        // Step XPBD physics world (8 sub-steps)
        self.xpbd.step(dt, wind_world);

        // Apply ragdoll recovery snapshots, sync dynamic props & final hair/palettes
        for actor in &mut self.xpbd.actors {
            if let Some((is_front, snap, ground_pos, yaw)) = actor.pending_get_up.take() {
                if let Some(ap) = self.anim_players.get_mut(&actor.ref_id) {
                    ap.begin_ragdoll_recovery(
                        snap,
                        if is_front { "rise_front" } else { "rise_back" },
                    );
                }
                let fy = crate::roof_visibility::sample_surface_height(
                    ground_pos[0],
                    ground_pos[2],
                    crate::roof_visibility::plane_of_y_floor(ground_pos[1]),
                    pool_spec.as_ref(),
                    &self.world.entities,
                );
                if let Some(ent) = self
                    .world
                    .entities
                    .iter_mut()
                    .find(|e| e.ref_id == actor.ref_id)
                {
                    ent.position = [ground_pos[0], fy, ground_pos[2]];
                    ent.rotation_deg[1] = yaw;
                }
            }
        }

        for b in &self.xpbd.bodies {
            // Static colliders can be offset from the entity origin; writing their centre back shifts the mesh.
            if b.owner_actor.is_none() && b.active && (b.inv_mass > 0.0 || b.kinematic) {
                if let Some(rid) = &b.ref_id {
                    if let Some(ent) = self.world.entities.iter_mut().find(|e| e.ref_id == *rid) {
                        ent.position = b.pos;
                        ent.rotation_quat = b.rot;
                    }
                }
            }
        }

        for (ai, (mut wm, mut pal, wetness)) in cached_world_mats.into_iter().enumerate() {
            let ref_id = self.xpbd.actors[ai].ref_id.clone();
            let actor_ent = self.world.entities.iter().find(|e| e.ref_id == ref_id);
            let base_skel = self
                .assets
                .skeleton_for(actor_ent.and_then(|e| e.skeleton_path.as_deref()));
            let actor_skel: &CompiledSkeleton = if let Some(ent) = actor_ent {
                if base_skel.has_active_morph_deltas(&ent.body_morphs) {
                    let mut mkey = String::from(ent.skeleton_path.as_deref().unwrap_or("default"));
                    for (mn, &mw) in &ent.body_morphs {
                        if mw.abs() > 1e-4 && base_skel.morph_bone_deltas.contains_key(mn) {
                            use std::fmt::Write;
                            let q = (mw * 1000.0).round() as i32;
                            let _ = write!(mkey, "|{mn}={q}");
                        }
                    }
                    if !self.morphed_skeleton_cache.contains_key(&mkey) {
                        if self.morphed_skeleton_cache.len() >= 64 {
                            self.morphed_skeleton_cache.clear();
                        }
                        self.morphed_skeleton_cache
                            .insert(mkey.clone(), base_skel.with_morphs(&ent.body_morphs));
                    }
                    self.morphed_skeleton_cache.get(&mkey).unwrap_or(base_skel)
                } else {
                    base_skel
                }
            } else {
                base_skel
            };
            self.xpbd
                .write_actor_palette_from_ragdoll(ai, actor_skel, &mut wm, &mut pal);
            let no_morphs = BTreeMap::new();
            let ctx = ActorSoftbodyCtx {
                sex: actor_ent.and_then(|e| e.sex.as_deref()),
                body_morphs: actor_ent.map(|e| &e.body_morphs).unwrap_or(&no_morphs),
                measured_regions: self.actor_measured_regions.get(&ref_id).copied(),
                temperature_k: actor_ent.map(|e| e.material.temperature_k).unwrap_or(309.65),
                wetness_ratio: wetness,
                wearing_cloth: (ref_id == self.world.player_ref_id.as_str() && self.player_wearing_wrap)
                    || actor_ent.is_some_and(|e| !e.equipped_apparel.is_empty()),
                seat_y: self.active_seat_y.get(&ref_id).copied(),
                time_s: self.time_s,
            };
            self.xpbd.step_actor_softbody_and_cloth(
                ai,
                actor_skel,
                &self.assets.softbody_presets,
                &ctx,
                wind_world,
                dt,
                &mut wm,
                &mut pal,
            );

            // Step per-vertex HDT-SMP XPBD cloth surfaces for equipped items with cloth_sim enabled
            if let Some(ent) = actor_ent {
                let morph_key = &mut self.cloth_morph_key_buf;
                morph_key.clear();
                morph_key.push('m');
                let mut any_m = false;
                for (mn, mw) in &ent.body_morphs {
                    let q = (mw.clamp(0.0, 1.0) * 1000.0).round() as i32;
                    if q > 0 {
                        use std::fmt::Write;
                        let _ = write!(morph_key, "|{mn}={q}");
                        any_m = true;
                    }
                }
                if !any_m {
                    morph_key.push('0');
                }
                let in_water = pool_spec.as_ref().is_some_and(|wp| {
                    (ent.position[0] - wp.center[0]).abs() <= wp.size[0] * 0.5
                        && (ent.position[2] - wp.center[2]).abs() <= wp.size[2] * 0.5
                        && ent.position[1] <= wp.center[1] + wp.size[1] * 0.5 + 0.15
                });
                let measured = self.actor_measured_regions.get(&ref_id).copied();
                let seat_y = self.active_seat_y.get(&ref_id).copied();
                let actor_phys = &mut self.xpbd.actors[ai];
                actor_phys.cloth_surfaces.retain(|k, _| {
                    if let Some(part_name) = k.strip_prefix("body::") {
                        ent.body_meshes.get(part_name).is_some_and(|vp| {
                            ent.body_mesh_cloth_overrides
                                .get(part_name)
                                .or_else(|| self.assets.meshes.get(vp.as_str()).and_then(|m| m.cloth_sim.as_ref()))
                                .is_some_and(|c| c.enabled)
                        })
                    } else {
                        ent.equipped_apparel
                            .get(k.as_str())
                            .is_some_and(|slot| slot.cloth_sim.as_ref().is_some_and(|c| c.enabled))
                    }
                });
                let init_morphed_cloth_mesh = |base_mesh: &oasis_core::glb_mesh::GlbMesh| -> oasis_core::glb_mesh::GlbMesh {
                    let morphed_verts = if base_mesh.morph_targets.is_empty()
                        || ent.body_morphs.is_empty()
                    {
                        base_mesh.vertices.clone()
                    } else {
                        base_mesh.evaluate_morph_weights(&ent.body_morphs)
                    };
                    oasis_core::glb_mesh::GlbMesh {
                        vertices: morphed_verts,
                        indices: base_mesh.indices.clone(),
                        morph_targets: Vec::new(),
                        skin_joints: base_mesh.skin_joints.clone(),
                        parts: Vec::new(),
                        skin_remapped: base_mesh.skin_remapped,
                        attach_socket: base_mesh.attach_socket.clone(),
                        physics_mode: base_mesh.physics_mode.clone(),
                        use_skin_pigment: base_mesh.use_skin_pigment,
                        base_color_factor: base_mesh.base_color_factor,
                        metallic_factor: base_mesh.metallic_factor,
                        roughness_factor: base_mesh.roughness_factor,
                        cloth_sim: base_mesh.cloth_sim.clone(),
                        cloth_pin_mask: base_mesh.cloth_pin_mask.clone(),
                        local_skeleton: base_mesh.local_skeleton.clone(),
                    }
                };
                for (slot_name, slot) in &ent.equipped_apparel {
                    let Some(cfg) = slot.cloth_sim.as_ref().filter(|c| c.enabled) else {
                        continue;
                    };
                    let mesh_path = slot.mesh_path.as_str();
                    {
                        use std::fmt::Write;
                        self.cloth_full_key_buf.clear();
                        let _ = write!(&mut self.cloth_full_key_buf, "{mesh_path}::{morph_key}");
                    }
                    let needs_init = actor_phys
                        .cloth_surfaces
                        .get(slot_name.as_str())
                        .is_none_or(|s| s.morph_key != self.cloth_full_key_buf.as_str());
                    if needs_init {
                        if let Some(base_mesh) = self.assets.meshes.get(mesh_path) {
                            let morphed_mesh = init_morphed_cloth_mesh(base_mesh);
                            actor_phys.cloth_surfaces.insert(
                                slot_name.clone(),
                                oasis_core::xpbd::XpbdClothSurface::new(
                                    &morphed_mesh,
                                    actor_skel,
                                    cfg,
                                    self.cloth_full_key_buf.clone(),
                                ),
                            );
                        }
                    }
                    if let Some(surface) = actor_phys.cloth_surfaces.get_mut(slot_name.as_str()) {
                        surface.step(
                            actor_skel,
                            &wm,
                            &pal,
                            measured,
                            ent.position,
                            ent.rotation_deg[1],
                            actor_visual_scale(ent),
                            wind_world,
                            seat_y,
                            wetness,
                            in_water,
                            dt,
                        );
                    }
                }
                for (part_name, vp) in &ent.body_meshes {
                    let Some(base_mesh) = self.assets.meshes.get(vp.as_str()) else {
                        continue;
                    };
                    let Some(cfg) = ent
                        .body_mesh_cloth_overrides
                        .get(part_name)
                        .or(base_mesh.cloth_sim.as_ref())
                        .filter(|c| c.enabled)
                    else {
                        continue;
                    };
                    {
                        use std::fmt::Write;
                        self.cloth_full_key_buf.clear();
                        let _ = write!(&mut self.cloth_full_key_buf, "{vp}::{morph_key}");
                    }
                    let surface_key = format!("body::{part_name}");
                    let needs_init = actor_phys
                        .cloth_surfaces
                        .get(surface_key.as_str())
                        .is_none_or(|s| s.morph_key != self.cloth_full_key_buf.as_str());
                    if needs_init {
                        let morphed_mesh = init_morphed_cloth_mesh(base_mesh);
                        actor_phys.cloth_surfaces.insert(
                            surface_key.clone(),
                            oasis_core::xpbd::XpbdClothSurface::new(
                                &morphed_mesh,
                                actor_skel,
                                cfg,
                                self.cloth_full_key_buf.clone(),
                            ),
                        );
                    }
                    if let Some(surface) = actor_phys.cloth_surfaces.get_mut(surface_key.as_str()) {
                        surface.step(
                            actor_skel,
                            &wm,
                            &pal,
                            measured,
                            ent.position,
                            ent.rotation_deg[1],
                            actor_visual_scale(ent),
                            wind_world,
                            seat_y,
                            wetness,
                            in_water,
                            dt,
                        );
                    }
                }
            }

            // Step socket-mounted attachments (local sub-rigs or 0-bone static mounts)
            if let Some(ent) = actor_ent {
                let valid_slots: std::collections::HashSet<&str> =
                    ent.body_meshes.keys().map(String::as_str).collect();
                self.xpbd.actors[ai].attachment_states.retain(|k, _| {
                    valid_slots.contains(k.as_str())
                        || ent.equipped_apparel.contains_key(k.as_str())
                });
                for (part_name, vp) in &ent.body_meshes {
                    let body_cloth_key = format!("body::{part_name}");
                    if self.xpbd.actors[ai].cloth_surfaces.contains_key(body_cloth_key.as_str()) {
                        continue;
                    }
                    let Some(att_mesh) = self.assets.meshes.get(vp.as_str()) else {
                        continue;
                    };
                    let Some(sock) = att_mesh.attach_socket.as_deref() else {
                        continue;
                    };
                    if let Some(sub_skel) = att_mesh.local_skeleton.as_ref() {
                        self.xpbd.step_actor_attachment_subrig(
                            ai,
                            part_name,
                            sock,
                            att_mesh.physics_mode.as_deref(),
                            actor_skel,
                            sub_skel,
                            &self.assets.softbody_presets,
                            &ctx,
                            wind_world,
                            dt,
                            &wm,
                        );
                    } else {
                        self.xpbd.set_static_socket_attachment(
                            ai,
                            part_name,
                            sock,
                            actor_skel,
                            &wm,
                        );
                    }
                }
                for (slot_name, slot) in &ent.equipped_apparel {
                    if slot.cloth_sim.as_ref().is_some_and(|c| c.enabled) {
                        continue;
                    }
                    let Some(att_mesh) = self.assets.meshes.get(slot.mesh_path.as_str()) else {
                        continue;
                    };
                    let Some(sock) = att_mesh.attach_socket.as_deref() else {
                        continue;
                    };
                    if let Some(sub_skel) = att_mesh.local_skeleton.as_ref() {
                        self.xpbd.step_actor_attachment_subrig(
                            ai,
                            slot_name,
                            sock,
                            att_mesh.physics_mode.as_deref(),
                            actor_skel,
                            sub_skel,
                            &self.assets.softbody_presets,
                            &ctx,
                            wind_world,
                            dt,
                            &wm,
                        );
                    } else {
                        self.xpbd.set_static_socket_attachment(
                            ai,
                            slot_name,
                            sock,
                            actor_skel,
                            &wm,
                        );
                    }
                }
            }

            if let (Some(ent), Some(head_i)) = (actor_ent, actor_skel.bone_index("Head")) {
                let s = actor_visual_scale(ent);
                let local_head = [wm[head_i][12] * s, wm[head_i][13] * s, wm[head_i][14] * s];
                if ref_id == self.world.player_ref_id.as_str() {
                    let fp_target = if self.camera.is_first_person_view() {
                        let mut eye_y = if self.input.sneaking { 1.24 } else { 1.57 };
                        if let Some(&seat_y) = self.active_seat_y.get(self.world.player_ref_id.as_str()) {
                            eye_y += (seat_y + 0.085) - 0.90;
                        }
                        [0.0, eye_y, 0.0]
                    } else {
                        local_head
                    };
                    if !self.actor_head_world.contains_key(self.world.player_ref_id.as_str()) {
                        self.first_person_head_local = fp_target;
                    } else {
                        self.first_person_head_local = smooth_camera_head_local(
                            self.first_person_head_local,
                            fp_target,
                            dt,
                        );
                    }
                }
                let actor_m = mat4_from_trs(
                    ent.position,
                    quat_from_euler_xyz_deg(ent.rotation_deg),
                    [s, s, s],
                );
                let hm = mat4_mul(&actor_m, &wm[head_i]);
                self.actor_head_world
                    .insert(ref_id.clone(), [hm[12], hm[13], hm[14]]);
            }

            if ref_id == self.world.player_ref_id.as_str() {
                self.actor_equipped_draws.clear();
                self.actor_spell_orbs.clear();
                if let Some(ent) = self.world.entities.iter().find(|e| e.ref_id == self.world.player_ref_id.as_str()) {
                    let vis_s = actor_visual_scale(ent);
                    let actor_m = mat4_from_trs(
                        ent.position,
                        quat_from_euler_xyz_deg(ent.rotation_deg),
                        [vis_s, vis_s, vis_s],
                    );
                    let equip_actor_m = actor_m;
                    let hw_mat = actor_skel
                        .socket_world_matrix(&wm, "right_hand")
                        .or_else(|| actor_skel.bone_index("WeaponHand.R").map(|i| wm[i]));
                    if let Some(hwm) = hw_mat {
                        let hw = mat4_mul(&equip_actor_m, &hwm);
                        self.last_player_hand_world = [hw[12], hw[13], hw[14]];
                    }
                    let hlw_mat = actor_skel
                        .socket_world_matrix(&wm, "left_hand")
                        .or_else(|| actor_skel.bone_index("WeaponHand.L").map(|i| wm[i]));
                    if let Some(hlwm) = hlw_mat {
                        let hlw = mat4_mul(&equip_actor_m, &hlwm);
                        self.last_player_left_hand_world = [hlw[12], hlw[13], hlw[14]];
                    }
                    if let Some(ch_i) = actor_skel.bone_index("Chest") {
                        let cw = mat4_mul(&actor_m, &wm[ch_i]);
                        self.last_player_heart_world = [
                            cw[12] + cw[8] * 0.06,
                            cw[13] - 0.02,
                            cw[14] + cw[10] * 0.06,
                        ];
                    }

                    let exact_arrow_dir = {
                        let edx = crosshair_world[0] - self.last_player_left_hand_world[0];
                        let edy = crosshair_world[1] - self.last_player_left_hand_world[1];
                        let edz = crosshair_world[2] - self.last_player_left_hand_world[2];
                        let elen = (edx * edx + edy * edy + edz * edz).sqrt();
                        let efwd = edx * sight_dir[0] + edy * sight_dir[1] + edz * sight_dir[2];
                        if elen > 1e-3 && efwd > 0.65 * elen {
                            [edx / elen, edy / elen, edz / elen]
                        } else {
                            sight_dir
                        }
                    };

                    if let Some((npos, ndir)) = &mut self.nocked_arrow {
                        let pull_01 = (self.lmb_hold_s / 0.65).clamp(0.0, 1.0);
                        let back_shift = 0.04 + 0.16 * pull_01;
                        *npos = [
                            self.last_player_left_hand_world[0] - exact_arrow_dir[0] * back_shift,
                            self.last_player_left_hand_world[1] - exact_arrow_dir[1] * back_shift,
                            self.last_player_left_hand_world[2] - exact_arrow_dir[2] * back_shift,
                        ];
                        *ndir = exact_arrow_dir;
                    }

                    let mut push_right_hand_weapon = |w: &EquippedWeapon| {
                        let mount_opt = actor_skel
                            .socket_world_matrix(&wm, "right_hand")
                            .or_else(|| {
                                actor_skel
                                    .bone_index("EquipNode.R")
                                    .or_else(|| actor_skel.bone_index("WeaponHand.R"))
                                    .map(|i| wm[i])
                            });
                        if let Some(wh_m) = mount_opt {
                            let a_m = mat4_from_trs(
                                w.attach_offset,
                                quat_from_euler_xyz_deg(w.attach_euler_deg),
                                [1.0, 1.0, 1.0],
                            );
                            let rot_m = mat4_from_trs(
                                [0.0, 0.0, 0.0],
                                quat_from_euler_xyz_deg(w.grip_euler_deg),
                                [1.0, 1.0, 1.0],
                            );
                            let neg_grip_t = mat4_from_trs(
                                [-w.grip_offset[0], -w.grip_offset[1], -w.grip_offset[2]],
                                [0.0, 0.0, 0.0, 1.0],
                                [1.0, 1.0, 1.0],
                            );
                            let grip_m = mat4_mul(&a_m, &mat4_mul(&rot_m, &neg_grip_t));
                            self.actor_equipped_draws.push(EquippedDraw {
                                ref_id: w.ref_id.clone(),
                                mesh_path: w.mesh_path.clone(),
                                world_mat: mat4_mul(&equip_actor_m, &mat4_mul(&wh_m, &grip_m)),
                            });
                        }
                    };

                    if !self.hands.sheathed {
                        if let Some(eq) = &self.hands.two_handed {
                            match eq.class {
                                WeaponClass::Bow => {
                                    if actor_skel.socket_world_matrix(&wm, "left_hand").is_some()
                                        || actor_skel.bone_index("Hand.L").is_some()
                                    {
                                        let mount_mat = actor_skel
                                            .socket_world_matrix(&wm, "left_hand")
                                            .or_else(|| {
                                                actor_skel
                                                    .bone_index("EquipNode.L")
                                                    .or_else(|| actor_skel.bone_index("WeaponHand.L"))
                                                    .map(|i| wm[i])
                                            });
                                        let bone_mat = if let Some(mm) = mount_mat {
                                            let a_m = mat4_from_trs(
                                                eq.attach_offset,
                                                quat_from_euler_xyz_deg(eq.attach_euler_deg),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let rot_m = mat4_from_trs(
                                                [0.0, 0.0, 0.0],
                                                quat_from_euler_xyz_deg(eq.grip_euler_deg),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let neg_grip_t = mat4_from_trs(
                                                [-eq.grip_offset[0], -eq.grip_offset[1], -eq.grip_offset[2]],
                                                [0.0, 0.0, 0.0, 1.0],
                                                [1.0, 1.0, 1.0],
                                            );
                                            let grip_m = mat4_mul(&a_m, &mat4_mul(&rot_m, &neg_grip_t));
                                            mat4_mul(&equip_actor_m, &mat4_mul(&mm, &grip_m))
                                        } else {
                                            equip_actor_m
                                        };
                                        let aim_w = self.tdm.bow_aim_weight.clamp(0.0, 1.0);
                                        let world_mat = if aim_w > 0.005 {
                                            // Sight-aligned upright Recurve Bow riser (+Z toward crosshair, +Y upright with 9 deg archer cant).
                                            // Derive horizontal left from camera yaw first so steep downward/upward aim never hits up×f gimbal lock.
                                            let f = exact_arrow_dir;
                                            let (csy, ccy) = self.camera.yaw.sin_cos();
                                            let cam_left = [ccy, 0.0, -csy];
                                            let d = cam_left[0] * f[0] + cam_left[1] * f[1] + cam_left[2] * f[2];
                                            let mut bx0 = [
                                                cam_left[0] - f[0] * d,
                                                cam_left[1] - f[1] * d,
                                                cam_left[2] - f[2] * d,
                                            ];
                                            let bx0_len = (bx0[0] * bx0[0] + bx0[1] * bx0[1] + bx0[2] * bx0[2]).sqrt();
                                            if bx0_len > 1e-4 {
                                                bx0 = [bx0[0] / bx0_len, bx0[1] / bx0_len, bx0[2] / bx0_len];
                                            } else {
                                                bx0 = [1.0, 0.0, 0.0];
                                            }
                                            let by0 = [
                                                f[1] * bx0[2] - f[2] * bx0[1],
                                                f[2] * bx0[0] - f[0] * bx0[2],
                                                f[0] * bx0[1] - f[1] * bx0[0],
                                            ];
                                            let bx = [
                                                bx0[0] * 0.987 - by0[0] * 0.16,
                                                bx0[1] * 0.987 - by0[1] * 0.16,
                                                bx0[2] * 0.987 - by0[2] * 0.16,
                                            ];
                                            let by = [
                                                by0[0] * 0.987 + bx0[0] * 0.16,
                                                by0[1] * 0.987 + bx0[1] * 0.16,
                                                by0[2] * 0.987 + bx0[2] * 0.16,
                                            ];
                                            let aim_rot_m: Mat4 = [
                                                bx[0], bx[1], bx[2], 0.0,
                                                by[0], by[1], by[2], 0.0,
                                                f[0],  f[1],  f[2],  0.0,
                                                0.0,   0.0,   0.0,   1.0,
                                            ];
                                            let norm_col = |x: f32, y: f32, z: f32| -> [f32; 3] {
                                                let l = (x * x + y * y + z * z).sqrt().max(1e-5);
                                                [x / l, y / l, z / l]
                                            };
                                            let c0 = norm_col(bone_mat[0], bone_mat[1], bone_mat[2]);
                                            let c1 = norm_col(bone_mat[4], bone_mat[5], bone_mat[6]);
                                            let c2 = norm_col(bone_mat[8], bone_mat[9], bone_mat[10]);
                                            let bone_rot_m: Mat4 = [
                                                c0[0], c0[1], c0[2], 0.0,
                                                c1[0], c1[1], c1[2], 0.0,
                                                c2[0], c2[1], c2[2], 0.0,
                                                0.0,   0.0,   0.0,   1.0,
                                            ];
                                            let q_blend = quat_slerp(
                                                quat_from_mat4(&bone_rot_m),
                                                quat_from_mat4(&aim_rot_m),
                                                aim_w,
                                            );
                                            let hp = self.last_player_left_hand_world;
                                            let pos = [
                                                bone_mat[12] + (hp[0] - bone_mat[12]) * aim_w,
                                                bone_mat[13] + (hp[1] - bone_mat[13]) * aim_w,
                                                bone_mat[14] + (hp[2] - bone_mat[14]) * aim_w,
                                            ];
                                            let s = ent.scale;
                                            mat4_from_trs(pos, q_blend, [s, s, s])
                                        } else {
                                            bone_mat
                                        };
                                        self.actor_equipped_draws.push(EquippedDraw {
                                            ref_id: eq.ref_id.clone(),
                                            mesh_path: eq.mesh_path.clone(),
                                            world_mat,
                                        });
                                    }
                                }
                                WeaponClass::Long | WeaponClass::Short | WeaponClass::Shield => {
                                    push_right_hand_weapon(eq);
                                }
                            }
                        } else {
                            if let Some(item_r) = &self.hands.right {
                                match item_r {
                                    HandItem::Weapon(rw) => push_right_hand_weapon(rw),
                                    HandItem::SpellForcePulse => {
                                        let orb_mount = actor_skel
                                            .socket_world_matrix(&wm, "right_hand")
                                            .or_else(|| actor_skel.bone_index("WeaponHand.R").map(|i| wm[i]));
                                        if let Some(wh_m) = orb_mount {
                                            let palm_t = mat4_from_trs(
                                                [0.0, -0.02, 0.08],
                                                [0.0, 0.0, 0.0, 1.0],
                                                [1.0, 1.0, 1.0],
                                            );
                                            let om = mat4_mul(&equip_actor_m, &mat4_mul(&wh_m, &palm_t));
                                            self.actor_spell_orbs.push(SpellOrbDraw {
                                                pos: [om[12], om[13], om[14]],
                                                hand: EquipHand::Right,
                                                pulse: self.right_cast_pulse_s,
                                            });
                                        }
                                    }
                                }
                            }
                            if let Some(item_l) = &self.hands.left {
                                match item_l {
                                    HandItem::Weapon(lw) => {
                                        if lw.is_shield() {
                                            let attach_m = actor_skel
                                                .socket_world_matrix(&wm, "left_shield")
                                                .or_else(|| {
                                                    actor_skel
                                                        .bone_index("ShieldNode.L")
                                                        .or_else(|| actor_skel.bone_index("Forearm.L"))
                                                        .or_else(|| actor_skel.bone_index("Hand.L"))
                                                        .map(|i| wm[i])
                                                });
                                            if let Some(bm) = attach_m {
                                                let arm_t = mat4_from_trs(
                                                    lw.attach_offset,
                                                    quat_from_euler_xyz_deg(lw.attach_euler_deg),
                                                    [1.0, 1.0, 1.0],
                                                );
                                                let rot_m = mat4_from_trs(
                                                    [0.0, 0.0, 0.0],
                                                    quat_from_euler_xyz_deg(lw.grip_euler_deg),
                                                    [1.0, 1.0, 1.0],
                                                );
                                                let neg_grip_t = mat4_from_trs(
                                                    [-lw.grip_offset[0], -lw.grip_offset[1], -lw.grip_offset[2]],
                                                    [0.0, 0.0, 0.0, 1.0],
                                                    [1.0, 1.0, 1.0],
                                                );
                                                let grip_m = mat4_mul(&arm_t, &mat4_mul(&rot_m, &neg_grip_t));
                                                self.actor_equipped_draws.push(EquippedDraw {
                                                    ref_id: lw.ref_id.clone(),
                                                    mesh_path: lw.mesh_path.clone(),
                                                    world_mat: mat4_mul(&equip_actor_m, &mat4_mul(&bm, &grip_m)),
                                                });
                                            }
                                        } else if let Some(hl_m) = actor_skel
                                            .socket_world_matrix(&wm, "left_hand")
                                            .or_else(|| {
                                                actor_skel
                                                    .bone_index("EquipNode.L")
                                                    .or_else(|| actor_skel.bone_index("WeaponHand.L"))
                                                    .map(|i| wm[i])
                                            })
                                        {
                                            let a_m = mat4_from_trs(
                                                lw.attach_offset,
                                                quat_from_euler_xyz_deg(lw.attach_euler_deg),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let rot_m = mat4_from_trs(
                                                [0.0, 0.0, 0.0],
                                                quat_from_euler_xyz_deg([
                                                    lw.grip_euler_deg[0],
                                                    -lw.grip_euler_deg[1],
                                                    -lw.grip_euler_deg[2],
                                                ]),
                                                [1.0, 1.0, 1.0],
                                            );
                                            let neg_grip_t = mat4_from_trs(
                                                [-lw.grip_offset[0], -lw.grip_offset[1], -lw.grip_offset[2]],
                                                [0.0, 0.0, 0.0, 1.0],
                                                [1.0, 1.0, 1.0],
                                            );
                                            let grip_m = mat4_mul(&a_m, &mat4_mul(&rot_m, &neg_grip_t));
                                            self.actor_equipped_draws.push(EquippedDraw {
                                                ref_id: lw.ref_id.clone(),
                                                mesh_path: lw.mesh_path.clone(),
                                                world_mat: mat4_mul(&equip_actor_m, &mat4_mul(&hl_m, &grip_m)),
                                            });
                                        }
                                    }
                                    HandItem::SpellForcePulse => {
                                        if let Some(hl_m) = actor_skel
                                            .socket_world_matrix(&wm, "left_hand")
                                            .or_else(|| {
                                                actor_skel
                                                    .bone_index("WeaponHand.L")
                                                    .or_else(|| actor_skel.bone_index("Hand.L"))
                                                    .map(|i| wm[i])
                                            })
                                        {
                                            let palm_t = mat4_from_trs(
                                                [0.0, -0.02, 0.08],
                                                [0.0, 0.0, 0.0, 1.0],
                                                [1.0, 1.0, 1.0],
                                            );
                                            let om = mat4_mul(&equip_actor_m, &mat4_mul(&hl_m, &palm_t));
                                            self.actor_spell_orbs.push(SpellOrbDraw {
                                                pos: [om[12], om[13], om[14]],
                                                hand: EquipHand::Left,
                                                pulse: self.left_cast_pulse_s,
                                            });
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            self.actor_palettes.insert(ref_id, pal);
        }

        // Update smoothed water-ripple weight per actor (rises while moving, fades smoothly when still)
        for ent in &self.world.entities {
            if ent.kind != "Actor" {
                continue;
            }
            let target = if let Some(prev) = self.actor_prev_world_pos.insert(ent.ref_id.clone(), ent.position) {
                if dt > 1e-4 {
                    let hspeed = (ent.position[0] - prev[0]).hypot(ent.position[2] - prev[2]) / dt;
                    let vspeed = (ent.position[1] - prev[1]).abs() / dt;
                    ((hspeed - 0.12) / 1.15)
                        .clamp(0.0, 1.0)
                        .max(((vspeed - 0.30) / 1.20).clamp(0.0, 1.0))
                } else {
                    0.0
                }
            } else {
                0.0
            };
            let cur = self.actor_water_ripple.entry(ent.ref_id.clone()).or_insert(0.0);
            let rate = if target > *cur { 7.5 } else { 1.8 };
            *cur += (target - *cur) * (1.0 - (-rate * dt).exp());
            if *cur < 0.004 && target <= 0.0 {
                *cur = 0.0;
            }
        }

        if !self.world.pending_sfx.is_empty() {
            for sfx in self.world.pending_sfx.drain(..) {
                let _ = self.audio.play_category(&sfx, player_now, player_now);
            }
        }
        if !self.world.pending_notifications.is_empty() {
            if let Some((msg, dur)) = self.world.pending_notifications.pop() {
                if self.status_flash.is_none() {
                    self.status_flash = Some((msg, dur));
                }
            }
            self.world.pending_notifications.clear();
        }
        if self.world.custom_events.len() > 128 {
            let excess = self.world.custom_events.len() - 128;
            self.world.custom_events.drain(..excess);
        }
    }

    pub fn evaluate_actor_palette(
        &self,
        actor_id: &str,
        posture: &str,
        moving: bool,
        sprinting: bool,
        sneaking: bool,
        wet: bool,
    ) -> [Mat4; MAX_BONES] {
        let clip_name = self
            .assets
            .rules
            .select_clip(&AnimEvalContext {
                actor_id,
                posture,
                weapon_type: "unarmed",
                moving,
                walking: false,
                sprinting,
                sneaking,
                wet,
                airborne: false,
                move_dir: "forward",
            });
        let clip = clip_name.and_then(|n| self.assets.clips.get(n));
        if clip.is_some() {
            self.assets.skeleton.evaluate_palette(clip, self.time_s)
        } else {
            [mat4_identity(); MAX_BONES]
        }
    }
}

pub fn run_headless_smoke(
    opak_path: &Path,
    loadorder_path: &Path,
    cell_id: &str,
    frames: u64,
) -> Result<(), String> {
    let mut session = GameSession::new(
        opak_path,
        loadorder_path,
        cell_id,
        "http://127.0.0.1:5000".to_string(),
    )?;
    assert_eq!(
        session.input.key_to_action.get(&winit::keyboard::KeyCode::KeyF),
        Some(&GameAction::Activate)
    );
    let mut subrig_tip_rest_disp: BTreeMap<String, f32> = BTreeMap::new();
    let mut subrig_vert_bounds: BTreeMap<String, Vec<([f32; 3], [f32; 3])>> = BTreeMap::new();
    let mut cloth_free_bounds: BTreeMap<String, Vec<([f32; 3], [f32; 3])>> = BTreeMap::new();
    let mut cloth_max_pin_err: BTreeMap<String, f32> = BTreeMap::new();
    let mut cloth_max_free_disp: BTreeMap<String, f32> = BTreeMap::new();
    for tick in 0..frames {
        session.step_frame(FIXED_DT);
        if (tick >= 15 && tick % 6 == 0) || tick + 1 == frames {
            for actor in &session.xpbd.actors {
                let Some(ent) = session.world.entities.iter().find(|e| e.ref_id == actor.ref_id) else {
                    continue;
                };
                if !actor.cloth_surfaces.is_empty() {
                    let is_player = actor.ref_id == session.world.player_ref_id;
                    let pal = session
                        .actor_palettes
                        .get(&ent.ref_id)
                        .copied()
                        .unwrap_or_else(|| {
                            session.evaluate_actor_palette(
                                &ent.base_editor_id,
                                &ent.posture,
                                if is_player { session.player_moving } else { ent.move_target.is_some() },
                                if is_player { session.player_sprinting } else { false },
                                if is_player { session.input.sneaking } else { false },
                                false,
                            )
                        });
                    for (cname, surf) in &actor.cloth_surfaces {
                        let full_key = format!("{}::{cname}", actor.ref_id);
                        let (pin_err, free_disp) = surf.skin_lock_and_free_swing(&pal);
                        let e_pin = cloth_max_pin_err.entry(full_key.clone()).or_insert(0.0f32);
                        *e_pin = e_pin.max(pin_err);
                        let e_free = cloth_max_free_disp.entry(full_key.clone()).or_insert(0.0f32);
                        *e_free = e_free.max(free_disp);
                        let cbounds = cloth_free_bounds.entry(full_key).or_insert_with(|| {
                            vec![([f32::MAX; 3], [f32::MIN; 3]); surf.cpu_vertices.len()]
                        });
                        if cbounds.len() == surf.cpu_vertices.len() {
                            for (vi, v) in surf.cpu_vertices.iter().enumerate() {
                                if surf.is_orig_pinned(vi) {
                                    continue;
                                }
                                for ax in 0..3 {
                                    cbounds[vi].0[ax] = cbounds[vi].0[ax].min(v.pos[ax]);
                                    cbounds[vi].1[ax] = cbounds[vi].1[ax].max(v.pos[ax]);
                                }
                            }
                        }
                    }
                }
                for (sname, att) in &actor.attachment_states {
                    let Some(vp) = ent
                        .body_meshes
                        .get(sname.as_str())
                        .or_else(|| ent.equipped_apparel.get(sname.as_str()).map(|s| &s.mesh_path))
                    else {
                        continue;
                    };
                    let Some(mesh) = session.assets.meshes.get(vp.as_str()) else {
                        continue;
                    };
                    if att.palette.is_empty() || mesh.vertices.is_empty() {
                        continue;
                    }
                    let full_key = format!("{}::{sname}", actor.ref_id);
                    let bounds = subrig_vert_bounds.entry(full_key.clone()).or_insert_with(|| {
                        vec![([f32::MAX; 3], [f32::MIN; 3]); mesh.vertices.len()]
                    });
                    if bounds.len() != mesh.vertices.len() {
                        continue;
                    }
                    let disp_entry = subrig_tip_rest_disp.entry(full_key).or_insert(0.0f32);
                    for (vi, v) in mesh.vertices.iter().enumerate() {
                        let mut p = [0.0f32; 3];
                        let mut wsum = 0.0f32;
                        for k in 0..4 {
                            let w = v.weights[k];
                            let ji = v.joints[k] as usize;
                            if w <= 1e-6 || ji >= att.palette.len() {
                                continue;
                            }
                            let m = att.palette[ji];
                            p[0] += w * (m[0] * v.pos[0] + m[4] * v.pos[1] + m[8] * v.pos[2] + m[12]);
                            p[1] += w * (m[1] * v.pos[0] + m[5] * v.pos[1] + m[9] * v.pos[2] + m[13]);
                            p[2] += w * (m[2] * v.pos[0] + m[6] * v.pos[1] + m[10] * v.pos[2] + m[14]);
                            wsum += w;
                        }
                        if wsum <= 1e-4 {
                            p = v.pos;
                        } else if (wsum - 1.0).abs() > 1e-4 {
                            p[0] /= wsum;
                            p[1] /= wsum;
                            p[2] /= wsum;
                        }
                        let d = ((p[0] - v.pos[0]).powi(2)
                            + (p[1] - v.pos[1]).powi(2)
                            + (p[2] - v.pos[2]).powi(2))
                        .sqrt();
                        *disp_entry = disp_entry.max(d);
                        for ax in 0..3 {
                            bounds[vi].0[ax] = bounds[vi].0[ax].min(p[ax]);
                            bounds[vi].1[ax] = bounds[vi].1[ax].max(p[ax]);
                        }
                    }
                }
            }
        }
    }
    let _pal = session.evaluate_actor_palette(
        "sanctuary:actor_sebile",
        "sitting_poolside",
        false,
        false,
        false,
        false,
    );
    let mut shaders_validated = false;
    let instance = wgpu::Instance::default();
    if let Some(adapter) =
        pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::LowPower,
            compatible_surface: None,
            force_fallback_adapter: false,
        }))
    {
        if let Ok((device, _queue)) = pollster::block_on(
            adapter.request_device(&wgpu::DeviceDescriptor::default(), None),
        ) {
            for (label, wgsl) in [
                ("elemental_pbr", session.assets.shader_wgsl.as_str()),
                ("shadow_depth", session.assets.shadow_wgsl.as_str()),
                ("post_tonemap", session.assets.post_wgsl.as_str()),
                ("hud_overlay", session.assets.hud_wgsl.as_str()),
            ] {
                device.push_error_scope(wgpu::ErrorFilter::Validation);
                let _m = device.create_shader_module(wgpu::ShaderModuleDescriptor {
                    label: Some(label),
                    source: wgpu::ShaderSource::Wgsl(wgsl.into()),
                });
                if let Some(err) = pollster::block_on(device.pop_error_scope()) {
                    return Err(format!("WGSL validation failed for '{label}': {err}"));
                }
            }
            shaders_validated = true;
        }
    }
    assert_eq!(
        session.assets.skeleton.names.len(),
        53,
        "Expected pure 53-bone humanoid skeleton, got {}",
        session.assets.skeleton.names.len()
    );
    let mut active_subrigs = 0usize;
    let mut max_jiggle_m = 0.0f32;
    let mut subrigs = serde_json::Map::new();
    let mut cloth_report = serde_json::Map::new();
    let ident_m = oasis_core::skeleton::mat4_identity();
    for actor in &session.xpbd.actors {
        active_subrigs += actor.attachment_states.len();
        let (cj, pj) = actor.shader_jiggle_debug;
        for c in cj.iter().chain(pj.iter()) {
            assert!(c.is_finite(), "Non-finite shader jiggle on {}", actor.ref_id);
            max_jiggle_m = max_jiggle_m.max(c.abs());
        }
        assert!(max_jiggle_m <= 0.025, "Unbounded shader jiggle: {max_jiggle_m}");
        for (cname, surf) in &actor.cloth_surfaces {
            let mut max_abs_pos = 0.0f32;
            for v in &surf.cpu_vertices {
                for &c in v.pos.iter().chain(v.norm.iter()) {
                    assert!(c.is_finite(), "Non-finite cloth vertex on {}::{cname}", actor.ref_id);
                }
                for &c in &v.pos {
                    max_abs_pos = max_abs_pos.max(c.abs());
                }
            }
            assert!(max_abs_pos < 50.0, "Exploded cloth vertex on {}::{cname}: {max_abs_pos}", actor.ref_id);
            let (n_pin, n_free) = surf.pinned_and_free_counts();
            let full_cloth_key = format!("{}::{cname}", actor.ref_id);
            let p2p_free = cloth_free_bounds
                .get(&full_cloth_key)
                .map(|bv| {
                    bv.iter()
                        .filter(|(lo, hi)| lo[0] <= hi[0])
                        .map(|(lo, hi)| {
                            ((hi[0] - lo[0]).powi(2) + (hi[1] - lo[1]).powi(2) + (hi[2] - lo[2]).powi(2)).sqrt()
                        })
                        .fold(0.0f32, f32::max)
                })
                .unwrap_or(0.0);
            let max_pinned_skin_err_m = cloth_max_pin_err.get(&full_cloth_key).copied().unwrap_or(0.0);
            let max_free_local_disp_m = cloth_max_free_disp
                .get(&full_cloth_key)
                .copied()
                .unwrap_or(0.0)
                .max(p2p_free);
            if n_pin > 0 && n_free > 0 {
                assert!(
                    max_pinned_skin_err_m < 0.0005,
                    "Cloth '{full_cloth_key}' pinned vertices drifted from body skin: {max_pinned_skin_err_m:.5}m"
                );
                assert!(
                    max_free_local_disp_m > 0.005,
                    "Cloth '{full_cloth_key}' free vertices barely moved: {max_free_local_disp_m:.5}m (<= 0.005m)"
                );
            }
            cloth_report.insert(
                full_cloth_key,
                serde_json::json!({
                    "vertices": surf.cpu_vertices.len(),
                    "pinned": n_pin,
                    "free": n_free,
                    "max_abs_pos": max_abs_pos,
                    "max_pinned_skin_err_m": max_pinned_skin_err_m,
                    "max_free_local_disp_m": max_free_local_disp_m,
                }),
            );
        }
        for (sname, att) in &actor.attachment_states {
            let mut max_delta = 0.0f32;
            for m in &att.palette {
                for (k, &v) in m.iter().enumerate() {
                    assert!(
                        v.is_finite(),
                        "Non-finite subrig matrix on {}::{sname}",
                        actor.ref_id
                    );
                    max_delta = max_delta.max((v - ident_m[k]).abs());
                }
            }
            let full_key = format!("{}::{sname}", actor.ref_id);
            let p2p_osc = subrig_vert_bounds
                .get(&full_key)
                .map(|bv| {
                    bv.iter()
                        .map(|(lo, hi)| {
                            ((hi[0] - lo[0]).powi(2) + (hi[1] - lo[1]).powi(2) + (hi[2] - lo[2]).powi(2)).sqrt()
                        })
                        .fold(0.0f32, f32::max)
                })
                .unwrap_or(0.0);
            let max_local_tip_disp_m = subrig_tip_rest_disp
                .get(&full_key)
                .copied()
                .unwrap_or(0.0)
                .max(p2p_osc);
            if sname == "hair" && att.palette.len() > 1 {
                assert!(
                    max_local_tip_disp_m >= 0.008,
                    "Hair subrig '{full_key}' socket-local tip disp too small: {max_local_tip_disp_m:.4}m (< 0.008m)"
                );
            }
            subrigs.insert(
                full_key,
                serde_json::json!({
                    "attach_socket": att.attach_socket,
                    "bones": att.palette.len(),
                    "max_delta": max_delta,
                    "max_local_tip_disp_m": max_local_tip_disp_m,
                }),
            );
        }
    }

    // Verify all Actor body/head/eyes meshes are skinned and deform hand vertices > 0.15m under idle clip
    let idle_clip = session
        .assets
        .clips
        .get("idle_breathe")
        .or_else(|| session.assets.clips.values().next());
    let idle_pal = session.assets.skeleton.evaluate_palette(idle_clip, 0.5);
    let hand_l = session.assets.skeleton.bone_index("Hand.L");
    let hand_r = session.assets.skeleton.bone_index("Hand.R");
    let mut skinned_actors_verified = 0usize;
    let mut max_idle_hand_disp_m = 0.0f32;
    for ent in session.world.entities.iter().filter(|e| e.kind == "Actor") {
        let mut actor_min_disp = 0.0f32;
        for slot in ["body", "head", "eyes"] {
            let Some(vp) = ent.body_meshes.get(slot) else {
                continue;
            };
            let mesh = session
                .assets
                .meshes
                .get(vp)
                .ok_or_else(|| format!("Actor '{}' missing loaded mesh '{}' for slot '{slot}'", ent.ref_id, vp))?;
            assert!(
                !mesh.skin_joints.is_empty() && mesh.skin_remapped,
                "Actor '{}' slot '{slot}' ('{vp}') is unskinned",
                ent.ref_id
            );
            let max_w_sum = mesh
                .vertices
                .iter()
                .map(|v| v.weights.iter().sum::<f32>())
                .fold(0.0f32, f32::max);
            assert!(max_w_sum > 0.5, "Actor '{}' slot '{slot}' ('{vp}') has zero vertex weights", ent.ref_id);
            if slot == "body" {
                for v in &mesh.vertices {
                    let is_hand = (0..4).any(|k| {
                        v.weights[k] > 0.3
                            && (Some(v.joints[k] as usize) == hand_l || Some(v.joints[k] as usize) == hand_r)
                    });
                    if !is_hand {
                        continue;
                    }
                    let mut p = [0.0f32; 3];
                    for k in 0..4 {
                        let w = v.weights[k];
                        if w <= 1e-6 {
                            continue;
                        }
                        let m = idle_pal[v.joints[k] as usize];
                        p[0] += w * (m[0] * v.pos[0] + m[4] * v.pos[1] + m[8] * v.pos[2] + m[12]);
                        p[1] += w * (m[1] * v.pos[0] + m[5] * v.pos[1] + m[9] * v.pos[2] + m[13]);
                        p[2] += w * (m[2] * v.pos[0] + m[6] * v.pos[1] + m[10] * v.pos[2] + m[14]);
                    }
                    let disp = ((p[0] - v.pos[0]).powi(2) + (p[1] - v.pos[1]).powi(2) + (p[2] - v.pos[2]).powi(2)).sqrt();
                    actor_min_disp = actor_min_disp.max(disp);
                }
                assert!(
                    actor_min_disp > 0.15,
                    "Actor '{}' body hands did not deform under idle clip (disp={actor_min_disp:.4}m)",
                    ent.ref_id
                );
                max_idle_hand_disp_m = max_idle_hand_disp_m.max(actor_min_disp);
            }
        }
        skinned_actors_verified += 1;
    }
    assert!(skinned_actors_verified >= 1, "Expected >= 1 Actor verified for skinning");

    println!(
        "{}",
        serde_json::json!({
            "ok": true,
            "frames": frames,
            "meshes_loaded": session.assets.meshes.len(),
            "bones": session.assets.skeleton.names.len(),
            "clips_loaded": session.assets.clips.len(),
            "shaders_validated": shaders_validated,
            "active_subrigs": active_subrigs,
            "subrigs": subrigs,
            "cloth_surfaces": cloth_report,
            "max_shader_jiggle_m": max_jiggle_m,
            "skinned_actors_verified": skinned_actors_verified,
            "max_idle_hand_disp_m": max_idle_hand_disp_m,
            "activate_key": "KeyF"
        })
    );
    Ok(())
}

pub fn spawn_ipc_server(shared: Arc<Mutex<GameSession>>, port: u16) {
    thread::spawn(move || {
        let addr = format!("127.0.0.1:{port}");
        let Ok(server) = tiny_http::Server::http(&addr) else {
            return;
        };
        for mut req in server.incoming_requests() {
            let url = req.url().to_string();
            let path_only = url.split('?').next().unwrap_or(&url);
            let mut body_str = String::new();
            if matches!(req.method(), tiny_http::Method::Post) {
                let _ = req.as_reader().read_to_string(&mut body_str);
            }
            let (code, resp_json) = {
                let mut sess = shared.lock().unwrap();
                match (req.method(), path_only) {
                    (tiny_http::Method::Get, "/health") => (
                        200,
                        serde_json::json!({
                            "ok": true,
                            "mode": "oasis-game",
                            "tick": sess.world.tick,
                        })
                        .to_string(),
                    ),
                    (tiny_http::Method::Get, "/world/snapshot") => {
                        (200, serde_json::to_string(&sess.world.snapshot()).unwrap())
                    }
                    (tiny_http::Method::Get, "/actor/perceive") => {
                        let actor = url
                            .split('?')
                            .nth(1)
                            .and_then(|q| q.split('&').find_map(|kv| kv.strip_prefix("actor=")))
                            .unwrap_or("sebile_01");
                        match sess.world.perceive(actor) {
                            Ok(p) => (200, serde_json::to_string(&p).unwrap()),
                            Err(e) => (404, serde_json::json!({ "error": e }).to_string()),
                        }
                    }
                    (tiny_http::Method::Post, "/world/save") => {
                        #[derive(serde::Deserialize)]
                        struct SReq {
                            slot: Option<String>,
                        }
                        let slot = serde_json::from_str::<SReq>(&body_str)
                            .ok()
                            .and_then(|r| r.slot)
                            .unwrap_or_else(|| "quicksave".to_string());
                        match sess.quicksave(&slot) {
                            Ok(p) => (
                                200,
                                serde_json::json!({ "ok": true, "path": p.display().to_string(), "tick": sess.world.tick }).to_string(),
                            ),
                            Err(e) => (500, serde_json::json!({ "error": e }).to_string()),
                        }
                    }
                    (tiny_http::Method::Post, "/world/load") => {
                        #[derive(serde::Deserialize)]
                        struct SReq {
                            slot: Option<String>,
                        }
                        let slot = serde_json::from_str::<SReq>(&body_str)
                            .ok()
                            .and_then(|r| r.slot)
                            .unwrap_or_else(|| "quicksave".to_string());
                        match sess.quickload(&slot) {
                            Ok(()) => (200, serde_json::to_string(&sess.world.snapshot()).unwrap()),
                            Err(e) => (404, serde_json::json!({ "error": e }).to_string()),
                        }
                    }
                    (tiny_http::Method::Post, "/world/transition_cell") => {
                        #[derive(serde::Deserialize)]
                        struct TReq {
                            cell_id: String,
                            spawn_pos: Option<[f32; 3]>,
                            yaw_deg: Option<f32>,
                        }
                        match serde_json::from_str::<TReq>(&body_str) {
                            Ok(tr) => match sess.transition_to_cell(&tr.cell_id, tr.spawn_pos, tr.yaw_deg) {
                                Ok(()) => (200, serde_json::to_string(&sess.world.snapshot()).unwrap()),
                                Err(e) => (400, serde_json::json!({ "error": e }).to_string()),
                            },
                            Err(e) => (400, serde_json::json!({ "error": e.to_string() }).to_string()),
                        }
                    }
                    (tiny_http::Method::Post, "/world/reload") => match sess.reload_opak() {
                        Ok(cid) => (
                            200,
                            serde_json::json!({ "ok": true, "cell_id": cid, "tick": sess.world.tick }).to_string(),
                        ),
                        Err(e) => (500, serde_json::json!({ "error": e }).to_string()),
                    },
                    (tiny_http::Method::Post, "/actor/intent") => {
                        #[derive(serde::Deserialize)]
                        struct IReq {
                            actor_id: String,
                            #[serde(flatten)]
                            intent: ActorIntent,
                        }
                        match serde_json::from_str::<IReq>(&body_str) {
                            Ok(ir) => match sess.world.apply_intent(&ir.actor_id, ir.intent) {
                                Ok(ent) => (200, serde_json::to_string(&ent).unwrap()),
                                Err(e) => (404, serde_json::json!({ "error": e }).to_string()),
                            },
                            Err(e) => (400, serde_json::json!({ "error": e.to_string() }).to_string()),
                        }
                    }
                    _ => (404, serde_json::json!({ "error": "Not found" }).to_string()),
                }
            };
            let hdr = tiny_http::Header::from_bytes("Content-Type", "application/json").unwrap();
            let _ = req.respond(
                tiny_http::Response::from_string(resp_json)
                    .with_status_code(tiny_http::StatusCode(code))
                    .with_header(hdr),
            );
        }
    });
}

#[cfg(test)]
mod m234_tests {
    use super::*;
    use oasis_core::skeleton::BoneDef;

    #[test]
    fn action_wear_equips_and_toggles_apparel_and_loads_flora_and_worn_meshes() {
        let root = std::env::temp_dir().join(format!("oasis_game_m234_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth_gm234.oesm");
        for sub in [
            "records/cells",
            "records/actors",
            "records/items",
            "records/physics",
            "records/shaders",
            "meshes/actors/humanoid/physics",
            "meshes/actors/humanoid/animations",
            "meshes/props",
            "shaders",
            "scripts",
        ] {
            std::fs::create_dir_all(plug.join(sub)).unwrap();
        }
        std::fs::write(
            plug.join("plugin.yaml"),
            "schema_version: 1\nid: synth_gm234\nkind: master\nversion: 0.1.0\nauthor: Test\nmasters: []\ndescription: Synthetic Game M234 fixture\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        let skel_def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef {
                    name: "Pelvis".to_string(),
                    parent: None,
                    rest_pos: [0.0, 0.9, 0.0],
                },
                BoneDef {
                    name: "Head".to_string(),
                    parent: Some("Pelvis".to_string()),
                    rest_pos: [0.0, 0.7, 0.0],
                },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        std::fs::write(
            plug.join("meshes/actors/humanoid/skeleton.glb"),
            skel_def.to_glb_bytes(),
        )
        .unwrap();
        std::fs::write(
            plug.join("meshes/actors/humanoid/physics/physics_rig.yaml"),
            "schema_version: 1\nsubsteps: 4\nthresholds:\n  flinch_impulse_ns: 18.0\n  stumble_impulse_ns: 45.0\n  knockdown_impulse_ns: 115.0\n  auto_recover_delay_s: 0.85\nimpact_spring:\n  stiffness: 140.0\n  damping: 9.0\nbodies:\n  - { name: Pelvis, bone: Pelvis, offset: [0.0, 0.0, 0.0], half_height: 0.07, radius: 0.12, mass_share: 1.0 }\njoints: []\nnon_colliding_pairs: []\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("meshes/actors/humanoid/physics/reactions.yaml"),
            "schema_version: 1\nrows: []\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("meshes/actors/humanoid/animations/replacer_rules.yaml"),
            "schema_version: 1\nrules: []\n",
        )
        .unwrap();
        for sh in [
            "elemental_pbr.wgsl",
            "shadow_depth.wgsl",
            "post_tonemap.wgsl",
            "hud_overlay.wgsl",
        ] {
            std::fs::write(plug.join("shaders").join(sh), "// synth\n").unwrap();
        }
        let box_glb = oasis_core::mesh_gen::gen_plush_cushion_glb().to_glb_bytes();
        for name in ["lotus.glb", "tunic_folded.glb", "tunic_worn.glb"] {
            std::fs::write(plug.join("meshes/props").join(name), &box_glb).unwrap();
        }
        std::fs::write(
            plug.join("scripts/wear_garment.rhai"),
            "fn on_init(ctx) { ctx.add_activator(#{ id: \"wear\", kind: \"interact\", prompt: \"Wear\" }); }\nfn on_interact(ctx) { ctx.set(\"action_wear\", #{ prompt: \"Wear\" }); }\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/physics/phys.yaml"),
            "record_type: Physics\nlocal_id: 50\neditor_id: synth_gm234:body_physics\ndata:\n  schema_version: 1\n  clothed_multipliers: { amplitude_scale: 0.7, stiffness_scale: 1.2, damping_scale: 1.1 }\n  regions: {}\n  morph_scores: {}\n  anatomy_chain: { spring_stiffness: 10.0, damping: 2.0, gravity_y: -9.8, buoyancy_acc: 4.0 }\n  wings: { spring_stiffness: 10.0, damping: 2.0, gravity_y: -2.0, flutter_hz: 1.0, flutter_amp_m: 0.0 }\n  cloth: { spring_stiffness: 10.0, damping: 2.0, wet_damping: 4.0, gravity_y: -9.8, wet_gravity_y: -12.0, wind_gain: 0.1 }\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/shaders/toon.yaml"),
            "record_type: Shader\nlocal_id: 60\neditor_id: synth_gm234:fx_toon\ndata:\n  feature: StylizedToon\n  enabled: true\n  settings:\n    rim_strength: 0.42\n    water_caustic_strength: 0.85\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/items/tunic.yaml"),
            "record_type: Item\nlocal_id: 101\neditor_id: synth_gm234:item_tunic\ndata:\n  display_name: Synth Tunic\n  item_class: Armor\n  mesh_archetype: armor\n  mesh_path: meshes/props/tunic_folded.glb\n  worn_mesh_path: meshes/props/tunic_worn.glb\n  apparel_slot: outfit\n  dimensions_m: [0.4, 0.2, 0.3]\n  cloth_sim:\n    enabled: true\n    pin_mode: top_ring\n    pin_threshold: 0.05\n    world_velocity_scale: 0.20\n  scripts:\n    - id: synth_gm234:wear_garment\n  parts:\n    cloth:\n      material_mg: { Si: 12000 }\n      pigment_rgb: [0.2, 0.5, 0.8]\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/actors/hero.yaml"),
            "record_type: Actor\nlocal_id: 201\neditor_id: synth_gm234:actor_hero\ndata:\n  archetype: humanoid\n  height_m: 1.7\n  mind:\n    controller: player\n    default_posture: standing\n    packages: []\n  body_parts:\n    body:\n      material_mg: { Si: 50000 }\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("records/cells/pool.yaml"),
            "record_type: Cell\nlocal_id: 401\neditor_id: synth_gm234:cell_pool\ndata:\n  interior: true\n  ambient_temp_k: 298.15\n  bounds_m: [12.0, 4.0, 12.0]\n  water_pool:\n    center: [0.0, -0.4, 0.0]\n    size: [6.0, 0.8, 6.0]\n    temp_k: 304.0\n    clarity: 0.9\n    floating_flora:\n      - id: lotus\n        mesh_path: meshes/props/lotus.glb\n        count: 4\n  placed_refs:\n    - ref_id: player_01\n      base: synth_gm234:actor_hero\n      position: [0.0, 0.0, -3.5]\n      is_player: true\n    - ref_id: tunic_prop_01\n      base: synth_gm234:item_tunic\n      position: [0.5, 0.1, -3.2]\n",
        )
        .unwrap();
        let lo = root.join("loadorder.yaml");
        std::fs::write(
            &lo,
            "schema_version: 1\nactive_plugin: synth_gm234.oesm\nplugins:\n  - path: synth_gm234.oesm\n    enabled: true\n",
        )
        .unwrap();
        let opak = root.join("gm234.opak");
        let rep = forge_pack::build_opak(&lo, &opak);
        assert!(rep.ok, "build failed: {:?}", rep.validation.errors);

        let mut sess = GameSession::new(
            &opak,
            &lo,
            "synth_gm234:cell_pool",
            "http://127.0.0.1:5000".to_string(),
        )
        .unwrap();
        assert!(sess.assets.meshes.contains_key("meshes/props/lotus.glb"));
        assert!(sess.assets.meshes.contains_key("meshes/props/tunic_worn.glb"));
        assert_eq!(sess.world.floating_flora.len(), 4);
        assert!(sess
            .world
            .shader_features
            .iter()
            .any(|sf| sf.feature == "StylizedToon" && sf.enabled));

        sess.run_activator_scripts("tunic_prop_01", None);
        let player = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "player_01")
            .unwrap();
        assert_eq!(
            player.equipped_apparel.get("outfit").map(|s| s.mesh_path.as_str()),
            Some("meshes/props/tunic_worn.glb")
        );
        assert!(sess.picked_up_items.contains("tunic_prop_01"));

        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let player_phys = sess.xpbd.actors.iter().find(|a| a.ref_id == "player_01").unwrap();
        assert_eq!(player_phys.cloth_surfaces.len(), 1);
        let initial_cap = player_phys.cloth_surfaces.get("outfit").unwrap().cpu_vertices.capacity();
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        let player_phys2 = sess.xpbd.actors.iter().find(|a| a.ref_id == "player_01").unwrap();
        assert_eq!(player_phys2.cloth_surfaces.len(), 1);
        assert_eq!(player_phys2.cloth_surfaces.get("outfit").unwrap().cpu_vertices.capacity(), initial_cap);

        sess.run_activator_scripts("tunic_prop_01", None);
        let player_after = sess
            .world
            .entities
            .iter()
            .find(|e| e.ref_id == "player_01")
            .unwrap();
        assert!(player_after.equipped_apparel.get("outfit").is_none());
        assert!(!sess.picked_up_items.contains("tunic_prop_01"));

        let mut sc_test = player_after.clone();
        sc_test.actor_scale = Some(1.18);
        assert!((actor_visual_scale(&sc_test) - 1.18).abs() < 1e-4);

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn skyrim_combat_1h_2h_archery_and_shield_state_machine() {
        let root = std::env::temp_dir().join(format!("oasis_skyrim_combat_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let plug = root.join("synth_combat.oesm");
        for sub in [
            "records/cells",
            "records/actors",
            "records/items",
            "records/animations",
            "records/physics",
            "records/shaders",
            "meshes/actors/humanoid/physics",
            "meshes/actors/humanoid/animations",
            "meshes/props",
            "animations",
            "shaders",
            "scripts",
        ] {
            std::fs::create_dir_all(plug.join(sub)).unwrap();
        }
        std::fs::write(
            plug.join("plugin.yaml"),
            "schema_version: 1\nid: synth_combat\nkind: master\nversion: 0.1.0\nauthor: Test\nmasters: []\ndescription: Synthetic Skyrim Combat Test\n",
        )
        .unwrap();
        std::fs::write(
            plug.join("elements.yaml"),
            "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
        )
        .unwrap();
        let skel_def = SkeletonDef {
            schema_version: 1,
            bones: vec![
                BoneDef { name: "Pelvis".into(), parent: None, rest_pos: [0.0, 0.9, 0.0] },
                BoneDef { name: "Chest".into(), parent: Some("Pelvis".into()), rest_pos: [0.0, 0.4, 0.0] },
                BoneDef { name: "Head".into(), parent: Some("Chest".into()), rest_pos: [0.0, 0.3, 0.0] },
                BoneDef { name: "Hand.L".into(), parent: Some("Chest".into()), rest_pos: [0.35, 0.1, 0.35] },
            ],
            retarget_aliases: BTreeMap::new(),
            sockets: BTreeMap::new(),
            rest_rotations: BTreeMap::new(),
            inverse_bind_matrices: BTreeMap::new(),
            morph_bone_deltas: BTreeMap::new(),
        };
        std::fs::write(plug.join("meshes/actors/humanoid/skeleton.glb"), skel_def.to_glb_bytes()).unwrap();
        std::fs::write(
            plug.join("meshes/actors/humanoid/physics/physics_rig.yaml"),
            "schema_version: 1\nsubsteps: 4\nthresholds:\n  flinch_impulse_ns: 18.0\n  stumble_impulse_ns: 45.0\n  knockdown_impulse_ns: 115.0\n  auto_recover_delay_s: 0.85\nimpact_spring:\n  stiffness: 140.0\n  damping: 9.0\nbodies:\n  - { name: Pelvis, bone: Pelvis, offset: [0.0, 0.0, 0.0], half_height: 0.07, radius: 0.12, mass_share: 1.0 }\njoints: []\nnon_colliding_pairs: []\n",
        ).unwrap();
        std::fs::write(plug.join("meshes/actors/humanoid/physics/reactions.yaml"), "schema_version: 1\nrows: []\n").unwrap();
        std::fs::write(
            plug.join("meshes/actors/humanoid/animations/replacer_rules.yaml"),
            "schema_version: 1\nrules:\n  - priority: 10\n    clip: combat_idle_1h\n    condition: {}\n",
        ).unwrap();
        for sh in ["elemental_pbr.wgsl", "shadow_depth.wgsl", "post_tonemap.wgsl", "hud_overlay.wgsl"] {
            std::fs::write(plug.join("shaders").join(sh), "// synth\n").unwrap();
        }
        let box_glb = oasis_core::mesh_gen::gen_plush_cushion_glb().to_glb_bytes();
        std::fs::write(plug.join("meshes/props/box.glb"), &box_glb).unwrap();
        std::fs::write(plug.join("records/physics/phys.yaml"), "record_type: Physics\nlocal_id: 50\neditor_id: synth_combat:phys\ndata:\n  schema_version: 1\n  clothed_multipliers: { amplitude_scale: 0.7, stiffness_scale: 1.2, damping_scale: 1.1 }\n  regions: {}\n  morph_scores: {}\n  anatomy_chain: { spring_stiffness: 10.0, damping: 2.0, gravity_y: -9.8, buoyancy_acc: 4.0 }\n  wings: { spring_stiffness: 10.0, damping: 2.0, gravity_y: -2.0, flutter_hz: 1.0, flutter_amp_m: 0.0 }\n  cloth: { spring_stiffness: 10.0, damping: 2.0, wet_damping: 4.0, gravity_y: -9.8, wet_gravity_y: -12.0, wind_gain: 0.1 }\n").unwrap();
        std::fs::write(plug.join("records/shaders/toon.yaml"), "record_type: Shader\nlocal_id: 60\neditor_id: synth_combat:toon\ndata:\n  feature: StylizedToon\n  enabled: false\n  settings: {}\n").unwrap();
        std::fs::write(plug.join("records/actors/hero.yaml"), "record_type: Actor\nlocal_id: 201\neditor_id: synth_combat:actor_hero\ndata:\n  archetype: humanoid\n  height_m: 1.7\n  mind:\n    controller: player\n    default_posture: standing\n    packages: []\n  body_parts:\n    body:\n      material_mg: { Si: 50000 }\n").unwrap();
        std::fs::write(plug.join("records/items/dummy.yaml"), "record_type: Item\nlocal_id: 101\neditor_id: synth_combat:dummy\ndata:\n  item_class: Misc\n  mesh_archetype: box\n  mesh_path: meshes/props/box.glb\n  dimensions_m: [0.3, 0.3, 0.3]\n  parts:\n    body:\n      material_mg: { Si: 1000 }\n").unwrap();
        for (i, (cname, looping, dur)) in [
            ("combat_idle_1h", true, 1.0_f32),
            ("attack_1h_r", false, 0.8),
            ("attack_1h_r_2", false, 1.1),
            ("attack_1h_l", false, 0.8),
            ("attack_1h_l_2", false, 1.1),
            ("combat_idle_2h", true, 1.0),
            ("attack_2h", false, 1.0),
            ("attack_2h_rev", false, 1.0),
            ("bow_idle", true, 1.0),
            ("bow_draw", false, 0.6),
            ("bow_hold", true, 1.0),
            ("bow_release", false, 0.5),
            ("idle_shield_loop", true, 1.0),
            ("shield_dash", false, 0.6),
        ]
        .iter()
        .enumerate()
        {
            std::fs::write(
                plug.join("records/animations").join(format!("a_{cname}.yaml")),
                format!(
                    "record_type: Animation\nlocal_id: {}\neditor_id: synth_combat:anim_{cname}\ndata:\n  clip_name: {cname}\n  category: Combat\n  duration_s: {dur:.2}\n  looping: {}\n  full_body: true\n  tracks:\n    Chest:\n      - {{ time_s: 0.0, rot_deg: [0.0, 0.0, 0.0] }}\n      - {{ time_s: {dur:.2}, rot_deg: [0.0, 10.0, 0.0] }}\n",
                    300 + i,
                    looping
                ),
            )
            .unwrap();
        }
        std::fs::write(
            plug.join("records/cells/arena.yaml"),
            "record_type: Cell\nlocal_id: 401\neditor_id: synth_combat:cell_arena\ndata:\n  interior: true\n  ambient_temp_k: 298.15\n  bounds_m: [14.0, 6.0, 14.0]\n  placed_refs:\n    - ref_id: player_01\n      base: synth_combat:actor_hero\n      position: [0.0, 0.0, 0.0]\n      is_player: true\n",
        ).unwrap();
        let lo = root.join("loadorder.yaml");
        std::fs::write(&lo, "schema_version: 1\nactive_plugin: synth_combat.oesm\nplugins:\n  - path: synth_combat.oesm\n    enabled: true\n").unwrap();
        let opak = root.join("combat.opak");
        let rep = forge_pack::build_opak(&lo, &opak);
        assert!(rep.ok, "build failed: {:?}", rep.validation.errors);

        let mut sess = GameSession::new(&opak, &lo, "synth_combat:cell_arena", "http://127.0.0.1:5000".to_string()).unwrap();

        let mk_weap = |id: &str, cls: WeaponClass, mass: f32| EquippedWeapon {
            ref_id: id.into(),
            base_editor_id: format!("synth:{id}"),
            mesh_path: "meshes/props/box.glb".into(),
            slot: if matches!(cls, WeaponClass::Bow | WeaponClass::Shield) { EquipSlot::LeftHand } else { EquipSlot::RightHand },
            class: cls,
            grip_offset: [0.0; 3],
            grip_euler_deg: [0.0; 3],
            attach_offset: [0.0; 3],
            attach_euler_deg: [0.0; 3],
            mass_kg: mass,
        };
        let sword = mk_weap("w_1h", WeaponClass::Short, 2.5);
        let hammer = mk_weap("w_2h", WeaponClass::Long, 6.5);
        let bow = mk_weap("w_bow", WeaponClass::Bow, 1.5);
        let shield = mk_weap("w_sh", WeaponClass::Shield, 4.0);
        assert_eq!(sword.hold_clip_name(), "combat_idle_1h");
        assert_eq!(hammer.hold_clip_name(), "combat_idle_2h");
        assert_eq!(bow.hold_clip_name(), "bow_idle");
        assert_eq!(shield.hold_clip_name(), "idle_shield_loop");

        // 1. 1H light attack buffered combo (attack_1h_r -> early chain attack_1h_r_2 -> timeout reset -> dual-wield LH combo)
        sess.hands.equip_to_hand(HandItem::Weapon(sword.clone()), EquipHand::Right);
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        assert!(sess.swing_timer_s > 0.0);
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("attack_1h_r"));
        assert!((sess.anim_players["player_01"].overlay_speed - 1.32).abs() < 1e-4);
        assert!(sess.anim_players["player_01"].overlay_full_body);
        sess.input.held_actions.insert(GameAction::Forward);
        sess.step_frame(FIXED_DT);
        assert!(!sess.anim_players["player_01"].overlay_full_body, "moving mid-swing must unlock legs");
        sess.input.held_actions.clear();

        // Advance past 30% and buffer second LMB click; must chain early into attack_1h_r_2
        for _ in 0..15 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        assert!(sess.melee_queued.is_some(), "combo click after 25% must buffer");
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
            if sess.anim_players["player_01"].overlay_clip.as_deref() == Some("attack_1h_r_2") {
                break;
            }
        }
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("attack_1h_r_2"));

        // Finish Strike 2 and let combo window (0.65s) expire -> next click resets to Strike 1
        sess.swing_timer_s = 0.0;
        for _ in 0..48 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("attack_1h_r"));

        // Dual-wield LH 2-strike combo (attack_1h_l -> attack_1h_l_2)
        sess.swing_timer_s = 0.0;
        sess.reset_melee_combo();
        sess.hands.equip_to_hand(HandItem::Weapon(sword.clone()), EquipHand::Left);
        sess.input.rmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.rmb_pressed = false;
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("attack_1h_l"));
        for _ in 0..15 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.rmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.rmb_pressed = false;
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
            if sess.anim_players["player_01"].overlay_clip.as_deref() == Some("attack_1h_l_2") {
                break;
            }
        }
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("attack_1h_l_2"));

        // 2. 2H alternating attack_2h / attack_2h_rev + Forward Power Attack stamina cost
        sess.swing_timer_s = 0.0;
        sess.reset_melee_combo();
        sess.hands.equip_to_hand(HandItem::Weapon(hammer.clone()), EquipHand::TwoHand);
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        let first_2h = sess.anim_players["player_01"].overlay_clip.clone();
        sess.swing_timer_s = 0.0;
        let stam_before = sess.world.player_sp;
        sess.input.held_actions.insert(GameAction::Forward);
        sess.lmb_hold_s = 0.30;
        sess.step_frame(FIXED_DT);
        sess.input.held_actions.clear();
        let second_2h = sess.anim_players["player_01"].overlay_clip.clone();
        assert_ne!(first_2h, second_2h, "2H swings must alternate attack_2h and attack_2h_rev");
        assert!(sess.swing_is_heavy);
        assert_eq!(sess.power_attack_dir, PowerAttackDir::Forward);
        assert!(sess.world.player_sp < stam_before);

        // 3. Shield block + bash retains shield_dash
        sess.swing_timer_s = 0.0;
        sess.hands.equip_to_hand(HandItem::Weapon(sword.clone()), EquipHand::Right);
        sess.hands.equip_to_hand(HandItem::Weapon(shield.clone()), EquipHand::Left);
        sess.input.rmb_held = true;
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        sess.input.rmb_held = false;
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("shield_dash"));

        // 4. Bow draw -> hold -> RMB cancel (0 arrows used) -> draw & release (1 arrow used)
        sess.swing_timer_s = 0.0;
        sess.ammo_inventory.insert("core:proj_wooden_arrow".into(), 5);
        sess.hands.equip_to_hand(HandItem::Weapon(bow.clone()), EquipHand::TwoHand);
        sess.input.lmb_held = true;
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        assert_eq!(sess.bow_phase, BowDrawPhase::Drawing);
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("bow_draw"));
        for _ in 0..45 {
            sess.step_frame(FIXED_DT);
        }
        assert_eq!(sess.bow_phase, BowDrawPhase::Holding);
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("bow_hold"));

        // Standing still + panning cursor 25 deg (< 53 deg old deadzone) must continuously rotate actor toward camera
        let yaw_before = sess.tdm.smooth_yaw_rad;
        sess.camera.yaw += 0.44;
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
        }
        assert!(
            (sess.tdm.smooth_yaw_rad - yaw_before).abs() > 0.25,
            "bow draw while standing must continuously turn toward cursor (before={yaw_before}, after={})",
            sess.tdm.smooth_yaw_rad
        );

        // Steep downward aim at feet (-85 deg) must keep yaw aligned with camera and bow transform finite
        sess.camera.pitch = -1.48;
        for _ in 0..20 {
            sess.step_frame(FIXED_DT);
        }
        assert!(
            shortest_angle_diff_rad(sess.tdm.smooth_yaw_rad, sess.camera.yaw).abs() < 0.20,
            "steep downward bow aim must not flip actor yaw"
        );
        let bow_draw = sess.actor_equipped_draws.iter().find(|d| d.ref_id == "w_bow").expect("drawn bow missing");
        assert!(bow_draw.world_mat.iter().all(|v| v.is_finite()), "bow world_mat must stay finite on steep aim");
        sess.camera.pitch = 0.0;

        // Pressing Z (ReadyWeapon) while holding bow draw must cleanly release the draw stance
        sess.input.pressed_actions.insert(GameAction::ReadyWeapon);
        sess.step_frame(FIXED_DT);
        assert!(sess.hands.sheathed);
        assert_eq!(sess.bow_phase, BowDrawPhase::Idle);
        assert!(sess.nocked_arrow.is_none());
        assert!(
            sess.anim_players["player_01"].overlay_clip.is_none(),
            "pressing Z while drawing must clear bow_hold overlay, got {:?}",
            sess.anim_players["player_01"].overlay_clip
        );
        sess.input.lmb_held = false;
        sess.step_frame(FIXED_DT);
        sess.hands.sheathed = false;
        sess.input.lmb_held = true;
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        for _ in 0..45 {
            sess.step_frame(FIXED_DT);
        }
        assert_eq!(sess.bow_phase, BowDrawPhase::Holding);

        sess.input.rmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.rmb_pressed = false;
        assert_eq!(sess.bow_phase, BowDrawPhase::Idle);
        assert_eq!(sess.ammo_inventory.get("core:proj_wooden_arrow").copied(), Some(5));
        sess.input.lmb_held = false;
        sess.step_frame(FIXED_DT);

        sess.input.lmb_held = true;
        sess.input.lmb_pressed = true;
        sess.step_frame(FIXED_DT);
        sess.input.lmb_pressed = false;
        for _ in 0..25 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.lmb_held = false;
        sess.step_frame(FIXED_DT);
        assert_eq!(sess.bow_phase, BowDrawPhase::Releasing);
        assert_eq!(sess.anim_players["player_01"].overlay_clip.as_deref(), Some("bow_release"));
        assert_eq!(sess.ammo_inventory.get("core:proj_wooden_arrow").copied(), Some(4));

        // 5. Water ripple intensity fades toward 0 when still, rises when moving, fades back when still
        for _ in 0..160 {
            sess.step_frame(FIXED_DT);
        }
        let rip_idle = sess.actor_water_ripple.get("player_01").copied().unwrap_or(1.0);
        assert!(rip_idle < 0.05, "stationary actor ripple must start settled < 0.05, got {rip_idle}");
        sess.input.held_actions.insert(GameAction::Forward);
        for _ in 0..30 {
            sess.step_frame(FIXED_DT);
        }
        sess.input.held_actions.clear();
        let rip_moving = sess.actor_water_ripple.get("player_01").copied().unwrap_or(0.0);
        assert!(rip_moving > 0.5, "moving actor must raise ripple weight > 0.5, got {rip_moving}");
        for _ in 0..160 {
            sess.step_frame(FIXED_DT);
        }
        let rip_still = sess.actor_water_ripple.get("player_01").copied().unwrap_or(1.0);
        assert!(rip_still < 0.05, "stationary actor ripple must fade < 0.05, got {rip_still}");

        let _ = std::fs::remove_dir_all(&root);
    }
}

